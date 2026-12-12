"""Main monitoring orchestration loop and single-cycle runner."""

from __future__ import annotations

import logging
import signal
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .classifier import RouteClassification, classify_route
from .config import resolve_path
from .detector import AlertEvent, RouteAnomalyDetector, StateStore
from .nexttrace_runner import TraceResult, run_trace
from .notifier import (
    TelegramNotifier,
    format_global_alert_message,
    format_status_summary_message,
)


def setup_logger(log_file: Path) -> logging.Logger:
    logger = logging.getLogger("route_alarm")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except Exception:
        pass

    return logger


def detect_public_ip(timeout_sec: int = 5) -> str:
    """Best-effort detection of the VPS public IP."""
    endpoints = (
        "https://api.ipify.org",
        "https://ifconfig.me/ip",
        "https://ip.sb",
    )
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                ip = resp.read().decode("utf-8", errors="ignore").strip()
                if ip and len(ip) <= 64 and "\n" not in ip:
                    return ip
        except Exception:
            continue
    return ""


class RouteMonitor:
    """Orchestrates probing configured China nodes, classifying routes, and sending Telegram alerts."""

    def __init__(self, config: Dict[str, Any], base_dir: Path) -> None:
        self.config = config
        self.base_dir = base_dir
        self._stop_requested = False

        monitor_cfg = config["monitor"]
        self.state_path = resolve_path(base_dir, monitor_cfg["state_file"])
        self.log_path = resolve_path(base_dir, monitor_cfg["log_file"])
        self.logger = setup_logger(self.log_path)

        self.store = StateStore(self.state_path)
        self.detector = RouteAnomalyDetector(config["alert"], self.store)
        self.notifier = TelegramNotifier(config["telegram"])

        if not self.config["server"].get("public_ip"):
            detected_ip = detect_public_ip()
            if detected_ip:
                self.config["server"]["public_ip"] = detected_ip

    def enabled_nodes(self) -> List[Dict[str, Any]]:
        return [n for n in self.config["nodes"] if n.get("enabled", True)]

    def run_cycle(
        self,
        send_alerts: bool = True,
        send_summary: bool = False,
    ) -> Tuple[List[Tuple[TraceResult, RouteClassification]], List[AlertEvent]]:
        """Probe all enabled China nodes once, update state, and dispatch Telegram alerts."""
        nodes = self.enabled_nodes()
        nt_cfg = self.config["nexttrace"]
        node_delay = float(self.config["monitor"].get("node_delay_sec", 2))

        results: List[Tuple[TraceResult, RouteClassification]] = []
        cycle_events: List[AlertEvent] = []

        self.logger.info("开始巡检 %d 个中国固定节点...", len(nodes))
        for idx, node in enumerate(nodes):
            if self._stop_requested:
                break

            trace = run_trace(node, nt_cfg)
            classification = classify_route(trace)
            results.append((trace, classification))

            rtt_text = f"{trace.final_rtt_ms:.1f}ms" if trace.final_rtt_ms is not None else "N/A"
            if trace.success:
                self.logger.info(
                    "[%s] 线路: %s | 延迟: %s | 丢包: %.0f%% | AS: %s",
                    trace.node_name,
                    classification.label,
                    rtt_text,
                    trace.final_loss_pct,
                    " -> ".join(classification.as_path[:6]) or "-",
                )
            else:
                self.logger.warning("[%s] 探测失败: %s", trace.node_name, trace.error)

            events = self.detector.evaluate(trace, classification)
            for ev in events:
                self.logger.warning("[告警触发] %s - %s", ev.node_name, ev.summary)
            cycle_events.extend(events)

            if idx < len(nodes) - 1 and node_delay > 0 and not self._stop_requested:
                time.sleep(node_delay)

        self.store.save()

        if send_alerts and cycle_events:
            if self.notifier.is_configured():
                msg = format_global_alert_message(self.config["server"], cycle_events)
                try:
                    self.notifier.send_message(msg)
                    self.logger.info("已通过 Telegram 发送全局告警 (%d 条事件)", len(cycle_events))
                except Exception as exc:
                    self.logger.error("Telegram 告警发送失败: %s", exc)
            else:
                self.logger.warning("检测到 %d 条异常事件，但 Telegram 未配置，跳过推送", len(cycle_events))

        if send_summary and results:
            if self.notifier.is_configured():
                rows = [
                    {
                        "node_name": t.node_name,
                        "route": c.label,
                        "rtt_ms": t.final_rtt_ms,
                    }
                    for t, c in results
                ]
                msg = format_status_summary_message(self.config["server"], rows)
                try:
                    self.notifier.send_message(msg, disable_notification=True)
                    self.logger.info("已通过 Telegram 发送巡检汇总报告")
                except Exception as exc:
                    self.logger.error("Telegram 汇总发送失败: %s", exc)

        return results, cycle_events

    def run_forever(self) -> None:
        """Continuously run monitoring cycles until SIGINT/SIGTERM."""
        interval_sec = int(self.config["monitor"].get("interval_sec", 300))

        def _handle_signal(signum: int, _frame: Any) -> None:
            self.logger.info("收到停止信号 (%s)，正在安全退出...", signum)
            self._stop_requested = True

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        self.logger.info(
            "Route Alarm 已启动 | 主机: %s | 巡检间隔: %ds | 节点数: %d",
            self.config["server"].get("name"),
            interval_sec,
            len(self.enabled_nodes()),
        )

        notify_startup = bool(self.config["monitor"].get("notify_on_startup", False))
        first_cycle = True

        while not self._stop_requested:
            cycle_start = time.monotonic()
            try:
                self.run_cycle(
                    send_alerts=True,
                    send_summary=(first_cycle and notify_startup),
                )
            except Exception as exc:
                self.logger.exception("巡检周期发生未捕获异常: %s", exc)

            first_cycle = False
            elapsed = time.monotonic() - cycle_start
            sleep_sec = max(5.0, interval_sec - elapsed)
            end_time = time.monotonic() + sleep_sec
            while not self._stop_requested and time.monotonic() < end_time:
                time.sleep(min(1.0, end_time - time.monotonic()))

        self.logger.info("Route Alarm 已停止。")
