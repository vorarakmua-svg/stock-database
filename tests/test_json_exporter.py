"""Tests for JSONExporter — merge semantics and history bookkeeping."""

import json
from pathlib import Path

from src.exporters.json_exporter import JSONExporter
from src.models.stock_data import StockData


def test_export_then_merge_adds_history(tmp_path, sample_stock_data):
    exporter = JSONExporter(output_dir=tmp_path)

    first = exporter.export(sample_stock_data)
    assert len(first) == 1

    # Second export of the same ticker merges with the existing file.
    exporter.export(sample_stock_data)

    with open(tmp_path / "TEST.json", encoding="utf-8") as f:
        data = json.load(f)

    assert "collection_history" in data
    assert "first_collected_at" in data
    # The merged file still reloads cleanly into the model (A5).
    assert StockData.from_dict(data).ticker == "TEST"


def test_merge_unions_annual_years(tmp_path):
    exporter = JSONExporter(output_dir=tmp_path)
    existing = {"financials_annual": {"2022": {"Revenue": 1}, "2023": {"Revenue": 2}}}
    new = {"financials_annual": {"2023": {"Revenue": 22}, "2024": {"Revenue": 3}}}

    merged = exporter._merge_data(existing, new)
    fa = merged["financials_annual"]
    assert set(fa.keys()) == {"2022", "2023", "2024"}
    assert fa["2023"]["Revenue"] == 22  # new overwrites same year


def test_merge_transactions_dedup_and_sort(tmp_path):
    exporter = JSONExporter(output_dir=tmp_path)
    existing = [{"accessionNumber": "0001", "filingDate": "2024-01-01", "form": "4"}]
    new = [
        {"accessionNumber": "0002", "filingDate": "2024-02-01", "form": "4"},
        # duplicate of the existing one (same accession number)
        {"accessionNumber": "0001", "filingDate": "2024-01-01", "form": "4"},
    ]

    merged = exporter._merge_transactions(existing, new)
    assert len(merged) == 2  # duplicate collapsed
    # Sorted by filing date descending
    assert merged[0]["filingDate"] == "2024-02-01"


def test_price_history_snapshots_capped_at_10(tmp_path):
    exporter = JSONExporter(output_dir=tmp_path)
    existing = {
        "collected_at": "2024-01-01",
        "price_history": {"cagr": 0.1, "annual_returns": {"2023": 0.2}},
        "price_history_snapshots": [{"cagr": i} for i in range(10)],
    }
    new = {"price_history": {"cagr": 0.3}}
    merged = exporter._merge_data(existing, new)
    assert len(merged["price_history_snapshots"]) == 10


def test_collection_history_capped_at_50(tmp_path):
    exporter = JSONExporter(output_dir=tmp_path)
    existing = {"collection_history": [{"collected_at": str(i)} for i in range(50)]}
    new = {"collected_at": "latest", "data_sources": ["sec_edgar"]}
    merged = exporter._merge_data(existing, new)
    assert len(merged["collection_history"]) == 50
    assert merged["collection_history"][-1]["collected_at"] == "latest"


def test_a_failed_recollection_keeps_the_earlier_sections(tmp_path, sample_stock_data):
    # A re-collection that got nothing used to replace the file's company info, market data,
    # financials and quality report with empty ones. Sections the run didn't get keep the earlier
    # data (and so does the quality report that describes those financials); the run's own
    # diagnostics are the new run's.
    exporter = JSONExporter(output_dir=tmp_path)
    good = sample_stock_data
    good.company_info = {"sector": "Technology", "industry": "Software"}
    good.data_quality = {"score": 100, "findings": []}
    exporter.export([good])
    failed = StockData(ticker="TEST", errors=["Yahoo Finance: HTTP 429 Too Many Requests"])
    failed.data_quality = {"score": 0, "findings": [{"code": "no_financials"}]}
    exporter.export([failed])
    with open(tmp_path / "TEST.json", encoding="utf-8") as f:
        data = json.load(f)
    assert data["company_name"] == "Test Co."
    assert data["company_info"] == {"sector": "Technology", "industry": "Software"}
    assert data["market_data"]["current_price"] == 100.0
    assert set(data["financials_annual"]) == {"2024"}
    assert data["data_quality"]["score"] == 100
    assert data["errors"] == ["Yahoo Finance: HTTP 429 Too Many Requests"]
    assert data["data_sources"] == []


def test_a_failed_dividend_request_keeps_the_earlier_history(tmp_path, sample_stock_data):
    # BUG-118 (code review 11): a run whose dividends' request failed carries the handler's failure, an error alone,
    # as its section, and the merge took that for data: the file's payments became the error until the next good run.
    exporter = JSONExporter(output_dir=tmp_path)
    history = {"dividend_payments": [{"date": "2026-05-15", "amount": 0.5}], "total_payments": 1}
    sample_stock_data.dividend_history = history
    exporter.export(sample_stock_data)
    failed = StockData(ticker="TEST", warnings=["Yahoo Finance: dividend history unavailable (boom)"])
    failed.dividend_history = {"error": "boom"}
    exporter.export(failed)
    with open(tmp_path / "TEST.json", encoding="utf-8") as f:
        data = json.load(f)
    assert data["dividend_history"] == history
    assert data["warnings"] == ["Yahoo Finance: dividend history unavailable (boom)"]


