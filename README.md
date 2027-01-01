# data_capture_sim

基于 **ESP32-S3-EYE** 的 IMU 人体动作数据采集系统：板端以 100 Hz 读取三轴加速度计，
通过 WiFi 实时上传到电脑上的 FastAPI 服务端，服务端存储到 SQLite 并提供 Web 监控页面；
支持 5 种动作采集协议、按需采集、实时拍照、摄像头直播、闭环事件，
以及可选的 **AI Agent**（中文自然语言指挥设备，见第七节）。

---

## 一、硬件

| 硬件 | 用途 |
|------|------|
| ESP32-S3-EYE 开发板 | 运行固件、采集与上传 |
| QMA6100P 三轴加速度计 | 板载，采集加速度（100 Hz，I2C） |
| OV2640 摄像头 | 板载，按需拍照（640×480 JPEG） |
| LCD 屏幕 | 实时显示状态 |
| 按钮 A / B / C / D | 启动采集、切换协议、闭环事件 |
| MicroSD 卡 | 本地 CSV 数据落盘 |
| 电脑（PC） | 运行服务端 `server/main.py` |

> 板端与服务端通过**同一局域网**通信，服务端 IP 用电脑的局域网地址（不能用 `127.0.0.1`）。

---

## 二、代码结构

```
data_capture_sim/
├── CMakeLists.txt              # ESP-IDF 顶层工程
├── sdkconfig.defaults          # 默认 SDK 配置
├── partitions.csv              # 分区表（factory 6 MB + spool 1 MB 离线补传 outbox）
├── .gitignore
├── README.md                   # 本文件
├── PROJECT_STRUCTURE.md        # 详细开发文档（代码结构、Git 流程、CI 说明）
├── reference_env.md            # 参考环境与补验登记（外部条件不具备时的复现口径）
├── check_secrets.py            # 机密回归检查（CI 硬门禁）
├── build_idf.bat / flash_idf.bat / launch_build.ps1  # 固件编译 / 烧录
├── start_server.bat / run_worker.bat                # 本机服务端 / 远程推理 worker
│
├── main/                       # 板端固件（ESP-IDF）
│   ├── main.c                  # 主固件
│   ├── outbox.c / outbox.h     # 第 14 周离线补传 outbox（SD 优先，SPIFFS 回退，断电不留半条）
│   ├── CMakeLists.txt
│   ├── Kconfig.projbuild       # 菜单配置（WiFi / 设备 ID / 上传地址 / Basic 认证）
│   └── idf_component.yml
│
├── personal_migration/         # 第 17 周：可单独拷走的口径模块（纯标准库）
│   ├── sensor_evidence.py      # 五态判据 / 原观测时间口径 / 补传标记 / msg_id 幂等
│   ├── replay_csv.py           # 替代输入场景：CSV 时间序列回放
│   ├── sample_stream.csv       # 回放样例（12 行）
│   └── test_module.py          # 独立自测（61 项断言，不依赖 FastAPI / SQLite / torch）
│
├── server/                     # 服务端（PC，Python/FastAPI）
│   ├── main.py                 # FastAPI 服务
│   ├── capture_service.py      # 按需拍照权限 / 会话 / 审计
│   ├── remote_worker.py        # 远程推理 worker（轮询 VPS /worker/pending 回写视觉/语音）
│   ├── voice_asr.py            # Vosk 离线语音识别封装
│   ├── download_voice_model.py # 下载 Vosk 中文小模型到 server/models/
│   ├── requirements.txt        # fastapi / uvicorn / httpx
│   ├── requirements-agent.txt  # 可选真实 LLM 依赖（OpenAI 兼容协议）
│   ├── requirements-voice.txt  # 可选离线语音识别依赖（vosk）
│   ├── requirements-vision.txt # 视觉推理依赖（torch 运行时 + torchvision）
│   ├── https_proxy.py          # 浏览器 HTTPS → 本机 Uvicorn HTTP 代理
│   ├── make_dev_https.ps1      # 生成本地开发 CA/证书
│   ├── start_https_proxy.bat   # 启动 8443 HTTPS 代理
│   ├── start_local_nokey.bat   # 强制关键词模式，不调用模型 API
│   ├── check_microphone.ps1    # 检查 Windows 输入端点与 Edge 麦克风策略
│   ├── dhcp_probe.py           # DHCP 排障探针
│   ├── agent/                  # AI Agent：自然语言 → 意图 → 受限工具
│   │   ├── api.py              # /api/v1/agent/chat · /clarify · /cancel
│   │   ├── nlu.py              # LLM 解析 + 本地关键词回退
│   │   ├── router.py           # 意图 → 工具分发
│   │   ├── config.py           # 模型档 / 设备白名单 / 等待回执超时
│   │   ├── prompt.py           # 系统提示词（意图与参数约束）
│   │   └── tools/              # 受限工具（查询 / 采集 / 拍照 / 上下文 / 控制）
│   ├── vision/                 # 视觉推理引擎（懒加载 TorchScript）+ 三档口径
│   ├── models/vision/          # 模型产物（v1.2.0，进仓库，clone 即可推理）
│   ├── train/                  # 数据合成 + 训练（复跑用，运行时不需要）
│   ├── usability_metrics.py    # 第 16 周同伴测试指标（真实同伴 n=2；0 样本不计算任何比率）
│   ├── test_receive.py         # 单元自测
│   ├── test_photos.py          # 拍照链路 + 画廊分页（offset / has_more）
│   ├── test_capture_permission.py  # 按需拍照权限 / 审计
│   ├── test_events.py          # 闭环事件
│   ├── test_voice.py           # 板端语音（不需要 vosk / 麦克风）
│   ├── test_agent.py           # AI Agent 自测（不需要 openai、不联网）
│   ├── test_vision.py          # 视觉推理 / 反馈 / 重拍（需要 torch）
│   ├── test_vision_inquiry.py  # 视觉主动询问闭环（打桩推理，不需要 torch）
│   ├── test_synergy.py         # 语音 + 视觉 + 实体协同（打桩识别，不联网）
│   ├── test_sources.py         # 多源五态判据 + 板端观测（不需要 torch）
│   ├── test_context.py         # 三层交互上下文 + 冲突规则（不需要 torch）
│   ├── test_reminders.py       # 主动提醒偏好 + 五种用户反馈 + 回退（不需要 torch）
│   ├── test_sync.py            # 第 14 周离线补传：msg_id 幂等 / 补传元数据 / 同步报告 / 注入
│   ├── test_faults.py          # 第 15 周确定性故障自测（固定时钟，F01–F14）
│   ├── e2e_server_check.py     # 端到端自检（真实 uvicorn + HTTP）
│   ├── e2e_ui_check.py         # 无头浏览器界面自检（304 项）
│   ├── e2e_offline_check.py    # 第 13 周离线/本地可用自检（外网不可达隔离）
│   ├── e2e_full_task.py        # 中期完整任务链路（原始记录 + 归因清单）
│   ├── e2e_device_check.py     # 真机（上板）脚本化验收
│   ├── e2e_live_check.py       # 直播自检
│   ├── e2e_acceptance.py       # 第 18 周验收脚本（纯标准库 CLI，现场与参考环境共用）
│   ├── demo_inquiry.py         # 造一条真实的视觉询问（演示/自测，不需要真机遮挡）
│   ├── demo_position.py        # 七源五态演示（--state all 等）
│   ├── demo_sync.py            # 第 14/15 周离线补传与故障注入演示脚本
│   ├── photos/                 # 照片目录（gitignore）
│   └── static/                 # Web 页面
│       ├── index.html
│       └── app.js
│
└── docs/                       # 详细设计、验收与工作记录（共 47 篇）
    ├── offline_sync_week14.md          # 第 14 周：断网告知与补传（outbox / 幂等 / 注入 / 追溯）
    ├── joint_test_week15.md            # 第 15 周：重复/迟到/过期任务治理与故障归属
    ├── usability_week16_protocol.md    # 第 16 周：同伴测试方案
    ├── usability_week16_report.md      # 第 16 周：体验报告（真实同伴 P01/P02，n=2；不补造数据）
    ├── personal_explanation_week17.md  # 第 17 周：个人迁移说明（sensor_evidence 模块）
    ├── acceptance_week18/README.md     # 第 18 周：验收合并报告（第 1–18 周证据索引）
    ├── release_candidate.md            # 第 18 周：发布候选冻结（v1.0.0-rc1 / week18-rc1）
    ├── usability/round2/               # 第 16 周：同伴测试观察模板、obs_P01.md/obs_P02.md 与 sessions.csv（P01+P02 共 10 行）
    ├── ai_agent_work_log.md
    ├── manual_capture_task.md
    ├── realtime_photo_capture.md
    ├── capture_permission_design.md
    ├── camera_live_stream.md
    ├── live_button_heap_fix.md
    ├── loop_trigger_callback.md
    └── …（其余按周设计、验收与排障记录，完整清单见 PROJECT_STRUCTURE.md）
```

