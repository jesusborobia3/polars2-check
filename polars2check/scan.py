"""Walk a Python file and report code that Polars 2 breaks or changes."""
from __future__ import annotations

import ast
import fnmatch
import json
import pathlib
import re
from dataclasses import asdict, dataclass

from . import rules as R
from .kinds import (COLUMNS, FRAMES, Imports, Inferer, annotation_kind, const_str,
                    has_kwargs_splat, is_true, kwarg)

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".tox", ".nox", "build", "dist",
             "site-packages", ".mypy_cache", ".ruff_cache"}
IGNORE = re.compile(r"#\s*polars2:\s*ignore(?:\[([\w\-, ]+)\])?")
FALLBACK = {"ImportError", "ModuleNotFoundError", "AttributeError", "TypeError"}
PROJECTIONS = {"select", "with_columns", "agg", "select_seq", "with_columns_seq"}
READERS = {"read_csv", "read_parquet", "read_ipc", "read_json", "read_ndjson", "scan_csv",
           "scan_parquet", "scan_ipc", "scan_ndjson"}


@dataclass
class Finding:
    path: str
    line: int
    col: int
    rule: str
    level: str
    sure: bool
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


class _SelfAssignments(ast.NodeVisitor):
    """Collect consistent self attributes without emitting findings in the first pass."""

    def __init__(self, imports: Imports):
        self.inf = Inferer(imports)
        self.attrs: dict[str, object] = {}
        self.methods: set[ast.AST] = set()

    def collect(self, node: ast.ClassDef) -> dict[str, object]:
        for method in node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            args = method.args
            positional = args.posonlyargs + args.args
            if not positional or positional[0].arg != "self":
                continue
            if any(isinstance(d, ast.Name) and d.id in {"staticmethod", "classmethod"}
                   for d in method.decorator_list):
                continue
            self.methods.add(method)
            self.inf.scopes[-1] = {a.arg: annotation_kind(a.annotation, self.inf.imports)
                                   for a in positional + args.kwonlyargs}
            for stmt in method.body:
                self.visit(stmt)
        return self.attrs

    def visit_FunctionDef(self, node):
        # A closure that sets an attribute runs at an unknown time: stay uncertain.
        a = node.args
        if any(arg.arg == "self" for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]):
            return
        for n in ast.walk(node):
            if isinstance(n, ast.Attribute):
                self.visit_Attribute(n)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        pass  # nested classes have their own attributes

    def _assign(self, target, kind):
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) \
                and target.value.id == "self":
            if self.attrs.setdefault(target.attr, kind) != kind:
                self.attrs[target.attr] = None
        else:
            self.inf.bind(target, kind)
            self.visit(target)

    def visit_Assign(self, node):
        kind = self.inf.kind(node.value)
        for target in node.targets:
            self._assign(target, kind)

    def visit_AnnAssign(self, node):
        kind = annotation_kind(node.annotation, self.inf.imports)
        self._assign(node.target, kind or (self.inf.kind(node.value) if node.value else None))

    def visit_Attribute(self, node):
        # Destructuring, augmented assignment and deletion invalidate certainty.
        if isinstance(node.ctx, (ast.Store, ast.Del)) and isinstance(node.value, ast.Name) \
                and node.value.id == "self":
            self.attrs[node.attr] = None


class Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.AST):
        self.path = path
        self.imports = Imports(tree)
        self.inf = Inferer(self.imports)
        self.methods: set[ast.AST] = set()
        self.found: list[Finding] = []
        self.named: set[int] = set()    # calls whose result is renamed: f(...).alias(), x=f(...)
        self.written: set[str] = set()  # BytesIO variables written to and not rewound
        self.sorted: set[int] = set()   # chains that end in .sort(): row order does not matter
        self.counted: set[int] = set()  # only the direct input to .group_by("key").len()
        self.no_nulls: set[int] = set() # chains where .drop_nulls() follows an explode()
        self.direct: set[int] = set()   # arguments passed straight to select(), with_columns()...
        self.guard: str | None = None   # "skip" in a fallback, "maybe" under a version check

    # -- helpers -----------------------------------------------------------
    def add(self, node: ast.AST, rule: str, sure: bool = True, **fmt) -> None:
        level, msg = R.RULES[rule]
        if self.guard == "skip" and level == "error":
            return
        sure = sure and self.guard is None
        text = msg.format(**{"name": "", "use": "", **fmt}).replace("; use nothing: ", "; ")
        self.found.append(Finding(self.path, node.lineno, node.col_offset + 1, rule, level, sure, text))

    @staticmethod
    def at(node: ast.Call) -> ast.AST:
        """Report a method in a long chain on its own line, not on the first one."""
        f = node.func
        if isinstance(f, ast.Attribute) and f.end_lineno:
            return ast.copy_location(ast.Pass(), f) if f.end_lineno == f.lineno else _Pos(
                f.end_lineno, max(f.end_col_offset - len(f.attr), 0))
        return node

    def match(self, base, wanted: tuple[str, ...], distinctive: bool) -> bool | None:
        """True = sure, False = maybe, None = does not apply."""
        if isinstance(base, tuple):
            if base[0] == "gb" or base[0] not in wanted:
                return None
            return True if base[1] in COLUMNS else (True if distinctive else False)
        if base in wanted or (base == "frame" and set(wanted) & FRAMES) \
                or (base == "selector" and "expr" in wanted):
            return True
        if base is None and not any(w in ("str", "dt", "cat", "meta", "config") for w in wanted):
            return True if distinctive else False
        return None

    # -- scopes and bindings ----------------------------------------------
    def _function(self, node):
        for d in node.decorator_list:
            self.visit(d)
        scope = {}
        a = node.args
        for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
            scope[arg.arg] = annotation_kind(arg.annotation, self.imports)
        outer = self.inf.self_attrs
        if "self" in scope and node not in self.methods:
            self.inf.self_attrs = {}
        self.inf.scopes.append(scope)
        written, self.written = self.written, set()
        for stmt in node.body:
            self.visit(stmt)
        self.written = written
        self.inf.scopes.pop()
        self.inf.self_attrs = outer

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_ClassDef(self, node):
        # Methods can read attributes set by methods defined later in the file.
        outer = self.inf.self_attrs
        assignments = _SelfAssignments(self.imports)
        self.inf.self_attrs = assignments.collect(node)
        self.methods.update(assignments.methods)
        self.inf.scopes.append({})
        self.generic_visit(node)
        self.inf.scopes.pop()
        self.inf.self_attrs = outer

    def visit_Assign(self, node):
        self.visit(node.value)
        for t in node.targets:
            self.inf.bind(t, self.inf.kind(node.value))
            if not isinstance(t, ast.Name):
                self.visit(t)

    def visit_AnnAssign(self, node):
        if node.value:
            self.visit(node.value)
        kind = annotation_kind(node.annotation, self.imports)
        self.inf.bind(node.target, kind or (self.inf.kind(node.value) if node.value else None))

    def visit_For(self, node):
        self.visit(node.iter)
        self.inf.bind(node.target, None)
        for s in [*node.body, *node.orelse]:
            self.visit(s)

    def visit_With(self, node):
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.inf.bind(item.optional_vars, self.inf.kind(item.context_expr))
        for s in node.body:
            self.visit(s)

    # -- code that already handles both versions ---------------------------
    def _guarded(self, stmts, guard) -> None:
        before, self.guard = self.guard, self.guard if self.guard == "skip" else guard or self.guard
        for s in stmts:
            self.visit(s)
        self.guard = before

    def visit_Try(self, node):
        """`try: new() except AttributeError: old()` works on both versions."""
        caught = {n.attr if isinstance(n, ast.Attribute) else n.id
                  for h in node.handlers if h.type is not None
                  for n in ast.walk(h.type) if isinstance(n, (ast.Name, ast.Attribute))}
        fallback = "skip" if caught & FALLBACK else None
        self._guarded(node.body, fallback)
        for h in node.handlers:
            self._guarded(h.body, fallback)
        self._guarded([*node.orelse, *node.finalbody], None)

    def visit_If(self, node):
        names = {n.attr if isinstance(n, ast.Attribute) else n.id
                 for n in ast.walk(node.test) if isinstance(n, (ast.Name, ast.Attribute))}
        self.visit(node.test)
        guard = "maybe" if any("version" in n.lower() or n == "TYPE_CHECKING" for n in names) else None
        self._guarded(node.body, guard)
        self._guarded(node.orelse, None if "TYPE_CHECKING" in names else guard)

    # -- imports -----------------------------------------------------------
    def visit_Import(self, node):
        for a in node.names:
            if a.name in R.REMOVED_MODULES:
                self.add(node, "removed-module", name=a.name, use=R.REMOVED_MODULES[a.name])

    def visit_ImportFrom(self, node):
        mod = node.module or ""
        if node.level or mod.split(".")[0] != "polars":
            return
        if mod in R.REMOVED_MODULES:
            self.add(node, "removed-module", name=mod, use=R.REMOVED_MODULES[mod])
        for a in node.names:
            full = f"{mod}.{a.name}"
            if full in R.REMOVED_MODULES and mod not in R.REMOVED_MODULES:
                self.add(node, "removed-module", name=full, use=R.REMOVED_MODULES[full])
            if mod == "polars" and a.name in R.REMOVED_FUNCTIONS:
                self.add(node, "removed-function", name=a.name, use=R.REMOVED_FUNCTIONS[a.name])

    def visit_Attribute(self, node):
        if self.inf.kind(node.value) == "pl" and node.attr in R.REMOVED_FUNCTIONS:
            self.add(node, "removed-function", name=node.attr, use=R.REMOVED_FUNCTIONS[node.attr])
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and node.value in R.ENV_VARS:
            self.add(node, "env-var", name=node.value, use=R.ENV_VARS[node.value])

    # -- operators ---------------------------------------------------------
    def visit_BinOp(self, node):
        op = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^"}.get(type(node.op))
        if op:
            sides = [(node.left, node.right), (node.right, node.left)]
            if any(self.inf.kind(a) == "selector" and self._is_col(b) for a, b in sides):
                self.add(node, "selector-col", name=op)
        self.generic_visit(node)

    def _is_col(self, node) -> bool:
        return isinstance(node, ast.Call) and self.imports.polars_attr(node.func) == "col"

    # -- calls -------------------------------------------------------------
    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "alias":
            self.named.add(id(f.value))
        if isinstance(f, ast.Attribute) and (f.attr == "sort" or id(node) in self.sorted):
            self.sorted.add(id(f.value))
        if isinstance(f, ast.Attribute) and f.attr == "drop_nulls" and not node.args:
            self.no_nulls.add(id(f.value))
        if isinstance(f, ast.Attribute) and f.attr in PROJECTIONS:
            for a in node.args:
                self.direct.update(map(id, a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a]))
        for k in node.keywords:
            if k.arg and isinstance(f, ast.Attribute) and f.attr in ("select", "with_columns", "agg", "struct"):
                self.named.add(id(k.value))
        fname = self.imports.polars_attr(f)
        if fname:
            self._pl_function(node, fname)
        elif isinstance(f, ast.Attribute):
            self._method(node, f, self.inf.kind(f.value))
        tested = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
        for arg, use in R.TESTING_ARGS.get(tested, {}).items():
            if kwarg(node, arg) is not None and not self._from_pandas(f):
                self.add(node, "removed-argument", name=arg, use=use)
        self.generic_visit(node)

    def _from_pandas(self, f) -> bool:
        """pandas.testing has functions with the same names."""
        if isinstance(f, ast.Attribute):
            root = f
            while isinstance(root, ast.Attribute):
                root = root.value
            return not (isinstance(root, ast.Name) and self.inf.lookup(root.id) == "pl")
        return f.id not in self.testing_names

    @property
    def testing_names(self) -> set[str]:
        return getattr(self, "_testing", set())

    def _pl_function(self, node: ast.Call, name: str) -> None:
        for arg, use in R.FUNCTION_ARGS.get(name, {}).items():
            if kwarg(node, arg) is not None:
                self.add(node, "removed-argument", name=arg, use=use)
        if name == "count" and not node.args and not node.keywords:
            self.add(node, "count-no-args")
        if name in READERS and node.args and isinstance(node.args[0], ast.Name) \
                and node.args[0].id in self.written:
            self.add(node, "bytesio-seek", name=node.args[0].id)
        if name in ("read_csv", "scan_csv"):
            self._csv(node, name)
        if name in ("concat", "union") and const_str(kwarg(node, "how")) == "horizontal" \
                and not is_true(kwarg(node, "strict")):
            self.add(node, "concat-horizontal", sure=False)
        if name in ("datetime", "repeat") and id(node) not in self.named and (node.args or node.keywords) \
                and not (name == "datetime" and self._all_literals(node)):
            self.add(node, "output-name", name=name,
                     sure=id(node) in self.direct or is_true(kwarg(node, "eager")))
        if name == "Categorical":
            first = const_str(node.args[0]) if node.args else None
            if kwarg(node, "ordering") is not None:
                self.add(node, "categorical-ordering")
            elif first in ("physical", "lexical"):
                self.add(node, "categorical-pool", name=first)

    @staticmethod
    def _all_literals(node: ast.Call) -> bool:
        return all(isinstance(a, ast.Constant) and not isinstance(a.value, str) for a in node.args) \
            and bool(node.args)

    def _csv(self, node: ast.Call, name: str) -> None:
        header = kwarg(node, "has_header")
        no_header = isinstance(header, ast.Constant) and header.value is False
        schema = kwarg(node, "schema")
        schema = None if isinstance(schema, ast.Constant) else schema
        if no_header and schema is None and kwarg(node, "new_columns") is None \
                and kwarg(node, "with_column_names") is None and not has_kwargs_splat(node):
            self.add(node, "csv-no-header")
        if schema is not None and not no_header:
            self.add(node, "csv-schema-order", sure=False)
        cols = kwarg(node, "columns")
        if name == "read_csv" and isinstance(cols, (ast.List, ast.Tuple)) and len(cols.elts) > 1:
            values = [e.value for e in cols.elts if isinstance(e, ast.Constant)]
            ints = len(values) == len(cols.elts) and all(type(v) is int for v in values)
            if not (ints and values == sorted(values)):  # already in file order
                self.add(node, "csv-column-order", sure=ints)

    def _mark_counted(self, node: ast.AST) -> None:
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "group_by" and node.args):
            return
        # Expressions may depend on row order, and **kwargs may set maintain_order.
        if all(const_str(arg) is not None for arg in node.args) and all(
                k.arg == "maintain_order" and isinstance(k.value, ast.Constant) and k.value.value is False
                for k in node.keywords):
            self.counted.add(id(node.func.value))

    def _method(self, node: ast.Call, f: ast.Attribute, base) -> None:
        m, at = f.attr, self.at(node)
        if base == "other":
            return
        if isinstance(f.value, ast.Name) and base == "bytesio" and m == "seek":
            self.written.discard(f.value.id)
        if m.startswith(("write_", "sink_")) and node.args and isinstance(node.args[0], ast.Name) \
                and self.inf.kind(node.args[0]) == "bytesio":
            self.written.add(node.args[0].id)

        if m == "set_auto_structify" and self._is_config(f.value):
            self.add(at, "removed-method", name="Config.set_auto_structify", use="pl.struct(...)")
        for wanted, use, distinctive in R.REMOVED_METHODS.get(m, []):
            sure = self.match(base, wanted, distinctive)
            if sure is not None and wanted != ("config",):
                prefix = f"{base[0]}." if isinstance(base, tuple) else ""
                self.add(at, "removed-method", sure, name=prefix + m, use=use)
        for arg, (wanted, use, distinctive) in R.METHOD_ARGS.get(m, {}).items():
            if kwarg(node, arg) is not None:
                sure = self.match(base, wanted, distinctive)
                if sure is not None:
                    self.add(at, "removed-argument", sure, name=arg, use=use)

        if isinstance(base, tuple) and base[0] == "gb" and m == "count" and not node.args:
            self.add(at, "groupby-count")
        if m == "len" and base == ("gb", "lf") and not node.args and not node.keywords:
            self._mark_counted(f.value)
        if m == "join" and const_str(kwarg(node, "how")) in ("outer", "outer_coalesce"):
            how = const_str(kwarg(node, "how"))
            sure = self.match(base, ("df", "lf"), how == "outer_coalesce")
            if sure is not None:
                use = 'how="full"' + (", coalesce=True" if how != "outer" else "")
                self.add(at, "join-outer", sure, name=how, use=use)
        if m == "to_struct" and isinstance(base, tuple) and base[0] == "list":
            fields = node.args[0] if node.args else kwarg(node, "fields")
            if fields is None or isinstance(fields, ast.Lambda):
                self.add(at, "to-struct-fields")
            for arg in ("n_field_strategy", "upper_bound"):
                if kwarg(node, arg) is not None:
                    self.add(at, "removed-argument", name=arg, use="fields=[...]")
        if m in ("hash", "hash_rows") and (base in FRAMES or base in COLUMNS) \
                and (len(node.args) > 1 or any(kwarg(node, f"seed_{i}") for i in (1, 2, 3))):
            self.add(at, "hash-seeds")
        if m == "search_sorted" and base == "series" and node.args and isinstance(node.args[0], ast.List):
            self.add(at, "search-sorted-list")
        if m == "add_business_days" and isinstance(base, tuple) and base[0] == "dt" and len(node.args) > 1:
            self.add(at, "keyword-only", name="add_business_days", use="everything after n")
        if m == "to_decimal" and isinstance(base, tuple) and base[0] == "str" and node.args:
            self.add(at, "keyword-only", name="str.to_decimal", use="inference_length")
        if m == "explode" and id(node) not in self.no_nulls and kwarg(node, "empty_as_null") is None and not has_kwargs_splat(node) \
                and (not isinstance(base, tuple) or base[0] in ("list", "arr")) and base != "arr":
            if base in FRAMES or base in COLUMNS or (isinstance(base, tuple) and base[0] == "list"):
                self.add(at, "explode-empty")
            elif base is None:
                self.add(at, "explode-empty", sure=False)
        if base == "lf" and id(node) not in self.sorted:
            if m == "unpivot":
                self.add(at, "lazy-order", name=m, use="sort the result if you rely on it")
            if m == "join" and id(node) not in self.counted and const_str(kwarg(node, "how")) == "left" \
                    and kwarg(node, "maintain_order") is None:
                self.add(at, "lazy-order", name="left join",
                         use="pass maintain_order=\"left\" if you rely on it")

    def _is_config(self, node) -> bool:
        if isinstance(node, ast.Call):
            node = node.func
        return self.imports.polars_attr(node) == "Config"


