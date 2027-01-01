# 第 1–18 周交付对照表

> 对象：`data_capture_sim`（ESP32-S3-EYE 固件 + FastAPI 服务端 + 原生 Web）
> 依据：课程 12 周表 + 第 13 周课表（连接目标端推理与联网服务）+ 第 14–18 周课表（离线补传、联合测试与故障归属、可用性、个人迁移、验收）
> 口径日期：2026-12-30（原冻结 2026-12-21）　分支：`main`（`43fc082`，由 `feature/offline-sync-week14` 及 PR #7/#8/#9/#10 squash 合并）
> 部署口径：**局域网本机服务端可独立复现；同时已部署远程 VPS（`vps_upload/` 已忽略不入库，视觉/语音推理经本机 `remote_worker.py` 代跑）**。迁移与部署步骤见
> [`vps_full_service_deploy.md`](vps_full_service_deploy.md)。
> 合并验收报告：[`docs/acceptance_week18/README.md`](acceptance_week18/README.md)　版本冻结：[`docs/release_candidate.md`](release_candidate.md)　参考环境：[`reference_env.md`](../reference_env.md)
> 本文档是答辩时的目录页：一行一周，四列可点击证据；行号以当前分支为准，代码变了以符号名为准。

---

## 一、主表（课表要求 / 实现位置 / 验收证据 / 状态）

| 周 | 课表要求 | 实现位置（文件:行号） | 验收证据（命令或文件） | 状态 |
|---|---|---|---|---|
| 1 | 采集—存储—Web；部署到远程空间 | 上传与入库：`server/main.py:2983`（`POST /api/v1/upload`）、表 `uploads`/`samples`（`server/main.py:976`/`999`）；查询：`server/main.py:8189`（`GET /api/v1/uploads`）；Web 挂载：`server/main.py:643`（`/ui`）；页面：`server/static/index.html`、`server/static/app.js`；启动脚本：`start_server.bat`；部署文档：`docs/vps_full_service_deploy.md`、`README.md`「快速开始」 | `python server/test_receive.py`；`python server/e2e_server_check.py`；`README.md` 快速开始（局域网访问 `http://<本机IP>:8000/ui/`） | ✅ 局域网与远程 VPS 均已部署可复现（`vps_upload/` 不入库，凭据隔离） |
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

