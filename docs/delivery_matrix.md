# 13 周交付对照表

> 对象：`data_capture_sim`（ESP32-S3-EYE 固件 + FastAPI 服务端 + 原生 Web）
> 依据：课程 12 周表 + 第 13 周课表（连接目标端推理与联网服务）
> 口径日期：2026-12-16　分支：`feat/position-five-state`
> 部署口径：**本机即服务端（局域网远程）**，无租用 VPS；如后续租用 VPS，按
> [`vps_full_service_deploy.md`](vps_full_service_deploy.md) 迁移即可，不重构。
> 本文档是答辩时的目录页：一行一周，四列可点击证据；行号以当前分支为准，代码变了以符号名为准。

---

## 一、主表（课表要求 / 实现位置 / 验收证据 / 状态）

| 周 | 课表要求 | 实现位置（文件:行号） | 验收证据（命令或文件） | 状态 |
|---|---|---|---|---|
| 1 | 采集—存储—Web；部署到远程空间 | 上传与入库：`server/main.py:2983`（`POST /api/v1/upload`）、表 `uploads`/`samples`（`server/main.py:976`/`999`）；查询：`server/main.py:8189`（`GET /api/v1/uploads`）；Web 挂载：`server/main.py:643`（`/ui`）；页面：`server/static/index.html`、`server/static/app.js`；启动脚本：`start_server.bat`；部署文档：`docs/vps_full_service_deploy.md`、`README.md`「快速开始」 | `python server/test_receive.py`；`python server/e2e_server_check.py`；`README.md` 快速开始（局域网访问 `http://<本机IP>:8000/ui/`） | ✅ 局域网远程可复现；真 VPS 未租用（迁移清单已给） |
| 2 | Web 远程采集；请求—回执—完成/失败/超时 | 任务状态机：`server/main.py:4880`（`POST /tasks`）、`:5033`（`GET /tasks/next`）、`:5237` ack、`:5279` fail、`:5337` applied；惰性超时：`server/main.py:2516`（`_expire_stale_tasks`，上限 `TASK_DEFAULT_TIMEOUT_S` `:162`）；板端轮询：`main/main.c:5309`（`task_poll_task`） | `python server/test_receive.py`；`docs/manual_capture_task_acceptance.md`（含关机/重复点击/超时记录）；`docs/manual_capture_task.md` | ✅ |
| 3 | 按键触发—本地反馈—远端显示—回应/取消 | 固件：`main/main.c:5527`（`loop_trigger_button_cb`）、`:5553`/`:5591`（回应/取消）、`:5735`（`loop_task`）、`:5388`–`:5454`（灯效）；服务端：`server/main.py:5511`（`POST /events/trigger`）、`:5594`（`POST /events/respond`）、`:5778`（`GET /events`）；页面：`server/static/index.html` `#panel-event` | `python server/test_events.py`（33 项）；`python server/e2e_ui_check.py`（事件闭环段）；`docs/loop_trigger_callback.md` | ✅ 代码与自测；文档里双人走查时间线待补 |
| 4 | 自然语言分别映射「查记录」与「请求采集」 | 解析：`server/agent/nlu.py:47`（`NLUParser.parse`，返回 `parser_mode`/`parser_model`/`fallback_reason`）、`:159`/`:173`–`186`（位置/坐标问法 → `query_context`）；路由与工具注册：`server/agent/router.py:23`–`:30`（12 个受限工具）；工具：`server/agent/tools/query_history.py:8`/`:89`、`capture.py:11`、`photo.py:11`、`task.py:11`/`:225`/`:248`、`events.py:12`/`:71`、`context.py:19`/`:47`；提示词：`server/agent/prompt.py:23`/`:155`（`.replace("{allowed_devices}", …)` 修复真实 LLM 模板花括号 KeyError）；接口：`server/agent/api.py:199`（`POST /agent/chat`）、`:350`/`:463`（响应带实际解析模式三字段） | `python server/test_agent.py`（26 项，含位置/坐标 4 例防编造坐标、`parser_mode` / `fallback_reason` / LLM 模拟成功 / LLM 调用失败回退 / `/clarify`）；`docs/ai_agent_work_log.md`；`docs/ai_agent_event_loop_fix_work_log.md` | ✅ |
| 5 | 按键说话—文本任务—语音输出 | 固件：`main/main.c:7845`（`voice_button_cb`）、`:7631`（`voice_record`）、`:7793`（`voice_task`）；服务端：`server/main.py:8779`（`POST /api/v1/voice`）、`:8911`（latest）、`:8957`（status）、`server/voice_asr.py`（Vosk 离线识别）；TTS 播报：`server/static/app.js`（`voiceSpeak` 相关） | `python server/test_voice.py`（10 项）；`python server/e2e_ui_check.py`（语音助手段）；`python server/e2e_offline_check.py`（本机 Vosk 离线识别）；`docs/local_no_key_voice.md`；`docs/voice_assistant_ui.md` | ✅ |
| 6 | 澄清、停止、迟到结果隔离；测首次反馈耗时 | 澄清/停止/迟到隔离：`server/agent/api.py:353`（`/clarify`）、`:463`（`/cancel`）、`:151`（`_run_nlu_cancellable` 丢弃迟到结果）、`:176`（`_remember_context`）；首反馈耗时：`server/static/app.js:5140`（`firstFeedbackMs` 展示）、`:5702`（本地反馈计时打点）；接口测试：`server/test_agent.py` | `python server/test_agent.py`（澄清/取消/迟到隔离断言）；`python server/e2e_ui_check.py`（「本地反馈 / Agent 完成」分列断言）；`docs/voice_assistant_ui.md` | ✅ 机制完成；实测耗时表待补一次记录 |
| 7 | 按需取图；采集中/成功/遮挡/失败；最少保留 | 拍照任务与权限：`server/capture_service.py`（Principal/Decision/authorize）、`server/main.py:4198`（`create_camera_task`）、`:4275`（`mark_capture_failed`）；照片接口：`server/main.py:3062`（`POST /photos`）、`:3154`（列表）、`:3306`（取图）、`:3571`（删除）；保留策略：`server/main.py:1931`（`photo_retention_policy`）、`:1955`（`_expire_stale_photos`）；固件拍照：`main/main.c:4780`（`task_handle_camera`） | `python server/test_photos.py`；`python server/test_capture_permission.py`（39 项）；`python server/e2e_live_check.py`；`docs/capture_permission_design.md`；`docs/realtime_photo_capture.md` | ✅ |
| 8 | 视觉推理 → 可理解反馈；高分误判与正常样例对比 | 推理与反馈：`server/main.py:3891`（`analyze_photo`）、`:4007`（`GET /vision/results`）、`:4107`（`POST /vision/results/{id}/feedback`）、`:4320`（`POST /vision/recapture`）、`:4476`（`GET /vision/summary`）；模型口径：`server/main.py:3683`（`vision_policy`，含运行位置与验收说明）；文档：`docs/vision_week8.md`、`docs/vision_model_upgrade_plan.md` | `python server/test_vision.py`（15 项，需 torch）；`python server/e2e_offline_check.py`（本机视觉推理与运行位置）；`docs/vision_week8.md`（模型指标与四类样例口径） | ⚠ 代码与离线模型验证完成；**真机正常样本对照待补**（既有 10 张真机样本全为废片）；推理运行在近端边缘主机（见第 13 周） |
| 9 | 视觉事件触发主动询问；语音/视觉/实体协同；完整任务测试 | 询问：`server/main.py:3816`（`_ask_vision_inquiry`）、`:4371`（`GET /vision/inquiries`）、`:4476`（`/vision/summary`）、`:5511`/`:5594`（事件触发与回应）、`server/agent/tools/events.py:71`（`respond_inquiry`）；固件：`main/main.c:5968`（`inquiry_task` 15 s 轮询）、`:1065`（ASK 优先显示）、`:691`–`:696`（询问状态与按键标志） | `python server/test_vision_inquiry.py`（16 项）；`python server/test_synergy.py`（44 项）；`python server/e2e_full_task.py`（35 项，需 torch）；`docs/vision_week9.md`；`docs/voice_vision_device_synergy.md`；`docs/midterm_full_task_test.md`；`docs/week9_synergy_delivery_summary.md` | ⚠ 协同自测为文字链路 + 真 WAV 打桩识别；板端改动已编译未烧录，**真语音一轮与真机记录待补** |
| 10 | 五态区分；定位/惯性/网络事件；`no_fix` 与「位置未更新」对照；补传按原观测时间解释 | 五态判据：`server/main.py:554`（`_source_state`）、源注册表 `server/main.py:522`（七源 `SOURCE_ORDER`，`position` 阈值/保鲜期 300 s）；时间口径：`server/main.py:301`（`CLOCK_SKEW_TOL_S`）、`:304`（`_observation_clock`）、`:319`（`_observation_time`）、`:324`（`_obs_time_sql`）；观测：`server/main.py:6404`（`POST /observations`）、`:6478`（`GET /sources`）、`:6520`（`GET /observations`）；位置派生：`server/main.py:6292`（`_derive_position_observation`）、`:6329`（`_position_current_ap`）、`:6363`（`_recompute_position_for_bssid`）；AP 登记：`server/main.py:1247`（`ap_locations` 表）、`:6571`/`:6610`/`:6671`（GET/POST/DELETE `/position/ap-locations`）；固件观测：`main/main.c:6501`（`obs_report_network` 带 `bssid`）、`:6588`（`obs_report_task`）；页面：`server/static/app.js:3071`（`renderSources`）、`:3133`（`renderObsHistory`）、`:3244`–`:3374`（位置登记卡片逻辑）、`server/static/index.html:1129`（`#positionCard`） | `python server/test_sources.py`（33 项：五态互斥/同刻判失败/no_fix 保鲜期/network 派生/登记重算/注销/鉴权/时间口径与旧 network 观测不派生位置）；`python server/e2e_ui_check.py`（七卡五态 + 橙色无解 + 位置登记卡片 + 派生行）；`python server/demo_position.py`；`docs/position_source_design.md`；`docs/multi_source_week10.md` | ✅ 服务端/页面/测试完成；⚠ 固件 `bssid` 仅编译验证，需上板实测 RSSI 与真实 AP 登记 |
| 11 | 原始观测 / 派生状态 / 交互决策三层；模型推断与观测明确区分；可解释回复与追问 | 规则集：`server/main.py:635`（`CONTEXT_RULES`，R1–R10）；规则版本：`:610`（ctx-3；ctx-2→ctx-3：R9 模型推断单列、R10 待确认回答短期留档、R3 补传按原观测时间解释）；待确认回答 TTL：`:630`（`CONTEXT_ANSWER_TTL_S` 默认 600 s）、表 `context_answers`（`:1276`）；三层组装：`server/main.py:6774`（`_ctx_raw_evidence` L1，带 `evidence_type`/`time_basis`/`observed_at`）、`:6870`（`_ctx_derived` L2）、`:6892`（`_ctx_decisions` L3）、`:6965`（`_ctx_conflicts`）；模型推断单列：`:6711`（`_vision_inference_text`，`origin=model_inference`、`is_model_inference=True`）；澄清回答：`:7263`（`_ctx_answers`）、`:7289`（`_split_ctx_pending`）；设备上下文：`:7362`（`_device_context`）；接口：`:7417`（`GET /context`）、`:7436`（`POST /context/pending/answer`）、`:7526`（`GET /context/conflicts`）；Agent 位置说明：`server/agent/tools/context.py:19`（`_position_answer`）、`:47`（`QueryContextTool`）；页面：`server/static/app.js:3603`（`answerCtxPending`）、`:3619`（`renderCtxClarified`）、`:3675`（`renderCtxRaw`）；`index.html:1178`–`1201`（提示与待确认回答）、`:1223`–`1238`（已澄清块与原始明细 8 列） | `python server/test_context.py`（21 项：三层对照 + 时间口径 + R8/R9/R10 + 模型推断单列 + 待确认回答 TTL/404/409）；`docs/evidence_context_week11.md`；`python server/e2e_ui_check.py`（254 项：三层表 / 已知事实 / 待确认回答按钮 / 已澄清 / 模型推断徽标 / 原始明细类型与时间口径列 / 冲突与留档） | ✅ |
| 12 | 反馈影响提醒；同一事件重放不重复提醒；配置版本回退 | 偏好与版本：`server/main.py:7929`/`:7963`（`/reminders/prefs`）、`:8002`（`/reminders/versions`）、`:8035`（`/reminders/rollback`）；反馈与对照：`:8088`/`:8326`（`/reminders/feedback`）、`:8360`（`/reminders/compare`）；同一事件（同照片同类型）重放不重复提醒：`server/main.py:3816`（`_ask_vision_inquiry` 未终态去重 + `photo_id` 幂等）；文档：`docs/user_feedback_week12.md`、`docs/weeks9_to_12_work_log.md` | `python server/test_reminders.py`（19 项，含 #5b 同 `photo_id` 同类型重放不重复提醒）；`python server/e2e_ui_check.py`（偏好条 / 四动作 / 版本 diff / 前后对照）；`python server/demo_inquiry.py` | ✅ 接口与页面完成；真实长窗口前后对照数据待补一组实测 |
| 13 | 连接目标端推理与联网服务：运行位置清单、本地/联网能力表、必须本地可用的交互；关闭外网后本地推理与反馈仍运行；仅电脑推理标「近端边缘验证，目标设备验收待补」；至少一条目标端真实推理接入记录 | 运行位置与验收口径：`server/vision/engine.py:191`（`status`，`:235`–`238` `runtime_location`/`runtime_location_cn`/`target_device_inference`/`acceptance_note`）、`server/main.py:3683`（`vision_policy`）、`:3940`（`vision_status`）、`server/voice_asr.py:158`（`status`）、`server/main.py:8957`（`voice_status`）；Agent 实际解析模式：`server/agent/nlu.py:47`（`parse`）/`:112`（`_fallback`）、`server/agent/api.py:350`/`:463`、`server/static/app.js:5298`（`applyActualParserMode`）、`server/static/index.html:628`（`#voiceNluState`）；固件无端侧推理：`main/CMakeLists.txt`（`REQUIRES` 仅 IDF/BSP 组件）；能力表与验收记录：`docs/runtime_capabilities_week13.md`；离线自检：`server/e2e_offline_check.py` | `python server/e2e_offline_check.py`（5 项：静态无外链 / Agent 离线回退 + `fallback_reason` / 视觉运行位置 / 本机 TorchScript 推理 / 本机 Vosk 离线识别）；`python server/test_agent.py`（26 项，实际解析模式与回退原因）；`python server/e2e_ui_check.py`（254 项）；`docs/runtime_capabilities_week13.md` | ⚠ 本地可用性 / 能力表 / 降级标注已完成并做外网不可达隔离验收；**目标端真实推理接入记录待补（需上板）**——如实标「近端边缘验证，目标设备验收待补」，不以模拟输出替代 |