### 数据链路

```
ESP32-S3-EYE                          电脑（PC）                         浏览器
QMA6100P (100Hz)       ──WiFi──▶       FastAPI (server/main.py) ──HTTP──▶ 监控页 /ui/
每 1s 打包 100 点 POST                   校验 → 存 SQLite                  每 0.8s 轮询刷新

按需采集：板端每 3s 轮询 /tasks/next  ◀── tasks 表 ◀────────────────────── 「采集一次最新数据」
每批 N 点 POST（manual，带 request_id）  写库与任务收尾同事务                任务状态 1s 刷新

拍照：建 camera 任务                  ──▶ 板端拍一帧 JPEG ──▶ 落盘 + photos 表   画廊缩略图
直播：长按按钮 A 开/关                 ──▶ 每 ~250ms 一帧（内存态，不落盘）      实时画面卡片
闭环：按钮 C 触发 ──▶ POST /events/trigger ──▶ events 表                  事件卡片
AI Agent：一句中文 ──▶ 意图 ──▶ 受限工具（复用上面同一条任务/查询链路）    /api/v1/agent/chat
```

---

## 三、快速开始

> 前置：板端与电脑同一 WiFi；电脑装好 Python 3.9+；ESP-IDF ≥ 5.4。

### ① 电脑端 —— 启动服务端

```bash
cd server
pip install -r requirements.txt   # 首次
python main.py                    # 监听 http://0.0.0.0:8000
```

不需要任何模型 API Key 时，可直接使用本地关键词模式：

```powershell
server\start_local_nokey.bat
```

记下电脑的局域网 IP：Windows 用 `ipconfig`，找 IPv4 地址（如 `192.168.1.100`）。

### ② 板端 —— 配置并烧录

```bash
idf.py set-target esp32s3        # 首次
idf.py menuconfig                # 配置 WiFi 和上传地址
idf.py build
idf.py -p COMx flash monitor     # COMx = 实际串口
```

> 分区表用根目录的 `partitions.csv`：8 MB flash 上给 app 6 MB。IDF 自带的
> `singleapp_large` 只有 1.5 MB，链接 LVGL + 摄像头 + 板端语音后会超出约 23 KB
> （`app partition is too small ... overflow 0x59a0`）。第一次用新分区表刷机时
> `idf.py flash` 会自动写入 `partition-table.bin`，`nvs` 偏移不变，原有 WiFi 配网数据不受影响。

`menuconfig` 里需要改的：

| 配置项 | 值 |
|--------|-----|
| `WIFI_SSID` / `WIFI_PASSWORD` | 你的 WiFi |
| `SENSOR_SERVER_URL` | `http://<电脑IP>:8000/api/v1/upload` |
| `SENSOR_DEVICE_ID` | 随便起一个，如 `esp32s3-eye-0001` |

### ③ 浏览器 —— 查看数据

- 监控面板：`http://<电脑IP>:8000/ui/`
- 健康检查：`http://<电脑IP>:8000/api/v1/health`

> Windows 防火墙可能会拦截 `8000/TCP`，放行「专用网络」即可。

### 本机 HTTPS 语音入口（没有 VPS 时使用）

板端继续访问明文 `http://<电脑IP>:8000/api/v1/upload`；如果从另一台电脑或手机
打开 Web 页面并使用麦克风，再启动一个只面向浏览器的 HTTPS 代理：

```powershell
# 1. 首次生成本地 CA 和带局域网 IP 的服务器证书
powershell -ExecutionPolicy Bypass -File server\make_dev_https.ps1 -LanIp 192.168.1.100

# 2. 后端仍按原方式启动：http://0.0.0.0:8000
python server/main.py

# 3. 另一个终端启动 HTTPS 代理：https://<电脑IP>:8443
server\start_https_proxy.bat
```

将 `server/certs/dev-ca-cert.pem` 安装为受控客户端设备的受信任根证书，再打开
`https://<电脑IP>:8443/ui/`。本机访问 `http://127.0.0.1:8000/ui/` 本身是安全上下文，
无需代理。代理不改变板端协议，也不要求 VPS。

### 板端语音（用板子自己的麦克风，推荐）

浏览器拿不到 ESP32-S3-EYE 的麦克风（Web Speech API 只认系统采集设备），所以板端语音
走「板子录音 → 电脑本地离线识别」：

```powershell
pip install -r server\requirements-voice.txt
python server\download_voice_model.py      # 约 42 MB，Vosk 中文小模型；慢可手动下 zip 再用 --zip
python server\main.py
```

板端按 **BOOT**（GPIO0）录 5 秒 → `POST /api/v1/voice` → 服务端 Vosk 识别 →
网页「语音助手 → 板端麦克风」卡片显示文字、自动填进输入框（勾选“自动发送任务”时直接执行）。
没有板子时可先用卡片里的「上传 WAV 自测」验证整条链路；没装 vosk 也能启动服务，
接口返回 `asr_unavailable` 并提示缺什么，音频照样保存在 `server/data/voice/`。
详见 [`docs/local_no_key_voice.md`](docs/local_no_key_voice.md)。

### 视觉推理（照片能不能用，入库即判）

模型（3.6 MB TorchScript）**已经在仓库里**，不需要下载；只缺运行时依赖：

```powershell
pip install -r server\requirements-vision.txt   # torch / torchvision / Pillow（CPU 版即可）
python server\main.py
```

照片 `POST /api/v1/photos` 入库后立刻推理，结果写进 `vision_results`：
`clear / blocked / degraded` 三分类 + 置信度，再按 0.75 / 0.55 两档折成
**可用 / 把握不足 / 未知** 三档结论（拒识时不给标签）。网页「摄像头」画廊每张缩略图
右上角有角标，「视觉」tab 能按 **正常 / 低分 / 错误 / 未知** 四类看样例、一键纠正、
对不可用的画面直接下发重拍任务，并统计**高分误判率**。

没装 torch 也能启动服务：`GET /api/v1/vision/status` 返回 `ready=false` 并说明缺什么，
照片照常入库，其它功能不受影响。详见 [`docs/vision_week8.md`](docs/vision_week8.md)。

### 视觉事件 → 主动询问（第 9 周）

判出**遮挡 / 不可用 / 未知 / 把握不足**时，服务端在入库那一刻主动登记一条询问
（`kind=vision_*` 的闭环事件），「视觉」tab 最上面就是待处理队列：

- **确认并重拍** → 事件收口，同时下发 `kind=camera` 任务，板端领到即重拍；
- **忽略** → 事件收口，不建任何任务；
- **无人处理** → 超过有效期（默认 300 s）自动判过期。

两道抑制闸门避免刷屏：同类型已有未终态询问不再催；距上一条同类型不足冷却秒数
（默认 120 s）不重问。**推理失败不询问** —— 缺模型是服务端能力问题，不是画面问题。
详见 [`docs/vision_week9.md`](docs/vision_week9.md)；中期完整任务测试的原始记录与
归因清单见 [`docs/midterm_full_task_test.md`](docs/midterm_full_task_test.md)。

### 多源状态区分（第 10 周，第 13 周扩为五态）

