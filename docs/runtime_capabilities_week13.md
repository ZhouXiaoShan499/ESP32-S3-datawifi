# 第 13 周：运行位置清单、本地 / 联网能力表与断网验收记录

> 对象：`data_capture_sim`（ESP32-S3-EYE 固件 + FastAPI 服务端 + 原生 Web）
> 口径日期：2026-12-16　分支：`feat/position-five-state`
> 依据：第 13 周课表「连接目标端推理与联网服务 / 运行位置清单 / 本地联网能力表 /
> 必须本地可用的交互 / 关闭外网后本地推理与反馈仍运行 / 目标端推理如实标注」。
> 本文档的所有结论都来自本机实际命令与真实返回；无法在本机完成的项（端侧推理上板）
> 一律标「待补」，不以模拟输出替代。

---

## 一、结论摘要

1. **板端 ESP32-S3-EYE 只做采集 / 上传 / 显示 / 按键，没有端侧推理**：
   `main/CMakeLists.txt` 的 `REQUIRES` 只有 ESP-IDF 与 BSP 组件（`json`、`esp_http_client`、
   `esp_wifi`、`esp_video`、`esp_cam_sensor`、`esp_jpeg` 等），没有任何端侧模型运行时
   （无 esp-dl / tflite-micro / 模型数据）。拍照 JPEG 上传到服务端后才推理；语音 5 s PCM
   上传到服务端后才由 Vosk 识别。
2. **视觉推理、离线语音识别、Agent 本地关键词解析、三分层上下文、提醒与纠错全部运行在
   「近端边缘主机（电脑）」**，即本机上运行的 FastAPI 服务端；断网 / 无 API Key 时这些链路
   仍可工作。
3. **真实 LLM 解析是可选的联网能力**（OpenAI 兼容端点，或本机 Ollama）；不可用时自动回退
   本地关键词解析，并在响应里**如实标注** `parser_mode` / `parser_model` / `fallback_reason`，
   页面状态栏同步显示「关键词回退」。
4. **必须本地可用的交互**：`BOOT 键说话 → 板端录 5 s → 上传本机 → Vosk 离线识别 →
   Agent 本地关键词解析 → 页面反馈`（详见第四节），全链无外网域名。
5. **断网验收用「外网不可达」环境隔离完成**（本机不能物理拔网线）：外部模型端点与代理全部
   指向 `127.0.0.1:9`（无监听），`python server/e2e_offline_check.py` 5 项断言全过。
6. **目标端推理如实标注为「近端边缘验证，目标设备验收待补」**：
   `/api/v1/vision/status` 与视觉策略返回 `runtime_location=near_edge_host_pc`、
   `target_device_inference=false`。**目标端真实推理接入记录：暂无（待补）**，见第六节。

---

## 二、运行位置清单

