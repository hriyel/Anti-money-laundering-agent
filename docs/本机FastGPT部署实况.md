# 本机 FastGPT 部署实况（2026-11-23 完成）

> 对象：/Users/hriyel 这台 Mac（Apple Silicon M5 / 16 GB / OrbStack）
> 部署目录：`~/fastgpt`，编排文件 `~/fastgpt/docker-compose.yml`

## 一、现状：全栈已跑通

| 项 | 值 |
|---|---|
| 访问地址 | **http://localhost:3000** |
| 初始账号 | `root` / `123456`（首次登录强制激活改密，按页面提示设新密码） |
| 登录验证码 | 图形验证码，需人眼识别（接口 `POST /api/support/user/account/login/verification/captcha`，要求 `challenge` 字段，无法脚本化绕过） |
| AI Proxy 管理页 | **http://localhost:3001**（已加端口映射，仅本机可访问） |
| 沙箱代理 | 宿主机 `3006` → 容器 `1006`，`http://localhost:3006/health` 返回 `OK` |
| 运行容器 | 12 个：app / plugin / mongo / pg / redis / rustfs / code-sandbox / agent-sandbox-proxy / opensandbox-server / volume-manager / aiproxy / aiproxy-pg |

## 二、已修的两个故障（换机器要重做）

### 1. install.sh 生成 compose 的密码占位符 bug（阻塞性）

生成的 `docker-compose.yml` 第 170 行副本集初始化脚本写的是字面占位符：

```
mongosh --quiet -u myusername -p mypassword --authenticationDatabase admin /data/initReplicaSet.js
```

而真实 root 密码在 `MONGO_INITDB_ROOT_PASSWORD` / healthcheck 里是另一串。结果：认证永远失败 → `rs.initiate()` 执行不到 → mongo 一直 `unhealthy` → FastGPT 因依赖 mongo 而起不来。

**修复**：把该行 `-p mypassword` 换成真实密码（本机为 `105079b9aea2f34b18e927d685132352`），然后 `docker compose up -d fastgpt-mongo`。原始文件备份在 `~/fastgpt/docker-compose.yml.bak2`。

验证：`docker exec fastgpt-mongo mongosh --quiet -u myusername -p <密码> --authenticationDatabase admin --eval 'rs.status().ok'` → `1`。

### 2. 镜像源不可达

Docker Hub 官方域名在本机完全不通（`registry-1.docker.io` / `auth.docker.io` 均超时），已把 compose 里 `docker.m.daocloud.io/` 前缀替换为 `docker.1panel.live/`。

`fastgpt-agent-sandbox:v0.4.0` 拉取失败可忽略——它只出现在 `profiles: [prepull]` 的占位服务里，不在默认启动集内；沙箱走 `AGENT_SANDBOX_PROVIDER=opensandbox`，用的是 opensandbox 的三个镜像。

## 三、沙箱配置（导入技能包前必须填）

FastGPT 后台 → **子服务 → Agent Sandbox**：

| 字段 | 填入值 |
|---|---|
| WebSocket 地址 | `ws://localhost:3006` |
| 文件预览代理 | `http://localhost:3006` |
| 共享密钥 | `37eee65c907997b509bf3f554c519f51cde697435de03ae75a83b7997f557569` |

（本机 compose 顶部 anchors 里是这几个值；密钥 64 字符，满足 ≥32 要求。）

再确认 → **子服务 → 代码沙箱**：地址同上，Token 同上（若页面把两者分开）。

## 四、模型接入（技能本身不需要 LLM，对话演示需要）

技能沙箱执行的是纯 Python 脚本，**不调大模型**；但要让「对话 Agent 听懂你说『帮我筛一下可疑账户』再调用技能」，必须配一个语言模型。

本机 Ollama 已装 `qwen2.5:3b`（够用）、`qwen2.5:1.5b`：

1. 打开 **http://localhost:3001** → 用 compose 里的 `ADMIN_KEY` 登录
2. 渠道 → 新建 → 类型 OpenAI 兼容
   - BaseUrl：`http://host.docker.internal:11434/v1`
   - 模型：`qwen2.5:3b`
   - Key：随便填（Ollama 不校验）
3. 回到 FastGPT **http://localhost:3000 → 模型配置**，确认 `qwen2.5:3b` 出现在可选列表并设为默认语言模型

> 知识库/向量检索还需 embedding 模型（如 `ollama pull bge-m3`）。本参赛作品**不用知识库**，可跳过。

## 五、导入并验收技能包（4 步）

1. `http://localhost:3000` → 工作台 → **技能** → 新建/导入 → 选 `~/Documents/deepseek/aml-comp/dist/fastgpt-skill-aml-screen-v1.2.2.zip`（历史版本包已移入 `release/archive/`，`dist/` 只放当前版本）
2. 发布该版本（版本不可变，发布后才进入应用可选列表）
3. 新建「对话 Agent」→ 关联 `aml-screen` 技能 → 问：**「用内置演示数据跑一次反洗钱筛查」**
4. 验收标准（与本地一致）：

