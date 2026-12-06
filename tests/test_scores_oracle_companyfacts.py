"""The scores oracle's companyfacts spot-check (BUG-196): ``qa/oracle/scores_oracle.py`` reads financials_annual, the
code's own parse, so a tag mapping error was shared by the code and the oracle. ``check_companyfacts`` reads PP&E,
long-term debt and operating income from the SEC's companyfacts in the collector's cache with its own tag lists.
"""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("qa_scores_oracle_cf", ROOT / "qa" / "oracle" / "scores_oracle.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oracle = _load()


def _fact(end, val, form="10-K", start=None, filed="2026-02-20"):
    f = {"end": end, "val": val, "form": form, "filed": filed, "accn": "0000000001-26-000001"}
    if start:
        f["start"] = start
    return f


def _facts(**tags):
    """us-gaap facts {tag: [fact, ...]} in USD."""
    return {"us-gaap": {tag: {"units": {"USD": items}} for tag, items in tags.items()}}


FACTS = _facts(
    PropertyPlantAndEquipmentNet=[_fact("2025-12-31", 5_000), _fact("2024-12-31", 4_500),
                                  _fact("2025-09-30", 4_900, form="10-Q")],
    PropertyPlantAndEquipmentGross=[_fact("2025-12-31", 12_000), _fact("2024-12-31", 11_000)],
    LongTermDebtNoncurrent=[_fact("2025-12-31", 2_000), _fact("2024-12-31", 2_100)],
    OperatingLeaseLiabilityNoncurrent=[_fact("2025-12-31", 300), _fact("2024-12-31", 310)],
    OperatingIncomeLoss=[_fact("2025-12-31", 900, start="2025-01-01"), _fact("2024-12-31", 800, start="2024-01-01"),
                         _fact("2025-12-31", 250, start="2025-10-01")],
    IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=[
        _fact("2025-12-31", 850, start="2025-01-01")],
)


def test_the_readings_are_the_listed_tags_of_annual_reports_for_the_years_end():
    assert oracle.companyfacts_readings(FACTS, "ppe_net", "2025-12-31") == [("PropertyPlantAndEquipmentNet", 5000.0)]
    # A quarter's duration and a 10-Q's instant aren't the year's; gross PP&E isn't a listed tag.
    assert oracle.companyfacts_readings(FACTS, "operating_income", "2025-12-31") == [("OperatingIncomeLoss", 900.0)]
    assert oracle.companyfacts_readings(FACTS, "ppe_net", "2025-09-30") == []
    assert oracle.companyfacts_readings(FACTS, "long_term_debt", "2024-12-31") == [("LongTermDebtNoncurrent", 2100.0)]
    # An IFRS filer's tag reads too.
    ifrs = {"ifrs-full": {"PropertyPlantAndEquipment": {"units": {"USD": [_fact("2025-12-31", 70, form="20-F")]}}}}
    assert oracle.companyfacts_readings(ifrs, "ppe_net", "2025-12-31") == [("PropertyPlantAndEquipment", 70.0)]


def test_a_stored_figure_is_a_match_a_mismatch_a_gap_or_untagged():
    readings = [("PropertyPlantAndEquipmentNet", 5000.0)]
    assert oracle.companyfacts_cell(5000.0, readings) == ("match", "PropertyPlantAndEquipmentNet")
    assert oracle.companyfacts_cell(5024.0, readings)[0] == "match"  # within 0.5%
    assert oracle.companyfacts_cell(5030.0, readings) == ("mismatch", None)
    assert oracle.companyfacts_cell(12000.0, readings) == ("mismatch", None)  # gross for net
    assert oracle.companyfacts_cell(0.0, readings) == ("mismatch", None)  # BUG-189's phantom zero
    assert oracle.companyfacts_cell(None, readings) == ("gap", None)
    assert oracle.companyfacts_cell(None, []) == ("both empty", None)
    assert oracle.companyfacts_cell(7.0, []) == ("untagged", None)
    assert oracle.companyfacts_holders(FACTS, 12000.0, "2025-12-31") == ["PropertyPlantAndEquipmentGross"]


def _data(rows, cik="0000000001", vintages=None):
    """A stand-in for the oracle's Data: one company ACME with *rows* {fy: {field: value}} ending Dec 31."""
    fa = {"ACME": {fy: dict(values) for fy, values in rows.items()}}
    return SimpleNamespace(tickers=["ACME"], fa=fa, cik={"ACME": cik},
                           period_end={("ACME", fy): f"{fy}-12-31" for fy in rows}, vintages=vintages or {})


def _cache(tmp_path, cik, facts):
    (tmp_path / f"companyfacts_CIK{cik}.json").write_text(json.dumps({"cik": int(cik), "facts": facts}),
                                                         encoding="utf-8")
    return str(tmp_path)


GOOD = {2025: {"ppe_net": 5000.0, "long_term_debt": 2000.0, "operating_income": 900.0},
        2024: {"ppe_net": 4500.0, "long_term_debt": 2100.0, "operating_income": 800.0},
        2023: {"ppe_net": 1.0, "long_term_debt": 1.0, "operating_income": 1.0}}  # not FY t or t-1: not read


def test_the_gate_passes_the_figures_as_tagged_and_fails_each_mapping_error(tmp_path, capsys):
    cache = _cache(tmp_path, "0000000001", FACTS)
    failures = []
    oracle.check_companyfacts(_data(GOOD), cache, failures)
    assert failures == []
    assert "agree 6/6" in capsys.readouterr().out
    for field, wrong in (("ppe_net", 12000.0), ("long_term_debt", 2300.0), ("operating_income", 850.0)):
        rows = {fy: dict(v) for fy, v in GOOD.items()}
        rows[2025][field] = wrong
        failures = []
        oracle.check_companyfacts(_data(rows), cache, failures)
        out = capsys.readouterr().out
        assert len(failures) == 1 and "agree 5/6" in out, field
        assert f"ACME FY2025 (2025-12-31) {field}: stored" in out


def test_gaps_and_untagged_figures_are_reported_not_failed(tmp_path, capsys):
    rows = {fy: dict(v) for fy, v in GOOD.items()}
    rows[2025]["ppe_net"] = None  # the store left it empty: BUG-191's tag gap
    facts = json.loads(json.dumps(FACTS))
    del facts["us-gaap"]["LongTermDebtNoncurrent"]  # the debt is tagged with no listed tag
    failures = []
    oracle.check_companyfacts(_data(rows), _cache(tmp_path, "0000000001", facts), failures)
    out = capsys.readouterr().out
    assert failures == [] and "agree 3/3" in out
    assert "stored empty while tagged 1" in out and "stored but no listed tag 2" in out
    assert "ACME FY2025 (2025-12-31) ppe_net: stored N/A; tagged PropertyPlantAndEquipmentNet" in out
    assert "ACME FY2025 (2025-12-31) long_term_debt: stored 2000; no tag holds it" in out


def test_a_second_cik_the_filings_name_is_read_and_a_missing_cache_is_said(tmp_path, capsys):
    # XOM: its holding company's CIK is the company's now, its 10-Ks are filed under the old one.
    _cache(tmp_path, "0000000009", FACTS)
    (tmp_path / "companyfacts_CIK0000000001.json").write_text(json.dumps({"facts": {}}), encoding="utf-8")
    vintages = {("ACME", 2025): [("2026-02-20", "0000000009-26-000001", None, None, None, None)]}
    failures = []
    oracle.check_companyfacts(_data(GOOD, vintages=vintages), str(tmp_path), failures)
    assert failures == [] and "agree 6/6" in capsys.readouterr().out
    failures = []
    oracle.check_companyfacts(_data(GOOD), str(tmp_path / "absent"), failures)
    assert failures == [] and "not run: no companyfacts cache there" in capsys.readouterr().out


# Code review 45 (BUG-425): the code stores Q23's total less the current part its filing tags (APD, KVUE, TRV) and
# BUG-331's DebtAndCapitalLeaseObligations (HST); the gate read neither, so it failed every current parse.
def _filed(end, val, accn):
    return dict(_fact(end, val), accn=accn)


A, B = "0000000001-26-000001", "0000000001-26-000002"
Q23 = _facts(  # KVUE's FY2024: 7.805B with maturities, 0.750B of them current; TRV's own total 9.267B less 0.300B
    LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities=[_filed("2025-12-31", 7_805, A)],
    LongTermDebtCurrent=[_filed("2025-12-31", 750, A), _filed("2025-12-31", 600, B)],
    DebtLongtermAndShorttermCombinedAmount=[_filed("2024-12-31", 9_267, A)],
    DebtCurrent=[_filed("2024-12-31", 300, A)],
    LongTermDebt=[_filed("2023-12-31", 100, A), _filed("2022-12-31", 500, A)],
    LongTermDebtAndCapitalLeaseObligationsCurrent=[_filed("2023-12-31", 150, A), _filed("2022-12-31", 50, A)],
)


def test_a_total_with_current_debt_less_the_part_its_own_filing_tags_is_a_reading():
    readings = oracle.companyfacts_readings(Q23, "long_term_debt", "2025-12-31")
    assert ("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities less LongTermDebtCurrent",
            7055.0) in readings
    assert oracle.companyfacts_cell(7055.0, readings)[0] == "match"
    # Another filing's current part (600, accession B) isn't the total's: 7,805 - 600 is no reading.
    assert all(value != 7205.0 for _, value in readings)
    assert oracle.companyfacts_cell(7205.0, readings) == ("mismatch", None)
    # A filer's own total of all its debt less its current debt (TRV's FY2025: 9.267B - 0.300B).
    readings = oracle.companyfacts_readings(Q23, "long_term_debt", "2024-12-31")
    assert ("DebtLongtermAndShorttermCombinedAmount less DebtCurrent", 8967.0) in readings
    assert oracle.companyfacts_cell(8967.0, readings)[0] == "match"
    assert ("DebtLongtermAndShorttermCombinedAmount", 9267.0) in readings  # the total itself, without a current part
    # A current part larger than the total gives no reading; the total stays one.
    assert oracle.companyfacts_readings(Q23, "long_term_debt", "2023-12-31") == [("LongTermDebt", 100.0)]
    assert oracle.companyfacts_readings(Q23, "long_term_debt", "2022-12-31") == [
        ("LongTermDebt", 500.0), ("LongTermDebt less LongTermDebtAndCapitalLeaseObligationsCurrent", 450.0)]
    # Only long-term debt reads a total less its part.
    assert oracle.companyfacts_readings(Q23, "ppe_net", "2025-12-31") == []


def test_a_total_of_all_debt_and_leases_is_a_reading_of_long_term_debt():
    # HST's FY2024 (BUG-331): DebtAndCapitalLeaseObligations 5.083B beside the facility's LongTermDebt 0.896B.
    facts = _facts(DebtAndCapitalLeaseObligations=[_fact("2024-12-31", 5_083)],
                   LongTermDebt=[_fact("2024-12-31", 896)])
    readings = oracle.companyfacts_readings(facts, "long_term_debt", "2024-12-31")
    assert oracle.companyfacts_cell(5083.0, readings) == ("match", "DebtAndCapitalLeaseObligations")
    assert oracle.companyfacts_cell(896.0, readings) == ("match", "LongTermDebt")


def test_the_gate_passes_q23_and_daclo_figures_and_still_fails_a_mapping_error(tmp_path, capsys):
    facts = json.loads(json.dumps(Q23))
    facts["us-gaap"]["DebtAndCapitalLeaseObligations"] = {"units": {"USD": [_filed("2024-12-31", 9_400, A)]}}
    cache = _cache(tmp_path, "0000000001", facts)
    rows = {2025: {"ppe_net": None, "long_term_debt": 7055.0, "operating_income": None},
            2024: {"ppe_net": None, "long_term_debt": 8967.0, "operating_income": None}}
    failures = []
    oracle.check_companyfacts(_data(rows), cache, failures)
    out = capsys.readouterr().out
    assert failures == [] and "agree 2/2" in out
    # DACLO's own figure, and DACLO less the current debt its filing tags (9.400B - 0.300B), are readings too.
    for stored in (9400.0, 9100.0):
        rows[2024]["long_term_debt"] = stored
        failures = []
        oracle.check_companyfacts(_data(rows), cache, failures)
        assert failures == [], stored
        capsys.readouterr()
    # The total with its current part added back, or less another filing's part, is no reading.
    for stored in (8555.0, 7205.0):
        rows[2024]["long_term_debt"], rows[2025]["long_term_debt"] = 8967.0, stored
        failures = []
        oracle.check_companyfacts(_data(rows), cache, failures)
        out = capsys.readouterr().out
        assert len(failures) == 1 and "agree 1/2" in out, stored
        assert "ACME FY2025 (2025-12-31) long_term_debt: stored" in out
