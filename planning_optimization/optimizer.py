# -*- coding: utf-8 -*-
"""
planning_optimization/optimizer.py  — v2
──────────────────────────────────────────
Staged greedy optimization engine (v2).

V2 improvements over v1:
  - action prioritisation by estimated improvement potential (not input order)
  - named score breakdown per candidate (no black-box)
  - multi-candidate shortlist per action (top-K retained)
  - iterative re-scoring after each accepted step (fresh base each iteration)
  - smarter stopping: minimum-improvement threshold
  - richer per-action explanation and structured score_breakdown field

No Streamlit. No side effects.

Public API (identical to v1)
──────────
    run_greedy_optimization(...) -> OptimizerResult
    apply_optimizer_result(...)  -> (updated_actions, proposed_dict)
    compute_target_distance(snap, target) -> float
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from planning_optimization.models import (
    CandidateRecommendation,
    OptimizationConstraints,
    OptPortfolioSnapshot,
    TargetMix,
)
from planning_optimization.candidate_engine import _filter_by_universe, _safe
from planning_optimization.snapshot_builder import build_current_snapshot


# ── Constants ─────────────────────────────────────────────────────────────────

_DEFAULT_WEIGHTS = {
    "target_fit": 1.0,
    "sharpe":     0.2,
    "service":    0.1,
    "cost":       0.1,
    "cross_mgr":  0.3,
}

_MIN_IMPROVEMENT_THRESHOLD = 0.05   # stop if best improvement < this (pp)
_TOP_K_CANDIDATES          = 5      # shortlist size per action


# ── Target distance ───────────────────────────────────────────────────────────

def compute_target_distance(snap: OptPortfolioSnapshot, target: TargetMix) -> float:
    """
    Normalised mean absolute gap across all defined target metrics.
    Returns nan when no overlap between targets and snapshot fields.
    """
    targets = target.defined()
    total, n = 0.0, 0
    for key, tgt in targets.items():
        v = getattr(snap, key, math.nan)
        if not math.isnan(v):
            total += abs(v - tgt)
            n += 1
    return total / n if n > 0 else math.nan


# ── Named score breakdown ─────────────────────────────────────────────────────

@dataclass
class ScoreBreakdown:
    """Named components of a candidate score. Lower total = better."""
    target_fit:          float = 0.0
    sharpe:              float = 0.0
    service:             float = 0.0
    cost:                float = 0.0
    cross_mgr:           float = 0.0
    total:               float = 0.0
    top_improved_metrics: list = field(default_factory=list)

    def readable_summary(self, candidate: "CandidateRecommendation",
                         original_manager: str) -> str:
        """Short Hebrew explanation of why this candidate was chosen."""
        metric_heb = {
            "equity": "מניות", "foreign": 'חו"ל',
            "fx": 'מט"ח', "illiquid": "לא סחיר",
            "sharpe": "שארפ", "service": "שירות",
        }
        parts = []
        if self.top_improved_metrics:
            improved = [metric_heb.get(m, m) for m in self.top_improved_metrics]
            parts.append(f"שיפר: {', '.join(improved)}")
        parts.append("ללא מעבר בין גופים" if not candidate.cross_manager
                     else "כלל מעבר בין גופים")
        if self.sharpe < -0.01:
            parts.append("שיפר שארפ")
        if self.service < -0.01:
            parts.append("שיפר שירות")
        return " · ".join(parts) if parts else "שיפור כללי"


def _score_breakdown(
    candidate: CandidateRecommendation,
    snap_before: OptPortfolioSnapshot,
    snap_after:  OptPortfolioSnapshot,
    target: TargetMix,
    weights: dict,
    original_manager: str,
) -> ScoreBreakdown:
    """Compute all score components — named and explicit."""
    bd = ScoreBreakdown()
    w  = weights

    # Target fit
    dist_b = compute_target_distance(snap_before, target)
    dist_a = compute_target_distance(snap_after,  target)
    if not (math.isnan(dist_b) or math.isnan(dist_a)):
        bd.target_fit = (dist_a - dist_b) * w["target_fit"]
        if dist_a > dist_b:
            bd.target_fit *= 3.0       # heavy penalty for worsening
        # Track which per-metric gaps improved
        improvements = {}
        for key, tgt in target.defined().items():
            v_b = getattr(snap_before, key, math.nan)
            v_a = getattr(snap_after,  key, math.nan)
            if not (math.isnan(v_b) or math.isnan(v_a)):
                if abs(v_a - tgt) < abs(v_b - tgt) - 0.01:
                    improvements[key] = abs(v_b - tgt) - abs(v_a - tgt)
        bd.top_improved_metrics = sorted(improvements, key=lambda k: -improvements[k])[:3]

    # Sharpe bonus
    if not math.isnan(candidate.sharpe) and not math.isnan(snap_before.sharpe):
        bd.sharpe = -(candidate.sharpe - snap_before.sharpe) * w["sharpe"]

    # Service bonus
    if not math.isnan(candidate.service) and not math.isnan(snap_before.service):
        bd.service = -(candidate.service - snap_before.service) * w["service"]

    # Cost: stays 0 (not available in ISA data)
    bd.cost = 0.0

    # Manager change (soft)
    bd.cross_mgr = w["cross_mgr"] if candidate.cross_manager else 0.0

    bd.total = bd.target_fit + bd.sharpe + bd.service + bd.cost + bd.cross_mgr
    return bd


# ── Action potential ranking ──────────────────────────────────────────────────

@dataclass
class ActionPotential:
    uid:          str
    action:       dict
    potential:    float
    gap_share:    float
    amount_share: float


def _rank_actions_by_potential(
    eligible: list,
    working_holdings: list,
    snap: OptPortfolioSnapshot,
    target: TargetMix,
    df_long: pd.DataFrame,
    constraints: OptimizationConstraints,
) -> list[ActionPotential]:
    """
    Rank actions by estimated optimisation potential = amount_share × gap_share.
    Actions with empty candidate pools are ranked last (potential = 0).
    """
    total_value = sum(float(h.get("amount", 0) or 0) for h in working_holdings)
    uid_to_h    = {h.get("uid", ""): h for h in working_holdings}
    field_map   = {
        "equity": "equity_pct", "foreign": "foreign_pct",
        "fx": "fx_pct", "illiquid": "illiquid_pct",
    }
    result = []
    for action in eligible:
        uid     = action.get("uid", "")
        h       = uid_to_h.get(uid, {})
        amount  = float(h.get("amount", 0) or 0)
        amount_share = amount / total_value if total_value > 0 else 0.0

        gap_sum, n = 0.0, 0
        for key, tgt in target.defined().items():
            hf = field_map.get(key)
            if hf:
                v = _safe(h.get(hf))
                if not math.isnan(v):
                    gap_sum += abs(v - tgt)
                    n += 1
        gap_share = gap_sum / n if n > 0 else 0.0

        # Check pool availability
        pool = _filter_by_universe(df_long, action.get("target_universe", ""))
        if not constraints.allow_cross_manager and "manager" in pool.columns:
            pool = pool[pool["manager"] == action.get("manager", "")]
        pool_ok = not pool.empty

        potential = amount_share * gap_share * (1.0 if pool_ok else 0.0)
        result.append(ActionPotential(
            uid=uid, action=action,
            potential=potential, gap_share=gap_share, amount_share=amount_share,
        ))

    result.sort(key=lambda p: -p.potential)
    return result


# ── Candidate evaluation for one action ──────────────────────────────────────

@dataclass
class RankedCandidate:
    candidate:  CandidateRecommendation
    breakdown:  ScoreBreakdown
    snap_after: OptPortfolioSnapshot


def _evaluate_candidates_for_action(
    action: dict,
    working_holdings: list,
    cur_snap: OptPortfolioSnapshot,
    target: TargetMix,
    df_long: pd.DataFrame,
    constraints: OptimizationConstraints,
    weights: dict,
    top_k: int = _TOP_K_CANDIDATES,
) -> list[RankedCandidate]:
    """Build, score, and rank all candidates for one action. Returns top-K."""
    uid      = action.get("uid", "")
    orig_mgr = action.get("manager", "")
    universe = action.get("target_universe", "")

    pool = _filter_by_universe(df_long, universe)
    if not constraints.allow_cross_manager and "manager" in pool.columns:
        pool = pool[pool["manager"] == orig_mgr]

    if pool.empty:
        return []

    ranked: list[RankedCandidate] = []
    for _, row in pool.iterrows():
        cand = CandidateRecommendation(
            fund          = str(row.get("fund", "")),
            manager       = str(row.get("manager", "")),
            track         = str(row.get("track", "")),
            equity        = _safe(row.get("stocks")),
            foreign       = _safe(row.get("foreign")),
            fx            = _safe(row.get("fx")),
            illiquid      = _safe(row.get("illiquid")),
            sharpe        = _safe(row.get("sharpe")),
            service       = _safe(row.get("service")),
            gap_score     = math.nan,
            cross_manager = (str(row.get("manager", "")) != orig_mgr),
        )
        trial      = _apply_one_replacement(working_holdings, uid, cand)
        snap_after = build_current_snapshot(trial)
        bd         = _score_breakdown(cand, cur_snap, snap_after, target, weights, orig_mgr)
        cand.gap_score = bd.total
        ranked.append(RankedCandidate(candidate=cand, breakdown=bd, snap_after=snap_after))

    ranked.sort(key=lambda r: r.breakdown.total)
    return ranked[:top_k]


# ── Apply one replacement ─────────────────────────────────────────────────────

def _apply_one_replacement(holdings: list, uid: str,
                            candidate: CandidateRecommendation) -> list:
    result = []
    for h in holdings:
        if h.get("uid") == uid:
            result.append({**h,
                "equity_pct": candidate.equity, "foreign_pct": candidate.foreign,
                "fx_pct":     candidate.fx,     "illiquid_pct": candidate.illiquid,
                "sharpe":     candidate.sharpe,  "service":    candidate.service,
                "provider":   candidate.manager, "product_name": candidate.fund,
            })
        else:
            result.append(h)
    return result


# ── Optimizer output models ───────────────────────────────────────────────────

@dataclass
class OptimizedAction:
    uid:               str
    original_product:  str
    original_manager:  str
    amount:            float
    target_universe:   str
    candidate:         CandidateRecommendation
    score:             float
    improvement_text:  str
    dist_before:       float = math.nan
    dist_after:        float = math.nan
    # v2 additions
    score_breakdown:   Optional[ScoreBreakdown]  = None
    top_candidates:    list  = field(default_factory=list)   # list[RankedCandidate]
    optimization_reason: str = ""
    iteration_index:   int   = 0


@dataclass
class OptimizerResult:
    actions:                 list  = field(default_factory=list)
    dist_before:             float = math.nan
    dist_after:              float = math.nan
    n_iterations:            int   = 0
    n_candidates_per_action: dict  = field(default_factory=dict)
    status:                  str   = "pending"
    notes:                   list  = field(default_factory=list)
    skipped_uids:            list  = field(default_factory=list)
    # v2
    iteration_trace:         list  = field(default_factory=list)
    stopping_reason:         str   = ""

    @property
    def improved(self) -> bool:
        if math.isnan(self.dist_before) or math.isnan(self.dist_after):
            return False
        return self.dist_after < self.dist_before - 0.01

    @property
    def n_cross_manager(self) -> int:
        return sum(1 for a in self.actions if a.candidate.cross_manager)


# ── Main optimizer (v2) ───────────────────────────────────────────────────────

def run_greedy_optimization(
    holdings_raw: list,
    planning_actions: list,
    target_mix: TargetMix,
    constraints: OptimizationConstraints,
    df_long: Optional[pd.DataFrame],
    max_actions: Optional[int] = None,
    weights: Optional[dict] = None,
) -> OptimizerResult:
    """
    Staged greedy optimizer — v2.

    Each iteration:
      1. Re-rank eligible actions by potential (v2: not input order)
      2. Evaluate top-K candidates per action (v2: multi-candidate shortlist)
      3. Pick globally best (cross-action comparison)
      4. Check minimum improvement threshold (v2: stopping rule)
      5. Accept → rebuild snapshot (v2: iterative re-scoring)
      6. Repeat
    """
    result = OptimizerResult()
    w = {**_DEFAULT_WEIGHTS, **(weights or {})}

    if df_long is None or df_long.empty:
        result.status = "error"
        result.notes.append("df_long אינו זמין")
        return result

    if target_mix is None or target_mix.is_empty():
        result.status = "error"
        result.notes.append("לא הוגדרו יעדי תמהיל")
        return result

    frozen_uids = set(constraints.freeze_uids or [])
    eligible = [
        a for a in planning_actions
        if a.get("status") not in ("selected", "selected_by_optimizer")
        and a.get("target_universe", "ללא שינוי") != "ללא שינוי"
        and a.get("uid") not in frozen_uids
    ]

    if not eligible:
        result.status = "no_actions"
        result.notes.append("אין פעולות ממתינות לאופטימיזציה")
        return result

    working_holdings = [dict(h) for h in holdings_raw]
    applied_uids: set = set()
    max_steps = max_actions or len(eligible)

    cur_snap = build_current_snapshot(working_holdings)
    result.dist_before = compute_target_distance(cur_snap, target_mix)

    for iteration in range(max_steps):
        result.n_iterations += 1

        # Step 1: Re-rank remaining eligible actions
        remaining = [a for a in eligible if a.get("uid") not in applied_uids]
        ranked_actions = _rank_actions_by_potential(
            remaining, working_holdings, cur_snap, target_mix, df_long, constraints,
        )

        if not ranked_actions:
            result.stopping_reason = "אין פעולות ממתינות"
            break

        # Step 2: Evaluate all candidates, find global best
        best_score:  float                    = math.inf
        best_ranked: Optional[RankedCandidate] = None
        best_action: Optional[dict]            = None
        second_best_score: float              = math.inf   # for win-margin
        iter_trace   = {"iteration": iteration + 1, "actions_evaluated": [],
                        "winner_uid": None, "winner_fund": None,
                        "winner_score": None, "win_margin": None}

        for ap in ranked_actions:
            action = ap.action
            top_k  = _evaluate_candidates_for_action(
                action, working_holdings, cur_snap, target_mix,
                df_long, constraints, w,
            )
            result.n_candidates_per_action[ap.uid] = len(top_k)

            if not top_k:
                if ap.uid not in result.skipped_uids:   # deduplicate
                    result.skipped_uids.append(ap.uid)
                iter_trace["actions_evaluated"].append(
                    {"uid": ap.uid, "candidates": 0, "best_score": None}
                )
                continue

            best_for_action = top_k[0]
            iter_trace["actions_evaluated"].append({
                "uid":         ap.uid,
                "candidates":  len(top_k),
                "best_score":  round(best_for_action.breakdown.total, 4),
                "best_fund":   best_for_action.candidate.fund,
                "potential":   round(ap.potential, 4),
            })

            if best_for_action.breakdown.total < best_score:
                second_best_score = best_score   # track runner-up
                best_score  = best_for_action.breakdown.total
                best_ranked = best_for_action
                best_action = action
                best_ranked._shortlist = top_k
            elif best_for_action.breakdown.total < second_best_score:
                second_best_score = best_for_action.breakdown.total

        # Record winner in trace
        if best_action is not None:
            win_margin = second_best_score - best_score if second_best_score < math.inf else None
            iter_trace["winner_uid"]   = best_action.get("uid")
            iter_trace["winner_fund"]  = best_ranked.candidate.fund if best_ranked else None
            iter_trace["winner_score"] = round(best_score, 4)
            iter_trace["win_margin"]   = round(win_margin, 4) if win_margin is not None else None

        result.iteration_trace.append(iter_trace)

        if best_action is None or best_ranked is None:
            result.stopping_reason = "לא נמצאו מועמדים"
            result.notes.append(f"איטרציה {iteration + 1}: לא נמצאו מועמדים")
            break

        # Step 3: Check minimum improvement threshold
        dist_cur = compute_target_distance(cur_snap, target_mix)
        dist_new = compute_target_distance(best_ranked.snap_after, target_mix)

        if not (math.isnan(dist_cur) or math.isnan(dist_new)):
            improvement = dist_cur - dist_new
            if improvement < _MIN_IMPROVEMENT_THRESHOLD:
                result.stopping_reason = (
                    f"שיפור קטן מסף ({improvement:.3f}pp < {_MIN_IMPROVEMENT_THRESHOLD}pp)"
                )
                result.notes.append("לא נמצאה הצעה משופרת תחת האילוצים שנבחרו")
                break

        # Step 4: Accept + write action
        uid       = best_action.get("uid", "")
        orig_prod = best_action.get("original_product", "")
        orig_mgr  = best_action.get("manager", "")
        amount    = float(best_action.get("amount", 0) or 0)
        universe  = best_action.get("target_universe", "")
        bd        = best_ranked.breakdown
        win_margin_val = iter_trace.get("win_margin")
        win_margin_str = (f" (ניצח ב-{win_margin_val:.3f} על הבא)" if win_margin_val and win_margin_val > 0 else "")

        imprv_text = (
            f"מרחק יעד: {dist_cur:.2f} → {dist_new:.2f}"
            if not (math.isnan(dist_cur) or math.isnan(dist_new))
            else "שיפור לא ניתן לכימות"
        )
        if best_ranked.candidate.cross_manager:
            imprv_text += " | שינוי גוף"

        opt_reason = bd.readable_summary(best_ranked.candidate, orig_mgr) + win_margin_str

        result.actions.append(OptimizedAction(
            uid                = uid,
            original_product   = orig_prod,
            original_manager   = orig_mgr,
            amount             = amount,
            target_universe    = universe,
            candidate          = best_ranked.candidate,
            score              = best_score,
            improvement_text   = imprv_text,
            dist_before        = dist_cur,
            dist_after         = dist_new,
            score_breakdown    = bd,
            top_candidates     = getattr(best_ranked, "_shortlist", [best_ranked]),
            optimization_reason= opt_reason,
            iteration_index    = iteration,
        ))

        # Step 5: Apply + iterative re-scoring (v2: fresh base)
        working_holdings = _apply_one_replacement(working_holdings, uid, best_ranked.candidate)
        cur_snap         = build_current_snapshot(working_holdings)
        applied_uids.add(uid)

    result.dist_after   = compute_target_distance(cur_snap, target_mix)
    result.status       = "done" if result.actions else "no_improvement"
    if not result.stopping_reason:
        if result.actions:
            result.stopping_reason = f"הגיע למקסימום פעולות ({result.n_iterations})"
        else:
            result.stopping_reason = "לא נמצאה הצעה משופרת"
            result.notes.append("לא נמצאה הצעה משופרת תחת האילוצים שנבחרו")

    return result


# ── Write results back ────────────────────────────────────────────────────────

def apply_optimizer_result(
    result: OptimizerResult,
    planning_actions: list,
    holdings_raw: list,
) -> tuple[list, dict]:
    """Write optimizer choices into planning_actions. Manual selections preserved."""
    uid_to_opt = {a.uid: a for a in result.actions}
    updated = []
    for action in planning_actions:
        uid = action.get("uid", "")
        opt = uid_to_opt.get(uid)
        if opt:
            c  = opt.candidate
            bd = opt.score_breakdown
            updated.append({
                **action,
                "status":           "selected_by_optimizer",
                "selection_source": "optimizer",
                "selected_candidate": {
                    "fund":    c.fund,  "manager": c.manager, "track": c.track,
                    "stocks":  c.equity, "foreign": c.foreign, "fx": c.fx,
                    "illiquid": c.illiquid, "sharpe": c.sharpe, "service": c.service,
                    "cross_manager":      c.cross_manager,
                    "selection_mode":     "אופטימיזציה אוטומטית",
                    "optimizer_score":    opt.score,
                    "score_breakdown": {
                        "target_fit": bd.target_fit if bd else None,
                        "sharpe":     bd.sharpe     if bd else None,
                        "service":    bd.service    if bd else None,
                        "cross_mgr":  bd.cross_mgr  if bd else None,
                    } if bd else {},
                    "optimization_reason": opt.optimization_reason,
                },
            })
        else:
            updated.append(action)

    total_value = sum(float(h.get("amount", 0) or 0) for h in holdings_raw)
    selected_all = [a for a in updated if a.get("status", "").startswith("selected")]
    proposed = {
        "n_replaced": len(selected_all), "total_value": total_value,
        "current_totals": {}, "proposed_totals": {},
    }
    return updated, proposed
