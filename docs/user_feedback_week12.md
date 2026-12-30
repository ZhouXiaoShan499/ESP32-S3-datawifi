# 让用户纠错影响后续提醒（第 12 周）

> 对应课程第 12 周「让用户纠错影响后续提醒」。
>
> 第 9 周让系统会主动问人，第 11 周让它说清楚凭什么问。但用户回答完之后，
> **下一次提醒照旧** —— 同一个误判会一直催，「忽略」按钮等于只是一个关闭动画。
> 本周期把「用户说的话」变成后续提醒真的不一样：每台设备一份可改可回退的显式偏好、
> 五种写死的反馈动作、配置逐版留档，以及修改前后的等长窗口对照。
>
> 相关代码：`server/main.py`（三张新表 + 五道闸门 + 五种反馈 + 7 个新接口 + `R7`）、
> `server/static/*`（第 11 个分区「提醒与纠错」）、`server/test_reminders.py`
> （18 项自测，不需要 torch）、`server/e2e_ui_check.py`（第 22 组，39 条 UI 断言）。

> **更新（2026-12-16，第 13 周收尾）**：
> - 第 12 周补齐项：**同一事件重放不重复提醒**——同一 `photo_id` 同类型重放不会重复登记
>   提醒（`_ask_vision_inquiry` 的 `photo_id` 幂等，`server/main.py:3816`），
>   `test_reminders.py` 第 5b 项覆盖；`test_reminders.py` 18 → **19 项**。
> - 规则集升为 **R1–R10 / `ctx-3`**：`R7`（用户纠错优先）仍是本文的提醒事实口径；
>   新增 R9 模型推断单列（`vision_results` 为 `origin=model_inference`，不是观测事实）、
>   R10 待确认回答短期留档（`context_answers`，TTL 默认 600 s）、R3 补传按原观测时间。
> - 计数同步：`test_context.py` 18 → **21 项**；`test_agent.py` 25 → **26 项**（含实际解析
>   模式 `parser_mode` / `fallback_reason`）；`e2e_ui_check.py` 240 → **254 项**；
>   数据库共 **20 张表**（`context_answers` 新增）。
> - 第 13 周补充：Agent 响应标明实际解析模式、视觉运行位置标「近端边缘验证，目标设备验收待补」，
>   离线 / 本地可用自检见 [`runtime_capabilities_week13.md`](runtime_capabilities_week13.md)。
> 下文保留第 12 周原始记录；现行计数与口径以本更新块为准。

---

## 一、结论先行

| 要回答的问题 | 结论 | 证据 |
|---|---|---|
| 用户忽略一次，下一次会少催吗？ | 会。该设备冷却翻倍（120 → 240 → 480 … 封顶 3600 s） | `test_reminders.py` 第 6 项 |
| 用户说「模型判错了」呢？ | 该类型静默 600 s，同时把人工纠正写进 `vision_feedback` | 第 5 项 |
| 用户说「稍后」呢？ | 全局静默指定秒数，**这条提醒不收口**，有效期顺延 | 第 7 项 |
| 用户确认属实呢？ | 提醒收口 + 下发一次重拍；**偏好不变**（确认不是偏好） | 第 4 项 |
| 能一键回到默认吗？ | 能。清掉静默与稍后，冷却/有效期回环境变量口径 | 第 9 项 |
| 改坏了能退回去吗？ | 能。回退写**新版本**，历史一行不删 | 第 12 项 |
| 五道闸门谁先谁后？ | 关闭 > 稍后 > 纠正抑制 > 同类型未收口 > 冷却，顺序写死 | 第 3/10 项 |
| 抑制效果能量化吗？ | 能。前后**等长**窗口比提醒数、重复提醒数、无人处理数、重拍任务结果 | 第 13/14 项 |
| 会不会把 800 ms 轮询接口拖重？ | 不会。`/api/v1/devices` 字段集合一字未改 | 第 17 项 + UI 断言 |
| 页面和第 11 周的解释会打架吗？ | 不会。偏好与抑制窗作为 `R7` 事实进同一份 `reply` | 第 8 项 |

**一句话**：没有新造一套提醒系统，而是给第 9 周的询问加上**一台设备一份的显式偏好**
和**五种写死的反馈动作**，让每次反馈都留下一条可追溯的配置版本。

