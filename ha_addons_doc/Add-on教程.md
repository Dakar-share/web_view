# Web Screen Add-on 安装与配置教程

把任意网页（如 Home Assistant 仪表盘）转换成 MQTT 图像流，供 ESP32 等嵌入式屏端显示，并支持屏端回传触摸坐标。

- 支持平台：`aarch64`（arm64）、`amd64`（x86_64）；不支持 32 位 armv7
- 运行依赖：MQTT Broker（推荐 Home Assistant 官方 Mosquitto add-on）
- 镜像：`crpi-djclsl1v0hr7nb4m.cn-shenzhen.personal.cr.aliyuncs.com/dakar/web_screen:v0.9.0`

## 1. 环境要求

| 项目 | 要求 |
|---|---|
| Home Assistant | 支持加载项（Add-on）的 HA OS / Supervised |
| MQTT Broker | 已安装并启用，例如 Mosquitto add-on |
| 屏端 | 订阅图像 topic，按 `FFD8`/`FFD9` 重组 JPEG，发布触摸坐标 |
| 网络 | 本加载项使用 `host_network`，可直接访问局域网与 Broker |

## 2. 安装步骤

### 2.1 添加加载项仓库

- 打开 Home Assistant，进入「设置 → 加载项」
  ![进入 Add-ons 页面](img/addons-page.png)
- 点击右下角「加载项商店」
  ![打开 Add-on 商店](img/addon-store.png)
- 点击右上角三个点菜单，选择「仓库」
  ![添加仓库入口](img/repositories-menu.png)
- 填入本项目的仓库地址：
  - `https://github.com/Dakar-share/web_view`
- 点击「添加」确认
  ![添加仓库地址](img/add-repository.png)

### 2.2 安装加载项

- 点击右上角菜单，选择「检查更新」
  ![检查更新](img/refresh.png)
- 在列表中找到 `Web Screen`（slug：`web_screen`）
  ![查找 Add-on](img/find-addon.png)
- 点击「安装」，等待拉取镜像并完成安装
  ![安装 Add-on](img/install-addon.png)
  ![安装完成](img/installation-complete.png)

镜像为多架构清单，arm64 / amd64 主机会自动拉取对应版本，无需手动选择。若拉取时报
`no matching manifest for linux/amd64`，说明使用的是 v0.9.0 之前的单架构版本，请升级。

### 2.3 配置与启动

- 安装完成后进入「配置」标签页
  ![配置 Add-on](img/configuration.png)
- 按第 3 节填写参数，点击「保存」
- 回到「信息」标签页，点击「启动」
  ![启动 Add-on](img/start-addon.png)
- 在「日志」标签页确认输出 `MQTT connected` 和 `start capture web:...`
  ![运行状态](img/addon-running-status.png)

> 未填写 `SCREEN1_URL` 时加载项会打印提示并退出，这是正常保护行为。

## 3. 配置说明

### 3.1 MQTT 连接

| 参数 | 默认值 | 说明 |
|---|---|---|
| `MQTT_BROKER` | 空 | Broker 地址。与 Mosquitto add-on 同机时填 `core-mosquitto` 或 HA 的局域网 IP，不要填 `127.0.0.1` |
| `MQTT_PORT` | `1883` | Broker 端口 |
| `MQTT_USRNAME` | 空 | 用户名，无认证可留空 |
| `MQTT_PASSWD` | 空 | 密码，无认证可留空 |

### 3.2 屏幕参数（SCREEN1）

| 参数 | 默认值 | 说明 |
|---|---|---|
| `SCREEN1_URL` | 空 | 要显示的网页地址；为空则不启动采集 |
| `WEB1_VIEW_WIDTH` / `WEB1_VIEW_HEIGHT` | `480` / `480` | 浏览器视口（截图）分辨率 |
| `SCREEN1_WIDTH` / `SCREEN1_HEIGHT` | `480` / `480` | 屏端触摸坐标范围，与视口不同时会自动按比例换算 |
| `SCREEN1_USRNAME` / `SCREEN1_PASSWD` | 空 | 网页登录用；留空则跳过登录流程 |
| `SCREEN1_SEND_TOPIC` | `/homeassiatant/sensor_86/webshot` | 图像发布 topic |
| `SCREEN1_RCV_TOPIC` | `/homeassiatant/sensor_86/touch_x_y` | 触摸控制订阅 topic |
| `SCREEN1_DUMP_HZ` | `10` | 发送帧率（帧/秒），建议 8~10 |
| `SCREEN1_SEND_BUFFER` | `4000` | 单条 MQTT 消息的最大字节数，JPEG 会按此切块 |
| `SCREEN1_JPEG_QUALITY` | `85` | JPEG 质量，75~85 画质与带宽较均衡 |

