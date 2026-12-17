"""FastAPI REST API, Telegram Webhook router, and static Operator Console server."""

from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from teleops import __version__
from teleops.bot import process_webhook_update
from teleops.models import ChatSendRequest, HoldResolveRequest, PolicySettings
from teleops.security import validate_outbound_webhook_url, verify_telegram_secret
from teleops.service import TeleOpsService
from teleops.storage import ConflictError, NotFoundError, StorageBackend, build_storage_from_env

load_dotenv()

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"


def _sanitize_session_key(raw_key: str | None) -> str:
    if not raw_key:
        return "demo-default"
    cleaned = "".join(ch for ch in raw_key.strip() if ch.isalnum() or ch in "-_")
    return cleaned[:64] or "demo-default"


def _extract_client_ip(request: Request) -> str:
    """Extract a validated client IP from reverse-proxy headers or socket peer."""
    for header_name in ("x-forwarded-for", "x-real-ip"):
        raw = request.headers.get(header_name, "").strip()
        if not raw:
            continue
        first_hop = raw.split(",")[0].strip()
        try:
            ipaddress.ip_address(first_hop)
            return first_hop
        except ValueError:
            continue
    return request.client.host if request.client else "127.0.0.1"


def _csv_safe_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def create_app(storage: StorageBackend | None = None) -> FastAPI:
    """Build and configure the TeleOps FastAPI application."""
    backend = storage or build_storage_from_env()
    service = TeleOpsService(backend)

    app = FastAPI(
        title="TeleOps",
        version=__version__,
        description="Telegram customer operations engine with deterministic policy FSM.",
    )

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        bot_ok, gemini_ok = service.get_runtime_flags()
        return {
            "status": "ok",
            "version": __version__,
            "storage_mode": backend.mode_name,
            "telegram_bot_configured": bot_ok,
            "gemini_server_configured": gemini_ok,
        }

    @app.get("/api/workspace")
    async def get_workspace(
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        session_key = _sanitize_session_key(x_teleops_session)
        bot_ok, gemini_ok = service.get_runtime_flags()
        state = await backend.get_workspace_state(
            session_key=session_key,
            telegram_bot_configured=bot_ok,
            gemini_server_configured=gemini_ok,
        )
        return JSONResponse(content=state.model_dump(mode="json"))

    @app.post("/api/workspace/reset")
    async def reset_workspace(
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        session_key = _sanitize_session_key(x_teleops_session)
        await backend.reset_workspace(session_key)
        bot_ok, gemini_ok = service.get_runtime_flags()
        state = await backend.get_workspace_state(
            session_key=session_key,
            telegram_bot_configured=bot_ok,
            gemini_server_configured=gemini_ok,
        )
        return JSONResponse(content=state.model_dump(mode="json"))

    @app.put("/api/policy")
    async def update_policy(
        payload: PolicySettings,
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        session_key = _sanitize_session_key(x_teleops_session)
        if payload.escalation_webhook_url:
            try:
                payload.escalation_webhook_url = validate_outbound_webhook_url(
                    payload.escalation_webhook_url, resolve_dns=True
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated = await backend.update_policy(session_key, payload)
        ws = await backend.ensure_workspace(session_key)
        await backend.append_audit_log(
            workspace_id=str(ws["id"]),
            event_type="POLICY_UPDATED",
            actor="operator",
            target_id=session_key,
            details={
                "auto_approve_max_usd": f"{updated.auto_approve_max_usd:.2f}",
                "within_return_window_days": updated.within_return_window_days,
                "webhook_configured": bool(updated.escalation_webhook_url),
            },
        )
        return JSONResponse(content=updated.model_dump(mode="json"))

    @app.post("/api/chat/send")
    async def chat_send(
        payload: ChatSendRequest,
        request: Request,
        x_teleops_session: str | None = Header(default=None),
        x_gemini_api_key: str | None = Header(default=None),
    ) -> JSONResponse:
        session_key = _sanitize_session_key(x_teleops_session)
        client_ip = _extract_client_ip(request)
        result = await service.process_customer_message(
            session_key=session_key,
            chat_id=payload.chat_id,
            customer_id=payload.customer_id,
            customer_name=payload.customer_name,
            customer_handle=payload.customer_handle,
            message_text=payload.message,
            source="simulator",
            client_ip=client_ip,
            byok_gemini_key=x_gemini_api_key,
        )
        return JSONResponse(content=result)

    @app.post("/api/telegram/simulate-webhook")
    async def simulate_telegram_webhook(
        payload: ChatSendRequest,
        request: Request,
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        """Build a Telegram Bot API Update object and route it through process_webhook_update."""
        session_key = _sanitize_session_key(x_teleops_session)
        update_id = int(time.time() * 1000) % 2_000_000_000
        parts = payload.customer_name.split(maxsplit=1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else None
        username = payload.customer_handle.lstrip("@")
        chat_num = (
            int(hashlib.sha256(payload.chat_id.encode()).hexdigest()[:8], 16) % 900_000_000
            + 100_000_000
        )
        user_num = (
            int(hashlib.sha256(payload.customer_id.encode()).hexdigest()[:8], 16) % 900_000_000
            + 100_000_000
        )
        telegram_update: dict[str, Any] = {
            "update_id": update_id,
            "message": {
                "message_id": update_id % 1_000_000,
                "date": int(time.time()),
                "chat": {"id": chat_num, "type": "private"},
                "from": {
                    "id": user_num,
                    "is_bot": False,
                    "first_name": first_name,
                    "last_name": last_name,
                    "username": username,
                },
                "text": payload.message,
            },
        }
        result = await process_webhook_update(
            telegram_update, service=service, session_key=session_key
        )
        return JSONResponse(
            content={
                "telegram_update": telegram_update,
                "client_ip": _extract_client_ip(request),
                "result": result,
            }
        )

    @app.post("/api/hold/resolve")
    async def hold_resolve(
        payload: HoldResolveRequest,
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        session_key = _sanitize_session_key(x_teleops_session)
        try:
            result = await service.resolve_hold(session_key=session_key, req=payload)
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(content=result)

    @app.post("/api/telegram/webhook")
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
        x_teleops_session: str | None = Header(default=None),
    ) -> JSONResponse:
        expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        if not verify_telegram_secret(x_telegram_bot_api_secret_token, expected_secret):
            raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret token.")

        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Malformed JSON body.") from exc

        session_key = _sanitize_session_key(x_teleops_session)
        try:
            result = await process_webhook_update(body, service=service, session_key=session_key)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="Invalid Telegram Update payload.") from exc
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=result)

    @app.get("/api/orders/export.csv")
    async def export_orders_csv(
        x_teleops_session: str | None = Header(default=None),
        session: str | None = None,
    ) -> Response:
        session_key = _sanitize_session_key(x_teleops_session or session)
        ws = await backend.ensure_workspace(session_key)
        orders = await backend.list_orders(str(ws["id"]))
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(
            [
                "order_id",
                "customer_name",
                "customer_handle",
                "sku",
                "item_title",
                "total_usd",
                "status",
                "courier",
                "tracking_code",
                "eta_date",
                "shipping_address",
                "vip_tier",
            ]
        )
        for order in orders:
            writer.writerow(
                [
                    _csv_safe_cell(order.order_id),
                    _csv_safe_cell(order.customer_name),
                    _csv_safe_cell(order.customer_handle),
                    _csv_safe_cell(order.sku),
                    _csv_safe_cell(order.item_title),
                    _csv_safe_cell(f"{order.total_usd:.2f}"),
                    _csv_safe_cell(order.status.value),
                    _csv_safe_cell(order.courier),
                    _csv_safe_cell(order.tracking_code),
                    _csv_safe_cell(order.eta_date),
                    _csv_safe_cell(order.shipping_address),
                    _csv_safe_cell("YES" if order.vip_tier else "NO"),
                ]
            )
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="teleops-orders.csv"'},
        )

    if PUBLIC_DIR.exists():
        app.mount("/", StaticFiles(directory=str(PUBLIC_DIR), html=True), name="static")

    return app


app = create_app()
