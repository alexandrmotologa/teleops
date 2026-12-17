"""Persistence layer supporting Supabase PostgREST (RLS), SQLite WAL, and Memory."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx

from teleops.models import (
    AuditLogRecord,
    FsmState,
    GateReason,
    HoldItemRecord,
    IntentType,
    MessageRecord,
    OrderRecord,
    OrderStatus,
    PolicySettings,
    ThreadRecord,
    WorkspaceStateResponse,
)
from teleops.security import RateLimitDecision
from teleops.seed import build_seed_orders, build_seed_threads


class ConflictError(Exception):
    """Raised when a hold queue item has already been resolved."""


class NotFoundError(Exception):
    """Raised when a requested workspace, order, or hold item does not exist."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_dt(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val
    return datetime.fromisoformat(str(val).replace("Z", "+00:00"))


def _to_order_record(row: dict[str, Any]) -> OrderRecord:
    return OrderRecord(
        id=str(row["id"]),
        order_id=row["order_id"],
        customer_id=row["customer_id"],
        customer_name=row["customer_name"],
        customer_handle=row["customer_handle"],
        sku=row["sku"],
        item_title=row["item_title"],
        total_usd=Decimal(str(row["total_usd"])),
        status=OrderStatus(row["status"]),
        courier=row["courier"],
        tracking_code=row["tracking_code"],
        eta_date=row["eta_date"],
        shipping_address=row["shipping_address"],
        vip_tier=bool(row.get("vip_tier", False)),
        delivered_at=_parse_dt(row["delivered_at"]) if row.get("delivered_at") else None,
        created_at=_parse_dt(row["created_at"]),
    )


def _to_thread_record(row: dict[str, Any]) -> ThreadRecord:
    return ThreadRecord(
        id=str(row["id"]),
        chat_id=row["chat_id"],
        customer_id=row["customer_id"],
        customer_name=row["customer_name"],
        customer_handle=row["customer_handle"],
        source=row["source"],
        fsm_state=FsmState(row["fsm_state"]),
        last_order_id=row.get("last_order_id"),
        updated_at=_parse_dt(row["updated_at"]),
        created_at=_parse_dt(row["created_at"]),
    )


def _to_message_record(row: dict[str, Any]) -> MessageRecord:
    kb = row.get("inline_keyboard")
    if isinstance(kb, str):
        kb = json.loads(kb)
    return MessageRecord(
        id=str(row["id"]),
        thread_id=str(row["thread_id"]),
        role=row["role"],
        body=row["body"],
        intent=IntentType(row["intent"]) if row.get("intent") else None,
        order_id=row.get("order_id"),
        fsm_state=FsmState(row["fsm_state"]) if row.get("fsm_state") else None,
        telegram_update_id=row.get("telegram_update_id"),
        telegram_message_id=row.get("telegram_message_id"),
        extraction_source=row.get("extraction_source"),
        inline_keyboard=kb,
        created_at=_parse_dt(row["created_at"]),
    )


def _to_hold_record(row: dict[str, Any]) -> HoldItemRecord:
    req_amt = row.get("requested_amount_usd")
    return HoldItemRecord(
        id=str(row["id"]),
        thread_id=str(row["thread_id"]),
        message_id=str(row["message_id"]) if row.get("message_id") else None,
        order_id=row.get("order_id"),
        customer_name=row["customer_name"],
        customer_handle=row["customer_handle"],
        intent=IntentType(row["intent"]),
        gate_reason=GateReason(row["gate_reason"]),
        requested_amount_usd=Decimal(str(req_amt)) if req_amt is not None else None,
        requested_new_address=row.get("requested_new_address"),
        financial_impact_usd=Decimal(str(row.get("financial_impact_usd", "0.00"))),
        suggested_reply=row["suggested_reply"],
        final_reply=row.get("final_reply"),
        status=row["status"],
        operator_note=row.get("operator_note"),
        resolved_by=row.get("resolved_by"),
        resolved_at=_parse_dt(row["resolved_at"]) if row.get("resolved_at") else None,
        created_at=_parse_dt(row["created_at"]),
    )


def _to_audit_record(row: dict[str, Any]) -> AuditLogRecord:
    details = row.get("details") or {}
    if isinstance(details, str):
        details = json.loads(details)
    return AuditLogRecord(
        id=str(row["id"]),
        event_type=row["event_type"],
        actor=row["actor"],
        target_id=row.get("target_id"),
        details=details,
        created_at=_parse_dt(row["created_at"]),
    )


def _rate_buckets(now: datetime) -> tuple[str, str]:
    epoch_2m = int(now.timestamp()) // 120
    day_bucket = now.strftime("%Y-%m-%d")
    return f"2m:{epoch_2m}", f"day:{day_bucket}"


