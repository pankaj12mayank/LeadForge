"""Backwards-compatible quota API.

The implementation lives in `app.services.wallet`; these names are kept so
existing imports and job code continue to work unchanged.
"""

from __future__ import annotations

from app.services.wallet import (
    add_credits,
    get_balance,
    get_credits,
    get_ledger,
    has_credits,
    plan_monthly_credits,
    refund_credits,
    reserve_credits,
    statement,
    subscription_active,
)

__all__ = [
    "add_credits",
    "get_balance",
    "get_credits",
    "get_ledger",
    "has_credits",
    "plan_monthly_credits",
    "refund_credits",
    "reserve_credits",
    "statement",
    "subscription_active",
]
