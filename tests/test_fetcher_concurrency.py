"""Tests that parallel fetch_multiple preserves order and matches sequential."""

import copy
import json
import sqlite3
import time
from datetime import datetime

import pytest

from src.config import AppConfig, StorageConfig
from src.fetchers.fred_handler import FREDHandler
from src.fetchers.sec_handler import SECHandler
from src.fetchers.stock_data_fetcher import StockDataFetcher
from src.fetchers.yahoo_handler import YahooHandler
from src.models.stock_data import StockData
from src.parsers.annual_record import clean_annual
from src.parsers.annual_snapshots import build_snapshots
from src.parsers.xbrl_parser import XBRLParser
from tests.test_sec_cache import _FakeResp
from tests.test_xbrl_instance import CONTEXTS, instance
from tests.test_xbrl_parser import _split_restated_facts


def _make_fetcher(tmp_path, workers):
    config = AppConfig(
        storage=StorageConfig(base_dir=tmp_path),
        max_workers=workers,
    )
    return StockDataFetcher(config=config)


def test_parallel_preserves_input_order(tmp_path, monkeypatch):
    fetcher = _make_fetcher(tmp_path, workers=4)

    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        # Tiny stagger so threads genuinely interleave.
        time.sleep(0.01)
        return StockData(ticker=ticker)

    monkeypatch.setattr(fetcher, "fetch_ticker", fake_fetch)

    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    results = fetcher.fetch_multiple(tickers)
    assert [s.ticker for s in results] == tickers


def test_parallel_matches_sequential(tmp_path, monkeypatch):
    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        return StockData(ticker=ticker, company_name=f"{ticker} Inc.")

    seq = _make_fetcher(tmp_path / "seq", workers=1)
    par = _make_fetcher(tmp_path / "par", workers=4)
    monkeypatch.setattr(seq, "fetch_ticker", fake_fetch)
    monkeypatch.setattr(par, "fetch_ticker", fake_fetch)

    tickers = ["AAA", "BBB", "CCC"]
    assert [s.ticker for s in seq.fetch_multiple(tickers)] == \
           [s.ticker for s in par.fetch_multiple(tickers)]


def test_failure_becomes_error_stock(tmp_path, monkeypatch):
    fetcher = _make_fetcher(tmp_path, workers=2)

    def boom(ticker, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(fetcher, "fetch_ticker", boom)
    results = fetcher.fetch_multiple(["AAA", "BBB"])
    assert len(results) == 2
    assert all(s.errors for s in results)


def test_compute_metrics_is_sector_aware(tmp_path):
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="RIT", cik="000", company_name="R Inc.")
    stock.sector_class = "reit"
    stock.financials_annual = {
        "2024": {"net_income": 100.0, "depreciation_amortization": 40.0,
                 "capex": 10.0, "revenue": 500.0, "total_assets": 2000.0,
                 "total_equity": 800.0},
    }
    fetcher._compute_metrics(stock)
    cm = stock.calculated_metrics
    assert cm["ffo"] == 140.0                 # REIT ratio present
    assert cm["roic"] is None                 # suppressed for REITs
    assert cm["historical"]["2024"]["ffo"] == 140.0


def test_assess_flags_magnitude_outlier_end_to_end(tmp_path):
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="BAD", cik="000", company_name="Bad Inc.")
    # Full required-field set so the only finding is the revenue outlier, not
    # unrelated missing-field findings.
    # Spike is in interior year 2022 (reverts in 2023) — the new spike-and-revert
    # logic only flags a value that is >=100x BOTH its chronological neighbours;
    # the latest year is never flagged (no future neighbour to confirm reversion).
    base = {"net_income": 1.0e8, "operating_income": 1.5e8, "total_assets": 2.0e9,
            "total_liabilities": 1.0e9, "total_equity": 1.0e9, "operating_cash_flow": 2.0e8}
    stock.financials_annual = {
        "2021": {"fiscal_year": 2021, "revenue": 1.0e9, **base},
        "2022": {"fiscal_year": 2022, "revenue": 1.2e12, **base},  # 1000x spike (interior)
        "2023": {"fiscal_year": 2023, "revenue": 1.1e9, **base},   # reverts
        "2024": {"fiscal_year": 2024, "revenue": 1.2e9, **base},
    }
    # Cleaned as the run cleans an annual record (build_annual_record): the outlier survives the cleaning.
    stock.financials_annual = clean_annual(stock.financials_annual, [])
    fetcher._compute_metrics(stock)
    fetcher._assess(stock)
    codes = [f["code"] for f in stock.data_quality["findings"]]
    assert "magnitude_outlier" in codes
    assert stock.data_quality["score"] < 100


def test_assess_clean_company_scores_100(tmp_path):
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="OK", cik="000", company_name="OK Inc.")
    stock.financials_annual = {
        str(y): {"fiscal_year": y, "revenue": 1.0e9 + (y - 2021) * 1.0e8,
                 "net_income": 1.0e8, "operating_income": 1.5e8,
                 "total_assets": 2.0e9, "total_liabilities": 1.0e9,
                 "total_equity": 1.0e9, "operating_cash_flow": 2.0e8}
        for y in (2021, 2022, 2023, 2024)
    }
    warnings: list = []
    stock.financials_annual = clean_annual(stock.financials_annual, warnings)  # as build_annual_record cleans it
    assert warnings == []
    fetcher._compute_metrics(stock)
    fetcher._assess(stock)
    integrity_codes = {"magnitude_outlier", "cashflow_imbalance",
                       "quarterly_sum_mismatch", "ratio_out_of_bounds"}
    codes = {f["code"] for f in stock.data_quality["findings"]}
    assert not (codes & integrity_codes)   # no integrity findings on clean data
    assert stock.data_quality["score"] == 100


def test_assess_reads_quarters_against_the_years_vintages(tmp_path):
    # BUG-430: a year a later 10-K restated has quarters summing to the year as it stood then; the run's vintages
    # (financials_annual_vintages) hold that figure, so no quarterly_sum_mismatch
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="OK", cik="000", company_name="OK Inc.")
    stock.financials_annual = {
        str(y): {"fiscal_year": y, "revenue": 1.0e9 + (y - 2021) * 1.0e8,
                 "net_income": 1.0e8, "operating_income": 1.5e8,
                 "total_assets": 2.0e9, "total_liabilities": 1.0e9,
                 "total_equity": 1.0e9, "operating_cash_flow": 2.0e8}
        for y in (2021, 2022, 2023, 2024)
    }
    stock.financials_annual = clean_annual(stock.financials_annual, [])
    stock.financials_quarterly = {end: {"fiscal_year": 2024, "fiscal_quarter": q, "revenue": 0.3e9}
                                  for q, end in enumerate(("2024-03-31", "2024-06-30", "2024-09-30",
                                                           "2024-12-31"), start=1)}
    fetcher._compute_metrics(stock)
    fetcher._assess(stock)
    assert "quarterly_sum_mismatch" in {f["code"] for f in stock.data_quality["findings"]}  # 1.2B beside 1.3B
    stock.financials_annual_vintages = {"2024": {"0000000000-25-000001": {"revenue": 1.2e9}}}
    fetcher._assess(stock)
    assert "quarterly_sum_mismatch" not in {f["code"] for f in stock.data_quality["findings"]}