| # | 组件 | 运行位置 | 负责什么 | 是否需要外网 | 证据（文件 / 接口） |
|---|---|---|---|---|---|
| 1 | 固件 `main/main.c` | **设备端**（ESP32-S3-EYE） | 传感器采集 / 相机拍照 / 直播 / LCD 显示 / 按键（含 BOOT 录音）/ 多源观测上报；**不做推理** | 否（只走局域网 HTTP 到服务端） | `main/CMakeLists.txt`（`REQUIRES` 无推理组件）；`main/main.c:7631`（`voice_record`）、`:7793`（`voice_task`）、`:7845`（`voice_button_cb`）、`:6501`（`obs_report_network`） |
| 2 | 服务端 API + SQLite | **近端边缘主机（电脑）** | 接收上传 / 校验 / 存 SQLite WAL / 查询 / 任务 / 照片 / 事件 / 多源状态 / 上下文 / 提醒 | 否 | `server/main.py`（本机 `uvicorn`，局域网访问） |
| 3 | 视觉推理 `server/vision/engine.py` | **近端边缘主机（电脑）**（近端边缘验证） | 加载 `server/models/vision/vision-mnv3-v1.2.0.ts.pt`（TorchScript，优先 ONNX，懒加载），对上传照片给出 clear/blocked/degraded | 否（模型在仓库/本机目录） | `server/vision/engine.py:191`（`status`）；`GET /api/v1/vision/status` 的 `runtime_location` / `target_device_inference` / `acceptance_note`（`server/main.py:3683`、`server/vision/engine.py:235`–`238`） |
| 4 | 离线语音识别 `server/voice_asr.py` | **近端边缘主机（电脑）** | 本机 Vosk 中文模型（`server/models/vosk-model-small-cn-0.22`）转写板端上传的 WAV / 裸 PCM16 | 否（零 API Key） | `server/voice_asr.py:158`（`status`）；`GET /api/v1/voice/status`（`server/main.py:8956`） |
| 5 | Agent 本地关键词解析 `server/agent/nlu.py` | **近端边缘主机（电脑）** | 无 LLM 时的确定性意图解析（回退路径） | 否 | `server/agent/nlu.py:112`（`_fallback`，返回 `parser_mode="keyword_fallback"` + `fallback_reason`）；`POST /api/v1/agent/chat`、`/clarify` |
| 6 | 可选真实 LLM 解析 | **外部联网服务**（默认 OpenAI 兼容端点；`AGENT_ENV=local` 可改指本机 Ollama） | 中文自然语言 → 意图 JSON（增强，不是必须） | 是（Ollama 本地时否） | `server/agent/nlu.py:37`（`_ensure_client`）、`:47`（`parse`）；`GET /api/v1/agent/status` |
| 7 | 三分层上下文 / 提醒与纠错 | **近端边缘主机（电脑）** | 规则 R1–R10（`ctx-3`）、三层对照、已知事实 / 待确认 / 澄清回答、提醒偏好与回退 | 否 | `server/main.py:610`（`CONTEXT_RULE_VERSION`）、`:7417`（`/api/v1/context`）、`:7436`（`/api/v1/context/pending/answer`）、`:7929` 起（`/api/v1/reminders/*`） |
| 8 | Web 页面 `server/static/` | **近端边缘主机（电脑）** 托管，浏览器加载 | 页面结构与轮询渲染；**无任何外链 / CDN** | 否 | `index.html` / `app.js` 中 `https?://` 零命中；`GET /ui/` 200 |
| 9 | 浏览器 Web Speech 识别 / 播报 | **浏览器自身**（可选增强） | 浏览器内置 `SpeechRecognition` / `SpeechSynthesis`，部分浏览器可能走云端 | 取决于浏览器 | `server/static/app.js`（`voiceSpeak` 等）；**不在「必须本地」路径内**，页面另有文字与板端麦克风入口 |

> 说明：第 9 行刻意不写成「本地」——浏览器语音识别是否联网由浏览器实现决定，不能作为
> 断网可用性的承诺。必须本地可用的交互选的是第 4–5 行的板端麦克风 + 本机 Vosk + 本机关键词解析。

---

## 三、本地 / 联网能力表（含降级口径）

| 能力 | 运行位置 | 断网 / 无 Key 时是否可用 | 不可用 / 降级时的如实标注 | 证据 |
|---|---|---|---|---|
| 传感采集 / 任务 / 直播 / 拍照 / 事件 | 设备端 + 近端边缘主机（局域网） | 可用 | — | `test_receive.py`、`test_photos.py`、`test_events.py`、`e2e_server_check.py` |
| 视觉推理（可用性判别） | 近端边缘主机（本机模型） | 本机装了 torch/onnx + 模型即可用 | 缺依赖 / 缺模型 / 关闭时 `ready=false` + `reason`；照片照常入库，失败原因写 `vision_results.error`；状态永远带 `acceptance_note=近端边缘验证，目标设备验收待补` | `GET /api/v1/vision/status`；`server/vision/engine.py:191` |
| 板端离线语音识别 | 近端边缘主机（Vosk 本地模型） | 装了 vosk + 中文模型即可用（无 API Key） | 缺库 / 缺模型 → `status=asr_unavailable` + `hint`；音频仍落盘 | `GET /api/v1/voice/status`；`server/voice_asr.py:324`（`analyze`） |
| Agent 自然语言解析 | 默认本地关键词；可选联网 LLM | **可用**（回退本地关键词） | 响应带 `parser_mode`（`llm` / `keyword_fallback`）、`parser_model`、`fallback_reason`；页面 `#voiceNluState` 写 `data-parser-mode` / `data-fallback-reason` | `server/agent/api.py:350`、`:463`；`server/static/app.js:5298` |
| 三分层上下文 / 待确认回答 / 提醒纠错 | 近端边缘主机 | 可用 | 未知 / 不可回答待确认项分别 404 / 409（`NOT_ANSWERABLE`） | `test_context.py`（21 项）、`test_reminders.py`（19 项） |
| 多源状态（七源五态） | 近端边缘主机 | 可用 | `outcome=no_fix` 单列橙色「无解」并写「不是设备故障」 | `test_sources.py`（33 项）、`GET /api/v1/sources` |
| Web 页面 | 近端边缘主机本地静态托管 | **可用**（无 CDN / 无外链） | 浏览器无 Web Speech 时用文字输入或板端麦克风入口 | `e2e_offline_check.py`（静态检查）、`e2e_ui_check.py`（254 项） |
| 真实 LLM 解析 | 外部联网（或本机 Ollama） | 可用性取决于网络 / 端点 | 失败自动回退关键词并写明原因（`未安装 openai` / `未配置 Key` / `LLM 调用失败: …`） | `POST /api/v1/agent/chat`、`GET /api/v1/agent/status`、`test_agent.py`（26 项） |

