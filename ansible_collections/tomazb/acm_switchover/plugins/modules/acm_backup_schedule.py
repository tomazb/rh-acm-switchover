# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_backup_schedule
short_description: Plan BackupSchedule pause or enable operations
description:
  - Computes the action required to pause or enable an ACM BackupSchedule without
    making any API calls. Returns a structured operation dict that callers apply.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  acm_version:
    description:
      - ACM version string (e.g. C(2.14.3)).
      - Required for C(pause) and C(enable); not used by C(repair_collision).
      - A version below 2.12 has no C(spec.paused) and fails the module with no operation planned.
    type: str
    default: ""
  intent:
    description:
      - Desired state. Use C(pause) during primary prep, C(enable) during finalization.
      - C(repair_collision) decides finalization's BackupSchedule collision repair from a fresh
        strict inventory; C(recreate) only when C(status.phase) is exactly C(BackupCollision).
        A paused schedule or an unreadable status or spec fails.
    required: true
    type: str
    choices: [pause, enable, repair_collision]
  schedules:
    description: List of BackupSchedule resource dicts from the Kubernetes API.
    type: list
    elements: dict
    default: []
  saved_schedule:
    description:
      - The BackupSchedule body saved at primary preparation, recreated on a hub
        without a BackupSchedule.
    type: dict
    default: {}
"""

EXAMPLES = r"""
- name: Pause backup schedules on primary hub
  tomazb.acm_switchover.acm_backup_schedule:
    acm_version: "{{ acm_primary_mch_info.resources[0].status.currentVersion }}"
    intent: pause
    schedules: "{{ acm_primary_backup_schedules_info.resources | default([]) }}"
  register: pause_op

- name: Enable backup schedules on new hub
  tomazb.acm_switchover.acm_backup_schedule:
    acm_version: "{{ acm_secondary_mch_info.resources[0].status.currentVersion }}"
    intent: enable
    schedules: "{{ acm_secondary_backup_schedules_info.resources | default([]) }}"
  register: enable_op
"""

RETURN = r"""
changed:
  description: Whether any BackupSchedule resource was modified.
  returned: always
  type: bool
operation:
  description: Planned operation derived from intent and current schedule state.
  returned: always
  type: dict
  contains:
    action:
      description: >
        Action to perform. C(patch) to update spec, C(create) to restore a saved body,
        C(none) when no change is required.
        For C(repair_collision): C(recreate), C(none) or C(missing).
      type: str
      sample: patch
    mode:
      description: Pause mechanism. Always C(pause) (C(spec.paused)).
      type: str
      sample: pause
    patch:
      description: Patch payload to apply. Present only when action is C(patch).
      type: dict
      returned: when action == 'patch'
      sample: {"spec": {"paused": true}}
"""

import copy
import re

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.backup_schedule import (
    classify_backup_schedule_collision,
)

ACM_VERSION_RE = re.compile(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?(?:[-+][A-Za-z0-9][A-Za-z0-9.+-]*)?\s*$")


def _parse_acm_version(acm_version: str) -> tuple[int, int, int]:
    match = ACM_VERSION_RE.match(acm_version)
    if not match:
        raise ValueError(
            f"Invalid ACM version format '{acm_version}'. "
            "Expected numeric major.minor or major.minor.patch version like '2.14.3' or '2.14.3-rc1'."
        )
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def backup_schedule_pause_mode(acm_version: str) -> str:
    """Return "pause"; a version without spec.paused is refused (#422: no delete-to-pause path)."""
    major, minor, _patch = _parse_acm_version(acm_version)
    if (major, minor) < (2, 12):
        raise ValueError(
            f"ACM {acm_version} has no BackupSchedule spec.paused support and is not a supported version; "
            "no BackupSchedule operation is planned."
        )
    return "pause"


def _build_saved_schedule_body(saved_schedule: dict) -> dict:
    body = copy.deepcopy(saved_schedule)
    metadata = body.get("metadata") or {}
    for key in (
        "uid",
        "resourceVersion",
        "creationTimestamp",
        "generation",
        "managedFields",
    ):
        metadata.pop(key, None)
    if metadata:
        body["metadata"] = metadata
    body.pop("status", None)
    body.setdefault("spec", {})
    body["spec"]["paused"] = False
    return body


def _backup_schedule_names(schedules: list[dict]) -> str:
    names = [schedule.get("metadata", {}).get("name") or "<unnamed>" for schedule in schedules]
    return ", ".join(names)


def build_backup_schedule_operation(
    acm_version: str,
    intent: str,
    schedules: list[dict],
    saved_schedule: dict | None = None,
) -> dict:
    if intent == "repair_collision":
        return {"action": classify_backup_schedule_collision(schedules)}
    mode = backup_schedule_pause_mode(acm_version)
    if len(schedules) > 1:
        raise ValueError(
            "Multiple BackupSchedules found: "
            f"{_backup_schedule_names(schedules)}. Refusing to choose one automatically."
        )
    if not schedules:
        if intent == "enable" and saved_schedule:
            return {
                "action": "create",
                "mode": mode,
                "body": _build_saved_schedule_body(saved_schedule),
            }
        return {"action": "none", "mode": mode}
    if intent == "pause":
        already_paused = all(s.get("spec", {}).get("paused", False) for s in schedules)
        if already_paused:
            return {"action": "none", "mode": mode}
        return {"action": "patch", "mode": mode, "patch": {"spec": {"paused": True}}}
    # intent == "enable"
    already_enabled = all(not s.get("spec", {}).get("paused", False) for s in schedules)
    if already_enabled:
        return {"action": "none", "mode": mode}
    return {"action": "patch", "mode": mode, "patch": {"spec": {"paused": False}}}


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "acm_version": {"type": "str", "default": ""},
            "intent": {"type": "str", "required": True, "choices": ["pause", "enable", "repair_collision"]},
            "schedules": {"type": "list", "elements": "dict", "default": []},
            "saved_schedule": {"type": "dict", "default": {}},
        },
        supports_check_mode=True,
    )
    try:
        operation = build_backup_schedule_operation(
            module.params["acm_version"],
            module.params["intent"],
            module.params["schedules"],
            module.params["saved_schedule"],
        )
    except ValueError as e:
        module.fail_json(msg=str(e))
    module.exit_json(
        changed=(operation["action"] not in ("none", "missing")),
        operation=operation,
    )


if __name__ == "__main__":
    main()
