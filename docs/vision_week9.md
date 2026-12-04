# 视觉事件 → 主动询问（第 9 周）

> 对应课程第 9 周「让视觉事件触发主动询问，而不是等人来翻页面」。
>
> 第 8 周已经把照片变成了可理解的结论，但那条链路是**被动**的：人不打开「视觉」tab，
> 就永远不知道镜头被挡住了。本周期把方向反过来 —— 服务端判出问题的**那一刻**就登记
> 一条询问，页面上直接给出「确认并重拍 / 忽略」两个出口，人确认后才真的下发拍照任务。
>
> 相关代码：`server/main.py`（询问登记 + 1 个新接口 + 3 处视图扩展）、
> `server/static/*`（视觉 tab 的询问卡片）、`server/test_vision_inquiry.py`（15 项自测，
> 不需要 torch）、`server/e2e_ui_check.py`（询问卡片与确认链路的 UI 断言）。

---

## 一、结论先行

| 要回答的问题 | 结论 | 证据 |
|---|---|---|
| 判出问题会不会主动问人？ | 会。`analyze_photo` 推理落库后立刻登记一条 `kind=vision_*` 的 event | `test_vision_inquiry.py` 第 2 项 |
| 正常照片会不会打扰人？ | 不会。`clear + ok` 不登记，`inquiry=null` | 第 1 项 |
| 问题持续时会不会刷屏？ | 不会。两道闸门：同类型未终态不再催 + 冷却 120 s | 第 3/9 项 |
| 人能不能拒绝？ | 能。`cancel → cancelled`，**不建任何任务** | 第 5 项 |
| 确认之后真的会重拍吗？ | 会。`confirm → completed` 同时建 `kind=camera` 任务，板端 `/tasks/next` 能领到 | 第 6 项 |
| 没人管会怎样？ | 超过 TTL 惰性判 `expired`，与板端按键事件同一口径；过期后同类型可再问 | 第 12 项 |
| 推理失败会不会误问？ | 不会。`error` 非空直接跳过 —— 缺模型不是画面问题 | 第 11 项 |
| 会不会影响板端按键闭环？ | 不会。`kind` 精确过滤，`alert` 的 confirm 仍不建重拍任务 | 第 14 项 |

**一句话**：没有新造一套「询问系统」，而是把视觉结论接进了**已经跑通的事件闭环**，
因此过期、幂等、终态保护、板端/Web 共用响应接口这些性质全部是继承来的，不是重写的。

---

## 二、为什么复用 events 而不是新建一张表

第 8 周结束时，仓库里已经有两条方向相反的闭环：

| 闭环 | 方向 | 状态机 |
|---|---|---|
| `tasks` | Web → 板端（下发采集/拍照/暂停） | submitted → dispatched → acked → completed / failed / timeout |
| `events` | 板端 → Web（按键呼叫，远端受理） | pending → ack / cancelled / completed，外加 TTL 惰性 expired |

「视觉判出问题 → 问人 → 人确认 → 重拍」本质上就是第二条：**服务端替板端按了一次呼叫键**。
所以询问就是一条 event，只是 `kind` 不同、`source=camera`、多带一个 `photo_id`。

这样做的直接收益（都不是新写的代码）：

- **TTL 过期**：`_expire_stale_events()` 已有的惰性过期，询问无人处理自动转 `expired`；
- **幂等响应**：`POST /api/v1/events/respond` 已处理重复提交与终态回退（409）；
- **终态保护**`EVENT_TERMINAL_STATES` 已定义，去重闸门直接复用；
- **前端事件卡片**：同一张卡片、同一套按钮，只是文案换成「受理 / 忽略 / 确认并重拍」。

代价是 `events` 表多一列 `photo_id`（按键事件为 `NULL`），以及一个
`(device_id, kind, created_at)` 索引供去重查询用。老库升级走
`_migrate_events_columns()`，只 `ALTER TABLE ADD COLUMN`，不动既有行。