**本地优先的运行方式**：`server/start_local_nokey.bat`（设置 `AGENT_NLU_MODE=keyword` 后启动）
——不读 Key、不发模型请求，所有能力都在本机；`AGENT_NLU_MODE=auto`（默认）在无 Key 或无
`openai` 包时自动回退，同样可用。

---

## 四、必须本地可用的交互（选定）

**「BOOT 键说话 → 板端录 5 s → 上传本机 → Vosk 离线识别 → Agent 本地关键词解析 → 页面反馈」**

| 步骤 | 发生位置 | 做了什么 | 代码 / 接口 |
|---|---|---|---|
| 1 | 设备端 | 按 BOOT 键（`BSP_BUTTON_5` / GPIO0），回调只投队列 | `main/main.c:7845`（`voice_button_cb`） |
| 2 | 设备端 | `voice_task` 屏显 `Voice: rec 5s`，用板载数字 I2S 麦克风录 5 s / 16 kHz / 16 bit / 单声道（160 KB PSRAM），补 WAV 头后上传 | `main/main.c:7808`、`:7631`（`voice_record`）、`:7793`（`voice_task`） |
| 3 | 局域网 → 近端边缘主机 | `POST /api/v1/voice`（`request_id` 幂等），`run_in_threadpool(voice_asr.analyze)` 调本机 Vosk 转写，WAV 落盘 + 写 `voice_notes` | `server/main.py:8779`、`:8850`；`server/voice_asr.py:305`（`transcribe`） |
| 4 | 近端边缘主机 → 浏览器 | 页面按 `/api/v1/voice/latest` 游标轮询，把文字填进语音助手输入框 | `server/main.py:8910`；`server/static/app.js`（语音分区域） |
| 5 | 近端边缘主机 | 文字走 `POST /api/v1/agent/chat`：无外网 / 无 Key 时走本地关键词解析，响应带 `parser_mode=keyword_fallback` + `fallback_reason`；页面显示「关键词回退」 | `server/agent/api.py:350`；`server/static/index.html:628`（`#voiceNluState`）、`server/static/app.js:5298`（`applyActualParserMode`） |
| 6 | 近端边缘主机 | 结果 / 澄清 / 任务 / 提醒 / 事件全部在本机 SQLite 与内存中完成，无需任何外网域名 | `server/main.py` |

**选它的理由**：一条链串起「设备麦克风 → 本机离线 ASR → 本机 NLU → 页面反馈」，对照的
联网 LLM 只是可选增强；断网时这条链每一步都还能跑，且失败时页面不会谎称「LLM 解析」。

---

## 五、断网 / 本地可用验收记录（2026-12-16）

### 5.1 环境隔离方式（为什么不是物理拔网线）

本机是开发 / 答辩用电脑，需要本机回环访问 FastAPI，无法真正拔掉网线；因此把**所有外部出口
钉成不可达**，只留本机回环：

