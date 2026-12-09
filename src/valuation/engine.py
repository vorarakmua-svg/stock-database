"""Valuation engine: run every model for a ticker, summarize, verdict.

``run_valuations`` produces exactly one ``ValuationResult`` per model (six
rows) so "not applicable" is always distinguishable from "never computed".
``intrinsic_summary`` collapses the applicable MEDIAN_MODELS into per-ticker
medians (stored — price-independent); ``verdict``/``upside_pct`` compare those
medians to a live price at read time. ``owner_earnings`` is excluded from that
median (see MEDIAN_MODELS) and carries its own ``owner_earnings_verdict``.
"""

import logging
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from ..exporters.sqlite_store import SQLiteStore
from ..scores import engine as scores_engine
from ..scores.engine import rank_all
from .history import compute_history, set_aside
from .history_inputs import load_history_inputs
from .indicators import INDICATORS, IndicatorResult, compute_indicators, load_indicator_inputs
from .inputs import ValuationInputs, load_inputs
from .listing import delisted_reasons
from .models import (
    ValuationResult,
    stale_basis_reason,
    value_dcf,
    value_ddm,
    value_graham,
    value_lynch,
    value_multiples,
    value_owner_earnings,
)

_MODEL_FNS: List[Tuple[str, Callable[[ValuationInputs], ValuationResult]]] = [
    ("dcf", value_dcf),
    ("ddm", value_ddm),
    ("graham", value_graham),
    ("lynch", value_lynch),
    ("multiples", value_multiples),
    ("owner_earnings", value_owner_earnings),
]

#: The models valued on filed per-share figures or a filed share count: N/A for a
#: foreign issuer whose ADS ratio can't be read. DDM (Yahoo's dividends per ADS) and
#: multiples (per-ADS prices over per-share EPS, times per-share EPS) don't depend on it.
_ON_FILED_PER_SHARE_BASIS = frozenset({"dcf", "graham", "lynch", "owner_earnings"})

#: The models whose values are averaged into the cross-model median that drives the
#: headline verdict, the upside column and the screener.
#:
#: ``owner_earnings`` is deliberately ABSENT. It discounts at the Treasury rate while
#: the others discount at a CAPM cost of equity; averaging the two averages two
#: incompatible views of risk, and because the Treasury-discounted value is roughly
#: twice as large it would silently drag every verdict toward "cheap" without the
#: reader understanding why. It carries its own verdict instead
#: (``owner_earnings_verdict``). A test enforces this.
MEDIAN_MODELS: Tuple[str, ...] = ("dcf", "ddm", "graham", "lynch", "multiples")

VERDICT_LABELS: Dict[Optional[str], str] = {
    "cheap": "Looks cheap",
    "fair": "Fairly valued",
    "expensive": "Looks expensive",
    None: "Not valued",
}


def run_valuations(inputs: ValuationInputs,
                   logger: Optional[logging.Logger] = None) -> List[ValuationResult]:
    """All six models for one ticker. A model crash becomes an N/A row."""
    log = logger or logging.getLogger(__name__)
    results: List[ValuationResult] = []
    for name, fn in _MODEL_FNS:
        if inputs.ads_unreadable and name in _ON_FILED_PER_SHARE_BASIS:
            # The filed per-share basis can't be put on the price's (BUG-076).
            results.append(ValuationResult(model=name, applicable=False, na_reason=inputs.ads_unreadable))
            continue
        try:
            results.append(fn(inputs))
            stale = stale_basis_reason(inputs, results[-1].basis_fiscal_year) if name != "ddm" else None
            if stale and results[-1].applicable:
                # A basis more than two fiscal years old beside today's price values nothing (Q8). DDM's basis is
                # the trailing year of Yahoo's payments, which is current.
                results[-1] = ValuationResult(model=name, applicable=False, na_reason=stale,
                                              basis_fiscal_year=results[-1].basis_fiscal_year)
                continue
            if inputs.ads_ratio != 1.0 and results[-1].applicable:
                # Per-share values are per ADS, as the price is (BUG-065).
                results[-1].assumptions["ads_ratio"] = inputs.ads_ratio
        except Exception as e:  # never abort the run for one model
            log.warning(f"{inputs.ticker}: {name} valuation failed: {e}")
            results.append(ValuationResult(
                model=name, applicable=False, na_reason=f"internal error: {e}"))
    return results


def delisted_results(reason: str) -> List[ValuationResult]:
    """A delisted company's six rows (``listing``, BUG-437): every model N/A for *reason*."""
    return [ValuationResult(model=name, applicable=False, na_reason=reason) for name, _ in _MODEL_FNS]


def intrinsic_summary(results: List[ValuationResult]) -> Dict[str, Any]:
    """Cross-model medians over the applicable MEDIAN_MODELS."""
    app = [r for r in results if r.applicable and r.model in MEDIAN_MODELS]
    if not app:
        return {"n_applicable": 0, "median_bear": None,
                "median_base": None, "median_bull": None}
    def median(values: List[Optional[float]]) -> Optional[float]:
        # A model can be applicable with one case N/A (Graham's bear with a loss year, BUG-007): the median is the
        # other models', or none.
        present = [v for v in values if v is not None]
        return statistics.median(present) if present else None

    return {
        "n_applicable": len(app),
        "median_bear": median([r.value_bear for r in app]),
        "median_base": median([r.value_base for r in app]),
        "median_bull": median([r.value_bull for r in app]),
    }


