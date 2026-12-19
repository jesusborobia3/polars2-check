"""Rules from the official guide: https://docs.pola.rs/releases/upgrade/2/

`error`  = the code raises on Polars 2.
`silent` = the code still runs, but the result can be different.
Every rule id has a runnable example in tests/cases.py, executed on Polars 1
and on Polars 2.
"""
from __future__ import annotations

GUIDE = "https://docs.pola.rs/releases/upgrade/2/"

# id: (level, message)
RULES: dict[str, tuple[str, str]] = {
    "removed-method": ("error", "{name}() was removed; use {use}"),
    "removed-function": ("error", "pl.{name} was removed; use {use}"),
    "removed-module": ("error", "{name} was removed; use {use}"),
    "removed-argument": ("error", "argument {name}= was removed; use {use}"),
    "groupby-count": ("error", "group_by(...).count() was removed; use .len() (the column is called \"len\")"),
    "count-no-args": ("error", "pl.count() needs a column now; use pl.len() to count rows (the column is called \"len\")"),
    "join-outer": ("error", "how=\"{name}\" was removed; use {use}"),
    "to-struct-fields": ("error", "list.to_struct() now needs the field names as a list: to_struct([\"a\", \"b\"])"),
    "hash-seeds": ("error", "hash() takes a single seed now"),
    "search-sorted-list": ("error", "search_sorted() no longer takes a Python list; wrap it in pl.Series(...)"),
    "keyword-only": ("error", "{name}() only takes {use} as a keyword argument now"),
    "categorical-ordering": ("error", "pl.Categorical(ordering=...) was removed; order is always lexical"),
    "bytesio-seek": ("error", "the buffer is read from its current position now; call {name}.seek(0) before reading it"),
    "categorical-pool": ("silent", "pl.Categorical(\"{name}\") no longer sets the ordering; it creates a category pool with that name"),
    "explode-empty": ("silent", "empty lists now explode to zero rows instead of one null row; pass empty_as_null=True to keep them"),
    "lazy-order": ("silent", "collect() uses the streaming engine now, so {name}() does not keep row order; {use}"),
    "concat-horizontal": ("error", "how=\"horizontal\" raises if the heights differ instead of padding with null; use how=\"horizontal_extend\" to pad"),
    "output-name": ("silent", "pl.{name}() is now named after its first argument, not \"{name}\"; add .alias(\"{name}\") to keep the name"),
    "csv-no-header": ("silent", "columns of a file without header are now column_0, column_1, ... instead of starting at column_1"),
    "csv-column-order": ("silent", "read_csv(columns=[...]) now returns the columns in the order you ask for, not in file order"),
    "csv-schema-order": ("silent", "schema= is now matched to the header by name, not by position"),
    "selector-col": ("silent", "a selector {name} pl.col(...) is now an element-wise operation, not a column selection; use cs.by_name(...)"),
    "env-var": ("silent", "{name} is ignored now; use {use}"),
}

# Method name -> (receiver kinds, replacement, distinctive).
# Receiver kinds: frame, df, lf, expr, series, or a namespace such as "str".
# distinctive: the name is rare outside Polars, so an unknown receiver still counts.
REMOVED_METHODS: dict[str, list[tuple[tuple[str, ...], str, bool]]] = {
    "melt": [(("df", "lf"), "unpivot(on=..., index=...)", False)],
    "with_row_count": [(("df", "lf"), "with_row_index() (the default name is \"index\", not \"row_nr\")", True)],
    "approx_n_unique": [(("df", "lf"), "select(pl.all().approx_n_unique())", False)],
    "fetch": [(("lf",), "head(n).collect()", False)],
    "profile": [(("lf",), "nothing: there is no replacement for the streaming engine", False)],
    "with_context": [(("lf",), "pl.concat(..., how=\"horizontal\")", False)],
    "__dataframe__": [(("df",), "to_arrow() or to_pandas()", False)],
    "agg_groups": [(("expr",), "with_row_index() and agg(pl.col(\"index\"))", True)],
    "flatten": [(("expr",), "list.explode(keep_nulls=False, empty_as_null=False)", False)],
    "rechunk": [(("expr",), "df.rechunk() after collecting", False)],
    "shrink_dtype": [(("expr",), "Series.shrink_dtype() after collecting", False)],
    "register_plugin": [(("expr",), "polars.plugins.register_plugin_function()", False)],
    "from_json": [(("expr",), "Expr.deserialize() (takes a file-like object)", False)],
    "where": [(("expr",), "filter()", False)],
    "has_validity": [(("series",), "has_nulls()", True)],
    "datetime": [(("dt",), "dt.replace_time_zone(None)", True)],
    "with_time_unit": [(("dt",), "a cast to Int64 and then to the dtype you want", True)],
    "mean": [(("dt",), "Series.mean()", False)],
    "median": [(("dt",), "Series.median()", False)],
    "get_categories": [(("cat",), "Series.unique(), or dtype.categories for an Enum", True)],
    "is_local": [(("cat",), "nothing: categoricals have no local scope", True)],
    "to_local": [(("cat",), "nothing: categoricals have no local scope", True)],
    "uses_lexical_ordering": [(("cat",), "nothing: the order is always lexical", True)],
    "explode": [(("str",), "str.split(\"\").explode()", False)],
    "concat": [(("str",), "str.join() (the default delimiter is \"\", not \"-\")", False)],
    "write_json": [(("meta",), "meta.serialize()", True)],
    "set_auto_structify": [(("config",), "pl.struct(...)", True)],
}

