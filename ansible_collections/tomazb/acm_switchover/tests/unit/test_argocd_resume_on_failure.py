"""Tests to verify ArgoCD resume-on-failure rescue blocks in playbooks."""

import pathlib

import yaml
from yaml_contract_helpers import _workflow_entry_sections

PLAYBOOK_DIR = pathlib.Path(__file__).resolve().parents[2] / "playbooks"
DEFAULTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles" / "argocd_manage" / "defaults"
ROLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles"


def _load_playbook(name: str) -> list[dict]:
    return yaml.safe_load((PLAYBOOK_DIR / name).read_text())


def _get_task_block(playbook: list[dict]) -> dict:
    """Return the block that carries the rescue: the post-identity block nested in the
    reporting block, which is never entered by an identity-barrier failure."""
    for play in playbook:
        for task in play.get("tasks", []):
            if "block" in task:
                if "rescue" in task:
                    return task
                nested = [child for child in task["block"] if "rescue" in child]
                if nested:
                    return nested[0]
    raise AssertionError("No rescue block found in playbook")


_RESCUED_CODE = "{{ ansible_failed_result.acm_switchover_policy_refusal }}"


def _propagates_refusals_only(rescue: list[dict]) -> bool:
    """Whether a best-effort block's rescue only re-raises a rescued #517 policy refusal."""
    if len(rescue) != 1:
        return False
    (task,) = rescue
    propagated = (task.get("tomazb.acm_switchover.checkpoint_phase") or {}).get("propagate_refusal") or {}
    return propagated.get("code") == _RESCUED_CODE and task.get("when") == [
        "lookup('tomazb.acm_switchover.admit_internal_inputs')",
        "ansible_failed_result.acm_switchover_policy_refusal is defined",
    ]


def _effective_rescue(rescue_tasks: list[dict]) -> list[dict]:
    """The rescue with each best-effort block read as its one task under the block's condition.

    #517: the journal-free resume and reset steps are blocks whose rescue swallows an
    ordinary failure (as ``ignore_errors`` did) but re-raises a policy refusal.
    """
    effective = []
    for task in rescue_tasks:
        if "block" in task and len(task["block"]) == 1 and _propagates_refusals_only(task.get("rescue") or []):
            effective.append({**task["block"][0], "when": task.get("when", []), "_best_effort": True})
        else:
            effective.append(task)
    return effective


def _get_switchover_recovery_blocks(playbook: list[dict]) -> tuple[dict, dict]:
    """Return the outer reporting block and its post-identity recovery block."""
    tasks = playbook[0].get("tasks", [])
    outer = next(task for task in tasks if task.get("name") == "Run switchover phases with reporting")
    nested = next(task for task in outer["block"] if task.get("name") == "Run post-barrier switchover phases")
    return outer, nested


# --- defaults ---


def test_resume_on_failure_default_is_false():
    """resume_on_failure must default to false in argocd_manage defaults."""
    defaults = yaml.safe_load((DEFAULTS_DIR / "main.yml").read_text())
    resume = defaults.get("acm_switchover_features", {}).get("argocd", {}).get("resume_on_failure")
    assert resume is False, f"Expected resume_on_failure=false, got {resume!r}"


# --- switchover.yml ---


def test_switchover_recovery_is_nested_after_the_identity_barrier():
    """Only post-identity work may enter the switchover recovery path."""
    playbook = _load_playbook("switchover.yml")
    outer, nested = _get_switchover_recovery_blocks(playbook)

    assert "rescue" not in outer
    identity_index = next(
        index
        for index, task in enumerate(outer["block"])
        if task.get("name") == "Establish trusted identity and checkpoint barrier"
    )
    nested_index = outer["block"].index(nested)
    assert identity_index < nested_index

    identity_task = outer["block"][identity_index]
    assert identity_task["ansible.builtin.include_role"] == {
        "name": "tomazb.acm_switchover.preflight",
        "tasks_from": "identity_barrier",
    }
    assert "rescue" in nested
    assert _workflow_entry_sections(outer)[3] is nested
    # #669: a run refused for K8S_AUTH_* writes no report.
    assert [task.get("name") for task in outer["always"]] == [
        "Refuse K8S_AUTH_* connection overrides before any Kubernetes call",
        "Build switchover report contract",
        "Write switchover report artifact",
    ]