| 14 | 断网时明确告知；恢复后正确补传（幂等 + 原观测时间 + 补传延迟）；故障注入可控 | 固件：`main/outbox.c`/`.h`（SPIFFS/SD FIFO、`b%08u.part→.msg`、64 条/512 KB）、`main/main.c`（入队、`uploader_task` 补传与同步报告、LCD `NET:-- / OUT:N / LOOP:QUEUED`）；服务端：`server/main.py`（`_backfill_meta` / `_observation_clock` / `_obs_time_sql`、`msg_id` 幂等 `(device_id,msg_id)`、`POST /api/v1/sync/report`、`GET /api/v1/sync/status`、`/sync/policy`、`/sync/inject` POST/DELETE、`/trace`、`/versions`）；页面：`server/static/index.html` `#panel-sync`、`server/static/app.js`（第 12 分区「离线与补传」） | `python server/test_sync.py`（11 项）；`python server/demo_sync.py`（无板演示，`source=injected`）；`python server/e2e_ui_check.py`（289 项，含离线与补传分区）；`docs/offline_sync_week14.md`；`docs/acceptance_week18/run_local_ref_20261221-111357.md`（D1–D10） | ✅ 服务端 / 页面 / 模拟板端 HTTP；⚠ 板端 LCD 与 SPIFFS/SD outbox 真机待补 |
| 15 | 重复、迟到、过期任务联调；故障归属到 firmware / server / web；确定性修复与自测；版本冻结 | 服务端：`server/main.py`（`TASK_TERMINAL_STATES`、`POST /api/v1/tasks/{rid}/cancel`、`store_upload`/`_store_photo_row` 惰性过期后判终态迟到留档 `late_for_task=1`、`applied` 可信 `applied_at_ms ≤ expires_at` 才 `late_receipt` 否则 410 审计 `task_receipts`、`newer` 检查、事件终态不可变）；固件：`main/main.c`（领取时 `expires_at` 校验 → `fail(error=expired_locally)`、控制任务不入 outbox、同步报告带 `fw_version/fw_build/spool_available`）；文档：`docs/joint_test_week15.md`、`docs/manual_capture_task.md` §8.2 口径更新 | `python server/test_faults.py`（F01–F14 全通过，固定时钟无随机）；`python server/test_reminders.py`（19 项，#5b 同照片重放不重复提醒）；`python server/test_sync.py`；`docs/joint_test_week15.md`（真实暴露并修复 2 个服务端缺陷 + 3 处测试口径修正） | ✅ 服务端代码 / 确定性自测；⚠ 固件 `expired_locally`、控制任务不入 outbox、真实 `applied_at_ms` 上板待补 |
| 16 | 任务与运行数据检验体验：协议、匿名口径、两轮对比、指标（n 与 Wilson 区间）、不补造样本 | 文档与数据：`docs/usability_week16_protocol.md`（5 场景 / 同伴测试口径 / 同意书 / 匿名编号）、`docs/usability/round2/sessions.csv`（P01+P02 共 10 行 / 2 位参与者，n=2）、`docs/usability/round2/obs_P01.md`、`docs/usability/round2/obs_P02.md`、`docs/usability/round2/observation_template.md`；脚本：`server/usability_metrics.py`（校验、Wilson 区间、0 样本拒绝计算、`--report` 生成报告）；报告：`docs/usability_week16_report.md`；E4 修复：`server/main.py`（任务创建链路快照 + dispatch 字段）、`server/static/app.js`（动态任务提示） | `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json`；`python server/test_sync.py`（E4：离线创建、未下发超时、恢复后证据保留）；`python server/e2e_ui_check.py`（E4 页面提示）；第 9 周基线明确标非用户样本 | ✅ 协议 / 模板 / 工具就绪；2026-12-30/31 两位真实同伴 P01/P02 各完成 5 场景（**n=2**，小样本不外推）；E4 已修复并经 P02 复测；E5 容量说明、E6 旧任务告警残留待评估 |
| 17 | 个人项目迁移：抽离与框架无关的判据；替换输入场景（CSV 回放）；输入/状态/输出/失败处理说明与修改前后对照 | `personal_migration/sensor_evidence.py`（五态判据、原观测时间口径、`msg_id` 幂等 / 补传 / 迟到标记）、`personal_migration/replay_csv.py`、`personal_migration/sample_stream.csv`（12 行）、`personal_migration/test_module.py`；说明：`docs/personal_explanation_week17.md`（含 F08 真实修复 diff 与前后对照） | `python personal_migration/test_module.py`（61 项断言，纯标准库，不依赖 FastAPI / SQLite）；`python personal_migration/replay_csv.py --csv personal_migration/sample_stream.csv` | ✅ 可独立运行与回归 |
| 18 | 现场验收：一条正常任务 + 一条异常恢复；核对版本、运行位置与数据来源；合并第 1–17 周证据；参考环境补验登记 | 脚本：`server/e2e_acceptance.py`（28 项核对，写运行记录）；合并报告：`docs/acceptance_week18/README.md`；运行记录：`docs/acceptance_week18/run_local_ref_20261221-111357.md`；版本冻结：`docs/release_candidate.md`；参考环境：`reference_env.md`（能替代/不能替代 + 补验登记表） | `python server/e2e_acceptance.py --base http://127.0.0.1:8766 --device esp32s3-eye-accept --label local_ref`（27 PASS / 0 FAIL / 1 INFO：板端固件自报待上板）；`docs/acceptance_week18/README.md` | ✅ 参考环境 + **VPS 现场验收**（`docs/acceptance_week18/run_site_run_20261230-142832.md`：28 PASS / 0 FAIL / 0 INFO，A5 真板自报 `week18-rc1`；C/D 仍为脚本模拟板端 HTTP + 服务端注入）；⚠ 物理拔网线 / 板端 LCD·outbox 观测待补 |

