"""Baseline generation, loading, and fingerprint matching.

Baselines capture legacy debt so existing drawings do not block new changes.
Crucially, matching fingerprints do **NOT** include file SHA-256: editing a
file to fix or add geometry must not turn unrelated legacy findings into new
failures. File SHA-256 values are recorded separately as an audit snapshot.

Like waivers, baselines only apply to **judged ERROR-level failures** — never
to BLOCKED checks or critical rule abstentions (UNKNOWN).

This module must never import CAD libraries, `parsers/`, or `pipeline`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .models import Severity
from .rules.registry import ruleset_digest

DEFAULT_BASELINE_FILENAME = ".cad-deliver-baseline.json"
BASELINE_SCHEMA_VERSION = 1


class BaselineError(ValueError):
    """Raised when a baseline file cannot be read or fails validation."""


@dataclass(frozen=True)
class BaselineEntry:
    file: str
    code: str
    rule: str | None
    fingerprint: str
    relpath: str | None = None


@dataclass
class Baseline:
    schema_version: int
    tool_version: str
    rule_profile: str
    delivery_mode: str
    ruleset_digest: str
    generated: str
    files: dict[str, dict]
    entries: list[BaselineEntry]
    source: str = ""


def finding_fingerprint(
    code: str,
    detail: str,
    evidence: Sequence[dict] = (),
) -> str:
    """Compute a content-based fingerprint for a finding (no file SHA-256)."""
    del code  # kept in signature for caller symmetry; matched separately in key
    loc_parts = sorted(
        f"{ev.get('kind')}:{ev.get('label', '')}={ev.get('value', '')}"
        for ev in evidence
        if ev.get("kind") in ("handle", "location")
    )
    if loc_parts:
        return "|".join(loc_parts)

    fact_parts = [
        f"{ev.get('kind')}:{ev.get('label', '')}={ev.get('value', '')}"
        for ev in evidence
        if ev.get("kind") in ("name", "measured")
    ]
    if fact_parts:
        return "|".join(fact_parts)

    return f"detail:{detail.strip()}"


def baseline_match_key(file_path: str, code: str, fingerprint: str) -> tuple[str, str, str]:
    norm = file_path.replace("\\", "/").lower()
    while norm.startswith("./"):
        norm = norm[2:]
    return (norm, code, fingerprint)


def _relpath(path: str, base_dir: str | None = None) -> str:
    try:
        rel = os.path.relpath(path, base_dir or os.getcwd())
    except ValueError:
        rel = Path(path).as_posix()
    return rel.replace("\\", "/")


def build_baseline(
    verdicts,
    *,
    rule_profile: str,
    delivery_mode: str = "normal",
    severity_overrides: dict[str, Severity] | None = None,
    base_dir: str | None = None,
) -> dict:
    """Build a baseline JSON dict from FileVerdict objects (ERROR findings only)."""
    checked_verdicts = [v for v in verdicts if v.kind != "other"]
    active_verdicts = checked_verdicts if checked_verdicts else list(verdicts)

    files_snapshot: dict[str, dict] = {}
    entries: list[dict] = []

    for v in active_verdicts:
        rel = _relpath(v.path, base_dir)
        files_snapshot[rel] = {"sha256": v.sha256, "kind": v.kind}
        base_name = os.path.basename(v.path)

        for check in v.checks:
            if check.ok or check.severity != Severity.ERROR.value:
                continue
            entries.append(
                {
                    "file": base_name,
                    "relpath": rel,
                    "code": check.ident,
                    "rule": None,
                    "fingerprint": finding_fingerprint(check.ident, check.detail, ()),
                }
            )

        for r in v.rules:
            if not r.applicable or r.ok or r.severity is not Severity.ERROR:
                continue
            ev_dicts = [e.__dict__ for e in r.evidence]
            entries.append(
                {
                    "file": base_name,
                    "relpath": rel,
                    "code": r.code,
                    "rule": r.rule_id,
                    "fingerprint": finding_fingerprint(r.code, r.detail, ev_dicts),
                }
            )

    return {
        "schema_version": BASELINE_SCHEMA_VERSION,
        "tool_version": __version__,
        "rule_profile": rule_profile,
        "delivery_mode": delivery_mode,
        "ruleset_digest": ruleset_digest(rule_profile, severity_overrides=severity_overrides),
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": files_snapshot,
        "entries": entries,
    }


def save_baseline(data: dict, path: str | os.PathLike) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return target.resolve()


def load_baseline(path: str | os.PathLike) -> Baseline:
    target = Path(path)
    source = str(target.resolve()) if target.exists() else str(target)
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise BaselineError(f"cannot read baseline file {target}: {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BaselineError(f"invalid JSON in baseline file {target}: {exc}") from exc

    if not isinstance(data, dict):
        raise BaselineError(f"baseline file {target}: root must be a JSON object")

    for req in ("rule_profile", "ruleset_digest", "entries"):
        if req not in data:
            raise BaselineError(f"baseline file {target}: missing required key {req!r}")

    if not isinstance(data["rule_profile"], str) or not data["rule_profile"].strip():
        raise BaselineError(f"baseline file {target}: 'rule_profile' must be a non-empty string")
    if not isinstance(data["ruleset_digest"], str) or not data["ruleset_digest"].strip():
        raise BaselineError(f"baseline file {target}: 'ruleset_digest' must be a non-empty string")
    if not isinstance(data["entries"], list):
        raise BaselineError(f"baseline file {target}: 'entries' must be a list")

    entries: list[BaselineEntry] = []
    for idx, item in enumerate(data["entries"], start=1):
        if not isinstance(item, dict):
            raise BaselineError(f"baseline entry #{idx}: must be an object")
        for key in ("file", "code", "fingerprint"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise BaselineError(f"baseline entry #{idx}: {key!r} must be a non-empty string")
        rule = item.get("rule")
        if rule is not None and not isinstance(rule, str):
            raise BaselineError(f"baseline entry #{idx}: 'rule' must be a string or null")
        relpath = item.get("relpath")
        if relpath is not None and not isinstance(relpath, str):
            raise BaselineError(f"baseline entry #{idx}: 'relpath' must be a string or null")
        norm_rel = relpath.replace("\\", "/") if relpath else None
        entries.append(
            BaselineEntry(
                file=item["file"],
                code=item["code"],
                rule=rule,
                fingerprint=item["fingerprint"],
                relpath=norm_rel,
            )
        )

    return Baseline(
        schema_version=int(data.get("schema_version", BASELINE_SCHEMA_VERSION)),
        tool_version=str(data.get("tool_version", "")),
        rule_profile=data["rule_profile"],
        delivery_mode=str(data.get("delivery_mode", "normal")),
        ruleset_digest=data["ruleset_digest"],
        generated=str(data.get("generated", "")),
        files=dict(data.get("files") or {}),
        entries=entries,
        source=source,
    )
