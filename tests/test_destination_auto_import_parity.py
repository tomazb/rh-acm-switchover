"""#600 parity: both form factors clear the destination's disable-auto-import at the same place.

Python's SecondaryActivation.activate() and the collection's roles/activation/tasks/main.yml both
run the clear after the Restore wait and before the immediate-import step, target the destination
hub only, and fail with the same messages, except that a failed read's label in parentheses is each
form factor's own strict-read outcome (Python `error: read_failed`, the collection `error`), as in
post-activation's ManagedCluster read (#619). The runtime behaviour is covered on each side:
tests/test_activation_destination_auto_import.py and the collection's
tests/integration/test_activation_transaction_runtime.py.
"""

import re
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import modules.activation as activation_module
from lib.exceptions import FatalError
from lib.strict_read import StrictReadOutcome
from modules.activation import (
    CLEAR_AUTO_IMPORT_PATCH_ERROR,
    CLEAR_AUTO_IMPORT_READ_BACK_ERROR,
    CLEAR_AUTO_IMPORT_RETRY_NOTE,
    CLEAR_AUTO_IMPORT_STILL_SET_ERROR,
    SecondaryActivation,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTIVATION_TASKS = REPO_ROOT / "ansible_collections" / "tomazb" / "acm_switchover" / "roles" / "activation" / "tasks"


def _python_activation_steps(tmp_path, method):
    """The step names activate() enters, in order, with every step body stubbed."""
    from lib.utils import StateManager

    state = StateManager(str(tmp_path / "state.json"))
    entered = []
    original = state.step

    def record(name, logger=None):
        entered.append(name)
        return original(name, logger)

    activation = SecondaryActivation(object(), state, method=method)
    stubs = [
        "_require_pinned_controller_contract",
        "_require_compatible_journal",
        "_verify_passive_sync",
        "_maybe_set_auto_import_strategy",
        "_apply_migration_mutation",
        "_wait_for_restore_completion",
        "_clear_destination_disable_auto_import",
        "_apply_immediate_import_annotations",
    ]
    with patch.object(state, "step", side_effect=record):
        with patch.multiple(activation_module.SecondaryActivation, **{name: lambda *_a, **_k: None for name in stubs}):
            assert activation.activate() is True
    return entered


def _collection_includes():
    main = yaml.safe_load((ACTIVATION_TASKS / "main.yml").read_text())
    block = next(item["block"] for item in main if item.get("name") == "Run activation phase")
    return [task.get("ansible.builtin.include_tasks") for task in block if task.get("ansible.builtin.include_tasks")]


def test_both_form_factors_clear_between_the_restore_wait_and_immediate_import(tmp_path):
    for method in ("passive", "full"):
        steps = _python_activation_steps(tmp_path / method, method)
        assert steps[-3:] == [
            "wait_restore_completion",
            "clear_destination_disable_auto_import",
            "apply_immediate_import_annotations",
        ], steps
    includes = _collection_includes()
    wait = includes.index("wait_for_restore.yml")
    assert includes[wait : wait + 3] == [
        "wait_for_restore.yml",
        "clear_destination_auto_import.yml",
        "apply_immediate_import.yml",
    ]


def test_both_form_factors_fail_with_the_same_messages():
    tasks = yaml.safe_load((ACTIVATION_TASKS / "clear_destination_auto_import.yml").read_text())
    messages = {task["name"]: task["ansible.builtin.fail"]["msg"] for task in tasks if "ansible.builtin.fail" in task}
    patch_msg = messages["Fail when disable-auto-import could not be removed"]
    still_msg = messages["Fail when disable-auto-import is still present"]
    assert patch_msg.startswith(f"{CLEAR_AUTO_IMPORT_PATCH_ERROR}: ")
    assert still_msg.startswith(f"{CLEAR_AUTO_IMPORT_STILL_SET_ERROR}: ")
    assert patch_msg.endswith(f". {CLEAR_AUTO_IMPORT_RETRY_NOTE}")
    assert still_msg.endswith(f". {CLEAR_AUTO_IMPORT_RETRY_NOTE}")

    # A read-back that cannot read names the clusters just patched, with the read failure.
    helper = yaml.safe_load((ACTIVATION_TASKS / "select_disable_auto_import.yml").read_text())
    helper_messages = {
        task["name"]: task["ansible.builtin.fail"]["msg"] for task in helper if "ansible.builtin.fail" in task
    }
    read_back_msg = helper_messages["Refuse an unverified ManagedCluster read-back"]
    assert read_back_msg.startswith(f"{CLEAR_AUTO_IMPORT_READ_BACK_ERROR}: ")
    assert ". ManagedCluster inventory read failed (" in read_back_msg
    assert read_back_msg.endswith(f". {CLEAR_AUTO_IMPORT_RETRY_NOTE}")


class _UnreadableDestination:
    """A destination whose strict ManagedCluster read fails, as on a read-back that cannot read."""

    dry_run = False

    def list_managed_clusters_strict(self):
        return StrictReadOutcome.error("read_failed")


# The read-failure label is each form factor's own strict-read outcome (#619); everything else matches.
_READ_FAILURE_LABEL = re.compile(r"ManagedCluster inventory read failed \([^)]*\)")


def _without_read_failure_label(message):
    labelled = _READ_FAILURE_LABEL.subn("ManagedCluster inventory read failed (<label>)", message)
    assert labelled[1] == 1, message
    return labelled[0]


def test_the_read_back_message_is_the_same_at_runtime_but_for_the_read_failure_label(tmp_path):
    """Python's raised read-back failure against the collection's rendered one, for the same clusters."""
    from lib.utils import StateManager

    patched = ["cluster-a", "cluster-b"]
    activation = SecondaryActivation(_UnreadableDestination(), StateManager(str(tmp_path / "state.json")))
    with pytest.raises(FatalError) as raised:
        activation._destination_clusters_with_disable_auto_import(patched=patched)
    python_message = str(raised.value)

    helper = yaml.safe_load((ACTIVATION_TASKS / "select_disable_auto_import.yml").read_text())
    template = next(task for task in helper if task.get("name") == "Refuse an unverified ManagedCluster read-back")[
        "ansible.builtin.fail"
    ]["msg"]
    expressions = {
        "{{ _acm_disable_auto_import_patched | join(', ') }}": ", ".join(patched),
        "{{ _acm_disable_auto_import_read.read_status }}": "error",
    }
    collection_message = template
    for expression, value in expressions.items():
        assert expression in collection_message, template
        collection_message = collection_message.replace(expression, value)
    assert "{{" not in collection_message, collection_message

    assert "cluster-a, cluster-b" in python_message
    assert _without_read_failure_label(python_message) == _without_read_failure_label(collection_message)


def test_neither_form_factor_reaches_the_hub_being_demoted():
    """Python's SecondaryActivation holds only the destination client; the collection task file
    names only acm_switchover_hubs.secondary."""
    import inspect

    assert list(inspect.signature(SecondaryActivation.__init__).parameters)[1] == "secondary_client"
    for method in (
        SecondaryActivation._clear_destination_disable_auto_import,
        SecondaryActivation._destination_clusters_with_disable_auto_import,
    ):
        source = inspect.getsource(method)
        assert "self.secondary." in source and "primary_client" not in source and "self.primary" not in source
    text = (ACTIVATION_TASKS / "clear_destination_auto_import.yml").read_text()
    assert "acm_switchover_hubs.primary" not in text
