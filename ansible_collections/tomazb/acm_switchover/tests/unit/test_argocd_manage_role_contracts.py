"""YAML contract tests for the argocd_manage role task files.

These tests verify the structural safety contracts of the argocd_manage role:
- Discover always runs first via dynamic include_tasks (#517), after entry guards.
- Pause and resume are gated on explicit mode selection.
- Mock path is cleanly separated from the live cluster path.
- Live discovery has a rescue block that handles missing CRD gracefully
  but re-fails on unexpected errors (fail closed).
- Blocked apps abort the pause operation.
- The k8s patch task skips in both dry-run and mock mode.
- Post-pause verification re-reads each app and fails if autosync remains enabled.
- All k8s tasks use the dynamic hub reference allowing secondary-hub testing.
"""

import pathlib

import pytest
import yaml
from yaml_contract_helpers import _flatten_tasks, _when_text

ROLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles"
ARGOCD_MAIN = ROLES_DIR / "argocd_manage" / "tasks" / "main.yml"
ARGOCD_DISCOVER = ROLES_DIR / "argocd_manage" / "tasks" / "discover.yml"
ARGOCD_PAUSE = ROLES_DIR / "argocd_manage" / "tasks" / "pause.yml"
ARGOCD_RESUME = ROLES_DIR / "argocd_manage" / "tasks" / "resume.yml"


class TestArgoCDManageMain:
    """argocd_manage/tasks/main.yml structural contract tests."""

    def setup_method(self):
        self.tasks = yaml.safe_load(ARGOCD_MAIN.read_text()) or []

    def test_discovery_is_the_first_include_and_follows_execution_mode_validation(self):
        # Only the read-only K8S_AUTH_* check (#669) and settings check (#630) precede it.
        assert self.tasks[0] == {
            "name": "Refuse K8S_AUTH_* connection overrides before any Kubernetes call",
            "tomazb.acm_switchover.acm_k8s_auth_env_check": {},
            "ignore_errors": False,
        }
        assert self.tasks[1]["ansible.builtin.include_tasks"].endswith("common/tasks/require_complete_settings.yml")
        entry = self.tasks[2]
        assert entry["ansible.builtin.assert"]["that"] == [
            "(acm_switchover_execution.mode | default('dry_run')) in ['execute', 'dry_run', 'validate']"
        ]
        assert "when" not in entry
        assert not [task for task in self.tasks if "ansible.builtin.import_tasks" in task]
        discover_includes = [
            task for task in self.tasks[3:] if task.get("ansible.builtin.include_tasks") == "discover.yml"
        ]
        assert len(discover_includes) == 1
        assert "when" not in discover_includes[0]
        assert self.tasks.index(discover_includes[0]) < next(
            i for i, task in enumerate(self.tasks) if task.get("ansible.builtin.include_tasks") == "pause.yml"
        )

    def test_pause_is_conditional_on_pause_mode(self):
        """Pause task must only run when mode is 'pause' and use dynamic include_tasks (#517)."""
        include_tasks = [t for t in self.tasks if "ansible.builtin.include_tasks" in t]
        pause_includes = [t for t in include_tasks if t["ansible.builtin.include_tasks"] == "pause.yml"]
        assert pause_includes, "main.yml must dynamically include pause.yml"
        for task in pause_includes:
            when = _when_text(task)
            assert "== 'pause'" in when, (
                "pause.yml include must be gated on mode == 'pause' to prevent accidental pausing "
                "when the playbook is invoked for resume"
            )

    def test_resume_is_conditional_on_resume_mode(self):
        """Resume task must only run when mode is 'resume' and use dynamic include_tasks (#517)."""
        include_tasks = [t for t in self.tasks if "ansible.builtin.include_tasks" in t]
        resume_includes = [t for t in include_tasks if t["ansible.builtin.include_tasks"] == "resume.yml"]
        assert resume_includes, "main.yml must dynamically include resume.yml"
        for task in resume_includes:
            when = _when_text(task)
            assert "== 'resume'" in when, (
                "resume.yml include must be gated on mode == 'resume' to prevent accidental resuming "
                "when the playbook is invoked for pause"
            )


