# 中期完整任务测试：原始记录与归因清单（第 9 周）

> 第 9 周交付物之一。前八周的能力各自都有自测，但**没有人把它们接成一条完整任务
> 跑一遍并留下记录**。本文件补上这件事：一条链路从冷启动空库跑到收尾汇总，
> 每一次 HTTP 往返都留原始记录，每个阶段都归因到具体周次与组件。
>
> 脚本：`server/e2e_full_task.py`（真实 uvicorn + 真实 HTTP + **真模型**，不打桩）。
> 本文件第五节的表格是脚本原样输出，不是事后回忆。

---

## 一、结论先行

| 项 | 结果 |
|---|---|
| 断言 | **35 项全通过** |
| HTTP 往返 | **53 次**，全部留原始记录（时刻 / 耗时 / 请求要点 / 状态码 / 响应要点） |
| 阶段 | 12 个（A–L），覆盖第 5–9 周全部已实现能力 |
| 视觉模型 | 真模型 `vision-mnv3-v1.2.0`，纯黑平场帧判 `blocked 0.994` |
| 主动询问 | 遮挡 → 自动登记 → 确认下发重拍 → 问题仍在再问 → 忽略不建任务，全链路成立 |
| 失败归因 | 调试过程中 4 次失败**全部归因于测试脚本对接口契约理解错误**，产品行为均正确（见第六节） |
| 真实观察 | 首张照片 4267 ms（TorchScript 冷加载），其后 195 ms / 118 ms |

**一句话**：中期链路是通的，而且通的方式是可核对的 —— 不是「看起来没问题」，
是 53 条请求响应摆在这里，谁都能逐条对。

---

## 二、测试环境与口径

| 项 | 值 | 为什么这么设 |
|---|---|---|
| 服务 | 真实 uvicorn，`127.0.0.1:8013` | 不用 TestClient：要验的就是「真实 HTTP 上整条链路还成立」 |
| 数据库 | `server/data/e2e_full_task.db`（跑前删、跑后删） | 不碰正式库 |
| 照片目录 | `server/data/e2e_full_task_photos/` | 不碰 `server/photos/` |
| 设备 | `esp32s3-eye-midterm` | 与真机设备号区分开，记录一眼能认出是测试数据 |
| 鉴权 | 不设 `SENSOR_TOKEN` | 鉴权链路由 `test_receive.py` 专门覆盖 |
| 视觉 | 真模型，需要 torch | 打桩那一半在 `test_vision_inquiry.py`，两边不重复 |
| 询问冷却 | `SENSOR_VISION_INQUIRY_COOLDOWN_S=0` | 让「重拍后问题仍在 → 再问一次」几秒内复现；冷却口径本身由 `test_vision_inquiry.py` 第 9 项覆盖 |
| Agent 轮询超时 | `AGENT_CAPTURE_TIMEOUT_S=25` | 默认 60 s 会让自测干等 |
| Agent 白名单 | `AGENT_ALLOWED_DEVICES=esp32s3-eye-midterm` | Agent 只控制白名单内设备，测试设备必须显式授权 |
| LLM | 本机未装 openai → `keyword_fallback` | 不联网、不依赖密钥；防幻觉约束与 `test_agent.py` 一致 |
| 浏览器 | 不需要 | UI 渲染由 `e2e_ui_check.py`（130 项断言）负责 |

---

## 三、链路为什么这么串

```
A 冷启动空库 ──▶ B 周期上报 ──▶ C 按需采集任务 ──▶ D 暂停/恢复周期
                                                        │
                                                        ▼
L 收尾汇总 ◀── K 删除联动 ◀── J Agent 采集 ◀── I 按键闭环 ◀── H 人工纠正
                                                        ▲
                                                        │
                              G 主动询问 ◀── F 视觉推理 ◀── E 按需拍照
```

三个刻意的设计：

1. **E 用纯黑平场帧**，不是随机图。v1.2.0 在这类帧上判 `blocked 0.994`
   （`docs/vision_week8.md` 第八节有真机对照），于是 F/G 阶段的询问是**真模型判出来的**，
   不是造数据造出来的。
2. **G 阶段重拍后仍然上传纯黑帧**，模拟「人确认了、但镜头前的东西没拿开」。
   这才能验到「问题持续 → 再问一次」，而不是只验一次询问就结束。
