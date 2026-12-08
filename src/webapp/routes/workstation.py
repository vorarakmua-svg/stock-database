"""The per-stock workstation page (``/stocks/{ticker}``) and its function tabs.

Reuses the ``templates`` instance from ``routes.pages`` (single Jinja2Templates
environment for the whole app — see that module's docstring). Tabs not yet
implemented here (FA/ERN/STAT/HP/DVD/HDS/INS) still render as buttons in the
tab bar; clicking them 404s until their tasks land.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from ...fetchers.stock_data_fetcher import (
    NO_ANNUAL_FINANCIALS,
    NO_QUARTERLY_FINANCIALS,
    REPORT_WITHOUT_FACTS,
    STALE_ANNUAL_FINANCIALS,
)
from ...new_york import taken_before_close
from ...ownership.portfolio import share_classes
from ...universe.industries import sic_label
from ...valuation.assumptions import DISCOUNT_SPREAD, GROWTH_CAP
from ...valuation.engine import VERDICT_LABELS, owner_earnings_verdict, upside_pct, verdict
from ...valuation.history import HISTORICAL_VALUE_CUTOFFS, METRICS, historical_value_label
from ...valuation.inputs import _drop_spin_off_dividends
from ...valuation.models import ValuationResult, dcf_per_share
from ..dependencies import get_job_manager, get_reader, get_settings
from ..formatting import (
    fmt_bar_price,
    fmt_count,
    fmt_money,
    fmt_mult,
    fmt_pct,
    fmt_price,
    fmt_raw2,
    fmt_signed_price,
    fmt_value,
)
from ..gurus import gurus_holding, has_gurus
from ..insiders import insider_view
from ..jobs import CollectionJobManager
from ..quality import GROWTH_SPANS, RANK_LABELS, _json, quality_view
from ..repository import Reader
from ..settings import WebSettings
from ..valuation_indicators import indicators_view
from .gurus import holder_rows
from .pages import _STATEMENT_ROWS, _build_statement_display, templates
from .stocks_api import VALID_RANGES, range_anchor, resolve_range_start

router = APIRouter()

#: A string that could plausibly be a ticker symbol. Anything else 404s rather
#: than being sent to SEC/Yahoo.
_TICKER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]{0,5}$")

# (label, code, key) for every function tab in the workstation tab bar. Order
# matters — it's the order the buttons render in. `label` is the friendly name
# shown first, `code` is the terminal-style abbreviation shown in a `.tab-code`
# span alongside it (e.g. "Overview DES"), `key` is the fragment-route key.
TABS: List[Tuple[str, str, str]] = [
    ("Overview", "DES", "des"),
    ("Chart", "GP", "gp"),
    ("Financials", "FA", "fa"),
    ("Earnings", "ERN", "ern"),
    ("Statistics", "STAT", "stat"),
    ("History", "HP", "hp"),
    ("Dividends", "DVD", "dvd"),
    ("Holders", "HDS", "hds"),
    ("Insiders", "INS", "ins"),
    ("Valuation", "VAL", "val"),
]
_TAB_KEYS = frozenset(key for _, _, key in TABS)

_GP_RANGES: List[str] = ["1M", "3M", "6M", "YTD", "1Y", "5Y", "MAX"]
_GP_INDICATORS: List[Tuple[str, str]] = [
    ("ma50", "MA50"),
    ("ma200", "MA200"),
    ("rsi", "RSI"),
    ("macd", "MACD"),
]
_BENCHMARK_TICKER = "^GSPC"
_BENCHMARK_LABEL = "S&P 500"


# ---------------------------------------------------------------------------
# Page: /stocks/{ticker}
# ---------------------------------------------------------------------------


@router.get("/stocks/{ticker}", response_class=HTMLResponse)
def stock_page(
    ticker: str,
    request: Request,
    tab: str = "des",
    r: Reader = Depends(get_reader),
    settings: WebSettings = Depends(get_settings),
) -> Any:
    """The workstation shell: header strip + tab bar. 404 if *ticker* is unknown.

    ``?tab=`` picks which tab fires on page load (``hx-trigger="load"``); an
    unrecognized value falls back to ``des`` rather than erroring.

    An unknown-but-plausible ticker (matches ``_TICKER_RE``) gets offered a
    fetch page instead of a dead-end 404, but only when collection is
    enabled — otherwise there is no working ``UPDATE DATA`` button behind it.
    """
    company = r.get_company(ticker)
    if company is None:
        symbol = ticker.strip().upper()
        if settings.allow_collection and _TICKER_RE.match(symbol):
            # Not in the database, but fetchable — offer to fetch it instead
            # of dead-ending. Still a 404: the resource genuinely isn't here.
            return templates.TemplateResponse(
                request,
                "fetch_ticker.html",
                {"request": request, "ticker": symbol},
                status_code=404,
            )
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")
    active_tab = tab if tab in _TAB_KEYS else "des"
    return templates.TemplateResponse(
        request,
        "stock.html",
        {
            "request": request,
            "company": company,
            "ticker": ticker,
            "tabs": TABS,
            "active_tab": active_tab,
        },
    )


# ---------------------------------------------------------------------------
# UPDATE DATA fragment: submit a single-ticker collection job
# ---------------------------------------------------------------------------


@router.post("/ui/stocks/{ticker}/update", response_class=HTMLResponse)
def update_ticker_fragment(
    ticker: str,
    request: Request,
    manager: CollectionJobManager = Depends(get_job_manager),
    settings: WebSettings = Depends(get_settings),
) -> Any:
    """Submit a single-ticker collection job and return the status fragment.

    Deliberately does NOT require the ticker to exist in the database — this
    same route fetches brand-new tickers (see the unknown-ticker page). The
    job runner recomputes valuations after export, so one click updates
    everything.
    """
    if not settings.allow_collection:
        return HTMLResponse("<p>Collection is disabled.</p>", status_code=409)
    symbol = ticker.strip().upper()
    if not _TICKER_RE.match(symbol):
        raise HTTPException(status_code=404, detail=f"Not a ticker: {ticker}")
    job_id = manager.submit(
        tickers=[symbol], years_back=None, include_yahoo=True, include_sec=True,
    )
    job = manager.get(job_id)
    return templates.TemplateResponse(
        request,
        "fragments/job_status.html",
        {"request": request, "job": job, "terminal": False},
    )


# ---------------------------------------------------------------------------
# DES fragment
# ---------------------------------------------------------------------------


def _range_marker_pct(
    price: Optional[float], low: Optional[float], high: Optional[float]
) -> Optional[float]:
    """Position (0..100) of *price* within [*low*, *high*] for the 52-wk marker.

    ``None`` if any input is missing or the range is degenerate (high == low).
    """
    if price is None or low is None or high is None or high == low:
        return None
    pct = (price - low) / (high - low) * 100.0
    return max(0.0, min(100.0, pct))


@router.get("/ui/stocks/{ticker}/des", response_class=HTMLResponse)
def des_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
    settings: WebSettings = Depends(get_settings),
) -> Any:
    """DES panel: quote header, summary grid, description with the SEC's SIC industry, officers, next earnings."""
    profile = r.profile(ticker)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    quote = r.quote(ticker)
    analyst = r.analyst_snapshot(ticker)

    change = quote.get("change") if quote else None
    if change is None:
        change_class = "flat"
    else:
        change_class = "up" if change >= 0 else "down"

    fifty_two_low = quote.get("fifty_two_week_low") if quote else None
    fifty_two_high = quote.get("fifty_two_week_high") if quote else None
    current_price = quote.get("current_price") if quote else None
    marker_pct = _range_marker_pct(current_price, fifty_two_low, fifty_two_high)

    val_summary = r.valuation_summary(ticker)
    val_verdict = verdict(
        val_summary.get("median_bear") if val_summary else None,
        val_summary.get("median_bull") if val_summary else None,
        current_price,
    )

    summary: Dict[str, str] = {
        "open": fmt_price(quote.get("open") if quote else None),
        "day_low": fmt_price(quote.get("day_low") if quote else None),
        "day_high": fmt_price(quote.get("day_high") if quote else None),
        "fifty_two_low": fmt_price(fifty_two_low),
        "fifty_two_high": fmt_price(fifty_two_high),
        "volume": fmt_count(quote.get("volume") if quote else None),
        "avg_volume": fmt_count(quote.get("avg_volume") if quote else None),
        "market_cap": fmt_money(quote.get("market_cap") if quote else None),
        "pe_trailing": fmt_mult(quote.get("pe_trailing") if quote else None),
        "pe_forward": fmt_mult(quote.get("pe_forward") if quote else None),
        "eps": fmt_raw2(quote.get("eps_trailing") if quote else None),
        "beta": fmt_raw2(quote.get("beta") if quote else None),
        "dividend_yield": fmt_pct(quote.get("dividend_yield") if quote else None),
        "ex_dividend_date": (quote.get("ex_dividend_date") if quote else None) or "—",
    }

    return templates.TemplateResponse(
        request,
        "fragments/des.html",
        {
            "request": request,
            "ticker": ticker,
            "company": profile["company"],
            "officers": profile["officers"],
            "quote": quote,
            "price_fmt": fmt_price(current_price),
            "change_fmt": fmt_price(change),
            "change_pct_fmt": fmt_pct(quote.get("change_pct") if quote else None),
            "change_class": change_class,
            "post_market_fmt": (
                fmt_price(quote.get("post_market_price")) if quote else None
            ),
            "has_post_market": bool(quote and quote.get("post_market_price") is not None),
            "collected_at": (quote.get("collected_at") if quote else None),
            "marker_pct": marker_pct,
            "summary": summary,
            "description": profile["company"].get("description"),
            # The SEC's industry (Milestone 5): "SIC 3571 Electronic Computers", None where no code is stored.
            "sic_label": sic_label(profile["company"].get("sic"), profile["company"].get("sic_description")),
            "earnings_date": analyst.get("earnings_date") if analyst else None,
            "allow_quote_refresh": settings.allow_quote_refresh,
            "val_verdict": val_verdict,
            "val_verdict_label": VERDICT_LABELS[val_verdict],
            "val_upside_fmt": fmt_pct(upside_pct(
                val_summary.get("median_base") if val_summary else None,
                current_price,
            )),
        },
    )


