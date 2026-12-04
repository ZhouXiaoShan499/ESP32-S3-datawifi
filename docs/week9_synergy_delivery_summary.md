# 第 9 周「系统主动问人 + 三通道协同」交付总结

> 写于 2026-12-04。范围：从「功能看起来不存在」的现场疑问，到询问全局可见、板端优先显示、
> 协同口径量化、以及一次 GitHub Flow 流程纠正。
> 细节实现见 `docs/vision_week9.md` 第十一 / 十二节；计数口径见
> `docs/event_ui_accuracy_fix_plan.md` 第八节。

---

## 一、结论先说

课程要求的两句话，一句已成立、一句部分成立：

| 课程要求 | 现状 | 说明 |
|---|---|---|
| 检测到特定事件或识别不确定时，系统主动向用户发起询问 | **成立** | 四类触发（`blocked` / `degraded` / `low` / `unknown`），网页 + 板端双通道提示，300 s TTL |
| 语音、视觉、实体操作综合协同 | **成立，但方向是单向的** | 三条通道都能**回答**同一个询问；系统**不用语音提问**（板端无喇叭） |
| 真机联合验证 | **未完成** | 固件只到 `BUILD_EXIT=0`，未烧录；语音链路是打桩 ASR 回归 |

真正的问题不是「没做」，而是**做了但看不见**：链路一直通，入口藏在一个 tab 里，
没有跨页提示，板端提示又被动作协议盖住。本轮把「可见性」补齐，并顺手修掉两个计数/队列 bug。

---

## 二、问题定位：三个缺口 + 两个 bug

### 2.1 结构性缺口

| 编号 | 现象 | 根因 |
|---|---|---|
| G1 | 停在「实时数据」「事件闭环」页时，完全不知道有人在等回答 | `refreshVision()` 只在 `#tab=vision` 激活时调用（`app.js` 的 `refreshTab`），主轮询不查询问 |
| G2 | 没有任何跨分区提示 | 徽章只在卡片内部；没有 tab 角标、没有横幅、没有声音 |
| G3 | 板端屏幕看不到 ASK | 第 188 行优先级是「五种动作协议 → ASK → 闭环」，跑协议时 ASK 被压在下面；绿灯只慢闪 1 秒，背对板子就错过 |
| G4 | 系统不会主动开口 | `respond_inquiry` 只在用户先说「确认重拍」时生效，方向是反的 |

### 2.2 两个 bug

**bug 1：两类事件混在一张表里。**
`#tab=event` 原来查 `GET /events`，`alert`（板端按键）与 `vision_*`（视觉询问）混排，
只靠 `limit` 排序。后果：标题只能写「板端按键 / 视觉主动询问」，人得靠按钮文案反推类型，
两边徽章数字互相污染。

**bug 2：徽章永远显示「共 8 条」。**
不是去重，也不丢事件。实测运行中的服务：

```
GET /api/v1/events?device_id=esp32s3-eye-0001&limit=2
KEYS = ['code','count','events','ok','pending']   ← 没有 total
```

而同一时刻直读库是 17 条（11 条 alert + 6 条 vision_*）。根因是 **服务进程没重启**——
那个 `python main.py`（PID 20204）启动于 19:44:54，早于 `total` 字段上线；前端当时的兜底是
`total = data.total ?? list.length`，而 `list` 被 `limit=8` 填满，所以永远等于 8。
它统计的是「这次拉回几条」，不是「库里有几条」。

> 另一个容易被误判成「丢事件」的点：固件 `loop_trigger_button_cb` 在 `LOOP_TRIGGERED` /
> `LOOP_WAITING_ACK` 状态下会忽略再按（防同一次事件重复登记）。事件未结束前连按，本来就只有一条。

---

## 三、整改明细

### 3.1 前端（`server/static/app.js` / `index.html`）