3. **J 阶段的板端回执由主线程模拟**，Agent 请求在后台线程等。回传点数必须
   等于任务要求的点数（Agent 默认 100 点），否则服务端按契约拒绝 —— 第六节第 4 条
   就是踩了这个坑之后才改对的。

---

## 四、归因清单

| 阶段 | 记录区间 | 归属 | 覆盖能力 | 结论 |
|---|---|---|---|---|
| A 冷启动与空库 | #1–#3 | 第 5/6 周 · 服务骨架 | 建表、健康检查、设备列表、模型就绪状态 | 空库计数为 0、设备列表为空、`ready=true` |
| B 周期上报 | #4–#5 | 第 5/6 周 · 接收与存储 | 定时上报 → 校验 → 落库 → 按 trigger 取回 | `trigger=periodic`、`request_id=null`、3 点可取回 |
| C 按需采集任务 | #6–#10 | 第 6 周 · Web→板端任务闭环 | 建任务 → 领取 → ack → 带号上传 → 收口 | 上传即 `completed`，批次与任务号绑定 |
| D 周期暂停与恢复 | #11–#18 | 第 6 周 · 控制任务 | pause/resume → applied → control 翻转 | `remaining_s=90.0` → 恢复后 `periodic_paused=false` |
| E 按需拍照 | #19–#22 | 第 7 周 · camera 任务链 | camera 任务 → 回传 JPEG → 入库并收口 | `clock_synced=true`，照片即收口任务 |
| F 视觉推理 | #23–#24 | 第 8 周 · 推理与可理解反馈 | 入库即推理 → 三档结论 → 人话 → 版本 | `blocked 0.994 / ok`，文案「镜头被遮挡」 |
| G 视觉事件 → 主动询问 | #25–#35 | **第 9 周 · 本周新增** | 登记 → 确认重拍 → 再问 → 忽略 | 确认建 camera 任务；忽略前后任务数 5→5；纹理帧判 degraded 也登记 |
| H 人工纠正与统计 | #36–#37 | 第 8 周 · 反馈闭环 | 判错 → UPSERT → 高分误判率 | `wrong=1/1 rate=1.0`；询问收口 确认 1 / 忽略 1 / 待处理 1 |
| I 板端按键闭环 | #38–#41 | 第 6 周 · 板端→Web 事件 | trigger → 持号轮询 → 受理 → 确认 | `alert` 确认**不建**重拍任务（与视觉询问区分开） |
| J AI Agent 自然语言采集 | #42–#47 | 第 8 周 · 语音/Agent | 一句话 → 建任务 → 真证据 → success | 关键词回退模式下 2063 ms 返回 `success`，证据非空 |
| K 照片删除与结果联动 | #48–#50 | 第 7/8 周 · 保留策略 | 删照片 → 结果跟着消失 | 3 张 → 删 1 张 → 结果 total 2，无孤儿行 |
| L 收尾汇总 | #51–#53 | 全链路 | health / devices / events 口径一致 | uploads=3、tasks=6、`kind=vision_blocked` 精确筛出 2 条 |

### 本周新增能力的归因细节（G 阶段）

| 记录 | 事件 | 归因 |
|---|---|---|
| #21 | 照片入库的同时服务端打印 `主动询问 vision_blocked photo=1` | 询问登记挂在 `analyze_photo` 尾部，与推理同一次调用 |
| #25 | 队列 `pending=1`，`cooldown_s=0.0`、`ttl_s=300.0` | 策略参数随接口返回，页面不用猜 |
| #26 | `confirm` 响应里带 `recapture_task` | 确认与重拍是**一次**往返，不是前端再调一次 `/vision/recapture` |
| #28 | 重拍帧入库，打印 `主动询问 vision_blocked photo=2` | 上一条已终态 + 冷却 0 ⇒ 允许再问 |
| #31–#32 | `cancel` 后任务数 5→5 | 忽略真的什么都不做 |
| #33–#35 | 纹理帧判 `degraded/ok`，登记 `vision_degraded` | 类型独立：blocked 的冷却线不压制 degraded |

---

## 五、原始记录（脚本原样输出）

