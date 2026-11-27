# v1.2.1 FastGPT 真机复验：live.csv 批次（B20261127062100）

## 这是什么

2026-11-27 14:21（CST）用户在 FastGPT 技能对话中上传 `live.csv`（非内置演示数据），
由 `aml-screen` 技能执行后产出的四件套，用于验证：

1. 技能能处理**用户上传的任意流水**，而不只是内置 demo；
2. 沙箱产物与本仓库代码**逐位可复现**。

## 输入

- 文件：`input-live.csv`（原始路径 `/Users/hriyel/data/live.csv`）
- 规模：**1,199 笔 / 57 户 / 13 列**
- SHA-256：`d1a788df864df9ccbd05f74935f929dd4c2fddfb226c160d397475f7f223782a`
  （与仓库 `data/live.csv` 字节完全相同）

## 结果

| 项 | 值 |
|---|---|
| `engine_version` | 1.2.1 |
| 告警账户 | **9 户**（高 1 / 中 4 / 低 4） |
| 规则命中 | R01×2、R02×1、R05×8、R06×3 |
| 疑似正常经营 | 4 户（工资代发 1 + 疑似经营收支 3） |
| 候选/输出/截断 | 9 / 9 / false |
| 台账 | 20 列 × 9 行 |
| manifest | 17 键 |

## 跨环境复现（关键证据）

用本仓库 v1.2.1 对同一份 CSV 复跑，与沙箱产物比对：

| 校验项 | 结果 |
|---|---|
| `data_sha256` / `data_rows` / `data_accounts` | 一致 |
| `engine_version` / `rule_hit_counts` / `alert_count` / `levels` / `normal_context_count` | 一致 |
| `result_sha256` | `29b8c846…f758002` 一致 |
| `audit_payload_sha256` | `28d08570…ec48be` 一致 |
| 台账 9 行 × 20 列（除「登记时间」列） | 逐字段一致，差异 0 |

复跑命令：

```bash
python3 - <<'PY'
import json
from aml_lib.screen import screen
from aml_lib.ledger import build_ledger, build_manifest
from aml_lib.params import Params
m=json.load(open('release/fastgpt/w03-verification-v121-live/aml_manifest_B20261127062100.json'))
p=Params().with_overrides(m['params'])
r=screen(data='data/live.csv', params=p, write_ledger=False)
mf=build_manifest(r, p, m['batch_id'], 'data/live.csv')
print(mf['result_sha256'], mf['audit_payload_sha256'])
PY
```

## 已知观察（不阻塞，答辩前须知）

### 1. 「证据涉及金额」可大于「账户流水总额」

台账 3 行出现该现象：

| 账户 | 证据涉及金额 | 账户流水总额 |
|---|---|---|
| AC200903 | 1,200,000 | 600,000 |
| AC200902 | 1,200,000 | 600,000 |
| AC200901 | 900,000 | 600,000 |

原因：R06 循环转账的证据按**整环**取交易（AC200901→AC200902→AC200903→AC200901，环长 3，
每笔 30 万，环总额 90 万），因此单个账户的台账里包含了环上其他账户的交易。
`normal_context_count` 与金额计算本身无误，但：

- 台账列名「证据涉及金额」**未标注含跨账户交易**，读者会误以为算错；
- 同一笔环内资金在 3 个账户的台账里**各计一次**，全行汇总「涉案金额」会重复计数
  （`aml_lib/ledger.py` 的去重只在单行内按 `txn_id` 成立，跨行不成立）。

建议 v1.2.2 二选一：列名改为「证据涉及金额（含跨账户）」并在报告第 9 节加脚注；
或拆成「本账户证据金额 / 关联账户证据金额」两列（需同时升级台账列数契约与自测断言）。

### 2. 时间戳为容器 UTC

`run_at = 2026-11-27 06:21:00` 对应北京时间 14:21，产物时间戳无时区后缀（见 FINAL_ACCEPTANCE R-8）。

## 原始位置

产物由 FastGPT 技能沙箱写出，卷内路径：
`~/OrbStack/docker/volumes/fastgpt-session-skilledit-c62fd03c042a3c6b-0/out/`
（该卷可能在会话清理时被删除，本目录为归档副本）
