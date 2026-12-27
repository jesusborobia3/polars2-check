import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from cases import CASES, CLEAN, PRE  # noqa: E402

from polars2check.cli import main  # noqa: E402
from polars2check.rules import RULES  # noqa: E402
from polars2check.scan import document_source, notebook_source, scan_source  # noqa: E402

IMP = "import polars as pl\n"


def ids(src, sure=None):
    return [f.rule for f in scan_source(src) if sure is None or f.sure is sure]


def cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(list(args))
    return code, out.getvalue()


class Cases(unittest.TestCase):
    def test_every_case_is_flagged(self):
        for rule, want, code in CASES:
            with self.subTest(code):
                self.assertIn(rule, ids(PRE + code))
                self.assertEqual(RULES[rule][0], "error" if want == "raises" else "silent")

    def test_clean_code_is_quiet(self):
        for code in CLEAN:
            with self.subTest(code):
                self.assertEqual(ids(PRE + code), [])

    def test_every_rule_has_a_case(self):
        # env-var cannot be shown in-process: the variable is read when polars loads.
        self.assertEqual(set(RULES) - {r for r, _, _ in CASES}, {"env-var"})


class GroupedCounts(unittest.TestCase):
    join = 'lf.join(lf, on="a", how="left")'

    def test_explicit_unordered_count(self):
        code = self.join + '.group_by("g", maintain_order=False).len().collect()'
        self.assertEqual(ids(PRE + code), [])

    def test_order_may_still_matter(self):
        for chain in (
            '.group_by("g", maintain_order=True).len()',
            '.group_by("g", maintain_order=keep).len()',
            '.group_by("g", **opts).len()',
            '.group_by("g").len(**opts)',
            '.group_by(pl.col("a").shift()).len()',
            '.group_by("g", previous=pl.col("a").shift()).len()',
            '.group_by("g").agg(pl.first("b"))',
            '.group_by("g").agg(pl.col("b"))',
            '.head(1).group_by("g").len()',
        ):
            with self.subTest(chain=chain):
                self.assertIn("lazy-order", ids(PRE + self.join + chain + ".collect()"))

    def test_only_the_immediate_join_is_counted(self):
        code = '(' + self.join + '\n.join(lf, on="a", how="left", suffix="_next").group_by("a").len())'
        self.assertEqual(ids(PRE + code), ["lazy-order"])


class Messages(unittest.TestCase):
    def test_no_replacement_reads_well(self):
        f, = scan_source(IMP + "pl.corr('a', 'b', ddof=1)")
        self.assertEqual(f.message, "argument ddof= was removed; it had no effect")


