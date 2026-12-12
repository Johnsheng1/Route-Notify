# Route Alarm — VPS 中国固定节点路由与延迟异常监控

基于 [NextTrace (`nxtrace/NTrace-core`)](https://github.com/nxtrace/NTrace-core) 与 [Zstatic CDN 三网省市节点目录](https://www.zstaticcdn.com/) 的轻量级 Python 监控程序，专为远程 Linux VPS 设计，**零第三方 Python 依赖**（仅使用 Python 3.8+ 标准库）。

## 核心功能

1. **GitHub 一键部署（支持带参数全自动安装）**：通过一条 `curl` 命令即可完成仓库拉取、安装 `nexttrace`、配置 Telegram Bot、按**省 -> 市分级**选择中国固定节点，并启动 `systemd` 常驻服务。
2. **完整收录 Zstatic CDN 中国省 -> 市分级节点**：内置全国 **31 个省份**（93 个省级三网节点）及 **208 个城市**（231 个市级节点），支持随时通过 `python3 main.py nodes --sync` 在线同步最新目录。
3. **自动识别常见中国回程与国际中转线路**：
   - **电信系**：`CN2 GIA`、`CN2 GIA (CTGNet)`、`CN2 GT`、`电信 163 (AS4134)`
   - **联通系**：`联通 9929 (CUII)`、`联通 4837 (169)`、`CUG (AS10099)`
   - **移动系**：`移动 CMIN2 (AS58807)`、`移动 CMI (AS58453)`、`移动 CMNET (AS9808)`
   - **国际中转**：`Softbank (软银)`、`IIJ`、`NTT`、`KDDI`、`PCCW`、`Telia/Arelion`、`Cogent`、`GTT`、`Lumen/Level3`、`HE`、`TATA`、`Telstra`、`RETN`、`Zayo`、`Singtel`、`HKT` 等
   - 支持组合识别，例如 `Softbank -> 联通 4837`、`NTT -> 电信 163`、`CN2 GIA`。
4. **智能异常检测 + Telegram 全局提醒**：
   - **线路变化检测**：支持连续确认防抖（默认 `route_confirm_count = 2`），避免偶发路由抖动误报。
   - **延迟剧烈增加检测**：基于滑动窗口中位数基准 + 倍率阈值（默认 `1.5x`）+ 最小绝对增量（默认 `+40ms`）+ 绝对硬阈值（默认 `300ms`）+ 丢包告警。
   - **全局聚合推送**：同一巡检周期内多个节点同时异常时，自动聚合为一条结构化 Telegram HTML 告警卡片（含主机名、公网 IP、旧/新线路对比、基准/当前延迟、AS 路径及关键跳数），支持告警冷却与恢复通知。

---

## 远程 VPS 一键部署

### 方式 1：带 Telegram 参数全自动一键部署（推荐）

传入 `--tg-token` 和 `--tg-chat-id` 时自动进入非交互模式，一条命令直接部署并启动后台服务：

```bash
# 示例 A：按省份选择（北/上/广三网省级节点）
sudo bash <(curl -fsSL https://raw.githubusercontent.com/Johnsheng1/Route-Notify/main/deploy.sh) \
  --tg-token "123456789:YOUR_BOT_TOKEN" \
  --tg-chat-id "987654321" \
  --name "JP-Tokyo-01" \
  --provinces "北京,上海,广东" \
  --carriers "电信,联通,移动" \
  --interval 300 \
  --test-tg \
  --install-service
```

```bash
# 示例 B：按城市选择（指定市级节点，如 深圳/广州/杭州/成都）
sudo bash <(curl -fsSL https://raw.githubusercontent.com/Johnsheng1/Route-Notify/main/deploy.sh) \
  --tg-token "123456789:YOUR_BOT_TOKEN" \
  --tg-chat-id "987654321" \
  --name "US-LA-CN2" \
  --cities "深圳,广州,杭州,成都" \
  --carriers "电信,联通,移动" \
  --protocol tcp \
  --test-tg \
  --install-service
```

### 方式 2：交互式部署（支持按 省 -> 市 分级菜单选择）

```bash
sudo bash <(curl -fsSL https://raw.githubusercontent.com/Johnsheng1/Route-Notify/main/deploy.sh)
```

---

## 一键脚本可用参数一览

| 参数 | 说明 | 示例 |
| --- | --- | --- |
| `--tg-token` | Telegram Bot Token | `--tg-token "123456:ABC..."` |
| `--tg-chat-id` | Telegram Chat ID（个人/群组/频道） | `--tg-chat-id "-100123456789"` |
| `--tg-thread-id` | 可选 Telegram 群组话题 Thread ID | `--tg-thread-id 42` |
| `--tg-api-base` | 可选自定义 Telegram API 反代地址 | `--tg-api-base "https://tg.example.com"` |
| `--name` | VPS 主机别名 | `--name "HK-BGP-01"` |
| `--provinces` | 省份列表（逗号分隔） | `--provinces "北京,上海,广东,江苏"` |
| `--cities` | 城市列表（逗号分隔） | `--cities "深圳,杭州,南京,武汉"` |
| `--carriers` | 运营商过滤（支持 `电信/联通/移动` 或 `ct/cu/cm`） | `--carriers "电信,联通"` |
| `--level` | 节点层级：`auto` / `province` / `city` / `both` | `--level both` |
| `--interval` | 巡检周期（秒，默认 `300`） | `--interval 180` |
| `--protocol` | 探测协议：`icmp` / `tcp` / `udp` | `--protocol tcp` |
| `--spike-ratio` | 延迟剧增倍率阈值（默认 `1.5`） | `--spike-ratio 1.8` |
| `--spike-abs` | 延迟剧增最小增量 ms（默认 `40`） | `--spike-abs 50` |
| `--hard-limit` | 延迟绝对硬阈值 ms（默认 `300`） | `--hard-limit 250` |
| `--mirror` | GitHub 加速镜像前缀（下载 nexttrace） | `--mirror "https://ghfast.top/"` |
| `--sync-nodes` | 部署前在线从 Zstatic CDN 同步最新节点 | `--sync-nodes` |
| `--test-tg` | 配置完成后立即发送 Telegram 测试消息 | `--test-tg` |
| `--install-service` | 自动安装并启动 `systemd` 后台常驻服务 | `--install-service` |
| `--install-dir` | 自定义安装目录（默认 `/opt/route-alarm`） | `--install-dir /srv/route-alarm` |

---

## 常用运维命令

默认安装在 `/opt/route-alarm`：

```bash
cd /opt/route-alarm

# 查看全国 31 省目录与各省下辖市级节点
python3 main.py nodes
python3 main.py nodes --province 广东
python3 main.py nodes --sync            # 从 zstaticcdn.com 在线更新目录

# 单次巡检并打印表格 / 推送完整报告到 Telegram
python3 main.py once
python3 main.py once --notify --summary

# 查看历史基准线路与延迟
python3 main.py status

# 发送 Telegram 连通性测试
python3 main.py test-tg

# 查看 systemd 后台服务与实时日志
systemctl status route-alarm
journalctl -u route-alarm -f
```
