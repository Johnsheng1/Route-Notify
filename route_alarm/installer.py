"""Download and install NextTrace binary from GitHub Releases."""

from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional, Tuple

GITHUB_API_LATEST = "https://api.github.com/repos/{repo}/releases/latest"
USER_AGENT = "route-alarm/1.0"


def detect_platform_asset() -> Tuple[str, str]:
    """Return (os_name, arch_name) matching nxtrace/NTrace-core release assets."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    os_map = {
        "linux": "linux",
        "darwin": "darwin",
        "windows": "windows",
        "freebsd": "freebsd",
    }
    os_name = os_map.get(system)
    if not os_name:
        raise RuntimeError(f"不支持的操作系统: {system}")

    arch_map = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "armv7l": "armv7",
        "armv7": "armv7",
        "armv6l": "armv6",
        "i386": "386",
        "i686": "386",
        "x86": "386",
        "mips64": "mips64",
        "mips64le": "mips64le",
        "riscv64": "riscv64",
        "s390x": "s390x",
    }
    arch_name = arch_map.get(machine)
    if not arch_name:
        raise RuntimeError(f"不支持的 CPU 架构: {machine}")

    return os_name, arch_name


def expected_asset_name(os_name: str, arch_name: str) -> str:
    """Build the expected GitHub release asset filename."""
    suffix = ".exe" if os_name == "windows" else ""
    return f"nexttrace_{os_name}_{arch_name}{suffix}"


def _apply_mirror(url: str, github_mirror: str = "") -> str:
    mirror = (github_mirror or "").strip()
    if not mirror:
        return url
    if not mirror.endswith("/"):
        mirror += "/"
    return mirror + url


def fetch_latest_release_asset(
    repo: str = "nxtrace/NTrace-core",
    github_mirror: str = "",
    timeout_sec: int = 20,
) -> Tuple[str, str, str]:
    """Query GitHub API for latest release and return (tag, asset_name, download_url)."""
    os_name, arch_name = detect_platform_asset()
    target_name = expected_asset_name(os_name, arch_name)

    api_url = GITHUB_API_LATEST.format(repo=repo)
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        # 如果 GitHub API 访问受限，回退到 releases/latest/download 直链
        fallback_url = (
            f"https://github.com/{repo}/releases/latest/download/{target_name}"
        )
        return "latest", target_name, _apply_mirror(fallback_url, github_mirror)

    tag = data.get("tag_name", "latest")
    assets = data.get("assets", [])
    for asset in assets:
        if asset.get("name") == target_name and asset.get("browser_download_url"):
            return tag, target_name, _apply_mirror(
                asset["browser_download_url"], github_mirror
            )

    # 模糊匹配（防止未来命名微调）
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if os_name in name and arch_name in name and not name.endswith(".sha256"):
            return tag, asset["name"], _apply_mirror(
                asset["browser_download_url"], github_mirror
            )

    raise RuntimeError(
        f"在仓库 {repo} ({tag}) 中未找到匹配当前平台 ({os_name}/{arch_name}) 的二进制文件: {target_name}"
    )


def install_nexttrace(
    target_path: str | Path = "/usr/local/bin/nexttrace",
    repo: str = "nxtrace/NTrace-core",
    github_mirror: str = "",
    force: bool = False,
    timeout_sec: int = 60,
) -> Path:
    """Download NextTrace from GitHub Releases and install it to target_path."""
    dest = Path(os.path.expanduser(str(target_path)))
    if dest.exists() and not force:
        return dest

    tag, asset_name, download_url = fetch_latest_release_asset(
        repo=repo, github_mirror=github_mirror
    )
    print(f"[nexttrace] 正在从 GitHub 下载 {asset_name} ({tag})...")
    print(f"[nexttrace] 下载地址: {download_url}")

    dest.parent.mkdir(parents=True, exist_ok=True)

    req = urllib.request.Request(download_url, headers={"User-Agent": USER_AGENT})
    with tempfile.NamedTemporaryFile(delete=False) as tmp_file:
        tmp_path = Path(tmp_file.name)
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                shutil.copyfileobj(resp, tmp_file)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    try:
        shutil.move(str(tmp_path), str(dest))
        if platform.system().lower() != "windows":
            mode = dest.stat().st_mode
            dest.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except PermissionError:
        tmp_path.unlink(missing_ok=True)
        raise PermissionError(
            f"无权限写入 {dest}，请使用 sudo 运行或将 nexttrace.binary_path 修改为当前用户可写路径（如 ./bin/nexttrace）"
        )

    print(f"[nexttrace] 安装完成: {dest}")
    return dest


def get_nexttrace_version(binary_path: str | Path) -> Optional[str]:
    """Return version output string of installed nexttrace, or None if unavailable."""
    bin_path = Path(os.path.expanduser(str(binary_path)))
    if not bin_path.exists():
        found = shutil.which(str(binary_path))
        if not found:
            return None
        bin_path = Path(found)

    try:
        proc = subprocess.run(
            [str(bin_path), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        return output.splitlines()[0] if output else "unknown"
    except Exception:
        return None
