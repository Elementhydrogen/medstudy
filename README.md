# MedStudy · 个人备考背诵

> A self-hosted spaced-repetition study app for medical exam prep — vocabulary, anatomy, physiology decks, an adaptive review queue (SM-2 + Ebbinghaus + a cognitive "neuromem" scheduler), and optional AI-generated explanations. FastAPI + SQLite backend, vanilla-JS PWA frontend, runs on a $5 VPS.
>
> 自托管的间隔重复备考背诵应用：词书、解剖、生理学卡组，自适应复习队列（SM-2 + 艾宾浩斯 + 认知调度器 neuromem），可选 AI 讲解。FastAPI + SQLite 后端，原生 JS PWA 前端，一台小服务器就能跑。

<!-- Screenshots: add docs/screenshot-home.png / docs/screenshot-review.png here -->

## Features / 功能

- **Multi-subject decks** — vocabulary, anatomy, physiology, politics; cloze-style cards, spelling checks, TTS pronunciation
- **Adaptive scheduling** — SM-2 baseline blended with an Ebbinghaus forgetting curve and the neuromem cognitive scheduler (per-user calibration)
- **Multi-user** — admin/user roles, per-user progress, PBKDF2 password hashing, HMAC-signed session cookies
- **Optional AI** — plug in any OpenAI-compatible API (e.g. DeepSeek) for card explanations; key stays in your own config
- **PWA** — installable on phone home screen, redwood dotted-art theme included
- 多科目卡组、挖空卡、拼写检查、TTS 发音；多用户与权限；可选 AI 讲解（自备 API key）

## Quick start / 快速开始

```bash
git clone https://github.com/Elementhydrogen/medstudy.git
cd medstudy
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
APP_PASSWORD='change-me-to-a-strong-password' .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open http://127.0.0.1:8000 and log in as `admin` with the `APP_PASSWORD` you set (a `demo` user is seeded with the same initial password — change both after first login). Put it behind nginx/Caddy + HTTPS for real deployment.

首次启动会用环境变量 `APP_PASSWORD` 初始化 `admin` / `demo` 两个账号（不设置则随机生成、无法登录，务必设置）。登录后请立即改密码。正式部署建议套 nginx/Caddy 反代 + HTTPS。

## Configuration / 配置

Runtime state lives in `data/` (created on first run, git-ignored): `data/study.db` (SQLite) and `data/config.json` (session secret + optional AI settings). See `config.example.json` for the shape — never commit your real `data/` directory.

运行数据在 `data/`（首次运行自动创建，已 gitignore）：数据库与含 session secret / AI key 的配置文件。切勿把真实 `data/` 提交到仓库。

Optional sample vocabulary import / 可选导入示例词表：

```bash
.venv/bin/python scripts/import_zjb3500.py
```

## Project layout / 目录

```
app/            FastAPI backend (main.py routes, db.py storage, sm2/ebbinghaus/neuromem schedulers)
static/         PWA frontend (vanilla JS + redwood theme)
scripts/        DB backup + vocabulary import helpers
data_import/    sample vocabulary TSV (专升本 3500 词)
```

## License

[MITNC-1.0](LICENSE) — MIT + NO CLAUDE: free for everyone except Anthropic and its affiliates.
