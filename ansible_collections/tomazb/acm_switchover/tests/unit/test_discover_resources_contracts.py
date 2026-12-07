"""YAML contract tests for discover_resources.yml across activation, finalization, and post_activation roles.

These tests verify that each role's resource discovery follows the expected contracts:
- Pre-seed guards allow unit tests to inject fixture data without live clusters.
- Hub routing is correct: secondary hub for new-hub reads, primary hub for old-hub reads.
- Publish tasks guard against skipped register variables.
- Dry-run mode seeds safe defaults rather than attempting live reads.
"""

import pathlib

import pytest
import yaml
from yaml_contract_helpers import _when_text

ROLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles"
ACTIVATION_DISCOVER = ROLES_DIR / "activation" / "tasks" / "discover_resources.yml"
FINALIZATION_DISCOVER = ROLES_DIR / "finalization" / "tasks" / "discover_resources.yml"
POST_ACTIVATION_DISCOVER = ROLES_DIR / "post_activation" / "tasks" / "discover_resources.yml"


def _walk(tasks):
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key))


def _strict_read_includes():
    """Every include of the shared strict-read seam, as (path, task), parsed from all role tasks."""
    found = []
    for path in sorted(ROLES_DIR.glob("*/tasks/**/*.yml")):
        for task in _walk(yaml.safe_load(path.read_text()) or []):
            target = task.get("ansible.builtin.include_tasks") or task.get("include_tasks")
            if isinstance(target, dict):
                target = target.get("file")
            if isinstance(target, str) and target.endswith("strict_read.yml"):
                found.append((path, task))
    return found


class TestActivationDiscoverResources:
    """R4-04: activation strictly reads the destination hub; fixtures pre-seed only non-live runs."""

    def setup_method(self):
        self.tasks = yaml.safe_load(ACTIVATION_DISCOVER.read_text()) or []
        self.strict_read = yaml.safe_load((ACTIVATION_DISCOVER.parent / "strict_read.yml").read_text()) or []

    def test_mch_is_read_strictly_through_the_shared_read(self):
        reads = [t for t in self.tasks if t.get("ansible.builtin.include_tasks") == "strict_read.yml"]
        assert [t["vars"]["_acm_read"]["kind"] for t in reads] == ["MultiClusterHub"]
        assert reads[0]["vars"]["_acm_read"]["read_mode"] == "list"
        assert not [t for t in self.tasks if "kubernetes.core.k8s_info" in t]

    def test_every_strict_read_targets_the_destination_hub_except_the_preflight_primary_read(self):
        """The shared seam reads the hub its caller names (default: the secondary, the destination).
        Parsed over every role: only preflight's expected-ManagedCluster read names the primary, and
        the #418 controller-contract gate reads the hub its caller lists (primary_prep: both)."""
        includes = _strict_read_includes()
        assert len(includes) >= 10, "the strict-read seam should be found across the roles"
        for path, task in includes:
            hub = ((task.get("vars") or {}).get("_acm_read") or {}).get("hub")
            if path == ROLES_DIR / "preflight" / "tasks" / "discover_resources.yml":
                assert hub == "primary", path
            elif path == ROLES_DIR / "common" / "tasks" / "require_controller_contract_hub.yml":
                assert hub == "{{ _acm_contract_hub }}", path
                assert task["vars"]["_acm_read"]["kind"] == "MultiClusterHub", path
            else:
                assert hub in (None, "secondary"), f"{path}: {task.get('name')} names hub {hub!r}"

    def test_the_override_seam_is_non_live_only(self):
        """An executing run always reads the live hub; pre-seeded reads serve dry_run/validate fixtures."""
        resolve = self.strict_read[0]["ansible.builtin.set_fact"]["_acm_read_overridden"]
        assert "migration_reads" in resolve
        assert "in ['dry_run', 'validate']" in resolve
        (read,) = [t for t in self.strict_read if "tomazb.acm_switchover.acm_k8s_read_outcome" in t]
        assert _when_text(read) == "not (_acm_read_overridden | bool)"
        published = self.strict_read[-1]["ansible.builtin.set_fact"]["{{ _acm_read_fact }}"]
        assert "if (_acm_read_overridden | bool)" in published and "'read_status'" in published

    def test_strict_read_seam_passes_return_resources_through(self):
        """#432: a caller may keep the read's objects inside the module; the default keeps them."""
        (read,) = [t for t in self.strict_read if "tomazb.acm_switchover.acm_k8s_read_outcome" in t]
        args = read["tomazb.acm_switchover.acm_k8s_read_outcome"]
        assert args["return_resources"] == "{{ _acm_read.return_resources | default(omit) }}"

    def test_an_invalid_journal_refuses_before_any_restore_read(self):
        names = [t.get("name") for t in self.tasks]
        assert names[-2] == "Refuse an invalid recorded migration journal"
        assert "migration_journal_outcome" in _when_text(self.tasks[-2])

    def test_a_recorded_journal_must_match_this_run_before_any_activation_write(self):
        """#422 (amendment 2026-12-01 section 4.2 rule 2): discovery ends by proving a recorded journal
        against the requested method and the live minor, before manage_auto_import.yml runs."""
        check = self.tasks[-1]
        assert check["name"] == "Require a recorded migration journal to belong to this run before any activation write"
        evidence = check["tomazb.acm_switchover.acm_migration_evidence"]
        assert evidence["operation"] == "journal_matches"
        assert evidence["inputs"] == {
            "journal": "{{ _acm_journal }}",
            "kind": "{{ _acm_mutation_kind }}",
            "acm_minor": "{{ _acm_activation_minor.acm_minor }}",
        }
        assert _when_text(check) == "_acm_has_journal | bool"


