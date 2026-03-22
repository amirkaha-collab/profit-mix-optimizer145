# -*- coding: utf-8 -*-
"""
planning_optimization/scoring.py
──────────────────────────────────
Scoring skeleton — NOT a full optimizer yet.

This module:
  - receives a current snapshot, a target mix, and optional proposed snapshot
  - calculates gap scores between current/proposed and target
  - returns a structured scoring result

No Streamlit. No side effects.
Real optimization logic will be added in a later stage.

Public API
──────────
    score_gap(current, target_mix, proposed=None) -> ScoringResult
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from planning_optimization.models import (
    OptPortfolioSnapshot,
    TargetMix,
    OptimizationConstraints,
)


@dataclass
class MetricGap:
    """Gap for a single metric."""
    key:      str
    label:    str
    current:  float
    target:   float
    proposed: float = math.nan
    gap_cur:  float = math.nan   # current - target
    gap_prp:  float = math.nan   # proposed - target (nan if no proposed)
    improved: bool  = False      # True if proposed is closer to target than current

    def gap_str(self, v: float) -> str:
        if math.isnan(v):
            return "N/A"
        sign = "+" if v >= 0 else ""
        return f"{sign}{v:.1f}pp"


@dataclass
class ScoringResult:
    """Output of the scoring skeleton."""
    gaps:           list[MetricGap] = field(default_factory=list)
    accuracy_score: float = math.nan   # 0–1; lower gap = higher score (placeholder)
    feasible:       bool  = True
    notes:          list  = field(default_factory=list)

    def summary_line(self) -> str:
        if math.isnan(self.accuracy_score):
            return "ציון: לא חושב"
        return f"ציון דיוק: {self.accuracy_score:.2f} / 1.00"

    @property
    def n_improved(self) -> int:
        return sum(1 for g in self.gaps if g.improved)


_METRIC_LABELS: dict[str, str] = {
    "equity":   "מניות %",
    "foreign":  'חו"ל %',
    "fx":       'מט"ח %',
    "illiquid": "לא סחיר %",
    "sharpe":   "שארפ",
    "cost":     "עלות %",
}


def score_gap(
    current: OptPortfolioSnapshot,
    target_mix: TargetMix,
    proposed: OptPortfolioSnapshot | None = None,
) -> ScoringResult:
    """
    Calculate metric gaps between current (and optionally proposed) and target.
    This is the scoring skeleton — the actual optimization search
    will be built in a later stage on top of this foundation.
    """
    result = ScoringResult()
    targets = target_mix.defined()

    if not targets:
        result.notes.append("לא הוגדרו יעדים — אין ציון")
        return result

    total_gap_sq = 0.0
    n_scored = 0

    for key, tgt in targets.items():
        label = _METRIC_LABELS.get(key, key)
        cur_v = getattr(current, key, math.nan)

        if math.isnan(cur_v):
            result.notes.append(f"חסר נתון: {label} — לא מחושב")
            gap_cur = math.nan
        else:
            gap_cur = cur_v - tgt

        prp_v    = math.nan
        gap_prp  = math.nan
        improved = False
        if proposed is not None:
            prp_v = getattr(proposed, key, math.nan)
            if not math.isnan(prp_v) and not math.isnan(gap_cur):
                gap_prp = prp_v - tgt
                improved = abs(gap_prp) < abs(gap_cur)

        result.gaps.append(MetricGap(
            key=key, label=label,
            current=cur_v, target=tgt, proposed=prp_v,
            gap_cur=gap_cur, gap_prp=gap_prp, improved=improved,
        ))

        if not math.isnan(gap_cur):
            total_gap_sq += gap_cur ** 2
            n_scored += 1

    # Accuracy score: 1 - normalized RMSE (placeholder formula)
    if n_scored > 0:
        rmse = math.sqrt(total_gap_sq / n_scored)
        result.accuracy_score = max(0.0, 1.0 - rmse / 100.0)

    if proposed is not None and result.n_improved == len(result.gaps):
        result.notes.append("✅ ההצעה משפרת את כל המדדים המוגדרים")
    elif proposed is not None and result.n_improved > 0:
        result.notes.append(f"⬆️ ההצעה משפרת {result.n_improved} מתוך {len(result.gaps)} מדדים")

    return result