---

## 二、主动提醒的四件事：触发、去重、冷却、显式偏好

| 环节 | 判据 | 落在哪 |
|---|---|---|
| **触发** | 视觉判出被遮挡 / 不可用 / 拒识 / 把握不足 → 登记一条 `kind=vision_*` 事件 | `_vision_inquiry_kind`（第 9 周） |
| **去重** | 同类型已有未收口（`pending`/`ack`）的提醒就不再催 | `_reminder_gate` → `duplicate` |
| **冷却** | 距上一条同类型提醒不足 `cooldown_s` 不重问 | `_reminder_gate` → `cooldown` |
| **显式偏好** | 每台设备一份 `enabled` / `cooldown_s` / `ttl_s` + 两个抑制窗 | `reminder_prefs` 表 |

推理本身失败（缺 torch / 模型缺失 / JPEG 解不开）**不询问** —— 那是服务端能力问题，
让人「确认重拍」也修不好，而且它会让每一张照片都变成拒识，一旦放行就把队列刷爆。

### 五道闸门（顺序固定）

```python
def _reminder_gate(prefs, kind, prev_status, prev_created_at, now):
    if not cfg["enabled"]:                       return "disabled"
    if cfg["snooze_until"] > now:                return "snoozed"
    if cfg["quiet_until"].get(kind, 0) > now:    return "quiet"
    if prev_status not in EVENT_TERMINAL_STATES: return "duplicate"
    if now - prev_created_at < cfg["cooldown_s"]:return "cooldown"
    return None
```

顺序不是随手排的，而是**按「谁的话更大」排**：

1. `disabled` —— 用户把整个提醒关了，别的都别提。
2. `snoozed` —— 用户说了「先别催我」，这是全局的、跨类型的。
3. `quiet` —— 用户纠正过**这一类**，只压这一类。
4. `duplicate` —— 系统自己的去重，排在用户意愿之后。
5. `cooldown` —— 系统的节流，最后一道。

被挡下时服务端日志写明是哪一道：
`[sensor-server] vision: 询问被抑制（quiet） device=… kind=vision_blocked v3`。
`test_reminders.py` 第 3 项逐道钉了顺序，第 10 项专门验「关闭优先于一切」。

### 判闸门之前必须先跑惰性过期

`_ask_vision_inquiry` 进门先 `_expire_stale_events`。否则一条早已 `expired` 的旧询问
会被 `duplicate` 当成「还开着」，问题持续时就**永远不再问第二次**。沿用第 5–11 周的
惰性口径：无后台线程，读路径顺手判。

---

## 三、五种有限反馈规则

写死在 `REMINDER_ACTIONS`，不是模型现场发挥：

| 动作 | 这条提醒本身 | 对后续提醒的影响 | 写新版本？ |
|---|---|---|---|
| `confirm` 确认 | 收口 `completed` | 下发一次 `kind=camera` 重拍任务 | **否**（偏好不变） |
| `correct` 纠正 | 收口 `completed` | 写 `vision_feedback`(verdict=wrong) + 该类型静默 `REMINDER_QUIET_S`(600 s) | 是 |
| `ignore` 忽略 | 收口 `cancelled` | 该设备 `cooldown_s × 2`，封顶 3600 s | 是 |
| `later` 稍后 | 转 `ack`，**不收口** | 全局静默 `snooze_s`（默认 300 s），`expires_at = now + snooze_s + ttl_s` | 是 |
| `reset_default` 恢复默认 | **不动任何提醒** | 偏好整体回默认（清静默与稍后） | 是 |

四个刻意的设计：

1. **确认不改偏好**。用户说「是的，镜头被挡住了」是在陈述事实，不是在设置策略。
   把它也算成一次偏好变更，会让版本号里混进一堆没有策略含义的噪声。
2. **稍后不收口**。`ack` 不是终态，所以这条提醒还在队列里、还会在页面上列出，
   只是不再主动催。收口成 `completed` 等于替用户宣布「处理完了」——他没这么说。
   有效期同时顺延，否则静默 300 s 之后一条 300 s TTL 的提醒刚好过期，用户回来一看
   什么都没了。
3. **纠正必须带正确答案**。`corrected_label` 只能是 `clear`/`blocked`/`degraded`，
   缺失直接 400。「模型判错了」但不说实际是什么，抑制窗就没有依据。
