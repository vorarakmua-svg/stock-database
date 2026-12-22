"""The share splits a filer's own 10-Qs and 10-Ks restate, stored at collection (``filing_splits``), and the split
history taking such a split out of the Yahoo factor that holds it (BUG-184: HON's 1:2 of 2026-06-29 inside Yahoo's
0.9535, a spin-off's 1.907 with it)."""
import sqlite3

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.models.stock_data import StockData
from src.ownership.portfolio import load_splits, split_factor
from src.parsers.xbrl_parser import XBRLParser
from src.valuation.inputs import load_inputs, split_history
from tests.test_fetcher_concurrency import _sec_only_fetcher
from tests.test_split_repeats import _ISRG, _facts

#: Yahoo's HON history since 2025: Solstice's spin-off factor, and the 1:2 reverse split mixed with a spin-off.
HON_YAHOO = [("2025-10-30", 1.061), ("2026-06-29", 0.9535)]
#: HON's 10-Qs: the FY2025 10-K (2026-02-17) on the old basis, the Q2 2026 10-Q (2026-07-23) restating 2025 by half.
HON_FILED = [("2026-02-17", "2026-07-23", 0.5)]

_FILING_SPLITS_DDL = ("CREATE TABLE IF NOT EXISTS filing_splits (ticker TEXT NOT NULL, old_basis_filed TEXT NOT NULL, "
                      "new_basis_filed TEXT NOT NULL, ratio REAL NOT NULL, "
                      "PRIMARY KEY (ticker, old_basis_filed, new_basis_filed, ratio))")


def _db(tmp_path, yahoo, filed, ticker="HON"):
    db_path = tmp_path / "filing_splits.db"
    store = SQLiteStore(db_path=db_path)
    conn = store._connect()
    store._create_schema(conn)
    conn.execute(_FILING_SPLITS_DDL)
    conn.execute("INSERT INTO companies (ticker, sector_class) VALUES (?, 'general')", (ticker,))
    conn.executemany("INSERT INTO split_events (ticker, date, ratio) VALUES (?, ?, ?)",
                     [(ticker, day, ratio) for day, ratio in yahoo])
    conn.executemany("INSERT INTO filing_splits (ticker, old_basis_filed, new_basis_filed, ratio) VALUES (?, ?, ?, ?)",
                     [(ticker, *row) for row in filed])
    conn.commit()
    return db_path, conn


def _history(tmp_path, yahoo, filed):
    _, conn = _db(tmp_path, yahoo, filed)
    try:
        return split_history(conn, "HON")
    finally:
        conn.close()


def test_a_split_the_10qs_restate_is_taken_out_of_the_factor_that_holds_it(tmp_path):
    # HON's 10-Qs restated 2025's counts by half (640.9M to 320.5M for Q2 2025) after the 2026-06-29 reverse split,
    # which Yahoo lists only inside its 0.9535; no 10-K shows it until the FY2026 one.
    history = _history(tmp_path, HON_YAHOO, HON_FILED)
    assert [day for day, _ in history] == ["2025-10-30", "2026-06-29", "2026-06-29"]
    assert [ratio for _, ratio in history] == pytest.approx([1.061, 0.5, 1.907])


def test_without_the_filings_splits_the_factor_stays_whole(tmp_path):
    assert _history(tmp_path, HON_YAHOO, []) == HON_YAHOO


def test_a_split_with_no_factor_in_its_window_adds_nothing(tmp_path):
    # KDP's 2018 reverse merger restated its counts as if 1:29, then 13:3: no Yahoo factor holds either, and the
    # filings alone don't date a split.
    filed = [("2018-04-25", "2018-08-07", 1 / 29), ("2017-10-25", "2018-11-08", 13 / 3)]
    assert _history(tmp_path, HON_YAHOO, filed) == HON_YAHOO


@pytest.mark.parametrize("day, split", [
    ("2026-02-17", False),   # on the last old-basis filing: before the split
    ("2026-02-18", True),
    ("2026-10-23", True),    # the new-basis filing + RESTATED_SPLIT_SLACK_DAYS (92)
    ("2026-10-24", False),
])
def test_the_window_a_factor_holding_the_split_is_read_in(tmp_path, day, split):
    history = _history(tmp_path, [(day, 0.9535)], HON_FILED)
    if split:
        assert history == [(day, 0.5), (day, pytest.approx(1.907))]
    else:
        assert history == [(day, 0.9535)]


def test_a_split_already_in_the_window_isnt_taken_out_again(tmp_path):
    # Yahoo declares the 1:2 itself, beside a spin-off's factor in the same window: the split is Yahoo's already.
    yahoo = [("2026-05-01", 1.2), ("2026-06-29", 0.5)]
    assert _history(tmp_path, yahoo, HON_FILED) == yahoo


