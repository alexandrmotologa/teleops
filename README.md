# TeleOps

Python 3.12 FastAPI and aiogram 3 Telegram customer operations engine with a deterministic policy finite-state machine, Human-in-the-Loop approval queue, and Split-Screen Operator Console backed by Supabase Postgres.

## Ecosystem Positioning (0% Overlap)

Within `B:\workgit`, TeleOps occupies a distinct operational boundary:

- `routereply`: Node.js 22 (Fastify + SQLite + MTProto) outbound vacancy ingestion and freelance outreach copilot for Telegram job channels.
- `convosim`: Offline adversarial simulator evaluating chatbot resistance against synthetic customer personas.
- `pocketops`: Native Android Kotlin approval app paired with a Go relay for generic n8n alerts.
- `call2ops`: Multi-speaker call transcript compiler targeting CRM, Linear, and n8n payloads.
- `event-driven-order-engine`: Internal event-bus order processing engine without Telegram ingress.
- `n8n-enterprise-ai-pack`: n8n AP invoice workflows with Slack approval alerts.
- `teleops`: Inbound Telegram customer support and order operations engine combining a real `aiogram 3` bot, a split-screen Telegram simulator, deterministic refund and address-change policy gates, and a Postgres-backed Human-in-the-Loop approval queue.

## Core Capabilities

- **Dual Ingress:** Accepts updates from a real Telegram bot (`POST /api/telegram/webhook` or `python -m teleops.bot` polling) and from the live Split-Screen Simulator (`POST /api/chat/send`).
- **Deterministic Policy FSM:** Every request transitions through `NEW -> ENRICHED -> AUTO_RESOLVED | NEEDS_OPERATOR_APPROVAL -> APPROVED_DISPATCHED | REJECTED_CLOSED`.
- **Policy Guardrails:** Auto-resolves verified order status and tracking lookups, allows address updates only while `PACKING`, and blocks autonomous refunds over `$50.00`, outside the `14`-day return window, or on VIP, missing, or mismatched orders.
- **Dual Intent Extractor:** Uses Gemini structured output when configured (server key or BYOK header) within per-IP rate limits, and falls back to a deterministic English and Romanian NLU parser when no key is available.
- **Security Controls:** Constant-time webhook secret verification (`hmac.compare_digest`), 1,500-character message cap, prompt-injection filtering, anti-SSRF checks on outbound escalation webhooks, and Supabase RLS via `teleops_internal.verify_server_secret()`.

## Local Setup

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env
uvicorn teleops.main:app --reload --port 8000
```

Run automated tests and lint checks:

```bash
pytest
ruff check .
```

## Documentation

- [System Architecture](docs/ARCHITECTURE.md)
- [Telegram Bot Setup](docs/TELEGRAM_SETUP.md)
- [Supabase Schema](docs/supabase_schema.sql)
- [Master Plan](MASTER_PLAN.md)

## License

[MIT](LICENSE)
