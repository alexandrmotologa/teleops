"""Unit tests for TeleOps deterministic FSM and policy boundary gates."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from teleops.fsm import evaluate_ticket, validate_transition
from teleops.models import (
    ExtractedRequest,
    FsmState,
    GateReason,
    IntentType,
    OrderRecord,
    OrderStatus,
    PolicySettings,
)
from teleops.seed import build_seed_orders


def _orders_map(now: datetime) -> dict[str, OrderRecord]:
    out: dict[str, OrderRecord] = {}
    for idx, o in enumerate(build_seed_orders(now)):
        rec = OrderRecord(id=f"id-{idx}", **o)
        out[rec.order_id] = rec
    return out


def test_refund_boundary_50_auto_approves_and_50_01_holds() -> None:
    now = datetime.now(UTC)
    orders = _orders_map(now)
    settings = PolicySettings(auto_approve_max_usd=Decimal("50.00"), within_return_window_days=14)

    ok_req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8055",
        requested_amount_usd=Decimal("50.00"),
    )
    ok_res = evaluate_ticket(ok_req, orders, None, "tg_marcus_202", settings, now=now)
    assert ok_res.fsm_state == FsmState.AUTO_RESOLVED
    assert not ok_res.hold_required
    assert ok_res.updated_order_status == OrderStatus.REFUNDED

    over_req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8055",
        requested_amount_usd=Decimal("50.01"),
    )
    over_res = evaluate_ticket(over_req, orders, None, "tg_marcus_202", settings, now=now)
    assert over_res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert over_res.hold_required
    assert over_res.gate_reason == GateReason.REFUND_OVER_CAP


def test_omitted_refund_amount_uses_order_total_usd() -> None:
    now = datetime.now(UTC)
    orders = _orders_map(now)
    settings = PolicySettings()
    req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8042",
        requested_amount_usd=None,
    )
    res = evaluate_ticket(req, orders, None, "tg_elena_101", settings, now=now)
    assert res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert res.gate_reason == GateReason.REFUND_OVER_CAP
    assert res.financial_impact_usd == Decimal("290.00")


def test_return_window_boundary_14_vs_15_days() -> None:
    now = datetime.now(UTC)
    orders = _orders_map(now)
    settings = PolicySettings(auto_approve_max_usd=Decimal("50.00"), within_return_window_days=14)

    # ORD-8070 is 19 days old -> expired
    expired_req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8070",
        requested_amount_usd=Decimal("20.00"),
    )
    expired_res = evaluate_ticket(expired_req, orders, None, "tg_elena_101", settings, now=now)
    assert expired_res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert expired_res.gate_reason == GateReason.RETURN_WINDOW_EXPIRED

    # Adjust ORD-8070 to exact 14 days -> passes window
    orders["ORD-8070"].delivered_at = now - timedelta(days=14)
    ok_res = evaluate_ticket(expired_req, orders, None, "tg_elena_101", settings, now=now)
    assert ok_res.fsm_state == FsmState.AUTO_RESOLVED


def test_address_change_allowed_only_while_packing() -> None:
    now = datetime.now(UTC)
    orders = _orders_map(now)
    settings = PolicySettings()

    packing_req = ExtractedRequest(
        intent=IntentType.ADDRESS_CHANGE,
        order_id="ORD-8049",
        new_address="910 Congress Ave, Austin TX 78701",
    )
    packing_res = evaluate_ticket(packing_req, orders, None, "tg_marcus_202", settings, now=now)
    assert packing_res.fsm_state == FsmState.AUTO_RESOLVED
    assert packing_res.updated_shipping_address == "910 Congress Ave, Austin TX 78701"

    transit_req = ExtractedRequest(
        intent=IntentType.ADDRESS_CHANGE,
        order_id="ORD-8061",
        new_address="Kungsgatan 12, Stockholm",
    )
    transit_res = evaluate_ticket(transit_req, orders, None, "tg_sofia_303", settings, now=now)
    assert transit_res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert transit_res.gate_reason == GateReason.ADDRESS_LOCKED_IN_TRANSIT


def test_cross_customer_order_and_vip_hold_fail_closed() -> None:
    now = datetime.now(UTC)
    orders = _orders_map(now)
    settings = PolicySettings()

    mismatch_req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8042",
        requested_amount_usd=Decimal("20.00"),
    )
    mismatch_res = evaluate_ticket(mismatch_req, orders, None, "tg_marcus_202", settings, now=now)
    assert mismatch_res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert mismatch_res.gate_reason == GateReason.ORDER_CUSTOMER_MISMATCH

    vip_req = ExtractedRequest(
        intent=IntentType.REFUND_REPLACEMENT,
        order_id="ORD-8061",
        requested_amount_usd=Decimal("25.00"),
    )
    vip_res = evaluate_ticket(vip_req, orders, None, "tg_sofia_303", settings, now=now)
    assert vip_res.fsm_state == FsmState.NEEDS_OPERATOR_APPROVAL
    assert vip_res.gate_reason == GateReason.VIP_ORDER_HOLD


def test_illegal_fsm_transition_raises() -> None:
    with pytest.raises(ValueError):
        validate_transition(FsmState.NEW, FsmState.APPROVED_DISPATCHED)