class TestArgoCDDiscover:
    """argocd_manage/tasks/discover.yml structural contract tests."""

    def setup_method(self):
        self.file_text = ARGOCD_DISCOVER.read_text()
        raw = yaml.safe_load(self.file_text) or []
        self.tasks = raw
        self.flat_tasks = _flatten_tasks(raw)

    def test_mock_path_guarded_by_mock_apps_defined(self):
        """Mock application path must only activate when acm_switchover_argocd_mock_apps is defined."""
        block_tasks = [t for t in self.tasks if "block" in t]
        assert block_tasks, "discover.yml must have at least one block task"
        mock_path = [t for t in block_tasks if "is defined" in _when_text(t) and "mock_apps" in _when_text(t)]
        assert mock_path, (
            "discover.yml must have a block task guarded by "
            "'when: acm_switchover_argocd_mock_apps is defined' for test/mock mode"
        )

    def test_live_path_guarded_by_mock_apps_not_defined(self):
        """Live cluster discovery path must only activate when mock apps are not supplied."""
        block_tasks = [t for t in self.tasks if "block" in t]
        live_path = [t for t in block_tasks if "is not defined" in _when_text(t) and "mock_apps" in _when_text(t)]
        assert live_path, (
            "discover.yml must have a block task guarded by "
            "'when: acm_switchover_argocd_mock_apps is not defined' for live cluster discovery"
        )

    def test_live_path_has_rescue_block(self):
        """Live discovery block must have a rescue block to handle API errors gracefully."""
        block_tasks = [t for t in self.tasks if "block" in t]
        live_path = [t for t in block_tasks if "is not defined" in _when_text(t) and "mock_apps" in _when_text(t)]
        assert live_path, "Live path block must exist (see test_live_path_guarded_by_mock_apps_not_defined)"
        for task in live_path:
            assert "rescue" in task, "Live Argo CD discovery must have sanitized failure handling"

    def test_blocked_apps_fail_gate_is_pause_mode_only(self):
        """Blocked apps fail gate must only trigger in pause mode.

        Resume mode explicitly operates on already-paused apps and should not be
        blocked by the same ApplicationSet/safety checks that guard the pause path.
        """
        fail_tasks = [t for t in self.tasks if "ansible.builtin.fail" in t]
        blocked_app_fails = [t for t in fail_tasks if "blocked" in str(t.get("ansible.builtin.fail", {}))]
        assert blocked_app_fails, "discover.yml must have a fail task that aborts when blocked apps are detected"
        for task in blocked_app_fails:
            when = _when_text(task)
            assert "== 'pause'" in when, (
                "Blocked apps fail gate must be restricted to mode == 'pause' — "
                "resume operations must not be blocked by this safety check"
            )

    def test_live_k8s_info_uses_dynamic_hub_reference(self):
        """Live Application list must use dynamic hub reference to support secondary-hub testing."""
        app_lists = [
            params
            for task in self.flat_tasks
            for action in (
                "kubernetes.core.k8s_info",
                "tomazb.acm_switchover.acm_k8s_read_outcome",
            )
            if (params := task.get(action, {})).get("kind") == "Application"
        ]
        assert len(app_lists) == 2
        for params in app_lists:
            kubeconfig = str(params.get("kubeconfig", ""))
            assert "_argocd_discover_hub" in kubeconfig, (
                "Application list must use acm_switchover_hubs[_argocd_discover_hub | default('primary')] "
                "to allow the discover hub to be overridden for secondary-hub Argo CD testing"
            )

    def test_discover_keeps_cluster_wide_path_without_trusted_namespaces(self):
        """Discovery must remain cluster-wide unless a namespace is configured."""
        action = "tomazb.acm_switchover.acm_k8s_read_outcome"
        lists = [task[action] for task in self.flat_tasks if action in task]
        assert len(lists) == 1
        params = lists[0]
        assert params["read_mode"] == "list"
        assert params["api_version"] == "argoproj.io/v1alpha1"
        assert params["kind"] == "Application"
        assert params["resource_name"] == "applications"
        assert params["allow_absent_api_version"] is True

    def test_discover_uses_scoped_list_for_an_explicit_namespace(self):
        """An explicit namespace must trigger the namespaced Application listing."""
        scoped_tasks = [
            t
            for t in self.flat_tasks
            if t.get("name") == "List Applications in trusted namespaces" and "kubernetes.core.k8s_info" in t
        ]
        assert scoped_tasks, "discover.yml must list the Applications of an explicit namespace"
        assert "loop" in scoped_tasks[0]
        assert "_argocd_trusted_discovery_namespaces" in str(scoped_tasks[0]["loop"])

    def test_discover_defaults_optional_argocd_inputs_before_access(self):
        """discover.yml must not dereference acm_switchover_argocd directly when it may be undefined."""
        text = self.file_text
        assert "(acm_switchover_argocd | default({})).get('namespace', '')" in text
        assert "(acm_switchover_argocd | default({})).get('mode', 'pause')" in text


