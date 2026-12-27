# polars2-check

Finds Python code that breaks on [Polars 2](https://docs.pola.rs/releases/upgrade/2/), and code that keeps running but gives a different result.

Polars 2 removes a long list of deprecated names, and those fail with a clear error. The harder part is what changes without one: `explode()` drops empty lists, `pl.datetime()` names its column differently, a lazy left join may not keep row order. This tool reads your source and points at both.

```sh
pip install git+https://github.com/jesusborobia3/polars2-check
polars2check etl.py
```

```
etl.py:3:7: error [removed-argument] argument streaming= was removed; use engine="streaming"
etl.py:4:1: silent [explode-empty] empty lists now explode to zero rows instead of one null row; pass empty_as_null=True to keep them
1 files: 1 break on Polars 2, 1 can change results silently.
```

It reads `.py` files, notebooks, Markdown (`.md`) and Quarto (`.qmd`), never runs your code, and has no dependencies. You do not need Polars 2 installed.

In Markdown and Quarto it reads the fenced Python blocks (`python`, `py`, `{python}`). Blocks in a document share names, so one `import polars as pl` covers the ones after it; a document that never imports Polars gives no findings. A block that does not parse is reported, if it mentions Polars, and the rest are still read.

## Options

- `--exclude PATTERN` skips files and folders that match, relative to the scanned folder: `vendored` (at any depth), `'old/*.py'`. Repeat it for more patterns. A file passed explicitly is always scanned.
- `--all` also shows "maybe" findings: the type could not be worked out, or it depends on your data.
- `--fail-on error|silent|never` sets when the exit code is 1. The default is `error`. "Maybe" findings never count.
- `--format text|json|github`
- `# polars2: ignore` on a line hides its findings; `# polars2: ignore[explode-empty]` hides one rule.

Code that already supports both versions (`try`/`except AttributeError`, or an `if` on the version) is not reported as an error.

## pre-commit

Add this hook to `.pre-commit-config.yaml` to check staged Python files and
notebooks. For reproducible installs, replace `main` with a commit SHA that
includes the hook.

```yaml
repos:
  - repo: https://github.com/jesusborobia3/polars2-check
    rev: main
    hooks:
      - id: polars2check
```

Run `pre-commit install` once. To check existing files, run
`pre-commit run polars2check --all-files`.

## GitHub Action

```yaml
- uses: actions/checkout@v5
- uses: jesusborobia3/polars2-check@v0
  with:
    paths: src
    exclude: vendored old/*.py   # optional
```

## How the rules are checked

Each rule has a small example in [`tests/cases.py`](tests/cases.py). CI runs every one on the latest Polars 1 and Polars 2 and fails if the old version does not work, or if the new one does not raise or differ as the rule says. The only rule without one is `env-var`, taken from the guide.

CI also compares the public API of both versions ([`tests/api_diff.py`](tests/api_diff.py)), because the guide does not list every removal. `pl.count()` without a column is one it leaves out.

## Published packages that fail on Polars 2

On 19 December 2026 I scanned 343 packages on PyPI that depend on Polars, then installed the ones with errors and ran the flagged code. These eleven work on Polars 1.44.2, fail on 2.2.0, and their dependencies let pip install Polars 2:

| Package | What fails |
|---|---|
| ibis-framework 12.0.0 | flattening arrays on the Polars backend (already fixed on `main`) |
| functime 1.0.0 | `acf()` and `ljung_box_test()` |
| featurewiz-polars 0.3.0 | the `target` and `woe` encoders |
| datar-polars 0.0.3 | `paste()` with `collapse` |
| polars-sgt 0.3.0 | `sgt_transform_df()` with groups |
| pyquery-polars 4.1.2 | unpivot |
| tidypolars-extra 0.2.0 | `to_pandas()` with Enum columns |
| polars-mas 0.5.0 | the analysis of each pair |
| polars-sas 5.107.1 | sending a `LazyFrame` to SAS |
| async-db-polars 0.1.8 | `import async_db_polars.db` |
| django-polars 0.2.0 | `import django_polars.io` |

If you depend on one of them, pin `polars<2` until it is fixed. functime was found in an earlier, smaller scan. featurewiz-polars was run with `scikit-learn<1.6`, because newer versions break it on Polars 1 too. If you maintain one of these and have released a fix, open an issue and I will update the table.

## Fixing the code

This tool only reports. [polars-upgrade](https://github.com/MarcoGorelli/polars-upgrade) rewrites old names in place, and is worth running first on code from before Polars 1.0. Its last release is from June 2024, so it does not know the removals announced later: it changes 11 of the 93 examples here that raise on Polars 2.

## What it cannot see

Some changes depend on column types or on the data, so a source scan misses them. Read these sections of the guide:

- casts between strings, dates, categoricals, lists and structs
- `is_in()` between different types, and `Int64` with `UInt64` arithmetic (now `Int128`)
- `Map` and extension columns read from Arrow or Parquet
- decimals and `%` in SQL queries
- multi-file CSV scans, which now infer the schema from the first 10 files

Row order is easy to miss in your own tests too. I ran the same lazy left join of 200,000 rows five times on Polars 2.2.0: it kept its order every time with one thread, lost it once with two, and lost it four times with four. Pass `maintain_order="left"` if you rely on it.

It follows types inside one file only. If a function takes a frame, annotate it (`df: pl.DataFrame`) and its findings stop being "maybe".

## License

MIT. Written by an AI agent and checked against both versions of Polars as described above.