**统计（第 1–18 周）：** 第 1–13 周：9 周达标（第 1、2、3、4、5、6、7、11、12 周）；4 周代码 / 本地验证完成但真机或端侧证据待补（第 8、9、10、13 周）。
第 14–18 周：第 14、15、17、18 周代码 / 自测 / 参考环境完成（第 14、15、18 周的真机上板项待现场）；第 16 周协议 / 模板 / 工具就绪并完成两位真实同伴测试（P01/P02，**n=2**，小样本不外推）。
其中第 10 周由「缺失」改为「代码/页面/自测完成，仅固件待上板」——见
[`position_source_design.md`](position_source_design.md)；第 13 周的近端本地可用性已验收，
待补的只是**目标端真实推理接入记录**与上板相关项——见
[`runtime_capabilities_week13.md`](runtime_capabilities_week13.md)。
合并证据与未完成能力清单见 [`docs/acceptance_week18/README.md`](acceptance_week18/README.md)，
外部条件补验登记见 [`reference_env.md`](../reference_env.md)。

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
| 14 | 断网告知依据 / 补传原观测时间与延迟 / 幂等与追溯 | `docs/offline_sync_week14.md`；`python server/test_sync.py`（11 项）；`python server/demo_sync.py`；`python server/e2e_ui_check.py`（离线与补传分区）；`docs/acceptance_week18/run_local_ref_20261221-111357.md` | ✅ 服务端 / 页面 / 模拟板端 HTTP；⚠ 板端 LCD、SPIFFS/SD outbox 真机待补 |
| 15 | 确定性故障用例表（case_id / 注入 / 期望 / 实际 / 故障环节 / 负责方）+ 版本冻结 | `docs/joint_test_week15.md`；`python server/test_faults.py`（14/14）；`python server/test_reminders.py`（19 项）；`GET /api/v1/versions` | ✅ 服务端代码与确定性自测；⚠ 固件过期领取 / 控制任务不入 outbox / 真实 `applied_at_ms` 上板待补 |
| 16 | 协议 / 观察模板 / 两轮对比 / 指标计算过程 / 问题—证据—建议 / 小样本声明 | `docs/usability_week16_protocol.md`；`docs/usability/round2/`（`sessions.csv` P01/P02 共 10 行、`obs_P01.md`、`obs_P02.md`）；`server/usability_metrics.py`；`docs/usability_week16_report.md` | ✅ 工具与报告已就绪；真实同伴 P01/P02 各完成 5 场景（n=2，小样本不外推）；E4 已修复并经 P02 复测；E5 / E6 待评估 |
| 17 | 独立模块 + CSV 回放 + 输入/状态/输出/失败处理 + 修改前后对照 | `docs/personal_explanation_week17.md`；`personal_migration/sensor_evidence.py`；`replay_csv.py`；`sample_stream.csv`；`test_module.py`（61 项） | ✅ 纯标准库独立运行 |
| 18 | 现场验收脚本与运行记录 / 版本与运行位置核对 / 合并报告 / 参考环境补验登记 | `server/e2e_acceptance.py`；`docs/acceptance_week18/README.md`；`docs/acceptance_week18/run_local_ref_20261221-111357.md`（27 PASS / 0 FAIL / 1 INFO）；`docs/release_candidate.md`；`reference_env.md` | ✅ 参考环境；⚠ 真机现场（`site_run`）待补 |

---

## 三、待补真机 / 现场证据（第 8 / 9 / 10 / 13 / 14 / 15 / 16 / 18 周）

本机无法替代的只有「真机采样/烧录/端侧推理/物理断网/真实用户」这几项；代码与离线验证都已到位：