class StorageBackend(Protocol):
    """Protocol implemented by Memory, SQLite, and Supabase storage backends."""

    mode_name: str

    async def ensure_workspace(self, session_key: str) -> dict[str, Any]: ...
    async def reset_workspace(self, session_key: str) -> dict[str, Any]: ...
    async def get_workspace_state(
        self,
        session_key: str,
        telegram_bot_configured: bool,
        gemini_server_configured: bool,
    ) -> WorkspaceStateResponse: ...
    async def update_policy(self, session_key: str, policy: PolicySettings) -> PolicySettings: ...
    async def list_orders(self, workspace_id: str) -> list[OrderRecord]: ...
    async def find_message_by_update_id(
        self, workspace_id: str, telegram_update_id: int
    ) -> MessageRecord | None: ...
    async def upsert_thread(
        self,
        workspace_id: str,
        chat_id: str,
        customer_id: str,
        customer_name: str,
        customer_handle: str,
        source: str,
        fsm_state: FsmState,
        last_order_id: str | None,
    ) -> ThreadRecord: ...
    async def get_thread(self, workspace_id: str, thread_id: str) -> ThreadRecord | None: ...
    async def insert_message(
        self,
        workspace_id: str,
        thread_id: str,
        role: str,
        body: str,
        intent: IntentType | None = None,
        order_id: str | None = None,
        fsm_state: FsmState | None = None,
        telegram_update_id: int | None = None,
        telegram_message_id: int | None = None,
        extraction_source: str | None = None,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> MessageRecord: ...
    async def update_order_fields(
        self,
        workspace_id: str,
        order_id: str,
        shipping_address: str | None = None,
        status: OrderStatus | None = None,
    ) -> OrderRecord | None: ...
    async def create_hold_item(
        self,
        workspace_id: str,
        thread_id: str,
        message_id: str | None,
        order_id: str | None,
        customer_name: str,
        customer_handle: str,
        intent: IntentType,
        gate_reason: GateReason,
        requested_amount_usd: Decimal | None,
        requested_new_address: str | None,
        financial_impact_usd: Decimal,
        suggested_reply: str,
    ) -> HoldItemRecord: ...
    async def has_pending_hold_for_chat(self, workspace_id: str, chat_id: str) -> bool: ...
    async def get_hold_item(self, workspace_id: str, hold_id: str) -> HoldItemRecord | None: ...
    async def resolve_hold_item(
        self,
        workspace_id: str,
        hold_id: str,
        status: str,
        final_reply: str,
        operator_note: str | None,
        resolved_by: str,
    ) -> HoldItemRecord: ...
    async def append_audit_log(
        self,
        workspace_id: str,
        event_type: str,
        actor: str,
        target_id: str | None,
        details: dict[str, Any],
    ) -> AuditLogRecord: ...
    async def check_and_increment_ai_rate_limit(
        self, hashed_ip: str, now: datetime | None = None
    ) -> RateLimitDecision: ...


class MemoryStorage:
    """In-memory backend for unit tests and zero-config execution."""

    mode_name = "memory"

    def __init__(self) -> None:
        self.workspaces: dict[str, dict[str, Any]] = {}
        self.orders: dict[str, list[dict[str, Any]]] = {}
        self.threads: dict[str, list[dict[str, Any]]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.holds: dict[str, list[dict[str, Any]]] = {}
        self.audits: dict[str, list[dict[str, Any]]] = {}
        self.rate_limits: dict[tuple[str, str], int] = {}

    async def ensure_workspace(self, session_key: str) -> dict[str, Any]:
        for ws in self.workspaces.values():
            if ws["session_key"] == session_key:
                return ws

        ws_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        ws = {
            "id": ws_id,
            "session_key": session_key,
            "auto_approve_max_usd": "50.00",
            "within_return_window_days": 14,
            "escalation_webhook_url": os.getenv("TELEOPS_ESCALATION_WEBHOOK_URL") or None,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        self.workspaces[ws_id] = ws
        self.orders[ws_id] = [
            {
                "id": str(uuid.uuid4()),
                "workspace_id": ws_id,
                **o,
                "total_usd": str(o["total_usd"]),
                "delivered_at": o["delivered_at"].isoformat() if o["delivered_at"] else None,
                "created_at": o["created_at"].isoformat(),
            }
            for o in build_seed_orders(now)
        ]
        self.threads[ws_id] = []
        self.messages[ws_id] = []
        for t in build_seed_threads(now):
            tid = str(uuid.uuid4())
            self.threads[ws_id].append(
                {
                    "id": tid,
                    "workspace_id": ws_id,
                    "chat_id": t["chat_id"],
                    "customer_id": t["customer_id"],
                    "customer_name": t["customer_name"],
                    "customer_handle": t["customer_handle"],
                    "source": t["source"],
                    "fsm_state": t["fsm_state"],
                    "last_order_id": t["last_order_id"],
                    "updated_at": t["updated_at"].isoformat(),
                    "created_at": t["created_at"].isoformat(),
                }
            )
            for msg in t["seed_messages"]:
                self.messages[ws_id].append(
                    {
                        "id": str(uuid.uuid4()),
                        "workspace_id": ws_id,
                        "thread_id": tid,
                        **msg,
                        "created_at": msg["created_at"].isoformat(),
                    }
                )
        self.holds[ws_id] = []
        self.audits[ws_id] = [
            {
                "id": str(uuid.uuid4()),
                "workspace_id": ws_id,
                "event_type": "WORKSPACE_SEEDED",
                "actor": "system",
                "target_id": session_key,
                "details": {"orders_seeded": len(self.orders[ws_id])},
                "created_at": now.isoformat(),
            }
        ]
        return ws

    async def reset_workspace(self, session_key: str) -> dict[str, Any]:
        target_id = None
        for ws_id, ws in self.workspaces.items():
            if ws["session_key"] == session_key:
                target_id = ws_id
                break
        if target_id:
            self.workspaces.pop(target_id, None)
            self.orders.pop(target_id, None)
            self.threads.pop(target_id, None)
            self.messages.pop(target_id, None)
            self.holds.pop(target_id, None)
            self.audits.pop(target_id, None)
        return await self.ensure_workspace(session_key)

    async def get_workspace_state(
        self,
        session_key: str,
        telegram_bot_configured: bool,
        gemini_server_configured: bool,
    ) -> WorkspaceStateResponse:
        ws = await self.ensure_workspace(session_key)
        ws_id = ws["id"]
        return WorkspaceStateResponse(
            session_key=session_key,
            storage_mode=self.mode_name,
            telegram_bot_configured=telegram_bot_configured,
            gemini_server_configured=gemini_server_configured,
            policy=PolicySettings(
                auto_approve_max_usd=Decimal(str(ws["auto_approve_max_usd"])),
                within_return_window_days=int(ws["within_return_window_days"]),
                escalation_webhook_url=ws.get("escalation_webhook_url"),
            ),
            orders=[_to_order_record(r) for r in self.orders[ws_id]],
            threads=sorted(
                [_to_thread_record(r) for r in self.threads[ws_id]],
                key=lambda t: t.updated_at,
                reverse=True,
            ),
            messages=sorted(
                [_to_message_record(r) for r in self.messages[ws_id]],
                key=lambda m: m.created_at,
            ),
            hold_queue=sorted(
                [_to_hold_record(r) for r in self.holds[ws_id]],
                key=lambda h: h.created_at,
                reverse=True,
            ),
            audit_log=sorted(
                [_to_audit_record(r) for r in self.audits[ws_id]],
                key=lambda a: a.created_at,
                reverse=True,
            ),
        )

    async def update_policy(self, session_key: str, policy: PolicySettings) -> PolicySettings:
        ws = await self.ensure_workspace(session_key)
        ws["auto_approve_max_usd"] = f"{policy.auto_approve_max_usd:.2f}"
        ws["within_return_window_days"] = policy.within_return_window_days
        ws["escalation_webhook_url"] = policy.escalation_webhook_url
        ws["updated_at"] = _now_iso()
        return policy

    async def list_orders(self, workspace_id: str) -> list[OrderRecord]:
        return [_to_order_record(r) for r in self.orders.get(workspace_id, [])]

    async def find_message_by_update_id(
        self, workspace_id: str, telegram_update_id: int
    ) -> MessageRecord | None:
        for row in self.messages.get(workspace_id, []):
            if row.get("telegram_update_id") == telegram_update_id:
                return _to_message_record(row)
        return None

    async def upsert_thread(
        self,
        workspace_id: str,
        chat_id: str,
        customer_id: str,
        customer_name: str,
        customer_handle: str,
        source: str,
        fsm_state: FsmState,
        last_order_id: str | None,
    ) -> ThreadRecord:
        now_iso = _now_iso()
        for row in self.threads.setdefault(workspace_id, []):
            if row["chat_id"] == chat_id:
                row["customer_id"] = customer_id
                row["customer_name"] = customer_name
                row["customer_handle"] = customer_handle
                row["source"] = source
                row["fsm_state"] = fsm_state.value
                if last_order_id:
                    row["last_order_id"] = last_order_id
                row["updated_at"] = now_iso
                return _to_thread_record(row)

        row = {
            "id": str(uuid.uuid4()),
            "workspace_id": workspace_id,
            "chat_id": chat_id,
            "customer_id": customer_id,
            "customer_name": customer_name,
            "customer_handle": customer_handle,
            "source": source,
            "fsm_state": fsm_state.value,
            "last_order_id": last_order_id,
            "updated_at": now_iso,
            "created_at": now_iso,
        }
        self.threads[workspace_id].append(row)
        return _to_thread_record(row)

    async def get_thread(self, workspace_id: str, thread_id: str) -> ThreadRecord | None:
        for row in self.threads.get(workspace_id, []):
            if row["id"] == thread_id:
                return _to_thread_record(row)
        return None

    async def insert_message(
        self,
        workspace_id: str,
        thread_id: str,
        role: str,
        body: str,
        intent: IntentType | None = None,
        order_id: str | None = None,
        fsm_state: FsmState | None = None,
        telegram_update_id: int | None = None,
        telegram_message_id: int | None = None,
        extraction_source: str | None = None,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> MessageRecord:
        row = {
            "id": str(uuid.uuid4()),
            "workspace_id": workspace_id,
            "thread_id": thread_id,
            "role": role,
            "body": body,
            "intent": intent.value if intent else None,
            "order_id": order_id,
            "fsm_state": fsm_state.value if fsm_state else None,
            "telegram_update_id": telegram_update_id,
            "telegram_message_id": telegram_message_id,
            "extraction_source": extraction_source,
            "inline_keyboard": inline_keyboard,
            "created_at": _now_iso(),
        }
        self.messages.setdefault(workspace_id, []).append(row)
        return _to_message_record(row)

    async def update_order_fields(
        self,
        workspace_id: str,
        order_id: str,
        shipping_address: str | None = None,
        status: OrderStatus | None = None,
    ) -> OrderRecord | None:
        for row in self.orders.get(workspace_id, []):
            if row["order_id"] == order_id:
                if shipping_address is not None:
                    row["shipping_address"] = shipping_address
                if status is not None:
                    row["status"] = status.value
                return _to_order_record(row)
        return None

    async def create_hold_item(
        self,
        workspace_id: str,
        thread_id: str,
        message_id: str | None,
        order_id: str | None,
        customer_name: str,
        customer_handle: str,
        intent: IntentType,
        gate_reason: GateReason,
        requested_amount_usd: Decimal | None,
        requested_new_address: str | None,
        financial_impact_usd: Decimal,
        suggested_reply: str,
    ) -> HoldItemRecord:
        row = {
            "id": str(uuid.uuid4()),
            "workspace_id": workspace_id,
            "thread_id": thread_id,
            "message_id": message_id,
            "order_id": order_id,
            "customer_name": customer_name,
            "customer_handle": customer_handle,
            "intent": intent.value,
            "gate_reason": gate_reason.value,
            "requested_amount_usd": (
                f"{requested_amount_usd:.2f}" if requested_amount_usd is not None else None
            ),
            "requested_new_address": requested_new_address,
            "financial_impact_usd": f"{financial_impact_usd:.2f}",
            "suggested_reply": suggested_reply,
            "final_reply": None,
            "status": "PENDING",
            "operator_note": None,
            "resolved_by": None,
            "resolved_at": None,
            "created_at": _now_iso(),
        }
        self.holds.setdefault(workspace_id, []).append(row)
        return _to_hold_record(row)

    async def has_pending_hold_for_chat(self, workspace_id: str, chat_id: str) -> bool:
        thread_ids = {
            t["id"] for t in self.threads.get(workspace_id, []) if t["chat_id"] == chat_id
        }
        if not thread_ids:
            return False
        return any(
            h["status"] == "PENDING" and h["thread_id"] in thread_ids
            for h in self.holds.get(workspace_id, [])
        )

    async def get_hold_item(self, workspace_id: str, hold_id: str) -> HoldItemRecord | None:
        for row in self.holds.get(workspace_id, []):
            if row["id"] == hold_id:
                return _to_hold_record(row)
        return None

    async def resolve_hold_item(
        self,
        workspace_id: str,
        hold_id: str,
        status: str,
        final_reply: str,
        operator_note: str | None,
        resolved_by: str,
    ) -> HoldItemRecord:
        for row in self.holds.get(workspace_id, []):
            if row["id"] == hold_id:
                if row["status"] != "PENDING":
                    raise ConflictError("Hold queue item was already resolved.")
                row["status"] = status
                row["final_reply"] = final_reply
                row["operator_note"] = operator_note
                row["resolved_by"] = resolved_by
                row["resolved_at"] = _now_iso()
                return _to_hold_record(row)
        raise NotFoundError("Hold queue item not found.")

    async def append_audit_log(
        self,
        workspace_id: str,
        event_type: str,
        actor: str,
        target_id: str | None,
        details: dict[str, Any],
    ) -> AuditLogRecord:
        row = {
            "id": str(uuid.uuid4()),
            "workspace_id": workspace_id,
            "event_type": event_type,
            "actor": actor,
            "target_id": target_id,
            "details": details,
            "created_at": _now_iso(),
        }
        self.audits.setdefault(workspace_id, []).append(row)
        return _to_audit_record(row)

    async def check_and_increment_ai_rate_limit(
        self, hashed_ip: str, now: datetime | None = None
    ) -> RateLimitDecision:
        ref = now or datetime.now(UTC)
        b_2m, b_day = _rate_buckets(ref)
        k_2m = (f"ip:{hashed_ip}:2m", b_2m)
        k_day = (f"ip:{hashed_ip}:day", b_day)
        k_global = ("global:day", b_day)

        c_2m = self.rate_limits.get(k_2m, 0)
        c_day = self.rate_limits.get(k_day, 0)
        c_global = self.rate_limits.get(k_global, 0)

        if c_2m >= 10:
            return RateLimitDecision(
                allowed=False,
                reason="ip_2m_cap",
                ip_2m_count=c_2m,
                ip_day_count=c_day,
                global_day_count=c_global,
            )
        if c_day >= 40:
            return RateLimitDecision(
                allowed=False,
                reason="ip_day_cap",
                ip_2m_count=c_2m,
                ip_day_count=c_day,
                global_day_count=c_global,
            )
        if c_global >= 150:
            return RateLimitDecision(
                allowed=False,
                reason="global_day_cap",
                ip_2m_count=c_2m,
                ip_day_count=c_day,
                global_day_count=c_global,
            )

        self.rate_limits[k_2m] = c_2m + 1
        self.rate_limits[k_day] = c_day + 1
        self.rate_limits[k_global] = c_global + 1
        return RateLimitDecision(
            allowed=True,
            ip_2m_count=c_2m + 1,
            ip_day_count=c_day + 1,
            global_day_count=c_global + 1,
        )


class SqliteStorage:
    """WAL-mode SQLite persistence backend for local standalone runs."""

    mode_name = "sqlite"

    def __init__(self, db_path: str = ".teleops/teleops.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                create table if not exists teleops_workspaces (
                  id text primary key,
                  session_key text unique not null,
                  auto_approve_max_usd text not null,
                  within_return_window_days integer not null,
                  escalation_webhook_url text,
                  created_at text not null,
                  updated_at text not null
                );
                create table if not exists teleops_orders (
                  id text primary key,
                  workspace_id text not null references teleops_workspaces(id) on delete cascade,
                  order_id text not null,
                  customer_id text not null,
                  customer_name text not null,
                  customer_handle text not null,
                  sku text not null,
                  item_title text not null,
                  total_usd text not null,
                  status text not null,
                  courier text not null,
                  tracking_code text not null,
                  eta_date text not null,
                  shipping_address text not null,
                  vip_tier integer not null default 0,
                  delivered_at text,
                  created_at text not null,
                  unique (workspace_id, order_id)
                );
                create table if not exists teleops_threads (
                  id text primary key,
                  workspace_id text not null references teleops_workspaces(id) on delete cascade,
                  chat_id text not null,
                  customer_id text not null,
                  customer_name text not null,
                  customer_handle text not null,
                  source text not null,
                  fsm_state text not null,
                  last_order_id text,
                  updated_at text not null,
                  created_at text not null,
                  unique (workspace_id, chat_id)
                );
                create table if not exists teleops_messages (
                  id text primary key,
                  workspace_id text not null references teleops_workspaces(id) on delete cascade,
                  thread_id text not null references teleops_threads(id) on delete cascade,
                  role text not null,
                  body text not null,
                  intent text,
                  order_id text,
                  fsm_state text,
                  telegram_update_id integer,
                  telegram_message_id integer,
                  extraction_source text,
                  inline_keyboard text,
                  created_at text not null
                );
                create unique index if not exists idx_sqlite_msg_update
                  on teleops_messages (workspace_id, telegram_update_id)
                  where telegram_update_id is not null;
                create table if not exists teleops_hold_queue (
                  id text primary key,
                  workspace_id text not null references teleops_workspaces(id) on delete cascade,
                  thread_id text not null references teleops_threads(id) on delete cascade,
                  message_id text,
                  order_id text,
                  customer_name text not null,
                  customer_handle text not null,
                  intent text not null,
                  gate_reason text not null,
                  requested_amount_usd text,
                  requested_new_address text,
                  financial_impact_usd text not null,
                  suggested_reply text not null,
                  final_reply text,
                  status text not null,
                  operator_note text,
                  resolved_by text,
                  resolved_at text,
                  created_at text not null
                );
                create table if not exists teleops_rate_limits (
                  scope_key text not null,
                  window_bucket text not null,
                  hit_count integer not null default 0,
                  updated_at text not null,
                  primary key (scope_key, window_bucket)
                );
                create table if not exists teleops_audit_log (
                  id text primary key,
                  workspace_id text not null references teleops_workspaces(id) on delete cascade,
                  event_type text not null,
                  actor text not null,
                  target_id text,
                  details text not null,
                  created_at text not null
                );
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("pragma table_info(teleops_hold_queue)").fetchall()
            }
            if "requested_new_address" not in cols:
                conn.execute("alter table teleops_hold_queue add column requested_new_address text")

    async def ensure_workspace(self, session_key: str) -> dict[str, Any]:
        with self._connect() as conn:
            existing = conn.execute(
                "select * from teleops_workspaces where session_key = ?", (session_key,)
            ).fetchone()
            if existing:
                return dict(existing)

            ws_id = str(uuid.uuid4())
            now = datetime.now(UTC)
            now_iso = now.isoformat()
            webhook_url = os.getenv("TELEOPS_ESCALATION_WEBHOOK_URL") or None
            conn.execute(
                """
                insert into teleops_workspaces
                (id, session_key, auto_approve_max_usd, within_return_window_days,
                 escalation_webhook_url, created_at, updated_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (ws_id, session_key, "50.00", 14, webhook_url, now_iso, now_iso),
            )
            seed_orders = build_seed_orders(now)
            for o in seed_orders:
                conn.execute(
                    """
                    insert into teleops_orders
                    (id, workspace_id, order_id, customer_id, customer_name, customer_handle,
                     sku, item_title, total_usd, status, courier, tracking_code, eta_date,
                     shipping_address, vip_tier, delivered_at, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        ws_id,
                        o["order_id"],
                        o["customer_id"],
                        o["customer_name"],
                        o["customer_handle"],
                        o["sku"],
                        o["item_title"],
                        str(o["total_usd"]),
                        o["status"],
                        o["courier"],
                        o["tracking_code"],
                        o["eta_date"],
                        o["shipping_address"],
                        1 if o["vip_tier"] else 0,
                        o["delivered_at"].isoformat() if o["delivered_at"] else None,
                        o["created_at"].isoformat(),
                    ),
                )
            for t in build_seed_threads(now):
                tid = str(uuid.uuid4())
                conn.execute(
                    """
                    insert into teleops_threads
                    (id, workspace_id, chat_id, customer_id, customer_name, customer_handle,
                     source, fsm_state, last_order_id, updated_at, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        ws_id,
                        t["chat_id"],
                        t["customer_id"],
                        t["customer_name"],
                        t["customer_handle"],
                        t["source"],
                        t["fsm_state"],
                        t["last_order_id"],
                        t["updated_at"].isoformat(),
                        t["created_at"].isoformat(),
                    ),
                )
                for msg in t["seed_messages"]:
                    conn.execute(
                        """
                        insert into teleops_messages
                        (id, workspace_id, thread_id, role, body, intent, order_id, fsm_state,
                         extraction_source, created_at)
                        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            ws_id,
                            tid,
                            msg["role"],
                            msg["body"],
                            msg["intent"],
                            msg["order_id"],
                            msg["fsm_state"],
                            msg["extraction_source"],
                            msg["created_at"].isoformat(),
                        ),
                    )
            conn.execute(
                """
                insert into teleops_audit_log
                (id, workspace_id, event_type, actor, target_id, details, created_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    ws_id,
                    "WORKSPACE_SEEDED",
                    "system",
                    session_key,
                    json.dumps({"orders_seeded": len(seed_orders)}),
                    now_iso,
                ),
            )
            ws = conn.execute(
                "select * from teleops_workspaces where id = ?", (ws_id,)
            ).fetchone()
            return dict(ws)

    async def reset_workspace(self, session_key: str) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute("delete from teleops_workspaces where session_key = ?", (session_key,))
        return await self.ensure_workspace(session_key)

    async def get_workspace_state(
        self,
        session_key: str,
        telegram_bot_configured: bool,
        gemini_server_configured: bool,
    ) -> WorkspaceStateResponse:
        ws = await self.ensure_workspace(session_key)
        ws_id = ws["id"]
        with self._connect() as conn:
            orders = [
                _to_order_record(dict(r))
                for r in conn.execute(
                    "select * from teleops_orders where workspace_id = ? order by order_id asc",
                    (ws_id,),
                ).fetchall()
            ]
            threads = [
                _to_thread_record(dict(r))
                for r in conn.execute(
                    "select * from teleops_threads where workspace_id = ? order by updated_at desc",
                    (ws_id,),
                ).fetchall()
            ]
            messages = [
                _to_message_record(dict(r))
                for r in conn.execute(
                    "select * from teleops_messages where workspace_id = ? order by created_at asc",
                    (ws_id,),
                ).fetchall()
            ]
            holds = [
                _to_hold_record(dict(r))
                for r in conn.execute(
                    "select * from teleops_hold_queue where workspace_id = ? "
                    "order by created_at desc",
                    (ws_id,),
                ).fetchall()
            ]
            audits = [
                _to_audit_record(dict(r))
                for r in conn.execute(
                    "select * from teleops_audit_log where workspace_id = ? "
                    "order by created_at desc limit 80",
                    (ws_id,),
                ).fetchall()
            ]
        return WorkspaceStateResponse(
            session_key=session_key,
            storage_mode=self.mode_name,
            telegram_bot_configured=telegram_bot_configured,
            gemini_server_configured=gemini_server_configured,
            policy=PolicySettings(
                auto_approve_max_usd=Decimal(str(ws["auto_approve_max_usd"])),
                within_return_window_days=int(ws["within_return_window_days"]),
                escalation_webhook_url=ws.get("escalation_webhook_url"),
            ),
            orders=orders,
            threads=threads,
            messages=messages,
            hold_queue=holds,
            audit_log=audits,
        )

    async def update_policy(self, session_key: str, policy: PolicySettings) -> PolicySettings:
        ws = await self.ensure_workspace(session_key)
        with self._connect() as conn:
            conn.execute(
                """
                update teleops_workspaces
                set auto_approve_max_usd = ?, within_return_window_days = ?,
                    escalation_webhook_url = ?, updated_at = ?
                where id = ?
                """,
                (
                    f"{policy.auto_approve_max_usd:.2f}",
                    policy.within_return_window_days,
                    policy.escalation_webhook_url,
                    _now_iso(),
                    ws["id"],
                ),
            )
        return policy

    async def list_orders(self, workspace_id: str) -> list[OrderRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "select * from teleops_orders where workspace_id = ?", (workspace_id,)
            ).fetchall()
            return [_to_order_record(dict(r)) for r in rows]

    async def find_message_by_update_id(
        self, workspace_id: str, telegram_update_id: int
    ) -> MessageRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                select * from teleops_messages
                where workspace_id = ? and telegram_update_id = ?
                limit 1
                """,
                (workspace_id, telegram_update_id),
            ).fetchone()
            return _to_message_record(dict(row)) if row else None

    async def upsert_thread(
        self,
        workspace_id: str,
        chat_id: str,
        customer_id: str,
        customer_name: str,
        customer_handle: str,
        source: str,
        fsm_state: FsmState,
        last_order_id: str | None,
    ) -> ThreadRecord:
        now_iso = _now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "select * from teleops_threads where workspace_id = ? and chat_id = ?",
                (workspace_id, chat_id),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    update teleops_threads
                    set customer_id = ?, customer_name = ?, customer_handle = ?,
                        source = ?, fsm_state = ?,
                        last_order_id = coalesce(?, last_order_id),
                        updated_at = ?
                    where id = ?
                    """,
                    (
                        customer_id,
                        customer_name,
                        customer_handle,
                        source,
                        fsm_state.value,
                        last_order_id,
                        now_iso,
                        existing["id"],
                    ),
                )
                row = conn.execute(
                    "select * from teleops_threads where id = ?", (existing["id"],)
                ).fetchone()
                return _to_thread_record(dict(row))

            tid = str(uuid.uuid4())
            conn.execute(
                """
                insert into teleops_threads
                (id, workspace_id, chat_id, customer_id, customer_name, customer_handle,
                 source, fsm_state, last_order_id, updated_at, created_at)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    workspace_id,
                    chat_id,
                    customer_id,
                    customer_name,
                    customer_handle,
                    source,
                    fsm_state.value,
                    last_order_id,
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute("select * from teleops_threads where id = ?", (tid,)).fetchone()
            return _to_thread_record(dict(row))

    async def get_thread(self, workspace_id: str, thread_id: str) -> ThreadRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from teleops_threads where workspace_id = ? and id = ?",
                (workspace_id, thread_id),
            ).fetchone()
            return _to_thread_record(dict(row)) if row else None

    async def insert_message(
        self,
        workspace_id: str,
        thread_id: str,
        role: str,
        body: str,
        intent: IntentType | None = None,
        order_id: str | None = None,
        fsm_state: FsmState | None = None,
        telegram_update_id: int | None = None,
        telegram_message_id: int | None = None,
        extraction_source: str | None = None,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> MessageRecord:
        mid = str(uuid.uuid4())
        now_iso = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                insert into teleops_messages
                (id, workspace_id, thread_id, role, body, intent, order_id, fsm_state,
                 telegram_update_id, telegram_message_id, extraction_source, inline_keyboard,
                 created_at)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    workspace_id,
                    thread_id,
                    role,
                    body,
                    intent.value if intent else None,
                    order_id,
                    fsm_state.value if fsm_state else None,
                    telegram_update_id,
                    telegram_message_id,
                    extraction_source,
                    json.dumps(inline_keyboard) if inline_keyboard else None,
                    now_iso,
                ),
            )
            row = conn.execute("select * from teleops_messages where id = ?", (mid,)).fetchone()
            return _to_message_record(dict(row))

    async def update_order_fields(
        self,
        workspace_id: str,
        order_id: str,
        shipping_address: str | None = None,
        status: OrderStatus | None = None,
    ) -> OrderRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from teleops_orders where workspace_id = ? and order_id = ?",
                (workspace_id, order_id),
            ).fetchone()
            if not row:
                return None
            new_addr = shipping_address if shipping_address is not None else row["shipping_address"]
            new_status = status.value if status is not None else row["status"]
            conn.execute(
                "update teleops_orders set shipping_address = ?, status = ? where id = ?",
                (new_addr, new_status, row["id"]),
            )
            updated = conn.execute(
                "select * from teleops_orders where id = ?", (row["id"],)
            ).fetchone()
            return _to_order_record(dict(updated))

    async def create_hold_item(
        self,
        workspace_id: str,
        thread_id: str,
        message_id: str | None,
        order_id: str | None,
        customer_name: str,
        customer_handle: str,
        intent: IntentType,
        gate_reason: GateReason,
        requested_amount_usd: Decimal | None,
        requested_new_address: str | None,
        financial_impact_usd: Decimal,
        suggested_reply: str,
    ) -> HoldItemRecord:
        hid = str(uuid.uuid4())
        now_iso = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                insert into teleops_hold_queue
                (id, workspace_id, thread_id, message_id, order_id, customer_name, customer_handle,
                 intent, gate_reason, requested_amount_usd, requested_new_address,
                 financial_impact_usd, suggested_reply, status, created_at)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (
                    hid,
                    workspace_id,
                    thread_id,
                    message_id,
                    order_id,
                    customer_name,
                    customer_handle,
                    intent.value,
                    gate_reason.value,
                    f"{requested_amount_usd:.2f}" if requested_amount_usd is not None else None,
                    requested_new_address,
                    f"{financial_impact_usd:.2f}",
                    suggested_reply,
                    now_iso,
                ),
            )
            row = conn.execute("select * from teleops_hold_queue where id = ?", (hid,)).fetchone()
            return _to_hold_record(dict(row))

    async def has_pending_hold_for_chat(self, workspace_id: str, chat_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                select 1 from teleops_hold_queue h
                join teleops_threads t on t.id = h.thread_id
                where h.workspace_id = ? and t.chat_id = ? and h.status = 'PENDING'
                limit 1
                """,
                (workspace_id, chat_id),
            ).fetchone()
            return row is not None

    async def get_hold_item(self, workspace_id: str, hold_id: str) -> HoldItemRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from teleops_hold_queue where workspace_id = ? and id = ?",
                (workspace_id, hold_id),
            ).fetchone()
            return _to_hold_record(dict(row)) if row else None

    async def resolve_hold_item(
        self,
        workspace_id: str,
        hold_id: str,
        status: str,
        final_reply: str,
        operator_note: str | None,
        resolved_by: str,
    ) -> HoldItemRecord:
        now_iso = _now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "select * from teleops_hold_queue where workspace_id = ? and id = ?",
                (workspace_id, hold_id),
            ).fetchone()
            if not row:
                raise NotFoundError("Hold queue item not found.")
            if row["status"] != "PENDING":
                raise ConflictError("Hold queue item was already resolved.")
            cur = conn.execute(
                """
                update teleops_hold_queue
                set status = ?, final_reply = ?, operator_note = ?, resolved_by = ?, resolved_at = ?
                where id = ? and status = 'PENDING'
                """,
                (status, final_reply, operator_note, resolved_by, now_iso, hold_id),
            )
            if cur.rowcount == 0:
                raise ConflictError("Hold queue item was already resolved.")
            updated = conn.execute(
                "select * from teleops_hold_queue where id = ?", (hold_id,)
            ).fetchone()
            return _to_hold_record(dict(updated))

    async def append_audit_log(
        self,
        workspace_id: str,
        event_type: str,
        actor: str,
        target_id: str | None,
        details: dict[str, Any],
    ) -> AuditLogRecord:
        aid = str(uuid.uuid4())
        now_iso = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                insert into teleops_audit_log
                (id, workspace_id, event_type, actor, target_id, details, created_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (aid, workspace_id, event_type, actor, target_id, json.dumps(details), now_iso),
            )
            row = conn.execute("select * from teleops_audit_log where id = ?", (aid,)).fetchone()
            return _to_audit_record(dict(row))

    async def check_and_increment_ai_rate_limit(
        self, hashed_ip: str, now: datetime | None = None
    ) -> RateLimitDecision:
        ref = now or datetime.now(UTC)
        b_2m, b_day = _rate_buckets(ref)
        k_2m = f"ip:{hashed_ip}:2m"
        k_day = f"ip:{hashed_ip}:day"
        k_global = "global:day"
        with self._connect() as conn:
            def _get(sk: str, wb: str) -> int:
                row = conn.execute(
                    "select hit_count from teleops_rate_limits "
                    "where scope_key = ? and window_bucket = ?",
                    (sk, wb),
                ).fetchone()
                return int(row["hit_count"]) if row else 0

            c_2m = _get(k_2m, b_2m)
            c_day = _get(k_day, b_day)
            c_global = _get(k_global, b_day)

            if c_2m >= 10:
                return RateLimitDecision(
                    allowed=False,
                    reason="ip_2m_cap",
                    ip_2m_count=c_2m,
                    ip_day_count=c_day,
                    global_day_count=c_global,
                )
            if c_day >= 40:
                return RateLimitDecision(
                    allowed=False,
                    reason="ip_day_cap",
                    ip_2m_count=c_2m,
                    ip_day_count=c_day,
                    global_day_count=c_global,
                )
            if c_global >= 150:
                return RateLimitDecision(
                    allowed=False,
                    reason="global_day_cap",
                    ip_2m_count=c_2m,
                    ip_day_count=c_day,
                    global_day_count=c_global,
                )

            now_iso = ref.isoformat()
            buckets = ((k_2m, b_2m, c_2m), (k_day, b_day, c_day), (k_global, b_day, c_global))
            for sk, wb, val in buckets:
                conn.execute(
                    """
                    insert into teleops_rate_limits
                    (scope_key, window_bucket, hit_count, updated_at)
                    values (?, ?, ?, ?)
                    on conflict(scope_key, window_bucket)
                    do update set hit_count = excluded.hit_count, updated_at = excluded.updated_at
                    """,
                    (sk, wb, val + 1, now_iso),
                )

            return RateLimitDecision(
                allowed=True,
                ip_2m_count=c_2m + 1,
                ip_day_count=c_day + 1,
                global_day_count=c_global + 1,
            )


class SupabaseStorage:
    """Supabase PostgREST adapter protected by teleops_internal.verify_server_secret()."""

    mode_name = "supabase"

    def __init__(self, supabase_url: str, anon_key: str, server_secret: str) -> None:
        self.base_url = supabase_url.rstrip("/") + "/rest/v1"
        self.headers = {
            "apikey": anon_key,
            "Authorization": f"Bearer {anon_key}",
            "x-teleops-server-secret": server_secret,
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        table: str,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        prefer: str | None = None,
    ) -> Any:
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.request(
                method,
                f"{self.base_url}/{table}",
                params=params,
                headers=headers,
                json=json_body,
            )
            resp.raise_for_status()
            if not resp.text:
                return None
            return resp.json()

    async def ensure_workspace(self, session_key: str) -> dict[str, Any]:
        rows = await self._request(
            "GET",
            "teleops_workspaces",
            params={"session_key": f"eq.{session_key}", "select": "*", "limit": "1"},
        )
        if rows:
            return rows[0]

        now = datetime.now(UTC)
        ws_payload = {
            "session_key": session_key,
            "auto_approve_max_usd": "50.00",
            "within_return_window_days": 14,
            "escalation_webhook_url": os.getenv("TELEOPS_ESCALATION_WEBHOOK_URL") or None,
        }
        created = await self._request(
            "POST",
            "teleops_workspaces",
            params={"on_conflict": "session_key"},
            json_body=ws_payload,
            prefer="resolution=merge-duplicates,return=representation",
        )
        ws = created[0]
        ws_id = ws["id"]

        seed_orders = [
            {
                "workspace_id": ws_id,
                "order_id": o["order_id"],
                "customer_id": o["customer_id"],
                "customer_name": o["customer_name"],
                "customer_handle": o["customer_handle"],
                "sku": o["sku"],
                "item_title": o["item_title"],
                "total_usd": f"{o['total_usd']:.2f}",
                "status": o["status"],
                "courier": o["courier"],
                "tracking_code": o["tracking_code"],
                "eta_date": o["eta_date"],
                "shipping_address": o["shipping_address"],
                "vip_tier": o["vip_tier"],
                "delivered_at": o["delivered_at"].isoformat() if o["delivered_at"] else None,
                "created_at": o["created_at"].isoformat(),
            }
            for o in build_seed_orders(now)
        ]
        await self._request(
            "POST",
            "teleops_orders",
            params={"on_conflict": "workspace_id,order_id"},
            json_body=seed_orders,
            prefer="resolution=ignore-duplicates",
        )

        for t in build_seed_threads(now):
            t_rows = await self._request(
                "POST",
                "teleops_threads",
                params={"on_conflict": "workspace_id,chat_id"},
                json_body={
                    "workspace_id": ws_id,
                    "chat_id": t["chat_id"],
                    "customer_id": t["customer_id"],
                    "customer_name": t["customer_name"],
                    "customer_handle": t["customer_handle"],
                    "source": t["source"],
                    "fsm_state": t["fsm_state"],
                    "last_order_id": t["last_order_id"],
                    "updated_at": t["updated_at"].isoformat(),
                    "created_at": t["created_at"].isoformat(),
                },
                prefer="resolution=merge-duplicates,return=representation",
            )
            tid = t_rows[0]["id"]
            if t["seed_messages"]:
                existing_msgs = await self._request(
                    "GET",
                    "teleops_messages",
                    params={"thread_id": f"eq.{tid}", "select": "id", "limit": "1"},
                )
                if not existing_msgs:
                    await self._request(
                        "POST",
                        "teleops_messages",
                        json_body=[
                            {
                                "workspace_id": ws_id,
                                "thread_id": tid,
                                "role": m["role"],
                                "body": m["body"],
                                "intent": m["intent"],
                                "order_id": m["order_id"],
                                "fsm_state": m["fsm_state"],
                                "extraction_source": m["extraction_source"],
                                "created_at": m["created_at"].isoformat(),
                            }
                            for m in t["seed_messages"]
                        ],
                    )

        await self.append_audit_log(
            workspace_id=ws_id,
            event_type="WORKSPACE_SEEDED",
            actor="system",
            target_id=session_key,
            details={"orders_seeded": len(seed_orders)},
        )
        return ws

    async def reset_workspace(self, session_key: str) -> dict[str, Any]:
        await self._request(
            "DELETE",
            "teleops_workspaces",
            params={"session_key": f"eq.{session_key}"},
        )
        return await self.ensure_workspace(session_key)

    async def get_workspace_state(
        self,
        session_key: str,
        telegram_bot_configured: bool,
        gemini_server_configured: bool,
    ) -> WorkspaceStateResponse:
        ws = await self.ensure_workspace(session_key)
        ws_id = ws["id"]
        orders_raw, threads_raw, messages_raw, holds_raw, audits_raw = await asyncio.gather(
            self._request(
                "GET",
                "teleops_orders",
                params={"workspace_id": f"eq.{ws_id}", "select": "*", "order": "order_id.asc"},
            ),
            self._request(
                "GET",
                "teleops_threads",
                params={"workspace_id": f"eq.{ws_id}", "select": "*", "order": "updated_at.desc"},
            ),
            self._request(
                "GET",
                "teleops_messages",
                params={"workspace_id": f"eq.{ws_id}", "select": "*", "order": "created_at.asc"},
            ),
            self._request(
                "GET",
                "teleops_hold_queue",
                params={"workspace_id": f"eq.{ws_id}", "select": "*", "order": "created_at.desc"},
            ),
            self._request(
                "GET",
                "teleops_audit_log",
                params={
                    "workspace_id": f"eq.{ws_id}",
                    "select": "*",
                    "order": "created_at.desc",
                    "limit": "80",
                },
            ),
        )
        return WorkspaceStateResponse(
            session_key=session_key,
            storage_mode=self.mode_name,
            telegram_bot_configured=telegram_bot_configured,
            gemini_server_configured=gemini_server_configured,
            policy=PolicySettings(
                auto_approve_max_usd=Decimal(str(ws["auto_approve_max_usd"])),
                within_return_window_days=int(ws["within_return_window_days"]),
                escalation_webhook_url=ws.get("escalation_webhook_url"),
            ),
            orders=[_to_order_record(r) for r in orders_raw],
            threads=[_to_thread_record(r) for r in threads_raw],
            messages=[_to_message_record(r) for r in messages_raw],
            hold_queue=[_to_hold_record(r) for r in holds_raw],
            audit_log=[_to_audit_record(r) for r in audits_raw],
        )

    async def update_policy(self, session_key: str, policy: PolicySettings) -> PolicySettings:
        ws = await self.ensure_workspace(session_key)
        await self._request(
            "PATCH",
            "teleops_workspaces",
            params={"id": f"eq.{ws['id']}"},
            json_body={
                "auto_approve_max_usd": f"{policy.auto_approve_max_usd:.2f}",
                "within_return_window_days": policy.within_return_window_days,
                "escalation_webhook_url": policy.escalation_webhook_url,
                "updated_at": _now_iso(),
            },
        )
        return policy

    async def list_orders(self, workspace_id: str) -> list[OrderRecord]:
        rows = await self._request(
            "GET",
            "teleops_orders",
            params={"workspace_id": f"eq.{workspace_id}", "select": "*"},
        )
        return [_to_order_record(r) for r in rows]

    async def find_message_by_update_id(
        self, workspace_id: str, telegram_update_id: int
    ) -> MessageRecord | None:
        rows = await self._request(
            "GET",
            "teleops_messages",
            params={
                "workspace_id": f"eq.{workspace_id}",
                "telegram_update_id": f"eq.{telegram_update_id}",
                "select": "*",
                "limit": "1",
            },
        )
        return _to_message_record(rows[0]) if rows else None

    async def upsert_thread(
        self,
        workspace_id: str,
        chat_id: str,
        customer_id: str,
        customer_name: str,
        customer_handle: str,
        source: str,
        fsm_state: FsmState,
        last_order_id: str | None,
    ) -> ThreadRecord:
        existing = await self._request(
            "GET",
            "teleops_threads",
            params={
                "workspace_id": f"eq.{workspace_id}",
                "chat_id": f"eq.{chat_id}",
                "select": "*",
                "limit": "1",
            },
        )
        now_iso = _now_iso()
        payload: dict[str, Any] = {
            "workspace_id": workspace_id,
            "chat_id": chat_id,
            "customer_id": customer_id,
            "customer_name": customer_name,
            "customer_handle": customer_handle,
            "source": source,
            "fsm_state": fsm_state.value,
            "updated_at": now_iso,
        }
        if last_order_id:
            payload["last_order_id"] = last_order_id
        elif existing:
            payload["last_order_id"] = existing[0].get("last_order_id")

        rows = await self._request(
            "POST",
            "teleops_threads",
            params={"on_conflict": "workspace_id,chat_id"},
            json_body=payload,
            prefer="resolution=merge-duplicates,return=representation",
        )
        return _to_thread_record(rows[0])

    async def get_thread(self, workspace_id: str, thread_id: str) -> ThreadRecord | None:
        rows = await self._request(
            "GET",
            "teleops_threads",
            params={"workspace_id": f"eq.{workspace_id}", "id": f"eq.{thread_id}", "select": "*"},
        )
        return _to_thread_record(rows[0]) if rows else None

    async def insert_message(
        self,
        workspace_id: str,
        thread_id: str,
        role: str,
        body: str,
        intent: IntentType | None = None,
        order_id: str | None = None,
        fsm_state: FsmState | None = None,
        telegram_update_id: int | None = None,
        telegram_message_id: int | None = None,
        extraction_source: str | None = None,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> MessageRecord:
        rows = await self._request(
            "POST",
            "teleops_messages",
            json_body={
                "workspace_id": workspace_id,
                "thread_id": thread_id,
                "role": role,
                "body": body,
                "intent": intent.value if intent else None,
                "order_id": order_id,
                "fsm_state": fsm_state.value if fsm_state else None,
                "telegram_update_id": telegram_update_id,
                "telegram_message_id": telegram_message_id,
                "extraction_source": extraction_source,
                "inline_keyboard": inline_keyboard,
            },
            prefer="return=representation",
        )
        return _to_message_record(rows[0])

    async def update_order_fields(
        self,
        workspace_id: str,
        order_id: str,
        shipping_address: str | None = None,
        status: OrderStatus | None = None,
    ) -> OrderRecord | None:
        patch: dict[str, Any] = {}
        if shipping_address is not None:
            patch["shipping_address"] = shipping_address
        if status is not None:
            patch["status"] = status.value
        if not patch:
            return None
        rows = await self._request(
            "PATCH",
            "teleops_orders",
            params={"workspace_id": f"eq.{workspace_id}", "order_id": f"eq.{order_id}"},
            json_body=patch,
            prefer="return=representation",
        )
        return _to_order_record(rows[0]) if rows else None

    async def create_hold_item(
        self,
        workspace_id: str,
        thread_id: str,
        message_id: str | None,
        order_id: str | None,
        customer_name: str,
        customer_handle: str,
        intent: IntentType,
        gate_reason: GateReason,
        requested_amount_usd: Decimal | None,
        requested_new_address: str | None,
        financial_impact_usd: Decimal,
        suggested_reply: str,
    ) -> HoldItemRecord:
        rows = await self._request(
            "POST",
            "teleops_hold_queue",
            json_body={
                "workspace_id": workspace_id,
                "thread_id": thread_id,
                "message_id": message_id,
                "order_id": order_id,
                "customer_name": customer_name,
                "customer_handle": customer_handle,
                "intent": intent.value,
                "gate_reason": gate_reason.value,
                "requested_amount_usd": (
                    f"{requested_amount_usd:.2f}" if requested_amount_usd is not None else None
                ),
                "requested_new_address": requested_new_address,
                "financial_impact_usd": f"{financial_impact_usd:.2f}",
                "suggested_reply": suggested_reply,
                "status": "PENDING",
            },
            prefer="return=representation",
        )
        return _to_hold_record(rows[0])

    async def has_pending_hold_for_chat(self, workspace_id: str, chat_id: str) -> bool:
        threads = await self._request(
            "GET",
            "teleops_threads",
            params={
                "workspace_id": f"eq.{workspace_id}",
                "chat_id": f"eq.{chat_id}",
                "select": "id",
                "limit": "1",
            },
        )
        if not threads:
            return False
        tid = threads[0]["id"]
        holds = await self._request(
            "GET",
            "teleops_hold_queue",
            params={
                "workspace_id": f"eq.{workspace_id}",
                "thread_id": f"eq.{tid}",
                "status": "eq.PENDING",
                "select": "id",
                "limit": "1",
            },
        )
        return bool(holds)

    async def get_hold_item(self, workspace_id: str, hold_id: str) -> HoldItemRecord | None:
        rows = await self._request(
            "GET",
            "teleops_hold_queue",
            params={"workspace_id": f"eq.{workspace_id}", "id": f"eq.{hold_id}", "select": "*"},
        )
        return _to_hold_record(rows[0]) if rows else None

    async def resolve_hold_item(
        self,
        workspace_id: str,
        hold_id: str,
        status: str,
        final_reply: str,
        operator_note: str | None,
        resolved_by: str,
    ) -> HoldItemRecord:
        existing = await self.get_hold_item(workspace_id, hold_id)
        if not existing:
            raise NotFoundError("Hold queue item not found.")
        if existing.status != "PENDING":
            raise ConflictError("Hold queue item was already resolved.")
        rows = await self._request(
            "PATCH",
            "teleops_hold_queue",
            params={
                "workspace_id": f"eq.{workspace_id}",
                "id": f"eq.{hold_id}",
                "status": "eq.PENDING",
            },
            json_body={
                "status": status,
                "final_reply": final_reply,
                "operator_note": operator_note,
                "resolved_by": resolved_by,
                "resolved_at": _now_iso(),
            },
            prefer="return=representation",
        )
        if not rows:
            raise ConflictError("Hold queue item was already resolved.")
        return _to_hold_record(rows[0])

    async def append_audit_log(
        self,
        workspace_id: str,
        event_type: str,
        actor: str,
        target_id: str | None,
        details: dict[str, Any],
    ) -> AuditLogRecord:
        rows = await self._request(
            "POST",
            "teleops_audit_log",
            json_body={
                "workspace_id": workspace_id,
                "event_type": event_type,
                "actor": actor,
                "target_id": target_id,
                "details": details,
            },
            prefer="return=representation",
        )
        return _to_audit_record(rows[0])

    async def check_and_increment_ai_rate_limit(
        self, hashed_ip: str, now: datetime | None = None
    ) -> RateLimitDecision:
        ref = now or datetime.now(UTC)
        b_2m, b_day = _rate_buckets(ref)
        specs = [
            (f"ip:{hashed_ip}:2m", b_2m, 10, "ip_2m_cap"),
            (f"ip:{hashed_ip}:day", b_day, 40, "ip_day_cap"),
            ("global:day", b_day, 150, "global_day_cap"),
        ]
        counts: list[int] = []
        for sk, wb, cap, reason in specs:
            rows = await self._request(
                "GET",
                "teleops_rate_limits",
                params={
                    "scope_key": f"eq.{sk}",
                    "window_bucket": f"eq.{wb}",
                    "select": "hit_count",
                },
            )
            cur = int(rows[0]["hit_count"]) if rows else 0
            if cur >= cap:
                return RateLimitDecision(allowed=False, reason=reason)
            counts.append(cur)

        now_iso = ref.isoformat()
        for (sk, wb, _cap, _reason), cur in zip(specs, counts, strict=True):
            await self._request(
                "POST",
                "teleops_rate_limits",
                params={"on_conflict": "scope_key,window_bucket"},
                json_body={
                    "scope_key": sk,
                    "window_bucket": wb,
                    "hit_count": cur + 1,
                    "updated_at": now_iso,
                },
                prefer="resolution=merge-duplicates",
            )
        return RateLimitDecision(
            allowed=True,
            ip_2m_count=counts[0] + 1,
            ip_day_count=counts[1] + 1,
            global_day_count=counts[2] + 1,
        )


def build_storage_from_env() -> StorageBackend:
    """Instantiate the configured storage backend from environment variables."""
    mode = os.getenv("TELEOPS_STORAGE_MODE", "memory").strip().lower()
    if mode == "supabase":
        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_ANON_KEY", "").strip()
        secret = os.getenv("TELEOPS_SERVER_SECRET", "").strip()
        if url and key and secret:
            return SupabaseStorage(supabase_url=url, anon_key=key, server_secret=secret)
    if mode == "sqlite":
        return SqliteStorage(os.getenv("TELEOPS_SQLITE_PATH", ".teleops/teleops.db"))
    return MemoryStorage()
