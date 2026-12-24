"""Reader for ``tests/fixtures/preflight_result_ids.json``, the declared preflight result IDs (#606).

It takes nothing from product code, so tests can hold the product to it.
"""

import json
from itertools import product
from pathlib import Path

FIXTURE = json.loads((Path(__file__).parent / "fixtures/preflight_result_ids.json").read_text(encoding="utf-8"))
HUBS = ("primary", "secondary")


def expand(template, namespaces=tuple(FIXTURE["namespaces"])):
    """Every concrete value of a name or ID template."""
    return {
        template.replace("{hub}", hub).replace("{namespace}", namespace) for hub, namespace in product(HUBS, namespaces)
    }


def expand_all(templates, namespaces=tuple(FIXTURE["namespaces"])):
    return set().union(*(expand(template, namespaces) for template in templates))


def python_result_ids():
    """Display name -> declared ID of every Python check."""
    pairs = [(entry["check"], entry["id"]) for entry in FIXTURE["shared"] + FIXTURE["python_only"]]
    pairs += [(entry["check"], entry["python"]) for entry in FIXTURE["different"]]
    # Expanding both templates together keeps each name with its own ID.
    return dict(joined.split("\n") for check, result_id in pairs for joined in expand(f"{check}\n{result_id}"))


def collection_result_ids():
    """Every ID a collection preflight report can hold."""
    templates = [entry["id"] for entry in FIXTURE["shared"]] + FIXTURE["collection_only"]
    templates += [template for entry in FIXTURE["different"] for template in entry["collection"]]
    return expand_all(templates)


def shared_result_ids():
    """Every concrete result ID shared by both form factors (#606)."""
    return expand_all(entry["id"] for entry in FIXTURE["shared"])
