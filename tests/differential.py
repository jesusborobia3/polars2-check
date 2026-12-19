"""Check every claim in cases.py by running it on Polars 1 and on Polars 2.

    python tests/differential.py <python with polars 1> <python with polars 2>
"""
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from cases import CASES, CLEAN, PRE  # noqa: E402

RUNNER = r"""
import json, os, sys, warnings
os.environ["POLARS_MAX_THREADS"] = "4"  # with one thread Polars 2 keeps row order
warnings.simplefilter("ignore")
pre, codes = json.load(sys.stdin)
import polars as pl
res = []
for code in codes:
    ns = {}
    try:
        exec(pre + code, ns)
        out = ns["out"]
        if isinstance(out, (pl.DataFrame, pl.Series)):
            s = out.to_frame() if isinstance(out, pl.Series) else out
            out = [str(s.schema), s.rows()]
        res.append(["ok", repr(out)])
    except Exception as e:
        res.append(["raises", f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"])
    os.environ.pop("POLARS_AUTO_STRUCTIFY", None)  # set by one case, breaks selectors in the next
print(json.dumps([pl.__version__, res]))
"""


def run(python, codes):
    p = subprocess.run([python, "-c", RUNNER], input=json.dumps([PRE, codes]), text=True,
                       capture_output=True, check=True)
    return json.loads(p.stdout.splitlines()[-1])


def main(py1, py2):
    codes = [c for _, _, c in CASES] + CLEAN
    (v1, r1), (v2, r2) = run(py1, codes), run(py2, codes)
    print(f"Polars {v1} vs {v2}")
    bad = 0
    for i, code in enumerate(codes):
        rule, want = CASES[i][:2] if i < len(CASES) else ("clean", "same")
        a, b = r1[i], r2[i]
        got = "broken-on-1" if a[0] == "raises" else "raises" if b[0] == "raises" \
            else "same" if a == b else "differs"
        if got != want:
            bad += 1
            print(f"MISMATCH {rule}: expected {want}, got {got}\n  {code}\n  1: {a}\n  2: {b}")
    print(f"{len(codes) - bad}/{len(codes)} claims hold")
    return int(bool(bad))


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
