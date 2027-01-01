"""Machine-readable renderers for delivery reports.

This module sits purely on top of the dict returned by `cli.build_report`. It
must never import CAD libraries, `parsers/`, or `pipeline`, so formatting stays
decoupled from parsing and judgement.

Three-state verdict semantics are preserved across every format:

    FAIL     -> error / ::error / <failure>
    WARNING  -> warning / ::warning / <system-out>
    UNKNOWN  -> error (never note) / ::error with UNKNOWN / <error> (never skipped)

BLOCKED checks and critical rule abstentions are deliberately rendered at error
severity in SARIF and GitHub annotations and as `<error>` in JUnit: UNKNOWN is
not a pass, and CI viewers must not hide it behind `note` or `skipped`.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .core import CRITICAL_RULES, FIX_HINTS
from .rules.registry import registry_snapshot

SARIF_SCHEMA_URI = (
    "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json"
)
SARIF_VERSION = "2.1.0"
TOOL_NAME = "cad-deliver-mcp"
TOOL_INFO_URI = "https://github.com/27painter/cad-deliver-mcp"

_VERDICT_LABEL = {
    "fail": "FAIL",
    "warning": "WARNING",
    "unknown": "UNKNOWN",
}


@dataclass(frozen=True)
class _Finding:
    category: str  # "fail" | "warning" | "unknown"
    code: str
    detail: str
    file_path: str | None
    fix: str | None = None
    evidence: list[dict] = field(default_factory=list)
    source_rule: str | None = None
    abstained: bool = False
    blocked: bool = False


def _relpath(path: str, base_dir: str | None = None) -> str:
    try:
        rel = os.path.relpath(path, base_dir or os.getcwd())
    except ValueError:
        rel = Path(path).as_posix()
    return rel.replace("\\", "/")


def _active_files(report: dict) -> list[dict]:
    files = report.get("files", [])
    has_checked = any(f.get("kind") != "other" for f in files)
    return [
        f
        for f in files
        if not (f.get("kind") == "other" and has_checked and not f.get("checks"))
    ]


def _severity_to_category(severity: str | None) -> tuple[str, bool]:
    if severity == "warning":
        return "warning", False
    if severity == "blocked":
        return "unknown", True
    return "fail", False


def _extract_findings(report: dict) -> list[_Finding]:
    files = report.get("files", [])
    active_files = _active_files(report)

    known_paths = {f["path"] for f in files if "path" in f}
    by_basename: dict[str, str] = {}
    for f in active_files:
        path = f.get("path", "")
        if path:
            by_basename.setdefault(os.path.basename(path), path)
    for f in files:
        path = f.get("path", "")
        if path:
            by_basename.setdefault(os.path.basename(path), path)

    rules_by_path: dict[str, list[dict]] = {}
    for r in report.get("rules", []):
        raw_file = r.get("path") or r.get("file") or ""
        resolved = raw_file if raw_file in known_paths else by_basename.get(raw_file, raw_file)
        rules_by_path.setdefault(resolved, []).append(r)

    suppressed_keys: Counter[tuple[str, str, str]] = Counter()
    for entry in (*report.get("waived", []), *report.get("baselined", [])):
        raw_p = entry.get("path") or entry.get("file") or ""
        resolved_p = raw_p if raw_p in known_paths else by_basename.get(raw_p, raw_p)
        suppressed_keys[(resolved_p, entry.get("code") or "", entry.get("detail") or "")] += 1

    findings: list[_Finding] = []
    for f in active_files:
        file_path = f.get("path")
        if f.get("crashed"):
            findings.append(
                _Finding(
                    category="fail",
                    code="E_FILE_CRASHED",
                    detail=f"verification crashed: {f['crashed']}",
                    file_path=file_path,
                    fix="confirm the file exists, is readable, and retry",
                )
            )
        for check in f.get("checks", []):
            if check.get("ok"):
                continue
            check_id = check.get("id", "check")
            detail = check.get("detail", "")
            category, blocked = _severity_to_category(check.get("severity"))
            skey = (file_path or "", check_id, detail)
            if category == "fail" and suppressed_keys[skey] > 0:
                suppressed_keys[skey] -= 1
                continue
            findings.append(
                _Finding(
                    category=category,
                    code=check_id,
                    detail=detail,
                    file_path=file_path,
                    fix=FIX_HINTS.get(check_id),
                    blocked=blocked,
                )
            )

        file_rules = rules_by_path.get(file_path or "", [])
        all_rules_abstained = bool(file_rules) and all(
            not r.get("applicable", True) for r in file_rules
        )
        for r in file_rules:
            rule_id = r.get("rule")
            if r.get("applicable", True):
                if r.get("ok"):
                    continue
                code = r.get("code") or rule_id or "rule"
                detail = r.get("detail", "")
                category, blocked = _severity_to_category(r.get("severity"))
                skey = (file_path or "", code, detail)
                if category == "fail" and suppressed_keys[skey] > 0:
                    suppressed_keys[skey] -= 1
                    continue
                findings.append(
                    _Finding(
                        category=category,
                        code=code,
                        detail=detail,
                        file_path=file_path,
                        fix=r.get("fix"),
                        evidence=list(r.get("evidence") or []),
                        source_rule=rule_id,
                        blocked=blocked,
                    )
                )
            elif rule_id in CRITICAL_RULES or all_rules_abstained:
                findings.append(
                    _Finding(
                        category="unknown",
                        code=rule_id or r.get("code") or "NOT_APPLICABLE",
                        detail=r.get("detail", ""),
                        file_path=file_path,
                        fix=r.get("fix"),
                        evidence=list(r.get("evidence") or []),
                        source_rule=rule_id,
                        abstained=True,
                        blocked=True,
                    )
                )

    for wi in (
        *report.get("waiver_issues", []),
        *report.get("baseline_issues", []),
        *report.get("spec_issues", []),
    ):
        sev = wi.get("severity")
        category, blocked = _severity_to_category(sev)
        code = (
            wi.get("id")
            if sev == "blocked"
            else wi.get("code") or wi.get("id") or "config.issue"
        )
        findings.append(
            _Finding(
                category=category,
                code=str(code),
                detail=wi.get("detail", ""),
                file_path=None,
                fix=(
                    "fix the waivers file and verify again"
                    if code == "waiver.config"
                    else "fix or regenerate the baseline file and verify again"
                    if code == "baseline.config"
                    else "fix the delivery spec file and verify again"
                    if code == "spec.config"
                    else "regenerate the baseline with 'cad-deliver baseline'"
                    if code == "W_BASELINE_STALE"
                    else "renew or remove the expired waiver"
                    if code == "E_WAIVER_EXPIRED"
                    else "remove the stale waiver or confirm it is still needed"
                    if code == "W_WAIVER_STALE"
                    else None
                ),
                blocked=blocked,
            )
        )

    for kind in report.get("missing", []):
        findings.append(
            _Finding(
                category="fail",
                code="delivery.missing",
                detail=f"required artefact kind missing: {kind}",
                file_path=None,
                fix=f"include a {kind} artefact in the delivery",
            )
        )

    if not files and report.get("verdict") == "fail":
        findings.append(
            _Finding(
                category="fail",
                code="delivery.empty",
                detail="no files found in target(s); an empty delivery is never a pass",
                file_path=None,
                fix="supply at least one supported CAD artefact",
            )
        )

    return findings


def _build_sarif_rules(report: dict, findings: list[_Finding]) -> list[dict]:
    meta_by_rule = {row["rule_id"]: row for row in registry_snapshot()}
    descriptors: dict[str, dict] = {}
    blocked_codes = {f.code for f in findings if f.blocked or f.category == "unknown"}

    def ensure_rule(
        code: str,
        *,
        short_desc: str,
        full_desc: str,
        level: str,
        help_text: str | None = None,
        properties: dict | None = None,
        unknown_is_not_pass: bool = False,
    ) -> None:
        if code in descriptors:
            existing = descriptors[code]
            if unknown_is_not_pass:
                existing["defaultConfiguration"] = {"level": "error"}
                props = existing.setdefault("properties", {})
                props["unknown_is_not_pass"] = True
                desc = existing["fullDescription"]["text"]
                if "UNKNOWN is not a pass" not in desc:
                    existing["fullDescription"]["text"] = f"{desc} UNKNOWN is not a pass."
            return

        if unknown_is_not_pass:
            level = "error"
            if "UNKNOWN is not a pass" not in full_desc:
                full_desc = f"{full_desc} UNKNOWN is not a pass."

        entry: dict = {
            "id": code,
            "shortDescription": {"text": short_desc},
            "fullDescription": {"text": full_desc},
            "defaultConfiguration": {"level": level},
        }
        if help_text:
            entry["help"] = {"text": help_text}
        props = dict(properties or {})
        if unknown_is_not_pass:
            props["unknown_is_not_pass"] = True
        if props:
            entry["properties"] = props
        descriptors[code] = entry

    # 1. Rule codes emitted in report["rules"]
    for r in report.get("rules", []):
        if not r.get("applicable", True):
            continue
        code = r.get("code") or r.get("rule") or "rule"
        rule_id = r.get("rule")
        meta = meta_by_rule.get(rule_id or "", {})
        sev = r.get("severity") or meta.get("default_severity") or "error"
        is_unknown = code == "NOT_APPLICABLE" or sev == "blocked" or code in blocked_codes
        level = "warning" if (sev == "warning" and not is_unknown) else "error"

        if code == "NOT_APPLICABLE":
            short_desc = "Critical rule abstained (NOT_APPLICABLE)"
            full_desc = (
                "A critical drafting-standard rule could not evaluate this artefact because its "
                "preconditions did not hold. UNKNOWN is not a pass."
            )
        else:
            short_desc = f"{rule_id} ({code})" if rule_id else code
            gb_ref = meta.get("gb_ref")
            full_desc = (
                f"Standard rule {rule_id} ({gb_ref}) check {code}."
                if (rule_id and gb_ref)
                else f"Rule {rule_id} check {code}."
                if rule_id
                else f"Verification rule {code}."
            )

        props: dict = {}
        if rule_id:
            props["rule_id"] = rule_id
        if meta.get("gb_ref") is not None:
            props["gb_ref"] = meta["gb_ref"]
        props["severity"] = sev
        if meta.get("profiles") is not None:
            props["profiles"] = list(meta["profiles"])

        ensure_rule(
            code,
            short_desc=short_desc,
            full_desc=full_desc,
            level=level,
            help_text=r.get("fix"),
            properties=props,
            unknown_is_not_pass=is_unknown,
        )

    # 2. Check IDs seen in report["files"][i]["checks"]
    for f in report.get("files", []):
        for check in f.get("checks", []):
            check_id = check.get("id")
            if not check_id:
                continue
            sev = check.get("severity") or "error"
            is_unknown = sev == "blocked" or check_id in blocked_codes
            level = "warning" if (sev == "warning" and not is_unknown) else "error"
            hint = FIX_HINTS.get(check_id)
            if is_unknown:
                full_desc = (
                    f"Offline delivery check {check_id} could not inspect the file and reported "
                    "BLOCKED. UNKNOWN is not a pass."
                )
            else:
                full_desc = f"Offline delivery check {check_id}."
            ensure_rule(
                check_id,
                short_desc=check_id,
                full_desc=full_desc,
                level=level,
                help_text=hint,
                properties={"severity": sev},
                unknown_is_not_pass=is_unknown,
            )

    # 3. Any synthetic codes referenced by findings (e.g. delivery.missing / delivery.empty)
    synthetic_desc = {
        "NOT_APPLICABLE": (
            "Critical rule abstained (NOT_APPLICABLE)",
            "A critical drafting-standard rule could not evaluate this artefact because its "
            "preconditions did not hold. UNKNOWN is not a pass.",
            True,
        ),
        "E_FILE_CRASHED": (
            "File verification crashed",
            "An unexpected exception occurred while reading or verifying this file.",
            False,
        ),
        "delivery.missing": (
            "Required artefact kind missing",
            "One or more artefact kinds required by --require were absent from the delivery.",
            False,
        ),
        "delivery.empty": (
            "Empty delivery",
            "No files were found in the supplied target(s); an empty delivery is never a pass.",
            False,
        ),
        "waiver.config": (
            "Invalid waiver configuration",
            "The waivers file could not be loaded or failed schema validation. UNKNOWN is not a pass.",
            True,
        ),
        "E_WAIVER_EXPIRED": (
            "Expired waiver",
            "A waiver matching a finding has passed its expiration date; the finding is restored as an error.",
            False,
        ),
        "W_WAIVER_STALE": (
            "Stale waiver",
            "A configured waiver matched no finding during this run.",
            False,
        ),
        "baseline.config": (
            "Invalid baseline configuration",
            "The baseline file could not be loaded or failed validation. UNKNOWN is not a pass.",
            True,
        ),
        "W_BASELINE_STALE": (
            "Stale baseline",
            "The baseline rule_profile or ruleset_digest does not match the current run.",
            False,
        ),
        "spec.config": (
            "Invalid delivery spec",
            "The delivery spec could not be loaded or failed validation. UNKNOWN is not a pass.",
            True,
        ),
    }
    for finding in findings:
        is_unknown = finding.blocked or finding.category == "unknown"
        if finding.code in synthetic_desc:
            short_desc, full_desc, syn_unknown = synthetic_desc[finding.code]
            ensure_rule(
                finding.code,
                short_desc=short_desc,
                full_desc=full_desc,
                level="warning" if (finding.category == "warning" and not is_unknown) else "error",
                help_text=finding.fix,
                properties={"severity": "blocked" if (is_unknown or syn_unknown) else finding.category},
                unknown_is_not_pass=is_unknown or syn_unknown,
            )
        elif finding.abstained and finding.code in meta_by_rule:
            meta = meta_by_rule[finding.code]
            gb_ref = meta.get("gb_ref")
            props = {
                "rule_id": finding.code,
                "severity": "blocked",
                "abstained": True,
            }
            if gb_ref is not None:
                props["gb_ref"] = gb_ref
            if meta.get("profiles") is not None:
                props["profiles"] = list(meta["profiles"])
            std_label = f" ({gb_ref})" if gb_ref else ""
            ensure_rule(
                finding.code,
                short_desc=f"{finding.code} abstained (UNKNOWN)",
                full_desc=(
                    f"Standard rule {finding.code}{std_label} could not evaluate this artefact "
                    "because its preconditions did not hold. UNKNOWN is not a pass."
                ),
                level="error",
                help_text=finding.fix or meta.get("fix"),
                properties=props,
                unknown_is_not_pass=True,
            )
        else:
            ensure_rule(
                finding.code,
                short_desc=finding.code,
                full_desc=f"Verification finding {finding.code}.",
                level="warning" if (finding.category == "warning" and not is_unknown) else "error",
                help_text=finding.fix,
                properties={"severity": "blocked" if is_unknown else finding.category},
                unknown_is_not_pass=is_unknown,
            )

    return list(descriptors.values())


def to_sarif(report: dict, *, base_dir: str | None = None) -> dict:
    """Render a `build_report` dict as a SARIF 2.1.0 document dict."""
    findings = _extract_findings(report)
    rules = _build_sarif_rules(report, findings)
    rule_index_by_id = {rule["id"]: idx for idx, rule in enumerate(rules)}

    results: list[dict] = []
    for f in findings:
        level = "warning" if f.category == "warning" else "error"
        message_text = f"UNKNOWN: {f.detail}" if f.category == "unknown" else f.detail
        props: dict = {
            "verdict": _VERDICT_LABEL[f.category],
            "blocked": f.blocked,
        }
        if f.abstained:
            props["abstained"] = True
        if f.source_rule:
            props["rule_id"] = f.source_rule
        if f.fix:
            props["fix"] = f.fix

        result: dict = {
            "ruleId": f.code,
            "ruleIndex": rule_index_by_id[f.code],
            "level": level,
            "message": {"text": message_text},
            "properties": props,
        }
        if f.file_path is not None:
            logical_locations = []
            for ev in f.evidence:
                kind = ev.get("kind")
                if kind not in ("location", "handle"):
                    continue
                val = str(ev.get("value", ""))
                label = str(ev.get("label", "")).strip()
                logical_locations.append(
                    {
                        "name": val,
                        "fullyQualifiedName": f"{label}: {val}" if label else val,
                        "kind": kind,
                    }
                )
            result["locations"] = [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": _relpath(f.file_path, base_dir)}
                    },
                    "logicalLocations": logical_locations,
                }
            ]
        results.append(result)

    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": __version__,
                        "informationUri": TOOL_INFO_URI,
                        "rules": rules,
                    }
                },
                "results": results,
                "properties": {
                    "verdict": report.get("verdict"),
                    "profile": report.get("profile"),
                    "rule_profile": report.get("rule_profile"),
                    "delivery_mode": report.get("delivery_mode"),
                    "counts": dict(report.get("counts") or {}),
                },
            }
        ],
    }


def _escape_gh_property(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def _escape_gh_message(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def to_github(report: dict, *, base_dir: str | None = None) -> str:
    """Render a `build_report` dict as GitHub Actions workflow annotations.

    DXF/CAD files have no source line numbers, so `line=` is omitted rather than
    fabricating a fake number. Both FAIL and UNKNOWN emit `::error`.
    """
    lines: list[str] = []
    for f in _extract_findings(report):
        command = "warning" if f.category == "warning" else "error"
        props: list[str] = []
        if f.file_path is not None:
            props.append(f"file={_escape_gh_property(_relpath(f.file_path, base_dir))}")
        props.append(f"title={_escape_gh_property(f.code)}")

        msg = f"UNKNOWN: {f.detail}" if f.category == "unknown" else f.detail
        if f.fix:
            msg = f"{msg} [{f.fix}]"
        lines.append(f"::{command} {','.join(props)}::{_escape_gh_message(msg)}")
    return "\n".join(lines)


def _format_junit_line(f: _Finding) -> str:
    prefix = f"UNKNOWN {f.code}" if f.category == "unknown" else f.code
    line = f"{prefix}: {f.detail}"
    if f.fix:
        line = f"{line} [{f.fix}]"
    return line


def to_junit(report: dict, *, base_dir: str | None = None) -> str:
    """Render a `build_report` dict as JUnit XML.

    FAIL maps to `<failure>` and UNKNOWN (blocked or critical abstention) maps
    to `<error>` — never `<skipped>`, because CI systems typically treat skipped
    tests as passing.
    """
    rule_profile = str(report.get("rule_profile") or report.get("profile") or TOOL_NAME)
    files = report.get("files", [])
    active_files = _active_files(report)
    findings = _extract_findings(report)

    findings_by_path: dict[str | None, list[_Finding]] = {}
    for finding in findings:
        findings_by_path.setdefault(finding.file_path, []).append(finding)

    suite = ET.Element(
        "testsuite",
        {
            "name": TOOL_NAME,
            "tests": "0",
            "failures": "0",
            "errors": "0",
            "skipped": "0",
        },
    )
    props_el = ET.SubElement(suite, "properties")
    for key in ("verdict", "profile", "rule_profile", "delivery_mode"):
        val = report.get(key)
        if val is not None:
            ET.SubElement(props_el, "property", {"name": key, "value": str(val)})

    tests = 0
    failures = 0
    errors = 0

    for f in active_files:
        tests += 1
        file_path = f.get("path", "")
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": rule_profile, "name": _relpath(file_path, base_dir)},
        )
        items = findings_by_path.get(file_path, [])
        fails = [i for i in items if i.category == "fail"]
        unknowns = [i for i in items if i.category == "unknown"]
        warnings = [i for i in items if i.category == "warning"]

        if fails:
            failures += 1
            body = "\n".join(_format_junit_line(i) for i in fails)
            el = ET.SubElement(
                tc,
                "failure",
                {"type": "FAIL", "message": _format_junit_line(fails[0])},
            )
            el.text = body
            if unknowns:
                sys_err = ET.SubElement(tc, "system-err")
                sys_err.text = "\n".join(_format_junit_line(i) for i in unknowns)
        elif unknowns:
            errors += 1
            body = "\n".join(_format_junit_line(i) for i in unknowns)
            el = ET.SubElement(
                tc,
                "error",
                {"type": "UNKNOWN", "message": _format_junit_line(unknowns[0])},
            )
            el.text = body

        if warnings:
            sys_out = ET.SubElement(tc, "system-out")
            sys_out.text = "\n".join(_format_junit_line(i) for i in warnings)

    for wi in findings_by_path.get(None, []):
        if wi.code in ("delivery.missing", "delivery.empty"):
            continue
        tests += 1
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": rule_profile, "name": wi.code},
        )
        if wi.category == "fail":
            failures += 1
            el = ET.SubElement(
                tc,
                "failure",
                {"type": "FAIL", "message": _format_junit_line(wi)},
            )
            el.text = _format_junit_line(wi)
        elif wi.category == "unknown":
            errors += 1
            el = ET.SubElement(
                tc,
                "error",
                {"type": "UNKNOWN", "message": _format_junit_line(wi)},
            )
            el.text = _format_junit_line(wi)
        else:
            sys_out = ET.SubElement(tc, "system-out")
            sys_out.text = _format_junit_line(wi)

    for kind in report.get("missing", []):
        tests += 1
        failures += 1
        msg = f"required artefact kind missing: {kind}"
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": rule_profile, "name": f"delivery.missing.{kind}"},
        )
        el = ET.SubElement(tc, "failure", {"type": "FAIL", "message": msg})
        el.text = f"delivery.missing: {msg} [include a {kind} artefact in the delivery]"

    if not files and report.get("verdict") == "fail":
        tests += 1
        failures += 1
        msg = "no files found in target(s); an empty delivery is never a pass"
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": rule_profile, "name": "delivery.empty"},
        )
        el = ET.SubElement(tc, "failure", {"type": "FAIL", "message": msg})
        el.text = f"delivery.empty: {msg} [supply at least one supported CAD artefact]"

    suite.set("tests", str(tests))
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    suite.set("skipped", "0")

    ET.indent(suite, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suite, encoding="unicode")