> `SCREEN_URL_ENABLE_NUMBER` 为预留参数，当前版本按「已填写 URL 的屏幕」自动启用，不影响运行。

### 3.3 多屏配置

代码支持 `SCREEN1` ~ `SCREEN5`（每屏独立浏览器进程、独立 client id、独立 topic）。
当前 `config.yaml` 的 UI 只开放了 `SCREEN1`，如需多屏，请在 `config.yaml` 的 `options` 与
`schema` 中补充 `SCREEN2_*`、`WEB2_VIEW_*` 等字段后重新构建/安装，再在界面中配置。

## 4. 工作原理

```
网页 ──Chromium(headless)──▶ CDP 截屏 ──▶ JPEG 整帧 ──▶ 按 SEND_BUFFER 切块
                                                              │
                     MQTT Broker ◀── QoS0 PUBLISH（SEND_TOPIC）┘
                          │
                          ▼
              ESP32 按 FFD8/FFD9 重组并显示

ESP32 ──PUBLISH（RCV_TOPIC）──▶ Broker ──▶ 本加载项 ──▶ 浏览器点击
```

- 图像协议未做任何改动：一帧 JPEG 就是连续多条 QoS0 消息，**不要开启 retain**；
- 屏端启动时发送 `online,x,y`，加载项会触发一次页面刷新并**主动截一帧**，保证静态页面也有首帧；
- 断线重连后会自动补发一帧，避免屏端停留在旧画面；
- 触摸消息格式：`online,x,y`（首次）或 `update,x,y`（普通点击）；
- 页面画面不变时不会产生新帧，属正常行为（不占带宽）。

## 5. 性能参考

480x480、JPEG 质量 85、10Hz 时单屏实测：

| 指标 | 数值 |
|---|---|
| 带宽 | 约 0.32 MB/s（≈2.6 Mbps） |
| MQTT 消息速率 | 约 95~170 条/秒（取决于 `SEND_BUFFER`） |
| 同机端到端延迟 | p50 ≈ 50ms，p95 ≈ 70ms |
| CPU / 内存 | 约 0.6~0.8 核 / 约 400MB（主要由 Chromium 占用） |

调参建议：

- 屏端卡顿优先降 `SCREEN1_DUMP_HZ`（8Hz 观感几乎无差别），其次降 `SCREEN1_JPEG_QUALITY`；
- 多块屏订阅同一 topic 时，采集/编码只做一份，但 Broker 出方向带宽按屏数线性增加；
- 4 屏以上建议使用 5GHz WiFi 或有线回程。

## 6. 常见问题

| 现象 | 排查方向 |
|---|---|
| 启动后日志提示未配置 URL 并退出 | 填写 `SCREEN1_URL` 后重启加载项 |
| 屏端黑屏 / 无图像 | 确认 `SEND_TOPIC` 一致、Broker 可达；屏端发送 `online,x,y` 触发首帧 |
| 画面延迟持续增大 | 降低 `DUMP_HZ` 或 `JPEG_QUALITY`；确认屏端不是逐帧排队而是只显示最新帧 |
| 触摸无响应 | 确认 `RCV_TOPIC` 一致；查看日志中的 `get mqtt contor` 输出 |
| 中文显示为方块 | 镜像内置文泉驿字体，若页面需要 Noto CJK，请自行修改 Dockerfile 后重建 |
| 镜像拉取失败 / 无匹配架构 | 使用 v0.9.0 及以上（多架构）；32 位 armv7 不受支持 |
| 修改代码后不生效 | 加载项镜像与版本绑定，需重新构建并提升 `config.yaml` 版本号后再更新 |

更多运行细节请查看加载项「日志」标签页，或项目仓库
`https://github.com/Dakar-share/web_view`。
