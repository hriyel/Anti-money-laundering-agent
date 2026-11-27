# FastGPT 接入手册（照着做就能跑）

本手册给三种接入方式：**A 技能包 ZIP（主路径）**、**B HTTP 工具（次路径）**、**C 离线演示页（兜底）**。三条路径共用同一套引擎 `aml_lib/`，结论一致。

## 〇、前置条件

- FastGPT 需支持「技能（Skill）」能力，本文以 v4.18 文档口径为准；工作台入口为登录后的「工作台」，技能与工具分别在「技能」「我的工具」下（不同版本菜单层级可能略有差异，**以实际版本为准**）。
- 技能沙箱默认提供 Python 3 与标准库；本技能包**零第三方依赖**，不需要联网安装。
- **沙箱是硬前置**：v4.18 起技能执行依赖后台「子服务配置」中的 Code Sandbox（需填沙箱服务地址与 Token），未配置时技能工作区无法启动、`run.py` 不会被执行。上台前先在设置里配好并试跑一次；若现场没有沙箱，改走路径 B（HTTP 工具），功能等价且不依赖沙箱。
- 技能包目录必须在 ZIP 根层包含 `skills/`，技能名 `aml-screen`、`aml-explain` 必须与 `SKILL.md` 的 `name` 一致。
- 本地已装 Python 3.10+；仓库根为 `/Users/hriyel/Documents/deepseek/aml-comp`。

## 一、路径 A：技能包 ZIP 导入（推荐）

**1. 打包。** 在仓库根执行：

```bash
python3 scripts/build_skill.py
# 产出 dist/fastgpt-skill-aml-screen-v1.2.2.zip（21 个文件 / 273 KB；历史版本包已移入 release/archive/，dist/ 只放当前版本）
```

脚本会把 `aml_lib/` 与 `data/demo.csv`（8,000 笔，12 类场景全覆盖）复制进包，**答案表不进包**（标签隔离）。ZIP 根层结构：`skills/aml-screen/{SKILL.md,run.py}`、`skills/aml-explain/{SKILL.md,explain.py}`、`aml_lib/`、`data/demo.csv`、`entrypoint.sh`、`requirements.txt`。

**2. 导入。** 工作台 → 技能 → 新建／导入 → 选择上面的 ZIP。

**3. Web IDE 自检。** 在技能编辑器的终端里执行：

```bash
python3 skills/aml-screen/run.py --builtin
```

预期 stdout（Markdown 摘要）：`## 筛查完成` → 交易笔数 8,000、涉及账户 603、高风险 10 / 中风险 9 / 低风险 1（默认最多输出 20 条）、耗时亚秒级、规则命中 `R05×36，R07×28，R06×27…`，随后是告警账户表与"仅模型提示"清单，最后提示报告已写入 `out/latest.md`、`out/latest.json`。

单账户展开验证：

```bash
python3 skills/aml-explain/explain.py --builtin --account AC000020
```

预期输出该账户画像、命中规则 `R01`（24 小时内向 8 个不同对手转出 8 笔、合计 40.05 万元）、资金往来路径表与核查建议。

**4. 发布。** 点「发布」生成不可变版本；**未发布的应用侧关联不生效**。注意：编辑模式下 `entrypoint.sh` 不会自动执行，需要时在终端手动跑一次。

**5. 关联。** 打开对话 Agent V2 编辑页 → 「关联技能」→ 勾选刚发布的版本。

**6. 验收提示词。** "帮我筛查这份流水里的可疑账户，时间窗口 24 小时，重点看集中转入后分散转出。" 预期 Agent 调用技能、转述摘要，并在追问时引用证据链。

## 二、路径 B：HTTP 工具（OpenAPI 导入）

**1. 启动服务。**

```bash
uvicorn service.app:app --host 127.0.0.1 --port 8077
curl -s http://127.0.0.1:8077/health
```