# ---------------------------------------------------------------------------
# Quote-refresh poll fragment (Task 10)
# ---------------------------------------------------------------------------


@router.get("/ui/stocks/{ticker}/refresh-status/{job_id}", response_class=HTMLResponse)
def refresh_status_fragment(
    ticker: str,
    job_id: str,
    request: Request,
    manager: CollectionJobManager = Depends(get_job_manager),
) -> Any:
    """Quote-refresh poll fragment for the DES REFRESH button.

    Polled (via ``htmx.ajax`` kicked off from the button's response handler,
    then self-polling) until the job reaches a terminal state; ``done``
    triggers a DES panel reload, ``error`` shows the failure message. See
    ``templates/fragments/refresh_status.html`` for exactly how polling stops.
    """
    job = manager.get(job_id)
    if job is None:
        return HTMLResponse(
            '<div id="refresh-status">Refresh job not found.</div>', status_code=404
        )
    terminal = job.state in ("done", "error")
    # The job's tickers and its errors are keyed by the stored upper-case form, so the lookup is too (BUG-056).
    ticker = ticker.strip().upper()
    return templates.TemplateResponse(
        request,
        "fragments/refresh_status.html",
        {"request": request, "ticker": ticker, "job": job, "terminal": terminal},
    )


# ---------------------------------------------------------------------------
# GP fragment
# ---------------------------------------------------------------------------


def _split_csv_params(values: List[str]) -> List[str]:
    """Flatten HTMX/query-string values that may be comma-joined or repeated.

    Accepts either ``["ma50,rsi"]`` (one comma-joined value) or
    ``["ma50", "rsi"]`` (repeated query params) — both are common depending on
    whether the request came from a single-value link or a multi-select/
    multi-checkbox form submission.
    """
    result: List[str] = []
    for value in values:
        result.extend(part.strip() for part in value.split(",") if part.strip())
    return result


