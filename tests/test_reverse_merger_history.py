"""A reverse merger's acquirer's count never meets a price that may be the other company's in the valuation history
(BUG-406): KDP's Keurig count against Dr Pepper Snapple's closes read market caps of $71-96B where DPS was worth about
$17-19B."""

import sqlite3
from datetime import date, timedelta

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.valuation.history import compute_history
from src.valuation.history_inputs import HistoryInputs, TTMPoint, load_history_inputs
from src.valuation.inputs import _acquirer_reports_from, _predecessor_until

# KDP's vintages around the 2018 reverse merger (as tests/test_predecessor_years.py has them): Dr Pepper Snapple's 10-Ks
# view FY2015-17 on its own shares; KDP's first 10-K as Keurig's, of 2019-02-28, views FY2018 (and FY2017 without
# figures); its 10-K of 2020-02-27 views FY2017 as Keurig's year. (fiscal_year, filed_date, weighted diluted count,
# diluted EPS, net income, revenue)
KDP = [
    (2015, "2016-02-23", 192.4e6, 3.97, 764e6, 6282e6), (2015, "2018-02-14", 192.4e6, 3.97, 764e6, 6282e6),
    (2016, "2017-02-14", 186.6e6, 4.54, 847e6, 6440e6), (2016, "2018-02-14", 186.6e6, 4.54, 847e6, 6440e6),
    (2017, "2018-02-14", 182.8e6, 5.89, 1076e6, 6690e6), (2017, "2019-02-28", None, None, None, None),
    (2017, "2020-02-27", 790.5e6, 0.47, 378e6, 4269e6),
    (2018, "2019-02-28", 1097.6e6, 0.53, 586e6, 7442e6), (2018, "2020-02-27", 1097.6e6, 0.53, 586e6, 7442e6),
]

# ECHO's: EchoStar's 10-Ks view FY2021-22 on its own shares; its 10-K of 2024-02-29, after the DISH combination of
# 2023-12-31, views them with DISH's figures.
ECHO = [
    (2020, "2021-02-23", 97.9e6, -0.41, -40.2e6, 1887.9e6), (2020, "2022-02-24", 97.9e6, -0.41, -40.2e6, 1887.9e6),
    (2021, "2022-02-24", 89.9e6, 0.81, 72.9e6, 1985.7e6), (2021, "2023-02-23", 89.9e6, 0.81, 72.9e6, 1985.7e6),
    (2021, "2024-02-29", 313.1e6, 7.94, 2486.3e6, 19818.7e6),
    (2022, "2023-02-23", 84.1e6, 2.10, 177.1e6, 1998.1e6), (2022, "2024-02-29", 307.7e6, 8.05, 2477.7e6, 18634.2e6),
    (2023, "2024-02-29", 270.8e6, -6.28, -1702.1e6, 17015.6e6),
]


# ---------- the acquirer's first annual report ----------

def test_the_acquirers_first_annual_report_is_the_first_filed_after_the_other_companys_last():
    # Dr Pepper Snapple's last 10-K is of 2018-02-14; KDP's next, of 2019-02-28, is Keurig's (the merger closed
    # 2018-07-09), though it restated no year Dr Pepper Snapple had reported: the 10-K of 2020-02-27 did.
    assert _predecessor_until(KDP) == 2017
    assert _acquirer_reports_from(KDP, 2017) == "2019-02-28"


def test_a_view_a_later_one_restated_is_the_other_companys_whatever_its_year():
    # EchoStar's own 10-K of 2023-02-23 viewed FY2021-22, years DISH's figures restated: its last, so the first report
    # on the combined figures is the 10-K of 2024-02-29, not the 10-K of 2023-02-23.
    assert _predecessor_until(ECHO) == 2021
    assert _acquirer_reports_from(ECHO, 2021) == "2024-02-29"


def test_a_year_before_the_acquirers_viewed_by_the_restating_filing_is_not_the_other_companys_report():
    # The restating 10-K also shows FY2016 as Dr Pepper Snapple reported it: it is still the acquirer's filing.
    views = KDP + [(2016, "2020-02-27", 186.6e6, 4.54, 847e6, 6440e6)]
    assert _acquirer_reports_from(views, 2017) == "2019-02-28"


