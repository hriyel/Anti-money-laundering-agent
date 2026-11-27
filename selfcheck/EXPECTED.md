# EXPECTED.md —— 基准值表

被测项目：`/Users/hriyel/Documents/deepseek/aml-comp`（零售客户反洗钱异常行为甄别 Skill，v1.2.2）

本文件是**比对用的唯一权威数字表**。评价 agent 跑完命令后，逐行核对下表；与表中不符的，
先看「允许偏差」列，再看文末「已知偏差」，最后才判定为缺陷。

约定：
- 「命令」列全部在项目根目录执行；
- `python3` 指系统 3.8+ 解释器；
- 标 **[精确]** 的位数为硬约束，任何差异都算不符；标 **[区间]** 的允许抖动。

---

## 1. 内置演示数据（data/demo.csv）

命令：`python3 -m aml_lib.cli --builtin --show-alerts 5`

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 交易笔数 | 8,000 | 同上，stdout 首行摘要 | [精确] |
| 账户数 | 603 | 同上 | [精确] |
| 高风险户数 | 10 | 同上 | [精确] |
| 中风险户数 | 9 | 同上 | [精确] |
| 低风险户数 | 1 | 同上 | [精确] |
| 疑似正常经营 | 1 户（家庭互转群 1） | 同上，「疑似正常经营 1 户（家庭互转群 1）」 | [精确] |
| 单次耗时 | 约 0.75–0.90 秒 | 同上，末行「耗时 N 秒」 | [区间] 干净机器 < 5 秒即合格 |
| 规则命中分布 | R01×10，R02×13，R03×9，R05×36，R06×27，R07×28，R08×3，R09×6，R10×6，R11×1，R12×5 | 同上，「规则命中」行 | [精确]（换数据则整体变化） |

## 2. 现场仿真数据（data/live.csv）

命令：`python3 -m aml_lib.cli --input data/live.csv --out /tmp/aml_eval --json`

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 数据行数 `manifest.data_rows` | 1,199 | 同上，读 `manifest.data_rows` | [精确] |
| 账户数 `manifest.data_accounts` | 57 | 同上 | [精确] |
| 告警户数 | 9 | 同上，`len(alerts)` | [精确] |
| 等级分布 `manifest.levels` | `{"高":1,"中":4,"低":4}` | 同上 | [精确] |
| 疑似正常经营户数 `summary.normal_context_accounts` | 4 | 同上 | [精确] |
| 标注户与分数 | AC200063=43（工资代发）、AC200055=44（小微）、AC200051=40（小微）、AC200059=40（小微） | 同上，逐条看 `account` / `risk_score` / `normal_context.kind` | [精确] 分数与户号 |
| 告警明细（默认档） | AC200046 80 高、AC200903 75 中、AC200045 65 中、AC200902 65 中、AC200901 65 中、AC200055 44 低、AC200063 43 低、AC200051 40 低、AC200059 40 低 | 同上 | [精确] |

命令：`python3 -m aml_lib.cli --input data/live.csv --min-score 65 --out /tmp/aml_eval2 --json`

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 告警户数 | 5 | 同上，`len(alerts)` | [精确] |
| 保留户 | AC200046、AC200903、AC200045、AC200902、AC200901 | 同上 | [精确] |
| 疑似正常经营标注户 | 0（4 户均降到 65 分以下） | 同上，`summary.normal_context_accounts` | [精确] |

## 3. 台账与审计清单（可审计性）

命令：`python3 -m aml_lib.cli --input data/live.csv --out /tmp/aml_eval --json`

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 台账 CSV 列数 | **20**（≥20 即通过；固定为 20，含转入/转出/证据涉及金额三列拆分） | 读 `ledger_csv_path` 表头 | [精确] 20 |
| 台账编号格式 | `^AML-.+-\d{3}$`，实测形如 `AML-B20261127143219-001` | `ledger_rows[0]["台账编号"]` | [精确] |
| manifest 键数 | **17 = 14 基础 + 3 增强**（见 D-02） | `len(manifest)` | [精确] 17；≤15 说明增强字段丢失 |
| manifest 键集合 | 14 基础：run_id / run_at / batch_id / data_file / data_sha256 / data_rows / data_accounts / engine_version / params / rule_hit_counts / alert_count / levels / result_sha256 / report_sha256；3 增强：normal_context_count / audit_payload_sha256 / audit_payload_version | `sorted(manifest)` | [精确] |
| `data_sha256`（live.csv） | `d1a788df864df9ccbd05f74935f929dd4c2fddfb226c160d397475f7f223782a` | `manifest.data_sha256` | [精确] 64 位小写十六进制 |
| `result_sha256`（live.csv 默认档） | `29b8c8467f7fb66513fdb9bad7316c8fd405cd05a821a05d1ecf596bbf758002` | 两次不同 `--batch-id` 应完全一致 | [精确] 同输入同参数 |
| `report_sha256` | 每次运行都不同（报告含批次号与时间） | 两次不同 `--batch-id` 对比 | [精确] 必须不同 |
| 内联 CSV 的 `data_file` | `<inline-csv>` | `screen(data=<CSV 文本>)` → `manifest.data_file` | [精确] |
| 内联 CSV 的 manifest 序列化大小 | 约 1,184 字节 | `len(json.dumps(manifest).encode())` | [区间] < 5,000 字节 |

