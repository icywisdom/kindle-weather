# Kindle 天气信息屏（中央气象台 NMC）

把 Kindle Paperwhite 4（2018，8GB，固件 5.18.1.1.1）改造成家中常驻的横屏天气看板：
数据来自**中央气象台**（`www.nmc.cn`）实况与 7 天预报；服务端每 30 分钟（`:05`/`:35`）联网取数并生成 1-bit 全屏图，Kindle 拉取显示。当前默认是**最大省电模式**：画面不显示时钟、背光全程关闭，Kindle 只在每轮刷新前 30 秒开 WiFi、更新完成后 10 秒关 WiFi，其余时间整段 `mem` 休眠（无每分钟唤醒）。画面按远距离常驻可读性设计：纯黑白、大字号、高对比、元素精简。

![sample](preview/sample.png)

> 样张使用 2026-12-25 11:42 的 NMC 原始数据，示例站点为北京丰台站 `WgwUa`（配置 `location_label` 为 `北京 · 丰台`），电量 47%。

## 特性

- **官方本地站数据**：NMC 实况（气温、体感、湿度、风向风力、日出日落、降水、预警）+ **今天/明天/后天/大后天四天温度趋势图**（高低温曲线、状况、白天与夜间风力）。
- **最大省电**：无每分钟唤醒；每轮仅 `:04:30`–约 `:05:11` / `:34:30`–约 `:35:11` 清醒（开 WiFi 30 秒 → 更新 → 10 秒后关 WiFi），其余时间 `rtc1` + `mem` 休眠；背光全程 0；默认不显示时钟。
- **完整容错**：NMC `9999`/`99990` 占位值过滤（无预警/无现象/缺测风力）、`微风` 按实测风速换算 Beaufort、缺数据字段或隐藏对应行、失败保留 stale 缓存图并提示。
- **低电量提示**：电量 <20% 且未充电时底栏变黑底白字警示；状态栏同步显示电量/充电。
- **1 位小数显示**：温度（当前/体感/今日及趋势图高低温）统一 `x.x°C`，风速 `x.xm/s`。
- **顶部信息**：左上为地址与电量（如 `电量 82%`，充电/低电带提示）；右上第 1 行为公历年月日与星期（`2026年12月27日 周日`），第 2 行为 `农历丙午年十一月十九 · 冬至`（农历带干支年）；右侧体感下方显示湿度（`湿度 22%`）；风向行追加 `日出 07:34  日落 16:55`。

## 架构

```
中央气象台 www.nmc.cn/rest/weather?stationid=<站号>
        │ 每 30 分钟 :05/:35（服务端 Python + Pillow）
        ▼
1448×1072 横屏 1-bit PNG ──旋转 cw90 → 1072×1448──► HTTP :8085
        │                                          /kindle/latest.png, clock.pos, version.txt, ...
        ▼
Kindle daemon（最大省电：无时钟、无背光）
  ├─ rtc1 休眠至 :04:30 / :34:30（提前 30 秒）
  ├─ 开 WiFi → 等待 :05/:35：上报电量 → 等服务端 version 变化 → 拉全图 → FBInk GC16（背光保持 0）
  ├─ 更新完成 +10s：关 WiFi → 立即 rtc1 休眠至下一轮 :04:30 / :34:30
  ├─ 若在非窗口时间被唤醒（电源键等）：短暂检查 USB，不匹配则继续休眠
  └─ 检测 USB 数据主机 / SIGTERM：恢复原 Kindle UI 后退出
```

## 目录

