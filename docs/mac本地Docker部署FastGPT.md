# macOS 本地 Docker 部署 FastGPT（为了启用技能 / Agent Sandbox）

> 适用场景：你已经在 Sealos 上有一台 FastGPT，但点「技能 → 导入」弹「未配置虚拟机」——因为那台实例没起沙箱服务。
> 本文在你自己 Mac 上拉一套**带 Agent Sandbox 的完整栈**，从零到「技能能导入、能跑」。
>
> 事实来源：<https://doc.fastgpt.cn/self-host/deploy/docker>、<https://doc.fastgpt.cn/deploy/SKILL.md>、<https://doc.fastgpt.cn/self-host/config/sandbox/opensandbox>、[版本时间轴](https://doc.fastgpt.cn/self-host/upgrading/version-timeline)（2026-11 最新稳定版 v4.17.4，v4.18.0 仍在开发中）。

---

## 0. 先看这三个前提（不满足就别开跑）

| 项目 | 要求 | 说明 |
|---|---|---|
| 磁盘 | ≥ 30 GB 可用 | 镜像 10–15 GB + 数据卷；`docker system df` 会持续长大 |
| 内存 | 建议 16 GB，8 GB 能跑但慢 | 栈里有 Mongo、Redis、PG+pgvector、对象存储、插件服务、AI Proxy、沙箱运行时 |
| 端口 | 3000、3006、3003 空闲 | 3000 主应用、3006 沙箱代理、3003 MCP；**8077 是我们的 HTTP 工具服务，别撞** |

Apple Silicon（M 系列）建议用 **OrbStack**（官方文档 macOS 就推荐它）；Intel Mac 用 Docker Desktop 也行。

---

## 1. 装容器运行时（OrbStack）

```bash
brew install orbstack          # 官方文档推荐路径
open -a OrbStack               # 首次启动会要求授权，等图标变绿
docker -v && docker compose version
```

OrbStack 的 Docker socket 不在 `/var/run/docker.sock`，通常位于 `~/.orbstack/run/docker.sock`。
**不用自己改**——安装脚本会自动探测宿主机 socket 路径并替换 compose 里的挂载路径。部署完可以核对一次：

```bash
grep -n 'docker.sock' ~/fastgpt/docker-compose.yml
```

用 Docker Desktop 的话，socket 仍是 `/var/run/docker.sock`。

---

## 2. 生成配置（官方 install.sh）

```bash
mkdir -p ~/fastgpt && cd ~/fastgpt
curl -fsSL https://doc.fastgpt.cn/deploy/install.sh -o install.sh
```

### 2A. 交互式（推荐第一次跑）

```bash
bash install.sh
```

依次会问：部署版本（选 `main`，即当前稳定版 v4.17）→ 镜像源（国内选 `cn`，走阿里云）→ 向量库（`pg`，FastGPT+pgvector 默认推荐）→ 是否自动生成密钥（是）→ **FastGPT 访问地址**（填 `http://localhost:3000`）→ **Sandbox WebSocket 地址**（填 `ws://localhost:3006`）→ **Sandbox 预览地址**（填 `http://localhost:3006`）→ **宿主机端口**（3000 / 3006）。

### 2B. 非交互式（直接粘贴，参数等价）

```bash
FASTGPT_NON_INTERACTIVE=true \
FASTGPT_FE_DOMAIN=http://localhost:3000 \
FASTGPT_SANDBOX_PROXY_URL=ws://localhost:3006 \
FASTGPT_SANDBOX_PREVIEW_PROXY_URL=http://localhost:3006 \
FASTGPT_PORT=3000 \
FASTGPT_SANDBOX_PROXY_PORT=3006 \
bash install.sh
```

脚本会下载 `docker-compose.yml`、随机生成服务间 Token 与组件密码并写进文件、探测 Docker socket 路径。**这份 `docker-compose.yml` 要留好**，后续升级基于它改，别丢密钥。

其它可用变量：`FASTGPT_DEPLOY_VERSION`（`main` / `v4.16` / `local`）、`FASTGPT_REGION`（`cn` / `global`）、`FASTGPT_VECTOR`（`pg` / `milvus` / `zilliz` / `oceanbase` / `seekdb`）、`FASTGPT_IMAGE_TAG`、`FASTGPT_MCP_ENDPOINT`、`FASTGPT_LOCAL_COMPOSE_PATH`。

---

## 3. 启动

```bash
cd ~/fastgpt
docker compose --profile prepull pull   # 预拉镜像（含沙箱运行时，第一次最慢）
docker compose up -d
```

