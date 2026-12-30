# 项目结构与开发流程说明

> 项目：`data_capture_sim` —— ESP32-S3-EYE 板端 IMU 传感数据采集 + WiFi 上传 + 服务端存储与实时监控。

---

## 一、项目概览

本项目实现一条完整的 **"板端 → 服务端 → 浏览器"** 数据链路：

```
ESP32-S3-EYE 开发板           本地电脑 (PC)                浏览器
┌─────────────────────┐     ┌──────────────────────┐    ┌─────────────┐
│ QMA6100P 加速度计     │     │ FastAPI 接收服务        │    │ 实时监控页面   │
│ (100 Hz 采样)        │     │ (server/main.py)      │    │ (server/static)│
│  → 每 1s 打包 100 点  │──WiFi→│ → 校验 → 存 SQLite     │──HTTP→│ /ui/ 轮询展示  │
│  → JSON POST 上传     │     │ → 提供查询接口          │    │               │
└─────────────────────┘     └──────────────────────┘    └─────────────┘
```

- **板端**：ESP32-S3-EYE（ESP-IDF 框架），读取 QMA6100P 三轴加速度计，通过 WiFi 定时批量上传。
- **服务端**：FastAPI（Python），校验并存储数据到 SQLite，提供查询接口与监控页面。
- **前端**：纯静态 HTML/JS 监控面板，定时轮询服务端接口实时刷新。

---

## 二、代码结构

```
data_capture_sim/                  # 仓库根目录
├── CMakeLists.txt                 # ESP-IDF 顶层工程入口（project: data_capture_sim）
├── sdkconfig.defaults             # 默认 SDK 配置（目标芯片 esp32s3、单应用大分区、FATFS 长文件名、PSRAM、相机 JPEG、I2C）
├── .gitignore                     # 忽略 build/、sdkconfig、managed_components/、server/data/ 等
├── README.md                      # 使用说明（硬件、结构、快速开始、接口、自测命令、详细文档索引）
├── reference_env.md               # 参考环境与补验登记（外部条件不具备时的复现口径，不冒充真机实测）
├── check_secrets.py               # 机密回归检查（CI 硬门禁：真实 WiFi / 内网地址不得回到源码默认值）
├── build_idf.bat / flash_idf.bat / launch_build.ps1 # 固件编译（写 build_log.txt，BUILD_EXIT=0）/ 烧录 / 编译启动
├── start_server.bat / run_worker.bat                # 本机服务端启动 / 远程推理 worker 启动
│
├── main/                          # 板端固件（ESP-IDF 组件）
│   ├── main.c                     # 主固件
│   ├── outbox.c / outbox.h        # 第 14 周离线补传 outbox（SD 优先 / SPIFFS 回退；每条一个文件，先 .part 再 rename；上限 64 条 / 512 KB）
│   ├── CMakeLists.txt             # 组件注册 + 依赖声明（含 esp_video / esp_cam_sensor / spiffs）
│   ├── Kconfig.projbuild          # 菜单配置（WiFi / 设备 ID / 上传 URL / Basic 认证）
│   └── idf_component.yml          # 组件依赖（esp32_s3_eye；QMA6100P 驱动已内置在主固件里）
│
├── personal_migration/            # 第 17 周：可单独拷走的口径模块（纯标准库，不依赖 FastAPI / SQLite / torch）
│   ├── sensor_evidence.py         # 五态判据 / 原观测时间口径 / 补传标记 / msg_id 校验与幂等
│   ├── replay_csv.py              # 替代输入场景：CSV 时间序列回放
│   ├── sample_stream.csv          # 回放样例（12 行）
│   └── test_module.py             # 独立自测（61 项断言）
│
├── docs/                          # 项目文档（47 篇，含子目录）
│   ├── crash_analysis_and_fix.md       # 崩溃分析与修复记录（LVGL 栈溢出）
│   ├── psram_upload_fix.md             # 上传链路失效分析与修复（PSRAM 未启用）
│   ├── manual_capture_task.md          # 按需采集任务（Web 触发、request_id 贯穿、三维视图）
│   ├── manual_capture_task_acceptance.md # 验收手册：自检脚本 + 真机验收 + 逐条观测点/边界
│   ├── manual_capture_task_work_log.md # 按需采集任务的需求 · 交付 · 验证过程记录
│   ├── realtime_photo_capture.md       # 实时拍照（camera 任务 + JPEG 落盘 + 画廊/删除）
│   ├── camera_live_stream.md           # 摄像头实时直播（长按 Button A → 内存最新帧 → 页面实时画面）
│   ├── live_button_heap_fix.md         # 长按 Button A 无反应：8 KB 推流栈 / 内部 RAM 耗尽
│   ├── camera_bad_frame_fix_work_log.md # 相机坏帧/拍照失败治理：一轮基线 → 定位改写 → 修复 → 一轮验证
│   ├── camera_frame_truncation_fix_work_log.md # 直播/预览帧尾部截断（下半幅灰带/中段撕裂）：根因 → 修复 → 验证
│   ├── wifi_network_troubleshooting.md # WiFi 关联成功却拿不到 IP：DHCP 排查与静态兜底验证
│   ├── static_ip_fallback_fix.md       # 静态 IP 兜底复盘：条件编译缺陷 + sdkconfig 回写陷阱
│   ├── loop_trigger_callback.md        # 闭环事件：按键触发 → 本地反馈 → 远端显示 → 回应/取消
│   ├── capture_permission_design.md    # 按需拍照权限设计（第 7 周：open/token、capture_sessions/audit）
│   ├── ai_agent_work_log.md            # AI Agent（需求 · 修复 · 验证记录）
│   ├── ai_agent_event_loop_fix_work_log.md # Agent 事件循环修复：async 端点里同步阻塞 NLU
│   ├── voice_assistant_ui.md           # 语音任务助手（入口 · 状态 · 取消 · 验收）
│   ├── local_no_key_voice.md           # 无 API Key 使用流程与麦克风 not-allowed 排查
│   ├── vision_week8.md                 # 视觉推理与反馈闭环（可用性/遮挡判别 · 拒识 · 人工纠正 · 高分误判）
│   ├── vision_model_upgrade_plan.md    # 视觉模型现状与升级方案（真实数据 · 微调 · 主动学习 · 结构化反馈）
│   ├── vision_week9.md                 # 视觉事件 → 主动询问（登记 · 去重 · 冷却 · 确认重拍 · 忽略）
│   ├── midterm_full_task_test.md       # 中期完整任务测试：53 条原始记录 + 12 阶段归因清单
│   ├── multi_source_week10.md          # 多源状态区分（未尝试/失败/成功/陈旧 · 数据年龄 · 板端观测）
│   ├── position_source_design.md       # 位置源方案 v2：七源五态 · no_fix · AP BSSID→区域名 · P0/P1 落地记录
│   ├── single_board_positioning_plan.md # 单板定位方案（不买硬件：WiFi RSSI 指纹 + 视觉地点识别）
│   ├── ftm_precise_positioning_plan.md # FTM 精准定位方案（需额外硬件的方案与边界）
│   ├── evidence_context_week11.md      # 多源证据交互上下文（三层对照 · 已知事实与追问 · 冲突规则 · 规则版本留档）
│   ├── user_feedback_week12.md         # 让用户纠错影响后续提醒（显式偏好 · 五种反馈 · 配置回退 · 前后对照）
│   ├── runtime_capabilities_week13.md  # 第 13 周：运行位置清单 · 本地/联网能力表 · 断网验收记录 · 目标端推理缺口
│   ├── offline_sync_week14.md          # 第 14 周：断网告知与补传（outbox · msg_id 幂等 · 同步报告/注入/追溯）
│   ├── joint_test_week15.md            # 第 15 周：重复/迟到/过期任务治理与故障归属（F01–F14）
│   ├── usability_week16_protocol.md    # 第 16 周：同伴测试方案（匿名 · 知情同意 · 5 个场景）
│   ├── usability_week16_report.md      # 第 16 周：体验报告（当前 n=0，不计算比率、不补造）
│   ├── personal_explanation_week17.md  # 第 17 周：个人迁移说明（sensor_evidence 模块 · CSV 回放 · 61 项断言）
│   ├── release_candidate.md            # 第 18 周：发布候选冻结（v1.0.0-rc1 / week18-rc1 · 模型与页面哈希）
│   ├── acceptance_week18/README.md     # 第 18 周验收合并报告（第 1–18 周证据索引 · 真机现场待补）
│   ├── acceptance_week18/run_local_ref_20261221-111357.md # 参考环境验收原始记录（27 通过 / 0 失败 / 1 说明）
│   ├── usability/round2/observation_template.md # 第 16 周：同伴测试观察记录模板
│   ├── usability/round2/sessions.csv   # 第 16 周：匿名记录 CSV（当前仅表头）
│   ├── delivery_matrix.md              # 交付对照表（课表要求 / 实现位置 / 验收证据 / 状态）+ 每周证据索引
│   ├── program_12week_remediation_plan.md # 12 周交付整体整改方案（D1–D4 缺口与 L0–L3 整改）
│   ├── event_ui_accuracy_fix_plan.md   # 事件页显示准确性方案（计数缺失不冒充总数等）
│   ├── week9_10_gap_and_plan.md        # 第 9/10 周缺口核查与整改计划
│   ├── week9_synergy_delivery_summary.md # 第 9 周交付总结（主动问人 · 全局可见 · 三通道协同 · 答辩口径）
│   ├── weeks9_to_12_work_log.md        # 第 9–12 周工作台账（分支 · 提交清单 · 验证条数 · 已知限制 · 待决事项）
│   ├── voice_vision_device_synergy.md  # 语音/视觉/实体三通道协同（P1 落地记录）
│   └── vps_full_service_deploy.md      # VPS 公网部署说明（完整服务 / 远端推理 worker）
│
└── server/                        # 服务端（PC 上运行，Python/FastAPI）
    ├── main.py                    # FastAPI 服务（约 1.07 万行：接收 + 存储 + 查询 + 任务 + 照片 + 闭环事件 + 语音 + 视觉 + 多源状态 + 交互上下文 + 提醒纠错 + 离线补传/任务治理）
    ├── capture_service.py         # 按需拍照权限 / 会话 / 审计
    ├── remote_worker.py           # 本机推理 worker（轮询 VPS /worker/pending → 本机视觉/语音 → 回写；run_worker.bat 启动）
    ├── requirements.txt           # 依赖（fastapi、uvicorn、httpx）
    ├── requirements-agent.txt     # 可选真实 LLM 依赖（OpenAI 兼容协议）
    ├── requirements-voice.txt     # 可选离线识别依赖（vosk）
    ├── voice_asr.py               # Vosk 封装：WAV/PCM 归一化、重采样、识别、引擎状态
    ├── download_voice_model.py    # 下载 Vosk 中文小模型到 server/models/
    ├── https_proxy.py             # 浏览器 HTTPS → 本机 HTTP Uvicorn 代理
    ├── make_dev_https.ps1         # 本地 CA + 局域网 IP 开发证书
    ├── start_https_proxy.bat      # 启动浏览器 HTTPS 入口
    ├── start_local_nokey.bat      # 强制本地关键词模式，不调用模型 API
    ├── check_microphone.ps1       # 检查 Windows 输入端点、隐私与 Edge 策略
    ├── dhcp_probe.py              # DHCP 排障探针
    ├── test_receive.py            # 本地联调自测脚本（含按需采集任务全流程）
    ├── test_photos.py             # 拍照链路自测脚本（临时库 + 临时照片目录）
    ├── test_capture_permission.py # 按需拍照权限/审计自测（open/token/agent/超时/遮挡/回填）
    ├── test_events.py             # 闭环事件自测脚本（临时库，33 项断言）
    ├── test_agent.py              # AI Agent 自测（不需要 openai、不联网）
    ├── test_voice.py              # 板端语音自测脚本（合成音频 + mock 识别，不依赖 vosk，10 项断言）
    ├── test_vision.py             # 视觉推理与反馈闭环自测（分档阈值 / 反馈幂等 / 重拍 / 降级，需 torch）
    ├── test_vision_inquiry.py     # 视觉主动询问闭环自测（打桩推理，不需要 torch，16 项断言）
    ├── test_sources.py            # 多源状态区分自测（五态判据 + 无解保鲜期 + 时间口径 + 位置派生/AP 登记 + 鉴权，不需要 torch，33 项断言）
    ├── test_context.py            # 交互上下文自测（三层引用 + 各源时间窗 + R1–R10/ctx-3 + 模型推断单列 + 待确认回答，不需要 torch，21 项断言）
    ├── test_reminders.py          # 提醒与纠错自测（五道闸门 + 五种反馈 + 版本回退 + 等长窗口对照 + photo_id 幂等，不需要 torch，19 项断言）
    ├── test_synergy.py            # 语音 + 视觉 + 实体协同自测（44 项；真 WAV + 打桩识别，不联网）
    ├── test_sync.py               # 第 14 周离线补传自测（11 组：msg_id 幂等 / 补传元数据 / 同步报告 / 注入 / 追溯 / 版本）
    ├── test_faults.py             # 第 15 周确定性故障自测（固定时钟 T0、固定 id、无随机值；F01–F14）
    ├── requirements-vision.txt    # 视觉推理依赖（torch 运行时 + torchvision 训练）
    ├── vision/                    # 视觉推理包：engine（加载/预处理/推理）+ decision（分档口径）
    ├── train/                     # 离线训练：vision_dataset（含退化合成）+ train_vision（训练/导出/报告）
    ├── models/vision/             # 视觉模型产物（.ts.pt 进仓库，labels.json 是阈值唯一口径）
    ├── e2e_server_check.py        # 真实 HTTP 端到端自检脚本
    ├── e2e_ui_check.py            # 无头浏览器界面自检（可选，需本机 Edge/Chrome，293 项断言）
    ├── e2e_offline_check.py       # 第 13 周离线/本地可用自检（外网端点与代理指向不可达端口，5 项断言）
    ├── e2e_full_task.py           # 中期完整任务链路（真实 HTTP + 真模型，输出原始记录与归因清单）
    ├── e2e_live_check.py          # 摄像头直播自检（HTTP + 可选无头页面断言）
    ├── e2e_device_check.py        # 真机（上板）脚本化验收（无板则 SKIP）
    ├── e2e_acceptance.py          # 第 18 周验收脚本（纯标准库 CLI，现场与参考环境共用）
    ├── usability_metrics.py       # 第 16 周可用性指标计算（读 sessions.csv；0 样本不计算任何比率）
    ├── demo_inquiry.py            # 造一条真实的视觉询问（演示/自测，不需要真机遮挡）
    ├── demo_position.py           # 七源五态演示（如 --state all）
    ├── demo_sync.py               # 第 14/15 周离线补传与故障注入演示
    ├── photos/                    # 照片落盘目录（运行时生成，已 gitignore）
    ├── data/voice/                # 板端语音 wav 落盘目录（运行时生成，已 gitignore）
    └── static/                    # 实时监控页面（静态资源）
        ├── index.html             # 页面结构 + 样式（含任务卡片、闭环事件卡片、拍照画廊与三维视图画布）
        └── app.js                 # 轮询 + 渲染 + 任务跟踪 + 事件卡片 + 照片画廊 + Canvas 2D 三维姿态视图
```

