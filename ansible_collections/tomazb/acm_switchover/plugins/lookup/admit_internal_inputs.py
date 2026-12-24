# SPDX-License-Identifier: MIT
"""Admission lookup: refuse reserved internal names and templated hub/checkpoint extra vars (#517, #515)."""

from __future__ import annotations

DOCUMENTATION = r"""
name: admit_internal_inputs
short_description: Refuse reserved internal names and disallowed templated extra vars
version_added: "2.0.0"
description:
  - Internal to the collection roles and playbooks. Fails when a top-level name of the extra vars
    is reserved for the collection's own control state, which is every name starting with C(_acm_),
    C(_argocd_) or C(_checkpoint_) and the collection's listed internal names (#517).
  - Also fails when C(acm_switchover_hubs) or C(acm_switchover_execution.checkpoint.enabled)
    (including templated C(acm_switchover_execution) or C(checkpoint) mappings) is supplied as a
    template via extra vars (#515), without evaluating Jinja or printing supplied values.
  - Written first in a protected condition or loop source, so that it runs before the protected
    value is read, for an empty loop as well.
author:
  - ACM Switchover Contributors (@tomazb)
"""

EXAMPLES = r"""
- name: Use a value the role discovered itself
  ansible.builtin.debug:
    var: _acm_discovered_value
  when:
    - lookup('tomazb.acm_switchover.admit_internal_inputs')
    - _acm_discovered_value is defined
"""

RETURN = r"""
_raw:
  description: V(true) when no reserved name was supplied. The lookup fails otherwise.
  type: list
  elements: bool
"""

from ansible.errors import AnsibleError
from ansible.plugins.lookup import LookupBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import admission_refusal


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        refusal = admission_refusal(self._loader)
        if refusal is not None:
            raise AnsibleError(str(refusal))
        return [True]
