"""Borrowings that hold the maturities where the filing says so in figures BUG-159's and BUG-267's rules didn't read
(BUG-412, a residual of BUG-259(a)): Applied Materials' FY2024 10-K, whose current liabilities are its payables with
accruals, its contract liabilities and its $799M of short-term debt to the dollar in both columns, so the $700M of
maturities beside it are inside it; PepsiCo's FY2010 10-K (payables with accruals, income taxes and its borrowings);
GE HealthCare's FY2025, whose LongTermDebt is its noncurrent figure and its $508M of borrowings, beside $502M of
maturities; Yum's 10-Q for 2016-09-03, whose $48M of borrowings are its $55M of maturities less their $7M of issuance
costs. Each was read as borrowings plus maturities. The same identity shows Atmos Energy's FY2018 lines apart
(BUG-413), which the 1% margin read as one."""

from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_K24 = dict(fy=2024, fp="FY", form="10-K", filed="2024-12-13")
_K25 = dict(fy=2025, fp="FY", form="10-K", filed="2025-12-12")
_END, _PRIOR = "2024-10-27", "2023-10-29"
_APA = "AccountsPayableAndAccruedLiabilitiesCurrent"
_CONTRACT = "ContractWithCustomerLiabilityCurrent"


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=40.0e9, Assets=40.0e9).items():
        if val is not None:
            facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                usd(val, None, end, **filing))
    return facts


def _amat(prior=True, filing=_K24, **more):
    # Applied Materials' FY2024 10-K: FY2024's column, and FY2023's
    tagged = dict(LiabilitiesCurrent=8.468e9, AccountsPayableCurrent=1.570e9, ShortTermBorrowings=0.799e9,
                  LongTermDebtCurrent=0.700e9, LongTermDebtNoncurrent=5.460e9, **{_APA: 4.820e9, _CONTRACT: 2.849e9})
    tagged.update(more)
    facts = _add({"facts": {"us-gaap": {}}}, filing, **tagged)
    if prior:
        _add(facts, filing, end=_PRIOR, LiabilitiesCurrent=7.372e9, ShortTermBorrowings=0.100e9,
             LongTermDebtCurrent=0.0, LongTermDebtNoncurrent=5.461e9, **{_APA: 4.0e9, _CONTRACT: 3.272e9})
    return facts


def _std(facts, fy="2024"):
    return XBRLParser().extract_annual_financials(facts)[fy].get("short_term_debt")


def test_amats_current_liabilities_add_up_with_the_borrowings_alone():
    assert _std(_amat()) == 0.799e9


def test_the_quarter_and_the_vintage_read_them_alone_too():
    facts = _amat()
    assert XBRLParser().extract_quarterly_financials(facts)[_END].get("short_term_debt") == 0.799e9
    assert XBRLParser().extract_annual_vintages(facts)["2024"]["2024-12-13"].get("short_term_debt") == 0.799e9


def test_one_column_alone_tells_nothing():
    assert _std(_amat(prior=False)) == 1.499e9


def test_a_column_that_doesnt_add_up_tells_nothing():
    facts = _amat(prior=False)
    _add(facts, _K24, end=_PRIOR, LiabilitiesCurrent=7.5e9, ShortTermBorrowings=0.100e9, LongTermDebtCurrent=0.0,
         **{_APA: 4.0e9, _CONTRACT: 3.272e9})
    assert _std(facts) == 1.499e9


def test_a_line_one_column_doesnt_tag_tells_nothing():
    facts = _amat(prior=False)
    _add(facts, _K24, end=_PRIOR, LiabilitiesCurrent=7.372e9, ShortTermBorrowings=0.100e9, LongTermDebtCurrent=0.0,
         **{_APA: 7.272e9})
    assert _std(facts) == 1.499e9


def test_a_dollar_off_tells_nothing():
    assert _std(_amat(LiabilitiesCurrent=8.468e9 + 1)) == 1.499e9


