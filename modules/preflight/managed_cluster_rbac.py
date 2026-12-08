"""Prove the managed-cluster operator permissions before switchover mutates a hub."""

import logging
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Dict, List, Tuple

from lib.constants import (
    AGENT_NAMESPACE_FORBIDDEN,
    CLUSTER_VERIFY_MAX_WORKERS,
    KLUSTERLET_API_READ_TIMEOUT,
    KLUSTERLET_RESULT_WORKER_TIMEOUT,
    KLUSTERLET_WORKER_TIMEOUT,
    LOCAL_CLUSTER_NAME,
    MANAGED_CLUSTER_RBAC_REVIEW_FAILED,
    MANAGED_CLUSTER_RBAC_VALIDATED,
)
from lib.endpoint_identity import REASON_NO_CONTEXT, managed_cluster_url, select_spoke_context
from lib.kubeconfig_snapshot import (
    REASON_CLIENT_CONSTRUCTION_FAILED,
    REASON_CREDENTIAL_CLEANUP_FAILED,
    SnapshotError,
    build_api_client,
    new_private_dir,
    remove_private_dir,
    snapshot_for_context,
)
from lib.rbac_validator import RBACValidator, probe_managed_cluster_rbac

from .base_validator import BaseValidator

logger = logging.getLogger("acm_switchover")

_CHECK = "RBAC Permissions (managed clusters)"
_NAMESPACE_REMEDIATION = (
    "Use the diff-first procedure in docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac "
    "to grant get on the agent Namespace."
)
_Outcome = Tuple[str, List[Tuple[str, str, str]]]


def _check_cluster(cluster: Dict, merged: Dict, sources: Dict[Tuple[str, str], str], directory: str) -> _Outcome:
    api_url, url_reason = managed_cluster_url(cluster)
    if api_url is None:
        return url_reason, []
    context_name, context_reason = select_spoke_context(merged, api_url)
    if context_name is None:
        return context_reason, []
    try:
        snapshot = snapshot_for_context(merged, sources, context_name)
        with build_api_client(snapshot, directory, api_url) as api_client:
            return probe_managed_cluster_rbac(
                api_client, RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS, KLUSTERLET_API_READ_TIMEOUT
            )
    except SnapshotError as exc:
        return exc.reason, []


class ManagedClusterRbacValidator(BaseValidator):
    """Check selected spokes using the inventory and validated merge supplied by preflight."""

    def record_restore_only(self) -> None:
        self.add_result(_CHECK, True, "not run in restore-only (no_inventory)", critical=False)

    def run(self, merged: Dict, sources: Dict[Tuple[str, str], str], managed_clusters: List[Dict]) -> None:
        targets = {
            cluster["metadata"]["name"]: cluster
            for cluster in managed_clusters
            if cluster["metadata"]["name"] != LOCAL_CLUSTER_NAME
        }
        if not targets:
            self._record_results({}, cleanup_failed=False)
            return
        try:
            directory = new_private_dir()
        except OSError:
            self.add_result(
                _CHECK,
                False,
                f"could not create the private spoke credential directory ({REASON_CLIENT_CONSTRUCTION_FAILED})",
            )
            return

        cleanup_failed = False
        try:
            results = self._run_workers(targets, merged, sources, directory)
        finally:
            try:
                remove_private_dir(directory)
            except SnapshotError:
                cleanup_failed = True
                logger.error("Could not remove materialized spoke credentials (%s)", REASON_CREDENTIAL_CLEANUP_FAILED)
        self._record_results(results, cleanup_failed)

    @staticmethod
    def _run_workers(
        targets: Dict[str, Dict], merged: Dict, sources: Dict[Tuple[str, str], str], directory: str
    ) -> Dict[str, _Outcome]:
        results: Dict[str, _Outcome] = {}
        # The deadline classifies unfinished work. Exiting the executor waits for running
        # workers, which may still need the private credentials even after the deadline.
        with ThreadPoolExecutor(max_workers=CLUSTER_VERIFY_MAX_WORKERS) as executor:
            workers = {
                executor.submit(_check_cluster, cluster, merged, sources, directory): name
                for name, cluster in targets.items()
            }
            done, unfinished = wait(workers, timeout=KLUSTERLET_WORKER_TIMEOUT)
            for worker in unfinished:
                worker.cancel()
                results[workers[worker]] = (KLUSTERLET_RESULT_WORKER_TIMEOUT, [])
            for worker in done:
                try:
                    results[workers[worker]] = worker.result()
                except Exception:  # noqa: BLE001 - record a fixed reason for unexpected worker failures
                    results[workers[worker]] = (MANAGED_CLUSTER_RBAC_REVIEW_FAILED, [])
        return results

    def _record_results(self, results: Dict[str, _Outcome], cleanup_failed: bool) -> None:
        validated = 0
        skipped = []
        failed = []
        forbidden = False
        for name, (reason, denied) in sorted(results.items()):
            if reason == MANAGED_CLUSTER_RBAC_VALIDATED:
                validated += 1
                continue
            if reason == REASON_NO_CONTEXT:
                skipped.append(name)
                continue

            detail = reason
            if denied:
                permissions = ", ".join(f"{verb} {group or 'core'}/{resource}" for verb, group, resource in denied)
                detail = f"{reason}: {permissions}"
            elif reason == AGENT_NAMESPACE_FORBIDDEN:
                forbidden = True
                detail = f"{reason}: get namespaces"
            failure = f"{name} ({detail})"
            failed.append(failure)
            logger.error("Managed-cluster RBAC not proven on %s", failure)

        logger.info("Managed-cluster RBAC: %d validated, %d skipped, %d failed", validated, len(skipped), len(failed))
        if failed:
            message = f"not proven on {len(failed)} of {len(results)} managed cluster(s): " + "; ".join(failed)
        else:
            message = f"validated on {validated} managed cluster(s)"
        if forbidden:
            message += f". {_NAMESPACE_REMEDIATION}"
        if skipped:
            separator = " " if forbidden else ". "
            message += separator + "Skipped (no kubeconfig context): " + ", ".join(skipped)
        if cleanup_failed:
            message += f". Could not remove materialized spoke credentials ({REASON_CREDENTIAL_CLEANUP_FAILED})"
        critical = bool(failed) or cleanup_failed
        self.add_result(_CHECK, not critical, message, critical=critical)
