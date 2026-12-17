"""BUG-375 (B1): PACCAR tags its debt only with segment dimensions, which the SEC's company facts don't carry, and no
interest expense the mapping reads, so every year from FY2012 read as debt-free (debt / EBITDA 0, EPV with no debt,
the history's EV its market cap). Long-term debt issued in the year (ProceedsFromIssuanceOfLongTermDebt, PCAR's
$3.1B in FY2025) with no debt tagged proves a debt the mapping doesn't read, as interest does (read_debt, BUG-189):
the year's debt is unknown. Debt repaid alone proves nothing (FFIV's FY2023, ULTA's FY2025: paid off). And the
valuation history follows read_debt for a company whose 10-Ks never tag long-term debt (AES, PCAR): a quarter with no
debt tagged after a 10-K whose debt is unknown has no EV.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

from src.scores import fundamentals
from src.scores.fundamentals import AnnualRow, load_fundamentals, no_debt, read_debt
from src.scores.scores import compute_scores
from src.valuation.history_inputs import load_history_inputs
from tests.test_scores_fundamentals import _db as _scores_db
from tests.test_scores_scores import _market, _steady
from tests.test_valuation_history_inputs import _AFTER_FY2024
from tests.test_valuation_history_inputs import _db as _history_db

ROOT = Path(__file__).resolve().parents[1]

#: PCAR FY2025: no debt tag, no interest expense, $3,146M of long-term debt issued, $2,836M repaid.
PCAR = {"revenue": 28444.8e6, "interest_expense": None, "debt_issued": 3146.1e6, "debt_repaid": 2835.9e6,
        "cash_and_equivalents": 6.0e9, "short_term_investments": 1.0e9, "total_equity": 19.3e9,
        "long_term_debt": None, "short_term_debt": None, "commercial_paper": None, "total_debt": None}


@pytest.mark.parametrize("issued", [3146.1e6, 0.8e6])
def test_long_term_debt_issued_with_no_debt_tagged_leaves_the_debt_unknown(issued):
    # TMO's FY2007 $0.8M (0.008% of its revenue) is a real debtor's too: no share of revenue sets it aside.
    figures = {**PCAR, "debt_issued": issued}
    assert fundamentals.issuance_proves_debt(figures)
    assert not no_debt(figures, "general")
    assert read_debt(figures, "general") is True
    assert figures["total_debt"] is None and figures["net_debt"] is None and figures["roic"] is None
    assert fundamentals.unread_debt(dict(PCAR), "general") == fundamentals.DEBT_ISSUED_UNKNOWN


@pytest.mark.parametrize("issued", [None, 0.0])
def test_debt_repaid_alone_proves_nothing(issued):
    # FFIV FY2023: its $350M term loan repaid, nothing issued, no interest: debt-free at the year end.
    figures = {**PCAR, "debt_issued": issued}
    assert not fundamentals.issuance_proves_debt(figures)
    assert no_debt(figures, "general")
    assert read_debt(figures, "general") is False
    assert figures["total_debt"] == 0.0 and figures["net_debt"] == -7.0e9
    assert fundamentals.unread_debt({**PCAR, "debt_issued": issued}, "general") is None


def test_a_debt_tagged_keeps_the_year_known():
    figures = {**PCAR, "long_term_debt": 9.0e9}
    assert fundamentals.unread_debt(dict(figures), "general") is None
    assert read_debt(figures, "general") is False


def test_interest_that_proves_a_debt_keeps_its_own_reason():
    figures = {**PCAR, "interest_expense": 0.01 * PCAR["revenue"]}
    assert fundamentals.unread_debt(figures, "general") == fundamentals.DEBT_UNKNOWN


@pytest.mark.parametrize("sector", ["bank", "insurance"])
def test_banks_and_insurers_keep_their_debt_as_filed(sector):
    # Their debt stays as filed (DEBT_AS_FILED): issuance alone changes nothing for them.
    assert fundamentals.unread_debt(dict(PCAR), sector) is None
    assert read_debt(dict(PCAR), sector) is False


def test_the_scores_read_an_issuing_year_as_unknown_and_say_why(tmp_path):
    conn = _scores_db(tmp_path)  # AAA tags no debt and no interest
    conn.execute("UPDATE financials_annual SET debt_issued = 5.0e8 WHERE fiscal_year = 2024")
    conn.commit()
    rows = {r.fiscal_year: r for r in load_fundamentals(conn, "AAA").rows}
    assert rows[2024].debt_unknown and rows[2024].figures["total_debt"] is None
    assert rows[2024].debt_unknown_reason == fundamentals.DEBT_ISSUED_UNKNOWN
    assert not rows[2023].debt_unknown and rows[2023].figures["total_debt"] == 0.0


def test_the_unknown_debt_reasons_name_the_issuance():
    f = _steady()
    f.rows[-1].debt_unknown = True
    f.rows[-1].debt_unknown_reason = fundamentals.DEBT_ISSUED_UNKNOWN
    f.rows[-1].figures.update(long_term_debt=None, short_term_debt=0.0, total_debt=None, net_debt=None, roic=None)
    s = compute_scores(f, _market())
    assert s.wacc is None and s.na_reasons["wacc"] == fundamentals.DEBT_ISSUED_UNKNOWN
    assert s.na_reasons["magic_formula"] == fundamentals.DEBT_ISSUED_UNKNOWN
    assert s.roic is None and s.na_reasons["roic"] == "no ROIC: " + fundamentals.DEBT_ISSUED_UNKNOWN


def test_a_row_made_unknown_without_a_reason_reads_the_interest_one():
    row = AnnualRow(fiscal_year=2025, period_end="2025-12-31", shares=None, eps=None, debt_unknown=True)
    assert row.debt_unknown_reason == fundamentals.DEBT_UNKNOWN


def test_epv_says_why_the_debt_is_unknown():
    from src.valuation.indicators import epv
    from tests.test_valuation_indicators import MARKET, _epv_rows, _inputs
    rows = _epv_rows()
    rows[-1].debt_unknown = True
    rows[-1].debt_unknown_reason = fundamentals.DEBT_ISSUED_UNKNOWN
    assert epv(_inputs(rows=rows, market=MARKET)).na_reason == fundamentals.DEBT_ISSUED_UNKNOWN


def _never_long_term_debt(tmp_path, sector="general"):
    """The history's AAA with no long-term debt in any 10-K or trailing year (PCAR, AES)."""
    conn = _history_db(tmp_path, sector=sector)
    conn.execute("UPDATE financials_ttm SET long_term_debt = NULL")
    return conn


