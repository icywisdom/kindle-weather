# Kindle 天气信息屏（中央气象台 NMC）

把 Kindle Paperwhite 4（2018，8GB，固件 5.18.1.1.1）改造成家中常驻的横屏天气看板：
数据来自**中央气象台**（`www.nmc.cn`）实况与 7 天预报；服务端每 30 分钟（`:05`/`:35`）联网取数并生成 1-bit 全屏图，Kindle 拉取显示；分钟时钟由 Kindle **本地预渲染时钟块**绘制（不联网）；其余时间 WiFi 关闭、设备 `rtc1` 定时唤醒 + `mem` 休眠省电。画面按远距离常驻可读性设计：纯黑白、大字号、高对比、元素精简。

![sample](preview/sample.png)

> 样张使用 2026-12-25 11:42 的 NMC 原始数据，示例站点为北京丰台站 `WgwUa`（配置 `location_label` 为 `北京 · 丰台`），电量 47%。

## 特性

- **官方本地站数据**：NMC 实况（气温、体感、湿度、风向风力、日出日落、降水、预警）+ **未来 3 天（明天/后天/大后天）** 高低温/状况。
- **低耗电**：WiFi 仅在刷新窗口打开约 3 分钟；其余时间设备 suspend，每分钟由 `rtc1` 唤醒只重绘本地时钟块。
- **离线分钟时钟**：84 个预渲染 1-bit 时钟块（`h_00..23` / `m_00..59`），FBInk 局部 `DU` 刷新；每 30 分钟随整图 GC16 清残影。
- **完整容错**：NMC `9999` 占位值过滤（无预警/无现象）、`微风` 风力换算、缺数据字段跳过、失败保留 stale 缓存图并提示。
- **低电量提示**：电量 <20% 且未充电时底栏变黑底白字警示；状态栏同步显示电量/充电。
- **1 位小数显示**：温度（当前/体感/今日及 3 天高低温）统一 `x.x°C`，风速 `x.xm/s`。
- **补充信息**：右侧体感下方显示湿度（`湿度 22%`）；风向行追加 `日出 07:34  日落 16:55`；顶部日期行显示当前节气（`12月25日 周五 · 冬至   电量 96%`）。

## 架构

```
中央气象台 www.nmc.cn/rest/weather?stationid=<站号>
        │ 每 30 分钟 :05/:35（服务端 Python + Pillow）
        ▼
1448×1072 横屏 1-bit PNG ──旋转 cw90 → 1072×1448──► HTTP :8085
        │                                          /kindle/latest.png, clock.pos, version.txt, ...
        ▼
Kindle daemon（省电模式 A）
  ├─ 每分钟（rtc1 唤醒，WiFi 关）：本地时钟块 h_HH.png + m_MM.png → FBInk 局部 DU 刷新 → suspend
  ├─ :04/:34 唤醒：开 WiFi 并保持清醒（窗口）
  ├─ :05/:35：上报电量 → 等服务端 version 变化 → 拉全图 → FBInk GC16 → 背光亮 15s → 关
  ├─ 更新完成 +60s：关 WiFi → 回到每分钟休眠
  └─ 检测 USB 数据主机 / SIGTERM：恢复原 Kindle UI 后退出
```

## 目录

| 路径 | 说明 |
|---|---|
| `server/weather.py` | NMC 取数 + 渲染 + HTTP 服务 + 定时器（依赖 Pillow） |
| `server/config.example.json` | 配置模板：站点、刷新频率、旋转方向、字体等 |
| `server/gen_clock_tiles.py` | 生成 `h_00..23.png`、`m_00..59.png`、`tiles.pos` 并自检 |
| `server/fonts/NotoSansCJK-Bold.ttc` | Noto Sans CJK SC Bold（OFL 1.1，见 `server/fonts/OFL.txt`） |
| `clocks/` | 已生成的 84 个时钟块 + `tiles.pos` |
| `kindle/weather-daemon.sh` | Kindle 端省电模式 A 主循环 |
| `kindle/config.sh` | Kindle 端配置（服务端地址、背光、刷新分钟等） |
| `kindle/start.sh`, `stop.sh` | 幂等启动 / 停止并恢复原 UI |
| `kindle/weatherviewer.conf` | upstart 开机自启动配置 |
| `kindle/WeatherViewer.sh` | 书库脚本入口（`# Name: Weather Viewer`） |
| `launchd/com.kindle-weather.dashboard.plist` | macOS LaunchAgent 模板 |
| `sample_data/nmc_raw.json` | 一份 NMC 原始返回，用于脱机渲染样张 |
| `preview/` | 渲染样张（正常 / 低电量）与时钟块示例 |
| `docs/verification.md` | 实测记录与已知限制 |

