"""The years before a reverse merger's acquirer reports are the other company's: no per-share figures in the scores
(BUG-263)."""

import sqlite3

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.scores.fundamentals import growth, load_fundamentals
from src.valuation.inputs import _predecessor_until, load_inputs

# KDP's vintages around the 2018 reverse merger: Dr Pepper Snapple's 10-Ks view FY2015-17 on its own shares (Dec
# years); the 10-K of 2020-02-27 views FY2017 as Keurig's, the accounting acquirer (its year to 2017-09-30).
# (fiscal_year, filed_date, weighted diluted count, diluted EPS, net income, revenue)
KDP = [
    (2015, "2016-02-23", 192.4e6, 3.97, 764e6, 6282e6), (2015, "2018-02-14", 192.4e6, 3.97, 764e6, 6282e6),
    (2016, "2017-02-14", 186.6e6, 4.54, 847e6, 6440e6), (2016, "2018-02-14", 186.6e6, 4.54, 847e6, 6440e6),
    (2017, "2018-02-14", 182.8e6, 5.89, 1076e6, 6690e6), (2017, "2019-02-28", None, None, None, None),
    (2017, "2020-02-27", 790.5e6, 0.47, 378e6, 4269e6),
    (2018, "2019-02-28", 1097.6e6, 0.53, 586e6, 7442e6), (2018, "2020-02-27", 1097.6e6, 0.53, 586e6, 7442e6),
]


def test_a_year_restated_to_another_companys_figures_starts_the_acquirers_years():
    assert _predecessor_until(KDP) == 2017


def test_the_restating_filing_reports_the_acquirer_from_the_earliest_year_it_restated():
    # JCI's FY2016 10-K views FY2014-15 as Johnson Controls' after Tyco's 10-Ks (count 1.46x and 1.55x, revenue 3.75x):
    # FY2013 and before are Tyco's. Its FY2017 10-K then restates FY2015 for Adient's spin-off (revenue 0.46x, the
    # count held): the same company.
    jci = [(2013, "2014-11-14", 472e6, 1.14, 536e6, 10073e6), (2013, "2015-11-13", 472e6, 1.14, 536e6, 10058e6),
           (2014, "2015-11-13", 463e6, 3.97, 1838e6, 10332e6), (2014, "2016-11-23", 674.8e6, 1.8, 1215e6, 38749e6),
           (2015, "2015-11-13", 427e6, 1.29, 551e6, 9902e6), (2015, "2016-11-23", 661.5e6, 2.36, 1563e6, 37179e6),
           (2015, "2017-11-21", 661.5e6, 2.36, 1563e6, 17100e6)]
    assert _predecessor_until(jci) == 2014


@pytest.mark.parametrize("later", [
    (2017, "2020-02-27", 731.2e6, 1.47, 1076e6, 6690e6),    # a 4:1 split: net income held
    (2017, "2020-02-27", 182.8e6, 3.92, 717e6, 4460e6),     # discontinued operations: the count held
    (2017, "2020-02-27", 790.5e6, 1.36, 1076e6, 4269e6),    # a stock-paid merger's count, net income held
    (2017, "2020-02-27", 790.5e6, 0.47, 378e6, 5900e6),     # revenue moved less than PREDECESSOR_MOVE (1.25x)
    (2017, "2020-02-27", 790.5e6, 0.47, 378e6, None),       # revenue unknown decides nothing
    (2017, "2020-02-27", 228.0e6, 1.66, 378e6, 4269e6),     # the count moved less than PREDECESSOR_MOVE
])
def test_a_view_that_holds_any_of_count_net_income_and_revenue_is_the_same_company(later):
    assert _predecessor_until([v for v in KDP if v[1] != "2020-02-27"] + [later]) is None


def test_a_split_restated_beside_spin_offs_is_the_same_company():
    # DD's 2020 10-K restates FY2017 for its 1:3 of 2019 and for the Dow and Corteva spin-offs: count 0.333x, revenue
    # 0.19x, net income 0.79x (1.26x), which a split's count lets net income move by.
    dd = [(2017, "2019-02-11", 1598.1e6, 0.91, 1460e6, 62484e6), (2017, "2020-02-14", 532.7e6, 2.15, 1159e6, 11672e6),
          (2018, "2019-02-11", 2315.5e6, 1.65, 3844e6, 85977e6), (2018, "2020-02-14", 771.8e6, 4.96, 3845e6, 22594e6)]
    assert _predecessor_until(dd) is None


