"""The history oracle's split-seam gate (``qa/oracle/history_vs_yahoo.py``) across months without a market cap.

BUG-406 leaves a reverse merger's months without a market cap, and a seam across them pairs two companies' counts, so
6d3073e listed such a seam instead of comparing it. It listed every seam across any month without a market cap, though:
DUK's, NKE's and TSLA's seams cross older gaps (a trailing year spread onto its 10-K's D&A basis is known from that
10-K, BUG-390/395, so the one before goes stale) and were no longer checked (code review 45, BUG-426). Only a reverse
merger's window, as the oracle reads it from the vintages (``merger_window``), exempts a seam now.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("qa_history_vs_yahoo", ROOT / "qa" / "oracle" / "history_vs_yahoo.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oracle = _load()


def _view(fy, filed, count, ni, rev, eps=None):
    """(fiscal_year, filed, period end, diluted weighted count, diluted EPS, net income, revenue)."""
    return (fy, filed, f"{fy}-12-31", count, eps if eps is not None else ni / count, ni, rev)


def test_a_restatement_to_another_companys_figures_opens_a_window_to_its_filing():
    views = [_view(2011, "2012-02-15", 100e6, 10e6, 1e9), _view(2012, "2013-02-15", 100e6, 12e6, 1.1e9),
             # The acquirer's first annual report restates both years: count x3, revenue x3, net income's sign.
             _view(2011, "2014-02-20", 300e6, -4e6, 3e9), _view(2012, "2014-02-20", 310e6, -5e6, 3.2e9),
             _view(2013, "2014-02-20", 400e6, 20e6, 4e9),
             # An earlier filing restating an older year so: the latest restating filing decides.
             _view(2009, "2010-02-15", 100e6, 8e6, 0.9e9), _view(2009, "2012-02-15", 300e6, -3e6, 2.8e9)]
    # From a year before the first restated year's end (its trailing years are the acquirer's) to that filing's day.
    assert oracle.merger_window(views) == ("2010-12-30", "2014-02-20")


def test_a_split_or_a_plain_year_opens_no_window():
    split = [_view(2012, "2013-02-15", 100e6, 12e6, 1.1e9), _view(2012, "2014-02-20", 200e6, 12e6, 1.1e9)]
    assert oracle.merger_window(split) is None  # revenue and net income unmoved
    growth = [_view(2012, "2013-02-15", 100e6, 12e6, 1.1e9), _view(2012, "2014-02-20", 300e6, 12.5e6, 3e9)]
    assert oracle.merger_window(growth) is None  # net income moved less than half the count's move
    flat = [_view(2012, "2013-02-15", 100e6, 12e6, 1.1e9), _view(2012, "2014-02-20", 300e6, -2e6, 1.2e9)]
    assert oracle.merger_window(flat) is None  # revenue moved less than 1.25x
    assert oracle.merger_window([_view(2012, "2013-02-15", 100e6, 12e6, 1.1e9)]) is None
    assert oracle.merger_window([]) is None


SCHEMA = """
create table market_snapshots (ticker, collected_at, current_price, market_cap, pe_trailing, price_to_sales,
                               price_to_book);
create table split_events (ticker, date, ratio);
create table financials_annual_vintages (ticker, fiscal_year, filed_date, period_end, weighted_avg_shares_diluted,
                                         eps_diluted, net_income, revenue);
create table valuation_history (ticker, date, close, market_cap, enterprise_value, ttm_period_end);
create table valuation_ranges (ticker, metric, current_value);
create table financials_ttm (ticker, period_end, operating_income, depreciation_amortization, operating_cash_flow,
                             capex, long_term_debt, short_term_debt, commercial_paper, cash_and_equivalents,
                             short_term_investments);
create table financials_annual (ticker, fiscal_year, period_end, revenue, net_income);
create table metrics_annual (ticker, fiscal_year, ebitda, free_cash_flow, net_debt);
create table financials_quarterly (ticker, period_end, weighted_avg_shares_basic, shares_outstanding,
                                   weighted_avg_shares_diluted);
