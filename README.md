# 零售客户反洗钱异常行为甄别 Skill

农行杯金融AI智能体开发大赛 · 赛道三① · 零售客户反洗钱异常行为甄别技能模块

**一句话**：把一份零售客户交易流水，变成一份"可疑账户 + 可回溯证据链"的核查线索清单——规则引擎 R01–R12 为主通道，图分析与无监督异常分做交叉印证，风险融合后输出分级告警，每条结论都能点回具体交易。整个技能以 FastGPT Skill 包形式交付，零第三方依赖，导入即用。

## 交付物一览

| 交付物 | 路径 | 用途 |
|---|---|---|
| FastGPT 技能包 | `dist/fastgpt-skill-aml-screen-v1.4.0.zip` | 工作台 → 技能 → 导入 ZIP，主路径 |
| 技能源码 | `fastgpt/aml-skill/` | `skills/aml-screen`、`skills/aml-explain`、`entrypoint.sh` |
| 核心引擎 | `aml_lib/` | 校验、特征、规则、图分析、融合、报告，纯标准库 |
| HTTP 服务 | `service/app.py` | `uvicorn service.app:app --port 8077`，次路径 |
| OpenAPI 描述 | `fastgpt/http-tool-openapi.json` | FastGPT「HTTP 工具 → 通过 OpenAPI 导入」 |
| 离线演示页 | `web/index.html` | 单文件、无外网依赖，现场兜底 |
| 评估脚本 | `eval/evaluate.py` | 账户级/交易级 P·R·F1 + E1–E4 消融 |
| 参赛方案 | `docs/参赛方案.md` | 主文档 |
| 接入手册 | `docs/FastGPT接入手册.md` | 三条落地路径的操作步骤 |
| 答辩脚本 | `docs/答辩演示脚本.md` | 5 分钟现场逐秒稿 |

## 快速开始（本地，不依赖 FastGPT）

```bash
cd aml-comp
python3 -m aml_lib.cli --input data/zh_retail.csv --out out --show-alerts 10   # 跑一次筛查
python3 -m aml_lib.cli --builtin --show-alerts 5                             # 用内置演示集跑一次
python3 eval/evaluate.py --data data/zh_retail.csv \
        --labels data/zh_retail_account_labels.csv --out eval/results        # E1/E2/E4 消融
python3 eval/eval_actor.py                                                  # 角色口径（主控/通道/对手）
python3 eval/eval_e3.py                                                     # E3 压力集 + 交易级指标
python3 -m unittest discover -s tests                                       # 283 条单元测试
python3 scripts/build_skill.py                                               # 重新打包技能包
```

演示三步：

```bash
uvicorn service.app:app --host 127.0.0.1 --port 8077     # 终端 1：起服务
open web/index.html                                       # 浏览器：演示台（或经 http://127.0.0.1:8077/ 访问）
```

## 目录结构

```
aml-comp/
├── aml_lib/            # 核心引擎（零依赖）：dataio/features/rules/graph/fusion/report/screen/explain/cli
├── fastgpt/
│   ├── aml-skill/      # Skill 包源码（skills/*、entrypoint.sh、requirements.txt、内置演示数据）
│   └── http-tool-openapi.json
├── service/app.py      # FastAPI：/health、/v1/aml/screen、/v1/aml/explain
├── web/index.html      # 离线单页演示台
├── eval/               # 评估脚本与结果（eval/results/）
├── data/               # 模拟数据 + 答案表（答案表不进技能包）
├── scripts/            # build_skill.py 等构建脚本
├── docs/               # 设计笔记、参赛方案、接入手册、答辩脚本
└── dist/               # 打包产物
```

## 判定口径（与方案 PDF 一致）

- **规则 R01–R13**：分散转出 / 集中转入 / 阈值规避 / 睡眠户激活 / 快进快出 / 循环转账 / 多层接力 / 集散组合 / 群组对倒 / 现金通道 / 跨行跨币种 / 行为基线偏离 / 集群接力过账。
- **观察窗口** W=24h（可调 48h 现场对比），**阈值** M=100,000 元，现金 θ=50,000，划转 θ=500,000，睡眠期 D=90 天；快进快出为 24 小时窗口、窗口转出÷累计流入 ≥80%。
- **风险分** = min(100, 最高规则基础分 + R08 组合 +20 + 多规则命中加成 +10（命中 ≥3 条）+ R06 环成员 +12 + 无监督加成 10/20)；等级 **高 ≥80 / 中 60–79 / 低 40–59**，低于 50 不输出。
- **可解释性**：每条告警携带"事实描述 + 资金路径 + 时间区间 + 涉及交易"，可直接作为可疑交易报告素材。