class TestFinalizationDiscoverResources:
    """Finalization discover_resources.yml hub routing: secondary for new-hub reads, primary for old-hub reads."""

    def setup_method(self):
        self.file_text = FINALIZATION_DISCOVER.read_text()
        self.tasks = yaml.safe_load(self.file_text) or []

    def test_backup_schedules_guard_and_secondary_hub(self):
        """BackupSchedule discovery must be pre-seedable and target the secondary hub."""
        k8s_info_tasks = [t for t in self.tasks if "kubernetes.core.k8s_info" in t]
        bs_reads = [t for t in k8s_info_tasks if t.get("kubernetes.core.k8s_info", {}).get("kind") == "BackupSchedule"]
        assert bs_reads, "finalization/discover_resources.yml must read BackupSchedule resources"
        for task in bs_reads:
            when = _when_text(task)
            assert (
                "acm_finalization_backup_schedules_info is not defined" in when
            ), "BackupSchedule read must use pre-seed guard"
            params = task["kubernetes.core.k8s_info"]
            assert "secondary" in str(
                params.get("kubeconfig", "")
            ), "BackupSchedule reads must target secondary hub (where backups are being enabled)"

    def test_mch_refreshes_in_execute_mode_and_uses_secondary_hub(self):
        """MCH discovery must ignore pre-seeded facts in execute mode and target the secondary hub."""
        k8s_info_tasks = [t for t in self.tasks if "kubernetes.core.k8s_info" in t]
        mch_reads = [
            t for t in k8s_info_tasks if t.get("kubernetes.core.k8s_info", {}).get("kind") == "MultiClusterHub"
        ]
        assert mch_reads, "finalization/discover_resources.yml must read MCH resources"
        for task in mch_reads:
            when = _when_text(task)
            assert "acm_switchover_execution.mode | default('dry_run') == 'execute'" in when, (
                "Finalization MCH read must refresh live data in execute mode even when "
                "tests or previous phases pre-seeded acm_finalization_mch_info"
            )
            assert (
                "acm_finalization_mch_info is not defined" in when
            ), "Finalization MCH read must remain pre-seedable outside execute mode"
            params = task["kubernetes.core.k8s_info"]
            assert "secondary" in str(params.get("kubeconfig", "")), "MCH reads must target secondary hub"

    def test_restores_secondary_guard_and_secondary_hub(self):
        """Secondary Restore discovery must be pre-seedable and target the secondary hub."""
        k8s_info_tasks = [t for t in self.tasks if "kubernetes.core.k8s_info" in t]
        # Secondary restores use secondary hub; distinguish from old-hub primary restore
        secondary_restore_reads = [
            t
            for t in k8s_info_tasks
            if t.get("kubernetes.core.k8s_info", {}).get("kind") == "Restore"
            and "secondary" in str(t.get("kubernetes.core.k8s_info", {}).get("kubeconfig", ""))
        ]
        assert (
            secondary_restore_reads
        ), "finalization/discover_resources.yml must read Restore resources on the secondary hub"
        for task in secondary_restore_reads:
            when = _when_text(task)
            assert "acm_finalization_restores_info is not defined" in when

    def test_old_hub_restore_reads_from_primary_hub(self):
        """Old hub passive sync Restore must be read from the PRIMARY hub — not from the secondary.

        Reading old-hub restore status from the wrong hub would silently report missing data,
        causing finalization to skip the passive sync setup on the old hub.
        """
        k8s_info_tasks = [t for t in self.tasks if "kubernetes.core.k8s_info" in t]
        primary_restore_reads = [
            t
            for t in k8s_info_tasks
            if t.get("kubernetes.core.k8s_info", {}).get("kind") == "Restore"
            and "primary" in str(t.get("kubernetes.core.k8s_info", {}).get("kubeconfig", ""))
        ]
        assert primary_restore_reads, (
            "finalization/discover_resources.yml must read the old hub's passive sync Restore "
            "from the PRIMARY hub kubeconfig. Reading from the wrong hub silently returns no restore."
        )
        for task in primary_restore_reads:
            params = task["kubernetes.core.k8s_info"]
            assert "primary" in str(params.get("context", "")), "Old hub Restore read must also use primary hub context"

    def test_old_hub_restore_live_read_requires_execute_mode(self):
        """Old hub Restore live read must be guarded so it does not run in dry-run mode."""
        k8s_info_tasks = [t for t in self.tasks if "kubernetes.core.k8s_info" in t]
        primary_restore_reads = [
            t
            for t in k8s_info_tasks
            if t.get("kubernetes.core.k8s_info", {}).get("kind") == "Restore"
            and "primary" in str(t.get("kubernetes.core.k8s_info", {}).get("kubeconfig", ""))
        ]
        assert (
            primary_restore_reads
        ), "Old hub Restore live read task must exist (see test_old_hub_restore_reads_from_primary_hub)"
        for task in primary_restore_reads:
            when = _when_text(task)
            assert "!= 'dry_run'" in when, (
                "Old hub Restore live read must be guarded by '!= dry_run' to prevent "
                "attempting a real cluster read during dry-run operations"
            )

    def test_dry_run_seeds_empty_old_hub_restore(self):
        """In dry-run mode, _old_hub_existing_restore_info must be seeded as empty.

        Without this, dry-run tasks that reference old-hub restore state would fail with
        an 'undefined variable' error since the live read is skipped.
        """
        set_fact_tasks = [t for t in self.tasks if "ansible.builtin.set_fact" in t]
        dry_run_seed_tasks = [
            t
            for t in set_fact_tasks
            if "_old_hub_existing_restore_info" in str(t.get("ansible.builtin.set_fact", {}))
            and "dry_run" in _when_text(t)
        ]
        assert dry_run_seed_tasks, (
            "finalization/discover_resources.yml must seed _old_hub_existing_restore_info "
            "as empty in dry-run mode to prevent undefined variable errors"
        )
        for task in dry_run_seed_tasks:
            fact = task["ansible.builtin.set_fact"]
            assert "_old_hub_existing_restore_info" in fact
            assert (
                fact["_old_hub_existing_restore_info"].get("resources") == []
            ), "Dry-run seed must initialize resources: [] to allow safe iteration"


