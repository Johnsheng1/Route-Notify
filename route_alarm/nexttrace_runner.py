"""Execute NextTrace and parse structured hop/latency results."""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class HopInfo:
    """Normalized representation of a single traceroute hop."""

    ttl: int
    ip: str = "*"
    hostname: str = ""
    rtt_ms: Optional[float] = None
    rtts_ms: List[float] = field(default_factory=list)
    loss_pct: float = 0.0
    asn: str = ""
    isp: str = ""
    owner: str = ""
    country: str = ""
    province: str = ""
    city: str = ""
    whois: str = ""

    @property
    def geo_display(self) -> str:
        parts = [p for p in (self.country, self.province, self.city) if p]
        return " ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TraceResult:
    """Result of probing a single target node with NextTrace."""

    node_name: str
    host: str
    carrier: str = ""
    region: str = ""
    target_ip: str = ""
    success: bool = False
    error: str = ""
    hops: List[HopInfo] = field(default_factory=list)
    final_rtt_ms: Optional[float] = None
    final_loss_pct: float = 0.0
    reached_destination: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_name": self.node_name,
            "host": self.host,
            "carrier": self.carrier,
            "region": self.region,
            "target_ip": self.target_ip,
            "success": self.success,
            "error": self.error,
            "final_rtt_ms": self.final_rtt_ms,
            "final_loss_pct": self.final_loss_pct,
            "reached_destination": self.reached_destination,
            "hops": [h.to_dict() for h in self.hops],
        }


def _normalize_asn(raw_asn: Any) -> str:
    if raw_asn is None:
        return ""
    text = str(raw_asn).strip().upper()
    if not text or text in ("0", "-", "NONE", "NULL"):
        return ""
    if text.startswith("AS"):
        digits = re.sub(r"[^0-9]", "", text)
        return f"AS{digits}" if digits else ""
    digits = re.sub(r"[^0-9]", "", text)
    return f"AS{digits}" if digits else ""


def _parse_rtt_ms(raw_rtt: Any) -> Optional[float]:
    """Parse RTT value from NextTrace JSON (supports Go time.Duration ns, ms float, or string)."""
    if raw_rtt is None:
        return None
    if isinstance(raw_rtt, (int, float)):
        val = float(raw_rtt)
        if val <= 0:
            return None
        # Go time.Duration serializes as nanoseconds (1ms = 1_000_000ns)
        if val > 10000.0:
            return round(val / 1_000_000.0, 2)
        return round(val, 2)
    if isinstance(raw_rtt, str):
        s = raw_rtt.strip().lower()
        match = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*(ns|us|µs|ms|s)?$", s)
        if not match:
            return None
        num = float(match.group(1))
        unit = match.group(2) or "ms"
        if unit == "ns":
            return round(num / 1_000_000.0, 2)
        if unit in ("us", "µs"):
            return round(num / 1_000.0, 2)
        if unit == "s":
            return round(num * 1000.0, 2)
        return round(num, 2)
    return None


def _extract_ip(address_field: Any) -> str:
    if isinstance(address_field, dict):
        return str(address_field.get("IP") or address_field.get("ip") or "").strip()
    if isinstance(address_field, str):
        return address_field.strip()
    return ""


def _extract_json_blob(stdout: str) -> Dict[str, Any]:
    """Extract JSON object from NextTrace stdout, tolerating leading/trailing log lines."""
    text = stdout.strip()
    if not text:
        raise ValueError("NextTrace 输出为空")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"无法从 NextTrace 输出解析 JSON: {text[:200]}")