### 2.1 根目录

| 文件 | 说明 |
|------|------|
| `CMakeLists.txt` | ESP-IDF 工程的顶层入口，引入 `$IDF_PATH/tools/cmake/project.cmake`，声明项目名 `data_capture_sim`。 |
| `sdkconfig.defaults` | 提交到仓库的默认配置：目标芯片 `esp32s3`、PSRAM/FATFS/摄像头/SNTP 等参数、`partitions.csv` 自定义分区。 |
| `partitions.csv` | 8 MB flash 的分区表：`nvs`(0x9000) / `phy_init`(0xf000) 保持 IDF 默认偏移，`factory` 给到 6 MB（IDF 自带的 `singleapp_large` 只有 1.5 MB，加入板端语音后链接超出 0x59a0）；`spool` 1 MB（0x610000，SPIFFS，第 14 周离线补传 outbox 的回退存储）。 |
| `.gitignore` | 忽略构建产物（`build/`、`build_stale*/`）、本地配置（`sdkconfig`）、托管组件（`managed_components/`）、服务端运行时数据（`server/data/`、`*.db`）、本机联调脚本/产物与一次性取证文件。 |
| `reference_env.md` | 参考环境与补验登记：外部条件不具备时用同版本参考环境复现并登记，明确区分「本地已做过的」与「仍待现场补的」，不把参考环境记录改称真机实测。 |
| `personal_migration/` | 第 17 周可迁移模块（`sensor_evidence.py` + CSV 回放 + 61 项独立自测），纯标准库，不依赖 FastAPI / SQLite / torch。 |
| `check_secrets.py` | 提交前机密回归检查（CI 硬门禁）：真实 WiFi 口令 / 内网地址不得回到源码默认值。 |
| `build_idf.bat` | 在后台运行 ESP-IDF 编译并把输出写入 `build_log.txt`（末尾 `BUILD_EXIT=0` = 成功）；自动探测 IDF 安装并清理 `MSYSTEM`。 |
| `flash_idf.bat` | 把固件烧录到 COM 口（默认 COM5，可传参）并写日志；不进入交互式 monitor。 |
| `launch_build.ps1` | 隐藏窗口启动 `build_idf.bat` 并记录启动时间戳。 |
| `start_server.bat` | 启动本机服务端（默认 `http://0.0.0.0:8000`；支持 `detach` 后台 / `stop` 停止）。 |
| `run_worker.bat` | 启动本机推理 worker（视觉 / 语音在本机推理后回写 VPS；支持 `--once` / `--status`）。 |

### 2.2 `main/` —— 板端固件（ESP-IDF 组件）

| 文件 | 说明 |
|------|------|
| `main.c` | 主固件，整合多项功能：QMA6100P 加速度计读取、WiFi STA 连接、SNTP 时间同步、SD 卡 CSV 落盘、LVGL 实时显示、六面标定，以及 **真实传感数据定时上传**（100 Hz 采样，每 1s 打包 100 个样本点 POST 上传）。另含 **任务链路**：`task_poll_task` 每 3s 轮询 `/api/v1/tasks/next`；`kind=capture` 由 `sampler_task` 按任务节拍采一批数据（期间暂停周期上报）并带 `request_id` 回传；`kind=pause/resume`（Web「暂停周期 / 恢复周期」）由 `task_apply_control()` 切换周期上报闸门（双时钟惰性到点恢复）并 `POST /applied` 确认生效。另含 **摄像头实时直播**：长按 Button A（2 s）开关 `live_stream_task`，每 ~250 ms 拍一帧 JPEG 并 `POST /api/v1/live`（服务端只在内存里留最新一帧），与按需单帧拍照共用相机并用 `s_camera_mutex` 串行化。另含 **闭环事件**（按键触发 → 本地反馈 → 远端显示 → 回应/取消）：`loop_module_init()` 把 GPIO3 配成**开漏**输出并起 `loop_led`（闪烁反馈，队列驱动、非阻塞）与 `loop_task`（1 s 一轮：发 trigger / 发 respond / 轮询远端状态）；按键 `BSP_BUTTON_3` = 触发、`BSP_BUTTON_4` = 单击回应（accept）/ 长按 2 s 取消（cancel），回调只置标志 + 闪灯 + 改屏，HTTP 全部交给 `loop_task`，与 `sampler_task`/`uploader_task`/`live_stream_task` 完全旁路。另含 **板端语音**：`voice_module_init()` 用板载数字 I2S 麦克风（GPIO41/42/2）在 `voice_task` 里录 5 s（16 kHz/16 bit 单声道，160 KB PSRAM），补 WAV 头后 `POST /api/v1/voice`；**BOOT 键（BSP_BUTTON_5 / GPIO0）** 触发，回调只投队列，初始化失败只告警、不影响采样/上传/任务/直播。另含 **多源观测上报（第 10 周）**：`obs_report_task`（优先级 2、5 KB 栈、1 s 一拍）每 60 s 把 `network`（RSSI + IP + 链路）/ `clock`（是否对时 + epoch）/ `imu`（驱动是否在位 + 累计读失败次数）三条自检 `POST /api/v1/observations`；WiFi 断开时**不发也不重试**（服务端靠证据陈旧推断断网），重连后立刻补报一轮。HTTP 同样只在这个专用任务里做，不进采样/上传/直播的共享循环。另含 **第 14 周离线补传**：断网/429/5xx 时入 outbox（SD 优先、SPIFFS 回退，见 `outbox.c`），恢复后 FIFO 补传并 `POST /api/v1/sync/report`，屏幕 `NET:--` / `OUT:N` / `LOOP:QUEUED` 明示状态。第 18 周发布候选 `week18-rc1` 已用 ESP-IDF v5.4.4 编译（`BUILD_EXIT=0`）并烧录 COM5（`FLASH_EXIT=0`），真机现场验收与外部条件项如实标「待补」（见 `docs/release_candidate.md`、`reference_env.md`）。 |
| `outbox.c` / `outbox.h` | 第 14 周离线补传 outbox：优先 SD（`/sdcard/outbox`），未挂载时回退 SPIFFS（`/spool/outbox`）；每条消息一个文件（先写 `.part` 再 `rename` 为 `.msg`，断电不留半条），文本头 + 原始 body；上限 64 条 / 512 KB（单条 ≤ 256 KB），满时淘汰最旧并 `dropped++`；`meta.txt` 持久化 `flushed / dropped / rejected`，重启后恢复；串口日志前缀 `[outbox]`。 |
| `CMakeLists.txt` | 通过 `idf_component_register` 注册组件（`SRCS "main.c" "outbox.c"`），并 `REQUIRES` 大量依赖（`json`、`esp_http_client`、`esp_netif`、`esp_wifi`、`sdmmc`、`fatfs`、`spiffs`、`esp_timer`、`esp_lcd`、`esp_video`、`esp_cam_sensor`、`esp_jpeg` 等；`PRIV_REQUIRES mbedtls` 做 Basic 认证的 base64）。 |
| `Kconfig.projbuild` | 定义 `menuconfig` 菜单：WiFi SSID/密码、设备 ID（`SENSOR_DEVICE_ID`）、上传 URL（`SENSOR_SERVER_URL`）、可选上传鉴权 Token（`SENSOR_TOKEN`）与 Basic 认证用户名/口令（`SENSOR_BASIC_USER` / `SENSOR_BASIC_PASS`，默认空）。真实值通过本地 `sdkconfig` 配置，**不入库**。 |
| `idf_component.yml` | ESP 组件注册表依赖：`espressif/esp32_s3_eye`（BSP）、`espressif/esp_video`（相机/视频，BSP 传递依赖）、`idf >= 5.4`。 |

