# SPDX-License-Identifier: MIT
"""#515 at runtime (installed archive): templated hub settings and checkpoint.enabled in -e are refused.

Every run executes real ``ansible-playbook`` against the built and installed collection archive
(with the checkout out of reach) and local recording HTTP servers. Refused runs must make zero
HTTP requests, leave checkpoints untouched, write no reports, and never leak supplied values.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.test_k8s_auth_env_refusal_runtime import (
    COLLECTION,
    _kubeconfig,
    _url,
    recording_hubs,
)

REFUSAL_CODE = "ACM515_TEMPLATED_EXTRA_VARS"
SECRET = "acm515-runtime-secret-token-ZZ88"
PLAYBOOKS = ("switchover", "restore_only", "preflight", "decommission", "argocd_resume", "rbac_bootstrap")
ROLES = (
    "preflight",
    "primary_prep",
    "activation",
    "post_activation",
    "finalization",
    "decommission",
    "argocd_manage",
    "rbac_bootstrap",
)


@pytest.fixture
def hubs():
    with recording_hubs() as servers:
        yield servers


def _base_vars(tmp_path: Path, hubs, *, mode: str = "execute") -> tuple[dict, Path, Path]:
    example = yaml.safe_load((COLLECTION / "examples/group_vars/all.yml").read_text(encoding="utf-8"))
    rbac = yaml.safe_load((COLLECTION / "roles/rbac_bootstrap/defaults/main.yml").read_text(encoding="utf-8"))
    kubeconfig = _kubeconfig(tmp_path / "kubeconfigs/hub.kubeconfig", _url(hubs["routed"]))
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    checkpoint_path = work / ".state/switchover.json"
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.write_text('{"schema_version": "2.0", "sentinel": "untouched"}\n', encoding="utf-8")
    report_dir = work / "artifacts"

    execution = example["acm_switchover_execution"]
    execution["mode"] = mode
    execution["report_dir"] = str(report_dir)
    execution["checkpoint"]["enabled"] = True
    execution["checkpoint"]["path"] = str(checkpoint_path)
    rbac["acm_switchover_rbac_bootstrap"]["output_dir"] = str(work / "generated-kubeconfigs")
    variables = {
        "acm_switchover_hubs": {
            role: {"context": f"{role}-hub", "kubeconfig": kubeconfig} for role in ("primary", "secondary")
        },
        "acm_switchover_operation": example["acm_switchover_operation"],
        "acm_switchover_features": example["acm_switchover_features"],
        "acm_switchover_execution": execution,
        **rbac,
        "acm_switchover_decommission": {"confirmed": True},
    }
    return variables, checkpoint_path, report_dir


def _run_installed(
    tmp_path: Path,
    installed_collection: Path,
    playbook: Path,
    *,
    extra_args: list[str],
    env_update: dict[str, str] | None = None,
) -> tuple[str, int]:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    env = _ansible_env(COLLECTION, tmp_path)
    for name in [name for name in env if name.startswith("K8S_AUTH_")]:
        del env[name]
    env["KUBECONFIG"] = "/dev/null"
    env["ANSIBLE_COLLECTIONS_PATH"] = f"{installed_collection}:{Path('~/.ansible/collections').expanduser()}"
    env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] = "False"
    env["PYTHONPATH"] = env["PYTHONPATH"].split(":")[0]
    if env_update:
        env.update(env_update)
    completed = subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,", "-c", "local", *extra_args],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    return completed.stdout + completed.stderr, completed.returncode


def _installed_playbook(installed_collection: Path, name: str) -> Path:
    return installed_collection / f"ansible_collections/tomazb/acm_switchover/playbooks/{name}.yml"


def _direct_role_playbook(tmp_path: Path, role: str, *, play_extra: dict | None = None) -> Path:
    playbook = tmp_path / f"direct-{role}.yml"
    play = {
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "tasks": [{"ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}"}}],
        **(play_extra or {}),
    }
    playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")
    return playbook


def _assert_refused(
    output: str,
    rc: int,
    hubs,
    checkpoint_path: Path,
    checkpoint_before: bytes,
    report_dir: Path,
    expected_path: str,
) -> None:
    assert rc != 0, output
    assert REFUSAL_CODE in output, output
    assert expected_path in output, output
    assert SECRET not in output, output
    assert hubs["routed"].requests == [], hubs["routed"].requests
    assert hubs["override"].requests == [], hubs["override"].requests
    assert checkpoint_path.read_bytes() == checkpoint_before
    assert not report_dir.exists() or list(report_dir.iterdir()) == []


# --- Playbooks: templated acm_switchover_hubs and checkpoint.enabled -------------------------


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_every_playbook_refuses_templated_hubs_in_extra_vars(tmp_path, installed_collection, hubs, playbook):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs)
    cp_before = cp_path.read_bytes()
    variables["acm_switchover_hubs"]["primary"]["kubeconfig"] = f"{{{{ {SECRET} }}}}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    output, rc = _run_installed(
        tmp_path,
        installed_collection,
        _installed_playbook(installed_collection, playbook),
        extra_args=["-e", f"@{vars_file}"],
    )

    _assert_refused(output, rc, hubs, cp_path, cp_before, report_dir, "acm_switchover_hubs.primary.kubeconfig")


@pytest.mark.parametrize("role", ROLES)
def test_every_direct_role_refuses_templated_hubs_in_extra_vars(tmp_path, installed_collection, hubs, role):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs)
    cp_before = cp_path.read_bytes()
    variables["acm_switchover_hubs"]["secondary"]["context"] = f"{{{{ {SECRET} }}}}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    output, rc = _run_installed(
        tmp_path,
        installed_collection,
        _direct_role_playbook(tmp_path, role),
        extra_args=["-e", f"@{vars_file}"],
    )

    _assert_refused(output, rc, hubs, cp_path, cp_before, report_dir, "acm_switchover_hubs.secondary.context")


@pytest.mark.parametrize(
    ("form", "expected_path"),
    [
        ("kv-whole-hubs", "acm_switchover_hubs"),
        ("json-nested-kubeconfig", "acm_switchover_hubs.primary.kubeconfig"),
        ("json-file-jinja-block", "acm_switchover_hubs.secondary.context"),
        ("yaml-file-jinja2-header", "acm_switchover_hubs.primary.kubeconfig"),
        ("kv-whole-execution", "acm_switchover_execution"),
        ("json-checkpoint-mapping", "acm_switchover_execution.checkpoint"),
        ("json-checkpoint-enabled", "acm_switchover_execution.checkpoint.enabled"),
        ("yaml-checkpoint-enabled-block", "acm_switchover_execution.checkpoint.enabled"),
        ("yaml-checkpoint-enabled-header", "acm_switchover_execution.checkpoint.enabled"),
    ],
)
def test_all_extra_var_forms_and_template_syntaxes_are_refused_without_secret_leak(
    tmp_path, installed_collection, hubs, form, expected_path
):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs)
    cp_before = cp_path.read_bytes()
    base_file = tmp_path / "base.yml"
    base_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    extra_args = ["-e", f"@{base_file}"]
    if form == "kv-whole-hubs":
        extra_args += ["-e", f"acm_switchover_hubs={{{{ {SECRET} }}}}"]
    elif form == "json-nested-kubeconfig":
        extra_args += ["-e", json.dumps({"acm_switchover_hubs": {"primary": {"kubeconfig": f"{{{{ {SECRET} }}}}"}}})]
    elif form == "json-file-jinja-block":
        jf = tmp_path / "override.json"
        jf.write_text(
            json.dumps(
                {
                    "acm_switchover_hubs": {
                        "secondary": {"context": f"{{% if true %}}{SECRET}{{% endif %}}"},
                    }
                }
            ),
            encoding="utf-8",
        )
        extra_args += ["-e", f"@{jf}"]
    elif form == "yaml-file-jinja2-header":
        yf = tmp_path / "override.yml"
        yf.write_text(
            yaml.safe_dump(
                {
                    "acm_switchover_hubs": {
                        "primary": {
                            "kubeconfig": f"#jinja2: variable_start_string:'[[', variable_end_string:']]'\n[[ {SECRET} ]]"
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        extra_args += ["-e", f"@{yf}"]
    elif form == "kv-whole-execution":
        extra_args += ["-e", f"acm_switchover_execution={{{{ {SECRET} }}}}"]
    elif form == "json-checkpoint-mapping":
        extra_args += ["-e", json.dumps({"acm_switchover_execution": {"checkpoint": f"{{{{ {SECRET} }}}}"}})]
    elif form == "json-checkpoint-enabled":
        extra_args += [
            "-e",
            json.dumps({"acm_switchover_execution": {"checkpoint": {"enabled": f"{{{{ {SECRET} }}}}"}}}),
        ]
    elif form == "yaml-checkpoint-enabled-block":
        yf = tmp_path / "override.yml"
        yf.write_text(
            yaml.safe_dump(
                {
                    "acm_switchover_execution": {
                        "checkpoint": {"enabled": f"{{% if {SECRET} is defined %}}true{{% else %}}false{{% endif %}}"}
                    }
                }
            ),
            encoding="utf-8",
        )
        extra_args += ["-e", f"@{yf}"]
    elif form == "yaml-checkpoint-enabled-header":
        yf = tmp_path / "override.yml"
        yf.write_text(
            yaml.safe_dump(
                {
                    "acm_switchover_execution": {
                        "checkpoint": {
                            "enabled": f"#jinja2: variable_start_string:'[[', variable_end_string:']]'\n[[ {SECRET} ]]"
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        extra_args += ["-e", f"@{yf}"]

    # Include -vvv on one case to prove secret hygiene even under verbose output.
    if form == "json-nested-kubeconfig":
        extra_args.append("-vvv")

    output, rc = _run_installed(
        tmp_path,
        installed_collection,
        _installed_playbook(installed_collection, "switchover"),
        extra_args=extra_args,
    )

    _assert_refused(output, rc, hubs, cp_path, cp_before, report_dir, expected_path)


@pytest.mark.parametrize(
    ("mode", "check_flag"),
    [("execute", False), ("dry_run", False), ("validate", False), ("execute", True)],
    ids=["execute", "dry_run", "validate", "check"],
)
def test_refusal_applies_across_all_modes_and_check_mode(tmp_path, installed_collection, hubs, mode, check_flag):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs, mode=mode)
    cp_before = cp_path.read_bytes()
    variables["acm_switchover_execution"]["checkpoint"]["enabled"] = "{{ flag }}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")
    extra_args = ["-e", f"@{vars_file}", "-e", "flag=true"]
    if check_flag:
        extra_args.append("--check")

    output, rc = _run_installed(
        tmp_path,
        installed_collection,
        _installed_playbook(installed_collection, "restore_only"),
        extra_args=extra_args,
    )

    _assert_refused(output, rc, hubs, cp_path, cp_before, report_dir, "acm_switchover_execution.checkpoint.enabled")


# --- Rescue / always propagation -------------------------------------------------------------


def test_refusal_propagates_through_rescue_and_always_without_writing_checkpoint_or_report(
    tmp_path, installed_collection, hubs
):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs)
    cp_before = cp_path.read_bytes()
    variables["acm_switchover_execution"]["checkpoint"]["enabled"] = f"{{{{ {SECRET} }}}}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    # Play wrapping a direct role entry in a block/rescue/always mirroring switchover.yml.
    playbook = tmp_path / "wrapped.yml"
    play = {
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "tasks": [
            {
                "name": "Wrapped role",
                "block": [{"ansible.builtin.include_role": {"name": "tomazb.acm_switchover.activation"}}],
                "rescue": [
                    {
                        "name": "Propagate policy refusal",
                        "tomazb.acm_switchover.checkpoint_phase": {
                            "propagate_refusal": {
                                "code": "{{ ansible_failed_result.acm_switchover_policy_refusal }}",
                                "msg": "{{ ansible_failed_result.msg }}",
                            }
                        },
                        "when": [
                            "lookup('tomazb.acm_switchover.admit_internal_inputs')",
                            "ansible_failed_result.acm_switchover_policy_refusal is defined",
                        ],
                    },
                    {"name": "Should not recover", "ansible.builtin.debug": {"msg": "{{ 'RECOVERED' ~ '-515' }}"}},
                ],
                "always": [
                    {
                        "name": "Guard always report",
                        "tomazb.acm_switchover.acm_k8s_auth_env_check": {},
                        "ignore_errors": False,
                    },
                    {"name": "Should not write report", "ansible.builtin.debug": {"msg": "{{ 'REPORT' ~ '-515' }}"}},
                ],
            }
        ],
    }
    playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")

    output, rc = _run_installed(tmp_path, installed_collection, playbook, extra_args=["-e", f"@{vars_file}"])

    _assert_refused(output, rc, hubs, cp_path, cp_before, report_dir, "acm_switchover_execution.checkpoint.enabled")
    assert "TASK [Should not recover]" not in output
    assert "TASK [Should not write report]" not in output
    assert "RECOVERED-515" not in output
    assert "REPORT-515" not in output


# --- Positive controls & #669 / #742 ordering ------------------------------------------------


def test_literal_hubs_and_templated_execution_mode_still_pass_entry_and_admission(tmp_path, installed_collection, hubs):
    """Positive control + #718 control: static literal hubs and literal checkpoint.enabled with templated mode pass."""
    variables, _cp_path, _report_dir = _base_vars(tmp_path, hubs)
    variables["target_mode"] = "dry_run"
    variables["acm_switchover_execution"]["mode"] = "{{ target_mode }}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    playbook = tmp_path / "positive.yml"
    play = {
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "tasks": [
            {"name": "Entry check", "tomazb.acm_switchover.acm_k8s_auth_env_check": {}, "ignore_errors": False},
            {
                "name": "Admit and echo mode",
                "ansible.builtin.debug": {"msg": "MODE={{ acm_switchover_execution.mode }}"},
                "when": ["lookup('tomazb.acm_switchover.admit_internal_inputs')"],
            },
        ],
    }
    playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")

    output, rc = _run_installed(tmp_path, installed_collection, playbook, extra_args=["-e", f"@{vars_file}"])

    assert rc == 0, output
    assert '"msg": "MODE=dry_run"' in output, output
    assert REFUSAL_CODE not in output


