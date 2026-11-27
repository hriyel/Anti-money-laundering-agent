# FastGPT 简介与使用教程

> 读者：会写 Python、没接触过 FastGPT 的工程师。目标：半天内能自己部署、跑通一个应用，并把一个技能包（Skill）接到 Agent 上。
> 本文依据 FastGPT 4.18 文档整理，文中菜单路径取自该版本文档；与你所用版本不一致时，以当前版本界面为准。

## 一、FastGPT 是什么

FastGPT 是**应用层**的大模型应用构建平台：把"提示词 + 知识库 + 工具 + 脚本"编排成一个可发布、可被 API 调用的应用。它解决的是**落地**问题——模型能答，但答得没依据、不能查库、不能跑代码、不能嵌进业务系统；FastGPT 补的正是这几块。

三件事它不是：**不是模型**（模型来自外部提供商，它只做渠道代理）、**不是推理引擎**（不训练、不微调、不做本地推理优化）、**不是向量数据库**（向量存到 pgvector / Milvus 等外部组件）。它自带的 AI Proxy 只是模型请求网关，负责渠道转发、负载均衡与调用日志。

反过来看边界：如果需求是单轮问答、不查内部资料、也不需要交付给非技术同事用，直接调模型 API 更省事。FastGPT 值钱的地方是"有私有资料、有固定流程、要交付出一个别人能点的入口"。

与 Dify、Coze 的一句话差别：三者都落在"可视化 RAG / Agent 编排"这同一格子里；FastGPT 的特点是工作流、对话 Agent、技能沙箱三种形态并存，且提供一套完整的 Docker Compose 私有化部署栈，可完全离线内网运行。逐项功能对比以各家官方文档为准。

版本与许可：社区版基于 Apache License 2.0，另附商用条款——个人学习、企业内部部署、单租户 BaaS 可以直接用；**对外提供多租户 SaaS、或去掉官方 LOGO/版权信息，需商业授权**。

社区版已经能干活：三种应用形态、系统工具 / HTTP 工具 / MCP 工具 / Agent 技能、免登录分享窗口、OpenAPI 与 MCP 发布、知识库的语义 + 全文 + 混合检索（RRF）与 Rerank 重排，都在社区版里。社区版缺的是"运营与治理"那一层：第三方渠道发布（飞书/企微/钉钉/公众号）、运行日志看板、应用批量评测、AI 辅助生成、网站知识库与第三方知识库同步、集合级权限、多团队空间、SSO、自定义域名。

## 二、核心概念地图

应用只有**三种形态**（官方"选择应用类型"页的口径），不是四种；插件、工具不是应用，是挂在应用上的能力。

| 形态 | 运行机制 | 适合什么 |
|---|---|---|
| 对话 Agent | 表单化：系统提示词 + 滑动窗口历史 + 知识库检索 + 工具调用，单轮往返 | 规章问答、手册查阅、轻量工具调用 |
| 对话 Agent V2 | ReAct 循环：自主拆解目标、调度内置能力（知识库、虚拟机、文件解析）、关联技能与自定义工具 | 开放任务、多源聚合、要跑脚本的分析 |
| 工作流 | 有向图调度，连线决定执行依赖，变量在节点间传递 | 审批链、数据管道、确定性流程 |

其余概念一句话：

- **知识库**：数据集 → 集合（collection）→ 分块（chunk）。建库时选索引模型（Embedding）与文本理解模型，检索可叠加全文检索与 Rerank，回答下方回显引用来源。
- **工具**：系统工具、HTTP 工具（把 REST 接口变成工具）、MCP 工具；工作流也能发布成**工作流工具**，声明入参出参后挂到 Agent 上。
- **技能（Skill）**：一个含 `SKILL.md` + 脚本的目录包，挂在 Agent 上，由模型按 `description` 自行决定何时在沙箱里执行。
- **应用调用**：工作流里用 Agent 标签页调起已建的对话 Agent V2，把局部开放任务委托出去。

```mermaid
graph LR
  KB[知识库<br/>数据集→集合→分块] --> A1[对话 Agent]
  KB --> A2[对话 Agent V2]
  T[工具<br/>系统/HTTP/MCP/工作流工具] --> A1
  T --> A2
  S[技能 Skill<br/>SKILL.md + 脚本] --> A2
  A2 --> WF[工作流<br/>应用调用 / Agent 节点]
  WF --> T
  A1 --> P[发布<br/>链接 / OpenAPI / MCP]
  A2 --> P
  WF --> P
```

## 三、部署与模型接入

官方一键脚本（Linux / macOS / Windows WSL，需已装 Docker 与 Compose V2）：

