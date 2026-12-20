"""Light type inference: what does this expression evaluate to?

Kinds: df, lf, expr, selector, series, gb (group_by result), pl (the module),
cs (polars.selectors), bytesio, other (known not to be polars) and None
(unknown). Namespaces are tuples such as ("str", "expr").

It only follows simple assignments and annotations inside one file. Anything
it cannot follow is None, and the rules treat None as "maybe".
"""
from __future__ import annotations

import ast

NAMESPACES = {"str", "dt", "list", "arr", "cat", "struct", "bin", "meta", "name", "ext"}
FRAMES = {"df", "lf", "frame"}
COLUMNS = {"expr", "series", "selector"}

# Methods that return the same kind of frame they are called on.
SAME_FRAME = set("""
select with_columns filter sort join join_asof join_where drop rename unique head tail limit slice
explode unpivot melt with_row_index with_row_count fill_null fill_nan drop_nulls drop_nans cast clone
reverse shift gather_every unnest top_k bottom_k rechunk sample vstack hstack extend pivot upsample
interpolate set_sorted cache select_seq with_columns_seq merge_sorted update remove sum mean max min
std var median quantile null_count count describe transpose clear shrink_to_fit insert_column
match_to_schema with_context approx_n_unique
""".split())

PL_FUNCS = {
    "df": """DataFrame read_csv read_parquet read_ipc read_ipc_stream read_json read_ndjson read_excel
             read_ods read_avro read_database read_database_uri read_delta from_dict from_dicts
             from_records from_numpy from_pandas from_repr from_dataframe""".split(),
    "lf": """LazyFrame scan_csv scan_parquet scan_ipc scan_ndjson scan_delta scan_iceberg
             scan_pyarrow_dataset""".split(),
    "expr": """col lit all exclude nth first last len when struct concat_list concat_str format
               coalesce datetime date time duration element sum_horizontal max_horizontal
               min_horizontal mean_horizontal any_horizontal all_horizontal field corr cov
               row_index implode concat_arr sum mean max min count n_unique median std var
               quantile cum_count cum_sum""".split(),
    "series": ["Series"],
}
PL_RETURNS = {name: kind for kind, names in PL_FUNCS.items() for name in names}
ANNOTATIONS = {"DataFrame": "df", "LazyFrame": "lf", "Expr": "expr", "Series": "series"}


