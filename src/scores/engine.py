"""Computing and storing the quality scores: each ticker's after its valuations and history, then the rank pass
across the whole universe, and within each company's SIC industry group (Milestone 5).
docs/superpowers/specs/2026-10-21-quality-scores-design.md, docs/superpowers/specs/2026-10-25-universe-automation-
design.md ("SIC codes and industries")
"""

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ..exporters.sqlite_store import COMPANY_SIC_COLUMNS, SQLiteStore
from ..universe.industries import group_label, group_scope, industry_groups, industry_members
from ..valuation.listing import delisted_reasons
from .fundamentals import growth, load_fundamentals, per_share_rows
from .ranks import components, momentum, rank_industries, rank_universe
from .scores import Market, compute_scores
from .signs import HistoryContext, Sign, warning_signs

#: The closes momentum reads: a year back and a little more.
MOMENTUM_DAYS = 400
#: The scores a failed run's row gives its reason for (``failed_row``; the STAT tab's and the API's N/A reasons).
FAILED_SCORES = ("piotroski", "altman", "beneish", "sloan", "roic", "wacc", "predictability", "magic_formula")


def _rows(conn: sqlite3.Connection, sql: str, params: Tuple[Any, ...]) -> List[Dict[str, Any]]:
    try:
        cur = conn.execute(sql, params)
    except sqlite3.OperationalError:  # a table from after this database (valuation_ranges)
        return []
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _market(conn: sqlite3.Connection, ticker: str) -> Market:
    # The latest snapshot with a price: a run whose quote failed stores one without price, market cap or beta
    # (BUG-187, as BUG-176 for the history).
    snap = _rows(conn, "SELECT * FROM market_snapshots WHERE ticker = ? AND current_price IS NOT NULL "
                 "ORDER BY collected_at DESC LIMIT 1", (ticker,))
    s = snap[0] if snap else {}
    return Market(market_cap=s.get("market_cap"), price=s.get("current_price"),
                  risk_free_rate=s.get("risk_free_rate"), beta=s.get("beta"))


def _history(conn: sqlite3.Connection, ticker: str, price: Any) -> HistoryContext:
    ranges = {r["metric"]: r for r in _rows(
        conn, "SELECT metric, applicable, current_value, pct_rank FROM valuation_ranges WHERE ticker = ? "
        "AND metric IN ('fair_value', 'pe')", (ticker,))}
    fv, pe = ranges.get("fair_value") or {}, ranges.get("pe") or {}
    value = fv.get("current_value") if fv.get("applicable") else None
    return HistoryContext(price_to_value=price / value if price and value else None,
                          pe_pct_rank=pe.get("pct_rank") if pe.get("applicable") else None)


def _bars(conn: sqlite3.Connection, ticker: str) -> List[Tuple[str, float]]:
    rows = _rows(conn, "SELECT date, close FROM price_bars WHERE ticker = ? AND close IS NOT NULL AND date >= "
                 "date((SELECT MAX(date) FROM price_bars WHERE ticker = ?), ?) ORDER BY date",
                 (ticker, ticker, f"-{MOMENTUM_DAYS} days"))
    return [(str(r["date"])[:10], float(r["close"])) for r in rows]


def compute_ticker(conn: sqlite3.Connection, ticker: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Sign]]:
    """One company's ``quality_scores`` row (without its ranks), its per-share rows and its warning signs."""
    f = load_fundamentals(conn, ticker)
    market = _market(conn, ticker)
    s = compute_scores(f, market)
    g = growth(f)
    history = _history(conn, ticker, market.price)
    signs = warning_signs(f, s, history)
    bars = _bars(conn, ticker)
    mom = momentum(bars, market.beta)
    if mom is None:  # BUG-193: the STAT tab's and the API's reason for an empty momentum
        s.na_reasons["momentum"] = ("no price history" if not bars
                                    else "needs closes from a year back, 6 months and 1 month")
    row: Dict[str, Any] = {
        "fiscal_year": s.fiscal_year,
        **g,
        "piotroski_f": s.piotroski_f,
        "piotroski_tested": s.piotroski_tested,
        "piotroski_tests": json.dumps(s.piotroski_tests),
        "altman_z": s.altman_z,
        "altman_zone": s.altman_zone,
        "beneish_m": s.beneish_m,
        "beneish_variables": json.dumps(s.beneish_variables),
        "sloan_ratio": s.sloan_ratio,
        "roic": s.roic,
        "wacc": s.wacc,
        "roic_minus_wacc": s.roic_minus_wacc,
        "predictability_stars": s.predictability_stars,
        "predictability_r2": json.dumps(s.predictability_r2),
        "ncav_per_share": s.ncav_per_share,
        "earnings_yield": s.earnings_yield,
        "return_on_capital": s.return_on_capital,
        "debt_to_ebitda": s.debt_to_ebitda,
        "momentum": mom,
        "components": json.dumps(components(f, s, g, history, mom)),
        "warning_count": len(signs),
        # Why a 1-star rating is 1 star (BUG-192), and how the Magic Formula's EBIT was had where the year states no
        # operating income (BUG-374), beside the reasons: not scores of their own, so no columns.
        "na_reasons": json.dumps({**s.na_reasons,
                                  **({"predictability_note": s.predictability_note} if s.predictability_note else {}),
                                  **({"magic_formula_note": s.magic_formula_note} if s.magic_formula_note else {})}),
    }
    return row, per_share_rows(f), signs


