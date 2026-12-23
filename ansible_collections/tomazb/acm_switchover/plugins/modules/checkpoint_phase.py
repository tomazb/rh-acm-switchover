# SPDX-License-Identifier: MIT

DOCUMENTATION = r"""
module: checkpoint_phase
short_description: Manage the controller-side switchover checkpoint
version_added: "0.1.0"
description:
  - Used by the collection roles to enter, complete, fail, or reset phases and to persist migration and teardown evidence.
  - The action plugin runs on the controller and stores the checkpoint at the configured file path.
  - Every call is refused, before it reads or writes the checkpoint, when a reserved internal name of the
    collection was supplied as an extra var.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  phase:
    type: str
    description: Switchover phase for a transition. Omit for a checkpoint data operation.
  status:
    type: str
    default: enter
    choices: [enter, pass, fail, reset, update]
    description: Phase transition to record. Use V(update) to persist a complete migration journal during a phase.
  checkpoint:
    type: dict
    description: Checkpoint settings from C(acm_switchover_execution.checkpoint), including enablement, backend, path, and reset controls.
        Outside the executing preflight identity barrier the reset controls never change the recorded operation identity.
  error:
    type: str
    description: Failure message to record for the phase.
  report_ref:
    type: path
    description: Path to a report artifact to associate with the phase.
  operational_data:
    type: dict
    description: Operational data associated with the phase.
  identity_barrier:
    type: bool
    description:
      - Verify the required hubs and establish the operation identity on entry to preflight. A value that
        is not a boolean is refused.
      - The identity includes the version of the collection the task runs from. A checkpoint that records
        another version is refused. One without a version, from an earlier build, takes the current one.
      - On entry to preflight, C(checkpoint.reset_from) never continues on hubs with other cluster UIDs.
        Only C(checkpoint.reset=true) does. It discards the checkpoint and binds the hubs of this run. It
        is refused in V(dry_run) mode and check mode, which discard nothing.
      - With C(check_mode=true) on the task, O(phase) can be V(activation), V(post_activation) or
        V(finalization) instead. The task then only compares the hubs with the identity the checkpoint
        records. It ignores C(checkpoint.reset) and C(checkpoint.reset_from), and a migration journal
        without a completed preflight does not refuse it.
      - An enabled checkpoint whose C(schema_version) is not V("2.0") is refused, because it cannot be
        compared. Only C(checkpoint.reset=true) on entry to preflight discards it.
  proof_hubs:
    type: list
    elements: str
    description:
      - With O(identity_barrier), the hub roles (V(primary), V(secondary)) a failure rescue writes to.
      - Each listed hub must be in the operation identity and already recorded in an enabled checkpoint;
        otherwise the proof is refused. Write it as a literal list in the task, never from a variable.
      - The task must also set O(identity_barrier=true) and O(checkpoint), and none of O(clear_argocd_repause),
        O(read_facts), O(teardown_record) and O(standalone_decommission_identity); otherwise it is refused.
      - The comparison is read-only. With an enabled checkpoint the task must set C(check_mode=true);
        otherwise it fails before any checkpoint transition or write.
      - The comparison ignores C(checkpoint.reset) and C(checkpoint.reset_from), so neither can excuse a mismatch.
      - With a disabled checkpoint there is no recorded identity to compare with. The task still reads and
        validates the hubs, and its success, without a RV(checkpoint), does not prove an earlier binding.
  standalone_decommission_identity:
    type: bool
    description: Establish the primary hub identity for a standalone decommission transition.
  hubs:
    type: dict
    description: Hub contexts and kubeconfig paths for the preflight identity barrier.
  operation:
    type: dict
    description: Effective switchover operation for the preflight identity barrier.
  execution:
    type: dict
    description: Execution settings for the preflight identity barrier.
  test_overrides:
    type: dict
    description: Fixture identities for the barrier in V(validate) or V(dry_run) mode.
  read_facts:
    type: bool
    description: Read checkpoint facts without performing a phase transition.
  teardown_record:
    type: dict
    description: Teardown evidence to persist for the specified resource key, expected UID, and teardown phase.
  argocd_repause:
    type: bool
    description: Record that a retry must re-pause Argo CD when a journaled phase fails.
  clear_argocd_repause:
    type: bool
    description: Clear the stored marker after a retry has re-paused Argo CD.
  propagate_refusal:
    type: dict
    description:
      - The C(code) and C(msg) of a policy refusal that a rescue caught. The task fails with that refusal again,
        still marked, so an enclosing rescue can tell it from an operational failure. It takes no other option.
"""

EXAMPLES = r"""
- name: Read facts from the configured checkpoint
  tomazb.acm_switchover.checkpoint_phase:
    read_facts: true
    checkpoint: "{{ acm_switchover_execution.checkpoint }}"
  register: checkpoint_result
"""

RETURN = r"""
changed:
  type: bool
  description: Whether the task wrote the checkpoint file.
  returned: on success
checkpoint:
  type: dict
  description: Checkpoint record for the requested operation.
  returned: on successful checkpoint operations
facts:
  type: dict
  description: Facts derived from the checkpoint for use by collection roles.
  returned: when entering a phase or reading or updating teardown data
skipped_phase:
  type: bool
  description: Whether the checkpoint indicates this phase should be skipped on resume.
  returned: when entering a phase
hub_identities:
  type: dict
  description: Identities established by the preflight barrier.
  returned: when the preflight identity barrier succeeds
argocd_repause_recorded:
  type: bool
  description: Whether the failed phase recorded the Argo CD re-pause requirement.
  returned: when recording a failure with O(argocd_repause=true)
"""