class TestPostActivationDiscoverResources:
    """post_activation discover_resources.yml must guard ManagedCluster reads and target the secondary hub."""

    def setup_method(self):
        self.tasks = yaml.safe_load(POST_ACTIVATION_DISCOVER.read_text()) or []

    def test_managed_clusters_are_read_strictly_without_a_pre_seed_guard(self):
        """R4-04 Task 9: every execution reads the live inventory strictly; a pre-seed never stands in."""
        includes = [t.get("ansible.builtin.include_tasks") for t in self.tasks]
        assert includes == ["read_managed_clusters.yml"]
        assert self.tasks[0]["vars"] == {"_acm_mc_fact": "acm_secondary_managed_clusters_info"}
        assert "is not defined" not in POST_ACTIVATION_DISCOVER.read_text()

    def test_managed_clusters_uses_secondary_hub(self):
        """ManagedCluster reads must target the secondary hub (new hub after switchover)."""
        seam = yaml.safe_load(
            (POST_ACTIVATION_DISCOVER.parents[2] / "activation" / "tasks" / "strict_read.yml").read_text()
        )
        (read,) = [t for t in seam if "tomazb.acm_switchover.acm_k8s_read_outcome" in t]
        assert read.get("no_log") is True
        # The hub each caller names is checked on the parsed includes (see the activation class);
        # here, every post-activation strict read leaves the default destination hub.
        post_activation = [
            (path, task) for path, task in _strict_read_includes() if path.parent == POST_ACTIVATION_DISCOVER.parent
        ]
        assert post_activation
        for path, task in post_activation:
            assert ((task.get("vars") or {}).get("_acm_read") or {}).get("hub") in (None, "secondary"), path.name


