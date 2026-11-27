# EVALUATOR_BRIEF.md —— 给「评价 agent」的自包含任务书

> 你（评价 agent）没有任何本项目上下文。读完本文件即可独立完成评价，不需要再问原作者。
> 全部路径以下面这个根目录为准：`/Users/hriyel/Documents/deepseek/aml-comp`

---

## 1. 你要评价什么

一个参赛作品：**零售客户反洗钱异常行为甄别 Skill**（农行杯金融AI智能体开发大赛 · 赛道三①）。
它把一份零售客户交易流水，变成「可疑账户 + 可回溯证据链 + 可直接派工的合规台账」。

交付形态：FastGPT 技能包（`dist/fastgpt-skill-aml-screen-v1.2.3.zip`，21 个文件），
内含纯 Python 3 标准库实现的规则引擎（R01–R12）+ 图分析 + 无监督异常分 + 行为基线，
经风险融合输出高/中/低三级告警，并额外标注「疑似正常经营」以压降网点误报负担。
同仓还带 HTTP 服务、离线演示页、评估脚本、参赛方案与答辩脚本。

你的任务：**按 `selfcheck/RUBRIC.md` 的五个维度给这份作品打 100 分制总分，并产出可执行的整改清单**。
机械部分（能否跑、数字对不对）由 `selfcheck/run_selfcheck.py` 自动给结论；
业务与专业部分需要你读代码、读文档、动手复核后判断。

---

## 2. 项目位置与可运行路径

根目录结构（只列与评价相关的）：

```
aml-comp/
├── aml_lib/            核心引擎（12 个模块，纯标准库，禁止改）
│   ├── screen.py       主流程与结果对象
│   ├── rules.py        R01–R12 规则
│   ├── fusion.py       风险融合
│   ├── baseline.py     行为基线（v1.1 新增）
│   ├── graph.py        图分析（集散/对倒/循环）
│   ├── ledger.py       台账 CSV + manifest 审计清单
│   ├── report.py       证据链报告 / 核查建议
│   └── cli.py          命令行入口
├── data/               demo.csv（8,000 笔）、live.csv（1,199 笔）、zh_retail.csv（33,535 笔）+ 标签
├── dist/               3 个历史版本 zip + 提交物清单.md
├── docs/               参赛方案 / 接入手册 / 答辩脚本 / 部署实况
├── eval/               evaluate.py + results/（P/R/F1 与消融）
├── fastgpt/            技能源码与 http-tool-openapi.json
├── service/app.py      FastAPI HTTP 服务
├── web/index.html      单文件离线演示页（现场兜底）
├── tests/test_aml.py   14 条单元测试
└── selfcheck/          本任务书所在目录（自测脚本 + 评分细则 + 基准值）
```

### 三条可运行路径（评价时都要看，至少跑通前两条）

| # | 路径 | 入口 | 说明 |
|---|---|---|---|
| A | **FastGPT 技能包**（主路径，评委实际使用） | 解压 `dist/fastgpt-skill-aml-screen-v1.2.3.zip` → `python3 skills/aml-screen/run.py --builtin` | 纯标准库，无需装任何东西；这是「干净环境可运行」的判定依据 |
| B | **本地 CLI**（开发/复核路径） | `python3 -m aml_lib.cli --builtin --show-alerts 5` | 与 A 同源，用于取 JSON/台账/manifest |
| C | **HTTP 工具**（可选路径） | `uvicorn service.app:app --port 8077`，`POST /v1/aml/screen` | **需要 fastapi/uvicorn（第三方）**；未安装不算缺陷，但要在报告里注明「未验证」 |

补充：`web/index.html` 是断网兜底页，可直接用浏览器打开（可选路径 D）。

---

## 3. 按顺序执行的命令清单（可直接粘贴）

> 全部在项目根目录执行。每一步都给了预期输出，偏离即记录为发现。
> 注意：**不要**在仓库内留下新文件；`--out` 一律指到 `/tmp`。

