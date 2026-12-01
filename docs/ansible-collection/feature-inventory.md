# ACM Switchover Feature Inventory

Date: 2026-05-12
Source: `acm_switchover.py`, `lib/validation.py`, `scripts/`

## Purpose

This document records the current migration-control subset of operator-facing behavior that the
collection migration must account for.

## Top-Level Variable Namespaces

- `acm_switchover_hubs`
- `acm_switchover_operation`
- `acm_switchover_features`
- `acm_switchover_execution`
- `acm_switchover_decommission`
- `acm_switchover_rbac_bootstrap`

## Core Switchover and Validation Inputs

| Current CLI Flag | Collection Variable | Current Boundary | Notes |
| --- | --- | --- | --- |
| `--primary-context` | `acm_switchover_hubs.primary.context` | yes | Required in supported flows |
| `--secondary-context` | `acm_switchover_hubs.secondary.context` | yes | Required in core switchover flows |
| `--method` | `acm_switchover_operation.method` | yes | `passive` or `full` |
| `--old-hub-action` | `acm_switchover_operation.old_hub_action` | yes | `secondary`, `decommission`, or `none` |
| `--activation-method` | `acm_switchover_operation.activation_method` | yes | `restore` only valid with passive |
| `--min-managed-clusters` | `acm_switchover_operation.min_managed_clusters` | yes | Implemented; derivation semantics are in the CLI migration map |
| `--validate-only` | `acm_switchover_execution.mode=validate` | yes | Implemented; non-mutating, and refused by `rbac_bootstrap.yml` and `argocd_resume.yml` as Python refuses it with `--setup` and `--argocd-resume-only` |
| `--dry-run` | `acm_switchover_execution.mode=dry_run` | yes | Implemented; results report planned changes, never applied ones |
| `--verbose` | `acm_switchover_execution.verbose` | yes | Not implemented: declared in role defaults, read by no role task, playbook or plugin |
| `--force` | `acm_switchover_execution.force` | yes | Not implemented: declared in role defaults, read by no role task, playbook or plugin; the Python `--force` overrides have no Collection counterpart |
| `--state-file` | `acm_switchover_execution.checkpoint.path` | yes | Implemented by `plugins/action/checkpoint_phase.py` when `checkpoint.enabled: true` |
| `--reset-state` | `acm_switchover_execution.checkpoint.reset` | yes | Implemented by `plugins/action/checkpoint_phase.py` |

## Deferred Inputs

Deferred phase numbers refer to later Ansible Collection rewrite implementation phases.

| Current CLI Flag | Collection Variable | Deferred Phase | Notes |
| --- | --- | --- | --- |
| `--decommission` | `playbooks/decommission.yml` plus `acm_switchover_decommission` | 6 | Implemented as a standalone playbook |
| `--setup` | `playbooks/rbac_bootstrap.yml` plus `acm_switchover_rbac_bootstrap` | 6 | Implemented as RBAC bootstrap content |
| `--argocd-manage` | `acm_switchover_features.argocd.manage` | 5 | Implemented in core playbooks and `argocd_resume.yml` |
| `--argocd-resume-only` | `playbooks/argocd_resume.yml` | 5 | Implemented as explicit resume playbook |
| `--admin-kubeconfig` | `acm_switchover_hubs.primary.kubeconfig` | 6 | RBAC bootstrap target credential |
| `--role` | `acm_switchover_rbac_bootstrap.role` | 6 | RBAC bootstrap only |
| `--token-duration` | `acm_switchover_rbac_bootstrap.token_duration` | 6 | RBAC bootstrap only |
| `--output-dir` | `acm_switchover_rbac_bootstrap.output_dir` | 6 | RBAC bootstrap only |
| `--skip-kubeconfig-generation` | `acm_switchover_rbac_bootstrap.generate_kubeconfigs=false` | 6 | RBAC bootstrap only. Already the Collection default: Python `--setup` generates kubeconfigs unless this flag is given |
| `--include-decommission` | `acm_switchover_rbac_bootstrap.include_decommission` | 6 | RBAC bootstrap only |

## Further Mapped Inputs

These CLI flags are also mapped. The [CLI migration map](../../ansible_collections/tomazb/acm_switchover/docs/cli-migration-map.md) owns the details.

| Current CLI Flag | Collection Variable | Notes |
| --- | --- | --- |
| `--restore-only` | `playbooks/restore_only.yml`, or `acm_switchover_operation.restore_only` on a direct role entry | Implemented |
| `--manage-auto-import-strategy` | `acm_switchover_features.manage_auto_import_strategy` | Implemented |
| `--skip-managed-cluster-expectations` | `acm_switchover_operation.skip_managed_cluster_expectations` | Implemented |
| `--managed-cluster-expectation-waiver-scope`, `--managed-cluster-expectation-waiver-actor`, `--managed-cluster-expectation-waiver-reason`, `--managed-cluster-expectation-waiver-request-id` | `acm_switchover_operation.managed_cluster_expectation_waiver` (`scope`, `actor`, `reason`, `request_id`) | Implemented |
| `--repair-migration-cleanup` | an `acm_switchover_operation.migration_cleanup_repair` block (no separate variable) | Implemented |
| `--cleanup-repair-actor`, `--cleanup-repair-reason`, `--cleanup-repair-evidence`, `--cleanup-repair-run-id`, `--cleanup-repair-operation-id` | `acm_switchover_operation.migration_cleanup_repair` (`actor`, `reason`, `inspected_evidence`, `run_id`, `operation_id`) | Implemented |
| `--report-dir` | `acm_switchover_execution.report_dir` | Implemented |
| `--acknowledge-observability-not-migrated` | `acm_switchover_decommission.acknowledge_observability_not_migrated` | Implemented |
| `--skip-observability-checks` | `acm_switchover_features.skip_observability_checks` | Implemented |
| `--disable-observability-on-secondary` | `acm_switchover_features.disable_observability_on_secondary` | Deprecated on both sides: input validation only, no behaviour |
| `--skip-gitops-check` | `acm_switchover_features.skip_gitops_check` | Implemented |
| `--skip-rbac-validation` | `acm_switchover_features.skip_rbac_validation` | Implemented |
| `--argocd-resume-on-failure` | `acm_switchover_features.argocd.resume_on_failure` | Implemented |
| `--non-interactive` | `acm_switchover_decommission.confirmed=true` | Decommission automation |
| `--log-format` | none | Ansible output formatting comes from the selected callback plugin |

## Validation Rules Preserved Conceptually

- secondary context required for normal switchovers
- `activation_method=restore` requires `method=passive`
- path validation must still block traversal and shell metacharacters
- AAP survey values and `extra_vars` are untrusted inputs
- RBAC self-validation and bootstrap remain dual-supported parity contracts

## Execution Modes

Implemented:

- `execute`
- `validate`
- `dry_run`

Operator playbooks in `playbooks/`:

- `preflight`
- `switchover`
- `restore_only`
- `decommission`
- `argocd_resume`
- `rbac_bootstrap`
- `discovery`

`playbooks/argocd_manage_test.yml` is an integration-test playbook, not an operator entry point.
