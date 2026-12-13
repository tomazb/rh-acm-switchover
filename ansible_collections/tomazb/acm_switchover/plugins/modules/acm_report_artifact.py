# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_report_artifact
short_description: Validate and write a controller-side JSON report artifact
description:
  - Applies the collection safe-path policy to a report artifact path before touching the controller filesystem.
  - Writes structured JSON reports with stable pretty-print formatting.
  - Supports check mode by validating the mode and path and reporting whether the artifact would change, without
    creating directories, writing or truncating files, or changing permissions.
  - Refuses a destination that resolves to the run's checkpoint file or one of its lock files (same realpath, or the
    same device and inode), before reading, opening or changing the mode of the destination, in check mode too.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  path:
    description: Destination path for the JSON report artifact.
    required: true
    type: str
  report:
    description: Structured JSON-compatible report payload to write.
    required: true
    type: dict
  mode:
    description:
      - File mode for the written report artifact.
      - Must be an octal permission string such as C(0644); symbolic modes are not supported.
      - Must grant the file owner read and write permissions so later runs can manage the artifact idempotently.
    required: false
    type: str
    default: "0644"
  checkpoint:
    description:
      - Checkpoint settings of the run, normally C(acm_switchover_execution.checkpoint), or C({}) for the default path.
      - The action plugin resolves C(checkpoint.path) on the controller against the working directory
        C(tomazb.acm_switchover.checkpoint_phase) uses, whether or not checkpointing is enabled, and the write is refused
        when C(path) aliases that file or one of its lock files.
      - A missing, null or empty C(checkpoint.path) protects the default C(.state/checkpoint.json); any other
        string, whitespace included, is protected where C(tomazb.acm_switchover.checkpoint_phase) resolves it; a
        non-string C(checkpoint.path) is refused.
    required: true
    type: dict
"""

EXAMPLES = r"""
- name: Write switchover report artifact
  tomazb.acm_switchover.acm_report_artifact:
    path: "{{ (acm_switchover_execution.report_dir | default('./artifacts')) ~ '/switchover-report.json' }}"
    report: "{{ acm_switchover_report }}"
    checkpoint: "{{ (acm_switchover_execution | default({})).checkpoint | default({}, true) }}"
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.artifacts import (
    ArtifactWriteError,
    write_json_artifact,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    ValidationError,
)


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "path": {"type": "str", "required": True},
            "report": {"type": "dict", "required": True},
            "mode": {"type": "str", "default": "0644"},
            # Set by the action plugin from the task's `checkpoint` option (#683).
            "checkpoint_path": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )

    destination = module.params["path"]
    report = module.params["report"]
    mode = module.params["mode"]

    try:
        output_path, changed = write_json_artifact(
            report=report,
            destination=destination,
            checkpoint_path=module.params["checkpoint_path"],
            check_mode=module.check_mode,
            mode=mode,
        )
    except (ArtifactWriteError, ValidationError) as exc:
        module.fail_json(msg=str(exc), path=destination)
        return

    module.exit_json(changed=changed, path=output_path)


if __name__ == "__main__":
    main()
