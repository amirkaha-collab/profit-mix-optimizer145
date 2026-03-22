# -*- coding: utf-8 -*-
"""
planning_optimization/candidate_engine.py
──────────────────────────────────────────
Stage 2 optimization engine: candidate search and ranking.

Takes the current portfolio, target mix, and constraints, then
searches df_long for replacement candidates that reduce metric gaps.

No Streamlit. No side effects.

Public API
──────────
    run_candidate_search(
        holdings_raw, planning_actions, target_mix,
        constraints, df_long, max_per_action=10
    ) -> RecommendationSet
"""
from __future__ import annotations

import math
from typing import Optional

import pandas as pd

from planning_optimization.models import (
    ActionRecommendation,
    CandidateRecommendation,
    OptimizationConstraints,
    OptPortfolioSnapshot,
    RecommendationSet,
    TargetMix,
)
from planning_optimization.snapshot_builder import (
    _safe,
    _weighted_avg,
    build_current_snapshot,
)


# Column mapping: df_long column → candidate/snapshot field name
_DFLONG_TO_FIELD = {
    "stocks":   "equity",
    "foreign":  "foreign",
    "fx":       "fx",
    "illiquid": "illiquid",
    "sharpe":   "sharpe",
    "service":  "service",
}

# Universe keywords for filtering df_long
_UNIVERSE_KEYWORDS: dict[str, list[str]] = {
    "קרן השתלמות":      ["השתלמות"],
    "קופת גמל":         ["גמל"],
    "קופת גמל להשקעה":  ["גמל להשקעה"],
    "קרן פנסיה":        ["פנסיה"],
    "פוליסת חיסכון":    ["פוליסה", "חיסכון"],
    "ביטוח מנהלים":     ["ביטוח מנהלים"],
}


def _filter_by_universe(df: pd.DataFrame, universe: str) -> pd.DataFrame:
    """Filter df_long rows by target universe keywords."""
    kws = _UNIVERSE_KEYWORDS.get(universe, [])
    if not kws or df.empty:
        return df
    mask = pd.Series([False] * len(df), index=df.index)
    for col in ("fund", "track"):
        if col in df.columns:
            for kw in kws:
                mask |= df[col].astype(str).str.contains(kw, na=False)
    return df[mask].copy() if mask.any() else df.copy()


def _gap_score(row: pd.Series, target: TargetMix) -> float:
    """
    Compute gap score for one df_long row vs target mix.
    Lower = closer to target = better candidate.
    """
    targets = target.defined()
    if not targets:
        return 0.0

    _COL_MAP = {
        "equity":   "stocks",
        "foreign":  "foreign",
        "fx":       "fx",
        "illiquid": "illiquid",
        "sharpe":   "sharpe",
    }

    total_sq = 0.0
    n = 0
    for field, tgt in targets.items():
        col = _COL_MAP.get(field, field)
        v = _safe(row.get(col))
        if not math.isnan(v):
            total_sq += (v - tgt) ** 2
            n += 1

    return math.sqrt(total_sq / n) if n > 0 else math.nan


def _marginal_gap_score(
    candidate_row: pd.Series,
    uid: str,
    amount: float,
    holdings_raw: list,
    target: TargetMix,
) -> float:
    """
    Compute how the portfolio gap changes if we replace uid with candidate.
    Lower (more negative) = greater improvement.
    """
    # Build a modified holdings list
    modified = []
    for h in holdings_raw:
        if h.get("uid") == uid:
            overlay = {
                "equity_pct":   _safe(candidate_row.get("stocks")),
                "foreign_pct":  _safe(candidate_row.get("foreign")),
                "fx_pct":       _safe(candidate_row.get("fx")),
                "illiquid_pct": _safe(candidate_row.get("illiquid")),
                "sharpe":       _safe(candidate_row.get("sharpe")),
                "service":      _safe(candidate_row.get("service")),
                "provider":     str(candidate_row.get("manager", "")),
            }
            modified.append({**h, **overlay})
        else:
            modified.append(h)

    snap = build_current_snapshot(modified)
    targets = target.defined()
    if not targets:
        return 0.0

    total_sq = 0.0
    n = 0
    for field, tgt in targets.items():
        v = getattr(snap, field, math.nan)
        if not math.isnan(v):
            total_sq += (v - tgt) ** 2
            n += 1
    return math.sqrt(total_sq / n) if n > 0 else math.nan