| 项 | 要做什么 | 完成判据 | 关联 |
|---|---|---|---|
| 固件编译与烧录 | `build_idf.bat`（`BUILD_EXIT=0`）→ `idf.py -p COMx flash` | 串口出现 `[obs]` 每 60 s 节拍、`[inquiry]` 15 s 轮询 | 第 9/10/13 周 |
| 第 8 周正常样本对照 | 重拍一组「可用 / 不可用」真机照片并走推理 | 高分误判 / 低分拒识 / 正常清晰四类至少各 1 例入库对照 | 第 8 周 |
| 第 9 周真语音协同 | 按键说话 → 文本任务 → 板端 ASK 显示与按键回应 → 重拍 | 一轮真实语音协同记录（含 `request_id` 时序） | 第 9 周 |
| 第 10 周位置 `bssid` | 烧录带 `bssid` 的固件 → 在当前 AP 下 POST 观测 → 页面「填入当前 AP」登记 → 注销 | `/sources` 位置源在 `no_fix`（橙）↔ `ok`（绿）间切换；记录 RSSI 抖动幅度；`/context` 原始明细 `time_basis` 显示「按原观测时间」 | 第 10 周 |
| 第 13 周目标端推理接入记录 | 端侧部署推理（如 ESP-DL 量化模型）或明确记为未达成 + 原因；至少记录一条真实端侧推理（设备/固件/模型校验和/输入/输出/耗时/复现步骤） | 有真实记录后才可把 `target_device_inference` 改为 `true` 并撤下「近端边缘验证，目标设备验收待补」说明；**不得用近端主机推理或模拟输出充数** | 第 13 周 |
| 第 6 周首反馈耗时 | 真实说一句并记录「本地反馈」与「Agent 完成」两列 | 一条实测耗时记录 | 第 6 周 |
| 第 14/15/18 周真机离线补传与 outbox | 烧录 `week18-rc1` → 注入 `offline` 或**物理拔网线** → 板端 LCD `NET:--`/`OUT:N`、闭环 `LOOP:QUEUED`、串口 `[outbox] enqueue` → 恢复 → `[outbox] flush … -> OK`、`[sync] report event=flush` → 页面「离线与补传」流水标「补传」且原观测时间/补传时间正确 | **已部分完成**（2026-12-30）：VPS 现场已跑 `site_run`（`run_site_run_20261230-142832.md`，28 PASS），A5 真板自报 `week18-rc1` PASS；**余下**：物理拔网线 / 板端 LCD `NET:-- / OUT:N`、串口 `[outbox] enqueue/flush`、断电恢复现场观测 | 第 14/15/18 周 |
| 第 15 周固件过期与控制任务 | 离线时下发 pause 并超过 `expires_at` → 串口 `expired_locally` 且服务端审计 `fail(expired_locally)`；断网时下发 pause → outbox 文件数不增 | `docs/joint_test_week15.md` §6 #1 判据 | 第 15 周 |
| 物理拔网线 | 现场真拔网线 / 路由器断网再恢复 | 板端 `NET:--` → 重连首轮 `[outbox] flush … -> OK` 日志 + 页面补传记录 | 第 14/15 周 |
| 第 16 周真实同伴测试 | 按 `docs/usability_week16_protocol.md` 招募 ≥18 岁自愿同伴完成 5 场景 | **已部分完成**（2026-12-30/31）：P01、P02 本人操作 5 场景（真板 `esp32s3-eye-0001` + 学校 VPS），`sessions.csv` 10 行、报告重算 n=2（完成率 9/10、状态理解 10/10、误触发 0/10、恢复 2/2）；**余下**：样本仅 2 人，建议继续扩样 | 第 16 周 |

命令参考（ESP-IDF v5.4.4）：