def test_assess_flags_dividend_payments_missing_from_yahoo(tmp_path):
    # CB: Yahoo's history has no payment between 2025-06-13 and 2026-03-13, while its SEC
    # filings declare a full year of dividends for FY2025.
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="CB", cik="000", company_name="CB Inc.")
    stock.financials_annual = {
        str(y): {"fiscal_year": y, "period_end": f"{y}-12-31", "dividends_per_share": 3.88,
                 "revenue": 1.0e9, "net_income": 1.0e8, "operating_income": 1.5e8,
                 "total_assets": 2.0e9, "total_liabilities": 1.0e9, "total_equity": 1.0e9,
                 "operating_cash_flow": 2.0e8}
        for y in (2023, 2024, 2025)
    }
    stock.dividend_history = {"dividend_payments": [
        {"date": f"{y}-{m}-13", "amount": 0.97}
        for y in range(2021, 2027) for m in ("03", "06", "09", "12")
        if not ("2025-09" <= f"{y}-{m}" <= "2025-12" or f"{y}-{m}" > "2026-06")
    ]}
    fetcher._assess(stock)
    findings = [f for f in stock.data_quality["findings"] if f["code"] == "dividend_payments_missing"]
    assert [f["period"] for f in findings] == ["2025"]
    assert any("dividend" in w for w in stock.warnings)


def test_assess_ends_the_dividend_schedule_on_the_collection_day(tmp_path):
    # BUG-025 (2): SWKS's shape, collected 2026-11-20 with nothing since 2026-05-26 (178 days at a usual 91): FY2026
    # holds three of its four payments, a gap with no payment after it.
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="SWKS", cik="000", company_name="SWKS Inc.", collected_at=datetime(2026, 11, 20, 9, 30))
    stock.financials_annual = {
        str(y): {"fiscal_year": y, "period_end": f"{y}-10-02", "dividends_per_share": 2.80,
                 "revenue": 1.0e9, "net_income": 1.0e8, "operating_income": 1.5e8,
                 "total_assets": 2.0e9, "total_liabilities": 1.0e9, "total_equity": 1.0e9,
                 "operating_cash_flow": 2.0e8}
        for y in (2024, 2025, 2026)
    }
    stock.dividend_history = {"dividend_payments": [
        {"date": f"{y}-{m}-15", "amount": 0.70}
        for y in range(2021, 2027) for m in ("02", "05", "08", "11") if f"{y}-{m}" < "2026-05"
    ] + [{"date": "2026-05-26", "amount": 0.70}]}
    fetcher._assess(stock)
    findings = [f for f in stock.data_quality["findings"] if f["code"] == "dividend_payments_missing"]
    assert [f["period"] for f in findings] == ["2026"]
    assert "2026-11-20" in findings[0]["message"]


def test_a_failed_summary_csv_still_writes_the_other_exports(tmp_path, monkeypatch):
    # Windows refuses to replace summary.csv while Excel has it open, so its export returns None. The
    # history file's path was then appended to a list that didn't exist (KeyError: 'csv'), and the run
    # stopped before the SQLite export and the valuations.
    fetcher = _make_fetcher(tmp_path, workers=1)
    monkeypatch.setattr(fetcher.csv_exporter, "export", lambda data, filename="summary.csv": None)
    stock = StockData(ticker="AAA", cik="000", company_name="A Inc.")
    stock.financials_annual = {"2024": {"fiscal_year": 2024, "revenue": 1.0e9}}
    results = fetcher.export([stock], formats=["csv", "sqlite"])
    assert [p.name for p in results["csv"]] == ["financial_history.csv"]
    assert results["sqlite"][0].exists()


def test_benchmark_bars_exported_once_per_run(tmp_path, monkeypatch):
    """fetch_and_export calls fetch_benchmark_bars once and writes ^GSPC bars, no companies row."""
    fetcher = _make_fetcher(tmp_path, workers=1)

    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        return StockData(ticker=ticker)

    monkeypatch.setattr(fetcher, "fetch_ticker", fake_fetch)
    calls = []
    monkeypatch.setattr(
        fetcher.yahoo_handler, "fetch_benchmark_bars",
        lambda symbol="^GSPC": calls.append(symbol) or [
            {"date": "2024-01-02", "open": 1.0, "high": 2.0, "low": 0.5,
             "close": 1.5, "volume": 100.0},
        ],
    )

    fetcher.fetch_and_export(["AAA"], formats=["sqlite"])

    assert calls == ["^GSPC"]
    conn = sqlite3.connect(fetcher.config.storage.database_path)
    try:
        row = conn.execute(
            "SELECT date, close FROM price_bars WHERE ticker='^GSPC'"
        ).fetchone()
        assert row == ("2024-01-02", 1.5)
        companies = conn.execute(
            "SELECT COUNT(*) FROM companies WHERE ticker='^GSPC'"
        ).fetchone()[0]
        assert companies == 0
    finally:
        conn.close()


def test_benchmark_bars_skipped_without_sqlite_format(tmp_path, monkeypatch):
    """Benchmark bars are only fetched when sqlite is among the export formats."""
    fetcher = _make_fetcher(tmp_path, workers=1)

    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        return StockData(ticker=ticker)

    monkeypatch.setattr(fetcher, "fetch_ticker", fake_fetch)
    calls = []
    monkeypatch.setattr(
        fetcher.yahoo_handler, "fetch_benchmark_bars",
        lambda symbol="^GSPC": calls.append(symbol) or [],
    )

    fetcher.fetch_and_export(["AAA"], formats=["json"])

    assert calls == []


def test_benchmark_bars_skipped_when_yahoo_disabled(tmp_path, monkeypatch):
    """Benchmark bars are only fetched when include_yahoo=True."""
    fetcher = _make_fetcher(tmp_path, workers=1)

    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        return StockData(ticker=ticker)

    monkeypatch.setattr(fetcher, "fetch_ticker", fake_fetch)
    calls = []
    monkeypatch.setattr(
        fetcher.yahoo_handler, "fetch_benchmark_bars",
        lambda symbol="^GSPC": calls.append(symbol) or [],
    )

    fetcher.fetch_and_export(["AAA"], include_yahoo=False, formats=["sqlite"])

    assert calls == []


def test_benchmark_bars_failure_does_not_fail_run(tmp_path, monkeypatch):
    """A benchmark fetch failure must never fail the run."""
    fetcher = _make_fetcher(tmp_path, workers=1)

    def fake_fetch(ticker, include_yahoo=True, include_sec=True, years_back=10):
        return StockData(ticker=ticker)

    monkeypatch.setattr(fetcher, "fetch_ticker", fake_fetch)

    def boom(symbol="^GSPC"):
        raise RuntimeError("yahoo down")

    monkeypatch.setattr(fetcher.yahoo_handler, "fetch_benchmark_bars", boom)

    summary = fetcher.fetch_and_export(["AAA"], formats=["sqlite"])
    assert summary["successful"] == 1


def test_assess_quarterly_only_company_scores_zero(tmp_path):
    # No annual financials -> assess_annual returns score 0 (no_financials);
    # _assess must not let integrity scoring net that up to 75.
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="QO", cik="000", company_name="Q-Only Inc.")
    stock.financials_quarterly = {
        "2024-03-31": {"fiscal_year": 2024, "fiscal_quarter": 1, "revenue": 2.5e8},
    }
    fetcher._clean_and_derive(stock)
    fetcher._compute_metrics(stock)
    fetcher._assess(stock)
    assert stock.data_quality["score"] == 0


def _sec_only_fetcher(tmp_path, monkeypatch, sec):
    fetcher = _make_fetcher(tmp_path, 1)
    monkeypatch.setattr(fetcher.sec_handler, "fetch_all", lambda ticker: sec)
    monkeypatch.setattr(fetcher.sec_handler, "get_insider_transactions", lambda cik, limit=50: [])
    monkeypatch.setattr(fetcher.fred_handler, "get_risk_free_rate_details", lambda maturity="10y": None)
    monkeypatch.setattr(fetcher.fred_handler, "get_market_risk_premium", lambda: {})
    return fetcher


