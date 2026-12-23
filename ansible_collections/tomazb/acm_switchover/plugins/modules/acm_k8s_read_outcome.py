# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_k8s_read_outcome
short_description: Perform one Kubernetes read and classify the outcome
description:
  - Performs a Kubernetes GET, LIST, or discovery check via kubernetes.core client
    construction and returns a sanitized outcome.
  - Distinguishes successful empty results, named NotFound, and unverifiable
    errors without returning raw exception or response body content.
  - Read-only; always reports C(changed=false). Owns no retry or phase policy.
  - C(read_mode=discover) sends no object request at all; it reports whether one live
    discovery document of C(api_version) lists C(resource_name), such as a
    C(<plural>/status) subresource.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  read_mode:
    description:
      - Named object get, collection list, or C(discover) for a discovery-only check of
        C(resource_name).
    type: str
    required: true
    choices: [get, list, discover]
  api_version:
    description: Kubernetes API version for the resource.
    type: str
    required: true
  kind:
    description: Kubernetes resource kind.
    type: str
    required: true
  namespace:
    description: Namespace for namespaced resources.
    type: str
  name:
    description: Object name. Required when C(read_mode=get).
    type: str
  label_selectors:
    description: Label selectors for list mode.
    type: list
    elements: str
    default: []
  resource_name:
    description:
      - The exact canonical Kubernetes APIResource name (plural) for C(kind); never
        synthesized from C(kind).
      - A named get's 404 is C(not_found) only when the resolved kind routes through this
        name, so a wrong name makes that 404 C(error) or C(kind_not_served).
    type: str
    required: true
  allow_absent_api_version:
    description:
      - In list mode, allow a grouped API version to be reported as unserved when its endpoint
        returns HTTP 404 and the live grouped API index omits that version.
      - Use live discovery to verify the namespaced custom resource's kind and
        plural before listing directly on the confirmed route.
    type: bool
    default: false
  request_timeout:
    description:
      - Seconds that bound a named get instead of the default strict-read request timeout,
        for a caller holding a shorter remaining deadline.
    type: float
    required: false
  return_resources:
    description:
      - When C(false), the module returns an empty C(resources) list on every outcome and the
        read objects never leave the module process. C(read_status) and C(resource_version)
        are unchanged.
      - Use it for a read whose objects may hold secrets and whose caller needs only the
        outcome, such as a Secret existence check.
    type: bool
    default: true
extends_documentation_fragment:
  - kubernetes.core.k8s_auth_options
"""

EXAMPLES = r"""
- name: List Thanos compactor Pods with lossless outcome
  tomazb.acm_switchover.acm_k8s_read_outcome:
    read_mode: list
    api_version: v1
    kind: Pod
    resource_name: pods
    namespace: open-cluster-management-observability
    label_selectors:
      - app.kubernetes.io/name=thanos-compact
    kubeconfig: "{{ acm_switchover_hubs.primary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.primary.context }}"
  register: compactor_pods
  failed_when: false
  no_log: true

- name: Read import-controller-config with lossless outcome
  tomazb.acm_switchover.acm_k8s_read_outcome:
    read_mode: get
    api_version: v1
    kind: ConfigMap
    resource_name: configmaps
    namespace: multicluster-engine
    name: import-controller-config
    kubeconfig: "{{ acm_switchover_hubs.secondary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.secondary.context }}"
  register: import_controller_config
  failed_when: false
  no_log: true
"""

RETURN = r"""
changed:
  description: Always false; this module never mutates the cluster.
  type: bool
  returned: always
read_status:
  description:
    - C(ok) when the read completed successfully on the requested route. A resolved route that
      is not the requested group/version, resource name and scope (for example a stale cached
      scope that would read a namespaced request cluster-wide) is C(error) and is never read.
      A custom resource (any group/version other than C(v1) and C(apps/v1)) is read only after
      a live discovery read of its group/version is readable and lists the resource name;
      otherwise the outcome is C(error), or C(kind_not_served) when discovery omits the name,
      and no object request is sent.
    - C(not_found) only for a named get that received an explicit 404/NotFound on a route
      that live discovery of the API group/version still serves, with the same resource name
      and scope the request was routed by. A 404 for a kind that live discovery positively
      omits is C(kind_not_served); one whose discovery cannot be read or does not declare the
      requested group/version, or whose route live discovery does not confirm, is C(error).
    - C(kind_not_served) when live discovery proves that the API does not serve the
      requested resource. A failed list on a route that discovery confirmed is C(error).
    - C(error) for every other unverifiable outcome.
    - For C(read_mode=discover), C(ok) when the readable discovery document of the
      requested group/version lists C(resource_name), C(kind_not_served) when it omits it,
      and C(error) when discovery cannot be verified.
    - For C(read_mode=list) with C(allow_absent_api_version=true), HTTP 404 plus verified
      omission of the grouped API version also gives C(kind_not_served).
  type: str
  returned: always
  choices: [ok, not_found, kind_not_served, error]
resources:
  description:
    - Normalized resource dictionaries on C(ok); empty list otherwise.
    - Always empty when C(return_resources=false).
  type: list
  elements: dict
  returned: always