def test_net_income_changing_sign_is_moved():
    # A loss about as large as the profit before it: by magnitude alone net income held.
    loss = (2017, "2020-02-27", 790.5e6, -1.25, -990e6, 4269e6)
    assert _predecessor_until([v for v in KDP if v[1] != "2020-02-27"] + [loss]) == 2017


def test_the_latest_restating_filing_decides():
    # An older reverse merger's restatement (FY2010, filed 2012) and a later one's (FY2017): the later one's
    # acquirer reports from FY2017.
    older = [(2010, "2011-02-20", 100e6, 1.0, 100e6, 1000e6), (2010, "2012-02-20", 300e6, 0.1, 30e6, 300e6)]
    assert _predecessor_until(older + KDP) == 2017


def test_a_count_from_net_income_over_eps_reads_as_the_weighted_one():
    # A view without the weighted count reads net income / EPS, as the split detection does.
    views = [(fy, filed, None if fy == 2017 else count, eps, income, revenue)
             for fy, filed, count, eps, income, revenue in KDP]
    assert _predecessor_until(views) == 2017


def _db(tmp_path):
    """KDP-like: FY2014-16 Dr Pepper Snapple's (about 190M shares, EPS about 4), FY2017-25 Keurig's then KDP's, revenue
    per share growing 5% a year from FY2018, with the vintages above."""
    store = SQLiteStore(db_path=tmp_path / "kdp.db")
    conn = store._connect()
    store._create_schema(conn)
    conn.execute("INSERT INTO companies (ticker, sector_class) VALUES ('KDP', 'general')")
    years = {2014: (197.4e6, 703e6, 6121e6), 2015: (192.4e6, 764e6, 6282e6), 2016: (186.6e6, 847e6, 6440e6),
             2017: (790.5e6, 378e6, 4269e6)}
    for i, fy in enumerate(range(2018, 2026)):
        years[fy] = (1400e6, 1400e6 * 0.8 * 1.05 ** i, 1400e6 * 8.0 * 1.05 ** i)
    for fy, (shares, income, revenue) in years.items():
        conn.execute("INSERT INTO financials_annual (ticker, fiscal_year, period_end, revenue, net_income, "
                     "total_equity, eps_diluted, weighted_avg_shares_diluted) VALUES ('KDP', ?, ?, ?, ?, ?, ?, ?)",
                     (fy, f"{fy}-12-31", revenue, income, 5 * income, income / shares, shares))
    for fy, filed, count, eps, income, revenue in KDP:
        conn.execute("INSERT INTO financials_annual_vintages (ticker, fiscal_year, accn, filed_date, period_end, "
                     "net_income, eps_diluted, weighted_avg_shares_diluted, revenue) "
                     "VALUES ('KDP', ?, ?, ?, ?, ?, ?, ?, ?)",
                     (fy, f"acc-{filed}", filed, f"{fy}-12-31", income, eps, count, revenue))
    conn.commit()
    conn.row_factory = sqlite3.Row
    return conn


def test_the_years_before_the_acquirer_are_marked_and_the_valuations_read_them_as_before(tmp_path):
    records = load_inputs(_db(tmp_path), "KDP", max_years=11).fy_records
    assert {r.fiscal_year: r.predecessor for r in records} == {fy: fy < 2017 for fy in range(2015, 2026)}
    by_year = {r.fiscal_year: r for r in records}
    # The marks change no figure: the 4.24x seam stays organic, as before (BUG-247).
    assert by_year[2016].eps_diluted == pytest.approx(847e6 / 186.6e6) and by_year[2016].split_factor == 1.0


def test_the_scores_leave_the_other_companys_per_share_figures_out(tmp_path):
    f = load_fundamentals(_db(tmp_path), "KDP")
    by_year = {r.fiscal_year: r for r in f.rows}
    assert by_year[2016].shares is None and by_year[2016].eps is None and by_year[2015].per_share("revenue") is None
    assert by_year[2016].figures["revenue"] == 6440e6  # its totals stay
    assert by_year[2017].shares == pytest.approx(790.5e6)
    g = growth(f)
    assert g["rev_ps_cagr_10y"] is None  # DPS's FY2015 against KDP's FY2025 before (BUG-263)
    assert g["rev_ps_cagr_5y"] == pytest.approx(0.05)


def test_a_database_without_the_vintages_marks_nothing(tmp_path):
    conn = _db(tmp_path)
    conn.execute("DROP TABLE financials_annual_vintages")
    assert not any(r.predecessor for r in load_inputs(conn, "KDP").fy_records)
