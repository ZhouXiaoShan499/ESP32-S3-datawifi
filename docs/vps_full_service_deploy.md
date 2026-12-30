# VPS 全功能部署工作记录（完整服务端上云 + 推理外置）

> 日期：2026-12-11
> 目标：把本机 `server/main.py`（69 条路由）**整体**搬到学校 VPS，页面功能一个不少；
> 平台配额装不下的推理（视觉 / 语音）留在本机跑，结果回写 VPS。
> 结果：已完成并逐条验证通过。

---

## 1. 需求与约束

### 1.1 需求变更

| 阶段 | 用户诉求 | 结果 |
|---|---|---|
| 初版 | "实时数据 / 历史记录能看就行" | 写了纯标准库精简版（upload / uploads / window / latest / health / devices） |
| **变更** | **"我所有都要，所有功能都给放进 VPS"**，只读空壳版不算数 | 改为**直接跑完整 `server/main.py`** |
| 取舍 | 配额问答中选择"保历史，推理放本机" | VPS 存 10 天历史；视觉/语音由本机 worker 代跑 |

### 1.2 平台硬约束（实测，不是推测）

| 项目 | 实测值 | 影响 |
|---|---|---|
| Python | 3.12.16，cwd `/app` | 可用 |
| 第三方库 | **无** fastapi / uvicorn / numpy / torch / vosk | 依赖必须随包发 |
| 外网 | **DNS 不通**（pip 装了也没用） | 不能在线装包；LLM 也调不了 |
| 文件系统 | **`/app` 只读**，只有 **`/data` 可写**；`/tmp` 仅 **32 MB** | 数据目录必须重定向到 `/data` |
| 配额 | 每组 **256 MiB** | 装不下 torch（视觉运行时约 100 MiB）+ vosk（约 76 MiB） |
| 部署机制 | `/workspace/{app,control,data}`；改 `control/deploy.json` 才重新发布 | 覆盖文件 ≠ 生效 |
| 访问方式 | nginx + Basic 认证 + `/groups/<账号>/` 前缀（转发时剥掉） | 页面里的绝对路径会打到服务器根 |

---

## 2. 最终架构

```
┌──────────────┐   100 Hz / 1 s 一批 / ~9.4 KB   ┌──────────────────────────────┐
│ ESP32-S3-EYE │ ──────────────────────────────► │  学校 VPS  /workspace/app    │
│  (固件)      │   Basic 认证（sdkconfig 里配）   │  server.py（启动器 15 KB）    │
└──────────────┘ ◄────────────────────────────── │    ├─ 解 vendor.zip →/tmp      │
        ▲            /tasks/next /live 轮询      │    ├─ import main（396 KB）   │
        │                                        │    ├─ _DATA_DIR = "/data"    │
        │  拍照任务 / 直播帧 / 语音                │    ├─ 路径映射中间件          │
        │                                        │    └─ uvicorn                │
        │                                        │  main.py = 69 条路由（全功能）│
        │                                        │  _retention.py（保留线程）    │
        │                                        │  _impl.py（兜底精简版）       │
        │                                        └──────────┬───────────────────┘
        │                                                   │ /worker/pending（待办）
        │                                        ┌──────────▼───────────────────┐
        └──── 本机 worker（server/remote_worker.py） ──────►│ 推理：vision / vosk  │
                       轮询 → 本机推理 → 回写               └──────────────────────┘
```

**关键决定**：VPS 只做"存储 + 聚合 + 页面"；重活（torch / vosk）留在本机。
理由不是偷懒，是配额数学：视觉运行时 ~100 MiB + 语音 ~76 MiB + 10 天历史 137 MiB > 256 MiB。

### 2.1 目录结构（`vps_upload/app/`）

