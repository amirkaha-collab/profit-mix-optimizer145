# -*- coding: utf-8 -*-
"""
planning_optimization/snapshot_builder.py
──────────────────────────────────────────
Builds OptPortfolioSnapshot objects from raw holdings lists.
No Streamlit. No side effects.

Public API
──────────
    build_current_snapshot(holdings_raw)  -> OptPortfolioSnapshot
    build_proposed_snapshot(holdings_raw, planning_actions) -> OptPortfolioSnapshot
"""
from __future__ import annotations

import math
from typing import Optional

from planning_optimization.models import OptPortfolioSnapshot

# Metric definitions: (snapshot_field, holdings_field)
_METRICS = [
    ("equity",   "equity_pct"),
    ("foreign",  "foreign_pct"),
    ("fx",       "fx_pct"),
    ("illiquid", "illiquid_pct"),
    ("sharpe",   "sharpe"),
    ("service",  "service"),
    ("cost",     "annual_cost_pct"),
]

_CANDIDATE_MAP = {
    # candidate dict key -> holdings field equivalent
    "stocks":   "equity_pct",
    "foreign":  "foreign_pct",
    "fx":       "fx_pct",
    "illiquid": "illiquid_pct",
    "sharpe":   "sharpe",
    "service":  "service",
}


def _safe(v) -> float:
    try:
        f = float(v)
        return f if not math.isnan(f) else math.nan
    except (TypeError, ValueError):
        return math.nan


def _weighted_avg(holdings: list, field: str) -> float:
    """Amount-weighted average of `field` across holdings."""
    total_w = 0.0
    total_v = 0.0
    for h in holdings:
        amt = _safe(h.get("amount", 0))
        val = _safe(h.get(field))
        if math.isnan(amt) or amt <= 0 or math.isnan(val):
            continue
        total_w += amt
        total_v += val * amt
    return total_v / total_w if total_w > 0 else math.nan


def build_current_snapshot(holdings_raw: list) -> OptPortfolioSnapshot:
    """Build snapshot from the current client portfolio holdings."""
    if not holdings_raw:
        return OptPortfolioSnapshot(diagnostics=["אין אחזקות לבניית Snapshot נוכחי"])

    total = sum(_safe(h.get("amount", 0)) for h in holdings_raw
                if not math.isnan(_safe(h.get("amount", 0))))

    available, missing = [], []
    kwargs: dict = {}
    for snap_field, hold_field in _METRICS:
        v = _weighted_avg(holdings_raw, hold_field)
        if not math.isnan(v):
            kwargs[snap_field] = v
            available.append(snap_field)
        else:
            missing.append(snap_field)

    managers = {h.get("provider", "") for h in holdings_raw if h.get("provider")}

    return OptPortfolioSnapshot(
        total_value       = total,
        n_products        = len(holdings_raw),
        n_managers        = len(managers),
        available_fields  = available,
        missing_fields    = missing,
        diagnostics       = [],
        **kwargs,
    )


def build_proposed_snapshot(
    holdings_raw: list,
    planning_actions: list,
) -> OptPortfolioSnapshot:
    """
    Build snapshot from the proposed portfolio:
    - holdings with a "selected" action → use candidate metrics
    - frozen holdings → keep original metrics
    """
    if not holdings_raw:
        return OptPortfolioSnapshot(diagnostics=["אין אחזקות לבניית Snapshot מוצע"])

    # Index selected actions by uid
    selected = {
        a["uid"]: a
        for a in planning_actions
        if a.get("status") == "selected" and a.get("uid")
    }

    proposed_holdings = []
    for h in holdings_raw:
        uid    = h.get("uid", "")
        action = selected.get(uid)
        if action:
            cand = action.get("selected_candidate") or {}
            # Translate candidate keys to holdings-field names
            overlay = {}
            for cand_key, hold_field in _CANDIDATE_MAP.items():
                v = _safe(cand.get(cand_key))
                if not math.isnan(v):
                    overlay[hold_field] = v
            # Build merged holding
            merged = {**h, **overlay}
            if cand.get("manager"):
                merged["provider"] = cand["manager"]
            proposed_holdings.append(merged)
        else:
            proposed_holdings.append(h)

    snap = build_current_snapshot(proposed_holdings)

    # Add diagnostics about what was replaced
    n_replaced = len(selected)
    snap.diagnostics.append(f"{n_replaced} מוצרים הוחלפו בהצעה")
    n_pending = sum(1 for a in planning_actions if a.get("status") != "selected")
    if n_pending:
        snap.diagnostics.append(f"{n_pending} פעולות עדיין ממתינות — Snapshot חלקי")

    return snap
