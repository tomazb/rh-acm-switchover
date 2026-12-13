# SPDX-License-Identifier: MIT
"""Controller-side checkpoint resolution for the preflight report writer (#683).

See ``acm_report_artifact`` for why the checkpoint path is resolved on the controller.
"""

from __future__ import annotations

from ansible_collections.tomazb.acm_switchover.plugins.action.acm_report_artifact import (
    ActionModule as _ReportArtifactAction,
)


class ActionModule(_ReportArtifactAction):
    MODULE_NAME = "tomazb.acm_switchover.acm_preflight_report"
