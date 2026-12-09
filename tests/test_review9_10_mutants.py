"""BUG-081 part 2: tests that hold the rules code reviews 9 and 10 found no test for (mutants of them survived).

Each test says which mutant of the code at HEAD it kills (qa/evidence/bug081b-mutants.json). Several of the reviews'
mutants named code that has moved since (BUG-103's served day replaced ``unpriced``); the tests pin its successor.
"""
import sqlite3

import pandas as pd
import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.fetchers.yahoo_handler import YahooHandler
from src.parsers.ttm import compute_ttm
from src.parsers.xbrl_parser import XBRLParser, _split_ratio, _split_restatements
from src.valuation.inputs import _dividend_onto, _yahoo_dividend_factors, bars_to_price_factor, load_inputs
from tests.test_store_migration import _pre_flag_db, _pre_served_day_db, _stub_stock
from tests.test_valuation_inputs import _dividend_payer_db, _foreign_issuer_db
from tests.test_xbrl_parser import _scale_mixed_year, _split_restated_facts


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


# --- BUG-083 (review 9): the migration's column and flags arrive together, under the write lock -----------------------

class _Recording:
    """A connection that notes every statement and, at one that starts with *interrupt_on*, raises Ctrl+C."""

    def __init__(self, conn, interrupt_on=None, after=None):
        self._conn, self.statements, self._interrupt_on, self._after = conn, [], interrupt_on, after
        self._last = ""

    def execute(self, sql, *args):
        self.statements.append(sql)
        if self._after is not None and sql == "BEGIN IMMEDIATE" and self._after in self._last:
            self._after = None
            self.on_lock_wait()
        self._last = sql
        if self._interrupt_on and sql.startswith(self._interrupt_on):
            raise KeyboardInterrupt
        return self._conn.execute(sql, *args)

    def on_lock_wait(self):  # pragma: no cover - overridden where a race is staged
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)


_MIGRATIONS = [
    pytest.param(_pre_flag_db, "UPDATE price_bars SET dividend_adjusted", "price_bars", "dividend_adjusted",
                 id="dividend_adjusted"),
    pytest.param(_pre_served_day_db, "UPDATE dividend_events SET served_on", "dividend_events", "served_on",
                 id="served_on"),
]


@pytest.mark.parametrize("build, interrupt_on, table, column", _MIGRATIONS)
def test_a_migration_takes_the_write_lock_first_and_rolls_back_on_ctrl_c(tmp_path, build, interrupt_on, table, column):
    # BUG-081 (review 9's M5; mutants: the migration's BEGIN deferred, not IMMEDIATE; its `except BaseException` an
    # `except Exception`). It is the migration that undoes itself, not the connection's close after it: interrupted as
    # the rows are written, the connection it was given holds no transaction and no column, and its transaction
    # began with the write lock (a deferred BEGIN lets two first runs both read "no column" and one fail "database is
    # locked").
    store = SQLiteStore(build(tmp_path))
    conn = store._connect()
    store._create_schema(conn)
    recording = _Recording(conn, interrupt_on=interrupt_on)
    with pytest.raises(KeyboardInterrupt):
        store._migrate(recording)
    begun = [s for s in recording.statements if s.startswith("BEGIN")]
    assert begun == ["BEGIN IMMEDIATE"], recording.statements
    assert not conn.in_transaction
    assert column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    conn.close()


def test_the_columns_a_table_lacks_are_added_under_the_write_lock_and_undone_on_ctrl_c(tmp_path):
    # BUG-081 (review 9's M5, the same two mutants in ``_ensure_columns``, BUG-098).
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (a TEXT)")
    conn.commit()
    recording = _Recording(conn, interrupt_on="ALTER TABLE t ADD COLUMN \"b\"")
    with pytest.raises(KeyboardInterrupt):
        SQLiteStore._ensure_columns(recording, "t", {"a": "TEXT", "b": "REAL", "c": "REAL"})
    assert [s for s in recording.statements if s.startswith("BEGIN")] == ["BEGIN IMMEDIATE"]
    assert not conn.in_transaction
    assert [row[1] for row in conn.execute("PRAGMA table_info(t)")] == ["a"]
    conn.close()


