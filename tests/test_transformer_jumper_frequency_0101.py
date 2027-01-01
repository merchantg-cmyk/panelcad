"""Regression tests for transformer jumper parsing with frequency strings.

Frequency expressions such as "50/60 Hz", "50/60Hz", "60 Hz", "50-60 Hz", and
"50 Hz/60 Hz" must not be mistaken for voltages while adjacent voltage ratings
(including slash-separated forms like "480/240/60Hz" and "240V/60Hz") are kept.
"""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.core.checks import run_checks
from panelcad.core.transformer_jumpers import (
    _volts,
    applied_primary,
    jumper_findings,
    jumper_plan,
    jumper_primitives,
    rated_primaries,
)


def _cpt(
    supply: str | float | None,
    *,
    primary: str | None = None,
    prop_key: str = "primary_voltage",
    library_id: str = "nema.power.control_transformer",
):
    session = Session.create("cpt_freq")
    device = session.catalog.get(library_id)
    props: dict[str, object] = {}
    if supply is not None:
        props[prop_key] = supply
    if primary is not None:
        props["primary"] = primary
    comp = session.place(library_id, x=60, y=60, properties=props)
    return session, device, comp


def _links(device, comp):
    plan = jumper_plan(device, comp)
    assert plan is not None
    return plan.mode, {frozenset(pair) for pair in plan.links}


def _line_spans(device, comp) -> set[tuple[float, float]]:
    lines = [p for p in jumper_primitives(device, comp) if p.type == "line"]
    return {(min(p.y, p.y2), max(p.y, p.y2)) for p in lines}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("50/60 Hz 240 V", [240.0]),
        ("50/60Hz 240V", [240.0]),
        ("50/60 Hz 480 V", [480.0]),
        ("60Hz 480VAC", [480.0]),
        ("60hz 480vac", [480.0]),
        ("50Hz 240V", [240.0]),
        ("60 Hz 480 V", [480.0]),
        ("50-60 Hz 240 V", [240.0]),
        ("50\u201360 Hz 480 V", [480.0]),
        ("50 Hz/60 Hz 240 V", [240.0]),
        ("50Hz / 60Hz 480V", [480.0]),
        ("50/60 HZ 240 v", [240.0]),
        ("47-63 Hz 240 V", [240.0]),
        ("50/60 Hz 240", [240.0]),
        ("240V 50/60Hz", [240.0]),
        ("240V/60Hz", [240.0]),
        ("240V/50/60Hz", [240.0]),
        ("240/60Hz", [240.0]),
        ("240V60Hz", [240.0]),
        ("240V50/60Hz", [240.0]),
        ("480 V, 60 Hz", [480.0]),
        ("480 V, 50/60 Hz", [480.0]),
        ("460/60Hz", [460.0]),
        ("450/60Hz", [450.0]),
        ("50/60 Hz 480/240 V", [480.0, 240.0]),
        ("50/60Hz 480/240V", [480.0, 240.0]),
        ("480/240 V 50/60 Hz", [480.0, 240.0]),
        ("480/240/60Hz", [480.0, 240.0]),
        ("480/240/50Hz", [480.0, 240.0]),
        ("480/240/50/60Hz", [480.0, 240.0]),
        ("480/240/50-60Hz", [480.0, 240.0]),
        ("460/230/60Hz", [460.0, 230.0]),
        ("480/240 50/60 Hz", [480.0]),
        ("480/240V, 50 Hz/60 Hz", [480.0, 240.0]),
        ("50-60 Hz 240x480 V", [240.0, 480.0]),
        ("50/60 Hz 208 V", [208.0]),
    ],
)
def test_volts_strips_frequency_and_keeps_adjacent_voltages(raw: str, expected: list[float]):
    assert _volts(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "50/60 Hz",
        "50/60Hz",
        "50/60 hz",
        "60Hz",
        "60 Hz",
        "50Hz",
        "50 Hz",
        "50-60 Hz",
        "50\u201360Hz",
        "50 Hz/60 Hz",
        "50Hz/60Hz",
        "400 Hz",
        "47-63 Hz",
        "TBD",
        "",
        None,
    ],
)
def test_volts_returns_empty_for_frequency_only_and_unknown_inputs(raw: str | None):
    assert _volts(raw) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("120/240", [120.0]),
        ("240/480", [240.0]),
        ("480 x 240", [480.0]),
        ("500 VA 480 V", [500.0, 480.0]),
        ("480 V", [480.0]),
        ("240 V", [240.0]),
        ("480/240V", [480.0, 240.0]),
        ("480/240 V", [480.0, 240.0]),
        ("240x480 V", [240.0, 480.0]),
        ("240X480V", [240.0, 480.0]),
        ("480", [480.0]),
        (240, [240.0]),
        ("480 V (240 V)", [480.0]),
        ("480/240 V (120 V sec)", [480.0, 240.0]),
        ("240 V (50/60 Hz)", [240.0]),
        ("50/60 Hz 240 V (480 V)", [240.0]),
        ("50/60 Hz (240 V)", []),
    ],
)
def test_volts_preserves_standard_and_parenthesis_behavior(raw: object, expected: list[float]):
    assert _volts(raw) == expected


