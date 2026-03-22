# -*- coding: utf-8 -*-
"""
planning_optimization/ui.py
────────────────────────────
Streamlit UI for the optimization setup layer.

Public API (called from client_portfolio/ui.py)
──────────
    render_optimization_setup(holdings_raw, client_name="")

Session state written (prefixed opt_):
    opt_session     : OptimizationSession dataclass
"""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from planning_optimization.models import (
    OptimizationConstraints,
    OptimizationSession,
    TargetMix,
)
from planning_optimization.snapshot_builder import (
    build_current_snapshot,
    build_proposed_snapshot,
)
from planning_optimization.scoring import score_gap


_UNIVERSES = [
    "קרן השתלמות",
    "קופת גמל",
    "קופת גמל להשקעה",
    "קרן פנסיה",
    "פוליסת חיסכון",
    "ביטוח מנהלים",
]


def _get_session() -> OptimizationSession:
    if "opt_session" not in st.session_state:
        st.session_state["opt_session"] = OptimizationSession()
    return st.session_state["opt_session"]


def _save_session(sess: OptimizationSession) -> None:
    st.session_state["opt_session"] = sess


def _fmt(v, suffix="%", dec=1) -> str:
    try:
        f = float(v)
        return f"{f:.{dec}f}{suffix}" if not math.isnan(f) else "N/A"
    except (TypeError, ValueError):
        return "N/A"


# ── Sub-panels ────────────────────────────────────────────────────────────────

def _render_target_mix_panel(sess: OptimizationSession) -> TargetMix:
    """Render target mix sliders. Returns a TargetMix dataclass."""
    st.markdown("##### 🎯 יעד תמהיל")
    st.caption("הגדר את החשיפות הרצויות לתיק. השאר ריק (=0) לשדות שאינם מגבילים.")

    cur = sess.target_mix or TargetMix()

    def _slider(label, key, default, help_txt=""):
        enabled = st.checkbox(f"הגדר {label}", key=f"opt_en_{key}",
                              value=not math.isnan(getattr(cur, key, math.nan)))
        if enabled:
            v = st.slider(label, 0.0, 100.0,
                          value=float(getattr(cur, key, default))
                          if not math.isnan(getattr(cur, key, math.nan)) else default,
                          step=5.0, key=f"opt_sl_{key}", help=help_txt)
            return v
        return math.nan

    c1, c2 = st.columns(2)
    with c1:
        equity   = _slider("מניות %",    "equity",   40.0, "חשיפה למניות")
        fx       = _slider('מט"ח %',     "fx",       25.0, 'חשיפה למטבע חוץ')
        sharpe   = _slider("שארפ מינ׳",  "sharpe",   0.5,  "מינימום שארפ")
    with c2:
        foreign  = _slider('חו"ל %',     "foreign",  30.0, 'חשיפה לנכסי חוץ')
        illiquid = _slider("לא סחיר %",  "illiquid", 20.0, "חשיפה לנכסים לא סחירים")
        cost     = _slider("עלות מקס׳ %","cost",     0.8,  "עלות שנתית מקסימלית")

    return TargetMix(equity=equity, foreign=foreign, fx=fx,
                     illiquid=illiquid, sharpe=sharpe, cost=cost)


def _render_constraints_panel(sess: OptimizationSession) -> OptimizationConstraints:
    """Render constraints controls. Returns an OptimizationConstraints dataclass."""
    st.markdown("##### 🔒 אילוצים")

    cur = sess.constraints or OptimizationConstraints()

    c1, c2 = st.columns(2)
    with c1:
        allow_cross = st.checkbox("אפשר מעבר בין גופים", value=cur.allow_cross_manager,
                                  key="opt_cross_mgr",
                                  help="אם לא מסומן — החלפות בתוך אותו גוף בלבד")
        max_repl = st.number_input("מקסימום החלפות", min_value=0, max_value=20,
                                   value=cur.max_replacements, step=1,
                                   key="opt_max_repl",
                                   help="0 = ללא הגבלה")
    with c2:
        max_mgr = st.number_input("מקסימום גופים בתיק", min_value=0, max_value=20,
                                  value=cur.max_managers, step=1,
                                  key="opt_max_mgr",
                                  help="0 = ללא הגבלה")
        pref_uni = st.multiselect("יקומי מוצרים מועדפים", options=_UNIVERSES,
                                  default=cur.preferred_universes,
                                  key="opt_pref_uni")

    return OptimizationConstraints(
        allow_cross_manager   = allow_cross,
        max_managers          = int(max_mgr),
        max_replacements      = int(max_repl),
        preferred_universes   = pref_uni,
    )