def test_the_loser_of_two_first_runs_finds_the_flag_column_the_winner_added(tmp_path, monkeypatch):
    # BUG-081 (review 9's M5; mutants: no re-check under the lock, the BEGIN deferred): BUG-122's test for `served_on`,
    # for BUG-083's own migration. Two first runs on a database from before the flag both see no column; one takes the
    # write lock first and adds and flags it; the other must look again, or it fails "duplicate column name:
    # dividend_adjusted" and loses its whole batch (3 of 3 on review 9's two runs). A deferred BEGIN takes no lock
    # at that point, so the race staged there never happens.
    db = _pre_flag_db(tmp_path)
    real_connect = SQLiteStore._connect
    racers = []

    class WinnerFirst(_Recording):
        raced = False

        def on_lock_wait(self):
            self.raced = True
            other = sqlite3.connect(db)
            other.execute("ALTER TABLE price_bars ADD COLUMN dividend_adjusted INTEGER")
            other.execute("UPDATE price_bars SET dividend_adjusted = 1")
            other.commit()
            other.close()

    def connect(self):
        racers.append(WinnerFirst(real_connect(self), after="table_info(price_bars)"))
        return racers[-1]

    monkeypatch.setattr(SQLiteStore, "_connect", connect)
    result = SQLiteStore(db).write_batch([_stub_stock("ZZZ")])
    monkeypatch.undo()
    assert result.stored == ["ZZZ"], result
    assert any(racer.raced for racer in racers)  # the race happened, at the write lock
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT ticker, dividend_adjusted FROM price_bars ORDER BY ticker").fetchall() == [
            ("KO", 1), ("PEP", 1)]
    finally:
        conn.close()


# --- BUG-103's served day (the successor of review 9's `unpriced`, BUG-078) ------------------------------------------

@pytest.mark.parametrize("splits, onto, served_on, factor", [
    # a split after the price's day is in a payment Yahoo served after it, and not in the price
    ([("2026-08-01", 10.0)], "2026-06-12", None, 10.0),
    ([("2026-08-01", 10.0)], "2026-06-12", "2026-09-01", 10.0),
    # ...and in neither when it came after the payment was served too
    ([("2026-08-01", 10.0)], "2026-06-12", "2026-07-01", 1.0),
    # a split on the price's own day is in the price (a quote that day is after it): nothing to move
    ([("2026-06-12", 10.0)], "2026-06-12", None, 1.0),
    ([("2026-06-12", 10.0)], "2026-06-12", "2026-06-12", 1.0),
    # a split on the day the payment was served is in the payment: still a split after the price to move it by
    ([("2026-09-01", 4.0)], "2026-06-12", "2026-09-01", 4.0),
    # a split between the payment's day and the price's is in the price only: the payment goes onto its basis
    ([("2026-03-01", 4.0)], "2026-06-12", "2026-01-01", 0.25),
    # ...on the price's own day too
    ([("2026-06-12", 4.0)], "2026-06-12", "2026-03-01", 0.25),
    # ...but one on the payment's own served day is in both
    ([("2026-03-01", 4.0)], "2026-06-12", "2026-03-01", 1.0),
    # Yahoo adjusts a payment for every factor, not only a share split's: a spin-off's 1.327 goes the same way
    ([("2026-08-01", 1.327)], "2026-06-12", None, 1.327),
    ([("2026-03-01", 1.327)], "2026-06-12", "2026-01-01", pytest.approx(1 / 1.327)),
    ([("2026-08-01", 1.04)], "2026-06-12", "2026-09-01", 1.04),
])
def test_a_dividend_goes_onto_the_price_day_split_basis_by_every_factor_after_its_served_day(
        splits, onto, served_on, factor):
    # BUG-081 (review 9's m78_split_on_price_day, m78_share_splits_only, on ``_dividend_onto``, BUG-103's successor of
    # ``unpriced``, and variants of the day boundaries).
    assert _dividend_onto(splits, onto, served_on) == factor


# --- BUG-094: the bars' basis against the price's (review 10) --------------------------------------------------------

