# polars2-check

Finds Python code that breaks on [Polars 2](https://docs.pola.rs/releases/upgrade/2/), and code that keeps running but gives a different result.

Polars 2 removes a long list of deprecated names, and those fail with a clear error. The harder part is what changes without one: `explode()` drops empty lists, `pl.datetime()` names its column differently, a lazy left join no longer keeps row order. This tool reads your source and points at both.

```sh
pip install git+https://github.com/jesusborobia3/polars2-check
polars2check etl.py
```

```
etl.py:3:7: error [removed-argument] argument streaming= was removed; use engine="streaming"
etl.py:4:1: silent [explode-empty] empty lists now explode to zero rows instead of one null row; pass empty_as_null=True to keep them
1 files: 1 break on Polars 2, 1 can change results silently.
```

It reads `.py` files and notebooks, never runs your code, and has no dependencies. You do not need Polars 2 installed.

## Options

- `--all` also shows "maybe" findings: the type could not be worked out, or it depends on your data.
- `--fail-on error|silent|never` sets when the exit code is 1. The default is `error`. "Maybe" findings never count.
- `--format text|json|github`
- `# polars2: ignore` on a line hides its findings; `# polars2: ignore[explode-empty]` hides one rule.

Code that already supports both versions (`try`/`except AttributeError`, or an `if` on the version) is not reported as an error.

## GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: jesusborobia3/polars2-check@v0
  with:
    paths: src
```

## How the rules are checked

Each rule has a small example in [`tests/cases.py`](tests/cases.py). CI runs every one on the latest Polars 1 and Polars 2 and fails if the old version does not work, or if the new one does not raise or differ as the rule says. The only rule without one is `env-var`, taken from the guide.

## What it cannot see

Some changes depend on column types or on the data, so a source scan misses them. Read these sections of the guide:

- casts between strings, dates, categoricals, lists and structs
- `is_in()` between different types, and `Int64` with `UInt64` arithmetic (now `Int128`)
- `Map` and extension columns read from Arrow or Parquet
- decimals and `%` in SQL queries
- multi-file CSV scans, which now infer the schema from the first 10 files

It follows types inside one file only. If a function takes a frame, annotate it (`df: pl.DataFrame`) and its findings stop being "maybe".

## License

MIT. Written by an AI agent and checked against both versions of Polars as described above.