## 服务端（Linux / macOS）

需要 Python 3.9+ 与 Pillow（`gen_clock_tiles.py` 自检另需 numpy）。

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

cp server/config.example.json server/config.json
# 编辑 server/config.json：location_label、nmc_station、lat/lon 等

# 脱机渲染样张（不需要联网）
./venv/bin/python server/weather.py --config server/config.example.json preview \
  --from-json sample_data/nmc_raw.json --now 2026-12-25T12:05 --battery 47 \
  --out preview/sample.png

# 启动 HTTP 服务（立即取数一次，之后按 :05/:35 刷新）
cd server && ../venv/bin/python weather.py serve
```

> 说明：`preview --config ...` 与 `serve` 都从 `server/` 读取资源；`config.json` 里的相对路径（如 `fonts/...`）相对 `server/` 解析。运行 `serve` 前必须存在 `server/config.json`。

### 配置项

| 字段 | 说明 |
|---|---|
| `location_label` | 画面顶部位置文字 |
| `nmc_station` | NMC 站号（如 `WgwUa`=丰台；可在 `https://www.nmc.cn/rest/province/ABJ` 等接口查得） |
| `nmc_base` | NMC 实况/预报接口地址，默认 `https://www.nmc.cn/rest/weather` |
| `days` | 底部未来预报天数（默认 3，不含今天；显示为明天/后天/大后天） |
| `refresh_minute` / `refresh_every_minutes` | 刷新分钟与间隔（默认 5 / 30 → 每时 `:05`、`:35`） |
| `port` | HTTP 监听端口（默认 8085，`0.0.0.0`，仅用于 LAN） |
| `kindle_rotation` | 旋转方向（`cw90` 适配 PW4 竖屏 framebuffer 横屏显示） |
| `clock_updates` | 是否启用本地时钟块 |
| `timezone` | 时区（默认 `Asia/Shanghai`） |
| `state_dir` / `www_dir` | 运行状态 / 发布文件目录（相对 `server/`，已在 `.gitignore`） |

### macOS LaunchAgent

模板 `launchd/com.kindle-weather.dashboard.plist` 使用占位用户名 `youruser` 与路径 `~/dailyWork/kindle-weather`；按实际路径替换后：

```bash
cp launchd/com.kindle-weather.dashboard.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kindle-weather.dashboard.plist
# 重启
launchctl kickstart -k gui/$(id -u)/com.kindle-weather.dashboard
# 停止
launchctl bootout gui/$(id -u)/com.kindle-weather.dashboard
```

### HTTP 接口（默认 `http://<HOST>:8085`，仅 LAN）

| 路径 | 说明 |
|---|---|
| `/` | 预览页（显示 `latest.png` 与 `/health`） |
| `/health` | 状态 JSON（`status`、`last_attempt`、`last_success`、`version`、配置摘要等） |
| `/latest.png`、`/clock.png`、`/latest.json` | 1448×1072 横屏 1-bit 图 / 时钟裁切 / 归一化 model |
| `/kindle/latest.png`、`/kindle/clock.png` | 旋转 1072×1448 的 framebuffer 版与时钟裁切 |
| `/kindle/clock.pos` | 时钟区域 `x y w h`（`906 1000 148 392`） |
| `/kindle/info.json` | rotation / size / clock_box / version / battery / refresh_label |
| `/kindle/version.txt` | 天气版本（epoch 秒） |
| `/kindle/battery?level=NN&charging=0\|1` | Kindle 上报电量并触发重渲染（不改变天气版本） |

## NMC 数据说明

