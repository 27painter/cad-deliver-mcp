"""Which rules run, and what a finding costs.

Two tables, deliberately separate:

    PROFILES         profile -> rule ids to run
    SEVERITY_PROFILES  profile -> code -> severity

Splitting them means "add a standard" and "make this finding block the release"
are independent changes, which is what makes the architecture extensible rather
than merely layered.

LEGACY_COMPAT runs no GB rule at all. That is not an oversight: delivery.json is
a published contract, and dsh-sw-cad 2.2.0 produced it before these rules
existed. Keeping the compatible profile empty is what lets
tests/golden_compare.py demand field-for-field parity. Its severity entries are
still listed, because they document what the same finding would cost if the
profile enabled it — that is the comparison a reader switching profiles wants.
"""

from __future__ import annotations

import difflib
import hashlib
import inspect
import json
from pathlib import Path

from collections.abc import Sequence

from ..core import FIX_HINTS
from ..models import ParsedDrawing, Severity
from .base import (
    BaseStandardRule,
    Evidence,
    RuleContext,
    RulePluginError,
    RuleResult,
    all_rules,
    get_rule,
)
from .codes import ALL_CODES, Code

PROFILES: dict[str, list[str]] = {
    # No GB rules: byte-compatible with dsh-sw-cad 2.2.0.
    "LEGACY_COMPAT": [],
    # Generic checks only, no standard. Behaviourally identical to LEGACY_COMPAT
    # today — the distinction is intent, and it is the name to hang future
    # geometry rules on (closed profiles, zero-length entities) so that callers
    # asking for "geometry only" do not accidentally inherit a standard.
    "GEOMETRY_ONLY": [],
    # The Tier-1 drafting baseline: sheet size, layer taxonomy, title block.
    "GB_T_TIER1": [
        "geo.bbox_degenerate",
        "gb.sheet_size",
        "gb.layer_taxonomy",
        "gb.dim_text",
        "gb.title_block",
    ],
    # Same sheet rule, different standard: proof that a rule is reusable and
    # only the profile decides what runs.
    # Closure is a property of a single-view profile drawing. A multi-view drawing
    # is made of open edge segments by construction, so applying this rule there
    # is not a stricter check, it is a category error. Kept as its own profile so
    # the boundary is architectural rather than a runtime guess.
    "PROFILE_CLOSURE": [
        "gb.closed_profile",
    ],
    "ISO_216_TIER1": [
        "gb.sheet_size",
    ],
}

DEFAULT_PROFILE = "GB_T_TIER1"
_BUILTIN_PROFILES: dict[str, list[str]] = {k: list(v) for k, v in PROFILES.items()}

TOOL_CODES: dict[str, dict[str, str]] = {
    "NOT_APPLICABLE": {
        "severity": "blocked",
        "summary": "Rule precondition did not hold, so the rule abstained instead of passing.",
        "fix": "Supply a complete export satisfying the rule precondition (e.g. paper-space sheet format).",
        "source": "builtin",
    },
    "E_RULE_CRASHED": {
        "severity": "blocked",
        "summary": "A standard rule raised an unexpected exception during verification.",
        "fix": "Report the rule defect or fix the plugin; do not treat the delivery as passed.",
        "source": "builtin",
    },
    "E_FILE_CRASHED": {
        "severity": "error",
        "summary": "An unexpected exception occurred while reading or verifying a file.",
        "fix": "Confirm the file exists, is readable and uncorrupted, and retry verification.",
        "source": "builtin",
    },
    "E_WAIVER_CONFIG": {
        "severity": "blocked",
        "summary": "Waivers TOML file could not be read or failed schema validation.",
        "fix": "Fix the waivers file syntax, dates, reasons, and code/rule names and verify again.",
        "source": "builtin",
    },
    "waiver.config": {
        "severity": "blocked",
        "summary": "Check ID emitted when the waivers configuration is invalid (UNKNOWN).",
        "fix": "Fix the waivers file syntax, dates, reasons, and code/rule names and verify again.",
        "source": "builtin",
    },
    "E_WAIVER_EXPIRED": {
        "severity": "error",
        "summary": "A matching waiver has passed its expiration date; the finding is restored as an error.",
        "fix": "Fix the underlying defect, renew the waiver with a justified future date, or remove it.",
        "source": "builtin",
    },
    "W_WAIVER_STALE": {
        "severity": "warning",
        "summary": "A configured waiver matched no finding during the run (error under --strict-waivers).",
        "fix": "Remove the stale waiver or confirm it is still required.",
        "source": "builtin",
    },
    "E_BASELINE_CONFIG": {
        "severity": "blocked",
        "summary": "Baseline JSON file could not be read or failed schema validation.",
        "fix": "Fix or regenerate the baseline file with 'cad-deliver baseline' and verify again.",
        "source": "builtin",
    },
    "baseline.config": {
        "severity": "blocked",
        "summary": "Check ID emitted when the baseline configuration is invalid (UNKNOWN).",
        "fix": "Fix or regenerate the baseline file with 'cad-deliver baseline' and verify again.",
        "source": "builtin",
    },
    "W_BASELINE_STALE": {
        "severity": "warning",
        "summary": "The baseline rule_profile or ruleset_digest does not match the current run.",
        "fix": "Regenerate the baseline with 'cad-deliver baseline' for the active profile and ruleset.",
        "source": "builtin",
    },
    "E_SPEC_CONFIG": {
        "severity": "blocked",
        "summary": "Delivery spec TOML/JSON file could not be read or failed validation.",
        "fix": "Fix the delivery spec file and verify again.",
        "source": "builtin",
    },
    "spec.config": {
        "severity": "blocked",
        "summary": "Check ID emitted when the delivery specification is invalid (UNKNOWN).",
        "fix": "Fix the delivery spec file and verify again.",
        "source": "builtin",
    },
    "delivery.missing": {
        "severity": "error",
        "summary": "One or more artefact kinds required by --require or --spec were absent.",
        "fix": "Include the missing artefact kind(s) in the delivery target.",
        "source": "builtin",
    },
    "delivery.empty": {
        "severity": "error",
        "summary": "No files were found in the supplied target(s); an empty delivery is never a pass.",
        "fix": "Supply at least one supported CAD artefact.",
        "source": "builtin",
    },
}