```bash
cd /Users/hriyel/Documents/deepseek/aml-comp

# ① 环境
python3 --version
# 预期：Python 3.8 及以上

# ② 机械自测（最重要，先跑这一条）
python3 selfcheck/run_selfcheck.py
echo "exit=$?"
# 预期：6 组 39 条全部 PASS；末行 SCORE_HINT: 98；exit=0
# 若 SCORE_HINT 非 98 或出现 FAIL，读该条 FAIL 的「实际/期望/证据」三行

# ③ 结构化结果（供机器打分）
python3 selfcheck/run_selfcheck.py --json | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['passed'], d['total'], d['score_hint'])"
# 预期：39 39 98

# ④ 只复核某一组（定位失败用；-v 打印命令输出尾部）
python3 selfcheck/run_selfcheck.py --group G5 -v
# 预期：G5 8/8 通过

# ⑤ 单元测试
python3 -m unittest discover -s tests
# 预期：Ran 78 tests in ~16s / OK

# ⑥ 本地 CLI 主路径（人读摘要；--no-files 不落盘，遵守「不改项目」）
python3 -m aml_lib.cli --builtin --show-alerts 3 --no-files
# 预期首行：交易笔数 8,000　账户数 603　高风险 10　中风险 9　低风险 1
# 预期含：疑似正常经营 1 户（按规则命中保留在告警中，仅降分标注，复核时优先排除）
# 预期末行：耗时 0.7–0.9 秒

# ⑦ 现场仿真数据 live.csv：默认档
python3 -m aml_lib.cli --input data/live.csv --out /tmp/aml_eval --json \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(len(d['alerts']), d['summary']['normal_context_accounts'])"
# 预期：9 4

# ⑧ live.csv 提高门槛：--min-score 65
python3 -m aml_lib.cli --input data/live.csv --min-score 65 --out /tmp/aml_eval65 --json \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(len(d['alerts']), d['summary']['normal_context_accounts'])"
# 预期：5 0（4 户疑似正常经营全部退出告警——这是误报治理的关键证据）

# ⑨ 台账与审计清单
ls /tmp/aml_eval/ | head
python3 - <<'PY'
import csv, glob, json, os
p = glob.glob('/tmp/aml_eval/aml_ledger_*.csv')[0]
rows = list(csv.reader(open(p, encoding='utf-8-sig')))
print('台账列数:', len(rows[0]), '| 首条编号:', rows[1][0])
mf = glob.glob('/tmp/aml_eval/*manifest*.json')
print('manifest 文件:', mf)
for f in mf:
    d = json.load(open(f, encoding='utf-8'))
    print('manifest 键数:', len(d), '| data_sha256 长度:', len(d.get('data_sha256','')))
PY
# 预期：台账列数 17；首条编号 AML-B...-001；manifest 键数 15（赛题口径 14，见 D-02）

# ⑩ 技能包独立运行（模拟评委拿到 zip、干净目录）
TMP=$(mktemp -d)
unzip -q dist/fastgpt-skill-aml-screen-v1.2.3.zip -d "$TMP/pkg"
find "$TMP/pkg" -type f | wc -l
# 预期：21
cd "$TMP/pkg" && python3 skills/aml-screen/run.py --builtin | head -8
# 预期：
#   ## 筛查完成
#   - 交易笔数：8,000 笔；涉及账户：603 户
#   - 高风险 10 户 / 中风险 9 户 / 低风险 1 户
#   - 疑似正常经营 1 户（家庭互转群 1）
cd /Users/hriyel/Documents/deepseek/aml-comp

# ⑪ 静态红线：包里不能有标签文件
unzip -l dist/fastgpt-skill-aml-screen-v1.2.3.zip | grep -i label || echo "无标签文件（通过）"
# 预期：打印「无标签文件（通过）」

# ⑫ HTTP 路径（可选）
python3 -c "import fastapi, uvicorn" 2>/dev/null && echo "HTTP 可用" || echo "未安装 fastapi/uvicorn：C 路径跳过（不计缺陷）"
# 若可用：
# uvicorn service.app:app --host 127.0.0.1 --port 8077 &
# sleep 2 && curl -s http://127.0.0.1:8077/health
# 预期：{"ok":true,"version":"...","time":"..."}

# ⑬ 复跑评估指标（写临时目录，勿覆盖仓库内 eval/results）
python3 eval/evaluate.py --data data/zh_retail.csv \
  --labels data/zh_retail_account_labels.csv --out /tmp/aml_eval_results
grep -n "E2 规则+无监督" /tmp/aml_eval_results/eval_report.md
# 预期：| E2 规则+无监督（采用） | 86 | 64 | 22 | 107 | 0.744 | 0.374 | 0.498 |
```

补充人工复核（不需要命令，但必须看）：

- `docs/参赛方案.md`：创新点、加分项对照、业务价值主张；
- `docs/答辩演示脚本-v2-现场对齐.md`：5 分钟逐秒稿是否与真实输出对得上；
- `aml_lib/rules.py`：R01–R12 的阈值与注释，判断「金融专业」维度；
- `aml_lib/ledger.py`：20 列台账字段的业务含义；
- `README.md`：交付物表格指向 `v1.2.3.zip`，与 `dist/提交物清单.md` 一致（历史缺陷 D-01「README 指向旧包」已关闭；若这里又出现旧版本号，请如实记 P0）。

---

## 4. 评分流程