class _Pos:
    def __init__(self, lineno: int, col_offset: int):
        self.lineno, self.col_offset = lineno, col_offset


def scan_source(source: str, path: str = "<string>") -> list[Finding]:
    tree = ast.parse(source)
    scanner = Scanner(path, tree)
    if not scanner.imports.uses_polars:
        return []
    scanner._testing = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                        and (n.module or "").startswith("polars.testing") for a in n.names}
    scanner.visit(tree)
    lines = source.splitlines()
    out = []
    for f in scanner.found:
        m = IGNORE.search(lines[f.line - 1]) if f.line <= len(lines) else None
        if m and (m[1] is None or f.rule in {r.strip() for r in m[1].split(",")}):
            continue
        if f not in out:
            out.append(f)
    return sorted(out, key=lambda f: (f.line, f.col, f.rule))


def notebook_source(text: str) -> str:
    """Code cells joined together; IPython magics become comments so it still parses."""
    out = []
    notebook = json.loads(text)
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        raise ValueError("expected a notebook with a list of cells")
    for cell in notebook["cells"]:
        if not isinstance(cell, dict):
            raise ValueError("expected a notebook cell object")
        if cell.get("cell_type") != "code":
            continue
        src = cell.get("source", "")
        if isinstance(src, list) and all(isinstance(line, str) for line in src):
            src = "".join(src)
        if not isinstance(src, str):
            raise ValueError("expected a code string or list of strings")
        if src.startswith("%%"):
            src = "\n".join("# " + ln for ln in src.splitlines())
        out += [re.sub(r"^(\s*)[%!].*$", r"\1pass", ln) for ln in src.splitlines()]
    return "\n".join(out)