@pytest.mark.parametrize("splits, priced_on, last_bar, factor", [
    # the bars end after a split the price predates: the split is in them only, so a close times the factor
    ([("2026-06-12", 4.0)], "2026-06-01", "2026-06-20", 4.0),
    # ...a split on the bars' last day is in the bars; on the price's day it is in the price too
    ([("2026-06-20", 4.0)], "2026-06-01", "2026-06-20", 4.0),
    ([("2026-06-01", 4.0)], "2026-06-01", "2026-06-20", 1.0),
    # the price follows a split the bars end before: in the price only, so a close divided by it
    ([("2026-06-12", 4.0)], "2026-06-20", "2026-06-01", 0.25),
    ([("2026-06-20", 4.0)], "2026-06-20", "2026-06-01", 0.25),
    # ...but a split on the bars' last day is in them
    ([("2026-06-12", 4.0)], "2026-06-20", "2026-06-12", 1.0),
    # Yahoo divides the bars by a spin-off's factor as by a split's: both branches count it
    ([("2026-06-12", 1.327)], "2026-06-01", "2026-06-20", 1.327),
    ([("2026-06-12", 1.327)], "2026-06-20", "2026-06-01", pytest.approx(1 / 1.327)),
    ([("2026-06-12", 4.0), ("2026-06-13", 1.327)], "2026-06-20", "2026-06-01", pytest.approx(0.25 / 1.327)),
    # no price day, or no bars: nothing to put on a basis
    ([("2026-06-12", 4.0)], None, "2026-06-20", 1.0),
    ([("2026-06-12", 4.0)], "2026-06-20", None, 1.0),
])
def test_the_bars_go_onto_the_prices_basis_by_every_factor_between_their_last_day_and_the_prices(
        splits, priced_on, last_bar, factor):
    # BUG-081 (review 10's m94_divide_inclusive, m94_simple_ratios_only on ``bars_to_price_factor``, and variants of
    # its other three boundaries).
    assert bars_to_price_factor(splits, priced_on, last_bar) == factor


class _Ticker:
    """yfinance's Ticker as _get_dividend_history reads it: the chart's dividends, and a quote *info* that failed."""

    def __init__(self, dividends, info):
        self.dividends = dividends
        self._info = info

    @property
    def info(self):
        if isinstance(self._info, Exception):
            raise self._info
        return self._info


@pytest.mark.parametrize("info", [None, {}, RuntimeError("quoteSummary failed")], ids=["none", "empty", "raises"])
def test_a_quote_that_failed_leaves_the_charts_dividends_alone(info):
    # BUG-081 (review 10's m94_info_none_unguarded): under yfinance 1.0's real failure shape (`info` raises once, then
    # answers None) the payments the chart served were dropped with the quote, and with them the split the same run
    # stored: KO-like multiples read 98.34 against 983.37 (BUG-094). The chart's payments are the run's own.
    series = pd.Series([0.5, 0.5], index=pd.DatetimeIndex(["2026-02-16", "2026-05-15"]), name="Dividends")
    result = YahooHandler(rate_limit_delay=0)._get_dividend_history(_Ticker(series, info))
    assert "error" not in result, result
    assert [p["date"] for p in result["dividend_payments"]] == ["2026-02-16", "2026-05-15"]
    assert result["dividend_rate"] is None


# --- BUG-084: Yahoo's adjustment dates from its last adjusted bar (review 10) -----------------------------------------

def test_a_dividend_after_the_last_flagged_bar_is_not_undone_beside_a_later_market_close(tmp_path):
    # BUG-081 (review 10's m84_served_any_bar): Yahoo's adjusted bars date when it served them; a bar stored as a market
    # close (unflagged) after them says nothing of what Yahoo adjusted, so a dividend between the last flagged bar and
    # that close was never in the flagged ones and isn't undone. The cutoff is the last flagged bar, not any bar.
    conn = _connect(_dividend_payer_db(tmp_path, "flagged"))
    conn.execute("INSERT INTO dividend_events (ticker, date, amount) VALUES ('PAY', '2023-02-15', 1.0)")
    conn.execute("INSERT INTO price_bars (ticker, date, close, dividend_adjusted) "
                 "VALUES ('PAY', '2023-03-01', 99.0, NULL)")
    conn.commit()
    factors = _yahoo_dividend_factors(conn, "PAY", True, [])
    conn.close()
    assert [ex for ex, _ in factors] == ["2022-06-14", "2022-03-14"]


# --- BUG-093: the last collection with Yahoo, from the bars when no run row says (review 10) -------------------------