def store_ticker(conn: sqlite3.Connection, store: SQLiteStore, ticker: str, computed_at: str,
                 delisted: Optional[str] = None) -> None:
    """Compute one company's scores and replace its stored ones. A *delisted* company's (its reason,
    ``valuation.listing``) keep its scores and say why the rank pass leaves it out: ``na_reasons["ranks"]``."""
    row, per_share, signs = compute_ticker(conn, ticker)
    if delisted is not None:
        row["na_reasons"] = json.dumps({**json.loads(row["na_reasons"]), "ranks": delisted})
    store.export_quality_scores(ticker, row, per_share, signs, computed_at)


def failed_row(error: BaseException) -> Dict[str, Any]:
    """The ``quality_scores`` row of a run whose scores failed: no score, and each score's N/A reason saying why
    (BUG-202), as a company without annual financials says its own."""
    why = str(error) or type(error).__name__
    return {"warning_count": 0,
            "na_reasons": json.dumps({score: f"the scores' computation failed: {why}" for score in FAILED_SCORES})}


def store_failure(store: SQLiteStore, ticker: str, error: BaseException, computed_at: str) -> None:
    """Replace one company's stored scores, per-share rows and warning signs with ``failed_row``, so a failed run
    never leaves the previous run's figures to read as this one's (BUG-202). Raises when that write fails too."""
    store.export_quality_scores(ticker, failed_row(error), [], [], computed_at)


def industry_columns(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each ranked row's industry columns (``sqlite_store.INDUSTRY_COLUMNS``): its SIC industry group among the
    ranked rows (``industries.industry_groups``), the group's label (``industries.group_label``, from its members'
    SEC descriptions, with what a 2-digit group leaves out or takes in: ``industries.group_scope``) and member count
    (``industries.industry_members``), and the five ranks and the composite within it (``ranks.rank_industries``);
    all None without a group. Each row is a ticker, its SIC code and description ("sic", "sic_description") and its
    components."""
    codes = {row["ticker"]: row.get("sic") for row in rows}
    descriptions = {row["ticker"]: row.get("sic_description") for row in rows}
    groups = industry_groups(codes)
    members = industry_members(codes, groups)
    ranked = rank_industries(rows, groups)
    out: Dict[str, Dict[str, Any]] = {}
    for ticker, group in groups.items():
        within = members[group] if group is not None else []
        out[ticker] = {
            "industry_group": group,
            "industry_label": (group_label(group, [descriptions[t] for t in within], group_scope(group, groups, within))
                               if group is not None else None),
            "industry_size": len(within) if group is not None else None,
            **ranked[ticker],
        }
    return out


def rank_all(db_path: Union[str, Path], ranked_at: str) -> int:
    """Rank every stored company against the universe (its sector where it has 10 peers) and within its SIC industry
    group (``industry_columns``), and store the ranks, the composites and the Magic Formula rank. A delisted company
    (``valuation.listing``) is in no percentile, group or count, and its ranks are cleared. Returns the number
    ranked."""
    conn = sqlite3.connect(str(db_path))
    try:
        # The SIC codes beside the components: a companies table from before them gives none, so no industries.
        coded = set(COMPANY_SIC_COLUMNS) <= {r[1] for r in conn.execute("PRAGMA table_info(companies)")}
        codes = "c.sic, c.sic_description" if coded else "NULL AS sic, NULL AS sic_description"
        rows = _rows(conn, "SELECT q.ticker, q.components, q.earnings_yield, q.return_on_capital, c.sector_class, "
                     f"{codes} FROM quality_scores q LEFT JOIN companies c ON c.ticker = q.ticker", ())
        delisted = delisted_reasons(conn)
    finally:
        conn.close()
    ranked = [row for row in rows if row["ticker"] not in delisted]
    for row in ranked:
        row["components"] = json.loads(row["components"] or "{}")
    ranks = rank_universe(ranked)
    for ticker, columns in industry_columns(ranked).items():
        ranks[ticker].update(columns)
    SQLiteStore(db_path=Path(db_path)).update_quality_ranks(
        {**{row["ticker"]: {} for row in rows}, **ranks}, ranked_at)
    return len(ranks)