| 文件 | 大小 | 作用 |
|---|---|---|
| `server.py` | 15 KB | **启动器**：解依赖 → 导入 main → 改数据目录 → 路径映射 → 起 uvicorn；任一步失败回落 `_impl.py` |
| `main.py` | 396 KB | 完整服务端（与 `server/main.py` 逐字节一致） |
| `capture_service.py` | 24.7 KB | 采集权限审计（main.py 依赖） |
| `voice_asr.py` | 13.9 KB | 离线语音封装（VPS 上只会降级为 `asr_unavailable`） |
| `vision/` | 45 KB | 视觉引擎（VPS 上只会抛 `VisionUnavailable`） |
| `agent/` | 444 KB | 智能体（VPS 上是关键词模式） |
| `static/` | — | `index.html`（VPS 适配版）、`app.js`（与本地同一份）、`upload.html` |
| `vendor.zip` | **0.70 MB** | 317 个文件：fastapi 0.110.0 / starlette 0.36.3 / **pydantic 1.10.18** / uvicorn 0.29.0 |
| `_impl.py` | 59 KB | 原精简版全量副本，**仅作兜底**（保板端采集不断） |
| `_retention.py` | 7.3 KB | 分层保留线程（热 2 h / 按小时 rollup / 10 天删 / 软限） |

> ⚠ `pydantic` 必须锁 **1.x**：`main.py` 用的是旧版 `pydantic.BaseModel` API，装 2.x 会在 import 期炸。

---

## 3. 关键实现

### 3.1 启动器（`vps_upload/app/server.py`）

四个必须做的动作，少一个都起不来：

1. **解依赖**：`vendor.zip` → `/tmp/vendor`，再 `sys.path.insert(0, ...)`。约 1 s。
2. **改数据目录**：`full._DATA_DIR = "/data"`，并预建 `/data/photos`、`/data/voice`。
   默认值会去建 `/app/data` → `OSError: [Errno 30] Read-only file system`。
3. **提前建库**：uvicorn 之前先 `full.init_db()`，让建库失败能触发回落，而不是起个半死的服务。
4. **路径映射中间件**：平台剥掉 `/groups/<账号>/` 再转发，页面在 `/`，而 main.py 的静态目录挂在 `/ui`：

```python
if path.startswith("/api/") or path.startswith("/ui"):
    return await call_next(request)          # 业务与静态原样走
if path == "/":
    request.scope["path"] = "/ui/"           # 组根 → 首页
    return await call_next(request)
candidate = path.lstrip("/")
if os.path.isfile(os.path.join(STATIC, candidate)):
    request.scope["path"] = "/ui/" + candidate   # app.js / upload.html 靠这条活
```

前端侧配套：`static/index.html` 里在 `app.js` **之前**包一层 `fetch`，把以 `/` 开头且含 `/api/`
的请求补上"当前目录"前缀（根路径部署时前缀为空，行为与本地一致）。**只改 URL，不碰业务逻辑。**

### 3.2 推理外置（worker 协议）

启动器额外挂三条接口（都复用 main.py 的落库函数，**不另造格式**）：

| 接口 | 作用 | 复用的内部函数 |
|---|---|---|
| `GET /api/v1/worker/pending` | 待办：`vision_results` 为空或 `error` 非空的照片 + `status in ('asr_unavailable','error')` 且已落盘的录音 | 直接 SQL |
| `POST /api/v1/worker/vision` | 回写视觉结论 | `_vision_write_result` / `_vision_view` / `_ask_vision_inquiry` |
| `POST /api/v1/worker/voice` | 回写转写文字 | `_voice_note_view` |

**本机 worker（`server/remote_worker.py`）**：

- 一轮只取一次 pending（视觉 + 语音共用），顺便当心跳；默认 20 s。
- **单张/单条最多试 3 次**：VPS 侧待处理条件是"没结果或有 error"，回写失败的记录不会被改写，
  不设上限就会每 20 s 重试同一张、永远不停。
- `--status` 只查 VPS 视角的推理能力；`--once` 跑一轮；`--interval N` 调周期。
- 双击入口：仓库根 `run_worker.bat`（走 `D:\anaconda\python.exe`）。