def test_switchover_rescue_resumes_argocd_on_secondary():
    """switchover.yml rescue must attempt ArgoCD resume on secondary hub."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    resume_tasks = [
        t
        for t in rescue_tasks
        if t.get("ansible.builtin.include_role", {}).get("name", "") == "tomazb.acm_switchover.argocd_manage"
    ]
    assert len(resume_tasks) >= 1, "rescue must include argocd_manage role for resume"

    # Check secondary hub resume task
    secondary_task = resume_tasks[0]
    vars_ = secondary_task.get("vars", {})
    assert (
        vars_.get("acm_switchover_argocd_mode_override") == "resume"
    ), "Secondary resume task must set mode_override to 'resume'"
    assert vars_.get("_argocd_discover_hub") == "secondary", "First resume task must target secondary hub"


def test_switchover_rescue_resumes_argocd_on_primary():
    """switchover.yml rescue must attempt ArgoCD resume on primary hub."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    resume_tasks = [
        t
        for t in rescue_tasks
        if t.get("ansible.builtin.include_role", {}).get("name", "") == "tomazb.acm_switchover.argocd_manage"
    ]
    assert len(resume_tasks) >= 2, "rescue must include argocd_manage for both hubs"

    primary_task = resume_tasks[1]
    vars_ = primary_task.get("vars", {})
    assert vars_.get("_argocd_discover_hub") == "primary", "Second resume task must target primary hub"

    # Primary hub task must also check that primary is defined
    when = primary_task.get("when", [])
    when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)
    assert (
        "acm_switchover_hubs.primary is defined" in when_text
    ), "Primary resume task must guard with 'acm_switchover_hubs.primary is defined'"


def test_switchover_rescue_has_resume_on_failure_guard():
    """switchover.yml rescue resume tasks must be guarded by resume_on_failure flag."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    resume_tasks = [
        t
        for t in rescue_tasks
        if t.get("ansible.builtin.include_role", {}).get("name", "") == "tomazb.acm_switchover.argocd_manage"
    ]
    for task in resume_tasks:
        when = task.get("when", [])
        when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)
        assert "resume_on_failure" in when_text, f"Resume task must be guarded by resume_on_failure flag. when: {when}"


def test_switchover_rescue_resets_primary_prep_checkpoint_after_resume_on_failure():
    """After best-effort resume, retry must rerun primary_prep and re-pause GitOps."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    reset_tasks = [
        task for task in rescue_tasks if task.get("tomazb.acm_switchover.checkpoint_phase", {}).get("status") == "reset"
    ]
    assert reset_tasks, "switchover.yml rescue must reset a checkpoint phase after resume-on-failure"

    reset_task = reset_tasks[0]
    checkpoint_args = reset_task.get("tomazb.acm_switchover.checkpoint_phase", {})
    assert checkpoint_args.get("phase") == "primary_prep"
    assert checkpoint_args.get("checkpoint") == (
        "{{ acm_switchover_execution.checkpoint | combine({'reset_from': 'primary_prep'}) }}"
    )

    when = reset_task.get("when", [])
    when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)
    assert "argocd.manage" in when_text
    assert "resume_on_failure" in when_text
    assert "checkpoint.enabled" in when_text