**Step 1 · 拿机械分。**
跑第 ②③ 步，得到 `passed / total / score_hint` 与 `deviations` 数组。
- `score_hint = round(100 × passed / total) − 2 × warn 数`，当前应为 **100**（39/39，0 个 warn）。若得 98，说明出现了一条 warn 级偏差，请先看 `deviations` 再计分。
- `deviations` 里当前应有且仅有一条：`D-02`（note，manifest 17 键 = 14 基础 + 3 增强，属已登记增强字段）。`D-01`（README 指向旧包）已关闭，不应再出现。
- 机械分**不是最终分**，只说明「工程面没硬伤」。

**Step 2 · 对表。**
打开 `selfcheck/EXPECTED.md`，把第 ⑥–⑬ 步的实际输出逐行比对。标 **[精确]** 的项任何差异都要记录；
标 **[区间]** 的项只要在范围内即可。

**Step 3 · 五维打分。**
按 `selfcheck/RUBRIC.md` 的档位描述逐维打分。每条判断必须落到证据：
- 机械项：引用 `run_selfcheck.py --json` 的 `check.id`（如 `G5-5`）；
- 人工项：引用 `文件路径:行号` 或命令输出片段（如 `aml_lib/rules.py:120-160`、`eval/results/eval_report.md:11`）。

**Step 4 · 自查反偏。**
- 你有没有只看文档没看代码？→ 至少读 `rules.py`、`fusion.py`、`ledger.py` 三处关键实现。
- 你有没有直接采信项目自述的数字？→ ② 与 ⑬ 必须自己跑过。
- 你有没有把「能跑」当成「做得好」？→ 工程通过只是 25 分维度的一部分。

---

## 5. 输出格式（必须包含以下 6 块）

### 块 1 · 五维评分表

| 维度 | 满分 | 得分 | 依据（一句话） | 证据（check id / 文件:行 / 输出片段） |
|---|---|---|---|---|
| 创新性 | 20 | ? | … | … |
| 技术实现 | 25 | ? | … | … |
| 业务契合 | 25 | ? | … | … |
| 金融专业 | 15 | ? | … | … |
| 展示答辩 | 15 | ? | … | … |

### 块 2 · 总分与档位

`总分 = 五维之和`（满分 100），并给档位：≥90 优秀 / 80–89 良好 / 70–79 中等 / 60–69 及格 / <60 不合格。

### 块 3 · 主要优点（3–5 条）

每条一句话结论 + 一条证据（文件:行 或 check id）。禁止写「整体不错」「完成度高」这类无信息评价。

### 块 4 · 修改建议（**最重要的输出**）

按 P0 / P1 / P2 排序，每条必须写全四项：

| 优先级 | 问题 | 影响 | 具体改法 | 验收方式 |
|---|---|---|---|---|
| P0 | 例：技能包内混入标签文件（如 `*_labels.csv`） | 答案泄漏给选手，作品直接失去资格 | 从打包脚本的复制清单里移除任何 label 文件，并加断言 | `unzip -l dist/*.zip \| grep -i label` 退出码为 1 |

P 级定义：**P0** 影响资格或现场翻车；**P1** 影响评分档位；**P2** 锦上添花。
至少给 5 条，其中至少 1 条 P0（若确实无 P0，须说明为何）。

### 块 5 · 一票否决项检查结果

逐条给 V1–V6（定义见 `RUBRIC.md` 文末）：命中 / 未命中 + 依据。
命中任意一条时，总分按 0 处理并说明。

### 块 6 · 不确定性声明

列出你**没有验证**或**只能推断**的结论，例如：
- 「未安装 fastapi/uvicorn，HTTP 路径未实测」；
- 「FastGPT 页面内的导入/发布状态未验证，仅验证了部署文档存在」；
- 「未审查全部 12 个模块，只读了 rules/fusion/ledger」。

---

## 6. 禁止事项

1. **不得修改被测项目**：不编辑任何文件、不在仓库内写新文件、不改 `aml_lib/` 与 `data/`。
   需要落盘一律用 `/tmp`。发现缺陷只记录，不代改。
2. **不得采信项目自述数字而不复核**：文档里的 8,000 笔、86 告警、F1 0.498、R_actor 0.965，
   必须用第 ⑥–⑬ 步自己跑出来对上；对不上就是 V4（宣传指标与报告不符）。
3. **不得输出无信息评价**：「整体不错」「完成度较高」「有一定创新」这类话不构成评价。
   每条结论都要能被证据推翻。
4. **不得把「跑通」等同于「优秀」**：机械分 98 只说明工程面干净，业务与专业维度仍需独立判断。
5. **不得跳过一票否决项检查**，也不得在证据不足时判定命中（写「未验证」而非猜测）。
6. **不得给出无法验收的整改建议**：每条建议都要能用一个命令或一次人工动作确认「改好了没有」。