@pytest.mark.parametrize(
    "supply",
    [
        "50/60 Hz 240 V",
        "50/60Hz 240V",
        "240V 50/60Hz",
        "240V/60Hz",
        "50-60 Hz 240 V",
        "50 Hz/60 Hz 240 V",
        "50/60 hz 240 v",
    ],
)
def test_frequency_with_240v_selects_parallel_jumpers_and_draws_links(supply: str):
    session, device, comp = _cpt(supply)
    assert applied_primary(comp) == 240.0
    assert _links(device, comp) == ("parallel", {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})})
    prims = jumper_primitives(device, comp)
    lines = [p for p in prims if p.type == "line"]
    dots = [p for p in prims if p.type == "circle" and p.fill]
    assert len(lines) == 2 and len(dots) == 4
    assert _line_spans(device, comp) == {(12.0, 34.0), (28.0, 50.0)}
    assert jumper_findings(session.project, session.catalog) == []
    assert not [
        f
        for f in run_checks(session.project, session.catalog)
        if f.check == "transformer_jumpers_unknown"
    ]


@pytest.mark.parametrize(
    "supply",
    [
        "50/60 Hz 480 V",
        "50/60Hz 480V",
        "60Hz 480VAC",
        "480 V, 60 Hz",
        "50-60 Hz 480 V",
        "50 Hz/60 Hz 480 V",
        "60hz 480vac",
    ],
)
def test_frequency_with_480v_selects_series_jumper_and_draws_link(supply: str):
    session, device, comp = _cpt(supply)
    assert applied_primary(comp) == 480.0
    assert _links(device, comp) == ("series", {frozenset({"H2", "H3"})})
    prims = jumper_primitives(device, comp)
    lines = [p for p in prims if p.type == "line"]
    dots = [p for p in prims if p.type == "circle" and p.fill]
    assert len(lines) == 1 and len(dots) == 2
    assert _line_spans(device, comp) == {(28.0, 34.0)}
    assert jumper_findings(session.project, session.catalog) == []
    assert not [
        f
        for f in run_checks(session.project, session.catalog)
        if f.check == "transformer_jumpers_unknown"
    ]


@pytest.mark.parametrize(
    "primary_rating",
    [
        "50/60 Hz 480/240 V",
        "50/60Hz 480/240V",
        "480/240 V 50/60 Hz",
        "480/240/60Hz",
        "480/240/50/60Hz",
        "50-60 Hz 480/240 V",
        "50 Hz/60 Hz 480/240 V",
    ],
)
def test_primary_rating_with_frequency_parses_480_and_240(primary_rating: str):
    for supply, want_mode, want_links, want_spans in (
        (
            "50/60 Hz 240 V",
            "parallel",
            {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})},
            {(12.0, 34.0), (28.0, 50.0)},
        ),
        (
            "50/60 Hz 480 V",
            "series",
            {frozenset({"H2", "H3"})},
            {(28.0, 34.0)},
        ),
    ):
        session, device, comp = _cpt(supply, primary=primary_rating)
        assert rated_primaries(device, comp) == [480.0, 240.0]
        assert _links(device, comp) == (want_mode, want_links)
        assert _line_spans(device, comp) == want_spans
        assert jumper_findings(session.project, session.catalog) == []


@pytest.mark.parametrize("supply", ["50/60 Hz", "60Hz", "50Hz", "50-60 Hz", "50 Hz/60 Hz", "TBD"])
def test_frequency_only_and_tbd_remain_unknown_with_warning(supply: str):
    session, device, comp = _cpt(supply)
    assert applied_primary(comp) is None
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert "not set" in plan.reason
    assert "50 V" not in plan.reason and "60 V" not in plan.reason
    assert jumper_primitives(device, comp) == []
    findings = [
        f
        for f in run_checks(session.project, session.catalog)
        if f.check == "transformer_jumpers_unknown"
    ]
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    assert findings[0].ref == comp.id
    assert "not set" in findings[0].message


@pytest.mark.parametrize("supply", ["50/60 Hz 208 V", "60Hz 208V", "208 V, 60 Hz"])
def test_mismatched_voltage_with_frequency_reports_actual_voltage_unknown(supply: str):
    session, device, comp = _cpt(supply)
    assert applied_primary(comp) == 208.0
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert plan.reason == "208 V matches neither primary rating (480 V / 240 V)"
    assert jumper_primitives(device, comp) == []
    findings = jumper_findings(session.project, session.catalog)
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    assert "208 V matches neither primary rating (480 V / 240 V)" in findings[0].message


def test_single_primary_with_frequency_is_not_treated_as_dual_primary():
    session, device, comp = _cpt("480 V", primary="50/60 Hz 480 V")
    assert rated_primaries(device, comp) == [480.0]
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert jumper_primitives(device, comp) == []
    assert len(jumper_findings(session.project, session.catalog)) == 1


def test_supply_voltage_fallback_and_standard_inputs_unchanged():
    _s1, dev1, comp1 = _cpt("50/60 Hz 240 V", prop_key="supply_voltage")
    assert applied_primary(comp1) == 240.0
    assert _links(dev1, comp1) == ("parallel", {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})})

    _s2, dev2, comp2 = _cpt("480 V (240 V)")
    assert applied_primary(comp2) == 480.0
    assert _links(dev2, comp2) == ("series", {frozenset({"H2", "H3"})})

    _s3, dev3, comp3 = _cpt("460 V")
    assert _links(dev3, comp3) == ("series", {frozenset({"H2", "H3"})})

    _s4, dev4, comp4 = _cpt("230 V")
    assert _links(dev4, comp4) == ("parallel", {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})})

    _s5, dev5, comp5 = _cpt("50/60 Hz 230 V", library_id="iec.power.control_transformer")
    assert rated_primaries(dev5, comp5) == [400.0, 230.0]
    assert _links(dev5, comp5) == ("parallel", {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})})
