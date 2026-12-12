"""Telegram Bot notification sender with global alert formatting."""

from __future__ import annotations

import html
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Sequence

from .detector import AlertEvent

EVENT_ICON = {
    "route_change": "🔀",
    "latency_spike": "📈",
    "latency_recovered": "✅",
    "node_unreachable": "🚨",
    "node_recovered": "✅",
}

EVENT_TITLE = {
    "route_change": "线路变更",
    "latency_spike": "延迟剧增",
    "latency_recovered": "延迟恢复",
    "node_unreachable": "节点不可达",
    "node_recovered": "节点恢复",
}


def _esc(text: Any) -> str:
    return html.escape(str(text or ""))


def format_global_alert_message(
    server_info: Dict[str, Any],
    events: Sequence[AlertEvent],
) -> str:
    """Format one or more AlertEvents into a clean Telegram HTML global alert message."""
    server_name = _esc(server_info.get("name") or "Unknown-VPS")
    public_ip = str(server_info.get("public_ip") or "").strip()
    server_tag = f"{server_name} ({_esc(public_ip)})" if public_ip else server_name

    has_critical = any(e.severity == "critical" for e in events)
    has_warning = any(e.severity == "warning" for e in events)
    if has_critical:
        header = "🚨 <b>VPS 回程路由全局告警</b>"
    elif has_warning:
        header = "⚠️ <b>VPS 路由延迟异常提醒</b>"
    else:
        header = "✅ <b>VPS 路由状态恢复通知</b>"

    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    lines: List[str] = [
        header,
        f"🖥️ <b>主机</b>: <code>{server_tag}</code>",
        f"🕒 <b>时间</b>: <code>{_esc(now_str)}</code>",
        f"📌 <b>触发事件数</b>: <b>{len(events)}</b>",
        "━━━━━━━━━━━━━━━━━━",
    ]

    for ev in events:
        icon = EVENT_ICON.get(ev.event_type, "🔔")
        title = EVENT_TITLE.get(ev.event_type, ev.event_type)
        carrier_tag = f"[{_esc(ev.carrier)}]" if ev.carrier else ""
        lines.append(f"{icon} <b>{title}</b> | {carrier_tag} <b>{_esc(ev.node_name)}</b>")
        lines.append(f"• 摘要: {_esc(ev.summary)}")

        if ev.old_route or ev.new_route:
            if ev.old_route and ev.new_route and ev.old_route != ev.new_route:
                lines.append(
                    f"• 线路: <code>{_esc(ev.old_route)}</code> → <b><code>{_esc(ev.new_route)}</code></b>"
                )
            else:
                lines.append(f"• 当前线路: <code>{_esc(ev.new_route or ev.old_route)}</code>")

        rtt_parts: List[str] = []
        if ev.baseline_rtt_ms is not None:
            rtt_parts.append(f"基准 {ev.baseline_rtt_ms:.1f}ms")
        if ev.current_rtt_ms is not None:
            rtt_parts.append(f"当前 <b>{ev.current_rtt_ms:.1f}ms</b>")
        if ev.loss_pct > 0:
            rtt_parts.append(f"丢包 {ev.loss_pct:.0f}%")
        if rtt_parts:
            lines.append(f"• 延迟: {' | '.join(rtt_parts)}")

        if ev.as_path:
            lines.append(f"• AS路径: <code>{_esc(' -> '.join(ev.as_path[:8]))}</code>")

        if ev.key_hops:
            lines.append("• 关键跳数:")
            for hop in ev.key_hops[:5]:
                rtt_str = f"{hop['rtt_ms']:.1f}ms" if hop.get("rtt_ms") is not None else "*"
                lines.append(
                    f"  <code>#{hop['ttl']:02d} {hop['ip']} ({hop['asn']}) {rtt_str}</code> {_esc(hop.get('geo', ''))}"
                )

        lines.append("")

    message = "\n".join(lines).strip()
    # Telegram 单条消息上限 4096 字符
    if len(message) > 3950:
        message = message[:3920] + "\n\n... (内容过长已截断)"
    return message


def format_status_summary_message(
    server_info: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
) -> str:
    """Format a full China-nodes route & latency snapshot for Telegram."""
    server_name = _esc(server_info.get("name") or "Unknown-VPS")
    public_ip = str(server_info.get("public_ip") or "").strip()
    server_tag = f"{server_name} ({_esc(public_ip)})" if public_ip else server_name
    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

    lines = [
        "📡 <b>VPS 中国固定节点路由巡检报告</b>",
        f"🖥️ <b>主机</b>: <code>{server_tag}</code>",
        f"🕒 <b>时间</b>: <code>{_esc(now_str)}</code>",
        "━━━━━━━━━━━━━━━━━━",
    ]
    for row in rows:
        rtt = f"{row['rtt_ms']:.1f}ms" if row.get("rtt_ms") is not None else "超时"
        lines.append(
            f"• <b>{_esc(row['node_name'])}</b>: <code>{_esc(row['route'])}</code> | <code>{rtt}</code>"
        )
    return "\n".join(lines)


class TelegramNotifier:
    """Send HTML messages via Telegram Bot API using Python stdlib."""

    def __init__(self, tg_config: Dict[str, Any]) -> None:
        self.enabled = bool(tg_config.get("enabled", True))
        self.bot_token = str(tg_config.get("bot_token") or "").strip()
        self.chat_id = str(tg_config.get("chat_id") or "").strip()
        self.thread_id = tg_config.get("message_thread_id")
        self.api_base_url = str(
            tg_config.get("api_base_url") or "https://api.telegram.org"
        ).rstrip("/")
        self.timeout_sec = int(tg_config.get("timeout_sec", 15))

    def is_configured(self) -> bool:
        return self.enabled and bool(self.bot_token) and bool(self.chat_id)

    def send_message(self, text: str, disable_notification: bool = False) -> Dict[str, Any]:
        """Send an HTML message via Telegram Bot API."""
        if not self.is_configured():
            raise RuntimeError("Telegram 机器人未启用或缺少 bot_token / chat_id")

        url = f"{self.api_base_url}/bot{self.bot_token}/sendMessage"
        payload: Dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        if self.thread_id is not None and str(self.thread_id).strip() != "":
            payload["message_thread_id"] = int(self.thread_id)

        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Telegram API HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Telegram API 网络连接失败: {exc.reason}") from exc

        if not result.get("ok"):
            raise RuntimeError(f"Telegram API 返回失败: {result}")
        return result