"""
MONTHS = ["2013-01-31", "2013-02-28", "2013-03-29", "2013-04-30", "2013-05-31", "2013-06-28", "2013-07-31"]


def _company(db, t, unfolded=False, merger=False, merged=2012):
    """*t*: a 2:1 split of 2015-06-01 whose seam the filed quarters show between 2012-12-31 (100M) and 2013-03-31
    (200M, restated), and a history with months without a market cap from 2013-02 to 2013-06 between the trailing
    years on either side. The month before the seam is on the bars' basis (200M) unless *unfolded* (100M). With
    *merger*, the next year's 10-K restates FY *merged* to another company's figures: FY2012's (a 10-K of 2014-02-20)
    makes the gap a reverse merger's."""
    db.execute("insert into split_events values (?, '2015-06-01', 2.0)", (t,))
    db.executemany("insert into financials_quarterly values (?, ?, ?, NULL, NULL)",
                   [(t, "2012-12-31", 100e6), (t, "2013-03-31", 200e6), (t, "2013-06-30", 201e6)])
    for i, day in enumerate(MONTHS):
        close = 10.0 + i
        if i == 0:
            db.execute("insert into valuation_history values (?, ?, ?, ?, NULL, '2012-12-31')",
                       (t, day, close, close * (100e6 if unfolded else 200e6)))
        elif i == len(MONTHS) - 1:
            db.execute("insert into valuation_history values (?, ?, ?, ?, NULL, '2013-06-30')",
                       (t, day, close, close * 201e6))
        else:
            db.execute("insert into valuation_history values (?, ?, ?, NULL, NULL, NULL)", (t, day, close))
    if merger:
        db.executemany("insert into financials_annual_vintages values (?, ?, ?, ?, ?, ?, ?, ?)",
                       [(t, merged, f"{merged + 1}-02-15", f"{merged}-12-31", 100e6, 0.12, 12e6, 1.1e9),
                        (t, merged, f"{merged + 2}-02-20", f"{merged}-12-31", 310e6, -0.016, -5e6, 3.2e9)])


def _run(tmp_path, capsys, **companies):
    path = tmp_path / "h.db"
    db = sqlite3.connect(str(path))
    db.executescript(SCHEMA)
    for t, kind in companies.items():
        _company(db, t, **kind)
    db.commit()
    db.close()
    oracle.main(["--db", str(path), "--json-dir", str(tmp_path)])
    out = capsys.readouterr().out
    return out[out.index("== market cap at each"):out.index("== monthly market-cap moves")]


def test_a_seam_across_months_without_a_market_cap_is_compared(tmp_path, capsys):
    seams = _run(tmp_path, capsys, DUK={})
    assert "DUK x2 (2015-06-01)" in seams and "2013-01-31 -> 2013-07-31: x1.005 (across 5 months" in seams
    assert "PASS  market cap at each declared share split's seam: continuous within 10% 1/1" in seams


def test_a_seam_left_unfolded_across_such_months_fails(tmp_path, capsys):
    seams = _run(tmp_path, capsys, DUK={"unfolded": True})
    assert "x2.010 (across 5 months without a market cap)  UNFOLDED" in seams
    assert "FAIL  market cap at each declared share split's seam: continuous within 10% 0/1" in seams


def test_only_a_reverse_mergers_months_leave_a_seam_uncompared(tmp_path, capsys):
    seams = _run(tmp_path, capsys, DUK={}, TMUS={"merger": True, "unfolded": True})
    assert ("TMUS x2 (2015-06-01): filed 100M -> 200M (2012-12-31 -> 2013-03-31); no market cap between 2013-01-31 "
            "and 2013-07-31, a reverse merger's (2011-12-31 to 2014-02-20): not compared") in seams
    assert "PASS  market cap at each declared share split's seam: continuous within 10% 1/1" in seams
    assert "across a reverse merger's months without a market cap (BUG-406): TMUS 2015-06-01 x2" in seams


def test_a_reverse_merger_years_before_exempts_no_later_gap(tmp_path, capsys):
    # Its window (2007-12-31 to 2010-02-20) ends long before the gap of 2013: the seam is compared, and fails unfolded.
    seams = _run(tmp_path, capsys, DUK={}, KDP={"merger": True, "merged": 2008, "unfolded": True})
    assert "KDP x2 (2015-06-01)" in seams and "x2.010 (across 5 months without a market cap)  UNFOLDED" in seams
    assert "FAIL  market cap at each declared share split's seam: continuous within 10% 1/2" in seams