`uploads=0` 到底是没开始采、采失败了、还是采过但很久没更新？第 9 个分区
**「多源状态」**把七个源（惯性数据 / 环境照片 / 实时画面 / 语音留言 / 网络连接 /
时钟同步 / 位置）各自算成一个状态：

| 态 | 含义 |
|---|---|
| 未尝试（灰） | 没有任何成功、失败或无解证据 |
| 失败（红） | 最近一次证据是失败，并带原因 |
| 无解（橙） | 尝试过、链路正常，但本次没拿到结果（如网络在线、该 AP 未登记位置） |
| 成功（绿） | 最近一次证据是成功，且还在该源的陈旧阈值内 |
| 陈旧（黄） | 上次成功已超过阈值（IMU 90 s / 照片语音 1 天 / 直播 5 s / 网络时钟 180 s / 位置 300 s） |

**陈旧不等于失败**：主动暂停周期上报、断电、掉线都会让数据变陈旧，但最后一次采集
本身是成功的 —— 暂停中的惯性数据会明确写「不是故障」。

**无解也不等于失败**（第 13 周）：板子连着的那台 AP 没登记过位置时，网络是通的、
定位能力也没坏，只是这次没有结果。并进「失败」会让人去修一个没坏的东西；
并进「陈旧」是明明刚拿到新观测却说数据旧；并进「未尝试」是明明试过却说没试。
三句都是错话，所以单列一态、用橙色，文案固定写明「不是设备故障」。
观测表因此多出 `outcome`（`ok` / `fail` / `no_fix`）与 `origin`
（`device` 板端自报 / `server_derived` 服务端派生）两列；老固件不写 `outcome`
时按 `ok` 推导，升级不动板子。

板端固件新增 `obs_report_task`，每 60 s（以及 WiFi 重连后立刻）上报三条**观测**：
network（RSSI / IP / 关联状态）、clock（SNTP 是否同步）、imu（是否初始化 + 读失败
计数），走 `POST /api/v1/observations`。观测与数据证据谁更晚谁说了算，因此
「照片刚入库但板端报摄像头初始化失败」不会被数据盖掉。

`/api/v1/devices` **一字未改** —— 它每 0.8 s 被轮询，必须轻；明细走独立的
`GET /api/v1/sources?device_id=…`。详见
[`docs/multi_source_week10.md`](docs/multi_source_week10.md)。

**位置源（区域级，无经纬度）**：板端 `obs_report_network` 在既有 `esp_wifi_sta_get_ap_info`
里多带一个 `bssid`（小写冒号分隔），服务端收到 network 观测后查 `ap_locations` 表派生
一条 `origin=server_derived` 的 position 观测：命中 → `ok`（detail 为区域名）；未命中 →
`no_fix`（「该 AP 未登记位置」）；未带 bssid（未连接/老固件）→ 不派生。登记表在
「多源状态」页的「位置源 AP 登记」卡片人工维护（`GET/POST /api/v1/position/ap-locations`、
`DELETE /api/v1/position/ap-locations/{bssid}`，写操作需 operator/admin）；登记或注销后
仍连在该 AP 上的设备会立刻重算位置源。设计原文见
[`docs/position_source_design.md`](docs/position_source_design.md)（含 P0/P1 落地记录）。
**固件只做了编译验证（IDF v5.4.3，BUILD_EXIT=0），`bssid` 字段未上板实测。**

**时间口径（第 13 周）**：补传 / 延迟到达的观测**按原观测时间解释**，不用「刚刚收到」
冒充「刚刚发生」——板端 `ts_ms` 可信（达到 `EPOCH_SANE_MS`）且不超前服务端接收时刻时，
状态与上下文窗口都以 `ts_ms` 为准；未对时（1970 基准）或时钟超前时回退到服务端接收时刻
（容差 `SENSOR_CLOCK_SKEW_TOL_S`，默认 5 s）。`/api/v1/observations` 与 `/api/v1/context`
的原始明细都带 `observed_at` / `time_basis`（`device` 或 `received`）/ `time_basis_cn`。
旧固件上报的 `network` 观测不会被用来派生位置（只有带 `bssid` 的新观测才查 `ap_locations`）。

### 根据多源证据组织交互上下文（第 11 周）

五态回答了「每个源现在什么状态」，第 10 个分区**「交互上下文」**接着回答
**「凭什么这么说、还有什么没确认」**。数据摊成三层，层层可追溯：

| 层 | 是什么 | 主键形式 |
|---|---|---|
| 原始观测（L1） | 数据库里具体某一行 | `uploads#3` / `photos#2` / `observations#7` |
| 派生状态（L2） | 七源五态 + 数据年龄，带 `evidence_refs` 指回 L1 | `imu` / `camera` / … |
| 交互决策（L3） | 还没收口的询问、还没执行完的任务 | `events#req-…` / `tasks#req-…` |

**不要求设备端同时采样**：每个源各有自己的有效时间窗（IMU 90 s、照片语音 1 天、
直播 5 s、网络时钟 180 s、位置 300 s），只判「这条证据还在不在自己窗口内」，不做跨源时间戳
对齐 —— 板子没对时时 `ts_ms` 是 1970 起的开机秒数，拿来对齐只会算出假结论。

回复分成**已知事实**与**待确认信息**两段，每条都带证据来源、更新时间、时间窗与
规则号（十条规则 `R1`–`R10`，版本 `ctx-3`）。缺失（未尝试）只进待确认，不算故障；
四条冲突规则（摄像头失败但有新照片 / 网络通但没在采 / 报未对时但带可信 epoch /
询问未收口但源已恢复）命中就摆出来并说明「哪条更晚」，不静默取一条；主动暂停造成
的陈旧进「豁免」，明确写不是故障。冲突样例落 `context_conflicts` 表留档，逐行存
规则版本，同规则同类型 300 s 内去重、超 7 天清理。

`ctx-3` 的三条增量（第 11/13 周补齐）：

- **R3 时间口径**：可信且不超前的记录按原观测时间（`observed_at`）解释，补传回看当时；
  未对时 / 超前回退服务端接收时刻；原始明细新增 `evidence_type`（观测 / 模型推断）与
  `time_basis`。
- **R9 模型推断不是观测**：`vision_results` 作为 `origin=model_inference`、
  `is_model_inference=true` 的证据单列，文本写明「模型推断，不是观测事实，不解释为危险」；
  已知事实里以 `inference#vision_results#…` 单独列出，不与观测混写。
- **R10 待确认回答短期有效**：页面对待确认项点选回答 → `POST /api/v1/context/pending/answer`
  （未知 404、不可回答 409 `NOT_ANSWERABLE`）→ 写入 `context_answers` 表（TTL 默认 600 s，
  可环境变量 `SENSOR_CONTEXT_ANSWER_TTL_S` 调整）；回答进入 `clarified` 段和 `reply` 的
  「已澄清（用户回答，短期有效）：」；过 TTL 后该项重新回到待确认，不修改底层源状态。

AI 助手的 `query_context` 工具（问「为什么没有数据」「凭什么」「有没有矛盾」「设备在哪」）读的是
同一份 `reply`，页面与助手不会各说一套。`/api/v1/devices` 依旧**一字未改**。详见
[`docs/evidence_context_week11.md`](docs/evidence_context_week11.md)。

### 让用户纠错影响后续提醒（第 12 周）

第 9 周让系统会主动问人，第 11 周让它说清楚凭什么问，但用户回答完之后**下一次照旧**
—— 同一个误判会一直催。第 11 个分区**「提醒与纠错」**把用户说的话变成后续提醒真的
不一样：

| 动作 | 这条提醒本身 | 对后续提醒的影响 |
|---|---|---|
| 确认 | 收口已完成 | 下发一次重拍；**偏好不变** |
| 纠正 | 收口已完成 | 写人工纠正 + 该类型静默 600 s |
| 忽略 | 收口已取消 | 该设备冷却翻倍（封顶 3600 s） |
| 稍后 | 转「已受理」，**不收口** | 全局静默指定秒数，有效期顺延 |
| 恢复默认 | 不动任何提醒 | 偏好整体回默认（清静默与稍后） |

