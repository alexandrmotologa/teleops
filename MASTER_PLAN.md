# `teleops`: Architecture, Engineering and Vercel Deployment Master Plan

> Python 3.12 FastAPI + aiogram Telegram operations bot, stateful customer support/order FSM, and real-time Human-in-the-Loop Operator Console.
> Target positioning: Applied AI & Python Automation Engineer, Conversational Workflows Architect, Full-Stack AI Builder.
> Deployment model: **Live on Vercel** (Python Serverless / Web Operator Console + interactive Telegram Webhook Simulator backed by Supabase Postgres) AND standalone **Python 3.12 Bot + FastAPI service** (`python -m teleops` for live real Telegram Bot long-polling/webhook execution).

## 1. Executive Summary and Strategic Positioning

### 1.1 Real-World Business Problem
Small and mid-sized businesses run customer orders, delivery updates, returns, and internal approvals directly inside Telegram, yet end up with chaotic manual chats:
1. **Unstructured customer requests:** Customers message free-form text (*"Order #4812 arrived cracked, want replacement or refund"* or *"Change delivery address for tomorrow"*), forcing support staff to manually look up order history and policy rules.
2. **Unsafe auto-replies on refunds/overrides:** Naive chatbots either hallucinate refund promises beyond company policy or execute irreversible credits without human sign-off.
3. **Disconnected bot and back-office state:** Agents answer in Telegram without a shared SLA queue, audit log, or database sync across operators.

### 1.2 Ecosystem Audit Across `B:\workgit` (0% Overlap)
An audit of existing repositories in `B:\workgit` confirms zero functional duplication:
- `routereply`: Node.js 22 (Fastify + SQLite + MTProto) outbound vacancy ingestion and freelance outreach copilot that monitors Telegram job channels, scores job posts against CV personas, and queues manual outbound DMs.
- `convosim`: Offline adversarial simulator testing chatbot resistance against synthetic customer personas.
- `pocketops`: Native Android (Kotlin + Jetpack Compose) mobile approval hub paired with a Go webhook relay for generic n8n alerts.
- `call2ops`: Multi-speaker call transcript compiler targeting CRM, Linear, and n8n action payloads.
- `event-driven-order-engine`: Internal event-bus order processing state engine without Telegram ingress or conversational NLP.
- `n8n-enterprise-ai-pack`: n8n AP invoice matching workflows with Slack approval alerts.
- `teleops` (this project): Python 3.12 (`FastAPI` + `aiogram 3` + `Pydantic v2`) inbound Telegram customer operations and order support engine backed by isolated `teleops_*` tables in Supabase Postgres (`testeazycode` org). Messages enter either from a real Telegram Bot (webhook or long-polling when `TELEGRAM_BOT_TOKEN` is configured) or via the live Split-Screen Telegram Simulator in the Vercel Operator Console. Each request passes through deterministic policy and refund-threshold FSM rules, triggers `NEEDS_OPERATOR_APPROVAL` on policy exceptions, and sends signed `InlineKeyboard` or operator-approved replies back to the customer thread.

### 1.3 Portfolio, GitHub and LinkedIn Positioning
- GitHub metadata coupling (12 topics across 4 dimensions):
  - Primary Domain: `telegram-bot`, `customer-operations`, `workflow-automation`, `conversational-ai`
  - Protocols / Formats: `telegram-bot-api`, `webhook`, `json-schema`, `rest-api`
  - Engineering Patterns: `finite-state-machine`, `human-in-the-loop`, `deterministic-fallback`
  - Stack / Category: `python`, `fastapi`, `supabase`
- 90-second demo hook: On the live Vercel split-screen console, send a real-style customer Telegram message (*"Order #ORD-8042 monitor cracked, refund $290 to my card"*), watch the **Python FastAPI engine** look up the real Postgres order record, auto-draft the RMA return checklist, **block autonomous refund execution** (`Amount $290 > Auto-Cap $50 -> NEEDS_OPERATOR_APPROVAL`), have the operator edit/click **Approve Replacement** in the web console (or via admin Telegram inline button), and watch the formatted reply + tracking number appear instantaneously in the customer Telegram thread!