---

## 三、链路总览

```
板端 POST /api/v1/photos (JPEG)
        │
        ▼
   store_photo() → analyze_photo()          第 7/8 周原逻辑，不动
        │
        ▼  推理结果落 vision_results
   _ask_vision_inquiry(photo_id, device_id, result, ts_ms)
        │  ① VISION_INQUIRY_ENABLED=0 ? → 跳过
        │  ② result.error 非空 ?        → 跳过（服务端能力问题，不是画面问题）
        │  ③ _vision_inquiry_kind()     → None 表示这张不用问（clear+ok）
        │  ④ 惰性过期 → 查同设备同类型上一条
        │       未终态        → 跳过（人还没回答，别催）
        │       不足冷却秒数  → 跳过（问题持续时按节拍重问）
        ▼
   INSERT events(kind=vision_*, source=camera, status=pending, photo_id=…)
        │
        ├──▶ GET  /api/v1/vision/inquiries        询问队列（带判定与照片上下文）
        ├──▶ GET  /api/v1/vision/results[/{id}]   每条结果多带 inquiry 字段
        ├──▶ GET  /api/v1/vision/summary          多带 inquiries 收口统计
        │
        └──▶ POST /api/v1/events/respond
                 confirm → completed + _create_recapture_task() → kind=camera 任务
                 cancel  → cancelled（什么都不做）
                 accept  → ack（受理，但还没决定）
                 无人处理 → TTL 到点惰性 expired
```

`_ask_vision_inquiry` 的异常由调用方吞掉并打印：**询问是推理之后的附加动作，
绝不能让它把一次成功的推理（乃至一次成功的照片上传）变成 500**（第 15 项自测）。

---

## 四、询问类型与抑制口径

### 类型映射（`_vision_inquiry_kind`）

| 推理结论 | 询问 kind | 中文 | 说明 |
|---|---|---|---|
| `label=blocked`（任意档位） | `vision_blocked` | 镜头被遮挡 | **label 优先于 decision** |
| `label=degraded`（任意档位） | `vision_degraded` | 画面不可用 | 同上 |
| `decision=rejected` 或无 label | `vision_unknown` | 画面未知 | 拒识不带标签 |
| `decision=low` 且 `label=clear` | `vision_low` | 把握不足 | 内容没问题，只是没把握 |
| `label=clear` 且 `decision=ok` | —（不询问） | — | 正常照片不打扰人 |
| `error` 非空 | —（不询问） | — | 见下 |

**label 优先**是刻意的：「低分 + blocked」仍然归 `vision_blocked`，因为「被挡住」
比「模型没把握」更有行动意义 —— 用户该做的是把镜头前的东西拿开，而不是再拍一张。

**推理失败不询问**是本周最容易踩的坑：本机没装 torch 时，`predict()` 抛异常，
每张照片都落成 `decision=rejected, label=NULL`。如果按「拒识 → vision_unknown」
放行，上传 10 张照片就会刷出 10 条询问，而人「确认重拍」也修不好缺模型这件事。
所以 `error` 非空一律跳过，失败原因由 `vision_results.error` 承担（第 11 项自测）。

### 两道抑制闸门

| 闸门 | 条件 | 为什么 |
|---|---|---|
| 去重 | 同设备同类型上一条**未终态** | 人还没回答，再问一次只是噪音 |
| 冷却 | 距上一条同类型 `created_at` < `SENSOR_VISION_INQUIRY_COOLDOWN_S`（默认 **120 s**） | 镜头被挡住时板端每 30 s 拍一张，问题持续时按节拍重问，而不是每张都问 |

两个细节：

1. **先惰性过期再判去重**。否则一条早已 `expired` 的旧询问会被当成「还开着」，
   问题持续时就永远不再问第二次（第 12 项自测专门钉这条）。