提醒触发要过**五道闸门**，顺序写死：关闭 > 稍后 > 纠正抑制 > 同类型未收口 > 冷却，
被挡下时日志写明是哪一道。偏好从环境变量搬进 `reminder_prefs`（一台设备一份，
可改、可查、**可回退**）；每次变更追加一版，**回退 = 用旧配置写新版本，历史一行不删**
—— 删掉版本号会让「上周为什么没提醒」永远查不清。

`GET /api/v1/reminders/compare` 以某版生效时刻切分、前后取**等长**窗口，比较提醒数、
**重复提醒数**、无人处理数、确认后的重拍任务结果与七源证据增量；变更前窗口内本来
就没有提醒时会明说「这次对照说明不了抑制效果」。偏好与抑制窗同时作为 `R7` 事实进
第 11 周的同一份 `reply`，静默窗内不再追问。`/api/v1/devices` 依旧**一字未改**。详见
[`docs/user_feedback_week12.md`](docs/user_feedback_week12.md)。

### 连接目标端推理与联网服务（第 13 周）

| 能力 | 运行位置 | 断网 / 无 Key 时 |
|---|---|---|
| 采集 / 拍照 / 直播 / 录音 / 观测上报 | 设备端 ESP32-S3-EYE（**无端侧推理**） | 局域网可用 |
| 视觉推理（可用性判别） | 近端边缘主机（电脑，本机 TorchScript 模型） | 可用；缺依赖 / 缺模型时 `ready=false` + 原因 |
| 离线语音识别 | 近端边缘主机（本机 Vosk 中文模型，无 Key） | 可用；缺库 / 缺模型时 `asr_unavailable` + 提示 |
| Agent 意图解析 | 本机关键词解析（默认）；可选联网 LLM 或本机 Ollama | 自动回退本地关键词 |
| 三分层上下文 / 提醒纠错 / 多源状态 | 近端边缘主机 | 可用 |
| Web 页面 | 近端边缘主机本地静态托管（无外链、无 CDN） | 可用 |

- **实际解析模式如实标注**：`/api/v1/agent/chat` 与 `/clarify` 的响应带
  `parser_mode`（`llm` / `keyword_fallback`）、`parser_model`、`fallback_reason`；
  页面 `#voiceNluState` 写 `data-parser-mode` / `data-fallback-reason`，按**实际**模式显示
  「LLM · 模型名」或「关键词回退」（附原因），不会把回退说成 LLM。
- **必须本地可用的交互**：`BOOT 键说话 → 板端录 5 s（屏显 Voice: rec 5s）→ POST /api/v1/voice →
  本机 Vosk 离线识别 → 页面填进输入框 → Agent 本地关键词解析 → 反馈`，全链无外网域名。
- **目标端推理缺口如实标注**：固件 `main/CMakeLists.txt` 没有任何端侧推理依赖，视觉 / 语音
  推理都发生在电脑端。`/api/v1/vision/status` 与视觉策略固定返回
  `runtime_location=near_edge_host_pc`、`runtime_location_cn=近端边缘主机（电脑）`、
  `target_device_inference=false`、`acceptance_note=近端边缘验证，目标设备验收待补`，页面
  「视觉」分区直接展示；**目标端真实推理接入记录待补（需上板），不以模拟输出替代**。
- **断网验收**（外网不可达隔离，本机无法物理拔网线）：`python server/e2e_offline_check.py`
  （5 项：静态无外链 / Agent 离线回退 + `fallback_reason` / 视觉运行位置 / 本机 TorchScript
  推理 / 本机 Vosk 离线识别）。运行位置清单、能力表、本机依赖探测、真实样本识别结果与局限见
  [`docs/runtime_capabilities_week13.md`](docs/runtime_capabilities_week13.md)。

### 断网时明确告知，恢复后正确补传（第 14 周）

- **板端离线补传 outbox**：断网 / 服务端 5xx / 429 时，周期批次、照片、观测与闭环事件按幂等键
  （`msg_id`，闭环事件用 `request_id`）入队（SD 优先、SPIFFS 回退，断电不留半条）；恢复后按序号
  FIFO 补传。屏幕明确告知当前状态：`NET:--`（断网）、`OUT:N`（待发条数）、`LOOP:QUEUED`（事件排队）。
  队列上限 64 条 / 512 KB，满时淘汰最旧并计数。
- **服务端幂等与补传元数据**：`uploads / photos / observations / voice_notes / sync_reports` 按
  `(device_id, msg_id)` 唯一，重发返回 `200 + idempotent:true` 且不重复入库；补传消息带
  `origin_at / received_at / backfill_s / time_basis / backfilled`（延迟 > `SENSOR_BACKFILL_FLAG_S`
  默认 15 s 才标「补传」，未对时不计延迟）。
- **同步报告 / 状态 / 故障注入 / 追溯**：`POST /api/v1/sync/report` 收板端 outbox 水位与链路自述；
  `GET /api/v1/sync/status` 聚合链路（injected / device_reported / server_observed / unknown）、
  outbox 与五类消息流水；`POST /api/v1/sync/inject` 提供真闸门（`offline` / `reject503` /
  `rate429`，真的拒绝请求并带 `X-Injected-Fault`）与仅展示（`queue_full_hint` / `switching_notice`，
  不拦请求、不宣称实现 4G 切换）；`GET /api/v1/trace` 按 `msg_id` / `request_id` 跨表追溯；
  `GET /api/v1/versions` 列各周口径与发布冻结值。
- **页面第 12 个分区「离线与补传」**（`#tab=sync`）：链路卡、板端待发（未上报时显示 null 而非 0）、
  消息流水（补传延迟 / 未对时不计）、故障注入、追溯查询与策略表。
- 设计、真机验收步骤与已知边界见 [`docs/offline_sync_week14.md`](docs/offline_sync_week14.md)。

### 重复 / 迟到 / 过期任务治理（第 15 周）

- **任务终态**：`completed / failed / timeout / cancelled`；新增
  `POST /api/v1/tasks/{request_id}/cancel`（非终态 → `cancelled`，重复取消幂等，之后不再下发）。
- **迟到数据只作历史**：任务已终态时仍接收上传 / 照片，但只留档 `late_for_task=1`（回执 `late:true`），
  **不回改任务状态**；`applied` 只在可信板端 `applied_at_ms ≤ expires_at` 时接受，否则
  `410 TASK_EXPIRED / TASK_CANCELLED` 并只写审计（`task_receipts`），不动 `device_control`。
- **乱序与过期保护**：旧回执不覆盖新状态；板端领取时校验 `expires_at`，过期不执行并回
  `fail(error=expired_locally)`；控制任务永不入 outbox。
- **确定性故障自测**：`server/test_faults.py`（固定时钟 `T0`、固定 id、无随机值）覆盖 F01–F14；
  联调口径与版本冻结表见 [`docs/joint_test_week15.md`](docs/joint_test_week15.md)。

### 可用性、个人迁移与第 18 周验收（第 16–18 周）

- **第 16 周可用性**：同伴测试方案 [`docs/usability_week16_protocol.md`](docs/usability_week16_protocol.md)
  与指标脚本 `server/usability_metrics.py`；2026-12-30/31 两位真实同伴 P01、P02 各完成 5 场景（真板 + VPS），
  `docs/usability/round2/sessions.csv` 10 行 + `obs_P01.md` / `obs_P02.md`；报告
  [`docs/usability_week16_report.md`](docs/usability_week16_report.md) 为 **n=2**（完成率 9/10、状态理解 10/10、
  误触发 0/10、恢复 2/2、等待中位数 121 s），小样本不外推，不补造参与者或数据；0 样本时脚本仍拒算。
- **第 17 周个人迁移**：`personal_migration/` 把五态判据、原观测时间口径、补传标记与 `msg_id` 幂等
  抽成纯标准库模块（不依赖 FastAPI / SQLite / torch），配 CSV 时间序列回放与 61 项独立断言；
  说明见 [`docs/personal_explanation_week17.md`](docs/personal_explanation_week17.md)。