| # | 时刻 | 耗时 | 方法 | 路径 | 请求要点 | 状态 | 响应要点 |
|---|---|---|---|---|---|---|---|
| 1 | 14:44:38.614 | 27 ms | GET | `/api/v1/health` | — | 200 | {"status": "ok", "db": "D:\\data_capture_sim (2)\\data_capture_sim (3)\\data_capture_sim\\server\\data\\e2e_full_task.db", "total_uploads": 0, "total_… |
| 2 | 14:44:38.641 | 7 ms | GET | `/api/v1/devices` | — | 200 | {"devices": []} |
| 3 | 14:44:38.649 | 5 ms | GET | `/api/v1/vision/status` | — | 200 | {"enabled": true, "model_dir": "D:\\data_capture_sim (2)\\data_capture_sim (3)\\data_capture_sim\\server\\models\\vision", "loaded": false, "backend":… |
| 4 | 14:44:38.654 | 24 ms | POST | `/api/v1/upload` | {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "ts_ms": 1795934678654, "samples": [{"i": 0, "t_ms": 0, "ax": 0.0, "ay": -… | 201 | {"code": "OK", "ok": true, "upload_id": 1, "device_id": "esp32s3-eye-midterm", "sample_count": 3, "unit": "m/s^2", "ts_ms": 1795934678654, "request_id… |
| 5 | 14:44:38.678 | 10 ms | GET | `/api/v1/latest?device_id=esp32s3-eye-midterm&trigger=periodic` | — | 200 | {"ok": true, "found": true, "upload": {"id": 1, "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "ts_ms": 1795934678654, "re… |
| 6 | 14:44:38.688 | 24 ms | POST | `/api/v1/tasks` | {"device_id": "esp32s3-eye-midterm", "sample_count": 5} | 201 | {"code": "OK", "ok": true, "duplicate": false, "superseded": 0, "task": {"request_id": "c6719c37d6c14decbf3eb2de0807b116", "device_id": "esp32s3-eye-m… |
| 7 | 14:44:38.712 | 25 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "c6719c37d6c14decbf3eb2de0807b116", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 8 | 14:44:38.737 | 23 ms | POST | `/api/v1/tasks/c6719c37d6c14decbf3eb2de0807b116/ack` | {} | 200 | {"ok": true, "updated": true, "task": {"request_id": "c6719c37d6c14decbf3eb2de0807b116", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "un… |
| 9 | 14:44:38.760 | 26 ms | POST | `/api/v1/upload` | {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "ts_ms": 1795934678654, "request_id": "c6719c37d6c14decbf3eb2de0807b116", … | 201 | {"code": "OK", "ok": true, "upload_id": 2, "device_id": "esp32s3-eye-midterm", "sample_count": 5, "unit": "m/s^2", "ts_ms": 1795934678654, "request_id… |
| 10 | 14:44:38.786 | 9 ms | GET | `/api/v1/tasks/c6719c37d6c14decbf3eb2de0807b116` | — | 200 | {"ok": true, "task": {"request_id": "c6719c37d6c14decbf3eb2de0807b116", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "sa… |
| 11 | 14:44:38.796 | 20 ms | POST | `/api/v1/tasks` | {"device_id": "esp32s3-eye-midterm", "kind": "pause", "duration_s": 90} | 201 | {"code": "OK", "ok": true, "duplicate": false, "superseded": 0, "task": {"request_id": "beba0526ec2d4d5e92f689fc9153e073", "device_id": "esp32s3-eye-m… |
| 12 | 14:44:38.817 | 23 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "beba0526ec2d4d5e92f689fc9153e073", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 13 | 14:44:38.839 | 26 ms | POST | `/api/v1/tasks/beba0526ec2d4d5e92f689fc9153e073/applied` | {} | 200 | {"code": "OK", "ok": true, "applied": true, "updated": true, "stale": false, "replay": false, "kind": "pause", "control": {"device_id": "esp32s3-eye-m… |
| 14 | 14:44:38.865 | 8 ms | GET | `/api/v1/control?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "control": {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "periodic_paused": true, "paused_until": 1795934768.8… |
| 15 | 14:44:38.873 | 21 ms | POST | `/api/v1/tasks` | {"device_id": "esp32s3-eye-midterm", "kind": "resume"} | 201 | {"code": "OK", "ok": true, "duplicate": false, "superseded": 0, "task": {"request_id": "fb1bd04c92cc4692a488355512ba3077", "device_id": "esp32s3-eye-m… |
| 16 | 14:44:38.894 | 21 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "fb1bd04c92cc4692a488355512ba3077", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 17 | 14:44:38.917 | 21 ms | POST | `/api/v1/tasks/fb1bd04c92cc4692a488355512ba3077/applied` | {} | 200 | {"code": "OK", "ok": true, "applied": true, "updated": true, "stale": false, "replay": false, "kind": "resume", "control": {"device_id": "esp32s3-eye-… |
| 18 | 14:44:38.938 | 9 ms | GET | `/api/v1/control?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "control": {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "periodic_paused": false, "paused_until": null, "paus… |
| 19 | 14:44:38.947 | 20 ms | POST | `/api/v1/tasks` | {"device_id": "esp32s3-eye-midterm", "kind": "camera"} | 201 | {"code": "OK", "ok": true, "duplicate": false, "superseded": 0, "task": {"request_id": "c813495aeac54408b24f44ad6d4460d2", "device_id": "esp32s3-eye-m… |
| 20 | 14:44:38.967 | 23 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "c813495aeac54408b24f44ad6d4460d2", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 21 | 14:44:39.087 | 4267 ms | POST | `/api/v1/photos?device_id=esp32s3-eye-midterm&request_id=c813495aeac54408b24f44ad6d4460d2&ts_ms=1795934678990&w=640&h=480` | <5427 B 二进制> | 201 | {"code": "OK", "ok": true, "photo_id": 1, "clock_synced": true, "device_id": "esp32s3-eye-midterm", "request_id": "c813495aeac54408b24f44ad6d4460d2", … |
| 22 | 14:44:43.354 | 10 ms | GET | `/api/v1/tasks/c813495aeac54408b24f44ad6d4460d2` | — | 200 | {"ok": true, "task": {"request_id": "c813495aeac54408b24f44ad6d4460d2", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "sa… |
| 23 | 14:44:43.364 | 27 ms | GET | `/api/v1/vision/results/1` | — | 200 | {"code": "OK", "ok": true, "result": {"photo_id": 1, "device_id": "esp32s3-eye-midterm", "label": "blocked", "score": 0.9944, "decision": "ok", "scene… |
| 24 | 14:44:43.391 | 36 ms | GET | `/api/v1/vision/results?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "count": 1, "total": 1, "policy": {"available": true, "enabled": true, "model_version": "vision-mnv3-v1.2.0", "labels": ["c… |
| 25 | 14:44:43.427 | 14 ms | GET | `/api/v1/vision/inquiries?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "count": 1, "pending": 1, "enabled": true, "cooldown_s": 0.0, "ttl_s": 300.0, "inquiries": [{"request_id": "1f858c4df547455… |
| 26 | 14:44:43.441 | 52 ms | POST | `/api/v1/events/respond` | {"request_id": "1f858c4df5474551bdcb83355a1ca233", "action": "confirm", "by": "web"} | 200 | {"code": "OK", "ok": true, "idempotent": false, "event": {"request_id": "1f858c4df5474551bdcb83355a1ca233", "device_id": "esp32s3-eye-midterm", "sourc… |
| 27 | 14:44:43.493 | 28 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "f0a853960a804b448b821715ce9e0104", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 28 | 14:44:43.521 | 195 ms | POST | `/api/v1/photos?device_id=esp32s3-eye-midterm&request_id=f0a853960a804b448b821715ce9e0104&ts_ms=1795934683521&w=640&h=480` | <5427 B 二进制> | 201 | {"code": "OK", "ok": true, "photo_id": 2, "clock_synced": true, "device_id": "esp32s3-eye-midterm", "request_id": "f0a853960a804b448b821715ce9e0104", … |
| 29 | 14:44:43.720 | 7 ms | GET | `/api/v1/vision/inquiries?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "count": 2, "pending": 1, "enabled": true, "cooldown_s": 0.0, "ttl_s": 300.0, "inquiries": [{"request_id": "3f333560053d428… |
| 30 | 14:44:43.727 | 9 ms | GET | `/api/v1/tasks?device_id=esp32s3-eye-midterm&limit=50` | — | 200 | {"ok": true, "device_id": "esp32s3-eye-midterm", "count": 5, "tasks": [{"request_id": "f0a853960a804b448b821715ce9e0104", "device_id": "esp32s3-eye-mi… |
| 31 | 14:44:43.737 | 44 ms | POST | `/api/v1/events/respond` | {"request_id": "3f333560053d428189ce6eb8e6df53e6", "action": "cancel", "by": "web"} | 200 | {"code": "OK", "ok": true, "idempotent": false, "event": {"request_id": "3f333560053d428189ce6eb8e6df53e6", "device_id": "esp32s3-eye-midterm", "sourc… |
| 32 | 14:44:43.781 | 5 ms | GET | `/api/v1/tasks?device_id=esp32s3-eye-midterm&limit=50` | — | 200 | {"ok": true, "device_id": "esp32s3-eye-midterm", "count": 5, "tasks": [{"request_id": "f0a853960a804b448b821715ce9e0104", "device_id": "esp32s3-eye-mi… |
| 33 | 14:44:43.808 | 118 ms | POST | `/api/v1/photos?device_id=esp32s3-eye-midterm&ts_ms=1795934683786&w=640&h=480` | <13286 B 二进制> | 201 | {"code": "OK", "ok": true, "photo_id": 3, "clock_synced": true, "device_id": "esp32s3-eye-midterm", "request_id": null, "bytes": 13286, "idempotent": … |
| 34 | 14:44:43.926 | 8 ms | GET | `/api/v1/vision/results/3` | — | 200 | {"code": "OK", "ok": true, "result": {"photo_id": 3, "device_id": "esp32s3-eye-midterm", "label": "degraded", "score": 0.9597, "decision": "ok", "scen… |
| 35 | 14:44:43.934 | 8 ms | GET | `/api/v1/vision/inquiries?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "count": 3, "pending": 1, "enabled": true, "cooldown_s": 0.0, "ttl_s": 300.0, "inquiries": [{"request_id": "b9b7b5ef488a462… |
| 36 | 14:44:43.942 | 33 ms | POST | `/api/v1/vision/results/1/feedback` | {"verdict": "wrong", "corrected_label": "degraded", "note": "中期测试：其实是欠曝不是遮挡"} | 200 | {"code": "OK", "ok": true, "result": {"photo_id": 1, "device_id": "esp32s3-eye-midterm", "label": "blocked", "score": 0.9944, "decision": "ok", "scene… |
| 37 | 14:44:43.977 | 18 ms | GET | `/api/v1/vision/summary?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "device_id": "esp32s3-eye-midterm", "policy": {"available": true, "enabled": true, "model_version": "vision-mnv3-v1.2.0", "… |
| 38 | 14:44:43.995 | 28 ms | POST | `/api/v1/events/trigger` | {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "kind": "alert", "request_id": "c0619e816e5d451fb8e127b9896df110", "ts_ms": 1795934683995} | 201 | {"code": "OK", "ok": true, "idempotent": false, "event": {"request_id": "c0619e816e5d451fb8e127b9896df110", "device_id": "esp32s3-eye-midterm", "sourc… |
| 39 | 14:44:44.024 | 12 ms | GET | `/api/v1/events/status?device_id=esp32s3-eye-midterm&request_id=c0619e816e5d451fb8e127b9896df110` | — | 200 | {"ok": true, "found": true, "status": "pending", "event": {"request_id": "c0619e816e5d451fb8e127b9896df110", "device_id": "esp32s3-eye-midterm", "sour… |
| 40 | 14:44:44.036 | 22 ms | POST | `/api/v1/events/respond` | {"request_id": "c0619e816e5d451fb8e127b9896df110", "action": "accept", "by": "device"} | 200 | {"code": "OK", "ok": true, "idempotent": false, "event": {"request_id": "c0619e816e5d451fb8e127b9896df110", "device_id": "esp32s3-eye-midterm", "sourc… |
| 41 | 14:44:44.059 | 22 ms | POST | `/api/v1/events/respond` | {"request_id": "c0619e816e5d451fb8e127b9896df110", "action": "confirm", "by": "web"} | 200 | {"code": "OK", "ok": true, "idempotent": false, "event": {"request_id": "c0619e816e5d451fb8e127b9896df110", "device_id": "esp32s3-eye-midterm", "sourc… |
| 42 | 14:44:44.081 | 11 ms | GET | `/api/v1/agent/status` | — | 200 | {"ok": true, "agent_env": "dev", "requested_mode": "auto", "mode": "keyword_fallback", "provider": "openai-compatible", "model": "gpt-4o-mini", "api_b… |
| 43 | 14:44:44.092 | 28 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": false} |
| 44 | 14:44:44.522 | 25 ms | GET | `/api/v1/tasks/next?device_id=esp32s3-eye-midterm` | — | 200 | {"ok": true, "found": true, "task": {"request_id": "17d4e4b738eb49aaa0f288c69c8bd635", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit… |
| 45 | 14:44:44.546 | 22 ms | POST | `/api/v1/tasks/17d4e4b738eb49aaa0f288c69c8bd635/ack` | {} | 200 | {"ok": true, "updated": true, "task": {"request_id": "17d4e4b738eb49aaa0f288c69c8bd635", "device_id": "esp32s3-eye-midterm", "source": "qma6100p", "un… |
| 46 | 14:44:44.569 | 28 ms | POST | `/api/v1/upload` | {"device_id": "esp32s3-eye-midterm", "source": "qma6100p", "unit": "m/s^2", "ts_ms": 1795934684568, "request_id": "17d4e4b738eb49aaa0f288c69c8bd635", … | 201 | {"code": "OK", "ok": true, "upload_id": 3, "device_id": "esp32s3-eye-midterm", "sample_count": 100, "unit": "m/s^2", "ts_ms": 1795934684568, "request_… |
| 47 | 14:44:44.092 | 2063 ms | POST | `/api/v1/agent/chat` | {"message": "帮我采集一次数据", "device_id": "esp32s3-eye-midterm"} | 200 | {"session_id": "64f2d4c654e3", "request_id": "agent-4ceec36b69d648169e84105c24ec9dc2", "type": "result", "message": "采集完成！\n- 设备: esp32s3-eye-midterm\… |
| 48 | 14:44:46.156 | 12 ms | GET | `/api/v1/photos?device_id=esp32s3-eye-midterm` | — | 200 | {"code": "OK", "ok": true, "count": 3, "total": 3, "purged_total": 0, "device_id": "esp32s3-eye-midterm", "retention": {"enabled": true, "retention_da… |
| 49 | 14:44:46.167 | 24 ms | DELETE | `/api/v1/photos/3` | — | 200 | {"code": "OK", "ok": true, "deleted": true, "photo_id": 3, "file_deleted": true, "warning": null, "photo": {"id": 3, "device_id": "esp32s3-eye-midterm… |
| 50 | 14:44:46.193 | 13 ms | GET | `/api/v1/vision/results?device_id=esp32s3-eye-midterm&limit=50` | — | 200 | {"code": "OK", "ok": true, "count": 2, "total": 2, "policy": {"available": true, "enabled": true, "model_version": "vision-mnv3-v1.2.0", "labels": ["c… |
| 51 | 14:44:46.206 | 11 ms | GET | `/api/v1/health` | — | 200 | {"status": "ok", "db": "D:\\data_capture_sim (2)\\data_capture_sim (3)\\data_capture_sim\\server\\data\\e2e_full_task.db", "total_uploads": 3, "total_… |
| 52 | 14:44:46.217 | 9 ms | GET | `/api/v1/devices` | — | 200 | {"devices": [{"device_id": "esp32s3-eye-midterm", "uploads": 3, "photos": 2, "last_seen": "2026-11-29 14:44:44", "pending_tasks": 0, "periodic_paused"… |
| 53 | 14:44:46.226 | 11 ms | GET | `/api/v1/events?device_id=esp32s3-eye-midterm&kind=vision_blocked` | — | 200 | {"code": "OK", "ok": true, "count": 2, "pending": 0, "events": [{"request_id": "3f333560053d428189ce6eb8e6df53e6", "device_id": "esp32s3-eye-midterm",… |

---

## 六、调试过程中真实暴露的问题（逐条归因）

这一节比「全绿」更有价值：第一次跑并不绿，四次失败全部定位清楚，**没有一次是产品缺陷**。

| # | 现象 | 根因 | 归因 | 处理 |
|---|---|---|---|---|
| 1 | `KeyError: 'paused'` | `/api/v1/control` 的状态在 `control` 子对象里，字段名是 `periodic_paused` | **测试脚本**对响应结构理解错 | 脚本改读 `body["control"]["periodic_paused"]` |
| 2 | 「照片入库且对时可信」失败 | `POST /api/v1/photos` 没带 `ts_ms`，服务端如实回 `clock_synced=false` | **测试脚本**漏传板端时刻；产品行为正确（未对时不假装对时） | 三个上传 URL 补 `ts_ms` 与 `w/h` |
| 3 | 「Agent 没有在超时内建出采集任务」 | 设备不在 `AGENT_ALLOWED_DEVICES` 白名单，`/agent/chat` 31 ms 就返回「参数校验失败: 设备 … 不在授权范围内」 | **测试脚本**没授权设备；产品行为正确（未授权设备不许控制） | 脚本显式设白名单 |
| 4 | `sample_count too small (5 < 100)` | Agent 建的任务默认 100 点，脚本按 5 点回传 | **测试脚本**没按任务参数回传；产品行为正确（带号上传必须匹配任务） | 从 `/tasks/next` 读 `sample_count` 再回传 |

### 两条真实的产品观察（不是缺陷，但要知道）

1. **首张照片 4267 ms，其后 195 ms / 118 ms**。差值是 TorchScript 冷加载。
   板端 `PHOTO_HTTP_TIMEOUT_MS` 必须大于这个冷启动时间，否则会把「服务端正在加载模型」
   误判成上传失败（`e2e_ui_check.py` 的 `post_jpeg` 已经把客户端超时放到 20 s，注释里
   记的就是这件事）。
2. **torch 2.15 提示 `torch.jit.load is deprecated`**（FutureWarning）。模型照常加载、
   推理结果与 v1.2.0 报告一致，但将来升 torch 大版本时要留意 TorchScript 的存废；
   训练脚本里保留的 ONNX 导出是现成的退路。

---

## 七、复跑

```bash
# 需要 torch（真模型）
D:/Anaconda3/python.exe -m pip install -r server/requirements-vision.txt

# 完整任务测试：35 项断言 + 53 条原始记录 + 归因清单
D:/Anaconda3/python.exe server/e2e_full_task.py

# 只要记录表（贴回本文件第五节）
D:/Anaconda3/python.exe server/e2e_full_task.py > run.log 2>&1
#   run.log 里「## 原始记录」到「## 归因清单」之间就是第五节的内容
```

配套的其它自测（各自独立临时库，互不干扰）：

| 脚本 | 断言 | 需要 |
|---|---|---|
| `server/test_receive.py` | 接收 / 校验 / 存储 / 查询 / 鉴权 | — |
| `server/test_photos.py` | 实时拍照链路 | — |
| `server/test_events.py` | 27 项 · 闭环事件 | — |
| `server/test_agent.py` | 24 项 · Agent 防幻觉 / 权限 / 澄清 | — |
| `server/test_vision_inquiry.py` | 15 项 · 主动询问（打桩推理） | — |
| `server/test_vision.py` | 15 项 · 真模型推理 / 反馈 / 重拍 | torch |
| `server/e2e_server_check.py` | ASGI 冷启动 / Agent 不阻塞事件循环 | — |
| `server/e2e_ui_check.py` | 130 项 · 页面真的渲染出来 | Edge/Chrome 无头 + torch |
| **`server/e2e_full_task.py`** | **35 项 · 中期完整任务链路** | **torch** |

---

## 八、尚未覆盖（别当成已验证）

1. **没有真实硬件**。本测试的「板端」是脚本模拟的 HTTP 客户端：领任务、ack、
   回传数据与照片都按契约走，但**没有验过 ESP32 固件在真实网络下的时序**
   （弱网重试、掉线重连、NTP 未同步时的 `ts_ms`）。第 10 周的多源状态视图正是
   为了把这类「板端到底怎么了」变成可观测的东西。
2. **语音只覆盖到文字 → Agent**。真实麦克风录音、Vosk 识别、板端 WAV 上传
   不在本链路里（无头环境没有麦克风，也不该伪造）。
3. **实时视频流（`/api/v1/live`）不在本链路**。它有自己的自测与文档
   （`docs/camera_live_stream.md`）。
4. **保留策略只验了「删照片 → 结果消失」**，没有验「7 天 + 每台至少 10 张」的
   超期失效与墓碑 —— 那部分在 `e2e_ui_check.py` 第 17''/18 组断言里。
5. **Agent 走的是关键词回退**。装了 openai 且配了密钥时走 LLM，解析路径不同，
   本记录不代表 LLM 模式下的表现。