def verdict(median_bear: Optional[float], median_bull: Optional[float],
            price: Optional[float]) -> Optional[str]:
    """Where the live price sits vs the median fair-value range.

    Without a bear median (Graham alone with its bear N/A, BUG-007) a price above the bull median is still expensive;
    below it, cheap and fair can't be told apart (BUG-304). The screener's SQL filters read it the same way."""
    if median_bull is None or price is None or price <= 0:
        return None
    if median_bear is None:
        return "expensive" if price > median_bull else None
    if price < median_bear:
        return "cheap"
    if price > median_bull:
        return "expensive"
    return "fair"


def upside_pct(median_base: Optional[float],
               price: Optional[float]) -> Optional[float]:
    """(median base fair value - price) / price."""
    if median_base is None or price is None or price <= 0:
        return None
    return (median_base - price) / price


def owner_earnings_verdict(result: Optional[ValuationResult],
                           price: Optional[float]) -> Optional[str]:
    """Where the price sits against owner-earnings intrinsic value.

    Unlike the shared ``verdict``, the safety margin is applied to the PRICE: a
    business is only "cheap" when it trades below intrinsic value by the margin of
    safety, which is where Buffett puts the protection rather than in a padded
    discount rate.
    """
    if result is None or not result.applicable or result.value_base is None:
        return None
    if price is None or price <= 0:
        return None
    buy_below = result.assumptions.get("buy_below")
    if buy_below is None:
        return None
    if price < buy_below:
        return "cheap"
    if price > result.value_base:
        return "expensive"
    return "fair"


def compute_and_store(db_path: Union[str, Path],
                      tickers: Optional[List[str]] = None,
                      logger: Optional[logging.Logger] = None,
                      failures: Optional[Dict[str, str]] = None) -> int:
    """Compute and persist valuations for *tickers* (default: every company).

    Per-ticker failures are logged and skipped — a bad ticker never aborts
    the batch. Returns the number of tickers successfully stored. When
    *failures* is given, each ticker whose valuations weren't stored (their
    computation or their write failed) is put in it with why, for a caller
    that must report it rather than count it valued (BUG-163); the history,
    scores and indicators after them are isolated and aren't counted. A delisted
    company (``listing``) is set aside, whether in *tickers* or not, and counted
    only when in them.
    """
    log = logger or logging.getLogger(__name__)
    store = SQLiteStore(db_path=Path(db_path), logger=log)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        if tickers is None:
            try:
                tickers = [r["ticker"] for r in conn.execute(
                    "SELECT ticker FROM companies ORDER BY ticker").fetchall()]
            except sqlite3.OperationalError as e:
                log.warning(f"Cannot list companies for valuation: {e}")
                return 0
        computed_at = datetime.now(timezone.utc).isoformat()
        stored = 0
        # A delisted company is set aside (``listing``, BUG-437), in this run's tickers or not: a run over a tickers
        # file that dropped it would leave its valuations standing beside ranks that leave it out. One outside them
        # isn't counted among the run's.
        delisted = delisted_reasons(conn)
        requested = set(tickers)
        for ticker in list(tickers) + [t for t in delisted if t not in requested]:
            reason = delisted.get(ticker)
            try:
                results = (delisted_results(reason) if reason is not None
                           else run_valuations(load_inputs(conn, ticker), logger=log))
                summary = intrinsic_summary(results)
                store.export_valuations(ticker, results, summary, computed_at)
                if ticker in requested:
                    stored += 1
            except Exception as e:
                log.warning(f"Valuation failed for {ticker}: {e}")
                if failures is not None and ticker in requested:
                    failures[ticker] = str(e)
            # The valuation history is a separate indicator: its failure never blocks the valuations
            # above, and it touches none of their rows (docs/superpowers/specs/2026-10-21-valuation-
            # history-design.md).
            try:
                history = compute_history(load_history_inputs(conn, ticker))
                store.export_valuation_history(ticker, history if reason is None else set_aside(history, reason),
                                               computed_at)
            except Exception as e:
                log.warning(f"Valuation history failed for {ticker}: {e}")
            # The quality scores, after the history they read; likewise isolated
            # (docs/superpowers/specs/2026-10-21-quality-scores-design.md).
            try:
                scores_engine.store_ticker(conn, store, ticker, computed_at, delisted=reason)
            except Exception as e:
                log.warning(f"Quality scores failed for {ticker}: {e}")
                # The failure replaces the previous run's scores, so they aren't read as this run's (BUG-202); when
                # that write fails too (a locked database), they stay and the log says so.
                try:
                    scores_engine.store_failure(store, ticker, e, computed_at)
                except Exception as e2:
                    log.error(f"Storing the scores' failure for {ticker} failed too ({e2}): {ticker}'s previous "
                              "scores stay")
            # The other valuation indicators: display-only like owner earnings (never in MEDIAN_MODELS, the verdicts
            # or the upside), after the scores whose figures they read; likewise isolated
            # (docs/superpowers/specs/2026-10-24-valuation-tools-market-design.md).
            try:
                indicators = (compute_indicators(load_indicator_inputs(conn, ticker)) if reason is None
                              else [IndicatorResult(indicator=name, applicable=False, na_reason=reason)
                                    for name in INDICATORS])
                store.export_valuation_indicators(ticker, indicators, computed_at)
            except Exception as e:
                log.warning(f"Valuation indicators failed for {ticker}: {e}")
        # The ranks are percentiles across every stored company, so any run re-ranks them all.
        try:
            rank_all(db_path, computed_at)
        except Exception as e:
            log.warning(f"Quality ranks failed: {e}")
        return stored
    finally:
        conn.close()
