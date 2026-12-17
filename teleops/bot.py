"""aiogram 3 Telegram Bot router, webhook dispatcher, and standalone polling runner."""

from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message, Update
from dotenv import load_dotenv

from teleops.models import HoldResolveRequest
from teleops.service import TeleOpsService
from teleops.storage import ConflictError, NotFoundError, build_storage_from_env

logger = logging.getLogger("teleops.bot")


def _customer_identity(msg: Message) -> tuple[str, str, str, str]:
    chat_id = str(msg.chat.id)
    user = msg.from_user
    if user is None:
        return chat_id, f"tg_{chat_id}", "Telegram User", f"@tg_{chat_id}"
    full_name = (
        " ".join(part for part in (user.first_name, user.last_name) if part) or "Telegram User"
    )
    handle = f"@{user.username}" if user.username else f"@tg_{user.id}"
    return chat_id, f"tg_{user.id}", full_name, handle


def build_router(service: TeleOpsService, session_key: str = "demo-default") -> Router:
    """Create an aiogram 3 Router wired to TeleOpsService."""
    router = Router(name="teleops")

    @router.message(CommandStart())
    async def handle_start(message: Message) -> None:
        await message.answer(
            "TeleOps Order Support Desk.\n"
            "Send an order number (for example ORD-8042) to check tracking, update a packing "
            "shipping address, or request a return."
        )

    @router.message(Command("order"))
    async def handle_order_cmd(message: Message) -> None:
        text = (message.text or "").strip()
        parts = text.split(maxsplit=1)
        query = (
            f"Check order status for {parts[1]}"
            if len(parts) > 1
            else "Check my latest order status"
        )
        chat_id, cust_id, cust_name, cust_handle = _customer_identity(message)
        result = await service.process_customer_message(
            session_key=session_key,
            chat_id=chat_id,
            customer_id=cust_id,
            customer_name=cust_name,
            customer_handle=cust_handle,
            message_text=query,
            source="telegram_polling",
            telegram_message_id=message.message_id,
        )
        reply = result.get("bot_message", {}).get("body")
        if reply:
            await message.answer(reply)

    @router.callback_query(F.data.startswith("teleops:"))
    async def handle_admin_callback(callback: CallbackQuery) -> None:
        data = callback.data or ""
        parts = data.split(":")
        if len(parts) != 4:
            await callback.answer("Invalid action payload.", show_alert=True)
            return
        _prefix, action, hold_id, target_session = parts
        if action not in {"approve", "reject"}:
            await callback.answer("Unsupported action.", show_alert=True)
            return

        admin_ids = {
            item.strip()
            for item in os.getenv("TELEGRAM_ADMIN_CHAT_IDS", "").split(",")
            if item.strip()
        }
        if admin_ids and callback.from_user and str(callback.from_user.id) not in admin_ids:
            await callback.answer(
                "Only authorized operators can resolve hold items.", show_alert=True
            )
            return

        ws = await service.storage.ensure_workspace(target_session)
        hold = await service.storage.get_hold_item(str(ws["id"]), hold_id)
        if not hold:
            await callback.answer("Hold item not found.", show_alert=True)
            return

        reply_text = (
            hold.suggested_reply
            if action == "approve"
            else (
                f"Your request for {hold.order_id or 'this order'} could not be approved under our "
                "support policy. Contact billing@teleops.example for escalation."
            )
        )
        actor = (
            f"TG Admin @{callback.from_user.username or callback.from_user.id}"
            if callback.from_user
            else "TG Admin"
        )
        try:
            await service.resolve_hold(
                session_key=target_session,
                req=HoldResolveRequest(
                    hold_id=hold_id,
                    action=action,  # type: ignore[arg-type]
                    reply_text=reply_text,
                    operator_note="Resolved via Telegram InlineKeyboard",
                    resolved_by=actor,
                ),
            )
        except (ConflictError, NotFoundError) as exc:
            await callback.answer(str(exc), show_alert=True)
            return

        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer(f"Ticket {action}d and sent to customer.")

    @router.message()
    async def handle_customer_message(message: Message) -> None:
        raw_text = (message.text or message.caption or "").strip()
        if not raw_text:
            await message.answer(
                "Please send a text message with your order number (for example ORD-8042) "
                "or describe your delivery or return request."
            )
            return
        chat_id, cust_id, cust_name, cust_handle = _customer_identity(message)
        result = await service.process_customer_message(
            session_key=session_key,
            chat_id=chat_id,
            customer_id=cust_id,
            customer_name=cust_name,
            customer_handle=cust_handle,
            message_text=raw_text[:1500],
            source="telegram_polling",
            telegram_message_id=message.message_id,
        )
        reply = result.get("bot_message", {}).get("body")
        if reply:
            await message.answer(reply)

    @router.callback_query(F.data.startswith("status:"))
    async def handle_status_callback(callback: CallbackQuery) -> None:
        data = callback.data or ""
        order_ref = data.split(":", 1)[1] if ":" in data else ""
        query = (
            f"Check order status for {order_ref}"
            if order_ref and order_ref != "latest"
            else "Check my latest order status"
        )
        if callback.message is None:
            await callback.answer("Unable to resolve chat context.")
            return
        chat_id = str(callback.message.chat.id)
        user = callback.from_user
        cust_id = f"tg_{user.id}" if user else f"tg_{chat_id}"
        cust_name = (
            " ".join(p for p in (user.first_name, user.last_name) if p)
            if user
            else "Telegram User"
        ) or "Telegram User"
        cust_handle = f"@{user.username}" if user and user.username else f"@tg_{chat_id}"
        res = await service.process_customer_message(
            session_key=session_key,
            chat_id=chat_id,
            customer_id=cust_id,
            customer_name=cust_name,
            customer_handle=cust_handle,
            message_text=query,
            source="telegram_polling",
        )
        reply = res.get("bot_message", {}).get("body")
        if reply:
            await callback.message.answer(reply)
        await callback.answer("Order status updated.")

    return router