FENCE = re.compile(r"([ \t]*)(`{3,}|~{3,})(.*)")
PYTHON_INFO = re.compile(r"(?:python3?|py|\{\s*\.?python\b[^}]*\})(?:[\s{,].*)?", re.IGNORECASE)


def python_blocks(text: str):
    """Yield the opening line number and source of each fenced Python example."""
    lines = iter(enumerate(text.splitlines(), 1))
    for number, line in lines:
        match = FENCE.fullmatch(line)
        if not match:
            continue
        indent, fence, info = match.groups()
        if fence.startswith("`") and "`" in info:
            continue
        closing = re.compile(r"[ \t]*" + fence + fence[0] + r"*[ \t]*")
        block = []
        for _, content in lines:
            if closing.fullmatch(content):
                break
            block.append(content.removeprefix(indent) if content.startswith(indent) else content.lstrip())
        if PYTHON_INFO.fullmatch(info.strip()):
            yield number, "\n".join(block)


def document_source(text: str) -> tuple[str, list[tuple[int, str]]]:
    """The Python blocks as one source, each on its own lines of the document.

    Blocks share names, as Quarto cells do. One that does not parse is left out and
    returned as (line, error), but only if it mentions Polars.
    """
    out, bad = [""] * len(text.splitlines()), []
    for start, block in python_blocks(text):
        src = [re.sub(r"^(\s*)[%!].*$", r"\1pass", ln) for ln in block.splitlines()]
        try:
            ast.parse("\n".join(src))
        except (SyntaxError, ValueError, RecursionError) as e:
            if re.search(r"\bpl\.|polars", block):
                bad.append((start + (getattr(e, "lineno", None) or 1), type(e).__name__))
            continue
        out[start:start + len(src)] = src
    return "\n".join(out), bad