def test_switchover_rescue_reset_preserves_argocd_run_id_for_retry():
    """Failed resume-on-failure retries must keep matching the original pause marker."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    reset_tasks = [
        task
        for task in _effective_rescue(recovery_block["rescue"])
        if task.get("tomazb.acm_switchover.checkpoint_phase", {}).get("status") == "reset"
    ]

    assert reset_tasks, "switchover.yml rescue must reset primary_prep after resume-on-failure"
    checkpoint_args = reset_tasks[0]["tomazb.acm_switchover.checkpoint_phase"]
    operational_data = checkpoint_args.get("operational_data", {})
    assert "argocd_run_id" in operational_data
    assert "_acm_effective_argocd" in operational_data["argocd_run_id"]
    assert "acm_switchover_argocd" in operational_data["argocd_run_id"]


def test_switchover_rescue_reset_preserves_argocd_discovery_namespaces_for_retry():
    """The reset after a failed run must keep the saved namespaces, which older versions read on a retry."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    reset_tasks = [
        task
        for task in _effective_rescue(recovery_block["rescue"])
        if task.get("tomazb.acm_switchover.checkpoint_phase", {}).get("status") == "reset"
    ]

    assert reset_tasks, "switchover.yml rescue must reset primary_prep after resume-on-failure"
    operational_data = reset_tasks[0]["tomazb.acm_switchover.checkpoint_phase"].get("operational_data", {})
    assert "argocd_discovery_namespaces" in operational_data
    assert "acm_switchover_argocd_discovery_namespaces" in operational_data["argocd_discovery_namespaces"]


def test_primary_prep_rehydrates_argocd_run_id_from_checkpoint_before_pause():
    """Retrying primary_prep must not generate a new run_id while old markers remain."""
    text = (ROLES_DIR / "primary_prep" / "tasks" / "main.yml").read_text()
    pause_index = text.index("Pause Argo CD auto-sync on primary hub when enabled")
    rehydrate_index = text.find("Rehydrate Argo CD run_id from checkpoint")

    assert rehydrate_index != -1
    assert rehydrate_index < pause_index
    assert "operational_data" in text
    assert "argocd_run_id" in text


def _journal_free_resume_tasks(rescue_tasks):
    return [
        t
        for t in rescue_tasks
        if t.get("ansible.builtin.include_role", {}).get("name", "") == "tomazb.acm_switchover.argocd_manage"
        and "tasks_from" not in t["ansible.builtin.include_role"]
    ]


def _journal_resume_task(rescue_tasks):
    (task,) = [
        t for t in rescue_tasks if t.get("ansible.builtin.include_role", {}).get("tasks_from", "") == "journal_rescue"
    ]
    return task


