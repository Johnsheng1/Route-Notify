"""CLI entrypoint, Province->City node selector, and one-click/interactive setup wizard."""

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
from .nodes_catalog import (
    find_province,
    list_provinces,
    load_catalog,
    normalize_carriers,
    select_nodes,
    sync_catalog_from_zstatic,
)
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


def _interactive_select_province_city_nodes() -> List[Dict[str, Any]]:
    """Interactive 2-level Province -> City selector using Zstatic CDN catalog."""
    catalog = load_catalog()
    provinces = list_provinces(catalog)

    print("\n--- Zstatic CDN 中国节点目录（按省 -> 市分级）---")
    # 每行显示 4 个省，附带市级节点数
    for idx in range(0, len(provinces), 4):
        chunk = provinces[idx : idx + 4]
        row = "  ".join(
            f"{idx + offset + 1:>2}) {p['province']}({len(p.get('cities', {}))}市)"
            for offset, p in enumerate(chunk)
        )
        print(f"  {row}")

    carrier_raw = _prompt(
        "\n选择需要监控的运营商 (逗号分隔: 电信,联通,移动)",
        "电信,联通,移动",
    )
    carriers = normalize_carriers([carrier_raw])

    selected_nodes: List[Dict[str, Any]] = []
    seen_hosts = set()

    while True:
        prov_input = _prompt(
            "\n请输入省份编号或名称 (支持多个逗号分隔，如 15,28,30 或 广东,北京,上海；直接回车结束选择)",
            "",
        )
        if not prov_input:
            if selected_nodes:
                break
            print("⚠️ 尚未选择任何节点，默认使用 北京/上海/广东 省级节点。")
            return select_nodes(provinces=["北京", "上海", "广东"], carriers=carriers, level="province", catalog=catalog)

        chosen_provinces: List[Dict[str, Any]] = []
        for token in prov_input.replace("，", ",").split(","):
            tok = token.strip()
            if not tok:
                continue
            if tok.isdigit():
                num = int(tok)
                if 1 <= num <= len(provinces):
                    chosen_provinces.append(provinces[num - 1])
            else:
                p_obj = find_province(tok, catalog)
                if p_obj:
                    chosen_provinces.append(p_obj)
                else:
                    print(f"⚠️ 未找到省份: {tok}")

        if not chosen_provinces:
            print("⚠️ 未匹配到有效省份，请重新输入。")
            continue

        for p_obj in chosen_provinces:
            prov_name = p_obj["province"]
            cities_map = p_obj.get("cities") or {}
            city_names = sorted(cities_map.keys())
            print(f"\n[{prov_name}] 可选层级:")
            print("  1) 仅省级节点 (推荐，三网齐全)")
            if city_names:
                print(f"  2) 展开市级节点 (共 {len(city_names)} 个城市)")
                print("  3) 省级 + 指定市级节点")
            lvl_choice = _prompt(f"选择 [{prov_name}] 节点层级", "1")

            if lvl_choice in ("1", "3") or not city_names:
                for n in select_nodes(
                    provinces=[prov_name], carriers=carriers, level="province", catalog=catalog
                ):
                    if n["host"] not in seen_hosts:
                        seen_hosts.add(n["host"])
                        selected_nodes.append(n)

            if lvl_choice in ("2", "3") and city_names:
                print(f"\n[{prov_name}] 下辖市级节点:")
                for c_idx in range(0, len(city_names), 4):
                    c_chunk = city_names[c_idx : c_idx + 4]
                    c_row = "  ".join(
                        f"{c_idx + off + 1:>2}) {cn}({'/'.join(v['carrier'] for v in cities_map[cn].values())})"
                        for off, cn in enumerate(c_chunk)
                    )
                    print(f"  {c_row}")
                city_input = _prompt(
                    f"输入 [{prov_name}] 城市编号或名称 (逗号分隔，输入 all 选全部)",
                    "1",
                )
                if city_input.lower() == "all":
                    picked_cities = city_names
                else:
                    picked_cities = []
                    for tok in city_input.replace("，", ",").split(","):
                        t = tok.strip()
                        if not t:
                            continue
                        if t.isdigit():
                            c_num = int(t)
                            if 1 <= c_num <= len(city_names):
                                picked_cities.append(city_names[c_num - 1])
                        elif t in cities_map:
                            picked_cities.append(t)
                if picked_cities:
                    for n in select_nodes(
                        provinces=[prov_name],
                        cities=picked_cities,
                        carriers=carriers,
                        level="city",
                        catalog=catalog,
                    ):
                        if n["host"] not in seen_hosts:
                            seen_hosts.add(n["host"])
                            selected_nodes.append(n)

        print(f"当前已累计选择 {len(selected_nodes)} 个探测节点。")
        if not _prompt_bool("是否继续添加其他省份节点", False):
            break

    return selected_nodes