```bash
curl -fsSL https://get.docker.com | bash -s docker --mirror Aliyun   # 装 Docker
docker -v && docker compose version

FASTGPT_DEPLOY_BASE_URL=https://doc.fastgpt.cn \
  bash <(curl -fsSL https://doc.fastgpt.cn/deploy/install.sh)
```

脚本会引导你选版本、镜像源、向量库（默认 pg）、是否自动生成密钥，再填访问地址与端口；随后下载 `docker-compose.yml`、随机生成服务间 Token 与组件密码、检测宿主机 Docker socket。默认端口：FastGPT 3000、Sandbox Proxy 宿主机 3006（容器内 1006）。4.17.3 及以上初始 root 密码固定为 `123456`，首次登录须激活并改密。想固定文件就手动下载 `docker-compose.pg.yml` 走本地 compose 模式。云托管走 Sealos 应用市场，适合不想维护中间件的场景；但**技能需要沙箱服务**，自部署时要额外配 `FASTGPT_SANDBOX_PROXY_URL` 等地址，这点在选部署方式时就要想清楚。

栈里包含：主应用、插件服务、AI Proxy 模型网关、MongoDB（元数据与分块）、对象存储（原始文件）、PostgreSQL+pgvector（向量）。

### 可以不装 Docker 吗

可以不装，但要说清"谁的 Docker"：

| 走法 | 本机要不要 Docker | 说明 |
|---|---|---|
| 用已部署好的实例（Sealos 云模板 / 官方 SaaS / 单位已搭好的） | **不要** | 数据库、对象存储、沙箱都在云上；你只导入技能包、连云端口 |
| 源码跑本地开发（`pnpm dev`） | **要** | 官方 `deploy/dev/docker-compose.yml` 用来起 MongoDB、PG+pgvector 等依赖；FastGPT 主应用本身是 Next.js，Node 22+/24+、pnpm 10.x 即可 |
| 全手工裸机（brew 装 MongoDB / PostgreSQL+pgvector / MinIO） | 不要，但没人背书 | 环境变量指向自建依赖可行，升级、迁移、排障全靠自己 |

两个容易忽略的点：

1. **技能需要沙箱，沙箱需要容器运行时**。OpenSandbox Server + Volume Manager + Agent Sandbox Proxy 要挂载宿主机 Docker socket（OrbStack / colima 需换成实际 socket 路径），所以"完全不碰容器"在自托管形态里走不通——用云实例就绕开了。
2. macOS 上装 Docker 有更轻的替代：OrbStack、colima、podman-machine 都能跑 Compose，但都要注意上一条的 socket 路径。

模型接入（自部署在 `管理员 → 系统资源 → 系统模型`，社区版为 `管理员 → 系统模型`）：先切到**模型渠道**标签页 → 新增渠道 → 选协议类型（多数厂商可直接选 OpenAI 协议）、勾选模型、必要时配模型映射、填**代理地址**与 API 密钥 → 点"模型测试"批量验证 → 回**模型配置**点"启用"。

四个必踩的坑：

1. **代理地址填 BaseUrl，不是完整请求地址**。要不要带 `/v1` 取决于上游协议——百炼、多数 OpenAI 兼容网关需要写 `https://xxx/v1`，少写一段的典型症状是 404。
2. **语言模型和索引模型必须分别配**。系统至少各一个才能正常用；只配 LLM 会让知识库建不起来。
3. 换 Embedding 模型要重建索引，历史分块不会自动向量化。
4. MongoDB 开了认证却用默认连接串、pgvector 扩展没装，都会让容器起了但应用报错；先看容器日志再看应用日志。

## 四、30 分钟跑通第一个应用

1. 左侧导航栏 **知识库 → 右上角"新建" → "通用知识库"**，填名称，保留默认索引模型与文本理解模型，创建。
2. 进库后 **"新建/导入 → 文本数据集 → 本地文件"**，上传一份 txt/md；下一步"参数设置"用默认；"数据预览"里点开文件看**分块预览**是否切得合理；"确认上传"后等训练状态变"已就绪"。
3. 左侧 **工作台 → 新建 → Agent 类型选"对话 Agent"**，填名称，创建。
4. 应用配置里 **"AI 配置 → AI 模型"** 选一个可用对话模型；**知识库**区域点 **"+ 选择"** 勾上第 1 步的库；**提示词**里写清职责与边界，例如"只依据引用内容回答，未收录就说未收录"。
5. 右侧"调试预览"里问一句验证，回答下方会显示引用文件名。
6. 右上角 **"保存" → "保存并发布"**，填版本名；切到 **"发布渠道"** 标签页 → **"免登录窗口"** → **"创建新链接"**（可开"查看引用片段"）→ 拿到的 URL 就是可分享的问答页。

