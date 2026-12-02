# 第 9 周补齐：语音 + 视觉 + 实体按键的综合协同

> 实现时间：2026-12-02。对应 `docs/week9_10_gap_and_plan.md` 的 P1（G9-1 / G9-2 / G9-3）。
> 一句话结论：**说「确认重拍」现在等价于在网页上点那个按钮**，板子不在网页前也能
> 看见询问并用实体键回答。

---

## 一、补齐前的三条断线

```
视觉 → 询问 → 人只能在网页上点
语音 → Agent → 只能查数据 / 建采集任务（11 个工具里没有能答询问的）
实体按键 → 闭环事件（alert），与视觉询问无关
```

课表要求的「语音、视觉、实体操作的综合协同」缺的不是能力，而是**收口**：三条线
各自都能用，但没有一条能把「系统问了一句」和「人答了一句」连起来。

## 二、补齐后的链路

```
照片入库 → 推理判出 blocked/degraded/unknown/low
        → events(vision_*, pending)                     [第 9 周原有]
        ├─ Web   ：视觉 tab 点「确认重拍 / 忽略 / 稍后」   [第 9/12 周原有]
        ├─ 语音  ：说「确认重拍」→ Agent respond_inquiry
        │           → main._reminder_feedback_apply(by=agent)
        │           → completed + kind=camera 重拍任务
        └─ 实体  ：屏幕第 188 行 "ASK:遮挡 3f2a"
                    Button D 单击 = confirm / 长按 = cancel
                    → POST /events/respond(by=device)
```

重拍照片回传后照常再跑一次推理：问题还在就再问一次，问题消失就不再打扰。
这条「视觉 → 人（语音/按键/网页）→ 视觉」的闭环是完整的。

---

## 三、服务端

### 3.1 唯一的反馈状态机

第 12 周的 `POST /api/v1/reminders/feedback` 本来就实现了 confirm / correct /
ignore / later / reset_default 五种反馈（含冷却翻倍、静默窗、重拍任务）。这次
把它的状态机抽成 `main._reminder_feedback_apply(...)`，端点与 Agent 工具都调
这一份，**没有第二套逻辑**：

| 动作 | 副作用 |
|---|---|
| `confirm` | 询问 → `completed`；建 `kind=camera` 任务；偏好不变 |
| `ignore` | 询问 → `cancelled`；该设备冷却翻倍（上限 3600 s） |
| `later` | 询问 → `ack`（不终态）；全局静默 `snooze_s`；有效期顺延 |

审计字段 `reminder_feedback.by` 多了一个取值 `agent`：事后能分清这次确认是
网页点的（`web`）、板端按的（`device`），还是说出来的（`agent`）。

### 3.2 新工具 `respond_inquiry`

`server/agent/tools/events.py`：

```json
{"intent": "respond_inquiry",
 "parameters": {"action": "confirm|ignore|later", "request_id": "可选"}}
```

- `request_id` 省略时取该设备**最新一条未终态**询问（人不会念 32 位编号）；
- 一条都没有 → `NOT_FOUND` + 「当前没有待回应的视觉询问」，**不执行任何操作**；
- 已终态再答 → 幂等返回「已经处理过」，不重复建任务；
- 复用 `AGENT_ALLOWED_DEVICES` 白名单；跨设备回应按 404 拒绝。

### 3.3 防误触：三层，缺一不可

自由文本意图最典型的误判是「好」：它可能是在回答询问，也可能只是句口头语。

1. **解析前查库**（`agent/api.py`）：每轮 `/agent/chat` 先把
   `pending_inquiry`（有/无 + request_id + 类型 + 多久之前）放进会话上下文。
2. **NLU 双路径都看这个上下文**：
   - 关键词回退：只有 `pending_inquiry` 为真时才认「确认/重拍/好/可以」；
     且句子里出现「数据/查询/任务/历史」等查询词时**不**当确认；
   - LLM 提示词：明确写「没有这条上下文时禁止输出 respond_inquiry」。
3. **工具再查一次**：即使前两层都漏了，没有未终态询问时工具本身也不会建任务。

`test_synergy.py` 里钉了三种情况：有询问说「确认重拍」→ 建任务；无询问说「好」→
追问；无询问说「好，查一下昨天的数据」→ 走查询。

### 3.4 语音自动提交

前端原有的板端语音链路是「识别完填进输入框，勾选自动发送才执行」。现在多一条
**条件自动发送**：识别成功且此刻确实存在未终态视觉询问时，自动提交这一句。
没有询问时保持原样（仍只填框），避免把闲聊自动执行成设备动作。

