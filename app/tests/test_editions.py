"""Edition registry and import-validation tests (no real manual import)."""
import json
import sqlite3

import pytest

from fim_search import editions


def make_package(tmp_path, title="Fault Isolation", identifier="D633A103-TEST", issue="90",
                 issued="2026-02-15T08:00:00Z", customer="TEST", pdfs=12, fm=True, volume=None):
    folder = tmp_path / f"{identifier}_PDF"
    folder.mkdir()
    ld = {"@type": "PdfTechPub", "identifier": identifier, "customizedFor": customer,
          "issueLevel": issue, "issued": issued, "title": title, "applicabilityLabel": "737-800",
          "applicableAirplaneRange": ["YQ296-YQ296"]}
    if volume:
        ld["volumeTitle"] = volume
    (folder / "index.html").write_text(
        f'<html><script type="application/ld+json">{json.dumps(ld)}</script></html>', encoding="utf-8")
    for i in range(pdfs):
        (folder / f"21___{i:03d}.PDF").write_bytes(b"%PDF-1.4 fake")
    if fm:
        (folder / "FM___090.PDF").write_bytes(b"%PDF-1.4 fake")
    return folder


def test_inspect_reads_metadata(tmp_path):
    folder = make_package(tmp_path)
    meta = editions.inspect_folder(str(folder))
    assert meta["identifier"] == "D633A103-TEST"
    assert meta["customized_for"] == "TEST"
    assert meta["issue_level"] == "90"
    assert meta["key"] == "D633A103-TEST@90"


def test_inspect_rejects_unsupported_manual(tmp_path):
    folder = make_package(tmp_path, title="Illustrated Parts Catalog")
    with pytest.raises(ValueError, match="只支持导入"):
        editions.inspect_folder(str(folder))


def test_inspect_rejects_amm_sds_volume(tmp_path):
    """The SDS volume of the AMM is not the procedures volume and must be rejected."""
    folder = make_package(tmp_path, title="Aircraft Maintenance Manual", volume="System Description Section")
    with pytest.raises(ValueError, match="只支持导入"):
        editions.inspect_folder(str(folder))


def test_inspect_accepts_amm_procedures(tmp_path):
    folder = make_package(tmp_path, title="Aircraft Maintenance Manual", volume="Aircraft Maintenance Manual")
    meta = editions.inspect_folder(str(folder))
    assert meta["manual_type"] == "amm"


def test_inspect_rejects_missing_folder():
    with pytest.raises(ValueError, match="文件夹不存在"):
        editions.inspect_folder("/nonexistent/path/xyz")


def test_inspect_rejects_incomplete_package(tmp_path):
    folder = make_package(tmp_path, pdfs=2, fm=False)
    with pytest.raises(ValueError, match="不完整|FM"):
        editions.inspect_folder(str(folder))


def test_inspect_rejects_missing_index(tmp_path):
    folder = tmp_path / "bare"
    folder.mkdir()
    with pytest.raises(ValueError, match="index.html"):
        editions.inspect_folder(str(folder))


def test_generic_effectivity_operator():
    """Applicability must work for any customer code, not just JOY."""
    from fim_search.search import applicability
    for op in ("JOY", "XX", "CZ1"):
        assert applicability([f"{op} ALL"], "001") == "applicable"
        assert applicability([f"{op} 001, 004-005"], "004") == "applicable"
        assert applicability([f"{op} 001, 004-005"], "002") == "not_applicable"
        assert applicability([f"{op} 005-999 POST SB 21-1234"], "007") == "conditional"


def test_active_edition_bootstrapped():
    ed = editions.active_edition()
    assert ed is not None and ed["status"] == "ready"
    db = sqlite3.connect(editions.db_path(ed["key"]))
    assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] > 2000
    db.close()