class Inference(unittest.TestCase):
    def test_self_frame_across_methods(self):
        src = IMP + """
class A:
    def use(self):
        return self.df.melt()
    def __init__(self):
        self.df = pl.read_csv("x.csv")
    def reset(self):
        self.df = pl.DataFrame()
"""
        self.assertEqual(ids(src, sure=True), ["removed-method"])

    def test_conflicting_self_assignments_stay_uncertain(self):
        for value in ("None", "unknown()", "pl.LazyFrame()"):
            with self.subTest(value=value):
                src = IMP + f"""
class A:
    def __init__(self):
        self.df = pl.DataFrame()
    def reset(self):
        self.df = {value}
    def use(self):
        return self.df.melt()
"""
                self.assertEqual(ids(src, sure=False), ["removed-method"])
                self.assertEqual(ids(src, sure=True), [])

    def test_attribute_set_in_a_closure_stays_uncertain(self):
        src = IMP + """
class A:
    def __init__(self):
        self.df = pl.DataFrame()
        def later():
            self.df = load()
        self.later = later
    def use(self):
        return self.df.melt()
"""
        self.assertEqual(ids(src, sure=True), [])

    def test_self_frame_is_local_to_its_class(self):
        src = IMP + """
class A:
    def __init__(self, data: pl.DataFrame):
        self.df = data
    class B:
        def use(self):
            return self.df.melt()
    def use(self):
        return self.df.melt()
class C:
    def use(self):
        return self.df.melt()
"""
        self.assertEqual([f.sure for f in scan_source(src)], [False, True, False])

    def test_shadowed_self_does_not_use_outer_frame(self):
        src = IMP + """
class A:
    def __init__(self):
        self.df = pl.DataFrame()
    def use(self):
        def inner(self):
            return self.df.melt()
        return self.df.melt()
"""
        self.assertEqual([f.sure for f in scan_source(src)], [False, True])

    def test_file_without_polars_is_skipped(self):
        self.assertEqual(ids("import pandas as pd\npd.DataFrame().melt()"), [])

    def test_pandas_next_to_polars(self):
        src = IMP + "import pandas as pd\nd = pd.read_csv('x')\nd.melt()\nd.explode('a')\npl.col('a')"
        self.assertEqual(ids(src), [])

    def test_to_pandas_leaves_polars(self):
        self.assertEqual(ids(IMP + "pl.read_csv('x').to_pandas().melt()"), [])

    def test_unknown_receiver_is_maybe(self):
        src = IMP + "def f(x):\n    return x.melt()"
        self.assertEqual(ids(src, sure=True), [])
        self.assertEqual(ids(src, sure=False), ["removed-method"])

    def test_annotation_makes_it_sure(self):
        for ann in ("pl.DataFrame", "'pl.DataFrame'", "pl.DataFrame | None", "pl.DataFrame | pl.LazyFrame"):
            with self.subTest(ann):
                self.assertEqual(ids(IMP + f"def f(x: {ann}):\n    return x.melt()", sure=True),
                                 ["removed-method"])

    def test_rebinding_and_scopes(self):
        src = IMP + "x = pl.DataFrame()\nx = 'a'\nx.join(['b'], how='outer')\n"
        self.assertEqual(ids(src), [])
        src = IMP + "def f():\n    x = pl.DataFrame()\ndef g(x: str):\n    x.melt()"
        self.assertEqual(ids(src), [])

    def test_dict_fetch_and_sqlite(self):
        self.assertEqual(ids(IMP + "cur.fetch(3)", sure=True), [])

    def test_from_import(self):
        self.assertEqual(ids("from polars import col, DataFrame\nDataFrame().select(col('a').flatten())"),
                         ["removed-method"])

    def test_pandas_testing_is_not_polars_testing(self):
        src = IMP + "from pandas.testing import assert_frame_equal\nassert_frame_equal(a, b, check_dtype=False)"
        self.assertEqual(ids(src), [])

    def test_line_in_a_long_chain(self):
        f = scan_source(IMP + "out = (\n    pl.scan_csv('x')\n    .select('a')\n    .fetch(3)\n)")[0]
        self.assertEqual((f.line, f.col), (5, 6))

    def test_env_var(self):
        src = IMP + "import os\nos.environ['POLARS_AUTO_STRUCTIFY'] = '1'"
        self.assertEqual(ids(src), ["env-var"])


class Guards(unittest.TestCase):
    def test_fallback_import_is_fine(self):
        src = "try:\n    from polars._typing import A\nexcept ImportError:\n    from polars.type_aliases import A\n"
        self.assertEqual(ids(src), [])

    def test_fallback_method_is_fine(self):
        src = IMP + "d = pl.DataFrame()\ntry:\n    d.with_row_index()\nexcept AttributeError:\n    d.with_row_count()"
        self.assertEqual(ids(src), [])

    def test_other_except_does_not_hide_it(self):
        src = IMP + "try:\n    pl.DataFrame().melt()\nexcept ValueError:\n    pass"
        self.assertEqual(ids(src, sure=True), ["removed-method"])

    def test_version_check_is_maybe(self):
        src = IMP + "d = pl.DataFrame()\nif parse(pl.__version__) < (2,):\n    d.melt()\nelse:\n    d.unpivot()\nd.melt()"
        self.assertEqual([f.sure for f in scan_source(src)], [False, True])

    def test_type_checking_import_is_maybe(self):
        src = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from polars.type_aliases import A"
        self.assertEqual(ids(src, sure=True), [])
        self.assertEqual(ids(src, sure=False), ["removed-module"])

    def test_returned_datetime_is_maybe(self):
        self.assertEqual(ids(IMP + "def f(y):\n    return pl.datetime(y, 1, 1)", sure=True), [])