| 路径 | 说明 |
|---|---|
| `server/weather.py` | NMC 取数 + 渲染 + HTTP 服务 + 定时器（依赖 Pillow） |
| `server/config.example.json` | 配置模板：站点、刷新频率、旋转方向、字体等 |
| `server/gen_clock_tiles.py` | 旧版分钟时钟块生成脚本（当前默认模式不使用，保留兼容） |
| `server/fonts/NotoSansCJK-Bold.ttc` | Noto Sans CJK SC Bold（OFL 1.1，见 `server/fonts/OFL.txt`） |
| `clocks/` | 旧版生成的 84 个时钟块 + `tiles.pos`（当前默认模式不使用） |
| `kindle/weather-daemon.sh` | Kindle 端最大省电主循环（按秒调度 WiFi 窗口） |
| `kindle/config.sh` | Kindle 端配置（服务端地址、刷新分钟、提前 30s / 延后 10s） |
| `kindle/start.sh`, `stop.sh` | 幂等启动 / 停止并恢复原 UI |
| `kindle/weatherviewer.conf` | upstart 开机自启动配置 |
| `kindle/WeatherViewer.sh` | 书库脚本入口（`# Name: Weather Viewer`） |
| `launchd/com.kindle-weather.dashboard.plist` | macOS LaunchAgent 模板 |
| `sample_data/nmc_raw.json` | 一份 NMC 原始返回，用于脱机渲染样张 |
| `preview/` | 渲染样张（正常 / 低电量，无时钟） |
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
| `days` | 兼容字段：未来预报列表天数（默认 3，不含今天）；底部趋势图固定显示今天/明天/后天/大后天四天 |
| `refresh_minute` / `refresh_every_minutes` | 刷新分钟与间隔（默认 5 / 30 → 每时 `:05`、`:35`） |
| `port` | HTTP 监听端口（默认 8085，`0.0.0.0`，仅用于 LAN） |
| `kindle_rotation` | 旋转方向（`cw90` 适配 PW4 竖屏 framebuffer 横屏显示） |
| `clock_updates` | 是否在整图绘制时钟；默认 `false`（最大省电，不显示时钟） |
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
| `/latest.png`、`/clock.png`、`/latest.json` | 1448×1072 横屏 1-bit 图 / 时钟裁切（`clock_updates=false` 时为空白）/ 归一化 model |
| `/kindle/latest.png`、`/kindle/clock.png` | 旋转 1072×1448 的 framebuffer 版与时钟裁切（旧版兼容） |
| `/kindle/clock.pos` | 时钟区域 `x y w h`（`906 1000 148 392`，旧版兼容） |
| `/kindle/info.json` | rotation / size / clock_box / version / battery / refresh_label |
| `/kindle/version.txt` | 天气版本（epoch 秒） |
| `/kindle/battery?level=NN&charging=0\|1` | Kindle 上报电量并触发重渲染（不改变天气版本） |

## NMC 数据说明