def test_of_two_factors_in_the_window_the_nearest_the_split_holds_it(tmp_path):
    history = _history(tmp_path, [("2026-03-02", 1.061), ("2026-06-29", 0.9535)], HON_FILED)
    assert history == [("2026-03-02", 1.061), ("2026-06-29", 0.5), ("2026-06-29", pytest.approx(1.907))]


@pytest.mark.parametrize("factor", [1.0, 0.0, None])
def test_no_factor_isnt_one_to_split(tmp_path, factor):
    assert _history(tmp_path, [("2026-06-29", factor)], HON_FILED) == [("2026-06-29", factor)]


def test_a_filed_ratio_that_isnt_a_share_split_is_ignored(tmp_path):
    assert _history(tmp_path, HON_YAHOO, [("2026-02-17", "2026-07-23", 1.07)]) == HON_YAHOO


def test_a_split_the_10k_vintages_already_took_out_isnt_taken_out_again(tmp_path):
    # DD: the 2020 10-K restated FY2017-18 for the 1:3 Yahoo mixes into 0.4725; its 10-Qs record the same split.
    from tests.test_valuation_inputs import DD_VINTAGES, DD_YAHOO
    _, conn = _db(tmp_path, DD_YAHOO, [("2019-05-03", "2019-08-06", 1 / 3)], ticker="DD")
    conn.executemany("INSERT INTO financials_annual_vintages (ticker, fiscal_year, accn, filed_date, "
                     "weighted_avg_shares_diluted, eps_diluted, net_income) VALUES ('DD', ?, ?, ?, ?, ?, ?)",
                     [(fy, f"{fy}-{filed}", filed, count, eps, income)
                      for fy, filed, count, eps, income in DD_VINTAGES])
    history = split_history(conn, "DD")
    conn.close()
    assert [day for day, _ in history] == ["2019-04-02", "2019-06-03", "2019-06-03", "2026-06-24"]
    assert [ratio for _, ratio in history] == pytest.approx([1.487, 1 / 3, 1.4175, 1 / 3])


def test_a_database_from_before_the_filings_splits_reads_yahoos_history(tmp_path):
    _, conn = _db(tmp_path, HON_YAHOO, [])
    conn.execute("DROP TABLE filing_splits")
    try:
        assert split_history(conn, "HON") == HON_YAHOO
    finally:
        conn.close()


def _hon_inputs(tmp_path, filed):
    """HON as stored on 2026-11-20: FY2023-25 as filed on 2026-02-17 (old basis: 642.8M diluted, FY2025 EPS 7.36),
    Yahoo's 0.9535 after it, and a snapshot on the new basis (317.36M shares at $217.94)."""
    db_path, conn = _db(tmp_path, HON_YAHOO, filed)
    for fy, eps in [(2023, 8.47), (2024, 8.71), (2025, 7.36)]:
        conn.execute("INSERT INTO financials_annual (ticker, fiscal_year, period_end, filed_date, net_income, "
                     "total_equity, eps_diluted, weighted_avg_shares_diluted) "
                     "VALUES ('HON', ?, ?, '2026-02-17', ?, 1.39e10, ?, 6.428e8)", (fy, f"{fy}-12-31", eps * 6.428e8,
                                                                                    eps))
    conn.execute("INSERT INTO market_snapshots (ticker, collected_at, shares_outstanding, market_cap, current_price) "
                 "VALUES ('HON', '2026-11-20T23:22:25', 3.1736e8, ?, 217.94)", (3.1736e8 * 217.94,))
    conn.commit()
    conn.row_factory = sqlite3.Row
    try:
        return load_inputs(conn, "HON")
    finally:
        conn.close()


def test_the_fiscal_years_filed_before_the_split_go_onto_its_basis(tmp_path):
    # The years were filed before 2026-06-29 on the old basis; the price is on the new one. Read as a spin-off's
    # factor, the 0.9535 left every per-share figure at half against the price (Graham, Lynch, multiples, DCF).
    latest = _hon_inputs(tmp_path, HON_FILED).fy_records[-1]
    assert latest.split_factor == pytest.approx(0.5)
    assert latest.eps_diluted == pytest.approx(14.72)
    (tmp_path / "unsplit").mkdir()
    unsplit = _hon_inputs(tmp_path / "unsplit", []).fy_records[-1]
    assert unsplit.split_factor == 1.0 and unsplit.eps_diluted == pytest.approx(7.36)


