# iLearn AI Study Agent · 交互学习系统

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/creategithubcc/iLearn-ai-study-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/creategithubcc/iLearn-ai-study-agent/actions/workflows/ci.yml)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[English](README.md) · [在线体验](https://iLearn.kurachan.vip) · [提交 Issue](https://github.com/creategithubcc/iLearn-ai-study-agent/issues)

iLearn AI Study Agent 是一个可自托管的 AI 学习系统：上传资料后自动构建概念地图，再通过追问讲解、出题判分、复述与模拟面试，把「读过」变成「学会」。

> 得到的不是一个聊天框，而是一套会追问、会出题、会纠正你、能记住你哪里不会，并且尽量让每个结论都能追到原文的学习系统。

`Python 3.10+` · `Flask` · `SQLAlchemy` · `SQLite / MySQL` · 无需 Node.js、Redis 或向量数据库

![总览页：待复习、已掌握、学习趋势与今日计划](docs/images/overview.png)

## 为什么是 iLearn

|  | 通用聊天机器人 | Anki / 抽认卡 | iLearn |
|---|---|---|---|
| 基于**你自己的**资料 | 手动复制粘贴 | 手动做卡 | 自动解析 → 结论与证据 → 概念地图 |
| 检验是否真的学会 | 只回答，不判分 | 只考回忆 | 出题判分、复述批改、把握度与校准度 |
| 知道你哪里不会 | 不知道 | 卡片统计 | 逐概念掌握度、误区、SM-2 复习排期 |
| 结论有出处 | 没有 | 没有 | BM25 检索 + 引文原文校验 + 来源 |
| 可自托管 | 视情况 | 可以 | 可以，单进程单端口 |

## ✨ 功能特性

- 📚 **资料变知识体系**：上传 `.txt` / `.md`，后台自动跑完「解析分块 → 抽取结论与证据 → 归纳概念 → 更新知识地图 → 生成题库 → 准备面试素材」六阶段管道，可断点重跑、失败单独重试
- 🗺️ **概念地图**：自动梳理概念、关系与学习路线，任何领域通用，不依赖系统预设主题
- 🔎 **RAG 检索与引用**：基于 BM25 的全文检索（SQLite FTS5 / MySQL FULLTEXT），回答时只检索当前主题的资料并附出处；抽取证据时对引文做原文子串校验，对不上则把结论降级为「推断」
- 🧠 **学习者模型**：逐概念维护掌握度、信心、校准度、易度与常见误区，误区反过来用于出题干扰项
- 🔁 **复习闭环**：SM-2 简化版排期（10 分钟 → 1 → 3 → 7 → 14 → 30 天），每天先复习到期概念，再学新内容
- 📝 **练习与判分**：单选 / 填空 / 判断 / 找错本地确定性判分，简答 / 案例 / 复述按判据表交给模型；没配模型时降级为关键词粗判
- 🎤 **模拟面试**：按场景追问，「不知道」不扣分，结束后生成复盘报告
- 🌐 **术语图谱**：输入种子术语，挖掘前后向知识谱系，力导向动态图可拖动整理
- 📊 **报告与导出**：领域报告、面试复盘、学习舱问答，均可导出 Markdown
- 🤖 **模型自由**：兼容任意 OpenAI 协议端点（OpenAI / DeepSeek / 智谱 / vLLM / Ollama / 自建网关）；没配 key 时进入 **Echo 离线模式**，全链路可跑通
- 🔐 **多账号与额度**：按账号隔离数据，额度为累计字符预算（`char_budget`），用完即停
- ⚡ **流式输出**：对话与学习舱 SSE 逐段推送，可随时中断
- 🧩 **零前端工具链**：Flask + Jinja2 + 原生 JS，单端口提供页面、REST 与 SSE，无需 Node 与构建步骤

## 📋 系统要求

- Python 3.10+，或 Docker / Docker Compose
- SQLite（默认，无需额外安装）或 MySQL（可选）
- 无需 Node.js、Redis 或向量数据库
- 可选：`waitress`（生产环境 WSGI 服务器）、`PyMySQL`（MySQL 支持）

## 🚀 快速开始

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/creategithubcc/iLearn-ai-study-agent.git
cd iLearn-ai-study-agent
docker compose up -d --build
```

打开 <http://localhost:8787>，首次访问会要求设置管理员密码。数据持久化在 `./data`。

部署到远程主机时，请在首次访问前设置初始化令牌，防止陌生人抢注管理员：

```bash
export ILEARN_INIT_TOKEN="$(openssl rand -hex 16)"
docker compose up -d --build
```

### 方式二：本地源码运行

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
python run.py                     # → http://127.0.0.1:8787
```

`run.py` 支持 `--host` / `--port` / `--data-dir` / `--db` / `--debug` / `--no-engine`。

首次打开页面会进入「设置管理员密码」，创建的第一个账号自动成为管理员。之后可选择开放自助注册，或由管理员在设置页创建账号。

`/api/auth/init` 默认只接受**本机**请求，避免部署到公网后、管理员创建前被陌生人抢注。若服务部署在远程主机或反向代理之后，请设置 `ILEARN_INIT_TOKEN`，初始化页会出现对应的输入框。

### 配置大模型（可选）

不配置也能运行：系统会自动使用 **Echo 模式**，返回结构化占位文本，全链路跑通但没有真实内容。

```bash
export ILEARN_LLM_PROVIDER=openai
export ILEARN_LLM_BASE_URL=https://your-endpoint/v1
export ILEARN_LLM_API_KEY=sk-...
export ILEARN_LLM_MODEL=your-model-name
export ILEARN_SECRET_KEY="$(openssl rand -hex 32)"
python run.py
```

也可以登录后在 `/settings` 页面填写自己的模型配置；管理员还能修改全站默认端点与模型。

## ⚙️ 配置说明

优先级：**环境变量 > `data/config.json` > 代码默认值**。

| 环境变量 | 作用 |
|---|---|
| `ILEARN_SECRET_KEY` | 生产环境请设置为随机值 |
| `ILEARN_INIT_TOKEN` | 远程部署时初始化首个管理员所需的令牌；不设则只允许本机初始化 |
| `ILEARN_DB_URL` | SQLAlchemy 数据库 URL（默认 SQLite） |
| `ILEARN_DAILY_REGISTER_LIMIT` | 每日注册上限（默认 200，0 表示关闭注册） |
| `ILEARN_TRUST_PROXY` | 部署在可信反向代理之后时设为 `1`，才会采信 `X-Forwarded-For` / `X-Forwarded-Proto` |
| `ILEARN_COOKIE_SECURE` | 显式强制会话 Cookie 的 `Secure` 属性（`1` 开 / `0` 关） |
| `ILEARN_ALLOW_PRIVATE_LLM` | 允许 BYOK 指向内网模型端点（默认禁止，防 SSRF），自托管内网模型时设为 `1` |
| `ILEARN_LLM_PROVIDER` / `_BASE_URL` / `_API_KEY` / `_MODEL` | 主模型配置 |
| `ILEARN_LLM_GUEST_*` | 自助注册账号使用的第二套模型配置，不设时继承主配置 |
| `ILEARN_LLM_WORK_CONCURRENCY` | 后台任务并发上限，默认 6 |

额度配置在 `data/config.json` 的 `quota.char_budget`（每个普通账号累计允许消耗的输入 + 输出字符数，默认 200,000，0 表示不限）。

## 📖 使用说明

### 推荐学习流程

1. **建主题**：在学习舱直接说「我想搞懂 扩散模型」，系统会抽出主题名并后台构建概念地图
2. **上传资料**：在资料库上传 `.txt` / `.md`，等待六阶段处理完成
3. **学习**：按概念逐个讲解、追问，随时可以复述让系统批改
4. **练习**：每天做到期复习与综合测验，掌握度和误区自动写回
5. **输出**：模拟面试或生成领域报告，导出 Markdown 留存

### 页面一览

| 路由 | 页面 | 作用 |
|---|---|---|
| `/` | 总览 | 今日计划、KPI、趋势、最近活动 |
| `/start` | 学新主题 | 一句话 → 建图 → 摸底 → 体检 → 计划 |
| `/chat` | 对话 | 多会话快问 / 深讲 |
| `/study` | 学习舱 | 按术语逐个学习、追问、复述批改、导出 |
| `/practice` | 练习 | 每日小测、到期复验、综合测验、掌握度地图 |
| `/interview` | 模拟面试 | 场景化追问与复盘 |
| `/terms` | 术语图谱 | 种子术语的前后向知识谱系 |
| `/report` | 报告 | 生成领域报告与面试复盘 |
| `/library` | 资料库 | 上传资料、查看处理进度、段落与覆盖率 |
| `/settings` | 设置 | 我的模型、连通性自检、用量账本、引擎状态 |

## 🖼️ 图文实例

下面是一轮完整学习流程中的真实界面：先摸底，再按概念学习、做题，然后挖术语谱系、进模拟面试。

**1. 总览：今天该学什么**

![总览页：待复习、已掌握、学习趋势与今日计划](docs/images/overview.png)

首页用 KPI 卡片汇总待复习概念、已掌握进度、连续天数与练习情况，下方是今日计划、学习趋势和最近活动。

**2. 摸底：先说清自己会多少**

![摸底页：对每个概念做四档自评](docs/images/placement.png)

建好主题后，逐个概念选择「没听过 / 听过讲不清 / 能讲清 / 能应用」。系统不假设你从零开始，而是按自报分层安排起点。

**3. 学习体检报告：分层与下一步**

![学习体验报告：待新学、需要 primer、能讲清、能应用四层](docs/images/checkup.png)

摸底结果被整理成待新学、需要 primer、能讲清、能应用四层，并给出每个概念的下一步建议；可以直接进入学习，也可以回去修改自报。

**4. 学习舱：逐概念讲解、追问、复述**

![学习舱：按概念讲解、追问与复述批改](docs/images/study.png)

每个概念都有带证据的讲解，可以「换一个说法与难度」「更短」「展开全部」，继续追问或自己复述让系统批改，随时导出 Markdown。

**5. 练习：做题、自评把握度、看掌握度**

![练习页：单选作答、把握度自评与概念掌握度地图](docs/images/practice.png)

按掌握度和自报权重抽题，作答后标注「低 / 中 / 高」把握度；下方按概念显示掌握度与免修进度，误区会写回后续题目。

**6. 术语图谱：从一个种子挖出知识谱系**

![术语图谱：以「大模型」为种子的前后向知识谱系](docs/images/term-graph.png)

输入种子术语，调节广度与往前/往后的步数，力导向图展示相关概念，可拖动整理，也能把概念加入学习舱。

**7. 模拟面试：场景化追问与复盘**

![模拟面试：设置场景、难度、压力并进行追问作答](docs/images/interview.png)

选择场景、难度与压力后开始面试，面试官会围绕你的回答逐层追问；支持语音、「不知道」和提交，结束后生成复盘报告。

### 数据存放位置

- 数据库：`data/ilearn.db`（SQLite）
- 上传文件：`data/uploads/`
- 配置：`data/config.json`
- 签名密钥：`data/.secret_key`（首次启动自动生成，权限 600）

`reset_data.py` 可以备份并清空业务数据（保留账号与配置），**属于破坏性操作，执行前请先确认备份**。

### 🛠️ 项目结构

```
ilearn/
├── run.py                 # 启动入口（页面 + REST API + SSE）
├── config.py              # 配置：环境变量 > config.json > 默认值
├── db/                    # SQLAlchemy 模型、幂等迁移、全文索引
├── llm/                   # OpenAI 兼容客户端、Echo 占位、提示词
├── ingest/                # 解析、分块、去重
├── retrieval/             # BM25 全文检索与引文校验
├── agents/                # 12 个职责明确的 Agent、题库工厂、六阶段编排
├── engine/                # 事件总线、CAS 队列、planner loop、复习调度
├── web/                   # Flask：页面、REST、SSE、鉴权、静态资源
├── requirements.txt       # 核心依赖
├── requirements.lock      # 锁定版本（生产部署用）
├── reset_data.py          # 备份并清空业务数据（破坏性）
└── claim_orphans.py       # 认领历史孤立主题
```

### 🔧 高级配置

#### 使用 MySQL（可选）

```bash
pip install PyMySQL
python run.py --db 'mysql+pymysql://user:pass@127.0.0.1:3306/ilearn?charset=utf8mb4'
```

#### 生产部署

开发用的 `run.py` 基于 Flask 内置服务器。生产环境建议使用 `waitress` 等 WSGI 服务器：

```bash
pip install waitress
waitress-serve --host=127.0.0.1 --port=8787 --threads=32 --call ilearn.web:create_app
```

反向代理（以 Nginx 为例）**必须关闭缓冲**，否则 SSE 收不到事件：

```nginx
location / {
    proxy_pass http://127.0.0.1:8787;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 3600s;
}
```

### ⚠️ 注意事项

1. **模型费用**：调用外部模型会产生费用，请自行设置额度并关注用量账本
2. **数据备份**：业务数据都在 `data/` 目录，升级或迁移前请先备份
3. **内容与合规**：请遵守所用模型服务商与资料来源的条款，仅将系统用于合法学习用途
4. **限流是进程内计数**：登录失败锁定、注册来源限流、写接口速率都保存在单个进程的内存里。多进程 / 多实例部署时各进程分别计数，重启也会归零；如需严格限流，请在前置网关（Nginx、Caddy 或云 WAF）再配一层
5. **会话令牌**：登录成功后令牌同时写入 HttpOnly Cookie 和 JSON 响应体（方便脚本用 `Authorization` 头调用）。不要在不可信的浏览器扩展或日志里暴露响应体；生产环境请设置 `ILEARN_SECRET_KEY` 与 `ILEARN_COOKIE_SECURE=1`

### 📝 更新日志

#### v1.0.0

- 完整的资料 → 概念地图 → 学习 → 练习 → 复习闭环
- 12 个职责明确的 Agent 与线程化后台引擎
- SSE 流式生成、停止生成、随时中断
- 多账号隔离、累计字符额度、模型双档位与 BYOK
- 模拟面试、术语图谱、报告导出

### 🙏 致谢

#### 关于 ARTEX

iLearn 在设计与工程实现上参考过 **ARTEX** 项目的部分思路。ARTEX 的原作者目前已经将项目闭源，这里郑重向原作者致谢。

具体参考的是这些方向：

- **登录鉴权**：`requireAuth` 式的「页面可浏览、API 需登录」分层，以及约 7 天的会话有效期
- **后台引擎**：把 planner loop 改写为线程版调度循环
- **任务模型**：用「主题 / task」作为资料、概念与题目的归属锚点
- **并发安全细节**：「仅首次可设」这类约束落在数据库主键/唯一约束上，而不是靠上层 `if` 判断
- **界面风格**：ghost + 次要色小图标按钮等轻量样式

#### 开源项目

- [Flask](https://github.com/pallets/flask) — Web 框架
- [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) — ORM
- [bcrypt](https://github.com/pyca/bcrypt) — 密码哈希

### 📄 许可证

本项目采用 [MIT License](LICENSE) 开源。

### 📮 联系方式

如有问题或建议，请提交 Issue；贡献代码请先看 [CONTRIBUTING.md](CONTRIBUTING.md)。

> **免责声明**：本项目仅用于学习与研究。使用者需自行承担使用风险，并对所调用模型服务与资料来源的合规性负责。
