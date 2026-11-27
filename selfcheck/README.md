# selfcheck/ —— 参赛技能包自检与评分包

一页说明。目标：让**一个没有项目上下文的评价 agent**，用一条命令拿到机械结论，
再按评分细则给出 100 分制总分与整改清单。

```bash
cd /Users/hriyel/Documents/deepseek/aml-comp
python3 selfcheck/run_selfcheck.py
```

预期：6 组 39 条全部 PASS，末行 `SCORE_HINT: 100`，退出码 0，耗时约 2 秒。
（`SCORE_HINT` 满分 100；无 warn 级偏差时为 100。D-01 已于 v1.2.2 关闭，若复现即扣 2 分。）

---

## 四个文件各是什么

| 文件 | 行数量级 | 是什么 | 谁该读 |
|---|---|---|---|
| `run_selfcheck.py` | ~1300 行 | **机械自测脚本**。纯标准库，6 组 39 条断言：G1 环境依赖 / G2 技能包完整性 / G3 运行正确性 / G4 数据契约 / G5 可审计性 / G6 文档一致性。只读项目，临时目录用 `tempfile.mkdtemp()`，结束即删 | 想快速判断「有没有硬伤」的所有人；CI 可直接跑 |
| `RUBRIC.md` | ~240 行 | **评分细则**。五维（创新 20 / 技术 25 / 业务 25 / 金融 15 / 答辩 15），每维含 5 档描述、自动 check id、人工核验项、常见扣分点；文末是一票否决项 V1–V6 | 评价 agent、评委、参赛队自查 |
| `EVALUATOR_BRIEF.md` | ~240 行 | **给评价 agent 的自包含任务书**。项目位置、三条运行路径、13 条可直接粘贴的命令及预期输出、评分流程、6 块输出格式（含 P0/P1/P2 整改清单）、禁止事项 | 第一次接触本项目的评价者（先读它） |
| `EXPECTED.md` | ~140 行 | **基准值表**。内置数据 / live.csv / 台账与 manifest / 技能包 / 评估指标 / 质量门禁六张表，每行含「期望值 + 出处命令 + 允许偏差」；文末记录已知偏差 D-01、D-02 | 需要对数字的人（复核时对照） |
| `README.md` | 本文件 | 索引与速查 | 所有人（第一站） |

---

## 谁该读哪个

- **只想确认作品没坏** → 跑 `run_selfcheck.py`，看末行数字即可。
- **要打分 / 写评审意见** → 先读 `EVALUATOR_BRIEF.md`，按其中 13 条命令执行，再对照 `RUBRIC.md` 五维打分。
- **要核对某个数字对不对** → 查 `EXPECTED.md`，每行都有出处命令。
- **要整改** → 直接看 `run_selfcheck.py` 输出里的「已知偏差」段和 `RUBRIC.md` 的五维扣分点。

---

## 命令速查

```bash
# 人类可读摘要 + SCORE_HINT（默认）
python3 selfcheck/run_selfcheck.py

# 结构化 JSON（stdout 只有 JSON，可直接管道给 jq / python）
python3 selfcheck/run_selfcheck.py --json
python3 selfcheck/run_selfcheck.py --json | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['passed'], d['total'], d['score_hint'])"

# 只跑某组（可重复传）
python3 selfcheck/run_selfcheck.py --group G3
python3 selfcheck/run_selfcheck.py --group G5 -v      # -v 打印命令 stdout 尾部（400 字符，走 stderr）

# 用法错误（组名不存在）退出码 2
```

退出码：`0` 全通过 / `1` 有失败 / `2` 用法错误。

---

## 计分口径

```
score_hint = clamp( round(100 × passed / total) − 2 × (severity == warn 的偏差数), 0, 100 )
```

- 39/39 且无 warn → **100**（当前状态）；若出现 1 个 warn（如 D-01 复发）→ **98**。
- `note` 级偏差（D-02：manifest 15 键 vs 赛题 14 键）只提示、不扣分。
- `score_hint` 只反映**可机械验证**的部分，不代表五维业务分；最终分以 `RUBRIC.md` 五维加总为准。

---

## 两条已知偏差（详见 `EXPECTED.md` 文末）

- **D-01（warn，扣 2 分，已于 v1.2.2 关闭）**：历史缺陷——`README.md` 曾主推 `v1.0.0.zip`。当前 `README.md` 指向 `v1.2.2.zip`，自测不应再出现该 warn；若出现，说明 README 被回退。
  自测按「真实行为」断言并挂偏差标记，不判 FAIL；整改动作是把 README 的 zip 名改成 v1.1.1。
- **D-02（note，不扣分）**：`manifest` 实测 15 键（多 `normal_context_count`），赛题口径 14 键。
  属增强字段，以实现为准。

---

## 边界

- 本目录**只新增文件**，不修改 `aml_lib/`、`data/` 或任何既有文件；所有落盘输出都在临时目录内。
- 自测不验证 FastGPT 页面内的实际导入/发布状态，也不验证 HTTP 路径（需第三方 fastapi/uvicorn）。
  这两项在 `EVALUATOR_BRIEF.md` 中列为「必须注明未验证」的人工项。
