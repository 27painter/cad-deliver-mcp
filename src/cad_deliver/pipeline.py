"""The verification kernel: one path in, one structured verdict out.

Both entry points sit on top of this — the MCP server now, the CLI after phase 3
— so the two can never disagree about what "verified" means. Nothing here writes
files: verification is a read of what is already on disk.

Three verdicts, and the third is the one that matters:

    PASS     every check ran and passed
    FAIL     something ran and failed
    UNKNOWN  something could not run (no reader), so the delivery was not judged

UNKNOWN is not a soft PASS. A skipped check must never be reported as a success,
because the caller stops looking at "PASS".
"""

from __future__ import annotations

import hashlib
import json
import os
import traceback
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import __version__
from .baseline import Baseline, _relpath as _baseline_relpath, baseline_match_key, finding_fingerprint
from .core import CRITICAL_RULES, FIX_HINTS, KIND_BY_EXT, MIN_BYTES, sha256
from .geometry import dxf_checks, model_checks, pdf_checks, review_checks, step_checks, topology
from .models import Check, ParsedDrawing, Severity, Verdict
from .parsers import dxf as dxf_parser
from .parsers import pdf as pdf_parser
from .rules import (
    DEFAULT_PROFILE,
    PROFILES,
    Evidence,
    RuleResult,
    context_for,
    get_rule,
    ruleset_digest,
    run_profile,
)
from .spec import OPTIONAL_STANDARD_CHECKS, SPEC_VALUE_CHECKS, DeliverySpec
from .waivers import Waiver


def classify(path: str) -> str | None:
    name = os.path.basename(path).lower()
    if name.endswith("review_report.json") or name == "review.json":
        return "report"
    return KIND_BY_EXT.get(os.path.splitext(name)[1])


def fix_for(check: Check) -> str | None:
    if check.ok:
        return None
    return FIX_HINTS.get(check.ident)


@dataclass
class FileVerdict:
    path: str
    kind: str
    bytes: int
    sha256: str
    checks: list[Check] = field(default_factory=list)
    rules: list[RuleResult] = field(default_factory=list)
    drawing: ParsedDrawing | None = None
    crashed: str | None = None

    # -------------------------------------------------------------- verdict

    @property
    def not_applicable(self) -> list:
        """Rules that stepped aside because their precondition did not hold."""
        return [r for r in self.rules if not r.applicable]

    @property
    def errors(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.ERROR.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.ERROR and r.applicable]
        return bad

    @property
    def blocked(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.BLOCKED.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.BLOCKED and r.applicable]
        return bad

    @property
    def warnings(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.WARNING.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.WARNING and r.applicable]
        return bad

    @property
    def verdict(self) -> Verdict:
        if self.crashed:
            return Verdict.FAIL
        if self.errors:
            return Verdict.FAIL
        if self.blocked:
            return Verdict.UNKNOWN
        # A pass means the checks that matter were run and came back clean. When a
        # rule stepped aside, that dimension of compliance was not verified at all —
        # and for the dimensions below, unverified is not the same as compliant: a
        # drawing with no sheet format and one layer has "no title block problem"
        # only in the sense that nobody looked.
        skipped = [r for r in self.rules if not r.applicable]
        if any(r.rule_id in CRITICAL_RULES for r in skipped):
            return Verdict.UNKNOWN
        if self.rules and all(not r.applicable for r in self.rules):
            return Verdict.UNKNOWN
        return Verdict.PASS

    def fixes(self) -> list[str]:
        """Concrete actions, most blocking first. Not "please check"."""
        out: list[str] = []
        if self.crashed:
            out.append(
                f"verification could not read or process {os.path.basename(self.path)} "
                f"({self.crashed}); confirm the file exists, is readable, and retry"
            )
        blocking = [
            fix_for(c) for c in self.checks if not c.ok and c.severity == Severity.ERROR.value
        ]
        out.extend(fix for fix in blocking if fix)
        out += [r.fix for r in self.rules if not r.ok and r.fix and r.applicable]
        # Keep the order, drop duplicates: two failures often share one action.
        seen: set[str] = set()
        unique = []
        for fix in out:
            if fix not in seen:
                seen.add(fix)
                unique.append(fix)
        return unique

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "kind": self.kind,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "verdict": self.verdict.value,
            "checks": [c.as_dict() for c in self.checks],
            "rules": [r.as_dict() for r in self.rules],
            "abstained": [r.rule_id for r in self.rules if not r.applicable],
            "counts": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "blocked": len(self.blocked),
            },
            "fixes": self.fixes(),
            "crashed": self.crashed,
        }


