# selfcheck/baseline/ —— 评测基线原始证据

被测项目：`/Users/hriyel/Documents/deepseek/aml-comp`（零售客户反洗钱异常行为甄别 Skill，v1.2.0）
本目录用途：为 `selfcheck/EXPECTED.md` 的期望值提供**可追溯的原始证据**。任何数字若与本目录
不符，以本目录的原始输出为准，并据此修正 `EXPECTED.md`——**不是反过来改产品去迎合旧期望值**。

所有命令均在项目根目录 `/Users/hriyel/Documents/deepseek/aml-comp` 下执行。
采集日期：**2026-11-27**（本地时区 CST / UTC+8）；本轮为 v1.2.0 冻结后的全量重采。

---

## 1. 文件清单与生成方式

| 文件 | 生成命令 | 采集时间 | 大小 | 文件自身 SHA256（前 16 位） |
|---|---|---|---|---|
| `selfcheck.json` | `python3 selfcheck/run_selfcheck.py --json > selfcheck/baseline/selfcheck.json 2>&1` | 2026-11-27 12:46:54 | 14,424 B | `22af02d2db045338` |
| `unittest.txt` | `python3 -m unittest discover -s tests > selfcheck/baseline/unittest.txt 2>&1` | 2026-11-27 12:46:00 | 506 B | `c9747dbdd137cb9a` |
| `env.txt` | 见下方「env.txt 组成」 | 2026-11-27 12:46:00 | 576 B | `d4bb2712769af583` |
| `sha256.txt` | 见下方「sha256.txt 组成」 | 2026-11-27 12:46:05 | 1,634 B | `9a48af9ddc43ee3b` |
| `README.md` | 人工撰写（本文件） | 2026-11-27 12:47 | — | — |

两条命令的**退出码均为 0**。完整 64 位 SHA256 可由 `shasum -a 256 selfcheck/baseline/*` 复算。

### env.txt 组成

```bash
{
  echo "# 环境快照（env.txt）"
  echo "采集时间(本地): $(date '+%Y-%m-%d %H:%M:%S %Z (%z)')"
  echo "采集时间(UTC) : $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo "采集主机     : $(hostname)"
  echo "工作目录     : $(pwd)"
  echo; echo "## python3 -VV";  python3 -VV
  echo; echo "## uname -a";    uname -a
  echo; echo "## sw_vers";     sw_vers
} > selfcheck/baseline/env.txt
```

### sha256.txt 组成

```bash
# aml_lib 下全部 .py（13 个）+ 两个基线数据文件 + v1.2.0 交付包
find aml_lib -name '*.py' -type f | LC_ALL=C sort | xargs shasum -a 256
shasum -a 256 data/demo.csv data/zh_retail.csv
shasum -a 256 dist/fastgpt-skill-aml-screen-v1.2.0.zip
```

注意 `sha256.txt` 记录的是**被测对象**的哈希（源码/数据/交付包），而本表「文件自身 SHA256」
记录的是**证据文件**的哈希，两者不要混用。

---

## 2. 本批证据的关键读数

| 指标 | 实测值 | 出处 |
|---|---|---|
| 自测机械断言 | **39/39 通过**（`passed=39`、`failed=0`、`total=39`） | `selfcheck.json` → `passed` / `failed` / `total` |
| 自测结论 | `overall = pass` | `selfcheck.json` → `overall` |
| `SCORE_HINT` | **100**（满分，无扣分项） | `selfcheck.json` → `score_hint` |
| 自测耗时 | 1.80 秒 | `selfcheck.json` → `duration_seconds` |
| 单元测试 | **68 条全通过**（`Ran 68 tests ... OK`，无 skip） | `unittest.txt` |
| 分组断言数 | G1=4、G2=7、G3=8、G4=6、G5=8、G6=6，合计 39 | `selfcheck.json` → `groups[].checks.length` |
| Python | 3.12.6 (Clang 13.0.0) | `env.txt` |
| 平台 | Darwin 27.2.0 / macOS 27.2.1 (26B131) / arm64 (T8142) | `env.txt` |
| 已登记偏差 | 仅 **D-02**（note，不扣分，挂 G5-3） | `selfcheck.json` → `deviations`（长度 1） |
| 交付包 | 仅 `dist/fastgpt-skill-aml-screen-v1.2.0.zip`（21 个文件） | `selfcheck.json` → G1/G2/G6 组 |

`selfcheck.json` 的 `deviations` 数组当前**只含 D-02**，不含 D-01——这印证 README 的
交付包版本指向问题已修复（README/清单已指向 v1.2.0）。D-02 是**口径说明**而非缺陷：
manifest 为 17 键（14 基础 + 3 增强：`normal_context_count`、`audit_payload_sha256`、
`audit_payload_version`），赛题参考口径为 14 键；G5-3 采用语义断言（14 基础键齐全 +
增强键不越界），额外键不视为失败。

