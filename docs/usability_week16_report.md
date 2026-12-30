# 第 16 周：任务与运行数据检验体验报告

> 生成时间：2026-12-30 13:16　生成脚本：`server/usability_metrics.py`
> 输入：`docs/usability/round2/sessions.csv`（0 行有效记录，0 位匿名参与者）
> 方案与口径：`docs/usability_week16_protocol.md`

## 一、诚实声明（样本状态）

- **本轮（第 16 周）尚无真实同伴测试数据**：`docs/usability/round2/sessions.csv` 只有表头、0 条数据行。
- 按协议与脚本契约，**0 样本时不计算任何比率、不生成假指标**；下文第 2 轮各指标均为「n=0（无样本）」。
- 待按 `docs/usability_week16_protocol.md` 完成自愿成年同伴测试后，填入真实记录并重跑：
  `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md`

## 二、两轮对比

| 轮次 | 性质 | 参与者 / 样本 | 覆盖 | 关键结果 | 能否算用户指标 |
|---|---|---|---|---|---|
| 第 1 轮（第 9 周基线，`docs/midterm_full_task_test.md`） | **非用户样本**：自动化脚本 e2e_full_task.py + 模拟设备 esp32s3-eye-midterm | n=0 人类参与者 | 12 阶段 / 53 次 HTTP 往返 / 35 项断言 | 断言 35/35 通过；4 项均为测试脚本与契约理解不一致导致（非界面问题），已修正测试口径；耗时：首张照片 4267 ms 冷加载，后续 195 ms / 118 ms；Agent 关键词回退 2063 ms 返回 success | 否（自动化功能验证，仅作工程对照背景） |
| 第 2 轮（第 16 周，本轮） | 同伴测试（真实用户） | 0 行 / 0 位参与者（**待测**） | 5 个场景方案已定，模板与脚本已就绪 | 未采数据，不计算 | 待测 |

说明：第 9 周基线来自 `docs/midterm_full_task_test.md`，是自动化脚本 + 模拟设备，**不是用户样本**，不进入任何用户指标分母。

## 三、第 2 轮指标结果（当前 CSV 实际计算）

> 当前 `sessions.csv` 仅表头，脚本按契约拒绝计算并提示「0 条真实样本」，以下表格只反映 n=0 的诚实状态：

| 指标 | 结果（分母 / 比例 / 95% Wilson 区间 / n） |
|---|---|
| 完成率 | n=0（无样本） |
| 首次尝试成功率 | n=0（无样本） |
| 等待中位数（秒） | n=0（无样本） |
| 状态理解正确率 | n=0（无样本） |
| 误触发 | 0 次；发生率 n=0（无样本） |
| 恢复成功率（场景 4） | n=0（无样本）；场景 4 行数=0 |

分场景：

| 场景 | 行数 | 参与者 | 成功率 | 等待中位数(s) |
|---|---|---|---|---|
| 查看状态 | 0 | — | 无样本 | — |
| 按需采集 | 0 | — | 无样本 | — |
| 拍照并回应询问 | 0 | — | 无样本 | — |
| 断网操作与恢复补传 | 0 | — | 无样本 | — |
| 改提醒偏好并恢复默认 | 0 | — | 无样本 | — |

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

- 本次运行：`sessions.csv` 校验通过（表头完整、0 数据行）→ 样本数=0 → 不计算、不输出比率。
- 运行脚本输出示例：`ERR 样本数=0：sessions.csv 只有表头，没有真实参与者记录；不计算指标、不生成假数据`（退出码 3；仅 `--report ... --allow-empty` 允许写出本「待测」报告）。

## 五、问题—证据—建议表

| 编号 | 问题 | 证据（request_id / 日志 / 测试） | 建议 | 优先级 | 状态 |
|---|---|---|---|---|---|
| E1 | 超时任务后到的上传被误判为实时完成（任务仍停在 submitted，未先做惰性超时） | server/test_faults.py F08 复现；store_upload/_store_photo_row 入库前无 _expire_stale_tasks（faults-f08-*） | 入库 BEGIN IMMEDIATE 后先 _expire_stale_tasks，再判定 late_for_task；已修复并回归 | 高 | 已修复 |
| E2 | 已取消任务的迟到照片会伪造一个「已完成」的拍照会话（capture_sessions 被写入） | server/main.py upload_photo 无条件调用 mark_photo_uploaded；test_faults F08 校验（faults-f08-photo） | late 照片只归档为历史数据，mark_photo_uploaded 传 None；已修复并回归 | 中 | 已修复 |
| E3 | 同伴测试数据尚未采集：sessions.csv 仅表头，真实指标为 n=0 | docs/usability/round2/sessions.csv 0 数据行；usability_metrics.py 拒绝为 0 样本计算（—） | 按 protocol 完成自愿成年同伴测试后填入真实行并重新运行脚本与 --report | 必修 | 待补（不得补造） |

> 说明：E1/E2 来自第 15 周确定性故障测试（`server/test_faults.py`，模拟请求）中工程自测暴露并修复的小问题，**不是同伴测试样本**；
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
