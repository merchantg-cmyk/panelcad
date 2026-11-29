"""Shared Hypothesis configuration for deterministic, bounded property tests."""

from __future__ import annotations

from hypothesis import HealthCheck, settings

settings.register_profile(
    "panelcad_ci",
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=25,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.function_scoped_fixture,
    ],
)
settings.load_profile("panelcad_ci")
