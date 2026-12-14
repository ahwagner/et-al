# tests/test_scholar_summary.py: the profile's citation summary, from parsing through the report.
import datetime as dt
from pathlib import Path

import pytest
from click.testing import CliRunner

from etal.cli import main
from etal.config import DEFAULT_CONFIG_TEXT, load_config
from etal.init_vault import run as init_run
from etal.reports.summary import biosketch_line, latest
from etal.sync.scholar import (
    SUMMARY_HEADER, CitationSummary, FetchError, Profile, SummaryError, apply, files_written,
    match, parse_summary, profile_from_json, works_from_json,
)
from etal.vault import read_csv_rows

SCHOLAR = Path(__file__).parent / "fixtures" / "scholar"
PAGE = SCHOLAR / "profile-page.html"          # trimmed from the real profile page, 2026-12-14
LIST_FIX = SCHOLAR / "profile.json"           # the original list-of-works format
SUMMARY_FIX = SCHOLAR / "profile-summary.json"  # the object format, with a summary
GOLDEN = Path(__file__).parent / "golden"

REAL = CitationSummary(8401, 6901, 32, 31, 44, 42, 2021)


def fixed(vault_path):
    (vault_path / "Conferences" / "Unframed Meeting.md").unlink()
    (vault_path / "Outputs" / "Publications" / "2026 Unresolved import.md").unlink()
    return vault_path


def run(vault_path, *args, env=None):
    return CliRunner().invoke(main, ["--vault", str(vault_path), *args], env=env or {})


# --- parsing -------------------------------------------------------------------------------------

def test_parse_summary_reads_the_saved_profile_page():
    assert parse_summary(PAGE.read_text(encoding="utf-8")) == REAL


def test_parse_summary_finds_rows_by_label_and_strips_separators():
    html = PAGE.read_text(encoding="utf-8")
    start, end = html.index("<tbody><tr>"), html.index("</tbody></table>\n</div>")
    rows = html[start + len("<tbody>"):end].split("</tr>")[:3]
    reordered = html[:start] + "<tbody>" + rows[2] + "</tr>" + rows[0] + "</tr>" + rows[1] + "</tr>" + html[end:]
    reordered = reordered.replace(">8401<", ">8,401<").replace(">6901<", "> 6 901 <")
    assert parse_summary(reordered) == REAL


def test_parse_summary_without_the_table():
    html = PAGE.read_text(encoding="utf-8").replace('id="gsc_rsb_st"', 'id="something_else"')
    with pytest.raises(SummaryError, match="no citation summary table"):
        parse_summary(html)


def test_parse_summary_rejects_unexpected_columns_and_rows():
    html = PAGE.read_text(encoding="utf-8")
    with pytest.raises(SummaryError, match="columns"):
        parse_summary(html.replace(">Since 2021<", ">Recent<"))
    with pytest.raises(SummaryError, match="no i10-index row"):
        parse_summary(html.replace(">i10-index<", ">i20-index<"))
    with pytest.raises(SummaryError, match="h-index"):
        parse_summary(html.replace(">32<", ">n/a<"))


# --- fetch, without the network ------------------------------------------------------------------

@pytest.fixture
def served(monkeypatch):
    """Serve a page for every scholarly request, recording each URL asked for."""
    from scholarly._navigator import Navigator

    state = {"html": PAGE.read_text(encoding="utf-8"), "urls": []}

    def get_page(self, url, premium=False):
        state["urls"].append(url)
        return state["html"]

    monkeypatch.setattr(Navigator, "_get_page", get_page)
    return state


def test_fetch_reads_the_summary_from_the_page_it_already_requests(served):
    from scholarly.author_parser import AuthorParser
    from etal.sync.scholar import fetch

    before = AuthorParser._fill_publications
    profile = fetch("cwG4QRAAAAAJ")
    assert profile.summary == REAL and profile.summary_problem is None
    assert [w.citations for w in profile.works] == [1185, 991]
    # The same two profile-page requests the per-work sync made before the summary existed.
    assert len(served["urls"]) == 2
    assert all("user=cwG4QRAAAAAJ" in url and "cstart" not in url for url in served["urls"])
    assert AuthorParser._fill_publications is before


def test_fetch_without_the_table_keeps_the_works(served):
    from etal.sync.scholar import fetch

    served["html"] = served["html"].replace('id="gsc_rsb_st"', 'id="gone"')
    profile = fetch("cwG4QRAAAAAJ")
    assert profile.summary is None and "no citation summary table" in profile.summary_problem
    assert len(profile.works) == 2 and len(served["urls"]) == 2


def test_fetch_survives_a_scholarly_without_the_hook(served, monkeypatch):
    from scholarly.author_parser import AuthorParser
    from etal.sync.scholar import _keep_profile_page

    monkeypatch.delattr(AuthorParser, "_fill_publications")
    pages = []
    with _keep_profile_page(pages):
        pass
    assert pages == [] and not hasattr(AuthorParser, "_fill_publications")


# --- the fixture format --------------------------------------------------------------------------

def test_list_fixture_still_loads_without_a_summary():
    profile = profile_from_json(LIST_FIX)
    assert len(profile.works) == 8 and profile.summary is None
    assert works_from_json(LIST_FIX) == profile.works


