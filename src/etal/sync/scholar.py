"""Google Scholar citation sync.

Network access lives only in fetch(). parse_summary(), match(), plan(), and only() are pure; apply()
writes through the vault module and does nothing at all when dry_run is set.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from pathlib import Path

from etal.schema import Publication, VaultData
from etal.vault import append_csv_rows, read_csv_rows, write_frontmatter

HISTORY_HEADER = ["as_of", "note", "scholar_id", "citations"]
SUMMARY_HEADER = [
    "as_of", "citations_all", "citations_since", "h_index_all", "h_index_since",
    "i10_all", "i10_since", "since_year", "source",
]
SCHOLAR_SOURCE = "Google Scholar"


def fixture_source(path: Path) -> str:
    """The `sources` label for a run that read works from a fixture file instead of Scholar."""
    return f"Scholar fixture {Path(path).name}"


class FetchError(Exception):
    """The Scholar profile could not be read. Nothing has been written when this is raised."""


@dataclass(frozen=True)
class ScholarWork:
    scholar_id: str
    title: str
    year: int | None
    citations: int


@dataclass(frozen=True)
class CitationSummary:
    """The profile's "Cited by" box: each metric for all years and since since_year."""

    citations_all: int
    citations_since: int
    h_index_all: int
    h_index_since: int
    i10_all: int
    i10_since: int
    since_year: int

    def csv_row(self, as_of: dt.date, source: str) -> list[str]:
        values = [str(getattr(self, f.name)) for f in fields(self)]
        return [as_of.isoformat(), *values, source]


@dataclass(frozen=True)
class Profile:
    """What one fetch returns. summary is None when it could not be read; summary_problem says why."""

    works: list[ScholarWork]
    summary: CitationSummary | None
    summary_problem: str | None = None


class SummaryError(Exception):
    """The citation summary could not be read. The per-work sync goes on without it."""


@dataclass
class MatchResult:
    matched: list[tuple[Publication, ScholarWork]]
    unmatched_works: list[ScholarWork]
    unmatched_pubs: list[Publication]


@dataclass(frozen=True)
class Change:
    pub: Publication
    old: int | None
    new: int
    scholar_id_added: bool


def normalize_title(s: str) -> str:
    decomposed = unicodedata.normalize("NFKD", s)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", " ", stripped.casefold()).strip()


_SUMMARY_ROWS = {"citations": "citations", "h-index": "h_index", "i10-index": "i10"}


def parse_summary(html: str) -> CitationSummary:
    """Read the "Cited by" table (id gsc_rsb_st) from a profile page fetched with hl=en.

    Rows are found by label, not position. Raises SummaryError if the table is absent or not the
    expected three rows of All and Since <year> counts.
    """
    from bs4 import BeautifulSoup  # imported here, like scholarly, so --help and most tests never load it

    table = BeautifulSoup(html, "html.parser").find("table", id="gsc_rsb_st")
    if table is None:
        raise SummaryError("no citation summary table on the profile page")
    heads = [th.get_text(" ", strip=True) for th in table.find_all("th")]
    since = re.fullmatch(r"Since (\d{4})", heads[2]) if len(heads) == 3 and heads[1] == "All" else None
    if since is None:
        raise SummaryError(f"citation summary columns are {heads!r}, not ['', 'All', 'Since <year>']")
    values: dict[str, int] = {}
    for tr in table.find_all("tr"):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if not cells:
            continue
        key = _SUMMARY_ROWS.get(cells[0].casefold())
        if key is None:
            continue
        numbers = [re.sub(r"[\s,]", "", cell) for cell in cells[1:]]
        if len(numbers) != 2 or not all(n.isascii() and n.isdigit() for n in numbers):
            raise SummaryError(f"citation summary row {cells[0]!r} has {cells[1:]!r}, not two counts")
        values[f"{key}_all"], values[f"{key}_since"] = int(numbers[0]), int(numbers[1])
    missing = [label for label, key in _SUMMARY_ROWS.items() if f"{key}_all" not in values]
    if missing:
        raise SummaryError(f"citation summary table has no {', '.join(missing)} row")
    return CitationSummary(
        citations_all=values["citations_all"],
        citations_since=values["citations_since"],
        h_index_all=values["h_index_all"],
        h_index_since=values["h_index_since"],
        i10_all=values["i10_all"],
        i10_since=values["i10_since"],
        since_year=int(since.group(1)),
    )