@dataclass
class DeliveryVerdict:
    verdict: Verdict
    profile: str
    files: list[FileVerdict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict:
        return {
            "files": len(self.files),
            "errors": sum(len(f.errors) for f in self.files),
            "warnings": sum(len(f.warnings) for f in self.files),
            "blocked": sum(len(f.blocked) for f in self.files),
        }

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict.value,
            "profile": self.profile,
            "counts": self.counts,
            "files": [f.as_dict() for f in self.files],
            "fixes": [fix for f in self.files for fix in f.fixes()],
            "notes": self.notes,
        }


# ---------------------------------------------------------------- one file


def _apply_required_values(
    verdict: FileVerdict,
    drawing: ParsedDrawing,
    delivery_mode: str,
    required_values: dict[str, bool],
) -> None:
    wanted_keys = [k for k, v in required_values.items() if v]
    if not wanted_keys:
        return
    if delivery_mode == "half":
        pool = {c.ident: i for i, c in enumerate(verdict.checks)}
        for key in wanted_keys:
            for check_id in SPEC_VALUE_CHECKS.get(key, ()):
                idx = pool.get(check_id)
                if idx is None:
                    continue
                chk = verdict.checks[idx]
                if (
                    check_id in OPTIONAL_STANDARD_CHECKS
                    and chk.ok
                    and chk.severity == Severity.WARNING.value
                    and chk.detail.startswith("no ")
                ):
                    verdict.checks[idx] = Check(
                        check_id,
                        False,
                        f"required by spec: {chk.detail}",
                        severity=Severity.ERROR.value,
                    )
        return

    from .standards import check_standards

    std_checks = {c.ident: c for c in check_standards(drawing)}
    existing_ids = {c.ident for c in verdict.checks}
    for key in wanted_keys:
        for check_id in SPEC_VALUE_CHECKS.get(key, ()):
            chk = std_checks.get(check_id)
            if chk is None or check_id in existing_ids:
                continue
            if (
                check_id in OPTIONAL_STANDARD_CHECKS
                and chk.ok
                and chk.severity == Severity.WARNING.value
                and chk.detail.startswith("no ")
            ):
                chk = Check(
                    check_id,
                    False,
                    f"required by spec: {chk.detail}",
                    severity=Severity.ERROR.value,
                )
            verdict.checks.append(chk)
            existing_ids.add(check_id)


