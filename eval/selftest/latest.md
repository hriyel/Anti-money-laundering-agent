# aml-comp 机械自测报告

- 生成时间：2026-11-30T11:59:08
- 提交：`de05555`
- 闸门：通过；得分（证据层）：100/100
- 耗时：15.6s
- 检查通过数：13/13
- skip 数：0（检查级 0 + 单元测试级 0）
- 指标断言实际执行数：7/7

| 检查项 | 权重 | 状态 | 证据 |
|---|---|---|---|
| unit_tests | 12 | pass | Ran 122 tests, OK（exit 0） |
| demo_contract | 11 | pass | 1199 笔 / 57 户 / 9 告警（契约 1,199 / 57 / 9） |
| real_queue | 10 | pass | 队列 60 告警 / TP30 FP30 FN0 / P0.500 R1.000 |
| perf_budget | 4 | pass | 端到端 2.18s（预算 ≤30s，指南 T7 目标） |
| caliber_section | 8 | pass | 3.1 口径声明齐全且队列行为 60/30/30/0/0.500/1.000 |
| real_full_scope | 8 | pass | 全量 140 告警 / TP30 FP110 FN0 / R1.000（期望 140/30/110/0） |
| zh_retail | 8 | pass | 192 告警 / TP170 FP22 FN1 / P0.8854 R0.9942 F1 0.9366（合同 192 / 0.8854 / 0.9942 / 0.9366） |
| mutex_constraint | 8 | pass | 四类禁止降分判据均生效，弱规则单条仍可降分 |
| cycle_bonus | 4 | pass | fuse A/B 分差=12（要求恰为常量 12），recompute 对拍=92；负向探针(常量改 11) 被检出→fail |
| scenes_coverage | 8 | pass | 生成 12 类手法：S01,S02,S03,S04,S05,S06,S07,S08,S09,S10,S11,S12 |
| ts_dist | 5 | pass | 5 seed 中位 60.0–61.2min（带 50–70），ln_sd 0.899–0.974（带 0.8–1.1），窗内 n≥443、取值 >20、截断原子 8/8000（要求 ≥1）；负向探针(均匀抹平) 被检出→fail |
| skill_copy_sync | 9 | pass | 逐文件一致（忽略 __pycache__/.DS_Store，共 13 个文件）；入口 smoke 9 告警（高5/中2/低2），summary 计数一致=True |
| tail_rank_guard | 5 | pass | 候选池 140 户，真可疑 30/30 在池内，末位排名 36（要求 ≤60，告警线 58，余量 24）；负向探针(末位挪到 61 名) 被检出→fail |

> score_hint 只是事实层闸门：满分不代表方案优秀，只代表数字与契约无误。
