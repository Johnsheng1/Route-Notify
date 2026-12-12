#!/usr/bin/env bash
set -euo pipefail

# Route Alarm - GitHub 一键部署脚本 (支持带 TG Bot / 省市节点等参数无人值守部署)
#
# 用法示例 1 (交互式，按省->市分级选择节点):
#   bash <(curl -fsSL https://raw.githubusercontent.com/Johnsheng1/Route-Notify/main/deploy.sh)
#
# 用法示例 2 (带参数一键全自动部署并启动 systemd 服务):
#   bash <(curl -fsSL https://raw.githubusercontent.com/Johnsheng1/Route-Notify/main/deploy.sh) \
#     --tg-token "123456:ABCDEF..." \
#     --tg-chat-id "987654321" \
#     --name "JP-Tokyo-VPS" \
#     --provinces "北京,上海,广东" \
#     --carriers "电信,联通,移动" \
#     --interval 300 \
#     --test-tg \
#     --install-service

REPO_URL="${REPO_URL:-https://github.com/Johnsheng1/Route-Notify.git}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-/opt/route-alarm}"

SETUP_ARGS=()

show_help() {
  cat <<'EOF'
Route Alarm 一键部署脚本

支持直接透传以下常用参数给 setup（传入 --tg-token 和 --tg-chat-id 时自动进入非交互模式）:
  --tg-token <TOKEN>        Telegram Bot Token
  --tg-chat-id <ID>         Telegram Chat ID (个人/群组/频道)
  --tg-thread-id <ID>       可选 Telegram 话题 Thread ID
  --tg-api-base <URL>       可选自定义 Telegram API 反代地址
  --name <NAME>             VPS 主机别名
  --ip <IP>                 VPS 公网 IP (留空自动获取)
  --provinces <LIST>        省份列表，逗号分隔，如: 北京,上海,广东
  --cities <LIST>           城市列表，逗号分隔，如: 深圳,广州,杭州
  --carriers <LIST>         运营商过滤，如: 电信,联通,移动 或 ct,cu,cm
  --level <LEVEL>           节点层级: auto | province | city | both
  --interval <SEC>          巡检间隔秒数 (默认 300)
  --protocol <PROTO>        探测协议: icmp | tcp | udp (默认 icmp)
  --spike-ratio <NUM>       延迟剧增倍率阈值 (默认 1.5)
  --spike-abs <MS>          延迟剧增最小增量 ms (默认 40)
  --hard-limit <MS>         延迟绝对硬阈值 ms (默认 300)
  --mirror <URL>            GitHub 下载加速镜像前缀 (用于下载 nexttrace)
  --sync-nodes              部署前在线同步 Zstatic CDN 最新省市节点
  --test-tg                 配置完成后发送一条 Telegram 测试消息
  --install-service         自动安装并启动 systemd 后台常驻服务
  --install-dir <DIR>       指定安装目录 (默认 /opt/route-alarm)
  --branch <BRANCH>         指定 GitHub 分支 (默认 main)
  -h, --help                显示本帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      show_help
      exit 0
      ;;
    --install-dir)
      INSTALL_DIR="$2"
      shift 2
      ;;
    --branch)
      BRANCH="$2"
      shift 2
      ;;
    *)
      SETUP_ARGS+=("$1")
      shift
      ;;
  esac
done

echo "=========================================="
echo "  Route Alarm - GitHub 一键部署脚本"
echo "=========================================="

install_pkg() {
  local pkg="$1"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -y && apt-get install -y "$pkg" ca-certificates
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y "$pkg" ca-certificates
  elif command -v yum >/dev/null 2>&1; then
    yum install -y "$pkg" ca-certificates
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache "$pkg" ca-certificates
  else
    echo "[x] 无法自动安装 ${pkg}，请手动安装后重试。"
    exit 1
  fi
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "[!] 未检测到 python3，正在尝试自动安装..."
  install_pkg python3
fi

# 判断是在已克隆的本地目录运行，还是通过 curl 远程一键拉取运行
SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "${SCRIPT_DIR}" && -f "${SCRIPT_DIR}/main.py" && "${INSTALL_DIR}" == "/opt/route-alarm" ]]; then
  INSTALL_DIR="${SCRIPT_DIR}"
  echo "[+] 检测到本地仓库目录: ${INSTALL_DIR}"
else
  if ! command -v git >/dev/null 2>&1; then
    echo "[!] 未检测到 git，正在尝试自动安装..."
    install_pkg git
  fi
  if [[ -d "${INSTALL_DIR}/.git" ]]; then
    echo "[+] 更新已有仓库: ${INSTALL_DIR}"
    git -C "${INSTALL_DIR}" fetch origin "${BRANCH}" --depth=1
    git -C "${INSTALL_DIR}" checkout -q "${BRANCH}" || true
    git -C "${INSTALL_DIR}" pull --ff-only origin "${BRANCH}" || true
  else
    echo "[+] 正在从 GitHub 克隆仓库到 ${INSTALL_DIR}..."
    mkdir -p "$(dirname "${INSTALL_DIR}")"
    git clone --depth=1 --branch "${BRANCH}" "${REPO_URL}" "${INSTALL_DIR}"
  fi
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "[+] Python 版本: ${PY_VER}"
echo "[+] 安装目录: ${INSTALL_DIR}"

cd "${INSTALL_DIR}"
python3 main.py setup "${SETUP_ARGS[@]}"

echo ""
echo "=========================================="
echo "  部署流程结束！"
echo "  常用命令 (位于 ${INSTALL_DIR}):"
echo "    python3 main.py nodes            # 查看全国省->市节点目录"
echo "    python3 main.py once --summary   # 立即巡检并推送报告"
echo "    python3 main.py status           # 查看当前基准线路与延迟"
echo "    systemctl status route-alarm     # 查看后台服务状态"
echo "=========================================="