@contextmanager
def _keep_profile_page(pages: list[str]) -> Iterator[None]:
    """Record the profile page scholarly's fill() already downloaded, so no request is added.

    fill() fetches the profile page once and hands its soup to each section parser; scholarly keeps no
    other reference to it. Wrapping the publications parser for the length of the call is the one hook.
    If a scholarly release drops that method, nothing is wrapped, no page is recorded, and the sync
    goes on without a summary.
    """
    from scholarly.author_parser import AuthorParser

    original = getattr(AuthorParser, "_fill_publications", None)
    if original is None:
        yield
        return

    def fill_publications(self, soup, *args, **kwargs):
        if not pages:
            pages.append(str(soup))
        return original(self, soup, *args, **kwargs)

    AuthorParser._fill_publications = fill_publications
    try:
        yield
    finally:
        AuthorParser._fill_publications = original


def fetch(profile_id: str) -> Profile:
    """Read the works and the citation summary from the profile, in scholarly's usual requests.

    A summary that cannot be read does not stop the sync: Profile.summary is None and
    summary_problem says why. Any failure to read the works raises FetchError.
    """
    pages: list[str] = []
    try:
        from scholarly import scholarly  # imported here so tests and --help never load it

        author = scholarly.search_author_id(profile_id)
        with _keep_profile_page(pages):
            author = scholarly.fill(author, sections=["publications"])
        works = []
        for entry in author.get("publications", []):
            bib = entry.get("bib", {})
            year = bib.get("pub_year")
            works.append(ScholarWork(
                scholar_id=str(entry["author_pub_id"]),
                title=str(bib["title"]),
                year=int(year) if year not in (None, "") else None,
                citations=int(entry.get("num_citations") or 0),
            ))
    except Exception as exc:
        raise FetchError(str(exc)) from exc
    if not pages:
        return Profile(works, None, "the profile page was not captured")
    try:
        return Profile(works, parse_summary(pages[0]))
    except SummaryError as exc:
        return Profile(works, None, str(exc))


def _works(items: object, where: str) -> list[ScholarWork]:
    if not isinstance(items, list):
        raise FetchError(f"{where}: expected a list of works")
    return [
        ScholarWork(
            scholar_id=str(item["scholar_id"]),
            title=str(item["title"]),
            year=item.get("year"),
            citations=int(item["citations"]),
        )
        for item in items
    ]


def _summary(raw: object, where: str) -> CitationSummary:
    if not isinstance(raw, dict):
        raise FetchError(f"{where}: expected an object")
    values: dict[str, int] = {}
    for f in fields(CitationSummary):
        value = raw.get(f.name)
        if not isinstance(value, int) or isinstance(value, bool):
            raise FetchError(f"{where}.{f.name}: expected an integer, got {value!r}")
        values[f.name] = value
    return CitationSummary(**values)


def profile_from_json(path: Path) -> Profile:
    """Read a fixture: a list of works, or {"works": [...], "summary": {...}} with summary optional."""
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return Profile(_works(raw, str(path)), None, "the fixture has no summary")
    if not isinstance(raw, dict) or "works" not in raw:
        raise FetchError(f"{path}: expected a list of works or an object with works and an optional summary")
    works = _works(raw["works"], f"{path}: works")
    if raw.get("summary") is None:
        return Profile(works, None, "the fixture has no summary")
    return Profile(works, _summary(raw["summary"], f"{path}: summary"))


def works_from_json(path: Path) -> list[ScholarWork]:
    return profile_from_json(path).works