## 五、工作流入门

目标流程（7 个节点）：**流程开始 → HTTP 请求 → 条件判断 → 指定回复(A) / 指定回复(B)**，中间加一个 **变量更新** 记录状态，末尾一个 **AI 对话** 做兜底总结。

节点清单口径：流程开始、AI 对话、HTTP 请求、代码运行、文档解析、知识库搜索（含多库合并）、条件判断、变量更新、循环、并行、Agent、工具、应用调用、问题分类、表单输入、用户选择、指定回复、文本拼接、内容提取。

变量的三种来源，写进节点时用 `{{变量}}` 或输入 `/`、`{` 唤起变量选择器：

| 来源 | 位置 | 说明 |
|---|---|---|
| 流程开始输出 | 每个画布唯一 | `userChatInput`（用户问题）、`userFiles`（文件 URL 数组） |
| 全局变量 | 系统配置 → 全局变量 | `input` / `numberInput` / `select` / `switch` / `file` 等 12 种；`custom` 走 OpenAPI `variables` 传参，`internal` 只内部流转 |
| 系统变量 | 任意节点可引用 | `userId`、`appId`、`chatId`、`responseChatItemId`、`cTime`、`histories` |

HTTP 节点的三个要点：URL/Headers/Body 里都能插变量；返回值用 JSONPath（`$.data.list[0].name`）声明自定义输出端口；开启"报错捕获"后多出 `error` 与 `system_httpRawError` 两个端口，可接异常分支。非 2xx 且响应体无 `message`/`msg` 时，节点错误文本会附上响应体截断片段（最多 2000 字符）。

连线的状态只有三种：`waiting`、`active`、`skipped`。条件判断选中 A 分支时，B 分支整条链路被标记 skipped 并级联传播——这就是为什么"没走的分支不会报错"。另外调度器对单次请求有最大节点执行步数上限（Step Quota），循环写错时的表现是"达到预算后终止并记录"，不会真的挂死。

## 六、技能（Skill）模块详解

技能是本项目落地的关键，也是 FastGPT 里最"工程"的一块：它把"提示词规范 + 脚本 + 模板"打包成一个目录，Agent 按需在**隔离的虚拟机沙箱**里跑你的代码，`stdout` 直接作为该步骤的观察结果回到模型。

前置条件先说清：技能依赖**执行服务提供的沙箱工作区**（如 OpenSandbox / Sealos Devbox）。4.18 起 Code Sandbox 改由后台"子服务配置"管理，**未配置时默认关闭**，需要填服务地址与 Token 才能用；社区版部署技能前先去后台确认这一项，否则技能页起不来工作区。

**目录结构**（`skills/` 必须在包根，这是硬约束）：

```
/
├── skills/                     # 必须
│   ├── aml-screen/
│   │   ├── SKILL.md            # 必须
│   │   └── run.py
│   └── aml-explain/
│       ├── SKILL.md
│       └── explain.py
├── entrypoint.sh               # 可选，沙箱初始化
├── requirements.txt            # 可选
├── package.json                # 可选（Node）
└── .gitignore                  # 推荐
```

**SKILL.md**：YAML Frontmatter 只有两个字段——`name`（小写字母/数字/连字符，包内唯一）与 `description`（Agent 据此判断是否调度，写触发词最有价值）。正文要写清输入参数格式、业务逻辑、**可直接复制的执行命令**与预期产物：

````markdown
---
name: aml-screen
description: 零售客户反洗钱异常行为甄别。输入交易流水 CSV 或使用内置演示数据，输出高风险账户清单与证据链报告。当用户提到"反洗钱""可疑交易""账户筛查""快进快出"时使用。
---

# 反洗钱异常行为甄别

## 输入
`--input <path>` / `--url <url>` / `--builtin` 三选一。

## 执行
```bash
python3 skills/aml-screen/run.py --builtin
```

## 输出
stdout 为 Markdown 报告；完整报告写入 out/aml_report_<时间戳>.md。
````

一个技能包可以放多个技能目录，Agent 关联一次就能读到全部 `description` 并自行挑用；同一 `versionId` 在一个虚拟机里只初始化一次，多轮对话共用同一工作区。

**脚本约定**：入口脚本把 Markdown 报告打到 stdout，把大文件写盘。别在 stdout 里刷日志——调试信息走 stderr，模型只读 stdout。

