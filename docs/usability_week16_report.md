# 第 16 周：任务与运行数据检验体验报告

> 生成时间：2027-01-01 16:12　生成脚本：`server/usability_metrics.py`
> 输入：`docs/usability/round2/sessions.csv`（10 行有效记录，2 位匿名参与者）
> 方案与口径：`docs/usability_week16_protocol.md`

## 一、诚实声明（样本状态）

- 本轮数据来自真实同伴测试记录（`docs/usability/round2/sessions.csv`），共 10 行、2 位参与者（P01, P02）。
- 数据来自参与者当场操作与观察者整理（`docs/usability/round2/obs_P*.md`），证据按 `evidence_request_id` 与服务端记录核对；未补造、未复制他人数据。
- 样本量小，只用于改进本界面与流程，**不可外推到总体用户**。

## 二、两轮对比

| 轮次 | 性质 | 参与者 / 样本 | 覆盖 | 关键结果 | 能否算用户指标 |
|---|---|---|---|---|---|
| 第 1 轮（第 9 周基线，`docs/midterm_full_task_test.md`） | **非用户样本**：自动化脚本 e2e_full_task.py + 模拟设备 esp32s3-eye-midterm | n=0 人类参与者 | 12 阶段 / 53 次 HTTP 往返 / 35 项断言 | 断言 35/35 通过；4 项均为测试脚本与契约理解不一致导致（非界面问题），已修正测试口径；耗时：首张照片 4267 ms 冷加载，后续 195 ms / 118 ms；Agent 关键词回退 2063 ms 返回 success | 否（自动化功能验证，仅作工程对照背景） |
| 第 2 轮（第 16 周，本轮） | 同伴测试（真实用户） | 10 行 / 2 位参与者 | 5 个场景（含断网恢复） | 见第三节 | 是（n 小，仅描述） |

说明：第 9 周基线来自 `docs/midterm_full_task_test.md`，是自动化脚本 + 模拟设备，**不是用户样本**，不进入任何用户指标分母。

## 三、第 2 轮指标结果（当前 CSV 实际计算）

| 指标 | 结果（分母 / 比例 / 95% Wilson 区间 / n） |
|---|---|
| 完成率 | 9/10 = 90.0%（95% CI [0.596, 0.982]，n=10） |
| 首次尝试成功率 | 9/10 = 90.0%（95% CI [0.596, 0.982]，n=10） |
| 等待中位数（秒） | 121.00（n=10） |
| 状态理解正确率 | 10/10 = 100.0%（95% CI [0.722, 1.000]，n=10） |
| 误触发 | 0 次；发生率 0/10 = 0.0%（95% CI [0.000, 0.278]，n=10） |
| 恢复成功率（场景 4） | 2/2 = 100.0%（95% CI [0.342, 1.000]，n=2）；场景 4 行数=2 |

分场景：

| 场景 | 行数 | 参与者 | 成功率 | 等待中位数(s) |
|---|---|---|---|---|
| 查看状态 | 2 | P01,P02 | 100.0% | 218.50 |
| 按需采集 | 2 | P01,P02 | 100.0% | 4.00 |
| 拍照并回应询问 | 2 | P01,P02 | 100.0% | 155.50 |
| 断网操作与恢复补传 | 2 | P01,P02 | 50.0% | 275.50 |
| 改提醒偏好并恢复默认 | 2 | P01,P02 | 100.0% | 19.50 |

## 四、指标计算过程

| 指标 | 定义与公式 | 分母 | 95% 区间 |
|---|---|---|---|
| 完成率 | Σ(success=true) / 总行数 | 全部尝试行 | Wilson 区间 |
| 首次尝试成功率 | 每个 (participant_id, scenario) 取 attempt 最小的行，success=true 的行数 / 该组数 | 参与者×场景 | Wilson 区间 |
| 等待中位数 | 所有行 wait_s 排序后的中位数（偶数取中间两数均值） | 全部尝试行 | 描述统计，不给区间 |
| 状态理解正确率 | state_understood=true 的行数 / state_understood∈{true,false} 的行数（na 不计） | 有效判定行 | Wilson 区间 |
| 误触发 | false_trigger=true 的行数，及占全部尝试行的比例 | 全部尝试行 | 计数 + Wilson 区间 |
| 恢复成功率 | 场景「断网操作与恢复补传」中 recovery_success=true 的行数 / 场景 4 中 recovery_success∈{true,false} 的行数 | 场景 4 有效判定行 | Wilson 区间 |

Wilson 95% 区间公式（z=1.959963984540054，n 为该指标分母）：

```
center = (p + z^2/(2n)) / (1 + z^2/n)
half   = z/(1 + z^2/n) * sqrt( p(1-p)/n + z^2/(4n^2) )
low, high = clamp(center - half, 0, 1), clamp(center + half, 0, 1)
```

- 本次运行：读取 `docs/usability/round2/sessions.csv`，校验列/布尔/数值/场景/尝试序号全部通过；逐行统计结果见第三节（JSON 可用 `--json` 获取）。
- 口径备注：本轮 `wait_s` 未用秒表计时，除 P02 场景 1 为估算（原始记录无读取起点时间戳）外，均由页面时间戳差值推算（逐行见 `notes` 列）；`success` / `state_understood` / `false_trigger` / `recovery_success` 按 `docs/usability_week16_protocol.md` 第六节口径由观察者记录。
- 流程偏差与外部条件（如实）：场景 4 的 `offline` 注入为页面故障注入（真闸门，`source=injected`），**非物理断网**；P01 注入由参与者自行点击（协议要求主持人注入）；`esp32s3-eye-0001` 为正式库真设备号（板端固件写死，场景 2/3 需真板领取）；P02 场景 3 测试时本机视觉推理不可用（缺 `torch`），无视觉询问，回应的是「交互上下文」澄清（`success=true` 按「拍照 + 处理页面询问」目标判定）。