---

## 四、板端

### 4.1 独立任务，不挤 3 s 的任务轮询

`inquiry_task`（优先级 2，栈 4 KB in PSRAM）每 **15 s** 拉一次：

```
GET /api/v1/vision/inquiries?device_id=…&active=1&limit=1
```

不塞进 `task_poll_task` 的原因：后者的 3 s 节拍是「领采集/拍照任务」的生命线，
网络差时多一个 HTTP 会直接拖慢它；询问与采集在语义上也互不相关。

### 4.2 屏幕第 188 行

优先级从高到低：

```
五种动作协议进度（fall/jump/bend/stairs/stand）
  > 视觉询问  "ASK:遮挡 3f2a"
  > 闭环状态  "LOOP:TRIG / WAIT / DONE"
  > 普通状态  "WiFi: … / Time synced / IDLE"
```

协议显示刻意排在询问前面：协议是用户主动开启的现场会话，进度被打断比晚几秒
看到 ASK 更糟；而 ASK 的 TTL 是分钟级，不会错过。

### 4.3 Button D 上下文分流

| 屏幕状态 | 单击 | 长按 |
|---|---|---|
| 有 ASK | 确认重拍（`action=confirm`） | 忽略（`action=cancel`） |
| 无 ASK | 闭环 accept（原语义） | 闭环 cancel（原语义） |

判据与屏幕显示同源（`s_inquiry_active`），不会出现「屏幕显示 ASK、按下去却
回应了闭环」。按键回调仍只置标志 + 闪灯，HTTP 全部在 `inquiry_task` 里发。

### 4.4 灯语

| 事件 | 灯 |
|---|---|
| 新询问到达 | **慢闪 2 下**（亮/灭各 500 ms） |
| 按键回答已上报 | 快闪 3 下（沿用闭环 DONE） |
| 上报失败 | 快闪 6 下（沿用闭环 FAIL） |

慢闪用闪烁字节的高位标记，复用同一个队列与节拍循环，没有第二个 LED 状态机。

---

## 五、验收对照

| 编号 | 标准 | 结果 |
|---|---|---|
| A1 | `test_synergy.py` ≥ 20 项全绿 | **42 项** |
| A2 | 语音「确认重拍」→ 恰好 1 个 camera 任务，request_id 可追 | 通过 |
| A3 | 语音「忽略」→ 任务数不变、询问 cancelled | 通过 |
| A4 | 无询问时说「好」不触发重拍 | 通过（且 NLU 单元断言同句不产出该意图） |
| A5 | 板端第 188 行显示询问、按键可回应 | 静态契约已钉；真机待 P3 |

补充覆盖：

- 重拍照片回传 → 再判 blocked → 再问一次（闭环真正合上）；
- 语音确认的 `reminder_feedback.by == "agent"`，且 `correction.recapture_request_id`
  指向真实任务；
- 跨设备回应被拒；终态重复回答幂等；白名单外设备被拒；
- 固件契约（15 s / `ASK:%s %.4s` / Button D 标志 / 独立任务）静态断言。

## 六、限制与取舍

1. **`ack` 仍占着屏幕**：选「稍后」后询问转 ack，板端仍显示 ASK（这是有意的：
   它还没被回答）。若希望稍后立刻收起，需要在固件里把 ack 过滤掉，但那样人
   就看不到「系统还在等」。当前选择保留。
2. **协议运行时 ASK 被盖住**：见 4.2 的取舍；协议结束后立刻恢复显示。
3. **`by=agent` 只用于审计**：不改前端已有渲染；`reminder_feedback` 的历史
   记录里 `web/device/agent` 三种来源现在可以区分。
4. **真机未验**：本轮只做到 `BUILD_EXIT=0`。上板需要核：串口 `[inquiry]` 节拍、
   屏幕 ASK 文本、Button D 两种上下文、慢闪与快闪的区分（P3）。

## 七、测试

```bash
python server/test_synergy.py        # 42 项，本功能的唯一入口
python server/test_reminders.py      # 18 项，确认重构后的反馈状态机未回归
python server/test_vision_inquiry.py # 15 项，原有询问闭环未回归
python server/test_agent.py          # 24 项，Agent 工具注册与导入布局
```

`test_synergy.py` 用真 WAV（0.5 s 静音，走真实 decode / 时长校验 / 落盘）+
打桩 ASR（只替换「声音 → 文字」）。真 Vosk 识别由 `test_voice.py` 覆盖。