def test_switchover_rescue_resumes_best_effort_but_propagates_refusals():
    """Journal-free resume and reset stay best effort; a #517 policy refusal is re-raised (no ignore_errors)."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    resume_tasks = _journal_free_resume_tasks(rescue_tasks)
    assert len(resume_tasks) == 2
    reset_tasks = [
        t for t in rescue_tasks if t.get("tomazb.acm_switchover.checkpoint_phase", {}).get("status") == "reset"
    ]
    for task in [*resume_tasks, *reset_tasks]:
        assert task.get("_best_effort") is True, task.get("name")
        assert "ignore_errors" not in task
    assert not [t for t in recovery_block["rescue"] if "ignore_errors" in t]


def test_switchover_rescue_reraises_failure():
    """switchover.yml rescue must re-raise the original failure after resume attempt."""
    playbook = _load_playbook("switchover.yml")
    _outer, recovery_block = _get_switchover_recovery_blocks(playbook)
    rescue_tasks = _effective_rescue(recovery_block["rescue"])

    fail_tasks = [t for t in rescue_tasks if "ansible.builtin.fail" in t]
    assert len(fail_tasks) >= 1, "rescue must re-raise original failure with ansible.builtin.fail"


def test_switchover_recovery_encloses_every_post_barrier_phase():
    """The block boundary, rather than a fact, decides recovery eligibility."""
    _outer, recovery_block = _get_switchover_recovery_blocks(_load_playbook("switchover.yml"))

    expected = [
        "Run remaining preflight validation",
        "Stop after preflight when mode is validate",
        "Run primary prep",
        "Run activation",
        "Run post activation verification",
        "Run finalization",
    ]
    assert [task.get("name") for task in recovery_block["block"]] == expected


# --- restore_only.yml ---


def test_primary_resume_guard_checks_kubeconfig_not_empty():
    """The primary resume guard must check that kubeconfig is actually populated."""
    playbooks_to_check = [
        PLAYBOOK_DIR / "argocd_resume.yml",
        PLAYBOOK_DIR / "switchover.yml",
    ]
    for pb_path in playbooks_to_check:
        text = pb_path.read_text()
        # Verify the guard checks kubeconfig length, not just 'is defined'
        assert "kubeconfig" in text and "length" in text, (
            f"{pb_path.name}: Primary hub resume guard must check that "
            "kubeconfig is non-empty, not just 'is defined'"
        )


def test_restore_only_has_rescue_block():
    """restore_only.yml must have a rescue block."""
    playbook = _load_playbook("restore_only.yml")
    task_block = _get_task_block(playbook)
    assert "rescue" in task_block, "restore_only.yml main block must have a rescue section"


def test_restore_only_rescue_resumes_secondary_only():
    """restore_only.yml rescue must resume ArgoCD on secondary hub only (no primary)."""
    playbook = _load_playbook("restore_only.yml")
    task_block = _get_task_block(playbook)
    rescue_tasks = _effective_rescue(task_block["rescue"])

    resume_tasks = _journal_free_resume_tasks(rescue_tasks)
    assert (
        len(resume_tasks) == 1
    ), f"restore_only rescue should resume only on secondary hub, found {len(resume_tasks)} resume tasks"

    vars_ = resume_tasks[0].get("vars", {})
    assert vars_.get("_argocd_discover_hub") == "secondary", "restore_only resume task must target secondary hub"
    assert _journal_resume_task(rescue_tasks)["vars"]["_argocd_rescue_hubs"] == ["secondary"]


def test_restore_only_rescue_has_resume_on_failure_guard():
    """restore_only.yml rescue resume tasks must be guarded by resume_on_failure flag."""
    playbook = _load_playbook("restore_only.yml")
    task_block = _get_task_block(playbook)
    rescue_tasks = _effective_rescue(task_block["rescue"])

    resume_tasks = [
        t
        for t in rescue_tasks
        if t.get("ansible.builtin.include_role", {}).get("name", "") == "tomazb.acm_switchover.argocd_manage"
    ]
    for task in resume_tasks:
        when = task.get("when", [])
        when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)
        assert "resume_on_failure" in when_text, f"Resume task must be guarded by resume_on_failure flag. when: {when}"


def test_restore_only_rescue_resumes_best_effort_but_propagates_refusals():
    """Journal-free restore_only resume stays best effort; a #517 policy refusal is re-raised."""
    playbook = _load_playbook("restore_only.yml")
    task_block = _get_task_block(playbook)
    rescue_tasks = _effective_rescue(task_block["rescue"])

    resume_tasks = _journal_free_resume_tasks(rescue_tasks)
    assert len(resume_tasks) == 1
    for task in resume_tasks:
        assert task.get("_best_effort") is True, task.get("name")
        assert "ignore_errors" not in task
    assert not [t for t in task_block["rescue"] if "ignore_errors" in t]


def test_both_playbook_rescues_re_raise_a_policy_refusal_first():
    """#517: no resume, reset or report outcome follows a rescued policy refusal."""
    for name in ("switchover.yml", "restore_only.yml"):
        rescue = _get_task_block(_load_playbook(name))["rescue"]
        assert _propagates_refusals_only(rescue[:1]), name


def test_restore_only_rescue_reraises_failure():
    """restore_only.yml rescue must re-raise the original failure after resume attempt."""
    playbook = _load_playbook("restore_only.yml")
    task_block = _get_task_block(playbook)
    rescue_tasks = _effective_rescue(task_block["rescue"])

    fail_tasks = [t for t in rescue_tasks if "ansible.builtin.fail" in t]
    assert len(fail_tasks) >= 1, "rescue must re-raise original failure with ansible.builtin.fail"


def _iter_tasks_recursive(tasks: list[dict]) -> list[dict]:
    flattened: list[dict] = []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        flattened.append(task)
        for section in ("block", "rescue", "always"):
            nested = task.get(section)
            if isinstance(nested, list):
                flattened.extend(_iter_tasks_recursive(nested))
    return flattened


