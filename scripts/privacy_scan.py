#!/usr/bin/env python3
"""Privacy check on what a push would publish from any clone, without touching it.

Runs aoc's guard (core/git/privacy.py) over every file a range of commits
changes, as the file is at the end of the range, plus the range's commit
messages and any extra text, such as a pull request's title and body. Unlike
graphs/coding/utils/outgoing.check_outgoing_sync, it never moves HEAD, so it is
safe on a clone someone is working in. The coding-task skill calls it on the Mac
before it pushes.

Usage:
    scripts/privacy_scan.py CLONE BASE HEAD [--text NAME=FILE ...]

Exit code 0: nothing found. 1: hits, each printed. 2: no notes to check against,
or a usage or git error.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bootstrap import ensure_project_interpreter  # noqa: E402
from _bootstrap import project_root as _project_root  # noqa: E402

if __name__ == "__main__":
    ensure_project_interpreter()

if _project_root() not in sys.path:
    sys.path.insert(0, _project_root())

from core.git import privacy  # noqa: E402

BINARY_SNIFF_BYTES = 8000


def _git(clone: str, *args: str) -> str:
    return subprocess.run(["git", "-C", clone, *args], check=True, capture_output=True,
                          text=True, errors="replace").stdout


def outgoing_texts(clone: str, base: str, head: str) -> List[Tuple[str, str]]:
    """(name, text) for each text file changed in base..head, as it is at head, then the messages."""
    texts = []
    for path in _git(clone, "diff", "--name-only", "--no-renames", f"{base}..{head}").splitlines():
        if not path:
            continue
        try:
            text = _git(clone, "show", f"{head}:{path}")
        except subprocess.CalledProcessError:
            continue  # deleted in the range: nothing of it is published
        if "\0" not in text[:BINARY_SNIFF_BYTES]:
            texts.append((path, text))
    texts.append(("(commit messages)", _git(clone, "log", "--format=%B", f"{base}..{head}")))
    return texts


def scan(clone: str, base: str, head: str, extra: Optional[Dict[str, str]] = None,
         pkm: Optional[Path] = None) -> List[privacy.Hit]:
    """Hits in what pushing base..head (plus `extra` texts) would publish.

    Raises privacy.NotesMissing when there are no notes to compare against:
    an empty result must mean "checked and clean", never "couldn't check".
    """
    if pkm is None:
        from core.config.settings import Config
        pkm = Path(Config().pkm_dir)
    if not privacy.has_notes(pkm):
        raise privacy.NotesMissing(f"no personal notes under {pkm} ({', '.join(privacy.PERSONAL_DIRS)})")
    texts = outgoing_texts(clone, base, head) + list((extra or {}).items())
    return privacy.check(texts, pkm)


def report(hit: privacy.Hit) -> str:
    """Where a hit is and what kind it is, never the matched value: 'PR body:3: an email address'."""
    return f"{hit[0]}:{hit[1]}: {privacy.describe(hit)}"


def _parse_text(value: str) -> Tuple[str, str]:
    name, sep, path = value.partition("=")
    if not sep or not name or not path:
        raise argparse.ArgumentTypeError("--text takes NAME=FILE")
    return name, Path(path).expanduser().read_text(encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("clone")
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("--text", action="append", default=[], type=_parse_text,
                        help="extra text to check, as NAME=FILE (repeatable)")
    args = parser.parse_args(argv)
    try:
        hits = scan(args.clone, args.base, args.head, dict(args.text))
    except privacy.NotesMissing as e:
        print(f"✗ can't check: {e}")
        return 2
    except subprocess.CalledProcessError as e:
        print(f"✗ git failed: {(e.stderr or '').strip() or e}")
        return 2
    for hit in hits:
        print(report(hit))
    print(("✗ " if hits else "✓ ") + f"privacy check on {args.base}..{args.head}"
          + (f" plus {len(args.text)} text(s)" if args.text else "") + f": {len(hits)} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