def _store_with_snapshot(tmp_path, snapshot_at, bars=(), runs=()):
    db = tmp_path / "stock.db"
    store = SQLiteStore(db_path=db)
    conn = store._connect()
    store._create_schema(conn)
    conn.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price) VALUES ('AAA', ?, 100.0)",
                 (snapshot_at,))
    conn.executemany("INSERT INTO price_bars (ticker, date, close) VALUES ('AAA', ?, 100.0)", [(d,) for d in bars])
    conn.executemany("INSERT INTO collection_runs (ticker, collected_at, data_sources) VALUES ('AAA', ?, ?)", runs)
    conn.commit()
    conn.close()
    return store


def test_the_last_collection_with_yahoo_is_its_run_row_else_its_latest_bar(tmp_path):
    # BUG-081 (review 10's m93_no_bar_fallback): a ticker no run row of Yahoo's names (stored by a path that wrote
    # none) still has bars, which only Yahoo gives.
    store = _store_with_snapshot(tmp_path, "2026-06-12T12:00:00-04:00", bars=("2026-05-29", "2026-06-01"))
    conn = sqlite3.connect(store.db_path)
    assert store._priced_and_collected(conn, "AAA") == ("2026-06-12", "2026-06-01")
    conn.execute("INSERT INTO collection_runs (ticker, collected_at, data_sources) VALUES ('AAA', "
                 "'2026-05-20T12:00:00-04:00', 'sec_edgar')")  # a run without Yahoo is none of Yahoo's
    assert store._priced_and_collected(conn, "AAA")[1] == "2026-06-01"
    conn.execute("INSERT INTO collection_runs (ticker, collected_at, data_sources) VALUES ('AAA', "
                 "'2026-05-20T12:00:00-04:00', 'yahoo_finance, sec_edgar') ON CONFLICT DO NOTHING")
    conn.execute("UPDATE collection_runs SET data_sources = 'yahoo_finance, sec_edgar'")
    assert store._priced_and_collected(conn, "AAA")[1] == "2026-05-20"  # the run row first, not the later bar
    conn.close()


def test_a_split_after_the_last_bar_and_before_the_price_counts_without_a_run_row(tmp_path):
    # BUG-081 (review 10's m93_no_bar_fallback): the bars date the last collection, so a split Yahoo lists after them
    # that the store lacks may have come after it (the stored price's day is later than the split's).
    store = _store_with_snapshot(tmp_path, "2026-06-12T12:00:00-04:00", bars=("2026-06-01",))
    split = {"date": "2026-06-05", "ratio": 10.0}
    assert store.factors_since_collection("AAA", [split]) == [split]
    assert store.factors_since_collection("AAA", [{"date": "2026-05-29", "ratio": 10.0}]) == []


# --- BUG-076: the ADS count on today's split basis (review 9) --------------------------------------------------------

def test_a_one_to_one_filer_with_a_split_after_its_20_f_is_still_one_to_one(tmp_path):
    # BUG-081 (review 9's m76_filed_count_unsplit): the filed count is read on today's basis, the split moves the
    # records by 4 and Yahoo's count is 4x too. Without the split factor a 1:1 filer reads 0.25 (Graham 4.63 against
    # 18.52, Lynch 3.98 against 15.92, on review 9's figures): unreadable, and its per-share models unvalued.
    db_path = _foreign_issuer_db(tmp_path, "20-F", 5.0e9, 20.0e9, 105.0, period_end_shares=5.0e9)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO split_events (ticker, date, ratio) VALUES ('ADR', '2026-06-12', 4.0)")
    conn.commit()
    conn.close()
    conn = _connect(db_path)
    inputs = load_inputs(conn, "ADR")
    conn.close()
    latest = inputs.fy_records[-1]
    assert (inputs.ads_ratio, inputs.ads_unreadable) == (1.0, None)
    assert (round(latest.eps_diluted, 6), round(latest.shares)) == (0.425, round(20.0e9))


# --- BUG-074: counts are averaged, quarters' own counts, flows are differences (review 9) ----------------------------

def test_a_trailing_years_basic_count_is_the_four_quarters_average_too():
    # BUG-081 (review 9's m74_ttm_basic_summed): test_ttm sets only the diluted count.
    quarterly = {end: {"period_end": end, "weighted_avg_shares_basic": 100.0, "weighted_avg_shares_diluted": 110.0,
                       "net_income": 10.0}
                 for end in ("2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31")}
    row = compute_ttm(quarterly)["2024-12-31"]
    assert (row["weighted_avg_shares_basic"], row["weighted_avg_shares_diluted"], row["net_income"]) == (
        100.0, 110.0, 40.0)


