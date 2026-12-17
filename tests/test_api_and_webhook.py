"""End-to-end API, SQLite WAL persistence, rate limit, CSV, and webhook tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.index import app as vercel_entry_app
from teleops.main import create_app
from teleops.storage import MemoryStorage, SqliteStorage


def test_end_to_end_hold_and_resolve_with_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "teleops_test.db"
    storage = SqliteStorage(str(db_file))
    app = create_app(storage=storage)
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["storage_mode"] == "sqlite"

    headers = {"X-TeleOps-Session": "pytest-session"}
    send_resp = client.post(
        "/api/chat/send",
        headers=headers,
        json={
            "chat_id": "sim_elena_101",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "message": "Order #ORD-8042 monitor cracked, refund $290 to my card",
        },
    )
    assert send_resp.status_code == 200
    payload = send_resp.json()
    assert payload["evaluation"]["fsm_state"] == "NEEDS_OPERATOR_APPROVAL"
    hold_id = payload["hold_item"]["id"]

    resolve_resp = client.post(
        "/api/hold/resolve",
        headers=headers,
        json={
            "hold_id": hold_id,
            "action": "approve",
            "reply_text": "Approved replacement for ORD-8042. Return label sent.",
            "operator_note": "Verified photo proof",
        },
    )
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["hold_item"]["status"] == "APPROVED_DISPATCHED"

    # Double resolution must fail with 409 Conflict
    dup_resolve = client.post(
        "/api/hold/resolve",
        headers=headers,
        json={
            "hold_id": hold_id,
            "action": "reject",
            "reply_text": "Duplicate attempt",
        },
    )
    assert dup_resolve.status_code == 409

    # Verify persistence across workspace reload
    ws = client.get("/api/workspace", headers=headers).json()
    ord_8042 = next(o for o in ws["orders"] if o["order_id"] == "ORD-8042")
    assert ord_8042["status"] == "REFUNDED"
    assert any(
        m["role"] == "operator" and "Approved replacement" in m["body"] for m in ws["messages"]
    )


def test_telegram_webhook_auth_and_deduplication(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test-secret-123")
    app = create_app(storage=MemoryStorage())
    client = TestClient(app)

    update_payload = {
        "update_id": 90001,
        "message": {
            "message_id": 44,
            "date": 1734451200,
            "chat": {"id": 555001, "type": "private"},
            "from": {
                "id": 555001,
                "is_bot": False,
                "first_name": "Elena",
                "last_name": "Ionescu",
                "username": "elena_ionescu",
            },
            "text": "Check status for ORD-8042",
        },
    }

    bad = client.post("/api/telegram/webhook", json=update_payload)
    assert bad.status_code == 401

    ok = client.post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "test-secret-123"},
        json=update_payload,
    )
    assert ok.status_code == 200
    assert ok.json()["deduplicated"] is False

    dup = client.post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "test-secret-123"},
        json=update_payload,
    )
    assert dup.status_code == 200
    assert dup.json()["deduplicated"] is True


def test_policy_ssrf_validation_and_csv_export() -> None:
    app = create_app(storage=MemoryStorage())
    client = TestClient(app)

    bad_policy = client.put(
        "/api/policy",
        json={
            "auto_approve_max_usd": 50,
            "within_return_window_days": 14,
            "escalation_webhook_url": "http://127.0.0.1:9000/hook",
        },
    )
    assert bad_policy.status_code == 422

    csv_resp = client.get("/api/orders/export.csv")
    assert csv_resp.status_code == 200
    assert "ORD-8042" in csv_resp.text
    assert csv_resp.headers["content-type"].startswith("text/csv")


@pytest.mark.asyncio
async def test_rate_limit_caps() -> None:
    storage = MemoryStorage()
    for i in range(10):
        d = await storage.check_and_increment_ai_rate_limit("hashed-ip-1")
        assert d.allowed is True, f"Call {i} should pass"
    blocked = await storage.check_and_increment_ai_rate_limit("hashed-ip-1")
    assert blocked.allowed is False
    assert blocked.reason == "ip_2m_cap"


def test_vercel_rewrite_path_middleware() -> None:
    client = TestClient(vercel_entry_app)
    resp = client.get("/api/index.py?__vercel_path=/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_address_change_hold_approval_updates_shipping_address(tmp_path: Path) -> None:
    storage = SqliteStorage(str(tmp_path / "addr_hold.db"))
    app = create_app(storage=storage)
    client = TestClient(app)
    headers = {"X-TeleOps-Session": "addr-test"}

    send_resp = client.post(
        "/api/chat/send",
        headers=headers,
        json={
            "chat_id": "sim_sofia_303",
            "customer_id": "tg_sofia_303",
            "customer_name": "Sofia Lindqvist",
            "customer_handle": "@sofia_lind",
            "message": "Change delivery address for ORD-8061 to Kungsgatan 12, Stockholm",
        },
    )
    assert send_resp.status_code == 200
    hold_id = send_resp.json()["hold_item"]["id"]
    assert send_resp.json()["hold_item"]["requested_new_address"] == "Kungsgatan 12, Stockholm"

    approve_resp = client.post(
        "/api/hold/resolve",
        headers=headers,
        json={
            "hold_id": hold_id,
            "action": "approve",
            "reply_text": "Carrier intercept approved for Kungsgatan 12, Stockholm.",
        },
    )
    assert approve_resp.status_code == 200

    ws = client.get("/api/workspace", headers=headers).json()
    ord_8061 = next(o for o in ws["orders"] if o["order_id"] == "ORD-8061")
    assert ord_8061["shipping_address"] == "Kungsgatan 12, Stockholm"


def test_check_order_followup_preserves_pending_hold_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "cb-secret")
    app = create_app(storage=MemoryStorage())
    client = TestClient(app)
    headers = {"X-TeleOps-Session": "pending-preserve"}

    hold_resp = client.post(
        "/api/chat/send",
        headers=headers,
        json={
            "chat_id": "sim_elena_101",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "message": "Order #ORD-8042 monitor cracked, refund $290 to my card",
        },
    )
    assert hold_resp.json()["thread"]["fsm_state"] == "NEEDS_OPERATOR_APPROVAL"

    followup = client.post(
        "/api/chat/send",
        headers=headers,
        json={
            "chat_id": "sim_elena_101",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "message": "Check order status for ORD-8042",
        },
    )
    assert followup.status_code == 200
    assert followup.json()["thread"]["fsm_state"] == "NEEDS_OPERATOR_APPROVAL"

    cb_resp = client.post(
        "/api/telegram/webhook",
        headers={
            "X-Telegram-Bot-Api-Secret-Token": "cb-secret",
            "X-TeleOps-Session": "pending-preserve",
        },
        json={
            "update_id": 99123,
            "callback_query": {
                "id": "cbq-1",
                "from": {"id": 101, "is_bot": False, "first_name": "Elena"},
                "chat_instance": "ci-1",
                "data": "status:ORD-8042",
            },
        },
    )
    assert cb_resp.status_code == 200
    assert cb_resp.json()["deduplicated"] is False


def test_simulated_webhook_and_forwarded_ip_header() -> None:
    app = create_app(storage=MemoryStorage())
    client = TestClient(app)
    resp = client.post(
        "/api/telegram/simulate-webhook",
        headers={
            "X-TeleOps-Session": "sim-wh-test",
            "X-Forwarded-For": "203.0.113.42, 10.0.0.1",
        },
        json={
            "chat_id": "tg_webhook_sim_901",
            "customer_id": "tg_webhook_sim_901",
            "customer_name": "Telegram Webhook Tester",
            "customer_handle": "@tg_webhook_sim",
            "message": "Order #ORD-9910 monitor cracked, refund $140",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["client_ip"] == "203.0.113.42"
    assert body["result"]["hold_item"]["gate_reason"] == "ORDER_NOT_FOUND"
