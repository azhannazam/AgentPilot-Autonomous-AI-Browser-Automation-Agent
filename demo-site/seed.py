"""Deterministic seed data for the bundled demo site.

The data is generated from a fixed random seed so that every reset produces exactly the
same customers and orders. Tests and the evaluation harness compare agent output against
these values programmatically (spec 13.4), so this module must stay deterministic.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal

SEED = 20260302

FIRST_NAMES = [
    "Ava", "Ben", "Chloe", "Daniel", "Elena", "Farid", "Grace", "Hiro", "Isla", "Jonas",
    "Kemi", "Liam", "Maya", "Noah", "Olga", "Priya", "Quinn", "Rosa",
]
LAST_NAMES = [
    "Archer", "Bauer", "Chen", "Dubois", "Evans", "Fischer", "Garcia", "Haddad", "Ivanova",
    "Jensen", "Khan", "Lopez", "Moreau", "Nakamura", "Okafor", "Patel", "Quist", "Rossi",
]
CITIES = ["Lisbon", "Leeds", "Lyon", "Leipzig", "Lagos", "Lima", "Lund", "Linz"]

# Exact status mix: 7 pending, 15 shipped, 8 cancelled (30 orders -> 6 pages of 5).
STATUS_PLAN = ["Pending"] * 7 + ["Shipped"] * 15 + ["Cancelled"] * 8


@dataclass
class Customer:
    id: int
    name: str
    email: str
    city: str


@dataclass
class Order:
    id: int
    customer_id: int
    customer: str
    date: str  # ISO date
    status: str
    total: Decimal

    def as_row(self) -> dict[str, str]:
        return {
            "Order ID": f"ORD-{self.id:04d}",
            "Customer": self.customer,
            "Date": self.date,
            "Status": self.status,
            "Total": f"{self.total:.2f}",
        }


def build_seed() -> tuple[list[Customer], list[Order]]:
    rng = random.Random(SEED)
    customers: list[Customer] = []
    for i in range(18):  # 18 customers -> 4 pages of 5
        first, last = FIRST_NAMES[i], LAST_NAMES[(i * 7) % len(LAST_NAMES)]
        customers.append(
            Customer(
                id=i + 1,
                name=f"{first} {last}",
                email=f"{first.lower()}.{last.lower()}@example.test",
                city=rng.choice(CITIES),
            )
        )

    statuses = STATUS_PLAN[:]
    rng.shuffle(statuses)
    start = date(2026, 1, 5)
    orders: list[Order] = []
    for i, status in enumerate(statuses):
        cust = customers[rng.randrange(len(customers))]
        cents = rng.randrange(1500, 95000)
        orders.append(
            Order(
                id=1001 + i,
                customer_id=cust.id,
                customer=cust.name,
                date=(start + timedelta(days=i * 2 + rng.randrange(0, 2))).isoformat(),
                status=status,
                total=(Decimal(cents) / Decimal(100)).quantize(Decimal("0.01")),
            )
        )
    return customers, orders


def seed_summary() -> dict[str, object]:
    """Ground-truth facts used by tests and evaluation checks."""
    _, orders = build_seed()
    pending = [o for o in orders if o.status == "Pending"]
    return {
        "pending_count": len(pending),
        "pending_total": f"{sum((o.total for o in pending), Decimal(0)):.2f}",
        "pending_ids": [f"ORD-{o.id:04d}" for o in pending],
        "shipped_count": sum(1 for o in orders if o.status == "Shipped"),
        "cancelled_count": sum(1 for o in orders if o.status == "Cancelled"),
    }


if __name__ == "__main__":  # pragma: no cover - convenience output
    import json

    cs, os_ = build_seed()
    print(json.dumps({"customers": [asdict(c) for c in cs],
                      "orders": [{**asdict(o), "total": str(o.total)} for o in os_],
                      "summary": seed_summary()}, indent=2))