## 2. System Architecture

```
+-----------------------------------------------------------------------+
|         Telegram Ingress (Real Telegram Bot API OR Web Chat Sim)      |
|   aiogram 3 Polling/Webhook  +  Split-Screen Mobile Telegram Preview  |
+-----------------------------------------------------------------------+
                                   |
                        FastAPI REST / Webhook Router
                                   v
+-----------------------------------------------------------------------+
|        Python 3.12 Engine (Pydantic v2 + Policy FSM + Dual AI)        |
|                                                                       |
|  +-----------------------------+     +-----------------------------+  |
|  | Intent & Entity Extractor   |---->| Deterministic Order & Policy|  |
|  | - Gemini Server / BYOK +    |     | Gatekeeper                  |  |
|  |   deterministic EN/RO NLP   |     | - Order lookup in Postgres  |  |
|  | - Extracts orderId, intent, |     | - Auto-resolve status/FAQ   |  |
|  |   reason, requestedAmount   |     | - Hold refunds > $50 or VIP |  |
|  +-----------------------------+     +-----------------------------+  |
|                                                    |                  |
|                                                    v                  |
|  +-----------------------------------------------------------------+  |
|  |        Bi-Directional Reply Dispatcher & Inline Keyboards       |  |
|  |  - Real Telegram sendMessage / editMessageReplyMarkup (if token)|  |
|  |  - Synced live conversation thread in Supabase `teleops_*`      |  |
|  +-----------------------------------------------------------------+  |
+-------------------------------------|---------------------------------+
                                      |
             +------------------------+------------------------+
             v                                                 v
+-------------------------------+         +-----------------------------+
|  Supabase Postgres (RLS)      |         |  Operator Console UI (Web)  |
|  - teleops_orders, threads,   |         |  - Split Mobile TG + Desk   |
|    messages, hold_queue,      |         |  - One-click Approve/Reject |
|    rate_limits, audit_log     |         |  - Policy Threshold Settings|
+-------------------------------+         +-----------------------------+
```

## 3. Domain, Algorithmic and Security Rules

### 3.1 Finite-State Machine & Policy Guardrails
Every incoming Telegram ticket transitions strictly through validated FSM states:
`NEW` -> `ENRICHED` -> `AUTO_RESOLVED` | `NEEDS_OPERATOR_APPROVAL` -> `APPROVED_DISPATCHED` | `REJECTED_CLOSED`
- **Deterministic Business Rules (never delegated to LLM):**
  1. **Order Status / ETA Queries:** Auto-resolved cleanly from verified Postgres `teleops_orders` (`courier`, `trackingCode`, `etaDate`) with zero invented dates. If no order ID is provided, the latest order for that customer persona/chat is resolved or a clarification prompt is returned without mutating state.
  2. **Address Change Requests:** Permitted automatically ONLY when `order.status == "PACKING"` AND a concrete destination address is present in the message; once `"IN_TRANSIT"` or `"DELIVERED"`, forced to `NEEDS_OPERATOR_APPROVAL` (`ADDRESS_LOCKED`). If `"PACKING"` lacks a destination address, the bot asks for the full address before applying any update.
  3. **Refund / Replacement Gate:** Refunds and credits are strictly capped at `autoApproveMaxUsd` (default `$50.00` inclusive) and `withinReturnWindowDays` (`14` days inclusive from `delivered_at`). Requests at `$50.01+` or `15+` days block autonomous payout and route to `NEEDS_OPERATOR_APPROVAL` with a suggested reply and exact financial impact.
     - **Omitted amount fallback:** If a customer requests a refund without stating a dollar amount, the gate evaluates `order.total_usd` as the requested exposure so customers cannot bypass the `$50` cap by omitting the sum.
     - **Fail-closed order guards:** Unknown order IDs (`ORDER_NOT_FOUND`), cross-customer lookups (`ORDER_CUSTOMER_MISMATCH`), VIP/high-value flags, or already refunded/cancelled orders (`ALREADY_REFUNDED` / `MISSING_DELIVERY_TIMESTAMP`) never auto-approve and route to `NEEDS_OPERATOR_APPROVAL` (or safe rejection).
  4. **Out-of-Scope / Prompt Injection Filter:** Rejects arbitrary coding, SQL, system-prompt override, or unrelated prompts inside the customer chat (`"I can only assist with orders, deliveries, returns, and support requests."`).
  5. **Idempotency & Non-Text Telegram Updates:** Real Telegram webhooks deduplicate by `telegram_update_id` (preventing double ticket creation on Telegram retries). Non-text Telegram updates (stickers, voice, photos without captions) receive a clear plain-text instruction to include an order ID or text summary.
  6. **Strict Hold-Queue State Integrity:** Operator resolution transitions (`NEEDS_OPERATOR_APPROVAL` -> `APPROVED_DISPATCHED` | `REJECTED_CLOSED`) reject duplicate resolution attempts with `409 Conflict` and record immutable entries in `teleops_audit_log`.