REMOVED_FUNCTIONS = {
    "arctan2d": "pl.arctan2(...).degrees()",
    "groups": "with_row_index() and agg(pl.col(\"index\"))",
    "read_csv_batched": "scan_csv().collect_batches()",
    "threadpool_size": "pl.thread_pool_size()",
}

REMOVED_MODULES = {
    "polars.type_aliases": "polars._typing",
    "polars.interchange.buffer": "to_arrow() or to_pandas()",
    "polars.interchange.column": "to_arrow() or to_pandas()",
    "polars.interchange.dataframe": "to_arrow() or to_pandas()",
    "polars.interchange.from_dataframe": "to_arrow() or to_pandas()",
    "polars.interchange.utils": "to_arrow() or to_pandas()",
}

OPT_FLAGS = ["no_optimization", "type_coercion", "predicate_pushdown", "projection_pushdown",
             "simplify_expression", "slice_pushdown", "comm_subplan_elim", "comm_subexpr_elim",
             "cluster_with_columns", "collapse_joins"]
_FLAGS = {f: "optimizations=pl.QueryOptFlags(...)" for f in OPT_FLAGS}
_STREAMING = {"streaming": "engine=\"streaming\""}
_ROW_COUNT = {"row_count_name": "row_index_name=", "row_count_offset": "row_index_offset="}
_RECHUNK = {"rechunk": ".rechunk() on the result"}
_CSV = {"dtypes": "schema_overrides=",
        "missing_utf8_is_empty_string": "empty_string_is_null= (the boolean is inverted)",
        **_ROW_COUNT, **_RECHUNK}
_PARQUET = {"allow_missing_columns": "missing_columns=\"insert\" or \"raise\"", **_ROW_COUNT, **_RECHUNK}
_MEMORY_MAP = {"memory_map": "nothing: drop it"}
_RETRIES = {"retries": "storage_options={\"max_retries\": n}"}
_CACHE = {"cache": "nothing: drop it", "file_cache_ttl": "nothing: drop it"}

# pl.<function>(argument=...)
FUNCTION_ARGS: dict[str, dict[str, str]] = {
    "read_csv": {**_CSV, "n_threads": "nothing: drop it", "batch_size": "nothing: drop it",
                 "sample_size": "nothing: drop it"},
    "scan_csv": {**_CSV, **_RETRIES, **_CACHE},
    "read_parquet": {**_PARQUET, **_RETRIES},
    "scan_parquet": {**_PARQUET, **_RETRIES},
    "read_parquet_metadata": _RETRIES,
    "read_ipc_stream": _RECHUNK,
    "read_delta": _RECHUNK,
    "scan_delta": _RECHUNK,
    "read_ipc": {**_MEMORY_MAP, **_ROW_COUNT, **_RECHUNK},
    "scan_ipc": {**_MEMORY_MAP, **_ROW_COUNT, **_RECHUNK, **_CACHE, **_RETRIES},
    "read_ndjson": {**_ROW_COUNT, **_RECHUNK, **_RETRIES, "file_cache_ttl": "nothing: drop it"},
    "scan_ndjson": {**_ROW_COUNT, **_RECHUNK, **_RETRIES, "file_cache_ttl": "nothing: drop it"},
    "read_excel": {"xlsx2csv_options": "engine_options=", "read_csv_options": "read_options="},
    "read_ods": {"read_csv_options": "read_options="},
    "from_dataframe": {"allow_copy": "nothing: drop it"},
    "from_repr": {"tbl": "data="},
    "SQLContext": {"eager_execution": "eager="},
    "Array": {"width": "shape="},
    "corr": {"ddof": "nothing: it had no effect"},
    "rolling_corr": {"min_periods": "min_samples=", "ddof": "nothing: it had no effect"},
    "rolling_cov": {"min_periods": "min_samples="},
    "QueryOptFlags": {"collapse_joins": "predicate_pushdown="},
    "collect_all": {**_STREAMING, **_FLAGS},
    "collect_all_async": _STREAMING,
}