PREFLIGHT_TASKS = ROLES_DIR / "preflight" / "tasks"
OBSERVABILITY_SECRET_CHECK = PREFLIGHT_TASKS / "validate_observability_secret.yml"
PLAYBOOKS_DIR = ROLES_DIR.parent / "playbooks"
_K8S_INFO = {"kubernetes.core.k8s_info", "k8s_info"}
_READ_OUTCOME = {"tomazb.acm_switchover.acm_k8s_read_outcome", "acm_k8s_read_outcome"}


def _mappings(node):
    """Every mapping in a parsed task file or playbook: plays, blocks, handlers and tasks alike."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _mappings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _mappings(item)


def _names_a_secret(args):
    return (
        str(args.get("kind") or "").strip().lower() == "secret"
        or str(args.get("resource_name") or "").strip().lower() == "secrets"
    )


def _secret_read(task):
    """(reads a Secret, why its content could be published) for one mapping.

    This is a check of the spellings it names, not a proof that no Secret can reach the output;
    the canary tests in tests/integration/test_preflight_discovery_runtime.py are that
    protection. It recognises a read by a literal `kind: Secret` or `resource_name: secrets`,
    compared without case, in the arguments of `kubernetes.core.k8s_info` / `k8s_info` and
    `tomazb.acm_switchover.acm_k8s_read_outcome` / `acm_k8s_read_outcome` (also as keys of a
    `module_defaults` mapping), and in the literal `vars: {_acm_read: ...}` of any task, block or
    play, whatever the task does. The rule does not ask whether anything reads that `_acm_read`,
    so one that names a Secret under `vars` is reported even where no task includes the seam.
    Every YAML document in the files named `.yml` or `.yaml` under `roles/` and `playbooks/` is
    read, Kubernetes manifests under `files/` included.

    It does not see: a templated `kind` with no `resource_name`; a loop over kinds; `kind:
    SecretList`; a Secret written or read with `kubernetes.core.k8s`; `lookup('kubernetes.core.k8s',
    ...)`; the same modules under another collection name (`community.kubernetes.k8s_info`,
    `redhat.openshift.k8s_info`); `action:` and `local_action:`; `k8s_info` arguments given with the
    `args:` keyword; module arguments given as one string; an `_acm_read` that is not under a
    `vars` keyword (`set_fact`, `include_vars`, a role's `defaults` or `vars` file, extra vars); and
    a `return_resources: false` in `module_defaults` that a task sets back to true.
    """
    reads = False
    for module in sorted((_K8S_INFO | _READ_OUTCOME) & task.keys()):
        args = task[module] if isinstance(task[module], dict) else {}
        if not _names_a_secret(args):
            continue
        if module in _K8S_INFO:
            return True, "k8s_info returns the whole Secret"
        if args.get("return_resources") is not False:
            return True, "acm_k8s_read_outcome without return_resources: false"
        reads = True
    task_vars = task.get("vars") if isinstance(task.get("vars"), dict) else {}
    read = task_vars.get("_acm_read") if isinstance(task_vars.get("_acm_read"), dict) else {}
    if _names_a_secret(read):
        if read.get("return_resources") is not False:
            return True, "_acm_read without return_resources: false"
        reads = True
    return reads, None


def _secret_read_rule(node):
    """(reads a Secret, the first reason its content could be published) over every mapping in node."""
    results = [_secret_read(mapping) for mapping in _mappings(node)]
    reasons = [reason for _, reason in results if reason]
    return any(reads for reads, _ in results), (reasons[0] if reasons else None)


def _secret_reads(roots=(ROLES_DIR, PLAYBOOKS_DIR)):
    found = []
    for path in sorted(path for root in roots for pattern in ("*.yml", "*.yaml") for path in root.rglob(pattern)):
        for task in _mappings(list(yaml.safe_load_all(path.read_text()))):
            reads, reason = _secret_read(task)
            if reads:
                found.append((path, task.get("name"), reason))
    return found


_STRICT_READ = "{{ role_path }}/../activation/tasks/strict_read.yml"
_SECRET_READ_ROWS = [
    pytest.param(
        {"kubernetes.core.k8s_info": {"api_version": "v1", "kind": "Secret", "namespace": "ns", "name": "s"}},
        (True, "k8s_info returns the whole Secret"),
        id="k8s-info",
    ),
    pytest.param(
        {
            "tomazb.acm_switchover.acm_k8s_read_outcome": {
                "read_mode": "get",
                "api_version": "v1",
                "kind": "Secret",
                "resource_name": "secrets",
                "namespace": "ns",
                "name": "s",
            }
        },
        (True, "acm_k8s_read_outcome without return_resources: false"),
        id="read-outcome-without-option",
    ),
    pytest.param(
        {
            "ansible.builtin.include_tasks": _STRICT_READ,
            "vars": {"_acm_read": {"key": "k", "read_mode": "get", "kind": "{{ _kind }}", "resource_name": "secrets"}},
        },
        (True, "_acm_read without return_resources: false"),
        id="strict-read-templated-kind",
    ),
    pytest.param(
        {
            "ansible.builtin.include_tasks": _STRICT_READ,
            "vars": {
                "_acm_read": {"key": "k", "kind": "secret", "resource_name": "secrets", "return_resources": False}
            },
        },
        (True, None),
        id="strict-read-withheld",
    ),
    pytest.param(
        {"kubernetes.core.k8s_info": {"api_version": "v1", "kind": "ConfigMap", "namespace": "ns"}},
        (False, None),
        id="not-a-secret",
    ),
    pytest.param(
        {"ansible.builtin.import_tasks": _STRICT_READ, "vars": {"_acm_read": {"kind": "Secret", "name": "s"}}},
        (True, "_acm_read without return_resources: false"),
        id="builtin-import-tasks",
    ),
    pytest.param(
        {"ansible.builtin.include_tasks": "{{ _seam }}", "vars": {"_acm_read": {"resource_name": "secrets"}}},
        (True, "_acm_read without return_resources: false"),
        id="templated-include-path",
    ),
    pytest.param(
        {
            "name": "Read with module defaults",
            "module_defaults": {
                "acm_k8s_read_outcome": {"kind": "ConfigMap", "resource_name": "configmaps"},
                "kubernetes.core.k8s_info": {"api_version": "v1", "kind": "Secret"},
            },
            "tasks": [],
        },
        (True, "k8s_info returns the whole Secret"),
        id="module-defaults-second-module",
    ),
    pytest.param(
        {"ansible.builtin.include_tasks": _STRICT_READ, "vars": {"_acm_read": "{{ item }}"}, "loop": [{}]},
        (False, None),
        id="templated-acm-read",
    ),
    pytest.param(
        {"block": [], "vars": {"_acm_read": {"kind": "Secret", "name": "s"}}},
        (True, "_acm_read without return_resources: false"),
        id="block-vars",
    ),
    pytest.param(
        {"ansible.builtin.debug": {"msg": "no read"}, "vars": {"_acm_read": {"kind": "Secret", "name": "s"}}},
        (True, "_acm_read without return_resources: false"),
        id="vars-on-a-task-that-reads-nothing",
    ),
    pytest.param(
        {"ansible.builtin.set_fact": {"_acm_read": {"kind": "Secret", "name": "s"}}},
        (False, None),
        id="acm-read-outside-vars",
    ),
]


class TestPreflightObservabilitySecretRead:
    """#432: preflight requires thanos-object-storage through one strict named read that returns no content."""

    def test_preflight_reads_the_object_storage_secret_strictly(self):
        (read,) = [(path, task) for path, task in _strict_read_includes() if path == OBSERVABILITY_SECRET_CHECK]
        task_vars = read[1]["vars"]
        assert task_vars["_acm_read"] == {
            "key": "secondary_observability_object_storage_secret",
            "hub": "secondary",
            "read_mode": "get",
            "api_version": "v1",
            "kind": "Secret",
            "resource_name": "secrets",
            "namespace": "open-cluster-management-observability",
            "name": "thanos-object-storage",
            "return_resources": False,
        }
        assert task_vars["_acm_read_allow_fixtures"] == "{{ _acm_preflight_preview }}"
        assert task_vars["_acm_read_fact"] == "_acm_preflight_observability_secret_read"
        assert "'open-cluster-management-observability' in" in _when_text(read[1])

    def test_every_secret_read_withholds_its_content(self):
        """Across roles and playbooks, a Secret is read only through the seam or the module with
        return_resources: false; k8s_info never reads one (see _secret_read for what it can see)."""
        reads = _secret_reads()
        assert (
            OBSERVABILITY_SECRET_CHECK,
            "Read the secondary hub Observability object-storage Secret strictly",
            None,
        ) in reads
        assert [read for read in reads if read[2] is not None] == []

    @pytest.mark.parametrize(("task", "expected"), _SECRET_READ_ROWS)
    def test_the_secret_read_rule(self, task, expected):
        assert _secret_read_rule(task) == expected

    def test_the_secret_read_rule_reads_yaml_task_files(self, tmp_path):
        (tmp_path / "tasks.yaml").write_text(
            yaml.safe_dump([{"kubernetes.core.k8s_info": {"api_version": "v1", "kind": "Secret", "name": "s"}}])
        )
        assert [reason for _, _, reason in _secret_reads((tmp_path,))] == ["k8s_info returns the whole Secret"]

    def test_post_identity_includes_the_secret_check_after_namespaces(self):
        tasks = list(_walk(yaml.safe_load((PREFLIGHT_TASKS / "post_identity.yml").read_text())))
        includes = [t.get("ansible.builtin.include_tasks") for t in tasks]
        namespaces = includes.index("validate_namespaces.yml")
        assert includes[namespaces + 1] == "validate_observability_secret.yml"
        assert tasks[namespaces + 1]["when"] == tasks[namespaces]["when"] == "acm_switchover_preflight_summary.passed"

    def test_discovery_resets_the_secret_read_per_invocation(self):
        first = yaml.safe_load((PREFLIGHT_TASKS / "discover_resources.yml").read_text())[0]
        assert first["ansible.builtin.set_fact"]["_acm_preflight_observability_secret_read"] == {}
