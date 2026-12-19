<p align="center">
  <img src="docs/images/logo.png?raw=true" alt="TeleOps Logo" width="130" style="border-radius: 24px;" />
</p>

<h1 align="center">TeleOps</h1>

<p align="center">
  <strong>Python 3.12 FastAPI and aiogram 3 Telegram customer operations engine with deterministic policy FSM, Human-in-the-Loop approval queue, and Supabase Postgres.</strong>
</p>

<p align="center">
  <a href="https://teleops.vercel.app">Live Console</a> |
  <a href="docs/ARCHITECTURE.md">Architecture</a> |
  <a href="docs/TELEGRAM_SETUP.md">Telegram Setup</a> |
  <a href="LICENSE">MIT License</a>
</p>

<p align="center">
  <img src="docs/images/teleops_demo.gif" alt="TeleOps Walkthrough Demo" width="820" />
</p>

## Overview

TeleOps receives inbound customer support and order requests from Telegram (either via a real `aiogram 3` bot or the Split-Screen Operator Console simulator), extracts intents and order entities, evaluates deterministic refund and address-change policy gates, holds policy exceptions for operator sign-off, and dispatches verified replies back to the customer thread.

## Ecosystem Positioning (0% Overlap)

TeleOps occupies a distinct operational boundary relative to companion projects:

- [routereply](https://github.com/alexandrmotologa/routereply): Node.js 22 (Fastify + SQLite + MTProto) outbound vacancy ingestion and freelance outreach copilot for Telegram job channels.
- [convosim](https://github.com/alexandrmotologa/convosim): Offline adversarial simulator evaluating chatbot resistance against synthetic customer personas.
- [pocketops](https://github.com/alexandrmotologa/pocketops): Native Android Kotlin approval app paired with a Go relay for generic n8n alerts.
- [event-driven-order-engine](https://github.com/alexandrmotologa/event-driven-order-engine): Internal event-bus order processing engine without Telegram ingress.
- [n8n-enterprise-ai-pack](https://github.com/alexandrmotologa/n8n-enterprise-ai-pack): n8n AP invoice workflows with Slack approval alerts.
- `teleops`: Inbound Telegram customer support and order operations engine combining a real `aiogram 3` bot, a split-screen Telegram simulator, deterministic refund and address-change policy gates, and a Supabase Postgres Human-in-the-Loop approval queue.

## Core Capabilities

- **Dual Ingress:** Accepts updates from a real Telegram bot (`POST /api/telegram/webhook` or `python -m teleops.bot` polling), the live Split-Screen Simulator (`POST /api/chat/send`), and the built-in `POST /api/telegram/simulate-webhook` payload tester.
- **Deterministic Policy FSM:** Every ticket transitions through validated states: `NEW -> ENRICHED -> AUTO_RESOLVED | NEEDS_OPERATOR_APPROVAL -> APPROVED_DISPATCHED | REJECTED_CLOSED`. Follow-up order checks preserve `NEEDS_OPERATOR_APPROVAL` while a hold item remains `PENDING`.
- **Policy Guardrails:** Auto-resolves verified order status and tracking lookups, allows address updates only while `PACKING`, updates `teleops_orders.shipping_address` when an in-transit address hold is approved, and blocks autonomous refunds over `$50.00`, outside the `14`-day return window, or on VIP, missing, or cross-customer orders.
- **Dual Intent Extractor:** Uses Gemini structured JSON output when configured (server key or browser BYOK header) within per-IP rate limits (`10/2m`, `40/day` per IP, `150/day` global), and falls back to a deterministic English and Romanian NLU parser when no key is available.
- **Security Controls:** Constant-time webhook secret verification (`hmac.compare_digest`), `telegram_update_id` deduplication, 1,500-character message cap, prompt-injection filtering, anti-SSRF checks on outbound escalation webhooks, RFC-4180 CSV formula sanitization, and Supabase RLS via `teleops_internal.verify_server_secret()`.

## Operator Console Screenshots

| Split Desk (Hold Queue) | Approved Dispatch Flow |
|:---:|:---:|
| <img src="docs/images/teleops_split_desk.png" alt="TeleOps Split Desk Hold Queue" width="420" /> | <img src="docs/images/teleops_approved_flow.png" alt="TeleOps Approved Dispatch Flow" width="420" /> |

| Order Ledger & CSV Export | Mobile Split View (375px) |
|:---:|:---:|
| <img src="docs/images/teleops_ledger.png" alt="TeleOps Order Ledger" width="420" /> | <img src="docs/images/teleops_mobile.png" alt="TeleOps Mobile View" width="220" /> |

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