4. **只对 `vision_*` 生效**。板端按键事件的语义仍由 `/events/respond` 承担
   （accept/cancel/confirm），两套闭环刻意不混：按键呼叫没有「模型判错」这回事。

### 为什么抑制窗到期不改库

`quiet_until` / `snooze_until` 存的是**绝对时刻**，到期后只在判定时与 `now` 比较，
不写回数据库。理由：「用户在 T 时刻把这类静默到 T+600」这条事实本身有审计价值；
读路径改库反而会把版本号刷成一堆无意义的自增，`versions` 表就看不出人做过什么了。

---

## 四、配置变化与回退记录

三张新表：

```sql
CREATE TABLE IF NOT EXISTS reminder_prefs (          -- 当前生效的那一版
    device_id TEXT PRIMARY KEY, version INTEGER NOT NULL, config TEXT NOT NULL,
    updated_at REAL NOT NULL, updated_by TEXT, reason TEXT);

CREATE TABLE IF NOT EXISTS reminder_pref_versions (  -- 逐版留档，只追加
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL,
    version INTEGER NOT NULL, config TEXT NOT NULL, action TEXT NOT NULL,
    reason TEXT, changed_by TEXT, changed_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reminder_version
    ON reminder_pref_versions (device_id, version);

CREATE TABLE IF NOT EXISTS reminder_feedback (       -- 用户说过的每一句话
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL,
    request_id TEXT, kind TEXT, action TEXT NOT NULL, detail TEXT,
    correction TEXT, by TEXT, version_before INTEGER NOT NULL,
    version_after INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_reminder_feedback_device
    ON reminder_feedback (device_id, created_at);
```

* **version 0 是隐式默认版，刻意不落库**。没人改过配置的设备不该在库里留一行
  「我什么都没改」；`_reminder_prefs` 查不到行就返回 `_reminder_defaults()`。
* `action` 三种：`set`（显式改偏好）/ `feedback`（反馈推导）/ `rollback`（回退）。
  于是「这一版是人手改的，还是系统根据反馈改的」永远分得清。
* `reminder_feedback.version_before/after` 把**每条反馈**和它造成的版本变化对上。
  确认动作两者相等，页面显示「v4（未变）」。

### 回退 = 写新版本，不删历史

```
v1  set       cooldown 120 → 240, ttl 300 → 600
v2  feedback  quiet_until.vision_blocked: 无 → 16:31:02   （16:21:02 纠正，静默 600 s）
v3  feedback  snooze_until: 无 → 16:26:15                （16:21:15 稍后，静默 300 s）
v4  feedback  cooldown 240 → 480                         （用户忽略）
v5  feedback  全部回默认                                  （恢复默认）
v6  rollback  cooldown 120 → 240, ttl 300 → 600          （回退到 v1 的内容）
```

回退到 v1 得到的是 **v6**，不是「删掉 v2–v5」。同 `git revert` 的语义：

* 删掉版本号会让「上周三为什么没提醒」永远查不清 —— 而这正是本周交付物要回答的问题。
* `versions` 接口逐版给出 `diff`（字段 / 改前 / 改后），最老一版与**默认值**比。
* 回退到当前版返回 `DUPLICATE` + `idempotent: true`，不写空版本。
* 回退到不存在的版本 404；`version` 非整数或负数 400。

`test_reminders.py` 第 12 项一口气钉了「新版本号」「内容等于旧版」「历史仍在」
「同版幂等」「未知版 404」「负数 400」。

---

## 五、修改前后对照

`GET /api/v1/reminders/compare?device_id=…&version=N&window_s=…`

以第 N 版**生效时刻**切分，前后各取 `window_s`：

```
以第 6 版偏好生效时刻（2026-11-29 16:25:13）为界，前后各取 10 分 0 秒：
提醒 5 → 0 条，其中重复提醒 1 → 0 条；无人处理 0 → 0 条；确认后的重拍任务 1 → 0 条。
```