def test_a_view_without_figures_is_no_report():
    # Without FY2018's views, the first report with figures after Dr Pepper Snapple's last is the restating one.
    views = [v for v in KDP if v[0] != 2018]
    assert _acquirer_reports_from(views, 2017) == "2020-02-27"


@pytest.mark.parametrize("later", [
    (2018, "2021-02-25", 365.9e6, 1.60, 586e6, 1400e6),     # a 1:3 reverse split beside a spin-off: net income held
    (2018, "2021-02-25", 1500.0e6, 0.20, 300e6, 7442e6),    # revenue held
    (2018, "2021-02-25", 1097.6e6, 0.27, 300e6, 3000e6),    # the count held
])
def test_a_later_restatement_of_the_same_company_moves_no_report(later):
    # The acquirer restating one of its own years afterwards (as DD's 2020 10-K did FY2017) is no other company's.
    assert _predecessor_until(KDP + [later]) == 2017
    assert _acquirer_reports_from(KDP + [later], 2017) == "2019-02-28"


def test_a_count_from_net_income_over_eps_reads_as_the_weighted_one():
    views = [(fy, filed, None, eps, income, revenue) for fy, filed, _, eps, income, revenue in KDP]
    assert _acquirer_reports_from(views, 2017) == "2019-02-28"


def test_without_a_restated_year_there_is_no_acquirers_report():
    assert _acquirer_reports_from([v for v in KDP if v[1] != "2020-02-27"], 2017) is None


# ---------- the months on hand-built inputs ----------

def _month_ends(first, count):
    months, (y, m) = [], (first.year, first.month)
    for _ in range(count):
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        months.append((nxt - timedelta(days=1)).isoformat())
        y, m = nxt.year, nxt.month
    return months