def test_the_13f_changes_read_the_split_inside_the_factor(tmp_path):
    # Dodge & Cox's HON: 8,019 shares at Q1 2026 and 4,010 at Q3 2026 read as a 50% sale across the 1:2.
    _, conn = _db(tmp_path, HON_YAHOO, HON_FILED)
    try:
        splits = load_splits(conn, {"HON", "AAPL"})
    finally:
        conn.close()
    assert list(splits) == ["HON"]
    assert split_factor(splits["HON"], "2026-03-31", "2026-09-30") == pytest.approx(0.5)


def test_the_13f_changes_take_no_split_history_for_a_ticker_yahoo_lists_none(tmp_path):
    # As before: only a ticker with split events has a split history for the 13F changes; one whose filings alone
    # record a split (EXE's 1:200, dated on its first restated 10-K) isn't adjusted by it.
    _, conn = _db(tmp_path, [], [], ticker="EXE")
    conn.executemany("INSERT INTO financials_annual_vintages (ticker, fiscal_year, accn, filed_date, "
                     "weighted_avg_shares_diluted, eps_diluted, net_income) VALUES ('EXE', 2018, ?, ?, ?, ?, ?)",
                     [("a", "2020-02-27", 909e6, 0.15, 226e6), ("b", "2021-03-01", 4.546e6, 29.26, 226e6)])
    try:
        assert split_history(conn, "EXE") != []
        assert load_splits(conn, {"EXE"}) == {}
    finally:
        conn.close()


def test_the_quarterly_parse_gives_the_splits_its_filings_restate():
    # ISRG's 3:1 of 2021: its Q3 2021 10-Q restated 2020's nine months (120.0M to 360.0M) and EPS.
    found = []
    XBRLParser().extract_quarterly_financials(_facts(_ISRG), splits_found=found)
    assert found == [("2021-02-10", "2021-10-20", 3.0)]


def _stored(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT ticker, old_basis_filed, new_basis_filed, ratio FROM filing_splits "
                            "ORDER BY new_basis_filed").fetchall()
    finally:
        conn.close()


def test_a_collection_stores_the_splits_its_filings_restate(tmp_path, monkeypatch):
    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001035267", "ticker": "ISRG", "source": "sec_edgar", "company_facts": _facts(_ISRG),
        "submissions": {"name": "Intuitive Surgical", "sic": "3845", "filings": []}})
    stock = fetcher.fetch_ticker("ISRG", include_yahoo=False)
    assert stock.filing_splits == [{"old_basis_filed": "2021-02-10", "new_basis_filed": "2021-10-20", "ratio": 3.0}]
    assert "filing_splits" not in stock.to_dict()  # SQLite-only
    fetcher.sqlite_store.export([stock])
    assert _stored(fetcher.sqlite_store.db_path) == [("ISRG", "2021-02-10", "2021-10-20", 3.0)]


def _stock(splits, **kw):
    return StockData(ticker="HON", cik="0000773840", company_name="Honeywell",
                     financials_annual={"2025": {"period_end": "2025-12-31", "revenue": 1.0e10}},
                     filing_splits=splits, **kw)


OLD = {"old_basis_filed": "2016-07-29", "new_basis_filed": "2016-11-09", "ratio": 1 / 3}
NEW = {"old_basis_filed": "2026-02-17", "new_basis_filed": "2026-07-23", "ratio": 0.5}


def test_a_run_that_read_the_whole_record_replaces_the_stored_splits(tmp_path):
    store = SQLiteStore(db_path=tmp_path / "s.db")
    store.export([_stock([OLD])])
    store.export([_stock([NEW])])
    assert _stored(store.db_path) == [("HON", "2026-02-17", "2026-07-23", 0.5)]
    store.export([_stock([])])
    assert _stored(store.db_path) == []


def test_a_run_without_its_quarters_keeps_the_stored_splits(tmp_path):
    store = SQLiteStore(db_path=tmp_path / "s.db")
    store.export([_stock([NEW])])
    store.export([_stock(None)])
    assert _stored(store.db_path) == [("HON", "2026-02-17", "2026-07-23", 0.5)]


@pytest.mark.parametrize("partial", [
    {"predecessor_error": "503 Server Error"},           # a run that only fills (BUG-179)
    {"errors": ["SEC EDGAR: companyfacts timed out"]},   # a part read
])
def test_a_run_that_read_part_of_the_record_only_adds(tmp_path, partial):
    store = SQLiteStore(db_path=tmp_path / "s.db")
    store.export([_stock([OLD])])
    store.export([_stock([NEW], **partial)])
    assert _stored(store.db_path) == [("HON", "2016-07-29", "2016-11-09", pytest.approx(1 / 3)),
                                      ("HON", "2026-02-17", "2026-07-23", 0.5)]
