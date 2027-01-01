"""Command line entry point.

This module contains no verification logic on purpose. Every judgement comes
from `pipeline.verify_file`, so the CLI and the MCP server cannot drift apart:
there is one definition of "verified" and both call it.

Exit codes:

    0  PASS     every check ran and passed
    1  FAIL     something ran and failed
    2  UNKNOWN  something could not run, so the delivery was not judged

Two meanings share `--profile`, and they are resolved here rather than in the
kernel:

    LEGACY_COMPAT / GB_T_TIER1 / GEOMETRY_ONLY   which standard rules run
    normal / half                                the half-delivery value table

`normal` and `half` are kept because `dsh-sw-cad deliver --profile half` is a
published interface; they select the legacy rule set plus the value-table check,
which is exactly what that command meant before the rule layer existed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .core import KIND_BY_EXT
from .models import Verdict
from .pipeline import summarize, verify_file
from .report_formats import to_github, to_junit, to_sarif
from .rules import (
    available_profiles,
    explain_identifier,
    rules_catalog,
    suggest_identifiers,
)
from .waivers import (
    DEFAULT_WAIVERS_FILENAME,
    Waiver,
    WaiverConfigError,
    discover_waivers,
    load_waivers,
)

# Rules first, then the two delivery modes kept for compatibility.
PROFILE_CHOICES = [
    "LEGACY_COMPAT",
    "GB_T_TIER1",
    "GEOMETRY_ONLY",
    "normal",
    "half",
]
FORMAT_CHOICES = ("tty", "json", "sarif", "junit", "github")
DEFAULT_PROFILE = "LEGACY_COMPAT"
DELIVERY_MODES = {"normal", "half"}

EXIT_CODES = {Verdict.PASS: 0, Verdict.FAIL: 1, Verdict.UNKNOWN: 2}


def resolve_profile(value: str) -> tuple[str, str]:
    """Split the CLI value into (rule profile, delivery mode).

    `normal` / `half` predate the rule layer and mean "legacy rules, with or
    without the value table". Keeping the mapping here means the kernel never
    has to know about a historical spelling.
    """
    if value in DELIVERY_MODES:
        return "LEGACY_COMPAT", value
    if value not in available_profiles():
        raise SystemExit(
            f"unknown profile {value!r}; choose from {', '.join(PROFILE_CHOICES)}"
        )
    return value, "normal"


def classify(path: str) -> str | None:
    name = os.path.basename(path).lower()
    if name.endswith("review_report.json") or name == "review.json":
        return "report"
    return KIND_BY_EXT.get(os.path.splitext(name)[1])


def collect(targets: list[str]) -> list[str]:
    files: list[str] = []
    waivers_lower = DEFAULT_WAIVERS_FILENAME.lower()
    for target in targets:
        if os.path.isdir(target):
            for root, _dirs, names in os.walk(target):
                for name in names:
                    if name.lower() == waivers_lower:
                        continue
                    files.append(os.path.join(root, name))
        elif os.path.isfile(target):
            files.append(target)
        else:
            raise SystemExit(f"nothing at {target}")
    return sorted(set(files))


def build_report(
    verdicts,
    profile_value: str,
    rule_profile: str,
    delivery_mode: str,
    targets: list[str],
    required: list[str],
    *,
    waivers: list[Waiver] | None = None,
    waiver_error: str | None = None,
    strict_waivers: bool = False,
    today: date | None = None,
) -> dict:
    """Assemble the delivery.json shape dsh-sw-cad 2.2.0 produced, plus rules.

    The legacy keys keep their names and meanings (`failures` is still the count
    of error-severity findings, `blocked` still the count of checks that could
    not run) because reports already saved elsewhere must stay readable.
    """
    summary = summarize(
        verdicts,
        required=required,
        waivers=waivers,
        waiver_error=waiver_error,
        strict_waivers=strict_waivers,
        today=today,
    )
    checked_verdicts = [v for v in verdicts if v.kind != "other"]

    rules = []
    for file_verdict in verdicts:
        for result in file_verdict.rules:
            entry = result.as_dict()
            entry["file"] = os.path.basename(file_verdict.path)
            rules.append(entry)

    if delivery_mode == "half":
        not_checked = [
            "审签（设计/校对/审核/批准）",
            "尺寸链闭合",
            "零件可加工性",
            "选型是否正确（只核对取值在标准表内）",
        ]
    else:
        not_checked = [
            "审签（设计/校对/审核/批准）",
            "尺寸链闭合",
            "零件可加工性",
            "标准取值是否在表内（half 模式才核对）",
        ]

    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "profile": profile_value,
        "rule_profile": rule_profile,
        "delivery_mode": delivery_mode,
        "targets": [os.path.abspath(t) for t in targets],
        "verdict": summary.verdict.value.lower(),
        "required": required,
        "missing": summary.missing,
        "not_checked": not_checked,
        "counts": summary.counts,
        "blocked": summary.blocked,
        "waived": summary.waived,
        "waiver_issues": summary.waiver_issues,
        "rules": rules,
        "files": [
            {
                "path": v.path,
                "kind": v.kind,
                "bytes": v.bytes,
                "sha256": v.sha256,
                "checks": [] if (v.kind == "other" and checked_verdicts) else [c.as_dict() for c in v.checks],
            }
            for v in verdicts
        ],
    }


def _stdout(line: str = "") -> None:
    """Write directly to sys.stdout so importing server.py cannot redirect CLI output."""
    sys.stdout.write(f"{line}\n")


def _print_report(
    report: dict, verdicts, quiet: bool, *, show_suppressed: bool = False
) -> None:
    if quiet:
        pass
    else:
        has_checked = any(v.kind != "other" for v in verdicts)
        for file_verdict in verdicts:
            if file_verdict.kind == "other" and has_checked:
                continue
            _stdout(f"{file_verdict.kind:<8} {os.path.basename(file_verdict.path)}  {file_verdict.bytes} B")
            for check in file_verdict.checks:
                mark = "ok  "
                if not check.ok:
                    mark = {"warning": "warn", "blocked": "BLOCK"}.get(check.severity, "FAIL")
                _stdout(f"  {mark} {check.ident:<22} {check.detail}")
            for result in file_verdict.rules:
                mark = "ok  " if result.ok else result.severity.value.upper()
                _stdout(f"  {mark} {result.code:<22} {result.detail}")

        if report["missing"]:
            _stdout(f"\nmissing: {', '.join(report['missing'])}")

        if report.get("waiver_issues"):
            _stdout("\nwaiver issues:")
            for issue in report["waiver_issues"]:
                mark = {"warning": "warn", "blocked": "BLOCK"}.get(
                    issue.get("severity"), "FAIL"
                )
                label = issue.get("id") or issue.get("code") or "waiver"
                _stdout(f"  {mark} {label:<22} {issue.get('detail', '')}")

        if show_suppressed and report.get("waived"):
            _stdout("\nwaived:")
            for entry in report["waived"]:
                owner = f" [{entry['owner']}]" if entry.get("owner") else ""
                _stdout(
                    f"  waived {entry.get('code', ''):<22} {entry.get('file', '')}  "
                    f"reason={entry.get('reason', '')}{owner} (expires {entry.get('expires', '')})"
                )

    # The profile line is always printed, including for `normal`: it is part of
    # the output dsh-sw-cad already emits, and dropping it would break anything
    # that greps the verdict block.
    profile_line = f"profile: {report['delivery_mode']}"
    if report["delivery_mode"] == "half":
        profile_line += (
            "  (values must come from cad_deliver/standards.json; 审签 and 尺寸链 still need a human)"
        )
    _stdout(profile_line)
    counts = report["counts"]
    waived_part = f", {counts['waived']} waived" if counts.get("waived", 0) else ""
    _stdout(
        f"verdict: {report['verdict']}  ({counts['failures']} failure(s), "
        f"{counts['warnings']} warning(s), {counts['blocked']} not checked{waived_part})  -> {report['_out']}"
    )
    if report["verdict"] == "unknown":
        if counts["blocked"]:
            if any(entry.get("id") == "waiver.config" for entry in report.get("blocked", [])):
                _stdout(
                    "unknown is not a pass: waiver configuration is invalid, "
                    "so the delivery was not judged."
                )
            elif all(entry.get("id") == "file.kind" for entry in report.get("blocked", [])):
                _stdout(
                    "unknown is not a pass: none of the files matched a supported CAD format, "
                    "so nothing was inspected."
                )
            else:
                _stdout(
                    "unknown is not a pass: a reader this check needs was missing, so part of the "
                    "delivery was never examined. Install the dependency (or run deliver with the venv "
                    "interpreter) and judge again."
                )
        else:
            _stdout(
                "unknown is not a pass: one or more critical standard rules abstained because "
                "their preconditions did not hold, so the delivery was not judged."
            )


def _cmd_rules(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cad-deliver rules",
        description="List all registered standard rules and built-in checks.",
    )
    parser.add_argument("--json", action="store_true", help="output the catalog as JSON")
    args = parser.parse_args(argv)

    catalog = rules_catalog()
    if args.json:
        _stdout(json.dumps(catalog, indent=2, ensure_ascii=False))
        return 0

    _stdout(
        f"{'RULE':<20} {'SEV':<8} {'SOURCE':<8} {'STANDARD':<18} {'PROFILES':<28} CODES"
    )
    for row in catalog["rules"]:
        std = row["gb_ref"] or "-"
        profiles = ",".join(row["profiles"]) or "-"
        codes = ",".join(row["codes"])
        _stdout(
            f"{row['rule_id']:<20} {row['default_severity']:<8} {row['source']:<8} "
            f"{std:<18} {profiles:<28} {codes}"
        )
        if row["summary"]:
            _stdout(f"  {row['summary']}")

    _stdout("")
    _stdout(f"built-in checks ({len(catalog['checks'])}):")
    for chk in catalog["checks"]:
        _stdout(f"  {chk['id']:<26} {chk['fix']}")
    return 0


def _cmd_explain(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cad-deliver explain",
        description="Explain a rule_id, machine code (E_*/W_*), or built-in check ID.",
    )
    parser.add_argument("identifier", help="rule_id, machine code, or check ID to explain")
    parser.add_argument("--json", action="store_true", help="output the explanation as JSON")
    args = parser.parse_args(argv)

    info = explain_identifier(args.identifier)
    if info is None:
        sys.stderr.write(f"unknown rule or code: {args.identifier!r}\n")
        suggestions = suggest_identifiers(args.identifier)
        if suggestions:
            sys.stderr.write(f"did you mean: {', '.join(suggestions)}\n")
        return 1

    if args.json:
        _stdout(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    kind = info["kind"]
    _stdout(f"{info['id']} ({kind}, source={info.get('source', 'builtin')})")
    if kind in ("rule", "code"):
        _stdout(f"  rule:     {info['rule_id']}")
        _stdout(f"  standard: {info.get('gb_ref') or '-'}")
        _stdout(f"  severity: {info.get('default_severity', '-')}")
        _stdout(f"  profiles: {', '.join(info.get('profiles') or []) or '-'}")
        _stdout(f"  added:    {info.get('version_added', '-')}")
        if info.get("summary"):
            _stdout(f"  summary:  {info['summary']}")
        if info.get("why"):
            _stdout(f"  why:      {info['why']}")
        if info.get("precondition"):
            _stdout(f"  when:     {info['precondition']}")
        if info.get("thresholds"):
            _stdout(f"  limits:   {info['thresholds']}")
        if info.get("evidence_fields"):
            _stdout(f"  evidence: {', '.join(info['evidence_fields'])}")
        if info.get("fix"):
            _stdout(f"  fix:      {info['fix']}")
        if info.get("example_good"):
            _stdout(f"  good:     {info['example_good']}")
        if info.get("example_bad"):
            _stdout(f"  bad:      {info['example_bad']}")
        if kind == "rule" and info.get("codes"):
            _stdout("  codes:")
            for code in info["codes"]:
                cdoc = (info.get("code_docs") or {}).get(code, {})
                _stdout(f"    {code:<24} {cdoc.get('summary', '')}")
    else:
        if info.get("summary"):
            _stdout(f"  summary:  {info['summary']}")
        if info.get("fix"):
            _stdout(f"  fix:      {info['fix']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    if raw_argv and raw_argv[0] == "rules":
        return _cmd_rules(raw_argv[1:])
    if raw_argv and raw_argv[0] == "explain":
        return _cmd_explain(raw_argv[1:])

    parser = argparse.ArgumentParser(
        description="Check a CAD delivery and write the evidence.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "subcommands:\n"
            "  cad-deliver rules [--json]                 list rules and built-in checks\n"
            "  cad-deliver explain <CODE|rule_id> [--json] explain one rule, code, or check\n"
            "\n"
            "profiles:\n"
            "  LEGACY_COMPAT  default; file checks only, no standard rules\n"
            "  GB_T_TIER1     adds GB/T 14689 sheet, layer taxonomy and title block\n"
            "  GEOMETRY_ONLY  generic geometry checks, no standard\n"
            "  normal / half  legacy spelling: LEGACY_COMPAT with or without the value table\n"
            "\n"
            "exit codes: 0 pass, 1 fail, 2 could not judge (never a pass)\n"
        ),
    )
    parser.add_argument("targets", nargs="+", help="folder(s) or file(s) to check")
    parser.add_argument(
        "--profile",
        default=DEFAULT_PROFILE,
        choices=PROFILE_CHOICES,
        help=f"which rule set to run (default: {DEFAULT_PROFILE})",
    )
    parser.add_argument("--out", default="delivery.json", help="where to write the report")
    parser.add_argument(
        "--require",
        default="",
        help="comma-separated kinds that must be present, e.g. drawing,pdf or step",
    )
    parser.add_argument(
        "--format",
        choices=FORMAT_CHOICES,
        default=None,
        help="stdout output format: tty (default), json, sarif, junit, or github (delivery.json is still written to --out)",
    )
    parser.add_argument(
        "--waivers",
        default=None,
        help="path to a TOML waivers file (auto-discovers .cad-deliver-waivers.toml when omitted)",
    )
    parser.add_argument(
        "--strict-waivers",
        action="store_true",
        help="treat stale waivers (W_WAIVER_STALE) as errors",
    )
    parser.add_argument(
        "--show-suppressed",
        action="store_true",
        help="also print waived findings in tty output",
    )
    parser.add_argument("--json", action="store_true", help="alias for --format json")
    parser.add_argument("--quiet", action="store_true", help="only the verdict line (tty format only)")
    args = parser.parse_args(raw_argv)

    if args.format is None:
        output_format = "json" if args.json else "tty"
    elif args.json and args.format != "json":
        parser.error(f"--json cannot be combined with --format {args.format}")
    else:
        output_format = args.format

    rule_profile, delivery_mode = resolve_profile(args.profile)

    waiver_path = Path(args.waivers) if args.waivers else discover_waivers(args.targets)
    waivers: list[Waiver] | None = None
    waiver_error: str | None = None
    if waiver_path is not None:
        try:
            waivers = load_waivers(waiver_path)
        except WaiverConfigError as exc:
            waiver_error = str(exc)

    files = collect(args.targets)
    verdicts = [
        verify_file(path, rule_profile, delivery_mode=delivery_mode) for path in files
    ]

    required = [item.strip() for item in args.require.split(",") if item.strip()]
    report = build_report(
        verdicts,
        profile_value=args.profile,
        rule_profile=rule_profile,
        delivery_mode=delivery_mode,
        targets=args.targets,
        required=required,
        waivers=waivers,
        waiver_error=waiver_error,
        strict_waivers=args.strict_waivers,
    )

    out = args.out if os.path.isabs(args.out) else os.path.abspath(args.out)
    report["_out"] = out
    payload = {k: v for k, v in report.items() if k != "_out"}
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")

    if output_format == "tty":
        _print_report(report, verdicts, args.quiet, show_suppressed=args.show_suppressed)
    elif output_format == "json":
        _stdout(json.dumps(payload, indent=2, ensure_ascii=False))
    elif output_format == "sarif":
        _stdout(json.dumps(to_sarif(payload), indent=2, ensure_ascii=False))
    elif output_format == "junit":
        _stdout(to_junit(payload))
    elif output_format == "github":
        annotations = to_github(payload)
        if annotations:
            _stdout(annotations)

    return EXIT_CODES[Verdict(report["verdict"].upper())]


if __name__ == "__main__":
    raise SystemExit(main())