def _render_snapshot_panel(cur_snap, prp_snap) -> None:
    """Display current vs proposed snapshot comparison."""
    st.markdown("##### 📷 מצב תיק נוכחי")
    if cur_snap is None or math.isnan(cur_snap.total_value):
        st.info("אין אחזקות זמינות לבניית Snapshot.")
        return

    METRICS = [
        ("מניות %",   "equity"),
        ('חו"ל %',    "foreign"),
        ('מט"ח %',    "fx"),
        ("לא סחיר %", "illiquid"),
        ("שארפ",      "sharpe"),
        ("שירות",     "service"),
        ("עלות %",    "cost"),
    ]
    cols = st.columns(len(METRICS))
    for col, (lbl, key) in zip(cols, METRICS):
        cv = getattr(cur_snap, key, math.nan)
        pv = getattr(prp_snap, key, math.nan) if prp_snap else math.nan
        try:
            fc = float(cv)
            fp = float(pv)
            cur_str  = f"{fc:.1f}%" if not math.isnan(fc) else "N/A"
            prop_str = f"{fp:.1f}%" if not math.isnan(fp) else "N/A"
            delta    = f"{fp - fc:+.1f}pp" if not (math.isnan(fc) or math.isnan(fp)) else None
        except (TypeError, ValueError):
            cur_str, prop_str, delta = "N/A", "N/A", None

        col.metric(lbl, prop_str if prp_snap else cur_str,
                   delta=delta if prp_snap else None,
                   help=f"נוכחי: {cur_str}")