def test_a_complete_run_carries_no_report_an_earlier_run_lacked(tmp_path, sample_stock_data):
    # BUG-251: which report a run's companyfacts lacked is the database's (collection_runs.incomplete). In the file,
    # the merge would keep an earlier run's for a later run that has none, as it keeps a section the run didn't get.
    exporter = JSONExporter(output_dir=tmp_path)
    sample_stock_data.missing_report = {"form": "10-Q", "accession": "0001104659-26-089296", "filed": "2026-07-31"}
    exporter.export(sample_stock_data)
    sample_stock_data.missing_report = None
    exporter.export(sample_stock_data)
    with open(tmp_path / "TEST.json", encoding="utf-8") as f:
        data = json.load(f)
    assert data.get("missing_report") is None



# Lead L16: the per-ticker JSON holds every earlier run, so an export may never silently replace it.

def test_an_unreadable_json_is_kept_aside_not_overwritten(tmp_path, sample_stock_data, caplog):
    exporter = JSONExporter(output_dir=tmp_path)
    (tmp_path / "TEST.json").write_text('{"collection_history": [', encoding="utf-8")  # cut short mid-write

    assert len(exporter.export(sample_stock_data)) == 1

    kept = list(tmp_path.glob("TEST.unreadable-*.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == '{"collection_history": ['
    assert json.loads((tmp_path / "TEST.json").read_text(encoding="utf-8"))["ticker"] == "TEST"
    assert "Kept the existing TEST.json as TEST.unreadable-" in caplog.text


def test_a_json_that_is_not_an_object_is_kept_aside(tmp_path, sample_stock_data):
    exporter = JSONExporter(output_dir=tmp_path)
    (tmp_path / "TEST.json").write_text("[1, 2]", encoding="utf-8")

    exporter.export(sample_stock_data)

    assert [p.read_text(encoding="utf-8") for p in tmp_path.glob("TEST.unreadable-*.json")] == ["[1, 2]"]


def test_two_unreadable_files_in_the_same_second_keep_both(tmp_path, sample_stock_data):
    exporter = JSONExporter(output_dir=tmp_path)
    for text in ("{bad one", "{bad two"):
        (tmp_path / "TEST.json").write_text(text, encoding="utf-8")
        exporter.export(sample_stock_data)

    kept = sorted(p.read_text(encoding="utf-8") for p in tmp_path.glob("TEST.unreadable-*.json"))
    assert kept == ["{bad one", "{bad two"]


def test_a_json_saved_with_a_byte_order_mark_is_merged_not_kept_aside(tmp_path, sample_stock_data):
    # A Windows editor's save adds a BOM; json.load rejects it under 'utf-8', so the history went aside.
    exporter = JSONExporter(output_dir=tmp_path)
    exporter.export(sample_stock_data)
    path = tmp_path / "TEST.json"
    path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")

    exporter.export(sample_stock_data)

    assert list(tmp_path.glob("TEST.unreadable-*.json")) == []
    assert len(json.loads(path.read_text(encoding="utf-8"))["collection_history"]) == 1  # the merge ran


def test_a_record_the_merge_cannot_take_is_kept_aside_and_the_export_goes_on(tmp_path, sample_stock_data, caplog):
    # A section of another shape (hand-edited, or an older version's) made the merge raise on every run, so the
    # ticker's JSON stopped updating with nothing in the run's exit code to show it.
    exporter = JSONExporter(output_dir=tmp_path)
    old = '{"ticker": "TEST", "collection_history": {}}'
    (tmp_path / "TEST.json").write_text(old, encoding="utf-8")

    assert len(exporter.export(sample_stock_data)) == 1

    assert [p.read_text(encoding="utf-8") for p in tmp_path.glob("TEST.unreadable-*.json")] == [old]
    assert json.loads((tmp_path / "TEST.json").read_text(encoding="utf-8"))["ticker"] == "TEST"
    assert "could not merge with it (AttributeError" in caplog.text


def test_each_write_uses_a_temporary_file_of_its_own(tmp_path, sample_stock_data, monkeypatch):
    # A fixed "<file>.tmp" let two writers of one ticker (the CLI and the web app) write into the same file.
    import src.exporters.json_exporter as json_exporter

    names = []
    replace = json_exporter.os.replace

    def recording(src_path, dst_path):
        names.append(Path(src_path).name)
        replace(src_path, dst_path)

    monkeypatch.setattr(json_exporter.os, "replace", recording)
    exporter = JSONExporter(output_dir=tmp_path, merge_mode=False)
    exporter.export(sample_stock_data)
    exporter.export(sample_stock_data)

    assert len(set(names)) == 2 and all(n.startswith("TEST.json.") and n.endswith(".tmp") for n in names)
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_merge_that_fails_leaves_the_earlier_file_as_it_was(tmp_path, sample_stock_data, monkeypatch):
    exporter = JSONExporter(output_dir=tmp_path)
    exporter.export(sample_stock_data)
    before = (tmp_path / "TEST.json").read_text(encoding="utf-8")

    def broken(*args, **kwargs):
        raise RuntimeError("merge bug")

    monkeypatch.setattr(exporter, "_merge_data", broken)
    assert exporter.export(sample_stock_data) == []
    assert (tmp_path / "TEST.json").read_text(encoding="utf-8") == before
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_write_that_fails_leaves_the_earlier_file_whole(tmp_path, sample_stock_data, monkeypatch):
    import src.exporters.json_exporter as json_exporter

    exporter = JSONExporter(output_dir=tmp_path)
    exporter.export(sample_stock_data)
    before = (tmp_path / "TEST.json").read_text(encoding="utf-8")

    def failing_dump(data, f, **kwargs):
        f.write('{"partial": ')
        raise OSError("disk full")

    monkeypatch.setattr(json_exporter.json, "dump", failing_dump)
    assert exporter.export(sample_stock_data) == []
    assert (tmp_path / "TEST.json").read_text(encoding="utf-8") == before
    assert list(tmp_path.glob("*.tmp")) == []
