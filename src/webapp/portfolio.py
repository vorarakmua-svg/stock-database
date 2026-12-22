"""The portfolio comparison (``GET /api/portfolio``, the page ``/portfolio``): each stock held with its price against
the median fair value, its quality composite and its severe warning signs, beside better-placed companies of its group.

A group is a sector and a kind of company (``sector_class``): a bank and a payment company share a sector, but not the
models their fair values come from. An alternative is cheaper against its own fair value than the holding, scores at
least as well, has a fair value from MIN_MODELS models or more and no severe sign, and isn't held already. It is a
place to look, not a verdict: nothing here says to buy or to sell. What is held, and how much of it, stays in the
browser (static/portfolio.js); only tickers are asked for."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Sequence

from ..ownership.portfolio import share_classes
from ..valuation.engine import upside_pct, verdict
from .repository import Reader

#: A median of fewer models leans on one method: too thin to call a company cheaper.
MIN_MODELS = 3
MAX_ALTERNATIVES = 3


def _by_ticker(conn: sqlite3.Connection, sql: str) -> Dict[str, Dict[str, Any]]:
    """The rows of *sql* by their ``ticker``; {} when a table it reads doesn't exist yet."""
    try:
        return {row["ticker"]: dict(row) for row in conn.execute(sql)}
    except sqlite3.OperationalError:
        return {}


def _companies(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    """Every company with the figures compared, by ticker."""
    prices = _by_ticker(conn, "SELECT ticker, current_price, MAX(collected_at) AS collected_at FROM market_snapshots "
                              "GROUP BY ticker")
    values = _by_ticker(conn, "SELECT * FROM valuation_summary")
    scores = _by_ticker(conn, "SELECT ticker, composite_score FROM quality_scores")
    severe: Dict[str, List[str]] = {}
    try:
        for row in conn.execute("SELECT ticker, message, code FROM warning_signs WHERE severity = 'severe' "
                                "ORDER BY code"):
            severe.setdefault(row["ticker"], []).append(row["message"] or row["code"])
    except sqlite3.OperationalError:
        pass
    out = _by_ticker(conn, "SELECT ticker, company_name, sector, sector_class, industry FROM companies")
    for ticker, company in out.items():
        value, price = values.get(ticker, {}), prices.get(ticker, {})
        live = price.get("current_price")
        company.update(
            price=live, price_date=str(price["collected_at"])[:10] if price else None,
            fair_value=value.get("median_base"), models=value.get("n_applicable") or 0,
            upside=upside_pct(value.get("median_base"), live),
            verdict=verdict(value.get("median_bear"), value.get("median_bull"), live),
            quality=scores.get(ticker, {}).get("composite_score"), severe_signs=severe.get(ticker, []))
    return out


def _missing(company: Dict[str, Any]) -> str:
    """What a holding lacks to be compared; "" when it has it all."""
    if company["upside"] is None:
        return "no fair value to compare"
    if company["quality"] is None:
        return "no quality score to compare"
    return "" if company["sector"] else "no sector to compare within"


def _better_placed(held: Dict[str, Any], companies: Dict[str, Dict[str, Any]], owned: Sequence[str]
                   ) -> List[Dict[str, Any]]:
    """The alternatives to *held*, the cheapest against its fair value first."""
    found = [c for c in companies.values()
             if c["ticker"] not in owned and not _missing(c) and not c["severe_signs"] and c["models"] >= MIN_MODELS
             and (c["sector"], c["sector_class"]) == (held["sector"], held["sector_class"])
             and c["quality"] >= held["quality"] and c["upside"] > held["upside"]]
    found.sort(key=lambda c: (-c["upside"], c["ticker"]))
    return [{k: c[k] for k in ("ticker", "company_name", "industry", "quality", "upside", "price", "fair_value")}
            for c in found[:MAX_ALTERNATIVES]]


def _stored_as(ticker: str, companies: Dict[str, Dict[str, Any]]) -> str:
    """The ticker the company is stored under: BRK.B as BRK-B, GOOG as GOOGL; "" when it isn't."""
    return next((t for t in share_classes(ticker.replace(".", "-")) if t in companies), "")


def compare_holdings(r: Reader, tickers: Sequence[str]) -> List[Dict[str, Any]]:
    """Each of *tickers* in order: its figures and its alternatives, or what it lacks for them (``note``)."""
    companies = _companies(r.conn)
    stored = {t: _stored_as(t, companies) for t in tickers}
    owned = [t for t in stored.values() if t]
    out: List[Dict[str, Any]] = []
    for ticker in tickers:
        if not stored[ticker]:
            out.append({"ticker": ticker, "known": False, "alternatives": [], "note": "not in the database"})
            continue
        company = companies[stored[ticker]]
        note = _missing(company)
        alternatives = [] if note else _better_placed(company, companies, owned)
        if not note and not alternatives:
            note = "none in its group is both cheaper and at least as good"
        out.append({**company, "ticker": ticker, "data_ticker": company["ticker"], "known": True,
                    "alternatives": alternatives, "note": note or None})
    return out
