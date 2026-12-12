"""Prove the opt-in import Secret read on the new hub before switchover mutates a hub (#628).

Post-activation reads Secret ``<cluster>-import`` in namespace ``<cluster>`` on the new hub
for every managed cluster whose API URL selects a kubeconfig context. That read is granted
by the opt-in import Secret read extension, not by the baseline operator role. Those
namespaces appear on the new hub only with the restore; an access review answers before
they exist, so no namespace is looked up.
"""

import logging
from typing import Dict, List

from lib.constants import IMPORT_SECRET_READ_CLUSTER_ROLE, IMPORT_SECRET_READ_HOW_TO_APPLY, LOCAL_CLUSTER_NAME
from lib.endpoint_identity import managed_cluster_url, select_spoke_context
from lib.exceptions import ValidationError
from lib.kube_client import KubeClient
from lib.rbac_validator import RBACValidator

from .base_validator import BaseValidator

logger = logging.getLogger("acm_switchover")

_CHECK = "RBAC Permissions (import Secret read)"


def mapped_cluster_names(merged: Dict, managed_clusters: List[Dict]) -> List[str]:
    """The non-local clusters whose API URL selects a context: the ones post-activation reads."""
    names = []
    for cluster in managed_clusters:
        name = cluster["metadata"]["name"]
        if name == LOCAL_CLUSTER_NAME:
            continue
        api_url, _ = managed_cluster_url(cluster)
        if api_url is not None and select_spoke_context(merged, api_url)[0] is not None:
            names.append(name)
    return sorted(names)


class ImportSecretReadValidator(BaseValidator):
    """Review get on Secrets in each mapped cluster's namespace on the secondary hub."""

    def run(self, secondary: KubeClient, merged: Dict, managed_clusters: List[Dict]) -> None:
        namespaces = mapped_cluster_names(merged, managed_clusters)
        if not namespaces:
            return
        validator = RBACValidator(secondary, role="operator")
        try:
            denied = [
                namespace
                for namespace in namespaces
                if not validator.validate_import_secret_read_permissions([namespace])[0]
            ]
        except ValidationError as exc:
            self.add_result(_CHECK, False, f"could not review the import Secret read on the secondary hub: {exc}")
            return
        if denied:
            self.add_result(
                _CHECK,
                False,
                f"the secondary hub does not grant get on Secrets in {', '.join(denied)}: klusterlet verification "
                "after activation reads Secret <cluster>-import there, which needs the opt-in import Secret read "
                f"extension (ClusterRole {IMPORT_SECRET_READ_CLUSTER_ROLE}). To fix, {IMPORT_SECRET_READ_HOW_TO_APPLY}",
            )
            return
        self.add_result(
            _CHECK,
            True,
            f"the secondary hub grants get on the import Secrets of {len(namespaces)} mapped managed cluster(s)",
            critical=False,
        )