class TestArgoCDPause:
    """argocd_manage/tasks/pause.yml structural contract tests."""

    def setup_method(self):
        raw = yaml.safe_load(ARGOCD_PAUSE.read_text()) or []
        self.tasks = raw
        self.flat_tasks = _flatten_tasks(raw)

    def test_patch_task_runs_only_in_execute(self):
        """k8s patch task must be guarded by execute mode — dry_run and validate must not patch (#284).

        A `!= 'dry_run'` gate is not enough: validate passes it. The collection-wide guard is
        test_validate_mode_preview_contract.py; this pins the task this file owns.
        """
        k8s_tasks = [t for t in self.flat_tasks if "kubernetes.core.k8s" in t and "kubernetes.core.k8s_info" not in t]
        patch_tasks = [t for t in k8s_tasks if t.get("kubernetes.core.k8s", {}).get("state") == "patched"]
        assert patch_tasks, "pause.yml must have a k8s state:patched task to remove autosync"
        for task in patch_tasks:
            when = task.get("when")
            assert "acm_switchover_execution.mode | default('dry_run') == 'execute'" in (
                when if isinstance(when, list) else [when]
            ), (
                "Argo CD patch task must be guarded by the execute-mode check — "
                "dry_run and validate must not patch Application resources"
            )
            assert "!= 'dry_run'" not in _when_text(task)

    def test_patch_task_skipped_in_mock_mode(self):
        """k8s patch task must not run when mock apps are supplied (no live cluster available)."""
        k8s_tasks = [t for t in self.flat_tasks if "kubernetes.core.k8s" in t and "kubernetes.core.k8s_info" not in t]
        patch_tasks = [t for t in k8s_tasks if t.get("kubernetes.core.k8s", {}).get("state") == "patched"]
        assert patch_tasks
        for task in patch_tasks:
            when = _when_text(task)
            assert "mock_apps is not defined" in when, (
                "Argo CD patch task must be skipped in mock mode " "(no live cluster is available to patch)"
            )

    def test_post_pause_reread_exists(self):
        """A k8s_info re-read must exist after the patch to verify the pause actually applied.

        Without re-reading after the patch, there is no way to detect cases where the
        Argo CD controller has already re-enabled autosync (e.g., ApplicationSet managed apps).
        """
        k8s_info_tasks = [t for t in self.flat_tasks if "kubernetes.core.k8s_info" in t]
        app_reread_tasks = [
            t for t in k8s_info_tasks if t.get("kubernetes.core.k8s_info", {}).get("kind") == "Application"
        ]
        assert app_reread_tasks, (
            "pause.yml must have a k8s_info task that re-reads Applications after patching "
            "to verify that autosync is actually disabled"
        )

    def test_fail_if_autosync_remains_after_pause(self):
        """A fail task must exist to abort if any Application still has autosync enabled post-patch.

        This is the critical safety net that catches ApplicationSet-managed apps whose
        autosync was re-enabled by the ApplicationSet controller before verification ran.
        """
        fail_tasks = [t for t in self.flat_tasks if "ansible.builtin.fail" in t]
        autosync_fail_tasks = [
            t
            for t in fail_tasks
            if "auto-sync remains" in str(t.get("ansible.builtin.fail", {}).get("msg", "")).lower()
            or "sync" in str(t.get("ansible.builtin.fail", {}).get("msg", "")).lower()
        ]
        assert autosync_fail_tasks, (
            "pause.yml must have a fail task that aborts when Application autosync "
            "remains enabled after the pause patch was applied"
        )
        # This fail task must only trigger for non-skipped non-mock loop items
        for task in autosync_fail_tasks:
            when = _when_text(task)
            assert (
                "mock_apps is not defined" in when
            ), "Autosync-remains fail task must only trigger in live mode, not mock mode"

    def test_k8s_tasks_use_dynamic_hub_reference(self):
        """All pause.yml k8s tasks must use the dynamic hub reference.

        This allows the same pause.yml to target either hub, which is needed for
        switchover scenarios where Argo CD runs on the secondary (new) hub.
        """
        for task in self.flat_tasks:
            for module in ("kubernetes.core.k8s", "kubernetes.core.k8s_info"):
                if module in task:
                    params = task[module]
                    if not isinstance(params, dict):
                        continue
                    kind = params.get("kind", "")
                    if kind not in ("Application",):
                        continue
                    kubeconfig = str(params.get("kubeconfig", ""))
                    assert "_argocd_discover_hub" in kubeconfig, (
                        f"pause.yml Application task '{task.get('name')}' must use "
                        "acm_switchover_hubs[_argocd_discover_hub | default('primary')] "
                        "to support both primary and secondary hub Argo CD targeting"
                    )