### 2.3 `server/` —— 服务端（FastAPI）

| 文件 | 说明 |
|------|------|
| `main.py` | FastAPI 应用：接收上传、校验字段、写入 SQLite、提供查询接口、任务接口（含控制任务 `/applied` 与 `/api/v1/control`）、**摄像头直播内存接口（`/api/v1/live`）**、**板端语音接口（`/api/v1/voice`，含 latest/status/audio）**、**视觉推理/反馈/主动询问（`/api/v1/vision/*`）**、**多源状态区分（`POST /api/v1/observations` + `GET /api/v1/sources` + `GET /api/v1/observations` + `/api/v1/position/ap-locations`）**、**多源证据交互上下文（`GET /api/v1/context` + `POST /api/v1/context/pending/answer` + `GET /api/v1/context/conflicts`）**、**主动提醒与用户纠错（`/api/v1/reminders/prefs|versions|rollback|feedback|compare`）**、**离线补传与任务治理（第 14–15 周：`/api/v1/sync/report|status|policy|inject`、`/api/v1/trace`、`/api/v1/versions`、`/api/v1/tasks/{request_id}/cancel`）**、托管监控页面。 |
| `capture_service.py` | 按需拍照权限 / 会话 / 审计服务：`capture_sessions` + `capture_audit`、open/token 模式、角色校验与拒绝留痕（自 `main.py` 拆出）。 |
| `remote_worker.py` | 本机推理 worker：轮询 VPS `/worker/pending` → 本机跑视觉推理 / 语音识别 → `POST /worker/{vision,voice}` 回写；心跳写 `/data/worker_state.json`（180 s 阈值）；由 `run_worker.bat` 启动。 |
| `requirements.txt` | Python 依赖：`fastapi`、`uvicorn[standard]`、`httpx`（自测用）。 |
| `requirements-agent.txt` | 在基础依赖上增加 `openai`；真实 LLM 仍通过环境变量配置，不把密钥写入仓库。 |
| `requirements-voice.txt` | 板端语音的离线识别依赖（`vosk`）；不装只影响 `/api/v1/voice`，其它接口照常。 |
| `requirements-vision.txt` | 视觉推理依赖（torch 运行时 + torchvision 训练）。 |
| `voice_asr.py` | Vosk 封装：模型发现/懒加载、WAV 与裸 PCM 归一化、非 16 kHz 重采样、识别、引擎状态；缺库/缺模型时抛可读的 `AsrUnavailable`，由接口降级为 `asr_unavailable`。 |
| `download_voice_model.py` | 下载 Vosk 中文小模型（约 42 MB）到 `server/models/`，带进度、zip-slip 防护与 `--zip` 离线安装。 |
| `https_proxy.py` | 标准库实现的本地 HTTPS 反向代理：浏览器访问 8443，转发到 Uvicorn 的 HTTP 8000；板端上传协议不用改。 |
| `make_dev_https.ps1` | 为 `localhost` 和指定局域网 IP 生成本地 CA、服务器证书与私钥；输出位于 gitignore 的 `server/certs/`。 |
| `start_https_proxy.bat` | 默认将 `https://0.0.0.0:8443` 转发到 `http://127.0.0.1:8000`，端口可通过参数或环境变量覆盖。 |
| `start_local_nokey.bat` | 设置 `AGENT_NLU_MODE=keyword` 后启动服务；不读取 Key、不发送模型请求。 |
| `dhcp_probe.py` | DHCP 排障探针（WiFi 关联却拿不到 IP 时抓 DHCP 交互）。 |
| `check_microphone.ps1` | 只读诊断 Windows 麦克风隐私、活动输入端点与 Edge 企业策略，帮助定位 `not-allowed`。 |
| `test_receive.py` | 本地联调自测：用独立临时库验证「接收 → 校验 → 存储 → 查询」全流程，含可选鉴权分支与任务全流程（创建/领取/回执/回传/幂等/去重/超时/失败/控制任务 applied/暂停状态惰性归零），43 项断言。 |
| `test_photos.py` | 拍照链路自测（临时库 + 临时照片目录）：JPEG 上传校验/落盘/取图/列表/404+410/删除/camera 任务收尾/幂等，16 项断言。 |
| `test_capture_permission.py` | 按需拍照权限/审计自测（临时库 + 临时照片目录）：open 模式 actor/auth_mode/state、next→ack→photo 生命周期与幂等、fail/timeout、视觉 blocked、token 模式 401/403/operator 201、拒绝留痕、Agent 白名单与拒绝、历史回填，39 项断言。 |
| `test_events.py` | 闭环事件自测（临时库）：触发校验/板端重试幂等/状态机单向性（accept→ack、cancel→cancelled、confirm→completed）/终态不可回退/超 TTL 惰性过期/列表过滤与分页/设备侧鉴权/health 汇总，33 项断言。 |
| `test_voice.py` | 板端语音自测（临时库 + 临时音频目录，不需要 vosk/麦克风）：合成 WAV 上传、裸 PCM、幂等重试、`latest` 游标、回放、参数与体积闸门、缺引擎降级，10 项断言。 |
| `test_agent.py` | AI Agent 自测（临时库、不联网）：安全意图回退/强制 keyword 模式/设备白名单/防幻觉/澄清闭环/多轮上下文/慢 NLU 与在飞任务 `request_id` 取消/异常输入/意图映射（含第 11 周「为什么没有数据」→ `query_context`、位置/坐标问法 → `query_context` 且五态如实作答、全程不生成坐标），以及响应里的实际解析模式（`parser_mode` / `parser_model` / `fallback_reason`：关键词回退、LLM 模拟成功、LLM 调用失败回退、`/clarify` 同口径），26 项断言。 |
| `test_vision.py` | 视觉推理与反馈闭环自测（临时库 + 临时照片目录，**需要 torch**）：空库 status/分档阈值闭区间/黑图即推理/纹理图结构合法/伪 JPEG 只降级/幂等不重跑/列表过滤与参数校验/删照片结果联动/反馈校验与幂等/汇总口径/高分误判率/重拍任务/模型缺失降级/开关关闭，15 项断言。 |
| `test_vision_inquiry.py` | 视觉主动询问闭环自测（临时库，**打桩 `vision_engine.predict`，不需要 torch**）：正常照片不询问/遮挡自动登记/未终态去重/类型独立冷却线/忽略不建任务/确认下发 camera 重拍/终态不可回退且幂等/收口后可再问/冷却抑制/低分与拒识映射/推理失败不询问/TTL 过期后可再问/列表详情汇总口径一致/kind 过滤且 alert 不建任务/开关关闭与登记异常不影响上传，16 项断言。 |
| `test_sources.py` | 多源状态区分自测（临时库 + 临时照片目录，**不需要 torch**）：空库七源全 `never` 且缺参 400/上传即 `ok` 且 **`/devices` 字段集一字未变**/回拨时间即 `stale`/主动暂停的陈旧标注「不是故障」/采集任务失败即 `failed` 带原因再上传转 `ok`/照片成功·camera 任务惰性超时·失效张数/语音 `no_speech` 与成功的先后口径/内存帧 `ok→stale`/8 种非法观测体一律 400（含 `ok="false"` 字符串）与 detail 截断/网络 `ok→failed→恢复` 带 metrics/时钟未同步的 1970 时刻/观测与数据证据谁晚谁说话（双向）/保留清理只清本源/历史过滤与分页/设备隔离/五态计数合计 7/Token 鉴权/阈值环境变量覆盖；`outcome` 与 `no_fix` 的五态边界（同刻判失败、失败优先于无解、无解优先于陈旧、超期降级）、`ok` 与 `outcome` 矛盾的 400；位置源 P1：AP 登记校验/归一化/upsert、network(bssid)→position 派生 ok/no_fix（`origin=server_derived`）、无 bssid 或 network 失败不派生、登记/注销立刻重算在线设备、`/context` L1 origin + R8、登记写接口 token 模式 401/403/200；时间口径：补传按原观测时间、未对时/超前回退接收时刻、旧 network 观测不派生位置，33 项断言。 |
| `e2e_server_check.py` | 以子进程真实启动 uvicorn，用标准库 urllib 走真实 HTTP 完成端到端自检（含任务创建-领取-ack-回传-幂等，pause/resume 的 `/applied` 收尾与 `/devices` 暂停标注，以及闭环事件「触发 → 幂等重试 → 轮询 → 回应 → 确认完成 → 终态不可回退」9 项），23 项断言。 |
| `test_context.py` | 交互上下文自测（临时库 + 临时照片目录，**不需要 torch**）：空库七源全 `never` → 7 条事实 + 7 条追问 + 0 冲突且缺参/非法 `device_id` 400/三层引用链（L1 `表名#主键` ↔ L2 `evidence_refs` ↔ L3 `decision_id`）/各源独立时间窗（照片窗口内 + 400 s 前的上传窗口外）/`ts_ms` 未对时不可信 → 可信（按原观测时间；超前回退接收时刻；原始明细带 `evidence_type`/`time_basis`）/四条冲突 C1–C4 各自的触发与处置（C1「观测更晚」与「照片更晚」两个方向都钉）/主动暂停的陈旧进豁免而非冲突、恢复后豁免消失/缺失输入不算故障/每条记录都带 `rule_version`（ctx-3）/R9 模型推断单列（`origin=model_inference`、`is_model_inference=true`、事实 id 前缀 `inference#vision_results#`，不写成观测事实）/R10 待确认回答（`POST /context/pending/answer`、`context_answers`、TTL、`clarified` 段、reply「已澄清（用户回答，短期有效）：」、未知 404、不可回答 409 `NOT_ANSWERABLE`）/重复读取冲突留档去重/留档按规则过滤与 `limit` 边界/待办任务进 L3 且惰性超时后移出（与 `/tasks` 口径一致）/设备隔离（证据 ID 无交集）/**`/devices` 字段集一字未变**/`reply` 含每条冲突原文/超保留期样例惰性清理，21 项断言。 |
| `test_reminders.py` | 提醒与纠错自测（临时库 + 临时照片目录，**不需要 torch**）：打桩推理结果直接调 `_ask_vision_inquiry`，只钉偏好与反馈口径。默认版 = 环境变量口径且 version 0 不落库/显式 `patch` 只认三字段、越界与未知键 400/**五道闸门顺序**（冷却 → 回默认放行 → 同类型未收口）/同一照片同类型重放不重复提醒（`photo_id` 幂等，第 12 周补齐） /`confirm` 收口并真的建重拍任务且偏好不变/`correct` 写人工纠正 + 该类型静默、同类型再问被 `quiet` 挡住/`ignore` 冷却翻倍有上限/`later` 不终态 + 全局静默 + 有效期顺延/反馈进第 11 周已知事实（`R7`）且静默期内不再追问/`reset_default` 清静默与稍后且不动任何提醒/`enabled=false` 是最高优先级闸门/配置逐版留档带 `diff` 与原因、倒序翻页/**回退写新版本、内容等于旧版、历史不删、同版幂等、未知版 404、负数 400**/前后等长窗口 + 重复提醒次数 + 任务结果 + 七源证据增量（直播无历史给 `null`）/关闭提醒后提醒数为 0（抑制效果可量化）/非 `vision_*` 拒收 + 未知提醒 404 + 缺 `request_id` 400/设备隔离/**`/devices` 字段集一字未变**/反馈过滤与分页边界，19 项断言。 |
| `test_synergy.py` | 语音 + 视觉 + 实体协同自测（临时库，**不需要 torch**）：真 WAV 走真实入库/时长校验、ASR 打桩；语音「确认重拍」→ 恰好 1 个 camera 任务、忽略不建任务、无询问时「好」不误触发；固件侧 15 s / ASK / Button D 契约做静态断言，44 项断言。 |
| `test_sync.py` | 第 14 周离线补传自测（临时库，**不需要 torch**，11 组）：`msg_id` 幂等（同号重发 200 + idempotent 不重复入库、跨设备隔离）、补传元数据（原观测时间 / 接收时间 / 补传延迟 / 未对时不计）、同步报告、`/sync/status` 聚合、故障注入（真闸门 vs 仅展示）、注入权限、`/trace`、`/versions`、`/devices` 字段集不变。 |
| `test_faults.py` | 第 15 周确定性故障自测（临时库，**不需要 torch**）：固定时钟 `T0=1766300000.0`、固定 id、无随机值，覆盖重复 / 迟到 / 过期任务与乱序回执 F01–F14（含 `late_for_task`、410 `TASK_EXPIRED`/`TASK_CANCELLED`、取消接口、`applied` 的 `newer` 检查）。 |
| `e2e_ui_check.py` | 可选：用无头 Edge/Chrome 打开页面并 dump DOM（24 次），断言页面 JS 真正执行（设备下拉、trigger/request_id、波形点数、三维视图、任务与历史、控制与事件闭环，以及**语音分区的文字→Agent→结果/耗时链路、解析模式（`#voiceNluState` 写入响应实际 `data-parser-mode` / `data-fallback-reason`）、麦克风权限、录音/停止/播报入口和 request_id 时序**、照片失效墓碑卡片、**视觉 tab 的汇总/四类按钮/结果行与主动询问卡片：徽标、冷却与有效期策略行、确认并重拍/忽略两个动作、历史行、结果表「询问」列、确认后真的下发重拍任务且终态保留记录**、**多源状态 tab：徽标「1 个源失败」、五态计数、七张源卡片的 `data-source`/`data-state`（含第七源 `position` 初始 `never`）、失败原因与未对时标注、「陈旧不等于失败」提示、造一条 `outcome=no_fix` 后位置卡变橙并写出「不是设备故障」、板端观测历史行与无解 chip、位置源 AP 登记卡片（空态、老固件 bssid 提示、登记后 network 观测派生 position=ok、当前 AP / 登记表行 / 派生流水）**、**交互上下文 tab：造两条真冲突（刚入库照片 vs 板端报摄像头失败、报未对时 vs 上传带可信 epoch）后渲染规则条 R1–R10、`reply` 原文、三层对照表每源一行、已知事实/待确认追问/冲突/豁免四块列表、原始明细的类型与时间口径列（模型推断徽标 / 按原观测时间或按服务端接收时刻）与冲突留档表；断言待确认项带回答按钮（可回答项）、点选回答 → `POST /api/v1/context/pending/answer` → 页面「已澄清」块出现回答与 TTL、待确认列表移除该项且 `reply` 含「已澄清（用户回答，短期有效）：」；并断言重复读取不重复留档、`/devices` 字段集依旧没变**、**提醒与纠错 tab：改偏好写出第 1 版 → 四条待回应提醒各走一种反馈（纠正/稍后/忽略/确认）→ 恢复默认 → 回退到第 1 版 → 前后等长窗口对照；页面侧断言偏好 chip、四个动作按钮与纠正下拉、版本 diff 表与回退按钮、反馈流水表、七行指标表与六行多源增量表；并断言终态提醒拒收二次反馈（409）、同版回退幂等、未知版 404、`/devices` 字段集仍没变**），293 项断言（第 14–15 周补「离线与补传」分区与任务取消/状态展示，第 18 周补照片画廊分页）；未装浏览器时打印 SKIP。 |
| `e2e_offline_check.py` | 第 13 周离线 / 本地可用自检（临时库 / 临时目录，FastAPI TestClient 进程内）：把 `OPENAI_API_KEY`、`AGENT_DEV_BASE_URL` 与 HTTP(S) 代理全部指向不可达端点（`127.0.0.1:9`），断言静态页与脚本无任何外网 URL 且 `/ui/` 可访问、Agent 仍 200 并标 `parser_mode=keyword_fallback` + `fallback_reason`、视觉状态标 `runtime_location=near_edge_host_pc` / `target_device_inference=false` / 「近端边缘验证，目标设备验收待补」、有模型时跑一次真实本机 TorchScript 推理（无依赖时验降级原因）、有 vosk + 中文模型时跑一次真实本机离线识别（否则验降级提示），5 项断言。 |
| `e2e_full_task.py` | 中期完整任务测试（真实 uvicorn + 真实 HTTP + **真模型**，需要 torch）：A 冷启动 → B 周期上报 → C 按需采集 → D 暂停/恢复 → E 按需拍照 → F 视觉推理 → G 主动询问（确认重拍/问题仍在再问/忽略）→ H 人工纠正 → I 板端按键 → J Agent 采集 → K 删除联动 → L 收尾汇总，35 项断言、53 次 HTTP 往返；跑完打印**逐条原始记录表**与**阶段归因清单**（即 `docs/midterm_full_task_test.md` 第四/五节）。 |
| `e2e_live_check.py` | 摄像头直播自检（临时库 + 真实 uvicorn，`SENSOR_LIVE_TIMEOUT_S=1`）：推帧 201/单调 `seq`、状态 `active/尺寸/帧龄`、`/live/frame` 原样取回、只保留最新一帧、错误路径（400/413/404）、**不落盘不入库**（`photos` 总数 0 + 照片目录为空）、超时后 `active=false` 但仍可取最后一帧；有 Edge/Chrome 时再 dump 两次 DOM，断言实时卡片 `<img>`、「推流中 · 640×480」徽章与超时后的「已停止（保留最后一帧）」，28 项断言。 |
| `e2e_acceptance.py` | 第 18 周验收脚本（纯标准库 CLI：`--base` / `--device` / `--token` / `--label` / `--out-dir` / `--no-write` / `--json`）：现场与参考环境共用同一脚本，按 A1–A5 分组走真实 HTTP；参考环境记录 27 通过 / 0 失败 / 1 说明（板端自报 A5 待上板），真机现场验收如实标「待补」。 |
| `usability_metrics.py` | 第 16 周可用性指标：读 `docs/usability/round2/sessions.csv`，0 样本时不计算任何比率、不生成假指标（`--allow-empty` 才输出 n=0 报告），结果写 `docs/usability_week16_report.md`。 |
| `demo_inquiry.py` | 造一条真实的视觉询问（全黑 JPEG → `blocked`）：演示 / 自测，不需要真机遮挡。 |
| `demo_position.py` | 七源五态演示：`--state all`（橙 no_fix → 红 fail → 绿 ok）、`--state stale --db …` 演示超期降级。 |
| `demo_sync.py` | 第 14/15 周离线补传与故障注入演示脚本（经 HTTP 模拟板端走完整链路）。 |
| `e2e_device_check.py` | 真机（上板）脚本化验收：起真实服务（默认 `0.0.0.0:8000`），等板端周期上报出现后跑「建任务 → 领取 → ack → 采集窗口内周期上报为 0 → completed + upload_id → 周期恢复 → 历史可见」+「暂停周期（板端 applied → device_control 停止中 → 观察窗内 0 新周期批次 → 暂停中手动采集仍可用）→ 恢复周期」28 项断言；板端不在场时打印 `[SKIP]` 并以 0 退出。 |
| `static/index.html` | 监控页面结构（顶部常驻设备下拉 + 仅刷新、**10 个功能分区按钮（实时数据 / 历史记录 / 语音助手 / 采集任务 / 周期控制 / 摄像头 / 事件闭环 / 视觉 / 多源状态 / 交互上下文）**、采集参数表单、暂停时长 + 暂停周期/恢复周期按钮、数据卡片、样本表、波形画布、历史记录批次表 + 单批详情、**语音输入/录音/停止/播报控件 + 澄清选项 + request_id 时序**、任务卡片、周期控制卡片、手动/周期对照表、任务历史表、摄像头实时画面、拍照画廊、三维视图画布、**视觉 tab：汇总条 + 四类样例按钮 + 结果表（含「询问」列）+ 主动询问卡片（策略行 / 询问队列 / 历史表）**、**多源状态 tab：五态计数条 + 七张源卡片（状态徽标 / 数据年龄 / 判据说明，含橙色的「无解」）+「陈旧不等于失败」提示 + 板端观测历史表**、**交互上下文 tab：规则条 + `reply` 原文块 + 三层数据对照表（原始证据 ID / 派生五态 / 交互决策 / 时间窗 / 规则号）+ 已知事实·待确认·冲突·豁免四块列表 + 原始观测明细表 + 冲突样例留档表**）。 |
| `static/app.js` | 轮询逻辑（设备列表 / 最新数据 / 波形 / 三维视图 / 暂停状态 / 直播 / 闭环事件）、任务历史与数据历史、照片画廊与 Canvas、分区切换，以及**语音助手：Web Speech 识别/合成、文字与语音共用 Agent、澄清/重输、Abort + request_id 取消及服务端确认、迟到结果 generation 隔离、本地反馈/Agent 完成分段耗时与时序日志**、**视觉：结果表渲染与纠正弹层、主动询问队列（确认并重拍 / 忽略 / 受理，确认后跟踪重拍任务）、询问策略行与历史表；询问接口自带 try/catch，挂了不会把结果表一起清空**、**多源状态：七张源卡片与五态计数、板端观测历史；`/sources` 与 `/observations` 各自 try/catch，且只在切到该 tab 时按节流刷新，不进 800 ms 主轮询**、**交互上下文：三层对照表与四块列表（`ctxItem` 统一建 DOM）、原始明细与冲突留档表；`/context` 与 `/context/conflicts` 各自 try/catch，同样只在该 tab 可见时节流跟刷 —— 它会往审计表写留档，绝不能每 800 ms 打一次**、**提醒与纠错：偏好表单与闸门 chip、待回应提醒的四个动作按钮（纠正带标签下拉）、版本 diff 表与回退、反馈流水表、前后对照两张表；五个接口各自 try/catch，节流刷新**不回填表单**（否则用户正在输入的冷却值会被覆盖）**。 |