def test_k8s_auth_and_inherited_ignore_still_fire_before_515_in_installed_archive(tmp_path, installed_collection, hubs):
    variables, cp_path, report_dir = _base_vars(tmp_path, hubs)
    cp_before = cp_path.read_bytes()
    variables["acm_switchover_hubs"]["primary"]["kubeconfig"] = "{{ evil }}"
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")

    # #669 fires first when K8S_AUTH_HOST is present.
    out_669, rc_669 = _run_installed(
        tmp_path,
        installed_collection,
        _installed_playbook(installed_collection, "switchover"),
        extra_args=["-e", f"@{vars_file}"],
        env_update={"K8S_AUTH_HOST": _url(hubs["override"])},
    )
    assert rc_669 != 0 and "K8S_AUTH_HOST" in out_669 and REFUSAL_CODE not in out_669, out_669

    # #742 fires first when ignore_errors: true is inherited.
    out_742, rc_742 = _run_installed(
        tmp_path,
        installed_collection,
        _direct_role_playbook(tmp_path, "activation", play_extra={"ignore_errors": True}),
        extra_args=["-e", f"@{vars_file}"],
    )
    assert rc_742 != 0 and "ignore_errors is true here" in out_742 and REFUSAL_CODE not in out_742, out_742
    assert hubs["routed"].requests == [] and hubs["override"].requests == []
    assert cp_path.read_bytes() == cp_before
    assert not report_dir.exists()
