# Collection Architecture

## Foundations

- collection-first migration
- controller-side execution for both CLI and AAP
- explicit phases as operator-facing boundaries
- stock `kubernetes.core` first
- thin custom plugins for report artifacts, checkpoints, validation, restore planning, RBAC, and safe paths

## Current Boundaries

The collection defines:

- collection layout
- variable contract
- playbook entrypoints
- role boundaries
- schema-versioned report artifacts
- checkpoint contract (required in execute mode for the R4-04 migration-evidence journal; see [artifact-schema.md](artifact-schema.md))
- RBAC bootstrap and validation contracts
- decommission observability autodetection
- release parity guardrails for report, checkpoint, decommission, restore-only, switchover, and RBAC/bootstrap artifacts

The collection deliberately does not implement full kubeconfig/context enumeration. Use `scripts/discover-hub.sh` for that bridge workflow during coexistence.

## Trusted identity barrier

The preflight `identity_barrier` is owned by the `checkpoint_phase` action
plugin. It validates required role contexts, reads the live `kube-system`
Namespace UID with `kubernetes.core.k8s_info`, checks that normal two-hub UIDs
differ, and passes the trusted result to checkpoint identity handling. The UID
evidence stays action-local; public facts, registered values, cached data, and
caller-supplied `cluster_uid` fields do not authorize this decision.

```mermaid
flowchart TD
    A[identity_barrier] --> B[Validate role contexts]
    B --> C[Read live Namespace UIDs]
    C --> D{Distinct trusted UIDs?}
    D -->|no| E[Fail before Kubernetes mutation or mutation-capable recovery]
    E --> I[Controller reporting may still write]
    D -->|yes| F[Checkpoint identity handling, including disabled checkpoints]
    F --> G[Post-barrier preflight and switchover phases]
    G -->|failure| H[Failure after post-barrier preflight or switchover phases]
    H --> J[Existing recovery]
    G -->|complete| I
```

`validate` and `dry_run` may use the explicit test-only non-live override.
`execute`, including native check mode, still reads live UIDs. Restore-only
requires only a secondary UID. What `reset` and `reset_from` may change here is part of the
[checkpoint contract](artifact-schema.md#checkpoint-resume-and-reset). The executing barrier is the only
switchover step that writes the recorded identity; later transitions use the recorded one, whatever
the reset directives say.

The phase role entries, the completed-finalization assessment and the playbooks' failure rescue
use the same argument with a later `phase` on a `check_mode: true` task. That form only compares
the hubs with the identity the checkpoint records: it ignores reset directives, refuses an enabled
checkpoint whose schema is not `2.0`, which it cannot compare, and is not refused over a migration
journal that no completed preflight precedes. Entering preflight, and
`primary_prep`'s own checkpoint entry, still are.

## Parity Notes

- Preflight, activation, post-activation, finalization, RBAC validation, Argo CD management, discovery classification, decommission, reports, and checkpoint behavior are dual-supported.
- `kubernetes.core` tasks plus Ansible `until` loops replace Python's `KubeClient` and waiter helpers where they preserve the same operator-facing behavior.
- Constants live in `plugins/module_utils/constants.py`; the collection cannot import Python CLI constants.
