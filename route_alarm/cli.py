"""CLI entrypoint and interactive quick-setup wizard for Route Alarm."""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from . import __version__
from .config import (
    DEFAULT_CHINA_NODES,
    DEFAULT_CONFIG_PATH,
    get_default_config,
    load_config,
    resolve_path,
    save_config,
)
from .detector import StateStore
from .installer import get_nexttrace_version, install_nexttrace
from .monitor import RouteMonitor, detect_public_ip
from .notifier import TelegramNotifier

SYSTEMD_UNIT_TEMPLATE = """[Unit]
Description=Route Alarm - China Route & Latency Monitor (NextTrace)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={work_dir}
ExecStart={python_bin} {main_py} --config {config_path} run
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{label}{suffix}: ").strip()
    except EOFError:
        return default
    return val if val else default


def _prompt_bool(label: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    val = _prompt(f"{label} ({hint})").lower()
    if not val:
        return default
    return val in ("y", "yes", "1", "true")


def cmd_setup(args: argparse.Namespace) -> int:
    """Interactive quick-configuration wizard for VPS deployment."""
    config_path = Path(args.config).resolve()
    if config_path.exists():
        print(f"检测到已有配置文件: {config_path}")
        cfg = load_config(config_path)
    else:
        cfg = get_default_config()

    print("\n=== Route Alarm 快速配置向导 (中国固定节点路由与延迟监控) ===\n")

    # 1. 服务器信息
    default_name = cfg["server"].get("name") or platform.node()
    cfg["server"]["name"] = _prompt("1. VPS 节点名称 (显示在 Telegram 告警中)", default_name)
    detected_ip = cfg["server"].get("public_ip") or detect_public_ip()
    cfg["server"]["public_ip"] = _prompt("2. VPS 公网 IP (留空自动获取)", detected_ip)

    # 2. Telegram 配置
    print("\n--- Telegram 机器人配置 ---")
    cfg["telegram"]["enabled"] = _prompt_bool("启用 Telegram 全局告警", True)
    if cfg["telegram"]["enabled"]:
        cfg["telegram"]["bot_token"] = _prompt(
            "Telegram Bot Token (从 @BotFather 获取)",
            cfg["telegram"].get("bot_token", ""),
        )
        cfg["telegram"]["chat_id"] = _prompt(
            "Telegram Chat ID (个人/群组/频道 ID)",
            str(cfg["telegram"].get("chat_id", "")),
        )
        thread_raw = _prompt(
            "Telegram 话题 Thread ID (普通私聊/群组直接回车跳过)",
            str(cfg["telegram"].get("message_thread_id") or ""),
        )
        cfg["telegram"]["message_thread_id"] = int(thread_raw) if thread_raw.isdigit() else None

    # 3. 探测与告警参数
    print("\n--- 探测与告警参数 ---")
    interval_str = _prompt(
        "巡检间隔秒数 (建议 180~600)",
        str(cfg["monitor"].get("interval_sec", 300)),
    )
    cfg["monitor"]["interval_sec"] = max(15, int(interval_str))

    proto = _prompt(
        "NextTrace 探测协议 (icmp / tcp / udp)",
        str(cfg["nexttrace"].get("protocol", "icmp")),
    ).lower()
    if proto in ("icmp", "tcp", "udp"):
        cfg["nexttrace"]["protocol"] = proto

    ratio_str = _prompt(
        "延迟剧增倍率阈值 (例如 1.5 表示比基准高 50%)",
        str(cfg["alert"].get("latency_spike_ratio", 1.5)),
    )
    cfg["alert"]["latency_spike_ratio"] = float(ratio_str)

    abs_str = _prompt(
        "延迟剧增最小增量 ms (避免低延迟抖动误报)",
        str(cfg["alert"].get("latency_spike_abs_ms", 40.0)),
    )
    cfg["alert"]["latency_spike_abs_ms"] = float(abs_str)

    hard_str = _prompt(
        "延迟绝对硬阈值 ms (超过即触发告警)",
        str(cfg["alert"].get("latency_hard_limit_ms", 300.0)),
    )
    cfg["alert"]["latency_hard_limit_ms"] = float(hard_str)

    # 4. 选择中国固定节点预设
    print("\n--- 中国固定节点选择 ---")
    print("  1) 完整三网 9 节点 (北/上/广 电信+联通+移动) [推荐]")
    print("  2) 精简三网 3 节点 (上海电信 / 上海联通 / 广州移动)")
    print("  3) 保持当前配置中的节点不变")
    choice = _prompt("请选择节点预设", "1")
    if choice == "1":
        cfg["nodes"] = [dict(n, enabled=True) for n in DEFAULT_CHINA_NODES]
    elif choice == "2":
        keep = {"上海电信", "上海联通", "广州移动"}
        cfg["nodes"] = [dict(n, enabled=(n["name"] in keep)) for n in DEFAULT_CHINA_NODES]

    # 5. NextTrace 二进制安装
    print("\n--- NextTrace 安装检查 ---")
    bin_path = cfg["nexttrace"].get("binary_path", "/usr/local/bin/nexttrace")
    if platform.system().lower() == "windows" and bin_path.startswith("/"):
        bin_path = str(config_path.parent / "bin" / "nexttrace.exe")
    bin_path = _prompt("NextTrace 安装路径", bin_path)
    cfg["nexttrace"]["binary_path"] = bin_path

    save_config(cfg, config_path)
    print(f"\n✅ 配置已保存到: {config_path}")

    existing_ver = get_nexttrace_version(bin_path)
    if existing_ver:
        print(f"✅ 已检测到 NextTrace: {existing_ver}")
    elif _prompt_bool("是否立即从 GitHub 下载安装 NextTrace", True):
        try:
            install_nexttrace(
                target_path=bin_path,
                repo=cfg["nexttrace"].get("github_repo", "nxtrace/NTrace-core"),
                github_mirror=cfg["nexttrace"].get("github_mirror", ""),
                force=True,
            )
        except Exception as exc:
            print(f"⚠️ NextTrace 自动下载失败: {exc}")

    # 6. 测试 Telegram
    if cfg["telegram"].get("enabled") and cfg["telegram"].get("bot_token"):
        if _prompt_bool("是否发送一条 Telegram 测试消息验证通知", True):
            notifier = TelegramNotifier(cfg["telegram"])
            try:
                notifier.send_message(
                    f"✅ <b>Route Alarm 配置测试成功</b>\n"
                    f"🖥️ 主机: <code>{cfg['server']['name']}</code>\n"
                    f"📡 已启用中国固定节点: <b>{sum(1 for n in cfg['nodes'] if n.get('enabled', True))}</b> 个"
                )
                print("✅ Telegram 测试消息发送成功！")
            except Exception as exc:
                print(f"❌ Telegram 测试失败: {exc}")

    # 7. Linux systemd 提示
    if platform.system().lower() == "linux":
        if _prompt_bool("是否立即安装并启动 systemd 后台常驻服务 (需要 root 权限)", False):
            return _install_systemd_service(config_path)

    print("\n下一步命令:")
    print(f"  单次探测测试: python3 main.py --config {config_path} once")
    print(f"  前台持续运行: python3 main.py --config {config_path} run")
    return 0


def cmd_install_nexttrace(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    if config_path.exists():
        cfg = load_config(config_path)
    else:
        cfg = get_default_config()

    target = args.path or cfg["nexttrace"]["binary_path"]
    repo = cfg["nexttrace"].get("github_repo", "nxtrace/NTrace-core")
    mirror = args.mirror if args.mirror is not None else cfg["nexttrace"].get("github_mirror", "")

    dest = install_nexttrace(
        target_path=target,
        repo=repo,
        github_mirror=mirror,
        force=args.force,
    )
    ver = get_nexttrace_version(dest)
    print(f"版本检查: {ver or '已安装'}")
    return 0


def cmd_once(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    monitor = RouteMonitor(cfg, base_dir=config_path.parent)
    results, events = monitor.run_cycle(
        send_alerts=args.notify,
        send_summary=args.summary,
    )

    print("\n=== 中国固定节点路由与延迟结果 ===")
    print(f"{'节点':<12} {'运营商':<6} {'线路识别':<26} {'延迟(ms)':<10} {'丢包':<6} {'状态'}")
    print("-" * 76)
    for trace, cls in results:
        rtt_str = f"{trace.final_rtt_ms:.1f}" if trace.final_rtt_ms is not None else "-"
        status = "OK" if trace.success else f"ERR: {trace.error[:24]}"
        print(
            f"{trace.node_name:<12} {trace.carrier:<6} {cls.label:<26} {rtt_str:<10} {trace.final_loss_pct:>4.0f}%  {status}"
        )
    print(f"\n本轮触发告警事件: {len(events)} 条")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    monitor = RouteMonitor(cfg, base_dir=config_path.parent)
    monitor.run_forever()
    return 0


def cmd_test_tg(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    notifier = TelegramNotifier(cfg["telegram"])
    notifier.send_message(
        f"🔔 <b>Route Alarm Telegram 连通性测试</b>\n"
        f"🖥️ 主机: <code>{cfg['server'].get('name')}</code>\n"
        f"📦 版本: <code>v{__version__}</code>"
    )
    print("✅ Telegram 测试消息已发送。")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    state_path = resolve_path(config_path.parent, cfg["monitor"]["state_file"])
    store = StateStore(state_path)
    nodes_state = store.data.get("nodes", {})

    if not nodes_state:
        print("暂无历史巡检状态，请先运行: python3 main.py once")
        return 0

    print(f"\n=== 历史基准状态 ({state_path}) ===")
    print(f"{'节点':<12} {'确认线路':<26} {'基准延迟':<10} {'最近延迟':<10} {'最近巡检时间'}")
    print("-" * 82)
    for name, st in nodes_state.items():
        base_rtt = f"{st['baseline_rtt_ms']:.1f}ms" if st.get("baseline_rtt_ms") is not None else "-"
        last_rtt = f"{st['last_rtt_ms']:.1f}ms" if st.get("last_rtt_ms") is not None else "-"
        print(
            f"{name:<12} {st.get('confirmed_route', '-'):<26} {base_rtt:<10} {last_rtt:<10} {st.get('last_checked_at', '-')}"
        )
    return 0


def _install_systemd_service(config_path: Path) -> int:
    if platform.system().lower() != "linux":
        print("❌ systemd 服务仅支持 Linux 系统。")
        return 1

    if hasattr(os, "geteuid") and os.geteuid() != 0:
        print("❌ 安装 systemd 服务需要 root 权限，请使用 sudo 运行。")
        return 1

    work_dir = config_path.parent.resolve()
    main_py = (work_dir / "main.py").resolve()
    if not main_py.exists():
        main_py = Path(sys.argv[0]).resolve()

    unit_content = SYSTEMD_UNIT_TEMPLATE.format(
        work_dir=work_dir,
        python_bin=sys.executable,
        main_py=main_py,
        config_path=config_path,
    )
    unit_path = Path("/etc/systemd/system/route-alarm.service")
    unit_path.write_text(unit_content, encoding="utf-8")

    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "route-alarm.service"], check=True)
    print(f"✅ systemd 服务已安装并启动: {unit_path}")
    print("查看状态: systemctl status route-alarm")
    print("查看日志: journalctl -u route-alarm -f")
    return 0


def cmd_install_service(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    if not config_path.exists():
        print(f"❌ 找不到配置文件 {config_path}，请先运行 python3 main.py setup")
        return 1
    return _install_systemd_service(config_path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="route-alarm",
        description="基于 NextTrace 的中国固定节点路由识别与延迟异常 Telegram 告警工具",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"配置文件路径 (默认: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="交互式快速配置向导")
    p_setup.set_defaults(func=cmd_setup)

    p_install = sub.add_parser("install-nexttrace", help="从 GitHub 自动下载安装 NextTrace")
    p_install.add_argument("--path", default="", help="覆盖安装路径")
    p_install.add_argument("--mirror", default=None, help="可选 GitHub 下载加速镜像前缀")
    p_install.add_argument("--force", action="store_true", help="强制重新下载覆盖")
    p_install.set_defaults(func=cmd_install_nexttrace)

    p_once = sub.add_parser("once", help="单次巡检所有启用的中国固定节点")
    p_once.add_argument("--notify", action="store_true", help="触发异常时推送 Telegram 告警")
    p_once.add_argument("--summary", action="store_true", help="发送本次完整巡检报告到 Telegram")
    p_once.set_defaults(func=cmd_once)

    p_run = sub.add_parser("run", help="持续运行路由与延迟监控守护进程")
    p_run.set_defaults(func=cmd_run)

    p_tg = sub.add_parser("test-tg", help="发送 Telegram 机器人测试消息")
    p_tg.set_defaults(func=cmd_test_tg)

    p_status = sub.add_parser("status", help="查看各中国固定节点的历史基准线路与延迟")
    p_status.set_defaults(func=cmd_status)

    p_svc = sub.add_parser("install-service", help="安装并启动 Linux systemd 后台服务")
    p_svc.set_defaults(func=cmd_install_service)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
