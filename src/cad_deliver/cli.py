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
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from .attestation import (
    build_statement,
    save_statement,
    sign_statement_with_cosign,
)
from .baseline import (
    DEFAULT_BASELINE_FILENAME,
    Baseline,
    BaselineError,
    build_baseline,
    load_baseline,
    save_baseline,
)
from .config import CONFIG_FILENAME, Config, ConfigError, resolve_config
from .core import KIND_BY_EXT
from .models import Severity, Verdict
from .pipeline import collect_fix_plans, summarize, verify_file
from .report_formats import to_github, to_junit, to_sarif
from .rules import (
    RulePluginError,
    available_profiles,
    explain_identifier,
    load_entry_point_rules,
    load_rules_from_dir,
    register_profile,
    rules_catalog,
    suggest_identifiers,
)
from .spec import DeliverySpec, SpecError, load_spec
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


def collect(targets: list[str], *, exclude_paths: set[Path] | None = None) -> list[str]:
    files: list[str] = []
    skip_names = {
        DEFAULT_WAIVERS_FILENAME.lower(),
        CONFIG_FILENAME.lower(),
        DEFAULT_BASELINE_FILENAME.lower(),
    }
    excluded = {p.resolve() for p in (exclude_paths or set())}
    for target in targets:
        if os.path.isdir(target):
            for root, dirs, names in os.walk(target):
                dirs[:] = [d for d in dirs if d != "cad-deliver-fixed"]
                for name in names:
                    if name.lower() in skip_names:
                        continue
                    candidate = os.path.join(root, name)
                    if Path(candidate).resolve() in excluded:
                        continue
                    files.append(candidate)
        elif os.path.isfile(target):
            files.append(target)
        else:
            raise SystemExit(f"nothing at {target}")
    return sorted(set(files))


def _bootstrap_plugins_and_config(
    targets: list[str],
    config_args: list[str],
    rules_dirs: list[str],
    isolated: bool,
) -> Config:
    if not isolated:
        load_entry_point_rules()
    for rdir in rules_dirs:
        load_rules_from_dir(rdir)
    cfg = resolve_config(targets, config_args=config_args, isolated=isolated)
    for rdir in cfg.rules_dir:
        load_rules_from_dir(rdir)
    for pname, rids in cfg.profiles.items():
        register_profile(pname, rids)
    if cfg.profile is not None:
        valid = set(available_profiles()) | DELIVERY_MODES
        if cfg.profile not in valid:
            raise ConfigError(
                f"unknown profile {cfg.profile!r}; choose from {', '.join(sorted(valid))}"
            )
    return cfg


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
    baseline: Baseline | None = None,
    baseline_error: str | None = None,
    spec: DeliverySpec | None = None,
    spec_error: str | None = None,
    severity_overrides: dict[str, Severity] | None = None,
    today: date | None = None,
    allow_empty: bool = False,
    diff_filter: dict | None = None,
    extra_not_checked: list[str] | None = None,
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
        baseline=baseline,
        baseline_error=baseline_error,
        spec=spec,
        spec_error=spec_error,
        rule_profile=rule_profile,
        severity_overrides=severity_overrides,
        today=today,
        allow_empty=allow_empty,
    )
    checked_verdicts = [v for v in verdicts if v.kind != "other"]

    rules = []
    for file_verdict in verdicts:
        for result in file_verdict.rules:
            entry = result.as_dict()
            entry["file"] = os.path.basename(file_verdict.path)
            entry["path"] = file_verdict.path
            rules.append(entry)

    inferred_count = sum(1 for r in rules if r.get("confidence") == "inferred")
    measured_count = len(rules) - inferred_count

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
    if extra_not_checked:
        not_checked.extend(extra_not_checked)

    payload: dict = {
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
        "confidence": {"measured": measured_count, "inferred": inferred_count},
        "blocked": summary.blocked,
        "waived": summary.waived,
        "waiver_issues": summary.waiver_issues,
        "baselined": summary.baselined,
        "baseline_issues": summary.baseline_issues,
        "spec_issues": summary.spec_issues,
        "rules": rules,
        "files": [
            {
                "path": v.path,
                "kind": v.kind,
                "bytes": v.bytes,
                "sha256": v.sha256,
                "crashed": v.crashed,
                "checks": [] if (v.kind == "other" and checked_verdicts) else [c.as_dict() for c in v.checks],
            }
            for v in verdicts
        ],
    }
    if diff_filter is not None:
        payload["diff_filter"] = diff_filter
    if spec is not None:
        payload["spec"] = {"source": spec.source, "sha256": spec.sha256}
    return payload


