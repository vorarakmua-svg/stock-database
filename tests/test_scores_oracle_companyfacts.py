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
