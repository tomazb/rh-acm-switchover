# SPDX-License-Identifier: MIT

DOCUMENTATION = r"""
module: acm_decommission_confirm
short_description: Require the confirmation of a decommission step
version_added: "2.0.0"
description:
  - Internal to the collection. Fails before a teardown unless C(acm_switchover_decommission.confirmed)
    is true, or this collection's finalization role started the teardown its operation selects.
  - The action plugin runs on the controller, reads the play's own include chain, and changes nothing.
  - A V(dry_run) preview needs no confirmation.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  kind:
    type: str
    choices: [ManagedCluster, MultiClusterHub, MultiClusterObservability]
    description: The kind a selected teardown file deletes. Omit it for the whole decommission.
"""

EXAMPLES = r"""
- name: Require decommission confirmation unless dry_run
  tomazb.acm_switchover.acm_decommission_confirm: {}
"""

RETURN = r"""
authorization:
  type: str
  description:
    - V(confirmed) for the public confirmation, V(embedded) for the teardown the finalization role started,
      or V(not_required) for a dry-run preview.
  returned: on success
"""