#### 服务端数据库（SQLite，二十三张表）

| 表 | 说明 |
|----|------|
| `uploads` | 每个上传批次一行，记录设备、来源、单位、起始时间戳、接收时间、样本数、来源 IP、原始 JSON（`payload`）、任务号（`request_id`）与触发方式（`trigger`）。 |
| `samples` | 每批内的每个采样点一行，记录 `ax/ay/az` 三轴加速度与相对时间偏移。 |
| `tasks` | 任务：`request_id`（主键，uuid4 hex）、设备、来源、单位、采样率/样本数、**类型 `kind`（`capture`/`pause`/`resume`/`camera`/`preview`）与暂停时长 `duration_s`**、**拍照来源 `origin`（`web_manual`/`web_timer`/`agent`/`device`）与按张保留期 `retention_days`**、状态、各状态时间戳、`expires_at`、关联 `upload_id` 与失败原因。 |
| `device_control` | 周期上报暂停状态（`device_id + source` 主键）：`periodic_paused`、`paused_until`、`request_id`、`updated_at`——「是否真的暂停」的真相源，由板端 `POST /tasks/{id}/applied` 写入。 |
| `photos` | 照片数据（`id` 主键、`device_id`、`request_id`、`ts_ms`、`received_at`、`bytes`、`width`、`height`、`ip`、`path`、`note`、**`origin`（快门来源）、`sha256`（入库指纹）、`expires_at`（按张过期时刻）**）：图片字节不入库，文件落在 `server/photos/<device_id>/<id>.jpg`。**隐私保留**：超过 `SENSOR_PHOTO_RETENTION_DAYS`（默认 7 天）**且**同设备已有 ≥`SENSOR_PHOTO_MIN_KEEP`（默认 10）张更新照片时，磁盘 JPEG 删除、库行转 `purged_at` 失效墓碑（画廊显示「已自动清理」，哈希与元数据保留）；显式 `expires_at` 到期则**无条件**失效；超 `SENSOR_PHOTO_MAX_AGE_DAYS`（默认 30 天）同样无条件失效。只有 `DELETE` 才物理删行。 |
| `photo_deletions` | 照片去向台账：一行 = 一次「照片从画廊消失」（`photo_id`、`device_id`、`request_id`、`bytes`/`width`/`height`、`reason`=`manual`/`retention`、`purged_before`（删前是否已是墓碑）、`file_deleted`（磁盘 JPEG 是否真的删掉）、`actor_ip`/`user_agent`（`retention` 无发起方）、`deleted_at`）。**为什么要独立成表**：`photos` 行被 `DELETE` 后库里再无痕迹，墓碑只证明「过期自动销毁」，不证明「有人点了删除」；台账与 `photos` 分离、只追加，`GET /api/v1/photos/deletions` 可按设备/照片号/理由回查。 |
| `capture_sessions` | 一次按需拍照一行（第 7 周）：请求人/权限/时间/状态/关联照片，回答「这张照片是谁要的、按什么权限拍的」。 |
| `capture_audit` | 采集权限事件流水（第 7 周，只追加）：授权/拒绝/拍照/失败等审计记录，供 `docs/capture_permission_design.md` 的拒绝留痕与回填口径使用。 |
| `photo_timers` | 定时轮拍调度（`device_id` 主键 = 一台设备一份配置）：`enabled`、`interval_s`（60–86400）、`batch_limit`（1–1000）、`ttl_s`（每条任务的 `timeout_s`）、`retention_days`（本批按张保留期）、`config_tag`（`timer-v1-<配置指纹>`，参数变则变）、`shot_count`/`skipped_count`/`failed_streak`、`last_error`、`next_due_at`、`expires_at`、`stop_reason`（`exhausted`/`stopped`/`expired`/`error`）、`actor`/`auth_mode`。**表里只是调度意图**：到点由后台线程建普通的 `kind=camera` 任务（`source=web_timer`、`origin=web_timer`），所以板端/画廊/保留策略走的是同一条链路，固件零改动。 |
| `events` | 闭环事件：`request_id` 主键（板端按键事件**由板端生成**；视觉主动询问由服务端生成）、`device_id`、`source`、`kind`（`alert` / `vision_blocked` / `vision_degraded` / `vision_unknown` / `vision_low`）、`status`（`pending`/`ack`/`cancelled`/`completed`/`expired`）、`created_at`、`device_ts_ms`、`responded_at`/`response`/`responded_by`、`closed_at`、`expires_at`、`ip`、`note`、**`photo_id`（视觉询问指向的照片，按键事件为 NULL）**。与 `tasks` **刻意分表**：`tasks` 的语义是「服务端派发、板端执行」，事件塞进去会被 `/tasks/next` 领回来形成回环。第 9 周的主动询问**复用本表与同一套状态机**，因此 TTL 过期、幂等响应、终态保护全部继承，不另造系统。 |
| `voice_notes` | 板端语音记录：`request_id`（唯一，板端生成，重试幂等）、`device_id`、`source`（`device`/`upload`）、采样率/时长/字节数、识别文字 `text`、`status`（`ok`/`no_speech`/`asr_unavailable`/…）、`engine`、`error`、`audio_path`（相对 `server/data/voice/`）、`ip`、`created_at`。音频字节不入库，文件按 `<request_id>.wav` 落盘。 |
| `vision_results` | 视觉结论（`photo_id` 主键 = `photos.id` ⇒ **一张照片永远只有一条结论**，重跑是 UPSERT）：`device_id`、`label`（`clear`/`blocked`/`degraded`，**拒识时 NULL**）、`score`、`decision`（`ok`/`low`/`rejected`）、`scene_label`/`scene_score`、`probabilities`（JSON）、`model_name`/`model_version`/`backend`、`latency_ms`、`error`（推理失败原因，照片本身照常入库）、`created_at`。列表与汇总都 `JOIN photos`：照片删了结论跟着消失。 |
| `vision_feedback` | 人工纠正（`photo_id` 主键 ⇒ 一张照片只留最新一条）：`verdict`（`correct`/`wrong`/`unknown`）、`corrected_label`（`verdict=wrong` 时必填）、`note`、`created_by`、`updated_at`。「高分误判率」= `decision=ok` 的样本里被人工判 `wrong` 的比例。 |
| `observations` | 板端多源观测（第 10 周）：`id`、`device_id`、`source`（`imu`/`camera`/`live`/`voice`/`network`/`clock`/`position`）、`ok`（**只收 bool 或 0/1**，`"false"` 字符串一律 400）、`outcome`（`ok`/`fail`/`no_fix`，缺省由 `ok` 推导）、`origin`（`device` / `server_derived`）、`detail`（截断 200 字）、`metrics`（JSON，重新序列化后 ≤1024 字节）、`ts_ms`（板端时刻，未对时就是 1970 基准的运行时长）、`received_at`（服务端接收时刻）、`ip`。时间口径：`ts_ms` 可信且不超前时按 `ts_ms` 解释（`time_basis=device`），否则回退 `received_at`（`time_basis=received`），容差 `SENSOR_CLOCK_SKEW_TOL_S`（默认 5 s），见 `server/main.py:301`/`:304`/`:319`/`:324`。它是**周期日志而不是命令**，所以刻意不做 `request_id` 幂等；按 `SENSOR_OBS_RETENTION_S`（默认 86400 s）在写入路径惰性清理，索引 `idx_obs_device_source (device_id, source, received_at)` 支撑「本源最近一条成功/失败」查询。 |
| `ap_locations` | AP 位置登记（第 10 周 P1，`bssid` 主键归一化为小写冒号分隔）：BSSID → 区域名 `label`、备注、更新时间与更新人。network 观测带 `bssid` 时查此表派生 `origin=server_derived` 的 position 观测（命中 → `ok`，未命中 → `no_fix`「该 AP 未登记位置」）；登记/注销后在线设备立刻重算。 |
| `context_conflicts` | 证据冲突样例留档（第 11 周）：`id`、`device_id`、`rule_id`（`C1`–`C4`）、**`rule_version`（逐行存当时的规则版本，口径改了旧样例仍解释得通；当前 `ctx-3`）**、`kind`（中文类型）、`sources`（逗号分隔）、`detail`（矛盾原文）、`resolution`（处置建议，含「哪条更晚」）、`evidence`（JSON 数组，指回 L1 的 `表名#主键`）、`detected_at`。写在**读 `/context` 的路径**上：冲突是偶发的，只有人来看的那一刻才知道它发生过。同 `device_id + rule_id + kind` 在 `SENSOR_CONTEXT_CONFLICT_DEDUP_S`（默认 300 s）内只留一条，超 `SENSOR_CONTEXT_CONFLICT_RETENTION_S`（默认 7 天）惰性清掉；索引 `idx_ctx_conflict_device (device_id, rule_id, kind, detected_at)` 同时支撑去重与倒序翻页。 |
| `context_answers` | 待确认项的用户澄清回答（第 11/13 周，R10）：`device_id`、`pending_id`（如 `conflict#C1`、`src#voice`）、`answer`（≤500 字）、`by`、`answered_at`、`expires_at`（`answered_at + SENSOR_CONTEXT_ANSWER_TTL_S`，默认 600 s）。只作**短期澄清事实**，不改底层源状态；TTL 内可改答（留最新一条），过期后该项重新回到待确认；`/context` 的 `clarified` 段与 `reply`「已澄清（用户回答，短期有效）：」由此表组装。 |
| `reminder_prefs` | 每台设备当前生效的提醒偏好（第 12 周，`device_id` 主键）：`version`、`config`（JSON：`enabled`/`cooldown_s`/`ttl_s`/`quiet_until`/`snooze_until`）、`updated_at`、`updated_by`、`reason`。**version 0 是隐式默认版，刻意不落库** —— 没人改过配置的设备不该在库里留一行「我什么都没改」。抑制窗存**绝对时刻**，到期只在判定时与 `now` 比较，不写回库（否则版本号会被刷成一堆无意义的自增）。 |
| `reminder_pref_versions` | 配置逐版留档（第 12 周，只追加）：`device_id`、`version`、`config`、`action`（`set` 显式改 / `feedback` 反馈推导 / `rollback` 回退）、`reason`、`changed_by`、`changed_at`；唯一索引 `idx_reminder_version (device_id, version)`。**回退 = 用旧配置写一个新版本，历史一行不删**（同 `git revert`）：删掉版本号会让「上周为什么没提醒」永远查不清。 |
| `reminder_feedback` | 用户反馈流水（第 12 周）：`device_id`、`request_id`、`kind`、`action`（`confirm`/`correct`/`ignore`/`later`/`reset_default`）、`detail`（对后续提醒做了什么）、`correction`（JSON：纠正标签 / 静默秒数 / 重拍任务号 / 照片已失效的说明）、`by`、**`version_before`/`version_after`**（把每条反馈和它造成的版本变化对上，确认动作两者相等）、`created_at`；索引 `idx_reminder_feedback_device (device_id, created_at)`。 |
| `task_receipts` | 任务回执审计（第 15 周，只追加）：`request_id`、`device_id`、`action`（ack/fail/applied/cancel 等）、`ok`、`status_code`、`code`、`detail`、`applied_at_ms`、`received_at`、`ip`、`source`；用于 410 `TASK_EXPIRED`/`TASK_CANCELLED` 拒绝留痕、乱序回执审计与迟到回执追溯，不改 `device_control`。 |
| `sync_reports` | 板端同步报告（第 14 周）：`device_id`、`event`（`reconnect`/`flush`/`upload`/`periodic` 等）、`link_state`、`pending`/`flushed`/`dropped`/`rejected`、`queue_limit`、`bytes_used`、`oldest_ts_ms`/`newest_ts_ms`、`detail`、`ts_ms`、`msg_id`、`spool_available`、`fw_version`/`fw_build`、`received_at`；带 `msg_id` 按 `(device_id, msg_id)` 幂等。 |
| `link_injections` | 链路故障注入台账（第 14 周）：`device_id`、`mode`（真闸门 `offline`/`reject503`/`rate429`，仅展示 `queue_full_hint`/`switching_notice`）、`reason`、`duration_s`、`expires_at`（NULL=不过期）、`created_by`、`created_at`、`cleared_at`、`clear_reason`（`manual`/`superseded`）；到期惰性失效，新注入顶替旧注入。 |