def test_lines_that_add_up_with_both_read_both():
    # the current liabilities hold the borrowings and the maturities beside those lines: apart
    assert _std(_amat(LiabilitiesCurrent=9.168e9)) == 1.499e9


def test_two_sets_of_lines_that_disagree_tell_nothing():
    # with the contract liabilities the borrowings hold the maturities; with the other current liabilities, apart
    facts = _amat(OtherLiabilitiesCurrent=2.149e9)
    facts["facts"]["us-gaap"]["OtherLiabilitiesCurrent"]["units"]["USD"].append(usd(3.272e9, None, _PRIOR, **_K24))
    assert _std(facts) == 1.499e9


def test_peps_fy2010_vintage_reads_its_borrowings_alone():
    # PEP's FY2010 10-K: $15.892B = $10.923B + $71M of income taxes + $4.898B; FY2009's $8.756B the same way. Its
    # FY2011 10-K tags the $4.898B as DebtCurrent
    k10, k11 = dict(fy=2010, fp="FY", form="10-K", filed="2011-02-22"), dict(fy=2011, fp="FY", form="10-K",
                                                                            filed="2012-02-22")
    facts = _add({"facts": {"us-gaap": {}}}, k10, end="2010-12-25", LiabilitiesCurrent=15.892e9,
                 AccountsPayableCurrent=3.865e9, AccruedIncomeTaxesCurrent=0.071e9, ShortTermBorrowings=4.898e9,
                 LongTermDebtCurrent=0.113e9, LongTermDebtNoncurrent=19.999e9, LongTermDebt=20.112e9,
                 **{_APA: 10.923e9})
    _add(facts, k10, end="2009-12-26", LiabilitiesCurrent=8.756e9, AccountsPayableCurrent=2.881e9,
         AccruedIncomeTaxesCurrent=0.165e9, ShortTermBorrowings=0.464e9, LongTermDebtCurrent=0.102e9,
         LongTermDebtNoncurrent=7.400e9, **{_APA: 8.127e9})
    _add(facts, k11, end="2010-12-25", DebtCurrent=4.898e9, LongTermDebtNoncurrent=19.999e9)
    views = XBRLParser().extract_annual_vintages(facts)
    assert views["2010"]["2011-02-22"].get("short_term_debt") == 4.898e9
    assert views["2009"]["2011-02-22"].get("short_term_debt") == 0.464e9


def _gehc(**more):
    # GE HealthCare's FY2025 10-K: its LongTermDebt is its noncurrent figure and the $508M of borrowings
    k25 = dict(fy=2025, fp="FY", form="10-K", filed="2026-02-04")
    tagged = dict(LiabilitiesCurrent=9.105e9, AccountsPayableCurrent=3.250e9, ShortTermBorrowings=0.508e9,
                  LongTermDebtCurrent=0.502e9, LongTermDebtNoncurrent=9.495e9, LongTermDebt=10.003e9)
    tagged.update(more)
    return _add({"facts": {"us-gaap": {}}}, k25, end="2025-12-31", **tagged)


def test_gehcs_long_term_debt_holds_the_borrowings_as_its_current_part():
    assert _std(_gehc(), "2025") == 0.508e9


def test_a_long_term_debt_of_the_noncurrent_figure_and_the_maturities_tells_nothing():
    # VZ's shape: the borrowings a line apart, the maturities the long-term debt's current part
    assert _std(_gehc(ShortTermBorrowings=0.9e9, LongTermDebt=9.997e9), "2025") == 1.402e9


def test_a_long_term_debt_nearer_both_lines_tells_nothing():
    # a long-term debt that holds the borrowings too, beside maturities of a rounding's size
    assert _std(_gehc(ShortTermBorrowings=0.9e9, LongTermDebtCurrent=0.004e9, LongTermDebt=10.399e9),
                "2025") == 0.904e9