def _collect_from_sec(tmp_path, monkeypatch, sec):
    return _sec_only_fetcher(tmp_path, monkeypatch, sec).fetch_ticker(sec["ticker"], include_yahoo=False)


def test_a_filer_without_annual_financials_is_explained(tmp_path, monkeypatch):
    # SEC moved XOM to ExxonMobil Holdings Corp (CIK 2115436), which has filed 10-Qs but no 10-K yet; the run
    # recorded no annual financials and only a generic data-quality warning.
    entry = {"val": 1.0e9, "start": "2026-04-01", "end": "2026-06-30", "fy": 2026, "fp": "Q2", "form": "10-Q",
             "filed": "2026-08-01"}
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0002115436", "ticker": "XOM", "source": "sec_edgar",
        "company_facts": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [entry]}}}}},
        "submissions": {"name": "ExxonMobil Holdings Corp",
                        "filings": [{"form": "10-Q", "filingDate": "2026-08-01"},
                                    {"form": "8-K", "filingDate": "2026-07-01"}]}})
    assert stock.financials_annual == {}
    assert ("SEC EDGAR: no annual financials for XOM from CIK 0002115436 (ExxonMobil Holdings Corp): it has filed "
            "no annual report (10-K) yet (its filings listed from 2026-07-01)") in stock.warnings


def test_a_failed_facts_request_is_not_explained_as_missing_data(tmp_path, monkeypatch):
    # A 403 or a timeout on companyfacts also leaves the record empty: the reason is the request, not the filer.
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0000034088", "ticker": "XOM", "source": "sec_edgar",
        "company_facts_error": "403 Client Error: Forbidden",
        "submissions": {"name": "EXXON MOBIL CORP", "filings": []}})
    assert ("SEC EDGAR: no annual financials for XOM from CIK 0000034088 (EXXON MOBIL CORP): its companyfacts "
            "request failed (403 Client Error: Forbidden)") in stock.warnings


@pytest.mark.parametrize("part, endpoint", [("company_facts", "companyfacts"), ("submissions", "submissions")])
def test_a_failed_sec_request_is_an_error(tmp_path, monkeypatch, part, endpoint):
    # SECHandler keeps a failed request's message (a 403, a 5xx, a timeout), but nothing read it, so the ticker's
    # empty record counted as "Successfully fetched".
    stock = _collect_from_sec(tmp_path, monkeypatch, {"cik": "0000034088", "ticker": "XOM", "source": "sec_edgar",
                                                      f"{part}_error": "403 Client Error: Forbidden"})
    assert f"SEC EDGAR {endpoint}: 403 Client Error: Forbidden" in stock.errors


def test_the_run_summary_counts_a_failed_sec_request_as_an_error(tmp_path, monkeypatch):
    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {"cik": "0000034088", "ticker": "XOM", "source": "sec_edgar",
                                                        "submissions_error": "Read timed out. (read timeout=30)"})
    summary = fetcher.fetch_and_export(["XOM"], include_yahoo=False, formats=["json"])
    assert (summary["successful"], summary["with_errors"]) == (0, 1)


def _reit_fy2024_facts():
    def fy(val, instant=False):
        entry = {"val": val, "end": "2024-12-31", "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-20"}
        if not instant:
            entry["start"] = "2024-01-01"
        return {"units": {"USD": [entry]}}

    return {"facts": {"us-gaap": {
        "Revenues": fy(500.0e6), "NetIncomeLoss": fy(100.0e6), "DepreciationDepletionAndAmortization": fy(40.0e6),
        "PaymentsToAcquirePropertyPlantAndEquipment": fy(10.0e6), "Assets": fy(2000.0e6, instant=True),
        "StockholdersEquity": fy(800.0e6, instant=True)}}}


def test_a_failed_submissions_request_keeps_the_stored_sector(tmp_path, monkeypatch):
    # Code review 6 (I2): the sector comes only from SEC's submissions data, so when that request failed the run
    # recomputed a REIT's (or a bank's, an insurer's) metrics as a general company's and overwrote every stored
    # year's FFO, net interest margin or combined ratio.
    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001045609", "ticker": "RIT", "source": "sec_edgar", "company_facts": _reit_fy2024_facts(),
        "submissions_error": "Read timed out. (read timeout=30)"})
    fetcher.sqlite_store.export([StockData(ticker="BNK", cik="0000019617", sector_class="bank"),
                                 StockData(ticker="RIT", cik="0001045609", sector_class="reit")])
    stock = fetcher.fetch_ticker("RIT", include_yahoo=False)
    assert stock.sector_class == "reit"
    assert stock.calculated_metrics["historical"]["2024"]["ffo"] == 140.0e6


def test_a_json_only_store_also_keeps_the_sector(tmp_path, monkeypatch):
    # The same failure without a database (a --formats json run): the earlier JSON export knows the sector.
    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001045609", "ticker": "RIT", "source": "sec_edgar", "company_facts": _reit_fy2024_facts(),
        "submissions_error": "Read timed out. (read timeout=30)"})
    fetcher.json_exporter.export([StockData(ticker="RIT", cik="0001045609", sector_class="reit")])
    assert not fetcher.sqlite_store.db_path.exists()
    stock = fetcher.fetch_ticker("RIT", include_yahoo=False)
    assert stock.sector_class == "reit"


def test_a_tagging_error_put_right_is_a_warning(tmp_path, monkeypatch):
    def fy(val, year, filed):
        # STX's fiscal year, to the end of June: each 10-K is filed after its year ends (BUG-370).
        return {"val": val, "start": f"{year - 1}-07-01", "end": f"{year}-06-30", "fy": year, "fp": "FY",
                "form": "10-K", "filed": filed, "accn": filed}

    dps = [fy(2.68, 2021, "2021-08-06"), fy(2.77, 2022, "2022-08-05"), fy(2.77, 2022, "2023-08-04"),
           fy(2770000.0, 2022, "2024-08-02"), fy(2.80, 2023, "2024-08-02")]
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001137789", "ticker": "STX", "source": "sec_edgar",
        "company_facts": {"facts": {"us-gaap": {
            "CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": dps}},
            "Revenues": {"units": {"USD": [fy(1.0e10, y, f"{y + 1}-08-01") for y in (2021, 2022, 2023)]}}}}},
        "submissions": {"name": "Seagate Technology Holdings plc", "filings": []}})
    assert stock.financials_annual["2022"]["dividends_per_share"] == 2.77
    assert ("SEC EDGAR: STX FY2022 dividends_per_share is 2.77, as earlier filings report; the filing of "
            "2024-08-02 reports 2.77e+06, which looks like a tagging error (scale x10^6)") in stock.warnings


@pytest.mark.parametrize("folder", ["data#2", "pct%41"])
def test_the_stored_sector_is_found_under_any_folder_name(tmp_path, monkeypatch, folder):
    # BUG-080: the stored-sector fallback's read-only URI wasn't escaped either, so under such a folder it found none.
    fetcher = _sec_only_fetcher(tmp_path / folder, monkeypatch, {
        "cik": "0001045609", "ticker": "RIT", "source": "sec_edgar", "company_facts": _reit_fy2024_facts(),
        "submissions_error": "Read timed out. (read timeout=30)"})
    fetcher.sqlite_store.export([StockData(ticker="RIT", cik="0001045609", sector_class="reit")])
    assert fetcher.fetch_ticker("RIT", include_yahoo=False).sector_class == "reit"


