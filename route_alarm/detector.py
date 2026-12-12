"""Stateful anomaly detector for route changes and latency spikes."""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .classifier import RouteClassification
from .nexttrace_runner import TraceResult


@dataclass
class AlertEvent:
    """Represents a single alert event generated for a China node."""

    event_type: str  # route_change | latency_spike | latency_recovered | node_unreachable | node_recovered
    severity: str  # critical | warning | info
    node_name: str
    host: str
    carrier: str
    region: str
    summary: str
    old_route: str = ""
    new_route: str = ""
    baseline_rtt_ms: Optional[float] = None
    current_rtt_ms: Optional[float] = None
    loss_pct: float = 0.0
    as_path: List[str] = field(default_factory=list)
    key_hops: List[Dict[str, Any]] = field(default_factory=list)
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class StateStore:
    """Persist per-node monitoring state to JSON."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.data: Dict[str, Any] = {"nodes": {}}
        self.load()

    def load(self) -> None:
        if self.state_path.exists():
            try:
                with self.state_path.open("r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict) and isinstance(loaded.get("nodes"), dict):
                    self.data = loaded
            except Exception:
                self.data = {"nodes": {}}

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(self.data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        tmp_path.replace(self.state_path)

    def get_node_state(self, node_name: str) -> Dict[str, Any]:
        nodes = self.data.setdefault("nodes", {})
        if node_name not in nodes:
            nodes[node_name] = {
                "confirmed_route": "",
                "pending_route": "",
                "pending_route_count": 0,
                "rtt_history": [],
                "baseline_rtt_ms": None,
                "latency_alert_active": False,
                "unreachable_alert_active": False,
                "last_alert_ts": {},
                "last_checked_at": "",
                "last_rtt_ms": None,
                "last_loss_pct": 0.0,
                "last_route": "",
                "last_as_path": [],
                "last_key_hops": [],
            }
        return nodes[node_name]


class RouteAnomalyDetector:
    """Detect route changes, latency spikes, packet loss, and recoveries."""

    def __init__(self, alert_config: Dict[str, Any], state_store: StateStore) -> None:
        self.cfg = alert_config
        self.store = state_store

    def _in_cooldown(self, node_state: Dict[str, Any], key: str, now_ts: float) -> bool:
        cooldown = float(self.cfg.get("cooldown_sec", 1800))
        last_ts = float(node_state.get("last_alert_ts", {}).get(key, 0.0))
        return (now_ts - last_ts) < cooldown

    def _mark_alerted(self, node_state: Dict[str, Any], key: str, now_ts: float) -> None:
        node_state.setdefault("last_alert_ts", {})[key] = now_ts

    def evaluate(
        self,
        trace: TraceResult,
        classification: RouteClassification,
        now_ts: Optional[float] = None,
    ) -> List[AlertEvent]:
        """Evaluate a new trace observation against historical state and return AlertEvents."""
        now = time.time() if now_ts is None else now_ts
        now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        st = self.store.get_node_state(trace.node_name)
        events: List[AlertEvent] = []

        st["last_checked_at"] = now_iso
        st["last_loss_pct"] = trace.final_loss_pct

        # 1. 探测完全失败处理
        if not trace.success:
            st["last_route"] = "探测失败"
            st["last_rtt_ms"] = None
            if not st.get("unreachable_alert_active") and not self._in_cooldown(
                st, "node_unreachable", now
            ):
                st["unreachable_alert_active"] = True
                self._mark_alerted(st, "node_unreachable", now)
                events.append(
                    AlertEvent(
                        event_type="node_unreachable",
                        severity="critical",
                        node_name=trace.node_name,
                        host=trace.host,
                        carrier=trace.carrier,
                        region=trace.region,
                        summary=f"节点探测失败: {trace.error}",
                        old_route=st.get("confirmed_route", ""),
                        new_route="探测失败",
                        baseline_rtt_ms=st.get("baseline_rtt_ms"),
                        current_rtt_ms=None,
                        loss_pct=100.0,
                    )
                )
            return events

        # 探测恢复
        if st.get("unreachable_alert_active"):
            st["unreachable_alert_active"] = False
            if self.cfg.get("notify_recovery", True):
                events.append(
                    AlertEvent(
                        event_type="node_recovered",
                        severity="info",
                        node_name=trace.node_name,
                        host=trace.host,
                        carrier=trace.carrier,
                        region=trace.region,
                        summary=f"节点探测已恢复 ({classification.label}, {trace.final_rtt_ms}ms)",
                        old_route=st.get("confirmed_route", ""),
                        new_route=classification.label,
                        baseline_rtt_ms=st.get("baseline_rtt_ms"),
                        current_rtt_ms=trace.final_rtt_ms,
                        loss_pct=trace.final_loss_pct,
                        as_path=classification.as_path,
                        key_hops=classification.key_hops,
                    )
                )

        current_route = classification.label
        current_rtt = trace.final_rtt_ms
        st["last_route"] = current_route
        st["last_rtt_ms"] = current_rtt
        st["last_as_path"] = classification.as_path
        st["last_key_hops"] = classification.key_hops

        # 2. 线路变更检测（带连续确认防抖）
        confirmed_route = st.get("confirmed_route", "")
        confirm_needed = max(1, int(self.cfg.get("route_confirm_count", 2)))
        route_changed_now = False

        if not confirmed_route:
            st["confirmed_route"] = current_route
            st["pending_route"] = ""
            st["pending_route_count"] = 0
        elif current_route == confirmed_route:
            st["pending_route"] = ""
            st["pending_route_count"] = 0
        else:
            if st.get("pending_route") == current_route:
                st["pending_route_count"] = int(st.get("pending_route_count", 0)) + 1
            else:
                st["pending_route"] = current_route
                st["pending_route_count"] = 1

            if st["pending_route_count"] >= confirm_needed:
                old_route = confirmed_route
                st["confirmed_route"] = current_route
                st["pending_route"] = ""
                st["pending_route_count"] = 0
                route_changed_now = True

                if self.cfg.get("route_change_enabled", True) and not self._in_cooldown(
                    st, "route_change", now
                ):
                    self._mark_alerted(st, "route_change", now)
                    events.append(
                        AlertEvent(
                            event_type="route_change",
                            severity="critical",
                            node_name=trace.node_name,
                            host=trace.host,
                            carrier=trace.carrier,
                            region=trace.region,
                            summary=f"线路发生变更: {old_route} -> {current_route}",
                            old_route=old_route,
                            new_route=current_route,
                            baseline_rtt_ms=st.get("baseline_rtt_ms"),
                            current_rtt_ms=current_rtt,
                            loss_pct=trace.final_loss_pct,
                            as_path=classification.as_path,
                            key_hops=classification.key_hops,
                        )
                    )

                # 线路确认变化后重置延迟基准窗口，适配新线路
                if current_rtt is not None:
                    st["rtt_history"] = [current_rtt]
                    st["baseline_rtt_ms"] = current_rtt

        # 3. 延迟剧烈增加 / 高丢包检测
        window_size = max(3, int(self.cfg.get("latency_baseline_window", 10)))
        spike_ratio = float(self.cfg.get("latency_spike_ratio", 1.5))
        spike_abs_ms = float(self.cfg.get("latency_spike_abs_ms", 40.0))
        hard_limit_ms = float(self.cfg.get("latency_hard_limit_ms", 300.0))
        loss_threshold_pct = float(self.cfg.get("loss_threshold_pct", 50.0))

        history: List[float] = list(st.get("rtt_history") or [])
        baseline_rtt: Optional[float] = (
            round(statistics.median(history), 2) if history else None
        )
        st["baseline_rtt_ms"] = baseline_rtt

        is_spike = False
        reasons: List[str] = []

        if current_rtt is not None:
            if hard_limit_ms > 0 and current_rtt >= hard_limit_ms:
                is_spike = True
                reasons.append(f"延迟 {current_rtt:.1f}ms >= 阈值 {hard_limit_ms:.0f}ms")
            elif (
                baseline_rtt is not None
                and len(history) >= 3
                and current_rtt >= baseline_rtt * spike_ratio
                and (current_rtt - baseline_rtt) >= spike_abs_ms
            ):
                is_spike = True
                delta = current_rtt - baseline_rtt
                ratio_pct = ((current_rtt / baseline_rtt) - 1.0) * 100.0 if baseline_rtt > 0 else 0.0
                reasons.append(
                    f"延迟飙升 {baseline_rtt:.1f}ms -> {current_rtt:.1f}ms (+{delta:.1f}ms / +{ratio_pct:.0f}%)"
                )

        if trace.final_loss_pct >= loss_threshold_pct:
            is_spike = True
            reasons.append(f"末端丢包率 {trace.final_loss_pct:.0f}%")

        if is_spike:
            if (
                self.cfg.get("latency_spike_enabled", True)
                and not self._in_cooldown(st, "latency_spike", now)
            ):
                st["latency_alert_active"] = True
                self._mark_alerted(st, "latency_spike", now)
                events.append(
                    AlertEvent(
                        event_type="latency_spike",
                        severity="warning",
                        node_name=trace.node_name,
                        host=trace.host,
                        carrier=trace.carrier,
                        region=trace.region,
                        summary="；".join(reasons),
                        old_route=st.get("confirmed_route", ""),
                        new_route=current_route,
                        baseline_rtt_ms=baseline_rtt,
                        current_rtt_ms=current_rtt,
                        loss_pct=trace.final_loss_pct,
                        as_path=classification.as_path,
                        key_hops=classification.key_hops,
                    )
                )
        else:
            # 正常样本才写入滑动基准窗口，避免毛刺污染基准
            if current_rtt is not None and not route_changed_now:
                history.append(current_rtt)
                history = history[-window_size:]
                st["rtt_history"] = history
                st["baseline_rtt_ms"] = round(statistics.median(history), 2)

            if st.get("latency_alert_active"):
                st["latency_alert_active"] = False
                if self.cfg.get("notify_recovery", True):
                    events.append(
                        AlertEvent(
                            event_type="latency_recovered",
                            severity="info",
                            node_name=trace.node_name,
                            host=trace.host,
                            carrier=trace.carrier,
                            region=trace.region,
                            summary=f"延迟已恢复正常: {current_rtt:.1f}ms (基准 {st['baseline_rtt_ms']}ms)",
                            old_route=st.get("confirmed_route", ""),
                            new_route=current_route,
                            baseline_rtt_ms=st.get("baseline_rtt_ms"),
                            current_rtt_ms=current_rtt,
                            loss_pct=trace.final_loss_pct,
                            as_path=classification.as_path,
                            key_hops=classification.key_hops,
                        )
                    )

        return events