def _inputs(acquirer_from_end, other_price_until, n_months=60):
    """Month ends from 2021-01-31 at a close of 20, quarters from 2020-06-30 known 45 days after they end, 100 shares;
    the quarters ending on or after *acquirer_from_end* carry the acquirer's count."""
    months = _month_ends(date(2021, 1, 1), n_months)
    ends = [date(y, m, d) for y in range(2020, 2030) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    points = [TTMPoint(period_end=e.isoformat(), known_on=e + timedelta(days=45), shares=100.0, revenue=1000.0,
                       net_income=100.0, common_equity=500.0, fcf=80.0, ebitda=200.0, net_debt=300.0,
                       acquirer_count=e.isoformat() >= acquirer_from_end)
              for e in ends if "2020-06-30" <= e.isoformat() <= months[-1]]
    return HistoryInputs(ticker="AAA", months=[(d, 20.0) for d in months], last_bar=months[-1], points=points,
                         current_price=20.0, other_price_until=other_price_until)


def test_the_acquirers_count_meets_no_price_before_its_first_annual_report():
    rows = {r.date: r for r in compute_history(_inputs("2022-03-31", "2023-03-15")).rows}
    # 2022-05-31 is the first month on the 2022-03-31 quarter, known 2022-05-15.
    assert rows["2022-04-30"].market_cap == pytest.approx(2000.0)
    for month in ("2022-05-31", "2022-12-31", "2023-02-28"):
        assert rows[month].market_cap is None and rows[month].multiples["pe"] is None
        assert rows[month].ttm_period_end is None and rows[month].enterprise_value is None
    assert rows["2023-03-31"].market_cap == pytest.approx(2000.0)


def test_a_month_on_the_first_reports_day_is_valued():
    rows = {r.date: r for r in compute_history(_inputs("2022-03-31", "2023-03-31")).rows}
    assert rows["2023-02-28"].market_cap is None
    assert rows["2023-03-31"].market_cap == pytest.approx(2000.0)


def test_the_months_left_out_have_no_historical_value_and_leave_the_window():
    result = compute_history(_inputs("2021-03-31", "2022-03-15", n_months=72))
    rows = {r.date: r for r in result.rows}
    assert rows["2022-02-28"].fair_value is None
    ranges = {r.metric: r for r in result.ranges}
    assert ranges["pe"].n_months == 72 - 10  # 2021-05 .. 2022-02 (the 2021-03-31 quarter is known 2021-05-15)
    assert ranges["fair_value"].current == pytest.approx(20.0)


def test_the_latest_month_says_why_it_has_no_multiples():
    ranges = {r.metric: r for r in compute_history(_inputs("2025-03-31", "2026-01-01")).ranges}
    reason = ranges["pe"].na_reason
    assert ranges["pe"].applicable and ranges["pe"].current is None
    assert reason is not None and "reverse merger" in reason and "2026-01-01" in reason
    assert ranges["fair_value"].current is None and ranges["fair_value"].na_reason == reason


def test_the_other_companys_count_and_a_company_without_a_reverse_merger_are_valued():
    # The other company's own trailing years (no acquirer's count) meet its price; without a first report day (no
    # reverse merger) nothing is left out.
    assert all(r.market_cap for r in compute_history(_inputs("2030-01-01", "2023-03-15")).rows)
    assert all(r.market_cap for r in compute_history(_inputs("2021-03-31", None)).rows)


# ---------- the marks from a database ----------

def _db(tmp_path, counts=None, vintages=KDP):
    """KDP-like: Dr Pepper Snapple's quarters FY2015-16 (190M shares), Keurig's FY2017 to 2018 Q2 (790M), KDP's from
    2018 Q3 (1,400M); closes of 90 until the merger of 2018-07-09, 25 after; *counts* overrides a quarter's count."""
    store = SQLiteStore(db_path=tmp_path / "kdp.db")
    conn = store._connect()
    store._create_schema(conn)
    conn.execute("INSERT INTO companies (ticker, sector_class) VALUES ('KDP', 'general')")
    quarters = []
    for fy in range(2015, 2020):
        for q, (m, d) in enumerate(((3, 31), (6, 30), (9, 30), (12, 31)), start=1):
            end = f"{fy}-{m:02d}-{d:02d}"
            shares, income, revenue = ((190e6, 200e6, 1.6e9) if fy < 2017 else (790e6, 80e6, 1.0e9)
                                       if end <= "2018-06-30" else (1400e6, 300e6, 2.8e9))
            quarters.append((end, fy, q, shares, income, revenue))
    for end, fy, q, shares, income, revenue in quarters:
        # An overridden count keeps the quarter's EPS: no split's marks.
        conn.execute("INSERT INTO financials_quarterly (ticker, period_end, fiscal_year, fiscal_quarter, "
                     "weighted_avg_shares_basic, eps_diluted, net_income, revenue) VALUES ('KDP', ?, ?, ?, ?, ?, ?, ?)",
                     (end, fy, q, (counts or {}).get(end, shares), income / shares, income, revenue))
        conn.execute("INSERT INTO financials_ttm (ticker, period_end, fiscal_year, revenue, net_income, total_equity) "
                     "VALUES ('KDP', ?, ?, ?, ?, 5.0e9)", (end, fy, 4 * revenue, 4 * income))
    for fy, filed, count, eps, income, revenue in vintages:
        conn.execute("INSERT INTO financials_annual_vintages (ticker, fiscal_year, accn, filed_date, period_end, form, "
                     "net_income, eps_diluted, weighted_avg_shares_diluted, revenue) "
                     "VALUES ('KDP', ?, ?, ?, ?, '10-K', ?, ?, ?, ?)",
                     (fy, f"acc-{filed}", filed, f"{fy}-12-31", income, eps, count, revenue))
    bars = [(m, 90.0 if m < "2018-07-09" else 25.0) for m in _month_ends(date(2015, 1, 1), 72)]
    conn.executemany("INSERT INTO price_bars (ticker, date, close) VALUES ('KDP', ?, ?)", bars)
    conn.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price, market_cap) "
                 "VALUES ('KDP', '2021-01-15T10:00:00-05:00', 25.0, ?)", (25.0 * 1400e6,))
    conn.execute("INSERT INTO collection_runs (ticker, collected_at) VALUES ('KDP', '2021-01-15T10:00:00-05:00')")
    conn.commit()
    conn.row_factory = sqlite3.Row
    return conn


