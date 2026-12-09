"""Current debt lines under concepts short-term debt didn't read (BUG-415, split from BUG-259(d)): Coca-Cola's 10-Ks
since FY2023 tag their balance sheet's "loans and notes payable" as NotesAndLoansPayable (FY2024 $1.499B: $1.139B of
commercial paper and $0.360B of other borrowings), its FY2017-19 10-Ks as NotesAndLoansPayableCurrent ($13.835B for
FY2018, holding $13.063B of paper); Colgate's and Oracle's notes and loans payable, Block's current portion of long-term
debt as OtherLongTermDebtCurrent, Akamai's and Salesforce's convertible notes due within a year as
ConvertibleNotesPayableCurrent. Short-term debt read only the paper (KO) or the maturities beside them, or nothing.
On a balance sheet's date where the filing tags no DebtCurrent, notes and loans payable are read as its borrowings, and
the current part of other or convertible debt as its maturities where it tags none above zero; convertible notes beside
smaller maturities where the converts' current and noncurrent parts make up their total (CRM's FY2014)."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_K24 = dict(fy=2024, fp="FY", form="10-K", filed="2025-02-20")
_END = "2024-12-31"
_MATS = "LongTermDebtAndCapitalLeaseObligationsCurrent"


def _add(facts, filing=_K24, end=_END, sheet=True, **tagged):
    if sheet:
        tagged = dict(tagged, LiabilitiesAndStockholdersEquity=100.0e9, Assets=100.0e9)
        tagged.setdefault("LiabilitiesCurrent", 30.0e9)
    for tag, val in tagged.items():
        if val is not None:
            facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                usd(val, None, end, **filing))
    return facts


def _facts(**tagged):
    return _add({"facts": {"us-gaap": {}}}, **tagged)


def _ko(**more):
    # Coca-Cola at 2024-12-31 as its FY2024 10-K tags it
    tagged = dict(NotesAndLoansPayable=1.499e9, CommercialPaper=1.139e9, OtherShortTermBorrowings=0.360e9,
                  LongTermDebtAndCapitalLeaseObligations=42.375e9, **{_MATS: 0.648e9})
    tagged.update(more)
    return _facts(**tagged)


def _year(facts, fy="2024"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def _debt(period):
    return period.get("short_term_debt"), period.get("commercial_paper")


def test_kos_notes_and_loans_payable_are_its_borrowings_and_hold_its_paper():
    year = _year(_ko())
    assert _debt(year) == (pytest.approx(2.147e9), 0.0)
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(44.522e9)


def test_a_quarter_the_vintage_and_the_as_of_row_read_them_too():
    facts = _ko()
    assert _debt(XBRLParser().extract_quarterly_financials(facts)[_END]) == (pytest.approx(2.147e9), 0.0)
    assert _debt(XBRLParser().extract_annual_vintages(facts)["2024"]["2025-02-20"]) == (pytest.approx(2.147e9), 0.0)
    rows = [row for row in build_snapshots(XBRLParser(), facts, ticker="X", years_back=None).rows
            if row["fiscal_year"] == 2024]
    assert [(row["known_from"], row.get("short_term_debt")) for row in rows] == [("2025-02-20", pytest.approx(2.147e9))]


def test_notes_and_loans_payable_its_parts_dont_make_up_are_not_its_borrowings():
    # Corpay's NotesAndLoansPayable is its notes in total; and a sum short of KO's other borrowings proves nothing
    assert _debt(_year(_ko(OtherShortTermBorrowings=None))) == (0.648e9, 1.139e9)
    assert _debt(_year(_ko(CommercialPaper=None, OtherShortTermBorrowings=None))) == (0.648e9, None)


def test_notes_and_loans_payable_its_parts_make_up_within_rounding_are_its_borrowings():
    assert _debt(_year(_ko(NotesAndLoansPayable=1.4995e9))) == (pytest.approx(2.1475e9), 0.0)
    assert _debt(_year(_ko(NotesAndLoansPayable=1.501e9))) == (0.648e9, 1.139e9)


def test_kos_fy2018_notes_and_loans_payable_current_hold_its_paper():
    year = _year(_facts(NotesAndLoansPayableCurrent=13.835e9, CommercialPaper=13.063e9, LongTermDebtCurrent=5.003e9,
                        LongTermDebtNoncurrent=25.376e9))
    assert _debt(year) == (pytest.approx(18.838e9), 0.0)


@pytest.mark.parametrize("tagged, read", [
    (dict(NotesAndLoansPayableCurrent=0.310e9, LongTermDebtCurrent=0.020e9), 0.330e9),  # CL's FY2023
    (dict(NotesAndLoansPayableCurrent=1.001e9), 1.001e9),  # ORCL's FY2009
    (dict(OtherLongTermDebtCurrent=0.999e9), 0.999e9),  # XYZ's FY2024
    (dict(ConvertibleNotesPayableCurrent=1.149e9, ConvertibleLongTermNotesPayable=2.397e9), 1.149e9),  # AKAM's
    (dict(OtherLongTermDebtCurrent=0.381e9, LongTermDebtCurrent=0.0), 0.381e9),  # maturities of nothing
    (dict(ConvertibleNotesPayableCurrent=0.521e9, **{_MATS: 0.0}), 0.521e9),
    # both: the other debt's line, the first (no filer tags the two on one date)
    (dict(OtherLongTermDebtCurrent=0.3e9, ConvertibleNotesPayableCurrent=0.2e9), 0.3e9),
])
def test_a_current_line_short_term_debt_didnt_read_is_read(tagged, read):
    assert _year(_facts(**tagged))["short_term_debt"] == pytest.approx(read)


def test_crms_convertible_notes_beside_its_term_loans_maturities_are_a_line_of_their_own():
    # CRM's FY2014 10-K at 2014-01-31: $0.030B of the term loan due, $0.542B of converts ($1.589B = $0.542B + $1.047B)
    crm = dict(fy=2014, fp="FY", form="10-K", filed="2014-03-05")
    facts = _add({"facts": {"us-gaap": {}}}, crm, end="2014-01-31", LongTermDebtCurrent=0.030e9,
                 ConvertibleNotesPayableCurrent=0.542e9, ConvertibleLongTermNotesPayable=1.047e9,
                 ConvertibleNotesPayable=1.589e9)
    assert XBRLParser().extract_annual_financials(facts)["2014"]["short_term_debt"] == pytest.approx(0.572e9)


@pytest.mark.parametrize("tagged, read", [
    # beside a DebtCurrent, the total
    (dict(DebtCurrent=1.0e9, NotesAndLoansPayableCurrent=0.4e9, OtherLongTermDebtCurrent=0.3e9), 1.0e9),
    # the current part of a notes-and-loans total, inside the maturities (Corpay's FY2022)
    (dict(LongTermDebtCurrent=2.314e9, NotesAndLoansPayableCurrent=1.027e9, NotesAndLoansPayable=5.750e9), 2.314e9),
    # within larger maturities that may hold them (Corpay's FY2011)
    (dict(LongTermDebtCurrent=0.420e9, NotesAndLoansPayableCurrent=0.140e9), 0.420e9),
    # beside borrowings (COO's FY2014: $55M beside $102M)
    (dict(ShortTermBorrowings=0.102e9, NotesAndLoansPayableCurrent=0.055e9), 0.102e9),
    # other debt's current part beside the maturities: the same line or a part of it (STZ's, ETN's)
    (dict(LongTermDebtCurrent=0.330e9, OtherLongTermDebtCurrent=0.016e9), 0.330e9),
    # converts within larger maturities (ANET's FY2013)
    (dict(LongTermDebtCurrent=0.099e9, ConvertibleNotesPayableCurrent=0.074e9, ConvertibleNotesPayable=0.074e9),
     0.099e9),
    # converts beside smaller maturities, no total of the converts to make up (UBER's FY2020)
    (dict(LongTermDebtCurrent=0.027e9, ConvertibleNotesPayableCurrent=0.348e9), 0.027e9),
    # ... nor a total they make up
    (dict(LongTermDebtCurrent=0.027e9, ConvertibleNotesPayableCurrent=0.348e9, ConvertibleLongTermNotesPayable=1.0e9,
          ConvertibleNotesPayable=1.5e9), 0.027e9),
    # ... nor beside maturities with leases
    (dict(**{_MATS: 0.030e9}, ConvertibleNotesPayableCurrent=0.542e9, ConvertibleLongTermNotesPayable=1.047e9,
          ConvertibleNotesPayable=1.589e9), 0.030e9),
])
def test_a_line_another_figure_holds_or_may_hold_stays_unread(tagged, read):
    assert _year(_facts(**tagged))["short_term_debt"] == pytest.approx(read)


@pytest.mark.parametrize("tagged", [
    dict(OtherLongTermDebtCurrent=-0.020e9),  # INTU's FY2010, a contra figure
    dict(ConvertibleNotesPayableCurrent=0.0),
    dict(NotesAndLoansPayableCurrent=0.0),
])
def test_a_line_of_nothing_or_below_it_is_not_read(tagged):
    assert _year(_facts(**tagged)).get("short_term_debt") is None


def test_the_current_part_of_a_notes_and_loans_total_is_not_read_as_borrowings():
    # Equinix's 10-Qs: $5M of its $693M of loans due within a year, no maturities tagged beside them
    facts = _facts(NotesAndLoansPayableCurrent=0.005e9, NotesAndLoansPayable=0.693e9, LongTermDebt=15.395e9)
    assert _year(facts).get("short_term_debt") is None


def test_a_line_on_a_balance_sheet_without_current_liabilities_is_not_read():
    # an unclassified balance sheet (a bank's, a REIT's) has no current debt to show
    facts = _facts(LiabilitiesCurrent=None, NotesAndLoansPayableCurrent=0.5e9, OtherLongTermDebtCurrent=0.3e9,
                   LongTermDebtNoncurrent=5.0e9)
    _add(facts, end="2023-12-31", LiabilitiesCurrent=20.0e9)  # another filing date's
    assert _year(facts).get("short_term_debt") is None


def test_a_debt_current_stays_the_filings_figure_beside_a_line():
    # placed beside it, other debt's $0.3B and the $5.0B of noncurrent debt would make up the $5.3B DebtCurrent,
    # which BUG-254 would then set aside as the filer's total debt
    facts = _facts(DebtCurrent=5.3e9, LongTermDebtNoncurrent=5.0e9, OtherLongTermDebtCurrent=0.3e9)
    assert _year(facts)["short_term_debt"] == 5.3e9


def test_a_10qs_column_beside_its_10ks_larger_maturities_is_not_read_as_borrowings():
    # Corpay's 10-Q of 2011 shows the 2010 year end's $12M without the $156M of maturities its FY2010 10-K shows
    facts = _facts(NotesAndLoansPayableCurrent=0.012e9, LongTermDebtCurrent=0.156e9)
    _add(facts, dict(fy=2025, fp="Q1", form="10-Q", filed="2025-05-01"), NotesAndLoansPayableCurrent=0.012e9)
    assert XBRLParser().extract_quarterly_financials(facts)[_END]["short_term_debt"] == pytest.approx(0.156e9)


def test_a_later_filings_maturities_dont_change_an_earlier_10ks_vintage():
    facts = _facts(NotesAndLoansPayableCurrent=0.3e9)
    _add(facts, dict(fy=2025, fp="FY", form="10-K", filed="2026-02-20"), LongTermDebtCurrent=0.5e9)
    assert XBRLParser().extract_annual_vintages(facts)["2024"]["2025-02-20"]["short_term_debt"] == pytest.approx(0.3e9)