def _is_non_interactive_setup(args: argparse.Namespace) -> bool:
    if getattr(args, "non_interactive", False):
        return True
    # 如果用户通过命令行直接传了 tg-token 和 tg-chat-id，自动进入一键非交互模式
    if getattr(args, "tg_token", "") and getattr(args, "tg_chat_id", ""):
        return True
    return False


def cmd_setup(args: argparse.Namespace) -> int:
    """Interactive or non-interactive one-click configuration wizard for VPS deployment."""
    config_path = Path(args.config).resolve()
    if config_path.exists():
        cfg = load_config(config_path)
    else:
        cfg = get_default_config()

    non_interactive = _is_non_interactive_setup(args)

    if getattr(args, "sync_nodes", False):
        try:
            synced = sync_catalog_from_zstatic()
            print(f"[nodes] 已从 Zstatic CDN 同步最新目录 (更新时间: {synced.get('updated_at', '-')})")
        except Exception as exc:
            print(f"[nodes] 同步失败，将继续使用内置目录: {exc}")

    if non_interactive:
        print("=== Route Alarm 一键自动配置模式 ===")
        cfg["server"]["name"] = args.name or cfg["server"].get("name") or platform.node()
        cfg["server"]["public_ip"] = (
            args.ip if args.ip is not None else (cfg["server"].get("public_ip") or detect_public_ip())
        )

        if args.tg_token:
            cfg["telegram"]["bot_token"] = args.tg_token
            cfg["telegram"]["enabled"] = True
        if args.tg_chat_id:
            cfg["telegram"]["chat_id"] = str(args.tg_chat_id)
        if args.tg_thread_id is not None:
            cfg["telegram"]["message_thread_id"] = args.tg_thread_id
        if args.tg_api_base:
            cfg["telegram"]["api_base_url"] = args.tg_api_base

        if args.interval is not None:
            cfg["monitor"]["interval_sec"] = max(15, int(args.interval))
        if args.protocol:
            cfg["nexttrace"]["protocol"] = args.protocol.lower()
        if args.mirror is not None:
            cfg["nexttrace"]["github_mirror"] = args.mirror
        if args.nexttrace_path:
            cfg["nexttrace"]["binary_path"] = args.nexttrace_path
        if args.spike_ratio is not None:
            cfg["alert"]["latency_spike_ratio"] = float(args.spike_ratio)
        if args.spike_abs is not None:
            cfg["alert"]["latency_spike_abs_ms"] = float(args.spike_abs)
        if args.hard_limit is not None:
            cfg["alert"]["latency_hard_limit_ms"] = float(args.hard_limit)

        # 按省->市参数生成节点列表
        if args.provinces or args.cities or args.level != "auto":
            nodes = select_nodes(
                provinces=[args.provinces] if args.provinces else None,
                cities=[args.cities] if args.cities else None,
                carriers=[args.carriers] if args.carriers else None,
                level=args.level,
            )
            if not nodes:
                print("❌ 未根据指定的 --provinces/--cities/--carriers 匹配到任何中国节点，请检查拼写。")
                return 1
            cfg["nodes"] = nodes
        elif not config_path.exists():
            # 首次非交互部署默认使用北/上/广三网省级 9 节点
            cfg["nodes"] = select_nodes(
                provinces=["北京", "上海", "广东"],
                carriers=[args.carriers] if args.carriers else None,
                level="province",
            )

        bin_path = cfg["nexttrace"]["binary_path"]
        if platform.system().lower() == "windows" and bin_path.startswith("/"):
            bin_path = str(config_path.parent / "bin" / "nexttrace.exe")
            cfg["nexttrace"]["binary_path"] = bin_path

        save_config(cfg, config_path)
        print(f"✅ 配置已写入: {config_path} (主机: {cfg['server']['name']}, 节点数: {len(cfg['nodes'])})")

        if not get_nexttrace_version(bin_path):
            try:
                install_nexttrace(
                    target_path=bin_path,
                    repo=cfg["nexttrace"].get("github_repo", "nxtrace/NTrace-core"),
                    github_mirror=cfg["nexttrace"].get("github_mirror", ""),
                    force=True,
                )
            except Exception as exc:
                print(f"⚠️ NextTrace 自动下载失败: {exc}")
        else:
            print(f"✅ 已检测到 NextTrace: {get_nexttrace_version(bin_path)}")

        if args.test_tg and cfg["telegram"].get("enabled") and cfg["telegram"].get("bot_token"):
            try:
                TelegramNotifier(cfg["telegram"]).send_message(
                    f"✅ <b>Route Alarm 一键部署成功</b>\n"
                    f"🖥️ 主机: <code>{cfg['server']['name']}</code>\n"
                    f"📡 已启用中国节点: <b>{len(cfg['nodes'])}</b> 个"
                )
                print("✅ Telegram 测试消息已发送。")
            except Exception as exc:
                print(f"⚠️ Telegram 测试发送失败: {exc}")

        if args.install_service:
            return _install_systemd_service(config_path)
        return 0

    # --- 交互式配置向导 ---
    print("\n=== Route Alarm 快速配置向导 (Zstatic CDN 省->市分级节点) ===\n")

    default_name = args.name or cfg["server"].get("name") or platform.node()
    cfg["server"]["name"] = _prompt("1. VPS 节点名称 (显示在 Telegram 告警中)", default_name)
    detected_ip = args.ip or cfg["server"].get("public_ip") or detect_public_ip()
    cfg["server"]["public_ip"] = _prompt("2. VPS 公网 IP (留空自动获取)", detected_ip)

    print("\n--- Telegram 机器人配置 ---")
    cfg["telegram"]["enabled"] = _prompt_bool("启用 Telegram 全局告警", True)
    if cfg["telegram"]["enabled"]:
        cfg["telegram"]["bot_token"] = _prompt(
            "Telegram Bot Token (从 @BotFather 获取)",
            args.tg_token or cfg["telegram"].get("bot_token", ""),
        )
        cfg["telegram"]["chat_id"] = _prompt(
            "Telegram Chat ID (个人/群组/频道 ID)",
            str(args.tg_chat_id or cfg["telegram"].get("chat_id", "")),
        )
        thread_default = (
            str(args.tg_thread_id)
            if args.tg_thread_id is not None
            else str(cfg["telegram"].get("message_thread_id") or "")
        )
        thread_raw = _prompt("Telegram 话题 Thread ID (普通私聊/群组直接回车跳过)", thread_default)
        cfg["telegram"]["message_thread_id"] = int(thread_raw) if thread_raw.isdigit() else None

    print("\n--- 探测与告警参数 ---")
    interval_default = str(args.interval or cfg["monitor"].get("interval_sec", 300))
    cfg["monitor"]["interval_sec"] = max(15, int(_prompt("巡检间隔秒数 (建议 180~600)", interval_default)))

    proto_default = str(args.protocol or cfg["nexttrace"].get("protocol", "icmp"))
    proto = _prompt("NextTrace 探测协议 (icmp / tcp / udp)", proto_default).lower()
    if proto in ("icmp", "tcp", "udp"):
        cfg["nexttrace"]["protocol"] = proto

    cfg["alert"]["latency_spike_ratio"] = float(
        _prompt("延迟剧增倍率阈值 (例如 1.5 表示比基准高 50%)", str(cfg["alert"].get("latency_spike_ratio", 1.5)))
    )
    cfg["alert"]["latency_spike_abs_ms"] = float(
        _prompt("延迟剧增最小增量 ms (避免低延迟抖动误报)", str(cfg["alert"].get("latency_spike_abs_ms", 40.0)))
    )
    cfg["alert"]["latency_hard_limit_ms"] = float(
        _prompt("延迟绝对硬阈值 ms (超过即触发告警)", str(cfg["alert"].get("latency_hard_limit_ms", 300.0)))
    )

    print("\n--- 中国固定节点选择 (数据源自 zstaticcdn.com) ---")
    print("  1) 经典北/上/广三网 9 节点 (省级) [推荐]")
    print("  2) 按 省 -> 市 分级自定义选择 (31 省 / 208 城市)")
    print("  3) 精简三网 3 节点 (上海电信 / 上海联通 / 广东移动)")
    print("  4) 保持当前配置中的节点不变")
    choice = _prompt("请选择节点方案", "1")
    if choice == "1":
        cfg["nodes"] = select_nodes(provinces=["北京", "上海", "广东"], level="province")
    elif choice == "2":
        cfg["nodes"] = _interactive_select_province_city_nodes()
    elif choice == "3":
        keep_hosts = {"sh-ct-v4.ip.zstaticcdn.com", "sh-cu-v4.ip.zstaticcdn.com", "gd-cm-v4.ip.zstaticcdn.com"}
        cfg["nodes"] = [
            n
            for n in select_nodes(provinces=["上海", "广东"], level="province")
            if n["host"] in keep_hosts
        ]

    print("\n--- NextTrace 安装检查 ---")
    bin_path = args.nexttrace_path or cfg["nexttrace"].get("binary_path", "/usr/local/bin/nexttrace")
    if platform.system().lower() == "windows" and bin_path.startswith("/"):
        bin_path = str(config_path.parent / "bin" / "nexttrace.exe")
    bin_path = _prompt("NextTrace 安装路径", bin_path)
    cfg["nexttrace"]["binary_path"] = bin_path

    save_config(cfg, config_path)
    print(f"\n✅ 配置已保存到: {config_path} (共 {len(cfg['nodes'])} 个中国节点)")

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

    if cfg["telegram"].get("enabled") and cfg["telegram"].get("bot_token"):
        if _prompt_bool("是否发送一条 Telegram 测试消息验证通知", True):
            try:
                TelegramNotifier(cfg["telegram"]).send_message(
                    f"✅ <b>Route Alarm 配置测试成功</b>\n"
                    f"🖥️ 主机: <code>{cfg['server']['name']}</code>\n"
                    f"📡 已启用中国固定节点: <b>{sum(1 for n in cfg['nodes'] if n.get('enabled', True))}</b> 个"
                )
                print("✅ Telegram 测试消息发送成功！")
            except Exception as exc:
                print(f"❌ Telegram 测试失败: {exc}")

    if platform.system().lower() == "linux":
        if args.install_service or _prompt_bool("是否立即安装并启动 systemd 后台常驻服务 (需要 root 权限)", True):
            return _install_systemd_service(config_path)

    print("\n下一步命令:")
    print(f"  单次探测测试: python3 main.py --config {config_path} once")
    print(f"  前台持续运行: python3 main.py --config {config_path} run")
    return 0