class TestArgoCDResumeFailClosed:
    """resume.yml must never patch spec.syncPolicy without a recoverable policy (ADR-0001, issue #184)."""

    def setup_method(self):
        self.text = ARGOCD_RESUME.read_text()
        self.tasks = _flatten_tasks(yaml.safe_load(self.text) or [])

    def _task(self, name_fragment):
        matches = [t for t in self.tasks if name_fragment in (t.get("name") or "")]
        assert matches, f"resume.yml must contain a task matching {name_fragment!r}"
        return matches[0]

    def test_restore_patch_never_defaults_policy_to_empty(self):
        """The rejected shape: default('{}') silently patches syncPolicy to {} for
        Python-paused apps (whose policy lives in the state file, not the annotation)."""
        assert "default('{}')" not in self.text, (
            "resume.yml must not default a missing original-sync-policy annotation to '{}' "
            "— that destroys the sync policy of Python-paused Applications (audit C1)"
        )

    def test_restore_patch_requires_policy_annotation(self):
        task = self._task("Restore original sync policy")
        when = _when_text(task)
        assert (
            "original-sync-policy" in when
        ), "Restore patch must be gated on the original-sync-policy annotation being present"
        assert "length" in when, "Restore patch must require a non-empty policy annotation"
        assert "!= '{}'" in when, "Restore patch must reject an empty JSON object policy"

    def test_unrecoverable_policy_fails_the_phase(self):
        task = self._task("Fail on unrecoverable original-sync-policy annotations")
        assert "ansible.builtin.fail" in task
        msg = str(task["ansible.builtin.fail"].get("msg", ""))
        assert (
            "--argocd-resume-only" in msg
        ), "Failure message must route Python-paused Applications to the Python resume path"
        when = _when_text(task)
        assert "paused-by" in when and "original-sync-policy" in when

    def test_orphaned_policy_annotation_is_reported(self):
        task = self._task("orphaned original-sync-policy")
        when = _when_text(task)
        assert "paused-by" in when and "original-sync-policy" in when


class TestArgoCDResumeCrdAbsent:
    """CRD invisible at resume must not be a silent no-op when a pause run_id exists.

    discover.yml's rescue sets installed=false and blanks the app lists on a
    CRD-absent error; resume.yml's main block is gated on installed. Without this
    gate that combination is ADR-0001's explicitly rejected 'clear register when
    CRD absent' behaviour: restored: 0, exit 0.
    """

    def setup_method(self):
        raw = yaml.safe_load(ARGOCD_RESUME.read_text()) or []
        self.top_level = raw
        self.tasks = _flatten_tasks(raw)

    def _gate(self):
        gates = [t for t in self.tasks if "cannot verify obligations" in (t.get("name") or "")]
        assert gates, "resume.yml must fail when CRD is absent but a run_id is known"
        return gates[0]

    def test_crd_absent_gate_exists_and_fails(self):
        assert "ansible.builtin.fail" in self._gate()

    def test_gate_uses_strong_run_id_signal(self):
        when = _when_text(self._gate())
        assert "acm_switchover_argocd" in when and "run_id" in when
        assert "acm_switchover_execution" not in when, (
            "Gate must key on acm_switchover_argocd.run_id only; the execution.run_id "
            "fallback is non-empty on every run and would hard-fail switchovers on "
            "clusters that never had Argo CD installed"
        )
        assert "acm_switchover_argocd_installed" in when

    def test_gate_is_top_level_before_installed_block(self):
        names = [t.get("name") or "" for t in self.top_level]
        gate_idx = next(i for i, n in enumerate(names) if "cannot verify obligations" in n)
        block_idx = next(i for i, n in enumerate(names) if "Resume auto-sync" in n)
        assert gate_idx < block_idx, "Gate must run before the installed-gated resume block"


