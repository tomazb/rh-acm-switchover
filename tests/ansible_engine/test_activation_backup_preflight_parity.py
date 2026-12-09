"""The two preflights agree on Backup eligibility and the destination selection."""

from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.modules import acm_migration_evidence as collection
from lib.strict_read import StrictReadOutcome
from modules.preflight import BackupValidator, ValidationReporter
from tests.test_activation_evidence import CRED_B, LEGACY_INVENTORY, RES_B, START, backup

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core 2.16

    def trust_as_template(value):
        return value


TASK_FILE = (
    Path(__file__).resolve().parents[2]
    / "ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/validate_backups/artifacts.yml"
)
TIED_NAME = "acm-resources-schedule-20240102120001"
OLDER_NAME = "acm-resources-schedule-20240102115959"


def _collection_result(inventory):
    variables = {
        "acm_switchover_operation": {"method": "passive"},
        "acm_switchover_validation_results": [],
        "_acm_preflight_preview": False,
        "_acm_preflight_acm_minor": {
            "results": [{"item": {"hub": "secondary"}, "supported": True, "controller_contract": "legacy_2_12_2_16"}]
        },
        "_acm_preflight_discovery": {"secondary_backups": {"read_status": "ok", "resources": inventory}},
    }

    def render(expression):
        return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expression))

    tasks = yaml.safe_load(TASK_FILE.read_text(encoding="utf-8"))
    (predict,) = [t for t in tasks if t.get("name") == "Predict the destination Backups activation would freeze"]
    (record,) = [t for t in tasks if t.get("name") == "Record destination Backup eligibility for activation"]
    for key, expression in predict["vars"].items():
        variables[key] = render(expression)
    assert render("{{ (" + predict["when"] + ") }}") is True
    arguments = predict["tomazb.acm_switchover.acm_migration_evidence"]
    inputs = {key: render(expression) for key, expression in arguments["inputs"].items()}
    variables[predict["register"]] = collection._OPERATIONS[arguments["operation"]](inputs)
    (result,) = render(record["ansible.builtin.set_fact"]["acm_switchover_validation_results"])
    return result


@pytest.mark.parametrize("case", ["clean-with-older-failure", "same-start-tie", "two-ineligible"])
@pytest.mark.parametrize("reverse", [False, True])
def test_backup_preflight_uses_the_same_destination_predictions(case, reverse):
    inventory = deepcopy(LEGACY_INVENTORY)
    if case == "clean-with-older-failure":
        inventory.append(backup(OLDER_NAME, start="2024-01-02T11:59:59Z", phase="PartiallyFailed"))
    elif case == "same-start-tie":
        inventory.append(backup(TIED_NAME))
    else:
        inventory[1]["status"]["errors"] = 1
        inventory[2]["status"]["phase"] = "PartiallyFailed"
    # Creation timestamps cannot distinguish these Backups. The activation prediction uses startTimestamp.
    for item in inventory:
        item["metadata"]["creationTimestamp"] = START
    if reverse:
        inventory.reverse()

    reporter = ValidationReporter()
    client = Mock()
    client.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(inventory)
    BackupValidator(reporter).check_activation_eligibility(client, "2.14.3", "passive_patch")
    (python_result,) = reporter.results
    collection_result = _collection_result(inventory)

    assert collection_result["id"] == "preflight-activation-backup-eligibility"
    assert (collection_result["severity"] == "critical") is python_result["critical"] is True
    assert (collection_result["status"] == "pass") is python_result["passed"] is (case == "clean-with-older-failure")
    assert collection_result["message"] == python_result["message"]
    if case == "same-start-tie":
        assert all(text in python_result["message"] for text in ("latest_ambiguous", RES_B, TIED_NAME))
    elif case == "two-ineligible":
        assert all(
            text in python_result["message"] for text in ("backup_has_errors", CRED_B, "backup_not_completed", RES_B)
        )
    else:
        assert collection_result["details"]["backups"]["activation_resources"] == RES_B
        assert OLDER_NAME not in python_result["message"]
