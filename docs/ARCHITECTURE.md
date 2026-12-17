# TeleOps Architecture

TeleOps processes inbound customer support and order requests from Telegram and routes each ticket through a deterministic finite-state machine before returning replies or dispatching them to a human operator.

## Processing Pipeline

1. **Ingress (`POST /api/chat/send`, `POST /api/telegram/webhook`, or `python -m teleops.bot`)**
   Incoming messages are validated with Pydantic v2 (1 to 1,500 characters) and checked for duplicate `telegram_update_id` values on Telegram webhooks.
2. **Prompt-Injection & Scope Filter (`teleops/ai_extractor.py`)**
   Before running extraction, a deterministic filter screens out off-topic requests (code generation, SQL probes, system-prompt overrides) and returns a fixed boundary message.
3. **Dual Intent & Entity Extraction (`teleops/ai_extractor.py`)**
   When rate limits permit and a Gemini key is available (server environment or user BYOK header), structured JSON extraction extracts `intent`, `order_id`, `requested_amount_usd`, `new_address`, and `reason`. When no LLM key is configured or rate limits are reached, a deterministic English and Romanian parser extracts the same fields with identical schema guarantees.
4. **Deterministic Policy FSM (`teleops/fsm.py`)**
   Every ticket transitions through validated states:
   `NEW` -> `ENRICHED` -> `AUTO_RESOLVED` | `NEEDS_OPERATOR_APPROVAL` -> `APPROVED_DISPATCHED` | `REJECTED_CLOSED`

   Gate rules:
   - **Order status and ETA queries:** Resolved directly from `teleops_orders` (`courier`, `tracking_code`, `eta_date`).
   - **Address changes:** Permitted automatically only when `order.status == "PACKING"` and a destination address is supplied. Orders in `IN_TRANSIT` or `DELIVERED` move to `NEEDS_OPERATOR_APPROVAL`.
   - **Refund and replacement requests:** Capped at `auto_approve_max_usd` (default `$50.00`) and `within_return_window_days` (default `14` days from `delivered_at`). Requests omitting a dollar sum default to `order.total_usd`. Requests above the cap, outside the window, for unknown or mismatched orders, for already refunded orders, or for VIP orders hold for operator approval.
5. **Storage & RLS (`teleops/storage.py`)**
   State persists in isolated `teleops_*` tables inside Supabase Postgres (`testeazycode` project) protected by `teleops_internal.verify_server_secret()` RLS policies. Local tests and offline runs can use SQLite or in-memory storage.
6. **Outbound Security (`teleops/security.py`)**
   Telegram webhook headers are checked with `hmac.compare_digest`. Optional escalation webhooks are filtered against private, loopback, link-local, and metadata IP ranges to block SSRF.