def test_a_flow_quarter_is_the_year_to_date_difference_even_where_a_10_q_tags_its_own_3_months():
    # BUG-081 (review 9's m74_own_for_flows_too; a design choice review 9 left alone, so pinned as it is): a 10-Q's own
    # 3-month figure for a flow (restated here, 140 beside the year-to-date 250 less 100) isn't used: BUG-074's own
    # figure is for a weighted-average count, which isn't additive.
    def entry(val, start, end, fp, form="10-Q"):
        return {"val": val, "start": start, "end": end, "fy": 2024, "fp": fp, "form": form, "filed": end, "accn": end}

    income = [entry(100.0, "2024-01-01", "2024-03-31", "Q1"), entry(250.0, "2024-01-01", "2024-06-30", "Q2"),
              entry(140.0, "2024-04-01", "2024-06-30", "Q2"), entry(330.0, "2024-01-01", "2024-09-30", "Q3"),
              entry(450.0, "2024-01-01", "2024-12-31", "FY", "10-K")]
    quarterly = XBRLParser().extract_quarterly_financials({"facts": {"us-gaap": {"NetIncomeLoss": {"units": {
        "USD": income}}}}})
    assert [quarterly[end]["net_income"] for end in sorted(quarterly)] == [100.0, 150.0, 80.0, 120.0]


# --- BUG-082: the split basis of a year's quarters (review 10) -------------------------------------------------------

def test_a_years_quarters_stay_on_the_basis_of_its_full_year_figure_not_its_latest_rung():
    # BUG-081 (review 10's m82_year_basis_latest_rung; BUG-082's entry called it equivalent in practice, review 10 moved
    # BKNG's FY2025 Q2 EPS from 27.38 to 1.0952). The basis is the annual record's: the latest filing of the year's
    # full-year figure. AMZN's FY2021 here is filed once, before the split (K-21: 64.81), while its half year and nine
    # months are restated by the 10-Qs of 2022 (1.55, 1.85): the quarters stay on the pre-split basis the year is on.
    facts = _split_restated_facts()
    us_gaap = facts["facts"]["us-gaap"]
    for tag, unit in (("EarningsPerShareDiluted", "USD/shares"), ("WeightedAverageNumberOfDilutedSharesOutstanding",
                                                                   "shares")):
        entries = us_gaap[tag]["units"][unit]
        entries[:] = [e for e in entries if not (e.get("start") == "2021-01-01" and e["end"] == "2021-12-31"
                                                 and e["accn"] == "K-22")]
    quarterly = XBRLParser().extract_quarterly_financials(facts)
    assert [quarterly[end]["eps_diluted"] for end in ("2021-03-31", "2021-06-30", "2021-09-30", "2021-12-31")] == [
        15.79, pytest.approx(15.21), pytest.approx(6.0), pytest.approx(27.81)]
    assert [round(quarterly[end]["weighted_avg_shares_diluted"] / 1e6, 1) for end in sorted(quarterly)
            if end >= "2021"] == [512.0, 514.0, 516.0, 518.0]


def test_a_quarters_own_count_keeps_its_split_level_for_the_trailing_year():
    # BUG-081 (review 10's m82_own_no_level): a 10-Q after the split tags Q2 2021's own 3-month count (10.27B), which
    # the quarter takes as filed, on its year's basis (20); the trailing year's average needs that level to put its
    # four quarters on one. Without it Q2's count is read as pre-split and scaled 20x (LRCX's 1.286B read 9.994B,
    # 2,220 TTM cells in 28 tickers).
    facts = _split_restated_facts()
    facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"].append(
        {"val": 10.27e9, "start": "2021-04-01", "end": "2021-06-30", "accn": "Q2-22", "form": "10-Q",
         "filed": "2022-07-29", "fy": 2022, "fp": "Q2"})
    quarterly = XBRLParser().extract_quarterly_financials(facts)
    assert quarterly["2021-06-30"]["weighted_avg_shares_diluted"] == 10.27e9
    assert quarterly["2021-06-30"]["_split_levels"]["weighted_avg_shares_diluted"] == 20.0
    levels = {end: dict(period["_split_levels"]) for end, period in quarterly.items() if "_split_levels" in period}
    ttm = compute_ttm(quarterly, levels)["2021-12-31"]
    counts = [quarterly[end]["weighted_avg_shares_diluted"] for end in ("2021-03-31", "2021-06-30", "2021-09-30",
                                                                         "2021-12-31")]
    assert ttm["weighted_avg_shares_diluted"] == pytest.approx(sum(counts) / 4)
    assert 10.2e9 < ttm["weighted_avg_shares_diluted"] < 10.4e9