- **第 18 周验收**：`server/e2e_acceptance.py`（纯标准库 CLI，现场与参考环境共用）——参考环境
  27 通过 / 0 失败 / 1 说明；**真机现场验收与外部条件项如实标「待补」**；发布候选冻结
  `v1.0.0-rc1` / 固件 `week18-rc1`。证据索引见
  [`docs/acceptance_week18/README.md`](docs/acceptance_week18/README.md) 与
  [`docs/release_candidate.md`](docs/release_candidate.md)，外部条件复现口径见 `reference_env.md`。

---

## 四、板端操作

### 按键

| 操作 | 功能 |
|------|------|
| 短按 A | 启动 / 停止 IMU 采集（SD 卡 CSV 落盘） |
| 长按 A（2s） | 开 / 关摄像头直播 |
| 长按 B（2s） | 循环切换动作协议 |
| 短按 C | 触发闭环事件 |
| 短按 D | 回应闭环事件 |
| 长按 D（2s） | 取消闭环事件 |
| 短按 BOOT（GPIO0） | 录 5 秒 → `POST /api/v1/voice` → 电脑本地识别 |

### 动作采集协议

长按 B 循环切换，共 5 种：

| 协议 | 动作 | 每组时序 |
|------|------|----------|
| Stand | 站立 | 3×（预备 3s + 20–30s + 间隔 5s） |
| Stairs | 上下楼 | 3×（预备 3s + 20–30s + 间隔 60s） |
| Bend | 弯腰 | 3×（预备 3s + 20–30s + 间隔 60–90s） |
| Jump | 跳跃 | 3×（预备 3s + 5–10s + 间隔 5–10s） |
| Fall | 跌倒 | 3×（预备 3s + 5–10s + 间隔 15–30s） |

另有 6 面标定模式：+X / -X / +Y / -Y / +Z / -Z，每面 10s。

### CSV 数据格式

```csv
label,timestamp_ms,accel_x,accel_y,accel_z
stand,1767123456789,0.02,-0.15,9.81
```

- `label`：动作标签（`stand` / `stairs` / `bend` / `jump` / `fall` / `idle`）
- `timestamp_ms`：epoch 毫秒时间戳
- `accel_x/y/z`：三轴加速度，单位 m/s²

---

## 五、Web 监控页

打开 `http://<IP>:8000/ui/`，主要功能：

| 功能 | 怎么用 |
|------|--------|
| 实时数据面板 | 自动刷新（0.8s），显示最新一批加速度 + 设备状态 |
| 历史记录 | 每批采集数据一行（批号 / 接收时间 / 点数 / 触发方式 / 任务号 / 来源），可翻页、按触发方式过滤；点「查看样本」看该批原始采样点 + 波形，并可导出 CSV |
| 语音助手 | 点顶部分区「语音助手」→ 输入文字，或点「开始录音」说话 → 确认识别文字后发送；支持澄清选项、自动播报、停止任务、停止播报、清空重输，并按 `request_id` 显示交互时序 |
| 采集一次最新数据 | 填样本数 / 采样率 → 点按钮 → 板端按需采集一批 → 结果实时显示 |
| 暂停 / 恢复周期上报 | 暂停后板端停止 1s 周期上传（采样和落盘照旧），到点自动恢复 |
| 拍一张照片 | 点按钮 → 板端拍 640×480 JPEG → 画廊显示缩略图，可看原图 / 删除 |
| 摄像头实时直播 | 长按板端按钮 A 开启 → 页面显示实时画面（2–4 fps） |
| 三维姿态视图 | 纯 Canvas 手写，拖拽旋转 / 滚轮缩放 / 双击复位 |
| 闭环事件 | 板端按钮 C 触发 → 页面显示「待处理」→ 可回应 / 取消 / 确认完成 |
| 多源状态 | 点顶部分区「多源状态」→ 七张源卡片各自的五态徽标 + 数据年龄 + 一句话归因，下面是板端观测历史（网络 RSSI / 对时 / 惯性自检 / 位置派生）与「位置源 AP 登记」卡片（当前 AP、登记/更新、注销） |
| 交互上下文 | 点顶部分区「交互上下文」→ 可解释回复（已知事实 / 待确认追问）+ 三层数据对照表（原始证据 ID → 派生五态 → 交互决策）+ 证据冲突与豁免 + 冲突样例留档 |
| 提醒与纠错 | 点顶部分区「提醒与纠错」→ 改提醒偏好（开关 / 冷却 / 有效期）+ 每条提醒四个动作（确认 / 纠正 / 忽略 / 稍后）+ 配置逐版 diff 与一键回退 + 修改前后等长窗口对照 |
| 离线与补传（第 14 周，第 12 个分区） | 链路卡（判断 / 依据 / 证据 / 窗口）+ 板端待发 outbox（未上报显示 null 不显示 0）+ 消息流水（原观测时间 / 补传延迟 / 实时或补传）+ 故障注入（真闸门 / 仅展示）+ 追溯查询 + 策略表 |
| 照片画廊分页 | 默认显示最近 12 张，点「加载更多」每次 +12 向前翻看更早照片（上限 200）；切设备回到第一页 |

---