def _excluded(rel: pathlib.Path, patterns) -> bool:
    """True if a pattern matches the relative path or one of its parent folders,
    so both "vendored" and "vendored/*" skip everything under vendored/. A pattern
    without a slash also matches a name at any depth."""
    parts = rel.parts
    patterns = [q for q in (p.removeprefix("./").rstrip("/") for p in patterns) if q]
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return any(fnmatch.fnmatchcase(prefix, pattern)
               for pattern in patterns
               for prefix in (prefixes if "/" in pattern else [*prefixes, *parts]))


def iter_files(paths, exclude=()):
    for p in map(pathlib.Path, paths):
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.suffix in (".py", ".ipynb", ".md", ".qmd") and f.is_file() \
                        and not SKIP_DIRS & set(f.relative_to(p).parts[:-1]) \
                        and not _excluded(f.relative_to(p), exclude):
                    yield f
        else:
            yield p  # a file passed explicitly is always scanned


def scan_paths(paths, exclude=()) -> tuple[list[Finding], int, list[str]]:
    """Returns (findings, files read, files that could not be parsed)."""
    found, n, bad = [], 0, []
    for f in iter_files(paths, exclude):
        n += 1
        try:
            src = f.read_text(encoding="utf-8")
            if f.suffix in (".md", ".qmd"):
                src, errors = document_source(src)
                bad += [f"{f.as_posix()}:{line}: {name}" for line, name in errors]
            found += scan_source(notebook_source(src) if f.suffix == ".ipynb" else src, f.as_posix())
        except (SyntaxError, UnicodeDecodeError, ValueError, RecursionError) as e:
            bad.append(f"{f.as_posix()}: {type(e).__name__}")
    return found, n, bad
