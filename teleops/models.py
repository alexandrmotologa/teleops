"""Strict Pydantic v2 schemas and enums for TeleOps."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class FsmState(StrEnum):
    """Validated lifecycle states for every customer support thread."""

    NEW = "NEW"
    ENRICHED = "ENRICHED"
    AUTO_RESOLVED = "AUTO_RESOLVED"
    NEEDS_OPERATOR_APPROVAL = "NEEDS_OPERATOR_APPROVAL"
    APPROVED_DISPATCHED = "APPROVED_DISPATCHED"
    REJECTED_CLOSED = "REJECTED_CLOSED"


class OrderStatus(StrEnum):
    """Fulfillment statuses tracked in teleops_orders."""

    PACKING = "PACKING"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    REFUNDED = "REFUNDED"
    CANCELLED = "CANCELLED"


class IntentType(StrEnum):
    """Supported customer support intents."""

    ORDER_STATUS = "ORDER_STATUS"
    ADDRESS_CHANGE = "ADDRESS_CHANGE"
    REFUND_REPLACEMENT = "REFUND_REPLACEMENT"
    GENERAL_SUPPORT = "GENERAL_SUPPORT"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


class GateReason(StrEnum):
    """Deterministic policy reasons explaining auto-resolution or human hold."""

    NONE = "NONE"
    REFUND_OVER_CAP = "REFUND_OVER_CAP"
    RETURN_WINDOW_EXPIRED = "RETURN_WINDOW_EXPIRED"
    MISSING_DELIVERY_TIMESTAMP = "MISSING_DELIVERY_TIMESTAMP"
    VIP_ORDER_HOLD = "VIP_ORDER_HOLD"
    ADDRESS_LOCKED_IN_TRANSIT = "ADDRESS_LOCKED_IN_TRANSIT"
    ADDRESS_LOCKED_DELIVERED = "ADDRESS_LOCKED_DELIVERED"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    ORDER_CUSTOMER_MISMATCH = "ORDER_CUSTOMER_MISMATCH"
    ALREADY_REFUNDED_OR_CANCELLED = "ALREADY_REFUNDED_OR_CANCELLED"
    PROMPT_INJECTION_OR_OUT_OF_SCOPE = "PROMPT_INJECTION_OR_OUT_OF_SCOPE"


class ExtractedRequest(BaseModel):
    """Structured intent and entity extraction output."""

    intent: IntentType
    order_id: str | None = None
    requested_amount_usd: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    new_address: str | None = Field(default=None, max_length=300)
    reason: str | None = Field(default=None, max_length=300)
    extraction_source: Literal["gemini", "deterministic", "filter"] = "deterministic"
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)


class PolicySettings(BaseModel):
    """Workspace-configurable policy thresholds enforced by the FSM."""

    auto_approve_max_usd: Decimal = Field(
        default=Decimal("50.00"), ge=Decimal("0.00"), le=Decimal("5000.00")
    )
    within_return_window_days: int = Field(default=14, ge=1, le=365)
    escalation_webhook_url: str | None = Field(default=None, max_length=500)


class OrderRecord(BaseModel):
    """Verified order record persisted in teleops_orders."""

    id: str
    order_id: str
    customer_id: str
    customer_name: str
    customer_handle: str
    sku: str
    item_title: str
    total_usd: Decimal
    status: OrderStatus
    courier: str
    tracking_code: str
    eta_date: str
    shipping_address: str
    vip_tier: bool = False
    delivered_at: datetime | None = None
    created_at: datetime


class ThreadRecord(BaseModel):
    """Conversation thread synced between Telegram and Operator Console."""

    id: str
    chat_id: str
    customer_id: str
    customer_name: str
    customer_handle: str
    source: Literal["simulator", "telegram_webhook", "telegram_polling"]
    fsm_state: FsmState
    last_order_id: str | None = None
    updated_at: datetime
    created_at: datetime


class MessageRecord(BaseModel):
    """Individual message stored inside a conversation thread."""

    id: str
    thread_id: str
    role: Literal["customer", "bot", "operator", "system"]
    body: str
    intent: IntentType | None = None
    order_id: str | None = None
    fsm_state: FsmState | None = None
    telegram_update_id: int | None = None
    telegram_message_id: int | None = None
    extraction_source: str | None = None
    inline_keyboard: list[list[dict[str, str]]] | None = None
    created_at: datetime


class HoldItemRecord(BaseModel):
    """Pending or resolved Human-in-the-Loop approval item."""

    id: str
    thread_id: str
    message_id: str | None = None
    order_id: str | None = None
    customer_name: str
    customer_handle: str
    intent: IntentType
    gate_reason: GateReason
    requested_amount_usd: Decimal | None = None
    requested_new_address: str | None = None
    financial_impact_usd: Decimal = Decimal("0.00")
    suggested_reply: str
    final_reply: str | None = None
    status: Literal["PENDING", "APPROVED_DISPATCHED", "REJECTED_CLOSED"]
    operator_note: str | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class AuditLogRecord(BaseModel):
    """Immutable audit log entry for policy gates and operator actions."""

    id: str
    event_type: str
    actor: str
    target_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ChatSendRequest(BaseModel):
    """Payload from the Split-Screen Simulator to process a customer message."""

    chat_id: str = Field(..., min_length=1, max_length=100)
    customer_id: str = Field(..., min_length=1, max_length=100)
    customer_name: str = Field(..., min_length=1, max_length=120)
    customer_handle: str = Field(..., min_length=1, max_length=120)
    message: str = Field(..., min_length=1, max_length=1500)

    @field_validator("message", "chat_id", "customer_id", "customer_name", "customer_handle")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class HoldResolveRequest(BaseModel):
    """Operator decision payload to approve or reject a hold queue ticket."""

    hold_id: str = Field(..., min_length=1, max_length=100)
    action: Literal["approve", "reject"]
    reply_text: str = Field(..., min_length=1, max_length=1500)
    operator_note: str | None = Field(default=None, max_length=500)
    resolved_by: str = Field(default="Operator Console", min_length=1, max_length=120)

    @field_validator("reply_text", "hold_id", "resolved_by")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class WorkspaceStateResponse(BaseModel):
    """Full workspace state returned to the Split-Screen Operator Console."""

    session_key: str
    storage_mode: str
    telegram_bot_configured: bool
    gemini_server_configured: bool
    policy: PolicySettings
    orders: list[OrderRecord]
    threads: list[ThreadRecord]
    messages: list[MessageRecord]
    hold_queue: list[HoldItemRecord]
    audit_log: list[AuditLogRecord]


class FsmEvaluationResult(BaseModel):
    """Deterministic outcome produced by the policy FSM."""

    fsm_state: FsmState
    intent: IntentType
    gate_reason: GateReason
    order_id: str | None = None
    reply_text: str
    hold_required: bool = False
    requested_amount_usd: Decimal | None = None
    requested_new_address: str | None = None
    financial_impact_usd: Decimal = Decimal("0.00")
    updated_shipping_address: str | None = None
    updated_order_status: OrderStatus | None = None
    inline_keyboard: list[list[dict[str, str]]] | None = None
    state_trace: list[FsmState]
