# Preflight discovery freshness implementation plan

> For agentic workers. Use Superpowers executing-plans to build the approved design task by task.

**Goal**
Make Collection execute preflight validate fresh discovery results.

**Architecture**
Keep sequential Kubernetes reads. Use one preview eligibility decision,
private registers, and a snapshot of the selected results for the current
invocation. The existing strict reader accepts the preflight decision for
its ManagedCluster fixture.

**Tech stack**
Ansible Collection tasks, kubernetes.core, pytest, and loopback fake APIs.

**Spec**
[Approved design](../specs/2026-11-30-preflight-discovery-freshness-design.md)

## Constraints

- Base and merge base `4264f136aa95e37f7cb8850638bfe402a035822a`.
- No edits to the protected runbook or skills. Keep #347 and #381 separate.
- Use the supported minimum and current foundation lanes. Runtime evidence
  uses loopback fixtures and a disposable checkout or test directory.

## Review focus

Check omitted execution mode, native check mode, partial previews,
restore-only on a previously used host, and the difference between an
empty mapped inventory and a failed LIST.

## Task 1. Enforce freshness in each discovery task

- [ ] Extend `tests/unit/test_preflight_parity.py` to verify all 16 ordinary
  reads keep their applicability and store results privately.
- [ ] Run the structural regression against base runtime code and record the
  baseline failure.
- [ ] In `roles/preflight/tasks/discover_resources.yml`, initialize the
  snapshot and calculate preview eligibility once per invocation. Preserve
  the read and failure order.
- [ ] Pass the decision through to `roles/activation/tasks/strict_read.yml`
  from preflight only. Use the private strict result at both backup consumers.
- [ ] Select the current results for version, namespace, RBAC namespace
  fallback, and backup validators. Restore-only gives empty ordinary primary
  inventories and omits the strict primary result.
- [ ] Run the structural and affected preflight unit tests.

## Task 2. Exercise supported entry points against loopback APIs

- [ ] Identify execute fixtures that actually reach discovery. Extend the
  existing connectivity and migration fakes for reads the fixtures need.
- [ ] Record and assert route, hub, and Velero query. Exercise normal
  execution, native check, omitted execution mode, preview with a missing
  fixture, and full then restore-only on one host.
- [ ] Cover mapped empty and failed LISTs. Assert that the first failed
  read prevents the next resource request.
- [ ] Run the affected integration tests at both version bounds.

## Task 3. Record and verify the candidate

- [ ] Update fixture guidance, variable reference, changelog and the
  Thermos tracker for this slice.
- [ ] Run Collection unit, integration and scenario tests, playbook syntax,
  Collection build, parity and documentation guardrails on the applicable
  lanes. Verify the base-relative protected-file diff and diff whitespace.
- [ ] Freeze the candidate for an independent pre-creation review.
  Open and link the PR after the gate passes.
