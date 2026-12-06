"""Smoke coverage for the property-test scaffolding."""

import os

from hypothesis import settings

PROFILE_MAX_EXAMPLES = {
    "dev": 50,
    "ci": 100,
    "deep": 1000,
}


def test_hypothesis_profile_loaded() -> None:
    """Verify the selected Hypothesis profile is active."""
    profile = os.environ.get("HYPOTHESIS_PROFILE", "dev")
    assert settings.default.max_examples == PROFILE_MAX_EXAMPLES[profile]