@pytest.mark.parametrize("ratio, split", [
    (2.0, 2.0), (1.5, 1.5), (3.0, 3.0), (50.0, 50.0), (0.5, 0.5), (1 / 3, 1 / 3), (2 / 3, 2 / 3), (1 / 50, 1 / 50),
    (1.5 * 1.004, 1.5), (1.5 * 1.006, None),      # the counts' rounding is 0.5%, not 2%
    (1.25, None), (4 / 3, None), (0.8, None), (0.75, None), (1.45, None),  # 5:4 and 4:3 are no split: from 3:2 up
    (1.0, None), (53.0, None), (1 / 53, None),
])
def test_a_ratio_two_filings_give_for_a_count_is_a_split_from_3_to_2_up_to_50_to_1_within_half_a_percent(ratio, split):
    # BUG-081 (review 10's m82_range_from_1_2: a range from 1.2 reads an acquisition's 5:4 or 4:3 restatement as a
    # split).
    assert _split_ratio(ratio) == (pytest.approx(split) if split is not None else None)


def test_two_counts_restated_by_five_to_four_show_no_split():
    # BUG-081 (review 10's m82_range_from_1_2) through the restatement finder: a 5:4 and a 3:2 control.
    def counts(ratio):
        def entry(val, end, form, filed):
            return {"val": val, "start": "2021-01-01", "end": end, "form": form, "filed": filed, "accn": filed,
                    "fy": 2021, "fp": "Q"}

        basic = [entry(1000.0, "2021-03-31", "10-Q", "2021-05-01"),
                 entry(1000.0 * ratio, "2021-03-31", "10-Q", "2021-11-01")]
        diluted = [entry(1100.0, "2021-06-30", "10-Q", "2021-08-01"),
                   entry(1100.0 * ratio, "2021-06-30", "10-Q", "2021-11-01")]
        return {"WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": basic}},
                "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": diluted}}}

    assert _split_restatements(counts(1.25)) == []
    assert _split_restatements(counts(1.5)) == [("2021-08-01", "2021-11-01", 1.5)]


# --- BUG-092: a year's counts on one scale (review 10) ---------------------------------------------------------------

def _without_rung(facts, end):
    """*facts* without the EPS and net income of the rung ending *end* (its count has nothing to be checked by)."""
    for tag in ("EarningsPerShareDiluted", "NetIncomeLoss"):
        units = facts["facts"]["us-gaap"][tag]["units"]
        facts["facts"]["us-gaap"][tag]["units"] = {u: [e for e in entries if e["end"] != end]
                                                   for u, entries in units.items()}
    return facts


def test_a_count_whose_rescale_no_other_rung_is_within_twofold_of_keeps_its_scale():
    # BUG-081 (review 10's m92_wide_band: a corroboration band of 0.1 to 10, not 0.5 to 2): the half year's 100 thousand
    # implies 100 million (net income over EPS), but no other rung is within a factor of two of that (30 million), so
    # the EPS may be the mis-scaled figure and the count stands as filed: the half year's quarter is then no count
    # (its share-days less the first quarter's is negative). A rung 3x off every other is no corroboration.
    facts = _scale_mixed_year((30.0e6, 100.0e3, 30.0e6, 30.0e6), eps=(1.0, 1.0, 1.0, 1.0), true=(100.0e6,) * 4)
    quarterly = XBRLParser().extract_quarterly_financials(facts)
    assert "weighted_avg_shares_diluted" not in quarterly.get("2021-06-30", {})
    assert quarterly["2021-03-31"]["weighted_avg_shares_diluted"] == 30.0e6