- 接口：`GET https://www.nmc.cn/rest/weather?stationid=WgwUa`（带浏览器 UA 与 `Referer: https://www.nmc.cn/`）。这是 nmc.cn 网站自用 JSON，**非正式开放 API**：请低频、缓存并在失败时保留上次画面；不要高频轮询。
- 实况 `data.real`：`publish_time`、`weather.{temperature, feelst, humidity, info, img}`、`wind.{direct, degree, power, speed}`、`warn.{signaltype, signallevel, alert}`。
- 湿度取 `weather.humidity`（四舍五入为整数百分比）；日出/日落取 `sunriseSunset.sunrise` / `.sunset`（`YYYY-MM-DD HH:MM` → `HH:MM`）。字段缺失或为 `9999` 时对应项不显示。
- 当前节气由服务端内置的 24 节气日期表（2020–2040，北京时间日期）确定，在交节当天切换；超出表范围或数据缺失时不显示。表由寿星天文历（sxtwl）生成并与 lunar_python 交叉校验（0 差异），例如 2026 年冬至为 12-22、2027 年小寒为 01-05。
- 预报 `data.predict.detail[]`（7 天）：`date`、`day/night.weather.{info, temperature}`、`day/night.wind`、`precipitation`；底部三框取**今天之后**的 3 天（明天/后天/大后天，高=白天温度、低=夜间温度）；今日最高/最低与降水仍取当天条目。若`detail`缺当天条目，今日行回退到首条可用预报。
- **更新频率**：实测单站实况约每 5 分钟滚动一档（`publish_time` 以 5 分钟推进），但比当前时间滞后约 30–35 分钟；本服务每 30 分钟取一次，所以画面上的“观测”时间通常比当前时间晚约 35–65 分钟。画面右下“观测”取 `real.publish_time`。
- `info`/`img` 为 `-`/`9999`（无天气现象）时回退到今日白天预报状况。
- `warn` 在无预警时会把 `alert`、`signaltype`、`signallevel` 全部填成 `9999`；必须将 `9999` 视为空，否则会拼出 `99999999预警`。真实预警由 `signaltype + signallevel + 预警` 组成（无字段时显示“气象预警”）。
- `wind.power` 可能是 `3级` 或 `微风`；无数字时按 `wind.speed` 查 Beaufort 表换算级数。
- 画面格式：温度一位小数带 `°C`（`-7.1°C`），风速一位小数（`西北风2级（2.9m/s）`），降水 `x.x mm`；湿度整数百分比（`湿度 22%`）；日出/日落 `HH:MM`；顶部日期行 `12月25日 周五 · 冬至`。

## Kindle 端

### 前置条件

- Kindle Paperwhite 4（2018，8GB，固件 5.18.1.1.1）已越狱（本项目使用 SpiderCat 越狱 + KPM）。
- 已安装 **FBInk 1.25.0**（路径 `/mnt/us/libkh/bin/fbink`，可在 `kindle/config.sh` 改）与 **Jobman**（用于 Wi-Fi SSH；其 Wi-Fi SSH 不随重启自启，需在书库打开 Jobman → Enable Wi-Fi SSH）。
- 本项目**不包含**越狱工具、第三方破解书或任何 Amazon 文档备份；请从原作者/官方渠道获取并自行承担风险。
- 越狱后建议阻断 OTA（例如占满可用空间或禁用更新器），避免固件升级破坏越狱。

### 安装

1. 编辑 `kindle/config.sh`，把 `SERVER` 中的 `192.168.1.10` 改成运行服务端的主机 IP。
2. 在 Kindle 上创建目录并复制文件（可在 SSH 或挂载 USB 盘后复制）：

```sh
mkdir -p /mnt/us/weather/clocks
# kindle/* -> /mnt/us/weather/
# clocks/*.png -> /mnt/us/weather/clocks/
# clocks/tiles.pos -> /mnt/us/weather/tiles.pos
# clock.pos / version.txt 会在首次更新时由服务端自动拉取
touch /mnt/us/weather/enabled
```

3. 安装书库脚本入口与开机自启：

```sh
# 书库脚本：复制 kindle/WeatherViewer.sh 到 /mnt/us/documents/
# 开机任务需写 rootfs：
mntroot rw
cp kindle/weatherviewer.conf /etc/upstart/weatherviewer.conf
mntroot ro
```

