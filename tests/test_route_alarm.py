"""Unit tests for Route Alarm core modules."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from route_alarm.classifier import classify_route
from route_alarm.cli import main as cli_main
from route_alarm.config import get_default_config, load_config, save_config
from route_alarm.detector import RouteAnomalyDetector, StateStore
from route_alarm.nexttrace_runner import HopInfo, TraceResult, parse_nexttrace_json
from route_alarm.nodes_catalog import find_province, list_provinces, load_catalog, select_nodes
from route_alarm.notifier import format_global_alert_message


def _make_trace(
    node_name: str,
    hops: list[HopInfo],
    final_rtt_ms: float | None = 45.0,
    final_loss_pct: float = 0.0,
    success: bool = True,
) -> TraceResult:
    return TraceResult(
        node_name=node_name,
        host="sh-ct-v4.ip.zstaticcdn.com",
        carrier="电信",
        region="华东",
        target_ip=hops[-1].ip if hops else "",
        success=success,
        hops=hops,
        final_rtt_ms=final_rtt_ms,
        final_loss_pct=final_loss_pct,
        reached_destination=success,
    )


class TestNextTraceParsing(unittest.TestCase):
    def test_parse_go_nanosecond_json(self) -> None:
        payload = {
            "Hops": [
                [
                    {
                        "Success": True,
                        "Address": {"IP": "10.0.0.1"},
                        "TTL": 1,
                        "RTT": 1_200_000,  # 1.2 ms
                        "Geo": {"asnumber": "", "country": "RFC1918"},
                    },
                    {
                        "Success": True,
                        "Address": {"IP": "10.0.0.1"},
                        "TTL": 1,
                        "RTT": 1_500_000,  # 1.5 ms
                        "Geo": {"asnumber": "", "country": "RFC1918"},
                    },
                ],
                [
                    {
                        "Success": True,
                        "Address": {"IP": "59.43.130.1"},
                        "TTL": 2,
                        "RTT": 42_500_000,  # 42.5 ms
                        "Geo": {
                            "asnumber": "4809",
                            "country": "中国",
                            "prov": "上海",
                            "city": "上海",
                            "isp": "中国电信",
                        },
                    },
                    {
                        "Success": False,
                        "Address": {"IP": ""},
                        "TTL": 2,
                        "RTT": 0,
                    },
                ],
            ]
        }
        res = parse_nexttrace_json(payload, node_name="上海电信", host="sh-ct-v4.ip.zstaticcdn.com", carrier="电信")
        self.assertTrue(res.success)
        self.assertEqual(len(res.hops), 2)
        self.assertEqual(res.hops[1].asn, "AS4809")
        self.assertAlmostEqual(res.final_rtt_ms or 0.0, 42.5, places=1)
        self.assertAlmostEqual(res.final_loss_pct, 50.0, places=1)


class TestRouteClassifier(unittest.TestCase):
    def test_cn2_gia(self) -> None:
        trace = _make_trace(
            "上海电信",
            [
                HopInfo(ttl=1, ip="59.43.246.1", asn="AS4809", rtt_ms=25.0),
                HopInfo(ttl=2, ip="59.43.130.5", asn="AS4809", rtt_ms=35.0),
            ],
            final_rtt_ms=35.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "CN2 GIA")

    def test_cn2_gt(self) -> None:
        trace = _make_trace(
            "上海电信",
            [
                HopInfo(ttl=1, ip="202.97.50.1", asn="AS4134", rtt_ms=25.0),
                HopInfo(ttl=2, ip="59.43.130.5", asn="AS4809", rtt_ms=48.0),
            ],
            final_rtt_ms=48.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "CN2 GT")

    def test_unicom_9929(self) -> None:
        trace = _make_trace(
            "上海联通",
            [
                HopInfo(ttl=1, ip="203.160.95.1", asn="AS10099", rtt_ms=20.0),
                HopInfo(ttl=2, ip="218.105.2.10", asn="AS9929", rtt_ms=38.0),
            ],
            final_rtt_ms=38.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "联通 9929")

    def test_softbank_to_4837(self) -> None:
        trace = _make_trace(
            "北京联通",
            [
                HopInfo(ttl=1, ip="126.255.1.1", hostname="xe-0-0.bbtec.net", asn="AS17676", rtt_ms=12.0),
                HopInfo(ttl=2, ip="219.158.3.1", asn="AS4837", rtt_ms=52.0),
            ],
            final_rtt_ms=52.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "Softbank -> 联通 4837")

    def test_iij_to_163(self) -> None:
        trace = _make_trace(
            "广州电信",
            [
                HopInfo(ttl=1, ip="210.130.1.1", hostname="core.iij.ad.jp", asn="AS2497", rtt_ms=10.0),
                HopInfo(ttl=2, ip="202.97.12.1", asn="AS4134", rtt_ms=65.0),
            ],
            final_rtt_ms=65.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "IIJ -> 电信 163")

    def test_cmin2(self) -> None:
        trace = _make_trace(
            "广州移动",
            [
                HopInfo(ttl=1, ip="223.120.2.1", asn="AS58807", rtt_ms=32.0),
            ],
            final_rtt_ms=32.0,
        )
        cls = classify_route(trace)
        self.assertEqual(cls.label, "移动 CMIN2")


class TestAnomalyDetectorAndNotifier(unittest.TestCase):
    def test_route_change_debounce_and_latency_spike_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.json")
            alert_cfg = {
                "route_change_enabled": True,
                "route_confirm_count": 2,
                "latency_spike_enabled": True,
                "latency_baseline_window": 10,
                "latency_spike_ratio": 1.5,
                "latency_spike_abs_ms": 40.0,
                "latency_hard_limit_ms": 300.0,
                "loss_threshold_pct": 50.0,
                "cooldown_sec": 60,
                "notify_recovery": True,
            }
            detector = RouteAnomalyDetector(alert_cfg, store)

            gia_hops = [HopInfo(ttl=1, ip="59.43.130.1", asn="AS4809", rtt_ms=40.0)]
            ntt_163_hops = [
                HopInfo(ttl=1, ip="129.250.2.1", asn="AS2914", rtt_ms=80.0),
                HopInfo(ttl=2, ip="202.97.50.1", asn="AS4134", rtt_ms=160.0),
            ]

            # 建立基线 (4次正常 CN2 GIA ~ 40ms)
            for idx in range(4):
                t = _make_trace("上海电信", gia_hops, final_rtt_ms=40.0 + idx)
                ev = detector.evaluate(t, classify_route(t), now_ts=1000.0 + idx * 10)
                self.assertEqual(ev, [])

            # 延迟突然剧增到 150ms（线路仍是 CN2 GIA）-> 触发 latency_spike
            spike_trace = _make_trace("上海电信", gia_hops, final_rtt_ms=150.0)
            ev_spike = detector.evaluate(spike_trace, classify_route(spike_trace), now_ts=1100.0)
            self.assertEqual(len(ev_spike), 1)
            self.assertEqual(ev_spike[0].event_type, "latency_spike")

            # 延迟恢复到 42ms -> 触发 latency_recovered
            rec_trace = _make_trace("上海电信", gia_hops, final_rtt_ms=42.0)
            ev_rec = detector.evaluate(rec_trace, classify_route(rec_trace), now_ts=1200.0)
            self.assertEqual(len(ev_rec), 1)
            self.assertEqual(ev_rec[0].event_type, "latency_recovered")

            # 路由变更第 1 次 (防抖 route_confirm_count=2，暂不报 route_change)
            chg1 = _make_trace("上海电信", ntt_163_hops, final_rtt_ms=55.0)
            ev_chg1 = detector.evaluate(chg1, classify_route(chg1), now_ts=1300.0)
            self.assertFalse(any(e.event_type == "route_change" for e in ev_chg1))

            # 路由变更第 2 次确认 -> 触发 route_change
            chg2 = _make_trace("上海电信", ntt_163_hops, final_rtt_ms=58.0)
            ev_chg2 = detector.evaluate(chg2, classify_route(chg2), now_ts=1400.0)
            self.assertTrue(any(e.event_type == "route_change" for e in ev_chg2))
            rc_event = next(e for e in ev_chg2 if e.event_type == "route_change")
            self.assertEqual(rc_event.old_route, "CN2 GIA")
            self.assertEqual(rc_event.new_route, "NTT -> 电信 163")

            # 验证 Telegram HTML 格式化输出
            msg = format_global_alert_message(
                {"name": "JP-Tokyo-VPS", "public_ip": "1.2.3.4"},
                ev_chg2,
            )
            self.assertIn("JP-Tokyo-VPS", msg)
            self.assertIn("CN2 GIA", msg)
            self.assertIn("NTT -&gt; 电信 163", msg)

    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = get_default_config()
            cfg["server"]["name"] = "Test-VPS"
            save_config(cfg, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded["server"]["name"], "Test-VPS")
            self.assertEqual(len(loaded["nodes"]), 9)


class TestZstaticProvinceCityCatalog(unittest.TestCase):
    def test_catalog_loaded_with_31_provinces(self) -> None:
        cat = load_catalog()
        provinces = list_provinces(cat)
        self.assertEqual(len(provinces), 31)
        gd = find_province("广东省", cat)
        self.assertIsNotNone(gd)
        assert gd is not None
        self.assertIn("深圳", gd["cities"])

    def test_select_nodes_by_province_and_city(self) -> None:
        prov_nodes = select_nodes(provinces=["北京", "广东"], carriers=["电信", "联通"], level="province")
        self.assertEqual(len(prov_nodes), 4)
        self.assertTrue(all(n["level"] == "province" for n in prov_nodes))

        city_nodes = select_nodes(cities=["深圳", "广州"], carriers=["ct", "cu", "cm"], level="city")
        self.assertGreaterEqual(len(city_nodes), 2)
        self.assertTrue(all(n["level"] == "city" for n in city_nodes))
        self.assertTrue(all(n["port"] == 443 for n in city_nodes))

    def test_non_interactive_setup_cli_with_tg_and_province_args(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            fake_bin = Path(tmp) / "fake_nexttrace.exe"
            fake_bin.write_text("dummy", encoding="utf-8")
            rc = cli_main(
                [
                    "--config",
                    str(cfg_path),
                    "setup",
                    "--non-interactive",
                    "--name",
                    "JP-Test",
                    "--ip",
                    "1.2.3.4",
                    "--tg-token",
                    "123:ABC",
                    "--tg-chat-id",
                    "999888",
                    "--provinces",
                    "广东,上海",
                    "--carriers",
                    "电信,联通",
                    "--nexttrace-path",
                    str(fake_bin),
                ]
            )
            self.assertEqual(rc, 0)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded["server"]["name"], "JP-Test")
            self.assertEqual(loaded["telegram"]["bot_token"], "123:ABC")
            self.assertEqual(loaded["telegram"]["chat_id"], "999888")
            self.assertEqual(len(loaded["nodes"]), 4)


if __name__ == "__main__":
    unittest.main()