resource_version:
  description:
    - The Kubernetes C(metadata.resourceVersion) of the successful read, or C(none).
    - For C(read_mode=get) this is the returned object's own revision.
    - For C(read_mode=list) this is the single snapshot revision of the complete paginated
      read, established by its first page; it is never a per-page value.
    - Always C(none) on C(not_found), C(kind_not_served), and C(error); an absence proof and a
      failed read carry no revision, and none is ever synthesized.
  type: str
  returned: always
"""

from copy import deepcopy
from typing import Any

from ansible.module_utils.basic import AnsibleModule  # noqa: E402
from ansible_collections.kubernetes.core.plugins.module_utils.args_common import (  # noqa: E402
    AUTH_ARG_SPEC,
)
from ansible_collections.kubernetes.core.plugins.module_utils.k8s.client import (  # noqa: E402
    get_api_client,
)

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    refuse_k8s_auth_env,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_read import (  # noqa: E402,F401
    _discovery_serves,
    refuse_redirects,
    strict_optional_namespaced_list,
    strict_read,
)

# `_discovery_serves` is re-exported: the strict-read helpers moved to module_utils/k8s_read.py
# unchanged, and existing callers still reach the prover through this module.


def _argument_spec() -> dict[str, Any]:
    spec = deepcopy(AUTH_ARG_SPEC)
    spec.update(
        {
            "read_mode": {"type": "str", "required": True, "choices": ["get", "list", "discover"]},
            "api_version": {"type": "str", "required": True},
            "kind": {"type": "str", "required": True},
            "namespace": {"type": "str", "required": False},
            "name": {"type": "str", "required": False},
            "label_selectors": {
                "type": "list",
                "elements": "str",
                "required": False,
                "default": [],
            },
            "resource_name": {"type": "str", "required": True},
            "allow_absent_api_version": {"type": "bool", "default": False},
            "request_timeout": {"type": "float", "required": False},
            "return_resources": {"type": "bool", "default": True},
        }
    )
    return spec


def _exit_outcome(
    module: AnsibleModule,
    read_status: str,
    resources: list[dict] | None = None,
    resource_version: str | None = None,
) -> None:
    if module.params.get("return_resources") is False:
        resources = None  # the caller needs only the outcome; the objects stay in this process
    module.exit_json(
        changed=False,
        read_status=read_status,
        resources=list(resources or []),
        resource_version=resource_version,
    )


def _client_without_discovery(params: dict[str, Any]):
    from ansible_collections.kubernetes.core.plugins.module_utils.k8s.client import (
        K8SClient,
        _create_auth_spec,
        _create_configuration,
        _create_headers,
        _set_header,
    )
    from kubernetes.client import ApiClient
    from kubernetes.dynamic import DynamicClient

    # Keep kubernetes.core's authentication and headers. Its default discoverer can
    # send unbounded bootstrap and lookup requests before the explicit live proof.
    configuration = _create_configuration(_create_auth_spec(**params))
    client = ApiClient(configuration)
    refuse_redirects(client)
    for header, value in _create_headers(**params).items():
        _set_header(client, header, value)
    return K8SClient(configuration, DynamicClient(client, discoverer=lambda *_: None))


def run_module(module: AnsibleModule) -> None:
    read_mode = module.params["read_mode"]
    name = module.params.get("name")
    if read_mode == "get" and (not isinstance(name, str) or not name.strip()):
        _exit_outcome(module, "error")
        return

    resource_name = module.params.get("resource_name")
    if not isinstance(resource_name, str) or not resource_name.strip():
        _exit_outcome(module, "error")
        return

    if read_mode == "list" and module.params.get("allow_absent_api_version", False):
        outcome = strict_optional_namespaced_list(
            _client_without_discovery(module.params),
            api_version=module.params["api_version"],
            kind=module.params["kind"],
            resource_name=resource_name,
            namespace=module.params.get("namespace"),
            label_selectors=module.params.get("label_selectors"),
        )
        _exit_outcome(module, *outcome)
        return

    try:
        api_client = get_api_client(**module.params)
        refuse_redirects(api_client)
    except Exception:
        _exit_outcome(module, "error")
        return

    if read_mode == "discover":
        served = _discovery_serves(api_client, module.params["api_version"], resource_name)
        _exit_outcome(module, {True: "ok", False: "kind_not_served"}.get(served, "error"))
        return

    read_status, resources, revision = strict_read(
        api_client,
        read_mode=read_mode,
        api_version=module.params["api_version"],
        kind=module.params["kind"],
        resource_name=resource_name,
        namespace=module.params.get("namespace"),
        name=name,
        label_selectors=module.params.get("label_selectors") or [],
        request_timeout=module.params.get("request_timeout"),
    )
    _exit_outcome(module, read_status, resources, revision)


def main() -> None:
    module = AnsibleModule(
        argument_spec=_argument_spec(),
        supports_check_mode=True,
        required_if=[("read_mode", "get", ["name"])],
    )
    # #669: before any client exists, so a direct call or a skipped entry check cannot bypass it.
    refuse_k8s_auth_env(module)
    try:
        run_module(module)
    except SystemExit:
        raise
    except Exception:
        # Programmer/setup surprises stay within the sanitized error contract.
        _exit_outcome(module, "error")


if __name__ == "__main__":
    main()
