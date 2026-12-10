# NightWatch Fraud Rule Engine

Real-time fraud-rule engine HTTP service (`GET /health`, `POST /decide`) for Byte City AI Hackathon (Mission 01).

## Local Setup & Run

```bash
uv sync
cp .env.example .env  # add GEMINI_API_KEY_1, GEMINI_API_KEY_2, ... (optional; parser-only mode works without keys)
uv run --env-file .env uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

> **Note:** Always run with `--workers 1` because session state lives in memory.

## Tests

```bash
uv run pytest -v
```

## Docker

```bash
docker compose up -d --build
```
