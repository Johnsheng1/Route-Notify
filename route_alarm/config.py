"""Configuration management and default China fixed probe nodes."""

from __future__ import annotations

import copy
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CONFIG_PATH = "config.json"

# 仅限中国大陆固定节点（涵盖电信/联通/移动常见三网基准测速点）
DEFAULT_CHINA_NODES: List[Dict[str, Any]] = [
    {
        "name": "北京电信",
        "carrier": "电信",
        "region": "华北",
        "host": "bj-ct-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "上海电信",
        "carrier": "电信",
        "region": "华东",
        "host": "sh-ct-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "广州电信",
        "carrier": "电信",
        "region": "华南",
        "host": "gd-ct-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "北京联通",
        "carrier": "联通",
        "region": "华北",
        "host": "bj-cu-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "上海联通",
        "carrier": "联通",
        "region": "华东",
        "host": "sh-cu-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "广州联通",
        "carrier": "联通",
        "region": "华南",
        "host": "gd-cu-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "北京移动",
        "carrier": "移动",
        "region": "华北",
        "host": "bj-cm-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "上海移动",
        "carrier": "移动",
        "region": "华东",
        "host": "sh-cm-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
    {
        "name": "广州移动",
        "carrier": "移动",
        "region": "华南",
        "host": "gd-cm-v4.ip.zstaticcdn.com",
        "enabled": True,
    },
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "server": {
        "name": socket.gethostname(),
        "public_ip": "",
    },
    "nexttrace": {
        "binary_path": "/usr/local/bin/nexttrace",
        "github_repo": "nxtrace/NTrace-core",
        "github_mirror": "",
        "protocol": "icmp",  # icmp | tcp | udp
        "port": 80,
        "queries": 3,
        "max_hops": 30,
        "timeout_sec": 45,
        "data_provider": "LeoMoeAPI",
        "language": "cn",
        "extra_args": [],
    },
    "monitor": {
        "interval_sec": 300,
        "node_delay_sec": 2,
        "state_file": "data/state.json",
        "log_file": "data/route_alarm.log",
        "notify_on_startup": False,
    },
    "alert": {
        "route_change_enabled": True,
        "route_confirm_count": 2,
        "latency_spike_enabled": True,
        "latency_baseline_window": 10,
        "latency_spike_ratio": 1.5,
        "latency_spike_abs_ms": 40.0,
        "latency_hard_limit_ms": 300.0,
        "loss_threshold_pct": 50.0,
        "cooldown_sec": 1800,
        "notify_recovery": True,
    },
    "telegram": {
        "enabled": True,
        "bot_token": "",
        "chat_id": "",
        "message_thread_id": None,
        "api_base_url": "https://api.telegram.org",
        "timeout_sec": 15,
    },
    "nodes": DEFAULT_CHINA_NODES,
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge two dictionaries without mutating inputs."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def get_default_config() -> Dict[str, Any]:
    """Return a fresh copy of the default configuration."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["server"]["name"] = socket.gethostname()
    return cfg


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load JSON config from disk and merge with defaults."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"配置文件不存在: {config_path}")

    with config_path.open("r", encoding="utf-8") as fh:
        user_cfg = json.load(fh)

    if not isinstance(user_cfg, dict):
        raise ValueError("配置文件顶层必须是 JSON 对象")

    merged = deep_merge(get_default_config(), user_cfg)
    validate_config(merged)
    return merged


def save_config(config: Dict[str, Any], path: str | Path = DEFAULT_CONFIG_PATH) -> Path:
    """Save configuration dictionary to a JSON file."""
    config_path = Path(path)
    if config_path.parent and str(config_path.parent) not in ("", "."):
        config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return config_path


def validate_config(config: Dict[str, Any]) -> None:
    """Validate critical configuration fields."""
    nodes = config.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("至少需要配置一个中国固定探测节点 (nodes)")

    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"nodes[{idx}] 必须是对象")
        if not node.get("name") or not node.get("host"):
            raise ValueError(f"nodes[{idx}] 缺少 name 或 host")

    nt_cfg = config.get("nexttrace", {})
    if nt_cfg.get("protocol") not in ("icmp", "tcp", "udp"):
        raise ValueError("nexttrace.protocol 必须是 icmp、tcp 或 udp")

    monitor_cfg = config.get("monitor", {})
    if int(monitor_cfg.get("interval_sec", 0)) < 15:
        raise ValueError("monitor.interval_sec 不能小于 15 秒")


def resolve_path(base_dir: Path, raw_path: str) -> Path:
    """Resolve a possibly relative path against base_dir."""
    p = Path(os.path.expanduser(raw_path))
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()
