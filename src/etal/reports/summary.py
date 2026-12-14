"""The citation summary report: the latest Google Scholar profile metrics and a biosketch line."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, fields
from pathlib import Path

from etal.render import csv_text, markdown_table
from etal.sync.scholar import SUMMARY_HEADER, CitationSummary
from etal.vault import read_csv_rows

__all__ = ["SummaryRow", "latest", "biosketch_line", "render_markdown", "render_csv"]


@dataclass(frozen=True)
class SummaryRow:
    as_of: dt.date
    summary: CitationSummary
    source: str


def _parse(row: dict[str, str | None], where: str) -> SummaryRow:
    try:
        as_of = dt.date.fromisoformat(row.get("as_of") or "")
    except ValueError:
        raise ValueError(f"{where}: as_of: expected an ISO date, got {row.get('as_of')!r}") from None
    values: dict[str, int] = {}
    for f in fields(CitationSummary):
        raw = (row.get(f.name) or "").strip()
        if not (raw.isascii() and raw.isdigit()):
            raise ValueError(f"{where}: {f.name}: expected a whole number, got {row.get(f.name)!r}")
        values[f.name] = int(raw)
    return SummaryRow(as_of, CitationSummary(**values), (row.get("source") or "").strip())


def latest(path: Path) -> SummaryRow | None:
    """The row with the latest as_of; of rows sharing that date, the last appended. None if no rows.

    Raises ValueError, naming the line, for any row that does not parse.
    """
    best: SummaryRow | None = None
    for line, row in enumerate(read_csv_rows(path), start=2):  # line 1 is the header
        parsed = _parse(row, f"{path.name} line {line}")
        if best is None or parsed.as_of >= best.as_of:
            best = parsed
    return best


def biosketch_line(summary: CitationSummary) -> str:
    """For example "cited more than 8,400 times (Google Scholar h-index: 32)".

    Citations are rounded down to a hundred that is strictly less than the count, so the claim
    "more than" stays true when the count is itself a round hundred (8,400 becomes "more than 8,300").
    """
    n = summary.citations_all
    if n > 100:
        cited = f"cited more than {(n - 1) // 100 * 100:,} times"
    else:
        cited = f"cited {n:,} time" + ("" if n == 1 else "s")
    return f"{cited} (Google Scholar h-index: {summary.h_index_all})"


def render_markdown(row: SummaryRow, as_of: bool = False) -> str:
    s = row.summary
    table = markdown_table(
        ["Metric", "All", f"Since {s.since_year}"],
        [
            ["Citations", f"{s.citations_all:,}", f"{s.citations_since:,}"],
            ["h-index", str(s.h_index_all), str(s.h_index_since)],
            ["i10-index", str(s.i10_all), str(s.i10_since)],
        ],
    )
    parts = ["# Citation summary\n\n", table, f"\nBiosketch: {biosketch_line(s)}\n"]
    if as_of:
        parts.append(f"\nAs of {row.as_of.isoformat()}, from {row.source or 'an unrecorded source'}.\n")
    return "".join(parts)


def render_csv(row: SummaryRow) -> str:
    return csv_text([*SUMMARY_HEADER, "biosketch"], [[*row.summary.csv_row(row.as_of, row.source), biosketch_line(row.summary)]])