def test_a_record_that_stops_where_ifrs_reports_begin_is_a_warning(tmp_path, monkeypatch):
    # BUG-066: the record was kept, and valued, as if current.
    from tests.test_xbrl_parser import _switcher_facts

    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001046179", "ticker": "TSM", "source": "sec_edgar", "company_facts": _switcher_facts(),
        "submissions": {"name": "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD", "filings": []}})
    assert sorted(stock.financials_annual) == ["2015", "2016", "2017", "2018", "2019"]
    assert ("SEC EDGAR: annual financials stop at FY2019 for TSM: later annual reports are in IFRS (20-F), which "
            "isn't mapped") in stock.warnings


# ---- BUG-058: a foreign issuer's interim reports (6-K) aren't read ----

def _arm_facts(annual_form="20-F", quarterly_form="6-K"):
    """ARM's revenue as a US-GAAP foreign issuer tags it (test figures): two fiscal years from its annual reports
    (*annual_form*), and the quarters of its interim reports (*quarterly_form*) since."""
    def entry(val, start, end, fy, fp, form, filed):
        return {"val": val, "start": start, "end": end, "fy": fy, "fp": fp, "form": form, "filed": filed,
                "accn": f"0001973239-{filed}"}

    years = [entry(2.68e9, "2023-04-01", "2024-03-31", 2024, "FY", annual_form, "2024-05-29"),
             entry(4.01e9, "2024-04-01", "2025-03-31", 2025, "FY", annual_form, "2025-05-28")]
    quarters = [entry(1.05e9, "2025-04-01", "2025-06-30", 2026, "Q1", quarterly_form, "2025-07-30"),
                entry(1.14e9, "2025-07-01", "2025-09-30", 2026, "Q2", quarterly_form, "2025-11-05")]
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": years + quarters}}}}}


def _arm(tmp_path, monkeypatch, facts):
    return _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001973239", "ticker": "ARM", "source": "sec_edgar", "company_facts": facts,
        "submissions": {"name": "ARM HOLDINGS PLC /UK", "filings": []}})


@pytest.mark.parametrize("form", ["20-F", "40-F"])
def test_a_foreign_issuer_without_quarters_is_told_its_interim_reports_arent_read(tmp_path, monkeypatch, form):
    # ARM (BUG-058): six fiscal years from its 20-Fs, its 6-K quarters unread, so no quarterly or TTM rows, and its FA
    # tab's Quarterly view said "No data available for this period." with no word on why.
    stock = _arm(tmp_path, monkeypatch, _arm_facts(annual_form=form))
    assert sorted(stock.financials_annual) == ["2024", "2025"] and not stock.financials_quarterly
    assert [w for w in stock.warnings if w.startswith("SEC EDGAR: no quarterly financials")] == [
        f"SEC EDGAR: no quarterly financials for ARM: its annual reports are {form}s, a foreign issuer's, whose "
        "interim reports (6-K) aren't read, so there are no quarterly or TTM figures"]


@pytest.mark.parametrize("annual_form, quarters", [
    ("10-K", False),  # a domestic filer's record: whatever it lacks, it isn't a foreign issuer's interim reports
    ("20-F", True),   # a foreign issuer whose record has quarters (from 10-Qs it once filed)
])
def test_no_interim_report_note_where_it_doesnt_apply(tmp_path, monkeypatch, annual_form, quarters):
    if quarters:
        quarter = {"period_end": "2025-06-30", "revenue": 1.05e9, "calendar_year": 2025, "calendar_quarter": 2}
        monkeypatch.setattr(XBRLParser, "extract_quarterly_financials", lambda *a, **k: {"2025-06-30": dict(quarter)})
    stock = _arm(tmp_path, monkeypatch, _arm_facts(annual_form=annual_form))
    assert stock.financials_annual and bool(stock.financials_quarterly) is quarters
    assert not [w for w in stock.warnings if w.startswith("SEC EDGAR: no quarterly financials")]


def test_a_collected_quarterly_record_and_its_trailing_years_sit_on_one_split_basis(tmp_path, monkeypatch):
    # BUG-082 through a collection: the quarters take their year's basis, a trailing year its latest quarter's, and
    # the bookkeeping that carries each quarter's basis to the trailing years never reaches the stored record.
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001018724", "ticker": "AMZN", "source": "sec_edgar", "company_facts": _split_restated_facts()})
    assert stock.financials_quarterly["2020-12-31"]["eps_diluted"] == pytest.approx(0.704)
    # Q2-Q4 2019 on FY2019's basis, a twentieth of it on Q1 2020's, beside Q1 2020's 0.2505
    assert stock.financials_ttm["2020-03-31"]["eps_diluted"] == pytest.approx((5.31 + 4.03 + 6.58) / 20 + 0.2505)
    assert stock.financials_ttm["2019-12-31"]["eps_diluted"] == pytest.approx(23.01)
    assert not [end for end, period in stock.financials_quarterly.items() if "_split_levels" in period]



@pytest.mark.parametrize("years_back", [None, 2])
def test_a_collection_carries_the_annual_record_as_known_at_each_filing(tmp_path, monkeypatch, years_back):
    # The as-of snapshots and each filing's views (its vintages) come from one replay of the record over the filing
    # dates (build_snapshots), on the facts the run parses, with the run's years_back; its warnings are the run's.
    from tests.test_annual_snapshots import _three_10ks, _year

    facts = _three_10ks()
    facts["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(_year(130.0, 2022, None, "a4"))  # no filing date
    expected = build_snapshots(XBRLParser(), copy.deepcopy(facts), ticker="SNP", years_back=years_back)
    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0000000001", "ticker": "SNP", "source": "sec_edgar", "company_facts": facts,
        "submissions": {"name": "Snapshot Corp", "filings": []}})
    stock = fetcher.fetch_ticker("SNP", include_yahoo=False, years_back=years_back)
    assert stock.financials_annual_known == expected.rows
    assert stock.financials_annual_vintages == expected.vintages
    assert {row["fiscal_year"] for row in stock.financials_annual_known} == ({2019, 2020, 2021} if years_back is None
                                                                             else {2020, 2021})
    assert stock.years_back == years_back
    assert expected.warnings and all(warning in stock.warnings for warning in expected.warnings)
    # The agreement rule: each year's latest row is present and holds the run's record of that year, value for value.
    from src.mappings.canonical import CANONICAL_BY_KEY
    from tests.test_annual_snapshots import _same
    latest = {row["fiscal_year"]: row for row in stock.financials_annual_known}
    assert {str(fy) for fy in latest} == set(stock.financials_annual)
    for fy, period in stock.financials_annual.items():
        row = latest[int(fy)]
        assert row["present"] is True
        record = {key: value for key, value in period.items() if key in CANONICAL_BY_KEY}
        assert {key for key in row if key in CANONICAL_BY_KEY} == set(record)
        assert all(_same(row[key], value) for key, value in record.items()), fy
    fetcher.sqlite_store.export([stock])
    conn = sqlite3.connect(fetcher.sqlite_store.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM financials_annual_known WHERE ticker = 'SNP'").fetchone() == (
            len(expected.rows),)
    finally:
        conn.close()


def test_a_collection_that_built_no_snapshots_says_so(tmp_path, monkeypatch):
    # A failed companyfacts request, or a run without SEC data, builds none: None, which the store reads as a run that
    # can't speak for the stored snapshots and vintages (an empty list would delete them).
    failed = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0000000001", "ticker": "SNP", "source": "sec_edgar", "company_facts_error": "403 Client Error",
        "submissions": {"name": "Snapshot Corp", "filings": []}})
    assert failed.financials_annual_known is None
    without_sec = _sec_only_fetcher(tmp_path, monkeypatch, {}).fetch_ticker("SNP", include_yahoo=False,
                                                                           include_sec=False)
    assert without_sec.financials_annual_known is None