def run_candidate_search(
    holdings_raw: list,
    planning_actions: list,
    target_mix: TargetMix,
    constraints: OptimizationConstraints,
    df_long: Optional[pd.DataFrame],
    max_per_action: int = 10,
) -> RecommendationSet:
    """
    Search df_long for replacement candidates for each pending planning action.

    For each action (status != "selected"):
      1. Filter df_long by target universe
      2. Apply constraints (allow_cross_manager, preferred_universes)
      3. Score each candidate by marginal portfolio gap reduction
      4. Rank and keep top max_per_action

    Returns a RecommendationSet.
    """
    result = RecommendationSet()

    if df_long is None or df_long.empty:
        result.status = "error"
        result.engine_notes.append("df_long אינו זמין — לא ניתן לחפש חלופות")
        return result

    if target_mix is None or target_mix.is_empty():
        result.status = "empty"
        result.engine_notes.append("לא הוגדרו יעדי תמהיל")
        return result

    pending_actions = [
        a for a in planning_actions
        if a.get("status") != "selected" and a.get("target_universe", "ללא שינוי") != "ללא שינוי"
    ]

    if not pending_actions:
        result.status = "empty"
        result.engine_notes.append("אין פעולות ממתינות לחיפוש חלופות")
        return result

    n_searched_total = 0

    for action in pending_actions:
        uid        = action.get("uid", "")
        orig       = action.get("original_product", "")
        manager    = action.get("manager", "")
        amount     = float(action.get("amount", 0) or 0)
        universe   = action.get("target_universe", "")

        # Filter by universe
        pool = _filter_by_universe(df_long, universe)

        # Apply cross-manager constraint
        if not constraints.allow_cross_manager:
            pool = pool[pool["manager"] == manager] if "manager" in pool.columns else pool

        # Apply preferred universes filter (additional pass if set)
        if constraints.preferred_universes and universe not in constraints.preferred_universes:
            result.engine_notes.append(
                f"⚠️ {orig}: יקום '{universe}' אינו ברשימת יקומים המועדפים"
            )

        if pool.empty:
            result.engine_notes.append(f"לא נמצאו מוצרים ביקום '{universe}' עבור: {orig}")
            ar = ActionRecommendation(
                uid=uid, original_product=orig, manager=manager,
                amount=amount, target_universe=universe, candidates=[],
            )
            result.actions.append(ar)
            continue

        n_searched_total += len(pool)

        # Score all candidates
        scored: list[tuple[float, pd.Series]] = []
        for _, row in pool.iterrows():
            score = _marginal_gap_score(row, uid, amount, holdings_raw, target_mix)
            scored.append((score, row))

        # Sort by score (lower = better); put nan last
        scored.sort(key=lambda x: x[0] if not math.isnan(x[0]) else 999.0)
        top = scored[:max_per_action]

        candidates = []
        for score, row in top:
            cur_mgr = str(row.get("manager", ""))
            candidates.append(CandidateRecommendation(
                fund          = str(row.get("fund", "")),
                manager       = cur_mgr,
                track         = str(row.get("track", "")),
                equity        = _safe(row.get("stocks")),
                foreign       = _safe(row.get("foreign")),
                fx            = _safe(row.get("fx")),
                illiquid      = _safe(row.get("illiquid")),
                sharpe        = _safe(row.get("sharpe")),
                service       = _safe(row.get("service")),
                gap_score     = score,
                cross_manager = (cur_mgr != manager),
            ))

        result.actions.append(ActionRecommendation(
            uid=uid, original_product=orig, manager=manager,
            amount=amount, target_universe=universe, candidates=candidates,
        ))

    result.n_searched = n_searched_total
    result.status = "done"
    result.engine_notes.append(
        f"נסרקו {n_searched_total:,} מוצרים עבור {len(pending_actions)} פעולות"
    )
    return result
