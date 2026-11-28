# aml-comp 机械自测报告

- 生成时间：2026-11-28T12:25:08
- 提交：`665e67b`
- 闸门：通过；得分（证据层）：100/100
- 耗时：12.9s

| 检查项 | 权重 | 状态 | 证据 |
|---|---|---|---|
| unit_tests | 15 | pass | Ran 92 tests, OK（exit 0） |
| demo_contract | 12 | pass | 1199 笔 / 57 户 / 9 告警（契约 1,199 / 57 / 9） |
| real_queue | 13 | pass | 队列 60 告警 / TP30 FP30 FN0 / P0.500 R1.000 |
| perf_budget | 5 | pass | 端到端 2.25s（预算 ≤30s，指南 T7 目标） |
| caliber_section | 10 | pass | 3.1 口径声明齐全且队列行为 60/30/30/0/0.500/1.000 |
| real_full_scope | 10 | pass | 全量 136 告警 / TP30 FP106 FN0 / R1.000（期望 136/30/106/0） |
| zh_retail | 10 | pass | 89 告警 / TP67 FP22 FN104 / P0.7528 R0.3918 F1 0.5154（合同 89 / 0.7528 / 0.3918 / 0.5154） |
| mutex_constraint | 10 | pass | 四类禁止降分判据均生效，弱规则单条仍可降分 |
| cycle_bonus | 5 | pass | 加成常量 12，fuse 使用=True，recompute 同步=True |
| scenes_coverage | 10 | pass | 生成 12 类手法：S01,S02,S03,S04,S05,S06,S07,S08,S09,S10,S11,S12 |

> score_hint 只是事实层闸门：满分不代表方案优秀，只代表数字与契约无误。