def register_profile(name: str, rule_ids: Sequence[str]) -> None:
    """Register or replace a custom profile after verifying every rule_id exists."""
    if not isinstance(name, str) or not name.strip():
        raise RulePluginError(f"profile name must be a non-empty string, got {name!r}")
    registered = all_rules()
    ids = list(rule_ids)
    unknown = [rid for rid in ids if rid not in registered]
    if unknown:
        raise RulePluginError(
            f"profile {name!r} references unknown rule(s): {', '.join(unknown)}"
        )
    PROFILES[name.strip()] = ids


def reset_custom_profiles() -> None:
    """Restore PROFILES to the built-in definitions (used mainly by tests)."""
    PROFILES.clear()
    for k, v in _BUILTIN_PROFILES.items():
        PROFILES[k] = list(v)


SEVERITY_PROFILES: dict[str, dict[str, Severity]] = {
    "LEGACY_COMPAT": {
        # Nothing runs, so these never appear. The values state the intent: in
        # the compatible profile these findings would not block a release.
        Code.SHEET_SIZE.value: Severity.WARNING,
        Code.TITLE_BLOCK.value: Severity.WARNING,
        Code.DIM_ON_WRONG_LAYER.value: Severity.WARNING,
        Code.CONTOUR_ON_ZERO.value: Severity.WARNING,
        Code.LAYER_UNCLASSIFIED.value: Severity.WARNING,
    },
    "GB_T_TIER1": {
        # A drawing that cannot be plotted on the right sheet is not a delivery.
        Code.SHEET_SIZE.value: Severity.ERROR,
        Code.SHEET_SIZE_UNKNOWN.value: Severity.ERROR,
        # Same for a drawing with no title block: nobody can trace it.
        Code.TITLE_BLOCK.value: Severity.ERROR,
        Code.TITLE_BLOCK_BLANK.value: Severity.ERROR,
        # A dimension on the outline layer is the thing a shop actually
        # complains about, so it blocks. An unclassified layer name only warns.
        Code.DIM_ON_WRONG_LAYER.value: Severity.ERROR,
        Code.CONTOUR_ON_ZERO.value: Severity.ERROR,
        Code.LAYER_UNCLASSIFIED.value: Severity.WARNING,
        Code.LAYER_AMBIGUOUS.value: Severity.WARNING,
        Code.CENTER_LINETYPE.value: Severity.WARNING,
        Code.NO_CONTOUR_LAYER.value: Severity.WARNING,
        # A drawing with no extent plots blank; nothing else on it matters.
        Code.BBOX_DEGENERATE.value: Severity.ERROR,
        # A dimension naming a number the part does not have is worse than none.
        Code.DIM_TEXT_MISMATCH.value: Severity.ERROR,
        # An outline that does not close is a plotting defect a shop rejects.
        Code.PROFILE_OPEN.value: Severity.ERROR,
        Code.TITLE_BLOCK_NO_ATTR.value: Severity.WARNING,
        Code.SHEET_NOT_ISO_A.value: Severity.WARNING,
    },
    "ISO_216_TIER1": {
        Code.SHEET_SIZE.value: Severity.ERROR,
        Code.SHEET_SIZE_UNKNOWN.value: Severity.ERROR,
        Code.SHEET_NOT_ISO_A.value: Severity.WARNING,
    },
}