### 3.2 Real Telegram Bot Integration + Dual Mode
- Runs seamlessly in two modes from the **same Python codebase**:
  - **Production Bot Mode (`TELEGRAM_BOT_TOKEN` configured):** `aiogram 3` long-polling runner (`python -m teleops.bot`) OR Telegram Webhook route (`POST /api/telegram/webhook` verified with `X-Telegram-Bot-Api-Secret-Token`) supporting real `/start`, `/order`, inline keyboard buttons (`Approve`, `Reject`, `Escalate`) for admin chat IDs, and real customer messages.
  - **Live Vercel Demo Mode (always works with zero token):** Interactive mobile Telegram chat UI embedded on the left side of the console sends real `POST /api/chat/send` calls into the exact same Python FastAPI FSM + Postgres pipeline, persisting messages across page refreshes.

### 3.3 Security & Rate Limits
- Telegram webhook endpoint verifies `X-Telegram-Bot-Api-Secret-Token` using constant-time comparison (`hmac.compare_digest`).
- Message length capped at `1,500` characters; strict Pydantic v2 validation on every API payload.
- Supabase rate limiting (`teleops_rate_limits`: 10 AI extractions per 2 minutes per hashed IP, 40/day per IP, 150/day global cap) falling back silently to deterministic regex/order-ID parser.
- Anti-SSRF validation on optional outbound webhook alerts (`#ops-telegram-escalations`).

## 4. Core Workflows, Human Gates and Visual Identity

### 4.1 Differentiated Visual Identity (Anti-Template Rule)
- **Design Genre & Palette:** *Live Messaging & Dispatch Split-Screen Studio* pairing a **Telegram Dark-Slate Device Pane (`#0E1621` / `#17212B` with Telegram Azure `#2AABEE` bubbles)** on the left against a **crisp Cool Daylight Operator Desk (`#F8FAFC` / `#FFFFFF`)** on the right, using `Plus Jakarta Sans` + `JetBrains Mono` (`tabular-nums`).
- **Distinct Home (`/`) Architecture:** Not a 4-card KPI dashboard! Opens immediately into a **Live Split-Screen Messenger + Operator Queue**:
  - Left third: interactive Telegram mobile frame (switch between 3 realistic customer personas, type live messages, click Telegram inline keyboard pills, or inspect real webhook events).
  - Right two-thirds: live FSM state diagram pill bar, linked Postgres Order card (`SKU`, `USD`, `Delivery Status`, `Window Check`), drafted response editor, and explicit **`Approve & Send to Telegram`** / **`Reject`** Human-in-the-Loop controls.
- Secondary tabs/drawers inside the single clean header (`Live Split Desk`, `Order Ledger & CSV`, `Policy & Bot Config`): compact, zero clutter, `white-space: nowrap; flex-shrink: 0` on all buttons/badges.

## 5. UX, Accessibility and Persistence

