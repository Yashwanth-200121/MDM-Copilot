"""SOP library: layout-agnostic parser, metadata fallbacks, connectors and version ordering (no services needed)."""
from __future__ import annotations

import pytest

from app.rag.ingest.chunker import build_rows
from app.rag.ingest.parse_generic import parse_generic
from app.sources import connectors as conns
from app.sources.index import vkey
from app.sources.pipeline import JobError, _meta


def test_markdown_sections_lists_and_tables(tmp_path):
    f = tmp_path / "Checklist.md"
    f.write_text("# Bank Change Checklist\n\n## When\nUse it for every change.\n\n## Checks\n- cheque\n- penny drop\n\n"
                 "## Owners\n| Step | Role |\n|---|---|\n| 1 | Buyer |\n| 2 | Finance |\n\n## After\nDone.\n", encoding="utf-8")
    p = parse_generic(f)
    assert p.meta["title"] == "Bank Change Checklist"
    assert [s.title for s in p.sections] == ["When", "Checks", "Owners", "After"]
    t = p.tables["3-1"]
    assert t.section == "3" and t.header == ["Step", "Role"] and t.rows == [["1", "Buyer"], ["2", "Finance"]]
    assert p.sections[1].blocks[0].items == ["cheque", "penny drop"]
    p.meta.update(doc_id="WI-X-1", version="1.0")
    rows = build_rows(p, file_name=f.name, file_sha256="x")
    assert any(c["kind"] != "prose" and "Finance" in c["content"] for c in rows.chunks)


def test_html_page(tmp_path):
    f = tmp_path / "page.html"
    f.write_text("<html><head><title>Blocking</title><script>x()</script></head><body><h1>Blocking</h1><p>Block after "
                 "24 months.</p><h2>Unblock</h2><p>Procurement Head only.</p><table><tr><th>Reason</th><th>Action</th></tr>"
                 "<tr><td>Fraud</td><td>Block all</td></tr></table></body></html>", encoding="utf-8")
    p = parse_generic(f)
    assert p.meta["title"] == "Blocking"
    assert [s.title for s in p.sections] == ["Blocking", "Unblock"]
    assert p.tables["2-1"].rows == [["Fraud", "Block all"]]
    assert "x()" not in str(p.sections)


def test_docx_headings_and_table(tmp_path):
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_heading("Customer Creation", 0)
    d.add_heading("Approvals", 1)
    d.add_paragraph("Sales HOD approves first.")
    d.add_heading("Documents", 1)
    t = d.add_table(rows=2, cols=2)
    for c, v in zip(t.rows[0].cells + t.rows[1].cells, ["Document", "Export", "IEC", "Mandatory"]):
        c.text = v
    f = tmp_path / "c.docx"
    d.save(f)
    p = parse_generic(f)
    assert p.meta["title"] == "Customer Creation"
    assert [s.title for s in p.sections] == ["Approvals", "Documents"]
    assert p.tables["2-1"].rows == [["IEC", "Mandatory"]]


def test_empty_document_is_refused(tmp_path):
    f = tmp_path / "empty.txt"
    f.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_generic(f)


class _P:
    def __init__(self, meta):
        self.meta = meta


def test_meta_overrides_and_file_name_fallbacks():
    m = _meta(_P({"title": "From file"}), {}, "SOP-MDM-016_v1.2.pdf")
    assert (m["doc_id"], m["version"], m["title"], m["status"], m["audience"]) == ("SOP-MDM-016", "1.2", "From file", "effective", "all")
    m = _meta(_P({"doc_id": "SOP-MDM-002", "version": "4.3"}), {"version": "4.4", "audience": "mdm_team"}, "x.pdf")
    assert (m["doc_id"], m["version"], m["audience"]) == ("SOP-MDM-002", "4.4", "mdm_team")
    m = _meta(_P({}), {}, "Material Standard.docx")
    assert (m["doc_id"], m["version"]) == ("MATERIAL-STANDARD", "1.0")
    with pytest.raises(JobError):
        _meta(_P({}), {"version": "draft"}, "x.pdf")


def test_version_ordering_is_numeric():
    assert vkey("10.0") > vkey("9.2") > vkey("3.1") > vkey("3.0")


def test_connectors_built_in_and_declared(monkeypatch):
    from app.config import get_settings
    ids = {c.id: c for c in conns.configured()}
    assert ids["upload"].can_sync is False
    folder = ids["sop-folder"]
    assert folder.problem() is None
    assert {i.file_name for i in folder.list_items()} >= {"SOP-MDM-005_v3.1.pdf", "SOP-MDM-011_v1.4.docx"}
    monkeypatch.setattr(get_settings(), "source_connectors",
                        '[{"id": "sp", "kind": "sharepoint", "name": "SP", "config": {"tenant_id": "t"}}]')
    sp = conns.get("sp")
    assert sp.proposed and "client_id" in sp.problem()
    monkeypatch.setattr(get_settings(), "source_connectors", '[{"id": "x", "kind": "ftp"}]')
    with pytest.raises(ValueError):
        conns.configured()


def test_folder_connector_stays_inside_its_folder(tmp_path):
    (tmp_path / "a.md").write_bytes(b"# A\ntext")
    c = conns.FolderConnector("f", "F", {"path": str(tmp_path)})
    [item] = c.list_items()
    assert c.fetch(item) == b"# A\ntext"
    with pytest.raises(PermissionError):
        c.fetch(conns.Item("../secret.txt", "secret.txt", "x"))


# ---------------------------------------------------------------- other masters get no vendor rule cards
@pytest.mark.parametrize("q,master", [
    ("Who approves a new customer creation and which documents are needed for an export customer?", "customer"),
    ("How do I create a new material code?", "material"),
    ("what is the material master naming rule", "material"),
    ("Who approves a GL account creation?", "GL account"),
    ("Which documents are needed to create a cost center?", "cost / profit centre"),
])
def test_other_master_questions_drop_vendor_rules(q, master):
    from app.rag.answer import _kg
    from app.rag.synonyms import analyse
    info = analyse(q)
    assert info.other_master == master
    assert (info.change_types, info.vendor_types, info.states) == ([], [], [])
    assert "vendor" not in info.expanded
    assert _kg(info, q) == {}            # no approval chain / document checklist / state card


@pytest.mark.parametrize("q,ct,vt", [
    ("Who approves a new vendor creation above 50 lakh?", ["CREATE"], []),
    ("What documents does a raw material supplier need?", [], ["DOM_GOODS"]),
    ("Customer is also our vendor: bank change documents?", ["BANK_CHANGE"], []),
    ("Which documents are needed for a bank details change?", ["BANK_CHANGE"], []),
])
def test_vendor_questions_keep_vendor_rules(q, ct, vt):
    from app.rag.synonyms import analyse
    info = analyse(q)
    assert info.other_master is None and info.change_types == ct and info.vendor_types == vt