**entrypoint.sh 三条铁律**（官方文档的硬指标）：超时 **30 秒**且**失败/超时不阻断主流程**；执行输出上限 **8 KiB**（服务日志另截断 4000 字符）；成功执行过的 `versionId` 记在虚拟机 `~/.fastgpt/runtime/state.json` 里，同一虚拟机后续对话**跳过初始化**，发布新版本才会重跑。另外：**技能编辑模式下 entrypoint.sh 不会自动执行**，要在编辑器底部"终端"手动跑。

**导入 → 调试 → 发布 → 关联**全链路：

1. **工作台 → 技能**，右上角 **"导入"**（空状态是"导入已有技能"卡片），上传 ZIP，系统自动解压还原文件。
2. 三栏 Web IDE：中间"文件配置"树、右侧编辑器、底部"终端"、左侧智能体调试面板。改动自动保存，**即改即生效**，不打包不重启。
3. 调试面板发一句话触发技能，展开"虚拟机/执行命令"核对真实入参与输出。
4. 右上角 **"发布"** → 填版本名（如 `v1.0.0`）→ 生成**不可变快照**。调试区改动与生产隔离，应用的永远只有已发布版本。误发可点时钟图标在"历史版本"里回退。
5. 打包会合并系统默认忽略规则（`node_modules`、`.venv`、`dist`、`__pycache__` 等）与根 `.gitignore`；`.env` **不在**默认排除清单里，必须自己写进 `.gitignore`。发布前可用"导出配置"导出 ZIP 检查体积与内容。

运行时：技能解压到 `./projects/<versionId>/`，沙箱默认提供 Python 3 与 Node 运行时及标准库。

## 七、把技能接进 Agent 与外部系统

**关联技能**：对话 Agent V2 编辑页左侧 **"关联技能" → "+ 选择"**，勾选已发布技能并确认虚拟机配置；关联期间虚拟机会保持开启。工作流里则是画布 `+` → **Agent 标签页**，添加已绑定该技能的对话 Agent V2（应用调用节点）。

自然语言触发示例（写进提示词，越具体越好）：

- "用户给了一段交易流水或说要做反洗钱筛查时，调用 `aml-screen` 技能，用法 `python3 skills/aml-screen/run.py --builtin`。"
- "用户上传 CSV 拿到链接后，把链接传给 `--url`，不要自己读文件。"
- "需要解释某个账户为什么被标记时，改用 `aml-explain` 技能，输出该账户的证据链。"

**HTTP 工具**：工作台 → 我的工具 → 右上角"新建" → HTTP 工具 → 创建方式选"批量创建"，粘贴 OpenAPI 3.0 / Swagger JSON（或 YAML、或从 URL 导入），同服务多接口共享 Base URL 与鉴权头；也可"手动创建"（curl 导入或填表）。鉴权支持无鉴权、Bearer、Basic、自定义 Header，密钥留在服务端配置、不作为模型入参。非 2xx 时**下游响应正文会写进工具错误消息**，排障看这里。

**API 调用**：先在"发布渠道 → API 访问"建密钥（4.18 起分**应用 Key** 与**个人密钥**：应用 Key 绑定单个应用，调用无需传 `appId`）。对话补全推荐 `/api/v2/chat/completions`，`/api/v1/chat/completions` 保留兼容：

```bash
export ORIGIN='https://your-fastgpt.example.com'
export KEY='YOUR_APP_API_KEY'
export APP='YOUR_APP_ID'      # 应用 Key 可省略

curl --fail-with-body "$ORIGIN/api/v2/chat/completions" \
  -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' \
  --data @- <<EOF
{"appId":"$APP","stream":false,"messages":[{"role":"user","content":"筛一下内置演示数据"}]}
EOF
```

OpenAI 兼容 SDK 把 base URL 设成 `https://your-host/api/v2`（v1 老接口为 `/api/v1`），body 里显式传 `appId`；需要区分终端用户时传 `customUid`（映射到工作流 `userId`）。

**发布为 MCP Server**：工作台 → **MCP 服务** → 创建，命名并"暴露的应用 → 管理"里挑应用、填工具名与描述 → "开始使用"拿地址（社区版入口是否展示，以当前版本界面为准）。默认 Streamable HTTP，可接入 Cursor、Cherry Studio 之类客户端；私有化部署另有独立 SSE 服务。团队所有者可开**身份代理**，用请求头 `x-fastgpt-auth-proxy-username` 指定代谁执行。

## 八、本项目三分钟上手 + 常见坑

技能包已经打好，**直接导入这个文件即可**：`dist/fastgpt-skill-aml-screen-v1.2.3.zip`（21 个文件、约 273 KB、内置 8,000 笔演示 CSV、纯标准库；历史版本包已移入 `release/archive/`，`dist/` 只放当前版本）。