def test_object_fixture_carries_a_summary():
    profile = profile_from_json(SUMMARY_FIX)
    assert profile.summary == REAL
    assert profile.works == works_from_json(LIST_FIX)


def test_object_fixture_summary_is_optional(tmp_path):
    path = tmp_path / "f.json"
    path.write_text('{"works": [{"scholar_id": "a:1", "title": "T", "year": 2020, "citations": 3}]}')
    profile = profile_from_json(path)
    assert profile.summary is None and len(profile.works) == 1


@pytest.mark.parametrize("text,message", [
    ('{"summary": {}}', "works"),
    ('{"works": [], "summary": {"citations_all": 1}}', "summary.citations_since"),
    ('{"works": [], "summary": {"citations_all": "8401", "citations_since": 1, "h_index_all": 1, '
     '"h_index_since": 1, "i10_all": 1, "i10_since": 1, "since_year": 2021}}', "summary.citations_all"),
    ('"nope"', "expected a list of works"),
])
def test_malformed_object_fixture_is_a_fetch_error(tmp_path, text, message):
    path = tmp_path / "f.json"
    path.write_text(text)
    with pytest.raises(FetchError, match=message):
        profile_from_json(path)


# --- writing the CSV -----------------------------------------------------------------------------

def test_apply_appends_one_summary_row_per_sync(data):
    path = data.config.summary_path
    assert path == data.config.root / "Outputs" / "citation-summary.csv"
    result = match(works_from_json(LIST_FIX), data.publications)
    apply(data, result, dt.date(2026, 12, 14), dry_run=False, summary=REAL)
    apply(data, result, dt.date(2026, 12, 15), dry_run=False, source="Scholar fixture x.json", summary=REAL)
    lines = path.read_text().splitlines()
    assert lines[0] == ",".join(SUMMARY_HEADER)
    assert lines[1:] == [
        "2026-12-14,8401,6901,32,31,44,42,2021,Google Scholar",
        "2026-12-15,8401,6901,32,31,44,42,2021,Scholar fixture x.json",
    ]


def test_apply_writes_no_summary_on_dry_run_or_without_one(data):
    result = match(works_from_json(LIST_FIX), data.publications)
    apply(data, result, dt.date(2026, 12, 14), dry_run=True, summary=REAL)
    assert not data.config.summary_path.exists()
    apply(data, result, dt.date(2026, 12, 14), dry_run=False)
    assert not data.config.summary_path.exists() and data.config.history_path.exists()


def test_files_written_lists_the_summary_last(data):
    result = match(works_from_json(LIST_FIX), data.publications)
    assert files_written(data, result, REAL)[-2:] == [data.config.history_path, data.config.summary_path]
    assert data.config.summary_path not in files_written(data, result)
    empty = match([], data.publications)
    assert files_written(data, empty, REAL) == [data.config.summary_path]


# --- config and init -----------------------------------------------------------------------------

def test_summary_path_is_configurable(tmp_path):
    (tmp_path / "etal.yaml").write_text(DEFAULT_CONFIG_TEXT)
    assert load_config(tmp_path).summary_path == tmp_path / "Outputs" / "citation-summary.csv"
    (tmp_path / "etal.yaml").write_text(DEFAULT_CONFIG_TEXT.replace(
        "summary: Outputs/citation-summary.csv", "summary: Metrics/scholar.csv"))
    assert load_config(tmp_path).summary_path == tmp_path / "Metrics" / "scholar.csv"


def test_init_does_not_make_a_folder_of_the_summary_path(tmp_path):
    names = {p.relative_to(tmp_path).as_posix() for p in init_run(tmp_path, dry_run=False)}
    assert "Outputs/citation-summary.csv" not in names
    assert not (tmp_path / "Outputs" / "citation-summary.csv").exists()


# --- the sync command ----------------------------------------------------------------------------

def test_cli_sync_records_the_summary(vault_path):
    fixed(vault_path)
    env = {"ETAL_SCHOLAR_FIXTURE": str(SUMMARY_FIX), "ETAL_TODAY": "2026-12-14"}
    r = run(vault_path, "sync", "scholar", "--dry-run", env=env)
    assert r.exit_code == 0, r.output
    lines = r.output.splitlines()
    assert lines[lines.index("6 updated, 0 refreshed") - 1] == "Would write Outputs/citation-summary.csv"
    assert "Warning" not in r.output
    assert not (vault_path / "Outputs" / "citation-summary.csv").exists()
    r = run(vault_path, "sync", "scholar", env=env)
    assert r.exit_code == 0, r.output
    assert "Wrote Outputs/citation-summary.csv" in r.output.splitlines()
    rows = read_csv_rows(vault_path / "Outputs" / "citation-summary.csv")
    assert rows == [{
        "as_of": "2026-12-14", "citations_all": "8401", "citations_since": "6901", "h_index_all": "32",
        "h_index_since": "31", "i10_all": "44", "i10_since": "42", "since_year": "2021",
        "source": "Scholar fixture profile-summary.json",
    }]
    r = run(vault_path, "sync", "scholar", env=env)
    assert r.exit_code == 2 and "already synced today" in r.output
    r = run(vault_path, "sync", "scholar", "--force", env=env)
    assert r.exit_code == 0 and len(read_csv_rows(vault_path / "Outputs" / "citation-summary.csv")) == 2