```bash
cmd //c build_idf.bat
idf.py -p COMx flash
python server/e2e_device_check.py     # 有板时：真机验收
python server/e2e_offline_check.py    # 外网不可达隔离验收（无需真机）
python server/e2e_acceptance.py --base http://<服务端IP>:8000 --device <真机 device_id> --label site_run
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

---

## 五、第 14–18 周新增证据（2026-12-21，已 squash 合并至 `main`）

代码提交：`3933c89311c0509757955d95b7f8dc5e2ab0b395`；版本冻结与完整自测清单见
[`release_candidate.md`](release_candidate.md)，合并验收报告见
[`acceptance_week18/README.md`](acceptance_week18/README.md)。

| 改动 | 文件 | 对应测试 / 证据 |
|---|---|---|
| 固件 outbox：SPIFFS/SD FIFO、`b%08u.part→.msg`、64 条 / 512 KB 上限、计数 `meta.txt`、入队时机（upload/photo/observation/event 带幂等键）、`uploader_task` 补传与同步报告、LCD `NET:-- / OUT:N / LOOP:QUEUED` | `main/outbox.c`、`main/outbox.h`、`main/main.c`、`main/CMakeLists.txt`、`partitions.csv`（`spool` 分区） | `build_idf.bat` `BUILD_EXIT=0`；真机待补（§三） |
| 第 14 周服务端：`msg_id` 幂等（uploads / photos / observations / voice_notes / sync_reports）、补传元数据（原观测时间 / 补传延迟 / `backfilled` / `late_for_task`）、`/sync/report` `/sync/status` `/sync/policy` `/sync/inject` `/trace` `/versions`、故障注入真闸门与仅展示区分 | `server/main.py` | `python server/test_sync.py`（12 项，含 E4 任务下发证据）；`python server/demo_sync.py`（8/8 步）；`e2e_ui_check.py`（304 项，含 E4 提示与第 12 分区）；`docs/offline_sync_week14.md` |
| 第 15 周服务端：任务终态（`completed/failed/timeout/cancelled`）、`POST /api/v1/tasks/{rid}/cancel`、迟到上传/照片历史留档 `late_for_task=1` 不回改任务、`applied` 可信 `applied_at_ms ≤ expires_at` 才 `late_receipt` 否则 `410 TASK_EXPIRED/TASK_CANCELLED` 审计（`task_receipts`）、`newer` 检查、事件幂等与终态不可变、同照片同类型重放不重复提醒（#5b 断言加固） | `server/main.py`、`main/main.c`（`expires_at` 本地过期、控制任务不入 outbox、同步报告带 `fw_version/fw_build/spool_available`）、`server/agent/tools/base.py` | `python server/test_faults.py`（F01–F14 全通过）；`python server/test_reminders.py`（19 项）；`docs/joint_test_week15.md` |
| 第 14–15 周页面：第 12 分区「离线与补传」（链路卡依据、outbox 水位、消息流水补传延迟、故障注入模式 `[真闸门]/[仅展示]`、追溯、策略表）；12 分区无头验收 | `server/static/index.html`、`server/static/app.js` | `python server/e2e_ui_check.py`（`ALL 304 UI E2E CHECKS PASSED`） |
| 照片画廊分页：默认显示最近 12 张，点「加载更多」每次 +12 向前翻看更早照片（最多 200 条，与接口上限一致）；接口 `GET /api/v1/photos` 新增 `offset` 参数与 `has_more` / `offset` 返回（非法 `offset` 返回 400 `INVALID`） | `server/main.py`（`list_photos`）、`server/static/index.html`（`#photoMore`）、`server/static/app.js`（`refreshGallery` / `galleryShown`） | `python server/test_photos.py`（offset 分页 / has_more / 倒序 / 400）；`python server/e2e_ui_check.py`（首屏 12 张 +「加载更多」按钮计数）；浏览器实测 12 → 24 → 30 张 |
| 第 16 周：可用性协议、CSV 模板、观察模板、指标脚本（校验 + Wilson 区间 + 0 样本拒绝计算）、真实同伴 P01/P02 记录与 n=2 报告；E4 任务提示修复与 P02 复测 | `docs/usability_week16_protocol.md`、`docs/usability/round2/sessions.csv`、`obs_P01.md`、`obs_P02.md`、`server/usability_metrics.py`、`docs/usability_week16_report.md`、`server/main.py`、`server/static/app.js`、`server/static/index.html` | `python server/usability_metrics.py --report docs/usability_week16_report.md`；`python server/test_sync.py`；`python server/e2e_ui_check.py` |
| 第 17 周：个人迁移模块（五态 + 原观测时间 + `msg_id` 幂等 / 补传 / 迟到标记）、CSV 回放场景、独立自测、说明与 F08 小修改前后对照 | `personal_migration/sensor_evidence.py`、`replay_csv.py`、`sample_stream.csv`、`test_module.py`、`docs/personal_explanation_week17.md` | `python personal_migration/test_module.py`（61 项断言，无 FastAPI / SQLite 依赖） |
| 第 18 周：验收脚本（版本 A1–A5 / 运行位置 B1–B3 / 正常任务 C1–C7 / 异常恢复 D1–D10，写运行记录）、参考环境补验登记、发布候选冻结 | `server/e2e_acceptance.py`、`docs/acceptance_week18/README.md`、`docs/acceptance_week18/run_local_ref_20261221-111357.md`、`docs/release_candidate.md`、`reference_env.md` | `python server/e2e_acceptance.py --base http://127.0.0.1:8766 --label local_ref`（27 PASS / 0 FAIL / 1 INFO）；真机 `--label site_run` 待现场 |
| 旧文档口径对齐：迟到回执决策更新；第 14 周遗留「迟到复活超时任务」关闭 | `docs/manual_capture_task.md` §8.2、`docs/offline_sync_week14.md` §6、`docs/joint_test_week15.md` §5.3 | `test_faults.py` F08 / F04–F07 |
| 凭据与提交边界 | `check_secrets.py`；`vps_upload/` 未提交 | `python check_secrets.py` 干净 |

