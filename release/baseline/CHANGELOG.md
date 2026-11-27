# CHANGELOG.md —— release/baseline 基线快照变更单

## v1.2.0 基线（当前）

| 项 | 值 |
|---|---|
| 基线包 | `aml-comp-baseline-20261127-1248.zip` |
| 打包时间 | 2026-11-27 12:48 CST（UTC+8） |
| 打包方式 | 工作区**当前状态**（非 git 仓库，无 commit 概念）；包内 **92 个文件**，4,253,156 B，顶层单目录 `aml-comp/` |
| 被测版本 | **v1.2.0**（`aml_lib.__version__ = "1.2.0"`，`SKILL_VERSION = "1.2.0"`） |
| 交付包 | 包内仅 `dist/fastgpt-skill-aml-screen-v1.2.0.zip`（21 个文件） |
| 自测状态 | **39/39 PASS，`SCORE_HINT: 100`，退出码 0** |
| 单元测试 | **68 条全通过**（`Ran 68 tests ... OK`，无 skip） |
| 已登记偏差 | 仅 D-02（note，不扣分）：manifest 17 键 = 14 基础 + 3 增强 |

### 相对上一快照（`aml-comp-baseline-20261127-1225.zip`，已移入 `release/archive/`）的变化

- 引擎版本 v1.1.1 → **v1.2.0**，交付包重打包为 `dist/fastgpt-skill-aml-screen-v1.2.0.zip`（21 文件）。
- 自测断言由硬编码改为**语义断言**：G5-1「台账列数 ≥20 且含 14 个关键列」（实测 20 列，不再写死 17）；
  G5-3「manifest 含 14 基础键且额外键仅限 3 个已登记增强键」（实测 17 键，未登记新键仍判失败）。
- `dist/` 收敛为**只含 v1.2.0 一个 zip**；v1.0.0 / v1.1.0 / v1.1.1 三个历史包归档至 `release/archive/`。
- 评测数字全量重采：E1=E2 告警 89 / TP 67 / FP 22 / FN 104，P 0.7528、R 0.3918、F1 0.5154；
  新增角色口径（R_actor 0.965=55/57、R_scene 0.972=35/36）、交易级（P 0.5882、R 0.3203、F1 0.4147）
  与消融/门槛敏感度小节，见 `eval/results/eval_report.md` 与 `eval/results/eval_results.json`。
- 本快照为**可放行的最终基线**：包内无 `release/` 自身、无 `out/`、无 `__pycache__` / `*.pyc` / `.DS_Store`，
  解压后可直接独立复跑。

### 打包排除项（红线）

`release/`（含本目录自身）、`out/`、`__pycache__/`、`*.pyc`、`.DS_Store`、`.git`、`.dsh-switchman/`。
包含 `dist/*.zip`、`data/`、`tests/`、`selfcheck/`、`eval/`、`scripts/`、`aml_lib/`。

### 解压后自验（实测已通过）

```bash
cd release/baseline && shasum -a 256 -c SHA256SUMS.txt        # 期望：全部 OK
cd /tmp && rm -rf blcheck && mkdir blcheck && cd blcheck \
  && unzip -q <基线包> && cd aml-comp \
  && python3 selfcheck/run_selfcheck.py | tail -3 \
  && python3 -m unittest discover -s tests | tail -3
# 期望：结论「全部通过（39/39）」/ SCORE_HINT: 100 / Ran 68 tests ... OK
```

本次打包后即在 `/tmp/bt/aml-comp` 实测：39/39、SCORE_HINT 100、`Ran 68 tests in 15.585s ... OK`。

（`SHA256SUMS.txt` 中 `CHANGELOG.md` / `requirements.txt` 两条记录的是**当前文件**的哈希；
若事后编辑本文件，须重跑 `shasum -a 256` 更新该清单。）

---

## 历史：`aml-comp-baseline-20261127-1225.zip`（v1.1.1 中间快照，已归档）

该包是整改进行中的中间快照（引擎 v1.1.1、14 条单测、110 条目），仅用于「改前」对照与回滚，
**不得**作为交付依据。文件已移至 `release/archive/aml-comp-baseline-20261127-1225.zip`，
其原始哈希 `55dd4028b1b4d2dcb81e2286ca26a7adc36f2253e581b4617da383df851eec09` 保留于此备查。