**统计：9 周达标（第 1、2、3、4、5、6、7、11、12 周）；4 周代码 / 本地验证完成但真机或端侧证据待补（第 8、9、10、13 周）。**
其中第 10 周由「缺失」改为「代码/页面/自测完成，仅固件待上板」——见
[`position_source_design.md`](position_source_design.md)；第 13 周的近端本地可用性已验收，
待补的只是**目标端真实推理接入记录**与上板相关项——见
[`runtime_capabilities_week13.md`](runtime_capabilities_week13.md)。

---

## 二、每周证据索引

| 周 | 课表「成果与证据」 | 可出示的文件 / 命令 | 现状 |
|---|---|---|---|
| 1 | 本机/远程部署记录与快速开始 | `README.md`「快速开始」；`docs/vps_full_service_deploy.md`；`start_server.bat`；`run_worker.bat` + `server/remote_worker.py` | ✅ 局域网口径；VPS 迁移步骤已写 |
| 2 | 请求—回执—完成/失败/超时 实测 | `docs/manual_capture_task_acceptance.md`；`python server/test_receive.py` | ✅ |
| 3 | 按键闭环走查记录 | `docs/loop_trigger_callback.md`；`python server/test_events.py`（33 项） | ⚠ 流程完整；双人走查时间线待补 |
| 4 | 歧义/无响应判例 | `python server/test_agent.py`（26 项：澄清/无证据/取消/位置五态判例 + 实际解析模式）；`server/agent/nlu.py`；`server/agent/prompt.py` | ✅ 本轮补充位置/坐标问法与防编造坐标断言；响应带 `parser_mode`/`fallback_reason` |
| 5 | 音频来源与运行位置 | `docs/local_no_key_voice.md`；`docs/voice_assistant_ui.md`；`python server/test_voice.py`（10 项）；`docs/runtime_capabilities_week13.md` | ✅ 同句文字 vs 语音对照见两文档；板端麦克风 + 本机 Vosk 离线链路已验收 |
| 6 | 正常/异常时序与首次反馈耗时 | `server/agent/api.py:151`/`:353`/`:463`；`server/static/app.js:5140`/`:5702`；`python server/test_agent.py` | ⚠ 机制完成；实测耗时表待补 |
| 7 | 采集权限与失败回执 | `docs/capture_permission_design.md`；`docs/realtime_photo_capture.md`；`python server/test_capture_permission.py`；`python server/test_photos.py` | ✅ |
| 8 | 正常 / 低分 / 错误 / 未知 四类对照 | `docs/vision_week8.md`；`python server/test_vision.py`（15 项）；`python server/e2e_offline_check.py`（本机推理与运行位置） | ⚠ **真机正常样本待重拍**（既有样本全废片）；推理为近端边缘主机，非端侧 |
| 9 | 完整任务测试原始记录 | `docs/midterm_full_task_test.md`；`docs/voice_vision_device_synergy.md`；`docs/week9_synergy_delivery_summary.md`；`python server/e2e_full_task.py`；`python server/test_synergy.py`（44 项）；`python server/test_vision_inquiry.py`（16 项） | ⚠ 文字协同 + 打桩识别；真语音一轮与板端 ASK 真机待补 |
| 10 | 时间处理与五态案例 | `docs/position_source_design.md`（五态用例表 + P0/P1 落地记录 + 时间口径）；`docs/multi_source_week10.md`；`python server/test_sources.py`（33 项：含补传按原观测时间、旧 network 观测不派生位置）；`python server/demo_position.py`；`python server/e2e_ui_check.py` | ✅ 服务端/页面；⚠ 固件 `bssid` 待上板 |
| 11 | 三层数据对照与引用链 | `docs/evidence_context_week11.md`（含 ctx-3 增量说明）；`python server/test_context.py`（21 项：R1–R10 / 时间口径 / 模型推断单列 R9 / 待确认回答 R10）；`server/main.py:635`（`CONTEXT_RULES`）；`server/main.py:610`（`ctx-3`） | ✅ |
| 12 | 反馈改变提醒的前后对照 | `docs/user_feedback_week12.md`；`docs/weeks9_to_12_work_log.md`；`python server/test_reminders.py`（19 项，含同 `photo_id` 重放不重复提醒）；`GET /api/v1/reminders/compare`；`server/e2e_ui_check.py` | ⚠ 对照接口与页面完成；真实运行长窗口数据待补一组 |
| 13 | 运行位置清单 / 本地·联网能力表 / 断网验收记录 / 端侧推理接入 | `docs/runtime_capabilities_week13.md`；`python server/e2e_offline_check.py`（5 项）；`python server/test_agent.py`（解析模式）；`server/vision/engine.py:235`–`238`；`server/agent/api.py:350` | ⚠ 本地可用性 / 降级标注 / 能力表已完成；**目标端真实推理接入记录待补** |

