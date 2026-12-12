#!/usr/bin/env bash
set -euo pipefail

# Route Alarm - Linux VPS 一键快速部署脚本
# 零第三方 Python 依赖（纯 Python 3 标准库），自动从 GitHub 下载 NextTrace 并运行配置向导

INSTALL_DIR="${INSTALL_DIR:-$(cd "$(dirname "$0")" && pwd)}"

echo "=========================================="
echo "  Route Alarm - VPS 快速部署脚本"
echo "=========================================="

if ! command -v python3 >/dev/null 2>&1; then
  echo "[!] 未检测到 python3，正在尝试自动安装..."
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -y && apt-get install -y python3 ca-certificates
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y python3 ca-certificates
  elif command -v yum >/dev/null 2>&1; then
    yum install -y python3 ca-certificates
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache python3 ca-certificates
  else
    echo "[x] 无法自动安装 python3，请手动安装 Python 3.8+ 后重试。"
    exit 1
  fi
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "[+] Python 版本: ${PY_VER}"
echo "[+] 工作目录: ${INSTALL_DIR}"

cd "${INSTALL_DIR}"
python3 main.py setup

echo ""
echo "=========================================="
echo "  部署流程结束！"
echo "  常用命令："
echo "    python3 main.py once --summary   # 立即巡检并推送报告"
echo "    python3 main.py status           # 查看当前基准线路与延迟"
echo "    systemctl status route-alarm     # 查看后台服务状态"
echo "=========================================="