def test_a_snapshot_build_that_fails_keeps_the_runs_sec_record_and_the_stored_snapshots(tmp_path, monkeypatch):
    # build_snapshots raising threw away the whole SEC record (annual, quarterly, warnings, insider transactions). It
    # is the snapshots' failure alone now: the run warns, builds none (None, vintages {}), and the store leaves the
    # stored snapshots and vintages as they were.
    from src.fetchers import stock_data_fetcher
    from tests.known_rows import snapshot

    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001018724", "ticker": "AMZN", "source": "sec_edgar", "company_facts": _split_restated_facts()})
    stored = StockData(ticker="AMZN", cik="0001018724", company_name="Amazon")
    stored.financials_annual_known = [snapshot(2015, "2016-01-29", accn="old", revenue=1.0)]
    stored.financials_annual_vintages = {"2015": {"old": {"fiscal_year": 2015, "accn": "old",
                                                          "filed_date": "2016-01-29", "period_end": "2015-12-31",
                                                          "form": "10-K", "revenue": 1.0}}}
    fetcher.sqlite_store.export([stored])
    insiders = [{"name": "Insider", "shares": 10}]
    monkeypatch.setattr(fetcher.sec_handler, "get_insider_transactions", lambda cik, limit=50: insiders)

    def boom(*args, **kwargs):
        raise RuntimeError("snapshot boom")

    monkeypatch.setattr(stock_data_fetcher, "build_snapshots", boom)
    stock = fetcher.fetch_ticker("AMZN", include_yahoo=False)
    assert stock.financials_annual and stock.financials_quarterly
    assert stock.insider_transactions == insiders
    assert stock.financials_annual_known is None and stock.financials_annual_vintages == {}
    assert not [e for e in stock.errors if "SEC EDGAR" in e]
    assert ("SEC EDGAR: AMZN's as-of snapshots couldn't be built (snapshot boom): the stored ones are kept"
            in stock.warnings)
    fetcher.sqlite_store.export([stock])
    conn = sqlite3.connect(fetcher.sqlite_store.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM financials_annual WHERE ticker = 'AMZN'").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM financials_quarterly WHERE ticker = 'AMZN'").fetchone()[0] > 0
        assert conn.execute("SELECT known_accn FROM financials_annual_known WHERE ticker = 'AMZN'").fetchall() == [
            ("old",)]
        assert conn.execute("SELECT accn FROM financials_annual_vintages WHERE ticker = 'AMZN'").fetchall() == [
            ("old",)]
    finally:
        conn.close()


def test_a_years_back_run_carries_its_limit_without_snapshots(tmp_path, monkeypatch):
    # The store removes a period a run no longer gives only within the years a limited run read (BUG-344): a run
    # whose snapshot build failed is limited all the same, or it would read as one over the whole history.
    from src.fetchers import stock_data_fetcher

    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001018724", "ticker": "AMZN", "source": "sec_edgar", "company_facts": _split_restated_facts()})

    def boom(*args, **kwargs):
        raise RuntimeError("snapshot boom")

    monkeypatch.setattr(stock_data_fetcher, "build_snapshots", boom)
    stock = fetcher.fetch_ticker("AMZN", include_yahoo=False, years_back=1)
    assert stock.financials_annual and stock.financials_annual_known is None
    assert stock.years_back == 1


@pytest.mark.parametrize("step, unbuilt, kept", [
    ("_clean_and_derive", "quarterly", {"financials_quarterly", "financials_ttm"}),
    ("_compute_metrics", "metrics", {"metrics_annual"}),
])
def test_a_step_that_raised_keeps_the_stored_rows_of_the_tables_it_builds(tmp_path, monkeypatch, step, unbuilt, kept):
    # A collection catches a failed cleaning of the quarters (the trailing years with it) or of the metrics as a
    # warning and goes on: an otherwise complete run, whose part of those tables isn't its record, so the store
    # removes none of their stored rows (BUG-344), while a year the parse no longer gives goes as before.
    from src.parsers.calculated_metrics import CalculatedMetrics

    fetcher = _sec_only_fetcher(tmp_path, monkeypatch, {
        "cik": "0001018724", "ticker": "AMZN", "source": "sec_edgar", "company_facts": _split_restated_facts()})
    stale = StockData(ticker="AMZN", cik="0001018724", company_name="Amazon")
    stale.financials_annual = {"1999": {"fiscal_year": 1999, "period_end": "1999-12-31", "revenue": 1.64e9,
                                        "net_income": -0.72e9, "total_assets": 2.47e9}}
    stale.financials_quarterly = {"1999-09-30": {"period_end": "1999-09-30", "revenue": 0.36e9}}
    stale.financials_ttm = {"1999-09-30": {"period_end": "1999-09-30", "revenue": 1.4e9}}
    stale.calculated_metrics = {"historical": CalculatedMetrics().calculate_historical(stale.financials_annual)}
    stale.add_source("sec_edgar")
    fetcher.sqlite_store.export([stale])

    def boom(*args, **kwargs):
        raise RuntimeError(f"{step} boom")

    monkeypatch.setattr(fetcher, step, boom)
    stock = fetcher.fetch_ticker("AMZN", include_yahoo=False)
    assert stock.financials_annual and not stock.errors
    assert stock.unbuilt == [unbuilt]
    fetcher.sqlite_store.export([stock])
    conn = sqlite3.connect(fetcher.sqlite_store.db_path)
    try:
        held = {table: conn.execute(f"SELECT count(*) FROM {table} WHERE ticker = 'AMZN' AND {key} = ?",
                                    (value,)).fetchone()[0]
                for table, key, value in (("financials_annual", "fiscal_year", 1999),
                                          ("metrics_annual", "fiscal_year", 1999),
                                          ("financials_quarterly", "period_end", "1999-09-30"),
                                          ("financials_ttm", "period_end", "1999-09-30"))}
    finally:
        conn.close()
    assert held == {table: int(table in kept) for table in held}


def test_a_successor_registrant_is_noted_with_its_predecessor(tmp_path, monkeypatch):
    # Q6: XOM reads ExxonMobil Holdings Corp with Exxon Mobil Corp's filings; the run says so, where it used to say
    # there were no annual financials.
    year = {"val": 339.2e9, "start": "2025-01-01", "end": "2025-12-31", "fy": 2025, "fp": "FY", "form": "10-K",
            "filed": "2026-02-18", "accn": "0000034088-26-000009"}
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0002115436", "ticker": "XOM", "source": "sec_edgar",
        "predecessor_cik": "0000034088", "predecessor_name": "EXXON MOBIL CORP",
        "company_facts": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [year]}}}}},
        "submissions": {"name": "ExxonMobil Holdings Corp", "filings": []}})
    assert stock.financials_annual["2025"]["revenue"] == 339.2e9
    assert ("SEC EDGAR: XOM reads CIK 0002115436 (ExxonMobil Holdings Corp) with its predecessor's filings, "
            "CIK 0000034088 (EXXON MOBIL CORP)") in stock.warnings
    assert not any(w.startswith("SEC EDGAR: no annual financials") for w in stock.warnings)