class Output(unittest.TestCase):
    def test_invalid_notebook_shapes_do_not_abort_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for i, data in enumerate([[], {"cells": None}, {"cells": [None]},
                                      {"cells": [{"cell_type": "code", "source": [1]}]},
                                      {"cells": [{"cell_type": "code", "source": None}]}]):
                (root / f"{i}.ipynb").write_text(json.dumps(data), encoding="utf-8")
            (root / "valid.py").write_text(IMP + "pl.DataFrame().explode(\'a\')", encoding="utf-8")
            _, out = cli(tmp, "--format", "json")
            result = json.loads(out)
            self.assertEqual(len(result["unparsed"]), 5)
            self.assertTrue(result["findings"])

    def test_ignore_comment(self):
        self.assertEqual(ids(IMP + "pl.DataFrame().melt()  # polars2: ignore"), [])
        self.assertEqual(ids(IMP + "pl.DataFrame().melt()  # polars2: ignore[removed-method]"), [])
        self.assertEqual(ids(IMP + "pl.DataFrame().melt()  # polars2: ignore[lazy-order]"), ["removed-method"])

    def test_notebook(self):
        nb = {"cells": [{"cell_type": "markdown", "source": ["x ="]},
                        {"cell_type": "code", "source": ["%matplotlib inline\n", "import polars as pl"]},
                        {"cell_type": "code", "source": "%%bash\nls -l"},
                        {"cell_type": "code", "source": "pl.DataFrame().melt()"}]}
        self.assertEqual(ids(notebook_source(json.dumps(nb))), ["removed-method"])

    def test_document_blocks(self):
        example = IMP + "pl.DataFrame().explode('a')\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "a.md").write_text(
                "Prose\n````text\n```python\n" + example + "```\n````\n"
                "```py\npl.col(\n```\n```python\n" + example + "```\n"
                "```py\npl.DataFrame().explode('a')\n```\n")
            (root / "b.qmd").write_text(
                "  ~~~{python}\n  import polars as pl\n  pl.DataFrame().explode(\'a\')\n  ~~~\n```py\n" + example + "```\n")
            data = json.loads(cli(tmp, "--format", "json")[1])
            self.assertEqual(data["files"], 2)
            self.assertEqual([f["line"] for f in data["findings"]], [13, 16, 3, 7])
            self.assertEqual(len(data["unparsed"]), 1)
            self.assertIn("a.md:9", data["unparsed"][0])

    def test_document_source(self):
        doc = ("# Guide\n\n```{python}\n%load_ext x\nimport polars as pl\n```\n\n"
               "1. step\n\n    ```python title=\"a.py\"\n    pl.DataFrame().melt()\n    ```\n\n"
               "```py\n>>> print(1)\n```\n\n```pycon\n>>> pl.DataFrame().melt()\n```\n\n"
               "```{.python filename=\"b.py\"}\npl.DataFrame().melt()\n```\n")
        src, bad = document_source(doc)
        self.assertEqual([f.line for f in scan_source(src, "x.md")], [11, 23])
        self.assertEqual(bad, [])  # the block that does not parse says nothing about Polars

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            (t / "a.py").write_text(IMP + "pl.DataFrame().explode('a')\n")
            (t / ".venv").mkdir()
            (t / ".venv" / "b.py").write_text(IMP + "pl.DataFrame().melt()\n")
            self.assertEqual(cli(tmp)[0], 0)
            self.assertEqual(cli(tmp, "--fail-on", "silent")[0], 1)
            (t / "bad.py").write_text("def (")
            (t / "c.py").write_text(IMP + "pl.DataFrame().melt()\n")
            code, out = cli(tmp)
            self.assertEqual(code, 1)
            self.assertIn("could not parse", out)
            self.assertIn("1 break on Polars 2, 1 can change", out)
            self.assertEqual(cli(tmp, "--fail-on", "never")[0], 0)
            self.assertEqual(len(json.loads(cli(tmp, "--format", "json")[1])["findings"]), 2)
            self.assertIn("::error file=", cli(tmp, "--format", "github")[1])
        self.assertEqual(cli("/no/such/path")[0], 2)

    def test_exclude(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            (t / "keep.py").write_text(IMP + "pl.DataFrame().melt()\n")
            (t / "vendored").mkdir()
            (t / "vendored" / "skip.py").write_text(IMP + "pl.DataFrame().melt()\n")
            (t / "old_notebook.py").write_text(IMP + "pl.DataFrame().melt()\n")
            data = json.loads(cli(tmp, "--exclude", "vendored/*", "--format", "json")[1])
            self.assertEqual(data["files"], 2)
            # a bare folder name skips everything under it, and patterns repeat
            data = json.loads(cli(tmp, "--exclude", "vendored", "--exclude", "old_*",
                                  "--format", "json")[1])
            self.assertEqual(data["files"], 1)
            self.assertEqual(len(data["findings"]), 1)
            # a name matches at any depth, and a trailing slash is fine
            (t / "src" / "vendored").mkdir(parents=True)
            (t / "src" / "vendored" / "deep.py").write_text(IMP + "pl.DataFrame().melt()\n")
            for pattern in ("vendored", "vendored/"):
                data = json.loads(cli(tmp, "--exclude", pattern, "--format", "json")[1])
                self.assertEqual(data["files"], 2)
            # a file passed explicitly is always scanned, even if it matches
            data = json.loads(cli(str(t / "vendored" / "skip.py"), "--exclude", "vendored/*",
                                  "--format", "json")[1])
            self.assertEqual(data["files"], 1)
            self.assertEqual(len(data["findings"]), 1)


if __name__ == "__main__":
    unittest.main()