## 六、HTTP 接口（常用）

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/v1/upload` | 板端上传传感批次（成功 201） |
| `GET` | `/api/v1/health` | 健康状态 + 汇总 |
| `GET` | `/api/v1/devices` | 设备列表 |
| `GET` | `/api/v1/latest?device_id=…` | 最近一次上报 |
| `GET` | `/api/v1/uploads?device_id=…&limit=20&offset=0` | 数据采集历史（每批一行，可按 `&trigger=manual\|periodic` 过滤） |
| `GET` | `/api/v1/uploads/{id}` | 单批详情：元数据 + 该批原始样本点（带 `t_abs_ms`） |
| `POST` | `/api/v1/tasks` | 创建采集/拍照/暂停任务 |
| `GET` | `/api/v1/tasks/next?device_id=…` | 板端领取任务 |
| `POST` | `/api/v1/tasks/{request_id}/cancel` | 取消未终态任务（→ `cancelled`，重复取消幂等；之后不再下发） |
| `POST` | `/api/v1/photos` | 板端上传照片（body = JPEG 字节） |
| `GET` | `/api/v1/photos` | 照片列表（新的在前；`limit` 1–200 默认 12、`offset` 分页，返回 `offset` / `has_more`，含已清理墓碑） |
| `GET` | `/api/v1/photos/{id}` | 取照片 |
| `GET` | `/api/v1/photos/{id}/verify` | 完整性核验：重读磁盘 JPEG、重算 SHA-256 与入库指纹比对（`OK`/`MISMATCH`/`BACKFILLED`/`PURGED`/`FILE_MISSING`） |
| `DELETE` | `/api/v1/photos/{id}` | 彻底删除照片（库行 + 文件同时删，含失效历史行）；删完写去向台账 |
| `POST` | `/api/v1/photos/cleanup` | 手动触发一次照片保留期清理（**隐私**：超期照片删 JPEG，库行转失效历史） |
| `GET` | `/api/v1/photos/deletions?device_id=…&reason=manual\|retention&limit=50` | 照片去向台账：每次「照片消失」一行，含理由、发起方 IP、删前是否已是墓碑 |
| `GET` | `/api/v1/photo-timer?device_id=…` | 定时轮拍配置与当前批次进度（未配置也返回 `exists=false` 的骨架） |
| `POST` | `/api/v1/photo-timer` | 启用/改配置定时轮拍（`interval_s` 60–86400、`batch_limit` 1–1000、`ttl_s` 30–600、可选 `retention_days`；同配置重复提交返回 `duplicate` 且不清零进度） |
| `POST` | `/api/v1/photo-timer/stop` | 停止定时轮拍（幂等：`stopped` 只在真的从运行中转停时为 `true`） |
| `POST` | `/api/v1/agent/chat` | AI Agent：一句中文 → 意图 → 受限工具 |
| `POST` | `/api/v1/agent/clarify` | 回答 AI 的反问（选完候选意图继续执行） |
| `POST` | `/api/v1/agent/cancel` | 按 Agent `request_id` 取消仍在等待设备回执的请求 |
| `GET` | `/api/v1/agent/status` | 当前解析引擎：真实 LLM 或关键词回退、模型名与回退原因，不返回密钥 |
| `POST` | `/api/v1/observations` | 板端上报一条多源观测（网络 / 时钟 / 惯性自检 / 位置），回执带该源当前五态 |
| `GET` | `/api/v1/sources?device_id=…` | 七个源的五态（未尝试 / 失败 / 无解 / 成功 / 陈旧）+ 数据年龄 + 归因；`device_id` 必填 |
| `GET` | `/api/v1/observations?device_id=…&source=…` | 板端观测历史（下钻排障） |
| `GET` | `/api/v1/position/ap-locations?device_id=…` | AP 位置登记表 + 当前设备最近 network 观测里的 AP（BSSID / RSSI / 已登记或未登记 / `current_hint`）+ 位置源当前五态 |
| `POST` | `/api/v1/position/ap-locations` | 登记 / 更新 AP → 区域名（BSSID 归一化为小写冒号分隔；`label` 必填 ≤64，`note` ≤200）；写操作需 operator/admin，在线设备立刻重算位置源（`recomputed_for`） |
| `DELETE` | `/api/v1/position/ap-locations/{bssid}` | 注销 AP（之后的观测派生 `no_fix`；在线设备立刻重算）；写操作需 operator/admin |
| `GET` | `/api/v1/context?device_id=…` | 交互上下文：三层对照 + 已知事实 + 待确认 + 冲突 + 豁免 + `reply`；`device_id` 必填 |
| `GET` | `/api/v1/context/conflicts?device_id=…&rule_id=C1&limit=20` | 冲突样例留档（带规则版本；`limit` 1–200） |
| `GET` `POST` | `/api/v1/reminders/prefs?device_id=…` | 提醒偏好：读当前版 + 默认值；写只认 `enabled`/`cooldown_s`/`ttl_s` |
| `GET` | `/api/v1/reminders/versions?device_id=…&limit=20` | 配置变化与回退记录，逐版带 `diff` |
| `POST` | `/api/v1/reminders/rollback` | 回退到某版（写**新版本**，历史不删；同版 `DUPLICATE`） |
| `GET` `POST` | `/api/v1/reminders/feedback?device_id=…&action=…` | 五种有限反馈：确认 / 纠正 / 忽略 / 稍后 / 恢复默认 |
| `GET` | `/api/v1/reminders/compare?device_id=…&version=N&window_s=…` | 前后**等长**窗口对照 + 多源证据增量 |
| `POST` | `/api/v1/sync/report` | 板端同步报告（设备鉴权）：outbox 水位、`event`、`link_state`、`fw_version / fw_build / spool_available`；带 `msg_id` 幂等 |
| `GET` | `/api/v1/sync/status?device_id=…` | 离线与补传状态聚合：链路判断（injected / device_reported / server_observed / unknown）、outbox、五类消息流水与策略 |
| `GET` | `/api/v1/sync/policy` | 原始数据保留口径与控制指令有效期 |
| `POST` | `/api/v1/sync/inject` | 故障注入（运维鉴权）：真闸门 `offline` / `reject503` / `rate429`，仅展示 `queue_full_hint` / `switching_notice`；新注入顶替旧注入 |
| `DELETE` | `/api/v1/sync/inject/{device_id}` | 手动清除注入（`clear_reason=manual`） |
| `GET` | `/api/v1/trace?q=…` | 按 `msg_id` / `request_id` / 行号跨表追溯 |
| `GET` | `/api/v1/versions` | 各周口径与发布冻结值：服务端版本、固件期望版本、规则版本、模型与页面哈希 |
| `GET` | `/ui/` | 监控面板 |

> 完整接口文档（含闭环事件、直播推流、控制状态等）见 `PROJECT_STRUCTURE.md`。
>
> **照片隐私保留**：照片默认只保留 7 天（`SENSOR_PHOTO_RETENTION_DAYS`，设 `0` 关闭），
> 且每台设备至少保留最近 10 张（`SENSOR_PHOTO_MIN_KEEP`）——注意这两条是**与**的关系：
> 只有当同设备已有 ≥10 张更新的照片时，超期的那张才会失效，所以照片很少时不会被自动清掉。
> 超期照片在列表 / 取图 / health / 上传成功时惰性清理，**磁盘 JPEG 删除、库行转失效墓碑**
> （`purged_at`），画廊里显示灰色「已自动清理」卡片，**元数据与 sha256 仍保留**，
> `POST /api/v1/photos/cleanup` 可立刻清一次。拍照任务还可带 `retention_days`（1–365）：
> 这一张按 `expires_at` 到期即失效，**不受**「至少保留 10 张」豁免。
> 超过硬上限 30 天（`SENSOR_PHOTO_MAX_AGE_DAYS`）的照片**无条件**失效（不看张数）；服务端常驻
> 线程每 3600 秒（`SENSOR_PHOTO_CLEANUP_INTERVAL_S`）自动清一次，不开页面也会定时删。
> 失效行取图返回 404 `PURGED`，不再参与视觉推理/反馈与计数；只有 `DELETE` 才把历史行彻底抹掉。
> 两类「照片消失」都会往 `photo_deletions` 台账追加一行（`GET /api/v1/photos/deletions` 可查），
> 所以事后能分清「过期自动销毁」和「有人点了删除」。
>
> **定时轮拍**：`POST /api/v1/photo-timer` 让服务端每隔 `interval_s`（60 s–24 h）替这台设备
> 建一条 `kind=camera` 任务，最多 `batch_limit` 张（1–1000），拍满自动停（`exhausted`）；
> 也可以随时 `POST /api/v1/photo-timer/stop`。**固件完全不参与** —— 板端只是照常轮询领任务，
> 所以断网/关机期间漏掉的拍次**不补拍**，只从当前时刻继续。定时任务用独立的
> `source=web_timer` 排队，不会和「立即下发」（`web_manual`）互相顶掉；照片 `origin=web_timer`，
> 画廊里能区分「人点的」和「定时拍的」。调度间隔由
> `SENSOR_PHOTO_TIMER_TICK_S`（默认 2 秒）控制。

---

## 七、AI Agent（可选：中文自然语言控制）

服务端内置一个**受限**智能体：把一句中文解析成**意图**，再分发给**受控工具**调用既有接口。
AI 不直接碰硬件，也不能凭空说「成功」——只有设备真实回传的数据才算证据。

支持 12 个意图：`query_history` / `query_latest` / `query_devices` / `query_health` /
`query_tasks` / `query_events` / `query_context` / `start_capture` / `take_photo` /
`respond_inquiry` / `pause_periodic` / `resume_periodic`。

| 说一句 | 实际动作 |
|--------|----------|
| 「看看最新的数据」「有哪些设备」「系统状态」 | 只读查询 SQLite，不动设备 |
| 「帮我采集一次数据」「采集 200 个点」 | 建 `kind=capture` 任务 → 等板端回传 → 有证据才报成功 |
| 「拍一张照片」 | 建 `kind=camera` 任务 → 等 JPEG 落盘 |
| 「这个询问选重拍」「确认 / 忽略这个询问」 | 调 `respond_inquiry` 回应板端/视觉主动询问（等同页面按钮） |
| 「暂停周期上报」「恢复上报」 | 建 `kind=pause`/`resume` 任务 → 等板端 `/applied` 确认 |
| 「为什么没有数据」「凭什么这么说」「有没有矛盾」 | 读 `/context` 的三层证据，回「已知事实 + 待确认」并列出冲突，不动设备 |
| 「设备在哪里」「查一下位置」「给我坐标」 | 读 `position` 源五态：有解只报区域名（无经纬度）；未尝试 / 无解 / 陈旧 / 失败时如实说明位置不足，**绝不编造坐标** |

- **防幻觉**：没有设备完成证据时状态是 `no_evidence`（`evidence` 恒为 `null`），绝不返回 `success`；
  连点第二次同样是 `no_evidence`（复用同一条任务，不重复建）。
- **权限**：只能操作 `AGENT_ALLOWED_DEVICES` 白名单内的设备，校验发生在工具执行之前。
- **降级可用**：未装 `openai`、无 key 或断网时自动退回**本地关键词解析**，接口照常可用，
  并在响应里如实标注 `parser_mode=keyword_fallback` 与 `fallback_reason`。
- **追问**：意图不明确或置信度低于阈值时返回 `type=clarification` + 候选 `options`，再用 `/clarify` 继续。

```bash
curl -X POST http://127.0.0.1:8000/api/v1/agent/chat \
  -H "Content-Type: application/json" \
  -d "{\"message\":\"帮我采集一次数据\",\"device_id\":\"esp32s3-eye-0001\"}"
