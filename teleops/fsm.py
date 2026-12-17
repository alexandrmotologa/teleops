"""Deterministic Finite-State Machine (FSM) and business policy gatekeeper."""

from datetime import UTC, datetime
from decimal import Decimal

from teleops.models import (
    ExtractedRequest,
    FsmEvaluationResult,
    FsmState,
    GateReason,
    IntentType,
    OrderRecord,
    OrderStatus,
    PolicySettings,
)

ALLOWED_TRANSITIONS: dict[FsmState, set[FsmState]] = {
    FsmState.NEW: {FsmState.ENRICHED},
    FsmState.ENRICHED: {FsmState.AUTO_RESOLVED, FsmState.NEEDS_OPERATOR_APPROVAL},
    FsmState.NEEDS_OPERATOR_APPROVAL: {
        FsmState.APPROVED_DISPATCHED,
        FsmState.REJECTED_CLOSED,
    },
    FsmState.AUTO_RESOLVED: {FsmState.ENRICHED},
    FsmState.APPROVED_DISPATCHED: {FsmState.ENRICHED},
    FsmState.REJECTED_CLOSED: {FsmState.ENRICHED},
}


def validate_transition(current: FsmState, target: FsmState) -> None:
    """Ensure every FSM transition obeys the state graph."""
    allowed = ALLOWED_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise ValueError(f"Illegal FSM transition from {current.value} to {target.value}.")


def _resolve_order(
    extracted: ExtractedRequest,
    orders_by_id: dict[str, OrderRecord],
    latest_customer_order: OrderRecord | None,
    customer_id: str,
) -> tuple[OrderRecord | None, GateReason]:
    if extracted.order_id:
        order = orders_by_id.get(extracted.order_id.upper())
        if order is None:
            return None, GateReason.ORDER_NOT_FOUND
        if order.customer_id != customer_id:
            return None, GateReason.ORDER_CUSTOMER_MISMATCH
        return order, GateReason.NONE

    if extracted.intent == IntentType.ORDER_STATUS and latest_customer_order is not None:
        return latest_customer_order, GateReason.NONE

    return None, GateReason.NONE