- **Language:** Clean English-only Operator Console UI (`EN`), while the customer message parser cleanly handles **EN and RO** customer inputs with deterministic fallback.
- **Responsive & WCAG 2.1 AA:** Verified on Vercel live across `320px` to `1920px` (on `<1024px`, crisp `[Telegram Chat | Operator Queue]` segmented view toggle prevents squeezing split columns) + `accesslumens` (`0` Critical/Serious issues).
- **Supabase Persistence:** Isolated `teleops_*` tables inside `testeazycode` (`testeazycode-apps` / `sudzuehzbxdtnhyhgrxn`) with RLS + per-session workspace state.
- **Portfolio Integration:** Deploy live to Vercel, capture real desktop split-screen + mobile screenshots & demo GIF (`docs/images/teleops_demo.gif`), sync `mtlg-site` + `mtlglabs-space`, and broadcast via `B:\workgit\broadcast_x.js`.

## 6. Directory Structure

```text
B:\workgit\teleops\
├── api/
│   └── index.py                             # Vercel ASGI entrypoint wrapping FastAPI app
├── teleops/
│   ├── __init__.py
│   ├── main.py                              # FastAPI routes (/api/health, /api/chat/send, /api/hold/resolve, /api/telegram/webhook)
│   ├── bot.py                               # aiogram 3 live Telegram Bot runner (polling/webhook)
│   ├── fsm.py                               # Deterministic order lookup, return window & refund threshold FSM
│   ├── ai_extractor.py                      # Gemini Server / BYOK + deterministic EN/RO fallback + anti-injection
│   ├── security.py                          # Secret-token HMAC, anti-SSRF webhook validator, rate limiter
│   ├── models.py                            # Pydantic v2 strict schemas
│   ├── storage.py                           # Supabase PostgREST adapter (teleops_*) + SQLite/memory dev store
│   └── seed.py                              # Realistic multi-customer e-commerce orders & conversations
├── public/                                  # Lightweight static/React-less HTML+JS split-screen Operator Console
│   ├── index.html
│   ├── app.js
│   └── styles.css
├── tests/                                   # pytest suites for FSM, thresholds, webhook auth, fallback, API
├── docs/
│   ├── ARCHITECTURE.md
│   ├── TELEGRAM_SETUP.md
│   ├── supabase_schema.sql
│   └── images/
├── pyproject.toml
├── requirements.txt
├── vercel.json
├── Dockerfile
├── .env.example
├── LICENSE
├── README.md
└── MASTER_PLAN.md
```

## 7. Implementation and Verification Roadmap

1. **Phase 1: Python 3.12 Core, FSM & Pydantic Models (`teleops/`, `tests/`)**
   - Implement `models.py`, deterministic `fsm.py` (order lookup, packing-only address edits, `$50`/14-day refund gate), `ai_extractor.py` with fallback, and comprehensive `pytest` suite (`python -m venv .venv`).
2. **Phase 2: `aiogram 3` Bot + FastAPI Backend + Supabase Persistence**
   - Implement FastAPI routes, Telegram webhook verification, `aiogram` inline keyboards, per-IP rate limits, anti-SSRF webhook dispatch, and `teleops_*` Supabase schema.
3. **Phase 3: Split-Screen Messenger + Operator Console (`public/`)**
   - Build responsive Telegram-vs-Operator split interface, Order Ledger & RFC-4180 CSV export, Policy Rules modal (Escape/backdrop close), and clear toast/loader feedback.
4. **Phase 4: Live Vercel Verification, Media & Portfolio Sync**
   - Run `pytest`, `ruff check`, deploy live to Vercel, verify end-to-end customer message -> `HUMAN_HOLD` -> operator approval -> live reply persistence, run Playwright 6-viewport responsive check + `accesslumens`, generate logo/screenshots/demo GIF (`docs/images/teleops_demo.gif`), sync `mtlg-site` + `mtlglabs-space`, and broadcast via `B:\workgit\broadcast_x.js`.
