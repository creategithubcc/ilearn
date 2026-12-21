# iLearn AI Study Agent

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/creategithubcc/iLearn-ai-study-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/creategithubcc/iLearn-ai-study-agent/actions/workflows/ci.yml)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

**iLearn AI Study Agent turns your notes into concept maps, quizzes, and mock interviews — with every conclusion traceable back to your source.**

[中文文档](README_zh.md) · [Live demo](https://iLearn.kurachan.vip) · [Report an issue](https://github.com/creategithubcc/iLearn-ai-study-agent/issues)

> This is not another chat box. iLearn asks you questions, quizzes you, corrects you, remembers where you struggle, and tries to trace every conclusion back to your material.

Self-hosted · Works with any OpenAI-compatible endpoint (Ollama, DeepSeek, Zhipu, vLLM, OpenAI) · No vector database · No Node.js · SQLite or MySQL

![iLearn overview: due reviews, mastery, trends and today's plan](docs/images/overview.png)

## Why iLearn

| | Chatbot | Anki / flashcards | iLearn |
|---|---|---|---|
| Built from **your own** material | Manual copy-paste | Manual card authoring | Automatic ingest → claims + evidence → concept map |
| Checks that you actually learned | Answers, no grading | Recall only | Quizzes, recall grading, confidence + calibration tracking |
| Knows what you don't know | No | Card stats | Per-concept mastery, misconceptions, SM-2 review schedule |
| Evidence for each conclusion | No | No | BM25 retrieval with quote verification and source links |
| Self-hostable | Varies | Yes | Yes — one Python process, one port |

## Features

- **Materials → knowledge system**: upload `.txt` / `.md`; a resumable six-stage pipeline parses, extracts claims and evidence, clusters concepts, updates the map, builds a question bank, and prepares interview material.
- **Concept map**: concepts, relationships and learning routes for any domain, with no preset topics.
- **RAG with citations**: BM25 full-text search (SQLite FTS5 / MySQL FULLTEXT) scoped to the current topic. Quotes are verified as substrings of the source; mismatches are downgraded to "inference".
- **Learner model**: mastery, confidence, calibration, ease and misconceptions per concept — misconceptions feed back into quiz distractors.
- **Review loop**: simplified SM-2 (10 min → 1 → 3 → 7 → 14 → 30 days); due concepts come first each day.
- **Practice and grading**: deterministic local grading for multiple-choice / fill-in / true-false / error-finding; rubric-based model grading for long answers, with a keyword fallback.
- **Mock interviews**: scenario-driven follow-ups, "I don't know" is free, debrief included.
- **Term graph**: forward/backward knowledge lineage on a draggable force-directed graph.
- **Model freedom**: any OpenAI-compatible endpoint; without a key it runs in **Echo mode** so the whole flow is still exercisable.
- **Multi-account & quotas**: isolated data, per-account character budget, BYOK, dual model tiers, SSE streaming with stop.
- **Zero frontend toolchain**: Flask + Jinja2 + vanilla JS; pages, REST and SSE from one port.

## Quick start

### Docker Compose (recommended)

```bash
git clone https://github.com/creategithubcc/iLearn-ai-study-agent.git
cd iLearn-ai-study-agent
docker compose up -d --build
```

Open <http://localhost:8787> and set the administrator password. Data is persisted in `./data`.

For a remote deployment, set `ILEARN_INIT_TOKEN` before the first visit so a stranger cannot claim the admin account:

```bash
export ILEARN_INIT_TOKEN="$(openssl rand -hex 16)"
docker compose up -d --build
```

### From source

```bash
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
python run.py                                     # http://127.0.0.1:8787
```

`run.py` accepts `--host`, `--port`, `--data-dir`, `--db`, `--debug`, `--no-engine`.

### Configure a model (optional)

No key needed — Echo mode keeps the flow runnable. To use a real model:

```bash
export ILEARN_LLM_PROVIDER=openai
export ILEARN_LLM_BASE_URL=https://your-endpoint/v1
export ILEARN_LLM_API_KEY=sk-...
export ILEARN_LLM_MODEL=your-model-name
export ILEARN_SECRET_KEY="$(openssl rand -hex 32)"
```

You can also configure it later in `/settings` after signing in.

## Configuration

Precedence: **environment variables > `data/config.json` > defaults**.

| Variable | Purpose |
|---|---|
| `ILEARN_SECRET_KEY` | Random value required in production |
| `ILEARN_INIT_TOKEN` | Token required to create the first admin on a remote deployment |
| `ILEARN_DB_URL` | SQLAlchemy URL (default: SQLite) |
| `ILEARN_DAILY_REGISTER_LIMIT` | Daily signup cap, default 200; `0` disables signup |
| `ILEARN_TRUST_PROXY` | Set `1` behind a trusted reverse proxy |
| `ILEARN_COOKIE_SECURE` | Force the `Secure` flag on the session cookie |
| `ILEARN_ALLOW_PRIVATE_LLM` | Allow BYOK endpoints on private networks (SSRF protection off) |
| `ILEARN_LLM_PROVIDER` / `_BASE_URL` / `_API_KEY` / `_MODEL` | Primary model |
| `ILEARN_LLM_GUEST_*` | Second model for self-registered accounts |
| `ILEARN_LLM_WORK_CONCURRENCY` | Background task concurrency, default 6 |

Quota: `quota.char_budget` in `data/config.json` (default 200,000 characters; `0` = unlimited).

## More screenshots

<details>
<summary>Placement, checkup, study workspace, practice, term graph and interview</summary>

| | |
|---|---|
| ![Placement](docs/images/placement.png) | ![Learning checkup](docs/images/checkup.png) |
| ![Study workspace](docs/images/study.png) | ![Practice](docs/images/practice.png) |
| ![Term graph](docs/images/term-graph.png) | ![Mock interview](docs/images/interview.png) |

</details>

## Production deployment

`run.py` uses Flask's built-in server. Use a WSGI server in production:

```bash
pip install waitress
waitress-serve --host=127.0.0.1 --port=8787 --threads=32 --call ilearn.web:create_app
```

A reverse proxy **must disable buffering**, or SSE events will not arrive:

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

Notes: model calls may incur costs; back up `data/` before upgrades; rate limits are per-process, so add limits at the gateway for multi-worker deployments; always set `ILEARN_SECRET_KEY` and `ILEARN_COOKIE_SECURE=1` in production.

## Docs

- [中文文档](README_zh.md) — full Chinese guide, architecture, routes and acknowledgements
- [CONTRIBUTING.md](CONTRIBUTING.md) — how to contribute

## License

[MIT](LICENSE). Built with Flask, SQLAlchemy and bcrypt. iLearn was informed by ideas from ARTEX — see the [Chinese docs](README_zh.md#关于-artex) for details.

> This project is for learning and research only. You are responsible for complying with your model provider's and content sources' terms.