def parse_nexttrace_json(
    payload: Dict[str, Any],
    node_name: str,
    host: str,
    carrier: str = "",
    region: str = "",
) -> TraceResult:
    """Parse NextTrace --json payload into a normalized TraceResult."""
    raw_hops = payload.get("Hops") or payload.get("hops") or []
    hops: List[HopInfo] = []

    for idx, hop_entry in enumerate(raw_hops, start=1):
        attempts: List[Dict[str, Any]]
        if isinstance(hop_entry, list):
            attempts = [a for a in hop_entry if isinstance(a, dict)]
        elif isinstance(hop_entry, dict):
            attempts = [hop_entry]
        else:
            continue

        if not attempts:
            hops.append(HopInfo(ttl=idx, ip="*", loss_pct=100.0))
            continue

        rtts: List[float] = []
        success_attempts: List[Dict[str, Any]] = []
        ttl = idx
        for att in attempts:
            if att.get("TTL") or att.get("ttl"):
                ttl = int(att.get("TTL") or att.get("ttl"))
            is_ok = att.get("Success", att.get("success", False))
            ip_val = _extract_ip(att.get("Address") or att.get("address") or att.get("IP") or att.get("ip"))
            if is_ok and ip_val and ip_val != "*":
                success_attempts.append(att)
                rtt_ms = _parse_rtt_ms(att.get("RTT") if "RTT" in att else att.get("rtt"))
                if rtt_ms is not None:
                    rtts.append(rtt_ms)

        total_probes = len(attempts)
        loss_pct = round(((total_probes - len(success_attempts)) / total_probes) * 100.0, 1)

        if not success_attempts:
            hops.append(HopInfo(ttl=ttl, ip="*", loss_pct=100.0))
            continue

        # 选择出现最多的 IP 作为该跳主 IP
        ip_counts: Dict[str, int] = {}
        for att in success_attempts:
            ip_val = _extract_ip(att.get("Address") or att.get("address") or att.get("IP") or att.get("ip"))
            ip_counts[ip_val] = ip_counts.get(ip_val, 0) + 1
        primary_ip = max(ip_counts.items(), key=lambda x: x[1])[0]

        rep = next(
            (
                att
                for att in success_attempts
                if _extract_ip(att.get("Address") or att.get("address") or att.get("IP") or att.get("ip"))
                == primary_ip
            ),
            success_attempts[0],
        )

        geo = rep.get("Geo") or rep.get("geo") or {}
        if not isinstance(geo, dict):
            geo = {}

        asn = _normalize_asn(
            geo.get("asnumber")
            or geo.get("ASNumber")
            or geo.get("asn")
            or rep.get("ASN")
        )
        hostname = str(rep.get("Hostname") or rep.get("hostname") or "").strip()
        isp = str(geo.get("isp") or geo.get("ISP") or "").strip()
        owner = str(geo.get("owner") or geo.get("Owner") or "").strip()
        country = str(geo.get("country") or geo.get("Country") or "").strip()
        province = str(geo.get("prov") or geo.get("Prov") or geo.get("province") or "").strip()
        city = str(geo.get("city") or geo.get("City") or "").strip()
        whois = str(geo.get("whois") or geo.get("Whois") or "").strip()

        rtt_summary = round(statistics.median(rtts), 2) if rtts else None

        hops.append(
            HopInfo(
                ttl=ttl,
                ip=primary_ip,
                hostname=hostname,
                rtt_ms=rtt_summary,
                rtts_ms=rtts,
                loss_pct=loss_pct,
                asn=asn,
                isp=isp,
                owner=owner,
                country=country,
                province=province,
                city=city,
                whois=whois,
            )
        )

    responding_hops = [h for h in hops if h.ip != "*" and h.rtt_ms is not None]
    final_hop = responding_hops[-1] if responding_hops else None

    target_ip = str(payload.get("TargetIP") or payload.get("target_ip") or "").strip()
    if not target_ip and final_hop:
        target_ip = final_hop.ip

    stop_reason = payload.get("StopReason") or payload.get("stop_reason") or {}
    reached = False
    if isinstance(stop_reason, dict) and str(stop_reason.get("reason", "")).lower() in (
        "destination_reached",
        "reached",
        "target_reached",
    ):
        reached = True
    elif final_hop and target_ip and final_hop.ip == target_ip:
        reached = True

    return TraceResult(
        node_name=node_name,
        host=host,
        carrier=carrier,
        region=region,
        target_ip=target_ip,
        success=bool(responding_hops),
        error="" if responding_hops else "所有跳数均无响应",
        hops=hops,
        final_rtt_ms=final_hop.rtt_ms if final_hop else None,
        final_loss_pct=final_hop.loss_pct if final_hop else 100.0,
        reached_destination=reached,
    )


