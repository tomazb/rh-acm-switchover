# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Refuse ``K8S_AUTH_*`` connection overrides before any Kubernetes client is built (#669).

kubernetes.core fills every connection option a task does not pass from ``K8S_AUTH_<OPTION>``:
with ``K8S_AUTH_HOST`` and ``K8S_AUTH_API_KEY`` it never loads the kubeconfig, and other names
change the TLS verification, proxy, client certificate or impersonation of the kubeconfig's
connection. The collection's own clients (UID-guarded deletes, Restore mutations, spoke clients)
read only the kubeconfig, so one run could decide from one cluster and act on another. The
collection therefore refuses any ``K8S_AUTH_*`` name, whatever its value; there is no opt-out.

Only names are reported. Values hold bearer tokens, passwords and private keys and are never read.
"""

from __future__ import annotations

import os

K8S_AUTH_ENV_PREFIX = "K8S_AUTH_"


def k8s_auth_env_names(environ=None):
    """The sorted ``K8S_AUTH_*`` names set in ``environ`` (default: this process), whatever their value."""
    source = os.environ if environ is None else environ
    return sorted(name for name in source if name.startswith(K8S_AUTH_ENV_PREFIX))


def k8s_auth_env_refusal(environ=None):
    """The refusal message naming the variables, or ``None`` when none is set."""
    names = k8s_auth_env_names(environ)
    if not names:
        return None
    return (
        "Refusing before any Kubernetes request: the environment sets "
        + ", ".join(names)
        + ". kubernetes.core would take the API server and credentials from K8S_AUTH_* variables "
        "instead of the hub kubeconfig and context in acm_switchover_hubs, while the collection's "
        "UID-guarded deletes and spoke clients use the kubeconfig, so one run could read one cluster "
        "and change another. Unset every K8S_AUTH_* variable. In Ansible Automation Platform, do not "
        "attach an 'OpenShift or Kubernetes API Bearer Token' credential to these jobs; supply the hub "
        "kubeconfig files through acm_switchover_hubs as documented."
    )


def refuse_k8s_auth_env(module, environ=None):
    """Fail ``module`` with the refusal when any ``K8S_AUTH_*`` variable is set."""
    message = k8s_auth_env_refusal(environ)
    if message is not None:
        module.fail_json(msg=message, changed=False)
