# Contributing to iLearn

Thanks for helping improve iLearn. Issues and pull requests are welcome.

## Setup

```bash
git clone https://github.com/creategithubcc/iLearn-ai-study-agent.git
cd iLearn-ai-study-agent
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python run.py
```

Or just run `docker compose up -d --build`.

## Before opening a pull request

- Keep changes focused; one PR per topic.
- Run the checks locally:

```bash
python -m compileall -q ilearn run.py reset_data.py claim_orphans.py
python -c "from ilearn.web import create_app; print('import ok')"
```

- Update the relevant section in `README.md` / `README_zh.md` if behavior changes.
- Do not commit `data/`, secrets, API keys or screenshots of real user data.
- English and Chinese docs are both maintained; a translation is appreciated but not required.

## Reporting bugs

Please include: the version/commit, your OS and Python version, steps to reproduce, what you expected, and what happened. Redact account names and API keys from logs.

## Security

Do not open a public issue for security problems. Contact the maintainer privately first.

## Code of conduct

Be respectful and constructive. Technical disagreement is fine; personal attacks are not.
