"""Find names and arguments that Polars 2 dropped and that no rule covers.

    python tests/api_diff.py <python with polars 1> <python with polars 2>

The official guide does not list every removal, so this compares the two public APIs.
"""
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from polars2check import rules as R  # noqa: E402

DUMP = r"""
import inspect, json, warnings
warnings.simplefilter("ignore")
import polars as pl, polars.testing
from polars.dataframe.group_by import GroupBy
from polars.lazyframe.group_by import LazyGroupBy
out = {}
def params(f):
    try:
        ps = inspect.signature(inspect.unwrap(f)).parameters.values()
    except (TypeError, ValueError):
        return []
    return ["**"] if any(p.kind is p.VAR_KEYWORD for p in ps) else [p.name for p in ps]
def add(owner, o):
    for n in dir(o):
        if not n.startswith("_"):
            v = getattr(o, n, None)
            out[f"{owner}.{n}"] = params(v) if callable(v) else []
for o in (pl.DataFrame, pl.LazyFrame, pl.Expr, pl.Series, pl.Config, GroupBy, LazyGroupBy):
    add(o.__name__, o)
add("pl", pl); add("testing", pl.testing)
for ns in "str dt list arr cat struct bin meta name ext".split():
    for o in (pl.col("a"), pl.Series([1])):
        if hasattr(type(o), ns):
            try:
                add(ns, type(getattr(o, ns)))
            except Exception:
                pass
print(json.dumps(out))
"""

# Handled by code in scan.py instead of by the tables.
BY_CODE = {"GroupBy.count", "LazyGroupBy.count", "Categorical.ordering", "hash.seed_1", "hash.seed_2",
           "hash.seed_3", "hash_rows.seed_1", "hash_rows.seed_2", "hash_rows.seed_3",
           "to_struct.n_field_strategy", "to_struct.upper_bound"}


def dump(python):
    return json.loads(subprocess.run([python, "-c", DUMP], text=True, capture_output=True,
                                     check=True).stdout.splitlines()[-1])


def main(py1, py2):
    a, b = dump(py1), dump(py2)
    methods, functions = R.REMOVED_METHODS, R.REMOVED_FUNCTIONS
    missing = []
    for full, args in a.items():
        owner, name = full.split(".", 1)
        if full not in b:
            if full not in BY_CODE and name not in (functions if owner == "pl" else methods):
                missing.append(full)
            continue
        if "**" in b[full]:
            continue
        table = {"pl": R.FUNCTION_ARGS, "testing": R.TESTING_ARGS}.get(owner, R.METHOD_ARGS)
        for arg in args:
            if arg not in b[full] and not arg.startswith("_") and arg != "**" \
                    and arg not in table.get(name, {}) and f"{name}.{arg}" not in BY_CODE:
                missing.append(f"{full}({arg}=)")
    print(f"{len(a)} names compared, {len(missing)} removals without a rule")
    print("\n".join(missing))
    return int(bool(missing))


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