2. **冷却按类型独立**。`blocked` 未收口时 `degraded` 照样登记，各自一条冷却线
   （第 4 项自测）—— 它们是两种不同的故障，不该互相压制。

查询用精确 `IN (VISION_INQUIRY_KINDS)` 而不是 `LIKE 'vision_%'`：
SQL `LIKE` 里的 `_` 是**单字符通配符**，用它做前缀匹配会顺带命中将来可能出现的
`visionX` 之类其它类型。

---

## 五、服务端接口

| 接口 | 变更 | 要点 |
|---|---|---|
| `GET /api/v1/vision/inquiries` | **新增** | `?device_id=` / `?active=1` / `?limit=`（1–200，默认 20）。每条带 `label / label_text / decision / score_pct / photo_purged`，页面不用再查一次结果接口 |
| `GET /api/v1/vision/results` | 扩展 | 每行多 `inquiry`（该照片最新一条询问，没有则 `null`），批量一次查完，不是 N+1 |
| `GET /api/v1/vision/results/{id}` | 扩展 | 同上，单条 |
| `GET /api/v1/vision/summary` | 扩展 | 多 `inquiries{total, by_status, pending, confirmed, ignored, unanswered, enabled, cooldown_s}` |
| `GET /api/v1/events` | 扩展 | 新增 `?kind=` 精确过滤（`vision_blocked` / `alert` …） |
| `POST /api/v1/events/respond` | 扩展 | 响应体多 `recapture_task`：仅当 `confirm` 且 `kind` 以 `vision_` 开头时非空 |

`_event_view()` 统一多给三个字段，所有读事件的地方口径一致：

```python
ev["kind_cn"]   = EVENT_KIND_CN.get(kind, kind)   # 镜头被遮挡 / 按键呼叫 …
ev["is_vision"] = kind.startswith("vision_")
ev["photo_url"] = "/api/v1/photos/{photo_id}"     # 按键事件为 None
```

询问正文只有一份（`_vision_inquiry_text`），复用第 8 周的 `describe()`：

```
镜头被遮挡：模型判定「镜头被遮挡」（置信度 93%）。确认并重拍，还是忽略？
```

重拍任务的建法抽成了 `_create_recapture_task(device_id)`，
`POST /vision/recapture`（第 8 周的手动入口）与询问确认共用同一份实现 ——
两条路径建出来的任务完全一样，不会出现「手动重拍和确认重拍参数不一致」。

---

## 六、前端（视觉 tab 的第一张卡片）

- **主动询问卡片**（`visionAskCard`，排在视觉 tab 最前面）：
  - 徽标：`N 条待处理`（红）/ `最近 N 条`（绿）/ `无询问`（灰）；
  - 策略行：待处理 / 累计 / 确认 / 忽略 / 无人处理，外加**冷却秒数与有效期**——
    让人知道「为什么只有一条」是刻意的，不是漏报；
  - 询问队列：未终态排前面（要人做决定），终态按时间倒序跟在后面。每条带缩略图
    （点开原图）、类型角标、状态徽标、`照片 #id · 置信度 N%`、正文、登记/收口时间；
  - 未终态给三个按钮：**确认并重拍**（主按钮）/ 忽略 / 受理。忽略会弹确认框；
  - 历史表：登记时间 / 类型 / 照片 / 状态 / 回应 / 收口时间，六列。
- **结果表多一列「询问」**：显示该照片最新询问的状态徽标（悬停看类型、正文、登记时间），
  没询问过就是「未询问」。不用在两张表之间来回对照片号。
- **事件卡片认得视觉询问**：`kind=vision_*` 时按钮文案换成「受理 / 忽略 / 确认并重拍」，
  来源行显示「镜头被遮挡 · 照片 #id」，确认后提示里带上重拍任务号并自动跟踪该任务。
- 照片已失效（墓碑）时询问卡片不渲染缩略图，改标「照片已失效」——
  询问记录保留，但不再假装还能看到那张图。