接口：`/v1/aml/screen`、`/v1/aml/explain`，单文件上限 20 MB（超限返回 413），参数非法返回 400。

**2. 导入工具。** 工作台 → 我的工具 → 新建 → HTTP 工具 → 批量创建 → 粘贴 `fastgpt/http-tool-openapi.json`（OpenAPI 3.0.3，`operationId` 为 `amlScreen`／`amlExplain`）。若 FastGPT 跑在 Docker 或云端，`127.0.0.1` 指向容器自身而不是你的宿主机，需换成宿主机可达地址（**以实际部署为准**）。

**3. 调试。** 先用一份小 CSV 验证响应结构；非 2xx 时 FastGPT 会把响应正文写进工具错误消息，直接看报错即可。

**4. 编排。** 工作流里加「HTTP 请求」节点（传文件链接或 CSV 文本），或把工具挂到「Agent」的工具节点上，由模型决定何时调用。

## 三、路径 C：离线演示页（兜底）

不起 FastGPT 也能演示：

```bash
python3 -m http.server 8080        # 仓库根执行
# 浏览器打开 web/index.html
```

`web/index.html` 是单文件、零外网依赖的演示页，适合网络或平台故障时现场救场。

## 四、三条路径对比

| 维度 | A 技能包 ZIP | B HTTP 工具 | C 离线演示页 |
|---|---|---|---|
| 部署成本 | 最低（导入即用） | 中（需常驻服务与可达地址） | 最低（静态文件） |
| 离线能力 | 强（沙箱内本地跑） | 弱（依赖服务在线） | 强 |
| 演示效果 | 好（Agent 自然语言调度） | 好（工作流可视化） | 一般（页面直出） |
| 主要风险 | ZIP 结构不符 / 沙箱缺 python3 | 端口、网络、跨容器地址 | 不体现 Agent 能力 |
| 推荐场景 | 答辩主路径 | 需要真实文件流与工作流编排 | 现场兜底 |

## 五、常见故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 技能发布后应用里看不到 | 未发布或未关联 | 先「发布」，再到 Agent 编辑页「关联技能」 |
| `python3: command not found` | 沙箱镜像缺 Python | 换带 Python3 的沙箱镜像；本地先跑通再导入 |
| 导入报结构错误 | ZIP 根层没有 `skills/` | 用 `python3 scripts/build_skill.py` 重新打包，勿手动压缩外层目录 |
| `--builtin` 报"内置演示数据不存在" | 包里没有 `data/demo.csv` | 重新打包；构建脚本会把演示数据复制进包 |
| `--url` 下载失败 | 链接过期、需鉴权、沙箱出网受限 | 改用 `--input` 本地路径，或让用户重新上传取新链接（下载超时 60 秒） |
| 大文件超时 / 413 | 超过 20 MB 或耗时过长 | 按时间窗或客户号切片后再跑；>10 万行时引擎会主动提示分片 |
| stdout 被截断 | 沙箱对单次输出有上限 | 让 Agent 读取 `out/latest.md` / `out/latest.json` 取完整结论 |
| 结果与上次不一致 | 数据或参数变了 | 固定 `--window-hours/--sensitivity/--min-score`，报告里记录参数与数据版本 |
| 端口被占用 | 8077 已被其它进程使用 | 换端口启动，并同步修改工具的 Base URL |

## 六、参数速查

`--builtin` / `--input <path>` / `--url <url>` 三选一；`--window-hours`（默认 24）、`--amount-threshold`（默认 100000）、`--sensitivity low|medium|high`、`--max-alerts`（默认 20）、`--min-score`（默认 50）、`--out`（默认 `out/`）、`--json`。单账户展开用 `--account <账号>`、`--max-rows`（默认 40）、`--out`。所有参数以 `fastgpt/aml-skill/skills/aml-screen/SKILL.md` 与 `skills/aml-explain/SKILL.md` 为准。