class TestArgoCDRunIdLifecycle:
    """run_id must exist iff a pause may have landed (ADR-0001 obligation signal)."""

    def setup_method(self):
        self.discover_text = ARGOCD_DISCOVER.read_text()
        self.pause_text = ARGOCD_PAUSE.read_text()
        self.discover_tasks = _flatten_tasks(yaml.safe_load(self.discover_text) or [])
        self.pause_tasks = _flatten_tasks(yaml.safe_load(self.pause_text) or [])

    def test_run_id_minted_only_when_installed(self):
        mint = [t for t in self.discover_tasks if "Generate run_id" in (t.get("name") or "")]
        assert mint, "discover.yml must keep the run_id generation task"
        when = _when_text(mint[0])
        assert "acm_switchover_argocd_installed" in when, (
            "run_id must be minted only after discovery confirms Argo CD is installed; "
            "an unconditional mint makes run_id useless as an obligation signal"
        )

    def test_pause_marker_never_falls_back_to_unknown(self):
        assert "'unknown'" not in self.pause_text and '"unknown"' not in self.pause_text, (
            "pause.yml must not write paused-by: unknown — an 'unknown' marker can never "
            "be matched by any resume run_id and orphans the pause"
        )

    def test_pause_requires_run_id(self):
        req = [t for t in self.pause_tasks if "Require run_id" in (t.get("name") or "")]
        assert req and "ansible.builtin.fail" in req[0]

    def test_checkpoint_persist_has_no_execution_fallback(self):
        collection_root = ROLES_DIR.parent
        offenders = []
        for path in [
            ROLES_DIR / "primary_prep" / "tasks" / "main.yml",
            ROLES_DIR / "activation" / "tasks" / "main.yml",
            collection_root / "playbooks" / "switchover.yml",
            collection_root / "playbooks" / "restore_only.yml",
        ]:
            for i, line in enumerate(path.read_text().splitlines(), 1):
                if "argocd_run_id:" in line and "acm_switchover_execution" in line:
                    offenders.append(f"{path.name}:{i}")
        assert not offenders, (
            f"argocd_run_id persisted with execution.run_id fallback at {offenders}; the "
            "checkpoint value must be non-empty only when an Argo CD pause run_id exists"
        )


class TestArgoCDResumeGateHubScope:
    """The CRD-absent gate must not abort resume for a hub that never had Argo CD
    while another hub still holds obligations (standalone playbook resumes the
    secondary hub first)."""

    def setup_method(self):
        self.tasks = _flatten_tasks(yaml.safe_load(ARGOCD_RESUME.read_text()) or [])

    def test_gate_scoped_by_per_hub_discovery_evidence(self):
        gate = [t for t in self.tasks if "cannot verify obligations" in (t.get("name") or "")][0]
        when = _when_text(gate)
        assert "acm_switchover_argocd_discovery_namespaces" in when and "_argocd_discover_hub" in when, (
            "Gate must consult the per-hub checkpointed discovery-namespaces map so a hub "
            "with no pause evidence is skipped while other hubs are still processed"
        )