`refreshVisionInquiries()` 自带 `try/catch`：**询问接口挂了不该把结果表一起清空**。

---

## 七、复跑

```bash
# 1) 询问闭环自测（15 项断言，独立临时库，**不需要 torch**）
D:/Anaconda3/python.exe server/test_vision_inquiry.py
#   打桩 vision_engine.predict，用真实的 decide() 阈值口径，
#   覆盖登记 / 去重 / 冷却 / 类型独立 / 忽略 / 确认重拍 / 终态保护 /
#   过期 / 推理失败不询问 / 开关关闭 / 登记抛异常不影响上传。

# 2) 真模型那一半（15 项断言，需要 torch）
D:/Anaconda3/python.exe server/test_vision.py

# 3) UI 端到端（需要本机 Edge/Chrome 无头模式）
D:/Anaconda3/python.exe server/e2e_ui_check.py

# 4) 起服务看页面
start_server.bat
#   http://127.0.0.1:8000/ui/ → 「视觉」tab → 最上面那张「主动询问」卡片
```

临时关掉主动询问（只想看推理结果、不想被问）：`set SENSOR_VISION_INQUIRY=0`，
页面策略行显示「主动询问已关闭」，结果照常出。
调冷却：`set SENSOR_VISION_INQUIRY_COOLDOWN_S=30`。
调有效期：`set SENSOR_EVENT_TTL_S=600`（与板端按键事件共用）。

CI 里 `test_vision_inquiry.py` 放在 **server-tests** job（不装 torch，改接口字段也能
快速跑到闭环回归）；`test_vision.py` 仍在独立的 **vision-tests** job。

---

## 八、已知限制（别当成 bug）

1. **询问只在推理那一刻登记**，不做后台扫描。一张照片入库时模型说「可用」，
   之后换了模型再补跑 `/vision/analyze`，也会按新结论重新判一次要不要问 ——
   但没有「定时巡检历史照片」这种能力，也不需要（照片是按需拍的，不是连续流）。
2. **冷却按设备 + 类型，不按场景**。同一台设备镜头一直被挡，120 s 问一次；
   多台设备各自独立计数，互不压制。
3. **`accept`（受理）不建任务**。它只表示「我看到了，还没决定」，与板端按键的
   单击受理同义。要重拍必须 `confirm`。
4. **询问现在会到板端，而且排在协议之前**（2026-12-02 补齐，见
   `docs/voice_vision_device_synergy.md` §六）。板端 `inquiry_task` 每 15 s 拉一次
   `/vision/inquiries?active=1`，屏幕第 188 行显示 `ASK:<原因> <编号>`，Button D
   单击确认 / 长按忽略。五种动作协议运行时**这一行让给 ASK**：询问有 TTL、过期
   不补问，而协议进度是连续量，晚几分钟看不会丢（取舍见第十一节）。
5. **照片删了，询问记录还在**。`/vision/inquiries` 的视觉上下文靠 `JOIN photos`，
   照片行被彻底删除后 `label/score_pct` 变空、`photo_purged` 为 `null`，
   但 events 行保留 —— 询问是「问过什么、人怎么答的」的历史，不该随照片消失。
6. **真机尚未验证**。固件已 `BUILD_EXIT=0`（含询问任务），但串口节拍、屏幕文本、
   按键分流与灯语仍待上板（P3 清单见补齐文档 §六）。

---

## 九、变更清单

