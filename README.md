# Route Alarm — VPS 中国固定节点路由与延迟异常监控

基于开源路由追踪工具 [NextTrace (`nxtrace/NTrace-core`)](https://github.com/nxtrace/NTrace-core) 的轻量级 Python 监控程序，专为远程 Linux VPS 设计，**零第三方 Python 依赖**（仅使用 Python 3.8+ 标准库）。

## 核心功能

1. **自动从 GitHub 下载安装 NextTrace**：自动识别 VPS 系统与 CPU 架构（`amd64` / `arm64` / `armv7` 等），从 `nxtrace/NTrace-core` Releases 下载二进制文件。
2. **仅限探测中国固定节点**：内置北/上/广电信、联通、移动 9 个中国大陆固定测速节点（支持在 `config.json` 中自由增删或启停）。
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

## 远程 VPS 快速部署

在远程 VPS 上直接克隆仓库并运行一键部署脚本：

```bash
git clone https://github.com/Johnsheng1/Route-Notify.git /opt/route-alarm
cd /opt/route-alarm
chmod +x deploy.sh
sudo bash deploy.sh
```

向导会依次引导你完成：
1. VPS 名称与公网 IP
2. Telegram Bot Token 与 Chat ID
3. 巡检间隔、协议（ICMP/TCP/UDP）与延迟剧增阈值
4. 中国固定节点预设（9 节点全量 / 3 节点精简）
5. 自动从 GitHub 下载安装 `nexttrace`
6. 发送 Telegram 测试消息并可选安装 `systemd` 后台常驻服务

---

## 常用 CLI 命令

```bash
# 交互式快速配置向导
python3 main.py setup

# 单独从 GitHub 下载/更新 NextTrace
sudo python3 main.py install-nexttrace --force

# 单次巡检中国固定节点并在终端打印表格
python3 main.py once

# 单次巡检并推送完整报告到 Telegram
python3 main.py once --notify --summary

# 测试 Telegram 机器人连通性
python3 main.py test-tg

# 查看各节点当前历史基准线路与基准延迟
python3 main.py status

# 前台持续运行监控
python3 main.py run

# 安装并启动 systemd 服务（Linux）
sudo python3 main.py install-service
```

查看后台服务状态与实时日志：

```bash
systemctl status route-alarm
journalctl -u route-alarm -f
```

---

## 关键配置项说明 (`config.json`)

完整示例见 [config.example.json](config.example.json)：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `nexttrace.protocol` | `icmp` | 探测协议，支持 `icmp` / `tcp` / `udp` |
| `monitor.interval_sec` | `300` | 巡检周期（秒） |
| `alert.route_confirm_count` | `2` | 连续 N 次检测到新线路才确认变更（防抖） |
| `alert.latency_baseline_window` | `10` | 正常延迟滑动基准窗口大小 |
| `alert.latency_spike_ratio` | `1.5` | 延迟相对基准的剧增倍率阈值 |
| `alert.latency_spike_abs_ms` | `40.0` | 延迟相对基准的最小增量阈值 (ms) |
| `alert.latency_hard_limit_ms` | `300.0` | 延迟绝对硬阈值 (ms)，超过立即告警 |
| `alert.cooldown_sec` | `1800` | 同节点同类告警冷却时间（秒） |
| `alert.notify_recovery` | `true` | 延迟或连通性恢复正常时是否发送恢复通知 |