| 指标 | 口径 |
|---|---|
| `reminders` | 窗口内新建的 `vision_*` 事件数 |
| `repeat_reminders` | 同类型第二次起的条数（**这就是「重复提醒」**） |
| `unanswered` | 其中最终 `expired`（没人处理）的条数 |
| `feedback_total` / `feedback` | 用户反馈次数，按五种动作分桶 |
| `recapture_tasks` | 确认后下发的重拍任务数 + 按 `status` 分桶（任务结果） |
| `conflicts` | 第 11 周留档的证据冲突条数 |
| `by_source` | 六源各自的新增证据条数 + 该源提醒数（**多源交互增量**） |

三个刻意的选择：

1. **前后必须等长**。`window_s` 省略时取「变更至今」的长度，两边一样长。不等长的
   对照会把「时间更久」说成「效果更好」—— 那是自欺欺人。
2. **变更前没有提醒就明说**。`before.reminders == 0` 时 `reply` 追加一句
   「这次对照说明不了抑制效果」，而不是把 0 → 0 包装成「抑制率 100%」。
3. **`live` 给 `None` 而不是 0**。直播只在内存留最新一帧，没有历史可查。0 会被读成
   「这段时间没推流」，而事实是「查不到」。页面显示「查不到」并附一句为什么。

`window_s` 上限 `REMINDER_COMPARE_MAX_WINDOW_S`（30 天）：再长的窗口会把整库扫一遍。

---

## 六、与第 11 周的接合：`R7`

第 11 周的规则表加了第七条，版本 `ctx-1` → **`ctx-2`**：

> `R7` 用户纠错优先：人纠正或选稍后之后，抑制窗内不再重复提醒，配置变更逐版留档。

`_device_context` 现在多返回一个 `reminders` 键，`known_facts` 里多出三类事实：

| fact_id | 层 | 说什么 |
|---|---|---|
| `feedback#quiet#<kind>` | L2 派生 | 用户纠正过这一类，还剩多久不再催 |
| `feedback#snooze` | L3 决策 | 用户选了稍后，未收口的询问仍然保留 |
| `feedback#disabled` | L3 决策 | 该设备已关闭主动提醒，只列不催 |

三类的 `evidence_refs` 都指向 `reminder_prefs#v<N>` —— 顺着这个 ID 能在版本表里查到
是哪一次改动、谁改的、为什么改。`_ctx_pending` 也会跳过静默窗内的视觉追问：
**人已经回答过的事，不该再问第二遍**。

这正是 `rule_version` 逐行留档要解决的场景：`ctx-1` 时期检出的冲突样例，仍按 `ctx-1`
的六条规则解释得通；`ctx-2` 的样例才带 `R7`。

---

## 七、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/reminders/prefs?device_id=…` | 当前偏好 + 默认值 + 版本号 + 五种动作文案 + 五道闸门文案 + 取值范围 |
| POST | `/api/v1/reminders/prefs` | `{device_id, patch:{enabled,cooldown_s,ttl_s}, reason}`。**只收这三个字段**，越界 400 |
| GET | `/api/v1/reminders/versions?device_id=…&limit=20` | 配置变化与回退记录，逐版带 `diff`，新的在前 |
| POST | `/api/v1/reminders/rollback` | `{device_id, version, reason}`。`version=0` 回默认；同版 `DUPLICATE`；未知 404 |
| GET | `/api/v1/reminders/feedback?device_id=…&action=ignore&limit=20` | 用户反馈记录，可按动作过滤 |
| POST | `/api/v1/reminders/feedback` | `{device_id, action, request_id?, corrected_label?, snooze_s?, note?, by?}` |
| GET | `/api/v1/reminders/compare?device_id=…&version=N&window_s=…` | 前后等长窗口对照 + 多源增量 |

`patch` 刻意**不收** `quiet_until` / `snooze_until`：它们由反馈动作推导。
「用户说了什么」和「系统据此改成什么」要能对上，直接写抑制窗就断了这条链。

取值范围（都用常量，页面表单的 `min`/`max` 与之一致）：

| 字段 | 范围 | 默认 |
|---|---|---|
| `cooldown_s` | 5 – 3600 s | `SENSOR_VISION_INQUIRY_COOLDOWN_S`（120） |
| `ttl_s` | 30 – 86400 s | `EVENT_DEFAULT_TTL_S`（300） |
| `snooze_s` | 1 – 86400 s | `SENSOR_REMINDER_SNOOZE_S`（300） |
| 纠正静默 | 固定 | `SENSOR_REMINDER_QUIET_S`（600） |