```

响应：`{session_id, request_id, type, status, message, data, options, evidence, elapsed_ms,
parser_mode, parser_model, fallback_reason}`，其中
`status` = `success`（有设备证据）/ `no_evidence`（任务已提交但设备没回执）/
`not_found`（查无数据）/ `failure`（参数或权限错误）/ `ambiguous`（需要追问）/
`cancelled`（用户已停止）；`parser_mode` = `llm` 或 `keyword_fallback`（实际使用的解析方式），
回退时 `fallback_reason` 写明原因。
会话存在服务端进程内存里（TTL 15 分钟），重启即丢。

### 接入真实 LLM（可选）

不装也能用（走关键词回退）；要让它真正「听懂」自然语言：

```bash
pip install -r server/requirements-agent.txt   # 可选依赖，不进 CI
# 默认 AGENT_ENV=dev，读 OPENAI_API_KEY
# 本地 Ollama 离线：AGENT_ENV=local（默认 qwen2.5:7b @ localhost:11434/v1）
```

| 变量 | 默认 | 说明 |
|------|------|------|
| `AGENT_ENV` | `dev` | `dev` 开发模型 / `prod` 低温度稳定 / `local` 走 Ollama |
| `AGENT_NLU_MODE` | `auto` | `keyword` 强制完全本地、不调用模型 API；`auto` 无 Key 时自动回退；`llm` 使用已配置模型 |
| `OPENAI_API_KEY`（dev）· `AGENT_API_KEY`（prod） | 空 | 留空 ⇒ 回退关键词解析 |
| `AGENT_DEV_MODEL` / `AGENT_PROD_MODEL` / `AGENT_LOCAL_MODEL` | `gpt-4o-mini` / `gpt-4o-mini` / `qwen2.5:7b` | 模型名 |
| `AGENT_DEV_BASE_URL` / `AGENT_PROD_BASE_URL` / `AGENT_LOCAL_BASE_URL` | OpenAI 官方 / OpenAI 官方 / `http://localhost:11434/v1` | OpenAI 兼容端点 |
| `AGENT_ALLOWED_DEVICES` | `esp32s3-eye-0001` | 设备白名单，逗号分隔 |
| `AGENT_CONFIDENCE_THRESHOLD` | `0.7` | 低于此置信度触发追问 |
| `AGENT_CAPTURE_TIMEOUT_S` / `AGENT_PHOTO_TIMEOUT_S` / `AGENT_CONTROL_TIMEOUT_S` | `60` / `30` / `30` | 等设备回执的上限（秒） |

Web 页的「语音助手」分区已经接入同一套 Agent：文字和语音识别结果走同一个输入框；
录音、识别中间结果、任务执行、播报状态都会显示。录音与播报使用浏览器
`SpeechRecognition` / `SpeechSynthesis`，音频源是当前浏览器麦克风，运行位置是当前页面所在浏览器。
浏览器不支持识别（或麦克风权限拿不到）时，还可以用「板端麦克风」入口：板子录 5 秒上传，
电脑本地 Vosk 识别后同样填进输入框，见上一节。浏览器两条入口都不支持时仍可用文字入口。
停止操作会同时中止识别/播报、`Abort` 当前请求并通过
`/api/v1/agent/cancel` 通知服务端；页面用单调递增 generation 丢弃迟到结果。

自测 `python server/test_agent.py` **不需要 `openai`、不联网**（内部强制走关键词回退分支）。
页面右侧「语言解析」会按**实际响应**的模式显示：`LLM · 模型名` 才表示真实语言模型已解析，
`关键词回退` 表示本次响应由本地关键词解析（悬停可见 `fallback_reason`）。状态接口不会暴露 API Key。

无 Key 使用、录音步骤及 `not-allowed` 麦克风权限排查见
[`docs/local_no_key_voice.md`](docs/local_no_key_voice.md)。

---

## 八、服务端配置

可用环境变量覆盖默认值：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `SENSOR_HOST` | `0.0.0.0` | 监听地址 |
| `SENSOR_PORT` | `8000` | 端口 |
| `SENSOR_DB` | `server/data/upload.db` | SQLite 路径 |
| `SENSOR_TOKEN` | 空（不鉴权） | 可选上传鉴权（设备侧） |
| `SENSOR_AUTH_MODE` | `open` | 拍照权限模式：`open` 只记录不拦截；`token` 要求 Bearer |
| `SENSOR_OPERATOR_TOKEN` | 空 | token 模式：可发起按需拍照的角色 Token |
| `SENSOR_ADMIN_TOKEN` | 空 | token 模式：admin 角色（可拍照；删除权限预留，当前与 operator 同权） |
| `SENSOR_VIEWER_TOKEN` | 空 | token 模式：只读，拍照返回 403 |
| `SENSOR_PHOTO_DIR` | `server/photos` | 照片目录 |
| `SENSOR_PHOTO_RETENTION_DAYS` | `7` | 照片保留天数（**隐私**：超期自动失效、JPEG 删除留历史；`0` = 关闭自动清理） |
| `SENSOR_PHOTO_MIN_KEEP` | `10` | 每台设备至少保留的最近照片张数（即使全部超期也不删） |
| `SENSOR_PHOTO_MAX_AGE_DAYS` | `30` | 照片硬上限：超过无条件失效（覆盖最少保留豁免）；`0` = 关闭 |
| `SENSOR_PHOTO_CLEANUP_INTERVAL_S` | `3600` | 常驻定时清理间隔（秒），启动时先清一次 |
| `SENSOR_VOICE_DIR` | `server/data/voice` | 板端语音音频目录（`<request_id>.wav`） |
| `VOICE_MODEL_DIR` | `server/models/vosk-model-small-cn-0.22` | 离线识别模型目录，换模型时指这里 |
| `SENSOR_CLOCK_SKEW_TOL_S` | `5` | 设备 `ts_ms` 超前服务端接收时刻的容差（秒）；超过则回退按接收时刻解释 |
| `SENSOR_CONTEXT_ANSWER_TTL_S` | `600` | 待确认回答（`context_answers`）短期有效秒数，过期后该项重新列为待确认 |

数据库共 23 张表：`uploads`（上传批次）、`samples`（采样点）、`tasks`（任务）、`device_control`（暂停状态）、`photos`（照片记录）、`photo_timers`（定时轮拍调度意图：一台设备一行）、`photo_deletions`（照片去向台账：每次删除/自动失效一行，只追加）、`capture_sessions`（一次按需拍照一行：请求人/权限/时间/状态/照片）、`capture_audit`（采集权限事件流水，只追加）、`events`（闭环事件，含视觉主动询问）、`voice_notes`（板端语音识别记录）、`vision_results`（视觉结论）、`vision_feedback`（人工纠正）、`observations`（多源观测：网络/时钟/惯性自检/位置，带 `outcome` 与 `origin`）、`ap_locations`（AP 位置登记：BSSID → 区域名，位置源的区域级查表）、`context_conflicts`（证据冲突样例留档，带规则版本）、`context_answers`（待确认项的用户澄清回答，短期有效带 TTL）、`reminder_prefs`（每台设备当前生效的提醒偏好）、`reminder_pref_versions`（配置逐版留档，只追加）、`reminder_feedback`（用户反馈流水，带版本变化）、`task_receipts`（第 15 周：任务回执审计，只追加——ack/fail/applied/cancel 与 410 拒绝原因）、`sync_reports`（第 14 周：板端同步报告——outbox 水位、链路自述、固件版本）、`link_injections`（第 14 周：链路故障注入台账——真闸门/仅展示、到期或手动清除）。

