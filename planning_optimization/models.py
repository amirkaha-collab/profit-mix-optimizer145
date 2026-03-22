# -*- coding: utf-8 -*-
"""
planning_optimization/models.py
─────────────────────────────────
Pure data structures for the optimization session.
No Streamlit. No side effects.

All values are plain Python — floats, dicts, dataclasses.
nan signals "unknown / not constrained".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional


# ── Target mix ────────────────────────────────────────────────────────────────

@dataclass
class TargetMix:
    """
    Desired portfolio exposure targets.
    Each value is a percentage (0–100) or nan = unconstrained.
    """
    equity:   float = math.nan   # מניות %
    foreign:  float = math.nan   # חו"ל %
    fx:       float = math.nan   # מט"ח %
    illiquid: float = math.nan   # לא סחיר %
    sharpe:   float = math.nan   # שארפ מינימלי
    cost:     float = math.nan   # עלות מקסימלית %

    def defined(self) -> dict[str, float]:
        """Return only the fields that are set (not nan)."""
        return {
            k: v for k, v in {
                "equity": self.equity, "foreign": self.foreign,
                "fx": self.fx, "illiquid": self.illiquid,
                "sharpe": self.sharpe, "cost": self.cost,
            }.items()
            if not math.isnan(v)
        }

    def is_empty(self) -> bool:
        return len(self.defined()) == 0


# ── Constraints ───────────────────────────────────────────────────────────────

@dataclass
class OptimizationConstraints:
    """
    Hard and soft constraints for the optimizer.
    Soft = objective; Hard = must-satisfy filter.
    """
    allow_cross_manager:  bool  = True    # allow replacing with a different manager
    max_managers:         int   = 0       # 0 = unconstrained
    max_replacements:     int   = 0       # 0 = unconstrained
    min_amount_per_product: float = 0.0  # minimum ₪ per product (0 = unconstrained)
    preferred_universes:  list  = field(default_factory=list)
    # e.g. ["קרן השתלמות", "קופת גמל להשקעה"]
    freeze_uids:          list  = field(default_factory=list)
    # uids of holdings that must not be changed

    def summary(self) -> str:
        parts = []
        if not self.allow_cross_manager:
            parts.append("אותו גוף בלבד")
        if self.max_managers > 0:
            parts.append(f"עד {self.max_managers} גופים")
        if self.max_replacements > 0:
            parts.append(f"עד {self.max_replacements} החלפות")
        if self.preferred_universes:
            parts.append("יקום: " + ", ".join(self.preferred_universes))
        return " | ".join(parts) if parts else "ללא אילוצים מיוחדים"


# ── Portfolio snapshot (for optimizer) ───────────────────────────────────────

@dataclass
class OptPortfolioSnapshot:
    """
    Weighted-average metric snapshot of a portfolio state.
    Used as input/output reference for the optimizer.
    All numeric values are floats; nan = unavailable.
    """
    total_value:  float = math.nan
    equity:       float = math.nan
    foreign:      float = math.nan
    fx:           float = math.nan
    illiquid:     float = math.nan
    sharpe:       float = math.nan
    service:      float = math.nan
    cost:         float = math.nan
    n_products:   int   = 0
    n_managers:   int   = 0

    # which fields have data (for diagnostics)
    available_fields: list = field(default_factory=list)
    missing_fields:   list = field(default_factory=list)
    diagnostics:      list = field(default_factory=list)

    def get(self, key: str, default=math.nan):
        return getattr(self, key, default)

    def as_dict(self) -> dict:
        return {
            "total_value": self.total_value,
            "equity": self.equity, "foreign": self.foreign,
            "fx": self.fx, "illiquid": self.illiquid,
            "sharpe": self.sharpe, "service": self.service,
            "cost": self.cost, "n_products": self.n_products,
            "n_managers": self.n_managers,
        }


# ── Optimization session ──────────────────────────────────────────────────────

@dataclass
class OptimizationSession:
    """
    Full state of one optimization setup session.
    Stored in session_state["opt_session"].
    """
    target_mix:          Optional[TargetMix]             = None
    constraints:         Optional[OptimizationConstraints] = None
    current_snapshot:    Optional[OptPortfolioSnapshot]  = None
    proposed_snapshot:   Optional[OptPortfolioSnapshot]  = None

    # Scoring skeleton output (populated by scoring.py)
    scores:      dict = field(default_factory=dict)
    # Candidate recommendations (populated by candidate_engine.py)
    recommendations: "RecommendationSet | None" = None
    # e.g. {"accuracy": 0.82, "feasibility": 1.0}

    status:      str  = "idle"
    # "idle" | "ready" | "scored" | "error"
    diagnostics: list = field(default_factory=list)
    # list of warning/info strings for the debug panel

    def is_ready(self) -> bool:
        """True when enough data exists to attempt scoring."""
        return (
            self.target_mix is not None
            and not self.target_mix.is_empty()
            and self.current_snapshot is not None
        )

    def add_diagnostic(self, msg: str) -> None:
        self.diagnostics.append(msg)

    def clear_diagnostics(self) -> None:
        self.diagnostics = []


# ── Recommendation models ─────────────────────────────────────────────────────

@dataclass
class CandidateRecommendation:
    """One candidate product for one holding replacement."""
    fund:          str
    manager:       str
    track:         str
    equity:        float = math.nan
    foreign:       float = math.nan
    fx:            float = math.nan
    illiquid:      float = math.nan
    sharpe:        float = math.nan
    service:       float = math.nan
    gap_score:     float = math.nan   # lower = closer to target
    cross_manager: bool  = False

    def metric(self, key: str) -> float:
        return getattr(self, key, math.nan)


@dataclass
class ActionRecommendation:
    """Ranked candidates for one planning action (one holding)."""
    uid:              str
    original_product: str
    manager:          str
    amount:           float
    target_universe:  str
    candidates:       list = field(default_factory=list)   # list[CandidateRecommendation]
    accepted_idx:     int  = -1   # -1 = not yet accepted


@dataclass
class RecommendationSet:
    """Full output of the candidate engine for the current session."""
    actions:     list  = field(default_factory=list)   # list[ActionRecommendation]
    engine_notes: list = field(default_factory=list)
    n_searched:  int   = 0
    status:      str   = "pending"   # "pending" | "done" | "empty" | "error"

    def by_uid(self, uid: str):
        return next((a for a in self.actions if a.uid == uid), None)