## 五、问题—证据—建议表

| 编号 | 问题 | 证据（request_id / 日志 / 测试） | 建议 | 优先级 | 状态 |
|---|---|---|---|---|---|
| E1 | 超时任务后到的上传被误判为实时完成（任务仍停在 submitted，未先做惰性超时） | server/test_faults.py F08 复现；store_upload/_store_photo_row 入库前无 _expire_stale_tasks（faults-f08-*） | 入库 BEGIN IMMEDIATE 后先 _expire_stale_tasks，再判定 late_for_task；已修复并回归 | 高 | 已修复 |
| E2 | 已取消任务的迟到照片会伪造一个「已完成」的拍照会话（capture_sessions 被写入） | server/main.py upload_photo 无条件调用 mark_photo_uploaded；test_faults F08 校验（faults-f08-photo） | late 照片只归档为历史数据，mark_photo_uploaded 传 None；已修复并回归 | 中 | 已修复 |
| E3 | 同伴测试样本 2 位参与者（P01、P02，10 条场景记录，n=2）：只够做描述与排坑，不可外推到总体用户 | docs/usability/round2/sessions.csv（P01 5 行 + P02 5 行）；docs/usability/round2/obs_P01.md、obs_P02.md；脚本对 0 样本仍按契约拒算（exit 3）（P01,P02） | 继续按 protocol 招募更多 ≥18 岁自愿同伴补样（建议累计 n≥3–5），补测后重跑 usability_metrics.py --report | 中 | 已采集 n=2（待扩样） |
| E4 | 断网期间在页面提交按需采集：任务停在「已提交」后「超时」，页面只写「等待板端每 3 s 轮询领取」，未提示设备离线无法下发、恢复后不补执行、任务命令不进 outbox（P01 暴露，12-31 已修复） | P01 场景 4（obs_P01.md）：task 11a19ba5f5944d979f52f2b6156fc70b capture timeout（07:54:21 创建→07:55:21），success=false；修复后 P02 复测（obs_P02.md）：task 5d313501d8ba41f4a3（submit_link=offline/injected，08:25:52→08:26:53 超时），页面示「已提交·设备离线」→「超时·未下发」并说明下发失败/不补执行/观测级补传，success=true（11a19ba5f5944d979f52f2b6156fc70b;5d313501d8ba41f4a3） | 已修复：任务创建时持久化链路快照 submit_link_state/source/at，任务接口返回 dispatch（创建快照 / 当前链路 / never_dispatched / expired_without_dispatch）；页面任务卡按 offline/unknown/online 动态提示，超时区分「超时·未下发」与「超时·已领取未完成」，并明确任务命令不入 outbox、观测级补传不改变任务状态（server/main.py、server/static/app.js、index.html）。P02 复测可读且复述准确 | 高 | 已修复（P02 复测通过） |
| E5 | 断网持久化（注入 1800 s、队列上限 64）下板端自报丢弃 109 条（dropped）；页面已注明该计数为板端自报、服务端无法独立复核 | P01 场景 4：/api/v1/sync/status outbox pending=0 flushed=65 dropped=109 queue_limit=64 spool_available=true；obs_P01.md（ob-0be59597f9e75ae2） | 页面在 outbox 丢弃计数 >0 时给出「容量不足导致丢弃」说明与容量建议；固件 dropped 定义写入文档 | 中 | 待评估 |
| E6 | 首屏遗留上一轮「超时·未下发」红色告警（12-30 07:55 的旧任务），新参与者需自行判断与本轮无关，容易误以为当前操作出错 | P02 场景 2 观察（obs_P02.md）：页面唯一红色提示为 2026-12-30 07:55:21 旧任务超时；task 11a19ba5f5944d979f52f2b6156fc70b（11a19ba5f5944d979f52f2b6156fc70b） | 任务卡/历史表按时间衰减或默认折叠超过 N 小时的旧终态任务，首屏仅突出当前会话或近 1 小时内的异常 | 低 | 待评估 |

> 说明：E1/E2 来自第 15 周确定性故障测试（`server/test_faults.py`，模拟请求）中工程自测暴露并修复的小问题，**不是同伴测试样本**；
> E4/E5 来自 2026-12-30 同伴测试 P01（`docs/usability/round2/obs_P01.md`）真实暴露的页面提示缺口与 outbox 容量口径；E4 已修复并经 2026-12-31 P02 复测通过（`obs_P02.md`）；E6 来自 P02；
> 同伴测试暴露的问题须按观察表与 `sessions.csv` 的 `evidence_request_id` 补入本表，并记录修复前后对照。

## 六、小样本 / 不可外推声明

- 第 16 周目标以建方法与留证为主，同伴测试为自愿成年同伴的小样本便利抽样，**不代表总体用户**。
- 所有比例指标附 n 与 95% Wilson 区间；n 很小时区间很宽，只作改进线索，不作效果定论。
- 不记录真实位置、人脸、健康判断；无板模拟的恢复场景不得计为板端恢复成功。
- 任何未实际完成的项目（如无板、无真实断网）在记录与结论中如实标注「待补」。

## 七、复现命令

```bash
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md
```