- **老库迁移**：`CREATE TABLE IF NOT EXISTS` 不会给已存在的表补列。`init_db()` 在 `executescript`
  之后用 `PRAGMA table_info(...)` 判断并 `ALTER TABLE` 补 `uploads.request_id` / `uploads.trigger`、
  `tasks.kind`（默认 `'capture'`）/ `tasks.duration_s`、**`events.photo_id`**，最后创建
  **部分唯一索引** `idx_uploads_request`（`WHERE request_id IS NOT NULL`）、
  `idx_tasks_device_kind`（支撑 `device+source+kind` 去重）与
  **`idx_events_device_kind`**（支撑视觉询问的「同设备同类型上一条」去重/冷却查询）。
  第 10 周的 `observations`、`ap_locations`、第 11 周的 `context_conflicts` / `context_answers`、第 12 周的 `reminder_prefs` / `reminder_pref_versions` / `reminder_feedback` 都是**新表**，`CREATE TABLE IF NOT EXISTS` 就够了，老库不需要补列。
- **幂等**：带 `request_id` 的上传先查 `uploads.request_id`，命中即返回 `200 + idempotent=true`
  且不写任何新行；`tasks` 的收尾与 `uploads/samples` 写入在同一事务内提交。
- **惰性超时 / 惰性归零 / 惰性清理**：`_expire_stale_tasks()` 在创建/查询/领取路径调用，把 `expires_at`
  已过的非终态任务置 `timeout`；`_lazy_reset_control()` 在读控制状态的路径调用，把
  `paused_until` 已过的行置回未暂停；`_prune_observations()` 在观测写入路径按
  `(device_id, source)` 清掉超过保留期的行；`_record_context_conflicts()` 在**读上下文**
  的路径留档冲突并清掉超保留期的老样例。都不需要后台线程，服务重启后状态自洽。
  **读路径刻意不清理证据**：`GET /sources` 只读不删，避免一次查询把别的源的证据抹掉；
  `/context` 只写自己的 `context_conflicts` 审计表，不动任何证据表。