async def process_webhook_update(
    payload: dict,
    service: TeleOpsService,
    session_key: str = "demo-default",
) -> dict:
    """Validate and execute a Telegram Bot API Update JSON payload via aiogram + TeleOpsService."""
    update = Update.model_validate(payload)

    if (
        update.callback_query
        and update.callback_query.data
        and update.callback_query.data.startswith("status:")
    ):
        cq = update.callback_query
        order_ref = cq.data.split(":", 1)[1] if ":" in cq.data else ""
        query = (
            f"Check order status for {order_ref}"
            if order_ref and order_ref != "latest"
            else "Check my latest order status"
        )
        chat_id = str(cq.message.chat.id) if cq.message else str(cq.from_user.id)
        user = cq.from_user
        cust_name = (
            " ".join(p for p in (user.first_name, user.last_name) if p) or "Telegram User"
        )
        cust_handle = f"@{user.username}" if user.username else f"@tg_{user.id}"
        return await service.process_customer_message(
            session_key=session_key,
            chat_id=chat_id,
            customer_id=f"tg_{user.id}",
            customer_name=cust_name,
            customer_handle=cust_handle,
            message_text=query,
            source="telegram_webhook",
            telegram_update_id=update.update_id,
        )

    if (
        update.callback_query
        and update.callback_query.data
        and update.callback_query.data.startswith("teleops:")
    ):
        parts = update.callback_query.data.split(":")
        if len(parts) == 4 and parts[1] in {"approve", "reject"}:
            action, hold_id, target_session = parts[1], parts[2], parts[3]
            ws = await service.storage.ensure_workspace(target_session)
            hold = await service.storage.get_hold_item(str(ws["id"]), hold_id)
            if not hold:
                return {"ok": False, "reason": "hold_not_found"}
            reply_text = (
                hold.suggested_reply
                if action == "approve"
                else (
                    f"Your request for {hold.order_id or 'this order'} could not be approved under "
                    "our support policy."
                )
            )
            res = await service.resolve_hold(
                session_key=target_session,
                req=HoldResolveRequest(
                    hold_id=hold_id,
                    action=action,  # type: ignore[arg-type]
                    reply_text=reply_text,
                    operator_note="Resolved via Telegram Webhook InlineKeyboard",
                    resolved_by="Telegram Admin",
                ),
            )
            return {"ok": True, "callback_resolved": res}

    msg = update.message or update.edited_message
    if msg is None:
        return {"ok": True, "ignored": "no_message_in_update"}

    chat_id, cust_id, cust_name, cust_handle = _customer_identity(msg)
    raw_text = (msg.text or msg.caption or "").strip()
    if not raw_text:
        return await service.process_customer_message(
            session_key=session_key,
            chat_id=chat_id,
            customer_id=cust_id,
            customer_name=cust_name,
            customer_handle=cust_handle,
            message_text="Non-text attachment received without caption",
            source="telegram_webhook",
            telegram_update_id=update.update_id,
            telegram_message_id=msg.message_id,
        )

    if raw_text.startswith("/start"):
        raw_text = "Check my latest order status"
    elif raw_text.startswith("/order"):
        parts = raw_text.split(maxsplit=1)
        raw_text = (
            f"Check order status for {parts[1]}"
            if len(parts) > 1
            else "Check my latest order status"
        )

    return await service.process_customer_message(
        session_key=session_key,
        chat_id=chat_id,
        customer_id=cust_id,
        customer_name=cust_name,
        customer_handle=cust_handle,
        message_text=raw_text[:1500],
        source="telegram_webhook",
        telegram_update_id=update.update_id,
        telegram_message_id=msg.message_id,
    )


async def run_polling() -> None:
    """Start the standalone aiogram 3 long-polling bot."""
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required to run aiogram polling mode.")

    storage = build_storage_from_env()
    service = TeleOpsService(storage)
    bot = Bot(token=token)
    dp = Dispatcher()
    dp.include_router(build_router(service))
    logger.info("Starting TeleOps aiogram 3 polling bot...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_polling())