def _missing(conn):
    return [p.period_end for p in load_history_inputs(conn, "AAA").points if p.debt_missing]


def test_a_company_that_never_tags_long_term_debt_is_debt_free_by_a_debt_free_10k(tmp_path):
    conn = _never_long_term_debt(tmp_path)
    points = load_history_inputs(conn, "AAA").points
    assert points and not any(p.debt_missing for p in points)


@pytest.mark.parametrize("fy2024", [{"debt_issued": 2.0e9},  # PCAR
                                    {"interest_expense": 5.0e7, "revenue": 4.0e9}])  # AES: interest proves it
def test_a_company_that_never_tags_long_term_debt_follows_read_debt(tmp_path, fy2024):
    conn = _never_long_term_debt(tmp_path)
    for name, value in fy2024.items():
        conn.execute(f"UPDATE financials_annual SET {name} = ? WHERE fiscal_year = 2024", (value,))
    # FY2025's 10-K reads debt-free: its own fourth quarter has none to lack.
    assert _missing(conn) == _AFTER_FY2024
    points = {p.period_end: p for p in load_history_inputs(conn, "AAA").points}
    assert points["2025-06-30"].net_debt is None
    assert not points["2025-12-31"].debt_missing


@pytest.mark.parametrize("interest, missing", [(None, []), (5.0e7, _AFTER_FY2024)])
def test_an_insurer_that_never_tags_long_term_debt_follows_read_debt_too(tmp_path, interest, missing):
    # read_debt keeps a bank's or insurer's debt as filed unless it paid interest (any interest, for them): with
    # none its quarters stay valued as tagged, unlike Q22's branch, where such a 10-K's quarters lack their debt.
    conn = _never_long_term_debt(tmp_path, sector="insurance")
    conn.execute("UPDATE financials_annual SET interest_expense = ? WHERE fiscal_year = 2024", (interest,))
    assert _missing(conn) == missing