def _stdout(line: str = "") -> None:
    """Write directly to sys.stdout so importing server.py cannot redirect CLI output."""
    sys.stdout.write(f"{line}\n")


def _redact_path(raw: str, base_dir: str, home_strs: list[str], user: str) -> str:
    if not raw or raw == "inline":
        return raw
    base = Path(base_dir).resolve()
    try:
        rel = os.path.relpath(raw, str(base)).replace("\\", "/")
    except ValueError:
        rel = ""
    if rel and not rel.startswith("..") and not re.match(r"^[A-Za-z]:", rel):
        low = rel.lower()
        if (not user or user.lower() not in low) and not any(h in low for h in home_strs):
            return rel
    h12 = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:12]
    name = os.path.basename(raw.rstrip("\\/")) or "item"
    return f"redacted://{h12}/{name}"


def _scrub_text(value: str, home_strs: list[str], user: str) -> str:
    out = value
    for h in home_strs:
        if h:
            out = re.sub(re.escape(h), "<HOME>", out, flags=re.IGNORECASE)
    if user:
        out = re.sub(re.escape(user), "<USER>", out, flags=re.IGNORECASE)
    return out


def _redact_obj(obj, base_dir: str, home_strs: list[str], user: str, key: str = ""):
    if isinstance(obj, dict):
        return {
            k: _redact_obj(v, base_dir, home_strs, user, key=k)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        if key == "targets":
            return [
                _redact_path(v, base_dir, home_strs, user) if isinstance(v, str) else v
                for v in obj
            ]
        return [_redact_obj(v, base_dir, home_strs, user, key=key) for v in obj]
    if isinstance(obj, str):
        if key in ("path", "source", "file", "copy", "copy_dir") and (
            "\\" in obj or obj.startswith("/") or re.match(r"^[A-Za-z]:", obj)
        ):
            return _redact_path(obj, base_dir, home_strs, user)
        return _scrub_text(obj, home_strs, user)
    return obj


def _redact_report(data: dict, *, base_dir: str | None = None) -> dict:
    """Strip absolute host paths, home directories, and usernames for safe sharing."""
    base = base_dir or os.getcwd()
    home = str(Path.home())
    home_variants = sorted({home, home.replace("\\", "/"), home.replace("/", "\\")}, key=len, reverse=True)
    user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    return _redact_obj(data, base, [h.lower() for h in home_variants], user)


def _git_changed_files(targets: list[str], rev: str) -> set[Path]:
    first = Path(targets[0])
    start = first.resolve() if first.is_dir() else first.resolve().parent
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(start),
        capture_output=True,
        text=True,
        check=False,
    )
    if top.returncode != 0:
        raise ValueError(f"not a git repository: {start}")
    repo_root = Path(top.stdout.strip()).resolve()

    diff = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=ACMR", rev],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        raise ValueError(
            f"git diff against {rev!r} failed: {diff.stderr.strip() or diff.stdout.strip()}"
        )
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    changed: set[Path] = set()
    for line in diff.stdout.splitlines() + untracked.stdout.splitlines():
        rel = line.strip()
        if rel:
            changed.add((repo_root / rel).resolve())
    return changed