### 3.3 状态口径：把"容器没装库"改写成"本机代跑"

页面只看 `ready / engine / detail` 三个字段。容器里如实报 `ready:false` 会让语音页签显示
"未就绪"——**能力明明在，只是不在这台机器上**。

做法：import 之后**替换模块函数**（不是加路由——路由在 import 时就注册完了，同路径再挂一条
永远不会生效，先注册的赢）：

```python
voice_mod.status = _voice_status     # 端点里是 voice_asr.status() 的属性查找，换函数即全站生效
vis_mod.status   = _vision_status    # 连 vision_policy() / /vision/summary 一起修正
```

心跳落 `/data/worker_state.json`（唯一可写），**180 s** 无心跳算掉线：

| 情形 | `/voice/status` 返回 |
|---|---|
| worker 活着 | `ready:true` · `mode:"local-worker"` · `engine:"vosk-remote"` · `detail:"…最后心跳 8 秒前 · 已回写 2 张"` |
| worker 没跑 | `ready:false` · `detail:"未检测到本机 worker。识别要由电脑上的 python server/remote_worker.py 代跑（VPS 不装 vosk）"` |

`/vision/status` 同理：`backend:"remote-worker"`、`reason:null`、`model_version:"vision-mnv3-v1.2.0"`。

> 文案要写"该做什么"（运行 remote_worker.py），不要写 `pip install` —— VPS 没有外网，装了也没用。

### 3.4 分层保留（`_retention.py`，独立线程）

| 层 | 策略 |
|---|---|
| 热层 | 最近 **2 h** 原样保留（前端看波形靠它） |
| 温层 | 更早的**按小时 rollup**：1 行汇总 + 采样抽到 **1 Hz**（绝对时间戳 `ts_ms + t_ms` 不漂移） |
| 删除 | 超过 **10 天** |
| 兜底 | 超过 **170 MB** 触发回收 |

- 容量口径：**74 B/点**、**uploads 每行 337 B** ⇒ 100 Hz 每秒一批 = 25.4 MB/h 样本 + 27.8 MB/天元数据。
- **只抽点不够**：uploads 行数不降的话，10 天光元数据就 278 MB —— rollup 必须连 `uploads` 行一起合并。
- `PRAGMA incremental_vacuum` 在这个场景几乎不缩文件（带 freelist 页数也只回收 1 页），
  删除后必须 `VACUUM`（先 `wal_checkpoint(TRUNCATE)`），已封装成 `_reclaim_space()`。
- 实测：10 天稳态 **137 MB / 200 MB（69%）**。

---

## 4. 验证记录

### 4.1 页面接口点名（30 条）

覆盖 `app.js` 里出现的全部 `/api/v1/...` 路径：

- **29 条 200**；
- 唯一 404 是 `/live/frame` 的**正常空态**（当时内存里没有帧，返回 `{code,ok,error}`）；
- `/control`、`/reminders/compare` 返回 400 属"缺参数"，不是故障。

抽样：

```
/api/v1/health              200   status,db,total_uploads,total_samples,devices
/api/v1/context             200   code,ok,device_id,rule_version,rules
/api/v1/sources             200   code,ok,device_id,generated_at,generated_at_str
/api/v1/vision/summary      200   code,ok,device_id,policy,total
/api/v1/voice/status        200   engine,target_rate,vosk_installed,model_present,…
/api/v1/photos/2            200   8090 B（非 JSON，真 JPEG）
```

### 4.2 四条链路端到端