### 为什么不动 `/api/v1/devices`

同第 10、11 周的理由：那个接口被页面**每 800 ms** 轮询一次。提醒相关的五个接口都是
下钻接口，只在「提醒与纠错」分区可见时按 `SIDE_REFRESH_EVERY` 节流跟刷。
`test_reminders.py` 第 17 项与 UI 断言各钉了一次 `/devices` 的字段集合：
`{device_id, uploads, photos, last_seen, pending_tasks, periodic_paused}`。

---

## 八、前端（第 11 个分区「提醒与纠错」）

* 顶部一张**五种反馈规则表**：动作 / 这条提醒本身 / 对后续提醒的影响，写死在 HTML 里。
* 偏好表单：开关 + 冷却 + 有效期 + 「保存偏好」/「恢复默认」。
  旁边一条 chip 显示此刻的五道闸门状态（开关 / 冷却 / 有效期 / 稍后 / 纠正抑制）。
* **待回应的提醒**：每条挂四个按钮（确认 / 纠正 / 忽略 / 稍后），「纠正」额外带一个
  标签下拉。复用第 11 周的 `ctxItem`，不另造一套卡片。
* **配置变化与回退记录表**：版本 / 时间 / 来源 / 原因 / 改了什么（逐字段 diff）/
  「回退到此版」按钮（当前版禁用）。
* **用户反馈记录表**：时间 / 动作 + 谁做的 / 提醒类型 / 对后续提醒做了什么 / 版本变化。
* **前后对照**：`reply` 原文 + 七行指标表（前 / 后 / 增量）+ 六行多源增量表。
* 徽标优先级：已关闭 → 灰；稍后静默中 → 黄；有待回应 → 黄「N 条待回应」；否则绿。
* 渲染一律 `createElement` + `textContent`：`note` / `detail` / `reason` 里混着板端与
  用户输入的自由文本，拼 `innerHTML` 等于开一个存储型 XSS 入口。
* `RM_*` 常量放在文件靠上处 —— 深链 `#tab=reminders` 时首轮 `poll()` 就会调
  `refreshReminders()`，留在后面会命中 TDZ（第 9、10、11 周同一个坑）。
* **节流刷新不回填表单**：`refreshReminders(opts)` 只在换设备和刚提交过时
  `syncForm`。否则用户正往「冷却」里打字，800 ms 后就被服务端的值覆盖了。

---

## 九、复跑

```bash
# 1) 提醒与纠错自测（18 项断言，独立临时库，**不需要 torch**）
python server/test_reminders.py
#   打桩推理结果直接调 _ask_vision_inquiry，因此只钉偏好与反馈口径：
#   默认版 / 取值校验 / 五道闸门顺序 / 五种动作各自的后续影响 / R7 事实 /
#   版本历史与 diff / 回退（新版本 + 历史完整 + 幂等 + 404 + 400）/
#   等长窗口对照 / 量化抑制 / 非视觉拒绝 / 设备隔离 / devices 不变重 / 反馈过滤。

# 2) 回归（改了 ctx-1 → ctx-2，第 11 周的断言要一起过）
python server/test_context.py          # 18 项
python server/test_vision_inquiry.py   # 15 项
python server/test_events.py           # 27 项
python server/test_agent.py            # 24 项

# 3) UI 端到端（需要本机 Edge/Chrome 无头模式，211 项）
python server/e2e_ui_check.py
#   第 22 组：显式改偏好 → 四条待回应提醒各走一种反馈 → 恢复默认 → 回退到第 1 版
#   → 前后对照；页面侧断言偏好条、四个动作按钮、版本 diff 表、反馈流水表、两张对照表。

# 4) 起服务看页面
python server/main.py
#   http://127.0.0.1:8000/ui/#tab=reminders
```

---

## 十、已知限制（别当成 bug）

1. **反馈只从网页来**。`by` 字段留了 `device` 取值，但固件本周没有对应的按键语义：
   板端三个键已经被「触发 / 回应 / 长按推流」占满。要做板端纠错得先定义按键组合。
2. **纠正静默是固定 600 s**，不能按次调。可调的是冷却与有效期；静默时长做成可配置
   会让「用户说了什么 → 系统改成什么」多一个自由度，本周先不做。