#### 服务端 HTTP 接口

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/v1/upload` | 接收板端上传的传感数据批次（校验后入库，成功返回 201）。 |
| `GET` | `/api/v1/health` | 服务健康状态 + 汇总统计（总批次 / 总样本 / 设备列表 / 最近上报）。 |
| `GET` | `/api/v1/devices` | 设备列表（各设备的批次数、最近上报时间与 `periodic_paused`）。 |
| `GET` | `/api/v1/latest?device_id=…` | 某设备最近一次上报（含首末样本，并带回 `trigger` / `request_id` 便于判断数据来源）。 |
| `GET` | `/api/v1/uploads?device_id=…&limit=20&offset=0` | **数据采集历史**：一批一行（id 倒序），可按 `trigger=manual|periodic` 过滤；返回 `total` + 当前页元数据（不含体积最大的原始 `payload`），供页面「历史记录」分区的列表。 |
| `GET` | `/api/v1/uploads/{id}?limit=2000` | **单批详情**：该批元数据 + 原始样本点（`seq` 升序，可 `offset` 翻页，上限 5000）；每点附 `t_abs_ms = ts_ms + t_ms`。未知/非法 id → 404。 |
| `POST` | `/api/v1/agent/chat` | 中文文字/语音识别结果 → 意图 → 受限工具；可传 `request_id`、`session_id`、`device_id`，响应回显请求号与耗时。 |
| `POST` | `/api/v1/agent/clarify` | 回答追问：`session_id` + `choice` + `request_id`，继续执行所选意图。 |
| `POST` | `/api/v1/agent/cancel` | 按 Agent `request_id` 设置取消事件；正在轮询设备的采集/拍照/控制工具尽快退出。 |
| `GET` | `/api/v1/agent/status` | 当前语言解析模式（真实 LLM / 关键词回退）、模型、端点和回退原因；不返回 API Key。 |
| `POST` | `/api/v1/voice?device_id=…&request_id=…&sample_rate=…` | 板端上传一段录音（body 为 WAV 或裸 PCM16LE）：落盘 `server/data/voice/` + 本地 Vosk 识别 + 写 `voice_notes`；同 `request_id` 幂等，缺引擎时降级为 `asr_unavailable`。 |
| `GET` | `/api/v1/voice/latest?device_id=…&after_id=…&limit=…` | 网页按 `id > after_id` 游标轮询新的识别记录（升序，最多 50 条）。 |
| `GET` | `/api/v1/voice/status` | 识别引擎状态（`vosk` 是否安装、模型目录、是否就绪、缺什么）+ 最近一条记录。 |
| `GET` | `/api/v1/voice/{id}/audio` | 回放该条录音（`audio/wav`）；未知 id 或文件丢失 404。 |
| `POST` | `/api/v1/tasks` | 创建任务（`kind=capture`/`pause`/`resume`/`camera`/`preview`；同 `device+source+kind` 已有未完成任务时复用，返回 `duplicate=true`；控制任务返回 `superseded` 计数）。`kind=camera` 另接受 `retention_days`（1–365，按张保留期，落 `photos.expires_at`）。 |
| `GET` | `/api/v1/tasks` | 任务列表（`?device_id=…&limit=n`）。 |
| `GET` | `/api/v1/tasks/next?device_id=…` | 板端领取任务（原子 `UPDATE … WHERE status='submitted'`；声明在 `/tasks/{request_id}` 之前）。 |
| `GET` | `/api/v1/tasks/{request_id}` | 任务详情 + 关联上传摘要。 |
| `POST` | `/api/v1/tasks/{request_id}/ack` | 板端回执（`submitted/dispatched` → `acked`）。 |
| `POST` | `/api/v1/tasks/{request_id}/fail` | 板端上报失败原因（写入 `tasks.error`）。 |
| `POST` | `/api/v1/tasks/{request_id}/applied` | 板端回执「控制任务已生效」（仅 `pause`/`resume`）：置 `completed` 并写 `device_control`；`capture` 调用返回 `409 WRONG_KIND`。第 15 周起只在可信板端 `applied_at_ms ≤ expires_at` 时接受（记 `late_receipt=true`），否则 `410 TASK_EXPIRED`/`TASK_CANCELLED` 并只写 `task_receipts` 审计。 |
| `POST` | `/api/v1/tasks/{request_id}/cancel` | 取消未终态任务（第 15 周）：非终态 → `cancelled` 终态，重复取消幂等 200，之后 `/tasks/next` 不再下发。 |
| `GET` | `/api/v1/control?device_id=…&source=…` | 暂停状态真相源（惰性归零后返回 `periodic_paused` / `remaining_s` / `paused_until_str` / `request_id`）。 |
| `POST` | `/api/v1/photos?device_id=…&request_id=…` | 板端上传一帧 JPEG（body 即图片字节）：校验 SOI 魔数与 512 KiB 上限，落盘 + 写 `photos` 表，带 `request_id` 时同事务把 `kind=camera` 任务置 `completed`（同号重传幂等）。 |
| `GET` | `/api/v1/photos?device_id=…&limit=12&offset=0` | 照片列表（新的在前，`limit` 1–200 默认 12，`offset` 非法值 400 `INVALID`），返回 `offset` 与 `has_more`（含已清理墓碑），供页面画廊渲染缩略图、分页「加载更多」与删除按钮。 |
| `GET` | `/api/v1/photos/{id}` | 取一张照片的 JPEG 字节（画廊 `<img src>` 用它）；不存在 404，元数据在而文件丢失 410。 |
| `GET` | `/api/v1/photos/{id}/verify` | 完整性核验：重读磁盘、重算 SHA-256 与入库值比对。返回 `code`=`OK`/`MISMATCH`/`BACKFILLED`（历史照片首次补算）/`PURGED`/`FILE_MISSING`；校验失败也返回 200，结论在 `ok`。 |
| `DELETE` | `/api/v1/photos/{id}` | 删除一张照片（先删库行再删文件，返回 `file_deleted`）；重复删除 404。删完往 `photo_deletions` 写一行台账（`reason=manual`，带发起方 IP / UA）。 |
| `GET` | `/api/v1/photos/deletions?device_id=…&photo_id=…&reason=manual\|retention&limit=50` | 照片去向台账（只读、新的在前，`limit` 1–200）：回答「这张照片是什么时候、被谁、以什么理由消失的」。路由必须声明在 `/photos/{id}` 之前，否则 `deletions` 会被 `{photo_id}` 吃掉。 |
| `GET` | `/api/v1/vision/status` | 视觉推理引擎状态：`ready` / `reason` / `backend` / `model_version` / `deps`，以及第 13 周运行位置口径 `runtime_location=near_edge_host_pc`、`runtime_location_cn=近端边缘主机（电脑）`、`target_device_inference=false`、`acceptance_note=近端边缘验证，目标设备验收待补`（不会因查询而加载模型）。 |
| `POST` | `/api/v1/photos/cleanup` | 手动触发一次**隐私保留清理**：删掉超过 `SENSOR_PHOTO_RETENTION_DAYS` 天的照片（库行 + 磁盘 JPEG），但每台设备至少保留最近 `SENSOR_PHOTO_MIN_KEEP` 张；列表 / 取图 / health / 上传成功时本来就会惰性清理一次。 |
| `GET` | `/api/v1/photo-timer?device_id=…` | 定时轮拍配置与批次进度（`enabled`/`interval_s`/`batch_limit`/`shot_count`/`skipped_count`/`next_due_in_s`/`stop_reason`/`config_tag`）；未配置返回 200 + `exists=false`，页面不必区分 404。 |
| `POST` | `/api/v1/photo-timer` | 启用/改配置：`interval_s` 60–86400、`batch_limit` 1–1000、`ttl_s` 30–600（默认 120）、可选 `retention_days` 1–365。同配置重复提交返回 200 + `duplicate=true` 且**不清零进度**；任一参数变了就按新 `config_tag` 重开一批（`shot_count` 归零）。权限与手动拍照共用 `capture.request`。 |
| `POST` | `/api/v1/photo-timer/stop` | 停止定时轮拍（只影响后续拍次，已下发的任务仍会执行完）。幂等：`stopped` 只在真的从运行中转停时为 `true`，停止原因写 `stopped`。 |
| `POST` | `/api/v1/live?device_id=…&ts_ms=…&w=…&h=…` | 板端直播推一帧 JPEG（body 即图片字节）：校验 `device_id` / SOI 魔数 / 512 KiB 上限，**只写内存**（不落盘、不入库、不建任务），成功 201 + 全局单调 `seq`。 |
| `GET` | `/api/v1/live?device_id=…` | 直播状态：`active`（超过 `SENSOR_LIVE_TIMEOUT_S`，默认 5 s 无新帧即 false）/ `seq` / `age_ms` / 分辨率 / 字节数 / 时间戳 / `devices[]`；从未推流的设备返回 200 + `active=false`。 |
| `GET` | `/api/v1/live/frame?device_id=…` | 最新一帧 JPEG（页面 `<img src>` 用它；`Cache-Control: no-store`）；从未推流 404。 |
| `POST` | `/api/v1/events/trigger` | 闭环事件：板端按键**触发**。`request_id` 由板端生成并作主键 → 同号重传返回 200 + `idempotent=true`（同一次按键只算一条）。 |
| `POST` | `/api/v1/events/respond` | 闭环事件：**回应 / 取消 / 确认完成**（板端与 Web 共用）。`action` ∈ `accept`/`cancel`/`confirm`；重复同动作幂等 200，终态不可回退 409，未知 id 404。 |
| `GET` | `/api/v1/events/status?device_id=…&request_id=…` | 板端**轮询事件状态**：返回 `found` / 顶层 `status` / 完整 `event`；未知 `request_id` 返回 200 + `found=false`（轮询过渡态，不算错误）。 |
| `GET` | `/api/v1/events?device_id=…&limit=8&active=1` | 事件列表（新的在前），附 `pending` 计数供页面红色徽章；`active=1` 只看未终态；`?kind=` 精确过滤（`alert` / `vision_blocked` …）。 |
| `POST` | `/api/v1/observations` | **板端多源观测上报**（第 10 周）：`{device_id, source, ok, detail, metrics, ts_ms}`，写入前先按本源惰性清理过期行；回执 201 带 `observation`（含 `outcome` / `origin`）与该源**当前算出的五态** `source_state`，板端串口日志能直接看到判定结果。`ok` 只收 bool 或 0/1，`"false"` 字符串 400；`outcome` 收 `ok`/`fail`/`no_fix`，缺省由 `ok` 推导，`ok` 与 `outcome` 自相矛盾一律 400。 |
| `GET` | `/api/v1/sources?device_id=…` | **多源状态区分**（第 10 周，第 13 周扩为五态）：七个源（`imu`/`camera`/`live`/`voice`/`network`/`clock`/`position`）各自的 `state`（`never`/`failed`/`no_fix`/`ok`/`stale`）、`no_fix_count` 与无解保鲜期 `no_fix_hold_s`、`age_s`/`age_text`、`stale_after_s`、最近成功/失败时刻、`fail_count` 与一句话归因 `note`，外加五态计数 `states`。`device_id` **必填**（缺参 400）；先跑一次 `_expire_stale_tasks()` 再判，保证与任务视图口径一致。**`/devices` 刻意不扩展**——它每 0.8 s 被轮询，明细走这个独立接口。 |
| `GET` | `/api/v1/observations?device_id=…&source=…&limit=20` | 观测历史（下钻排障）：新的在前，`limit` 1–200，返回 `count`/`total`/`retention_s`；未知 `source` 400。 |
| `GET` | `/api/v1/context?device_id=…` | **多源证据交互上下文**（第 11 周，规则版本 `ctx-3`）：`raw`（L1 原始观测，带 `表名#主键`、`observed_at`、`time_basis` / `time_basis_cn`、`evidence_type`（`observation` / `model_inference`）、`received_at`、`window_s`、`within_window`、`device_ts_usable`）/ `derived`（L2 七源五态 + `evidence_refs`）/ `decisions`（L3 未收口询问与未完成任务）、`known_facts`（含 `inference#vision_results#…` 模型推断，R9）、`pending`、`clarified`（已回答的澄清事实，R10）、`answers_ttl_s`、`conflicts`、`explained`（豁免）、`rules` 与 `rule_version`，以及拼好的 `reply`。进门先跑惰性过期，保证与 `/tasks`、`/sources` 口径一致；`device_id` **必填**。 |
| `POST` | `/api/v1/context/pending/answer` | 回答待确认项（R10）：`{device_id, pending_id, answer, by}` → 写 `context_answers`（TTL 默认 600 s），返回 `ok` / `answer` / `by` / `ttl_s`；未知 `pending_id` 404，不可回答项 409 `NOT_ANSWERABLE`；只记短期澄清，不改底层源状态。 |
| `GET` | `/api/v1/context/conflicts?device_id=…&rule_id=C1&limit=20` | 冲突样例留档：新的在前，`limit` 1–200，返回 `count`/`total`/`rule_version`/`retention_s`；每行带**当时的** `rule_version`，未知 `rule_id` 400。 |
| `GET` | `/api/v1/reminders/prefs?device_id=…` | 当前提醒偏好 + 默认值 + 版本号 + 五种动作与五道闸门文案 + 取值范围；`device_id` 必填。 |
| `POST` | `/api/v1/reminders/prefs` | `{device_id, patch:{enabled,cooldown_s,ttl_s}, reason}`。**只收这三个字段**（抑制窗由反馈推导），未知键/越界 400；写新版本并返回 `diff`。 |
| `GET` | `/api/v1/reminders/versions?device_id=…&limit=20` | 配置变化与回退记录：新的在前，逐版带 `diff`（字段/改前/改后），最老一版与默认值比。 |
| `POST` | `/api/v1/reminders/rollback` | `{device_id, version, reason}`。回退写**新版本**（内容等于旧版），历史一行不删；`version=0` 回默认，同版 `DUPLICATE`，未知 404，非整数/负数 400。 |
| `GET` | `/api/v1/reminders/feedback?device_id=…&action=ignore&limit=20` | 用户反馈流水：新的在前，可按动作过滤，每行带 `detail` 与 `version_before/after`。 |
| `POST` | `/api/v1/reminders/feedback` | `{device_id, action, request_id?, corrected_label?, snooze_s?, note?, by?}`。五种动作见 `docs/user_feedback_week12.md`；只对 `vision_*` 生效，终态提醒 409，纠正缺标签 400。 |
| `GET` | `/api/v1/reminders/compare?device_id=…&version=N&window_s=…` | 以第 N 版生效时刻切分、前后**等长**窗口：提醒数/重复提醒数/无人处理数/反馈分桶/重拍任务结果/冲突数 + 七源证据增量（`live` 无历史给 `null`）。无版本 400，未知版 404。 |
| `POST` | `/api/v1/sync/report` | 第 14 周板端同步报告（设备鉴权）：`event`（`reconnect`/`flush`/`upload`/`periodic`）、`link_state`、`pending`/`flushed`/`dropped`/`rejected`、`queue_limit`、`bytes_used`、`oldest_ts_ms`/`newest_ts_ms`、`fw_version`/`fw_build`/`spool_available`、`ts_ms`、`msg_id`；带 `msg_id` 按 `(device_id, msg_id)` 幂等。 |
| `GET` | `/api/v1/sync/status?device_id=…` | 第 14 周离线与补传状态聚合：`link{state,state_cn,source,basis,injected,…}`（injected → device_reported → server_observed → unknown）、`injection`、`injections[]`、`notices[]`、`outbox{reported,…}`（未上报字段为 `null`，未知不等于 0）、五类消息流水（`origin_at`/`received_at`/`backfill_s`/`time_basis`/`backfilled`）与 `policy`。 |
| `GET` | `/api/v1/sync/policy` | 原始数据保留口径与控制指令有效期。 |
| `POST` | `/api/v1/sync/inject` | 第 14 周故障注入（运维鉴权）：`{device_id, mode, duration_s, reason?}`。真闸门 `offline` → 503、`reject503` → 503、`rate429` → 429 + `Retry-After: 5`（带 `X-Injected-Fault` 与 `code=INJECTED_*`）；仅展示 `queue_full_hint` / `switching_notice`（只在状态里展示，不拦请求、不冒充 4G）。新注入顶替旧注入（旧行 `clear_reason=superseded`）。 |
| `DELETE` | `/api/v1/sync/inject/{device_id}` | 手动清除注入（`clear_reason=manual`）。 |
| `GET` | `/api/v1/trace?q=…` | 第 14 周跨表追溯：按 `msg_id` / `request_id` / 行号查询并列出跨表命中。 |
| `GET` | `/api/v1/versions` | 各周口径与发布冻结值：`server_version`、`firmware_expected_version`、规则版本、模型文件与页面资源哈希、固件版本自报。 |
| `GET` | `/` | 极简 HTML 首页（内联渲染，数值不写死）。 |
| `GET` | `/ui/` | 实时监控面板（托管 `server/static/` 下的静态文件）。 |