def cmd_nodes(args: argparse.Namespace) -> int:
    """List or sync Zstatic CDN Province -> City nodes."""
    if args.sync:
        cat = sync_catalog_from_zstatic()
        print(f"✅ 已从 Zstatic CDN 同步最新节点目录 (UpdatedAt: {cat.get('updated_at', '-')})")
    else:
        cat = load_catalog()

    if args.province:
        p_obj = find_province(args.province, cat)
        if not p_obj:
            print(f"❌ 未找到省份: {args.province}")
            return 1
        print(f"\n=== {p_obj['province']} 省级节点 ===")
        for ck, info in (p_obj.get("province_nodes") or {}).items():
            print(f"  [{info['carrier']}] {info['endpoint']}")
        cities = p_obj.get("cities") or {}
        print(f"\n=== {p_obj['province']} 市级节点 (共 {len(cities)} 个城市) ===")
        for city_name in sorted(cities.keys()):
            endpoints = ", ".join(f"{v['carrier']}:{v['endpoint']}" for v in cities[city_name].values())
            print(f"  • {city_name}: {endpoints}")
        return 0

    provinces = list_provinces(cat)
    print(f"\n=== Zstatic CDN 全国省份目录 (共 {len(provinces)} 省, 更新于 {cat.get('updated_at', '-')}) ===")
    for idx, p in enumerate(provinces, start=1):
        cities = p.get("cities") or {}
        sample_cities = "、".join(sorted(cities.keys())[:6])
        more = "..." if len(cities) > 6 else ""
        print(f"  {idx:>2}. {p['province']:<4} | 市级节点: {len(cities):>2} 个 ({sample_cities}{more})")
    print("\n提示: 运行 `python3 main.py nodes --province 广东` 查看该省全部市级节点。")
    return 0


