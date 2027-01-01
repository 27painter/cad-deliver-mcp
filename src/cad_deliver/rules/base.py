"""Rule plumbing: the result type, the abstract rule, and the registry.

A rule is a pure function of `ParsedDrawing`. It may not open a file, may not
import a CAD library, and may not know which profile invoked it — the profile
only changes the severity of what the rule reports.

That last part matters for the paper's architecture: rules describe facts
("the sheet is 400x280"), profiles decide what a fact costs ("block the
release"). Keeping the two apart is what makes a new standard a plugin rather
than a fork.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import hashlib
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import re
from typing import Literal

from ..models import ParsedDrawing, Severity


@dataclass
class Evidence:
    """One checkable fact behind a result.

    A verdict without evidence is a sentence. Every rule result carries the
    measured value, the expected value, and — where it exists — the location, so
    a human can confirm the machine without trusting it.
    """

    kind: Literal["measured", "expected", "location", "handle", "count", "name"]
    label: str
    value: str


@dataclass
class RuleResult:
    rule_id: str
    code: str
    ok: bool
    severity: Severity
    detail: str
    evidence: list[Evidence] = field(default_factory=list)
    fix: str | None = None     # a concrete action, not "please check"
    # False when the rule's precondition does not hold for this artefact. Such a
    # result never blocks: the rule says "this does not apply here", which is
    # neither a pass nor a failure. Collapsing it into either one is what makes a
    # gate produce structural false positives on artefacts it was not designed
    # for — a three-view drawing has open edges by construction, so a closure rule
    # fires on 100% of them, forever, no matter how it is tuned.
    applicable: bool = True
    confidence: Literal["measured", "inferred"] = "measured"
    fix_plan: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        data = {
            "rule": self.rule_id,
            "code": self.code,
            "ok": self.ok,
            "applicable": self.applicable,
            "severity": self.severity.value,
            "confidence": self.confidence,
            "detail": self.detail,
            "evidence": [e.__dict__ for e in self.evidence],
            "fix": self.fix,
        }
        if self.fix_plan:
            data["fix_plan"] = list(self.fix_plan)
        return data


@dataclass
class RuleContext:
    """Everything a rule needs that is not the drawing itself."""

    profile: str
    # code -> severity, already resolved for this profile. Rules ask for their
    # own severity instead of hard-coding one, so a profile can escalate a
    # finding without the rule knowing.
    severities: dict[str, Severity] = field(default_factory=dict)

    def severity(self, code: str, fallback: Severity = Severity.ERROR) -> Severity:
        return self.severities.get(code, fallback)


class BaseStandardRule(ABC):
    """One standard rule. Stateless: the same instance runs on any drawing."""

    rule_id: str
    gb_ref: str | None = None
    layer: Literal["geometry", "standard"] = "standard"
    default_severity: Severity = Severity.ERROR

    # Documentation metadata — single source of truth for `rules`, `explain`,
    # and auto-generated `docs/rules.md`.
    codes: tuple[str, ...] = ()
    summary: str = ""
    why: str = ""
    precondition_summary: str = ""
    thresholds: str = ""
    evidence_fields: tuple[str, ...] = ()
    fix_hint: str = ""
    code_docs: dict[str, dict[str, str]] = {}
    example_bad: str = ""
    example_good: str = ""
    version_added: str = "0.2.0"
    source: str = "builtin"

    @abstractmethod
    def check(self, drawing: ParsedDrawing, ctx: RuleContext) -> list[RuleResult]:
        """Return one result per assertion. Never raise on bad input."""
        raise NotImplementedError

    def precondition(self, drawing: ParsedDrawing) -> str | None:
        """Return why this rule does not apply here, or None when it does.

        A rule is written for a shape of artefact: a single-view profile drawing,
        a sheet with a title block, a dimension on a dimension layer. When the
        artefact is a different shape, the rule is not wrong — it is irrelevant.
        The difference matters because irrelevance repeats on every such file,
        while a wrong verdict is a bug that can be fixed.
        """
        return None


# We deliberately do not use a decorator that binds a profile to a rule: the
# sheet-size logic serves GB and ISO alike, and a decorator would force the same
# rule to be declared twice. The registry is a pool; profiles are lists into it.
_RULES: dict[str, type[BaseStandardRule]] = {}


class RulePluginError(ValueError):
    """Raised when an external rule fails validation or loading."""


_RULE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_.-]+$")
_FORBIDDEN_PLUGIN_IMPORTS = re.compile(
    r"^\s*(?:import|from)\s+(?:ezdxf|fitz|pymupdf|cad_deliver\.parsers)\b"
    r"|^\s*from\s+(?:\.\.|cad_deliver)\s+import\s+.*\bparsers\b",
    re.MULTILINE,
)


def register_rule(cls: type[BaseStandardRule]) -> type[BaseStandardRule]:
    if not getattr(cls, "rule_id", None):
        raise ValueError(f"{cls.__name__} has no rule_id")
    if cls.rule_id in _RULES and _RULES[cls.rule_id] is not cls:
        raise ValueError(f"duplicate rule_id: {cls.rule_id}")
    _RULES[cls.rule_id] = cls
    return cls


def validate_and_register_external_rule(
    cls: type, *, source: str = "external"
) -> str:
    """Validate and register an external BaseStandardRule subclass."""
    if not (isinstance(cls, type) and issubclass(cls, BaseStandardRule) and cls is not BaseStandardRule):
        raise RulePluginError(
            f"external rule {cls!r} must be a subclass of BaseStandardRule"
        )
    rule_id = getattr(cls, "rule_id", None)
    if not isinstance(rule_id, str) or not _RULE_ID_RE.match(rule_id):
        raise RulePluginError(
            f"{cls.__name__}: external rule_id {rule_id!r} must carry a namespace prefix "
            f"(e.g. 'co.title_code')"
        )
    if rule_id in _RULES and _RULES[rule_id] is not cls:
        raise RulePluginError(f"duplicate rule_id: {rule_id!r}")
    cls.source = source
    _RULES[rule_id] = cls
    return rule_id


def _extract_rule_classes(obj: object) -> list[type[BaseStandardRule]]:
    if isinstance(obj, type) and issubclass(obj, BaseStandardRule) and obj is not BaseStandardRule:
        return [obj]
    if callable(obj):
        produced = obj()
        if isinstance(produced, type):
            return [produced] if issubclass(produced, BaseStandardRule) and produced is not BaseStandardRule else []
        if isinstance(produced, (list, tuple)):
            return [
                c
                for c in produced
                if isinstance(c, type) and issubclass(c, BaseStandardRule) and c is not BaseStandardRule
            ]
        return []
    if hasattr(obj, "__dict__"):
        found: list[type[BaseStandardRule]] = []
        mod_name = getattr(obj, "__name__", None)
        for val in vars(obj).values():
            if (
                isinstance(val, type)
                and issubclass(val, BaseStandardRule)
                and val is not BaseStandardRule
                and (mod_name is None or val.__module__ == mod_name)
            ):
                found.append(val)
        return found
    return []


def load_entry_point_rules(group: str = "cad_deliver.rules") -> list[str]:
    """Load external rules declared via `[project.entry-points.\"cad_deliver.rules\"]`."""
    loaded_ids: list[str] = []
    eps = importlib.metadata.entry_points(group=group)
    for ep in eps:
        try:
            target = ep.load()
        except Exception as exc:  # noqa: BLE001
            raise RulePluginError(
                f"failed to load entry point {ep.name!r} ({ep.value}): {type(exc).__name__}: {exc}"
            ) from exc
        classes = _extract_rule_classes(target)
        if not classes:
            raise RulePluginError(
                f"entry point {ep.name!r} ({ep.value}) did not provide a BaseStandardRule subclass"
            )
        for cls in classes:
            loaded_ids.append(validate_and_register_external_rule(cls, source="external"))
    return loaded_ids


def load_rules_from_dir(rules_dir: str | os.PathLike) -> list[str]:
    """Load external rule Python files from a directory (`--rules-dir`)."""
    root = Path(rules_dir)
    if not root.is_dir():
        raise RulePluginError(f"rules directory not found: {root}")

    loaded_ids: list[str] = []
    for py_file in sorted(root.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        try:
            raw_bytes = py_file.read_bytes()
            text = raw_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RulePluginError(f"cannot read external rule file {py_file}: {exc}") from exc
        src_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if _FORBIDDEN_PLUGIN_IMPORTS.search(text):
            raise RulePluginError(
                f"external rule {py_file} violates layering: must not import ezdxf, pymupdf/fitz, or cad_deliver.parsers"
            )

        mod_name = f"cad_deliver_ext_{py_file.stem}_{abs(hash(str(py_file.resolve())))}"
        spec = importlib.util.spec_from_file_location(mod_name, str(py_file))
        if spec is None or spec.loader is None:
            raise RulePluginError(f"cannot create import spec for {py_file}")
        module = importlib.util.module_from_spec(spec)
        snapshot = dict(_RULES)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001
            _RULES.clear()
            _RULES.update(snapshot)
            raise RulePluginError(
                f"failed to import external rule file {py_file}: {type(exc).__name__}: {exc}"
            ) from exc

        # Restore registry before explicit validation so files that used
        # @register_rule still go through prefix, duplicate, and source checks.
        _RULES.clear()
        _RULES.update(snapshot)

        classes = _extract_rule_classes(module)
        if not classes:
            raise RulePluginError(
                f"external rule file {py_file} defines no BaseStandardRule subclass"
            )
        for cls in classes:
            cls._source_sha256 = src_sha256
            cls._source_file = str(py_file.resolve())
            loaded_ids.append(validate_and_register_external_rule(cls, source="external"))
    return loaded_ids


def unregister_external_rules() -> None:
    """Remove all non-builtin rules (used mainly by tests)."""
    for rule_id in [k for k, cls in _RULES.items() if getattr(cls, "source", "builtin") != "builtin"]:
        del _RULES[rule_id]


def get_rule(rule_id: str) -> BaseStandardRule:
    try:
        return _RULES[rule_id]()
    except KeyError:
        raise KeyError(f"no rule registered as {rule_id!r}") from None


def all_rules() -> dict[str, type[BaseStandardRule]]:
    return dict(_RULES)