> 鉴权范围：设备侧接口（`/api/v1/upload`、`/api/v1/tasks/next`、`/tasks/{id}/ack`、
> `/tasks/{id}/fail`、`/tasks/{id}/applied`、`/api/v1/live`、`/api/v1/voice`、`/api/v1/observations`、`/api/v1/sync/report`）在配置了 `SENSOR_TOKEN` 时要求
> `Authorization: Bearer <token>`；Web 侧查询/建任务接口（含 `/api/v1/sources`、`GET /api/v1/observations`、`/api/v1/context`、`/api/v1/context/conflicts`、`POST /api/v1/context/pending/answer`、`/api/v1/reminders/*`、`/api/v1/sync/status`、`/api/v1/sync/policy`、`/api/v1/trace`、`/api/v1/versions`）与既有查询接口一样不做 Token 校验；故障注入 `/api/v1/sync/inject` 需运维鉴权（`SENSOR_OPERATOR_TOKEN` / `SENSOR_ADMIN_TOKEN` 或 token 模式）。

---

## 三、GitHub Flow 提交方法（手把手版）

> 这一章专门写给**刚接触 Git / GitHub 的人**。如果你已经熟练使用 GitHub Flow，可以直接跳到
> §3.4 常用命令看具体命令。

### 3.1 核心流程

GitHub Flow 说到底就是在 Git 和 GitHub 上**建分支 → 改代码 → 发 PR → 合回去**。在开始之前，用 30 秒搞懂三个词：

| 概念 | 大白话解释 | 对应到本仓库 |
|------|-----------|-------------|
| **Git** | 一个"存档"工具，帮你记住文件每一次改了什么。就像打游戏的**存档点**——改坏了随时读档回去 | 你电脑上的 `data_capture_sim` 文件夹 |
| **GitHub** | 一个"云端网盘"。你把本地的存档同步到上面，换电脑也能拉回来 | `github.com/ZhouXiaoShan499/ESP32-S3-datawifi` |
| **分支（branch）** | 同一个人可以开多条"故事线"。`main` 分支 = **正式版**（永远能正常工作），你每次改东西都从 `main` 拉一条新分支去改，改好测完再合回去 | 比如你之前改拍照功能，开的就是 `feature/manual-capture-task-web-3d` |

#### 3.1.1 GitHub Flow 7 步图解

```
main（正式版——永远能正常工作）
   │
   ├── 第 ① 步：从 main 拉出新分支 ──▶ feature/<功能名>（你的"草稿纸"）
   │                                       │
   │                                       ├── 第 ② 步：在分支上小步提交（每改一点就存一次档）
   │                                       ├── 第 ③ 步：推送到 GitHub（备份到云端）
   │                                       ├── 第 ④ 步：发 PR（申请把草稿合回正式版 → 自动跑测试）
   │                                       ├── 第 ⑤ 步：自己检查一遍 + 等测试全绿
   │                                       └── 第 ⑥ 步：合并回 main
   │
   └── 第 ⑦ 步：删掉分支（内容已经在 main 里了，留着浪费）
```

**每一步在干什么（用大白话）：**

1. **从 `main` 拉出新分支** —— 任何时候要改东西，用 `git checkout -b feature/xxx` 开一条新分支。**永远不要直接在 `main` 上改**——就像你不会直接在画展上涂改，一定先在草稿纸上画。`main` 就是那个"画展"（正式版），新分支是你的"草稿纸"。

2. **给分支起个好名字** —— 格式：`<类型>/<简短描述>`。比如 `feature/拍照功能`、`bugfix/修复上传失败`、`docs/补充文档`。本仓库之前用过：`feature/real-sensor-upload-web`、`feature/manual-capture-task-web-3d`。一眼就知道这个分支在干什么。

3. **小步提交** —— 不要攒一大堆改动一起提交。每改完一个小功能就 `git commit` 一次。好处：万一改坏了，能精确回退到最近一次正常的存档，而不是整个下午全白干。每次提交写清楚"这次干了什么"（怎么写见 §3.3）。