def test_restore_only_pins_operation_flags():
    """restore_only.yml must enforce restore_only=true, method=full, old_hub_action=none.

    The pins must be play-scoped (play ``vars`` rather than ``set_fact``) so they cannot be
    overridden by caller ``-e acm_switchover_operation`` extra vars and cannot leak into a
    subsequent play on ``localhost`` within the same ``ansible-playbook`` run.
    """
    playbook = _load_playbook("restore_only.yml")
    play = playbook[0]

    pre_tasks = play.get("pre_tasks", [])
    play_vars = play.get("vars", {})
    all_tasks = _iter_tasks_recursive(pre_tasks) + _iter_tasks_recursive(play.get("tasks", []))

    sets_operation_fact = any(
        any(
            key in task.get("ansible.builtin.set_fact", {})
            for key in ("_acm_effective_operation", "acm_switchover_operation")
        )
        for task in all_tasks
        if isinstance(task.get("ansible.builtin.set_fact"), dict)
    )
    assert not sets_operation_fact, (
        "restore_only.yml must scope _acm_effective_operation to play vars rather than set_fact "
        "so pins do not persist across plays on localhost and are not shadowed on acm_switchover_operation"
    )
    assert (
        "_acm_effective_operation" in play_vars
    ), "restore_only.yml must define _acm_effective_operation in play-level vars"
    assert (
        "acm_switchover_operation" not in play_vars
    ), "restore_only.yml must not shadow acm_switchover_operation in play-level vars"

    assert_texts = [
        "\n".join(str(item) for item in task["ansible.builtin.assert"].get("that", []))
        for task in pre_tasks
        if isinstance(task.get("ansible.builtin.assert"), dict)
    ]
    combined_asserts = "\n".join(assert_texts)
    assert "acm_switchover_operation is not defined or acm_switchover_operation is mapping" in combined_asserts
    assert "_acm_effective_operation is mapping" in combined_asserts
    for required_field in ("restore_only", "method", "old_hub_action"):
        assert (
            required_field in combined_asserts
        ), f"pre_tasks must assert pinned {required_field} on _acm_effective_operation"


def test_restore_only_pins_correct_values():
    """restore_only.yml pinned values must match restore-only semantics."""
    text = (PLAYBOOK_DIR / "restore_only.yml").read_text()

    # The pinned values must include these three critical fields
    assert (
        "'restore_only': true" in text or "'restore_only': True" in text or "restore_only: true" in text
    ), "restore_only.yml must pin restore_only to true"
    assert "'method': 'full'" in text or "method: full" in text, "restore_only.yml must pin method to full"
    assert (
        "'old_hub_action': 'none'" in text or "old_hub_action: none" in text
    ), "restore_only.yml must pin old_hub_action to none"


def test_restore_only_role_tasks_read_effective_operation():
    """Restore-only role tasks must consume _acm_effective_operation instead of raw extra_vars."""
    task_roots = [
        ROLES_DIR / "preflight" / "tasks",
        ROLES_DIR / "argocd_manage" / "tasks",
        ROLES_DIR / "common" / "tasks",
        ROLES_DIR / "activation" / "tasks",
        ROLES_DIR / "post_activation" / "tasks",
        ROLES_DIR / "finalization" / "tasks",
    ]
    # The settings check (#630) reads the raw operator variable on purpose: it checks the
    # shape of what was supplied, before any read, and the effective operation is a merge
    # that a restore-only playbook builds from it. It only passes it to the shape check.
    settings_check = ROLES_DIR / "common" / "tasks" / "require_complete_settings.yml"
    task_files = [path for root in task_roots for path in sorted(root.rglob("*.yml")) if path != settings_check]

    unwrapped_lines = []
    for path in task_files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "acm_switchover_operation" not in line:
                continue
            # Prose lines referencing operator configuration names are intentionally unchanged.
            if any(
                marker in line
                for marker in (
                    "acm_switchover_operation.min_managed_clusters explicitly",
                    "acm_switchover_operation.min_managed_clusters must be",
                    "acm_switchover_operation.migration_cleanup_repair,",
                )
            ):
                continue
            if "_acm_effective_operation" not in line:
                unwrapped_lines.append(f"{path.relative_to(ROLES_DIR)}:{lineno}: {line.strip()}")

    assert unwrapped_lines == []