---

## 九、自测命令

```bash
python server/test_receive.py      # 单元自测（校验/入库/查询/任务全流程）
python server/test_photos.py       # 拍照链路自测（含画廊 offset / has_more 分页）
python server/test_capture_permission.py  # 按需拍照权限/审计（39 项；open/token/agent/超时/遮挡/回填）
python server/test_events.py       # 闭环事件自测（33 项）
python server/test_agent.py        # AI Agent 自测（不需要 openai、不联网；位置五态/防编造坐标/实际解析模式）
python server/test_voice.py        # 板端语音自测（10 项；不需要 vosk/麦克风，合成音频 + mock 识别）
python server/test_synergy.py      # 语音+视觉+实体协同（44 项；真 WAV + 打桩识别，不联网）
python server/test_vision_inquiry.py  # 视觉主动询问闭环（16 项；打桩推理，不需要 torch）
python server/test_vision.py       # 视觉推理/反馈/重拍（15 项；需要 torch）
python server/test_sources.py      # 多源状态区分（五态判据 + 无解保鲜期 + 时间口径 + 位置派生/AP 登记，不需要 torch）
python server/test_context.py      # 交互上下文（三层对照 + R1–R10/ctx-3 + 模型推断单列 + 待确认回答，不需要 torch）
python server/test_reminders.py    # 提醒与纠错（偏好 + 五种反馈 + 回退 + 前后对照 + photo_id 幂等，不需要 torch）
python server/test_sync.py         # 第 14 周离线补传（11 组：msg_id 幂等 / 补传元数据 / 同步报告 / 注入 / 追溯 / 版本，不需要 torch）
python server/test_faults.py       # 第 15 周确定性故障自测（固定时钟 T0、固定 id；F01–F14，不需要 torch）
python server/e2e_server_check.py  # 真实 HTTP 端到端自检
python server/e2e_ui_check.py      # 界面自检（304 项；含离线与补传分区、画廊分页、七卡五态 + 位置登记 + 上下文回答/已澄清 + 实际解析模式，可选，无浏览器则 SKIP）
python server/e2e_offline_check.py # 离线/本地可用自检（5 项；外网端点与代理指向不可达端口）
python server/e2e_full_task.py     # 中期完整任务链路（35 项 + 原始记录/归因清单；需要 torch）
python server/e2e_device_check.py  # 真机验收（可选；无板则 SKIP）
python server/e2e_live_check.py    # 直播自检
python server/e2e_acceptance.py    # 第 18 周验收（默认 --base http://127.0.0.1:8000；参考环境与真机现场共用，真机项无板如实标 SKIP；运行记录写 docs/acceptance_week18/）
python personal_migration/test_module.py  # 第 17 周个人迁移模块独立自测（61 项；纯标准库）
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md  # 第 16 周可用性指标（真实同伴 P01/P02，n=2；0 样本不计算比率）
```

> 板端编译验证：`idf.py build`（根目录 `build_idf.bat` 会写 `build_log.txt`，末尾 `BUILD_EXIT=0` = 成功）。

---

## 详细文档

- **代码结构、Git 流程、CI 说明** → `PROJECT_STRUCTURE.md`
- **按需采集 + Web/三维视图** → `docs/manual_capture_task.md`
- **实时拍照** → `docs/realtime_photo_capture.md`
- **按需拍照权限 / 采集审计（第 7 周补齐）** → `docs/capture_permission_design.md`
- **摄像头直播** → `docs/camera_live_stream.md`
- **长按 Button A 没反应（8 KB 推流栈 / 内部 RAM 耗尽）** → `docs/live_button_heap_fix.md`
- **闭环事件** → `docs/loop_trigger_callback.md`
- **AI Agent（需求 · 修复 · 验证记录）** → `docs/ai_agent_work_log.md`
- **语音任务助手（入口 · 状态 · 取消 · 验收）** → `docs/voice_assistant_ui.md`
- **无 API Key 语音流程与麦克风权限排查** → `docs/local_no_key_voice.md`
- **视觉推理与反馈闭环（第 8 周：遮挡/可用性判别 · 拒识 · 人工纠正 · 高分误判）** → `docs/vision_week8.md`
- **视觉模型现状与升级方案（真实数据 · 微调 · 主动学习 · 结构化反馈）** → `docs/vision_model_upgrade_plan.md`
- **视觉事件 → 主动询问（第 9 周：登记 · 去重 · 冷却 · 确认重拍 · 忽略）** → `docs/vision_week9.md`
- **第 9 周交付总结（主动问人 · 全局可见 · 三通道协同 · 演示剧本 · 答辩口径）** → `docs/week9_synergy_delivery_summary.md`
- **中期完整任务测试（原始记录 53 条 + 归因清单）** → `docs/midterm_full_task_test.md`
- **多源状态区分（第 10 周：未尝试 · 失败 · 成功 · 陈旧 · 数据年龄 · 板端观测）** → `docs/multi_source_week10.md`
- **位置源方案 v2（七源五态 · no_fix · AP BSSID → 区域名 · 时间口径 · P0/P1 落地记录）** → `docs/position_source_design.md`
- **13 周交付对照表（课表要求 / 实现位置 / 验收证据 / 状态 + 每周证据索引）** → `docs/delivery_matrix.md`
- **多源证据交互上下文（第 11 周：三层对照 · 已知事实与追问 · 冲突规则 · 规则版本留档；ctx-3 增量：时间口径 · R9 模型推断单列 · R10 待确认回答）** → `docs/evidence_context_week11.md`
- **让用户纠错影响后续提醒（第 12 周：显式偏好 · 五种反馈 · 配置回退 · 前后对照）** → `docs/user_feedback_week12.md`
- **第 13 周运行位置清单、本地/联网能力表与断网验收记录（必须本地可用的交互 · 目标端推理缺口如实标注）** → `docs/runtime_capabilities_week13.md`
- **第 14 周断网告知与补传（outbox · msg_id 幂等 · 补传元数据 · 同步报告/状态/策略/注入/追溯/版本 · 页面第 12 分区）** → `docs/offline_sync_week14.md`
- **第 15 周重复 / 迟到 / 过期任务治理与故障归属（任务终态 · late_for_task · 410 回执 · 确定性故障自测 F01–F14）** → `docs/joint_test_week15.md`
- **第 16 周同伴测试方案与体验报告（5 个场景 · 匿名 CSV 模板 · 真实同伴 P01/P02，n=2，不补造数据）** → `docs/usability_week16_protocol.md`、`docs/usability_week16_report.md`
- **第 17 周个人迁移说明（sensor_evidence 模块 · CSV 时间序列回放 · 61 项独立断言）** → `docs/personal_explanation_week17.md`（模块在 `personal_migration/`）
- **第 18 周验收合并报告（第 1–18 周证据索引 · 参考环境 27 通过 / 真机现场待补）** → `docs/acceptance_week18/README.md`
- **第 18 周发布候选冻结（v1.0.0-rc1 / week18-rc1 · 模型与页面哈希）** → `docs/release_candidate.md`
- **参考环境与补验登记（外部条件不具备时的复现口径，不冒充真机实测）** → `reference_env.md`
- **单板定位方案（只用现有 ESP32-S3-EYE，不买硬件：WiFi RSSI 指纹 + 视觉地点识别）** → `docs/single_board_positioning_plan.md`
- **FTM 精准定位方案（需额外硬件的方案与边界）** → `docs/ftm_precise_positioning_plan.md`
- **VPS 公网部署说明** → `docs/vps_full_service_deploy.md`
- **第 9–12 周工作台账（分支 · 提交清单 · 验证条数 · 已知限制 · 待决事项）** → `docs/weeks9_to_12_work_log.md`
- **崩溃修复、上传修复等工作记录** → `docs/`