## 合规边界

- 数据最小化、脱敏；技能在沙箱内本地执行，不外传数据。
- 结论一律表述为"线索 / 疑似 / 建议复核"，不直接断言洗钱。
- AI 承担初筛与证据整理，最终定性由人工复核完成；误报可解释、可回溯。

## 回滚复核（2026-12-05）

2026-12-05 会话中的 R01 周期性豁免、R05 分母/留存期改造、组合分类加权实验均已回滚，不属于当前 v1.4.0。实验期的「289 条单测」「36 告警 / FP 6 / Precision 83.3%」等结论一律作废，不得作为当前能力或交付证据引用。

当前基线经独立复跑确认：

- 全量单元测试 **283 条通过**；机械自测 `scripts/selftest.py` **13/13**，score_hint=100，skip=0。
- 演示接口 `data/live.csv`：**1,199 笔 / 57 户 / 9 告警（高 5 / 中 2 / 低 2）**。
- `real_120k` 全量：**140 告警 / TP 30 / FP 110 / FN 0，Recall 1.000**；Top-60 队列：**60 告警 / TP 30 / FP 30，Precision 0.500 / Recall 1.000**。
- 上述指标均来自合成数据，阈值仍需独立真实流水校准，不得外推为生产效果。

## 本轮变更摘要（v1.3.0 → v1.4.0，2026-11-29）

**WP-7 ~ WP-12（第三轮，详见 `docs/requirements-and-design/2026-11-28-aml-comp-问题清单与评价自测.md`）**：WP-7 基线指纹迁 `eval/baseline/manifest.json` 单一事实源（未命中显式 skip 且 selftest 判红）；WP-8 新增 R13 团伙簇规则，zh_retail 召回 R 0.3918→0.9942（192/TP170/FP22/FN1，P0.8854/F1 0.9366）；WP-9 覆盖率门槛 fail_under=62.63（新口径含 scripts/，分两步走）+ CI 吞码修复；WP-10 护栏余量（rank_history 漂移判红、ts_dist 5-seed 阈值收紧、Top-N 敏感性与 M6 决策材料）；WP-11 摘要透明度（三行计数、skip 标「不完整」）；WP-12 收尾（契约数字校正、网格上界 200→140、版本对齐）。unittest 92→122 项。R13 为行为破坏性变更，故版本 bump 至 v1.4.0。**M4 补测（2026-11-30）**：dataio/ledger 核心逻辑测试 46 项，unittest 122→184，总覆盖 62.64%→70.77%，fail_under 62.63→70.76；**M4 二批（2026-11-30）**：scripts/ 六文件补测 99 项，unittest 184→283，总覆盖 70.77%→90.32%，fail_under 70.76→90.31（第三步落地，scripts/ 覆盖 0%→99.7%，`selftest.py` 37.15% 按设计不测全）。

**dist 交付策略（L3 决议：「git rm 或保留」二选一已定）**：**仅保留当前版本**技能包 zip；历史包（v1.2.3、v1.3.0）归档 `/tmp` 并 `git rm`，需要时从 git 历史取回。v1.3.0.zip 为 R13 之前的快照，不代表当前引擎。

## 本轮变更摘要（v1.2.3 → v1.3.0）

**T1–T7 改造**（第一轮，详见 `docs/交接文档.md` 第十一节）：T1 互斥降分——结构类证据/多规则/快出比例过高等情形禁止降分、家庭群门槛 3→4 户；T2 报告新增 3.1 口径声明（人工队列与全量口径并列）；T3 队列配额放宽 `max_alerts` 20→60（门槛 50 不动）；T4 环形加成 `CYCLE_MEMBER_BONUS=12`；T5 生成器时间戳改对数正态抖动；T6 新增十二类手法场景 S01–S12；T7 特征缓存修复性能热点（88.4s → 2.17s）。其中 T1/T3/T4 为行为破坏性变更，故版本 bump 至 v1.3.0。

**第二轮收尾**（防呆与一致性）：技能包副本 `fastgpt/aml-skill/aml_lib/` 与主库整体同步，自测新增 `skill_copy_sync` 逐文件一致性闸门防再分叉；交易级标签表改名 `real_120k_txn_labels.csv`，`eval/evaluate.py` 误用时在报错中给出「改用 real_120k_account_labels.csv」的纠正指引；技能包入口 `run.py --max-alerts` 默认值对齐主库 60；报告无标签分支补禁止性说明（告警数不得单独对外引用）。