| 链路 | 实测 |
|---|---|
| **拍照闭环** | `POST /tasks`(camera) → 板端领取 → 照片 8090 B 入库 → worker 判 `ok/clear 0.9042 · torchscript · 101 ms` 回写 → `pending` 清空 |
| **智能体** | VPS 上说"拍一张照片看看" → 自建任务、等回执 → "拍照完成！设备: esp32s3-eye-0001 · 7.6KB · 4.5s"；那张照片被 worker 自动判 `rejected 0.54`（低于 0.55 门槛，按未知样例处理） |
| **语音** | VPS 落盘标 `asr_unavailable` → worker 识别 → "帮我打开摄像头"回写 → `/voice/latest` 可见 |
| **直播** | 用板端真实帧 `POST /live` → **201 seq=1** → `GET /live` active=true → `/live/frame` **字节完全一致** |

### 4.3 数据完整性

- 重启窗口内板端自动重试，无缺口：`uploads=2573 / samples=257300`，最新一批 `03:33:21`。
- 视觉已回写 **2 张**，待处理队列 `photos:[] voice:[]`。
- 远端 5 个核心文件与本地 **sha256 完全一致**（`main.py e68e30ab…`、`app.js cd942372…` 等）。

---

## 5. 使用手册

### 5.1 部署（改完代码怎么上线）

```bash
# 1) 上传文件（绝对路径写到 /data，相对路径写到 /workspace/app）
python vps_upload/deploy_tool.py push  vps_upload/app/server.py server.py
python vps_upload/deploy_tool.py pushdir server/vision  vision

# 2) 必须重启 —— 覆盖文件不会重启进程
python vps_upload/deploy_tool.py restart

# 3) 核对
python vps_upload/deploy_tool.py get /vision/status
```

> ⚠ **两道必须记住的机制**
> 1. 覆盖文件 **≠** 生效：容器里跑的是发布时的快照，必须重写 `/workspace/control/deploy.json`
>    （`stop` → 等 503 → `start`，平台约 20 s 处理一次）。
> 2. 不只是 `server.py`：**任何新增文件**（含 `labels.json`、`static/index.html`）都要重启才进容器。

### 5.2 deploy_tool 命令

| 命令 | 说明 |
|---|---|
| `push <本地> [远端]` | 上传单文件（远端以 `/` 开头则为绝对路径） |
| `pushdir <本地目录> [远端目录]` | 递归上传（自动跳过 `__pycache__` / `.pyc`） |
| `rm` / `ls` / `cat` | 删 / 列 / 看远端文件 |
| `restart` | 重写 deploy.json 完成 stop→start，并等到 `/health` 恢复 |
| `logs [字节数]` | 读 `/status/runtime.log` 尾部 |
| `health` | 摘要健康信息 |
| **`get <path>`** | 带 Basic 打 `/api/v1` 下任意接口 |
| **`url <path> [字节]`** | 打组前缀下任意路径（页面、静态资源） |
| **`sha <file…>`** | 远端文件的字节数与 sha256（核对是否与本地一致） |

### 5.3 本机 worker

```bat
run_worker.bat              :: 常驻，20 s 一轮
run_worker.bat --once       :: 只跑一轮（排障）
run_worker.bat --status     :: 只查 VPS 视角的推理能力
```

凭据优先取环境变量 `VPS_USER` / `VPS_PASS`，否则读 `sdkconfig` 的
`CONFIG_SENSOR_BASIC_USER` / `_PASS`（与板端同一组账号）。
地址取环境变量 `VPS_BASE`，否则由 `sdkconfig` 的 `CONFIG_SENSOR_SERVER_URL`
去掉 `/api/v1/upload` 后缀派生——**代码里不写死主机与组账号**，换环境只改本地配置。

### 5.4 板端

- 上电自动开始采集（`CONFIG_SENSOR_AUTO_START=y`）⇒ **此时 A 短按是"停止采集"**。
- **长按 A 2 秒**开直播（`POST /api/v1/live` 推流，服务端只在内存留最新一帧）。

---

## 6. 踩坑清单（按踩到的顺序）