| 文件 | 变更 |
|---|---|
| `server/main.py` | `events.photo_id` 列 + `(device_id, kind, created_at)` 索引 + `_migrate_events_columns()`；`EVENT_KIND_CN` / `VISION_INQUIRY_*` 常量；`_vision_inquiry_kind` / `_vision_inquiry_text` / `_ask_vision_inquiry` / `_inquiries_by_photo` / `_create_recapture_task`；`analyze_photo` 尾部挂询问；`respond_event` 确认后建重拍任务；`GET /vision/inquiries` 新接口；results / detail / summary / events 视图扩展 |
| `server/static/index.html` | 视觉 tab 新增 `visionAskCard`（徽标 / 策略行 / 队列 / 历史表）+ `.vision-ask*` 样式；事件卡片标题与提示改为「板端按键 / 视觉主动询问」 |
| `server/static/app.js` | `askBadgeClass` / `renderVisionAskPolicy` / `renderVisionAsks` / `renderVisionAskHistory` / `refreshVisionInquiries` / `askRespond`；结果表「询问」列；事件卡片视觉文案与按钮标签 |
| `server/test_vision_inquiry.py` | **新增**，15 项断言，打桩推理、不依赖 torch |
| `server/e2e_ui_check.py` | 补一组询问断言（接口队列 / 徽标 / 策略行 / 卡片渲染 / 两个动作 / 历史行 / 结果表询问列 / 确认下发重拍 / 终态保留记录） |
| `.github/workflows/ci.yml` | server-tests job 增加 `test_vision_inquiry.py` |
| `docs/vision_week9.md` | 本文件 |

**2026-12-02 补（可见性整改，详见第十一节）**：`app.js` / `index.html` 加全局询问
信号、tab 角标、顶部横幅、可选播报；`main.c` 把 ASK 提到动作协议之前、绿灯改常亮；
新增 `server/demo_inquiry.py`；`e2e_ui_check.py` 补 4 项、`test_synergy.py` 补 2 项。

---

## 十、与第 8 周的对应关系

| 第 8 周留下的缺口 | 第 9 周落点 |
|---|---|
| 结论是被动的，人要自己翻 tab | 推理落库即登记询问，视觉 tab 第一张卡片就是待处理队列 |
| 只有手动 `/vision/recapture` | 询问 `confirm` 自动建重拍任务，与手动入口共用 `_create_recapture_task` |
| 没有「问 → 答」的状态 | 复用 events 状态机：pending / ack / cancelled / completed / expired |
| 没有抑制，问题持续会刷屏 | 去重 + 冷却两道闸门，口径写进策略行给人看 |
| 推理失败与画面异常混在一起 | `error` 非空不询问，失败只留在 `vision_results.error` |

第 9 周要求的「中期完整任务测试原始记录与归因清单」见
`docs/midterm_full_task_test.md`。
---

## 十一、补：让它真的被看见（2026-12-02）

### 起因

第 9 周的链路是通的（跑一次真机遮挡能在库里看到 `vision_blocked` 询问），但现场
「看不到」。实测定位到三个结构性缺口，都不是 bug，是入口设计问题：

| 缺口 | 现象 | 根因 |
|---|---|---|
| G1 | 停在实时数据 / 事件闭环页时，完全不知道有询问 | `refreshVision()` 只在 `#tab=vision` 激活时调用（`app.js` 的 `refreshTab`），主轮询根本不查询问 |
| G2 | 没有任何全局提示 | 徽章只在卡片内部；没有 tab 角标、没有横幅、没有声音 |
| G3 | 板端 ASK 被动作协议盖住 | 屏幕第 188 行优先级：五种协议 → ASK → 闭环 → 状态，跑协议时 ASK 看不见；绿灯只慢闪两下（1 秒） |

### 改动

**1. 前端：一份信号驱动三处提示**（`server/static/app.js`）

- `refreshInquirySignal()` 挂在主轮询里，**与当前分区无关**；3 s 节流，
  查 `GET /vision/inquiries?active=1&limit=3`。
  - 为什么是 3 s：这条接口要跑惰性过期 + `JOIN photos`，比 `/devices` 重；
    而「有没有人等我」晚 2 秒知道没有区别。
  - 为什么 `limit=3` 而不是 1：`active=1` 同时包含 `pending` 和 `ack`（已受理），
    最新那条可能是 ack，取 3 条再 `find(status === 'pending')` 才不会漏。
  - 为什么不带 `device_id`：切设备不该让提示消失，询问属于这台机器上的任意设备。