4. 重启 Kindle（或点书库里的 **Weather Viewer** 脚本）即可进入看板；`enabled` 存在时开机自动启动。

### 省电模式 A 行为

- **启动**：`start.sh` → `setsid` 启动 daemon；停 `lab126_gui otaupd phd tmd x todo mcsd`、`preventScreenSaver 1`、`disableScreenOff 1`；立即强制更新一次（拉图 + 上报电量 + 背光 15s），然后关 WiFi 进入循环。
- **每分钟**：`sleep_to_next_minute` 用 `rtcwake -d /dev/rtc1 -m no -s <秒>` + `echo mem > /sys/power/state` 休眠；醒来后 `apply_local_clock` 用 FBInk 贴 `h_HH.png`/`m_MM.png` 并 `DU` 局部刷新。每分钟写一行 `/tmp/weather-ticks.log`（tmpfs）。
- **WiFi 窗口**：`:04/:34`（刷新前 1 分钟）开 WiFi 并保持清醒；`:05/:35` 上报电量 → 等 `version.txt` 变化（最多 6 次×4s）→ 拉 `latest.png` → FBInk GC16 全屏 → 背光 11 级 15s → 关；完成后 +60s 关 WiFi，回到每分钟休眠。连接/更新失败每 8s 重试，窗口最长 240s。
- **调试**：Kindle 上 `touch /mnt/us/weather/debug_awake` 后保持清醒且 WiFi 常开（本地时钟与更新照常），便于 SSH 调试。删除该文件恢复省电。
- **退出**：SSH `sh /mnt/us/weather/stop.sh`（恢复 GUI/背光并退出）；或删除 `/mnt/us/weather/enabled` 后重启不再自启。检测到 USB 数据主机时 daemon 会自动恢复原 UI 并退出（该路径只写 `/tmp`，不写 vfat；**尚未完成实机复测**）。

### 卸载

```sh
# Kindle
sh /mnt/us/weather/stop.sh
rm -rf /mnt/us/weather /mnt/us/documents/WeatherViewer.sh
mntroot rw; rm -f /etc/upstart/weatherviewer.conf; mntroot ro
# 服务端
launchctl bootout gui/$(id -u)/com.kindle-weather.dashboard 2>/dev/null
rm -f ~/Library/LaunchAgents/com.kindle-weather.dashboard.plist
```

## 已知限制

- NMC 接口为网站内部 JSON，可能变更字段或增加校验；失败时显示 stale 告警图并自动重试。
- 服务端需常开且在 LAN 内可达；Kindle 仅 2.4GHz WiFi。
- Kindle suspend 时 WiFi/网络断开，SSH 只能在窗口期或 `debug_awake` 模式连接；Jobman SSH 重启后需手动开启。
- 省电模式的跨夜续航未长期测量；每分钟一次唤醒/局部刷新仍有少量耗电，长期使用可接 USB 供电。
- 分钟时钟 1-bit 局部 `DU` 长期可能残留淡影，30 分钟一次整屏 `GC16` 刷新可清除。
- 午夜 00:00–00:04 日期行仍显示前一天，下一次 `:05` 更新后恢复。
- 低电量警示按每次整图更新时的电量判断，最多延迟一个刷新周期。
- 节气表覆盖 2020–2040 年；超出范围的年份顶部不显示节气（可按同样格式扩展 `SOLAR_TERM_DATES`）。
- 自动退出（USB 数据主机）路径未实机复测；如遇异常，用 `stop.sh` 手动恢复。

## 许可与致谢

- 本项目代码：**MIT**（见 `LICENSE`）。
- 字体 Noto Sans CJK：**SIL Open Font License 1.1**（见 `server/fonts/OFL.txt` 与 `server/fonts/README.md`）。
- 致谢：中央气象台 nmc.cn（数据）、FBInk / KPM / Jobman / SpiderCat 等 Kindle 社区工具作者。
- 本项目与中央气象台、Amazon 无关；NMC 数据版权归原作者所有，请遵守其使用条款，仅作个人低频展示用途。
