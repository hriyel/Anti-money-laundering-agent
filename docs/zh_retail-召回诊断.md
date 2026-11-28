# zh_retail 召回诊断（WP-2）

> 生成 2026-11-28 · 代码锚点 `HEAD=7f38093` · 诊断工具 `experiments/recall/zh_fn_breakdown.py`（只读归因，不改规则行为）
> 合同口径冻结：89 告警 / TP67 / FP22 / FN104 / P0.7528 / R0.3918 / F1 0.5154 —— 全部诊断输出与合同一致，无差异需追查。

## 0. 结论

**T1 互斥降分压低召回 = 0 户，ΔR = 0.0000（0/104 个 FN 与 T1 有关）。**
五口径 A/B（T1 两个改动点分别回退、整体回退、整树回退到 `665e67b^`）合同指标全部恒等；机制上，合同口径 pred 由 recompute（`eval/evaluate.py:203-216`，只取 evidence，不含降分）决定，而 104 个 FN 的规则证据数为 0（95 零信号 + 9 模型单信号），降分、rank_score 截断、T1 守卫对 FN 均不可达。T1 的实际作用面是 89 条告警的**展示分与级别**：守卫使其中 20 户免遭降分——方向是抬分，不是压分。

## 1. FN 104 分桶表（分数段 × 家庭群画像 × 截断归因）

| 分数段 | 家庭群画像 | 截断归因 | FN 数 |
|---|---|---|---|
| <50 | 命中 | 规则盲区（零信号） | 10 |
| <50 | 未命中 | 规则盲区（零信号） | 85 |
| 50–54 | — | — | 0 |
| ≥55 | 命中 | 模型单信号未入列（无规则证据） | 1 |
| ≥55 | 未命中 | 模型单信号未入列（无规则证据） | 8 |
| **合计** | | | **104** |

小计核对：分数段 <50=95 / 50–54=0 / ≥55=9；截断归因 **rank_score 截断 = 0、降分压低 = 0**（后者理论不可达：pred 由不含降分的 recompute 决定）、模型单信号未入列 = 9、规则盲区 = 95；分数来源 规则证据 0 / 模型单信号 9 / 零信号 95；家庭群画像命中 11/104。

**复现**：`python3 experiments/recall/zh_fn_breakdown.py`（「FN 分桶表」一节 + `experiments/recall/zh_fn_breakdown.json`）。

> 队列口径（max_alerts=60）参照：全量 89 条告警中 Top-60 之外被 rank_score 截断 29 条，其中正样本 16 户——这是队列排序问题（T3 上下文），截断对象不在 FN104 之内；FN104 里的 0 户被截断。

## 2. T1 前后 A/B（同一评估，五口径）

| 口径 | 配置 | 告警/TP/FP/FN | P / R / F1 | 暴露面 被降分/T1禁降/无画像 |
|---|---|---|---|---|
| V0 | 工作树 HEAD=7f38093（现状） | 89/67/22/104 | 0.7528/0.3918/0.5154 | 9 / 72 / 8 |
| V1 | + `baseline.py` 换 `665e67b^` 版（计划文档指定方法） | 89/67/22/104 | 0.7528/0.3918/0.5154 | 9 / 72 / 8 |
| V2 | + fusion T1 守卫关闭（`block_reason=None`） | 89/67/22/104 | 0.7528/0.3918/0.5154 | 29 / 52 / 8 |
| V12 | V1+V2（完整 T1 回退） | 89/67/22/104 | 0.7528/0.3918/0.5154 | 23 / 58 / 8 |
| V3 | 整树 `665e67b^`（=aaae7f9，T1 之前的全部代码） | 89/67/22/104 | 0.7528/0.3918/0.5154 | 23 / 0 / 66* |

\* V3 旧 fusion 无 `downgrade_block_reason`（诊断脚本以兼容桩恒返 None 计数），旧 baseline 画像口径不同，暴露面分桶口径不可与前四行直接比对；合同指标不受影响。

读数：
- **召回差异 = 0**：五口径 R 恒 0.3918，FN 恒 104，逐户集合一致（`fn_ab.json` rows 对比，各树 FN 户集合相同）。
- T1 守卫（fusion）：89 告警中 20 户由「会降分」变「禁降」（V2 被降分 29 → V0 9），展示分被保护、抬高而非压低；其余 52 户无合格画像，降分本来就不适用。
- T1 家庭群门槛 3→4（baseline，V1）：有守卫的现状下暴露面与 V0 完全一致（9/72/8），净影响 0；无守卫时少降 6 户（V12 23 vs V2 29）。
- 整树回退 V3 连 T2–T7 一起回退，合同指标仍恒等——T4 的 R06 加成 +12 仅改变排序（队列 Top-60 截断正样本 16→18 户），未使任何账户跨 50 门槛。