def cmd_install_nexttrace(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path) if config_path.exists() else get_default_config()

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
    print(f"{'节点':<16} {'运营商':<6} {'线路识别':<26} {'延迟(ms)':<10} {'丢包':<6} {'状态'}")
    print("-" * 80)
    for trace, cls in results:
        rtt_str = f"{trace.final_rtt_ms:.1f}" if trace.final_rtt_ms is not None else "-"
        status = "OK" if trace.success else f"ERR: {trace.error[:24]}"
        print(
            f"{trace.node_name:<16} {trace.carrier:<6} {cls.label:<26} {rtt_str:<10} {trace.final_loss_pct:>4.0f}%  {status}"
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
    print(f"{'节点':<16} {'确认线路':<26} {'基准延迟':<10} {'最近延迟':<10} {'最近巡检时间'}")
    print("-" * 86)
    for name, st in nodes_state.items():
        base_rtt = f"{st['baseline_rtt_ms']:.1f}ms" if st.get("baseline_rtt_ms") is not None else "-"
        last_rtt = f"{st['last_rtt_ms']:.1f}ms" if st.get("last_rtt_ms") is not None else "-"
        print(
            f"{name:<16} {st.get('confirmed_route', '-'):<26} {base_rtt:<10} {last_rtt:<10} {st.get('last_checked_at', '-')}"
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
        description="基于 NextTrace 与 Zstatic CDN 省市节点的中国路由识别与延迟异常 Telegram 告警工具",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"配置文件路径 (默认: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="交互式或带参一键快速配置向导")
    p_setup.add_argument("--non-interactive", action="store_true", help="非交互一键模式")
    p_setup.add_argument("--name", default="", help="VPS 主机别名")
    p_setup.add_argument("--ip", default=None, help="VPS 公网 IP")
    p_setup.add_argument("--tg-token", default="", help="Telegram Bot Token")
    p_setup.add_argument("--tg-chat-id", default="", help="Telegram Chat ID")
    p_setup.add_argument("--tg-thread-id", type=int, default=None, help="Telegram 话题 Thread ID")
    p_setup.add_argument("--tg-api-base", default="", help="自定义 Telegram API 反代地址")
    p_setup.add_argument("--provinces", default="", help="省份列表，逗号分隔 (如: 北京,上海,广东)")
    p_setup.add_argument("--cities", default="", help="城市列表，逗号分隔 (如: 深圳,广州,杭州)")
    p_setup.add_argument("--carriers", default="", help="运营商过滤 (如: 电信,联通,移动 或 ct,cu,cm)")
    p_setup.add_argument(
        "--level",
        choices=["auto", "province", "city", "both"],
        default="auto",
        help="节点层级: auto / province / city / both",
    )
    p_setup.add_argument("--interval", type=int, default=None, help="巡检间隔秒数")
    p_setup.add_argument("--protocol", choices=["icmp", "tcp", "udp"], default=None, help="探测协议")
    p_setup.add_argument("--spike-ratio", type=float, default=None, help="延迟剧增倍率阈值")
    p_setup.add_argument("--spike-abs", type=float, default=None, help="延迟剧增最小增量 ms")
    p_setup.add_argument("--hard-limit", type=float, default=None, help="延迟绝对硬阈值 ms")
    p_setup.add_argument("--mirror", default=None, help="GitHub 下载加速镜像前缀")
    p_setup.add_argument("--nexttrace-path", default="", help="NextTrace 安装路径")
    p_setup.add_argument("--sync-nodes", action="store_true", help="配置前在线同步 Zstatic CDN 最新节点")
    p_setup.add_argument("--test-tg", action="store_true", help="配置后立即发送 Telegram 测试消息")
    p_setup.add_argument("--install-service", action="store_true", help="自动安装并启动 systemd 后台服务")
    p_setup.set_defaults(func=cmd_setup)

    p_nodes = sub.add_parser("nodes", help="查看或同步 Zstatic CDN 省->市分级节点目录")
    p_nodes.add_argument("--province", default="", help="查看指定省份的省级与全部市级节点")
    p_nodes.add_argument("--sync", action="store_true", help="从 zstaticcdn.com 在线同步最新节点目录")
    p_nodes.set_defaults(func=cmd_nodes)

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
