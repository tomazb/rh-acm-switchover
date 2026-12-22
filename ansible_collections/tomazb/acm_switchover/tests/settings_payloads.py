"""Complete settings dictionaries for tests that build their own variables (#630).

A supplied ``acm_switchover_operation``, ``acm_switchover_features``, ``acm_switchover_execution``
or ``acm_switchover_rbac_bootstrap`` must carry every documented key, or every entry point
refuses it before the first read. A test that supplies one therefore starts from the
collection default and overrides only what it exercises. The defaults are the role defaults,
which ``tests/unit/test_settings_dictionary_contract.py`` holds equal to the documented keys.

Tests that mean to supply a partial dictionary (refusal tests) build it themselves.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

_COLLECTION = Path(__file__).resolve().parents[1]
_DEFAULTS_FILES = {
    "acm_switchover_operation": "roles/preflight/defaults/main.yml",
    "acm_switchover_features": "roles/preflight/defaults/main.yml",
    "acm_switchover_execution": "roles/preflight/defaults/main.yml",
    "acm_switchover_rbac_bootstrap": "roles/rbac_bootstrap/defaults/main.yml",
}


def _merge(base: dict, overrides: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def complete_settings(name: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the collection default for settings dictionary ``name``, deep-merged with ``overrides``.

    Two values are never filled in, because a test that left them out may rely on a read's
    fallback that differs from the default: the execution ``mode`` (reads fall back to
    ``dry_run``, the default is ``execute``) and the ``checkpoint.path`` of an enabled
    checkpoint (refused when absent). A test that supplies either dictionary states them.
    """
    defaults_file = _COLLECTION / _DEFAULTS_FILES[name]
    defaults = yaml.safe_load(defaults_file.read_text(encoding="utf-8"))[name]
    overrides = overrides or {}
    if name == "acm_switchover_execution":
        if "mode" not in overrides:
            raise ValueError("state the execution mode; complete_settings does not fill it in")
        checkpoint = overrides.get("checkpoint") or {}
        if checkpoint.get("enabled") is True and "path" not in checkpoint:
            raise ValueError("state the path of an enabled checkpoint; complete_settings does not fill it in")
    if name == "acm_switchover_operation" and overrides.get("restore_only") is True:
        # Under restore_only the validator's own fallbacks are method=full and old_hub_action=none.
        defaults.update(method="full", old_hub_action="none")
    return _merge(defaults, overrides)


SETTINGS_NAMES = tuple(_DEFAULTS_FILES)


def with_complete_settings(variables: dict[str, Any]) -> dict[str, Any]:
    """Return ``variables`` with every settings dictionary it supplies completed by ``complete_settings``."""
    completed = dict(variables)
    for name in SETTINGS_NAMES:
        if name in completed:
            completed[name] = complete_settings(name, completed[name])
    return completed
