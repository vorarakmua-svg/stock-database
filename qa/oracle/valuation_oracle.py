"""Independent valuation oracle for the QA loop (qa/LOOP_PROMPT.md §7).

Re-implements the five valuation models from the specs
(docs/superpowers/specs/2026-07-13-valuation-layer-design.md) and checks the stored
`valuations` rows. It reads SQLite only and must never import `src` — agreeing with the
code under test is only meaningful if the oracle can't share its bugs.

Level 1 ("formula"): recompute value_bear/base/bull from the inputs each row recorded in its
`assumptions` JSON. Where the spec is ambiguous, every reading is tried and the one that
matches is reported, so an ambiguity shows up as a note rather than a false alarm.

Level 2 ("inputs"): re-derive the inputs from the raw tables per the spec (≤10-FY CAGR windows,
median 3-yr FCF, CAPM discount, TTM dividends, reported diluted EPS on today's split basis via
declared split ratios, FY-end prices) and value each model with them. Where the spec is silent, the
code's documented rule stands in: the years before a share-count seam beyond 50x that neither a stored
split nor the count EPS implies explains are dropped (`unit_seam`, BUG-308, Q19). Rows whose spec inputs are
undefined are listed, never skipped silently.
Known limitation: per-share history around reverse splits, spin-offs and stock dividends (GE, WDC,
SCCO) is not modelled, so those need adjudication.

Basis (BUG-109): level 2's split rules for Yahoo's series (`bars_to_price_basis`, `dividend_onto`) are the code's
own, reading the same `split_events`, so they can't see a split the database never stored. `check_basis` measures
them against Yahoo's snapshot instead: the stored bar on the price's day against the price, and the latest regular
payment a year against the snapshot's dividend rate (constants BAR_TOL, BAR_TOL_APART, RATE_BAND, PRICE_MOVE).

Usage: python qa/oracle/valuation_oracle.py --db PATH [TICKERS...] [--tol 0.005] [--level 1|2|both|basis|all]
Exit code 1 if any applicable value disagrees with every reading beyond the tolerance, or a basis gate fails.
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import sqlite3
import sys
from typing import Dict, List, Optional, Tuple

ERP = 0.045
TERMINAL = 0.025
DISCOUNT_CLAMP = (0.08, 0.14)
SPREAD_G, SPREAD_R = 0.03, 0.01
MAX_FY_ROWS = 10  # the fiscal years a valuation reads
UNIT_SEAM_RATIO = 50.0  # a share-count seam beyond this is a unit break, unless explained (BUG-308, Q19)
SEAM_TOLERANCE = 1.25  # how near a stored split, or the count EPS implies, must come to such a seam (Q19)
# BUG-109's basis gates (`check_basis`), from the user's copy of 2026-11-20 (502 tickers). The bar on the price's day
# from the price's own run: within 0.18% on all 501 (the quote and the chart are seconds apart intraday). A bar of
# another day or run (KVUE's bars end 2026-10-30): the price moved since. The latest regular payment a year over
# Yahoo's rate: 0.75-1.10 on 398 of 400 payers; IBKR 0.587 (a raise) and AES 2.82 (a cut) are rates declared since
# an earlier snapshot. A split missing between the payments' served day and the price's reads its ratio times that
# spread: 2:1 gives 1.66-2.0 or 0.42-0.5, 3:2 1.25-1.5 or 0.55-0.67 (a 3:2 beside a pending raise can hide).
BAR_TOL = 0.005
BAR_TOL_APART = 0.20
RATE_BAND = (0.7, 1.4)
PRICE_MOVE = 1.25  # an earlier snapshot whose rate explains a ratio outside RATE_BAND: its price within this

Triple = Tuple[Optional[float], Optional[float], Optional[float]]


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# ---------------------------------------------------------------- model formulas (spec)
def dcf_per_share(fcf: float, g: float, r: float, shares: float, terminal: float = TERMINAL) -> float:
    """Years 1–5 at g, years 6–10 linear fade to terminal, Gordon terminal value at year 10."""
    pv, cash = 0.0, fcf
    for t in range(1, 11):
        gt = g if t <= 5 else g + (terminal - g) * (t - 5) / 5
        cash *= 1 + gt
        pv += cash / (1 + r) ** t
    pv += cash * (1 + terminal) / (r - terminal) / (1 + r) ** 10
    return pv / shares


def ddm_per_share(d0: float, g: float, r: float, terminal: float = TERMINAL) -> float:
    """5 years at g, then a Gordon terminal value at 2.5%."""
    pv, d = 0.0, d0
    for t in range(1, 6):
        d *= 1 + g
        pv += d / (1 + r) ** t
    return pv + d * (1 + terminal) / (r - terminal) / (1 + r) ** 5


def scenarios(g: float, r: float, cap: float, reclamp_r: bool) -> List[Tuple[float, float]]:
    """(growth, discount) for bear, base, bull: growth ±3pp (floor 0, cap), discount ±1pp."""
    rb, ru = r + SPREAD_R, r - SPREAD_R
    if reclamp_r:
        rb, ru = clamp(rb, *DISCOUNT_CLAMP), clamp(ru, *DISCOUNT_CLAMP)
    return [(max(g - SPREAD_G, 0.0), rb), (g, r), (min(g + SPREAD_G, cap), ru)]


def level1_candidates(model: str, a: Dict) -> Dict[str, Triple]:
    """Every spec reading of a model's bear/base/bull, computed from its stored assumptions."""
    out: Dict[str, Triple] = {}
    if model in ("dcf", "ddm"):
        g, r, cap = a["growth_base"], a["discount_base"], a["growth_cap"]
        for reclamp in (False, True):
            trio = scenarios(g, r, cap, reclamp)
            if model == "dcf":
                vals = [dcf_per_share(a["fcf_basis"], gi, ri, a["shares_outstanding"], a["terminal_growth"])
                        for gi, ri in trio]
            else:
                vals = [ddm_per_share(a["ttm_dps"], gi, ri, a["terminal_growth"]) for gi, ri in trio]
            out["scenario discount re-clamped" if reclamp else "scenario discount unclamped"] = tuple(vals)
    elif model == "graham":
        m, b = a["multiplier"], a["bvps"]
        # A stored bear EPS of None is a loss year in the window (BUG-007): no Graham number for it.
        out["spec"] = tuple(math.sqrt(m * a[k] * b) if a[k] is not None and a[k] > 0 and b > 0 else None
                            for k in ("eps_bear", "eps_base", "eps_bull"))
    elif model == "lynch":
        g, cap, lo, hi, eps = a["growth_base"], a["growth_cap"], a["fair_pe_floor"], a["fair_pe_cap"], a["eps_base"]
        trio = [max(g - SPREAD_G, 0.0), g, min(g + SPREAD_G, cap)]
        out["spec"] = tuple(clamp(gi * 100, lo, hi) * eps for gi in trio)
    elif model == "multiples":
        basis = a["latest_basis"]
        out["spec"] = (a["band_low"] * basis, a["band_median"] * basis, a["band_high"] * basis)
    return out


def rel(a: Optional[float], b: Optional[float]) -> float:
    if a is None or b is None:
        return 0.0 if a is None and b is None else math.inf
    return abs(a - b) / max(abs(b), 1e-12)


def check_level1(db: sqlite3.Connection, tickers: List[str], tol: float) -> int:
    where = f"and ticker in ({','.join('?' * len(tickers))})" if tickers else ""
    rows = db.execute("select ticker, model, value_bear, value_base, value_bull, assumptions from valuations "
                      f"where applicable = 1 and model != 'owner_earnings' {where} order by ticker, model",
                      tickers).fetchall()
    bad, readings = 0, {}
    for ticker, model, *stored, assumptions in rows:
        cands = level1_candidates(model, json.loads(assumptions))
        best = min(cands.items(), key=lambda kv: max(rel(o, s) for o, s in zip(kv[1], stored)))
        worst = max(rel(o, s) for o, s in zip(best[1], stored))
        readings.setdefault(model, {}).setdefault(best[0], 0)
        readings[model][best[0]] += 1
        if worst > tol:
            bad += 1
            print(f"MISMATCH {ticker:6} {model:9} stored={[round(v, 4) if v else v for v in stored]} "
                  f"oracle({best[0]})={[round(v, 4) if v else v for v in best[1]]} worst diff {worst:.2%}")
    print(f"level 1: {len(rows)} applicable rows checked, {bad} beyond {tol:.1%}")
    for model, counts in sorted(readings.items()):
        print(f"  {model:9} matched by: {counts}")
    return bad


# ---------------------------------------------------------------- Level 2: inputs from raw tables
# Level 2 re-derives each model's inputs from the raw tables, per the spec, then values the model
# with them. Per-share history uses the *declared* split ratios in split_events: a fiscal year's
# share count is moved to today's basis only if it is still on a pre-split basis (it may already
# be restated, depending on which filing the value came from), judged by which candidate is
# closer to the latest share count in log space.


def cagr(window: List[Tuple[int, float]]) -> Optional[float]:
    """Compound growth from the first to the last (fiscal year, value) over their fiscal-year span (None if
    undefined), so a year without a value neither stretches nor shrinks the rate."""
    if len(window) < 2 or window[0][1] <= 0 or window[-1][1] <= 0:
        return None
    return (window[-1][1] / window[0][1]) ** (1 / (window[-1][0] - window[0][0])) - 1