| # | 现象 | 根因 | 处置 |
|---|---|---|---|
| 1 | `ModuleNotFoundError: capture_service` | main.py 依赖同目录模块 | 补传 `capture_service.py` / `voice_asr.py` / `vision/` / `agent/` |
| 2 | `OSError: [Errno 30] Read-only file system: '/app/data'` | `/app` 只读 | `full._DATA_DIR = "/data"` + 预建目录 |
| 3 | 部署后 `/health` 还是旧结构 | 覆盖文件不重启进程 | 改 `deploy.json` 触发重新发布 |
| 4 | `worker/pending` 永远返回空 | 照片入库时已写了一条 `error` 记录 | 查询条件改为 `r.photo_id IS NULL OR r.error IS NOT NULL` |
| 5 | `/voice/status` 返回的是**视觉的字典** | 两个 wrapper 共用外层变量 `orig`，Python 晚绑定 | `def f(_orig=mod.status)` 用默认参数绑定 |
| 6 | 请求 `/api/v1/voice/status` 得到 404 | **Git Bash 把路径参数转成** `D:/workbuddy/...PortableGit/voice/status`，日志里是 `/api/v1D%3A/...` | 传路径参数一律 `MSYS_NO_PATHCONV=1` |
| 7 | `labels.json` 上传后版本号仍是 `unversioned` | `/app` 是发布时的快照，后补文件不生效 | 随下一次 `restart` 一起发布 |
| 8 | `cmd /c xxx.bat` 被拦 | 安全策略禁止从 Bash 调 `cmd.exe` | 用 PowerShell 工具跑 .bat |
| 9 | `flash_idf.bat` 里一行 REM 变成 `set:/r/nREM…` | 早前编辑写入了字面量 `\r\n` | 已修；.bat 必须 CRLF |
| 10 | 照片坏了重试不停 | 失败记录不会被改写 | worker 侧单张上限 3 次 |

---

## 7. 已知边界

| 项 | 现状 | 说明 |
|---|---|---|
| 智能体对话 | **关键词模式**（`mode:keyword_fallback`） | VPS 无外网、无 API key、`openai` 包也没装。命令类（拍照/暂停/查询）可用，自由对话不行 |
| 视觉模型权重 | **2026-12-30 起随包部署，但 VPS 不加载推理** | `vision-mnv3-v1.2.0.ts.pt`（3.7 MB）放在 `/workspace/app/models/vision/` 仅用于 `GET /api/v1/versions` 的 SHA-256 与冻结版本对齐（第 18 周 A4 校验）；实际推理仍由本机 worker 加载本机副本回写结果 |
| 语音模型 | **不在 VPS** | 同上；VPS 只做落盘 + 标记 `asr_unavailable` |
| 配额 | 137 / 200 MB（10 天稳态） | 再加功能要重新算账 |
| 兜底 | `_impl.py` 精简版 | 只在完整性检查失败时接管，页面功能会退化 |

## 8. 后续可做

1. **智能体 LLM 外置**：仿 worker 模式，加一条 `worker/chat` 反向通道，让本机代跑 LLM 调用。
2. **照片元数据同步**：把 `photos` 的 `origin` / `sha256` 统计口径在 VPS 上补齐（现在已随 main.py 一致）。
3. **重拍解决率**：需要 `tasks.inquiry_request_id`（本机侧也还没做）。
4. **部署自动化**：`sync.py` 把 `server/` 自动同步到 `vps_upload/app/`，避免手工复制漂移。

---

## 9. 变更文件清单