def test_a_predecessor_that_couldnt_be_read_is_named(tmp_path, monkeypatch):
    entry = {"val": 81.0e9, "start": "2026-04-01", "end": "2026-06-30", "fy": 2026, "fp": "Q2", "form": "10-Q",
             "filed": "2026-08-01"}
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0002115436", "ticker": "XOM", "source": "sec_edgar",
        "predecessor_cik": "0000034088", "predecessor_error": "503 Server Error",
        "company_facts": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [entry]}}}}},
        "submissions": {"name": "ExxonMobil Holdings Corp", "filings": []}})
    assert ("SEC EDGAR: XOM's predecessor, CIK 0000034088, couldn't be read (503 Server Error), so its history is "
            "missing from this run") in stock.warnings


# ---- BUG-179: a successor whose predecessor's filings couldn't be read, through each collection that stores it ----

_SUCCESSOR_10K = {"fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-25", "accn": "0000950170-25-026584"}
_PREDECESSOR_10K = {"fy": 2022, "fp": "FY", "form": "10-K", "filed": "2023-02-24", "accn": "0000950170-23-004343"}
_PREDECESSOR_FACTS = "companyfacts/CIK0001364742.json"
#: BLK's two filers as the SEC serves them, cut to FY2022's revenue, assets and equity: BlackRock, Inc. (CIK 2012383),
#: whose first report is its 10-Q of 2024-11-06 and whose FY2024 10-K gives FY2022's revenue and its statement of
#: equity's total, with the noncontrolling interests; the old BlackRock (CIK 1364742), whose FY2022 10-K gives the
#: year's balance sheet.
BLK_SEC = {
    "files/company_tickers.json": {"0": {"ticker": "BLK", "cik_str": 2012383}},
    "submissions/CIK0002012383.json": {"name": "BlackRock, Inc.", "filings": {"recent": {}}},
    "companyfacts/CIK0002012383.json": {"entityName": "BlackRock, Inc.", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            {"val": 5.197e9, "start": "2024-07-01", "end": "2024-09-30", "fy": 2024, "fp": "Q3", "form": "10-Q",
             "filed": "2024-11-06", "accn": "0002012383-24-000005"},
            {"val": 17.873e9, "start": "2022-01-01", "end": "2022-12-31", **_SUCCESSOR_10K},
            {"val": 20.407e9, "start": "2024-01-01", "end": "2024-12-31", **_SUCCESSOR_10K}]}},
        "Assets": {"units": {"USD": [{"val": 138.615e9, "end": "2024-12-31", **_SUCCESSOR_10K}]}},
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {"USD": [
            {"val": 37.876e9, "end": "2022-12-31", **_SUCCESSOR_10K}]}}}}},
    _PREDECESSOR_FACTS: {"entityName": "BlackRock Finance, Inc.", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [{"val": 17.873e9, "start": "2022-01-01", "end": "2022-12-31",
                                        **_PREDECESSOR_10K}]}},
        "Assets": {"units": {"USD": [{"val": 117.628e9, "end": "2022-12-31", **_PREDECESSOR_10K}]}},
        "StockholdersEquity": {"units": {"USD": [{"val": 37.744e9, "end": "2022-12-31", **_PREDECESSOR_10K}]}}}}},
}
#: BLK's FY2022 revenue, assets and equity as a run that read both filers stores them.
BLK_FY2022 = (17.873e9, 117.628e9, 37.744e9)


def _serve(monkeypatch, payloads, status=lambda suffix: 200):
    """Every SEC handler (a refresh's FreshSECHandler too) answers from *payloads* (a URL's suffix -> its JSON, with
    *status(suffix)*; 404 for any other URL), reading nothing from its payload cache. Yahoo has nothing for a
    collection that asks it, FRED no rate, and the valuations aren't computed."""
    def request(self, url, timeout=30):
        for suffix, payload in payloads.items():
            if url.endswith(suffix):
                return _FakeResp(status(suffix), payload)
        return _FakeResp(404, {})

    monkeypatch.setattr(SECHandler, "_request", request)
    monkeypatch.setattr(SECHandler, "_read_payload_cache", lambda self, path: None)
    monkeypatch.setattr(YahooHandler, "fetch_all", lambda self, ticker: {})
    monkeypatch.setattr(YahooHandler, "fetch_benchmark_bars", lambda self, symbol="^GSPC": [])
    monkeypatch.setattr(FREDHandler, "get_risk_free_rate_details", lambda self, maturity="10y": None)
    monkeypatch.setattr(FREDHandler, "get_market_risk_premium", lambda self: {})
    monkeypatch.setattr("src.valuation.engine.compute_and_store", lambda db_path, tickers=None, logger=None: 0)


def serve_blk(monkeypatch, predecessor=200):
    """The SEC answers from BLK_SEC (``_serve``), the old BlackRock's companyfacts with *predecessor*: 200, or 503 or
    404 for a read that failed."""
    _serve(monkeypatch, BLK_SEC, lambda suffix: predecessor if suffix == _PREDECESSOR_FACTS else 200)


def stored_blk(db):
    """BLK's stored FY2022 (revenue, total assets, total equity), and its latest run's warnings."""
    conn = sqlite3.connect(db)
    try:
        year = conn.execute("SELECT revenue, total_assets, total_equity FROM financials_annual "
                            "WHERE ticker = 'BLK' AND fiscal_year = 2022").fetchone()
        warnings = conn.execute("SELECT warnings FROM collection_runs WHERE ticker = 'BLK' "
                                "ORDER BY collected_at DESC LIMIT 1").fetchone()[0]
        return year, json.loads(warnings)
    finally:
        conn.close()


@pytest.mark.parametrize("answer, why", [(503, "HTTPError"), (404, "no XBRL data")])
def test_a_collection_whose_predecessor_read_failed_keeps_the_predecessors_figures(tmp_path, monkeypatch, answer,
                                                                                    why):
    # `stock-data`'s collection: after a run that read both filers, one whose read of the old BlackRock failed
    # stored FY2022 as BlackRock, Inc.'s 10-K gives it, without assets and with the other equity (BUG-179).
    db = tmp_path / "stock.db"
    config = AppConfig(storage=StorageConfig(base_dir=tmp_path, db_path=db))
    for predecessor in (200, answer):
        serve_blk(monkeypatch, predecessor)
        with StockDataFetcher(config=config) as fetcher:
            assert fetcher.fetch_and_export(["BLK"], formats=["sqlite"])["stored"] == 1
        assert stored_blk(db)[0] == BLK_FY2022
    assert (f"SEC EDGAR: BLK's predecessor, CIK 0001364742, couldn't be read ({why}), so its history is missing "
            "from this run") in stored_blk(db)[1]


# ---- BUG-251: the latest report the SEC's companyfacts lack, through each collection that stores it ----

#: DLR's 10-Q of 2026-07-31 as a run names it: its submissions list it, its companyfacts of 2026-10-25 have no fact of
#: it.
DLR_10Q ={"form": "10-Q", "accession": "0001104659-26-089296", "filed": "2026-07-31"}
#: What such a run says.
DLR_LAG = ("SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), so this run's "
           "figures stop before it; the refresh collects DLR again")
#: What a run says whose read of the filing's own XBRL failed too (Q17): the SEC's archive has no instance for it.
DLR_UNREAD = ("SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), so this run's "
              "figures stop before it (its own XBRL couldn't be read: HTTP 404 for the filing's index); the refresh "
              "collects DLR again")
#: And one that read it from there (Q17).
DLR_READ = ("SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), so this run read "
            "its figures from the filing's own XBRL (dlr-20260630x10q_htm.xml)")
_DLR_Q1 = {"start": "2026-01-01", "end": "2026-03-31", "fy": 2026, "fp": "Q1", "form": "10-Q", "filed": "2026-05-01",
           "frame": "CY2026Q1", "accn": "0001104659-26-054255"}
