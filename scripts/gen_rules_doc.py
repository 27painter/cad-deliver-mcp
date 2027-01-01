"""Generate or verify `docs/rules.md` from the cad-deliver-mcp rule registry.

Usage:
    python scripts/gen_rules_doc.py           # write docs/rules.md
    python scripts/gen_rules_doc.py --check   # exit 1 if docs/rules.md is out of date
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cad_deliver.rules import render_rules_markdown  # noqa: E402

DOC_PATH = ROOT / "docs" / "rules.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or check docs/rules.md.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail with exit code 1 if docs/rules.md does not match the registry",
    )
    args = parser.parse_args(argv)

    expected = render_rules_markdown()
    if args.check:
        if not DOC_PATH.is_file():
            sys.stderr.write(f"missing {DOC_PATH}; run scripts/gen_rules_doc.py\n")
            return 1
        actual = DOC_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
        if actual != expected:
            sys.stderr.write(
                f"{DOC_PATH} is out of date; run: python scripts/gen_rules_doc.py\n"
            )
            return 1
        print(f"ok: {DOC_PATH.relative_to(ROOT).as_posix()} matches registry")
        return 0

    DOC_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DOC_PATH, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(expected)
    print(f"wrote {DOC_PATH.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
