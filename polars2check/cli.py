from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .rules import GUIDE
from .scan import scan_paths


def github_line(f) -> str:
    kind = "error" if f.level == "error" and f.sure else "warning"
    msg = f.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    path = f.path.replace("%", "%25").replace(":", "%3A").replace(",", "%2C")
    return f"::{kind} file={path},line={f.line},col={f.col},title=polars2 {f.rule}::{msg}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="polars2check",
        description="Find code that breaks, or silently gives other results, on Polars 2.")
    p.add_argument("paths", nargs="*", default=["."], help="files or folders (default: .)")
    p.add_argument("--all", action="store_true",
                   help="also show 'maybe' findings, where the type or the data decides")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                   help="skip files and folders matching PATTERN, relative to the scanned "
                        "folder; repeatable. A file passed explicitly is always scanned")
    p.add_argument("--format", choices=["text", "json", "github"], default="text")
    p.add_argument("--fail-on", choices=["error", "silent", "never"], default="error",
                   help="exit 1 on: error (default), silent (errors too) or never. "
                        "'Maybe' findings never count")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)

    missing = [x for x in args.paths if not os.path.exists(x)]
    if missing:
        print(f"polars2check: no such file or folder: {', '.join(missing)}", file=sys.stderr)
        return 2
    found, n, bad = scan_paths(args.paths, args.exclude)
    sure = [f for f in found if f.sure]
    maybe = len(found) - len(sure)
    shown = found if args.all else sure
    errors = sum(f.level == "error" for f in sure)
    silent = len(sure) - errors

    if args.format == "json":
        print(json.dumps({"files": n, "unparsed": bad, "findings": [f.as_dict() for f in shown]}, indent=2))
    else:
        for f in shown:
            if args.format == "github":
                print(github_line(f))
            else:
                tag = f.level if f.sure else f"{f.level}?"
                print(f"{f.path}:{f.line}:{f.col}: {tag} [{f.rule}] {f.message}")
        for b in bad:
            print(f"could not parse {b}", file=sys.stderr)
        hidden = f" {maybe} 'maybe' not shown (--all)." if maybe and not args.all else ""
        print(f"{n} files: {errors} break on Polars 2, {silent} can change results silently.{hidden}")
        if shown and args.format == "text":
            print(f"Guide: {GUIDE}")
    if args.fail_on == "never":
        return 0
    return int(bool(errors or (args.fail_on == "silent" and silent)))