def match(works: list[ScholarWork], publications: list[Publication]) -> MatchResult:
    """Pair works with notes by scholar_id, then by normalized title. Each side matches at most once.

    A title shared by several unclaimed notes, or by several unclaimed works, is ambiguous and is left
    unmatched on both sides rather than guessed: a stored scholar_id would lock a wrong guess in.
    """
    pairs: dict[int, tuple[Publication, ScholarWork]] = {}
    free_works = list(works)

    by_id: dict[str, Publication] = {}
    for pub in publications:
        if pub.scholar_id and pub.scholar_id not in by_id:
            by_id[pub.scholar_id] = pub
    claimed: set[int] = set()
    rest: list[ScholarWork] = []
    for work in free_works:
        pub = by_id.get(work.scholar_id)
        if pub is not None and id(pub) not in claimed:
            claimed.add(id(pub))
            pairs[id(pub)] = (pub, work)
        else:
            rest.append(work)

    by_title: dict[str, list[Publication]] = {}
    for pub in publications:
        if id(pub) not in claimed and pub.title:
            by_title.setdefault(normalize_title(pub.title), []).append(pub)
    works_per_title: dict[str, int] = {}
    for work in rest:
        key = normalize_title(work.title)
        works_per_title[key] = works_per_title.get(key, 0) + 1
    unmatched_works: list[ScholarWork] = []
    for work in rest:
        key = normalize_title(work.title)
        candidates = [p for p in by_title.get(key, []) if id(p) not in claimed]
        if len(candidates) == 1 and works_per_title[key] == 1:
            claimed.add(id(candidates[0]))
            pairs[id(candidates[0])] = (candidates[0], work)
        else:
            unmatched_works.append(work)

    matched = sorted(pairs.values(), key=lambda pair: pair[0].note.name)
    unmatched_pubs = [p for p in publications if id(p) not in pairs]
    return MatchResult(matched, unmatched_works, unmatched_pubs)


def only(result: MatchResult, note_name: str) -> MatchResult:
    """Narrow a result to one note. Works with no note at all stay listed."""
    return MatchResult(
        [pair for pair in result.matched if pair[0].note.name == note_name],
        result.unmatched_works,
        [pub for pub in result.unmatched_pubs if pub.note.name == note_name],
    )


def plan(result: MatchResult, as_of: dt.date) -> list[Change]:
    changes = []
    for pub, work in result.matched:
        if pub.citations != work.citations or not pub.scholar_id:
            changes.append(Change(pub, pub.citations, work.citations, not pub.scholar_id))
    return changes


def files_written(
    data: VaultData, result: MatchResult, summary: CitationSummary | None = None
) -> list[Path]:
    """Every file apply() writes for this result and summary, in the order it writes them.

    Every matched note is rewritten, changed count or not, because citations_as_of moves.
    """
    paths = [pub.note.path for pub, _ in result.matched]
    if paths:
        paths.append(data.config.history_path)
    if summary is not None:
        paths.append(data.config.summary_path)
    return paths


def apply(
    data: VaultData,
    result: MatchResult,
    as_of: dt.date,
    dry_run: bool,
    source: str = SCHOLAR_SOURCE,
    summary: CitationSummary | None = None,
) -> list[Change]:
    """Write the result into the notes and the history, and append the summary row if there is one.

    `source` labels the notes' `sources` entry and the summary row's source column.
    """
    changes = plan(result, as_of)
    if dry_run:
        return changes
    entry = f"{source}, {as_of.isoformat()}"
    rows = []
    for pub, work in result.matched:
        updates: dict[str, object] = {"citations": work.citations, "citations_as_of": as_of}
        if not pub.scholar_id:
            updates["scholar_id"] = work.scholar_id
        sources = pub.note.frontmatter.get("sources")
        if isinstance(sources, list) and len(sources) > 0:
            # Append in place: the frontmatter holds this same object (a ruamel CommentedSeq, which is
            # a list), so its comments, quoting, value types, and flow or block style survive the write.
            if not str(sources[-1]).startswith(source):
                sources.append(entry)
        else:
            # Absent, blank, or []: validation guarantees a non-empty value is a list.
            updates["sources"] = [entry]
        write_frontmatter(pub.note, updates)
        rows.append([as_of.isoformat(), pub.note.name, pub.scholar_id or work.scholar_id, str(work.citations)])
    if rows:
        append_csv_rows(data.config.history_path, HISTORY_HEADER, rows)
    if summary is not None:
        append_csv_rows(data.config.summary_path, SUMMARY_HEADER, [summary.csv_row(as_of, source)])
    return changes


def last_sync_date(*paths: Path) -> dt.date | None:
    """The latest as_of in any of these CSV files (the history and the summary), or None."""
    dates = []
    for path in paths:
        for row in read_csv_rows(path):
            try:
                dates.append(dt.date.fromisoformat(row["as_of"]))
            except (KeyError, TypeError, ValueError):
                continue
    return max(dates) if dates else None