| 指标 | 期望值 |
|---|---|
| 交易笔数 | 8,000 |
| 账户数 | 603 |
| 高风险 / 中风险 | 10 / 10 |
| 耗时 | < 3 秒（本地 0.32 秒） |

失败兜底：若页面提示「未配置虚拟机」，说明沙箱没配好 → 回第三节；急用可改走 HTTP 工具路径（`uvicorn service.app:app --port 8077` + 导入 `fastgpt/http-tool-openapi.json`）。

## 六、日常启停

```bash
export PATH="/Applications/OrbStack.app/Contents/MacOS/xbin:$PATH"
cd ~/fastgpt

docker compose up -d      # 启动（OrbStack 重启后必做）
docker compose ps         # 看状态
docker compose down       # 停止（保留数据）
docker compose down -v    # 停止并删数据卷（会丢全部配置，慎用）
docker logs -f fastgpt-app
```

**注意事项**

- OrbStack 在系统休眠后会自行退出，`docker.sock` 消失、所有容器消失。回来后先 `open -a OrbStack`，等 10 秒再 `docker compose up -d`；数据卷不会丢。
- docker CLI 不在 PATH，必须带上面的 `export PATH=...`。
- 磁盘占用约 4 GB 镜像 + 数据卷增长。

## 七、与「云端/Sealos」路线的取舍

- 本机这套是**完整可控**的（沙箱、密钥、数据都在本地），答辩演示最稳。
- 云端的 Sealos 模板因未提供沙箱而拦技能导入，只适合走 HTTP 工具路径。
- 两条路都用同一个技能包 ZIP，换环境不需要改代码。

## 八、沙箱镜像缺口的解法（2026-11-25 补）

**现象**：导入技能后页面卡在「沙箱正在升级中 / 沙箱启动中 (1/2)」。

**根因**（`docker logs fastgpt-opensandbox-server` 铁证）：

```
error=404 ... "No such image: registry.cn-hangzhou.aliyuncs.com/fastgpt/fastgpt-agent-sandbox:v0.4.0"
```

它是**沙箱运行镜像**（对应 `AGENT_SANDBOX_OPENSANDBOX_IMAGE`），不是可选的 prepull 占位——之前把它当"无关占位"判断错了。该 tag 从阿里云杭州源拉取长期停滞（20 分钟以上无进展）。

**解法**：用已有镜像打 tag，零额外下载：

```bash
docker tag registry.cn-hangzhou.aliyuncs.com/fastgpt/fastgpt-code-sandbox:v5.0.0 \
           registry.cn-hangzhou.aliyuncs.com/fastgpt/fastgpt-agent-sandbox:v0.4.0
```

**依据**：`fastgpt-code-sandbox:v5.0.0` = Debian 13 + Python 3.13.5 + Node 24.22.1；沙箱只要"能跑 Python 的 Linux 环境"，execd 由 opensandbox 注入，不依赖基础镜像内容。

**自检命令**（返回 `Running` 即沙箱可用）：

```bash
docker exec fastgpt-app sh -c 'curl -s -X POST http://fastgpt-opensandbox-server:8090/v1/sandboxes \
 -H "Content-Type: application/json" -H "OPEN-SANDBOX-API-KEY: fastgpt-opensandbox-api-key" \
 -d "{\"image\":{\"uri\":\"registry.cn-hangzhou.aliyuncs.com/fastgpt/fastgpt-agent-sandbox:v0.4.0\"},\"entrypoint\":[\"sleep\",\"infinity\"],\"timeout\":120,\"resourceLimits\":{\"cpu\":\"1\",\"memory\":\"1Gi\"}}"'
```

页面若仍弹「沙箱升级中」：点「退出」→ 刷新页面 → 重新进入技能页即可。

修改前的 compose 备份：`docker-compose.yml.bak3`。

> **同日补充（15:26）**：后台 pull 其实在打 tag 之后完成了，官方 `fastgpt-agent-sandbox:v0.4.0`（ID `35dba22e46f8`，1.01 GB，label `fastgpt-agent-sandbox image`）已覆盖 tag。用官方镜像创建沙箱实测 `state=Running / CONTAINER_RUNNING` 并稳定驻留（容器 `Up 25 seconds` 后仍 Running）。
>
> 记录一个坑：把 code-sandbox 镜像 tag 成 agent-sandbox 后，容器会 **`Exited (0)`**——因为 code-sandbox 的 entrypoint 与 agent-sandbox 不同（`/home/sandbox/entrypoint.sh` 最后 `exec sleep infinity`）。所以「Sandbox container exited successfully」这个报错 = 镜像内容不对，不是网络问题。
>
> 另有一处非阻塞警告：沙箱内 `isolation: available=false (bwrap: No permissions to create a new namespace)`，OrbStack 内核禁止非特权 user namespace；若要 FastGPT 的隔离执行生效，需在 VM 内 `sysctl kernel.unprivileged_userns_clone=1`（多数场景不影响技能脚本执行）。
