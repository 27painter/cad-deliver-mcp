"""Configuration file loading, upward discovery, and precedence merging.

Supports `cad-deliver.toml`, `pyproject.toml [tool.cad-deliver]`, a user-level
config (`~/.config/cad-deliver/config.toml`, overridable via
`CAD_DELIVER_USER_CONFIG`), and ruff-style inline overrides
(`--config "profile = 'GB_T_TIER1'"`).

Precedence (highest wins):
    CLI flags > inline --config > explicit --config file > upward project config > user config > defaults

This module must never import CAD libraries, `parsers/`, or `pipeline`.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .models import Severity
from .rules import all_rules, available_profiles
from .rules.codes import ALL_CODES
from .waivers import KNOWN_CHECK_IDS

CONFIG_FILENAME = "cad-deliver.toml"
PYPROJECT_FILENAME = "pyproject.toml"
VALID_FORMATS = ("tty", "json", "sarif", "junit", "github")
KNOWN_CONFIG_KEYS = frozenset(
    {
        "profile",
        "require",
        "waivers",
        "baseline",
        "severity",
        "allowed_targets",
        "staging_dir",
        "format",
        "strict_waivers",
        "show_suppressed",
        "profiles",
        "rules_dir",
    }
)


class ConfigError(ValueError):
    """Raised when a configuration file or inline override is invalid."""


@dataclass
class Config:
    profile: str | None = None
    require: list[str] = field(default_factory=list)
    waivers: str | None = None
    baseline: str | None = None
    severity: dict[str, Severity] = field(default_factory=dict)
    allowed_targets: list[str] = field(default_factory=list)
    staging_dir: str | None = None
    format: str | None = None
    strict_waivers: bool = False
    show_suppressed: bool = False
    profiles: dict[str, list[str]] = field(default_factory=dict)
    rules_dir: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    _explicit: frozenset[str] = field(default_factory=frozenset, repr=False, compare=False)


def default_user_config_path() -> Path:
    override = os.environ.get("CAD_DELIVER_USER_CONFIG", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".config" / "cad-deliver" / "config.toml"


def _resolve_rel(raw: str, base_dir: Path | None) -> str:
    p = Path(raw)
    if p.is_absolute() or base_dir is None:
        return str(p)
    return str((base_dir / p).resolve())


def parse_config_table(
    table: dict, *, source: str, base_dir: Path | None = None
) -> Config:
    if not isinstance(table, dict):
        raise ConfigError(f"{source}: configuration must be a TOML table")

    warnings: list[str] = []
    for key in sorted(table):
        if key not in KNOWN_CONFIG_KEYS:
            warnings.append(f"{source}: unknown configuration key {key!r} (ignored)")

    explicit: set[str] = set()
    cfg = Config(sources=[source], warnings=warnings)

    if "profiles" in table:
        raw = table["profiles"]
        if not isinstance(raw, dict):
            raise ConfigError(f"{source}: 'profiles' must be a table mapping profile name to list of rule IDs")
        parsed_profiles: dict[str, list[str]] = {}
        for pname, rids in raw.items():
            if not isinstance(pname, str) or not pname.strip():
                raise ConfigError(f"{source}: profile name in [profiles] must be a non-empty string")
            if not isinstance(rids, list) or not all(isinstance(r, str) and r.strip() for r in rids):
                raise ConfigError(f"{source}: profile {pname!r} must map to a list of non-empty rule ID strings")
            parsed_profiles[pname.strip()] = [r.strip() for r in rids]
        cfg.profiles = parsed_profiles
        explicit.add("profiles")

    if "rules_dir" in table:
        raw = table["rules_dir"]
        if isinstance(raw, str):
            raw_dirs = [raw]
        elif isinstance(raw, list) and all(isinstance(d, str) and d.strip() for d in raw):
            raw_dirs = list(raw)
        else:
            raise ConfigError(f"{source}: 'rules_dir' must be a string path or list of paths")
        cfg.rules_dir = [_resolve_rel(d.strip(), base_dir) for d in raw_dirs]
        explicit.add("rules_dir")

    valid_profiles = set(available_profiles()) | {"normal", "half"} | set(cfg.profiles)
    if "profile" in table:
        raw = table["profile"]
        if not isinstance(raw, str) or not raw.strip():
            raise ConfigError(f"{source}: 'profile' must be a non-empty string")
        cfg.profile = raw.strip()
        explicit.add("profile")
        if cfg.profile not in valid_profiles and "profiles" not in table and "rules_dir" not in table:
            raise ConfigError(
                f"{source}: invalid profile {raw!r}; choose from {', '.join(sorted(valid_profiles))}"
            )

    if "require" in table:
        raw = table["require"]
        if isinstance(raw, str):
            cfg.require = [item.strip() for item in raw.split(",") if item.strip()]
        elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
            cfg.require = [item.strip() for item in raw if item.strip()]
        else:
            raise ConfigError(f"{source}: 'require' must be a list of strings or comma-separated string")
        explicit.add("require")

    for path_key in ("waivers", "baseline"):
        if path_key in table:
            raw = table[path_key]
            if not isinstance(raw, str) or not raw.strip():
                raise ConfigError(f"{source}: '{path_key}' must be a non-empty string")
            setattr(cfg, path_key, _resolve_rel(raw.strip(), base_dir))
            explicit.add(path_key)

    if "staging_dir" in table:
        raw = table["staging_dir"]
        if not isinstance(raw, str) or not raw.strip():
            raise ConfigError(f"{source}: 'staging_dir' must be a non-empty string")
        cfg.staging_dir = raw.strip()
        explicit.add("staging_dir")

    if "allowed_targets" in table:
        raw = table["allowed_targets"]
        if isinstance(raw, str):
            cfg.allowed_targets = [item.strip() for item in raw.split(";") if item.strip()]
        elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
            cfg.allowed_targets = [item.strip() for item in raw if item.strip()]
        else:
            raise ConfigError(
                f"{source}: 'allowed_targets' must be a list of strings or ';'-separated string"
            )
        explicit.add("allowed_targets")

    if "format" in table:
        raw = table["format"]
        if not isinstance(raw, str) or raw not in VALID_FORMATS:
            raise ConfigError(
                f"{source}: invalid format {raw!r}; choose from {', '.join(VALID_FORMATS)}"
            )
        cfg.format = raw
        explicit.add("format")

    if "severity" in table:
        raw = table["severity"]
        if not isinstance(raw, dict):
            raise ConfigError(f"{source}: 'severity' must be a table mapping code/check to 'error' or 'warning'")
        external_codes = {
            c for cls in all_rules().values() for c in getattr(cls, "codes", ())
        }
        known_codes = ALL_CODES | KNOWN_CHECK_IDS | external_codes
        sev_map: dict[str, Severity] = {}
        for code, level in raw.items():
            if not isinstance(code, str) or code not in known_codes:
                raise ConfigError(f"{source}: unknown code/check in severity table: {code!r}")
            if not isinstance(level, str) or level not in (Severity.ERROR.value, Severity.WARNING.value):
                raise ConfigError(
                    f"{source}: invalid severity {level!r} for {code!r}; expected 'error' or 'warning'"
                )
            sev_map[code] = Severity(level)
        cfg.severity = sev_map
        explicit.add("severity")

    for bool_key in ("strict_waivers", "show_suppressed"):
        if bool_key in table:
            raw = table[bool_key]
            if not isinstance(raw, bool):
                raise ConfigError(f"{source}: '{bool_key}' must be a boolean")
            setattr(cfg, bool_key, raw)
            explicit.add(bool_key)

    cfg._explicit = frozenset(explicit)
    return cfg


def _read_toml(path: Path) -> dict:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"invalid TOML in config file {path}: {exc}") from exc


def discover_config(
    targets: Sequence[str | os.PathLike],
    *,
    user_config: Path | None = None,
) -> Path | None:
    """Walk upward from the first target for `cad-deliver.toml` or `pyproject.toml`.

    Falls back to the user config (`~/.config/cad-deliver/config.toml` or
    `CAD_DELIVER_USER_CONFIG`) if no project config is found.
    """
    if targets:
        first = Path(targets[0])
        start = first.resolve() if first.is_dir() else first.resolve().parent
        cur = start
        while True:
            cad_cfg = cur / CONFIG_FILENAME
            if cad_cfg.is_file():
                return cad_cfg
            pyproj = cur / PYPROJECT_FILENAME
            if pyproj.is_file():
                data = _read_toml(pyproj)
                tool = data.get("tool")
                if isinstance(tool, dict) and isinstance(tool.get("cad-deliver"), dict):
                    return pyproj
            parent = cur.parent
            if parent == cur:
                break
            cur = parent

    ucfg = user_config if user_config is not None else default_user_config_path()
    if ucfg.is_file():
        return ucfg.resolve()
    return None


def load_config_file(path: str | os.PathLike) -> Config:
    target = Path(path)
    if not target.is_file():
        raise ConfigError(f"config file not found: {target}")
    data = _read_toml(target)
    resolved = target.resolve()
    if resolved.name.lower() == PYPROJECT_FILENAME:
        tool = data.get("tool")
        section = tool.get("cad-deliver") if isinstance(tool, dict) else None
        if not isinstance(section, dict):
            return Config(sources=[str(resolved)])
        table = section
    elif "tool" in data and isinstance(data["tool"], dict) and isinstance(data["tool"].get("cad-deliver"), dict):
        table = data["tool"]["cad-deliver"]
    else:
        table = data
    return parse_config_table(table, source=str(resolved), base_dir=resolved.parent)


def parse_inline_override(expr: str) -> Config:
    try:
        data = tomllib.loads(expr)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid inline --config expression {expr!r}: {exc}") from exc
    return parse_config_table(data, source=f"--config {expr}", base_dir=None)


def merge_configs(*configs: Config) -> Config:
    merged = Config()
    explicit: set[str] = set()
    for cfg in configs:
        merged.sources.extend(cfg.sources)
        merged.warnings.extend(cfg.warnings)
        if "profile" in cfg._explicit and cfg.profile is not None:
            merged.profile = cfg.profile
            explicit.add("profile")
        if "require" in cfg._explicit:
            merged.require = list(cfg.require)
            explicit.add("require")
        if "waivers" in cfg._explicit and cfg.waivers is not None:
            merged.waivers = cfg.waivers
            explicit.add("waivers")
        if "baseline" in cfg._explicit and cfg.baseline is not None:
            merged.baseline = cfg.baseline
            explicit.add("baseline")
        if "staging_dir" in cfg._explicit and cfg.staging_dir is not None:
            merged.staging_dir = cfg.staging_dir
            explicit.add("staging_dir")
        if "allowed_targets" in cfg._explicit:
            merged.allowed_targets = list(cfg.allowed_targets)
            explicit.add("allowed_targets")
        if "format" in cfg._explicit and cfg.format is not None:
            merged.format = cfg.format
            explicit.add("format")
        if "severity" in cfg._explicit:
            merged.severity.update(cfg.severity)
            explicit.add("severity")
        if "strict_waivers" in cfg._explicit:
            merged.strict_waivers = cfg.strict_waivers
            explicit.add("strict_waivers")
        if "show_suppressed" in cfg._explicit:
            merged.show_suppressed = cfg.show_suppressed
            explicit.add("show_suppressed")
        if "profiles" in cfg._explicit:
            merged.profiles.update(cfg.profiles)
            explicit.add("profiles")
        if "rules_dir" in cfg._explicit:
            merged.rules_dir.extend(cfg.rules_dir)
            explicit.add("rules_dir")
    merged._explicit = frozenset(explicit)
    return merged


def resolve_config(
    targets: Sequence[str | os.PathLike],
    *,
    config_args: Sequence[str] = (),
    isolated: bool = False,
    user_config: Path | None = None,
) -> Config:
    """Discover, load, and merge config layers in precedence order."""
    file_paths: list[str] = []
    inline_exprs: list[str] = []
    for item in config_args:
        if "=" in item and not Path(item).is_file():
            inline_exprs.append(item)
        else:
            file_paths.append(item)

    layers: list[Config] = []
    if not isolated and not file_paths:
        discovered = discover_config(targets, user_config=user_config)
        if discovered is not None:
            layers.append(load_config_file(discovered))

    for fp in file_paths:
        layers.append(load_config_file(fp))

    for expr in inline_exprs:
        layers.append(parse_inline_override(expr))

    return merge_configs(*layers)
