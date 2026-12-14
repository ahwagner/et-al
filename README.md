# et-al

`et-al` tracks Alex Wagner's scholarly outputs (publications, presentations, honors) and produces the reports he now assembles by hand. It is a command line tool, `etal`, over notes in an Obsidian vault kept in git: no server, no database.

## Install

```bash
uv tool install .
```

For development, run `uv sync` and then `uv run etal --help` and `uv run pytest`.

## Vault location

Put `--vault PATH` before the command, as in `etal --vault PATH validate`. If it is omitted, the `ETAL_VAULT` environment variable is used.

```bash
export ETAL_VAULT=~/Obsidian/Wheatley
```

## Commands

- `etal init [--dry-run]`: create `etal.yaml`, any missing configured folders, the two `.base` files, and `People/Alex Wagner.md`; never overwrites. Prints `Nothing to do` when everything exists.
- `etal validate`: parse every note in the configured folders and report problems as `path: field: message`. Prints `OK: N notes` when clean.
- `etal sync scholar [--only NOTE] [--force] [--dry-run]`: fetch the Google Scholar profile and update citation counts and Scholar ids on matching publication notes. From the same page it also reads the profile's summary (citations, h-index, and i10-index, all years and since the year Scholar shows) and appends one row to `Outputs/citation-summary.csv` (`folders.summary` in `etal.yaml`). If the summary cannot be read it warns and syncs the notes anyway. It refuses to run twice in one day unless `--force` is given; a sync that wrote either CSV counts.
- `etal report citations [--output md|csv] [--format FORMATS] [--status STATUSES] [--person NAME] [--as-of] [--to PATH]`: reproduce the Paper Citations sheet, grouped by career stage, with totals. `--format` and `--status` filter publications and reject values the schema does not define; `--person` takes a People note name, bare or as `[[Name]]`; `--output` picks Markdown or CSV; `--as-of` adds the oldest citation date to the Markdown.
- `etal report summary [--output md|csv] [--as-of]`: print the latest row of `citation-summary.csv` and a biosketch line such as `cited more than 8,400 times (Google Scholar h-index: 32)`, with citations rounded down to a hundred below the count. `--as-of` adds the sync date and source to the Markdown; the CSV always carries them.
- `etal report quarter QUARTER [--lookback N] [--stdout] [--dry-run]`: draft the quarterly outputs note for a quarter such as `2026-Q3`. `--lookback` is the months before the quarter to check for unlisted items (default 1).

The tool never runs git. Commits are made by the person or agent running it. After each `etal sync scholar`, commit `Outputs/citation-history.csv` and `Outputs/citation-summary.csv` with the notes the sync rewrote: the two CSV files are the only record of past counts.

## Testing and replay

Two environment variables make runs repeatable.

- `ETAL_TODAY`: an ISO date, such as `2026-10-31`. It fixes "today" for reports and for the once-a-day sync guard.
- `ETAL_SCHOLAR_FIXTURE`: a path to a JSON fixture that replaces the network fetch in `etal sync scholar`. It is either a list of works, `{scholar_id, title, year, citations}`, or an object `{"works": [...], "summary": {...}}` whose optional `summary` holds the integers `citations_all`, `citations_since`, `h_index_all`, `h_index_since`, `i10_all`, `i10_since`, and `since_year`. A fixture without a summary syncs the notes and warns that no summary was recorded. The command then prints `Reading Scholar works from fixture PATH` first, and the `sources` line it writes, like the summary row's `source` column, is `Scholar fixture FILE, DATE` rather than `Google Scholar, DATE`.

A fixture run writes the fixture's counts and Scholar ids into the notes and its summary into `citation-summary.csv`, so never point it at the real vault. The example below copies the test fixture vault to a scratch folder and names that copy with `--vault`, which overrides any `ETAL_VAULT` you have exported:

```bash
cp -R tests/fixtures/vault /tmp/etal-replay
rm "/tmp/etal-replay/Conferences/Unframed Meeting.md" "/tmp/etal-replay/Outputs/Publications/2026 Unresolved import.md"
ETAL_SCHOLAR_FIXTURE=tests/fixtures/scholar/profile-summary.json ETAL_TODAY=2026-10-31 etal --vault /tmp/etal-replay sync scholar
etal --vault /tmp/etal-replay report summary
```

The two removed notes are planted validation failures in the fixture; with them present, every command stops at validation.

## Documents

- [Foundation design spec](docs/superpowers/specs/2026-10-30-et-al-foundation-design.md)
- [Wheatley migration procedure](docs/wheatley-migration.md)