class TestArgoCDPausePreservesExistingPolicyAnnotation:
    """Pause must never overwrite an original-sync-policy annotation it cannot
    prove it owns; overwriting destroys the only record of the true original
    policy (ADR-0001)."""

    def setup_method(self):
        self.text = ARGOCD_PAUSE.read_text()
        self.tasks = _flatten_tasks(yaml.safe_load(self.text) or [])

    def test_foreign_policy_annotation_fails_closed(self):
        fail_tasks = [t for t in self.tasks if "not owned by this run" in (t.get("name") or "")]
        assert fail_tasks and "ansible.builtin.fail" in fail_tasks[0], (
            "pause.yml must fail before patching an app whose existing original-sync-policy "
            "annotation lacks a matching paused-by marker"
        )
        when = _when_text(fail_tasks[0])
        assert "original-sync-policy" in when and "paused-by" in when

    def test_same_run_annotation_preserved_not_overwritten(self):
        patch = [t for t in self.tasks if "Remove automated sync policy" in (t.get("name") or "")][0]
        ann = patch["kubernetes.core.k8s"]["definition"]["metadata"]["annotations"]
        policy_tmpl = str(ann["acm-switchover.argoproj.io/original-sync-policy"])
        assert "item.metadata.annotations" in policy_tmpl, (
            "Same-run re-pause must preserve the existing original-sync-policy annotation "
            "value instead of overwriting it with the current (possibly already-paused) policy"
        )


class TestActivationRehydratesRunId:
    """Activation checkpoints must not erase the pause obligation recorded by
    primary_prep when the run resumes from a checkpoint."""

    def test_activation_rehydrates_argocd_run_id(self):
        text = (ROLES_DIR / "activation" / "tasks" / "main.yml").read_text()
        idx = text.find("Rehydrate Argo CD run_id from checkpoint")
        assert idx != -1, "activation/main.yml must rehydrate argocd_run_id from the entered checkpoint"
        assert idx < text.find("Run activation phase"), "Rehydration must happen before the activation block"


class TestInternalEvidenceContract:
    """#517: the mock Application list never stands in for a live hub in execute mode, a pause or
    resume acts only on this role entry's own discovery, and only a whole re-pause is attested."""

    ADMIT = "lookup('tomazb.acm_switchover.admit_internal_inputs')"
    CHECKPOINT = "tomazb.acm_switchover.checkpoint_phase"

    @pytest.mark.parametrize("path", [ARGOCD_DISCOVER, ARGOCD_PAUSE, ARGOCD_RESUME], ids=lambda path: path.stem)
    def test_each_file_refuses_an_execute_mock_list_first(self, path):
        first = yaml.safe_load(path.read_text())[0]
        refusal = first[self.CHECKPOINT]["propagate_refusal"]
        assert refusal["code"] == "ACM517_INTERNAL_PROOF"
        assert "acm_switchover_argocd_mock_apps" in refusal["msg"]
        # Native check mode is execute too: ansible_check_mode is no exception.
        assert first["when"] == [
            self.ADMIT,
            "acm_switchover_argocd_mock_apps is defined",
            "(acm_switchover_execution.mode | default('dry_run')) == 'execute'",
        ]

    @pytest.mark.parametrize("path", [ARGOCD_PAUSE, ARGOCD_RESUME], ids=lambda path: path.stem)
    def test_pause_and_resume_require_this_entrys_discovery_before_anything_else(self, path):
        require = yaml.safe_load(path.read_text())[1]
        assert "when" not in require
        assert require[self.CHECKPOINT]["argocd_proof"] == "require"
        assert (
            require[self.CHECKPOINT]["discovery"] == "{{ (_argocd_discovery_proof | default({})).proof | default({}) }}"
        )

    def test_discovery_is_proved_last_in_the_live_block(self):
        tasks = yaml.safe_load(ARGOCD_DISCOVER.read_text())
        (live,) = [task for task in tasks if "rescue" in task]
        assert "acm_switchover_argocd_mock_apps is not defined" in live["when"]
        proof = live["block"][-1]
        assert proof["register"] == "_argocd_discovery_proof"
        assert proof[self.CHECKPOINT]["argocd_proof"] == "discovered"
        assert proof[self.CHECKPOINT]["applications"].startswith("{{ (_argocd_live_filtered | default({}))")
        # A policy refusal never becomes an advisory discovery result.
        assert "propagate_refusal" in live["rescue"][0][self.CHECKPOINT]

    def test_pause_attests_last_from_its_own_patch_and_read_back(self):
        attest = yaml.safe_load(ARGOCD_PAUSE.read_text())[-1]
        assert attest["register"] == "_argocd_repause_replay"
        args = attest[self.CHECKPOINT]
        assert args["argocd_proof"] == "attest"
        assert args["pause_results"] == "{{ acm_argocd_pause_results | default({}) }}"
        assert args["post_pause"] == "{{ acm_argocd_post_pause_apps | default({}) }}"
