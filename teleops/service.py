"""Core TeleOps orchestration service shared by FastAPI routes and aiogram 3 bot."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import httpx

from teleops.ai_extractor import extract_intent_and_entities
from teleops.fsm import evaluate_ticket, validate_transition
from teleops.models import (
    FsmEvaluationResult,
    FsmState,
    GateReason,
    HoldItemRecord,
    HoldResolveRequest,
    IntentType,
    MessageRecord,
    OrderRecord,
    OrderStatus,
    PolicySettings,
    ThreadRecord,
)
from teleops.security import hash_client_ip, validate_outbound_webhook_url
from teleops.storage import StorageBackend


def _build_operator_suggested_reply(
    evaluation: FsmEvaluationResult,
    customer_name: str,
    order: OrderRecord | None,
    new_address: str | None,
) -> str:
    if evaluation.gate_reason == GateReason.REFUND_OVER_CAP and order is not None:
        amt = evaluation.requested_amount_usd or order.total_usd
        return (
            f"Hi {customer_name}, we reviewed {order.order_id} ({order.item_title}) and approved "
            f"your ${amt:.2f} replacement/refund exception. Return label and replacement tracking "
            f"for {order.tracking_code} have been issued."
        )
    if evaluation.gate_reason == GateReason.VIP_ORDER_HOLD and order is not None:
        amt = evaluation.requested_amount_usd or order.total_usd
        return (
            f"Hi {customer_name}, as a priority VIP customer your ${amt:.2f} replacement for "
            f"{order.order_id} ({order.item_title}) is approved for immediate dispatch."
        )
    if evaluation.gate_reason == GateReason.RETURN_WINDOW_EXPIRED and order is not None:
        return (
            f"Hi {customer_name}, we granted a one-time return exception for {order.order_id} "
            f"({order.item_title}). Your prepaid RMA label is attached to your account email."
        )
    if evaluation.gate_reason in {
        GateReason.ADDRESS_LOCKED_IN_TRANSIT,
        GateReason.ADDRESS_LOCKED_DELIVERED,
    } and order is not None:
        dest = new_address or "your requested address"
        return (
            f"Hi {customer_name}, we submitted a carrier intercept with {order.courier} "
            f"({order.tracking_code}) for {order.order_id} to redirect delivery to {dest}."
        )
    return evaluation.reply_text


async def _dispatch_escalation_webhook(
    webhook_url: str | None, payload: dict[str, Any]
) -> bool:
    if not webhook_url:
        return False
    try:
        safe_url = validate_outbound_webhook_url(webhook_url, resolve_dns=True)
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.post(safe_url, json=payload)
            return resp.status_code < 400
    except (ValueError, httpx.HTTPError):
        return False


async def send_telegram_text(
    bot_token: str | None,
    chat_id: str,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    """Send an outbound Telegram Bot API message when a live bot token is configured."""
    if not bot_token or not bot_token.strip():
        return None
    if chat_id.startswith("sim_"):
        return None
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("result", {}).get("message_id")
    except (httpx.HTTPError, ValueError):
        return None


def _parse_admin_chat_ids() -> list[str]:
    raw = os.getenv("TELEGRAM_ADMIN_CHAT_IDS", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


class TeleOpsService:
    """Coordinates intent extraction, FSM evaluation, persistence, and Telegram dispatch."""

    def __init__(self, storage: StorageBackend) -> None:
        self.storage = storage

    def get_runtime_flags(self) -> tuple[bool, bool]:
        bot_token = bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
        gemini_key = bool(os.getenv("GEMINI_API_KEY", "").strip())
        return bot_token, gemini_key

    async def process_customer_message(
        self,
        session_key: str,
        chat_id: str,
        customer_id: str,
        customer_name: str,
        customer_handle: str,
        message_text: str,
        source: str,
        client_ip: str = "127.0.0.1",
        byok_gemini_key: str | None = None,
        telegram_update_id: int | None = None,
        telegram_message_id: int | None = None,
    ) -> dict[str, Any]:
        """Process an incoming customer message end-to-end through FSM and persistence."""
        ws = await self.storage.ensure_workspace(session_key)
        ws_id = str(ws["id"])

        if telegram_update_id is not None:
            duplicate = await self.storage.find_message_by_update_id(ws_id, telegram_update_id)
            if duplicate is not None:
                dup_state = (
                    duplicate.fsm_state.value if duplicate.fsm_state else "AUTO_RESOLVED"
                )
                return {
                    "deduplicated": True,
                    "thread_id": duplicate.thread_id,
                    "fsm_state": dup_state,
                }

        orders = await self.storage.list_orders(ws_id)
        orders_by_id = {o.order_id.upper(): o for o in orders}
        customer_orders = [o for o in orders if o.customer_id == customer_id]
        latest_customer_order = (
            max(customer_orders, key=lambda o: o.created_at) if customer_orders else None
        )

        policy = PolicySettings(
            auto_approve_max_usd=Decimal(str(ws["auto_approve_max_usd"])),
            within_return_window_days=int(ws["within_return_window_days"]),
            escalation_webhook_url=ws.get("escalation_webhook_url"),
        )

        effective_gemini_key = (
            (byok_gemini_key or "").strip() or os.getenv("GEMINI_API_KEY", "").strip()
        )
        allow_llm = False
        rate_note = None
        if effective_gemini_key:
            salt = os.getenv("TELEOPS_IP_SALT", "teleops-default-salt")
            hashed_ip = hash_client_ip(client_ip, salt)
            decision = await self.storage.check_and_increment_ai_rate_limit(hashed_ip)
            allow_llm = decision.allowed
            if not decision.allowed:
                rate_note = decision.reason

        extracted = await extract_intent_and_entities(
            text=message_text,
            gemini_api_key=effective_gemini_key or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            allow_llm=allow_llm,
        )

        evaluation = evaluate_ticket(
            extracted=extracted,
            orders_by_id=orders_by_id,
            latest_customer_order=latest_customer_order,
            customer_id=customer_id,
            settings=policy,
        )
        validate_transition(FsmState.NEW, FsmState.ENRICHED)
        validate_transition(FsmState.ENRICHED, evaluation.fsm_state)

        matched_order = (
            orders_by_id.get(evaluation.order_id.upper()) if evaluation.order_id else None
        )

        # Preserve NEEDS_OPERATOR_APPROVAL on the thread if a pending hold already exists
        # and the new message is an informational follow-up (such as Check Order).
        thread_fsm_state = evaluation.fsm_state
        if not evaluation.hold_required:
            has_pending = await self.storage.has_pending_hold_for_chat(ws_id, chat_id)
            if has_pending:
                thread_fsm_state = FsmState.NEEDS_OPERATOR_APPROVAL

        thread: ThreadRecord = await self.storage.upsert_thread(
            workspace_id=ws_id,
            chat_id=chat_id,
            customer_id=customer_id,
            customer_name=customer_name,
            customer_handle=customer_handle,
            source=source,
            fsm_state=thread_fsm_state,
            last_order_id=evaluation.order_id,
        )

        customer_msg: MessageRecord = await self.storage.insert_message(
            workspace_id=ws_id,
            thread_id=thread.id,
            role="customer",
            body=message_text,
            intent=evaluation.intent,
            order_id=evaluation.order_id,
            fsm_state=FsmState.ENRICHED,
            telegram_update_id=telegram_update_id,
            telegram_message_id=telegram_message_id,
            extraction_source=extracted.extraction_source,
        )

        has_order_mutation = bool(
            evaluation.updated_shipping_address or evaluation.updated_order_status
        )
        if has_order_mutation and evaluation.order_id:
            await self.storage.update_order_fields(
                workspace_id=ws_id,
                order_id=evaluation.order_id,
                shipping_address=evaluation.updated_shipping_address,
                status=evaluation.updated_order_status,
            )

        hold_item: HoldItemRecord | None = None
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

        if evaluation.hold_required:
            suggested = _build_operator_suggested_reply(
                evaluation=evaluation,
                customer_name=customer_name,
                order=matched_order,
                new_address=extracted.new_address,
            )
            hold_item = await self.storage.create_hold_item(
                workspace_id=ws_id,
                thread_id=thread.id,
                message_id=customer_msg.id,
                order_id=evaluation.order_id,
                customer_name=customer_name,
                customer_handle=customer_handle,
                intent=evaluation.intent,
                gate_reason=evaluation.gate_reason,
                requested_amount_usd=evaluation.requested_amount_usd,
                requested_new_address=evaluation.requested_new_address,
                financial_impact_usd=evaluation.financial_impact_usd,
                suggested_reply=suggested,
            )

            bot_msg = await self.storage.insert_message(
                workspace_id=ws_id,
                thread_id=thread.id,
                role="bot",
                body=evaluation.reply_text,
                intent=evaluation.intent,
                order_id=evaluation.order_id,
                fsm_state=evaluation.fsm_state,
                extraction_source=extracted.extraction_source,
                inline_keyboard=[
                    [
                        {
                            "text": "Check Order",
                            "callback_data": f"status:{evaluation.order_id or 'latest'}",
                        },
                    ]
                ],
            )
            await self.storage.append_audit_log(
                workspace_id=ws_id,
                event_type="TICKET_HELD_FOR_APPROVAL",
                actor="policy_fsm",
                target_id=hold_item.id,
                details={
                    "order_id": evaluation.order_id,
                    "gate_reason": evaluation.gate_reason.value,
                    "financial_impact_usd": f"{evaluation.financial_impact_usd:.2f}",
                    "extraction_source": extracted.extraction_source,
                    "rate_limit_fallback": rate_note,
                },
            )
            await _dispatch_escalation_webhook(
                policy.escalation_webhook_url,
                {
                    "event": "teleops.human_hold",
                    "hold_id": hold_item.id,
                    "order_id": evaluation.order_id,
                    "customer_handle": customer_handle,
                    "gate_reason": evaluation.gate_reason.value,
                    "financial_impact_usd": float(evaluation.financial_impact_usd),
                },
            )
            if bot_token:
                admin_markup = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "Approve & Send",
                                "callback_data": f"teleops:approve:{hold_item.id}:{session_key}",
                            },
                            {
                                "text": "Reject",
                                "callback_data": f"teleops:reject:{hold_item.id}:{session_key}",
                            },
                        ]
                    ]
                }
                admin_text = (
                    f"[TeleOps Hold] {customer_name} ({customer_handle})\n"
                    f"Order: {evaluation.order_id or 'N/A'} | "
                    f"Gate: {evaluation.gate_reason.value}\n"
                    f"Impact: ${evaluation.financial_impact_usd:.2f}\n"
                    f"Draft: {suggested}"
                )
                for admin_id in _parse_admin_chat_ids():
                    await send_telegram_text(bot_token, admin_id, admin_text, admin_markup)
        else:
            bot_msg = await self.storage.insert_message(
                workspace_id=ws_id,
                thread_id=thread.id,
                role="bot",
                body=evaluation.reply_text,
                intent=evaluation.intent,
                order_id=evaluation.order_id,
                fsm_state=evaluation.fsm_state,
                extraction_source=extracted.extraction_source,
            )
            await self.storage.append_audit_log(
                workspace_id=ws_id,
                event_type="TICKET_AUTO_RESOLVED",
                actor="policy_fsm",
                target_id=thread.id,
                details={
                    "order_id": evaluation.order_id,
                    "intent": evaluation.intent.value,
                    "gate_reason": evaluation.gate_reason.value,
                    "extraction_source": extracted.extraction_source,
                    "rate_limit_fallback": rate_note,
                },
            )

        if source in {"telegram_webhook", "telegram_polling"} and bot_token:
            await send_telegram_text(bot_token, chat_id, evaluation.reply_text)

        return {
            "deduplicated": False,
            "thread": thread.model_dump(mode="json"),
            "customer_message": customer_msg.model_dump(mode="json"),
            "bot_message": bot_msg.model_dump(mode="json"),
            "evaluation": evaluation.model_dump(mode="json"),
            "hold_item": hold_item.model_dump(mode="json") if hold_item else None,
            "extraction": extracted.model_dump(mode="json"),
        }

    async def resolve_hold(
        self,
        session_key: str,
        req: HoldResolveRequest,
    ) -> dict[str, Any]:
        """Approve or reject a pending hold item and dispatch the reply to the thread."""
        ws = await self.storage.ensure_workspace(session_key)
        ws_id = str(ws["id"])

        target_fsm = (
            FsmState.APPROVED_DISPATCHED
            if req.action == "approve"
            else FsmState.REJECTED_CLOSED
        )
        validate_transition(FsmState.NEEDS_OPERATOR_APPROVAL, target_fsm)

        resolved_hold = await self.storage.resolve_hold_item(
            workspace_id=ws_id,
            hold_id=req.hold_id,
            status=target_fsm.value,
            final_reply=req.reply_text,
            operator_note=req.operator_note,
            resolved_by=req.resolved_by,
        )

        thread = await self.storage.get_thread(ws_id, resolved_hold.thread_id)
        if thread is not None:
            await self.storage.upsert_thread(
                workspace_id=ws_id,
                chat_id=thread.chat_id,
                customer_id=thread.customer_id,
                customer_name=thread.customer_name,
                customer_handle=thread.customer_handle,
                source=thread.source,
                fsm_state=target_fsm,
                last_order_id=resolved_hold.order_id,
            )

        if req.action == "approve" and resolved_hold.order_id:
            if resolved_hold.intent == IntentType.REFUND_REPLACEMENT:
                await self.storage.update_order_fields(
                    workspace_id=ws_id,
                    order_id=resolved_hold.order_id,
                    status=OrderStatus.REFUNDED,
                )
            elif (
                resolved_hold.intent == IntentType.ADDRESS_CHANGE
                and resolved_hold.requested_new_address
            ):
                await self.storage.update_order_fields(
                    workspace_id=ws_id,
                    order_id=resolved_hold.order_id,
                    shipping_address=resolved_hold.requested_new_address,
                )

        operator_msg = await self.storage.insert_message(
            workspace_id=ws_id,
            thread_id=resolved_hold.thread_id,
            role="operator",
            body=req.reply_text,
            intent=resolved_hold.intent,
            order_id=resolved_hold.order_id,
            fsm_state=target_fsm,
            extraction_source="operator",
        )

        await self.storage.append_audit_log(
            workspace_id=ws_id,
            event_type="HOLD_APPROVED" if req.action == "approve" else "HOLD_REJECTED",
            actor=req.resolved_by,
            target_id=resolved_hold.id,
            details={
                "order_id": resolved_hold.order_id,
                "financial_impact_usd": f"{resolved_hold.financial_impact_usd:.2f}",
                "operator_note": req.operator_note,
            },
        )

        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        telegram_sent_id: int | None = None
        if (
            thread is not None
            and thread.source in {"telegram_webhook", "telegram_polling"}
            and bot_token
        ):
            telegram_sent_id = await send_telegram_text(bot_token, thread.chat_id, req.reply_text)

        return {
            "hold_item": resolved_hold.model_dump(mode="json"),
            "operator_message": operator_msg.model_dump(mode="json"),
            "telegram_message_id": telegram_sent_id,
        }