| 改动 | 要点 |
|---|---|
| `refreshInquirySignal()` | 挂进主轮询，**与当前分区无关**；3 s 节流查 `active=1&limit=3` |
| 为什么 3 s | 该接口要跑惰性过期 + `JOIN photos`，比 `/devices` 重；「有没有人等我」晚 2 秒知道没区别 |
| 为什么 `limit=3` | `active=1` 同时含 `pending` 与 `ack`，最新一条可能是 ack；取 1 条会把真正的 pending 挡住 |
| 为什么不带 `device_id` | 切设备不该让提示消失，询问属于这台机器上的任意设备 |
| tab 角标 | 视觉结果 tab 右侧红点数字，`pending` 用服务端**全量 COUNT** |
| 顶部横幅 | 非模态：`镜头被遮挡 · 照片 #42 · 剩 4 分 58 秒` + `去处理 / 忽略 / ×` |
| 三个出口语义 | 「去处理」只切页（人还没回答）；「忽略」走 `/events/respond` 真取消；「×」只收起横幅，角标仍在 |
| 倒计时 | 由本地 `expires_at` 算，1 s 走一格，不额外请求 |
| 语音播报 | 复用 `voiceSpeak()`，**默认关**；`getVoices()` 找不到 `zh-*` 就只显示横幅并 `console.warn` |
| 事件分栏 | `#tab=event` 请求加 `?kind=alert`，标题改「闭环事件（板端按键）」，新增「类型」列 |
| 计数兜底 | `setTableCaption()`：`shown < total` 显示「最近 8 条 / 共 15 条」；`total` 缺失时显示「最近 N 条」+「服务端未重启」，不再冒充总数 |

### 3.2 固件（`main/main.c`，已编译未烧）

| 改动 | 说明 |
|---|---|
| 188 行优先级 | 改为 **ASK → 五种动作协议 → 闭环 → 状态**。取舍：询问有 TTL 且过期不补问；协议进度是连续量，晚看不会丢，两者损失不对等 |
| 绿灯 | 从「慢闪两下」改为**常亮到询问收口**。闪 1 秒，人背对就错过 |
| 位分配 | `0x80` = slow（次数 0 = 常亮）、`0x40` = 回静息，低 6 位仍是次数；闭环闪灯结束时若 `s_inquiry_active` 为真，灯保持亮 |
| `inquiry_fetch` 取队列 | `active=1&limit=1` → `limit=3`，遍历只认 `status == "pending"`；`ack` 不再显示（人已选过「稍后」，屏幕不该继续催） |
| 缓冲 | `INQUIRY_RESP_BUF_LEN` 1024 → **4096**；实测 3 条询问 JSON = 2890 B（中文 3 字节），2048 会截断最后一条 |

> 最后两项与 `main.c` 里的本机真实 WiFi/IP 在同一文件，按约定**只在工作区、未入库**。

### 3.3 服务端（`server/main.py`）

| 改动 | 说明 |
|---|---|
| `/vision/summary.inquiries` | 新增 `by_channel`（web/device/agent）、`responded`、`responded_rate`、`avg_response_s` |
| 口径 | 统计前先 `_expire_stale_events()`，与 `/vision/inquiries` 同一时点；`ack` 算「已回应」但不收口，所以 `responded` 可大于 `confirmed + ignored`；三条通道固定列出（0 也列） |
| `list_events` / `/vision/inquiries` | `pending` 改全量 COUNT，新增 `total` |

### 3.4 工具与测试

| 项 | 内容 |
|---|---|
| `server/demo_inquiry.py`（新增） | 全黑 JPEG → `POST /photos` → 本地推理判 `blocked` → 登记 `vision_blocked` → 轮询 `active=1` 打印询问 ID 与深链。纯标准库（urllib），Pillow 缺失退回内置 16×16 黑图；失败时按顺序给出四个可能原因（判 ok / 冷却期 / 同类未终态 / 总开关关闭） |
| `server/test_synergy.py` | 44 项（+2：ASK 分支 index 在 `s_fall_protocol_active` 之前；绿灯常亮且不再 `SLOW\|2`） |
| `server/test_vision_inquiry.py` | 16 项（+1：协同口径三件套；冷却那条改 `by=device`，让两路都被记到） |
| `server/e2e_ui_check.py` | 228 项（+4：横幅在视觉页可见、角标带数字、切到 `#tab=data` 横幅仍在、角标不丢） |
| `check_secrets.py` | 校验「源码默认值是否为占位符」，`--staged` 接 CI；不存真实凭据 |

---

## 四、交付流程：一次 GitHub Flow 纠正

