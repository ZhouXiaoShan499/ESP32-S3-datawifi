# 第 16 周：任务与运行数据检验体验报告

> 生成时间：2026-12-30 16:24　生成脚本：`server/usability_metrics.py`
> 输入：`docs/usability/round2/sessions.csv`（5 行有效记录，1 位匿名参与者）
> 方案与口径：`docs/usability_week16_protocol.md`

## 一、诚实声明（样本状态）

- 本轮数据来自真实同伴测试记录（`docs/usability/round2/sessions.csv`），共 5 行、1 位参与者（P01）。
- 数据来自参与者当场操作与观察者整理（`docs/usability/round2/obs_P*.md`），证据按 `evidence_request_id` 与服务端记录核对；未补造、未复制他人数据。
- 样本量小，只用于改进本界面与流程，**不可外推到总体用户**。

## 二、两轮对比

| 轮次 | 性质 | 参与者 / 样本 | 覆盖 | 关键结果 | 能否算用户指标 |
|---|---|---|---|---|---|
| 第 1 轮（第 9 周基线，`docs/midterm_full_task_test.md`） | **非用户样本**：自动化脚本 e2e_full_task.py + 模拟设备 esp32s3-eye-midterm | n=0 人类参与者 | 12 阶段 / 53 次 HTTP 往返 / 35 项断言 | 断言 35/35 通过；4 项均为测试脚本与契约理解不一致导致（非界面问题），已修正测试口径；耗时：首张照片 4267 ms 冷加载，后续 195 ms / 118 ms；Agent 关键词回退 2063 ms 返回 success | 否（自动化功能验证，仅作工程对照背景） |
| 第 2 轮（第 16 周，本轮） | 同伴测试（真实用户） | 5 行 / 1 位参与者 | 5 个场景（含断网恢复） | 见第三节 | 是（n 小，仅描述） |

说明：第 9 周基线来自 `docs/midterm_full_task_test.md`，是自动化脚本 + 模拟设备，**不是用户样本**，不进入任何用户指标分母。

## 三、第 2 轮指标结果（当前 CSV 实际计算）

| 指标 | 结果（分母 / 比例 / 95% Wilson 区间 / n） |
|---|---|
| 完成率 | 4/5 = 80.0%（95% CI [0.376, 0.964]，n=5） |
| 首次尝试成功率 | 4/5 = 80.0%（95% CI [0.376, 0.964]，n=5） |
| 等待中位数（秒） | 189.00（n=5） |
| 状态理解正确率 | 5/5 = 100.0%（95% CI [0.566, 1.000]，n=5） |
| 误触发 | 0 次；发生率 0/5 = 0.0%（95% CI [0.000, 0.434]，n=5） |
| 恢复成功率（场景 4） | 1/1 = 100.0%（95% CI [0.207, 1.000]，n=1）；场景 4 行数=1 |

分场景：

| 场景 | 行数 | 参与者 | 成功率 | 等待中位数(s) |
|---|---|---|---|---|
| 查看状态 | 1 | P01 | 100.0% | 317.00 |
| 按需采集 | 1 | P01 | 100.0% | 4.00 |
| 拍照并回应询问 | 1 | P01 | 100.0% | 189.00 |
| 断网操作与恢复补传 | 1 | P01 | 0.0% | 356.00 |
| 改提醒偏好并恢复默认 | 1 | P01 | 100.0% | 22.00 |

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
- 口径备注：本轮 `wait_s` 未用秒表计时，由页面时间戳差值推算（逐行见 `notes` 列）；`success` / `state_understood` / `false_trigger` / `recovery_success` 按 `docs/usability_week16_protocol.md` 第六节口径由观察者记录。
- 流程偏差（如实）：场景 4 的 `offline` 注入由参与者在页面上自行点击（协议要求主持人注入）；`esp32s3-eye-0001` 为正式库真设备号（场景 2/3 需真板领取任务，未改用测试设备号）。

## 五、问题—证据—建议表

| 编号 | 问题 | 证据（request_id / 日志 / 测试） | 建议 | 优先级 | 状态 |
|---|---|---|---|---|---|
| E1 | 超时任务后到的上传被误判为实时完成（任务仍停在 submitted，未先做惰性超时） | server/test_faults.py F08 复现；store_upload/_store_photo_row 入库前无 _expire_stale_tasks（faults-f08-*） | 入库 BEGIN IMMEDIATE 后先 _expire_stale_tasks，再判定 late_for_task；已修复并回归 | 高 | 已修复 |
| E2 | 已取消任务的迟到照片会伪造一个「已完成」的拍照会话（capture_sessions 被写入） | server/main.py upload_photo 无条件调用 mark_photo_uploaded；test_faults F08 校验（faults-f08-photo） | late 照片只归档为历史数据，mark_photo_uploaded 传 None；已修复并回归 | 中 | 已修复 |
| E3 | 同伴测试样本仍只有 1 位参与者（P01，5 条场景记录，n=1）：只够做描述与排坑，不可外推到总体用户 | docs/usability/round2/sessions.csv（P01 5 行）；docs/usability/round2/obs_P01.md；脚本对 0 样本仍按契约拒算（exit 3）（P01） | 继续按 protocol 招募第 2 位以上 ≥18 岁自愿同伴补样，补测后重跑 usability_metrics.py --report | 中 | 已采集 n=1（待扩样） |
| E4 | 断网期间在页面提交按需采集：任务停在「已提交」55 s 后「超时」，未提示设备离线导致无法下发、恢复后也不会补执行，也无任务级「已存本地/待补传」口径 | P01 场景 4 观察（docs/usability/round2/obs_P01.md）；task 11a19ba5f5944d979f52f2b6156fc70b capture timeout（07:54:21 创建→07:55:21）；sessions.csv P01「断网操作与恢复补传」success=false（11a19ba5f5944d979f52f2b6156fc70b） | 任务卡在离线时给出明确文案（设备离线/当前无法下发；控制任务恢复后不补执行；板端已产生的观测走 outbox 补传），并区分「等待领取」与「设备不可达」 | 高 | 待修复 |
| E5 | 断网持久化（注入 1800 s、队列上限 64）下板端自报丢弃 109 条（dropped）；页面已注明该计数为板端自报、服务端无法独立复核 | P01 场景 4：/api/v1/sync/status outbox pending=0 flushed=65 dropped=109 queue_limit=64 spool_available=true；obs_P01.md（ob-0be59597f9e75ae2） | 页面在 outbox 丢弃计数 >0 时给出「容量不足导致丢弃」说明与容量建议；固件 dropped 定义写入文档 | 中 | 待评估 |

> 说明：E1/E2 来自第 15 周确定性故障测试（`server/test_faults.py`，模拟请求）中工程自测暴露并修复的小问题，**不是同伴测试样本**；
> E4/E5 来自 2026-12-30 同伴测试 P01（`docs/usability/round2/obs_P01.md`）真实暴露的页面提示缺口与 outbox 容量口径；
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