_DLR_Q2 = {"start": "2026-04-01", "end": "2026-06-30", "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": "2026-07-31",
           "frame": "CY2026Q2", "accn": "0001104659-26-089296"}


def _dlr_sec(lagging, instance=False):
    """DLR as the SEC served it on 2026-10-25, cut to its quarters' revenue: its submissions list a 424B7 of
    2026-08-19, the 10-Q of 2026-07-31 and the 10-Q of 2026-05-01; its companyfacts hold the 424B7's fee and the first
    quarter's revenue, and, unless *lagging*, the second quarter's (a test's figure, as the SEC would add it). With
    *instance*, the feed says the 10-Qs are inline, as the SEC's does, and EDGAR's archive serves the 10-Q of
    2026-07-31's instance with that quarter's revenue (Q17); else it serves no document of it."""
    revenue = [{"val": 1635173000, **_DLR_Q1}] + ([] if lagging else [{"val": 1.71e9, **_DLR_Q2}])
    inline = {"isInlineXBRL": [0, 1, 1]} if instance else {}
    documents = {"000110465926089296/dlr-20260630x10q_htm.xml": _DLR_10Q2_INSTANCE} if instance else {}
    return {**documents,
        "files/company_tickers.json": {"0": {"ticker": "DLR", "cik_str": 1297996}},
        "submissions/CIK0001297996.json": {"name": "DIGITAL REALTY TRUST, INC.", "sic": "6798", "filings": {"recent": {
            "accessionNumber": ["0001193125-26-357076", "0001104659-26-089296", "0001104659-26-054255"],
            "form": ["424B7", "10-Q", "10-Q"],
            "filingDate": ["2026-08-19", "2026-07-31", "2026-05-01"],
            "reportDate": ["", "2026-06-30", "2026-03-31"],
            "acceptanceDateTime": ["2026-08-19T20:55:58.000Z", "2026-07-31T21:23:41.000Z", "2026-05-01T21:22:35.000Z"],
            "isXBRL": [1, 1, 1],
            "primaryDocument": ["d914399d424b7.htm", "dlr-20260630x10q.htm", "dlr-20260331x10q.htm"], **inline}}},
        "companyfacts/CIK0001297996.json": {"entityName": "DIGITAL REALTY TRUST, INC.", "facts": {
            "ffd": {"TtlFeeAmt": {"units": {"USD": [{"val": 18777.23, "end": "2026-08-19", "form": "424B7",
                                                     "filed": "2026-08-19", "accn": "0001193125-26-357076"}]}}},
            "us-gaap": {"Revenues": {"units": {"USD": revenue}}}}},
    }


def serve_dlr(monkeypatch, lagging=True, instance=False, submissions=200):
    """The SEC answers as for DLR on 2026-10-25 (``_dlr_sec``, ``_serve``), its submissions with *submissions*: 200, or
    503 for a request that failed (BUG-282)."""
    _serve(monkeypatch, _dlr_sec(lagging, instance), lambda suffix: submissions if suffix.startswith("submissions/")
           else 200)


