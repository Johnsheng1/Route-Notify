"""Hierarchical Province -> City China node catalog sourced from Zstatic CDN."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ZSTATIC_API_URL = "https://www.zstaticcdn.com/api/v1/DescribeAllNodes"
DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "zstatic_nodes.json"

CARRIER_ALIAS_MAP: Dict[str, str] = {
    "telecom": "telecom",
    "ct": "telecom",
    "电信": "telecom",
    "中国电信": "telecom",
    "unicom": "unicom",
    "cu": "unicom",
    "联通": "unicom",
    "中国联通": "unicom",
    "mobile": "mobile",
    "cm": "mobile",
    "移动": "mobile",
    "中国移动": "mobile",
}

CARRIER_CN_LABEL: Dict[str, str] = {
    "telecom": "电信",
    "unicom": "联通",
    "mobile": "移动",
}

CARRIER_ORDER: Tuple[str, ...] = ("telecom", "unicom", "mobile")


def split_endpoint(endpoint: str) -> Tuple[str, int]:
    """Split 'host:port' into (host, port)."""
    ep = str(endpoint).strip()
    if ":" in ep:
        host, port_str = ep.rsplit(":", 1)
        try:
            return host.strip(), int(port_str.strip())
        except ValueError:
            return ep, 80
    return ep, 80


def normalize_carriers(carriers: Optional[Sequence[str]]) -> List[str]:
    """Normalize carrier names (e.g. '电信'/'ct'/'telecom') into canonical codes."""
    if not carriers:
        return list(CARRIER_ORDER)
    result: List[str] = []
    for raw in carriers:
        for part in str(raw).replace("，", ",").split(","):
            key = part.strip().lower()
            if not key:
                continue
            code = CARRIER_ALIAS_MAP.get(key)
            if code and code not in result:
                result.append(code)
    return result or list(CARRIER_ORDER)


def normalize_name_list(items: Optional[Sequence[str]]) -> List[str]:
    """Split comma-separated Chinese/ASCII province or city names."""
    if not items:
        return []
    result: List[str] = []
    for raw in items:
        for part in str(raw).replace("，", ",").split(","):
            name = part.strip()
            # 容错：去掉末尾的“省/市”方便用户输入“广东省”或“深圳市”
            if len(name) > 2 and name.endswith(("省", "市")):
                name = name[:-1]
            if name and name not in result:
                result.append(name)
    return result


def build_catalog_from_api_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Transform Zstatic CDN DescribeAllNodes API payload into Province -> City tree."""
    provinces_map: Dict[str, Dict[str, Any]] = {}

    for item in raw.get("ProvinceNodes", []):
        prov = str(item.get("province", "")).strip()
        if not prov:
            continue
        carriers_out: Dict[str, Dict[str, Any]] = {}
        for ck, ep in (item.get("carriers") or {}).items():
            host, port = split_endpoint(ep)
            carriers_out[ck] = {
                "carrier": CARRIER_CN_LABEL.get(ck, ck),
                "carrier_code": ck,
                "host": host,
                "port": port,
                "endpoint": ep,
            }
        provinces_map[prov] = {
            "province": prov,
            "province_nodes": carriers_out,
            "cities": {},
        }

    for item in raw.get("CityNodes", []):
        prov = str(item.get("province", "")).strip()
        city = str(item.get("city", "")).strip()
        ck = str(item.get("carrier", "")).strip()
        ep = str(item.get("endpoint", "")).strip()
        if not prov or not city or not ck or not ep:
            continue
        host, port = split_endpoint(ep)
        if prov not in provinces_map:
            provinces_map[prov] = {"province": prov, "province_nodes": {}, "cities": {}}
        city_entry = provinces_map[prov]["cities"].setdefault(city, {})
        city_entry[ck] = {
            "carrier": CARRIER_CN_LABEL.get(ck, ck),
            "carrier_code": ck,
            "host": host,
            "port": port,
            "endpoint": ep,
        }

    return {
        "source": ZSTATIC_API_URL,
        "updated_at": raw.get("UpdatedAt", ""),
        "provinces": list(provinces_map.values()),
    }