def resolve_binary(binary_path: str) -> str:
    """Resolve executable path for nexttrace."""
    expanded = os.path.expanduser(binary_path)
    if Path(expanded).is_file():
        return expanded
    found = shutil.which(expanded) or shutil.which("nexttrace")
    if found:
        return found
    raise FileNotFoundError(
        f"未找到 nexttrace 可执行文件 ({binary_path})，请先运行: python3 main.py install-nexttrace"
    )


def build_nexttrace_command(
    host: str,
    nt_config: Dict[str, Any],
    node_port: Optional[int] = None,
) -> List[str]:
    """Build CLI arguments for NextTrace."""
    binary = resolve_binary(nt_config.get("binary_path", "/usr/local/bin/nexttrace"))
    cmd: List[str] = [binary, "--json"]

    protocol = str(nt_config.get("protocol", "icmp")).lower()
    if protocol == "tcp":
        cmd.append("--tcp")
        port = node_port or nt_config.get("port")
        if port:
            cmd.extend(["--port", str(port)])
    elif protocol == "udp":
        cmd.append("--udp")
        port = node_port or nt_config.get("port")
        if port:
            cmd.extend(["--port", str(port)])

    queries = int(nt_config.get("queries", 3))
    max_hops = int(nt_config.get("max_hops", 30))
    cmd.extend(["--queries", str(queries), "--max-hops", str(max_hops)])

    provider = str(nt_config.get("data_provider", "")).strip()
    if provider:
        cmd.extend(["--data-provider", provider])

    language = str(nt_config.get("language", "cn")).strip()
    if language:
        cmd.extend(["--language", language])

    extra_args = nt_config.get("extra_args") or []
    if isinstance(extra_args, list):
        cmd.extend(str(a) for a in extra_args)

    cmd.append(host)
    return cmd


def run_trace(node: Dict[str, Any], nt_config: Dict[str, Any]) -> TraceResult:
    """Run NextTrace against a single configured China node."""
    node_name = str(node["name"])
    host = str(node["host"])
    carrier = str(node.get("carrier", ""))
    region = str(node.get("region", ""))
    timeout_sec = int(nt_config.get("timeout_sec", 45))

    node_port = node.get("port")
    try:
        cmd = build_nexttrace_command(
            host,
            nt_config,
            node_port=int(node_port) if node_port else None,
        )
    except FileNotFoundError as exc:
        return TraceResult(
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
            success=False,
            error=str(exc),
        )

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return TraceResult(
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
            success=False,
            error=f"NextTrace 执行超时 ({timeout_sec}s)",
        )
    except Exception as exc:
        return TraceResult(
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
            success=False,
            error=f"NextTrace 启动失败: {exc}",
        )

    if proc.returncode != 0 and not proc.stdout.strip():
        err_msg = (proc.stderr or "").strip() or f"退出码 {proc.returncode}"
        return TraceResult(
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
            success=False,
            error=f"NextTrace 执行失败: {err_msg[:200]}",
        )

    try:
        payload = _extract_json_blob(proc.stdout)
        return parse_nexttrace_json(
            payload,
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
        )
    except Exception as exc:
        stderr_hint = (proc.stderr or "").strip()[:120]
        detail = f"{exc}" + (f" | stderr: {stderr_hint}" if stderr_hint else "")
        return TraceResult(
            node_name=node_name,
            host=host,
            carrier=carrier,
            region=region,
            success=False,
            error=detail,
        )