---

## 三、待补真机证据（第 8 / 9 / 10 / 13 周，需上板）

本机无法替代的只有「真机采样/烧录/端侧推理」这几项；代码与离线验证都已到位：

| 项 | 要做什么 | 完成判据 | 关联 |
|---|---|---|---|
| 固件编译与烧录 | `build_idf.bat`（`BUILD_EXIT=0`）→ `idf.py -p COM3 flash` | 串口出现 `[obs]` 每 60 s 节拍、`[inquiry]` 15 s 轮询 | 第 9/10/13 周 |
| 第 8 周正常样本对照 | 重拍一组「可用 / 不可用」真机照片并走推理 | 高分误判 / 低分拒识 / 正常清晰四类至少各 1 例入库对照 | 第 8 周 |
| 第 9 周真语音协同 | 按键说话 → 文本任务 → 板端 ASK 显示与按键回应 → 重拍 | 一轮真实语音协同记录（含 `request_id` 时序） | 第 9 周 |
| 第 10 周位置 `bssid` | 烧录带 `bssid` 的固件 → 在当前 AP 下 POST 观测 → 页面「填入当前 AP」登记 → 注销 | `/sources` 位置源在 `no_fix`（橙）↔ `ok`（绿）间切换；记录 RSSI 抖动幅度；`/context` 原始明细 `time_basis` 显示「按原观测时间」 | 第 10 周 |
| 第 13 周目标端推理接入记录 | 端侧部署推理（如 ESP-DL 量化模型）或明确记为未达成 + 原因；至少记录一条真实端侧推理（设备/固件/模型校验和/输入/输出/耗时/复现步骤） | 有真实记录后才可把 `target_device_inference` 改为 `true` 并撤下「近端边缘验证，目标设备验收待补」说明；**不得用近端主机推理或模拟输出充数** | 第 13 周 |
| 第 6 周首反馈耗时 | 真实说一句并记录「本地反馈」与「Agent 完成」两列 | 一条实测耗时记录 | 第 6 周 |