def test_the_acquirers_counts_are_marked_and_meet_no_price_before_its_first_report(tmp_path):
    x = load_history_inputs(_db(tmp_path), "KDP")
    assert x.na_reason is None and x.other_price_until == "2019-02-28"
    marks = {p.period_end: (p.shares, p.acquirer_count) for p in x.points}
    assert marks["2016-12-31"] == (pytest.approx(190e6), False)  # Dr Pepper Snapple's, unfolded
    assert marks["2017-03-31"] == (pytest.approx(790e6), True)
    assert marks["2018-09-30"] == (pytest.approx(1400e6), True)
    rows = {r.date: r for r in compute_history(x).rows}
    assert rows["2016-12-31"].market_cap == pytest.approx(90.0 * 190e6)  # Dr Pepper Snapple's, about $17B
    # Keurig's count on Dr Pepper Snapple's close read $71B; KDP's own after the merger is left out with it, as no
    # stored figure dates the merger.
    for month in ("2017-05-31", "2018-06-30", "2018-12-31", "2019-01-31"):
        assert rows[month].market_cap is None
    assert rows["2019-02-28"].market_cap == pytest.approx(25.0 * 1400e6)  # the 2018 10-K's day


def test_the_other_companys_count_in_the_acquirers_years_is_not_marked(tmp_path):
    # A quarter of the acquirer's first year still on the other company's count (KDP's 2016-12-24, Keurig's quarter
    # whose count the history drops as a spike and carries Dr Pepper Snapple's over) meets its price.
    x = load_history_inputs(_db(tmp_path, counts={"2017-03-31": 210e6}), "KDP")
    marks = {p.period_end: (p.shares, p.acquirer_count) for p in x.points}
    assert marks["2017-03-31"] == (pytest.approx(210e6), False)  # 1.11x Dr Pepper Snapple's last, 190M
    assert {r.date: r for r in compute_history(x).rows}["2017-05-31"].market_cap == pytest.approx(90.0 * 210e6)


def test_the_other_companys_years_are_never_marked_and_its_latest_count_decides(tmp_path):
    # Dr Pepper Snapple's own count moves 1.4x within its years: not the acquirer's. The acquirer's first quarter is
    # read against its latest, 266M: 1.13x is the other company's.
    counts = {e: 266e6 for e in ("2016-03-31", "2016-06-30", "2016-09-30", "2016-12-31")}
    counts["2017-03-31"] = 300e6
    x = load_history_inputs(_db(tmp_path, counts=counts), "KDP")
    marks = {p.period_end: p.acquirer_count for p in x.points}
    assert marks["2016-03-31"] is False and marks["2015-12-31"] is False
    assert marks["2017-03-31"] is False and marks["2017-06-30"] is True


def test_without_the_other_companys_trailing_years_every_count_of_the_acquirers_years_is_marked(tmp_path):
    conn = _db(tmp_path)
    conn.execute("DELETE FROM financials_ttm WHERE fiscal_year < 2017")
    x = load_history_inputs(conn, "KDP")
    assert all(p.acquirer_count for p in x.points)


def test_without_a_restated_year_nothing_is_marked(tmp_path):
    x = load_history_inputs(_db(tmp_path, vintages=[v for v in KDP if v[1] != "2020-02-27"]), "KDP")
    assert x.other_price_until is None and not any(p.acquirer_count for p in x.points)
    # Every month from the first quarter known (2015-05-15) until the last goes stale.
    assert all(r.market_cap for r in compute_history(x).rows if "2015-05-31" <= r.date <= "2020-09-30")


def test_a_database_without_the_vintages_marks_nothing(tmp_path):
    conn = _db(tmp_path)
    conn.execute("DROP TABLE financials_annual_vintages")
    x = load_history_inputs(conn, "KDP")
    assert x.other_price_until is None and not any(p.acquirer_count for p in x.points)
