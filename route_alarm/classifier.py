"""Automatic Chinese & international route classifier (CN2, 9929, 4837, CMIN2, CMI, Softbank, etc.)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Sequence

from .nexttrace_runner import HopInfo, TraceResult

# 国际/海外常见中转运营商特征 (ASN + rDNS/ISP 关键字)
TRANSIT_RULES: List[Dict[str, Any]] = [
    {
        "label": "Softbank",
        "asns": {"AS17676"},
        "keywords": ("bbtec.net", "softbank", "软银"),
    },
    {
        "label": "IIJ",
        "asns": {"AS2497"},
        "keywords": ("iij.ad.jp", "iij.net", "internet initiative japan"),
    },
    {
        "label": "NTT",
        "asns": {"AS2914"},
        "keywords": ("ntt.net", "gin.ntt.net", "ntt communications"),
    },
    {
        "label": "KDDI",
        "asns": {"AS2516"},
        "keywords": ("kddi.ne.jp", "kddnet.ad.jp", "kddi"),
    },
    {
        "label": "PCCW",
        "asns": {"AS3491"},
        "keywords": ("pccwbtn.net", "pccwglobal", "pccw"),
    },
    {
        "label": "Telia/Arelion",
        "asns": {"AS1299"},
        "keywords": ("twelve99.net", "telia.net", "arelion"),
    },
    {
        "label": "Cogent",
        "asns": {"AS174"},
        "keywords": ("cogentco.com", "cogent"),
    },
    {
        "label": "GTT",
        "asns": {"AS3257"},
        "keywords": ("gtt.net", "tinet.net"),
    },
    {
        "label": "Lumen/Level3",
        "asns": {"AS3356"},
        "keywords": ("level3.net", "lumen", "centurylink"),
    },
    {
        "label": "HE",
        "asns": {"AS6939"},
        "keywords": ("he.net", "hurricane electric"),
    },
    {
        "label": "TATA",
        "asns": {"AS6453"},
        "keywords": ("tata", "vsnl"),
    },
    {
        "label": "Telstra",
        "asns": {"AS4637"},
        "keywords": ("telstraglobal", "telstra"),
    },
    {
        "label": "RETN",
        "asns": {"AS9002"},
        "keywords": ("retn.net", "retn"),
    },
    {
        "label": "Zayo",
        "asns": {"AS6461"},
        "keywords": ("zayo.com", "zayo"),
    },
    {
        "label": "Singtel",
        "asns": {"AS7473"},
        "keywords": ("singtel",),
    },
    {
        "label": "HKT",
        "asns": {"AS4760"},
        "keywords": ("hkt",),
    },
    {
        "label": "CUG",
        "asns": {"AS10099"},
        "keywords": ("chinaunicomglobal", "cug"),
    },
]


@dataclass
class RouteClassification:
    """Structured route classification result."""

    label: str
    domestic_line: str
    transits: List[str] = field(default_factory=list)
    as_path: List[str] = field(default_factory=list)
    key_hops: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _hop_text(hop: HopInfo) -> str:
    return " ".join(
        filter(None, [hop.hostname, hop.isp, hop.owner, hop.whois])
    ).lower()


def _detect_transits(hops: Sequence[HopInfo]) -> List[str]:
    found: List[str] = []
    for hop in hops:
        if hop.ip == "*":
            continue
        text = _hop_text(hop)
        for rule in TRANSIT_RULES:
            if hop.asn in rule["asns"] or any(kw in text for kw in rule["keywords"]):
                label = rule["label"]
                if label not in found:
                    found.append(label)
                break
    return found


def _detect_domestic_line(hops: Sequence[HopInfo]) -> str:
    has_59_43 = False
    has_as4809 = False
    has_ctg = False
    has_202_97 = False
    has_as4134 = False

    has_9929 = False
    has_4837 = False

    has_cmin2 = False
    has_cmi = False
    has_cmnet = False

    has_cernet = False
    has_cstnet = False
    has_cbn = False

    for hop in hops:
        if hop.ip == "*":
            continue
        ip = hop.ip
        asn = hop.asn
        text = _hop_text(hop)

        # 电信系
        if ip.startswith("59.43."):
            has_59_43 = True
        if asn == "AS4809" or "cn2" in text:
            has_as4809 = True
        if asn == "AS23764" or "ctgnet" in text:
            has_ctg = True
        if ip.startswith("202.97."):
            has_202_97 = True
        if asn == "AS4134" or "chinanet" in text:
            has_as4134 = True

        # 联通系
        if (
            asn == "AS9929"
            or ip.startswith("218.105.")
            or ip.startswith("210.51.")
            or "cuii" in text
        ):
            has_9929 = True
        if asn == "AS4837" or ip.startswith("219.158."):
            has_4837 = True

        # 移动系
        if asn == "AS58807" or "cmin2" in text:
            has_cmin2 = True
        if (
            asn == "AS58453"
            or ip.startswith("223.118.")
            or ip.startswith("223.119.")
            or ip.startswith("223.120.")
            or ip.startswith("223.121.")
        ):
            has_cmi = True
        if asn == "AS9808" or ip.startswith("221.176.") or ip.startswith("221.183."):
            has_cmnet = True

        # 其他国内骨干
        if asn == "AS4538":
            has_cernet = True
        if asn == "AS7497":
            has_cstnet = True
        if asn == "AS7605":
            has_cbn = True

    # 1. 精品直连优先判定
    if has_59_43 or has_as4809:
        if has_202_97:
            return "CN2 GT"
        if has_ctg:
            return "CN2 GIA (CTGNet)"
        return "CN2 GIA"

    if has_ctg:
        if has_202_97:
            return "CTGNet -> 电信 163"
        return "CN2 GIA (CTGNet)"

    if has_9929:
        return "联通 9929"

    if has_cmin2:
        return "移动 CMIN2"

    # 2. 普通三网骨干判定
    if has_202_97 or has_as4134:
        return "电信 163"

    if has_4837:
        return "联通 4837"

    if has_cmi:
        return "移动 CMI"

    if has_cmnet:
        return "移动 CMNET"

    if has_cernet:
        return "教育网 CERNET"
    if has_cstnet:
        return "科技网 CSTNET"
    if has_cbn:
        return "广电 CBN"

    return ""


def _extract_as_path(hops: Sequence[HopInfo]) -> List[str]:
    as_path: List[str] = []
    for hop in hops:
        if hop.asn and (not as_path or as_path[-1] != hop.asn):
            as_path.append(hop.asn)
    return as_path


def _extract_key_hops(hops: Sequence[HopInfo], limit: int = 8) -> List[Dict[str, Any]]:
    """Select key hops (ASN transitions + first/last responding hops) for concise alerts."""
    valid = [h for h in hops if h.ip != "*"]
    if not valid:
        return []

    selected: List[HopInfo] = []
    seen_ttls = set()
    last_asn = None

    for idx, hop in enumerate(valid):
        is_edge = idx == 0 or idx == len(valid) - 1
        is_asn_change = bool(hop.asn and hop.asn != last_asn)
        is_cn_backbone = hop.ip.startswith(
            ("59.43.", "202.97.", "218.105.", "210.51.", "219.158.", "223.120.", "221.176.")
        )
        if is_edge or is_asn_change or is_cn_backbone:
            if hop.ttl not in seen_ttls:
                selected.append(hop)
                seen_ttls.add(hop.ttl)
        if hop.asn:
            last_asn = hop.asn

    if len(selected) > limit:
        # 保留首尾 + 中间最关键的跳数
        selected = selected[: limit - 1] + [selected[-1]]

    return [
        {
            "ttl": h.ttl,
            "ip": h.ip,
            "asn": h.asn or "-",
            "rtt_ms": h.rtt_ms,
            "geo": h.geo_display or h.isp or h.hostname or "-",
        }
        for h in selected
    ]


def classify_route(trace: TraceResult) -> RouteClassification:
    """Classify the route from a TraceResult into a readable label and metadata."""
    if not trace.success or not trace.hops:
        return RouteClassification(
            label="探测失败",
            domestic_line="",
            transits=[],
            as_path=[],
            key_hops=[],
        )

    domestic = _detect_domestic_line(trace.hops)
    transits = _detect_transits(trace.hops)
    as_path = _extract_as_path(trace.hops)
    key_hops = _extract_key_hops(trace.hops)

    # 针对 CUG (AS10099)：如果是联通 9929，CUG 是其标准海外入口，无需冗余写成 "CUG -> 联通 9929"
    cleaned_transits = [
        t for t in transits if not (t == "CUG" and domestic == "联通 9929")
    ]

    if cleaned_transits and domestic:
        # 最多展示前两个主要国际中转，防止标签过长
        transit_str = " + ".join(cleaned_transits[:2])
        label = f"{transit_str} -> {domestic}"
    elif domestic:
        label = domestic
    elif cleaned_transits:
        label = " + ".join(cleaned_transits[:2])
    elif as_path:
        label = f"未知线路 ({' -> '.join(as_path[:3])})"
    else:
        label = "未知线路"

    return RouteClassification(
        label=label,
        domestic_line=domestic,
        transits=cleaned_transits,
        as_path=as_path,
        key_hops=key_hops,
    )