| 环境变量 | 值 | 作用 |
|---|---|---|
| `OPENAI_API_KEY` | `offline-acceptance-key`（假值） | 让 Agent 认为「已配置模型」，从而真的尝试走 LLM 路径 |
| `AGENT_ENV` / `AGENT_DEV_MODEL` | `dev` / `offline-model` | 指向开发档假模型 |
| `AGENT_DEV_BASE_URL` | `http://127.0.0.1:9/v1` | 127.0.0.1:9 无监听，模型端点必然连接失败 |
| `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` | `http://127.0.0.1:9` | 任何 HTTP(S) 外呼同样必然失败 |
| `NO_PROXY` | `127.0.0.1,localhost` | 只放行本机回环（FastAPI / TestClient） |
| `SENSOR_DB` / `SENSOR_PHOTO_DIR` / `SENSOR_VOICE_DIR` | `server/data/test_offline*` | 独立临时库 / 临时目录，不污染正式库 |

脚本用 FastAPI `TestClient` 进程内调用（不监听端口），并在 `finally` 中清理临时文件。

命令与实测输出：

```text
$ python server/e2e_offline_check.py
[PASS] 静态页与脚本无任何外网 URL（无 CDN），/ui/ 由本机直接提供
[PASS] Agent 离线回退：parser_mode=keyword_fallback，fallback_reason=LLM 客户端不可用：openai 库未安装: pip install openai
[PASS] 视觉运行位置标注：近端边缘主机（电脑） / target_device_inference=False / 近端边缘验证，目标设备验收待补
[PASS] 本地视觉推理（后端=torchscript，加载后状态 backend=torchscript）：decision=low label=blocked model_version=vision-mnv3-v1.2.0
[PASS] 本地语音识别（vosk 离线）：status=no_speech engine=vosk（未联网）

全部通过：5 项离线/本地断言（外网端点与代理均指向不可达端口）
```

说明：
- 本机 `openai` 包未安装，所以 `fallback_reason` 来自 LLM 客户端初始化
  （`LLM 客户端不可用：openai 库未安装: pip install openai`）；即使装上 `openai`
  并指向不可达端点，也有 `test_agent.py` 的「LLM 调用失败 → keyword_fallback + 原因」用例
  覆盖（`server/test_agent.py:570`–`572`）。
- 第 5 项的合成 440 Hz 正弦 WAV 没有语音内容，Vosk 如实返回 `no_speech`；它证明的是
  「本机 Vosk 在没有外网的情况下真的完成了一次解码并给出状态」，不是识别准确率测试。
  真实录音样本结果见 5.3。

### 5.2 本机依赖与模型探测（验收时实测）

| 项 | 实测值 |
|---|---|
| Python / Node | Python 3.11.7 / Node v24.22.1 |
| `openai` | **未安装**（→ Agent 走本地关键词回退） |
| `vosk` | 已安装 |
| `torch` | 2.15.0+cpu |
| `onnxruntime` | 已安装 |
| `PIL` / `numpy` / `fastapi` | 均已安装 |
| 视觉模型 | `server/models/vision/vision-mnv3-v1.2.0.ts.pt`（TorchScript）+ `labels.json` |
| 语音模型 | `server/models/vosk-model-small-cn-0.22`（含 `am/`） |
| `GET /api/v1/vision/status`（推理前） | `ready=true`、`model_version=vision-mnv3-v1.2.0`、`backend=null`、`loaded=false`（懒加载）、`runtime_location=near_edge_host_pc`、`target_device_inference=false` |
| 首次本机推理后 | `backend=torchscript`、`loaded=true`、`error=null` |
| 合成纯色 JPEG 的一次本机推理（直调 `engine.predict`，640×480） | `decision=low`、`label=blocked`、`score=0.6615`、`scene_label=indoor`、`latency_ms=45`、`model_version=vision-mnv3-v1.2.0`、`backend=torchscript` |
| `GET /api/v1/voice/status` | `engine=vosk`、`vosk_installed=true`、`model_present=true`、`ready=true`、`detail=模型就绪，首次识别时加载（约 1–2 秒）` |

> 合成图推理只证明「本机可离线跑推理并如实给出结论」；真机正常样本对照仍属第 8 周待补项，
> 不能用合成图代替。

### 5.3 本机 Vosk 真实样本离线识别（`server/data/voice/`）

对 `server/data/voice/` 里已有的 **7 个真机上传的 5 s WAV** 逐个跑 `voice_asr.analyze`
（不联网、不写库）：

