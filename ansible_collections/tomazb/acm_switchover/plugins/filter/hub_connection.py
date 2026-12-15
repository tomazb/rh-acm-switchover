"""Hub connection filter for the ACM switchover collection."""

from __future__ import annotations

from collections.abc import Mapping

from ansible.errors import AnsibleFilterError

_FIELDS = ("kubeconfig", "context")


def _text(value):
    """Return value as text when it is a string or a vaulted string; otherwise None."""
    if isinstance(value, str):
        return value
    # ansible-core 2.16 hands a vaulted inventory value to a filter undecrypted, as an object
    # that is not a str; later cores pass the decrypted str.
    if getattr(value, "__ENCRYPTED__", False):
        return str(value)
    return None


def acm_hub_connection(hubs, hub, field):
    """Return acm_switchover_hubs[hub][field] when it is a non-empty string; refuse otherwise.

    An omitted, null, empty or whitespace-only context makes kubernetes.core and kubectl use
    the kubeconfig's current-context, and an omitted or empty kubeconfig makes them use the
    default kubeconfig discovery: either can send the call to a cluster the operator never
    named. The error names the field and never its value.
    """
    if field not in _FIELDS:
        raise AnsibleFilterError(f"acm_hub_connection field must be one of {', '.join(_FIELDS)}")
    entry = hubs.get(hub) if isinstance(hubs, Mapping) else None
    value = _text(entry.get(field)) if isinstance(entry, Mapping) else None
    if value is None or not value.strip():
        raise AnsibleFilterError(
            f"acm_switchover_hubs.{hub}.{field} must be a non-empty string. Refusing to fall back to "
            "the kubeconfig's current-context or to the default kubeconfig discovery."
        )
    return value


class FilterModule(object):
    def filters(self):
        return {"acm_hub_connection": acm_hub_connection}
