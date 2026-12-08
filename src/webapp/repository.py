"""Read-only data-access layer for the stock-database web app.

Returns plain ``dict``s so callers stay thin and mypy-light. The connection is
opened ``mode=ro``; the Reader never mutates data. Column names that are
interpolated into SQL are validated against the schema constant lists imported
from the SQLite store — this is the SQL-injection guard for series endpoints.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple, Union

from ..dividend_payments import distinct_payments
from ..exporters.sqlite_store import _CANONICAL_COLUMNS, _METRIC_COLUMNS, _SNAPSHOT_COLUMNS, read_only_uri
from ..ownership.insiders import FILING_OWNER_SQL
from .screener import SCREEN_COLUMNS, ScreenSpec, build_count_query, build_screen_query

# O(1) whitelist sets — used for column-name validation before interpolation.
_METRIC_COL_SET: FrozenSet[str] = frozenset(_METRIC_COLUMNS)
_CANONICAL_COL_SET: FrozenSet[str] = frozenset(_CANONICAL_COLUMNS)
_SNAPSHOT_COL_SET: FrozenSet[str] = frozenset(_SNAPSHOT_COLUMNS)  # reserved for future snapshot-field filter

# Valid ``holder_type`` values for the ``holders`` table (guards SQL interpolation).
_HOLDER_TYPES: FrozenSet[str] = frozenset({"institutional", "mutualfund"})


def _warning_list(text: Optional[str]) -> List[str]:
    """A ``collection_runs.warnings`` value (JSON text) as a list of strings."""
    try:
        warnings = json.loads(text) if text else []
    except ValueError:
        return []
    return [w for w in warnings if isinstance(w, str)] if isinstance(warnings, list) else []


def _json_object(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """A JSON object kept as text (``collection_runs.incomplete``), or None."""
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class Reader:
    """Read-only DAL over the SQLite stock database."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self.db_path = Path(db_path)
        if not self.db_path.exists():
            raise FileNotFoundError(f"Database not found: {self.db_path}")
        # check_same_thread=False: FastAPI runs a sync dependency's __enter__,
        # the endpoint body, and the cleanup in whichever threadpool workers
        # are free — three potentially different threads using this one
        # request's connection SEQUENTIALLY (never concurrently; every request
        # gets its own Reader). Sequential cross-thread use is safe in
        # sqlite3's default serialized mode; the default same-thread check
        # made responses 500 whenever the threadpool happened to hop.
        self._conn = sqlite3.connect(
            read_only_uri(self.db_path), uri=True, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Reader":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def conn(self) -> sqlite3.Connection:
        """The underlying read-only connection."""
        return self._conn

    # ---- Companies --------------------------------------------------------

    def list_companies(
        self,
        sector_class: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 500,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """All companies, optionally filtered by sector_class and/or search term."""
        where: List[str] = []
        params: List[Any] = []
        if sector_class is not None:
            where.append("sector_class = ?")
            params.append(sector_class)
        if search is not None:
            where.append("(ticker LIKE ? OR company_name LIKE ?)")
            pattern = f"%{search}%"
            params.extend([pattern, pattern])
        sql = "SELECT * FROM companies"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ticker LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def count_companies(
        self,
        sector_class: Optional[str] = None,
        search: Optional[str] = None,
    ) -> int:
        """Count of companies matching the optional filters."""
        where: List[str] = []
        params: List[Any] = []
        if sector_class is not None:
            where.append("sector_class = ?")
            params.append(sector_class)
        if search is not None:
            where.append("(ticker LIKE ? OR company_name LIKE ?)")
            pattern = f"%{search}%"
            params.extend([pattern, pattern])
        sql = "SELECT COUNT(*) FROM companies"
        if where:
            sql += " WHERE " + " AND ".join(where)
        cur = self._conn.execute(sql, params)
        return int(cur.fetchone()[0])

    def get_company(self, ticker: str) -> Optional[Dict[str, Any]]:
        """One companies row by primary key, or ``None`` if not found."""
        cur = self._conn.execute(
            "SELECT * FROM companies WHERE ticker = ?", (ticker,)
        )
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def search_companies(
        self, query: str, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Autocomplete: ticker/company_name prefix search returning ``{ticker, company_name, sector_class}``."""
        pattern = f"%{query}%"
        cur = self._conn.execute(
            "SELECT ticker, company_name, sector_class FROM companies "
            "WHERE ticker LIKE ? OR company_name LIKE ? "
            "ORDER BY ticker LIMIT ?",
            (pattern, pattern, limit),
        )
        return [dict(row) for row in cur.fetchall()]

    def sic_codes(self) -> List[Dict[str, Any]]:
        """Every company's SEC SIC code and description (Milestone 5): ``{ticker, sic, sic_description}``, by
        ticker. [] for a companies table from before the codes."""
        if not {"sic", "sic_description"} <= {row[1] for row in self._conn.execute("PRAGMA table_info(companies)")}:
            return []
        cur = self._conn.execute("SELECT ticker, sic, sic_description FROM companies ORDER BY ticker")
        return [dict(row) for row in cur.fetchall()]

    def distinct_sectors(self) -> List[str]:
        """Distinct non-null ``sector_class`` values, sorted."""
        cur = self._conn.execute(
            "SELECT DISTINCT sector_class FROM companies "
            "WHERE sector_class IS NOT NULL ORDER BY sector_class"
        )
        return [row[0] for row in cur.fetchall()]

    # ---- Single-company deep dive -----------------------------------------

    def company_overview(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Compound overview for one company, or ``None`` if the ticker is unknown.

        Returns ``{"company": ..., "latest_snapshot": ..., "latest_annual": ..., "latest_metrics": ...}``.
        Any sub-key may be ``None`` if that table has no rows for the ticker.
        """
        company = self.get_company(ticker)
        if company is None:
            return None

        snap_row = self._conn.execute(
            "SELECT * FROM market_snapshots WHERE ticker = ? "
            "ORDER BY collected_at DESC LIMIT 1",
            (ticker,),
        ).fetchone()

        ann_row = self._conn.execute(
            "SELECT * FROM financials_annual WHERE ticker = ? "
            "ORDER BY fiscal_year DESC LIMIT 1",
            (ticker,),
        ).fetchone()

        met_row = self._conn.execute(
            "SELECT * FROM metrics_annual WHERE ticker = ? "
            "ORDER BY fiscal_year DESC LIMIT 1",
            (ticker,),
        ).fetchone()

        return {
            "company": company,
            "latest_snapshot": dict(snap_row) if snap_row is not None else None,
            "latest_annual": dict(ann_row) if ann_row is not None else None,
            "latest_metrics": dict(met_row) if met_row is not None else None,
        }

    def annual_financials(
        self, ticker: str, years_back: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """``financials_annual`` rows newest fiscal_year first, optionally trimmed to N years."""
        sql = (
            "SELECT * FROM financials_annual WHERE ticker = ? "
            "ORDER BY fiscal_year DESC"
        )
        params: List[Any] = [ticker]
        if years_back is not None:
            sql += " LIMIT ?"
            params.append(years_back)
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def quarterly_financials(
        self, ticker: str, quarters_back: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """``financials_quarterly`` rows newest period_end first, optionally trimmed."""
        sql = (
            "SELECT * FROM financials_quarterly WHERE ticker = ? "
            "ORDER BY period_end DESC"
        )
        params: List[Any] = [ticker]
        if quarters_back is not None:
            sql += " LIMIT ?"
            params.append(quarters_back)
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def ttm_financials(self, ticker: str) -> List[Dict[str, Any]]:
        """``financials_ttm`` rows newest period_end first."""
        cur = self._conn.execute(
            "SELECT * FROM financials_ttm WHERE ticker = ? ORDER BY period_end DESC",
            (ticker,),
        )
        return [dict(row) for row in cur.fetchall()]

    def annual_metrics(
        self, ticker: str, years_back: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """``metrics_annual`` rows newest fiscal_year first, optionally trimmed to N years."""
        sql = (
            "SELECT * FROM metrics_annual WHERE ticker = ? "
            "ORDER BY fiscal_year DESC"
        )
        params: List[Any] = [ticker]
        if years_back is not None:
            sql += " LIMIT ?"
            params.append(years_back)
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def metric_series(
        self, ticker: str, metric: str
    ) -> List[Dict[str, Any]]:
        """``[{"fiscal_year": int, "value": float|None}]`` ascending, for one ``metric`` column.

        Raises ``ValueError`` if ``metric`` is not in the whitelisted ``_METRIC_COLUMNS``
        (the column name is interpolated into SQL — this is the injection guard).
        """
        if metric not in _METRIC_COL_SET:
            raise ValueError(
                f"Unknown metric column {metric!r}. "
                f"Must be one of the whitelisted _METRIC_COLUMNS."
            )
        cur = self._conn.execute(
            f'SELECT fiscal_year, "{metric}" AS value '
            f"FROM metrics_annual WHERE ticker = ? ORDER BY fiscal_year ASC",
            (ticker,),
        )
        return [{"fiscal_year": row["fiscal_year"], "value": row["value"]}
                for row in cur.fetchall()]

    def financial_series(
        self, ticker: str, field: str
    ) -> List[Dict[str, Any]]:
        """``[{"fiscal_year": int, "value": float|None}]`` ascending, for one ``field`` column.

        Raises ``ValueError`` if ``field`` is not in the whitelisted ``_CANONICAL_COLUMNS``
        (the column name is interpolated into SQL — this is the injection guard).
        """
        if field not in _CANONICAL_COL_SET:
            raise ValueError(
                f"Unknown canonical column {field!r}. "
                f"Must be one of the whitelisted _CANONICAL_COLUMNS."
            )
        cur = self._conn.execute(
            f'SELECT fiscal_year, "{field}" AS value '
            f"FROM financials_annual WHERE ticker = ? ORDER BY fiscal_year ASC",
            (ticker,),
        )
        return [{"fiscal_year": row["fiscal_year"], "value": row["value"]}
                for row in cur.fetchall()]

    def latest_snapshot(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Newest ``market_snapshots`` row by ``collected_at``, or ``None``."""
        cur = self._conn.execute(
            "SELECT * FROM market_snapshots WHERE ticker = ? "
            "ORDER BY collected_at DESC LIMIT 1",
            (ticker,),
        )
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def snapshot_history(self, ticker: str) -> List[Dict[str, Any]]:
        """All ``market_snapshots`` rows ascending by ``collected_at``."""
        cur = self._conn.execute(
            "SELECT * FROM market_snapshots WHERE ticker = ? "
            "ORDER BY collected_at ASC",
            (ticker,),
        )
        return [dict(row) for row in cur.fetchall()]

    def vintages(
        self, ticker: str, fiscal_year: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """All ``financials_annual_vintages`` rows for a ticker.

        Optionally filtered to ``fiscal_year``. Ordered by ``fiscal_year`` DESC
        then ``filed_date`` ASC so the earliest filing of the newest year comes
        first within each year.
        """
        params: List[Any] = [ticker]
        sql = (
            "SELECT * FROM financials_annual_vintages WHERE ticker = ?"
        )
        if fiscal_year is not None:
            sql += " AND fiscal_year = ?"
            params.append(fiscal_year)
        sql += " ORDER BY fiscal_year DESC, filed_date ASC"
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    # ---- Terminal workstation: quote/bars/analyst/earnings/dividends/holders ----

    def quote(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Latest ``market_snapshots`` row plus computed ``change``/``change_pct``.

        ``change`` = ``current_price - previous_close``; ``change_pct`` = ``change /
        previous_close``. Both are ``None`` unless both inputs are non-null and
        ``previous_close`` is non-zero. Returns ``None`` if the ticker has no
        snapshot rows.
        """
        row = self.latest_snapshot(ticker)
        if row is None:
            return None
        current_price = row.get("current_price")
        previous_close = row.get("previous_close")
        change: Optional[float] = None
        change_pct: Optional[float] = None
        if current_price is not None and previous_close is not None and previous_close != 0:
            change = current_price - previous_close
            change_pct = change / previous_close
        row["change"] = change
        row["change_pct"] = change_pct
        return row

    def price_bars(
        self, ticker: str, start: Optional[str] = None, end: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """``price_bars`` rows ascending by ``date``, optionally bounded by ``start``/``end``.

        Also used for benchmark series (e.g. ``^GSPC``) which share this table.
        """
        where = ["ticker = ?"]
        params: List[Any] = [ticker]
        if start is not None:
            where.append("date >= ?")
            params.append(start)
        if end is not None:
            where.append("date <= ?")
            params.append(end)
        sql = "SELECT * FROM price_bars WHERE " + " AND ".join(where) + " ORDER BY date ASC"
        cur = self._conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def last_bar_date(self, ticker: str) -> Optional[date]:
        """The day of *ticker*'s latest ``price_bars`` row (one seek on the table's (ticker, date) key), or None
        without bars. SQLite's ``date()`` reads the day of a date stored with a time of day, and gives None for one
        it can't read."""
        row = self._conn.execute("SELECT date(max(date)) FROM price_bars WHERE ticker = ?", (ticker,)).fetchone()
        return date.fromisoformat(row[0]) if row[0] else None

    def bars_stored_at(self, ticker: str) -> Optional[datetime]:
        """When the latest collection that stored *ticker*'s bars began (aware), or None without one (BUG-351): its
        latest collection with Yahoo (``collection_runs.collected_at``, the collector's local time), or a
        ``stock-data refresh`` bars step that updated its bars (``refresh_log``: the step's start, UTC), whichever
        is later. Either asked Yahoo for the bars after it began.
        The log is walked newest first (its starts are UTC, so their text's order is their time's) and stops at the
        first step that updated it, or at one that began no later than the collection; a step's summary is read only
        when it holds *ticker* as a key with an object value, as ``json.dumps`` writes an 'updated' entry (a step that
        names it in its errors or skipped has a string). A summary of every company is ~70 KB: a year of daily steps
        isn't read and parsed on each HP view (BUG-355)."""
        times: List[datetime] = []
        row = self._conn.execute("SELECT max(collected_at) FROM collection_runs WHERE ticker = ? "
                                 "AND data_sources LIKE '%yahoo%'", (ticker,)).fetchone()
        if row[0]:
            try:
                times.append(datetime.fromisoformat(str(row[0])).astimezone())  # naive: the collector's local time
            except ValueError:
                pass
        collected = times[0] if times else None
        key = json.dumps(ticker)
        try:
            steps = self._conn.execute(
                "SELECT id, started_at FROM refresh_log WHERE step = 'bars' ORDER BY started_at DESC")
        except sqlite3.OperationalError:  # a database from before the refresh
            return max(times, default=None)
        try:
            for row_id, started_at in steps:  # read one at a time: the first that updated it is the latest
                try:
                    started = datetime.fromisoformat(str(started_at)).astimezone()
                except ValueError:
                    continue
                if collected is not None and started <= collected:
                    break  # neither this step nor an earlier one is later than the collection
                found = self._conn.execute(
                    "SELECT summary FROM refresh_log WHERE id = ? AND (instr(summary, ?) > 0 OR instr(summary, ?) > 0)",
                    (row_id, f"{key}: {{", f"{key}:{{")).fetchone()
                updated = (_json_object(found[0]) or {}).get("updated") if found else None
                if isinstance(updated, dict) and ticker in updated:
                    times.append(started)
                    break
        finally:
            steps.close()
        return max(times, default=None)

    def analyst_snapshot(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Newest ``analyst_snapshots`` row by ``collected_at``, or ``None``."""
        cur = self._conn.execute(
            "SELECT * FROM analyst_snapshots WHERE ticker = ? "
            "ORDER BY collected_at DESC LIMIT 1",
            (ticker,),
        )
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def valuations(self, ticker: str) -> List[Dict[str, Any]]:
        """All ``valuations`` model rows for a ticker, ordered by model.

        Returns [] when the table does not exist yet (DB predates the
        valuation layer) — callers treat that the same as "not computed".
        """
        try:
            cur = self._conn.execute(
                "SELECT * FROM valuations WHERE ticker = ? ORDER BY model",
                (ticker,),
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def valuation_summary(self, ticker: str) -> Optional[Dict[str, Any]]:
        """The ``valuation_summary`` medians row, or None."""
        try:
            cur = self._conn.execute(
                "SELECT * FROM valuation_summary WHERE ticker = ?", (ticker,)
            )
        except sqlite3.OperationalError:
            return None
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def valuation_history(self, ticker: str) -> List[Dict[str, Any]]:
        """The ``valuation_history`` monthly rows for a ticker, ascending by date.

        Returns [] when the table does not exist yet (DB predates the
        valuation history), like ``valuations``.
        """
        try:
            cur = self._conn.execute(
                "SELECT * FROM valuation_history WHERE ticker = ? ORDER BY date", (ticker,)
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def valuation_ranges(self, ticker: str) -> List[Dict[str, Any]]:
        """The ``valuation_ranges`` rows for a ticker: each metric's 10-year range and
        the historical value ('fair_value'). [] before the table exists."""
        try:
            cur = self._conn.execute(
                "SELECT * FROM valuation_ranges WHERE ticker = ? ORDER BY metric", (ticker,)
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def valuation_indicators(self, ticker: str) -> List[Dict[str, Any]]:
        """The ``valuation_indicators`` rows for a ticker (the display-only reverse DCF, EPV, NCAV, median
        P/S value and tangible Graham number), by indicator. [] before the table exists."""
        try:
            cur = self._conn.execute(
                "SELECT * FROM valuation_indicators WHERE ticker = ? ORDER BY indicator", (ticker,)
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def quality_scores(self, ticker: str) -> Optional[Dict[str, Any]]:
        """The ticker's ``quality_scores`` row, or None before it's computed (or before the table exists)."""
        try:
            cur = self._conn.execute("SELECT * FROM quality_scores WHERE ticker = ?", (ticker,))
        except sqlite3.OperationalError:
            return None
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def ranked_sic_codes(self) -> Dict[str, Optional[str]]:
        """The SIC code of every company with a ``quality_scores`` row but a delisted one's (its ``na_reasons`` give
        the ranks' reason, BUG-437), the universe the rank pass groups (``scores.engine.rank_all``), by ticker; {}
        before either table or the code column exists."""
        try:
            cur = self._conn.execute(
                "SELECT q.ticker, c.sic, q.na_reasons FROM quality_scores q "
                "LEFT JOIN companies c ON c.ticker = q.ticker")
        except sqlite3.OperationalError:
            return {}
        return {row[0]: row[1] for row in cur.fetchall() if "ranks" not in (_json_object(row[2]) or {})}

    def warning_signs(self, ticker: str) -> List[Dict[str, Any]]:
        """The ticker's ``warning_signs`` rows, the ones that fired. [] before the table exists."""
        try:
            cur = self._conn.execute("SELECT * FROM warning_signs WHERE ticker = ?", (ticker,))
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def per_share_annual(self, ticker: str) -> List[Dict[str, Any]]:
        """The ticker's ``per_share_annual`` rows, ascending by fiscal year. [] before the table exists."""
        try:
            cur = self._conn.execute(
                "SELECT * FROM per_share_annual WHERE ticker = ? ORDER BY fiscal_year", (ticker,)
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def market_series(self, names: Sequence[str]) -> Dict[str, List[Tuple[str, float]]]:
        """Each of the named ``market_series`` series (the market data, Milestone 4: "fred:GDP", "shiller:cape",
        "ust:10y", ...) as its (date, value) rows, oldest first; a series without rows is absent. {} before the
        table exists."""
        if not names:
            return {}
        marks = ", ".join("?" * len(names))
        try:
            cur = self._conn.execute(
                f"SELECT series, date, value FROM market_series WHERE series IN ({marks}) ORDER BY series, date",
                list(names),
            )
        except sqlite3.OperationalError:
            return {}
        series: Dict[str, List[Tuple[str, float]]] = {}
        for name, day, value in cur.fetchall():
            series.setdefault(name, []).append((day, value))
        return series

    def market_fetches(self) -> Dict[str, Dict[str, Any]]:
        """Each market source's latest fetch (``market_fetches``: "fred:NCBEILQ027S", "fred:GDP", "shiller",
        "treasury"), by source: its url, the rows it stored and when its answer was fetched. {} before the table
        exists."""
        try:
            cur = self._conn.execute("SELECT * FROM market_fetches ORDER BY source")
        except sqlite3.OperationalError:
            return {}
        return {row["source"]: dict(row) for row in cur.fetchall()}

    def earnings_history(self, ticker: str) -> List[Dict[str, Any]]:
        """All ``earnings_history`` rows ascending by ``quarter``."""
        cur = self._conn.execute(
            "SELECT * FROM earnings_history WHERE ticker = ? ORDER BY quarter ASC",
            (ticker,),
        )
        return [dict(row) for row in cur.fetchall()]

    def dividend_events(self, ticker: str) -> List[Dict[str, Any]]:
        """All ``dividend_events`` rows ascending by ``date``, a payment Yahoo served twice once
        (``distinct_payments``, BUG-154): the DVD tab, the dividends API and its CSV."""
        cur = self._conn.execute(
            "SELECT * FROM dividend_events WHERE ticker = ? ORDER BY date ASC",
            (ticker,),
        )
        return distinct_payments([dict(row) for row in cur.fetchall()], lambda r: r["date"], lambda r: r["amount"])

    def split_events(self, ticker: str) -> List[Dict[str, Any]]:
        """All ``split_events`` rows ascending by ``date``."""
        cur = self._conn.execute(
            "SELECT * FROM split_events WHERE ticker = ? ORDER BY date ASC",
            (ticker,),
        )
        return [dict(row) for row in cur.fetchall()]

    def holders(self, ticker: str, holder_type: str) -> List[Dict[str, Any]]:
        """``holders`` rows for ``ticker``, descending by ``pct_held``.

        Raises ``ValueError`` unless ``holder_type`` is one of the whitelisted
        ``_HOLDER_TYPES`` (``institutional``/``mutualfund``) — it is interpolated
        nowhere (bound as a parameter), but the guard mirrors the other
        whitelisted-input methods and gives callers a clean 400 mapping.
        """
        if holder_type not in _HOLDER_TYPES:
            raise ValueError(
                f"Unknown holder_type {holder_type!r}. "
                f"Must be one of {sorted(_HOLDER_TYPES)}."
            )
        cur = self._conn.execute(
            "SELECT * FROM holders WHERE ticker = ? AND holder_type = ? "
            "ORDER BY pct_held DESC",
            (ticker, holder_type),
        )
        return [dict(row) for row in cur.fetchall()]

    def sec_insider_trades(self, ticker: str) -> List[Dict[str, Any]]:
        """The ticker's Form 4 trades that no amendment restated (``insider_trades.superseded_by``), each with its
        filing (form, filed date, 10b5-1 flag) and its buyer, the one reporting owner the screener counts too
        (``insiders.FILING_OWNER_SQL``: name, role, title, CEO/CFO flag), newest first. [] before the tables exist,
        or while the trades lack their amendment note (a table from older code, until the next collection)."""
        try:
            cur = self._conn.execute(
                "SELECT t.*, f.form, f.filed_date, f.owner_cik, f.owner_name, f.is_director, f.is_officer, "
                "f.officer_title, f.is_ten_percent, f.is_ceo_cfo, f.aff10b5one "
                "FROM insider_trades t JOIN insider_filings f ON f.accession = t.accession "
                "AND f.owner_cik = " + FILING_OWNER_SQL.format(accession="t.accession") + " "
                "WHERE t.ticker = ? AND t.superseded_by IS NULL "
                "ORDER BY t.date DESC, f.filed_date DESC, t.accession, t.seq",
                (ticker,),
            )
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in cur.fetchall()]

    def close_on_or_before(self, ticker: str, day: str) -> Optional[float]:
        """The stock's latest close on or before *day* (``price_bars``), None without one."""
        row = self._conn.execute(
            "SELECT close FROM price_bars WHERE ticker = ? AND date <= ? AND close IS NOT NULL "
            "ORDER BY date DESC LIMIT 1", (ticker, day)).fetchone()
        return None if row is None else row["close"]

    def insider_transactions(self, ticker: str, limit: int = 100) -> List[Dict[str, Any]]:
        """``insider_transactions`` rows for ``ticker``, descending by ``start_date``."""
        cur = self._conn.execute(
            "SELECT * FROM insider_transactions WHERE ticker = ? "
            "ORDER BY start_date DESC LIMIT ?",
            (ticker, limit),
        )
        return [dict(row) for row in cur.fetchall()]

    def profile(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Company profile: ``{"company": ..., "officers": [...]}``, or ``None`` if unknown."""
        company = self.get_company(ticker)
        if company is None:
            return None
        cur = self._conn.execute(
            "SELECT * FROM officers WHERE ticker = ? ORDER BY name ASC",
            (ticker,),
        )
        officers = [dict(row) for row in cur.fetchall()]
        return {"company": company, "officers": officers}

    def stock_summaries(self, tickers: List[str]) -> List[Dict[str, Any]]:
        """Watchlist-card batch: quote + trailing-quarter sparkline + quality.

        Unknown tickers are skipped; output order follows input order. The
        sparkline is the last ~63 trading days of closes, ascending.
        """
        out: List[Dict[str, Any]] = []
        for ticker in tickers:
            company = self.get_company(ticker)
            if company is None:
                continue
            quote = self.quote(ticker) or {}
            cur = self._conn.execute(
                "SELECT close FROM ("
                "  SELECT date, close FROM price_bars WHERE ticker = ? "
                "  ORDER BY date DESC LIMIT 63"
                ") ORDER BY date ASC",
                (ticker,),
            )
            sparkline = [row["close"] for row in cur.fetchall() if row["close"] is not None]
            run = self._conn.execute(
                "SELECT quality_score FROM collection_runs WHERE ticker = ? "
                "ORDER BY collected_at DESC LIMIT 1",
                (ticker,),
            ).fetchone()
            out.append(
                {
                    "ticker": ticker,
                    "company_name": company.get("company_name"),
                    "price": quote.get("current_price"),
                    "change": quote.get("change"),
                    "change_pct": quote.get("change_pct"),
                    "pe_trailing": quote.get("pe_trailing"),
                    "quality_score": run["quality_score"] if run is not None else None,
                    "as_of": quote.get("collected_at"),
                    "sparkline": sparkline,
                }
            )
        return out

    # ---- Screener & cross-company analytics --------------------------------

    def screen(self, spec: ScreenSpec) -> Dict[str, Any]:
        """Run a screener query. Returns ``{columns, items, total}``.

        ``spec`` is validated inside ``build_screen_query``; raises
        ``ValueError`` if any field/sort/op is not whitelisted.
        """
        # The valuation history's, the quality scores', the insiders', the gurus' and the other indicators' fields are
        # NULL in a database from before their tables.
        tables = {row[0] for row in self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('valuation_ranges', 'quality_scores', 'insider_trades', 'insider_filings', "
            "'guru_quarters', 'guru_positions', 'guru_filings', 'valuation_indicators')"
        )}
        history = "valuation_ranges" in tables
        # A scores table from older code may lack a column a field reads (debt_to_ebitda): that field is NULL.
        quality: Union[bool, FrozenSet[str]] = (
            frozenset(row[1] for row in self._conn.execute("PRAGMA table_info(quality_scores)"))
            if "quality_scores" in tables else False)
        # The insiders' fields read each trade's amendment note and price check, which a trades table from older code
        # lacks.
        insiders = {"insider_trades", "insider_filings"} <= tables and {"superseded_by", "price_suspect"} <= {
            row[1] for row in self._conn.execute("PRAGMA table_info(insider_trades)")}
        # The gurus' fields read the store's clock from the filings (portfolio.CLOCK_SQL).
        gurus = {"guru_quarters", "guru_positions", "guru_filings"} <= tables
        indicators = "valuation_indicators" in tables
        # A companies table from before the SEC's SIC codes (Milestone 5): no code, and an industry matches nothing.
        sic = "sic" in {row[1] for row in self._conn.execute("PRAGMA table_info(companies)")}
        sql, params = build_screen_query(spec, history, quality, insiders, gurus, indicators, sic)
        count_sql, count_params = build_count_query(spec, history, quality, insiders, gurus, indicators, sic)

        cur = self._conn.execute(sql, params)
        items = [dict(row) for row in cur.fetchall()]

        count_cur = self._conn.execute(count_sql, count_params)
        total = int(count_cur.fetchone()[0])

        return {"columns": SCREEN_COLUMNS, "items": items, "total": total}

    def compare(
        self,
        tickers: Sequence[str],
        metrics: Sequence[str],
    ) -> Dict[str, Any]:
        """Side-by-side comparison of tickers for the given metrics.

        Returns ``{"tickers": [...], "rows": [{"metric": m, "values": {ticker: v}}]}``.
        Raises ``ValueError`` if any metric is not in ``_METRIC_COLUMNS``.
        """
        for m in metrics:
            if m not in _METRIC_COL_SET:
                raise ValueError(
                    f"Unknown metric column {m!r}. "
                    "Must be one of the whitelisted _METRIC_COLUMNS."
                )

        # Fetch latest metrics_annual row for each ticker
        latest_rows: Dict[str, Optional[Dict[str, Any]]] = {}
        for ticker in tickers:
            cur = self._conn.execute(
                "SELECT * FROM metrics_annual WHERE ticker = ? "
                "ORDER BY fiscal_year DESC LIMIT 1",
                (ticker,),
            )
            row = cur.fetchone()
            latest_rows[ticker] = dict(row) if row is not None else None

        rows_list: List[Dict[str, Any]] = []
        for m in metrics:
            values: Dict[str, Any] = {}
            for ticker in tickers:
                rd = latest_rows.get(ticker)
                values[ticker] = rd.get(m) if rd is not None else None
            rows_list.append({"metric": m, "values": values})

        return {"tickers": list(tickers), "rows": rows_list}

    def sector_medians(
        self,
        sector_class: str,
        fiscal_year: Optional[int] = None,
    ) -> Dict[str, float]:
        """Per-column medians across the sector's companies.

        Uses each company's latest ``metrics_annual`` row (or the given year).
        Columns with no non-null values are omitted from the result.
        Median is computed in Python (SQLite has no MEDIAN aggregate).
        """
        tickers_cur = self._conn.execute(
            "SELECT ticker FROM companies WHERE sector_class = ?",
            (sector_class,),
        )
        tickers = [row[0] for row in tickers_cur.fetchall()]

        metric_rows = self._fetch_latest_metrics(tickers, fiscal_year)
        if not metric_rows:
            return {}

        result: Dict[str, float] = {}
        for col in _METRIC_COLUMNS:
            values = [r[col] for r in metric_rows if r.get(col) is not None]
            if values:
                result[col] = statistics.median(values)
        return result

    def sector_aggregates(
        self,
        fiscal_year: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Per-sector summary with company count and headline metric medians.

        Returns a list sorted by ``sector_class``.  Each entry has:
        ``{"sector_class", "n", "median_quality", "roic", "roe",
           "net_margin", "debt_to_ebitda"}``.
        """
        HEADLINE = ["roic", "roe", "net_margin", "debt_to_ebitda"]

        sectors_cur = self._conn.execute(
            "SELECT DISTINCT sector_class FROM companies "
            "WHERE sector_class IS NOT NULL ORDER BY sector_class"
        )
        sectors = [row[0] for row in sectors_cur.fetchall()]

        result: List[Dict[str, Any]] = []
        for sector in sectors:
            n_cur = self._conn.execute(
                "SELECT COUNT(*) FROM companies WHERE sector_class = ?",
                (sector,),
            )
            n = int(n_cur.fetchone()[0])

            tickers_cur = self._conn.execute(
                "SELECT ticker FROM companies WHERE sector_class = ?",
                (sector,),
            )
            tickers = [row[0] for row in tickers_cur.fetchall()]

            metric_rows = self._fetch_latest_metrics(tickers, fiscal_year)

            # Collect quality_score values for median_quality
            quality_scores: List[float] = []
            for ticker in tickers:
                if fiscal_year is not None:
                    qs_cur = self._conn.execute(
                        "SELECT quality_score FROM financials_annual "
                        "WHERE ticker = ? AND fiscal_year = ?",
                        (ticker, fiscal_year),
                    )
                else:
                    qs_cur = self._conn.execute(
                        "SELECT quality_score FROM financials_annual "
                        "WHERE ticker = ? ORDER BY fiscal_year DESC LIMIT 1",
                        (ticker,),
                    )
                qs_row = qs_cur.fetchone()
                if qs_row is not None and qs_row[0] is not None:
                    quality_scores.append(float(qs_row[0]))

            agg: Dict[str, Any] = {
                "sector_class": sector,
                "n": n,
                "median_quality": (
                    statistics.median(quality_scores) if quality_scores else None
                ),
            }
            for m in HEADLINE:
                vals = [r[m] for r in metric_rows if r.get(m) is not None]
                agg[m] = statistics.median(vals) if vals else None

            result.append(agg)

        return result

    def peer_comparison(
        self,
        ticker: str,
        metrics: Sequence[str],
    ) -> Dict[str, Any]:
        """Company vs sector peer medians for the given metrics.

        Returns
        ``{"sector_class", "n_peers", "company": {m: v}, "sector_median": {m: v}}``.
        Raises ``ValueError`` if any metric is not in ``_METRIC_COLUMNS`` or if
        the ticker is unknown.
        """
        for m in metrics:
            if m not in _METRIC_COL_SET:
                raise ValueError(
                    f"Unknown metric column {m!r}. "
                    "Must be one of the whitelisted _METRIC_COLUMNS."
                )

        company = self.get_company(ticker)
        if company is None:
            raise ValueError(f"Unknown ticker {ticker!r}.")
        sector_class: Optional[str] = company.get("sector_class")

        # Ticker's own latest metrics
        own_cur = self._conn.execute(
            "SELECT * FROM metrics_annual WHERE ticker = ? "
            "ORDER BY fiscal_year DESC LIMIT 1",
            (ticker,),
        )
        own_row = own_cur.fetchone()
        own_dict = dict(own_row) if own_row is not None else {}
        company_vals: Dict[str, Any] = {m: own_dict.get(m) for m in metrics}

        # All peers in the sector (including the ticker itself)
        if sector_class is not None:
            peers_cur = self._conn.execute(
                "SELECT ticker FROM companies WHERE sector_class = ?",
                (sector_class,),
            )
            peer_tickers = [row[0] for row in peers_cur.fetchall()]
        else:
            peer_tickers = [ticker]

        peer_rows = self._fetch_latest_metrics(peer_tickers, fiscal_year=None)

        sector_median: Dict[str, Any] = {}
        for m in metrics:
            vals = [r[m] for r in peer_rows if r.get(m) is not None]
            sector_median[m] = statistics.median(vals) if vals else None

        return {
            "sector_class": sector_class,
            "n_peers": len(peer_tickers),
            "company": company_vals,
            "sector_median": sector_median,
        }

    # ---- Quality & coverage ------------------------------------------------

    def collection_runs(
        self,
        ticker: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """Rows from ``collection_runs``, newest first.

        Optionally filtered to one *ticker*.
        """
        where: List[str] = []
        params: List[Any] = []
        if ticker is not None:
            where.append("ticker = ?")
            params.append(ticker)
        sql = "SELECT * FROM collection_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY collected_at DESC LIMIT ?"
        params.append(limit)
        cur = self._conn.execute(sql, params)
        runs = [dict(row) for row in cur.fetchall()]
        for run in runs:
            # Always a list, [] on a database older than the column (BUG-069); what the SEC read lacked (BUG-251/279)
            # as an object, not its JSON text (BUG-283), None for a complete run or an older database.
            run["warnings"] = _warning_list(run.get("warnings"))
            run["errors"] = _warning_list(run.get("errors"))  # likewise (BUG-068)
            run["incomplete"] = _json_object(run.get("incomplete"))
        return runs

    def latest_collection_runs(self) -> List[Dict[str, Any]]:
        """Most-recent ``collection_runs`` row per ticker, ordered by ticker.

        Uses a two-step CTE: first finds MAX(collected_at) per ticker, then
        picks MAX(rowid) among any tied rows so exactly one row per ticker is
        always returned even if two runs share the same collected_at timestamp.
        """
        sql = """
            WITH max_ts AS (
                SELECT ticker, MAX(collected_at) AS mx
                FROM collection_runs
                GROUP BY ticker
            ),
            max_rid AS (
                SELECT cr.ticker, MAX(cr.rowid) AS mr
                FROM collection_runs AS cr
                JOIN max_ts ON cr.ticker = max_ts.ticker
                           AND cr.collected_at = max_ts.mx
                GROUP BY cr.ticker
            )
            SELECT cr.ticker, cr.collected_at, cr.data_sources,
                   cr.warning_count, cr.error_count, cr.quality_score
            FROM collection_runs AS cr
            JOIN max_rid ON cr.rowid = max_rid.mr
            ORDER BY cr.ticker
        """
        cur = self._conn.execute(sql)
        return [dict(row) for row in cur.fetchall()]

    def latest_run_warnings(self, ticker: str) -> List[str]:
        """The warnings of the ticker's latest collection run.

        Empty when there is no run, or when the database predates the
        ``warnings`` column (the Reader is read-only, so it can't add it).
        """
        run = self.latest_run(ticker)
        return _warning_list(run.get("warnings")) if run else []

    def latest_run(self, ticker: str) -> Optional[Dict[str, Any]]:
        """The ticker's latest ``collection_runs`` row (every column the database has), or None."""
        row = self._conn.execute(
            "SELECT * FROM collection_runs WHERE ticker = ? "
            "ORDER BY collected_at DESC, rowid DESC LIMIT 1",
            (ticker,),
        ).fetchone()
        return None if row is None else dict(row)

    def coverage_by_sector(self) -> List[Dict[str, Any]]:
        """Per-``sector_class`` summary: n_companies and median quality_score.

        Quality scores come from the latest ``collection_runs`` row per ticker.
        Median is computed in Python (SQLite has no MEDIAN aggregate).
        """
        sectors_cur = self._conn.execute(
            "SELECT DISTINCT sector_class FROM companies "
            "WHERE sector_class IS NOT NULL ORDER BY sector_class"
        )
        sectors = [row[0] for row in sectors_cur.fetchall()]

        latest_runs = self.latest_collection_runs()
        qs_by_ticker: Dict[str, Optional[float]] = {
            r["ticker"]: r["quality_score"] for r in latest_runs
        }

        result: List[Dict[str, Any]] = []
        for sector in sectors:
            tickers_cur = self._conn.execute(
                "SELECT ticker FROM companies WHERE sector_class = ?",
                (sector,),
            )
            tickers = [row[0] for row in tickers_cur.fetchall()]
            n = len(tickers)
            scores: List[float] = []
            for t in tickers:
                qs = qs_by_ticker.get(t)
                if qs is not None:
                    scores.append(float(qs))
            result.append({
                "sector_class": sector,
                "n_companies": n,
                "median_quality": statistics.median(scores) if scores else None,
            })
        return result

    def field_fill_rates(
        self, sector_class: Optional[str] = None
    ) -> Dict[str, float]:
        """Fraction of in-scope companies whose LATEST ``financials_annual`` row
        has a non-null value for each canonical field.

        Denominator = number of in-scope companies that have *any*
        ``financials_annual`` row.  Returns ``{field: fraction}`` (0.0–1.0)
        sorted by field name for stable output.

        Single-pass: one query fetches every company's latest annual row, then
        Python counts non-null values per field — avoids N_tickers × N_fields
        round-trips.
        """
        where: List[str] = []
        params: List[Any] = []
        if sector_class is not None:
            where.append("c.sector_class = ?")
            params.append(sector_class)

        where_clause = (" WHERE " + " AND ".join(where)) if where else ""
        latest_sql = f"""
            SELECT fa.*
            FROM financials_annual AS fa
            JOIN (
                SELECT fa2.ticker, MAX(fa2.fiscal_year) AS mfy
                FROM financials_annual AS fa2
                JOIN companies AS c ON fa2.ticker = c.ticker
                {where_clause}
                GROUP BY fa2.ticker
            ) AS lv ON fa.ticker = lv.ticker AND fa.fiscal_year = lv.mfy
        """
        rows = [dict(r) for r in self._conn.execute(latest_sql, params).fetchall()]
        n_total = len(rows)
        if n_total == 0:
            return {f: 0.0 for f in sorted(_CANONICAL_COLUMNS)}
        return {
            f: sum(1 for row in rows if row.get(f) is not None) / n_total
            for f in sorted(_CANONICAL_COLUMNS)
        }

    def unmapped_facts(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Rows from ``unmapped_facts``, most-recent ``collected_at`` first."""
        cur = self._conn.execute(
            "SELECT * FROM unmapped_facts ORDER BY collected_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in cur.fetchall()]

    def unmapped_top(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Top unmapped tags by company count.

        Returns ``[{"tag", "n_companies", "example_label"}]`` ordered by
        ``n_companies`` DESC.
        """
        cur = self._conn.execute(
            "SELECT tag, COUNT(DISTINCT ticker) AS n_companies, "
            "       MAX(label) AS example_label "
            "FROM unmapped_facts "
            "GROUP BY tag "
            "ORDER BY n_companies DESC "
            "LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in cur.fetchall()]

    def data_freshness(self) -> Dict[str, Any]:
        """High-level freshness summary.

        Returns ``{"latest_company_update", "n_tickers", "table_counts"}``.
        ``table_counts`` covers the main operational tables.
        """
        latest_cur = self._conn.execute(
            "SELECT MAX(updated_at) FROM companies"
        )
        latest_update = latest_cur.fetchone()[0]

        n_cur = self._conn.execute("SELECT COUNT(*) FROM companies")
        n_tickers = int(n_cur.fetchone()[0])

        tables = [
            "companies",
            "financials_annual",
            "financials_quarterly",
            "metrics_annual",
            "market_snapshots",
            "collection_runs",
            "unmapped_facts",
        ]
        table_counts: Dict[str, int] = {}
        for tbl in tables:
            cnt_cur = self._conn.execute(f"SELECT COUNT(*) FROM {tbl}")  # noqa: S608
            table_counts[tbl] = int(cnt_cur.fetchone()[0])

        return {
            "latest_company_update": latest_update,
            "n_tickers": n_tickers,
            "table_counts": table_counts,
        }

    # ---- Private helpers ---------------------------------------------------

    def _fetch_latest_metrics(
        self,
        tickers: List[str],
        fiscal_year: Optional[int],
    ) -> List[Dict[str, Any]]:
        """Return the latest ``metrics_annual`` row for each ticker.

        If ``fiscal_year`` is provided, fetch that specific year; otherwise
        fetch the most-recent year.  Tickers with no row are skipped.
        """
        rows: List[Dict[str, Any]] = []
        for ticker in tickers:
            if fiscal_year is not None:
                cur = self._conn.execute(
                    "SELECT * FROM metrics_annual WHERE ticker = ? AND fiscal_year = ?",
                    (ticker, fiscal_year),
                )
            else:
                cur = self._conn.execute(
                    "SELECT * FROM metrics_annual WHERE ticker = ? "
                    "ORDER BY fiscal_year DESC LIMIT 1",
                    (ticker,),
                )
            row = cur.fetchone()
            if row is not None:
                rows.append(dict(row))
        return rows