第一版是把 `f60db0a` 本地 `merge --ff-only` 后直推 `main` —— 等于没走 PR，属于违规。
按用户要求纠正：

| 步骤 | 动作 | 结果 |
|---|---|---|
| ① 备份 | 从 `f60db0a` 开 `feature/inquiry-visibility` 并 push | 提交先保住 |
| ② 撤 main | `git branch -f main eae6892` + `push --force-with-lease=refs/heads/main:f60db0a` | main 回到未合并状态 |
| ③ 发 PR | **PR #6**（改动摘要 / 验证证据 / 风险） | https://github.com/ZhouXiaoShan499/ESP32-S3-datawifi/pull/6 |
| ④ 等 CI | `server 自测` 51 s ✅、`视觉推理自测` 38 s ✅ | 工作流 `success` |
| ⑤ 合并 | `gh pr merge --merge` | 合并提交 `db8035d` |
| ⑥ 删分支 | 本地 + 远端 | `ls-remote` 已无该分支 |

工作区文件全程在功能分支上，未被回退。

**CI 的一个既有缺陷**：`gitleaks-action@v2` 新版在 `pull_request` 事件上必须拿到
`GITHUB_TOKEN`，workflow 没传 → 报 `GITHUB_TOKEN is now required to scan pull requests`。
该 job 是 `continue-on-error: true`，**工作流整体仍 success**，真门禁是 `server 自测` +
`视觉推理自测`。这也解释了为什么以前直推 main 从不报错——只有 PR 才会踩到。
要修需加 `env: GITHUB_TOKEN` + `permissions: pull-requests: read`，但历史泄漏仍在，修完照样红，
所以没有混进本次 PR。

---

## 五、验证矩阵

| 项 | 结果 |
|---|---|
| `e2e_ui_check.py` | **228 项全过**（其中「切到 `#tab=data` 横幅仍在」才是 G1 的真正证据） |
| `test_synergy.py` | **44 项** |
| `test_events.py` | 33 项，无回归 |
| `test_vision_inquiry.py` | **16 项** |
| `e2e_server_check.py` | 全过 |
| 固件 | `BUILD_EXIT=0`，产物 1.56 MB，**未烧录** |
| `demo_inquiry.py` | 连跑三次（新建 / 复用 / JSON），退出码 0/0/0，实测 `blocked 0.83` |
| `check_secrets.py` | 通过；真实 WiFi / IP 只留在 `sdkconfig`（已 gitignore） |

e2e 顺手修了测试自身的坑：脚本里 5 处裸 `sqlite3.connect(_DB)` 改为 `main._connect()`。
裸连接绕过 `_wal_attach_lock`，在 `-wal` 刚删的瞬间会拿到只读视图（Windows 必现），
把正常断言变成 500。

---

## 六、现场演示剧本（5 步，约 1 分钟）

```bash
# 1) 起服务（用正式库）
cd "D:/data_capture_sim (2)/data_capture_sim (3)/data_capture_sim/server"
D:/Anaconda3/python.exe main.py

# 2) 另开一个终端，造一条真询问（不用等真机遮挡）
D:/Anaconda3/python.exe demo_inquiry.py
```

3. 浏览器打开 `http://127.0.0.1:8000/ui/`，**Ctrl+F5** 硬刷新；
   顶部出现黄色横幅「镜头被遮挡 · 照片 #42 · 剩 4 分 58 秒」，`视觉结果` tab 出现红点 `1`。
4. 切到「实时数据」「事件闭环」任意一页 —— 横幅仍在（这就是 G1 修好的证据）。
5. 三条回应路径各演示一次：网页「确认并重拍」/ 语音说「确认重拍」/ 板端 Button D 单击；
   随后看 `/vision/summary` 的 `by_channel` 与 `avg_response_s` 变化。

预期读数（按当前正式库，重启后）：闭环事件徽章「共 11 条」、视觉询问徽章「共 6 条」，
两张表互不包含，按一次键只会让前一个数字 +1。

---

## 七、答辩口径：技术栈与「要不要调模型」

**这条链路不调用任何外部大模型** —— 不需要 API Key、不联网、不花钱，只把本机已算好的结论
送到人眼前，不新增推理。