- 接口：`GET https://www.nmc.cn/rest/weather?stationid=WgwUa`（带浏览器 UA 与 `Referer: https://www.nmc.cn/`）。这是 nmc.cn 网站自用 JSON，**非正式开放 API**：请低频、缓存并在失败时保留上次画面；不要高频轮询。
- 实况 `data.real`：`publish_time`、`weather.{temperature, feelst, humidity, info, img}`、`wind.{direct, degree, power, speed}`、`warn.{signaltype, signallevel, alert}`。
- 湿度取 `weather.humidity`（四舍五入为整数百分比）；日出/日落取 `sunriseSunset.sunrise` / `.sunset`（`YYYY-MM-DD HH:MM` → `HH:MM`）。字段缺失或为 `9999` 时对应项不显示。
- 当前节气由服务端内置的 24 节气日期表（2020–2040，北京时间日期）确定，在交节当天切换；超出表范围或数据缺失时不显示。表由寿星天文历（sxtwl）生成并与 lunar_python 交叉校验（0 差异），例如 2026 年冬至为 12-22、2027 年小寒为 01-05。
- 农历由服务端内置的农历年表（2019–2040 农历年，覆盖 2020-01-01～2040-12-31）计算：记录春节日期、闰月与各月大小（29/30 天），按北京时间日期查表；闰月显示为 `闰六月`；农历年份用干支（`lunar_year`，按农历年切换：2026=丙午、2027 春节后=丁未）。表由 lunar_python 生成并与 sxtwl 逐日交叉校验（7671 天，0 差异）；超出范围或缺失时不显示。
- 趋势图温度取 `data.tempchart[]`（逐日 `time`/`max_temp`/`min_temp`，1 位小数，含今天）；底部四天（今天/明天/后天/大后天）高低温优先用 `tempchart`，缺失时回退 `predict.detail` 温度。天气状况由 `detail[].day.weather.info`（今天缺测时回退当前实况），白天/夜间风力取 `detail[].day.wind`/`night.wind`（单侧缺失只隐藏对应行，两者均缺留空）。`today` 与顶部“今日 最高/最低”同步优先用 `tempchart`，修复 `detail` 当天温度 `9999` 时误用次日预报的问题。
- 预报 `data.predict.detail[]`（8 天）：`date`、`day/night.weather.{info, temperature}`、`day/night.wind`、`precipitation`；`days[]` 保留未来 3 天列表及 `wind_day`/`wind_night`/`wind` 兼容字段；`trend_days[]` 为趋势图四天（今天/明天/后天/大后天）。
- **更新频率**：实测单站实况约每 5 分钟滚动一档（`publish_time` 以 5 分钟推进），但比当前时间滞后约 30–35 分钟；本服务每 30 分钟取一次，所以画面上的“观测”时间通常比当前时间晚约 35–65 分钟。画面右下“观测”取 `real.publish_time`。
- `info`/`img` 为 `-`/`9999`（无天气现象）时回退到今日白天预报状况。
- `warn` 在无预警时会把 `alert`、`signaltype`、`signallevel` 全部填成 `9999`；必须将 `9999` 视为空，否则会拼出 `99999999预警`。真实预警由 `signaltype + signallevel + 预警` 组成（无字段时显示“气象预警”）。
- `wind.power` 可能是 `3级`、`3~4级` 或 `微风`，缺测时可能出现 `9999`、`99990` 等数值占位；含 ≥900 数值的 `power` 一律视为缺失。实况风力无有效数字时按 `wind.speed` 查 Beaufort 表换算级数（如 `0.2m/s → 0级`）；预报风力中的 `3~4级` 规范显示为 `3-4级`，`direct` 为 `9999` 时同样视为缺失。
- 版面布局（1448×1072）：顶栏不变；中部当前天气区缩小（大温度上限 280px，图标 160px、状况 110px、体感 52px、湿度 48px）；信息三行 y=462/534/596（64/50/50px），主分隔线 y=656–662；底部趋势区 y=668–1022。
- 底部四天趋势：四列均分 1320px（每列 330px，内容宽度上限 302px，超出自动缩字）；列内日期 42px、图标 54px + 状况 44px、`高 x.x°C` 与 `低 x.x°C` 各 36px、白天/夜间风力各 36px（固定两行槽位，缺失留空对齐）。高温曲线为实线（约 5px，实心圆点），低温曲线为虚线（约 5px，实心方块），曲线平滑经过四天数据点并保持在各自轨道区间。
- 画面格式：顶部左侧地址（58px）/电量（46px），右上公历 `2026年12月27日 周日`（58px，自动缩字上限 600px）与 `农历丙午年十一月十九 · 冬至`（46px，自动缩字上限 680px）；温度一位小数带 `°C`（`-7.1°C`），风速一位小数（`西北风2级（2.9m/s）`），降水 `x.x mm`；湿度整数百分比（`湿度 22%`）；日出/日落 `HH:MM`；趋势图高低温如 `高 7.1°C`、`低 -2.8°C`，风力形如 `白天 西北风 3-4级`、`夜间 西北风 微风`。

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
mkdir -p /mnt/us/weather
# kindle/* -> /mnt/us/weather/
# version.txt 会在首次更新时由服务端自动拉取
touch /mnt/us/weather/enabled
```

> 当前默认模式不需要 `clocks/` 与 `tiles.pos`；`clocks/` 仅保留给旧版分钟时钟方案参考。

3. 安装书库脚本入口与开机自启：

```sh
# 书库脚本：复制 kindle/WeatherViewer.sh 到 /mnt/us/documents/
# 开机任务需写 rootfs：
mntroot rw
cp kindle/weatherviewer.conf /etc/upstart/weatherviewer.conf
mntroot ro
```

4. 重启 Kindle（或点书库里的 **Weather Viewer** 脚本）即可进入看板；`enabled` 存在时开机自动启动。

### 最大省电模式行为

- **启动**：`start.sh` → `setsid` 启动 daemon；停 `lab126_gui otaupd phd tmd x todo mcsd`、`preventScreenSaver 1`、`disableScreenOff 1`、`flIntensity=0`；立即强制更新一次（拉图 + 上报电量，完成后 10s 关 WiFi），然后进入长休眠循环。
- **长休眠**：`seconds_to_next_window` 计算到下一轮 `:04:30`/`:34:30` 的秒数，`rtcwake -d /dev/rtc1 -m no -s <秒>` + `echo mem > /sys/power/state`；**没有分钟级唤醒，也没有本地时钟刷新**。
- **WiFi 窗口**：`WIFI_PRE_SECONDS=30`（`:04:30`/`:34:30` 开 WiFi）→ `:05:00`/`:35:00` 上报电量 → 等 `version.txt` 变化（最多 6 次×4s）→ 拉 `latest.png` → FBInk GC16 全屏 → 完成后 `POST_WIFI_SECONDS=10` 关 WiFi → 立即休眠到下一轮。连接/更新失败每 8s 重试，首次尝试后最多 240s。
- **提前唤醒保护**：`window_due()` 只接受 `[-5s, +30s]` 的窗口；在非窗口时间被电源键/USB 唤醒时，短暂等待 USB 枚举，若不匹配则继续休眠，不会误开 WiFi。
- **背光**：全程 `flIntensity=0`（无背光脉冲）；退出看板/`stop.sh`/USB 退出时恢复原亮度。
- **调试**：Kindle 上 `touch /mnt/us/weather/debug_awake` 后保持清醒且 WiFi 常开，并在刷新分钟执行更新，便于 SSH 调试。删除该文件恢复省电。
- **退出**：SSH `sh /mnt/us/weather/stop.sh`（恢复 GUI/背光并退出）；或删除 `/mnt/us/weather/enabled` 后重启不再自启。检测到 USB 数据主机时 daemon 会自动恢复原 UI 并退出（该路径只写 `/tmp`，不写 vfat）。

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
- 最大省电模式下画面**没有当前时间**、**没有背光**（夜间需外部照明）；`clocks/` 分钟时钟方案已不在默认 daemon 中。
- 续航：前一代分钟时钟模式实测约 **0.76%/h**（约 5.3–5.5 天）；本次最大省电模式仍需 24h 实测，详见 `docs/verification.md`。
- 午夜 00:00–00:04 日期行仍显示前一天，下一次 `:05` 更新后恢复。
- 低电量警示按每次整图更新时的电量判断，最多延迟一个刷新周期。
- 节气表覆盖 2020–2040 年；超出范围的年份顶部不显示节气（可按同样格式扩展 `SOLAR_TERM_DATES`）。
- 农历表覆盖 2020-01-01～2040-12-31；超出范围不显示农历（可按同样格式扩展 `LUNAR_YEAR_DATA`）。
- USB 数据主机接入会自动退出到书库界面（实测可用）；如遇异常，可用 `stop.sh` 或拔线重启恢复。

## 许可与致谢

- 本项目代码：**MIT**（见 `LICENSE`）。
- 字体 Noto Sans CJK：**SIL Open Font License 1.1**（见 `server/fonts/OFL.txt` 与 `server/fonts/README.md`）。
- 致谢：中央气象台 nmc.cn（数据）、FBInk / KPM / Jobman / SpiderCat 等 Kindle 社区工具作者。
- 本项目与中央气象台、Amazon 无关；NMC 数据版权归原作者所有，请遵守其使用条款，仅作个人低频展示用途。