def _render_scoring_panel(sess: OptimizationSession) -> None:
    """Display scoring skeleton output."""
    if not sess.is_ready():
        st.info("הגדר יעדי תמהיל ולחץ 'חשב' כדי לראות את ניתוח הפערים.")
        return

    scoring = sess.scores.get("gap_result")
    if scoring is None:
        st.info("לחץ 'חשב' להרצת ניתוח הפערים.")
        return

    st.markdown(f"**{scoring.summary_line()}**")

    if scoring.notes:
        for n in scoring.notes:
            st.caption(n)

    if scoring.gaps:
        rows = []
        for g in scoring.gaps:
            rows.append({
                "מדד":    g.label,
                "יעד":    _fmt(g.target),
                "נוכחי":  _fmt(g.current),
                "פער":    g.gap_str(g.gap_cur),
                "מוצע":   _fmt(g.proposed) if not math.isnan(g.proposed) else "—",
                "פער מוצע": g.gap_str(g.gap_prp) if not math.isnan(g.gap_prp) else "—",
                "שופר":   "✅" if g.improved else "",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _render_diagnostics(sess: "OptimizationSession", cur_snap, prp_snap) -> None:
    """Debug / diagnostics expander."""
    with st.expander("🔍 אבחון — הגדרת אופטימיזציה", expanded=False):
        target  = sess.target_mix
        constr  = sess.constraints
        defined = target.defined() if target else {}
        recs    = sess.recommendations

        st.caption(
            f"**סטטוס session:** {sess.status}  \n"
            f"**מוכן לחישוב:** {'✅' if sess.is_ready() else '⚠️ חסרים נתונים'}  \n"
            f"**יעדים שהוגדרו ({len(defined)}):** "
            + (", ".join(f"{k}={v:.1f}%" for k, v in defined.items()) if defined else "אין") + "  \n"
            f"**אילוצים:** {constr.summary() if constr else '—'}  \n"
            f"**Snapshot נוכחי:** {'✅' if cur_snap and not math.isnan(cur_snap.total_value) else '❌'}  \n"
            f"**Snapshot מוצע:** {'✅' if prp_snap and not math.isnan(prp_snap.total_value) else '—'}  \n"
            f"**שדות זמינים:** {', '.join(cur_snap.available_fields) if cur_snap else '—'}  \n"
            f"**שדות חסרים:** {', '.join(cur_snap.missing_fields) if cur_snap else '—'}  \n"
            f"**מנוע חיפוש:** {recs.status if recs else 'טרם הורץ'} "
            + (f"({recs.n_searched:,} מוצרים נסרקו)" if recs and recs.n_searched else "")
        )
        if sess.diagnostics:
            st.markdown("**הודעות מערכת:**")
            for d in sess.diagnostics:
                st.caption(f"• {d}")


def _render_optimizer_results(sess: "OptimizationSession") -> None:
    """Display greedy optimizer output — v2."""
    opt = sess.scores.get("opt_result")
    if opt is None:
        return

    st.markdown("##### ⚙️ תוצאות אופטימיזציה אוטומטית")

    if opt.status == "no_actions":
        st.info("אין פעולות ממתינות לאופטימיזציה. הוסף פעולות בסעיף תכנון שינוי תיק.")
        return
    if opt.status in ("no_improvement", "no_candidates"):
        st.warning("לא נמצאה הצעה משופרת תחת האילוצים שנבחרו.")
        if opt.stopping_reason:
            st.caption(f"סיבה: {opt.stopping_reason}")
        return
    if opt.status == "error":
        for n in opt.notes:
            st.error(n)
        return

    # ── Summary row ───────────────────────────────────────────────────────
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("פעולות שנבחרו", len(opt.actions))
    s2.metric("שינויי גוף",    opt.n_cross_manager)
    s3.metric("מרחק לפני",    _fmt(opt.dist_before, suffix="", dec=2))
    s4.metric("מרחק אחרי",    _fmt(opt.dist_after,  suffix="", dec=2),
              delta=f"{opt.dist_after - opt.dist_before:+.2f}"
              if opt.improved else None)

    partial = any(
        a.get("target_universe", "ללא שינוי") != "ללא שינוי"
        and a.get("status") not in ("selected", "selected_by_optimizer")
        for a in st.session_state.get("planning_actions", [])
    )
    if partial:
        st.caption("⚠️ חלק מהפעולות עדיין ממתינות — ההצעה חלקית")
    st.caption("ℹ️ ההצעה מבוססת על אילוצים ונתונים זמינים")

    # ── A. "למה נבחרו" table ──────────────────────────────────────────────
    if opt.actions:
        st.markdown("**📋 למה נבחרו הפעולות האלה**")
        why_rows = []
        for a in opt.actions:
            bd = a.score_breakdown
            why_rows.append({
                "מוצר מקורי":     a.original_product,
                "חלופה נבחרת":    a.candidate.fund,
                "סיבה עיקרית":    a.optimization_reason,
                "שינוי מנהל":     "כן" if a.candidate.cross_manager else "לא",
                "ציון":           _fmt(a.score, suffix="", dec=3),
                "מרחק": f"{_fmt(a.dist_before, suffix='', dec=2)}→{_fmt(a.dist_after, suffix='', dec=2)}",
            })
        st.dataframe(pd.DataFrame(why_rows), use_container_width=True, hide_index=True)

    # ── B. "חלופות מובילות" per action ───────────────────────────────────
    if opt.actions:
        st.markdown("**🔍 חלופות מובילות שנבחנו**")
        for a in opt.actions:
            shortlist = a.top_candidates
            if not shortlist:
                continue
            with st.expander(
                f"{a.original_product} → {a.candidate.fund} (#{a.iteration_index + 1})",
                expanded=False,
            ):
                rows = []
                for i, rc in enumerate(shortlist):
                    bd = rc.breakdown
                    rows.append({
                        "#":              i + 1,
                        "מנהל":          rc.candidate.manager,
                        "מוצר":          rc.candidate.fund,
                        "מניות %":       _fmt(rc.candidate.equity),
                        'חו"ל %':        _fmt(rc.candidate.foreign),
                        "שארפ":          _fmt(rc.candidate.sharpe, suffix="", dec=2),
                        "ציון":          _fmt(bd.total, suffix="", dec=3),
                        "Target fit":    _fmt(bd.target_fit, suffix="", dec=3),
                        "שינוי גוף":     "כן" if rc.candidate.cross_manager else "לא",
                    })
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
                if a.score_breakdown and a.score_breakdown.top_improved_metrics:
                    metric_heb = {
                        "equity": "מניות", "foreign": 'חו"ל',
                        "fx": 'מט"ח', "illiquid": "לא סחיר",
                    }
                    improved = [metric_heb.get(m, m)
                                for m in a.score_breakdown.top_improved_metrics]
                    st.caption(f"📈 מדדים שהשתפרו: {', '.join(improved)}")

    # ── C. Notes ──────────────────────────────────────────────────────────
    for n in opt.notes:
        st.caption(n)

    # ── D. Debug expander ─────────────────────────────────────────────────
    with st.expander("🔍 אבחון ריצת אופטימיזציה", expanded=False):
        st.caption(
            f"**פעולות ממתינות שנבדקו:** {len(opt.n_candidates_per_action)}  \n"
            f"**פעולות שדולגו:** {len(opt.skipped_uids)}  \n"
            f"**איטרציות שבוצעו:** {opt.n_iterations}  \n"
            f"**סיבת עצירה:** {opt.stopping_reason or '—'}  \n"
            f"**מרחק יעד לפני:** {_fmt(opt.dist_before, suffix='', dec=3)}  \n"
            f"**מרחק יעד אחרי:** {_fmt(opt.dist_after, suffix='', dec=3)}  \n"
            f"**מצב:** {opt.status}"
        )
        for tr in opt.iteration_trace:
            it     = tr["iteration"]
            winner = tr.get("winner_uid", "—")
            wfund  = tr.get("winner_fund", "—")
            wscore = tr.get("winner_score")
            margin = tr.get("win_margin")
            winner_line = (
                f"  → **זכה:** uid={winner} ({wfund}), "
                f"ציון={wscore:.4f}" if wscore is not None else f"  → **זכה:** uid={winner}"
            )
            if margin is not None and margin > 0:
                winner_line += f", פער מהבא: {margin:.4f}"
            st.caption(f"**איטרציה {it}:** {winner_line}")
            for ae in tr.get("actions_evaluated", []):
                sc    = ae.get("best_score")
                fund  = ae.get("best_fund", "")
                cands = ae.get("candidates", 0)
                pot   = ae.get("potential", 0)
                is_winner = ae.get("uid") == tr.get("winner_uid")
                mark = " ← נבחר" if is_winner else ""
                line = (f"  uid={ae['uid']}: {cands} מועמדים, ציון={sc:.4f}{mark}"
                        if sc is not None else f"  uid={ae['uid']}: 0 מועמדים")
                if fund:
                    line += f", מוביל={fund}"
                if pot:
                    line += f", פוטנציאל={pot:.3f}"
                st.caption(line)


def _render_recommendations_panel(
    sess: "OptimizationSession",
    holdings_raw: list,
    planning_actions: list,
) -> None:
    """Display candidate recommendations and allow accepting them."""
    from planning_optimization.models import RecommendationSet

    recs: RecommendationSet | None = sess.recommendations
    if recs is None or recs.status in ("pending", "empty"):
        return

    if recs.status == "error":
        for note in recs.engine_notes:
            st.warning(note)
        return

    st.markdown("##### 💡 המלצות חלופות")

    if recs.engine_notes:
        for note in recs.engine_notes:
            st.caption(note)

    if not recs.actions:
        st.info("לא נמצאו פעולות ממתינות.")
        return

    for action_rec in recs.actions:
        uid   = action_rec.uid
        orig  = action_rec.original_product
        uni   = action_rec.target_universe
        cands = action_rec.candidates

        st.markdown(f"**{orig}** → `{uni}`")

        if not cands:
            st.caption("לא נמצאו חלופות מתאימות")
            st.markdown("---")
            continue

        # Build display table
        rows = []
        for i, c in enumerate(cands):
            rows.append({
                "#":          i + 1,
                "מנהל":       c.manager,
                "מוצר":       c.fund,
                "מסלול":      c.track,
                "מניות %":    _fmt(c.equity),
                'חו"ל %':     _fmt(c.foreign),
                'מט"ח %':     _fmt(c.fx),
                "לא סחיר %":  _fmt(c.illiquid),
                "שארפ":       _fmt(c.sharpe, suffix="", dec=2),
                "שירות":      _fmt(c.service, suffix="", dec=1),
                "ציון פער":   _fmt(c.gap_score, suffix="", dec=2),
                "מנהל שונה":  "כן" if c.cross_manager else "לא",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

        # Radio to choose + accept button
        labels = [
            f"#{i+1} {c.manager} | {c.fund} | {c.track}"
            for i, c in enumerate(cands)
        ]
        chosen = st.radio(
            "בחר חלופה:", options=range(len(labels)),
            format_func=lambda i: labels[i],
            key=f"opt_radio_{uid}", index=0,
            horizontal=False,
        )

        if st.button(f"✅ קבל המלצה #{chosen + 1}", key=f"opt_accept_{uid}", type="primary"):
            c = cands[chosen]
            # Update planning_actions in session_state
            actions = st.session_state.get("planning_actions", [])
            for a in actions:
                if a.get("uid") == uid:
                    a["status"] = "selected"
                    a["selected_candidate"] = {
                        "fund":          c.fund,
                        "manager":       c.manager,
                        "track":         c.track,
                        "stocks":        c.equity,
                        "foreign":       c.foreign,
                        "fx":            c.fx,
                        "illiquid":      c.illiquid,
                        "sharpe":        c.sharpe,
                        "service":       c.service,
                        "cross_manager": c.cross_manager,
                        "selection_mode": "אופטימיזציה",
                    }
                    break
            st.session_state["planning_actions"] = actions
            # Rebuild proposed portfolio
            from planning_optimization.snapshot_builder import build_proposed_snapshot as _bps
            st.session_state["planning_proposed_portfolio"] = {
                "current_totals": {},
                "proposed_totals": {},
                "n_replaced": sum(1 for a in actions if a.get("status") == "selected"),
                "total_value": sum(float(h.get("amount", 0) or 0) for h in holdings_raw),
            }
            sess.add_diagnostic(f"התקבלה המלצה: {c.fund}")
            _save_session(sess)
            st.success(f"✅ התקבלה: {c.fund}")
            st.rerun()

        st.markdown("---")


# ── Main entry point ──────────────────────────────────────────────────────────

def render_optimization_setup(
    holdings_raw: list,
    client_name: str = "",
    df_long: "pd.DataFrame | None" = None,
) -> None:
    """
    Main UI entry point. Called once from client_portfolio/ui.py.
    Shows only when holdings exist.
    """
    if not holdings_raw:
        return

    st.markdown("---")
    with st.expander("⚙️ אופטימיזציית תיק — הגדרת יעד ואילוצים", expanded=False):

        sess = _get_session()
        sess.clear_diagnostics()

        # ── Build snapshots from live data ────────────────────────────────
        cur_snap = build_current_snapshot(holdings_raw)

        planning_actions = st.session_state.get("planning_actions", [])
        has_selected = any(a.get("status") == "selected" for a in planning_actions)
        prp_snap = build_proposed_snapshot(holdings_raw, planning_actions) \
            if has_selected else None

        # ── Target mix panel ──────────────────────────────────────────────
        new_target = _render_target_mix_panel(sess)

        st.markdown("---")

        # ── Constraints panel ─────────────────────────────────────────────
        new_constraints = _render_constraints_panel(sess)

        st.markdown("---")

        # ── Snapshot display ──────────────────────────────────────────────
        _render_snapshot_panel(cur_snap, prp_snap)

        st.markdown("---")

        # ── Action buttons row ────────────────────────────────────────────
        btn_col1, btn_col2, btn_col3 = st.columns([1, 1, 1])
        with btn_col1:
            compute_clicked = st.button(
                "🔢 חשב פערים",
                key="opt_compute_btn",
                type="secondary",
                use_container_width=True,
                help="חשב פערים בין מצב נוכחי ליעד",
            )
        with btn_col2:
            search_clicked = st.button(
                "🔍 הרץ חיפוש חלופות",
                key="opt_search_btn",
                type="secondary",
                use_container_width=True,
                help="חפש מוצרים מתאימים — מציג רשימת מועמדים",
                disabled=(df_long is None or df_long.empty),
            )
        with btn_col3:
            optimize_clicked = st.button(
                "⚙️ הצע לי תיק אופטימלי ✦",
                key="opt_auto_btn",
                type="primary",
                use_container_width=True,
                help="הרץ מנוע greedy אוטומטי ובחר את ההחלפות הטובות ביותר",
                disabled=(df_long is None or df_long.empty),
            )

        # Always save latest target/constraints
        sess.target_mix  = new_target
        sess.constraints = new_constraints

        if compute_clicked:
            sess.current_snapshot  = cur_snap
            sess.proposed_snapshot = prp_snap
            if sess.is_ready():
                gap_result = score_gap(cur_snap, new_target, prp_snap)
                sess.scores["gap_result"] = gap_result
                sess.status = "scored"
                sess.add_diagnostic("פערים חושבו בהצלחה")
            else:
                sess.status = "idle"
                sess.add_diagnostic("הגדר לפחות יעד אחד")
            _save_session(sess)
            st.rerun()

        if search_clicked and df_long is not None and not df_long.empty:
            from planning_optimization.candidate_engine import run_candidate_search
            with st.spinner("🔍 מחפש חלופות מתאימות..."):
                recs = run_candidate_search(
                    holdings_raw    = holdings_raw,
                    planning_actions= planning_actions,
                    target_mix      = new_target,
                    constraints     = new_constraints,
                    df_long         = df_long,
                    max_per_action  = 10,
                )
            sess.recommendations = recs
            sess.status = "scored"
            if sess.is_ready():
                sess.scores["gap_result"] = score_gap(cur_snap, new_target, prp_snap)
            sess.add_diagnostic(f"חיפוש הסתיים: {recs.status} — {', '.join(recs.engine_notes)}")
            _save_session(sess)
            st.rerun()

        if optimize_clicked and df_long is not None and not df_long.empty:
            from planning_optimization.optimizer import (
                run_greedy_optimization, apply_optimizer_result,
            )
            max_steps = new_constraints.max_replacements or None
            with st.spinner("⚙️ מריץ אופטימיזציה אוטומטית..."):
                opt_result = run_greedy_optimization(
                    holdings_raw     = holdings_raw,
                    planning_actions = planning_actions,
                    target_mix       = new_target,
                    constraints      = new_constraints,
                    df_long          = df_long,
                    max_actions      = max_steps,
                )
            sess.scores["opt_result"] = opt_result
            if opt_result.actions:
                updated_actions, proposed = apply_optimizer_result(
                    opt_result, planning_actions, holdings_raw
                )
                st.session_state["planning_actions"]              = updated_actions
                st.session_state["planning_proposed_portfolio"]   = proposed
                sess.add_diagnostic(
                    f"אופטימיזציה: {len(opt_result.actions)} פעולות, "
                    f"מרחק {opt_result.dist_before:.2f}→{opt_result.dist_after:.2f}"
                )
            else:
                sess.add_diagnostic("אופטימיזציה: לא נמצאה הצעה משופרת")
            sess.status = "scored"
            _save_session(sess)
            st.rerun()

        _save_session(sess)

        # ── Scoring output ────────────────────────────────────────────────
        _render_scoring_panel(sess)

        st.markdown("---")

        # ── Optimizer results (auto) ──────────────────────────────────────
        _render_optimizer_results(sess)

        st.markdown("---")

        # ── Manual recommendations (search) ──────────────────────────────
        _render_recommendations_panel(sess, holdings_raw, planning_actions)

        # ── Diagnostics ───────────────────────────────────────────────────
        _render_diagnostics(sess, cur_snap, prp_snap)