class Imports:
    """Which local names point at polars, its selectors, io.BytesIO, or other libraries."""

    def __init__(self, tree: ast.AST):
        self.names: dict[str, object] = {}
        self.uses_polars = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    local = a.asname or a.name.split(".")[0]
                    if a.name == "polars" or (a.name.startswith("polars.") and not a.asname):
                        self.names[local] = "pl"
                        self.uses_polars = True
                    elif a.name == "polars.selectors":
                        self.names[local] = "cs"
                        self.uses_polars = True
                    else:
                        self.names.setdefault(local, "other")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.split(".")[0] == "polars" and not node.level:
                    self.uses_polars = True
                for a in node.names:
                    local = a.asname or a.name
                    if mod == "polars" and not node.level:
                        self.names[local] = "cs" if a.name == "selectors" else ("plattr", a.name)
                    elif mod == "polars.selectors":
                        self.names[local] = ("csattr", a.name)
                    elif mod == "io" and a.name == "BytesIO":
                        self.names[local] = "BytesIO"

    def polars_attr(self, node: ast.AST) -> str | None:
        """'read_csv' for `pl.read_csv` or for a bare imported `read_csv`."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return node.attr if self.names.get(node.value.id) == "pl" else None
        if isinstance(node, ast.Name):
            v = self.names.get(node.id)
            return v[1] if isinstance(v, tuple) and v[0] == "plattr" else None
        return None


def annotation_kind(node: ast.AST | None, imports: Imports):
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # pl.DataFrame | None
        sides = [s for s in (node.left, node.right)
                 if not (isinstance(s, ast.Constant) and s.value is None)]
        if len(sides) == 2:
            kinds = {annotation_kind(s, imports) for s in sides}
            return "frame" if kinds == {"df", "lf"} else None
        return annotation_kind(sides[0], imports) if sides else None
    attr = imports.polars_attr(node)
    if attr:
        return ANNOTATIONS.get(attr)
    if isinstance(node, ast.Name) and node.id in {"str", "int", "float", "bytes", "dict", "list",
                                                  "set", "tuple", "bool"}:
        return "other"
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
            and imports.names.get(node.value.id) == "other":
        return "other"
    return None


class Inferer:
    def __init__(self, imports: Imports):
        self.imports = imports
        self.scopes: list[dict[str, object]] = [{}]
        self.self_attrs: dict[str, object] = {}

    def lookup(self, name: str):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        v = self.imports.names.get(name)
        return v if v in ("pl", "cs", "other") else None

    def bind(self, target: ast.AST, kind) -> None:
        if isinstance(target, ast.Name):
            self.scopes[-1][target.id] = kind
        elif isinstance(target, (ast.Tuple, ast.List)):
            for el in target.elts:
                self.bind(el.value if isinstance(el, ast.Starred) else el, None)

    def kind(self, node: ast.AST):
        if isinstance(node, ast.Name):
            return self.lookup(node.id)
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.Dict, ast.List, ast.Set, ast.Tuple,
                             ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Compare)):
            return "expr" if isinstance(node, ast.Compare) and self._any_expr(node) else "other"
        if isinstance(node, ast.NamedExpr):
            return self.kind(node.value)
        if isinstance(node, ast.BinOp):
            left, right = self.kind(node.left), self.kind(node.right)
            for k in ("expr", "series"):
                if k in (left, right):
                    return k
            if left == right == "selector":
                return "selector"
            if "selector" in (left, right):
                return "expr"
            return left if left == right else None
        if isinstance(node, ast.UnaryOp):
            return self.kind(node.operand)
        if isinstance(node, ast.IfExp):
            a, b = self.kind(node.body), self.kind(node.orelse)
            return a if a == b else None
        if isinstance(node, ast.Subscript):
            base = self.kind(node.value)
            if base in FRAMES:
                idx = node.slice
                return "series" if isinstance(idx, ast.Constant) and isinstance(idx.value, str) else None
            return "other" if base == "other" else None
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr in self.self_attrs:
                return self.self_attrs[node.attr]
            base = self.kind(node.value)
            if node.attr in NAMESPACES and (base in COLUMNS or base is None):
                return (node.attr, base)
            if base == "pl":
                return "cs" if node.attr == "selectors" else None
            return "other" if base == "other" else None
        if isinstance(node, ast.Call):
            return self._call(node)
        return None

    def _any_expr(self, node: ast.Compare) -> bool:
        return any(self.kind(n) in COLUMNS for n in [node.left, *node.comparators])

    def _call(self, node: ast.Call):
        f = node.func
        name = self.imports.polars_attr(f)
        if name:
            if name in ("concat", "union"):
                return self._first_item_kind(node)
            if name == "repeat" or name in ("int_range", "date_range", "datetime_range"):
                eager = kwarg(node, "eager")
                return "series" if is_true(eager) else "expr"
            return PL_RETURNS.get(name)
        if isinstance(f, ast.Name):
            v = self.imports.names.get(f.id)
            if v == "BytesIO":
                return "bytesio"
            if isinstance(v, tuple) and v[0] == "csattr":
                return "selector"
            return "other" if f.id in {"str", "open", "dict", "list", "set", "len", "sorted"} else None
        if not isinstance(f, ast.Attribute):
            return None
        if f.attr == "BytesIO":
            return "bytesio"
        base, m = self.kind(f.value), f.attr
        if base == "cs":
            return "selector"
        if base in FRAMES:
            if m == "collect" or (m == "pipe" and False):
                return "df"
            if m == "lazy":
                return "lf"
            if m in ("group_by", "group_by_dynamic", "rolling"):
                return ("gb", base)
            if m in ("to_series", "get_column", "drop_in_place"):
                return "series"
            if m in ("to_pandas", "to_arrow", "to_numpy", "to_dicts", "to_dict", "rows", "row",
                     "iter_rows", "write_csv", "write_json", "item"):
                return "other"
            return base if m in SAME_FRAME else None
        if isinstance(base, tuple) and base[0] == "gb":
            return base[1]
        if isinstance(base, tuple):  # a namespace: expr.str.xxx() gives back an expr
            return base[1]
        if base == "expr" or base == "selector":
            return "other" if m in ("to_list", "to_numpy") else "expr"
        if base == "series":
            return "other" if m in ("to_list", "to_numpy", "to_pandas", "item", "sum", "max", "min",
                                    "mean", "median", "std", "var", "len") else "series"
        return "other" if base == "other" else None

    def _first_item_kind(self, node: ast.Call):
        if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)) and node.args[0].elts:
            kinds = {self.kind(e) for e in node.args[0].elts}
            return kinds.pop() if len(kinds) == 1 else None
        return None


def kwarg(node: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in node.keywords if k.arg == name), None)


def has_kwargs_splat(node: ast.Call) -> bool:
    return any(k.arg is None for k in node.keywords)


def is_true(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def const_str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None