| 文件 | 结果 | 时长 |
|---|---|---|
| `voice-0000001b-0f7ae693.wav` | `no_speech` | 5000 ms |
| `voice-00000036-9ac4baf5.wav` | `ok` | 5000 ms |
| `voice-00000046-01ade078.wav` | `ok` | 5000 ms |
| `voice-000000e4-937b272c.wav` | `ok` | 5000 ms |
| `voice-000000f2-daf8fece.wav` | `ok` | 5000 ms |
| `voice-0000011f-87412cd6.wav` | `ok` | 5000 ms |
| `voice-0000177f-debce03d.wav` | `no_speech` | 5000 ms |

汇总：**5 个 `ok` / 2 个 `no_speech` / 0 个异常**。说明本机 Vosk 中文模型在不联网条件下
能对真实板端录音输出文字；`no_speech` 的 2 个样本多为安静 / 太短 / 离麦克风远，属于
模型如实拒识，不是引擎失败。

### 5.4 静态资源无外链

- `server/static/index.html` 与 `server/static/app.js` 对 `https?://` 零命中（无 CDN、无外链字体/脚本）。
- `GET /ui/` 返回 200，页面含 `voiceInput` 等关键元素，完全由本机 FastAPI 托管。
- 登录 / 代理（`https_proxy.py`、`start_https_proxy.bat`）是可选的本机 HTTPS 入口，不依赖外网。

### 5.5 本机全量回归（2026-12-16，同一分支）

| 命令 | 结果 |
|---|---|
| `python server/test_receive.py` | ALL CHECKS PASSED |
| `python server/test_photos.py` | ALL CHECKS PASSED |
| `python server/test_capture_permission.py` | RESULT: OK |
| `python server/test_events.py` | 33 项通过 |
| `python server/test_agent.py` | 26 项通过（含 `parser_mode` / `fallback_reason` / LLM 模拟成功 / LLM 调用失败回退 / `/clarify`） |
| `python server/test_voice.py` | 10 项通过 |
| `python server/test_synergy.py` | 44 项通过 |
| `python server/test_vision_inquiry.py` | 16 项通过 |
| `python server/test_sources.py` | 33 项通过 |
| `python server/test_context.py` | 21 项通过（ctx-3 / R1–R10 / 时间口径 / 模型推断单列 / 待确认回答） |
| `python server/test_reminders.py` | 19 项通过 |
| `python server/test_vision.py` | 15 项通过（需 torch） |
| `python server/e2e_server_check.py` | E2E ALL CHECKS PASSED |
| `python server/e2e_ui_check.py` | ALL 254 UI E2E CHECKS PASSED（含 vision 运行位置行、`#voiceNluState` 实际解析模式、待确认回答 → 已澄清） |
| `python server/e2e_offline_check.py` | 全部通过：5 项离线 / 本地断言 |
| `python -m compileall -q server` | 通过 |
| `node --check server/static/app.js` | 通过 |

`python check_secrets.py` 当前**未通过**：命中工作区里已有的未提交改动
`main/Kconfig.projbuild` 的 WiFi 默认值回填（不是本轮改动，本轮未回退，也不在本文档复述
具体值）。需在提交前由作者决定改回占位值或移到本地 `sdkconfig`。

### 5.6 验收局限（如实说明）

- 本机验收是「外网不可达环境隔离」，不是物理断网。若需更硬的证据，可在断开外网的笔记本上
  重复：`python server/e2e_offline_check.py`，并启动 `python server/main.py` 后用另一台
  局域网设备打开 `/ui/` 走一遍「板端麦克风 → 识别 → Agent → 反馈」。
- 浏览器 Web Speech 识别 / 播报由浏览器实现决定（可能走云端），不在本地可用承诺内。
- 本机 `server/data/voice/` 的 7 个样本来自历史真机上传，用于验证离线 ASR 可用；不代表
  全部录音都能成功识别。

---

## 六、目标端推理缺口（如实标注，待补）

**现状（代码证据）**：

- `main/CMakeLists.txt`：`REQUIRES` = `json`、`esp_http_client`、`esp_netif`、`esp_wifi`、
  `esp_event`、`nvs_flash`、`sdmmc`、`fatfs`、`esp_timer`、`driver`、`esp_driver_i2c`、
  `esp_driver_gpio`、`esp_driver_sdmmc`、`esp_driver_sdspi`、`esp_lcd`、`vfs`、`esp_partition`、
  `wear_levelling`、`spi_flash`、`esp_system`、`hal`、`soc`、`esp_video`、`esp_cam_sensor`、
  `esp_jpeg`；`PRIV_REQUIRES` = `mbedtls`。**没有任何端侧推理依赖或模型资源**。