def evaluate_ticket(
    extracted: ExtractedRequest,
    orders_by_id: dict[str, OrderRecord],
    latest_customer_order: OrderRecord | None,
    customer_id: str,
    settings: PolicySettings,
    now: datetime | None = None,
) -> FsmEvaluationResult:
    """Run deterministic order lookup, return window, and refund cap gates."""
    ref_now = now or datetime.now(UTC)
    trace = [FsmState.NEW, FsmState.ENRICHED]

    if extracted.intent == IntentType.OUT_OF_SCOPE:
        trace.append(FsmState.AUTO_RESOLVED)
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=IntentType.OUT_OF_SCOPE,
            gate_reason=GateReason.PROMPT_INJECTION_OR_OUT_OF_SCOPE,
            reply_text="I can only assist with orders, deliveries, returns, and support requests.",
            hold_required=False,
            state_trace=trace,
        )

    order, lookup_gate = _resolve_order(
        extracted=extracted,
        orders_by_id=orders_by_id,
        latest_customer_order=latest_customer_order,
        customer_id=customer_id,
    )

    if lookup_gate in {GateReason.ORDER_NOT_FOUND, GateReason.ORDER_CUSTOMER_MISMATCH}:
        if extracted.intent in {IntentType.REFUND_REPLACEMENT, IntentType.ADDRESS_CHANGE}:
            trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
            reason_label = (
                "was not found in our ledger"
                if lookup_gate == GateReason.ORDER_NOT_FOUND
                else "belongs to a different customer profile"
            )
            return FsmEvaluationResult(
                fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                intent=extracted.intent,
                gate_reason=lookup_gate,
                order_id=extracted.order_id,
                reply_text=(
                    f"Your request for {extracted.order_id or 'this order'} requires verification "
                    f"because the order {reason_label}. An operator is reviewing it now."
                ),
                hold_required=True,
                requested_amount_usd=extracted.requested_amount_usd,
                financial_impact_usd=extracted.requested_amount_usd or Decimal("0.00"),
                state_trace=trace,
            )

        trace.append(FsmState.AUTO_RESOLVED)
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=extracted.intent,
            gate_reason=lookup_gate,
            order_id=extracted.order_id,
            reply_text=(
                f"I could not verify order {extracted.order_id} under your account. "
                "Please double-check the ORD-XXXX number and send it again."
            ),
            hold_required=False,
            state_trace=trace,
        )

    if order is None:
        trace.append(FsmState.AUTO_RESOLVED)
        if extracted.reason == "policy_question":
            return FsmEvaluationResult(
                fsm_state=FsmState.AUTO_RESOLVED,
                intent=IntentType.GENERAL_SUPPORT,
                gate_reason=GateReason.NONE,
                reply_text=(
                    f"Returns are auto-approved within {settings.within_return_window_days} days "
                    f"of delivery up to ${settings.auto_approve_max_usd:.2f}. Higher amounts or "
                    "older deliveries go to a support operator for review."
                ),
                hold_required=False,
                state_trace=trace,
            )
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=extracted.intent,
            gate_reason=GateReason.NONE,
            reply_text=(
                "Please share your order number (for example ORD-8042) so I can check "
                "the exact fulfillment status, address rules, or return eligibility."
            ),
            hold_required=False,
            state_trace=trace,
        )

    if extracted.intent == IntentType.ORDER_STATUS:
        trace.append(FsmState.AUTO_RESOLVED)
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=IntentType.ORDER_STATUS,
            gate_reason=GateReason.NONE,
            order_id=order.order_id,
            reply_text=(
                f"Order {order.order_id} ({order.item_title}) is {order.status.value} via "
                f"{order.courier} (tracking {order.tracking_code}). "
                f"Scheduled delivery date: {order.eta_date}."
            ),
            hold_required=False,
            state_trace=trace,
        )

    if extracted.intent == IntentType.ADDRESS_CHANGE:
        if order.status in {OrderStatus.REFUNDED, OrderStatus.CANCELLED}:
            trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
            return FsmEvaluationResult(
                fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                intent=IntentType.ADDRESS_CHANGE,
                gate_reason=GateReason.ALREADY_REFUNDED_OR_CANCELLED,
                order_id=order.order_id,
                reply_text=(
                    f"Order {order.order_id} is marked {order.status.value}. "
                    "An operator has queued your address request for manual review."
                ),
                hold_required=True,
                state_trace=trace,
            )

        if order.status == OrderStatus.PACKING:
            if not extracted.new_address:
                trace.append(FsmState.AUTO_RESOLVED)
                return FsmEvaluationResult(
                    fsm_state=FsmState.AUTO_RESOLVED,
                    intent=IntentType.ADDRESS_CHANGE,
                    gate_reason=GateReason.NONE,
                    order_id=order.order_id,
                    reply_text=(
                    f"Order {order.order_id} is still PACKING, so I can update the destination "
                    "immediately. Please reply with the full new street address and postal code."
                    ),
                    hold_required=False,
                    state_trace=trace,
                )

            trace.append(FsmState.AUTO_RESOLVED)
            return FsmEvaluationResult(
                fsm_state=FsmState.AUTO_RESOLVED,
                intent=IntentType.ADDRESS_CHANGE,
                gate_reason=GateReason.NONE,
                order_id=order.order_id,
                reply_text=(
                    f"Updated shipping address for {order.order_id} ({order.status.value}) to: "
                    f"{extracted.new_address}. Carrier label {order.tracking_code} has been queued "
                    "before dispatch."
                ),
                hold_required=False,
                updated_shipping_address=extracted.new_address,
                state_trace=trace,
            )

        gate = (
            GateReason.ADDRESS_LOCKED_IN_TRANSIT
            if order.status == OrderStatus.IN_TRANSIT
            else GateReason.ADDRESS_LOCKED_DELIVERED
        )
        trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
        return FsmEvaluationResult(
            fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
            intent=IntentType.ADDRESS_CHANGE,
            gate_reason=gate,
            order_id=order.order_id,
            reply_text=(
                f"Order {order.order_id} is already {order.status.value} with {order.courier} "
                f"({order.tracking_code}). I placed a carrier intercept request in the Operator "
                f"Approval Queue for your new address"
                + (f" ({extracted.new_address})." if extracted.new_address else ".")
            ),
            hold_required=True,
            requested_new_address=extracted.new_address,
            state_trace=trace,
        )

    if extracted.intent == IntentType.REFUND_REPLACEMENT:
        if order.status in {OrderStatus.REFUNDED, OrderStatus.CANCELLED}:
            trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
            return FsmEvaluationResult(
                fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                intent=IntentType.REFUND_REPLACEMENT,
                gate_reason=GateReason.ALREADY_REFUNDED_OR_CANCELLED,
                order_id=order.order_id,
                reply_text=(
                    f"Order {order.order_id} already has status {order.status.value}. "
                    "An operator must review any additional credit or replacement."
                ),
                hold_required=True,
                requested_amount_usd=extracted.requested_amount_usd or order.total_usd,
                financial_impact_usd=Decimal("0.00"),
                state_trace=trace,
            )

        effective_amount = (
            extracted.requested_amount_usd
            if extracted.requested_amount_usd is not None
            else order.total_usd
        )

        if order.vip_tier:
            trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
            return FsmEvaluationResult(
                fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                intent=IntentType.REFUND_REPLACEMENT,
                gate_reason=GateReason.VIP_ORDER_HOLD,
                order_id=order.order_id,
                reply_text=(
                    f"RMA checklist drafted for VIP order {order.order_id} ({order.item_title}). "
                    f"Because this is a VIP account and ${effective_amount:.2f} is requested, "
                    "a support operator is reviewing your replacement/refund now."
                ),
                hold_required=True,
                requested_amount_usd=effective_amount,
                financial_impact_usd=effective_amount,
                state_trace=trace,
            )

        if order.status == OrderStatus.DELIVERED:
            if order.delivered_at is None:
                trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
                return FsmEvaluationResult(
                    fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                    intent=IntentType.REFUND_REPLACEMENT,
                    gate_reason=GateReason.MISSING_DELIVERY_TIMESTAMP,
                    order_id=order.order_id,
                    reply_text=(
                        f"Order {order.order_id} is missing a verified delivery timestamp, so an "
                        "operator must approve the return window manually."
                    ),
                    hold_required=True,
                    requested_amount_usd=effective_amount,
                    financial_impact_usd=effective_amount,
                    state_trace=trace,
                )

            days_since = (ref_now - order.delivered_at).days
            if days_since > settings.within_return_window_days:
                trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
                return FsmEvaluationResult(
                    fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                    intent=IntentType.REFUND_REPLACEMENT,
                    gate_reason=GateReason.RETURN_WINDOW_EXPIRED,
                    order_id=order.order_id,
                    reply_text=(
                        f"Order {order.order_id} was delivered {days_since} days ago, outside the "
                        f"{settings.within_return_window_days}-day auto-return window. Your "
                        "request has been placed in the Operator Approval Queue."
                    ),
                    hold_required=True,
                    requested_amount_usd=effective_amount,
                    financial_impact_usd=effective_amount,
                    state_trace=trace,
                )

        if effective_amount > settings.auto_approve_max_usd:
            trace.append(FsmState.NEEDS_OPERATOR_APPROVAL)
            return FsmEvaluationResult(
                fsm_state=FsmState.NEEDS_OPERATOR_APPROVAL,
                intent=IntentType.REFUND_REPLACEMENT,
                gate_reason=GateReason.REFUND_OVER_CAP,
                order_id=order.order_id,
                reply_text=(
                    f"RMA Return Checklist prepared for {order.order_id} ({order.item_title}): "
                    "1) Keep original packaging, 2) Attach photo of damage, 3) Return label ready "
                    f"after sign-off. Requested ${effective_amount:.2f} exceeds the "
                    f"${settings.auto_approve_max_usd:.2f} autonomous cap and is awaiting "
                    "Operator Approval."
                ),
                hold_required=True,
                requested_amount_usd=effective_amount,
                financial_impact_usd=effective_amount,
                state_trace=trace,
            )

        trace.append(FsmState.AUTO_RESOLVED)
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=IntentType.REFUND_REPLACEMENT,
            gate_reason=GateReason.NONE,
            order_id=order.order_id,
            reply_text=(
                f"Auto-approved return/credit of ${effective_amount:.2f} for {order.order_id} "
                f"({order.item_title}), within the ${settings.auto_approve_max_usd:.2f} cap and "
                f"{settings.within_return_window_days}-day window. Prepaid RMA label emailed."
            ),
            hold_required=False,
            requested_amount_usd=effective_amount,
            financial_impact_usd=effective_amount,
            updated_order_status=OrderStatus.REFUNDED,
            state_trace=trace,
        )

    trace.append(FsmState.AUTO_RESOLVED)
    if extracted.reason == "policy_question":
        return FsmEvaluationResult(
            fsm_state=FsmState.AUTO_RESOLVED,
            intent=IntentType.GENERAL_SUPPORT,
            gate_reason=GateReason.NONE,
            order_id=order.order_id,
            reply_text=(
                f"For {order.order_id} (${order.total_usd:.2f}), returns are auto-approved within "
                f"{settings.within_return_window_days} days of delivery up to "
                f"${settings.auto_approve_max_usd:.2f}. Higher amounts or VIP orders are reviewed "
                "by a support operator."
            ),
            hold_required=False,
            state_trace=trace,
        )
    return FsmEvaluationResult(
        fsm_state=FsmState.AUTO_RESOLVED,
        intent=IntentType.GENERAL_SUPPORT,
        gate_reason=GateReason.NONE,
        order_id=order.order_id,
        reply_text=(
            f"I linked your message to order {order.order_id} ({order.item_title}, status "
            f"{order.status.value}). Ask for tracking, an address change, or a return."
        ),
        hold_required=False,
        state_trace=trace,
    )