改了代码需要重建时才自己打包（**zip 根必须是 `skills/`，不要多套一层目录**）：

```bash
cd /Users/hriyel/Documents/deepseek/aml-comp
python3 scripts/build_skill.py                       # 产出 dist/fastgpt-skill-aml-screen-v1.2.3.zip
unzip -l dist/fastgpt-skill-aml-screen-v1.2.3.zip | head
```

导入后在技能终端里先本地跑一遍（期望输出：8,000 笔 / 603 户 / 高风险 10 户 / 中风险 9 户 / 低风险 1 户 / 「疑似正常经营 1 户」，并写出一份 `out/aml_report_<时间戳>.md`）。想在宿主机上先验证包内容，解压到临时目录再跑：

```bash
cd /tmp && rm -rf aml-check && mkdir aml-check && cd aml-check
unzip -q /Users/hriyel/Documents/deepseek/aml-comp/dist/fastgpt-skill-aml-screen-v1.2.3.zip
python3 skills/aml-screen/run.py --builtin
```

要在本机演示 HTTP 工具这条备选路径（FastGPT 必须能访问该地址，同机部署才行）：

```bash
cd /Users/hriyel/Documents/deepseek/aml-comp
uvicorn service.app:app --host 127.0.0.1 --port 8077
curl -s http://127.0.0.1:8077/health
# 再把 fastgpt/http-tool-openapi.json 整体粘进「我的工具 → 新建 → HTTP 工具 → 批量创建」
```

坑清单：

| 坑 | 表现 | 处理 |
|---|---|---|
| 沙箱无外网 | `pip install` 卡死或失败 | 只用标准库；依赖必须在 `entrypoint.sh` 里且允许失败 |
| stdout 超 8 KiB | 报告被截断 | 大报告写文件，stdout 只留摘要；本项目默认 20 户约 3.6 KB，`--max-alerts 60` 已达 8.1 KB，逼近上限 |
| 中文 CSV 带 BOM | 首列表头变成 `\ufeff交易编号` | 用 `encoding="utf-8-sig"` 读 |
| 端口冲突 | 3000 被占 → 起不来；8077 被占 → 工具超时 | 改 `FASTGPT_PORT`；换端口后同步改 OpenAPI 里的 `servers` |
| 模型渠道 BaseUrl | 全模型 404 | 按上游协议决定是否加 `/v1` |
| 技能版本不可变 | 改了代码线上没变化 | 重新"发布"生成新版本，再确认应用侧也发布了 |
| 编辑模式不跑 entrypoint | 以为环境没初始化 | 在"终端"里手动执行一次 |

## 参考来源

- [FastGPT 文档站](https://doc.fastgpt.cn)
- [Skill 技能简介](https://doc.fastgpt.cn/guide/build/skill/intro)
- [Skill 包格式与运行时规范](https://doc.fastgpt.cn/guide/build/skill/package-reference)
- [技能初始化脚本](https://doc.fastgpt.cn/guide/build/skill/initialization)
- [技能开发与调试](https://doc.fastgpt.cn/guide/build/skill/development)
- [版本与发布](https://doc.fastgpt.cn/guide/build/skill/version)
- [在 Agent 中使用 Skill](https://doc.fastgpt.cn/guide/build/skill/integration)
- [选择应用类型](https://doc.fastgpt.cn/guide/getting-started/application-types)
- [快速上手：首个问答应用](https://doc.fastgpt.cn/guide/getting-started/quick-start)
- [社区版介绍与能力对比](https://doc.fastgpt.cn/guide/version/opensource/intro)
- [Docker Compose 部署](https://doc.fastgpt.cn/self-host/deploy/docker)
- [模型配置说明](https://doc.fastgpt.cn/self-host/config/model/intro)
- [模型提供商](https://doc.fastgpt.cn/guide/workspace/models)
- [RAG 检索增强工程](https://doc.fastgpt.cn/guide/dataset/rag)
- [工作流核心机制](https://doc.fastgpt.cn/guide/build/workflow/intro)
- [全局变量与系统变量](https://doc.fastgpt.cn/guide/build/workflow/variables)
- [HTTP 请求节点](https://doc.fastgpt.cn/guide/build/workflow/nodes/http)
- [创建和调试 HTTP 工具](https://doc.fastgpt.cn/guide/build/tools/http_tools)
- [通过 API 访问应用](https://doc.fastgpt.cn/guide/build/publish/openapi)
- [API 入门：完成首次请求](https://doc.fastgpt.cn/openapi/intro)
- [MCP 发布](https://doc.fastgpt.cn/guide/build/publish/mcp_server)