def test_cli_sync_warns_and_continues_without_a_summary(vault_path, monkeypatch):
    fixed(vault_path)
    import etal.sync.scholar as s
    monkeypatch.setattr(s, "fetch", lambda profile_id: Profile(
        works_from_json(LIST_FIX), None, "no citation summary table on the profile page"))
    r = run(vault_path, "sync", "scholar", env={"ETAL_TODAY": "2026-12-14"})
    assert r.exit_code == 0, r.output
    assert "Warning: citation summary not recorded: no citation summary table on the profile page" in r.output
    assert "6 updated, 0 refreshed" in r.output and "citation-summary.csv" not in r.output
    assert not (vault_path / "Outputs" / "citation-summary.csv").exists()
    assert (vault_path / "Outputs" / "citation-history.csv").exists()


def test_cli_list_fixture_warns_that_it_has_no_summary(vault_path):
    fixed(vault_path)
    r = run(vault_path, "sync", "scholar", env={"ETAL_SCHOLAR_FIXTURE": str(LIST_FIX), "ETAL_TODAY": "2026-12-14"})
    assert r.exit_code == 0, r.output
    assert "Warning: citation summary not recorded: the fixture has no summary" in r.output
    assert not (vault_path / "Outputs" / "citation-summary.csv").exists()


def test_guard_counts_a_sync_that_wrote_only_the_summary(vault_path, tmp_path):
    fixed(vault_path)
    path = tmp_path / "summary-only.json"
    path.write_text(SUMMARY_FIX.read_text().replace('"works": [', '"works": [], "unused": ['))
    env = {"ETAL_SCHOLAR_FIXTURE": str(path), "ETAL_TODAY": "2026-12-14"}
    r = run(vault_path, "sync", "scholar", env=env)
    assert r.exit_code == 0 and "0 updated" in r.output
    assert not (vault_path / "Outputs" / "citation-history.csv").exists()
    r = run(vault_path, "sync", "scholar", env=env)
    assert r.exit_code == 2 and "already synced today" in r.output


# --- the report ----------------------------------------------------------------------------------

@pytest.mark.parametrize("citations,expected", [
    (8401, "cited more than 8,400 times (Google Scholar h-index: 32)"),
    (8499, "cited more than 8,400 times (Google Scholar h-index: 32)"),
    (8400, "cited more than 8,300 times (Google Scholar h-index: 32)"),
    (101, "cited more than 100 times (Google Scholar h-index: 32)"),
    (100, "cited 100 times (Google Scholar h-index: 32)"),
    (1, "cited 1 time (Google Scholar h-index: 32)"),
])
def test_biosketch_line_rounds_down(citations, expected):
    assert biosketch_line(CitationSummary(citations, 0, 32, 0, 0, 0, 2021)) == expected


def write_summary(vault_path, *rows):
    path = vault_path / "Outputs" / "citation-summary.csv"
    path.write_text(",".join(SUMMARY_HEADER) + "\n" + "".join(row + "\n" for row in rows))
    return path


def test_latest_takes_the_newest_date_then_the_last_row(vault_path):
    path = write_summary(
        vault_path,
        "2026-12-14,8401,6901,32,31,44,42,2021,Google Scholar",
        "2026-12-01,8350,6850,32,31,44,42,2021,Google Scholar",
        "2026-12-14,8402,6902,32,31,44,42,2021,Google Scholar",
    )
    row = latest(path)
    assert row.as_of == dt.date(2026, 12, 14) and row.summary.citations_all == 8402
    assert latest(vault_path / "Outputs" / "missing.csv") is None


def test_report_golden_outputs(vault_path):
    fixed(vault_path)
    env = {"ETAL_SCHOLAR_FIXTURE": str(SUMMARY_FIX), "ETAL_TODAY": "2026-12-14"}
    assert run(vault_path, "sync", "scholar", env=env).exit_code == 0
    for args, name in [((), "summary.md"), (("--as-of",), "summary-as-of.md"), (("--output", "csv"), "summary.csv")]:
        r = run(vault_path, "report", "summary", *args)
        assert r.exit_code == 0, r.output
        assert r.output == (GOLDEN / name).read_text(), name


def test_report_without_a_summary_says_how_to_get_one(vault_path):
    fixed(vault_path)
    r = run(vault_path, "report", "summary")
    assert r.exit_code == 1
    assert "Outputs/citation-summary.csv: no citation summary yet; run `etal sync scholar`" in r.output


def test_report_names_a_malformed_row(vault_path):
    fixed(vault_path)
    write_summary(vault_path, "2026-12-14,8401,6901,32,31,44,42,2021,Google Scholar", "2026-12-15,lots,6901,32,31,44,42,2021,x")
    r = run(vault_path, "report", "summary")
    assert r.exit_code == 1 and "citation-summary.csv line 3: citations_all" in r.output