# --- resume.yml run_id safety ---


def _load_resume_tasks():
    return yaml.safe_load((ROLES_DIR / "argocd_manage" / "tasks" / "resume.yml").read_text())


def _resume_block_tasks(tasks_list):
    """Return the tasks of the main resume block (resume.yml also has top-level
    guard tasks, e.g. the CRD-absent obligation gate, before the block)."""
    for task in tasks_list:
        if "block" in task:
            return task["block"]
    raise AssertionError("resume.yml must contain a block task")


def test_resume_fails_when_run_id_is_empty():
    """resume.yml must contain a fail task that fires when _argocd_expected_run_id is empty."""
    tasks_list = _load_resume_tasks()
    block_tasks = _resume_block_tasks(tasks_list)

    fail_tasks = [t for t in block_tasks if "ansible.builtin.fail" in t]
    assert len(fail_tasks) >= 1, "resume.yml must have at least one ansible.builtin.fail task"

    # The fail task must trigger when run_id is empty
    fail_task = fail_tasks[0]
    when = fail_task.get("when", [])
    when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)
    assert "_argocd_expected_run_id == ''" in when_text, "fail task must trigger when _argocd_expected_run_id is empty"
    assert "acm_switchover_argocd_mock_apps is not defined" in when_text, "fail task must skip in mock mode"


def test_resume_fail_task_precedes_patch_task():
    """The run_id fail-safe must come before the live-mode patch task."""
    tasks_list = _load_resume_tasks()
    block_tasks = _resume_block_tasks(tasks_list)

    fail_idx = None
    patch_idx = None
    for i, t in enumerate(block_tasks):
        if "ansible.builtin.fail" in t and "run_id" in t.get("name", "").lower():
            fail_idx = i
        if "kubernetes.core.k8s" in t:
            patch_idx = i

    assert fail_idx is not None, "resume.yml must have a run_id fail-safe task"
    assert patch_idx is not None, "resume.yml must have a k8s patch task"
    assert fail_idx < patch_idx, f"run_id fail-safe (index {fail_idx}) must come before k8s patch (index {patch_idx})"


def test_resume_patch_has_no_empty_run_id_wildcard():
    """The patch task's when condition must NOT allow empty run_id to match all apps."""
    tasks_list = _load_resume_tasks()
    block_tasks = _resume_block_tasks(tasks_list)

    patch_tasks = [t for t in block_tasks if "kubernetes.core.k8s" in t]
    assert len(patch_tasks) == 1, "Expected exactly one k8s patch task in resume.yml"

    patch_task = patch_tasks[0]
    when = patch_task.get("when", [])
    when_text = " ".join(str(w) for w in when) if isinstance(when, list) else str(when)

    assert (
        "_argocd_expected_run_id == ''" not in when_text
    ), "patch task must not contain an empty-string wildcard for _argocd_expected_run_id"
    assert (
        "paused-by'] == _argocd_expected_run_id" in when_text
    ), "patch task must require exact run_id match on the paused-by annotation"


def test_resume_patch_uses_discovered_resource_version_precondition():
    """The patch must fail closed when Application ownership changes after discovery."""
    tasks_list = _load_resume_tasks()
    block_tasks = _resume_block_tasks(tasks_list)
    patch_tasks = [t for t in block_tasks if "kubernetes.core.k8s" in t]
    assert len(patch_tasks) == 1, "Expected exactly one k8s patch task in resume.yml"

    patch_task = patch_tasks[0]
    metadata = patch_task["kubernetes.core.k8s"]["definition"]["metadata"]
    assert metadata["resourceVersion"] == "{{ item.metadata.resourceVersion }}"
    assert patch_task.get("ignore_errors") is not True
    assert "failed_when" not in patch_task
