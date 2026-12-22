"""#714 runtime contract: rbac_bootstrap writes only to the hub it was named.

Every case runs against one kubeconfig that holds two clusters, each served by its own fake
Kubernetes API, with ``current-context`` set to the second. The child process's
``KUBECONFIG`` points at the same file and ``HOME`` at an empty directory, so an omitted
context reaches the second server and an omitted or empty kubeconfig reaches whatever the
default kubeconfig discovery finds: a fallback is counted as requests, never sent to a real
cluster. Without an explicit, non-empty primary kubeconfig and context the role refuses
before any request, under every mode, entry point and tag selection; with them, every
request goes to the named cluster and none to the current-context one.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.rbac_fake_api import FakeRBACAPI
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

PLAYBOOK = "ansible_collections/tomazb/acm_switchover/playbooks/rbac_bootstrap.yml"
HARNESS = "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks"
INCLUDE_ROLE = f"{HARNESS}/run_rbac_bootstrap_include_role.yml"
TAGGED_ROLE = f"{HARNESS}/run_rbac_bootstrap_tagged_role.yml"
NAMED = "hub-a"
CURRENT = "hub-b"
ENTRY_GUARD_TASK = "Require an explicit primary hub kubeconfig and context before any cluster request"
SENTINEL = "sentinel-token-714-never-printed"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _two_cluster_kubeconfig(path: Path, named_url: str, current_url: str, *, token: str = "fixture-token") -> dict:
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {"name": f"{name}-cluster", "cluster": {"server": url, "insecure-skip-tls-verify": True}}
            for name, url in ((NAMED, named_url), (CURRENT, current_url))
        ],
        "contexts": [
            {"name": name, "context": {"cluster": f"{name}-cluster", "user": f"{name}-user"}}
            for name in (NAMED, CURRENT)
        ],
        "current-context": CURRENT,
        "users": [{"name": f"{name}-user", "user": {"token": token}} for name in (NAMED, CURRENT)],
    }
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return config


class _Hubs:
    """Two fake API servers behind one kubeconfig whose current-context is the second."""

    def __init__(self, tmp_path: Path):
        self.named = FakeRBACAPI()
        self.current = FakeRBACAPI()
        self.kubeconfig = tmp_path / "admin.kubeconfig"
        _two_cluster_kubeconfig(self.kubeconfig, self.named.url, self.current.url)

    def close(self) -> None:
        self.named.close()
        self.current.close()


def _variables(tmp_path: Path, primary: dict, mode: str, *, generate: bool, validate: bool = False) -> dict:
    return with_complete_settings(
        {
            "acm_switchover_hubs": {"primary": primary},
            "acm_switchover_execution": {"mode": mode},
            "acm_switchover_rbac_bootstrap": {
                "role": "operator",
                "include_decommission": False,
                "include_import_secret_read": False,
                "generate_kubeconfigs": generate,
                "validate_permissions": validate,
                "token_duration": "1h",
                "output_dir": str(tmp_path / "generated-kubeconfigs"),
            },
            "summary_path": str(tmp_path / "rbac-summary.json"),
        }
    )


def _run(
    tmp_path: Path,
    playbook: str,
    variables: dict,
    kubeconfig: Path,
    *,
    check: bool = False,
    extra_args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    vars_file = tmp_path / "rbac-target-vars.yml"
    vars_file.write_text(
        yaml.safe_dump({**variables, "ansible_python_interpreter": sys.executable}, sort_keys=False),
        encoding="utf-8",
    )
    env = _ansible_env(_repo_root(), tmp_path)
    for name in [name for name in env if name.startswith("K8S_AUTH_")]:
        del env[name]
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    # Default kubeconfig discovery finds the two-cluster file, so a fallback is observable.
    env["KUBECONFIG"] = str(kubeconfig)
    command = ["ansible-playbook", playbook, "-i", "localhost,", "-c", "local", "-e", f"@{vars_file}", *extra_args]
    if check:
        command.append("--check")
    return subprocess.run(command, cwd=_repo_root(), capture_output=True, text=True, check=False, env=env, timeout=300)


def _output(completed: subprocess.CompletedProcess[str]) -> str:
    return completed.stdout + completed.stderr


# Each case names the field the refusal must name and how the primary entry is spoiled.
INVALID_TARGETS: dict[str, tuple[str, dict]] = {
    "context-missing": ("context", {"drop": "context"}),
    "context-null": ("context", {"context": None}),
    "context-empty": ("context", {"context": ""}),
    "context-whitespace": ("context", {"context": "  "}),
    "context-not-a-string": ("context", {"context": 42}),
    "kubeconfig-missing": ("kubeconfig", {"drop": "kubeconfig"}),
    "kubeconfig-empty": ("kubeconfig", {"kubeconfig": ""}),
    "kubeconfig-not-a-string": ("kubeconfig", {"kubeconfig": "inline"}),
}
MODES = {"dry_run": ("dry_run", False), "execute": ("execute", False), "native-check": ("execute", True)}


def _spoiled_primary(hubs: _Hubs, spoil: dict) -> dict:
    primary = {"kubeconfig": str(hubs.kubeconfig), "context": NAMED}
    if "drop" in spoil:
        del primary[spoil["drop"]]
        return primary
    for key, value in spoil.items():
        if key == "kubeconfig" and value == "inline":
            # kubernetes.core would accept this inline kubeconfig for the named cluster; the
            # role refuses it as not a string and must not print its credentials.
            value = _two_cluster_kubeconfig(
                hubs.kubeconfig.with_name("inline.kubeconfig"), hubs.named.url, hubs.current.url, token=SENTINEL
            )
            value["current-context"] = NAMED
        primary[key] = value
    return primary


def _assert_refused(completed, hubs_requests: tuple[list, list], field: str, tmp_path: Path) -> None:
    output = _output(completed)
    named_requests, current_requests = hubs_requests
    assert completed.returncode != 0, output
    assert f"acm_switchover_hubs.primary.{field} must be a non-empty string" in output, output
    assert named_requests == [], output
    assert current_requests == [], output
    assert SENTINEL not in output
    assert not (tmp_path / "generated-kubeconfigs").exists()
    assert not (tmp_path / "rbac-summary.json").exists()


@pytest.mark.parametrize("generate", [False, True], ids=["no-kubeconfigs", "generate-kubeconfigs"])
@pytest.mark.parametrize("mode_id", list(MODES))
@pytest.mark.parametrize("case", list(INVALID_TARGETS))
def test_rbac_bootstrap_refuses_an_implicit_target_before_any_request(tmp_path, case, mode_id, generate):
    field, spoil = INVALID_TARGETS[case]
    mode, check = MODES[mode_id]
    hubs = _Hubs(tmp_path)
    try:
        variables = _variables(tmp_path, _spoiled_primary(hubs, spoil), mode, generate=generate)
        completed = _run(tmp_path, PLAYBOOK, variables, hubs.kubeconfig, check=check)
        requests = (hubs.named.requests, hubs.current.requests)
    finally:
        hubs.close()

    _assert_refused(completed, requests, field, tmp_path)
    # The role-entry check fires first: no cluster-calling task was reached.
    assert f"TASK [tomazb.acm_switchover.rbac_bootstrap : {ENTRY_GUARD_TASK}]" in _output(completed)
    assert "Read the Observability namespace" not in _output(completed)


@pytest.mark.parametrize("check", [False, True], ids=["execute", "native-check"])
def test_rbac_bootstrap_sends_every_request_to_the_named_hub_only(tmp_path, check):
    hubs = _Hubs(tmp_path)
    try:
        variables = _variables(
            tmp_path,
            {"kubeconfig": str(hubs.kubeconfig), "context": NAMED},
            "execute",
            generate=False,
            validate=not check,
        )
        completed = _run(tmp_path, PLAYBOOK, variables, hubs.kubeconfig, check=check)
        named_requests, named_writes, reviews = hubs.named.requests, hubs.named.writes, hubs.named.reviews
        current_requests = hubs.current.requests
        created = sorted(hubs.named.objects)
    finally:
        hubs.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert current_requests == [], output
    assert named_writes, output
    # The Observability namespace read went to the named hub as well.
    assert any(
        request["path"] == "/api/v1/namespaces/open-cluster-management-observability" for request in named_requests
    )
    if check:
        assert all("dryRun=All" in request["query"] for request in named_writes), named_writes
        assert created == []
    else:
        assert "/api/v1/namespaces/acm-switchover/serviceaccounts/acm-switchover-operator" in created
        assert reviews, "validate_permissions sends its SubjectAccessReviews to the named hub"


# Tag selections that reach the role's writes on each entry point, plus --skip-tags always,
# which drops `always` guards (#681) while untagged writes still run.
TAG_CASES = {
    "playbook-default": (PLAYBOOK, ()),
    "playbook-skip-always": (PLAYBOOK, ("--skip-tags", "always")),
    "playbook-tags-untagged": (PLAYBOOK, ("--tags", "untagged")),
    "playbook-tags-all-skip-always": (PLAYBOOK, ("--tags", "all", "--skip-tags", "always")),
    "include-role-default": (INCLUDE_ROLE, ()),
    "include-role-tags": (INCLUDE_ROLE, ("--tags", "rbac_bootstrap")),
    "include-role-tags-skip-always": (INCLUDE_ROLE, ("--tags", "rbac_bootstrap", "--skip-tags", "always")),
    "tagged-role-tags": (TAGGED_ROLE, ("--tags", "rbac_bootstrap")),
    "tagged-role-skip-always": (TAGGED_ROLE, ("--skip-tags", "always")),
}


@pytest.mark.parametrize("mode", ["dry_run", "execute"])
@pytest.mark.parametrize("tag_case", list(TAG_CASES))
def test_rbac_bootstrap_refusal_runs_under_every_tag_selection_that_reaches_a_write(tmp_path, tag_case, mode):
    playbook, tag_args = TAG_CASES[tag_case]
    hubs = _Hubs(tmp_path)
    try:
        variables = _variables(tmp_path, {"kubeconfig": str(hubs.kubeconfig)}, mode, generate=False)
        completed = _run(tmp_path, playbook, variables, hubs.kubeconfig, extra_args=tag_args)
        requests = (hubs.named.requests, hubs.current.requests)
    finally:
        hubs.close()

    _assert_refused(completed, requests, "context", tmp_path)
    assert f"TASK [tomazb.acm_switchover.rbac_bootstrap : {ENTRY_GUARD_TASK}]" in _output(completed)


@pytest.mark.parametrize("tag_case", list(TAG_CASES))
def test_rbac_bootstrap_writes_to_the_named_hub_under_every_tag_selection(tmp_path, tag_case):
    playbook, tag_args = TAG_CASES[tag_case]
    hubs = _Hubs(tmp_path)
    try:
        variables = _variables(
            tmp_path, {"kubeconfig": str(hubs.kubeconfig), "context": NAMED}, "execute", generate=False
        )
        completed = _run(tmp_path, playbook, variables, hubs.kubeconfig, extra_args=tag_args)
        named_writes, current_requests = hubs.named.writes, hubs.current.requests
    finally:
        hubs.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    # The selection reached the writes, and they all went to the named hub.
    assert named_writes, output
    assert current_requests == [], output


def _encrypt(value: str, password_file: Path, name: str) -> str:
    completed = subprocess.run(
        ["ansible-vault", "encrypt_string", "--vault-password-file", str(password_file), "--name", name, value],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return completed.stdout


def test_rbac_bootstrap_accepts_a_vaulted_kubeconfig_and_context(tmp_path):
    """ansible-core 2.16 hands a vaulted inventory string to a filter as a non-str object."""
    hubs = _Hubs(tmp_path)
    try:
        password_file = tmp_path / "vault-password"
        password_file.write_text("fixture-vault-password\n", encoding="utf-8")
        vaulted = tmp_path / "vaulted-hubs.yml"
        kubeconfig_block = _encrypt(str(hubs.kubeconfig), password_file, "kubeconfig")
        context_block = _encrypt(NAMED, password_file, "context")
        vaulted.write_text(
            "acm_switchover_hubs:\n  primary:\n"
            + "".join(f"    {line}\n" for line in (kubeconfig_block + context_block).splitlines()),
            encoding="utf-8",
        )
        variables = _variables(tmp_path, {}, "execute", generate=False)
        completed = _run(
            tmp_path,
            PLAYBOOK,
            variables,
            hubs.kubeconfig,
            extra_args=("-e", f"@{vaulted}", "--vault-password-file", str(password_file)),
        )
        named_writes, current_requests = hubs.named.writes, hubs.current.requests
    finally:
        hubs.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert named_writes, output
    assert current_requests == [], output