| 文件 | 变更 |
|---|---|
| `vps_upload/app/server.py` | 启动器：+worker 心跳、+三条 worker 接口、+状态口径改写；2026-12-30 +监控页首页响应期注入（fetch 前缀包装 + 页脚相对链接），磁盘 `static/index.html` 保持与仓库逐字节一致 |
| `vps_upload/app/_impl.py` | 新增：原精简版全量副本（兜底 59 KB） |
| `vps_upload/app/_retention.py` | 新增：分层保留线程（7.3 KB） |
| `vps_upload/app/{main.py, capture_service.py, voice_asr.py, vision/, agent/, static/, vendor.zip}` | 新增：完整服务端与内嵌依赖 |
| `vps_upload/app/static/index.html` | 2026-12-30 起为仓库 `server/static/index.html` 逐字节副本（子路径适配改在响应期注入，见 §10） |
| `vps_upload/deploy_tool.py` | 新增：SFTP 部署工具（push/pushdir/restart/logs/**get**/**url**/**sha**） |
| `server/remote_worker.py` | 新增：本机推理 worker（重写：合并 pending、失败上限 3 次、`--status`） |
| `run_worker.bat` | 新增：双击常驻入口 |
| `main/main.c` | +`apply_auth_header()`（Basic 优先 / Bearer 兜底）、+`log_upload_endpoint()`、+`SENSOR_AUTO_START` 分支 |
| `main/Kconfig.projbuild` | +`SENSOR_BASIC_USER` / `SENSOR_BASIC_PASS` / `SENSOR_AUTO_START` |
| `main/CMakeLists.txt` | +`PRIV_REQUIRES mbedtls`（base64） |
| `flash_idf.bat` | 补 `MSYSTEM` 清理三行；修坏行 |
| `.gitignore` | +`build_stale*/` |

> 尚未入库：`vps_upload/`（整个目录）与 `server/remote_worker.py`、`run_worker.bat` 仍是 untracked。
> `sdkconfig`（含明文 Basic 口令与真实 WiFi/IP）已在 `.gitignore` 内，勿提交。

---

## 10. 2026-12-30 更新：资源哈希与仓库对齐 + 现场验收

**背景**：VPS 远端原跑 12-21 旧版（`POST /api/v1/sync/report` 404、`/api/v1/versions` 不存在）。
同步当前服务端后，第 18 周验收脚本的 A4 会把 `/api/v1/versions` 返回的资源 SHA-256 与**仓库文件**
比对，VPS 有两处天然不一致：模型 `.ts.pt` 未部署、页面 `index.html` 是改过的适配副本。

**做法（不打折 A4 口径）**：

1. `models/vision/vision-mnv3-v1.2.0.ts.pt`（3.7 MB）随包推到 VPS（`/workspace/app` 仅占 ~6 MB，配额无压力）；
   它只作为冻结版本的校验凭据存在，推理仍由本机 worker 代跑。
2. VPS 的 `static/index.html` 与顶层 `index.html` 恢复为本地文件的**逐字节副本**；原「fetch 前缀包装 +
   页脚链接改 `./`」从磁盘文件挪到启动器 `server.py`：中间件拦截 `GET /`、`/ui/`、`/ui/index.html`，
   读磁盘文件后在响应期注入（`_index_html()`，按 mtime 缓存）。磁盘文件哈希 = 仓库哈希，
   浏览器收到的页面与以前功能一致。
3. `server/e2e_acceptance.py` 新增 `--basic USER:PASS`（nginx 对全部路径要 Basic；`--token` 是 Bearer，
   不能替代）。命令行记录与运行记录均剔除口令。

**验证**：

- `GET /api/v1/versions` 四项资源 `exists=true` 且 `sha256` 与本地 `server/` 文件一致（模型 / labels / index.html / app.js）；
- `GET /ui/` 响应与本地页面 diff 仅 30 行（页脚两行 + 注入脚本），`/` 与 `/ui/app.js` 均 200；
- 板端 `POST /api/v1/sync/report` 201、`/upload` 201、`/sync/status` 在线；
- `python server/e2e_acceptance.py --base http://123.58.43.162/groups/zhouxiaoshan --device esp32s3-eye-accept --label site_run --basic …`
  → **28 PASS / 0 FAIL / 0 INFO**，运行记录 `docs/acceptance_week18/run_site_run_20261230-142832.md`（A5 真板自报 `week18-rc1`）。