- 固件里视觉相关只有「拍照 → JPEG 上传」；语音相关只有「录音 → WAV 上传」。推理都在
  收到上传之后由电脑端 `server/vision/engine.py` / `server/voice_asr.py` 完成。
- 因此：
  - `GET /api/v1/vision/status` 与 `/api/v1/vision/results` 的策略字段固定为
    `runtime_location="near_edge_host_pc"`、`runtime_location_cn="近端边缘主机（电脑）"`、
    `target_device_inference=false`、`acceptance_note="近端边缘验证，目标设备验收待补"`。
  - 页面「视觉」分区 `#visionInfo` 直接展示该口径（`server/static/app.js:2786`–`2796`）。
  - 第 8 周的真机样本对照、第 9 周的真语音协同、第 10 周的 `bssid` 实机记录同样仍待上板
    （见 `docs/delivery_matrix.md` 第三节）。

**目标端真实推理接入记录：暂无（待补）**。

- **不以近端边缘主机的推理结果、打桩输出或模拟输出冒充端侧推理验收**。
- 补齐「至少一条目标端真实推理接入记录」至少需要：
  1. 明确端侧方案：例如在 ESP32-S3-EYE 上部署 ESP-DL 量化模型做画面可用性判别，或明确
     目标端设备上的独立推理进程/设备（不能是这台开发电脑）；记录芯片型号、固件版本、
     模型文件/校验和、输入样本与输出；
  2. 至少一条真实上板的推理记录：时间、设备、输入（照片/样本标识）、输出（label / score /
     decision）、耗时、内存占用与复现步骤；
  3. 只有拿到上述记录后，才可把 `target_device_inference` 改为 `true` 并撤下
     `acceptance_note`；在此之前页面与接口必须保持「近端边缘验证，目标设备验收待补」；
  4. 若端侧资源/时间不够导致本项无法达成，则把第 13 周该项如实记为「未达成 + 原因」，
     保留本节的缺口说明，不用备用路径充数。

---

## 七、对应测试与 CI

- 新增 `server/e2e_offline_check.py`（5 项）：静态无外链、Agent 离线回退 + 实际解析模式、
  视觉运行位置标注、本机视觉推理（有模型）或降级原因（无依赖）、本机 Vosk 识别（就绪）或
  降级提示（未就绪）。
- `server/test_agent.py`（26 项）：`parser_mode` / `parser_model` / `fallback_reason`
  在 `/chat` 与 `/clarify` 响应中如实标注；关键词回退、LLM 模拟成功、LLM 调用失败回退三路。
- `server/test_context.py`（21 项）：ctx-3、R1–R10、时间口径、模型推断单列 R9、待确认回答
  R10（TTL / 已澄清 / 404 / 409）。
- `server/e2e_ui_check.py`（254 项）：`#visionInfo` 运行位置与验收缺口、`#voiceNluState`
  的 `data-parser-mode` / `data-fallback-reason`、待确认回答 → 已澄清闭环。
- `.github/workflows/ci.yml`：
  - `server-tests` job 增加步骤「离线 / 本地可用自检（e2e_offline_check.py）」——在无 torch
    环境里它会走视觉 / 语音的降级分支，钉住「如实降级」口径；
  - `vision-tests` job 同样增加该步骤——在装了 torch 的环境里走真实本机视觉推理分支；
  - 同步更新多源状态（七源五态）、交互上下文（ctx-3 / R1–R10）、Agent（实际解析模式）注释。

相关文档：
- [`delivery_matrix.md`](delivery_matrix.md)（13 周交付对照表）
- [`evidence_context_week11.md`](evidence_context_week11.md)（ctx-3 增量说明）
- [`user_feedback_week12.md`](user_feedback_week12.md)（提醒与纠错现状）
- [`multi_source_week10.md`](multi_source_week10.md)（七源五态与时间口径）
- [`local_no_key_voice.md`](local_no_key_voice.md)（无 Key 语音与麦克风排查）
- [`position_source_design.md`](position_source_design.md)（位置源与 AP 登记）
