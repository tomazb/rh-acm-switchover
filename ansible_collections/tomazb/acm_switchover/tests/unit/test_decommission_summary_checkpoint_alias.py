# SPDX-License-Identifier: MIT
"""#683 runtime: a decommission summary path that names the checkpoint never overwrites it.

Drives the shipped standalone ``decommission.yml`` through the role harness. The checkpoint
holds the old-hub identity and a ``delete_started`` ManagedCluster teardown record with its
expected UID; ``summary_path`` names that same file. The detached gate refuses an unreadable
inventory, and the summary writer must refuse the aliased path, leave the checkpoint's
content and 0600 mode as they were, and still report the decommission refusal.
"""

from __future__ import annotations

import json

import pytest
from test_decommission_role_contracts import _standalone_identity, run_decommission_role

from ansible_collections.tomazb.acm_switchover.tests.conftest import COLLECTION_VERSION

_MC_KEY = "cluster.open-cluster-management.io/v1/ManagedCluster//spoke-a"
_RECORD = {"expected_uid": "mc-uid-spoke-a", "phase": "delete_started"}


@pytest.mark.parametrize("execution_mode", ["dry_run", "execute"])
def test_a_summary_path_naming_the_checkpoint_is_refused_and_the_checkpoint_survives(execution_mode):
    result = run_decommission_role(
        standalone_playbook=True,
        execution_mode=execution_mode,
        seeded_operation_identity=_standalone_identity("harness-standalone-primary-uid"),
        managed_cluster_teardown_records={_MC_KEY: _RECORD},
        managed_cluster_list_statuses=[500],
        mco_present=True,
        mch_present=True,
        summary_path_aliases_checkpoint=True,
    )
    checkpoint_file = result["checkpoint_file"]
    output = result["output"]

    assert result["returncode"] != 0, output
    assert result["delete_calls"] == []
    assert result["acm_switchover_decommission_result"]["refusal"]["reason"] == "managed_cluster_inventory_unverifiable"
    assert checkpoint_file["mode_before"] == 0o600
    if execution_mode == "dry_run":
        # A dry run writes nothing at all: the checkpoint is byte-for-byte what it was, mode included.
        assert checkpoint_file["text_after"] == checkpoint_file["text_before"]
        assert checkpoint_file["mode_after"] == 0o600, "the summary write changed the checkpoint mode"
    # In execute the run's own phase transitions rewrite the checkpoint; the summary must not replace it.
    checkpoint = json.loads(checkpoint_file["text_after"])
    assert checkpoint["schema_version"] == "2.0"
    assert checkpoint["operational_data"]["decommission_teardown_records"][_MC_KEY] == _RECORD
    # An executing run also records its version in an identity that had none (#646).
    version = COLLECTION_VERSION if execution_mode == "execute" else ""
    assert checkpoint["operation_identity"] == {
        **_standalone_identity("harness-standalone-primary-uid"),
        "collection_version": version,
    }
    assert "resolves to the checkpoint file" in output
    assert "The decommission had already failed" in output
    assert "managed_cluster_inventory_unverifiable" in output
