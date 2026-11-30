# Changelog

## [1.4.0] - 2026-11-29（WP-7 ~ WP-12，第三轮）

- WP-7 基线指纹治理：指纹迁 `eval/baseline/manifest.json` 单一事实源，未命中改显式 skip 且 selftest skip>0 判红；`scripts/rebuild_baseline.py --accept` 重建基线（带审计日志）。
- WP-8 zh_retail 召回攻坚：新增 R13 团伙簇规则（`aml_lib/rules.py:597`），R 0.3918→0.9942（192/TP170/FP22/FN1，P0.8854/F1 0.9366）；real_120k 全量 136→140（FP+4 经仲裁接受，注记 `scripts/selftest.py:57`，可推翻）；demo 告警分布 2/5/2→高5/中2/低2。
- WP-9 质量门槛：`.coveragerc` fail_under=62.63（新口径含 scripts/，分两步走）、pre-commit 三步钩子、CI `report|tee` 吞退出码修复。
- WP-10 护栏余量：tail_rank_guard 漂移记录 `eval/selftest/rank_history_real_120k.jsonl`（连续两次余量<2 判红，告警线 58 不放宽）、rank_guard_state 连动、ts_dist 5-seed 阈值收紧（中位 50–70、ln_sd 0.8–1.1）、Top-N 敏感性与 M6 决策材料（2026-11-30 已拍板：维持 N=60）。
- WP-11 摘要透明度：selftest 摘要三行计数（通过数/skip 数/指标断言执行数），任一 skip → score_hint 标「不完整」。
- WP-12 收尾：契约速查表等活文档数字校正、敏感性网格上界 200→140、dist 旧包归档、版本对齐 v1.4.0。
- 测试 92 → 122 项（新增 `tests/test_wp10_guard.py`、`tests/test_wp10_parity_ignore.py`、`tests/test_wp11_summary.py`）。

## [1.3.0] - 2026-11-28（WP-1 ~ WP-6，第二轮）

- 技能包分叉治理（skill_copy_sync 闸门）、自测行为级补强 13 项/100 分、CI 与 pre-commit、标签防呆、Top-N 契约 N=60 依据、性能缓存修复 88.4s→2.2s（T7）。

## [1.2.3] 及更早

- 见 `docs/交接文档.md` 与 git 历史。