def test_a_long_term_debt_off_by_more_than_the_rounding_tells_nothing():
    assert _std(_gehc(LongTermDebt=10.009e9), "2025") == 1.010e9


def test_a_long_term_debt_nearer_the_maturities_tells_nothing():
    # borrowings $3M short of the maturities, within the rounding of the long-term debt: the maturities are its part
    assert _std(_gehc(ShortTermBorrowings=0.499e9, LongTermDebt=9.997e9), "2025") == 1.001e9


def _yum(**more):
    # Yum's borrowings are its maturities less their current issuance costs ($48M = $55M - $7M)
    k16 = dict(fy=2016, fp="FY", form="10-K", filed="2017-02-15")
    tagged = dict(ShortTermBorrowings=0.048e9, LongTermDebtCurrent=0.055e9, DeferredFinanceCostsCurrentNet=0.007e9,
                  LongTermDebtAndCapitalLeaseObligations=9.119e9)
    tagged.update(more)
    return _add({"facts": {"us-gaap": {}}}, k16, end="2016-12-31", **tagged)


def test_yums_borrowings_are_its_maturities_less_their_issuance_costs():
    assert _std(_yum(), "2016") == 0.048e9


def test_issuance_costs_that_dont_make_up_the_difference_tell_nothing():
    assert _std(_yum(DeferredFinanceCostsCurrentNet=0.006e9), "2016") == 0.103e9


def test_no_issuance_costs_tell_nothing():
    assert _std(_yum(DeferredFinanceCostsCurrentNet=0.0), "2016") == 0.103e9


# Lines apart: Atmos Energy's FY2018 10-K (BUG-413), within BUG-159's 1% margin of each other
_K18 = dict(fy=2018, fp="FY", form="10-K", filed="2018-11-13")


def _ato(prior_current=1013.443e6, **more):
    # Atmos Energy's FY2018 10-K: FY2018's column, and FY2017's
    tagged = dict(LiabilitiesCurrent=1915.131e6, OtherLiabilitiesCurrent=547.068e6, ShortTermBorrowings=575.780e6,
                  LongTermDebtCurrent=575.0e6, LongTermDebtNoncurrent=2493.665e6, **{_APA: 217.283e6})
    tagged.update(more)
    facts = _add({"facts": {"us-gaap": {}}}, _K18, end="2018-09-30", **tagged)
    return _add(facts, _K18, end="2017-09-30", LiabilitiesCurrent=prior_current, OtherLiabilitiesCurrent=332.648e6,
                ShortTermBorrowings=447.745e6, LongTermDebtCurrent=0.0, LongTermDebtNoncurrent=3067.045e6,
                **{_APA: 233.050e6})


def test_atos_current_liabilities_add_up_with_both_lines():
    assert _std(_ato(), "2018") == 1150.78e6


def test_the_quarter_and_the_vintage_read_both_too():
    facts = _ato()
    assert XBRLParser().extract_quarterly_financials(facts)["2018-09-30"].get("short_term_debt") == 1150.78e6
    assert XBRLParser().extract_annual_vintages(facts)["2018"]["2018-11-13"].get("short_term_debt") == 1150.78e6


def test_a_column_that_doesnt_add_up_leaves_the_margin_to_decide():
    assert _std(_ato(prior_current=1013.0e6), "2018") == 575.780e6


def test_lines_that_add_up_with_the_borrowings_alone_hold_the_maturities():
    assert _std(_ato(LiabilitiesCurrent=1340.131e6), "2018") == 575.780e6


def test_borrowings_of_nothing_are_no_current_part():
    # OKE's 10-Q for 2014-06-30: a rounded $7.2B of long-term debt, $3M above its noncurrent figure, beside $0 of
    # borrowings and $10.65M of maturities
    facts = _gehc(ShortTermBorrowings=0.0, LongTermDebtCurrent=0.01065e9, LongTermDebtNoncurrent=7.196988e9,
                  LongTermDebt=7.2e9)
    assert _std(facts, "2025") == 0.01065e9