**复现**（每口径一条链，产物 JSON 含全部行级数据）：

```bash
# V1（计划文档指定）
git worktree add --detach /tmp/aml-wt-t1base HEAD
git show 665e67b^:aml_lib/baseline.py > /tmp/aml-wt-t1base/aml_lib/baseline.py
python3 experiments/recall/zh_fn_breakdown.py --root /tmp/aml-wt-t1base --out /tmp/aml-wt-t1base/fn_ab.json
# V2：同上建 /tmp/aml-wt-t1guard，把 aml_lib/fusion.py:162 的
#   block_reason = downgrade_block_reason(evs, p) 改为 block_reason = None
# V12：V1 的 baseline 替换 + V2 的守卫关闭同时施加
# V3：
git worktree add --detach /tmp/aml-wt-pre 665e67b^
python3 experiments/recall/zh_fn_breakdown.py --root /tmp/aml-wt-pre --out /tmp/aml-wt-pre/fn_ab.json
```

行级核对：五树 FN 户集合两两完全相同（symmetric difference = 0，各 104 户）。A/B 行级证据留存副本：`experiments/recall/ab/v1_t1base_fn_ab.json`、`experiments/recall/ab/v2_t1guard_fn_ab.json`、`experiments/recall/ab/v12_t1full_fn_ab.json`、`experiments/recall/ab/v3_pre_fn_ab.json`（临时工作树已清理，可用上面命令重建）。

## 3. 机制解释（为什么必然是 0）

1. `eval/evaluate.py:203-216` recompute 只取 `evidences` 的 rule score + 组合加成 + model_bonus，**不含** `normal_context` 降分 → 降分只影响展示分/级别/risk_score 排序，不进 pred。
2. FN104 的规则证据数 = 0（分数来源小计）→ 降分函数（`aml_lib/fusion.py:93-116` `downgrade_block_reason` 及其消费点 fusion.py:162-164）对这 104 户一行都不会执行。
3. 合同评估 max_alerts=10000 下无 rank_score 截断；截断分桶 = 0。

## 4. 可执行修复建议（面向 WP-3+，本轮不实施）

1. **对手侧信号补盲**（吃掉 95 个零信号 FN 的主因）。改哪里：`aml_lib/rules.py` 新增对手侧聚合判据（对手集中度 / 对手收付平衡）。预期收益：FN104 中零信号户获得进入 pred 的通道，R 上限 0.3918 → 0.9474（TP=162/171，实际收益取决于规则精确度，须逐条评估 FP 代价）。验证：`python3 scripts/selftest.py` 10/10 不破 + zh_retail 评估对比 P/R，P 不低于 0.72。
2. **模型单信号准入通道**（9 个 ≥55 分模型单信号 FN）。改哪里：`aml_lib/fusion.py:211` `model_only_accounts` 生成处为高模型分（pct≥90）无规则账户开低优先级观察名单。预期收益：9 户可见化（若纳入召回口径 R +0.0526）。验证：max_alerts=60 队列口径跑评估对比。
3. **队列 Top-N 截断缓解**（29 条被截断含 16 正样本户，T3 上下文）。改哪里：`aml_lib/fusion.py:154` 排序键或 `aml_lib/params.py:40` `max_alerts=60` 分层排队。预期收益：队列口径召回上限 +16 户。验证：max_alerts=60 vs 100 对比 real_120k 队列指标。

## 5. 遗留风险

1. **工作树存在并行未提交改动**（`aml_lib/`、`eval/evaluate.py`、`fastgpt/aml-skill/` 同步件、`scripts/selftest.py` 等 19 个已跟踪文件，mtime 17:14–17:21，先于本包全部写操作；本包仅新增 `experiments/recall/` 与本文件，未触碰任何已跟踪文件，未 git commit）。本报告数字锚定 HEAD=7f38093 且五口径复算一致；并行改动落定后建议重跑 `python3 experiments/recall/zh_fn_breakdown.py` 复核。
2. 95 个零信号 FN 中含 2 个主控户（cross_bank_fx 6 笔 ≈ 23 万）——FX/跨境小额多笔不在现规则族，属规则设计缺口。
3. 「零信号」以现有规则族为边界；若标签存在对手口径噪声，分布会偏。
4. 队列口径（max_alerts=60）的 29 条截断/16 正样本户是独立的排序问题，与本结论（合同口径 FN104）互不覆盖。

## 附：验收快照

- `python3 scripts/selftest.py` → **闸门通过 10/10，score_hint=100/100，13.7s**（zh_retail PASS：89 / 0.7528 / 0.3918 / 0.5154）。
- `shasum data/live.csv` 前后均 `08cc1b22b154b2fadc368d6dd90caa7e34a5730d`（生成物逐字节不变）。
- 合同数字冻结核对：诊断输出 89/67/22/104 与合同逐项一致，无需停止。
