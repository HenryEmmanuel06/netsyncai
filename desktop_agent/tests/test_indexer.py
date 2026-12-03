from indexing.indexer import (
    index_folder,
    list_folder_children,
    live_search_files,
    register_folder,
    search_files,
)


def _indexed(conn, tree):
    fid = register_folder(conn, tree, label="proj")
    stats = index_folder(conn, fid)
    return fid, stats


def test_indexes_files_and_ignores_defaults(conn, sample_tree):
    fid, stats = _indexed(conn, sample_tree)
    assert stats.added == 5  # main.py, Navbar.tsx, proposal.docx, report.pdf, README.md

    names = {r["name"] for r in conn.execute(
        "SELECT name FROM files WHERE folder_id=? AND deleted=0", (fid,)
    )}
    assert "index.js" not in names       # node_modules ignored
    assert "BUILD_ID" not in names       # .next ignored
    assert "HEAD" not in names           # .git ignored
    assert ".env" not in names           # secrets never indexed


def test_search_by_name(conn, sample_tree):
    _indexed(conn, sample_tree)
    hits = search_files(conn, "proposal")
    assert len(hits) == 1
    assert hits[0]["name"] == "proposal.docx"
    assert hits[0]["file_id"]            # stable id present


def test_search_prefix_and_ext(conn, sample_tree):
    _indexed(conn, sample_tree)
    assert {h["name"] for h in search_files(conn, "repo")} == {"report.pdf"}
    pdfs = search_files(conn, "", ext="pdf")
    assert {p["name"] for p in pdfs} == {"report.pdf"}


def test_search_special_chars_dont_crash(conn, sample_tree):
    _indexed(conn, sample_tree)
    # FTS5 syntax characters in user input must not raise
    assert search_files(conn, 'NEAR/1 " OR *') == []


def test_stale_fts_index_rebuilt_on_connect(conn, data_dir, sample_tree):
    """DBs indexed before files_fts existed have rows search can never see —
    connect() must detect the drift and rebuild."""
    _indexed(conn, sample_tree)
    assert search_files(conn, "proposal")

    # simulate a pre-FTS database: content rows without index rows
    conn.execute("INSERT INTO files_fts(files_fts) VALUES('delete-all')")
    conn.commit()
    # (search_files still finds it through its name-substring tier, so
    # check the drifted FTS index itself)
    fts_hits = "SELECT count(*) FROM files_fts WHERE files_fts MATCH '\"proposal\"*'"
    assert conn.execute(fts_hits).fetchone()[0] == 0

    from database.db import connect

    conn2 = connect(data_dir)
    try:
        hits = search_files(conn2, "proposal")
        assert {h["name"] for h in hits} == {"proposal.docx"}
    finally:
        conn2.close()


def test_reindex_detects_modify_and_delete(conn, sample_tree):
    fid, _ = _indexed(conn, sample_tree)
    (sample_tree / "README.md").write_text("# changed and much longer")
    (sample_tree / "docs" / "report.pdf").unlink()

    stats = index_folder(conn, fid)
    assert stats.updated == 1
    assert stats.deleted == 1
    assert search_files(conn, "report") == []


def test_stable_file_id_on_content_change(conn, sample_tree):
    fid, _ = _indexed(conn, sample_tree)
    before = search_files(conn, "Navbar")[0]["file_id"]
    (sample_tree / "src" / "Navbar.tsx").write_text("export default () => null")
    index_folder(conn, fid)
    assert search_files(conn, "Navbar")[0]["file_id"] == before


def test_revisions_recorded(conn, sample_tree):
    fid, _ = _indexed(conn, sample_tree)
    revs = conn.execute("SELECT COUNT(*) c FROM file_revisions").fetchone()["c"]
    assert revs == 5
    (sample_tree / "README.md").write_text("v2")
    index_folder(conn, fid)
    assert conn.execute("SELECT COUNT(*) c FROM file_revisions").fetchone()["c"] == 6


def test_list_children(conn, sample_tree):
    fid, _ = _indexed(conn, sample_tree)
    top = list_folder_children(conn, fid)
    names = {c["name"] for c in top}
    assert {"src", "docs"} <= names                      # dirs surfaced
    assert "README.md" in names
    src = list_folder_children(conn, fid, prefix="src")
    assert {c["name"] for c in src} == {"main.py", "Navbar.tsx"}


def test_search_single_letter_and_substring_ranking(conn, tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    for n in ("Amazon_invoice.pdf", "program_notes.txt", "my amp.png",
              "zebra.md", "a.txt", "Banana.docx"):
        (root / n).write_text("x")
    _indexed(conn, root)

    # one letter: names starting with it come first (shortest first)
    names = [h["name"] for h in search_files(conn, "a")]
    assert names[:2] == ["a.txt", "Amazon_invoice.pdf"]
    assert "Banana.docx" in names            # contains "a" � still suggested

    # "am": starts-with, then word-prefix, then anywhere-in-the-name
    names = [h["name"] for h in search_files(conn, "am")]
    assert names[0] == "Amazon_invoice.pdf"
    assert names.index("my amp.png") < names.index("program_notes.txt")
    assert "program_notes.txt" in names
    assert "zebra.md" not in names


def test_live_search_finds_file_added_after_indexing(conn, sample_tree):
    """A file dropped into a shared folder after indexing must still be
    findable — the live scan covers the gap to the next reindex pass."""
    _indexed(conn, sample_tree)
    assert search_files(conn, "csc") == []
    (sample_tree / "docs" / "CSC_398_SIWES.pdf").write_bytes(b"%PDF fresh")

    hits = live_search_files(conn, "csc")
    assert [h["name"] for h in hits] == ["CSC_398_SIWES.pdf"]
    assert hits[0]["file_id"] is None            # not indexed yet
    assert hits[0]["path"].endswith("CSC_398_SIWES.pdf")


def test_live_search_ignores_default_dirs(conn, sample_tree):
    _indexed(conn, sample_tree)
    (sample_tree / "node_modules" / "junk" / "csc_thing.js").write_text("x")
    assert live_search_files(conn, "csc") == []


def test_live_search_ext_filter(conn, sample_tree):
    _indexed(conn, sample_tree)
    (sample_tree / "csc_notes.md").write_text("x")
    (sample_tree / "docs" / "CSC_398_SIWES.pdf").write_bytes(b"%PDF")
    assert {h["name"] for h in live_search_files(conn, "csc", ext="pdf")} \
        == {"CSC_398_SIWES.pdf"}


def test_search_like_wildcards_are_literal(conn, tmp_path):
    root = tmp_path / "w"
    root.mkdir()
    (root / "100%_done.txt").write_text("x")
    (root / "plain.txt").write_text("x")
    _indexed(conn, root)
    assert [h["name"] for h in search_files(conn, "%")] == ["100%_done.txt"]
    assert [h["name"] for h in search_files(conn, "_")] == ["100%_done.txt"]