- `renderInquiryBadge()`：视觉 tab 按钮上加红点数字（`pending` 全量 COUNT）。
- `renderInquiryBanner()`：顶部非模态横幅 —— `镜头被遮挡 · 照片 #42 · 剩 4 分 12 秒`，
  外加「去处理 / 忽略 / ×」。**不弹模态、不抢焦点、不自动切页。**
  - 「去处理」只切到视觉分区并滚动到询问卡，**不改询问状态**（人还没回答）；
  - 「忽略」走 `/events/respond` 的 `cancel`，与卡片里的按钮同一条路径（`askRespond`
    加了 `opts.confirmed`，避免二次 confirm）；
  - 「×」只收起横幅，角标还在 —— 收起 ≠ 取消。
- 倒计时由本地 `expires_at` 算，1 s 走一格，不额外请求。

**2. 语音播报（默认关）**

复用已有的 `voiceSpeak()`，但默认不播：

- 答辩 / 会议室里突然出声比「看不见」更糟，所以只在视觉询问卡上给一个
  `inquirySpeakToggle`（记住上次选择）；
- 播之前先 `getVoices()` 找 `zh-*` 且优先 `localService` 的 voice；找不到就
  **只显示横幅不播报**，`console.warn` 一次（否则会用英文音色硬念中文）。

**3. 固件（`main/main.c`，已 `BUILD_EXIT=0`，未烧录）**

- 第 188 行优先级改为 **ASK → 五种动作协议 → 闭环 → 状态**。
  取舍：询问有 TTL（默认 300 s）且过期不补问；协议进度是连续量，晚几分钟看不会丢。
  两者的损失不对等，所以协议临时让位（协议本身照常在跑）。
- 绿灯从「慢闪两下」改为**常亮直到询问收口**：闪 1 秒，人背对板子就错过。
  实现上给闪灯字节再借一位：`0x80` = slow（次数 0 = 常亮）、`0x40` = 回静息，
  低 6 位仍是次数；闭环闪灯结束时若 `s_inquiry_active` 为真，灯保持亮，
  不会被闭环反馈顶掉。

**4. 演示脚本（`server/demo_inquiry.py`，新增）**

不需要真机遮挡，10 秒造一条**链路完全一致**的询问：

```bash
python server/demo_inquiry.py                    # 造一条（已有则复用）
python server/demo_inquiry.py --json             # 机器可读
python server/demo_inquiry.py --base http://127.0.0.1:8000 --token <SENSOR_TOKEN>
```

它做的事：`POST /api/v1/photos`（全黑 JPEG）→ 服务端本地推理判 blocked →
登记 `vision_blocked` → 轮询 `active=1` 直到出现。失败时按顺序给出四个可能原因
（模型判了 ok / 冷却期 / 同类型未终态或被偏好静默 / 总开关关闭），不让人瞎猜。
纯标准库（urllib），Pillow 缺失时退回内置 16×16 黑图。

### 验证

| 项 | 结果 |
|---|---|
| `e2e_ui_check.py` | **228 项**（新增 4 项：视觉 tab 上横幅可见、角标带数字、切到实时数据页横幅仍在、角标不丢） |
| `test_synergy.py` | **44 项**（新增 2 项：ASK 分支 index 在 `s_fall_protocol_active` 之前；绿灯常亮且不再慢闪两下） |
| `test_events.py` / `test_vision_inquiry.py` | 33 / 15 项，无回归 |
| `demo_inquiry.py` | 连跑三次：新建 → 复用 → JSON，退出码 0/0/0 |
| 固件 | `build_log.txt` 末尾 `BUILD_EXIT=0`，产物 0x17dc00 |