def available_profiles() -> list[str]:
    return sorted(PROFILES)


def context_for(
    profile: str,
    severity_overrides: dict[str, Severity] | None = None,
) -> RuleContext:
    if profile not in PROFILES:
        raise KeyError(f"unknown profile {profile!r}; known: {', '.join(available_profiles())}")
    severities = dict(SEVERITY_PROFILES.get(profile, {}))
    if severity_overrides:
        severities.update(severity_overrides)
    return RuleContext(profile=profile, severities=severities)


def ruleset_digest(
    profile: str,
    severity_overrides: dict[str, Severity] | None = None,
) -> str:
    """Deterministic SHA-256 digest of a profile's rules, thresholds, and severities."""
    if profile not in PROFILES:
        raise KeyError(f"unknown profile {profile!r}; known: {', '.join(available_profiles())}")
    ctx = context_for(profile, severity_overrides=severity_overrides)
    registered = all_rules()
    rule_ids = list(PROFILES[profile])
    rule_meta = []
    for rid in rule_ids:
        cls = registered.get(rid)
        entry = {
            "rule_id": rid,
            "codes": list(cls.codes) if cls else [],
            "thresholds": cls.thresholds if cls else "",
            "version_added": cls.version_added if cls else "",
        }
        if cls is not None and getattr(cls, "source", "builtin") != "builtin":
            src_hash = getattr(cls, "_source_sha256", "")
            if not src_hash:
                src_file = getattr(cls, "_source_file", None)
                if not src_file:
                    try:
                        src_file = inspect.getsourcefile(cls)
                    except TypeError:
                        src_file = None
                try:
                    if src_file and Path(src_file).is_file():
                        src_hash = hashlib.sha256(Path(src_file).read_bytes()).hexdigest()
                    else:
                        src_hash = hashlib.sha256(inspect.getsource(cls).encode("utf-8")).hexdigest()
                except (OSError, TypeError):
                    src_hash = ""
            if src_hash:
                entry["source_sha256"] = src_hash
        rule_meta.append(entry)
    payload = {
        "profile": profile,
        "rule_ids": rule_ids,
        "severities": {k: v.value for k, v in sorted(ctx.severities.items())},
        "rules": rule_meta,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def run_profile(
    drawing: ParsedDrawing,
    profile: str = DEFAULT_PROFILE,
    severity_overrides: dict[str, Severity] | None = None,
) -> list[RuleResult]:
    """Run every rule the profile selects. One failing rule never stops the rest."""
    ctx = context_for(profile, severity_overrides=severity_overrides)
    results: list[RuleResult] = []
    for rule_id in PROFILES[profile]:
        rule: BaseStandardRule = get_rule(rule_id)

        # A rule whose precondition does not hold is not consulted. It reports why
        # it stepped aside, as a non-blocking result, so the record shows the rule
        # ran and abstained rather than silently vanishing from the profile.
        try:
            reason = rule.precondition(drawing)
        except Exception as exc:  # noqa: BLE001 - a precondition must not crash the gate
            reason = f"precondition raised {type(exc).__name__}: {exc}"
        if reason:
            results.append(
                RuleResult(
                    rule_id=rule_id,
                    code="NOT_APPLICABLE",
                    ok=True,
                    severity=Severity.WARNING,
                    detail=f"{rule_id} does not apply to this artefact: {reason}",
                    evidence=[Evidence("name", "rule", rule_id)],
                    applicable=False,
                )
            )
            continue

        try:
            results.extend(rule.check(drawing, ctx))
        except Exception as exc:  # a broken rule must not take the gate down
            results.append(
                RuleResult(
                    rule_id=rule_id,
                    code=f"E_RULE_CRASHED",
                    ok=False,
                    severity=Severity.BLOCKED,
                    detail=f"{rule_id} raised {type(exc).__name__}: {exc}",
                    fix="report this rule as unusable; do not treat the delivery as passed",
                )
            )
    return results


def _severities_for_codes(codes: tuple[str, ...]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for code in codes:
        per_profile: dict[str, str] = {}
        for profile_name, table in SEVERITY_PROFILES.items():
            if code in table:
                per_profile[profile_name] = table[code].value
        if per_profile:
            out[code] = per_profile
    return out


def registry_snapshot() -> list[dict]:
    """What the rules declare about themselves, for docs, CLI, and the paper table."""
    rows = []
    for rule_id, cls in sorted(all_rules().items()):
        codes = tuple(cls.codes)
        code_docs = {
            code: dict(cls.code_docs.get(code, {}))
            for code in codes
        }
        rows.append(
            {
                "rule_id": rule_id,
                "gb_ref": cls.gb_ref,
                "layer": cls.layer,
                "default_severity": cls.default_severity.value,
                "profiles": [p for p, ids in PROFILES.items() if rule_id in ids],
                "codes": list(codes),
                "summary": cls.summary,
                "why": cls.why,
                "precondition": cls.precondition_summary,
                "thresholds": cls.thresholds,
                "evidence_fields": list(cls.evidence_fields),
                "fix": cls.fix_hint,
                "code_docs": code_docs,
                "severities": _severities_for_codes(codes),
                "example_bad": cls.example_bad,
                "example_good": cls.example_good,
                "version_added": cls.version_added,
                "source": cls.source,
            }
        )
    return rows


def rules_catalog() -> dict:
    """Full machine-readable catalog of standard rules, built-in checks, and tool codes."""
    return {
        "rules": registry_snapshot(),
        "checks": [
            {"id": check_id, "fix": hint, "source": "builtin"}
            for check_id, hint in sorted(FIX_HINTS.items())
        ],
        "tool_codes": [
            {"id": code, **meta}
            for code, meta in sorted(TOOL_CODES.items())
        ],
    }


def explain_identifier(ident: str) -> dict | None:
    """Explain a rule_id, machine code (`E_*` / `W_*`), or built-in check ID."""
    target = ident.strip()
    if not target:
        return None
    target_lower = target.lower()

    rows = registry_snapshot()

    # 1. Match rule_id (exact, then case-insensitive)
    for row in rows:
        if row["rule_id"] == target or row["rule_id"].lower() == target_lower:
            return {"kind": "rule", "id": row["rule_id"], **row}

    # 2. Match machine code (exact, then case-insensitive)
    for row in rows:
        for code in row["codes"]:
            if code == target or code.lower() == target_lower:
                cdoc = row["code_docs"].get(code, {})
                return {
                    "kind": "code",
                    "id": code,
                    "code": code,
                    "rule_id": row["rule_id"],
                    "gb_ref": row["gb_ref"],
                    "layer": row["layer"],
                    "default_severity": row["default_severity"],
                    "profiles": list(row["profiles"]),
                    "severities": dict(row["severities"].get(code, {})),
                    "summary": cdoc.get("summary") or row["summary"],
                    "why": row["why"],
                    "precondition": row["precondition"],
                    "thresholds": row["thresholds"],
                    "evidence_fields": list(row["evidence_fields"]),
                    "fix": cdoc.get("fix") or row["fix"],
                    "example_bad": cdoc.get("example_bad") or row["example_bad"],
                    "example_good": cdoc.get("example_good") or row["example_good"],
                    "version_added": row["version_added"],
                    "source": row["source"],
                }

    # 3. Match built-in check ID in FIX_HINTS (exact, then case-insensitive)
    for check_id, hint in sorted(FIX_HINTS.items()):
        if check_id == target or check_id.lower() == target_lower:
            return {
                "kind": "check",
                "id": check_id,
                "summary": f"Built-in file/geometry check `{check_id}`.",
                "fix": hint,
                "source": "builtin",
            }

    # 4. Match synthetic / tool-level codes (exact, then case-insensitive)
    for code, meta in sorted(TOOL_CODES.items()):
        if code == target or code.lower() == target_lower:
            return {
                "kind": "tool_code",
                "id": code,
                "severity": meta["severity"],
                "summary": meta["summary"],
                "fix": meta["fix"],
                "source": meta["source"],
            }

    return None


def suggest_identifiers(ident: str, limit: int = 5) -> list[str]:
    """Return close rule IDs, machine codes, check IDs, or tool codes for a mistyped query."""
    query = ident.strip()
    if not query:
        return []
    candidates = sorted(set(all_rules()) | ALL_CODES | set(FIX_HINTS) | set(TOOL_CODES))
    by_lower = {c.lower(): c for c in candidates}
    q_lower = query.lower()

    matches: list[str] = []
    close = difflib.get_close_matches(q_lower, list(by_lower), n=limit, cutoff=0.45)
    for key in close:
        item = by_lower[key]
        if item not in matches:
            matches.append(item)
    for item in candidates:
        if q_lower in item.lower() and item not in matches:
            matches.append(item)
            if len(matches) >= limit:
                break
    return matches[:limit]


def render_rules_markdown() -> str:
    """Deterministically render `docs/rules.md` from the rule registry."""
    catalog = rules_catalog()
    rules = catalog["rules"]
    checks = catalog["checks"]

    lines: list[str] = [
        "<!-- Auto-generated by scripts/gen_rules_doc.py from cad_deliver.rules.registry. Do not edit by hand. -->",
        "",
        "# Rules & Checks Reference",
        "",
        "This document is generated directly from the `cad-deliver-mcp` rule registry.",
        "Run `cad-deliver rules [--json]` or `cad-deliver explain <CODE|rule_id> [--json]`",
        "from the CLI, or read the `deliver://rules` MCP resource for the same data.",
        "",
        "## Overview",
        "",
        "| Rule ID | Standard | Layer | Default Severity | Profiles | Codes | Source |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rules:
        std = row["gb_ref"] or "—"
        profiles = ", ".join(f"`{p}`" for p in row["profiles"]) or "—"
        codes = ", ".join(f"`{c}`" for c in row["codes"])
        lines.append(
            f"| `{row['rule_id']}` | {std} | `{row['layer']}` | `{row['default_severity']}` | {profiles} | {codes} | `{row['source']}` |"
        )

    lines.extend(["", "## Rule Details", ""])
    for row in rules:
        lines.append(f"### `{row['rule_id']}`")
        lines.append("")
        lines.append(f"- **Standard:** {row['gb_ref'] or 'None (geometry rule)'}")
        lines.append(f"- **Layer:** `{row['layer']}` | **Default Severity:** `{row['default_severity']}` | **Source:** `{row['source']}` | **Version Added:** `{row['version_added']}`")
        lines.append(f"- **Profiles:** {', '.join(f'`{p}`' for p in row['profiles']) or 'None'}")
        lines.append(f"- **Summary:** {row['summary']}")
        if row["why"]:
            lines.append(f"- **Why:** {row['why']}")
        if row["precondition"]:
            lines.append(f"- **Precondition:** {row['precondition']}")
        if row["thresholds"]:
            lines.append(f"- **Thresholds:** {row['thresholds']}")
        if row["evidence_fields"]:
            lines.append("- **Evidence Fields:** " + ", ".join(f"`{f}`" for f in row["evidence_fields"]))
        if row["example_good"] or row["example_bad"]:
            ex_parts = []
            if row["example_good"]:
                ex_parts.append(f"good: `{row['example_good']}`")
            if row["example_bad"]:
                ex_parts.append(f"bad: `{row['example_bad']}`")
            lines.append("- **Examples:** " + "; ".join(ex_parts))
        lines.extend(
            [
                "",
                "| Code | Summary | Fix | Profile Severities |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for code in row["codes"]:
            cdoc = row["code_docs"].get(code, {})
            summary = cdoc.get("summary") or row["summary"]
            fix = cdoc.get("fix") or row["fix"]
            sevs = row["severities"].get(code, {})
            sev_str = ", ".join(f"`{p}={s}`" for p, s in sorted(sevs.items())) or "—"
            lines.append(f"| `{code}` | {summary} | {fix} | {sev_str} |")
        lines.append("")

    lines.extend(
        [
            "## Machine Code Index",
            "",
            "| Code | Rule ID | Summary |",
            "| :--- | :--- | :--- |",
        ]
    )
    code_to_rule: dict[str, tuple[str, str]] = {}
    for row in rules:
        for code in row["codes"]:
            cdoc = row["code_docs"].get(code, {})
            code_to_rule[code] = (row["rule_id"], cdoc.get("summary") or row["summary"])
    for code in sorted(ALL_CODES):
        rule_id, summary = code_to_rule.get(code, ("—", ""))
        lines.append(f"| `{code}` | `{rule_id}` | {summary} |")

    lines.extend(
        [
            "",
            "## Built-in File & Geometry Checks (`FIX_HINTS`)",
            "",
            "| Check ID | Fix Hint | Source |",
            "| :--- | :--- | :--- |",
        ]
    )
    for chk in checks:
        lines.append(f"| `{chk['id']}` | {chk['fix']} | `{chk['source']}` |")

    tool_codes = catalog["tool_codes"]
    lines.extend(
        [
            "",
            "## Synthetic & Tool Codes",
            "",
            "| Code | Severity | Summary | Fix Hint |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for tc in tool_codes:
        lines.append(
            f"| `{tc['id']}` | `{tc['severity']}` | {tc['summary']} | {tc['fix']} |"
        )

    lines.append("")
    return "\n".join(lines)