def test_a_count_within_the_checked_band_of_its_eps_is_the_only_one_that_sets_its_years_scale():
    # BUG-081 (review 10's m92_checked_tolerance_50pct): a rung is checked when its count is within 10% of the one its
    # net income and EPS imply; two rungs 30% off are no check, and mustn't pull the year's reference (the median of
    # the checked rungs) away from the one that is. The nine months' count, in thousands, has no EPS and takes the
    # scale the checked first quarter has (751.0M), 751.9M, and its quarter is 0.31B; with the 30%-off rungs in the
    # reference (median 976M) it would stay in thousands, and be no count.
    facts = _scale_mixed_year((751.0e6, 976.3e6, 751_900.0, 977.0e6), eps=(2.05, 4.42, 7.26, 10.04),
                              true=(751.0e6, 751.6e6, 751.9e6, 751.8e6))
    quarterly = XBRLParser().extract_quarterly_financials(_without_rung(facts, "2021-09-30"))
    # (the nine months' 751.9e6 x 272 days less the half year's 976.3e6 x 180, over the quarter's 92 days)
    assert quarterly["2021-09-30"]["weighted_avg_shares_diluted"] == pytest.approx(
        (751.9e6 * 272 - 976.3e6 * 180) / 92)


def test_a_basic_count_is_checked_against_basic_eps_not_diluted():
    # BUG-081 (review 10's m92_basic_vs_diluted_eps; BRK-B's basic counts went back to x10^6): a filer's basic and
    # diluted EPS differ (here by 25%, past the 10% a check allows), so a basic count checked against the diluted EPS
    # is checked by none: the year's last rung, tagged in millions, stays so and its quarter is no count.
    facts = _scale_mixed_year((751.0e6, 751.6e6, 751.9e6, 751.8), eps=(2.05, 4.42, 7.26, 10.04))
    us_gaap = facts["facts"]["us-gaap"]
    us_gaap["WeightedAverageNumberOfSharesOutstandingBasic"] = us_gaap.pop(
        "WeightedAverageNumberOfDilutedSharesOutstanding")
    us_gaap["EarningsPerShareBasic"] = us_gaap["EarningsPerShareDiluted"]
    us_gaap["EarningsPerShareDiluted"] = {"units": {"USD/shares": [
        dict(e, val=e["val"] / 1.25) for e in us_gaap["EarningsPerShareBasic"]["units"]["USD/shares"]]}}
    quarterly = XBRLParser().extract_quarterly_financials(facts)
    assert round(quarterly["2021-12-31"]["weighted_avg_shares_basic"] / 1e6, 2) == 751.5


def test_a_year_to_date_count_that_steps_to_exactly_zero_makes_no_quarter():
    # BUG-081 (review 10's m92_derived_zero_kept, "equivalent on the copies": a real ladder rarely steps to exactly
    # zero, but the rule is "never a count at or below zero", BUG-092). The first quarter's 180M over 89 days and the
    # half year's 89M over 180 days are the same share-days, so the half year's quarter is 0 shares: no count.
    def entry(val, end, form, fp):
        return {"val": val, "start": "2021-01-01", "end": end, "form": form, "filed": end, "accn": end, "fy": 2021,
                "fp": fp}

    shares = [entry(180.0e6, "2021-03-31", "10-Q", "Q1"), entry(89.0e6, "2021-06-30", "10-Q", "Q2")]
    quarterly = XBRLParser().extract_quarterly_financials(
        {"facts": {"us-gaap": {"WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": shares}}}}})
    assert quarterly["2021-03-31"]["weighted_avg_shares_diluted"] == 180.0e6
    assert "weighted_avg_shares_diluted" not in quarterly.get("2021-06-30", {})


def test_a_quarters_own_3_month_count_that_isnt_positive_is_no_count():
    # BUG-081 (review 10's m92_own_nonpositive; equivalent: the rungs are filtered to positive counts before the own
    # counts are read, so the own rule's own `val > 0` repeats it). Pinned here so that the rule, wherever it sits,
    # holds: a filed 3-month zero is no count, and the quarter is the ladder's.
    def entry(val, start, end, form, fp):
        return {"val": val, "start": start, "end": end, "form": form, "filed": end, "accn": end, "fy": 2021, "fp": fp}

    shares = [entry(100.0e6, "2021-01-01", "2021-03-31", "10-Q", "Q1"),
              entry(100.0e6, "2021-01-01", "2021-06-30", "10-Q", "Q2"),
              entry(0.0, "2021-04-01", "2021-06-30", "10-Q", "Q2")]
    quarterly = XBRLParser().extract_quarterly_financials(
        {"facts": {"us-gaap": {"WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": shares}}}}})
    assert quarterly["2021-06-30"]["weighted_avg_shares_diluted"] == pytest.approx(100.0e6, rel=1e-3)
