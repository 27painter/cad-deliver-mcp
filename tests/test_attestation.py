"""Tests for in-toto Statement v1 attestations, DSSE envelopes, and MCP audit attachment."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cad_deliver import cli
from cad_deliver.attestation import (
    IN_TOTO_STATEMENT_TYPE,
    PREDICATE_TYPE,
    unwrap_dsse,
    verify_statement,
    wrap_dsse,
)
from cad_deliver.core import sha256
from cad_deliver.server import create_server
from cad_deliver.state_machine import StagingStore


def _call(server, name: str, arguments: dict) -> dict:
    result = server.call_tool(name, arguments)
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    if isinstance(result, dict):
        return result
    if isinstance(result, tuple) and len(result) == 2:
        content, structured = result
        if isinstance(structured, dict):
            return structured
        result = content
    if isinstance(result, (list, tuple)) and result:
        text = getattr(result[0], "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"unexpected tool result: {result!r}")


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


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_attestation_subject_hash_and_tamper_detection():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        dxf = base / "PART-001.DXF"
        shutil.copy2(src_dxf, dxf)
        out_json = base / "delivery.json"
        att_path = base / "statement.json"

        rc, _, _ = _run_cli(
            [
                str(dxf),
                "--isolated",
                "--profile",
                "GB_T_TIER1",
                "--out",
                str(out_json),
                "--attestation",
                str(att_path),
            ]
        )
        assert rc == 0
        stmt = json.loads(att_path.read_text(encoding="utf-8"))
        assert stmt["_type"] == IN_TOTO_STATEMENT_TYPE
        assert stmt["predicateType"] == PREDICATE_TYPE
        assert stmt["predicate"]["verdict"] == "pass"
        assert "signature" not in stmt["predicate"]
        assert stmt["predicate"]["ruleset_digest"]
        assert stmt["subject"][0]["digest"]["sha256"] == sha256(dxf)

        ok, errs = verify_statement(stmt)
        assert ok and not errs

        # Tamper with subject file -> verification fails
        dxf.write_bytes(dxf.read_bytes() + b"\n; tampered\n")
        ok2, errs2 = verify_statement(stmt)
        assert not ok2 and any("digest mismatch" in e for e in errs2)


def test_dsse_envelope_round_trip():
    stmt = {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": [{"name": "a.dxf", "digest": {"sha256": "0" * 64}}],
        "predicateType": PREDICATE_TYPE,
        "predicate": {"verdict": "pass", "signature": None},
    }
    env = wrap_dsse(
        stmt,
        signer=lambda pae: hashlib.sha256(pae).digest(),
        keyid="test-key",
    )
    assert env["payloadType"] == "application/vnd.in-toto+json"
    assert len(env["signatures"]) == 1
    assert env["signatures"][0]["keyid"] == "test-key"
    assert unwrap_dsse(env) == stmt


def test_mcp_audit_resource_includes_attestation():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        store = StagingStore(base / "staging")
        server = create_server(store)

        staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1"})
        sid = staged["staging_id"]
        verified = _call(server, "deliver_verify", {"staging_id": sid})
        assert verified["ok"] is True

        audit = json.loads(_read_resource(server, f"deliver://audit/{sid}"))
        att = audit["attestation"]
        assert att["_type"] == IN_TOTO_STATEMENT_TYPE
        assert att["predicateType"] == PREDICATE_TYPE
        assert att["predicate"]["verdict"] == "pass"
        assert "signature" not in att["predicate"]
        assert att["subject"][0]["digest"]["sha256"] == sha256(dxf)


def test_redact_preserves_redacted_subject_uri():
    from cad_deliver.attestation import build_statement

    rep = {
        "verdict": "pass",
        "profile": "GB_T_TIER1",
        "rule_profile": "GB_T_TIER1",
        "counts": {"files": 1, "failures": 0, "warnings": 0, "blocked": 0},
        "files": [
            {
                "path": "redacted://0123456789ab/part.dxf",
                "sha256": "0" * 64,
                "checks": [],
            }
        ],
        "rules": [],
    }
    stmt = build_statement(rep)
    assert stmt["subject"][0]["name"] == "redacted://0123456789ab/part.dxf"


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
    print(f"\nattestation: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