台账口径同理：`ledger.csv` 实测 **20 列**，G5-1 采用语义断言（列数 ≥20 且必须含 14 个
关键列，如 `账户流水总额（转入+转出）`、`转入金额`、`转出金额`、`证据涉及金额`），
不硬编码列数。

---

## 3. 优秀档口径冲突：处理结论

**冲突描述**：项目内对「优秀」档的门槛存在两种写法来源，且任务下发口径与仓库实际文本不一致。

**仓库实测（2026-11-27，`grep -rn "≥85\|>=85\|85 分\|≥90\|>=90\|90 分" selfcheck/`）**：

- `selfcheck/EVALUATOR_BRIEF.md:202` —— **全仓唯一**一处显式总分档位：
  `总分 = 五维之和`（满分 100），并给档位：**≥90 优秀** / 80–89 良好 / 70–79 中等 / 60–69 及格 / <60 不合格。
- `selfcheck/RUBRIC.md` —— **没有**总分优秀档的显式数值门槛；它按五维各给 0–20%/21–40%/…/81–100%
  的**维度内**档位，并要求输出「总分（五维加总，满分 100）与档位（如「良好，78 分」）」。
- **`≥85` 未在 `selfcheck/` 任何文件中出现**（含 RUBRIC.md）。任务说明中「EVALUATOR_BRIEF 记 ≥85」
  与仓库现状不符，实际是 EVALUATOR_BRIEF 记 ≥90。

**处理结论（本基线采纳）**：

1. **当前口径统一按 `≥90 = 优秀`**。理由：这是仓库内唯一被写下来的总分档位（`EVALUATOR_BRIEF.md:202`），
   且 RUBRIC 的"与 EVALUATOR_BRIEF 一致"输出要求（`RUBRIC.md` 评分输出要求一节）把它作为默认基准；
   在无第二份书面口径时，不应凭空引入 `≥85` 这一更宽的档位。
2. `SCORE_HINT = 100` 与「优秀」**不同层**：前者只是 39 条机械断言的入场券（`RUBRIC.md:18-19`
   明确写「`score_hint` 只是入场券，不是最终分」），不含五维业务判断。**不得把 100 分 hint
   直接表述为"评价 100 分"或"已达优秀"。**
3. 若后续收到主办方或评审书面口径确实为 `≥85`，**只改本节与 `EXPECTED.md` 的档位描述**，
   不改任何产品代码、不改 `EVALUATOR_BRIEF.md`（该文件按 W-01 要求保持只读）。

**遗留提示（未处理，交后续工单）**：`selfcheck/RUBRIC.md` 的「建议的 P 级定义」里仍以
「P0：…（如 D-01 README 指向旧包、标签泄漏、跑不起来）」举例，其中 **D-01 已修复**，属
只读文件中的陈旧举例。W-01 的写作用域不含 `RUBRIC.md`，故此处**仅记录不改**，建议由文档类
工单同步（或下次基线刷新时一并处理）。

---

## 4. 复现方式（任何人在任何时间可重跑）

```bash
cd /Users/hriyel/Documents/deepseek/aml-comp
python3 selfcheck/run_selfcheck.py            # 期望：结论「全部通过（39/39）」+ SCORE_HINT: 100
python3 -m unittest discover -s tests         # 期望：Ran 68 tests ... OK（无 skip）
shasum -a 256 -c <(grep -E '^[0-9a-f]{64}  ' selfcheck/baseline/sha256.txt)  # 期望：全部 OK
```

`sha256.txt` 的校验说明：其正文行格式为 `<64位hash>  <相对路径>`，可直接被 `shasum -a 256 -c` 消费；
表头行以 `#` 开头、分节标题以 `##` 开头，筛选时需按 `^[0-9a-f]{64}` 过滤。

---

## 5. 与 `EXPECTED.md` 的对应关系

本目录是 `EXPECTED.md` 的证据底座，两者必须同步变更：

- `EXPECTED.md` 第 6 节「质量门禁」的 39/39、`SCORE_HINT: 100`、68 条单测、约 1.8 秒耗时 → 由
  `selfcheck.json` 与 `unittest.txt` 支撑；
- `EXPECTED.md` 第 3 节的 `manifest` **17 键（14 基础 + 3 增强）**、`data_sha256` 等 → 其中
  `data_sha256` 可与 `sha256.txt` 的 `data/demo.csv` / `data/zh_retail.csv` 交叉核对
  （注意：`manifest.data_sha256` 针对单次运行输入，`sha256.txt` 针对仓库文件，口径不同需人工对照，
  勿直接判等）。
- 变更纪律：先重跑证据 → 再更新本表读数 → 最后改 `EXPECTED.md`。禁止先改期望值后补证据。
