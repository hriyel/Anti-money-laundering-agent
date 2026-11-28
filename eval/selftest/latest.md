# aml-comp 机械自测报告

- 生成时间：2026-11-28T18:37:24
- 提交：`7f38093`
- 闸门：通过；得分（证据层）：100/100
- 耗时：15.3s

| 检查项 | 权重 | 状态 | 证据 |
|---|---|---|---|
| unit_tests | 12 | pass | Ran 92 tests, OK（exit 0） |
| demo_contract | 11 | pass | 1199 笔 / 57 户 / 9 告警（契约 1,199 / 57 / 9） |
| real_queue | 10 | pass | 队列 60 告警 / TP30 FP30 FN0 / P0.500 R1.000 |
| perf_budget | 4 | pass | 端到端 2.25s（预算 ≤30s，指南 T7 目标） |
| caliber_section | 8 | pass | 3.1 口径声明齐全且队列行为 60/30/30/0/0.500/1.000 |
| real_full_scope | 8 | pass | 全量 136 告警 / TP30 FP106 FN0 / R1.000（期望 136/30/106/0） |
| zh_retail | 8 | pass | 89 告警 / TP67 FP22 FN104 / P0.7528 R0.3918 F1 0.5154（合同 89 / 0.7528 / 0.3918 / 0.5154） |
| mutex_constraint | 8 | pass | 四类禁止降分判据均生效，弱规则单条仍可降分 |
| cycle_bonus | 4 | pass | fuse A/B 分差=12（要求恰为常量 12），recompute 对拍=92；负向探针(常量改 11) 被检出→fail |
| scenes_coverage | 8 | pass | 生成 12 类手法：S01,S02,S03,S04,S05,S06,S07,S08,S09,S10,S11,S12 |
| ts_dist | 5 | pass | 窗内相邻间隔 n=607 中位=61.2min（要求 20–80），取值 199 种（要求 >20），ln_sd=0.949，截断原子 8/8000（要求 ≥1）；负向探针(均匀抹平) 被检出→fail |
| skill_copy_sync | 9 | pass | 逐文件一致（忽略 __pycache__，共 13 个文件）；入口 smoke 9 告警（高2/中5/低2），summary 计数一致=True |
| tail_rank_guard | 5 | pass | 候选池 136 户，真可疑 30/30 在池内，末位排名 57（要求 ≤60）；负向探针(末位挪到 61 名) 被检出→fail |

> score_hint 只是事实层闸门：满分不代表方案优秀，只代表数字与契约无误。