> e2e 顺手修了一处测试自身的坑：脚本里 5 处裸 `sqlite3.connect(_DB)` 改为
> `main._connect()`。裸连接绕过 `_wal_attach_lock`，在 `-wal` 刚被删掉的瞬间会拿到
> 只读视图（Windows + SQLite 必现），把一次正常断言变成 500 —— 与功能无关，
> 是测试与服务端抢同一个库的竞态。

### 已知边界

- **页面不开着就不会提示**。横幅与播报都在浏览器里；服务端没有推送通道（无 WebSocket），
  关掉页面只剩板端屏幕与绿灯。
- **中文语音包**。Windows 的 Chrome 一般自带 Microsoft Huihui/Xiaoxiao；没有时按上面
  的降级走，不会报错。
- **常亮不区分程度**。`blocked` / `degraded` / `unknown` 都是常亮，屏幕文本才区分原因
  （240 px 放不下更多，也不想再占一行）。
- **真机未验**。固件改动只到编译通过，屏幕优先级与灯语的现场观感仍待上板。

---

## 十二、补二：板端 ack 顶掉 pending，与协同的量化口径（2026-12-04）

### 12.1 一个和前端同源的坑

`GET /vision/inquiries?active=1` 同时返回 `pending` 与 `ack`，按 `created_at` 倒序。
板端 `inquiry_fetch()` 原来只取 1 条（`limit=1`），于是：

- 用户先点「稍后」→ 该条变 `ack`；
- 随后又来一条新的 `pending`；
- 只要 `ack` 更晚，板端拿到的就是它，真正的 `pending` 不显示；
- 屏幕显示 ASK，按下去回答的却是那条被推迟的询问。

前端的 `refreshInquirySignal()` 早已改成 `limit=3` 再 `find(pending)`，板端漏了。
修复（`main/main.c`）：

- `limit=3`，遍历数组只认 `status == "pending"`；
- `ack` 不再显示 —— 人已经选过「稍后」，屏幕不该继续催；
- 响应缓冲 1024 → 4096 B（实测 3 条 2890 B，中文按 3 字节算）。

状态：已改、已 `BUILD_EXIT=0`。但 `main.c` 里同时有本机真实 WiFi / IP
（只该留在 `sdkconfig`），按本次要求**不随这个提交入库**，等恢复占位后再单独走 PR。

### 12.2 协同的量化口径（`/vision/summary`）

`inquiries` 新增四个字段：

| 字段 | 含义 | 怎么算 |
|---|---|---|
| `by_channel` | web / device / agent 各回了多少 | `events.responded_by` |
| `responded` | 回应总数（含 ack） | `responded_at` 非空 |
| `responded_rate` | 已回应 / 全部询问 | 上面两个相除 |
| `avg_response_s` | 平均响应时长（秒） | `AVG(responded_at - created_at)` |

口径注意：

- 统计前先 `_expire_stale_events()`，与 `/vision/inquiries` 同一时点；
- `ack`（稍后）算「已回应」但不收口，所以 `responded` 可以大于
  `confirmed + ignored`；
- `by_channel` 固定列出三条通道（没用到就是 0），页面不必自己补键。

仍未做：**重拍解决率**。`recapture_request_id` 只写在
`reminder_feedback.correction` 的 JSON 里，`tasks` 表没有指向询问的字段，
现在只能解析 JSON 关联，不适合当口径。要做得给 `tasks` 加一列
`inquiry_request_id`，再 JOIN 重拍照片的 `vision_results`。

### 12.3 验证

| 项 | 结果 |
|---|---|
| `test_vision_inquiry.py` | **16 项**（+1：`by_channel` / `responded` / `avg_response_s`；冷却那条改成 `by=device`，让两路都被记到） |
| `test_synergy.py` | 44 项，无回归 |
| `test_events.py` | 33 项，无回归 |
| 固件 | `BUILD_EXIT=0`（含 12.1 的改动） |