def stored_run(db, ticker):
    """*ticker*'s latest collection run as stored: its warnings, and why its SEC read was incomplete (the
    ``incomplete`` column, parsed; None for a complete run, as for a database without the column)."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        row = dict(conn.execute("SELECT * FROM collection_runs WHERE ticker = ? ORDER BY collected_at DESC LIMIT 1",
                                (ticker,)).fetchone())
    finally:
        conn.close()
    return json.loads(row["warnings"]), json.loads(row["incomplete"]) if row.get("incomplete") else None


def test_a_report_the_companyfacts_lack_is_a_warning_naming_it(tmp_path, monkeypatch):
    # BUG-251: the run's figures stopped at DLR's March quarter, and nothing said so.
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001297996", "ticker": "DLR", "source": "sec_edgar",
        "company_facts": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"val": 1635173000, **_DLR_Q1}]}}}}},
        "submissions": {"name": "DIGITAL REALTY TRUST, INC.", "filings": []}, "missing_report": dict(DLR_10Q)})
    assert DLR_LAG in stock.warnings
    assert stock.missing_report == DLR_10Q


def test_a_failed_companyfacts_request_isnt_called_the_secs_lag(tmp_path, monkeypatch):
    # Its error says why the run read no facts; the run still read none of the latest report's.
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001297996", "ticker": "DLR", "source": "sec_edgar", "company_facts_error": "503 Server Error",
        "submissions": {"name": "DIGITAL REALTY TRUST, INC.", "filings": []}, "missing_report": dict(DLR_10Q)})
    assert stock.missing_report == DLR_10Q
    assert "SEC EDGAR companyfacts: 503 Server Error" in stock.errors
    assert not [w for w in stock.warnings if w.startswith("SEC EDGAR: the companyfacts lack")]


def test_a_collection_whose_companyfacts_lack_the_latest_report_stores_it_as_incomplete(tmp_path, monkeypatch):
    # `stock-data`'s collection: the run says so and its collection_runs row keeps the report, so the refresh can
    # collect DLR again; once the SEC's companyfacts carry the report, a run is complete.
    db = tmp_path / "stock.db"
    config = AppConfig(storage=StorageConfig(base_dir=tmp_path, db_path=db))
    serve_dlr(monkeypatch, lagging=True)
    with StockDataFetcher(config=config) as fetcher:
        assert fetcher.fetch_and_export(["DLR"], formats=["sqlite"])["stored"] == 1
    warnings, incomplete = stored_run(db, "DLR")
    assert incomplete == {"report": DLR_10Q}
    assert DLR_UNREAD in warnings
    serve_dlr(monkeypatch, lagging=False)
    with StockDataFetcher(config=config) as fetcher:
        assert fetcher.fetch_and_export(["DLR"], formats=["sqlite"])["stored"] == 1
    warnings, incomplete = stored_run(db, "DLR")
    assert incomplete is None and not [w for w in warnings if w.startswith("SEC EDGAR: the companyfacts lack")]


@pytest.mark.parametrize("answer, why", [(503, "HTTPError"), (404, "no XBRL data")])
def test_a_collection_whose_predecessor_read_failed_is_stored_as_incomplete(tmp_path, monkeypatch, answer, why):
    # BUG-279: the refresh took such a run for BLK's last collection; its row now says what it lacked, and a run that
    # reads both filers again is complete.
    db = tmp_path / "stock.db"
    config = AppConfig(storage=StorageConfig(base_dir=tmp_path, db_path=db))
    for predecessor, expected in ((answer, {"predecessor": why}), (200, None)):
        serve_blk(monkeypatch, predecessor)
        with StockDataFetcher(config=config) as fetcher:
            assert fetcher.fetch_and_export(["BLK"], formats=["sqlite"])["stored"] == 1
        assert stored_run(db, "BLK")[1] == expected


# ---- Q17: the reports the companyfacts lack, read from their own XBRL ----

#: DLR's 10-Q of 2026-07-31's instance, cut to the second quarter's revenue and the half year's (a test's figures).
_DLR_10Q2_INSTANCE = instance([("us-gaap:Revenues", "q2", "usd", "1712345000"),
                               ("us-gaap:Revenues", "h1", "usd", "3347518000")], contexts=CONTEXTS)


def _lagging_dlr(**read):
    """DLR's SEC read as fetch_all gives it when its companyfacts lack the 10-Q of 2026-07-31 and it read *read*
    (reports_read, reports_unread, and the report "recovered" when every one was read)."""
    recovered = {"recovered": True} if read.pop("recovered", False) else {}
    return {"cik": "0001297996", "ticker": "DLR", "source": "sec_edgar",
            "company_facts": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"val": 1635173000, **_DLR_Q1}]}}}}},
            "submissions": {"name": "DIGITAL REALTY TRUST, INC.", "filings": []},
            "missing_report": {**DLR_10Q, **recovered}, **read}


_READ_Q2 = {**DLR_10Q, "instance": "dlr-20260630x10q_htm.xml"}
_READ_Q1 = {"form": "10-Q", "accession": "0001104659-26-054255", "filed": "2026-05-01",
            "instance": "dlr-20260331x10q_htm.xml"}
_UNREAD_Q2 = {**DLR_10Q, "why": "HTTP 404 for dlr-20260630x10q_htm.xml; HTTP 404 for the filing's index"}
_UNREAD_Q1 = {"form": "10-Q", "accession": "0001104659-26-054255", "filed": "2026-05-01", "why": "not an XBRL instance"}


@pytest.mark.parametrize("read, warning", [
    ({"reports_read": [_READ_Q2], "reports_unread": [], "recovered": True}, DLR_READ),
    ({"reports_read": [_READ_Q2, _READ_Q1], "reports_unread": [], "recovered": True},
     DLR_READ + ", and those of the earlier reports they lack from theirs: 10-Q filed 2026-05-01 "
                "(0001104659-26-054255)"),
    # Every report read, but none before them the companyfacts carry was reached (BUG-337): not whole.
    ({"reports_read": [_READ_Q2, _READ_Q1], "reports_unread": []},
     DLR_READ + ", and those of the earlier reports they lack from theirs: 10-Q filed 2026-05-01 "
                "(0001104659-26-054255); it found no earlier report they carry, so reports before those may be "
                "missing too; the refresh collects DLR again"),
    ({"reports_read": [], "reports_unread": [_UNREAD_Q2]},
     "SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), so this run's figures stop "
     "before it (its own XBRL couldn't be read: HTTP 404 for dlr-20260630x10q_htm.xml; HTTP 404 for the filing's "
     "index); the refresh collects DLR again"),
    ({"reports_read": [_READ_Q2], "reports_unread": [_UNREAD_Q1]},
     DLR_READ + "; the XBRL of its 10-Q filed 2026-05-01 (0001104659-26-054255), which they lack too, couldn't be "
                "read: not an XBRL instance; the refresh collects DLR again"),
    ({"reports_read": [_READ_Q1], "reports_unread": [_UNREAD_Q2]},
     "SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), so this run's figures stop "
     "before it (its own XBRL couldn't be read: HTTP 404 for dlr-20260630x10q_htm.xml; HTTP 404 for the filing's "
     "index); it read the earlier reports they lack from their own XBRL: 10-Q filed 2026-05-01 "
     "(0001104659-26-054255); the refresh collects DLR again"),
    ({}, DLR_LAG),  # nothing read (a run whose companyfacts were missing): as before
])
def test_the_runs_warning_says_where_its_figures_of_a_report_the_companyfacts_lack_came_from(tmp_path, monkeypatch,
                                                                                                read, warning):
    stock = _collect_from_sec(tmp_path, monkeypatch, _lagging_dlr(**read))
    assert [w for w in stock.warnings if w.startswith("SEC EDGAR: the companyfacts lack")] == [warning]


def test_a_report_the_companyfacts_lack_before_one_they_carry_is_named_as_such(tmp_path, monkeypatch):
    # BUG-280: the figures don't stop before a report the companyfacts lack when they carry a later one; they lack it.
    q3 = {"accessionNumber": "0001104659-26-110001", "form": "10-Q", "filingDate": "2026-10-30", "isXBRL": 1}
    q2 = {"accessionNumber": DLR_10Q["accession"], "form": "10-Q", "filingDate": "2026-07-31", "isXBRL": 1}
    sec = _lagging_dlr(reports_read=[], reports_unread=[_UNREAD_Q2])
    sec["submissions"] = {**sec["submissions"], "filings": [q3, q2], "reports": [q3, q2], "latest_report": q3}
    stock = _collect_from_sec(tmp_path, monkeypatch, sec)
    assert [w for w in stock.warnings if w.startswith("SEC EDGAR: the companyfacts lack")] == [
        "SEC EDGAR: the companyfacts lack DLR's 10-Q filed 2026-07-31 (0001104659-26-089296), though they carry its "
        "10-Q filed 2026-10-30, so this run lacks its figures (its own XBRL couldn't be read: HTTP 404 for "
        "dlr-20260630x10q_htm.xml; HTTP 404 for the filing's index); the refresh collects DLR again"]


def test_a_collection_that_read_the_report_from_its_own_xbrl_stores_its_figures_and_is_complete(tmp_path,
                                                                                               monkeypatch):
    # `stock-data`'s collection of DLR while its companyfacts lack the 10-Q of 2026-07-31: the quarter is stored from
    # the filing, the run says where it came from, and nothing is left for the refresh to collect again.
    db = tmp_path / "stock.db"
    config = AppConfig(storage=StorageConfig(base_dir=tmp_path, db_path=db))
    serve_dlr(monkeypatch, lagging=True, instance=True)
    with StockDataFetcher(config=config) as fetcher:
        assert fetcher.fetch_and_export(["DLR"], formats=["sqlite"])["stored"] == 1
    warnings, incomplete = stored_run(db, "DLR")
    assert incomplete is None
    assert DLR_READ in warnings
    conn = sqlite3.connect(db)
    try:
        quarters = conn.execute("SELECT period_end, revenue FROM financials_quarterly WHERE ticker = 'DLR' "
                                "ORDER BY period_end").fetchall()
    finally:
        conn.close()
    assert quarters == [("2026-03-31", 1635173000.0), ("2026-06-30", 1712345000.0)]


def test_a_collection_whose_submissions_request_failed_is_stored_as_incomplete(tmp_path, monkeypatch):
    # BUG-282: without the submissions the run couldn't look for a report its companyfacts lack (the SEC's lag), and
    # its row read as complete. It now says why it couldn't, and a run that reads them again is complete.
    db = tmp_path / "stock.db"
    config = AppConfig(storage=StorageConfig(base_dir=tmp_path, db_path=db))
    for submissions, expected in ((503, {"submissions": "HTTPError"}), (200, None)):
        serve_dlr(monkeypatch, lagging=False, submissions=submissions)
        with StockDataFetcher(config=config) as fetcher:
            assert fetcher.fetch_and_export(["DLR"], formats=["sqlite"])["stored"] == 1
        assert stored_run(db, "DLR")[1] == expected


def test_assess_reads_the_years_the_filings_report(tmp_path, monkeypatch):
    # BUG-112: the integrity checks read the score's years: FY2021, known only from its opening equity, isn't one.
    from src.fetchers import stock_data_fetcher
    seen = []
    monkeypatch.setattr(stock_data_fetcher, "check_field_outliers", lambda annual, years: seen.append(set(years)) or [])
    fetcher = _make_fetcher(tmp_path, workers=1)
    stock = StockData(ticker="GEV", cik="000", company_name="GEV Inc.")
    base = {"revenue": 1.0e9, "net_income": 1.0e8, "operating_income": 1.5e8, "total_assets": 2.0e9,
            "total_liabilities": 1.0e9, "total_equity": 1.0e9, "operating_cash_flow": 2.0e8}
    stock.financials_annual = {str(y): {"fiscal_year": y, **base} for y in (2022, 2023, 2024, 2025)}
    stock.financials_annual["2021"] = {"fiscal_year": 2021, "total_equity": 1.0e9}
    fetcher._assess(stock)
    assert seen == [{"2022", "2023", "2024", "2025"}]
    assert stock.data_quality["score"] == 100