| 名称 | 是什么 | 跑在哪 | 联网 | 本次是否新增 |
|---|---|---|---|---|
| 视觉判别 | MobileNetV3-Small，3.56 MB，三分类 | 本机 CPU（TorchScript） | 否 | 不新增（实测均 192 ms） |
| 语音识别 | Vosk 中文小模型 | 本机 CPU | 否 | 不新增 |
| 语音播报 | 浏览器 `speechSynthesis` | 系统语音 | 否 | 新增调用（不算模型） |
| 语义理解 | 关键词规则（不是模型） | 本机 | 否 | 不新增 |
| 大语言模型 | gpt-4o-mini / 本地 qwen | — | 会联网 | **不启用** |

整套系统技术栈：

- **端**：ESP32-S3-EYE / ESP-IDF 5.4.3 / FreeRTOS 双核任务 / LVGL 9.6（240×240）/ DVP 相机 /
  QMA6100P（I2C 400 kHz）/ WiFi HTTP
- **边（本机）**：Python 3.11 + FastAPI + uvicorn + SQLite（WAL，手写迁移）/ TorchScript 本地推理 /
  Vosk 离线 ASR / 自研意图路由 + 受限工具白名单
- **云**：无。没有 VPS，本机即服务端
- **应用**：原生 HTML/CSS/JS 单页，11 个 tab，800 ms 轮询，零 CDN，离线可用

一句话：**端侧采集 + 边缘推理 + 本地闭环**，断网也能完整演示。

---

## 八、已知边界（别当成做完了）

| 边界 | 说明 |
|---|---|
| 页面不开着就没有提示 | 横幅与播报都在浏览器内，服务端没有 WebSocket 推送通道；关掉页面只剩板端屏幕与绿灯 |
| 语音是单向的 | 板端只有麦克风（`bsp_audio_codec_microphone_init`），**没有喇叭**，做不了本地 TTS；「系统用语音问人」只能靠网页播报 |
| 中文语音包依赖系统 | 无 `zh-*` voice 时只显示横幅、不播报，避免英文音色硬念中文 |
| 常亮不区分程度 | `blocked` / `degraded` / `unknown` 都常亮，只有屏幕文本区分原因（240 px 放不下更多） |
| 不是视频流实时推理 | 询问只在照片入库那一刻产生（手动 / 定时轮拍 / Agent / 直播截图）；没人拍照就没有检测 |
| 没有语义事件 | 模型输出是画面**可用性**（clear/blocked/degraded），不是「有人 / 跌倒 / 火焰」；IMU 五种动作协议是演示姿态，不触发拍照与询问 |
| 重拍解决率未量化 | `recapture_request_id` 只存在 `reminder_feedback.correction` 的 JSON 里，`tasks` 表无指向询问的字段 |
| 真机未验 | 屏幕优先级、绿灯常亮、Button D 分流只到源码断言与编译通过 |

---

## 九、待办与优先级

| 优先级 | 事项 | 理由 |
|---|---|---|
| P0 | 烧录固件，跑通四条回应路径（网页确认 / 网页忽略 / 语音确认 / Button D） | 决定能不能稳定演示 |
| P1 | 给 `tasks` 加 `inquiry_request_id`，JOIN 重拍照片的 `vision_results` 算「重拍解决率」 | 「协同有效」的硬证据 |
| P2 | 定时轮拍（30 s/张）+ 询问 = 准实时监测（固件零改动） | 补「持续监测」的观感 |
| P3 | 语义事件（扩模型或 IMU 阈值联动抓拍）→ 需先确认课程口径 | 范围问题，做了可能不对 |
| P4 | 语音口径落文档：语音用于回应，提示走视觉/实体通道 | 符合硬件事实，答辩不被追问 |

---

## 十、当前仓库状态

| 项 | 值 |
|---|---|
| `main` | `db8035d`（PR #6 合并提交） |
| 当前分支 | `feat/inquiry-synergy-metrics` @ `941a2ac`（README / docs / server / test，**未 push**） |
| 工作区未提交 | `main/main.c`（`limit=3` + 只认 pending + 4096 缓冲）、`main/Kconfig.projbuild`（本机真实 WiFi/IP） |
| 正式库 | 事件 12 条（alert）/ 视觉询问 6 条，pending 0 |