def _print_report(
    report: dict,
    verdicts,
    quiet: bool,
    *,
    show_suppressed: bool = False,
    show_baselined: bool = False,
) -> None:
    if quiet:
        pass
    else:
        waived_keys: Counter[tuple[str, str, str]] = Counter(
            (e.get("path") or e.get("file") or "", e.get("code") or "", e.get("detail") or "")
            for e in report.get("waived", [])
        )
        baselined_keys: Counter[tuple[str, str, str]] = Counter(
            (e.get("path") or e.get("file") or "", e.get("code") or "", e.get("detail") or "")
            for e in report.get("baselined", [])
        )
        has_checked = any(v.kind != "other" for v in verdicts)
        for file_verdict in verdicts:
            if file_verdict.kind == "other" and has_checked:
                continue
            _stdout(f"{file_verdict.kind:<8} {os.path.basename(file_verdict.path)}  {file_verdict.bytes} B")
            if file_verdict.crashed:
                _stdout(f"  FAIL {'E_FILE_CRASHED':<22} {file_verdict.crashed}")
            for check in file_verdict.checks:
                mark = "ok  "
                if not check.ok:
                    key = (file_verdict.path, check.ident, check.detail)
                    if check.severity == Severity.ERROR.value and waived_keys[key] > 0:
                        waived_keys[key] -= 1
                        mark = "waiv"
                    elif check.severity == Severity.ERROR.value and baselined_keys[key] > 0:
                        baselined_keys[key] -= 1
                        mark = "base"
                    else:
                        mark = {"warning": "warn", "blocked": "BLOCK"}.get(check.severity, "FAIL")
                _stdout(f"  {mark} {check.ident:<22} {check.detail}")
            for result in file_verdict.rules:
                if result.ok:
                    mark = "ok  "
                else:
                    key = (file_verdict.path, result.code, result.detail)
                    if result.applicable and result.severity is Severity.ERROR and waived_keys[key] > 0:
                        waived_keys[key] -= 1
                        mark = "waiv"
                    elif result.applicable and result.severity is Severity.ERROR and baselined_keys[key] > 0:
                        baselined_keys[key] -= 1
                        mark = "base"
                    else:
                        mark = {"warning": "warn", "blocked": "BLOCK"}.get(
                            result.severity.value, "FAIL"
                        )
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

        if report.get("baseline_issues"):
            _stdout("\nbaseline issues:")
            for issue in report["baseline_issues"]:
                mark = {"warning": "warn", "blocked": "BLOCK"}.get(
                    issue.get("severity"), "FAIL"
                )
                label = issue.get("id") or issue.get("code") or "baseline"
                _stdout(f"  {mark} {label:<22} {issue.get('detail', '')}")

        if show_suppressed and report.get("waived"):
            _stdout("\nwaived:")
            for entry in report["waived"]:
                owner = f" [{entry['owner']}]" if entry.get("owner") else ""
                _stdout(
                    f"  waived {entry.get('code', ''):<22} {entry.get('file', '')}  "
                    f"reason={entry.get('reason', '')}{owner} (expires {entry.get('expires', '')})"
                )

        if show_baselined and report.get("baselined"):
            _stdout("\nbaselined:")
            for entry in report["baselined"]:
                _stdout(
                    f"  base   {entry.get('code', ''):<22} {entry.get('file', '')}  "
                    f"fingerprint={entry.get('fingerprint', '')}"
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
    baselined_part = (
        f", {counts['baselined']} baselined" if counts.get("baselined", 0) else ""
    )
    _stdout(
        f"verdict: {report['verdict']}  ({counts['failures']} failure(s), "
        f"{counts['warnings']} warning(s), {counts['blocked']} not checked"
        f"{waived_part}{baselined_part})  -> {report['_out']}"
    )
    diff_filter = report.get("diff_filter")
    if diff_filter and diff_filter.get("changed_files") == 0:
        _stdout(f"note: no files changed since {diff_filter.get('rev')}; nothing was verified")
    if report["verdict"] == "unknown":
        if counts["blocked"]:
            if any(entry.get("id") == "waiver.config" for entry in report.get("blocked", [])):
                _stdout(
                    "unknown is not a pass: waiver configuration is invalid, "
                    "so the delivery was not judged."
                )
            elif any(entry.get("id") == "baseline.config" for entry in report.get("blocked", [])):
                _stdout(
                    "unknown is not a pass: baseline configuration is invalid, "
                    "so the delivery was not judged."
                )
            elif any(entry.get("id") == "spec.config" for entry in report.get("blocked", [])):
                _stdout(
                    "unknown is not a pass: delivery spec is invalid, "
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
    parser.add_argument("action", nargs="?", choices=("list",), default="list")
    parser.add_argument("--json", action="store_true", help="output the catalog as JSON")
    parser.add_argument("--rules-dir", action="append", default=[], help="load external rules from directory")
    parser.add_argument("--config", action="append", default=[], help="config file or inline override")
    parser.add_argument("--isolated", action="store_true", help="ignore config files and entry points")
    args = parser.parse_args(argv)

    try:
        cfg = _bootstrap_plugins_and_config([], args.config, args.rules_dir, args.isolated)
    except (ConfigError, RulePluginError) as exc:
        sys.stderr.write(f"plugin/config error: {exc}\n")
        return 2
    for warning in cfg.warnings:
        sys.stderr.write(f"warning: {warning}\n")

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
    parser.add_argument("--rules-dir", action="append", default=[], help="load external rules from directory")
    parser.add_argument("--config", action="append", default=[], help="config file or inline override")
    parser.add_argument("--isolated", action="store_true", help="ignore config files and entry points")
    args = parser.parse_args(argv)

    try:
        _bootstrap_plugins_and_config([], args.config, args.rules_dir, args.isolated)
    except (ConfigError, RulePluginError) as exc:
        sys.stderr.write(f"plugin/config error: {exc}\n")
        return 2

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
        if info.get("severity"):
            _stdout(f"  severity: {info['severity']}")
        if info.get("summary"):
            _stdout(f"  summary:  {info['summary']}")
        if info.get("fix"):
            _stdout(f"  fix:      {info['fix']}")
    return 0


def _cmd_baseline(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cad-deliver baseline",
        description="Record current ERROR findings as a baseline JSON file.",
    )
    parser.add_argument("targets", nargs="+", help="folder(s) or file(s) to baseline")
    parser.add_argument(
        "--profile",
        default=None,
        help=f"which rule set to run (default: config or {DEFAULT_PROFILE})",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_BASELINE_FILENAME,
        help=f"where to write the baseline JSON (default: {DEFAULT_BASELINE_FILENAME})",
    )
    parser.add_argument(
        "--rules-dir",
        action="append",
        default=[],
        help="load external rules from directory",
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        help="path to cad-deliver.toml / pyproject.toml, or inline 'key = value' override",
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        help="ignore all config files and automatic waiver discovery",
    )
    parser.add_argument("--quiet", action="store_true", help="suppress summary line")
    args = parser.parse_args(argv)

    try:
        cfg = _bootstrap_plugins_and_config(
            args.targets, args.config, args.rules_dir, args.isolated
        )
    except (ConfigError, RulePluginError) as exc:
        sys.stderr.write(f"config error: {exc}\n")
        return 2
    for warning in cfg.warnings:
        sys.stderr.write(f"warning: {warning}\n")

    profile_value = args.profile or cfg.profile or DEFAULT_PROFILE
    rule_profile, delivery_mode = resolve_profile(profile_value)
    severity_overrides = cfg.severity or None

    files = collect(args.targets)
    verdicts = [
        verify_file(
            path,
            rule_profile,
            delivery_mode=delivery_mode,
            severity_overrides=severity_overrides,
        )
        for path in files
    ]
    data = build_baseline(
        verdicts,
        rule_profile=rule_profile,
        delivery_mode=delivery_mode,
        severity_overrides=severity_overrides,
    )
    saved = save_baseline(data, args.out)
    if not args.quiet:
        _stdout(
            f"baseline: {len(data['entries'])} error finding(s) across "
            f"{len(data['files'])} file(s) -> {saved}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    if raw_argv and raw_argv[0] == "rules":
        return _cmd_rules(raw_argv[1:])
    if raw_argv and raw_argv[0] == "explain":
        return _cmd_explain(raw_argv[1:])
    if raw_argv and raw_argv[0] == "baseline":
        return _cmd_baseline(raw_argv[1:])

    parser = argparse.ArgumentParser(
        description="Check a CAD delivery and write the evidence.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "subcommands:\n"
            "  cad-deliver rules [--json]                 list rules and built-in checks\n"
            "  cad-deliver explain <CODE|rule_id> [--json] explain one rule, code, or check\n"
            "  cad-deliver baseline <dir|file>...         record legacy errors into a baseline\n"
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
        default=None,
        help=f"which rule set to run (default: config or {DEFAULT_PROFILE})",
    )
    parser.add_argument("--out", default="delivery.json", help="where to write the report")
    parser.add_argument(
        "--require",
        default=None,
        help="comma-separated kinds that must be present, e.g. drawing,pdf or step",
    )
    parser.add_argument(
        "--rules-dir",
        action="append",
        default=[],
        help="load external rules from directory (repeatable)",
    )
    parser.add_argument(
        "--spec",
        default=None,
        help="path to a declarative delivery spec TOML/JSON file",
    )
    parser.add_argument(
        "--attestation",
        default=None,
        help="write an in-toto Statement v1 JSON file to this path",
    )
    parser.add_argument(
        "--sign",
        action="store_true",
        help="sign --attestation using external cosign (optional)",
    )
    parser.add_argument(
        "--sign-key",
        default=None,
        help="path to cosign signing key (used with --sign)",
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        help="path to cad-deliver.toml / pyproject.toml, or inline 'key = value' override (repeatable)",
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        help="ignore all config files and automatic waiver discovery",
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
    parser.add_argument(
        "--baseline",
        default=None,
        help="path to a baseline JSON file generated by 'cad-deliver baseline'",
    )
    parser.add_argument(
        "--show-baselined",
        action="store_true",
        help="also print baselined findings in tty output",
    )
    parser.add_argument(
        "--fix-dry-run",
        action="store_true",
        help="output structured safe fix_plan JSON without modifying any file",
    )
    parser.add_argument(
        "--apply-fixes",
        action="store_true",
        help="apply safe non-geometric fix_plan ops to copies and re-verify",
    )
    parser.add_argument(
        "--fix-out-dir",
        default=None,
        help="directory where fixed copies are written (used with --apply-fixes)",
    )
    parser.add_argument(
        "--redact",
        action="store_true",
        help="redact absolute paths and usernames in reports for safe sharing",
    )
    parser.add_argument(
        "--new-from-rev",
        default=None,
        help="inside a git repo, verify only files changed/added since REV",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="directory for optional SHA-256 per-file verdict caching",
    )
    parser.add_argument("--json", action="store_true", help="alias for --format json")
    parser.add_argument("--quiet", action="store_true", help="only the verdict line (tty format only)")
    args = parser.parse_args(raw_argv)

    try:
        cfg = _bootstrap_plugins_and_config(
            args.targets, args.config, args.rules_dir, args.isolated
        )
    except (ConfigError, RulePluginError) as exc:
        sys.stderr.write(f"config error: {exc}\n")
        return 2
    for warning in cfg.warnings:
        sys.stderr.write(f"warning: {warning}\n")

    if args.format is None:
        output_format = "json" if args.json else (cfg.format or "tty")
    elif args.json and args.format != "json":
        parser.error(f"--json cannot be combined with --format {args.format}")
    else:
        output_format = args.format

    spec: DeliverySpec | None = None
    spec_error: str | None = None
    if args.spec:
        try:
            spec = load_spec(args.spec)
        except SpecError as exc:
            spec_error = str(exc)

    profile_value = (
        args.profile
        or cfg.profile
        or (spec.profile if spec and spec.profile else None)
        or DEFAULT_PROFILE
    )
    rule_profile, delivery_mode = resolve_profile(profile_value)
    severity_overrides = cfg.severity or None
    strict_waivers = args.strict_waivers or cfg.strict_waivers
    show_suppressed = args.show_suppressed or cfg.show_suppressed

    if args.waivers:
        waiver_path: Path | None = Path(args.waivers)
    elif cfg.waivers:
        waiver_path = Path(cfg.waivers)
    elif spec and spec.waivers:
        waiver_path = Path(spec.waivers)
    elif args.isolated:
        waiver_path = None
    else:
        waiver_path = discover_waivers(args.targets)

    waivers: list[Waiver] | None = None
    waiver_error: str | None = None
    if waiver_path is not None:
        try:
            waivers = load_waivers(waiver_path)
        except WaiverConfigError as exc:
            waiver_error = str(exc)

    baseline_path: Path | None = (
        Path(args.baseline)
        if args.baseline
        else (Path(cfg.baseline) if cfg.baseline else None)
    )
    baseline: Baseline | None = None
    baseline_error: str | None = None
    if baseline_path is not None:
        try:
            baseline = load_baseline(baseline_path)
        except BaselineError as exc:
            baseline_error = str(exc)

    exclude_paths: set[Path] = set()
    for p in (waiver_path, baseline_path, Path(args.spec) if args.spec else None, Path(args.attestation) if args.attestation else None):
        if p is not None:
            exclude_paths.add(p)

    files = collect(args.targets, exclude_paths=exclude_paths)
    allow_empty = False
    diff_filter: dict | None = None
    extra_not_checked: list[str] = []
    if args.new_from_rev:
        try:
            changed = _git_changed_files(args.targets, args.new_from_rev)
        except ValueError as exc:
            sys.stderr.write(f"git diff error: {exc}\n")
            return 2
        files = [f for f in files if Path(f).resolve() in changed]
        allow_empty = True
        diff_filter = {"rev": args.new_from_rev, "changed_files": len(files)}
        if not files:
            extra_not_checked.append(
                f"no files changed since {args.new_from_rev}; nothing was verified"
            )

    verdicts = [
        verify_file(
            path,
            rule_profile,
            delivery_mode=delivery_mode,
            severity_overrides=severity_overrides,
            extra_rules=spec.rules_for_kind(classify(path) or "other") if spec else None,
            required_values=spec.values if (spec and spec.values) else None,
            cache_dir=args.cache_dir,
        )
        for path in files
    ]

    if args.require is not None:
        required = [item.strip() for item in args.require.split(",") if item.strip()]
    else:
        required = list(cfg.require)

    report = build_report(
        verdicts,
        profile_value=profile_value,
        rule_profile=rule_profile,
        delivery_mode=delivery_mode,
        targets=args.targets,
        required=required,
        waivers=waivers,
        waiver_error=waiver_error,
        strict_waivers=strict_waivers,
        baseline=baseline,
        baseline_error=baseline_error,
        spec=spec,
        spec_error=spec_error,
        severity_overrides=severity_overrides,
        allow_empty=allow_empty,
        diff_filter=diff_filter,
        extra_not_checked=extra_not_checked or None,
    )

    out = args.out if os.path.isabs(args.out) else os.path.abspath(args.out)
    fix_plans = collect_fix_plans(verdicts) if (args.fix_dry_run or args.apply_fixes) else []

    if args.apply_fixes:
        from .parsers.dxf_fixer import apply_fix_plan_to_copy

        before_verdict = report["verdict"]
        fix_dir = (
            Path(args.fix_out_dir)
            if args.fix_out_dir
            else (Path(out).parent / "cad-deliver-fixed")
        )
        target_roots = [
            Path(t).resolve() for t in args.targets if os.path.isdir(t)
        ]

        def _rel_for_fix(file_path: str) -> str:
            fp = Path(file_path).resolve()
            for root in target_roots:
                if fp.is_relative_to(root):
                    return fp.relative_to(root).as_posix()
            return fp.name

        ops_by_file = {entry["file"]: entry["ops"] for entry in fix_plans}
        applied_results: list[dict] = []
        after_verdicts = []
        for fv in verdicts:
            ops = ops_by_file.get(fv.path)
            if ops and fv.kind == "drawing" and fv.path.lower().endswith(".dxf"):
                try:
                    res = apply_fix_plan_to_copy(
                        fv.path, ops, fix_dir, rel_path=_rel_for_fix(fv.path)
                    )
                except (FileExistsError, ValueError) as exc:
                    sys.stderr.write(f"fix error: {exc}\n")
                    return 2
                applied_results.append(res)
                after_verdicts.append(
                    verify_file(
                        res["copy"],
                        rule_profile,
                        delivery_mode=delivery_mode,
                        severity_overrides=severity_overrides,
                        extra_rules=spec.rules_for_kind("drawing") if spec else None,
                        required_values=spec.values if (spec and spec.values) else None,
                    )
                )
            else:
                after_verdicts.append(fv)

        after_report = build_report(
            after_verdicts,
            profile_value=profile_value,
            rule_profile=rule_profile,
            delivery_mode=delivery_mode,
            targets=args.targets,
            required=required,
            waivers=waivers,
            waiver_error=waiver_error,
            strict_waivers=strict_waivers,
            baseline=baseline,
            baseline_error=baseline_error,
            spec=spec,
            spec_error=spec_error,
            severity_overrides=severity_overrides,
            allow_empty=allow_empty,
            diff_filter=diff_filter,
            extra_not_checked=extra_not_checked or None,
        )
        # Keep the top-level report, verdict, and exit code bound to the original
        # targets; fixed copies are reported separately under fix_applied.
        report["fix_applied"] = {
            "copy_dir": str(fix_dir.resolve()),
            "before_verdict": before_verdict,
            "after_verdict": after_report["verdict"],
            "after_counts": after_report["counts"],
            "files": applied_results,
        }

    report["_out"] = out
    payload = {k: v for k, v in report.items() if k != "_out"}
    if args.redact:
        payload = _redact_report(payload)
        report = {**payload, "_out": _redact_path(out, os.getcwd(), [str(Path.home()).lower(), str(Path.home()).replace("\\", "/").lower()], (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip())}
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")

    if args.attestation:
        stmt = build_statement(payload, severity_overrides=severity_overrides)
        stmt_path = save_statement(stmt, args.attestation)
        if args.sign:
            try:
                sign_statement_with_cosign(stmt_path, key_path=args.sign_key)
            except RuntimeError as exc:
                sys.stderr.write(f"sign error: {exc}\n")
                return 2

    if args.fix_dry_run:
        plan_payload = {"verdict": payload["verdict"], "plans": fix_plans}
        if args.redact:
            plan_payload = _redact_report(plan_payload)
        _stdout(json.dumps(plan_payload, indent=2, ensure_ascii=False))
        return EXIT_CODES[Verdict(report["verdict"].upper())]

    if output_format == "tty":
        _print_report(
            report,
            verdicts,
            args.quiet,
            show_suppressed=show_suppressed,
            show_baselined=args.show_baselined,
        )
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