# .<method>(argument=...): argument -> (receiver kinds, replacement, distinctive)
_F, _LF, _DF, _C = ("df", "lf"), ("lf",), ("df",), ("expr", "series")
_IO = {"retries": (_F, _RETRIES["retries"], True)}
METHOD_ARGS: dict[str, dict[str, tuple[tuple[str, ...], str, bool]]] = {
    "join": {"join_nulls": (_F, "nulls_equal=", True)},
    "pivot": {"columns": (_DF, "on=", False)},
    "glimpse": {"return_as_string": (_DF, "return_type=\"string\"", True)},
    "top_k": {"descending": (_F, "reverse=", True)},
    "bottom_k": {"descending": (_F, "reverse=", True)},
    "rolling": {"by": (_F, "group_by=", False)},
    "group_by_dynamic": {"by": (_F, "group_by=", True)},
    "upsample": {"by": (_DF, "group_by=", False)},
    "unpivot": {"streamable": (_LF, "nothing: drop it", True)},
    "to_arrow": {"future": (_DF, "compat_level=", False)},
    "write_ipc": {"future": (_DF, "compat_level=", True), **_IO},
    **{m: _IO for m in ("write_csv", "write_parquet", "sink_csv", "sink_parquet", "sink_ipc", "sink_ndjson")},
    "map_elements": {"returns_scalar": (("expr",), "nothing: drop it", True)},
    "json_decode": {"infer_schema_length": (("str",), "nothing: drop it and pass dtype=", True)},
    "write_ipc_stream": {"future": (_DF, "compat_level=", True)},
    "write_delta": {"overwrite_schema": (_DF, "delta_write_options={\"schema_mode\": \"overwrite\"}", False)},
    "to_numpy": {"use_pyarrow": (("df", "series"), "nothing: drop it", True),
                 "zero_copy_only": (("series",), "allow_copy= (the boolean is inverted)", False)},
    "replace": {"default": (_C, "replace_strict()", False), "return_dtype": (_C, "replace_strict()", True)},
    "map_batches": {"agg_list": (("expr",), "expr.implode().map_batches(...)", True),
                    "no_optimizations": (_LF, "nothing: drop it", True)},
    "equals": {"strict": (("series",), "check_dtypes=", False)},
    "collect": {k: (_LF, v, True) for k, v in {**_STREAMING, **_FLAGS}.items()},
    "collect_async": {k: (_LF, v, True) for k, v in _STREAMING.items()},
    "explain": {k: (_LF, v, True) for k, v in {**_STREAMING, **_FLAGS, "tree_format": "format=\"tree\""}.items()},
    "show_graph": {k: (_LF, v, True) for k, v in {**_STREAMING, **_FLAGS}.items()},
    **{f"rolling_{m}": {"min_periods": (_C, "min_samples=", True)}
       for m in ("mean", "sum", "min", "max", "std", "var", "median", "quantile", "skew", "map")},
}

TESTING_ARGS = {"assert_series_equal": {"check_dtype": "check_dtypes="},
                "assert_frame_equal": {"check_dtype": "check_dtypes="}}

ENV_VARS = {"POLARS_AUTO_STRUCTIFY": "pl.struct(...)",
            "POLARS_STREAMING_CHUNK_SIZE": "POLARS_IDEAL_MORSEL_SIZE"}
