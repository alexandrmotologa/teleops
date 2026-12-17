"""Realistic seeded e-commerce personas, orders, and initial conversation threads."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal


def build_seed_orders(now: datetime | None = None) -> list[dict]:
    """Return realistic e-commerce orders covering all FSM policy scenarios."""
    ref = now or datetime.now(UTC)
    return [
        {
            "order_id": "ORD-8042",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "sku": "MON-27-4K-PRO",
            "item_title": "UltraSharp 27-inch 4K Studio Monitor",
            "total_usd": Decimal("290.00"),
            "status": "DELIVERED",
            "courier": "DHL Express",
            "tracking_code": "DHL-99418204-RO",
            "eta_date": (ref - timedelta(days=3)).strftime("%Y-%m-%d"),
            "shipping_address": "Str. Victoriei 42, Sector 1, Bucharest",
            "vip_tier": False,
            "delivered_at": ref - timedelta(days=3),
            "created_at": ref - timedelta(days=6),
        },
        {
            "order_id": "ORD-8049",
            "customer_id": "tg_marcus_202",
            "customer_name": "Marcus Vance",
            "customer_handle": "@marcus_vance",
            "sku": "KEY-MECH-75",
            "item_title": "Tactile 75% Aluminum Mechanical Keyboard",
            "total_usd": Decimal("145.00"),
            "status": "PACKING",
            "courier": "FedEx Ground",
            "tracking_code": "FDX-PENDING-8049",
            "eta_date": (ref + timedelta(days=3)).strftime("%Y-%m-%d"),
            "shipping_address": "742 Evergreen Terrace, Austin, TX 78701",
            "vip_tier": False,
            "delivered_at": None,
            "created_at": ref - timedelta(hours=10),
        },
        {
            "order_id": "ORD-8055",
            "customer_id": "tg_marcus_202",
            "customer_name": "Marcus Vance",
            "customer_handle": "@marcus_vance",
            "sku": "CAB-USBC-2M",
            "item_title": "Braided USB-C 240W Display Cable",
            "total_usd": Decimal("28.00"),
            "status": "DELIVERED",
            "courier": "UPS SurePost",
            "tracking_code": "1Z999AA101928374",
            "eta_date": (ref - timedelta(days=4)).strftime("%Y-%m-%d"),
            "shipping_address": "742 Evergreen Terrace, Austin, TX 78701",
            "vip_tier": False,
            "delivered_at": ref - timedelta(days=4),
            "created_at": ref - timedelta(days=7),
        },
        {
            "order_id": "ORD-8061",
            "customer_id": "tg_sofia_303",
            "customer_name": "Sofia Lindqvist",
            "customer_handle": "@sofia_lind",
            "sku": "HUB-TB4-DOCK",
            "item_title": "Thunderbolt 4 Workstation Dock",
            "total_usd": Decimal("220.00"),
            "status": "IN_TRANSIT",
            "courier": "UPS Express Saver",
            "tracking_code": "1Z884KV209441820",
            "eta_date": (ref + timedelta(days=1)).strftime("%Y-%m-%d"),
            "shipping_address": "Sveavagen 64, 111 34 Stockholm",
            "vip_tier": True,
            "delivered_at": None,
            "created_at": ref - timedelta(days=2),
        },
        {
            "order_id": "ORD-8070",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "sku": "MOU-PAD-XL",
            "item_title": "Merino Felt Desk Mat XL",
            "total_usd": Decimal("44.00"),
            "status": "DELIVERED",
            "courier": "DHL Express",
            "tracking_code": "DHL-77102931-RO",
            "eta_date": (ref - timedelta(days=19)).strftime("%Y-%m-%d"),
            "shipping_address": "Str. Victoriei 42, Sector 1, Bucharest",
            "vip_tier": False,
            "delivered_at": ref - timedelta(days=19),
            "created_at": ref - timedelta(days=23),
        },
    ]


def build_seed_threads(now: datetime | None = None) -> list[dict]:
    """Return initial Telegram customer threads aligned with the three personas."""
    ref = now or datetime.now(UTC)
    return [
        {
            "chat_id": "sim_elena_101",
            "customer_id": "tg_elena_101",
            "customer_name": "Elena Ionescu",
            "customer_handle": "@elena_ionescu",
            "source": "simulator",
            "fsm_state": "AUTO_RESOLVED",
            "last_order_id": "ORD-8042",
            "updated_at": ref - timedelta(minutes=18),
            "created_at": ref - timedelta(minutes=25),
            "seed_messages": [
                {
                    "role": "customer",
                    "body": "Hi, can you confirm delivery status for ORD-8042?",
                    "intent": "ORDER_STATUS",
                    "order_id": "ORD-8042",
                    "fsm_state": "ENRICHED",
                    "extraction_source": "deterministic",
                    "created_at": ref - timedelta(minutes=20),
                },
                {
                    "role": "bot",
                    "body": (
                        "Order ORD-8042 (UltraSharp 27-inch 4K Studio Monitor) is DELIVERED via "
                        "DHL Express (tracking DHL-99418204-RO). Delivery date: "
                        f"{(ref - timedelta(days=3)).strftime('%Y-%m-%d')}."
                    ),
                    "intent": "ORDER_STATUS",
                    "order_id": "ORD-8042",
                    "fsm_state": "AUTO_RESOLVED",
                    "extraction_source": "deterministic",
                    "created_at": ref - timedelta(minutes=18),
                },
            ],
        },
        {
            "chat_id": "sim_marcus_202",
            "customer_id": "tg_marcus_202",
            "customer_name": "Marcus Vance",
            "customer_handle": "@marcus_vance",
            "source": "simulator",
            "fsm_state": "NEW",
            "last_order_id": "ORD-8049",
            "updated_at": ref - timedelta(minutes=45),
            "created_at": ref - timedelta(minutes=45),
            "seed_messages": [],
        },
        {
            "chat_id": "sim_sofia_303",
            "customer_id": "tg_sofia_303",
            "customer_name": "Sofia Lindqvist",
            "customer_handle": "@sofia_lind",
            "source": "simulator",
            "fsm_state": "NEW",
            "last_order_id": "ORD-8061",
            "updated_at": ref - timedelta(hours=1),
            "created_at": ref - timedelta(hours=1),
            "seed_messages": [],
        },
    ]