4. **推到 GitHub** —— `git push` 把本地的改动同步到 GitHub。等于在云端留个备份，换电脑也不怕；同时也是给下一步"发 PR"做准备（GitHub 网页上看不到你本地的分支，必须推上去才行）。

5. **发 Pull Request（PR）** —— 在 GitHub 网页上点按钮创建一个 PR，意思是"我改好了，申请合并到 `main`"。**PR 最重要的功能：它会自动触发 CI（Continuous Integration，持续集成）**——等于有个机器人帮你跑一遍全部测试，确认你没把东西改坏。**这是在合并之前就能发现问题的唯一途径。**

6. **检查 + 等绿灯** —— 团队开发时这步是让别人 review 你的代码。本仓库只有你一个人，所以改成**你自己认真看一遍改了什么**，并把测试结果写进 PR 描述。然后等 GitHub 上的 CI 跑完、显示绿色 ✅——绿了才能合并（具体规则见 §3.1.2）。

7. **合并 + 删分支** —— CI 全绿、自己确认没问题 → 点 Merge 合并到 `main`。分支的内容已经在 `main` 里了，删掉它保持仓库整洁。万一后悔了，用 `git revert` 就能撤销，不需要留分支。

#### 3.1.2 本仓库的简化版（只有你一个人开发）

本仓库只有你一个人（作者 `ZhouXiaoShan499`，0 个 fork / watcher），历史上 3 个 PR 都是你自己开的、
没人评论过。所以上面第 ⑤ 步「等别人审查」改成「**你自己认真看一遍就够了**」。
下面是简化版的 7 步：

| 步骤 | 你实际要做什么 |
|------|---------------|
| ① 建分支 | 从 `main` 拉一条新分支，起个能看懂的名字 |
| ② 提交 | 小步 commit，写好信息 |
| ③ 推送 | `git push -u origin <分支名>` |
| ④ 发 PR | **要发。因为 CI 只在 PR 上跑（推分支本身不跑），不发 PR = 没有合并前的绿灯。**描述按模板填：改了啥 / 怎么验证的 / 有什么风险（模板见 `.github/pull_request_template.md`） |
| ⑤ 检查 | 你自己过一遍 `git diff main...HEAD`，把测试结果贴进 PR 描述。不需要别人 approve |
| ⑥ 合并 | 等 CI 那个绿色 ✅（`server 自测`）亮了就合。两种方式随便选：GitHub 网页上点 Merge，或者本地 `git merge --ff-only <分支>` 再 `git push` |
| ⑦ 删分支 | 合并完就删：`git push origin --delete <分支>` + `git branch -d <分支>`。内容已经在 `main` 里了，需要回滚用 `git revert` |

**什么情况下可以跳过 PR，直接把改动推到 `main`：**

- ✏️ **只改文档**（`*.md`、`.gitignore` 这种纯文本，不涉及代码）—— 比如改 README、补注释。这类改动不可能让测试变红，走 PR 流水线纯属浪费时间。
- 🔥 **紧急修 bug**（板子挂了、服务停了，等不了 PR 那 2 分钟）—— 先推上去让东西跑起来，**但事后一定要补记录**：在 work log 里写清楚发生了什么、怎么修的、为什么来不及走 PR。
- 🌐 **GitHub 打不开**（历史上确实遇到过 `push` / PR 都因为网络问题失败的情况）—— 退而求其次：在功能分支上手动跑 CI（GitHub 网页 → Actions → CI → Run workflow → 选你的分支），跑绿了再合。

> ⚠️ **一个重要的现实**：`main` 分支目前**没有任何强制保护**（`protected: false`），CI 里的 `secret-scan`
> 也是早期预警而不是拦截门（不展开，知道就行）。所以上面说的"等 CI 绿了再合"靠的是**你自觉遵守约定**，
> 而不是平台逼你。这也是为什么这个规则必须写得足够简单——复杂的东西没人会长期坚持。

### 3.2 提交信息怎么写（Conventional Commits）

**为什么要统一格式？** 想象三个月后回头看 `git log`，满屏都是「改了点东西」「修复」「update」——你完全不知道
每条 commit 干了什么。Conventional Commits 用固定格式 `<类型>(<范围>): <一句话说清干了什么>` 让你一眼看懂。

格式：

```
<type>(<scope>): <subject>
```

| 字段 | 说明 | 怎么写 |
|------|------|--------|
| `type` | 类型——这次提交属于哪一类 | 从下面选：`feat` 新功能、`fix` 修 bug、`docs` 只改文档、`refactor` 重构（改结构不改功能）、`test` 测试、`build` 构建/依赖、`chore` 杂项（`.gitignore`、清理临时文件等） |
| `scope` | （可选）改了哪个模块 | `server`（服务端）、`esp32`（板端）、`ui`（前端页面）、`main`（主程序） |
| `subject` | 一句话说清干了什么 | 用英文祈使句（动词开头），50 个字符以内 |

> ✅ 好例子：`feat(server): add photo upload endpoint with JPEG validation`
> — 一眼看懂：服务端加了个照片上传接口。
>
> ❌ 坏例子：`update code`、`fix bug`、`改了一下`
> — 三个月后完全不知道这行在干什么。

### 3.3 本项目的实际提交示例

本功能按「服务端 → 板端 → 前端」分层递进，每次提交聚焦一个层次：

| 提交 | 类型 | 说明 |
|------|------|------|
| `feat(server): add FastAPI receiver and store service for IMU upload` | 服务端 | 先建好接收 + 存储服务，板端才有目标。 |
| `feat(esp32): upload real IMU samples to FastAPI server over WiFi` | 板端 | 板端定时打包真实采样数据并 WiFi 上传。 |
| `feat: add UI monitor page, expand build deps, expose /ui endpoint` | 前端 | 补充监控页面与静态资源托管，形成完整闭环。 |

**「按需采集任务 + Web/三维视图」功能（分支 `feature/manual-capture-task-web-3d`）** 同样按分层递进：

| 提交 | 类型 | 说明 |
|------|------|------|
| `feat(server): add on-demand capture task endpoints with request_id traceability` | 服务端 | `tasks` 表 + 6 个任务接口 + 老库补列迁移 + 上传幂等与任务收尾同事务。 |
| `feat(esp32): poll capture tasks and pause periodic upload during manual capture` | 板端 | 任务轮询、采样闸门、周期上报暂停、批次带 `request_id` 回传、失败回执。 |
| `feat(ui): add refresh-only and capture-once buttons with task tracking` | 前端 | 两个按钮 + 任务卡片（request_id / 状态 / 剩余有效期）。 |
| `feat(ui): add rotatable 3D three-axis vector and trajectory view` | 前端 | 纯 Canvas 2D 正交投影三维视图（拖拽/滚轮/复位/自动旋转）。 |
| `test(server): cover task lifecycle, idempotency, timeout and duplicate clicks` | 测试 | 单元 + 真实 HTTP + 无头浏览器三层自检。 |
| `docs: document manual capture task, web buttons and 3D view` | 文档 | README / PROJECT_STRUCTURE / `docs/manual_capture_task.md`。 |
| `docs: add work log for manual capture task session` | 文档 | `docs/manual_capture_task_work_log.md`：需求 → 交付 → 验证 → 遗留的过程记录。 |

### 3.4 常用命令（手把手教程）

> 下面是本仓库实际用到的命令。每一段都标了「这步在干什么」，你可以直接复制粘贴。

#### 开一个功能分支

```
# 这步在干什么：基于最新的 main 创建一个新分支，名字用 <类型>/<描述>
git checkout main          # 切换到 main 分支（正式版）
git pull                   # 拉取最新的 main（万一远端有别人更新）
git checkout -b feature/<功能名>  # 创建并切换到新分支
```

#### 改代码 + 提交

```
# 这步在干什么：把你改的文件加入"待提交列表"，然后提交
git add <你改的文件...>    # 把文件加入暂存区（可以一次加多个，用空格隔开）
git commit -m "feat(server): add photo upload"   # 提交，-m 后面是提交信息（按 §3.2 的格式写）
```

#### 推送到 GitHub

```
# 这步在干什么：把本地的新分支推送到 GitHub（备份 + 为发 PR 做准备）
git push -u origin feature/<功能名>   # -u = 把本地分支和远端分支关联起来，以后直接 git push 就行
```

#### 发 PR（Pull Request）

```
# 方式 A：用浏览器打开（最简单）
https://github.com/ZhouXiaoShan499/ESP32-S3-datawifi/compare/main...feature/<功能名>

# 方式 B：用命令行（需要先安装 GitHub CLI）
gh pr create --base main --head feature/<功能名> --fill
```

PR 描述按 `.github/pull_request_template.md` 的三段式填：
1. **改了啥**（一句话）
2. **怎么验证的**（贴测试结果、烧录日志、串口截图）
3. **有什么风险**（没做的事、可能踩的坑、怎么回滚）

#### 如果 GitHub 打不开（备选方案）

```
# 这步在干什么：在功能分支上手动跑一次 CI，不用经过 PR
# 方法：打开 GitHub 网页 → Actions → CI → Run workflow → ref 选你的分支
# 或者用命令行：
gh workflow run CI --ref feature/<功能名>
```

#### 合并到 main

```
# 这步在干什么：等 CI 那个绿色 ✅ 亮了之后，把分支合进 main
# 方法 A：在 GitHub 网页上点绿色的 "Merge pull request" 按钮（简单）
# 方法 B：在本地合（提交历史更干净——分支是 main 的直线延伸时才用）

git checkout main          # 切回 main
git pull                   # 拉最新
git merge --ff-only feature/<功能名>  # 快进合并（不生成多余的 merge 提交）
git push origin main       # 把合并后的 main 推到 GitHub
```

#### 删掉已合并的分支

```
# 这步在干什么：分支内容已经全在 main 里了，删掉保持整洁
git branch -d feature/<功能名>              # 删本地分支
git push origin --delete feature/<功能名>   # 删远端分支
```

#### 例外：只改文档可以跳过 PR

如果你只改了 `*.md` 或 `.gitignore`（纯文档），可以直接在 `main` 上提交推送，不用走分支+PR 的流程。
（但提交信息仍然要按 §3.2 的格式写。）

### 3.5 注意事项（4 条最重要的）

- 🔐 **密码、密钥、本地配置绝对不能提交**：`sdkconfig` 里的 WiFi 密码、服务器 IP，`server/data/` 里的运行库——这些已经被 `.gitignore` 排除了。如果你不确定一个文件该不该提交，先 `git status` 看看它在不在忽略列表里。**一旦提交了真实密码并推到 GitHub，全世界都能看到**（GitHub 是公开仓库）。

- ✂️ **一次只做一件事**：一个 commit 只改一个层次（服务端 / 板端 / 前端 / 文档）。别把一个 bug 修复和一段新功能塞在同一个 commit 里——以后想单独回滚其中一个就做不到了。

- ✍️ **提交信息用英文祈使句**：`feat(server): add upload timeout`，不要写 `改了一下上传`。格式见 §3.2。这个仓库从第一天起就是英文提交信息，保持一致比"今天写中文更方便"更重要——三个月后的你会感谢现在的自己。

- 🟢 **CI 红了别推 `main`**：虽然 `main` 没有强制保护、技术上可以直接推，但一旦远端 `main` 红了，所有 `git pull` 的人拿到的都是坏版本。先修分支、让 CI 变绿，再合。例外：紧急修 bug 可以先推，但事后必须补记录。
