"""Tests for `rules` / `explain` CLI commands, `deliver://rules`, and `docs/rules.md` sync."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cad_deliver import cli
from cad_deliver.core import FIX_HINTS
from cad_deliver.rules import (
    ALL_CODES,
    TOOL_CODES,
    all_rules,
    explain_identifier,
    render_rules_markdown,
    rules_catalog,
)
from cad_deliver.server import create_server
from cad_deliver.state_machine import StagingStore


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _read_resource(server, uri: str) -> str:
    reader = server.read_resource(uri)
    if inspect.isawaitable(reader):
        reader = asyncio.run(reader)
    if isinstance(reader, str):
        return reader
    for item in reader:
        text = getattr(item, "content", None) or getattr(item, "text", None)
        if text:
            return text
    raise AssertionError(f"unexpected resource result: {reader!r}")


def test_docs_rules_md_matches_registry():
    doc_path = ROOT / "docs" / "rules.md"
    assert doc_path.is_file(), "docs/rules.md missing; run scripts/gen_rules_doc.py"
    actual = doc_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert actual == render_rules_markdown(), (
        "docs/rules.md is out of date; run: python scripts/gen_rules_doc.py"
    )


def test_every_code_and_rule_is_explainable():
    for code in sorted(ALL_CODES):
        info = explain_identifier(code)
        assert info is not None, f"ALL_CODES entry {code!r} is not explainable"
        assert info["kind"] == "code"
        assert info["summary"], f"{code} missing summary"
        assert info["fix"], f"{code} missing fix"
        assert info["rule_id"], f"{code} missing rule_id"

        rc, out, _ = _run_cli(["explain", code, "--json"])
        assert rc == 0, f"explain {code} failed"
        parsed = json.loads(out)
        assert parsed["id"] == code
        assert parsed["summary"] and parsed["fix"] and parsed["rule_id"]

    for rule_id in sorted(all_rules()):
        info = explain_identifier(rule_id)
        assert info is not None, f"rule {rule_id!r} is not explainable"
        assert info["kind"] == "rule"
        assert info["summary"] and info["fix"]
        rc, out, _ = _run_cli(["explain", rule_id, "--json"])
        assert rc == 0
        assert json.loads(out)["rule_id"] == rule_id

    for check_id in sorted(FIX_HINTS):
        info = explain_identifier(check_id)
        assert info is not None and info["kind"] == "check" and info["fix"]

    for tc_id in sorted(TOOL_CODES):
        info = explain_identifier(tc_id)
        assert info is not None and info["kind"] == "tool_code"
        assert info["summary"] and info["fix"] and info["severity"]
        rc, out, _ = _run_cli(["explain", tc_id, "--json"])
        assert rc == 0, f"explain {tc_id} failed"
        assert json.loads(out)["id"] == tc_id


def test_rules_cli_json_and_tty_stable():
    rc_json, out_json, _ = _run_cli(["rules", "--json"])
    assert rc_json == 0
    payload = json.loads(out_json)
    assert "rules" in payload and "checks" in payload
    assert len(payload["rules"]) == len(all_rules())
    required_keys = {
        "rule_id",
        "codes",
        "gb_ref",
        "default_severity",
        "profiles",
        "summary",
        "source",
    }
    for row in payload["rules"]:
        assert required_keys.issubset(row), f"missing keys in {row!r}"
        assert row["source"] == "builtin"

    rc_tty, out_tty, _ = _run_cli(["rules"])
    assert rc_tty == 0
    assert "gb.sheet_size" in out_tty
    assert "built-in checks" in out_tty


def test_explain_unknown_id_exits_nonzero_with_suggestions():
    rc_typo, out_typo, err_typo = _run_cli(["explain", "E_TITLE_BLOK"])
    assert rc_typo == 1
    assert out_typo == ""
    assert "unknown rule or code" in err_typo
    assert "did you mean:" in err_typo
    assert "E_TITLE_BLOCK" in err_typo

    rc_bogus, _, err_bogus = _run_cli(["explain", "zzzz_not_a_rule_999"])
    assert rc_bogus == 1
    assert "unknown rule or code" in err_bogus


def test_rule_example_fixture_paths_exist():
    catalog = rules_catalog()
    for row in catalog["rules"]:
        for key in ("example_good", "example_bad"):
            rel = row.get(key)
            if rel:
                assert (ROOT / rel).is_file(), f"{row['rule_id']}.{key} missing: {rel}"
        for code, cdoc in (row.get("code_docs") or {}).items():
            for key in ("example_good", "example_bad"):
                rel = cdoc.get(key)
                if rel:
                    assert (ROOT / rel).is_file(), f"{code}.{key} missing: {rel}"


def test_mcp_rules_resource_matches_catalog():
    with tempfile.TemporaryDirectory() as tmp:
        server = create_server(StagingStore(Path(tmp) / "staging"))
        raw = _read_resource(server, "deliver://rules")
        assert json.loads(raw) == rules_catalog()


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"  FAIL {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nrules_doc: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