## 4. 技能包（dist/fastgpt-skill-aml-screen-v1.2.3.zip）

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 文件数 | 21 | `unzip -l dist/fastgpt-skill-aml-screen-v1.2.3.zip` | [精确] |
| 包体积 | 279,882 字节 | `ls -l dist/*.zip` | [区间] 允许随源码微调变化 |
| 入口 | `skills/aml-screen/run.py`、`skills/aml-explain/SKILL.md`、`entrypoint.sh` | `unzip -l` | [精确] 存在性 |
| 核心库 | `aml_lib/baseline.py`、`aml_lib/ledger.py` | 同上 | [精确] 存在性 |
| 演示数据 | `data/demo.csv`（1,028,145 字节） | 同上 | [精确] 存在性 |
| 标签文件 | **必须为 0 个** `*label*` 的 CSV | 遍历包内 .csv 文件名 | [精确] 红线 |
| `SKILL.md` 口径 | 含 `8,000`，不含 `1 万笔` | `unzip -p ... skills/aml-screen/SKILL.md` | [精确] |
| 包内入口运行 | `python3 skills/aml-screen/run.py --builtin` 退出码 0，输出「8,000 笔 / 603 户 / 高风险 10 户 / 中风险 9 户 / 低风险 1 户 / 疑似正常经营 1 户（家庭互转群 1）」 | 解压后执行 | [精确] 数字；耗时 < 5 秒 |

## 5. 评估指标（项目自评，须有脚本可复现）

命令：`python3 eval/evaluate.py --data data/zh_retail.csv --labels data/zh_retail_account_labels.csv --out /tmp/aml_eval_results`
（用 `--out` 指到临时目录，避免改写仓库内 `eval/results/`）

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 账户级告警数 | 89 | 输出报告 E2 行 | [精确] |
| TP / FP / FN | 67 / 22 / 104 | 同上；TP+FN=171、TP+FP=89 守恒 | [精确] |
| Precision / Recall / F1 | 0.7528 / 0.3918 / 0.5154 | 同上 | [精确] 四位小数（旧口径 0.744/0.374/0.498 为 v1.1.1，已作废） |
| 角色口径召回 `R_actor` | 0.965（`recall_core` = 0.9649；核心正样本 57、TP 55） | `eval/results/actor_eval.json` | [精确] 0.960–0.970 |
| 场景召回 | 35/36 = 0.9722 | `eval/results/actor_eval.json` → `recall_scene` | [精确] |
| 分母声明 | 171 个可疑账户 / 33,535 笔 / 603 户 | `eval/results/eval_report.md` 首段 | [精确] 必须有分母 |

## 6. 质量门禁

| 键 | 期望值 | 出处命令 | 允许偏差 |
|---|---|---|---|
| 单元测试 | 89 条全通过 | `python3 -m unittest discover -s tests` | [精确] `Ran 89 tests ... OK` |
| 自测 | 39/39 PASS，退出码 0，`SCORE_HINT: 100` | `python3 selfcheck/run_selfcheck.py` | [精确] 39 条 |
| 自测耗时 | 约 1.9 秒 | 同上 | [区间] < 60 秒 |
| 第三方依赖 | 0（`aml_lib/` 仅标准库） | `selfcheck` 的 G1-3 | [精确] |

---

## 已确认口径差异（非缺陷，已定级留档，不改实现）

> 本节记录真实行为与赛题/文档字面口径的差异，经复核属**增强或既有政策选择**：
> 不判失败、不扣分。历史上曾登记过一条「README 交付包版本未同步」的 warn 级偏差，
> 该问题上一轮已随 README 指向当前交付版（现为 v1.2.2）一并修复并撤销，故已从本表删除；
> 修复前后对照与原始证据见 `selfcheck/baseline/`（含 `selfcheck.json`、`sha256.txt`）。

### D-02 manifest 为 **17 键（14 基础 + 3 增强）** —— 语义口径，非缺陷

- 现象：`manifest` 在 14 个基础键之外另有 3 个增强字段：`normal_context_count`
  （疑似正常经营户数）、`audit_payload_sha256`、`audit_payload_version`。
- 原因：v1.1.x 起为「疑似正常经营」降分机制与审计载荷留痕新增可审计字段，属增强而非缺失。
- 结论：**17 键 = 14 基础 + 3 增强，各字段均已在实现中登记，不是缺键、不是多写、不是缺陷**；
  赛题文本的 14 键是基础口径，实测增强后为 17 键。
- 自测处理（v1.2 起改为**语义断言**，不再硬编码键数）：14 个基础键必须齐全，且额外键只允许
  上述 3 个已登记增强键；出现任何未登记的新键即 FAIL。表头/键数均不锁死精确数字。
- 台账列口径同步改为语义断言：列数须 `>= 20`，且必须包含
  `账户流水总额（转入+转出）`、`转入金额`、`转出金额`、`证据涉及金额` 等关键列。
- 留档建议（P2，非整改项）：在 `docs/参赛方案.md` 的审计清单字段表里注明 17 键 = 14 基础 + 3 增强。

## 不可机械复现、只能人工核对的项目

- 规则 R01–R12 与监管条款的对应关系（是否真的对应《金融机构大额交易和可疑交易报告管理办法》等）；
- 「疑似正常经营」降分逻辑是否会造成漏报（当前 live.csv 中 4 户被标注、`--min-score 65` 后全部退出告警）；
- FastGPT 页面内的实际导入、发布、关联操作（G6-6 只验证部署文档存在，不验证页面状态）；
- 现场答辩的表达质量与 Q&A 应答。

## 超出本表的数字如何处理

任何未列入本表的指标（如「准确率 99.9%」「提速 10 倍」）一律视为**未经复核的宣传语**，
必须要求提供：分子/分母、样本量、统计口径、可复现命令；否则按 RUBRIC「金融专业」与
「一票否决项」处理。