def load_catalog(catalog_path: Path = DEFAULT_CATALOG_PATH) -> Dict[str, Any]:
    """Load the bundled Zstatic CDN province -> city node catalog."""
    with catalog_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def sync_catalog_from_zstatic(
    catalog_path: Path = DEFAULT_CATALOG_PATH,
    timeout_sec: int = 20,
) -> Dict[str, Any]:
    """Fetch latest Province & City nodes from Zstatic CDN API and save to disk."""
    req = urllib.request.Request(
        ZSTATIC_API_URL,
        headers={"User-Agent": "route-alarm/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    catalog = build_catalog_from_api_payload(raw)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return catalog


def list_provinces(catalog: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    cat = catalog or load_catalog()
    return list(cat.get("provinces", []))


def find_province(
    province_name: str, catalog: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    norm = normalize_name_list([province_name])
    target = norm[0] if norm else province_name.strip()
    for p in list_provinces(catalog):
        if p.get("province") == target:
            return p
    return None


def _make_config_node(
    province: str,
    city: str,
    level: str,
    entry: Dict[str, Any],
) -> Dict[str, Any]:
    carrier_cn = entry.get("carrier") or CARRIER_CN_LABEL.get(entry.get("carrier_code", ""), "")
    if level == "city" and city:
        name = f"{province}-{city}{carrier_cn}" if city != province else f"{city}{carrier_cn}"
    else:
        name = f"{province}{carrier_cn}"
    return {
        "name": name,
        "province": province,
        "city": city,
        "level": level,
        "carrier": carrier_cn,
        "region": province,
        "host": entry["host"],
        "port": int(entry.get("port", 80)),
        "enabled": True,
    }


def select_nodes(
    provinces: Optional[Sequence[str]] = None,
    cities: Optional[Sequence[str]] = None,
    carriers: Optional[Sequence[str]] = None,
    level: str = "auto",
    catalog: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Select China fixed nodes from the Zstatic CDN catalog using Province -> City hierarchy.

    - level='province': select provincial nodes for matching provinces (or all if provinces empty)
    - level='city': select city-level nodes for matching cities / provinces
    - level='both': include both provincial and city-level nodes
    - level='auto': if cities specified -> city nodes; otherwise -> provincial nodes
    """
    cat = catalog or load_catalog()
    prov_filter = set(normalize_name_list(provinces))
    city_filter = set(normalize_name_list(cities))
    carrier_codes = normalize_carriers(carriers)

    effective_level = level.lower().strip() if level else "auto"
    if effective_level == "auto":
        effective_level = "city" if city_filter else "province"

    selected: List[Dict[str, Any]] = []
    seen_hosts = set()

    for p_entry in cat.get("provinces", []):
        prov_name = p_entry["province"]
        if prov_filter and prov_name not in prov_filter:
            # 如果用户直接指定了城市名（未指定省份），也允许按城市匹配
            if not city_filter:
                continue

        if effective_level in ("province", "both"):
            if not prov_filter or prov_name in prov_filter:
                p_nodes = p_entry.get("province_nodes") or {}
                for ck in carrier_codes:
                    if ck in p_nodes:
                        node = _make_config_node(prov_name, "", "province", p_nodes[ck])
                        if node["host"] not in seen_hosts:
                            seen_hosts.add(node["host"])
                            selected.append(node)

        if effective_level in ("city", "both"):
            cities_map: Dict[str, Dict[str, Any]] = p_entry.get("cities") or {}
            for city_name, c_carriers in cities_map.items():
                if city_filter and city_name not in city_filter:
                    continue
                if prov_filter and prov_name not in prov_filter and not city_filter:
                    continue
                for ck in carrier_codes:
                    if ck in c_carriers:
                        node = _make_config_node(prov_name, city_name, "city", c_carriers[ck])
                        if node["host"] not in seen_hosts:
                            seen_hosts.add(node["host"])
                            selected.append(node)

    return selected
