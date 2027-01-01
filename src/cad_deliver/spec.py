"""Declarative delivery requirement specification (`--spec`).

Inspired by buildingSMART IDS: moves "what this delivery must contain and
which rules/values apply" out of CLI flags into a hashable TOML or JSON file.

Three-state semantics stay intact:
    missing required artefact/value  -> FAIL
    required rule not applicable     -> UNKNOWN (never downgraded to PASS)

This module must never import CAD libraries, `parsers/`, or `pipeline`.
"""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .rules import all_rules, available_profiles

KIND_ALIASES: dict[str, str] = {
    "dxf": "drawing",
    "dwg": "drawing",
    "drawing": "drawing",
    "pdf": "pdf",
    "step": "step",
    "stp": "step",
    "model": "model",
    "report": "report",
}

SPEC_VALUE_CHECKS: dict[str, tuple[str, ...]] = {
    "material": ("standards.material", "standards.material_table"),
    "ra": ("standards.roughness",),
    "fit": ("standards.fit",),
    "heat_treatment": ("standards.heat_treatment",),
    "surface_treatment": ("standards.surface_treatment",),
    "general_tolerance": ("standards.general_tolerance",),
}

OPTIONAL_STANDARD_CHECKS: frozenset[str] = frozenset(
    {
        "standards.fit",
        "standards.heat_treatment",
        "standards.surface_treatment",
        "standards.general_tolerance",
    }
)


class SpecError(ValueError):
    """Raised when a delivery spec file or inline JSON payload is invalid."""


@dataclass(frozen=True)
class SpecRequirement:
    kind: str
    rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliverySpec:
    profile: str | None = None
    require: tuple[SpecRequirement, ...] = ()
    values: dict[str, bool] = field(default_factory=dict)
    waivers: str | None = None
    source: str = ""
    sha256: str = ""

    @property
    def required_kinds(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for req in self.require:
            if req.kind not in seen:
                seen.add(req.kind)
                out.append(req.kind)
        return out

    def rules_for_kind(self, kind: str) -> list[str]:
        canonical = KIND_ALIASES.get(kind.lower(), kind.lower())
        seen: set[str] = set()
        out: list[str] = []
        for req in self.require:
            if req.kind == canonical:
                for rid in req.rules:
                    if rid not in seen:
                        seen.add(rid)
                        out.append(rid)
        return out

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "sha256": self.sha256,
            "profile": self.profile,
            "require": [{"kind": r.kind, "rules": list(r.rules)} for r in self.require],
            "values": dict(self.values),
            "waivers": self.waivers,
        }


def _parse_spec_data(
    data: dict,
    *,
    source: str,
    digest_hex: str,
    base_dir: Path | None = None,
) -> DeliverySpec:
    if not isinstance(data, dict):
        raise SpecError(f"{source}: spec root must be a table/object")

    profile: str | None = None
    if "profile" in data:
        raw_p = data["profile"]
        valid = set(available_profiles()) | {"normal", "half"}
        if not isinstance(raw_p, str) or raw_p not in valid:
            raise SpecError(
                f"{source}: unknown profile {raw_p!r}; choose from {', '.join(sorted(valid))}"
            )
        profile = raw_p

    known_rules = set(all_rules())
    requirements: list[SpecRequirement] = []
    if "require" in data:
        raw_req = data["require"]
        if not isinstance(raw_req, list):
            raise SpecError(f"{source}: 'require' must be a list of tables or kind strings")
        for idx, item in enumerate(raw_req, start=1):
            if isinstance(item, str):
                kind = KIND_ALIASES.get(item.strip().lower())
                if not kind:
                    raise SpecError(f"{source}: require #{idx}: unknown kind {item!r}")
                requirements.append(SpecRequirement(kind=kind, rules=()))
            elif isinstance(item, dict):
                raw_kind = item.get("kind")
                if not isinstance(raw_kind, str) or not raw_kind.strip():
                    raise SpecError(f"{source}: require #{idx}: 'kind' must be a non-empty string")
                kind = KIND_ALIASES.get(raw_kind.strip().lower())
                if not kind:
                    raise SpecError(f"{source}: require #{idx}: unknown kind {raw_kind!r}")
                raw_rules = item.get("rules", [])
                if not isinstance(raw_rules, list) or not all(
                    isinstance(r, str) and r.strip() for r in raw_rules
                ):
                    raise SpecError(
                        f"{source}: require #{idx}: 'rules' must be a list of rule ID strings"
                    )
                rule_ids = tuple(r.strip() for r in raw_rules)
                unknown = [r for r in rule_ids if r not in known_rules]
                if unknown:
                    raise SpecError(
                        f"{source}: require #{idx}: unknown rule(s): {', '.join(unknown)}"
                    )
                requirements.append(SpecRequirement(kind=kind, rules=rule_ids))
            else:
                raise SpecError(f"{source}: require #{idx}: must be a string or table")

    values: dict[str, bool] = {}
    if "values" in data:
        raw_vals = data["values"]
        if not isinstance(raw_vals, dict):
            raise SpecError(f"{source}: 'values' must be a table mapping field name to boolean")
        for k, v in raw_vals.items():
            if k not in SPEC_VALUE_CHECKS:
                raise SpecError(
                    f"{source}: unknown value key {k!r}; choose from {', '.join(sorted(SPEC_VALUE_CHECKS))}"
                )
            if not isinstance(v, bool):
                raise SpecError(f"{source}: values.{k} must be a boolean")
            values[k] = v

    waivers: str | None = None
    if "waivers" in data:
        raw_w = data["waivers"]
        if not isinstance(raw_w, str) or not raw_w.strip():
            raise SpecError(f"{source}: 'waivers' must be a non-empty string path")
        wp = Path(raw_w.strip())
        waivers = str(wp if (wp.is_absolute() or base_dir is None) else (base_dir / wp).resolve())

    return DeliverySpec(
        profile=profile,
        require=tuple(requirements),
        values=values,
        waivers=waivers,
        source=source,
        sha256=digest_hex,
    )


def load_spec(path_or_inline: str | os.PathLike | dict) -> DeliverySpec:
    """Load a DeliverySpec from a TOML/JSON file path or inline JSON string/dict."""
    if isinstance(path_or_inline, dict):
        canonical = json.dumps(path_or_inline, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return _parse_spec_data(
            path_or_inline,
            source="inline",
            digest_hex=hashlib.sha256(canonical).hexdigest(),
            base_dir=None,
        )

    if isinstance(path_or_inline, str) and path_or_inline.lstrip().startswith("{"):
        raw_bytes = path_or_inline.encode("utf-8")
        try:
            data = json.loads(path_or_inline)
        except json.JSONDecodeError as exc:
            raise SpecError(f"invalid inline JSON spec: {exc}") from exc
        return _parse_spec_data(
            data,
            source="inline",
            digest_hex=hashlib.sha256(raw_bytes).hexdigest(),
            base_dir=None,
        )

    target = Path(path_or_inline)
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        raise SpecError(f"cannot read spec file {target}: {exc}") from exc
    digest_hex = hashlib.sha256(raw_bytes).hexdigest()
    resolved = target.resolve() if target.exists() else target

    try:
        text = raw_bytes.decode("utf-8")
        if resolved.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            data = tomllib.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SpecError(f"invalid spec file {target}: {exc}") from exc

    return _parse_spec_data(
        data,
        source=str(resolved),
        digest_hex=digest_hex,
        base_dir=resolved.parent,
    )
