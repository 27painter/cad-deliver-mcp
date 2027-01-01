"""Pluggable standard rules.

Importing this package registers every rule, so a caller only needs

    from cad_deliver.rules import run_profile
    results = run_profile(drawing, "GB_T_TIER1")
"""

from .base import (
    BaseStandardRule,
    Evidence,
    RuleContext,
    RulePluginError,
    RuleResult,
    all_rules,
    get_rule,
    load_entry_point_rules,
    load_rules_from_dir,
    register_rule,
    unregister_external_rules,
)
from .codes import ALL_CODES, Code
from .registry import (
    DEFAULT_PROFILE,
    PROFILES,
    SEVERITY_PROFILES,
    TOOL_CODES,
    available_profiles,
    context_for,
    explain_identifier,
    register_profile,
    registry_snapshot,
    render_rules_markdown,
    reset_custom_profiles,
    rules_catalog,
    ruleset_digest,
    run_profile,
    suggest_identifiers,
)
from .taxonomy import ALIASES, ROLE_PRIORITY, LayerRole, Match, classify, normalise

# Importing the subpackage is what runs the @register_rule decorators.
from . import bbox, gb  # noqa: F401,E402  (after the names it depends on)

__all__ = [
    "ALIASES",
    "ALL_CODES",
    "BaseStandardRule",
    "Code",
    "DEFAULT_PROFILE",
    "Evidence",
    "LayerRole",
    "Match",
    "PROFILES",
    "ROLE_PRIORITY",
    "RuleContext",
    "RulePluginError",
    "RuleResult",
    "SEVERITY_PROFILES",
    "TOOL_CODES",
    "all_rules",
    "available_profiles",
    "classify",
    "context_for",
    "explain_identifier",
    "get_rule",
    "load_entry_point_rules",
    "load_rules_from_dir",
    "normalise",
    "register_profile",
    "register_rule",
    "registry_snapshot",
    "render_rules_markdown",
    "reset_custom_profiles",
    "rules_catalog",
    "ruleset_digest",
    "run_profile",
    "suggest_identifiers",
    "unregister_external_rules",
]