看状态（脚本的 SKILL 里点名的核心容器）：

```bash
docker compose ps
docker compose logs --tail=120 fastgpt-app
```

要看到 `fastgpt-app`、`fastgpt-mongo`、`fastgpt-redis`、`fastgpt-vector`、`fastgpt-rustfs`、`fastgpt-plugin`、`fastgpt-aiproxy`（外加 `agent-sandbox-proxy` / `opensandbox-server` 一套）跑起来或 healthy。

验证：`curl -I http://localhost:3000`

---

## 4. 首次登录

浏览器打开 <http://localhost:3000>，账号 `root`，初始密码 **`123456`**（v4.17.3+ 固定值），首次登录强制改密——**先想好新密码**。

> 忘记密码：用内置 CLI 脚本重置，见官方「修改与重置 root 密码」。
> 已知小毛病：首次进入可能整个 tab 卡死不响应，关掉重开即可。

---

## 5. 配模型（不配模型系统不可用）

**管理员 → 系统资源 → 系统模型 →「模型渠道」** 标签页 → 新增渠道 → 选协议（多数厂商直接选 OpenAI 兼容）→ 填代理地址（**BaseUrl 而不是完整路径**，多数要带 `/v1`）与 API Key → 至少勾一个语言模型 → 点「模型测试」批量验证 → 回到「模型配置」点**启用**。

**语言模型和索引模型（Embedding）必须各配一个**，否则知识库建不起来；只配 LLM 会让部分页面报错。

---

## 6. 启用技能（本次的真正目的）

1. **后台 →「子服务 → Agent Sandbox」**，确认三项：
   - WebSocket 地址 `ws://localhost:3006`（页面走 https 时必须 `wss://`，本地 http 用 `ws://`）
   - 文件预览地址 `http://localhost:3006`
   - 共享密钥**≥32 字符**，且必须与 `docker-compose.yml` 里 `fastgpt-agent-sandbox-proxy` 的 `AGENT_SANDBOX_PROXY_SECRET` 一致
2. **技能页 → 导入**，选 `dist/fastgpt-skill-aml-screen-v1.2.3.zip`（历史版本包已移入 `release/archive/`，`dist/` 只放当前版本）
3. 打开 Web IDE，跑一次内置演示：

   ```bash
   python3 skills/aml-screen/run.py --builtin
   ```

   期望：8,000 笔 / 603 户 / 高 10 中 10 / 1 秒内。

如果导入仍然弹「未配置虚拟机」，按顺序查：`docker compose ps | grep -E 'sandbox|proxy'` → 有没有那两个容器；`docker compose logs --tail=80 fastgpt-agent-sandbox-proxy`；子服务里的密钥是否与 compose 一致。

---

## 7. macOS 常见问题

| 症状 | 原因与处理 |
|---|---|
| `Illegal instruction`，Mongo 起不来 | CPU 不支持 AVX（部分老 Intel Mac / 虚拟化层），把 Mongo 镜像换 4.x 后重建容器 |
| 3000 端口被占 | 换 `FASTGPT_PORT=3001`，或改 compose 左侧映射 `3001:3000`，再 `docker compose up -d` |
| 拉镜像卡住 | 确认 `FASTGPT_REGION=cn`；企业网络需配代理，并给 OpenSandbox / Volume Manager 显式设 `NO_PROXY` |
| 沙箱起不来 / 技能一直「准备中」 | 看 `opensandbox-server` 与 `agent-sandbox-proxy` 日志；确认 `docker.sock` 挂载路径正确（OrbStack 必须换路径） |
| 苹果芯片上很慢 | 部分镜像是 amd64，Rosetta 模拟；改用官方 multi-arch 镜像或忍受性能损失 |
| 想全清重来 | `docker compose down`（保留数据卷）；`docker compose down -v` 会**删数据**，谨慎 |

日常命令：`docker compose ps`、`docker compose logs -f fastgpt-app`、`docker compose restart fastgpt-app`、`docker compose down`。

---

## 8. 部署完和比赛的衔接

- 本机这套只是**增加一条演示路径**，不代表要放弃 Sealos 那台。策略：
  - 本机（带沙箱）→ 演示「技能包导入 + 自然语言调用」的正规形态；
  - Sealos（无沙箱）→ 演示「HTTP 工具」或直接打开离线页；
  - 无论哪条，`dist/fastgpt-skill-aml-screen-v1.2.3.zip` 与证据链报告都是同一份产物。
- 上台前把本机这套 `docker compose down` 之前先录一遍视频，避免现场网络/磁盘出问题。