---

## 六、2026-12-30 现场验收与 VPS 部署对齐

| 项 | 内容 | 证据 |
|---|---|---|
| 固件重编并烧录 COM3 | 本机 ESP-IDF 仅存 v5.4.3（5.4.4 已不存在）；移走旧 `build/` 后全量重编 `BUILD_EXIT=0`（1,600,320 B，SHA-256 `fa5512f6…`，含 `week18-rc1` 串），`flash_idf.bat COM3` → `FLASH_EXIT=0`、`Hash of data verified`；上电后 `[upload] OK … http=201` 持续、`[sync] report … http=201`、`[outbox] … flushed=2` | `build_log.txt`、`flash_log.txt`、串口抓取（2026-12-30 13:50） |
| VPS 部署当前服务端 | 远端原为 12-21 旧版（`/sync/report` 404、`/versions` 不存在）；同步 `main.py`（510,096 B）、`capture_service.py`、`voice_asr.py`、`agent/`、`vision/`、`labels.json`、`static/app.js` 并重启；28 个 `/api/v1` GET 全 200 | `docs/vps_full_service_deploy.md` §10 |
| 资源哈希与仓库对齐（第 18 周 A4 口径不打折） | ① `vision-mnv3-v1.2.0.ts.pt`（3.7 MB）随包部署到 VPS `models/vision/`；② VPS `static/index.html` 恢复为与本地**逐字节一致**，子路径适配改由 `vps_upload/app/server.py` 启动器**响应期注入**（fetch 前缀包装 + 页脚相对链接），`/api/v1/versions` 报出的 SHA-256 与仓库一致 | `GET /api/v1/versions` 四项 `match_local=True`；`/ui/` 响应与本地页面仅差注入段（30 行 diff） |
| 验收脚本支持 Basic | `server/e2e_acceptance.py` 新增 `--basic USER:PASS`（nginx 全路径 Basic）；命令行记录与运行记录里**剔除口令** | `server/e2e_acceptance.py`；`docs/acceptance_week18/run_site_run_20261230-142832.md` |
| 现场验收运行记录 | `--base http://123.58.43.162/groups/zhouxiaoshan --device esp32s3-eye-accept --label site_run` → **28 PASS / 0 FAIL / 0 INFO**；A5 由真板 `esp32s3-eye-0001` 自报 `week18-rc1`（`fw_build=Dec 30 2026 13:47:08`） | [`docs/acceptance_week18/run_site_run_20261230-142832.md`](acceptance_week18/run_site_run_20261230-142832.md) |
| 第 16 周真实同伴测试 P01（n=1） | 自愿成年同伴本人在浏览器操作 5 场景（2026-12-30 15:34–16:09；真板 `esp32s3-eye-0001` + 学校 VPS）；`sessions.csv` 5 行（完成 4/5、首次 4/5、状态理解 5/5、误触发 0/5、恢复 1/1、等待中位数 189 s；wait_s 为页面时间戳推算）、`obs_P01.md`；证据与 VPS 记录逐条核对 | `docs/usability/round2/sessions.csv`、`docs/usability/round2/obs_P01.md`、`docs/usability_week16_report.md` |
| 第 16 周真实同伴测试 P02（n=2）+ E4 复测 | 自愿成年同伴本人操作 5 场景（2026-12-31 16:20–16:29；真板 + 学校 VPS，VPS 已部署 E4 修复版）；`sessions.csv` 追加 P02 5 行、`obs_P02.md`；报告重算 n=2（完成率 9/10、状态理解 10/10、误触发 0/10、恢复 2/2、等待中位数 121 s）；E4 修复后断网任务提示可读、P02 场景4 success=true；新观察 E6 | `docs/usability/round2/sessions.csv`、`docs/usability/round2/obs_P02.md`、`docs/usability_week16_report.md` |
| 仍未做（如实） | 物理拔网线 / 板端 LCD·outbox 落盘 / 断电恢复 / 第 15 周 `expired_locally`·真实 `applied_at_ms` 上板观测；第 16 周同伴测试 2 位（n=2，建议继续扩样）；E5 页面容量说明、E6 旧任务告警残留待评估；P02 场景3 视觉服务不可用（worker 未运行）待环境补验 | 见 §三；`reference_env.md` §3 |

