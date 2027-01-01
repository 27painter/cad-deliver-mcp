"""in-toto Statement v1 attestations and optional DSSE / cosign signing.

Generates a verifiable statement binding each delivered file's SHA-256 digest to
the verdict, rule profile, tool version, ruleset digest, and findings summary.
Without `--sign`, statements are emitted unsigned (no signature field is embedded
in `predicate`). Passing `--sign` invokes external `cosign sign-blob` to write a
detached `<statement>.sig.bundle` alongside the statement (verify with
`cosign verify-blob --bundle <statement>.sig.bundle <statement>`). Programmatic
callers can also wrap statements in DSSE envelopes via `wrap_dsse()`.

This module must never import CAD libraries, `parsers/`, or `pipeline`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .models import Severity
from .rules.registry import ruleset_digest

IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://cad-deliver.dev/verdict/v1"
DSSE_PAYLOAD_TYPE = "application/vnd.in-toto+json"


def _rel_or_name(path: str, base_dir: str | os.PathLike | None = None) -> str:
    if not path:
        return ""
    if path.startswith("redacted://"):
        return path
    try:
        rel = os.path.relpath(path, str(base_dir) if base_dir is not None else os.getcwd())
        return rel.replace("\\", "/")
    except ValueError:
        return Path(path).as_posix()


def _summarize_findings(checks: list[dict], rules: list[dict]) -> list[dict]:
    items: list[dict] = []
    for c in checks:
        if not c.get("ok"):
            items.append(
                {
                    "id": c.get("id"),
                    "severity": c.get("severity"),
                    "file": c.get("file", ""),
                    "detail": c.get("detail", ""),
                }
            )
    for r in rules:
        if not r.get("applicable", True) or not r.get("ok"):
            items.append(
                {
                    "rule": r.get("rule"),
                    "code": r.get("code"),
                    "applicable": r.get("applicable", True),
                    "severity": r.get("severity"),
                    "file": r.get("file", ""),
                    "detail": r.get("detail", ""),
                }
            )
    return items


def build_statement(
    report: dict,
    *,
    severity_overrides: dict[str, Severity] | None = None,
    base_dir: str | os.PathLike | None = None,
) -> dict:
    """Build an unsigned in-toto Statement v1 dict from a `build_report` dict."""
    subjects = [
        {
            "name": _rel_or_name(f.get("path", ""), base_dir),
            "digest": {"sha256": f["sha256"]},
        }
        for f in report.get("files", [])
        if f.get("sha256")
    ]
    rule_profile = report.get("rule_profile") or report.get("profile") or ""
    digest = ""
    if rule_profile:
        try:
            digest = ruleset_digest(rule_profile, severity_overrides=severity_overrides)
        except KeyError:
            digest = ""

    flat_checks = [
        {**c, "file": os.path.basename(f.get("path", ""))}
        for f in report.get("files", [])
        for c in f.get("checks", [])
    ]
    predicate: dict = {
        "verdict": report.get("verdict"),
        "profile": report.get("profile"),
        "rule_profile": rule_profile,
        "tool_version": __version__,
        "ruleset_digest": digest,
        "generated": report.get("generated")
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": dict(report.get("counts") or {}),
        "findings": _summarize_findings(flat_checks, report.get("rules", [])),
        "waived": list(report.get("waived") or []),
        "baselined": list(report.get("baselined") or []),
    }
    if report.get("spec") is not None:
        predicate["spec"] = report["spec"]

    return {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": predicate,
    }


def build_statement_from_record(record: dict) -> dict:
    """Build an unsigned in-toto Statement v1 dict from a `StagingRecord.as_dict()` dict."""
    subjects = [
        {"name": f.get("name", ""), "digest": {"sha256": f["sha256"]}}
        for f in record.get("files", [])
        if f.get("sha256")
    ]
    profile = record.get("profile") or ""
    digest = ""
    if profile:
        try:
            digest = ruleset_digest(profile)
        except KeyError:
            digest = ""

    predicate: dict = {
        "verdict": (record.get("verdict") or "").lower() or None,
        "profile": profile,
        "rule_profile": profile,
        "tool_version": __version__,
        "ruleset_digest": digest,
        "generated": record.get("updated_at")
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": dict(record.get("counts") or {}),
        "findings": _summarize_findings(
            record.get("checks") or [], record.get("rules") or []
        ),
        "waived": list(record.get("waived") or []),
        "baselined": [],
    }
    if record.get("spec_sha256"):
        predicate["spec"] = {
            "source": record.get("spec_path") or "inline",
            "sha256": record["spec_sha256"],
        }

    return {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": predicate,
    }


def verify_statement(
    statement: dict, base_dir: str | os.PathLike | None = None
) -> tuple[bool, list[str]]:
    """Verify statement envelope structure and subject file SHA-256 digests."""
    errors: list[str] = []
    if statement.get("_type") != IN_TOTO_STATEMENT_TYPE:
        errors.append(f"unexpected _type: {statement.get('_type')!r}")
    if statement.get("predicateType") != PREDICATE_TYPE:
        errors.append(f"unexpected predicateType: {statement.get('predicateType')!r}")
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not subjects:
        errors.append("statement has no subjects")
        return False, errors

    root = Path(base_dir) if base_dir is not None else Path.cwd()
    for subj in subjects:
        name = subj.get("name", "")
        expected = (subj.get("digest") or {}).get("sha256", "")
        if not name or not expected:
            errors.append(f"invalid subject entry: {subj!r}")
            continue
        p = Path(name)
        target = p if p.is_absolute() else (root / p)
        if not target.is_file():
            errors.append(f"missing subject file: {name}")
            continue
        h = hashlib.sha256()
        with open(target, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 256), b""):
                h.update(block)
        actual = h.hexdigest()
        if actual != expected:
            errors.append(
                f"digest mismatch for {name}: expected {expected}, got {actual}"
            )
    return not errors, errors


def dsse_pae(payload_type: str, payload: bytes) -> bytes:
    """Compute DSSE Pre-Authentication Encoding (PAE)."""
    pt = payload_type.encode("utf-8")
    return (
        b"DSSEv1 "
        + str(len(pt)).encode("ascii")
        + b" "
        + pt
        + b" "
        + str(len(payload)).encode("ascii")
        + b" "
        + payload
    )


def wrap_dsse(
    statement: dict,
    *,
    signer: Callable[[bytes], bytes] | None = None,
    keyid: str = "",
) -> dict:
    """Wrap an in-toto Statement in a DSSE envelope (signed when `signer` given)."""
    payload = json.dumps(statement, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signatures = []
    if signer is not None:
        sig_bytes = signer(dsse_pae(DSSE_PAYLOAD_TYPE, payload))
        signatures.append(
            {
                "keyid": keyid,
                "sig": base64.b64encode(sig_bytes).decode("ascii"),
            }
        )
    return {
        "payloadType": DSSE_PAYLOAD_TYPE,
        "payload": base64.b64encode(payload).decode("ascii"),
        "signatures": signatures,
    }


def unwrap_dsse(envelope: dict) -> dict:
    """Decode the in-toto Statement payload from a DSSE envelope."""
    if envelope.get("payloadType") != DSSE_PAYLOAD_TYPE:
        raise ValueError(f"unexpected DSSE payloadType: {envelope.get('payloadType')!r}")
    raw = base64.b64decode(envelope["payload"])
    return json.loads(raw.decode("utf-8"))


def save_statement(statement: dict, path: str | os.PathLike) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(statement, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return target.resolve()


def sign_statement_with_cosign(
    statement_path: Path, *, key_path: str | None = None
) -> Path:
    """Sign a statement as a detached bundle using external `cosign sign-blob`.

    Produces `<statement_path>.sig.bundle` without mutating the statement JSON.
    Verify with `cosign verify-blob --bundle <bundle> <statement_path>`.
    """
    cosign = shutil.which("cosign")
    if not cosign:
        raise RuntimeError(
            "cosign not found on PATH; install sigstore cosign to use --sign "
            "(or omit --sign to emit an unsigned in-toto Statement v1)"
        )
    bundle_path = statement_path.with_suffix(statement_path.suffix + ".sig.bundle")
    cmd = [cosign, "sign-blob", "--yes", "--bundle", str(bundle_path)]
    if key_path:
        cmd.extend(["--key", str(key_path)])
    cmd.append(str(statement_path))
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"cosign failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
        )
    return bundle_path