def growth_cagr(window: List[Tuple[int, float]]) -> Optional[float]:
    """Q5 (decided 2026-11-02, option c): the window's CAGR, else the CAGR from its first positive value when at
    least 4 fiscal years remain from it; None when neither is measurable."""
    g = cagr(window)
    if g is not None:
        return g
    k = next((i for i, (_fy, v) in enumerate(window) if v is not None and v > 0), None)
    if k is None or len(window) - k < 4:
        return None
    return cagr(window[k:])


def simple_ratio(ratio: float) -> bool:
    """A share split's ratio is a simple fraction (2:1, 3:2, 9:4, 1:8, 10:1); Yahoo's spin-off and merger price
    factors aren't. On the real-data copy all 430 simple factors of 3:2 or more are splits."""
    return any(abs(r * d - round(r * d)) < 1e-9 * max(1.0, r * d) for r in (ratio, 1 / ratio) for d in (1, 2, 3, 4))


def quartile(xs: List[float], p: float) -> float:
    """The inclusive p-quantile: linear between the sorted values, at position (n - 1) x p."""
    s = sorted(xs)
    pos = (len(s) - 1) * p
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def median(xs: List[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def seam_explained(ratio: float, older: Tuple, newer: Tuple, splits: List[Tuple] = (),
                   to_common: Optional[Dict[int, float]] = None, counted: bool = True) -> bool:
    """Whether a share-count seam of *ratio* beyond UNIT_SEAM_RATIO between two financials_annual rows is a split
    (Q19, decided): a stored split, or a run of consecutive ones, dated after the older year's end and within
    SEAM_TOLERANCE of the seam; else the count each year's EPS divides (net income to common where the year has it,
    else net income, over diluted EPS; every figure known) moved with it within SEAM_TOLERANCE. A count filed in
    thousands one year and in units the next leaves EPS alone. The implied count explains only where the seam's
    counts aren't both net income / EPS (*counted*): it would be the seam compared with itself (BUG-377)."""
    later = sorted((str(d)[:10], r) for d, r in splits if r and r > 0 and older[1] and str(d)[:10] > str(older[1])[:10])
    for start in range(len(later)):
        run = 1.0
        for _, r in later[start:]:
            run *= r
            if abs(math.log(ratio / run)) <= math.log(SEAM_TOLERANCE):
                return True

    def implied(row: Tuple) -> Optional[float]:
        income = (to_common or {}).get(row[0])
        income = row[2] if income is None else income
        return income / row[6] if income and row[6] else None

    a, b = implied(older), implied(newer)
    return bool(counted and a and b and b / a > 0 and abs(math.log(b / a / ratio)) <= math.log(SEAM_TOLERANCE))


def unit_seam(rows: List[Tuple], splits: List[Tuple] = (), to_common: Optional[Dict[int, float]] = None
              ) -> Optional[int]:
    """The fiscal year before the newest share-count seam beyond UNIT_SEAM_RATIO among *rows* (financials_annual
    rows, oldest first) that nothing explains (`seam_explained`), or None.

    The code's documented rule (`inputs._normalize_splits`; the spec is silent): such a seam is a unit or scale break
    unless a stored split or the count EPS implies explains it (Q19: EXE's 1:200 FY2017-18 seam is its 2020 reverse
    split, which its figures to common show), and every year before an unexplained one is dropped, for every model,
    FCF totals included (BUG-308). Each year's count is the one its EPS divides by: diluted weighted shares, else net
    income / EPS, else the period-end count. Only neighbouring rows that both have one are compared, as the code
    compares them. A stored split may explain more than one seam here (the code spends each once). Where both rows'
    counts are net income / EPS, the count EPS implies is the seam itself and explains nothing (BUG-377)."""
    counts = [r[5] or (r[2] / r[6] if r[2] is not None and r[6] else None) or r[4] for r in rows]
    from_eps = [not r[5] and bool(r[2] / r[6] if r[2] is not None and r[6] else None) for r in rows]
    for i in range(len(rows) - 2, -1, -1):
        older, newer = counts[i], counts[i + 1]
        if older and newer and older > 0 and newer > 0 and not 1 / UNIT_SEAM_RATIO <= newer / older <= UNIT_SEAM_RATIO:
            if not seam_explained(newer / older, rows[i], rows[i + 1], splits, to_common,
                                  not (from_eps[i] and from_eps[i + 1])):
                return rows[i][0]
    return None


def ads_ratio(ratio: float) -> Optional[float]:
    """The ADS ratio a filed-to-market share-count ratio shows, or None when it can't be read (BUG-065, BUG-076).

    A ratio in [0.8, 1.25] is a 1:1 listing: buybacks and issuance drift a filed count that far from today's. Any
    other is a whole number n >= 2 of shares per ADS (or of ADSs per share) within 5% and a quarter of a share, so a
    drifted 8-share ADS doesn't read as 9. This is a threshold, and the code shares it: probed on the real copy, where
    no company has an ADS, the period-end count drifts a median 1.0% from market cap / price (15 of 124 beyond 5%);
    for an n-share ADS it would misread 1-8 of the 124 and leave 2-23 unreadable (`iter57-bug076-probe.txt`)."""
    if 0.8 <= ratio <= 1.25:
        return 1.0
    for candidate, per_ads in ((ratio, True), (1 / ratio, False)):
        n = round(candidate)
        if n >= 2 and abs(candidate - n) <= min(0.05 * n, 0.25):
            return float(n) if per_ads else 1 / n
    return None


def filed_splits(vintages: List[Tuple], splits: List[Tuple]) -> List[Tuple[str, float]]:
    """Yahoo's split history *splits* with the share splits the filings themselves record put in (BUG-262), this
    oracle's own reading of *vintages*: every 10-K's view of each fiscal year as (fiscal_year, filed day, diluted
    weighted count, diluted EPS, net income).

    A filing restates the years it reports for a split made before it, so one year's count (the diluted weighted
    count, else net income / EPS) in two consecutive vintages moving by a share split's ratio (a simple ratio of 3:2
    or more, or 2:3 or less, within 1%), with the year's EPS moving the other way by at least half of it (log terms)
    and its net income keeping its sign and moving by less than half of it, is a split made between the two filings.
    Unless Yahoo declares one there (a simple ratio, or run of consecutive ones, dated after the earlier filing and at
    most 92 days after the later, within 1.25x), it is added: on the day of Yahoo's factor that isn't a simple ratio
    between those dates and nearest it, which is then the split times a spin-off's price factor (DD's 0.4725 = 1/3 x
    1.4175 for Corteva), else on the later filing's day (EXE's 1:200). A reverse merger restates the year's net income
    too (KDP's FY2017), and a unit change leaves EPS alone."""
    from datetime import date as _date
    from datetime import timedelta as _days

    def simple(x: float) -> bool:
        return any(abs(v * d - round(v * d)) < 1e-9 * max(1.0, v * d) for v in (x, 1 / x) for d in (1, 2, 3, 4))

    events = [(str(d)[:10], r) for d, r in splits]
    views: Dict[int, List[Tuple[str, str, float, float, Optional[float]]]] = {}
    for fy, filed, wd, eps, ni in sorted((v for v in vintages if v[0] is not None and v[1]),
                                         key=lambda v: (v[0], str(v[1])[:10])):
        if wd and wd > 0 and eps:
            views.setdefault(fy, []).append((str(filed)[:10], "wd", wd, eps, ni))
        elif ni is not None and eps and ni / eps > 0:
            views.setdefault(fy, []).append((str(filed)[:10], "ni/eps", ni / eps, eps, ni))
    found: List[Tuple[str, str, float]] = []
    for seq in views.values():
        for (d0, k0, c0, e0, n0), (d1, k1, c1, e1, n1) in zip(seq, seq[1:]):
            if k0 != k1 or d0 == d1:
                continue
            r = c1 / c0
            big = max(r, 1 / r)
            nearest = min((round(big * den) / den for den in (1, 2, 3, 4) if round(big * den) > den),
                          key=lambda v: abs(math.log(big / v)), default=1.0)
            if abs(math.log(big / nearest)) > math.log(1.01) or nearest < 1.5:
                continue
            split = nearest if r > 1 else 1 / nearest
            if not (e0 and e1 and e0 * e1 > 0 and -math.log(e1 / e0) * (1 if r > 1 else -1) >= 0.5 * math.log(big)):
                continue
            if n0 and n1 and (n0 * n1 < 0 or abs(math.log(n1 / n0)) >= 0.5 * math.log(big)):
                continue
            last = (_date.fromisoformat(d1) + _days(days=92)).isoformat()
            declared = sorted((d, x) for d, x in events if x and x > 0 and simple(x) and d0 < d <= last)
            if any(abs(math.log(r / math.prod(x for _, x in declared[a:b + 1]))) <= math.log(1.25)
                   for a in range(len(declared)) for b in range(a, len(declared))):
                continue
            if not any(s == split and abs((_date.fromisoformat(d1) - _date.fromisoformat(w)).days) <= 366
                       for _, w, s in found):
                found.append((d0, d1, split))
    for d0, d1, split in found:
        last = (_date.fromisoformat(d1) + _days(days=92)).isoformat()
        mixed = [i for i, (d, x) in enumerate(events) if x and x > 0 and not simple(x) and d0 < d <= last]
        if mixed:
            i = min(mixed, key=lambda j: abs(math.log(events[j][1] / split)))
            day, factor = events.pop(i)
            events += [(day, split)] + ([(day, factor / split)] if abs(factor / split - 1) > 1e-9 else [])
        else:
            events.append((d1, split))
    return sorted(events)


def with_filed_splits(db: sqlite3.Connection, ticker: str, splits: List[Tuple]) -> List[Tuple[str, float]]:
    """*ticker*'s split history with the splits its filings record put in (`filed_splits`), from the vintages."""
    try:
        rows = db.execute("select fiscal_year, substr(filed_date,1,10), weighted_avg_shares_diluted, eps_diluted, "
                          "net_income from financials_annual_vintages where ticker=? and fiscal_year is not null "
                          "and filed_date is not null", (ticker,)).fetchall()
    except sqlite3.OperationalError:  # a database from before vintages were kept
        return [(str(d)[:10], r) for d, r in splits]
    return filed_splits(rows, splits)


def with_filing_splits(db: sqlite3.Connection, ticker: str, events: List[Tuple]) -> List[Tuple[str, float]]:
    """*events* (a split history, (day, ratio)) with each share split *ticker*'s 10-Qs and 10-Ks restated (the stored
    ``filing_splits``: last filing on the old basis, first on the new, ratio) taken out of the Yahoo factor that holds
    it (BUG-184: HON's 1:2 of 2026-06-29 inside Yahoo's 0.9535). The splits are the parser's reading, stored; the
    window (after the old-basis filing, up to 92 days after the new-basis one), the guard (no simple ratio in it
    already) and the nearest factor are the code's heuristic, taken as it is (probed on the real data first:
    qa/evidence/bug184v-investigation.txt). A split with no such factor adds nothing."""
    from datetime import date as _date
    from datetime import timedelta as _days

    def simple(x: float) -> bool:
        return any(abs(v * d - round(v * d)) < 1e-9 * max(1.0, v * d) for v in (x, 1 / x) for d in (1, 2, 3, 4))

    out = [(str(d)[:10], r) for d, r in events]
    try:
        filed = db.execute("SELECT old_basis_filed, new_basis_filed, ratio FROM filing_splits WHERE ticker = ? "
                           "ORDER BY new_basis_filed, old_basis_filed", (ticker,)).fetchall()
    except sqlite3.OperationalError:  # a database from before the filings' splits were kept
        return sorted(out)
    for d0, d1, split in filed:
        if not split or split <= 0 or abs(split - 1) < 1e-9 or not simple(split):
            continue
        last = (_date.fromisoformat(str(d1)[:10]) + _days(days=92)).isoformat()
        inside = [i for i, (d, x) in enumerate(out) if x and x > 0 and abs(x - 1) > 1e-9 and str(d0)[:10] < d <= last]
        if not inside or any(simple(out[i][1]) for i in inside):
            continue
        i = min(inside, key=lambda j: abs(math.log(out[j][1] / split)))
        day, factor = out.pop(i)
        out += [(day, split), (day, factor / split)]
    return sorted(out)


class Inputs:
    """Raw-table lookups for one ticker."""

    def __init__(self, db: sqlite3.Connection, ticker: str):
        self.db, self.t = db, ticker
        snap = db.execute("select beta, risk_free_rate, shares_outstanding, current_price, market_cap, collected_at "
                          "from market_snapshots where ticker=? order by collected_at desc limit 1",
                          (ticker,)).fetchone() or (None,) * 6
        self.beta, self.rf, self.snap_shares, self.price, market_cap, collected_at = snap
        row = db.execute("select earnings_growth from analyst_snapshots where ticker=? order by collected_at desc "
                         "limit 1", (ticker,)).fetchone()
        self.analyst = row[0] if row else None
        self.splits = with_filing_splits(db, ticker, with_filed_splits(db, ticker, db.execute(
            "select date, ratio from split_events where ticker=? order by date", (ticker,)).fetchall()))
        self.annual = db.execute("select fiscal_year, period_end, net_income, total_equity, shares_outstanding, "
                                 "weighted_avg_shares_diluted, eps_diluted from financials_annual where ticker=? "
                                 "order by fiscal_year", (ticker,)).fetchall()
        # BUG-308: the years before a share-count seam beyond 50x are dropped, as the code drops them
        # (`inputs._normalize_splits`: a unit/scale break, its documented rule; the spec is silent), unless a
        # stored split or the count EPS implies explains it (Q19).
        try:
            to_common = dict(db.execute("select fiscal_year, net_income_to_common from financials_annual where "
                                        "ticker=? and net_income_to_common is not null", (ticker,)).fetchall())
        except sqlite3.OperationalError:  # a database from before the figure to common was kept
            to_common = {}
        self.truncated_at = unit_seam([r for r in self.annual if r[0] is not None][-MAX_FY_ROWS:], self.splits,
                                      to_common)
        if self.truncated_at is not None:
            self.annual = [r for r in self.annual if r[0] is not None and r[0] > self.truncated_at]
        row = db.execute("select filed_date, form from financials_annual where ticker=? and fiscal_year is not null "
                         "order by fiscal_year desc limit 1", (ticker,)).fetchone()
        self.last_filed = row[0] if row and row[0] else None
        self.last_form = row[1] if row and row[1] else ""
        # Per-share values are compared with the latest price (VAL-07's upside), so they sit on that price's
        # basis (VAL-03 "same share basis", VAL-09 "per-share consistency" across a split). A split dated after
        # both the latest filing and the price's day (a quote failed since; BUG-048) is in neither: no year moves
        # by it.
        # The filing each year's figures were last taken from, per field (the vintages, every filing's view of each
        # year): a share split restates the figures filed after it and no other (VAL-09's per-share consistency).
        self.filed_by_field: Dict[Tuple[int, str], str] = {}
        try:
            for fy, *dates in db.execute(
                    "select fiscal_year, max(case when weighted_avg_shares_diluted is not null then filed_date end), "
                    "max(case when eps_diluted is not null then filed_date end), "
                    "max(case when shares_outstanding is not null then filed_date end), "
                    "max(case when dividends_per_share is not null then filed_date end) "
                    "from financials_annual_vintages where ticker=? group by fiscal_year", (ticker,)):
                for field, filed in zip(("weighted_avg_shares_diluted", "eps_diluted", "shares_outstanding",
                                         "dividends_per_share"), dates):
                    if filed:
                        self.filed_by_field[(fy, field)] = filed
        except sqlite3.OperationalError:  # a database from before vintages were kept
            pass
        # The price's day on the exchange's calendar, where the splits are dated (BUG-079).
        self.priced_on = exchange_day(collected_at) if self.price is not None and collected_at else None
        # Yahoo's dividends and price bars come to the price's split basis from the day Yahoo served them, whatever
        # the SEC record holds (a company without SEC annual financials too; BUG-078): see bars_to_price_basis and
        # dividend_to_price_basis. A share split the latest filing restated after the price's day (BUG-060) is in
        # the filed figures but not in the price: years come to today's basis and go back by it.
        self.since_price = 1.0
        for date, ratio in self.splits:
            if ratio and self.priced_on and date[:10] > self.priced_on:
                if (self.last_filed and date[:10] <= self.last_filed[:10] and (ratio >= 1.5 or ratio <= 1 / 1.5)
                        and simple_ratio(ratio)):
                    self.since_price *= ratio
        # Per-share values divide by every share class (BUG-022). Yahoo's share count can cover one class of
        # several (GOOGL's class A: 5.87B of 12.23B), while market cap / price counts them all; and a count still
        # under 3/4 of the latest FY's diluted shares on today's basis is incomplete too (HON, whose market cap is
        # halved as well). Since Q7 every class and unit counts: market cap / price wherever it is more than 2%
        # above Yahoo's count (MRVL 2.5%, META 15%, BX 65%); the 2-5% tiebreaker on the FY count is gone. The FY
        # count is the diluted one, else the period-end one.
        latest_fy = next(((r[5] or r[4], r[1], self.filed_of(r[0], "weighted_avg_shares_diluted" if r[5]
                                                             else "shares_outstanding"))
                          for r in reversed(self.annual) if r[5] or r[4]), None)
        self.ads_ratio, self.ads_unreadable = 1.0, None
        fy_today = (self.to_current_basis(*latest_fy)
                    if (self.snap_shares or (market_cap and self.price)) and latest_fy else None)
        # A foreign issuer's filings count ordinary shares, while the price is per ADS and Yahoo counts
        # ADS-equivalents (TSM: 25.93B ordinary, 5.186B ADS; BUG-065), so per-share values sit on the ADS basis
        # (VAL-03's same share basis). The ratio is the latest FY's period-end count (else its diluted one), on
        # today's basis, over market cap / price: on the price's basis and over every class, where Yahoo's count can
        # be one class of several (GOOGL's 5.87B of 12.23B would read as an ADS of 2; BUG-076). One that can't be
        # read leaves the models on filed per-share figures or counts underivable.
        market_count = market_cap / self.price if market_cap and self.price else self.snap_shares
        if self.last_form[:4] in ("20-F", "40-F") and market_count and fy_today:
            last = next(r for r in reversed(self.annual) if r[5] or r[4])
            filed_count = (self.to_current_basis(last[4], last[1], self.filed_of(last[0], "shares_outstanding"))
                           if last[4] else fy_today)
            read = ads_ratio(filed_count / market_count)
            if read is None:
                self.ads_unreadable = filed_count / market_count
            else:
                self.ads_ratio = read
                fy_today /= read
        by_value = market_cap / self.price if market_cap and self.price else None
        # Q7 (decided 2026-11-02, option a): every class and unit counts, market cap / price whenever it is more
        # than 2% above Yahoo's count (within it, Yahoo's rounding); the 2-5% tiebreaker is gone. Without Yahoo's
        # count, market cap / price is the count (BUG-039).
        if by_value and (not self.snap_shares or by_value > 1.02 * self.snap_shares):
            self.snap_shares = by_value
        if self.snap_shares and fy_today and self.snap_shares < 0.75 * fy_today:
            self.snap_shares = fy_today

    def discount(self) -> Tuple[float, float]:
        raw = self.rf + (self.beta if self.beta is not None else 1.0) * ERP
        return raw, clamp(raw, *DISCOUNT_CLAMP)

    def growth(self, hist: Optional[float], cap: float) -> float:
        # Q2 (decided 2026-11-02): Yahoo's earningsGrowth is one quarter's year-over-year change, no forecast, so it
        # takes no part. Q5 (decided, option b behind c): with no measurable CAGR, a flat 0%.
        return clamp(hist, 0.0, cap) if hist is not None else 0.0

    def after_price(self, date: str) -> bool:
        """A split dated after both the latest filing and the latest price's day (BUG-048)."""
        return bool(self.priced_on and self.last_filed and date[:10] > max(self.priced_on, self.last_filed[:10]))

    def filed_of(self, fy: int, field: str) -> Optional[str]:
        """When the year's figure for *field* was last filed, if the vintages say."""
        return self.filed_by_field.get((fy, field))

    def to_current_basis(self, shares: Optional[float], period_end: str,
                         filed: Optional[str] = None) -> Optional[float]:
        """Shares in today's split basis (declared splits after period_end, only if not yet restated).
        *filed* is when the figure was last filed, if known. A factor that isn't a simple ratio is a spin-off's or a
        merger's price factor, which moves no share count and so no per-share figure (BUG-460: RTX's 1.589 of
        2020-04-03, Carrier's and Otis's; its later 10-Ks repeat FY2019's $6.41)."""
        if not shares:
            return None
        factor, unrestated = 1.0, 1.0
        for date, ratio in self.splits:
            if self.after_price(date):
                continue
            # Share splits are at least 3-for-2 (or a reverse down to 2-for-3). Smaller ratios in Yahoo's split
            # history are spin-off price factors or stock dividends (HON 0.9535, SPGI 1.057; lead L12),
            # which don't change the share count.
            if date > period_end and ratio and (ratio >= 1.5 or ratio <= 1 / 1.5) and simple_ratio(ratio):
                if filed:
                    # A filing restates its figures for every share split made before it, so the figure's own
                    # filing says whether this split is in it. Today's count can't: a stock-paid merger or an IPO
                    # moves it too (BUG-059).
                    if date[:10] > filed[:10]:
                        unrestated *= ratio
                    continue
                # A simple ratio dated after the latest filing is a share split no filing has restated yet
                # (KLAC's 10:1): it applies whatever today's count says, since that count can lag a split
                # (BUG-036).
                if self.last_filed and date[:10] > self.last_filed[:10]:
                    unrestated *= ratio
                else:
                    factor *= ratio
        # Today's basis is today's share count (the latest market snapshot: the basis the price is quoted on),
        # moved by a share split the filings restated since the price's day. The latest FY's count is still
        # pre-split when a split came after its filing (KLAC, BKNG; BUG-014), so it is only the fallback when there
        # is no snapshot.
        latest = (self.snap_shares * self.since_price if self.snap_shares else None) or next(
            (r[5] for r in reversed(self.annual) if r[5]), None)
        shares *= unrestated
        if factor != 1.0 and latest:
            shares = min((shares, shares * factor), key=lambda s: abs(math.log(s / latest)))
        return shares / self.since_price / self.ads_ratio

    def last_10_fys(self, series: List[Tuple[int, float]]) -> List[Tuple[int, float]]:
        """The spec's "<= 10-FY CAGR windows": the values of the last 10 fiscal years the filings cover. A year
        without a value leaves a gap; the window doesn't reach further back for it (SCCO has no EPS for FY2013-18,
        so 10 values went back to FY2010), nor before a unit seam (`unit_seam`)."""
        latest = self.annual[-1][0] if self.annual else None
        if latest is None:
            return []
        first = latest - 10 if self.truncated_at is None else max(latest - 10, self.truncated_at)
        return [(fy, v) for fy, v in series if first < fy <= latest]

    def eps_series(self) -> List[Tuple[int, float]]:
        """Reported diluted EPS (it nets out preferred dividends) moved to today's split basis;
        net income / shares only when EPS wasn't reported."""
        out = []
        for fy, pe, ni, _eq, so, wd, eps in self.annual:
            # No share count reported (e.g. GOOGL before FY2022): judge the basis from implied shares. With neither
            # EPS nor a diluted count, the spec's "EPS = net income / shares" takes the period-end count (DELL
            # FY2017-19, when it reported EPS only per tracking-stock class).
            basis_shares = wd or (ni / eps if ni and eps else None) or so
            field = ("weighted_avg_shares_diluted" if wd else "eps_diluted" if ni and eps else "shares_outstanding")
            sh = self.to_current_basis(basis_shares, pe, self.filed_of(fy, field))
            if eps is not None:
                out.append((fy, eps * (basis_shares / sh) if basis_shares and sh else eps))
            elif ni is not None and sh:
                out.append((fy, ni / sh))
        return out

    def bvps(self, fy_row: Tuple, which: str) -> Optional[float]:
        fy, pe, _ni, eq, so, wd, _eps = fy_row
        # The spec's BVPS is "equity / shares". A filer that reports no diluted count (XOM since FY2014: its
        # diluted EPS equals basic) leaves the period-end count for the diluted reading too.
        field = "weighted_avg_shares_diluted" if which == "diluted" and wd else "shares_outstanding"
        sh = self.to_current_basis((wd or so) if which == "diluted" else so, pe, self.filed_of(fy, field))
        return eq / sh if eq is not None and sh else None

    def fy_end_price(self, period_end: str) -> Optional[float]:
        """VAL-05's FY-end price: the market close of the last trading day on or before the FY end, on today's split
        basis, with no look-ahead. yfinance's default history is Yahoo's dividend-adjusted price, which every later
        dividend lowers (BUG-075); a bar flagged `dividend_adjusted`, and every bar of a database from before the
        flag, holds it. Its market close is rebuilt by undoing Yahoo's factor 1 - d / (the close before the
        ex-date) for each later dividend, newest first: a reconstruction, which iteration 53's probe checked against
        Yahoo's unadjusted closes (the golden basket's FY-end bars within 0.0001%)."""
        flagged = "dividend_adjusted" in {r[1] for r in self.db.execute("pragma table_info(price_bars)")}
        row = self.db.execute("select date, close" + (", dividend_adjusted" if flagged else "") + " from price_bars "
                              "where ticker=? and date<=? order by date desc limit 1",
                              (self.t, period_end[:10])).fetchone()
        if not row or row[1] is None:
            return None
        close = row[1]
        if not flagged or row[2]:
            close /= math.prod(f for ex, f in self.yahoo_dividend_factors() if ex > row[0][:10])
        # BUG-172 (decided 2026-11-02): the close as traded. Yahoo divides every close before a factor that isn't a
        # share split (a spin-off's, a stock dividend's) by it, up to the last bar it served.
        served = self.db.execute("select max(date) from price_bars where ticker=?", (self.t,)).fetchone()[0]
        for day, ratio in self.splits:
            if ratio and ratio > 0 and abs(ratio - 1) > 1e-9 and not simple_ratio(ratio) \
                    and row[0][:10] < day[:10] <= str(served)[:10]:
                close *= ratio
        return close * self.bars_to_price_basis(shares_only=True)

    def bars_to_price_basis(self, shares_only: bool = False) -> float:
        """The factor that puts the stored bars on the latest price's split basis (VAL-09's per-share consistency).
        Yahoo served the bars on the basis of every split up to their last day, which their history reaches: a split
        between that day and the price's is in one of them only. A later run whose price-history request failed left
        bars older than a split it stored, beside a price from before it or after it (BUG-094). With *shares_only*,
        share splits alone: a close already put back as traded differs from the price by no spin-off (BUG-303)."""
        served = self.db.execute("select max(date) from price_bars where ticker=?", (self.t,)).fetchone()[0]
        factor = 1.0
        if self.priced_on and served:
            last = str(served)[:10]
            for date, ratio in self.splits:
                if not ratio or (shares_only and not simple_ratio(ratio)):
                    continue
                if self.priced_on < date[:10] <= last:
                    factor *= ratio
                elif last < date[:10] <= self.priced_on:
                    factor /= ratio
        return factor

    def dividend_onto(self, onto: Optional[str], served: Optional[str]) -> float:
        """The factor that puts a dividend Yahoo served on *served* onto the split basis of the day *onto* (the
        latest price's, or the stored bars' last day). Yahoo adjusts its dividends for every split it knew when it
        served them, so a split between that day and *onto* is in one of them only. A row without a served day (a
        database from before `dividend_events.served_on`) is on the basis of every stored split, as before: until
        BUG-103's fix a run stored no split without the dividends from the same chart. Without *onto*, nothing moves."""
        if not onto:
            return 1.0
        target = str(onto)[:10]
        day = str(served)[:10] if served else None
        factor = 1.0
        for date, ratio in self.splits:
            if ratio and target < date[:10] and (day is None or date[:10] <= day):
                factor *= ratio
            elif ratio and day is not None and day < date[:10] <= target:
                factor /= ratio
        return factor

    def dividend_to_price_basis(self, served: Optional[str]) -> float:
        """A dividend on the latest price's split basis (VAL-09's per-share consistency): a later run whose dividend
        request failed kept the payments from before a split it stored, beside a price after it (BUG-103)."""
        return self.dividend_onto(self.priced_on, served)

    def yahoo_dividend_factors(self) -> List[Tuple[str, float]]:
        """Yahoo's dividend factors [(ex-date, factor)], newest first. The stored close before an ex-date already
        carries the later dividends' factors, so each factor is solved with them: f = 1 / (1 + d * later / close).
        Yahoo adjusted the stored bars for the dividends it knew when it served them, which the last such bar dates:
        a dividend after it (a later run's, whose bar request failed) was never in them (BUG-084). Each payment goes
        onto the bars' split basis first: a later run that stored a split and its dividends on the new basis while
        its bar request failed left post-split amounts beside pre-split closes (BUG-104)."""
        if getattr(self, "_yahoo_factors", None) is None:
            factors: List[Tuple[str, float]] = []
            later = 1.0
            flagged = "dividend_adjusted" in {r[1] for r in self.db.execute("pragma table_info(price_bars)")}
            served = self.db.execute("select max(date) from price_bars where ticker=?" +
                                     (" and dividend_adjusted" if flagged else ""), (self.t,)).fetchone()[0]
            dated = "served_on" in {r[1] for r in self.db.execute("pragma table_info(dividend_events)")}
            for ex, amount, paid in self.db.execute(
                    "select substr(date,1,10), amount, " + ("served_on" if dated else "null") + " from dividend_events "
                    "where ticker=? and amount > 0 and substr(date,1,10) <= ? order by date desc",
                    (self.t, str(served or "")[:10])).fetchall():
                prev = self.db.execute("select close from price_bars where ticker=? and date<? order by date desc "
                                       "limit 1", (self.t, ex)).fetchone()
                if prev and prev[0]:
                    factor = 1.0 / (1.0 + amount * self.dividend_onto(served, paid) * later / prev[0])
                    factors.append((ex, factor))
                    later *= factor
            self._yahoo_factors = factors
        return self._yahoo_factors


def _day(s: str) -> datetime.date:
    return datetime.date.fromisoformat(s[:10])


def one_offs(events: List[Tuple[str, float]]) -> Dict[str, float]:
    """Q3 (decided 2026-11-02, option c): the part of each payment that is a one-off, by ex-date. A payment over 3x
    the median of the other payments in the year before it and over 3x that of the year after it (both must exist:
    a payment with none after can be a raise, NVDA, so it is judged on the year before alone and only if it came under
    2/3 of the median of the 8 intervals before after the payment before it, BUG-458: COST's $30) is a one-off, unless in 2 of the 3 years before it a payment over
    3x its lower side's median falls within 91 days of its anniversary (a recurring variable dividend: PGR, CME). If
    the payments either side of it are more than 1.5 median intervals apart it holds a regular payment too, and only
    its excess over the lower median is one-off. 3x is the decision's; the rest (the 365-day sides, 2 of 3 years,
    91 days, 1.5 intervals) are the fix's own heuristics (loop section 7)."""
    days = [_day(d) for d, _ in events]
    gaps = sorted((b - a).days for a, b in zip(days, days[1:]))
    usual = median([float(g) for g in gaps]) if gaps else None
    out: Dict[str, float] = {}
    for i, (d, a) in enumerate(events):
        lo, hi = days[i] - datetime.timedelta(days=365), days[i] + datetime.timedelta(days=365)
        before = [v for j, (_, v) in enumerate(events) if j != i and lo < days[j] <= days[i]]
        after = [v for j, (_, v) in enumerate(events) if j != i and days[i] < days[j] <= hi]
        if before and not after:
            spacing = [float((q - p).days) for p, q in zip(days[:i - 1], days[1:i])][-8:]
            if spacing and (days[i] - days[i - 1]).days * 3 < 2 * median(spacing):
                after = before
        if not before or not after or a <= 3 * max(median(before), median(after)):
            continue
        low = min(median(before), median(after))
        years = 0
        for k in (1, 2, 3):
            mark = days[i] - datetime.timedelta(days=365 * k)
            years += any(events[j][1] > 3 * low and abs((days[j] - mark).days) <= 91 for j in range(i))
        if years >= 2:
            continue
        slot = usual is not None and 0 < i < len(events) - 1 and (days[i + 1] - days[i - 1]).days > 1.5 * usual
        out[d[:10]] = out.get(d[:10], 0.0) + (a - low if slot else a)
    return out


def season_shift(events: List[Tuple[str, float]], anchor: str) -> float:
    """BUG-459: what a plain 365-day sum of *events* (one-offs out) misses or counts twice because an ex-date drifted
    over its start. Each payment of the last two years is paired with the payment nearest its date less 365 days, if
    that is within the slack: half the median interval, 91 days at most. An unpaired payment at or before the start,
    within the slack, is still owed its successor (+); a paired one after it, within the slack, is in twice (-). Only
    for a steady schedule: the payments between 0.5x and 3x the median, each interval within half the median interval
    of it, the last no older than that interval and the slack. The slack and the bounds are the fix's own heuristics
    (loop section 7)."""
    end = _day(anchor)
    recent = [(_day(d), a) for d, a in events if 0 <= (end - _day(d)).days < 730]
    if not recent:
        return 0.0
    mid = median([a for _, a in recent])
    steady = [(d, a) for d, a in recent if 0.5 * mid <= a <= 3 * mid]
    gaps = [float((q[0] - p[0]).days) for p, q in zip(steady, steady[1:])]
    if len(gaps) < 2:
        return 0.0
    usual = median(gaps)
    slack = min(usual / 2, 91)
    if max(gaps) > 1.5 * usual or min(gaps) < 0.5 * usual or (end - steady[-1][0]).days > usual + slack:
        return 0.0
    paired = set()
    for d, _ in recent:
        distance, earlier = min((abs((d - e).days - 365), e) for e, _ in recent)
        if distance <= slack:
            paired.add(earlier)
    shift = 0.0
    for d, a in steady:
        age = (end - d).days
        if 365 <= age <= 365 + slack and d not in paired:
            shift += a
        elif 365 - slack <= age < 365 and d in paired:
            shift -= a
    return shift


def regular_beside(events: List[Tuple[str, float]], extra: Dict[str, float], start: str, end: str) -> int:
    """BUG-311's gate, counting regular payments only (BUG-366): the larger of the counts of payments in the 365 days
    up to a fiscal year's *start* and in the 365 days after its *end*. Within each side, a payment counts unless it is
    a one-off whole (*extra*, ``one_offs``: its one-off part is the whole amount) or under half the median of that
    side's other such payments, unless it recurs into the fiscal year judged (BUG-372, BUG-376): any payment within
    3x of it either way, ex-dated 365 days +/- 91 from it toward that year (a year later for the side before, a year
    earlier for the side after; a quarter either way of its anniversary, as Q3's recurrence). The 0.5 share is the
    fix's own heuristic (loop section 7): a small extra beside an annual payment isn't a second payment a year, even
    one paid the year before too, unless the year judged holds it; a semiannual interim is, at any size, since it
    comes back in that year (by size alone, only down to a third of the final)."""
    before, after = sides_regular(events, extra, start, end)
    return max(len(before), len(after))


def regular_payments(events: List[Tuple[str, float]], extra: Dict[str, float], lo: str, hi: str,
                     signs: Tuple[int, ...]) -> List[float]:
    """The amounts of the regular payments ex-dated in (*lo*, *hi*] (``regular_beside``'s rule): not a one-off whole,
    and at least half the median of the others so kept, or recurring (a payment within 3x either way, 365 days +/- 91
    from it) a year later (sign 1) or a year earlier (-1), for any of *signs*."""
    def recurs(d: str, a: float) -> bool:
        return any(365 - 91 <= sign * (_day(e) - _day(d)).days <= 365 + 91 and a <= 3 * b and b <= 3 * a
                   for e, b in events for sign in signs)

    kept = [(d, a) for d, a in events if lo < d <= hi and extra.get(d[:10]) != a]
    least = 0.5 * median([a for _, a in kept]) if kept else 0.0
    return [a for d, a in kept if a >= least or recurs(d, a)]


def sides_regular(events: List[Tuple[str, float]], extra: Dict[str, float], start: str,
                  end: str) -> Tuple[List[float], List[float]]:
    """The regular payments in the 365 days up to a fiscal year's *start* (recurring a year later, into the year) and
    in the 365 days after its *end* (recurring a year earlier)."""
    year = datetime.timedelta(days=365)
    return (regular_payments(events, extra, (_day(start) - year).isoformat(), start, (1,)),
            regular_payments(events, extra, end, (_day(end) + year).isoformat(), (-1,)))


def slipped_year(events: List[Tuple[str, float]], extra: Dict[str, float], start: str, end: str,
                 dps: float) -> bool:
    """BUG-378 (decided 2026-11-26, option C): BUG-311's gate stays shut, SEC's figure the year's, when the fiscal year
    holds more regular payments (the same rule, recurring a year either way) than each side counting two or more, and
    SEC's figure is at least half that side's regular payments: an annual payer whose next payment slipped into the
    year beside a recurring extra (3.10, 0.50, 3.26 beside 2.95 + 0.50). A quarter's rate tagged as the year (GPN's
    0.01 beside about 0.04, J's 0.157 beside about 0.47) is under half, so Yahoo's payments still stand in. The 0.5
    share is the decision's."""
    sides = [side for side in sides_regular(events, extra, start, end) if len(side) >= 2]
    own = regular_payments(events, extra, start, end, (1, -1))
    return bool(sides) and all(len(own) > len(side) and dps >= 0.5 * sum(side) for side in sides)


def once_each(events: List[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """BUG-154 (decided 2026-11-26): Yahoo serves some payments twice (KO's 2001-09-10 and -12, 0.18 each), and the
    table keeps both. A payment equal in amount to an earlier one kept within 7 days before it is dropped. The week is
    the decision's."""
    out: List[Tuple[str, float]] = []
    for d, a in events:
        if any(b == a and 0 <= (_day(d) - _day(e)).days <= 7 for e, b in out):
            continue
        out.append((d, a))
    return out


def payment_gaps(db: sqlite3.Connection, ticker: str, splits: List[Tuple[str, float]],
                 collected: Optional[str] = None) -> List[Tuple[int, str, str]]:
    """BUG-012's completeness check, re-derived for Q4 (decided 2026-11-02, option c), over the latest 5 fiscal
    years as a collection scores them: a gap in Yahoo's stored schedule over 1.7x its median interval, beginning
    no earlier than 1.7 intervals before the year and before its end and ending after its start, with the year's
    payments under 80% of SEC's dividends per share as filed; years with a split after their start skipped. Q4's
    extension: a year without SEC's figure but with a payment is measured against the year before's (ACN FY2026).
    The 1.7 / 0.8 / 4-interval thresholds are BUG-012's heuristics, the extension the fix's own.
    BUG-025 (decided 2026-11-26): an interval's median is that of the 8 before it (of the first 8 where fewer than 4
    come before it), and the schedule ends on the *collected* day: no payment since the last one for over 1.7 such
    medians is a gap from it to that day. The 8 is the fix's own heuristic."""
    paid = once_each([(d[:10], a) for d, a in db.execute("select date, amount from dividend_events where ticker=? and "
                                                         "amount is not null order by date", (ticker,))])
    intervals = [(_day(b) - _day(a)).days for (a, _), (b, _) in zip(paid, paid[1:])]
    if len(intervals) < 4:
        return []

    def usual(i: int) -> float:  # the median of the intervals before the i-th
        window = intervals[max(0, i - 8):i] if i >= 4 else intervals[:8]
        return median([float(v) for v in window])

    holes = [(paid[i][0], paid[i + 1][0], usual(i)) for i, v in enumerate(intervals) if v > 1.7 * usual(i)]
    if collected and (_day(collected[:10]) - _day(paid[-1][0])).days > 1.7 * usual(len(intervals)):
        holes.append((paid[-1][0], collected[:10], usual(len(intervals))))
    rows = db.execute("select fiscal_year, period_end, dividends_per_share from financials_annual where ticker=? "
                      "and fiscal_year is not null order by fiscal_year", (ticker,)).fetchall()
    by_fy = {fy: (pe, dps) for fy, pe, dps in rows}
    found = []
    for fy, pe, dps in rows[-5:]:
        if not pe:
            continue
        end = pe[:10]
        start = (_day(end) - datetime.timedelta(days=365)).isoformat()
        total = sum(a for d, a in paid if start < d <= end)
        since = start
        if dps is None and total > 0 and fy - 1 in by_fy and by_fy[fy - 1][0] and by_fy[fy - 1][0][:10] < end:
            dps = by_fy[fy - 1][1]
            since = (_day(by_fy[fy - 1][0]) - datetime.timedelta(days=365)).isoformat()
        if dps is None or dps <= 0 or any(str(d)[:10] > since for d, _ in splits):
            continue
        hole = next(((a, b) for a, b, u in holes
                     if (_day(start) - datetime.timedelta(days=1.7 * u)).isoformat() <= a < end and b > start), None)
        if hole and total < 0.8 * dps:
            found.append((fy, hole[0], hole[1]))
    return found


def level2(db: sqlite3.Connection, ticker: str, model: str, stored: Dict) -> Optional[Dict]:
    """Oracle inputs and bear/base/bull for one applicable model, or None if not derivable."""
    x = Inputs(db, ticker)
    if model in ("dcf", "ddm", "lynch") and x.rf is None:
        return None
    if x.ads_unreadable is not None and model in ("dcf", "graham", "lynch"):
        return None  # a foreign issuer whose ADS ratio can't be read: its filed per-share basis isn't the price's

    if model == "dcf":
        # The spec's basis: equity FCF = OCF - capex, interest already through OCF (ASC 230).
        rows = db.execute("select fiscal_year, free_cash_flow from metrics_annual where "
                          "ticker=? and free_cash_flow is not null order by fiscal_year",
                          (ticker,)).fetchall()
        window = x.last_10_fys([(fy, v) for fy, v in rows])
        fcf = [v for _fy, v in window]
        if len(fcf) < 4:
            return None
        g = x.growth(growth_cagr(window), 0.15)
        _, r = x.discount()
        if not x.snap_shares:
            return {"inputs": {"fcf_basis": median(fcf[-3:]), "hist_cagr": None}}
        vals = [dcf_per_share(median(fcf[-3:]), gi, ri, x.snap_shares) for gi, ri in scenarios(g, r, 0.15, False)]
        return {"inputs": {"fcf_basis": median(fcf[-3:]), "hist_cagr": growth_cagr(window),
                           "cagr_years": window[-1][0] - window[0][0], "growth_base": g, "discount_base": r,
                           "shares_outstanding": x.snap_shares}, "values": vals}
    if model == "ddm":
        anchor = stored.get("ttm_anchor")
        if not anchor:
            return None
        served = "served_on" in {r[1] for r in db.execute("pragma table_info(dividend_events)")}
        rows = db.execute("select substr(date,1,10), amount, " + ("served_on" if served else "null") +
                          " from dividend_events where ticker=? and amount is not null order by date",
                          (ticker,)).fetchall()
        events = once_each([(d, a) for d, a, _ in rows])
        served_on = {d: s for d, _, s in rows}
        # A spin-off isn't a cash dividend. Yahoo records some twice: a price factor between 2:3 and 3:2 in its
        # split history and, that day, a "dividend" worth the spun-off shares (DHR 2016: 1.319 and $24.56, 228x
        # its regular payment; BUG-011). Such a payment, over 5x the median within 400 days, is dropped.
        spin_days = {d[:10] for d, ratio in x.splits if ratio and ratio != 1 and 1 / 1.5 < ratio < 1.5}

        def spun_off(day: str, amount: float) -> bool:
            near = [a for d, a in events if d != day
                    and abs((datetime.date.fromisoformat(d) - datetime.date.fromisoformat(day)).days) <= 400]
            return day in spin_days and bool(near) and amount > 5 * median(near)

        events = [(d, a * x.dividend_to_price_basis(served_on[d])) for d, a in events if not spun_off(d, a)]
        ttm_start = (datetime.date.fromisoformat(anchor[:10]) - datetime.timedelta(days=365)).isoformat()
        ttm = sum(a for d, a in events if ttm_start < d <= anchor[:10])
        # BUG-049 (decided 2026-11-02, option a): the growth history is SEC's dividends per share for the last 10
        # fiscal years (the 10-K's declared, else cash-paid, series), with Yahoo's payments for the TTM. A year's
        # figure goes onto the basis of Yahoo's payments: today's split basis, as the EPS (VAL-09's per-share
        # consistency: the declared splits the figure's own filing hadn't restated yet), then divided by the
        # spin-off and stock-dividend factors after the year, as Yahoo divides its payments (VAL-02: comparable
        # years). Where SEC has no figure (a filer that tags only point-in-time payments, BUG-013), or one that
        # holds at most one of the year's two or more payments (below all of them, or within 2% of one: a quarter's
        # rate tagged as the year, BUG-020), the year's payments stand in, ex-dates in (the previous FY end, this
        # FY end]. A company without fiscal years uses calendar years of payments. These two thresholds are the
        # fix's own heuristics (loop section 7), not the spec's.
        served_day = x.db.execute("select max(date) from price_bars where ticker=?", (ticker,)).fetchone()[0]
        sec = {fy: v for fy, v in db.execute("select fiscal_year, dividends_per_share from financials_annual where "
                                             "ticker=?", (ticker,))}
        spans: List[Tuple[int, str, str, Optional[float]]] = []
        fys = [row for row in x.annual if row[1]][-10:]
        for i, (fy, pe, ni, _eq, so, wd, eps) in enumerate(fys):
            end = pe[:10]
            prev = fys[i - 1] if i else None
            start = (prev[1][:10] if prev and prev[0] == fy - 1 else
                     (datetime.date.fromisoformat(end) - datetime.timedelta(days=365)).isoformat())
            dps = sec.get(fy)
            if dps is not None:
                basis = wd or (ni / eps if ni and eps else None) or so
                # Share splits alone (simple ratios), as a filing restates its per-share figures; the factors
                # that aren't (spin-offs, stock dividends, RTX's 1.589) come next, once.
                all_splits, x.splits = x.splits, [sp for sp in x.splits if sp[1] and simple_ratio(sp[1])]
                today = x.to_current_basis(basis, pe, x.filed_of(fy, "dividends_per_share")) if basis else None
                x.splits = all_splits
                dps = dps * basis / today if basis and today else dps
                for day, ratio in x.splits:
                    if (ratio and ratio > 0 and abs(ratio - 1) > 1e-9 and not simple_ratio(ratio) and served_day
                            and end < day[:10] <= str(served_day)[:10]):
                        dps /= ratio
            spans.append((fy, start, end, dps))
        if not fys:
            spans = [(y, f"{y - 1}-12-31", f"{y}-12-31", None) for y in range(int(anchor[:4]) - 10, int(anchor[:4]))]
        extra = one_offs(events)
        years: List[Tuple[int, Optional[float], bool, bool, float, float]] = []
        for fy, start, end, dps in spans:
            paid = [(d, a) for d, a in events if start < d <= end]
            amounts = [a for _, a in paid]
            before = [d for d, _ in events if d <= start]
            # A year whose dividend started or restarted in it is partial (VAL-02's "comparable full years"): no
            # payment, none before it, or the first more than 456 days (15 months) after the last one before it.
            restart = not paid or not before or (datetime.date.fromisoformat(paid[0][0])
                                                 - datetime.date.fromisoformat(before[-1])).days > 456
            # BUG-311: only where the 365 days before the year or after it hold two or more payments; an annual
            # payer's year holds two when the next ex-date slips into it, and SEC's figure is then the year's.
            beside = regular_beside(events, extra, start, end)
            one = len(amounts) >= 2 and beside >= 2 and dps is not None and (
                dps < min(amounts) or any(abs(dps - a) <= 0.02 * a for a in amounts)) \
                and not slipped_year(events, extra, start, end, dps)
            from_sec = dps is not None and dps > 0 and not one
            value = dps if from_sec else (sum(amounts) if amounts else None)
            years.append((fy, value, restart, from_sec, sum(amounts),
                          sum(v for d, v in extra.items() if start < d <= end)))
        while years and (years[0][1] is None or years[0][2]):
            years = years[1:]
        kept = [y for y in years if y[1] is not None]
        window = [(fy, v) for fy, v, *_ in kept]
        # Q3: the CAGR's endpoints lose their year's one-offs where the year's figure holds them: Yahoo's sum always,
        # SEC's when nearer the year's payments with them than without them (COST FY2017 does, LDOS FY2016 doesn't).
        for pos in ((0, -1) if window else ()):
            _, value, _, _, paid_sum, off = kept[pos]
            if off and value is not None and value > paid_sum - off / 2:
                window[pos] = (window[pos][0], value - off)
        # The spec's historical CAGR "requires >= 4 FYs" (BUG-010): fewer full years measure nothing.
        span = window[-1][0] - window[0][0] if len(window) >= 4 else None
        hist = (window[-1][1] / window[0][1]) ** (1 / span) - 1 if span and window[0][1] > 0 else None
        g = x.growth(hist, 0.10)
        _, r = x.discount()
        # Q4: no DDM where Yahoo's missing payments are ones it reads: the gap runs into the TTM, or its year is a
        # growth year taken from Yahoo's payments.
        from_yahoo = {fy for fy, _, _, sec_year, _, _ in kept if not sec_year} if len(window) >= 4 else set()
        incomplete = [fy for fy, a, b in payment_gaps(db, ticker, list(x.splits), anchor)
                      if fy in from_yahoo or (b > ttm_start and a < anchor[:10])]
        if incomplete:
            return {"na": "dividend history incomplete", "inputs": {"gap_years": incomplete}}
        ttm -= sum(v for d, v in extra.items() if ttm_start < d <= anchor[:10])
        ttm += season_shift([(d, a - extra.get(d[:10], 0.0)) for d, a in events if a > extra.get(d[:10], 0.0)], anchor)
        if not ttm or ttm <= 0:
            return {"inputs": {"ttm_dps": ttm, "hist_cagr": hist, "cagr_years": span}}
        vals = [ddm_per_share(ttm, gi, ri) for gi, ri in scenarios(g, r, 0.10, False)]
        return {"inputs": {"ttm_dps": ttm, "hist_cagr": hist, "cagr_years": span,
                           "growth_base": g, "discount_base": r}, "values": vals}
    eps = x.eps_series()
    if model == "graham":
        last3 = [e for _fy, e in eps[-3:]]
        if not last3 or not x.annual:
            return None
        out = {}
        for which in ("diluted", "period_end"):
            b = x.bvps(x.annual[-1], which)
            trio = (min(last3), last3[-1], max(last3))
            out[which] = [math.sqrt(22.5 * e * b) if e > 0 and b and b > 0 else None for e in trio]
        return {"inputs": {"eps_bear": min(last3), "eps_base": last3[-1], "eps_bull": max(last3),
                           "bvps_diluted": x.bvps(x.annual[-1], "diluted"),
                           "bvps_period_end": x.bvps(x.annual[-1], "period_end")},
                "values": out["diluted"], "alt_values": out["period_end"]}
    if model == "lynch":
        window = x.last_10_fys(eps)
        if len(window) < 4 or window[-1][1] <= 0:
            return None
        if growth_cagr(window) is None:  # Lynch publishes nothing without a measurable growth rate (Q5)
            return {"inputs": {"hist_cagr": None}}
        g = x.growth(growth_cagr(window), 0.15)
        trio = [max(g - SPREAD_G, 0.0), g, min(g + SPREAD_G, 0.15)]
        latest = window[-1][1]
        return {"inputs": {"eps_base": latest, "hist_cagr": growth_cagr(window), "cagr_years": window[-1][0] - window[0][0],
                           "growth_base": g}, "values": [clamp(gi * 100, 5, 25) * latest for gi in trio]}
    if model == "multiples":
        kind = stored.get("multiple_kind")
        basis_by_fy: Dict[int, Optional[float]] = {}
        if kind == "pe":
            basis_by_fy = dict(eps)
        elif kind == "pb":
            basis_by_fy = {row[0]: x.bvps(row, "diluted") for row in x.annual}
        elif kind == "pffo":
            for fy, v in db.execute("select fiscal_year, ffo_per_share from metrics_annual where ticker=?", (ticker,)):
                basis_by_fy[fy] = v
        mults = []
        for row in x.annual[-5:]:
            fy, pe = row[0], row[1]
            b, price = basis_by_fy.get(fy), x.fy_end_price(pe) if pe else None
            if b and b > 0 and price:
                mults.append(price / b)
        latest = basis_by_fy.get(x.annual[-1][0]) if x.annual else None
        if len(mults) < 3 or not latest or latest <= 0:
            return None
        # BUG-172 (decided 2026-11-02): the band is the multiples' inclusive quartiles (p25, median, p75). BUG-301
        # (decided, option c): under 5 years no case interpolates toward an extreme year: four take the 2nd and 3rd
        # values (and their midpoint), three the median alone.
        ordered = sorted(mults)
        if len(ordered) >= 5:
            band = (quartile(mults, 0.25), median(mults), quartile(mults, 0.75))
        elif len(ordered) == 4:
            band = (ordered[1], (ordered[1] + ordered[2]) / 2, ordered[2])
        else:
            band = (ordered[1],) * 3
        return {"inputs": {"band_low": band[0], "band_median": band[1], "band_high": band[2], "latest_basis": latest,
                           "n_years": len(mults)}, "values": [m * latest for m in band]}
    return None


def check_level2(db: sqlite3.Connection, tickers: List[str], tol: float) -> int:
    where = f"and ticker in ({','.join('?' * len(tickers))})" if tickers else ""
    rows = db.execute("select ticker, model, value_bear, value_base, value_bull, assumptions from valuations "
                      f"where applicable = 1 and model != 'owner_earnings' {where} order by model, ticker",
                      tickers).fetchall()
    bad, checked, skipped = 0, 0, []
    for ticker, model, *stored_vals, assumptions in rows:
        stored = json.loads(assumptions)
        o = level2(db, ticker, model, stored)
        if o and "na" in o:
            checked += 1
            bad += 1
            print(f"L2 MISMATCH {ticker:6} {model:9} stored applicable, oracle N/A: {o['na']} {o['inputs']}")
            continue
        if not o or "values" not in o:
            # The spec-derived inputs are undefined (e.g. no valid CAGR) yet the code produced a value:
            # never silently pass these; list them.
            skipped.append(f"{ticker}/{model}")
            continue
        checked += 1
        worst = max(rel(ov, sv) for ov, sv in zip(o["values"], stored_vals))
        alt = o.get("alt_values")
        alt_note = ""
        if alt:
            alt_worst = max(rel(ov, sv) for ov, sv in zip(alt, stored_vals))
            alt_note = f" | alt (period-end shares) diff {alt_worst:.2%}"
        if worst > tol:
            bad += 1
            diffs = {k: (round(v, 6) if isinstance(v, float) else v, stored.get(k))
                     for k, v in o["inputs"].items() if k in stored and rel(v, stored.get(k)) > tol}
            fmt = lambda v: "None" if v is None else f"{v:.4g}"  # noqa: E731
            print(f"L2 MISMATCH {ticker:6} {model:9} base stored={fmt(stored_vals[1])} oracle={fmt(o['values'][1])} "
                  f"worst {worst:.1%}{alt_note}; inputs (oracle, stored) differing: {diffs}")
    # Q4: a DDM the code made N/A for an incomplete history must be one the oracle finds incomplete too.
    na_rows = db.execute("select ticker, assumptions from valuations where model = 'ddm' and applicable = 0 and "
                         f"na_reason like 'dividend history incomplete%' {where} order by ticker", tickers).fetchall()
    for ticker, _ in na_rows:
        anchor = db.execute("select substr(collected_at, 1, 10) from market_snapshots where ticker=? order by "
                            "collected_at desc limit 1", (ticker,)).fetchone()
        o = level2(db, ticker, "ddm", {"ttm_anchor": anchor[0] if anchor else None})
        checked += 1
        if not o or "na" not in o:
            bad += 1
            print(f"L2 MISMATCH {ticker:6} ddm       stored N/A (dividend history incomplete), oracle values it")
    print(f"level 2: {checked} applicable rows re-derived from raw tables, {bad} beyond {tol:.1%}")
    if skipped:
        print(f"  not derivable from the spec ({len(skipped)}; the code still valued them): {' '.join(skipped)}")
    return bad + len(skipped)


def bar_basis(db: sqlite3.Connection, x: Inputs) -> Optional[Tuple[str, float, float]]:
    """BUG-109's bar gate for one ticker: (which bar, its close put on the price's basis by `bars_to_price_basis` over
    the price - 1, the tolerance), or None when there is no price or no bar. Yahoo serves the price and the bars, so
    the bar on the price's day is the price, whatever ``split_events`` holds: a measurement of the basis rule, not a
    copy of it."""
    if x.price is None or not x.priced_on:
        return None
    last = db.execute("select max(substr(date,1,10)) from price_bars where ticker=?", (x.t,)).fetchone()[0]
    row = db.execute("select substr(date,1,10), close from price_bars where ticker=? and substr(date,1,10)<=? and "
                     "close is not null order by date desc limit 1", (x.t, x.priced_on)).fetchone()
    if not last or not row:
        return None
    same_run = row[0] == x.priced_on == last
    return (("the bar on the price's day" if row[0] == x.priced_on else f"the bar of {row[0]}"),
            row[1] * x.bars_to_price_basis() / x.price - 1, BAR_TOL if same_run else BAR_TOL_APART)


def rate_basis(db: sqlite3.Connection, x: Inputs) -> Optional[Dict]:
    """BUG-109's dividend gate for one ticker: the latest regular payment, put on the price's basis by
    `dividend_to_price_basis`, times the payments a year (365 / the median of the last four intervals), over the
    snapshot's dividend_rate (Yahoo's forward rate, on its own price's basis). None when there's nothing to measure (no
    price, no rate and no payment); "unmeasurable" says why (a rate without two payments, or payments beside no
    rate). A ratio outside RATE_BAND is "explained" when an earlier snapshot's rate gives a ratio within it and its
    price is within PRICE_MOVE of the latest: Yahoo's rate moved (a declared dividend change, AES's cut, IBKR's raise)
    and the price didn't, where a split moves both."""
    if x.price is None or not x.priced_on:
        return None
    snaps = db.execute("select collected_at, current_price, dividend_rate from market_snapshots where ticker=? "
                       "order by collected_at desc", (x.t,)).fetchall()
    rate = snaps[0][2] if snaps else None
    dated = "served_on" in {r[1] for r in db.execute("pragma table_info(dividend_events)")}
    rows = db.execute("select substr(date,1,10), amount, " + ("served_on" if dated else "null") + " from "
                      "dividend_events where ticker=? and amount > 0 and substr(date,1,10) <= ? order by date",
                      (x.t, x.priced_on)).fetchall()
    served = {d: s for d, _, s in rows}
    events = [(d, a * x.dividend_to_price_basis(served[d])) for d, a in once_each([(d, a) for d, a, _ in rows])]
    if not rate and not events:
        return None
    if not rate or rate <= 0 or len(events) < 2:
        why = ("a rate without two payments" if rate and rate > 0
               else f"payments (the latest {events[-1][0]}) beside a rate of {rate}")
        return {"unmeasurable": why}
    extra = one_offs(events)
    regular = [(d, a - extra.get(d, 0.0)) for d, a in events if a - extra.get(d, 0.0) > 0]
    days = [_day(d) for d, _ in regular[-5:]]
    gaps = [float((b - a).days) for a, b in zip(days, days[1:])]
    per_year = max(1, round(365 / median(gaps))) if gaps and median(gaps) > 0 else 1
    annual = regular[-1][1] * per_year
    out = {"ratio": annual / rate, "latest": regular[-1], "per_year": per_year, "rate": rate, "explained": None}
    if not RATE_BAND[0] <= out["ratio"] <= RATE_BAND[1]:
        for stamp, price, earlier in snaps[1:]:
            if (earlier and earlier > 0 and price and RATE_BAND[0] <= annual / earlier <= RATE_BAND[1]
                    and max(price / x.price, x.price / price) <= PRICE_MOVE):
                out["explained"] = (f"Yahoo's rate was {earlier:g} at {str(stamp)[:10]} (ratio "
                                    f"{annual / earlier:.3f}) with the price at {price:g}: a declared change")
                break
    return out


def check_basis(db: sqlite3.Connection, tickers: List[str]) -> int:
    """BUG-109: the stored series' basis measured against Yahoo's own snapshot, rather than by the code's rules: the
    bar on the price's day against the price (`bar_basis`), and the latest regular payment a year against the
    dividend rate (`rate_basis`). Each rule the oracle shares with the code (`bars_to_price_basis`,
    `dividend_to_price_basis`, both reading ``split_events``) is applied first, so a split the database never stored
    between a series' served day and the price's day shows as the split's ratio (code review 11's probe read 9.76x
    in BUG-117's scenario; the scenario databases of qa/evidence/oracle109-investigation.txt 2x to 20x). Every
    ticker outside its tolerance is listed and counts as a failure; explained rate moves and the unmeasurable are
    listed and don't."""
    if not tickers:
        tickers = [r[0] for r in db.execute("select distinct ticker from market_snapshots order by ticker")]
    bars = {"same": 0, "apart": 0, "none": 0}
    rates = {"within": 0, "explained": 0, "unmeasurable": 0}
    bad: List[str] = []
    notes: List[str] = []
    for ticker in tickers:
        x = Inputs(db, ticker)
        b = bar_basis(db, x)
        if b is None:
            bars["none"] += 1
        else:
            bars["same" if b[2] == BAR_TOL else "apart"] += 1
            if abs(b[1]) > b[2]:
                bad.append(f"BASIS BARS {ticker:6} {b[0]} x {x.bars_to_price_basis():g} is {b[1]:+.2%} off the "
                           f"price {x.price:g} of {x.priced_on} (tolerance {b[2]:.1%})")
        r = rate_basis(db, x)
        if r is None:
            continue
        if "unmeasurable" in r:
            rates["unmeasurable"] += 1
            notes.append(f"  dividends not measured {ticker:6} {r['unmeasurable']}")
            continue
        line = (f"{ticker:6} latest regular payment {r['latest'][1]:.6g} ({r['latest'][0]}) x {r['per_year']} a year "
                f"over Yahoo's rate {r['rate']:g}: {r['ratio']:.3f}")
        if RATE_BAND[0] <= r["ratio"] <= RATE_BAND[1]:
            rates["within"] += 1
        elif r["explained"]:
            rates["explained"] += 1
            notes.append(f"  dividends outside {RATE_BAND[0]:g}-{RATE_BAND[1]:g}, explained {line}; {r['explained']}")
        else:
            bad.append(f"BASIS RATE {line}, outside {RATE_BAND[0]:g}-{RATE_BAND[1]:g}")
    for line in bad + notes:
        print(line)
    print(f"basis: bars: {bars['same']} tickers with the bar on the price's day from the price's run (within "
          f"{BAR_TOL:.1%}), {bars['apart']} with a bar of another day or run (within {BAR_TOL_APART:.0%}), "
          f"{bars['none']} without a price or bars; dividends: {rates['within']} within {RATE_BAND[0]:g}-"
          f"{RATE_BAND[1]:g}, {rates['explained']} explained by a declared change, {rates['unmeasurable']} not "
          f"measured; {len(bad)} beyond")
    return len(bad)


def exchange_day(stamp) -> Optional[str]:
    """A stored time stamp's day in New York (an exchange date, as splits are dated): a naive stamp is this machine's
    local time, as the collector writes it; a day alone is that day. U.S. daylight saving since 2007: UTC-4 from the
    second Sunday of March 07:00 UTC to the first Sunday of November 06:00 UTC, else UTC-5 (no import of ``src``)."""
    text = str(stamp or "").strip()
    if len(text) <= 10:
        return text or None
    try:
        moment = datetime.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return text[:10]
    utc = moment.astimezone(datetime.timezone.utc)

    def sunday(month: int, nth: int) -> int:
        first = datetime.date(utc.year, month, 1)
        return 1 + (6 - first.weekday()) % 7 + 7 * (nth - 1)

    edt_from = datetime.datetime(utc.year, 3, sunday(3, 2), 7, tzinfo=datetime.timezone.utc)
    edt_to = datetime.datetime(utc.year, 11, sunday(11, 1), 6, tzinfo=datetime.timezone.utc)
    hours = -4 if edt_from <= utc < edt_to else -5
    return (utc + datetime.timedelta(hours=hours)).date().isoformat()


def read_only_uri(path):
    """A ``mode=ro`` SQLite URI for *path*, as ``src.exporters.sqlite_store.read_only_uri`` builds it (this oracle must
    not import ``src``; tests/test_read_only_uri.py holds the two together): '%', '#' and '?' escaped, so a folder
    named ``or#1`` doesn't cut ``mode=ro`` off, and a path starting '//' given an empty URI authority (BUG-089)."""
    text = str(path)
    for char, escape in (("%", "%25"), ("#", "%23"), ("?", "%3f")):
        text = text.replace(char, escape)
    if text.startswith("//"):
        text = "//" + text
    return f"file:{text}?mode=ro"


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--db", required=True)
    p.add_argument("--tol", type=float, default=0.005)
    p.add_argument("--level", choices=("1", "2", "both", "basis", "all"), default="all",
                   help="both: levels 1 and 2; basis: BUG-109's basis gates; all (the default): the three")
    p.add_argument("tickers", nargs="*")
    args = p.parse_args(argv)
    db = sqlite3.connect(read_only_uri(args.db), uri=True)
    tickers = [t.upper() for t in args.tickers]
    bad = 0
    if args.level in ("1", "both", "all"):
        bad += check_level1(db, tickers, args.tol)
    if args.level in ("2", "both", "all"):
        bad += check_level2(db, tickers, args.tol)
    if args.level in ("basis", "all"):
        bad += check_basis(db, tickers)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