@router.get("/ui/stocks/{ticker}/gp", response_class=HTMLResponse)
def gp_fragment(
    ticker: str,
    request: Request,
    range: str = "1Y",  # noqa: A002 - matches the public query-param name
    type: str = "line",  # noqa: A002 - matches the public query-param name
    r: Reader = Depends(get_reader),
) -> Any:
    """GP panel: range/type/indicator/compare controls + the ``renderGP`` chart hook."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    resolved_range = range if range in VALID_RANGES else "1Y"
    chart_type = type if type in ("line", "candle") else "line"

    raw_indicators = _split_csv_params(request.query_params.getlist("ind"))
    raw_compare = _split_csv_params(request.query_params.getlist("compare"))

    companies = r.list_companies(limit=1000)
    compare_options = [
        (c["ticker"], c.get("company_name") or c["ticker"])
        for c in companies
        if c["ticker"] != ticker
    ]

    # Whitelist: only known indicator keys / known comparison tickers may flow
    # into cfg (and from there into the inline <script> below). Unknown tokens
    # are silently dropped rather than rejected — this is a reflected-input
    # surface (query params rendered back into HTML/JSON), so anything not on
    # the allowed set must never reach the template.
    _valid_indicator_keys = frozenset(key for key, _ in _GP_INDICATORS)
    _valid_compare_tickers = frozenset(
        [_BENCHMARK_TICKER] + [t for t, _ in compare_options]
    )
    indicators = [i for i in raw_indicators if i in _valid_indicator_keys]
    compare = [c for c in raw_compare if c in _valid_compare_tickers]

    cfg = {
        "ticker": ticker,
        "range": resolved_range,
        "chartType": chart_type,
        "indicators": indicators,
        "compare": compare,
    }

    return templates.TemplateResponse(
        request,
        "fragments/gp.html",
        {
            "request": request,
            "ticker": ticker,
            "range": resolved_range,
            "range_options": _GP_RANGES,
            "chart_type": chart_type,
            "indicator_options": _GP_INDICATORS,
            "indicators": indicators,
            "compare": compare,
            "compare_options": compare_options,
            "benchmark_ticker": _BENCHMARK_TICKER,
            "benchmark_label": _BENCHMARK_LABEL,
            # Defense in depth: json.dumps doesn't escape "</", so a literal
            # "</script>" inside a whitelisted-but-still-attacker-influenced
            # string (e.g. a ticker name) could break out of the inline
            # <script> block in gp.html. The escaped sequence is still valid
            # JSON and inert once parsed.
            "cfg_json": json.dumps(cfg).replace("</", "<\\/"),
        },
    )


# ---------------------------------------------------------------------------
# FA fragment
# ---------------------------------------------------------------------------


def _stored_years_note(note: str, ticker: str, years: List[Dict[str, Any]], collected_at: Optional[str]) -> str:
    """The collection's "no annual financials" *note*, reworded for a company that has stored years: this collection
    got none (and why, as the note said it), and the years shown are from earlier ones, dated (BUG-068). *years* are
    the stored annual rows, newest first."""
    reason = note.partition("): ")[2]
    first, last = years[-1]["fiscal_year"], years[0]["fiscal_year"]
    span = f"FY{first}" if first == last else f"FY{first} to FY{last}"
    ended = years[0].get("period_end")
    when = f" ({collected_at[:10]})" if collected_at else ""
    return (f"SEC EDGAR: this collection{when} got no annual financials for {ticker}"
            f"{': ' + reason if reason else ''}. The {len(years)} fiscal year{'' if len(years) == 1 else 's'} shown, "
            f"{span}{f' (the latest ended {ended})' if ended else ''}, {'is' if len(years) == 1 else 'are'} from "
            f"earlier collections.")


def _sec_gap_notes(r: Reader, ticker: str) -> List[str]:
    """Why the latest collection got no annual financials from SEC, why they stop
    years ago (BUG-066), and which report the SEC's companyfacts lack so far (BUG-251, BUG-283), and why a foreign
    issuer has no quarters (BUG-058), as far as it said:
    each of them, since one doesn't explain the other (BUG-322). Where years are stored, the first says the figures
    are from earlier collections rather than that there are none (BUG-068)."""
    notes = [w for w in r.latest_run_warnings(ticker)
             if w.startswith((NO_ANNUAL_FINANCIALS, STALE_ANNUAL_FINANCIALS, REPORT_WITHOUT_FACTS,
                              NO_QUARTERLY_FINANCIALS))]
    if any(n.startswith(NO_ANNUAL_FINANCIALS) for n in notes):
        years = r.annual_financials(ticker)
        if years:
            collected_at = (r.latest_run(ticker) or {}).get("collected_at")
            notes = [_stored_years_note(n, ticker, years, collected_at) if n.startswith(NO_ANNUAL_FINANCIALS) else n
                     for n in notes]
    return notes


@router.get("/ui/stocks/{ticker}/fa", response_class=HTMLResponse)
def fa_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """FA panel: inner period tabs + the annual statement table, pre-rendered.

    Reuses ``pages._build_statement_display`` — the exact helper backing
    ``/ui/companies/{ticker}/statements`` — to build the initial (annual)
    table server-side so it's present on first render, not only after an
    HTMX-driven follow-up request. Clicking a period tab swaps ``#fa-statements``
    via that SAME existing fragment endpoint; there is no second copy of the
    statement-building logic.
    """
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    rows_data = r.annual_financials(ticker)
    columns, display_rows = _build_statement_display(
        rows_data, "fiscal_year", _STATEMENT_ROWS
    )
    return templates.TemplateResponse(
        request,
        "fragments/fa.html",
        {
            "request": request,
            "ticker": ticker,
            "columns": columns,
            "rows": display_rows,
            "gap_notes": _sec_gap_notes(r, ticker),
        },
    )


# ---------------------------------------------------------------------------
# STAT fragment
# ---------------------------------------------------------------------------

# (label, key, kind) — kind "raw2" is handled as fmt_raw2 (bare 2dp, no
# suffix); everything else dispatches through fmt_value. Share counts are
# "count": B/M/K without a currency, as everywhere in the app (BUG-136).
_STAT_PROFITABILITY: List[Tuple[str, str, str]] = [
    ("Gross margin", "gross_margin", "pct"),
    ("Operating margin", "operating_margin", "pct"),
    ("Net margin", "net_margin", "pct"),
    ("EBITDA margin", "ebitda_margin", "pct"),
    ("ROA", "roa", "pct"),
    ("ROE", "roe", "pct"),
    ("ROIC", "roic", "pct"),
]

_STAT_LEVERAGE: List[Tuple[str, str, str]] = [
    # Yahoo's debtToEquity is a percent (AAPL's 78.4 is 0.784 times equity), which a
    # multiple's format read as 78.4x (BUG-135).
    ("Debt/Equity", "debt_to_equity", "percent"),
    ("Current ratio", "current_ratio", "mult"),
    ("Quick ratio", "quick_ratio", "mult"),
    ("Interest coverage", "interest_coverage", "mult"),
    ("Debt/EBITDA", "debt_to_ebitda", "mult"),
]

_STAT_VALUATION: List[Tuple[str, str, str]] = [
    ("P/E (trailing)", "pe_trailing", "mult"),
    ("P/E (forward)", "pe_forward", "mult"),
    ("PEG ratio", "peg_ratio", "mult"),
    ("Price/Sales", "price_to_sales", "mult"),
    ("Price/Book", "price_to_book", "mult"),
    ("EV/EBITDA", "ev_to_ebitda", "mult"),
]

_STAT_SHARES: List[Tuple[str, str, str]] = [
    ("Shares outstanding", "shares_outstanding", "count"),
    ("Float shares", "float_shares", "count"),
    ("Shares short", "shares_short", "count"),
    ("Short ratio (days to cover)", "short_ratio", "raw2"),
    ("Short % of float", "short_percent_of_float", "pct"),
    ("Insider %", "insider_percent", "pct"),
    ("Institutional %", "institutional_percent", "pct"),
]


def _build_stat_rows(
    source: Dict[str, Any], spec: List[Tuple[str, str, str]]
) -> List[Dict[str, str]]:
    """Format a fixed set of (label, key, kind) rows from *source*.

    Unlike the multi-period statement table, a dense single-value grid never
    omits a label just because its value is missing — every row always
    renders, with ``fmt_value``/``fmt_raw2`` turning ``None`` into "—".
    """
    rows: List[Dict[str, str]] = []
    for label, key, kind in spec:
        value = source.get(key)
        formatted = fmt_raw2(value) if kind == "raw2" else fmt_value(value, kind)
        rows.append({"label": label, "key": key, "value": formatted, "note": ""})
    return rows


def _stat_empty_notes(r: Reader, ticker: str, latest: Dict[str, Any]) -> Dict[str, str]:
    """Why the ROIC and Debt/EBITDA cards are empty where the Quality section below has a figure or a reason (BUG-204).

    The cards read ``metrics_annual`` as filed, which has no total debt for a filer tagging none; the scores read such
    a filer as debt-free (BUG-190), so the section shows its ROIC and a debt / EBITDA of 0. The card says so, with that
    figure, or gives the scores' reason for having no ROIC. Only for the fiscal year both describe."""
    row = r.quality_scores(ticker)
    if row is None or row.get("fiscal_year") is None or row["fiscal_year"] != latest.get("fiscal_year"):
        return {}
    reason = ("no debt figure filed; the Quality section below reads it as none" if latest.get("total_debt") is None
              else "not stored; the Quality section below reads")
    notes: Dict[str, str] = {}
    if latest.get("roic") is None:
        if row.get("roic") is not None:
            notes["roic"] = f"{reason}: {fmt_pct(row['roic'])}"
        elif _json(row.get("na_reasons")).get("roic"):
            notes["roic"] = _json(row["na_reasons"])["roic"]
    if latest.get("debt_to_ebitda") is None and row.get("debt_to_ebitda") is not None:
        notes["debt_to_ebitda"] = f"{reason}: {fmt_mult(row['debt_to_ebitda'])}"
    return notes