命令参考（ESP-IDF v5.4.3）：

```bash
cmd //c build_idf.bat
idf.py -p COM3 flash
python server/e2e_device_check.py     # 有板时：真机验收
python server/e2e_offline_check.py    # 外网不可达隔离验收（无需真机）
```

---

## 四、本轮新增证据（2026-12-16，`feat/position-five-state`）

| 改动 | 文件:行号 | 对应测试 |
|---|---|---|
| Agent 位置/坐标问法 → `query_context`；按位置源五态如实作答（ok 只报区域名；未尝试/无解/陈旧/失败明说位置不足；绝不生成坐标）；`build_system_prompt` 改 `.replace` 修复真实 LLM 路径模板花括号 `KeyError` | `server/agent/nlu.py:159`/`:173`–`186`；`server/agent/tools/context.py:19`；`server/agent/prompt.py:23`；`:155` | `python server/test_agent.py`（26 项，含 4 例位置问答 + 坐标正则防编造） |
| 位置源 P1：`ap_locations` 表 + 派生 network→position + 登记/注销接口（operator/admin）+ 在线设备立刻重算 | `server/main.py:1247`/`:6292`/`:6329`/`:6363`/`:6571`/`:6610`/`:6671`/`:6404` | `python server/test_sources.py`（33 项） |
| 时间口径（R3）：可信且不超前按原观测时间解释（补传回看当时）、未对时/超前回退服务端接收时刻；原始明细带 `observed_at`/`time_basis`/`time_basis_cn`；旧 network 观测不派生位置 | `server/main.py:301`/`:304`/`:319`/`:324`；`server/static/app.js:3675`；`server/static/index.html:1233`–`1238` | `python server/test_context.py`（21 项，含补传时间口径断言）；`python server/test_sources.py`；`python server/e2e_ui_check.py`（原始明细类型与时间口径列） |
| 模型推断单列（R9）：`vision_results` 作为 `origin=model_inference` / `is_model_inference=true` 证据，与观测明确区分（文本写明「模型推断，不是观测事实，不解释为危险」）；已知事实单列 `inference#vision_results#…` | `server/main.py:6711`（`_vision_inference_text`）、`:635`（`CONTEXT_RULES`）；`server/static/app.js:3675`；`server/static/index.html:1233`–`1238` | `python server/test_context.py`；`python server/e2e_ui_check.py`（模型推断徽标 + 已知事实单列） |
| 待确认回答短期澄清闭环（R10）：`context_answers` 表 + TTL 600 s + `POST /api/v1/context/pending/answer`（未知 404 / 不可回答 409 `NOT_ANSWERABLE`）+ `clarified` 段 + reply「已澄清（用户回答，短期有效）：」；页面待确认区回答按钮、已澄清块与 TTL 展示 | `server/main.py:630`/`:1276`/`:7263`/`:7289`/`:7436`；`server/static/app.js:3603`/`:3619`；`server/static/index.html:1178`–`1201`/`:1223` | `python server/test_context.py`；`python server/e2e_ui_check.py`（回答按钮 → POST → 已澄清块 / reply / pending 移出） |
| 规则版本升 `ctx-3`、R1–R10（原 R1–R8 → 增 R9/R10，R3 补时间口径），旧冲突留档按 `rule_version` 解释 | `server/main.py:610`/`:635` | `python server/test_context.py`；`python server/e2e_ui_check.py`（规则条 R1–R10） |
| 同一照片同类型重放不重复提醒（photo_id 幂等） | `server/main.py:3816`（`_ask_vision_inquiry`） | `python server/test_reminders.py`（19 项，#5b） |
| 第 13 周：Agent 响应标明实际解析模式 `parser_mode` / `parser_model` / `fallback_reason`（chat 与 clarify），页面 `#voiceNluState` 按实际模式显示；视觉运行位置 `runtime_location` / `runtime_location_cn` / `target_device_inference` / `acceptance_note`（`#visionInfo` 展示）；新增离线/本地自检 `e2e_offline_check.py` | `server/agent/nlu.py:47`/`:112`；`server/agent/api.py:350`/`:463`；`server/static/app.js:5298`/`:2786`–`2796`；`server/static/index.html:628`；`server/vision/engine.py:235`–`238`；`server/main.py:3683`/`:3940`；`server/e2e_offline_check.py` | `python server/e2e_offline_check.py`（5 项）；`python server/test_agent.py`（26 项）；`python server/e2e_ui_check.py`（254 项） |
| 固件 `obs_report_network` 多带 `bssid`（不新增扫描/不改节拍） | `main/main.c:6501` | 编译验证；真机记录待补（见第三节） |
| 页面：位置源 AP 登记卡片（当前 AP / 登记 / 注销）；观测流水区分无解/派生；源卡片区分「服务端派生」；上下文待确认回答与已澄清块、模型推断与时间口径列 | `server/static/index.html:1129`/`:1178`–`1238`；`server/static/app.js:3071`/`:3133`/`:3244`–`:3374`/`:3603`–`:3675` | `python server/e2e_ui_check.py`（254 项） |
| 文档对齐：七源五态 / 登记表 / 12 意图口径 / ctx-3 / 第 13 周运行位置与离线验收 / 13 周交付对照 | `README.md`；`PROJECT_STRUCTURE.md`；`docs/position_source_design.md`；`docs/multi_source_week10.md`；`docs/evidence_context_week11.md`；`docs/user_feedback_week12.md`；`docs/runtime_capabilities_week13.md`；本文档；`.github/workflows/ci.yml` | — |