def test_a_quarter_that_tags_some_debt_keeps_it(tmp_path):
    conn = _never_long_term_debt(tmp_path)
    conn.execute("UPDATE financials_annual SET debt_issued = 2.0e9 WHERE fiscal_year = 2024")
    conn.execute("UPDATE financials_ttm SET short_term_debt = 1.0e8 WHERE period_end = '2025-03-31'")
    assert _missing(conn) == [end for end in _AFTER_FY2024 if end != "2025-03-31"]


def test_a_quarter_before_the_first_10k_follows_it_too(tmp_path):
    conn = _never_long_term_debt(tmp_path)
    conn.execute("UPDATE financials_annual SET debt_issued = 2.0e9 WHERE fiscal_year = 2024")
    conn.execute("INSERT INTO financials_ttm (ticker, period_end, fiscal_year, revenue) "
                 "VALUES ('AAA', '2024-09-30', 2024, 1.0e9)")
    assert "2024-09-30" in _missing(conn)


def test_a_10k_that_issued_debt_leaves_a_long_term_debt_filers_quarters_unknown(tmp_path):
    # Q22's branch reads the 10-K by the same rule: issuance with no debt tagged isn't debt-free.
    conn = _history_db(tmp_path)
    conn.execute("UPDATE financials_annual SET long_term_debt = 9.0e8 WHERE fiscal_year = 2025")
    conn.execute("UPDATE financials_annual SET debt_issued = 2.0e9 WHERE fiscal_year = 2024")
    conn.execute("UPDATE financials_ttm SET long_term_debt = NULL WHERE period_end < '2025-12-31'")
    assert _missing(conn) == _AFTER_FY2024


def _oracle(name):
    spec = importlib.util.spec_from_file_location(f"qa_{name}_b375", ROOT / "qa" / "oracle" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: A year as the oracles read it: PCAR's figures, no debt tagged, no interest.
_ORACLE_YEAR = {"operating_income": 3.6e9, "pretax_income": 3.6e9, "interest_expense": None,
                "current_assets": 9.0e9, "current_liabilities": 4.0e9, "cash_and_equivalents": 6.0e9,
                "short_term_investments": 1.0e9, "ppe_net": 4.5e9, "long_term_debt": None, "short_term_debt": None,
                "commercial_paper": None, "revenue": 28444.8e6, "debt_issued": 3146.1e6, "debt_repaid": 2835.9e6}


@pytest.mark.parametrize("changes, known", [({}, False), ({"debt_issued": None}, True), ({"debt_issued": 0.0}, True),
                                            ({"debt_issued": None, "debt_repaid": None}, True)])
def test_the_oracles_read_the_same_rule(changes, known):
    year = {**_ORACLE_YEAR, **changes}
    magic = _oracle("magic_formula_oracle")
    net_debt, why = magic.debt_figures(year, None)
    assert (net_debt == -7.0e9) if known else (net_debt is None and why.startswith("debt unknown"))
    ind = _oracle("indicators_oracle")
    data = ind.Data.__new__(ind.Data)
    data.fa = {"AAA": {2025: year}}
    data.ma_debt = {}
    owed, reading = ind.debt(data, "AAA", 2025, year, "general")
    assert (owed, reading) == ((0.0, "none") if known else (None, "unknown"))
    # A bank's or insurer's stays as filed.
    assert ind.debt(data, "AAA", 2025, year, "bank")[1] == "as filed"