---

## 七、2027-01-01 联网恢复、时钟与时间戳补修（第 14 周口径）

| 项 | 内容 | 证据 |
|---|---|---|
| 板子无数据的根因：WiFi SSID 仍是旧热点 | 串口 `Connecting to WiFi: 431` → `reason=201 NO_AP_FOUND`，现场路由器已换成 `HUAWEI-R1CRG4`；数据全进 SD outbox（`dropped` 持续增长）。把当前 WiFi 凭据写入本机 `sdkconfig`（已 gitignore，不打印口令） | 串口抓取（17:4x）；`docs/offline_sync_week14.md` §3 |
| 重烧后积压补传 | `BUILD_EXIT=0`（1,600,336 B，`fw_build=Jan  1 2027 17:39:45`）→ `flash_idf.bat COM3` `FLASH_EXIT=0`；上电 `Got IP 192.168.3.50`、outbox `pending 55 → 0`、`flushed 129 → 184`、`dropped=5768`、`[upload] OK … http=201` 每 1 s 稳定；VPS `/sync/status=online(device_reported)` | `serial` 抓取（17:41）；`GET /api/v1/sync/status` |
| 发现「实时上传全被标补传」 | 复位后 RTC 带回偏慢纪元（96 s）且 SNTP 任务用「epoch 有效」冒充已同步而跳过对时；采样时间戳按 `锚点+序号×10 ms` 合成，4 h 累计落后 23.5 s（> `BACKFILL_FLAG_S=15 s`）→ 每条实时上传 `backfilled=true / backfill_s≈23.5 s`（复位后 96 s） | `GET /api/v1/uploads`；`docs/clock_sync_fix_work_log.md` §1–2 |
| 固件时钟补修（`main/main.c`） | `s_sntp_sync_count` 收紧「已同步」；`sntp_set_sync_interval(10 min)` + 3 周期失联强制重发；首次请求不白等 10 s；样本 `ts` 改「单调钟→墙钟」映射（`clock_map_rebase_locked`，对时/新会话重锚，批次边界切换）；串口 `[clock] …`、`SNTP … sync#=n` | `docs/clock_sync_fix_work_log.md` §3；`main/main.c` |
| 重编重烧与实测 | `BUILD_EXIT=0`（1,601,168 B，SHA-256 `cb16b48b…`，`fw_build=Jan  1 2027 22:19:07`）→ `FLASH_EXIT=0`、`Hash of data verified`；串口 `[clock] time base re-anchored … shift=+94541 ms (SNTP syncs=1)` → 上传 `ts` 立即对齐；VPS 最新批次 `ts 14:21:23 / recv 14:21:24`（差 1.2 s）、`time_basis=device`、`backfilled=false`；时钟观测对时前 `ok=False`、对时后 `ok=True`；outbox `pending=0` | `serial_clockfix.bin`；`GET /api/v1/uploads`、`/api/v1/sync/status`、`/api/v1/observations?source=clock`（22:19–22:22 北京） |
| 周期重对复核（10 min） | 串口常驻抓取（`dtr=False/rts=False` 先设后 open，未触发复位）：22:40:56 `SNTP time synchronized: … sync#=4`、`[clock] time base re-anchored: epoch=1798814457188 ms shift=+8 ms (SNTP syncs=4)`；10 min 漂移 8 ms；VPS 22:42 最新批次 `received_at − ts_ms ≈ 1.19 s`、`backfilled=false` | `serial_resync.log`（临时抓取，结论已入 `docs/clock_sync_fix_work_log.md` §5）；`GET /api/v1/health`（22:42 北京） |
| 仍未做（如实） | 物理断网（关 WiFi）现场验收：LCD `NET:-- / OUT:N`、串口 `[outbox] enqueue/flush`、恢复后页面「补传」与原观测时间；第 10 周位置登记（新 AP `HUAWEI-R1CRG4` 尚未登记，`position` 源 `ok=False`） | `docs/offline_sync_week14.md` §5；§三 |