3. **忽略的冷却翻倍是设备级**，不是类型级。一次忽略会压低该设备所有类型的提醒频率。
   这是刻意的保守选择：用户说「这次不用管」时，通常是不想被打扰，而不是只对某一类。
4. **对照窗口按事件创建时刻切分**，不按收口时刻。一条在变更前创建、变更后被确认的
   提醒算在「前」——它的重拍任务也算在「前」（按反馈时刻）。跨窗口的长尾任务会被
   算进反馈所在的那一侧，读数字时要知道这一点。
5. **`live` 没有历史**（沿用第 10、11 周的限制），所以多源增量表里它永远是「查不到」。
6. **偏好不做全设备聚合**，`device_id` 必填，理由同 `/sources`、`/context`。
7. **固件未上机验证**。本周期只改服务端与页面，固件侧沿用第 9 周的询问领取逻辑，
   仅做过 IDF v5.4.3 编译验证（`BUILD_EXIT=0`），没有真机跑过。

---

## 十一、变更清单

| 文件 | 变更 |
|---|---|
| `server/main.py` | `reminder_prefs` / `reminder_pref_versions` / `reminder_feedback` 三表与索引；`REMINDER_*` 常量与五种动作、五道闸门中文；`_reminder_defaults`/`_reminder_config_view`/`_reminder_prefs`/`_reminder_save`/`_reminder_gate`/`_reminder_patch_validate`/`_reminder_version_view`/`_reminder_feedback_view`/`_reminder_diff`/`_reminder_window_metrics`/`_reminder_source_evidence`/`_reminder_compare`/`_reminder_device_arg`；7 个新路由；`_ask_vision_inquiry` 改读设备偏好；`VISION_LABEL_CN` 提为模块常量；`R7` + `ctx-2` + `_ctx_reminders`/`_ctx_feedback_facts` |
| `server/static/index.html` | 第 11 个分区按钮 + `panel-reminders`（规则表 / 偏好表单 / 闸门条 / 待回应列表 / 版本表 / 反馈表 / 对照 reply + 两张对照表）+ `.rm-*` CSS |
| `server/static/app.js` | `RM_*` 常量（TDZ 安全位）、`remindersState`、`rmDiffValue`/`rmDeltaText` + 5 个 render 函数 + `refreshReminders` + 反馈/保存/恢复默认/回退四个提交函数；`TABS`（10 → 11）与 `refreshTab` 接入；主轮询的设备变化补刷与节流跟刷（不回填表单） |
| `server/test_reminders.py` | 新增，18 项断言，不需要 torch |
| `server/test_context.py` | `ctx-1` → `ctx-2`（规则版本递增后的回归） |
| `server/e2e_ui_check.py` | 新增第 22 组（172 → 211 项）；`get_json`/`post_json` 改为 4xx/5xx 也解析 body，便于断言错误码 |
| `.github/workflows/ci.yml` | `server-tests` job 增加 `test_reminders.py` 步骤（八个自测脚本 → 九个） |
| `README.md` / `PROJECT_STRUCTURE.md` | 同步目录树、接口表、测试表、库表数（十一张 → 十四张）、分区数（10 → 11） |
| `docs/evidence_context_week11.md` | 标注 `R7` 与 `ctx-2` 的来历 |

---

## 十二、与前几周的对应关系

| 周 | 解决的问题 | 第 12 周怎么用上了它 |
|---|---|---|
| 第 5/6 周 | 任务闭环 + `device_control` 真相源 | 确认后的重拍走同一条 `kind=camera` 任务链路 |
| 第 7 周 | 照片保留策略与失效墓碑 | 照片已失效时只更新偏好，不写人工纠正（`vision_note` 说明原因） |
| 第 8 周 | 视觉推理 → 可理解反馈 | 纠正写的就是 `vision_feedback`，与「视觉结果」页共用同一张表 |
| 第 9 周 | 视觉事件 → 主动询问 | 提醒就是那条询问；本周把它的开关/冷却/有效期从环境变量搬进设备偏好 |
| 第 10 周 | 六源四态 | 多源增量表按 `SOURCE_ORDER` 排列，`live` 的「查不到」沿用同一条限制 |
| 第 11 周 | 三层证据 + 已知事实 / 待确认 | 偏好与抑制窗作为 `R7` 事实进同一份 `reply`；静默窗内不再追问 |