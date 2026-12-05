# ilearn · 交互学习系统

> 🚀 **在线体验：[https://iLearn.kurachan.vip](https://iLearn.kurachan.vip)** —— 不用部署，打开浏览器就能走一遍完整的学习流程。

[中文](#中文文档) · [English](#english)

一个可自托管的 AI 学习系统：上传资料后自动构建概念地图，再通过追问讲解、出题判分、复述与模拟面试，把「读过」变成「学会」。

> 得到的不是一个聊天框，而是一套会追问、会出题、会纠正你、能记住你哪里不会，并且尽量让每个结论都能追到原文的学习系统。

`Python 3.10+` · `Flask` · `SQLAlchemy` · `SQLite / MySQL`

---

## 中文文档

### ✨ 功能特性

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

### 📋 系统要求

- Python 3.10+
- SQLite（默认，无需额外安装）或 MySQL（可选）
- 无需 Node.js、Redis 或向量数据库
- 可选：`waitress`（生产环境 WSGI 服务器）、`PyMySQL`（MySQL 支持）

### 🚀 快速开始

#### 1. 克隆项目

```bash
git clone https://github.com/creategithubcc/ilearn.git
cd ilearn
```

#### 2. 创建虚拟环境并安装依赖

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

#### 3. 启动服务

```bash
python run.py                     # → http://127.0.0.1:8787
```

`run.py` 支持 `--host` / `--port` / `--data-dir` / `--db` / `--debug` / `--no-engine`。

#### 4. 初始化管理员

首次打开页面会进入「设置管理员密码」，创建的第一个账号自动成为管理员。之后可选择开放自助注册，或由管理员在设置页创建账号。

`/api/auth/init` 默认只接受**本机**请求，避免部署到公网后、管理员创建前被陌生人抢注。若服务部署在远程主机或反向代理之后，请先设置初始化令牌，初始化页会出现对应的输入框：

```bash
export ILEARN_INIT_TOKEN="$(openssl rand -hex 16)"
```

#### 5. 配置大模型（可选）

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

### ⚙️ 配置说明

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

### 📖 使用说明

#### 推荐学习流程

1. **建主题**：在学习舱直接说「我想搞懂 扩散模型」，系统会抽出主题名并后台构建概念地图
2. **上传资料**：在资料库上传 `.txt` / `.md`，等待六阶段处理完成
3. **学习**：按概念逐个讲解、追问，随时可以复述让系统批改
4. **练习**：每天做到期复习与综合测验，掌握度和误区自动写回
5. **输出**：模拟面试或生成领域报告，导出 Markdown 留存

#### 页面一览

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

### 🖼️ 图文实例

下面是一轮完整学习流程中的真实界面：先摸底，再按概念学习、做题，然后挖术语谱系、进模拟面试。

**1. 总览：今天该学什么**

![总览页：待复习、已掌握、学习趋势与今日计划](docs/images/主页.png)

首页用 KPI 卡片汇总待复习概念、已掌握进度、连续天数与练习情况，下方是今日计划、学习趋势和最近活动。

**2. 摸底：先说清自己会多少**

![摸底页：对每个概念做四档自评](docs/images/摸底.png)

建好主题后，逐个概念选择「没听过 / 听过讲不清 / 能讲清 / 能应用」。系统不假设你从零开始，而是按自报分层安排起点。

**3. 学习体检报告：分层与下一步**

![学习体验报告：待新学、需要 primer、能讲清、能应用四层](docs/images/体验.png)

摸底结果被整理成待新学、需要 primer、能讲清、能应用四层，并给出每个概念的下一步建议；可以直接进入学习，也可以回去修改自报。

**4. 学习舱：逐概念讲解、追问、复述**

![学习舱：按概念讲解、追问与复述批改](docs/images/学习中.png)

每个概念都有带证据的讲解，可以「换一个说法与难度」「更短」「展开全部」，继续追问或自己复述让系统批改，随时导出 Markdown。

**5. 练习：做题、自评把握度、看掌握度**

![练习页：单选作答、把握度自评与概念掌握度地图](docs/images/做题.png)

按掌握度和自报权重抽题，作答后标注「低 / 中 / 高」把握度；下方按概念显示掌握度与免修进度，误区会写回后续题目。

**6. 术语图谱：从一个种子挖出知识谱系**

![术语图谱：以「大模型」为种子的前后向知识谱系](docs/images/种子挖掘.png)

输入种子术语，调节广度与往前/往后的步数，力导向图展示相关概念，可拖动整理，也能把概念加入学习舱。

**7. 模拟面试：场景化追问与复盘**

![模拟面试：设置场景、难度、压力并进行追问作答](docs/images/面试.png)

选择场景、难度与压力后开始面试，面试官会围绕你的回答逐层追问；支持语音、「不知道」和提交，结束后生成复盘报告。

#### 数据存放位置

- 数据库：`data/ilearn.db`（SQLite）
- 上传文件：`data/uploads/`
- 配置：`data/config.json`

`reset_data.py` 可以备份并清空业务数据（保留账号与配置），**属于破坏性操作，执行前请先确认备份**。

### 🛠️ 项目结构

```
ilearn/
├── run.py                # 启动入口（页面 + REST API + SSE）
├── config.py             # 配置：环境变量 > config.json > 默认值
├── db/                   # SQLAlchemy 模型、幂等迁移、全文索引
├── llm/                  # OpenAI 兼容客户端、Echo 占位、提示词
├── ingest/               # 解析、分块、去重
├── retrieval/            # BM25 全文检索与引文校验
├── agents/               # 12 个职责明确的 Agent、题库工厂、六阶段编排
├── engine/               # 事件总线、CAS 队列、planner loop、复习调度
├── web/                  # Flask：页面、REST、SSE、鉴权、静态资源
├── requirements.txt      # 核心依赖
├── requirements.lock     # 锁定版本（生产部署用）
├── reset_data.py         # 备份并清空业务数据（破坏性）
└── claim_orphans.py      # 认领历史孤立主题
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

ilearn 在设计与工程实现上参考过 **ARTEX** 项目的部分思路。ARTEX 的原作者目前已经将项目闭源，这里郑重向原作者致谢。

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

如有问题或建议，请提交 Issue。

> **免责声明**：本项目仅用于学习与研究。使用者需自行承担使用风险，并对所调用模型服务与资料来源的合规性负责。

---

## English

A self-hosted AI learning system. Upload your materials and it builds a concept map, then teaches through follow-up questions, quizzes, recall exercises, and mock interviews — turning "I read it" into "I learned it."

> What you get is not just another chat box, but a learning system that asks questions, quizzes you, corrects you, remembers what you don't understand, and tries to trace every conclusion back to the source.

`Python 3.10+` · `Flask` · `SQLAlchemy` · `SQLite / MySQL`

### ✨ Features

- 📚 **Materials into a knowledge system**: Upload `.txt` / `.md` files and a six-stage pipeline runs in the background — parse and chunk, extract claims and evidence, cluster concepts, update the knowledge map, generate a question bank, and prepare interview material. Runs are resumable and retryable.
- 🗺️ **Concept map**: Automatically organizes concepts, relationships, and learning routes for any domain, with no preset topics.
- 🔎 **RAG retrieval with citations**: BM25 full-text search (SQLite FTS5 / MySQL FULLTEXT) retrieves only the current topic's materials and attaches sources. When extracting evidence, quotes are verified as substrings of the source; a mismatch downgrades the claim to "inference".
- 🧠 **Learner model**: Tracks mastery, confidence, calibration, ease, and common misconceptions per concept. Misconceptions feed back into quiz distractors.
- 🔁 **Review loop**: A simplified SM-2 schedule (10 min → 1 → 3 → 7 → 14 → 30 days), reviewing due concepts before new material each day.
- 📝 **Practice and grading**: Local deterministic grading for single-choice, fill-in-the-blank, true/false, and error-finding questions. Short answers, cases, and recall are graded against a rubric by the model, falling back to keyword matching when no model is configured.
- 🎤 **Mock interview**: Scenario-driven follow-ups; saying "I don't know" costs nothing, and a debrief is generated at the end.
- 🌐 **Term graph**: Enter seed terms to discover forward and backward knowledge lineages on an interactive force-directed graph.
- 📊 **Reports and export**: Domain reports, interview debriefs, and study-session Q&A can be exported as Markdown.
- 🤖 **Model freedom**: Works with any OpenAI-compatible endpoint (OpenAI / DeepSeek / Zhipu / vLLM / Ollama / self-hosted gateways). Without a key it runs in **Echo offline mode**, so the full flow still works.
- 🔐 **Multi-account and quota**: Data is isolated per account; quota is a cumulative character budget (`char_budget`) that stops when exhausted.
- ⚡ **Streaming output**: SSE streaming in chat and the study workspace, with a stop button at any time.
- 🧩 **Zero frontend toolchain**: Flask + Jinja2 + vanilla JS serves pages, REST, and SSE from a single port. No Node, no build step.

### 📋 Requirements

- Python 3.10+
- SQLite (default, nothing extra to install) or MySQL (optional)
- No Node.js, Redis, or vector database
- Optional: `waitress` (production WSGI server), `PyMySQL` (MySQL support)

### 🚀 Quick Start

#### 1. Clone

```bash
git clone https://github.com/creategithubcc/ilearn.git
cd ilearn
```

#### 2. Create a virtual environment and install dependencies

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

#### 3. Start the server

```bash
python run.py                     # → http://127.0.0.1:8787
```

`run.py` accepts `--host`, `--port`, `--data-dir`, `--db`, `--debug`, and `--no-engine`.

#### 4. Create the administrator

The first page load asks you to set an administrator password; the first account created becomes the administrator. You can then enable self-service registration or let the administrator create accounts from the settings page.

`/api/auth/init` only accepts **local** requests by default, so a public deployment cannot be claimed by a stranger before the administrator is created. If the service runs on a remote host or behind a reverse proxy, set an init token first; the setup page will show a matching input field:

```bash
export ILEARN_INIT_TOKEN="$(openssl rand -hex 16)"
```

#### 5. Configure a model (optional)

The system runs without one: it falls back to **Echo mode**, returning structured placeholder text so the whole flow is exercisable, just without real model output.

```bash
export ILEARN_LLM_PROVIDER=openai
export ILEARN_LLM_BASE_URL=https://your-endpoint/v1
export ILEARN_LLM_API_KEY=sk-...
export ILEARN_LLM_MODEL=your-model-name
export ILEARN_SECRET_KEY="$(openssl rand -hex 32)"
python run.py
```

You can also configure your own model on the `/settings` page after signing in; administrators can edit the site-wide default endpoint and model.

### ⚙️ Configuration

Precedence: **environment variables > `data/config.json` > code defaults**.

| Variable | Purpose |
|---|---|
| `ILEARN_SECRET_KEY` | Set this to a random value in production |
| `ILEARN_INIT_TOKEN` | Token required to create the first administrator on a remote deployment; when unset, only local initialization is allowed |
| `ILEARN_DB_URL` | SQLAlchemy database URL (defaults to SQLite) |
| `ILEARN_DAILY_REGISTER_LIMIT` | Daily registration cap (default 200; 0 disables registration) |
| `ILEARN_TRUST_PROXY` | Set to `1` behind a trusted reverse proxy to honor `X-Forwarded-For` / `X-Forwarded-Proto` |
| `ILEARN_COOKIE_SECURE` | Force the session cookie's `Secure` flag (`1` on / `0` off) |
| `ILEARN_ALLOW_PRIVATE_LLM` | Allow BYOK endpoints on private networks (blocked by default to prevent SSRF); set `1` for a self-hosted internal model |
| `ILEARN_LLM_PROVIDER` / `_BASE_URL` / `_API_KEY` / `_MODEL` | Primary model configuration |
| `ILEARN_LLM_GUEST_*` | Second model configuration for self-registered accounts; inherits the primary one if unset |
| `ILEARN_LLM_WORK_CONCURRENCY` | Background task concurrency (default 6) |

Quota is configured under `quota.char_budget` in `data/config.json` — the cumulative input + output characters allowed per regular account (default 200,000; 0 means unlimited).

### 📖 Usage

#### Recommended learning flow

1. **Create a topic**: In the study workspace, say "I want to understand diffusion models". The system extracts the topic and builds a concept map in the background.
2. **Upload materials**: Add `.txt` / `.md` files in the library and wait for the six-stage pipeline.
3. **Learn**: Go concept by concept, ask follow-ups, and recall the material for grading at any time.
4. **Practice**: Do due reviews and mixed quizzes daily; mastery and misconceptions are written back automatically.
5. **Produce**: Run a mock interview or generate a domain report, then export it as Markdown.

#### Pages

| Route | Page | Purpose |
|---|---|---|
| `/` | Overview | Today's plan, KPIs, trends, recent activity |
| `/start` | New topic | One sentence → concept map → placement → checkup → plan |
| `/chat` | Chat | Multi-session Q&A and deep dives |
| `/study` | Study workspace | Learn term by term, ask follow-ups, recall grading, export |
| `/practice` | Practice | Daily quizzes, due reviews, mixed tests, mastery map |
| `/interview` | Mock interview | Scenario follow-ups and debrief |
| `/terms` | Term graph | Forward and backward knowledge lineages for seed terms |
| `/report` | Reports | Domain reports and interview debriefs |
| `/library` | Library | Upload materials, track processing, view passages and coverage |
| `/settings` | Settings | Model settings, connectivity check, usage ledger, engine status |

### 🖼️ Screenshots

A full learning loop in real screenshots: placement, concept-by-concept study, quizzes, term lineage, and a mock interview.

**1. Overview: what to study today**

![Overview: due reviews, mastered concepts, trends, and today's plan](docs/images/主页.png)

KPI cards summarize due reviews, mastered progress, streaks, and practice. Below them are today's plan, learning trends, and recent activity.

**2. Placement: say what you already know**

![Placement: four-level self-assessment for each concept](docs/images/摸底.png)

After creating a topic, rate each concept as "never heard / heard but can't explain / can explain / can apply". The starting point is based on your answers, not a blank slate.

**3. Learning checkup report: levels and next steps**

![Learning checkup report: to learn, needs primer, can explain, can apply](docs/images/体验.png)

Placement results are grouped into four levels with a suggested next step for each concept. Continue straight into study, or go back and change your answers.

**4. Study workspace: explain, follow up, recall**

![Study workspace: concept explanation, follow-ups, and recall grading](docs/images/学习中.png)

Each concept comes with evidence-backed explanation. Ask for a different analogy or a shorter version, follow up freely, grade your own recall, and export Markdown at any time.

**5. Practice: quiz, confidence, mastery map**

![Practice: multiple-choice, confidence rating, and concept mastery map](docs/images/做题.png)

Questions are sampled by mastery and self-report. After answering, rate your confidence as low / medium / high; the mastery map below tracks each concept, and misconceptions feed back into later questions.

**6. Term graph: lineage from one seed term**

![Term graph: forward and backward lineage seeded with "large model"](docs/images/种子挖掘.png)

Enter a seed term, tune breadth and forward/backward steps, and explore a draggable force-directed graph. Concepts can be added to the study workspace.

**7. Mock interview: scenario follow-ups and debrief**

![Mock interview: scenario, difficulty, pressure, and follow-up answers](docs/images/面试.png)

Pick a scenario, difficulty, and pressure level, then answer layered follow-ups. Voice input, "I don't know", and submission are supported; a debrief is generated at the end.

#### Data locations

- Database: `data/ilearn.db` (SQLite)
- Uploads: `data/uploads/`
- Config: `data/config.json`

`reset_data.py` backs up and clears business data while keeping accounts and configuration. **It is destructive — confirm your backup first.**

### 🛠️ Project Structure

```
ilearn/
├── run.py                # Entry point (pages + REST API + SSE)
├── config.py             # Config: env > config.json > defaults
├── db/                   # SQLAlchemy models, idempotent migrations, full-text index
├── llm/                  # OpenAI-compatible client, Echo placeholder, prompts
├── ingest/               # Parsing, chunking, deduplication
├── retrieval/            # BM25 full-text search and quote verification
├── agents/               # 12 focused agents, question-bank factory, six-stage orchestration
├── engine/               # Event bus, CAS queue, planner loop, review scheduler
├── web/                  # Flask: pages, REST, SSE, auth, static assets
├── requirements.txt      # Core dependencies
├── requirements.lock     # Pinned versions (for production deployment)
├── reset_data.py         # Back up and clear business data (destructive)
└── claim_orphans.py      # Adopt orphaned historical topics
```

### 🔧 Advanced Configuration

#### MySQL (optional)

```bash
pip install PyMySQL
python run.py --db 'mysql+pymysql://user:pass@127.0.0.1:3306/ilearn?charset=utf8mb4'
```

#### Production deployment

The development `run.py` uses Flask's built-in server. For production, use a WSGI server such as `waitress`:

```bash
pip install waitress
waitress-serve --host=127.0.0.1 --port=8787 --threads=32 --call ilearn.web:create_app
```

A reverse proxy (Nginx shown) **must disable buffering**, or SSE events will not arrive:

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

### ⚠️ Notes

1. **Model costs**: Calls to external model providers incur charges. Set a quota and monitor the usage ledger.
2. **Backups**: Business data lives under `data/`. Back it up before upgrades or migrations.
3. **Compliance**: Follow the terms of your model provider and content sources, and use the system only for lawful learning.
4. **Rate limiting is per process**: login failure lockout, registration source limits, and write-endpoint throttles live in each process's memory. With multiple workers or instances, each counts separately, and a restart resets them. For strict limits, add a gateway layer (Nginx, Caddy, or a cloud WAF).
5. **Session tokens**: On sign-in the token is written both to an HttpOnly cookie and to the JSON response body (so scripts can call with an `Authorization` header). Do not expose response bodies to untrusted browser extensions or logs; in production set `ILEARN_SECRET_KEY` and `ILEARN_COOKIE_SECURE=1`.

### 📝 Changelog

#### v1.0.0

- Complete materials → concept map → study → practice → review loop
- 12 focused agents and a threaded background engine
- SSE streaming, stop generation, interrupt at any time
- Multi-account isolation, cumulative character quota, dual model tiers, and BYOK
- Mock interviews, term graph, and report export

### 🙏 Acknowledgements

#### About ARTEX

ilearn's design and engineering were informed by some ideas from the **ARTEX** project. ARTEX's original author has since closed the source. Our sincere thanks to the original author.

What we drew on:

- **Authentication layering**: the `requireAuth`-style split where pages are browsable but APIs require sign-in, with a roughly 7-day session lifetime
- **Background engine**: a threaded planner loop
- **Task model**: using a topic/task as the ownership anchor for materials, concepts, and questions
- **Concurrency details**: enforcing "set only once" constraints at the database primary/unique-key level rather than with an upper-layer `if`
- **UI style**: lightweight ghost/secondary-color icon buttons

#### Open-source projects

- [Flask](https://github.com/pallets/flask) — web framework
- [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) — ORM
- [bcrypt](https://github.com/pyca/bcrypt) — password hashing

### 📄 License

Released under the [MIT License](LICENSE).

### 📮 Contact

Please open an Issue for questions or suggestions.

> **Disclaimer**: This project is intended for learning and research. Users assume all risk and are responsible for complying with the terms of the model services and content sources they use.