@router.get("/ui/stocks/{ticker}/stat", response_class=HTMLResponse)
def stat_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """STAT panel: dense profitability/leverage/valuation/share-stats grid."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    quote = r.quote(ticker) or {}
    metrics_rows = r.annual_metrics(ticker, years_back=1)
    latest_metrics = metrics_rows[0] if metrics_rows else {}
    # Disjoint field names between market_snapshots and metrics_annual, so
    # merge order doesn't matter — this just lets every row spec below read
    # from one dict regardless of which table its key actually lives in.
    merged: Dict[str, Any] = {**quote, **latest_metrics}
    notes = _stat_empty_notes(r, ticker, latest_metrics)
    sections = {name: _build_stat_rows(merged, spec) for name, spec in (
        ("profitability", _STAT_PROFITABILITY), ("leverage", _STAT_LEVERAGE), ("valuation", _STAT_VALUATION),
        ("shares", _STAT_SHARES))}
    for rows in sections.values():
        for row in rows:
            row["note"] = notes.get(row["key"], "")

    return templates.TemplateResponse(
        request,
        "fragments/stat.html",
        {
            "request": request,
            "ticker": ticker,
            **sections,
        },
    )


# ---------------------------------------------------------------------------
# ERN fragment
# ---------------------------------------------------------------------------


@router.get("/ui/stocks/{ticker}/ern", response_class=HTMLResponse)
def ern_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """ERN panel: earnings-surprise history + renderERN chart, analyst
    target range / recommendation gauge / growth / next earnings date.
    """
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    history = r.earnings_history(ticker)
    analyst = r.analyst_snapshot(ticker)
    quote = r.quote(ticker)

    earnings_rows: List[Dict[str, str]] = []
    for row in history:
        surprise = row.get("surprise_pct")
        if surprise is None:
            surprise_class = "flat"
            surprise_fmt = "—"
        else:
            surprise_class = "up" if surprise >= 0 else "down"
            surprise_fmt = f"{surprise:+.1f}%"
        earnings_rows.append(
            {
                "quarter": str(row.get("quarter", "")),
                "estimate": fmt_raw2(row.get("eps_estimate")),
                "actual": fmt_raw2(row.get("eps_actual")),
                "surprise": surprise_fmt,
                "surprise_class": surprise_class,
            }
        )

    # earnings_history stores surprise_pct as an already-scaled percentage
    # (e.g. -8.7 meaning -8.7%), unlike the 0..1 fractions fmt_pct expects
    # elsewhere — hence the bespoke f"{:+.1f}%" formatting above instead of
    # fmt_pct.
    ern_cfg = {
        "quarters": [row.get("quarter") for row in history],
        "estimates": [row.get("eps_estimate") for row in history],
        "actuals": [row.get("eps_actual") for row in history],
    }

    target_low = analyst.get("target_price_low") if analyst else None
    target_mean = analyst.get("target_price_mean") if analyst else None
    target_median = analyst.get("target_price_median") if analyst else None
    target_high = analyst.get("target_price_high") if analyst else None
    current_price = quote.get("current_price") if quote else None
    recommendation_mean = analyst.get("recommendation_mean") if analyst else None
    number_of_analysts = analyst.get("number_of_analysts") if analyst else None

    return templates.TemplateResponse(
        request,
        "fragments/ern.html",
        {
            "request": request,
            "ticker": ticker,
            "earnings_rows": earnings_rows,
            # Same XSS defense-in-depth as gp_fragment's cfg_json: json.dumps
            # doesn't escape "</", so any string value winding up in here
            # (there is none from user input today — only DB-derived numbers
            # and dates — but this keeps the inline-<script> pattern uniform
            # and safe against future fields) gets the closing tag escaped.
            "ern_cfg_json": json.dumps(ern_cfg).replace("</", "<\\/"),
            "target_low_fmt": fmt_price(target_low),
            "target_mean_fmt": fmt_price(target_mean),
            "target_median_fmt": fmt_price(target_median),
            "target_high_fmt": fmt_price(target_high),
            "price_marker_pct": _range_marker_pct(current_price, target_low, target_high),
            "mean_marker_pct": _range_marker_pct(target_mean, target_low, target_high),
            "recommendation_mean_fmt": fmt_raw2(recommendation_mean),
            "gauge_marker_pct": _range_marker_pct(recommendation_mean, 1.0, 5.0),
            "number_of_analysts": number_of_analysts,
            "earnings_growth_fmt": fmt_pct(analyst.get("earnings_growth") if analyst else None),
            "revenue_growth_fmt": fmt_pct(analyst.get("revenue_growth") if analyst else None),
            "earnings_date": (analyst.get("earnings_date") if analyst else None),
        },
    )


# ---------------------------------------------------------------------------
# HP fragment
# ---------------------------------------------------------------------------


#: HP's flags: what a row's note says (``hp.html`` shows the key under the table).
BAR_FLAGS = {
    "partial": "Partial: taken before the close or inconsistent (open or close outside the day's range)",
    "placeholder": "Placeholder: no trades recorded (no price, or a flat bar without volume)",
}


def _now_utc() -> datetime:
    """The clock the HP table reads when no collection says when its bars were stored: a seam tests pin (as
    ``stocks_api._today``)."""
    return datetime.now(timezone.utc)


def _inconsistent(bar: Dict[str, Any]) -> bool:
    """True for a bar whose open or close lies outside its low-high range (so is any bar whose high is below its
    low): one taken from two moments, CVS's last bar opening at 105.00 above its high of 104.94. A 1e-6 slack covers
    float noise."""
    o, h, low, c = (bar.get(k) for k in ("open", "high", "low", "close"))
    if o is None or h is None or low is None or c is None:
        return False
    slack = 1e-6 * abs(h)
    return any(p > h + slack or p < low - slack for p in (o, c))


def bar_flag(bar: Dict[str, Any], newest: bool, taken: datetime) -> Optional[str]:
    """How the HP table marks *bar*: ``"placeholder"`` for a bar without a price (no close, or zero) or a flat bar
    without volume (every price equal, volume 0: a day the feed filled in), ``"partial"`` for the ticker's newest bar
    when it was *taken* (when the latest collection that stored it ran: ``Reader.bars_stored_at``, else now) before
    its session's close, 16:00 in New York on its date, or when its open or close lies outside its range; else None.

    A partial day's volume is a fraction of the day's (112 of 128 last bars of a copy collected at 11:00-12:00 had
    14-60% of the 20-day median) and CVS's last bar opened above its high (BUG-156). Such a bar stays partial after
    the close, until a later collection stores the day again (BUG-351).
    """
    prices = [bar.get(k) for k in ("open", "high", "low", "close")]
    close = bar.get("close")
    if close is None or close <= 0:
        return "placeholder"
    if not bar.get("volume") and len(set(prices)) == 1:
        return "placeholder"
    if newest:
        if taken_before_close(str(bar.get("date")), taken):
            return "partial"
        if _inconsistent(bar):
            return "partial"
    return None


@router.get("/ui/stocks/{ticker}/hp", response_class=HTMLResponse)
def hp_fragment(
    ticker: str,
    request: Request,
    range: str = "1Y",  # noqa: A002 - matches the public query-param name
    r: Reader = Depends(get_reader),
) -> Any:
    """HP panel: OHLCV table newest-first + range buttons + CSV download link.

    Reuses ``stocks_api.resolve_range_start`` for range->start-date resolution
    (no duplicate range math), counted back from the ticker's last bar
    (``range_anchor``, BUG-151), and validates ``range`` against the same
    ``VALID_RANGES`` set the GP route uses — an unknown value silently falls
    back to ``1Y`` rather than being echoed back raw or erroring.
    """
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    resolved_range = range if range in VALID_RANGES else "1Y"
    start = resolve_range_start(resolved_range, range_anchor(r, ticker))
    start_iso = start.isoformat() if start is not None else None
    bars = r.price_bars(ticker, start=start_iso)

    # price_bars() is ascending by date; the HP table reads newest-first.
    # Each bar says what it is (BUG-156): a partial or placeholder row is marked, not an ordinary one; the CSV and
    # the chart carry the same bars. A price under $1 has four decimals, a zero price and a zero volume read "—".
    # The newest bar was taken when the latest collection that stored it ran (BUG-351); without one, it was taken
    # no later than now.
    stored = r.bars_stored_at(ticker)
    taken = stored if stored is not None else _now_utc()
    rows = [
        {
            "date": b["date"],
            "open": fmt_bar_price(b.get("open")),
            "high": fmt_bar_price(b.get("high")),
            "low": fmt_bar_price(b.get("low")),
            "close": fmt_bar_price(b.get("close")),
            "volume": fmt_count(b.get("volume") or None),  # a share count (BUG-136)
            "flag": bar_flag(b, i == 0, taken),
        }
        for i, b in enumerate(reversed(bars))
    ]

    return templates.TemplateResponse(
        request,
        "fragments/hp.html",
        {
            "request": request,
            "ticker": ticker,
            "range": resolved_range,
            "range_options": _GP_RANGES,
            "rows": rows,
            "flag_notes": BAR_FLAGS,
            "flags": [(f, BAR_FLAGS[f]) for f in BAR_FLAGS if any(row["flag"] == f for row in rows)],
            # the daily bars the table lists: the CSV's default interval resamples by range (BUG-150)
            "csv_href": f"/api/export/stock/{ticker}/bars.csv?range={resolved_range}&interval=1d",
        },
    )


# ---------------------------------------------------------------------------
# DVD fragment
# ---------------------------------------------------------------------------


def _annual_dividend_sums(events: List[Dict[str, Any]]) -> Dict[int, float]:
    """Sum dividend ``amount`` by calendar year from ascending ``dividend_events``.

    Mirrors the year-bucketing step in ``yahoo_handler._get_dividend_history``
    (``dividends.resample('YE').sum()``), computed directly from event rows
    already read from the DB rather than a full daily-indexed series.

    ``resample('YE')`` produces one bin per calendar year across the FULL
    span from the first to the last dividend payment — years with no
    payments (a lapsed/suspended dividend) still appear as a ``0.0`` bin.
    To match that exactly, every year in the inclusive range
    ``min(year)..max(year)`` is present in the returned dict, defaulting to
    ``0.0`` when no event fell in that year. Without this fill, a gap year
    would simply be absent, shrinking the apparent span and diverging from
    the handler's CAGR/consistency math.
    """
    sums: Dict[int, float] = {}
    for event in events:
        raw_date = event.get("date")
        amount = event.get("amount")
        if not raw_date or amount is None:
            continue
        year = int(str(raw_date)[:4])
        sums[year] = sums.get(year, 0.0) + float(amount)
    if not sums:
        return sums
    min_year, max_year = min(sums), max(sums)
    return {year: sums.get(year, 0.0) for year in range(min_year, max_year + 1)}


def _spin_off_days(events: List[Dict[str, Any]], splits: List[Dict[str, Any]]) -> Set[str]:
    """The days of *events* whose "dividend" is a spin-off Yahoo records as one (DHR 2016's $24.56 for Fortive): the
    valuation's rule (``inputs._drop_spin_off_dividends``, BUG-011), which needs the same day's price factor in
    *splits* too (BUG-019)."""
    paid = [(str(e["date"])[:10], float(e["amount"])) for e in events
            if e.get("date") and isinstance(e.get("amount"), (int, float))]
    kept = {day for day, _ in _drop_spin_off_dividends(paid, [(str(s["date"])[:10], s["ratio"]) for s in splits
                                                               if s.get("date") and s.get("ratio")])}
    return {day for day, _ in paid if day not in kept}


def _dividend_cagr(annual_sums: Dict[int, float]) -> Optional[float]:
    """Dividend CAGR, using the SAME formula as ``_get_dividend_history``.

    ``(last_positive_year / first_positive_year) ** (1 / years) - 1``, where
    ``years = len(annual_sums) - 1`` (the handler's divisor — the number of
    years spanned by the annual series, not the count of positive years) and
    first/last are the amounts of the first/last calendar years with a
    positive sum. ``None`` if fewer than 2 years of data, there are no
    positive years, or the guard (``first_year > 0 and years > 0``) fails.
    """
    if len(annual_sums) < 2:
        return None
    positive_years = sorted(year for year, amount in annual_sums.items() if amount > 0)
    if not positive_years:
        return None
    first_year_amount = annual_sums[positive_years[0]]
    last_year_amount = annual_sums[positive_years[-1]]
    years = len(annual_sums) - 1
    if first_year_amount > 0 and years > 0:
        return (last_year_amount / first_year_amount) ** (1 / years) - 1
    return None


def _dividend_consistency(annual_sums: Dict[int, float]) -> Optional[float]:
    """Share of consecutive positive-dividend years that did not decrease.

    Mirrors ``_get_dividend_history``'s ``dividend_consistency``: among
    calendar years with a positive sum (chronological order), the fraction
    where ``amount[i] >= amount[i - 1]``. ``None`` if fewer than 2 years of
    data overall, or fewer than 2 positive years.
    """
    if len(annual_sums) < 2:
        return None
    positive_years = sorted(year for year, amount in annual_sums.items() if amount > 0)
    annual_list = [annual_sums[year] for year in positive_years]
    if len(annual_list) <= 1:
        return None
    increases = sum(
        1 for i in range(1, len(annual_list)) if annual_list[i] >= annual_list[i - 1]
    )
    return increases / (len(annual_list) - 1)


def _fmt_split_ratio(ratio: Optional[float]) -> str:
    """Format a split ratio as e.g. ``2.00 : 1``; ``None`` -> "—"."""
    if ratio is None:
        return "—"
    return f"{ratio:.2f} : 1"


@router.get("/ui/stocks/{ticker}/dvd", response_class=HTMLResponse)
def dvd_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """DVD panel: dividend stats header, annual bar chart, payments + splits tables.

    CAGR/consistency are computed here from ``dividend_events`` with the SAME
    formulas ``yahoo_handler._get_dividend_history`` uses on the raw yfinance
    series (see ``_dividend_cagr``/``_dividend_consistency`` above) — re-derived
    from what's already in the DB, not re-fetched from Yahoo, less the spin-offs Yahoo records as
    dividends (``_spin_off_days``), which the table marks and the totals leave out (BUG-019).
    """
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    quote = r.quote(ticker) or {}
    events = r.dividend_events(ticker)
    raw_splits = r.split_events(ticker)
    spin_offs = _spin_off_days(events, raw_splits)
    # The year totals, CAGR and consistency count cash dividends only, as the valuation does (BUG-011, BUG-019).
    annual_sums = _annual_dividend_sums([e for e in events if str(e.get("date"))[:10] not in spin_offs])
    cagr = _dividend_cagr(annual_sums)
    consistency = _dividend_consistency(annual_sums)
    years = sorted(annual_sums)

    payment_rows = [
        {"date": e.get("date", ""),
         "amount": fmt_price(e.get("amount")) + (" (spin-off, not a cash dividend)"
                                                 if str(e.get("date"))[:10] in spin_offs else "")}
        for e in reversed(events)
    ]
    split_rows = [
        {"date": s.get("date", ""), "ratio": _fmt_split_ratio(s.get("ratio"))}
        for s in reversed(raw_splits)
    ]

    dvd_cfg = {
        "years": [str(y) for y in years],
        "amounts": [annual_sums[y] for y in years],
    }

    return templates.TemplateResponse(
        request,
        "fragments/dvd.html",
        {
            "request": request,
            "ticker": ticker,
            "dividend_rate_fmt": fmt_price(quote.get("dividend_rate")),
            "dividend_yield_fmt": fmt_pct(quote.get("dividend_yield")),
            "payout_ratio_fmt": fmt_pct(quote.get("payout_ratio")),
            "ex_dividend_date": quote.get("ex_dividend_date") or "—",
            "cagr_fmt": fmt_pct(cagr),
            "consistency_fmt": fmt_pct(consistency),
            "payment_rows": payment_rows,
            "split_rows": split_rows,
            # Same XSS defense-in-depth as gp_fragment's cfg_json/ern_fragment's
            # ern_cfg_json — escape "</" so a literal "</script>" can't break
            # out of the inline <script> block, even though today's inputs
            # here are DB-derived numbers/year strings only.
            "dvd_cfg_json": json.dumps(dvd_cfg).replace("</", "<\\/"),
            "csv_href": f"/api/export/stock/{ticker}/dividends.csv",
        },
    )


# ---------------------------------------------------------------------------
# HDS fragment
# ---------------------------------------------------------------------------


def _build_holder_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Format holder rows: holder, shares, % held, value, date reported."""
    return [
        {
            "holder": h.get("holder", ""),
            "shares": fmt_count(h.get("shares")),
            "pct_held": fmt_pct(h.get("pct_held")),
            "value": fmt_money(h.get("value")),
            "date_reported": h.get("date_reported") or "—",
        }
        for h in rows
    ]


@router.get("/ui/stocks/{ticker}/hds", response_class=HTMLResponse)
def hds_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """HDS panel: the gurus holding the stock or its other class in their latest 13F quarter (once any is stored),
    above Yahoo's institutional + mutual-fund holder tables."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    institutional = _build_holder_rows(r.holders(ticker, "institutional"))
    mutualfund = _build_holder_rows(r.holders(ticker, "mutualfund"))

    return templates.TemplateResponse(
        request,
        "fragments/hds.html",
        {
            "request": request,
            "ticker": ticker,
            "gurus": holder_rows(gurus_holding(r, ticker)) if has_gurus(r) else None,
            "other_classes": share_classes(ticker)[1:],
            "institutional": institutional,
            "mutualfund": mutualfund,
        },
    )


# ---------------------------------------------------------------------------
# INS fragment
# ---------------------------------------------------------------------------

_INS_BUY_KEYWORDS = ("buy", "purchase")
_INS_SELL_KEYWORDS = ("sale", "sell")


def _insider_tint_class(text: str) -> str:
    """Buy/sell tint for an insider transaction's free-text description.

    Case-insensitive keyword match: "Buy"/"Purchase" -> ``up`` (green),
    "Sale"/"Sell" -> ``down`` (red), anything else -> ``flat`` (neutral) —
    reusing the same up/down/flat classes the rest of the app uses for
    signed values (see app.css's ``.up``/``.down``/``.flat``).
    """
    lowered = text.lower()
    if any(keyword in lowered for keyword in _INS_BUY_KEYWORDS):
        return "up"
    if any(keyword in lowered for keyword in _INS_SELL_KEYWORDS):
        return "down"
    return "flat"


#: The transaction codes a Form 4's 10b5-1 box can be about: open-market purchases and sales. The box is the filing's,
#: so the INS tab marks only those rows of a filing that has it, not its grants, withholdings or exercises (BUG-216).
_PLAN_CODES = ("P", "S")


@router.get("/ui/stocks/{ticker}/ins", response_class=HTMLResponse)
def ins_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """INS panel: the SEC's Form 4 trades with their open-market aggregates; else Yahoo's insider rows, tinted
    green/red by buy/sell keyword."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    view = insider_view(r, ticker)
    if view["source"] == "sec":
        s = view["summary"]
        year = s["windows"]["12m"]
        sec = {
            "bought": fmt_money(year["bought_value"]), "buyers": year["buyers"],
            "sold": fmt_money(year["sold_value"]), "sellers": year["sellers"],
            "windows": [{"label": label, "net": fmt_money(s["windows"][key]["net_value"])}
                        for key, label in (("3m", "3 months"), ("6m", "6 months"), ("12m", "12 months"))],
            "ceo_cfo": [{"date": b["date"], "last_date": b["last_date"], "name": b["owner_name"],
                         "title": b["officer_title"], "shares": fmt_count(b["shares"]), "value": fmt_money(b["value"])}
                        for b in s["ceo_cfo_buys_12m"]],
            "clusters": [{"start": c["start"], "end": c["end"], "buyers": c["buyers"],
                          "names": ", ".join(c["names"]), "value": fmt_money(c["value"])}
                         for c in s["clusters_12m"]],
            "planned": fmt_pct(s["planned_sale_share_12m"]),
            "trades": [{"date": t["date"], "insider": t["owner_name"], "role": t["role"], "code": t["code"],
                        "meaning": t["meaning"], "derivative": t["kind"] == "derivative",
                        "shares": fmt_count(t["shares"]), "price": fmt_price(t["price"]),
                        "price_note": t["price_note"],
                        # A price given as a footnote alone shows the footnote's text (an RSU's, a gift's).
                        "price_footnote": t["price_footnote"] if t["price"] is None else None,
                        "value": fmt_money(t["value"]), "after": fmt_count(t["owned_after"]),
                        "plan": "yes" if t["plan"] and t["code"] in _PLAN_CODES and t["kind"] != "derivative" else "",
                        "form": t["form"],
                        "tint_class": "up" if t["code"] == "P" else "down" if t["code"] == "S" else "flat"}
                       for t in view["trades"][:200]],
            "count": len(view["trades"]),
        }
        return templates.TemplateResponse(request, "fragments/ins.html",
                                          {"request": request, "ticker": ticker, "sec": sec, "rows": []})

    transactions = r.insider_transactions(ticker)
    rows = [
        {
            "date": t.get("start_date", ""),
            "insider": t.get("insider", ""),
            "position": t.get("position") or "—",
            "text": t.get("text", ""),
            "shares": fmt_count(t.get("shares")),
            "value": fmt_money(t.get("value")),
            "tint_class": _insider_tint_class(t.get("text") or ""),
        }
        for t in transactions
    ]

    return templates.TemplateResponse(
        request,
        "fragments/ins.html",
        {
            "request": request,
            "ticker": ticker,
            "rows": rows,
        },
    )


# ---------------------------------------------------------------------------
# VAL fragment
# ---------------------------------------------------------------------------


def _dcf_sensitivity(assumptions: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Growth x discount grid of DCF per-share values from stored assumptions.

    Returns None when the stored assumptions lack the required inputs
    (pre-valuation rows, or a hand-edited DB).
    """
    try:
        fcf = float(assumptions["fcf_basis"])
        shares = float(assumptions["shares_outstanding"])
        g0 = float(assumptions["growth_base"])
        d0 = float(assumptions["discount_base"])
    except (KeyError, TypeError, ValueError):
        return None
    growth_offsets = [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03]
    growths = sorted({min(max(g0 + off, 0.0), GROWTH_CAP) for off in growth_offsets})
    discounts = [d0 - DISCOUNT_SPREAD, d0, d0 + DISCOUNT_SPREAD]
    rows = []
    for d in discounts:
        rows.append({
            "discount": d,
            "values": [dcf_per_share(fcf, shares, g, d) for g in growths],
        })
    return {"growths": growths, "rows": rows}


_HISTORY_LABELS = {"pe": "P/E", "ps": "P/S", "pb": "P/B", "pfcf": "P/FCF", "ev_ebitda": "EV/EBITDA",
                   "pffo": "P/FFO", "div_yield": "Dividend yield"}
#: The pill colours of the historical-value labels: under the value reads like cheap, over it like expensive.
_HISTORY_PILLS = {"far below": "cheap", "below": "cheap", "near": "fair", "above": "expensive",
                  "far above": "expensive"}


def _window_text(row: Dict[str, Any]) -> str:
    """A range's window: "10 years", "10 years (49 months with a value)" when a full window has gaps (loss years:
    BUG-181), or "since 2022-03 (37 months)" when the history is shorter, "since 2018-01 (49 of 87 months with a
    value)" when it has gaps (BUG-323: the window opens at its first month with a value)."""
    n, start, as_of = row.get("n_months") or 0, row.get("window_start"), row.get("as_of")
    if n >= 120:
        return "10 years"
    span = None
    if start and as_of:
        s, a = str(start)[:7], str(as_of)[:7]
        if len(s) == 7 and len(a) == 7 and s[:4].isdigit() and a[:4].isdigit():
            span = (int(a[:4]) - int(s[:4])) * 12 + int(a[5:7]) - int(s[5:7])
    if n and span is not None and span >= 119:
        return f"10 years ({n} months with a value)"
    if n and start and span is not None and n < span + 1:
        return f"since {str(start)[:7]} ({n} of {span + 1} months with a value)"
    if n and start:
        return f"since {str(start)[:7]} ({n} months)"
    return "—"


@router.get("/ui/stocks/{ticker}/val-history", response_class=HTMLResponse)
def val_history_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """The VAL panel's valuation history: the historical value against the live price,
    each multiple's 10-year range, and the price against the historical value
    (docs/superpowers/specs/2026-10-21-valuation-history-design.md)."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")
    quote = r.quote(ticker)
    price = quote.get("current_price") if quote else None
    ranges = {row["metric"]: row for row in r.valuation_ranges(ticker)}
    fv = ranges.get("fair_value") or {}
    value = fv.get("current_value")
    label = historical_value_label(price, value)
    rows = r.valuation_history(ticker)
    table = []
    chart_metrics = []
    for metric in METRICS:
        g = ranges.get(metric)
        if g is None:
            continue
        fmt = fmt_pct if metric == "div_yield" else fmt_mult
        table.append({
            "label": _HISTORY_LABELS[metric],
            "applicable": bool(g["applicable"]),
            "na_reason": g.get("na_reason"),
            "current": fmt(g.get("current_value")),
            "min": fmt(g.get("min")),
            "median": fmt(g.get("median")),
            "max": fmt(g.get("max")),
            "pct": fmt_pct(g.get("pct_rank")),
            "window": _window_text(g),
            "implied": fmt_price(g.get("implied_value")),
            "in_fv": bool(g.get("in_fair_value")),
        })
        if g["applicable"]:
            chart_metrics.append({"key": metric, "label": _HISTORY_LABELS[metric], "pct": metric == "div_yield",
                                  "values": [row.get(metric) for row in rows],
                                  "min": g.get("min"), "median": g.get("median"), "max": g.get("max")})
    cfg = {
        "dates": [row["date"] for row in rows],
        "close": [row["close"] for row in rows],
        "fair_value": [row["fair_value"] for row in rows],
        "cutoffs": list(HISTORICAL_VALUE_CUTOFFS),
        "metrics": chart_metrics,
    }
    return templates.TemplateResponse(
        request,
        "fragments/val_history.html",
        {
            "request": request,
            "ticker": ticker,
            "has_history": bool(ranges),
            "applicable": bool(fv.get("applicable")),
            "na_reason": fv.get("na_reason"),
            "label": label,
            "pill": _HISTORY_PILLS.get(label or "", "none"),
            "value_fmt": fmt_price(value),
            "low_fmt": fmt_price(fv.get("p25")),
            "high_fmt": fmt_price(fv.get("p75")),
            "price_fmt": fmt_price(price),
            "ratio_fmt": f"{price / value:.2f}" if price and value else "—",
            "combined": [_HISTORY_LABELS[m] for m in METRICS if (ranges.get(m) or {}).get("in_fair_value")],
            "cutoffs_text": ", ".join(f"{c:g}" for c in HISTORICAL_VALUE_CUTOFFS),
            "window": _window_text(fv),
            # The day the stored history was computed: a failed computation keeps the previous run's rows (BUG-182).
            "computed_on": str(fv.get("computed_at") or "")[:10] or None,
            "rows": table,
            "has_chart": bool(rows),
            # The XSS defense of the other inline configs: "</" can't close the <script>.
            "cfg_json": json.dumps(cfg).replace("</", "<\\/"),
        },
    )


@router.get("/ui/stocks/{ticker}/val-indicators", response_class=HTMLResponse)
def val_indicators_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """The VAL panel's other indicators: the reverse DCF solved at the live price beside the DCF's own growth, EPV,
    NCAV with Graham's net-net, the median P/S value and the Graham number on tangible book, each with its bear, base
    and bull, the base's upside from the live price, its method and its notes, or its N/A reason. Display-only: none
    enters the median, the verdict or the upside
    (docs/superpowers/specs/2026-10-24-valuation-tools-market-design.md)."""
    if r.get_company(ticker) is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")
    view = indicators_view(r, ticker)
    live = view["reverse_dcf_live"]
    rows: List[Dict[str, Any]] = []
    for ind in view["indicators"]:
        row: Dict[str, Any] = {"label": ind["label"], "method": ind["method"], "notes": ind["notes"],
                               "assumptions": ind["assumptions"], "basis_fy": ind["basis_fiscal_year"]}
        if ind["indicator"] == "reverse_dcf":
            # The growth at the live price, not the stored one, beside the DCF's own.
            dcf_growth = live["dcf_growth_base"]
            row.update(applicable=live["growth"] is not None, na_reason=live["na_reason"], bear="—",
                       base=fmt_pct(live["growth"]), bull="—",
                       versus=f"the DCF assumes {fmt_pct(dcf_growth)}" if dcf_growth is not None else "—")
        else:
            # A value below zero (EPV with debt above the earnings power) reads "-$5.88", as in the notes.
            row.update(applicable=ind["applicable"], na_reason=ind["na_reason"],
                       bear=fmt_signed_price(ind["value_bear"]), base=fmt_signed_price(ind["value_base"]),
                       bull=fmt_signed_price(ind["value_bull"]), versus=fmt_pct(ind["upside_pct"]))
        rows.append(row)
    return templates.TemplateResponse(
        request,
        "fragments/val_indicators.html",
        {
            "request": request,
            "ticker": ticker,
            "computed": view["computed"],
            "computed_at": str(view["computed_at"] or "")[:10],
            "price_fmt": fmt_price(view["price"]),
            "rows": rows,
        },
    )


def _stars(stars: Optional[float]) -> str:
    """Predictability as "4.5 / 5", or "—"."""
    return f"{stars:g} / 5" if stars is not None else "—"


@router.get("/ui/stocks/{ticker}/scores", response_class=HTMLResponse)
def scores_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """The STAT panel's Quality section: the composite and its radar, the five ranks with the industry's beside them
    (or why there are none), the scores with their tests, the growth table and the warning signs
    (docs/superpowers/specs/2026-10-21-quality-scores-design.md, docs/superpowers/specs/2026-10-25-universe-
    automation-design.md)."""
    company = r.get_company(ticker)
    if company is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")
    q = quality_view(r, ticker)
    if not q["computed"]:
        return templates.TemplateResponse(request, "fragments/quality.html",
                                          {"request": request, "ticker": ticker, "computed": False})
    ranks = q["composite"]["ranks"]
    cfg = {"labels": [RANK_LABELS[k] for k in ranks], "values": list(ranks.values())}
    p, a, b, s, w = q["piotroski"], q["altman"], q["beneish"], q["sloan"], q["roic_vs_wacc"]
    pred, magic = q["predictability"], q["magic_formula"]
    scores = [
        {"label": "Piotroski F", "value": f"{p['f']} / {p['tested']}" if p["f"] is not None else "—",
         "note": p["na_reason"] or "tests passed, of the nine those with their inputs"},
        {"label": "Altman Z", "value": fmt_raw2(a["z"]),
         "note": a["na_reason"] or f"{a['zone']} zone (distress below 1.81, safe above 2.99)"},
        {"label": "Beneish M", "value": fmt_raw2(b["m"]),
         "note": b["na_reason"] or ("above -1.78: the earnings may be managed" if b["flagged"]
                                    else "below -1.78: no sign of managed earnings")},
        {"label": "Sloan ratio", "value": fmt_pct(s["ratio"]),
         "note": s["na_reason"] or f"{s['zone']} (within 10% safe, beyond 25% flagged)"},
        {"label": "ROIC - WACC", "value": fmt_pct(w["spread"]),
         "note": w["na_reason"] or f"ROIC {fmt_pct(w['roic'])} against WACC {fmt_pct(w['wacc'])}"},
        {"label": "Predictability", "value": _stars(pred["stars"]),
         "note": pred["na_reason"] or pred["note"] or "10-year consistency of revenue and "
                 f"{'EPS' if 'eps' in (pred['r2'] or {}) else 'EBITDA per share'}"},
        {"label": "Magic Formula rank", "value": str(magic["rank"]) if magic["rank"] is not None else "—",
         "note": f"not ranked: {magic['na_reason']}" if magic["rank"] is None and magic["na_reason"]
                 else f"earnings yield {fmt_pct(magic['earnings_yield'])}, return on capital "
                      f"{fmt_pct(magic['return_on_capital'])}" + (f"; {magic['note']}" if magic["note"] else "")},
        {"label": "NCAV / share", "value": fmt_price(q["ncav_per_share"]),
         "note": q["ncav_na_reason"] or "current assets less all liabilities, per share (Graham's net-net)"},
        {"label": "Momentum", "value": fmt_pct(q["momentum"]),
         "note": q["momentum_na_reason"] or "mean of the 12-1 and 6-1 month returns, over beta"},
    ]
    growth = [{"label": g["label"], **{span: fmt_pct(g[f"cagr_{span}"]) for span in GROWTH_SPANS}}
              for g in q["growth"]]
    composite = q["composite"]["score"]
    # The industry ranks beside the universe's (Milestone 5), or why there are none.
    ind = q["industry"]
    industry = {
        "ranked": ind["group"] is not None,
        "composite": f"{ind['composite']:.1f}" if ind["composite"] is not None else None,
        "note": (f"Industry ranks among the {ind['size']} companies of {ind['label']}" if ind["group"] is not None
                 else f"No industry ranks: {ind['na_reason']}"),
    }
    return templates.TemplateResponse(
        request,
        "fragments/quality.html",
        {
            "request": request,
            "ticker": ticker,
            "computed": True,
            "fiscal_year": q["fiscal_year"],
            "computed_at": str(q["computed_at"] or "")[:10],
            "composite": f"{composite:.1f}" if composite is not None else None,
            # Why a delisted company has none (BUG-437).
            "composite_na": q["composite"]["na_reason"],
            "industry": industry,
            "ranks": [{"label": RANK_LABELS[k], "value": v if v is not None else "—",
                       "industry": ind["ranks"][k] if ind["ranks"][k] is not None else "—"}
                      for k, v in ranks.items()],
            "scores": scores,
            "tests": p["tests"],
            "growth": growth,
            "spans": GROWTH_SPANS,
            "signs": q["warning_signs"],
            # A row without a fiscal year scored nothing (no annual financials, or a failed run): no sign was tested.
            "scored": q["fiscal_year"] is not None,
            "unscored_reason": p["na_reason"] or a["na_reason"] or "no scores",
            # The XSS defense of the other inline configs: "</" can't close the <script>.
            "cfg_json": json.dumps(cfg).replace("</", "<\\/"),
        },
    )


@router.get("/ui/stocks/{ticker}/val", response_class=HTMLResponse)
def val_fragment(
    ticker: str,
    request: Request,
    r: Reader = Depends(get_reader),
) -> Any:
    """VAL panel: fair-value ranges vs price, per-model detail, DCF sensitivity."""
    company = r.get_company(ticker)
    if company is None:
        raise HTTPException(status_code=404, detail=f"Unknown ticker: {ticker}")

    rows = r.valuations(ticker)
    summary = r.valuation_summary(ticker)
    quote = r.quote(ticker)
    price = quote.get("current_price") if quote else None

    model_labels = {"dcf": "DCF", "ddm": "Dividend Discount", "graham": "Graham Number",
                    "lynch": "Peter Lynch", "multiples": "Multiples Band",
                    "owner_earnings": "Owner Earnings"}
    applicable = []
    not_applicable = []
    sensitivity = None
    for row in rows:
        try:
            assumptions = json.loads(row.get("assumptions") or "{}")
        except ValueError:
            assumptions = {}
        entry = {
            "model": row["model"],
            "label": model_labels.get(row["model"], row["model"]),
            "na_reason": row.get("na_reason"),
            "bear": row.get("value_bear"),
            "base": row.get("value_base"),
            "bull": row.get("value_bull"),
            "bear_fmt": fmt_price(row.get("value_bear")),
            "base_fmt": fmt_price(row.get("value_base")),
            "bull_fmt": fmt_price(row.get("value_bull")),
            "basis_fy": row.get("basis_fiscal_year"),
            "assumptions": assumptions,
        }
        if row["applicable"]:
            applicable.append(entry)
            if row["model"] == "dcf":
                sensitivity = _dcf_sensitivity(assumptions)
        else:
            not_applicable.append(entry)

    # Owner earnings is a separate lens (Treasury-discounted, not CAPM-discounted)
    # and must never appear as a sixth bar in the five-model chart/table below.
    oe = next((e for e in applicable + not_applicable
               if e["model"] == "owner_earnings"), None)
    applicable = [e for e in applicable if e["model"] != "owner_earnings"]
    not_applicable = [e for e in not_applicable if e["model"] != "owner_earnings"]

    oe_verdict = None
    oe_ctx = None
    if oe is not None:
        if oe["base"] is not None:
            oe_result = ValuationResult(
                model="owner_earnings", applicable=True, value_base=oe["base"],
                assumptions=oe["assumptions"],
            )
            oe_verdict = owner_earnings_verdict(oe_result, price)
        oe_ctx = {
            "na_reason": oe["na_reason"],
            "bear_fmt": oe["bear_fmt"],
            "base_fmt": oe["base_fmt"],
            "bull_fmt": oe["bull_fmt"],
            "buy_below_fmt": fmt_price(oe["assumptions"].get("buy_below")),
            "assumptions": oe["assumptions"],
            "verdict": oe_verdict,
            "verdict_label": VERDICT_LABELS[oe_verdict],
            # The method gap is the insight: same company, two philosophies.
            "dcf_base_fmt": next(
                (e["base_fmt"] for e in applicable if e["model"] == "dcf"), "—"),
        }

    v = verdict(
        summary.get("median_bear") if summary else None,
        summary.get("median_bull") if summary else None,
        price,
    )
    upside = upside_pct(summary.get("median_base") if summary else None, price)

    val_cfg = {
        "models": [{"label": e["label"], "bear": e["bear"], "base": e["base"],
                    "bull": e["bull"]} for e in applicable],
        "price": price,
    }
    computed_at = rows[0].get("computed_at") if rows else None
    return templates.TemplateResponse(
        request,
        "fragments/val.html",
        {
            "request": request,
            "ticker": ticker,
            "has_rows": bool(rows),
            "applicable": applicable,
            "not_applicable": not_applicable,
            "verdict": v,
            "verdict_label": VERDICT_LABELS[v],
            "upside_fmt": fmt_pct(upside),
            "price_fmt": fmt_price(price),
            "summary": summary,
            "median_base_fmt": fmt_price(summary.get("median_base") if summary else None),
            "sensitivity": sensitivity,
            "oe": oe_ctx,
            "computed_at": computed_at,
            "gap_notes": _sec_gap_notes(r, ticker),
            # Same XSS defense-in-depth as gp_fragment's cfg_json/ern_fragment's
            # ern_cfg_json/dvd_fragment's dvd_cfg_json: escape "</" so a literal
            # "</script>" can't break out of the inline <script> block. Today's
            # inputs here are DB-derived numbers and a fixed model-label map,
            # but this keeps the inline-<script> pattern uniform and safe
            # against future fields.
            "val_cfg_json": json.dumps(val_cfg).replace("</", "<\\/"),
        },
    )