def _run_extra_rules(
    drawing: ParsedDrawing,
    profile: str,
    existing_rule_ids: set[str],
    extra_rules: Sequence[str],
    severity_overrides: dict[str, Severity] | None = None,
) -> list[RuleResult]:
    missing = [rid for rid in extra_rules if rid not in existing_rule_ids]
    if not missing:
        return []
    ctx = context_for(profile, severity_overrides=severity_overrides)
    out: list[RuleResult] = []
    for rule_id in missing:
        try:
            rule = get_rule(rule_id)
        except KeyError as exc:
            out.append(
                RuleResult(
                    rule_id=rule_id,
                    code="E_RULE_CRASHED",
                    ok=False,
                    severity=Severity.BLOCKED,
                    detail=str(exc),
                    fix="load the rule plugin or fix the spec rule reference",
                )
            )
            continue
        try:
            reason = rule.precondition(drawing)
        except Exception as exc:  # noqa: BLE001
            reason = f"precondition raised {type(exc).__name__}: {exc}"
        if reason:
            out.append(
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
            out.extend(rule.check(drawing, ctx))
        except Exception as exc:  # noqa: BLE001
            out.append(
                RuleResult(
                    rule_id=rule_id,
                    code="E_RULE_CRASHED",
                    ok=False,
                    severity=Severity.BLOCKED,
                    detail=f"{rule_id} raised {type(exc).__name__}: {exc}",
                    fix="report this rule as unusable; do not treat the delivery as passed",
                )
            )
    return out


def collect_fix_plans(verdicts: Sequence[FileVerdict]) -> list[dict]:
    """Collect deduplicated structured safe fix operations per file."""
    plans: list[dict] = []
    for v in verdicts:
        raw_ops: list[dict] = []
        for chk in v.checks:
            if not chk.ok and chk.fix_plan:
                raw_ops.extend(chk.fix_plan)
        for rule in v.rules:
            if rule.applicable and not rule.ok and rule.fix_plan:
                raw_ops.extend(rule.fix_plan)
        if not raw_ops:
            continue
        seen: set[str] = set()
        unique_ops: list[dict] = []
        for op in raw_ops:
            key = json.dumps(op, sort_keys=True, ensure_ascii=False)
            if key not in seen:
                seen.add(key)
                unique_ops.append(dict(op))
        plans.append({"file": v.path, "ops": unique_ops})
    return plans


def _cache_key(
    *,
    file_sha256: str,
    profile: str,
    delivery_mode: str,
    severity_overrides: dict[str, Severity] | None,
    extra_rules: Sequence[str] | None,
    required_values: dict[str, bool] | None,
) -> str:
    try:
        rs_digest = ruleset_digest(profile, severity_overrides=severity_overrides)
    except KeyError:
        rs_digest = profile
    payload = {
        "version": __version__,
        "file_sha256": file_sha256,
        "profile": profile,
        "delivery_mode": delivery_mode,
        "ruleset_digest": rs_digest,
        "extra_rules": sorted(extra_rules or ()),
        "required_values": {k: v for k, v in sorted((required_values or {}).items()) if v},
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _load_cached_verdict(cache_path: Path, abs_path: str) -> FileVerdict | None:
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        checks = [
            Check(
                ident=c["id"],
                ok=bool(c["ok"]),
                detail=c.get("detail", ""),
                severity=c.get("severity", Severity.ERROR.value),
                fix_plan=list(c.get("fix_plan") or []),
            )
            for c in data.get("checks", [])
        ]
        rules = [
            RuleResult(
                rule_id=r["rule"],
                code=r["code"],
                ok=bool(r["ok"]),
                severity=Severity(r.get("severity", Severity.ERROR.value)),
                detail=r.get("detail", ""),
                evidence=[
                    Evidence(ev["kind"], ev["label"], ev["value"])
                    for ev in r.get("evidence", [])
                ],
                fix=r.get("fix"),
                applicable=bool(r.get("applicable", True)),
                confidence=r.get("confidence", "measured"),
                fix_plan=list(r.get("fix_plan") or []),
            )
            for r in data.get("rules", [])
        ]
        return FileVerdict(
            path=abs_path,
            kind=data["kind"],
            bytes=int(data["bytes"]),
            sha256=data["sha256"],
            checks=checks,
            rules=rules,
            crashed=data.get("crashed"),
        )
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _save_cached_verdict(cache_path: Path, verdict: FileVerdict) -> None:
    if verdict.crashed or not verdict.sha256:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "kind": verdict.kind,
            "bytes": verdict.bytes,
            "sha256": verdict.sha256,
            "checks": [c.as_dict() for c in verdict.checks],
            "rules": [r.as_dict() for r in verdict.rules],
            "crashed": verdict.crashed,
        }
        cache_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def verify_file(
    path: str | os.PathLike,
    profile: str = DEFAULT_PROFILE,
    delivery_mode: str = "normal",
    severity_overrides: dict[str, Severity] | None = None,
    extra_rules: Sequence[str] | None = None,
    required_values: dict[str, bool] | None = None,
    cache_dir: str | os.PathLike | None = None,
) -> FileVerdict:
    """Read one file and judge it. Never raises: a crash becomes a failed check."""
    path = str(path)
    kind = classify(path) or "other"
    abs_path = os.path.abspath(path)
    verdict = FileVerdict(path=abs_path, kind=kind, bytes=0, sha256="")

    try:
        size = os.path.getsize(path)
        verdict.bytes = size
        verdict.sha256 = sha256(path)

        cache_path: Path | None = None
        if cache_dir is not None:
            ckey = _cache_key(
                file_sha256=verdict.sha256,
                profile=profile,
                delivery_mode=delivery_mode,
                severity_overrides=severity_overrides,
                extra_rules=extra_rules,
                required_values=required_values,
            )
            cache_path = Path(cache_dir) / f"{ckey}.json"
            cached = _load_cached_verdict(cache_path, abs_path)
            if cached is not None:
                return cached

        if kind == "other":
            verdict.checks.append(
                Check(
                    "file.kind",
                    False,
                    "unsupported type, nothing was inspected",
                    severity=Severity.BLOCKED.value,
                )
            )
            if cache_path is not None:
                _save_cached_verdict(cache_path, verdict)
            return verdict

        minimum = MIN_BYTES.get(kind, 1)
        verdict.checks.append(
            Check("file.size", size >= minimum, f"{size} bytes (minimum {minimum})")
        )

        drawing: ParsedDrawing | None = None
        if kind == "drawing":
            outcome = dxf_parser.parse(path)
            verdict.checks.extend(outcome.checks)
            drawing = outcome.drawing
            if drawing is not None:
                has_dim_text_rule = "gb.dim_text" in PROFILES.get(profile, ())
                verdict.checks.extend(
                    dxf_checks.check_drawing(
                        drawing,
                        delivery_mode=delivery_mode,
                        check_dim_values=not has_dim_text_rule,
                    )
                )
                if required_values:
                    _apply_required_values(verdict, drawing, delivery_mode, required_values)
        elif kind == "pdf":
            outcome = pdf_parser.parse(path)
            verdict.checks.extend(outcome.checks)
            drawing = outcome.drawing
            if drawing is not None:
                verdict.checks.extend(pdf_checks.check_pdf(drawing))
        elif kind == "step":
            verdict.checks.extend(step_checks.check_step(path, size))
        elif kind == "model":
            verdict.checks.extend(model_checks.check_model(path, size))
        elif kind == "report":
            verdict.checks.extend(review_checks.check_review_report(path, size))

        if severity_overrides:
            for check in verdict.checks:
                if check.ident in severity_overrides and check.severity != Severity.BLOCKED.value:
                    check.severity = severity_overrides[check.ident].value

        verdict.drawing = drawing

        # Closure is analysed once, here, and written back onto the drawing so
        # the rule layer reads a fact instead of recomputing the same graph.
        if drawing is not None:
            outline = topology.analyse(drawing)
            drawing.open_profiles = outline.open
            drawing.closed_profiles = outline.closed

        # Standard rules only make sense on a parsed drawing. A STEP header has
        # no layers or title block to classify.
        if drawing is not None:
            verdict.rules.extend(
                run_profile(drawing, profile, severity_overrides=severity_overrides)
            )
            if extra_rules:
                existing = {r.rule_id for r in verdict.rules}
                verdict.rules.extend(
                    _run_extra_rules(
                        drawing,
                        profile,
                        existing,
                        extra_rules,
                        severity_overrides=severity_overrides,
                    )
                )
        if cache_path is not None:
            _save_cached_verdict(cache_path, verdict)
    except Exception:
        verdict.crashed = traceback.format_exc(limit=2).strip().splitlines()[-1]

    return verdict


# ---------------------------------------------------------------- many files


@dataclass
class Summary:
    """Single-source-of-truth delivery aggregation shared by CLI and MCP."""

    verdict: Verdict
    counts: dict[str, int]
    missing: list[str]
    blocked: list[dict]
    waived: list[dict]
    waiver_issues: list[dict]
    abstained: bool = False
    baselined: list[dict] = field(default_factory=list)
    baseline_issues: list[dict] = field(default_factory=list)
    spec_issues: list[dict] = field(default_factory=list)


def summarize(
    verdicts: Sequence[FileVerdict],
    *,
    required: Sequence[str] = (),
    waivers: Sequence[Waiver] | None = None,
    waiver_error: str | None = None,
    strict_waivers: bool = False,
    baseline: Baseline | None = None,
    baseline_error: str | None = None,
    spec: DeliverySpec | None = None,
    spec_error: str | None = None,
    rule_profile: str | None = None,
    severity_overrides: dict[str, Severity] | None = None,
    today: date | None = None,
    base_dir: str | None = None,
    source_paths: dict[str, str] | None = None,
    allow_empty: bool = False,
) -> Summary:
    """Aggregate file verdicts, required kinds, waivers, and baseline into one Summary.

    Both waivers and baselines apply ONLY to judged ERROR-level findings
    (`ok is False`, `severity == "error"`, and for rules `applicable is True`).
    BLOCKED checks and critical rule abstentions (UNKNOWN) can never be
    suppressed into PASS.
    """
    current_date = today or date.today()
    waiver_list = list(waivers or ())
    src_map = source_paths or {}

    checked_verdicts = [v for v in verdicts if v.kind != "other"]
    active_verdicts = checked_verdicts if checked_verdicts else list(verdicts)

    merged_required: list[str] = []
    for k in required:
        if k not in merged_required:
            merged_required.append(k)
    if spec is not None and spec_error is None:
        for k in spec.required_kinds:
            if k not in merged_required:
                merged_required.append(k)

    present = {v.kind for v in checked_verdicts}
    missing = [kind for kind in merged_required if kind not in present]

    blocked_items: list[dict] = []
    waived: list[dict] = []
    waiver_issues: list[dict] = []
    baselined: list[dict] = []
    baseline_issues: list[dict] = []
    spec_issues: list[dict] = []
    matched_indices: set[int] = set()
    expired_reported: set[int] = set()

    if spec_error is not None:
        spec_issues.append(
            {
                "id": "spec.config",
                "code": "E_SPEC_CONFIG",
                "severity": Severity.BLOCKED.value,
                "detail": spec_error,
            }
        )
        blocked_items.append(
            {"path": "", "id": "spec.config", "detail": spec_error}
        )

    if waiver_error is not None:
        waiver_issues.append(
            {
                "id": "waiver.config",
                "code": "E_WAIVER_CONFIG",
                "severity": Severity.BLOCKED.value,
                "detail": waiver_error,
            }
        )
        blocked_items.append(
            {"path": "", "id": "waiver.config", "detail": waiver_error}
        )

    baseline_counts: Counter[tuple[str, str, str]] = Counter()
    legacy_baseline_counts: Counter[tuple[str, str, str]] = Counter()
    if baseline_error is not None:
        baseline_issues.append(
            {
                "id": "baseline.config",
                "code": "E_BASELINE_CONFIG",
                "severity": Severity.BLOCKED.value,
                "detail": baseline_error,
            }
        )
        blocked_items.append(
            {"path": "", "id": "baseline.config", "detail": baseline_error}
        )
    elif baseline is not None:
        for entry in baseline.entries:
            if entry.relpath:
                baseline_counts[
                    baseline_match_key(entry.relpath, entry.code, entry.fingerprint)
                ] += 1
            else:
                legacy_baseline_counts[
                    baseline_match_key(entry.file, entry.code, entry.fingerprint)
                ] += 1
        if rule_profile is not None:
            cur_digest = ruleset_digest(rule_profile, severity_overrides=severity_overrides)
            if baseline.rule_profile != rule_profile or baseline.ruleset_digest != cur_digest:
                baseline_issues.append(
                    {
                        "code": "W_BASELINE_STALE",
                        "severity": Severity.WARNING.value,
                        "detail": (
                            f"baseline was generated for profile {baseline.rule_profile!r} "
                            f"(digest {baseline.ruleset_digest[:12]}) but current run uses "
                            f"{rule_profile!r} (digest {cur_digest[:12]}); regenerate the baseline"
                        ),
                    }
                )

    def _find_waiver(
        path: str, code: str, rule_id: str | None, evidence: list[dict]
    ) -> tuple[int, Waiver] | None:
        if waiver_error is not None or not waiver_list:
            return None
        source_path = src_map.get(path)
        for idx, w in enumerate(waiver_list):
            if w.matches_finding(
                path=path,
                code=code,
                rule=rule_id,
                evidence=evidence,
                base_dir=base_dir,
                source_path=source_path,
            ):
                return idx, w
        return None

    def _try_baseline(
        path: str,
        code: str,
        rule_id: str | None,
        detail: str,
        ev_dicts: list[dict],
        fix: str | None,
    ) -> bool:
        if baseline is None or baseline_error is not None:
            return False
        fp = finding_fingerprint(code, detail, ev_dicts)
        bkey = baseline_match_key(_baseline_relpath(path, base_dir), code, fp)
        matched = False
        if baseline_counts[bkey] > 0:
            baseline_counts[bkey] -= 1
            matched = True
        else:
            legacy_key = baseline_match_key(os.path.basename(path), code, fp)
            if legacy_baseline_counts[legacy_key] > 0:
                legacy_baseline_counts[legacy_key] -= 1
                matched = True
        if matched:
            baselined.append(
                {
                    "file": os.path.basename(path),
                    "path": path,
                    "code": code,
                    "rule": rule_id,
                    "severity": Severity.ERROR.value,
                    "detail": detail,
                    "evidence": ev_dicts,
                    "fix": fix,
                    "fingerprint": fp,
                    "source": baseline.source,
                }
            )
            return True
        return False

    remaining_errors = 0
    warnings = 0
    abstained = False

    for v in active_verdicts:
        for check in v.checks:
            if check.ok:
                continue
            if check.severity == Severity.WARNING.value:
                warnings += 1
            elif check.severity == Severity.BLOCKED.value:
                blocked_items.append(
                    {"path": v.path, "id": check.ident, "detail": check.detail}
                )
            elif check.severity == Severity.ERROR.value:
                hit = _find_waiver(v.path, check.ident, None, [])
                if hit is not None:
                    idx, w = hit
                    matched_indices.add(idx)
                    if w.expires < current_date:
                        remaining_errors += 1
                        if idx not in expired_reported:
                            expired_reported.add(idx)
                            waiver_issues.append(
                                {
                                    "code": "E_WAIVER_EXPIRED",
                                    "severity": Severity.ERROR.value,
                                    "detail": (
                                        f"waiver for {w.code or w.rule} ({w.file_glob}) "
                                        f"expired on {w.expires.isoformat()}"
                                    ),
                                    "waiver": w.as_dict(),
                                }
                            )
                    else:
                        waived.append(
                            {
                                "file": os.path.basename(v.path),
                                "path": v.path,
                                "code": check.ident,
                                "rule": None,
                                "severity": Severity.ERROR.value,
                                "detail": check.detail,
                                "evidence": [],
                                "fix": fix_for(check),
                                "reason": w.reason,
                                "owner": w.owner,
                                "expires": w.expires.isoformat(),
                                "waiver_file": w.file_glob,
                                "source": w.source,
                            }
                        )
                elif not _try_baseline(
                    v.path, check.ident, None, check.detail, [], fix_for(check)
                ):
                    remaining_errors += 1

        skipped = [r for r in v.rules if not r.applicable]
        if any(r.rule_id in CRITICAL_RULES for r in skipped) or (
            v.rules and all(not r.applicable for r in v.rules)
        ):
            abstained = True
        if spec is not None and spec_error is None:
            req_rules = spec.rules_for_kind(v.kind)
            if req_rules:
                by_rule = {r.rule_id: r for r in v.rules}
                if any(rid not in by_rule or not by_rule[rid].applicable for rid in req_rules):
                    abstained = True

        for r in v.rules:
            if not r.applicable or r.ok:
                continue
            if r.severity is Severity.WARNING:
                warnings += 1
            elif r.severity is Severity.BLOCKED:
                blocked_items.append({"path": v.path, "id": r.code, "detail": r.detail})
            elif r.severity is Severity.ERROR:
                ev_dicts = [e.__dict__ for e in r.evidence]
                hit = _find_waiver(v.path, r.code, r.rule_id, ev_dicts)
                if hit is not None:
                    idx, w = hit
                    matched_indices.add(idx)
                    if w.expires < current_date:
                        remaining_errors += 1
                        if idx not in expired_reported:
                            expired_reported.add(idx)
                            waiver_issues.append(
                                {
                                    "code": "E_WAIVER_EXPIRED",
                                    "severity": Severity.ERROR.value,
                                    "detail": (
                                        f"waiver for {w.code or w.rule} ({w.file_glob}) "
                                        f"expired on {w.expires.isoformat()}"
                                    ),
                                    "waiver": w.as_dict(),
                                }
                            )
                    else:
                        waived.append(
                            {
                                "file": os.path.basename(v.path),
                                "path": v.path,
                                "code": r.code,
                                "rule": r.rule_id,
                                "severity": Severity.ERROR.value,
                                "detail": r.detail,
                                "evidence": ev_dicts,
                                "fix": r.fix,
                                "reason": w.reason,
                                "owner": w.owner,
                                "expires": w.expires.isoformat(),
                                "waiver_file": w.file_glob,
                                "source": w.source,
                            }
                        )
                elif not _try_baseline(
                    v.path, r.code, r.rule_id, r.detail, ev_dicts, r.fix
                ):
                    remaining_errors += 1

    if waiver_error is None:
        for idx, w in enumerate(waiver_list):
            if idx not in matched_indices:
                waiver_issues.append(
                    {
                        "code": "W_WAIVER_STALE",
                        "severity": (
                            Severity.ERROR.value if strict_waivers else Severity.WARNING.value
                        ),
                        "detail": (
                            f"waiver for {w.code or w.rule} ({w.file_glob}) matched no finding"
                        ),
                        "waiver": w.as_dict(),
                    }
                )

    issue_list = waiver_issues + baseline_issues + spec_issues
    # E_WAIVER_EXPIRED annotates a finding that is already restored into
    # remaining_errors; counting it here too would double-count one failure.
    issue_err_count = sum(
        1
        for wi in issue_list
        if wi["severity"] == Severity.ERROR.value and wi.get("code") != "E_WAIVER_EXPIRED"
    )
    issue_warn_count = sum(
        1 for wi in issue_list if wi["severity"] == Severity.WARNING.value
    )

    crashed = [v for v in verdicts if v.crashed]
    failures = remaining_errors + len(missing) + issue_err_count + len(crashed)
    if not verdicts and not allow_empty:
        # A job that produced nothing must never report success.
        failures += 1

    total_warnings = warnings + issue_warn_count
    total_blocked = len(blocked_items)

    if waiver_error is not None or baseline_error is not None or spec_error is not None:
        verdict = Verdict.UNKNOWN
    elif failures or crashed:
        verdict = Verdict.FAIL
    elif total_blocked or abstained:
        verdict = Verdict.UNKNOWN
    else:
        verdict = Verdict.PASS

    counts = {
        "files": len(verdicts),
        "checked": len(checked_verdicts),
        "failures": failures,
        "warnings": total_warnings,
        "blocked": total_blocked,
        "waived": len(waived),
        "baselined": len(baselined),
    }
    return Summary(
        verdict=verdict,
        counts=counts,
        missing=missing,
        blocked=blocked_items,
        waived=waived,
        waiver_issues=waiver_issues,
        abstained=abstained,
        baselined=baselined,
        baseline_issues=baseline_issues,
        spec_issues=spec_issues,
    )


def verify_paths(
    paths: list[str] | list[os.PathLike],
    profile: str = DEFAULT_PROFILE,
    delivery_mode: str = "normal",
) -> DeliveryVerdict:
    files = [verify_file(path, profile, delivery_mode=delivery_mode) for path in paths]
    notes: list[str] = []

    if not files:
        notes.append("no file was verified: the delivery is empty")

    if any(f.verdict is Verdict.FAIL for f in files):
        verdict = Verdict.FAIL
    elif not files or any(f.verdict is Verdict.UNKNOWN for f in files):
        verdict = Verdict.UNKNOWN
    else:
        verdict = Verdict.PASS

    return DeliveryVerdict(verdict=verdict, profile=profile, files=files, notes=notes)