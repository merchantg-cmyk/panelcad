"""Regression tests for dual-primary transformer applied-voltage jumper selection.

Covers apparent-power exclusion (VA, kVA, MVA) on applied primary fields
(primary_voltage and supply_voltage), refusal to guess on power-only or
conflicting supplies, no fall-through from an explicit power-only or ambiguous
primary_voltage to supply_voltage, fall-through from blank or non-voltage /
non-power primary_voltage placeholders to supply_voltage, repeated/equivalent
nominal voltages, rated dual primaries (including primary ratings containing
250 VA), numeric/bare voltages, frequency and parenthetical forms, NEMA and IEC
transformers, rendered jumper primitives, run_checks warnings, and save/reopen
round-trip.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.checks import run_checks
from panelcad.core.transformer_jumpers import (
    _volts,
    applied_primary,
    jumper_plan,
    jumper_primitives,
    rated_primaries,
)
from panelcad.render.painter import Painter, draw_device

_SERIES_LINKS = {frozenset({"H2", "H3"})}
_PARALLEL_LINKS = {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})}
_NEMA_SERIES_SPANS = {(28.0, 34.0)}
_NEMA_PARALLEL_SPANS = {(12.0, 34.0), (28.0, 50.0)}
_IEC_SERIES_SPANS = {(28.0, 34.0)}
_IEC_PARALLEL_SPANS = {(12.0, 34.0), (28.0, 46.0)}


class _RecordingPainter(Painter):
    def __init__(self) -> None:
        self.lines: list[tuple[float, float, float, float]] = []
        self.circles: list[tuple[float, float, float]] = []

    def set_stroke(self, color: str, width: float) -> None:
        pass

    def set_fill(self, color: str | None) -> None:
        pass

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        pass

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.lines.append((x1, y1, x2, y2))

    def circle(self, x: float, y: float, r: float) -> None:
        self.circles.append((x, y, r))

    def polyline(self, points: list[tuple[float, float]]) -> None:
        pass

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        align: str = "middle",
        rotate: float = 0,
        *,
        bold: bool = False,
    ) -> None:
        pass


def _cpt(
    supply: object = None,
    *,
    primary: str | None = None,
    prop_key: str = "primary_voltage",
    extra_props: dict[str, object] | None = None,
    library_id: str = "nema.power.control_transformer",
):
    session = Session.create("cpt_applied")
    device = session.catalog.get(library_id)
    props: dict[str, object] = {}
    if supply is not None:
        props[prop_key] = supply
    if primary is not None:
        props["primary"] = primary
    if extra_props:
        props.update(extra_props)
    comp = session.place(library_id, x=60, y=60, properties=props)
    return session, device, comp


def _links(device, comp):
    plan = jumper_plan(device, comp)
    assert plan is not None
    return plan.mode, {frozenset(pair) for pair in plan.links}


def _line_spans(device, comp) -> set[tuple[float, float]]:
    lines = [p for p in jumper_primitives(device, comp) if p.type == "line"]
    return {(min(p.y, p.y2), max(p.y, p.y2)) for p in lines}


def _unknown_findings(session: Session):
    return [
        f
        for f in run_checks(session.project, session.catalog)
        if f.check == "transformer_jumpers_unknown"
    ]


def test_volts_helper_behavior_is_unchanged() -> None:
    assert _volts("500 VA 480 V") == [500.0, 480.0]
    assert _volts("250 VA, 480 V") == [250.0, 480.0]
    assert _volts("480/240 V") == [480.0, 240.0]


@pytest.mark.parametrize("prop_key", ["primary_voltage", "supply_voltage"])
@pytest.mark.parametrize(
    ("supply", "want_volts", "want_mode", "want_links", "want_spans"),
    [
        ("250 VA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("500 VA, 240 V", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("480 V, 250 VA", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("240 V, 500 VA", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("250VA, 480V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("500va 240v", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("480V/250VA", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("250VA/480V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("0.5 kVA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("1.5 kVA, 240 V", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("250 kVA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("1/2 kVA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("1-1/2 kVA, 240 V", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("1\u00bd kVA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("1,500 VA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("0.25 MVA, 480 V", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("250 MVA, 240 V", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("250 VA, 480", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("480, 250 VA", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("250 VA, 460 V", 460.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("500 VA, 230 V", 230.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("480 VAC", 480.0, "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("240VAC", 240.0, "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
    ],
)
def test_apparent_power_excluded_before_and_after_voltage(
    prop_key: str,
    supply: str,
    want_volts: float,
    want_mode: str,
    want_links: set[frozenset[str]],
    want_spans: set[tuple[float, float]],
) -> None:
    session, device, comp = _cpt(supply, prop_key=prop_key)
    assert applied_primary(comp) == want_volts
    assert _links(device, comp) == (want_mode, want_links)
    assert _line_spans(device, comp) == want_spans
    assert _unknown_findings(session) == []


@pytest.mark.parametrize("prop_key", ["primary_voltage", "supply_voltage"])
@pytest.mark.parametrize(
    "supply",
    [
        "250 VA",
        "500 VA",
        "250VA",
        "250 kVA",
        "1.5 kVA",
        "1/2 kVA",
        "1,500 VA",
        "0.5 MVA",
        "250/500 VA",
        "250 VA, 50/60 Hz",
    ],
)
def test_power_only_applied_input_is_unknown_with_warning(prop_key: str, supply: str) -> None:
    session, device, comp = _cpt(supply, prop_key=prop_key)
    assert applied_primary(comp) is None
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert "apparent power" in plan.reason.lower()
    assert supply in plan.reason
    assert jumper_primitives(device, comp) == []

    findings = _unknown_findings(session)
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    assert findings[0].ref == comp.id
    assert supply in findings[0].message


@pytest.mark.parametrize("prop_key", ["primary_voltage", "supply_voltage"])
@pytest.mark.parametrize(
    "supply",
    [
        "240 V or 480 V",
        "480 V or 240 V",
        "480/240 V",
        "240/480 V",
        "480/240",
        "240 or 480 V",
        "480 V or 240",
        "480 V / 240 V",
        "240x480 V",
        "480/208 V",
        "208 V or 480 V",
        "240 V or 208 V",
        "208/120 V",
        "250 VA, 480/240 V",
        "500 VA, 240 V or 480 V",
        "480/240/250VA",
        "480/240 V, 50/60 Hz",
    ],
)
def test_conflicting_applied_supplies_refuse_to_guess_and_warn(prop_key: str, supply: str) -> None:
    session, device, comp = _cpt(supply, prop_key=prop_key)
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert supply in plan.reason
    assert "conflicting" in plan.reason.lower()
    assert jumper_primitives(device, comp) == []

    findings = _unknown_findings(session)
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    assert findings[0].ref == comp.id
    assert supply in findings[0].message


@pytest.mark.parametrize(
    ("primary_val", "supply_val"),
    [
        ("250 VA", "480 V"),
        ("500 VA", "240 V"),
        ("1.5 kVA", "480 V"),
        ("250 VA, 50/60 Hz", "480 V"),
        ("480/240 V", "480 V"),
        ("240 V or 480 V", "480 V"),
        ("480 V or 240 V", "240 V"),
        ("480 V or 208 V", "480 V"),
    ],
)
def test_explicit_power_only_or_ambiguous_primary_voltage_does_not_fall_through(
    primary_val: str,
    supply_val: str,
) -> None:
    session, device, comp = _cpt(
        primary_val,
        primary="480/240 V",
        prop_key="primary_voltage",
        extra_props={"supply_voltage": supply_val},
    )
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == "unknown"
    assert plan.links == ()
    assert jumper_primitives(device, comp) == []
    findings = _unknown_findings(session)
    assert len(findings) == 1
    assert findings[0].severity == "warning"
    assert findings[0].ref == comp.id
    if primary_val in {"250 VA", "500 VA", "1.5 kVA", "250 VA, 50/60 Hz"}:
        assert applied_primary(comp) is None
    assert primary_val in plan.reason


@pytest.mark.parametrize("placeholder", ["TBD", "50/60 Hz", "?", "unknown"])
def test_non_voltage_non_power_primary_voltage_falls_back_to_supply_voltage(
    placeholder: str,
) -> None:
    session, device, comp = _cpt(
        placeholder,
        primary="480/240 V",
        prop_key="primary_voltage",
        extra_props={"supply_voltage": "480 V"},
    )
    assert applied_primary(comp) == 480.0
    assert _links(device, comp) == ("series", _SERIES_LINKS)
    assert _line_spans(device, comp) == _NEMA_SERIES_SPANS
    assert _unknown_findings(session) == []


@pytest.mark.parametrize("blank_primary", [None, "", "   "])
def test_blank_primary_voltage_still_falls_back_to_supply_voltage(blank_primary: str | None) -> None:
    extra: dict[str, object] = {"supply_voltage": "250 VA, 480 V"}
    if blank_primary is not None:
        extra["primary_voltage"] = blank_primary
    session, device, comp = _cpt(None, extra_props=extra)
    assert applied_primary(comp) == 480.0
    assert _links(device, comp) == ("series", _SERIES_LINKS)
    assert _line_spans(device, comp) == _NEMA_SERIES_SPANS
    assert _unknown_findings(session) == []


@pytest.mark.parametrize("prop_key", ["primary_voltage", "supply_voltage"])
@pytest.mark.parametrize(
    ("supply", "want_mode", "want_links", "want_spans"),
    [
        ("480/480 V", "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("240/240 V", "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("480/460 V", "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("240/230 V", "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
        ("460 V or 480 V", "series", _SERIES_LINKS, _NEMA_SERIES_SPANS),
        ("230 V or 240 V", "parallel", _PARALLEL_LINKS, _NEMA_PARALLEL_SPANS),
    ],
)
def test_repeated_and_equivalent_nominal_voltages_keep_mode(
    prop_key: str,
    supply: str,
    want_mode: str,
    want_links: set[frozenset[str]],
    want_spans: set[tuple[float, float]],
) -> None:
    session, device, comp = _cpt(supply, prop_key=prop_key)
    assert _links(device, comp) == (want_mode, want_links)
    assert _line_spans(device, comp) == want_spans
    assert _unknown_findings(session) == []


@pytest.mark.parametrize(
    ("primary_rating", "expected_rated"),
    [
        ("480/240 V", [480.0, 240.0]),
        ("480/240 V, 50/60 Hz", [480.0, 240.0]),
        ("250 VA, 480/240 V", [480.0, 250.0, 240.0]),
        ("480/240 V, 250 VA", [480.0, 250.0, 240.0]),
    ],
)
def test_rated_dual_primaries_including_250_va_in_primary_rating(
    primary_rating: str,
    expected_rated: list[float],
) -> None:
    s_hi, dev_hi, comp_hi = _cpt("480 V", primary=primary_rating)
    assert rated_primaries(dev_hi, comp_hi) == expected_rated
    assert _links(dev_hi, comp_hi) == ("series", _SERIES_LINKS)
    assert _line_spans(dev_hi, comp_hi) == _NEMA_SERIES_SPANS
    assert _unknown_findings(s_hi) == []

    s_lo, dev_lo, comp_lo = _cpt("500 VA, 240 V", primary=primary_rating)
    assert rated_primaries(dev_lo, comp_lo) == expected_rated
    assert _links(dev_lo, comp_lo) == ("parallel", _PARALLEL_LINKS)
    assert _line_spans(dev_lo, comp_lo) == _NEMA_PARALLEL_SPANS
    assert _unknown_findings(s_lo) == []

    s_va, dev_va, comp_va = _cpt("250 VA", primary=primary_rating)
    plan_va = jumper_plan(dev_va, comp_va)
    assert plan_va is not None and plan_va.mode == "unknown"
    assert jumper_primitives(dev_va, comp_va) == []
    assert len(_unknown_findings(s_va)) == 1


@pytest.mark.parametrize("prop_key", ["primary_voltage", "supply_voltage"])
@pytest.mark.parametrize(
    ("supply", "want_volts", "want_mode", "want_links"),
    [
        (480, 480.0, "series", _SERIES_LINKS),
        (480.0, 480.0, "series", _SERIES_LINKS),
        (240, 240.0, "parallel", _PARALLEL_LINKS),
        (460, 460.0, "series", _SERIES_LINKS),
        (230, 230.0, "parallel", _PARALLEL_LINKS),
        ("480", 480.0, "series", _SERIES_LINKS),
        ("240", 240.0, "parallel", _PARALLEL_LINKS),
        ("460 V", 460.0, "series", _SERIES_LINKS),
        ("230 V", 230.0, "parallel", _PARALLEL_LINKS),
    ],
)
def test_numeric_bare_and_tolerance_voltages(
    prop_key: str,
    supply: object,
    want_volts: float,
    want_mode: str,
    want_links: set[frozenset[str]],
) -> None:
    session, device, comp = _cpt(supply, prop_key=prop_key)
    assert applied_primary(comp) == want_volts
    assert _links(device, comp) == (want_mode, want_links)
    assert _unknown_findings(session) == []


@pytest.mark.parametrize(
    ("supply", "want_mode"),
    [
        ("50/60 Hz 250 VA, 480 V", "series"),
        ("250 VA, 480 V, 60 Hz", "series"),
        ("500 VA, 240 V 50/60 Hz", "parallel"),
        ("480 V, 60 Hz, 250 VA", "series"),
        ("60 Hz 480 VAC", "series"),
        ("50/60 Hz 240 V", "parallel"),
        ("480 V (240 V)", "series"),
        ("250 VA, 480 V (240 V)", "series"),
        ("480 V (250 VA)", "series"),
        ("250 VA (480 V)", "unknown"),
        ("480/240 V (120 V sec)", "unknown"),
        ("50/60 Hz (240 V)", "unknown"),
    ],
)
def test_frequency_and_parenthetical_combinations(supply: str, want_mode: str) -> None:
    session, device, comp = _cpt(supply)
    plan = jumper_plan(device, comp)
    assert plan is not None
    assert plan.mode == want_mode
    if want_mode == "unknown":
        assert plan.links == ()
        assert jumper_primitives(device, comp) == []
        assert len(_unknown_findings(session)) == 1
    else:
        assert plan.links
        assert _unknown_findings(session) == []


def test_iec_dual_primary_transformer_apparent_power_and_conflicts() -> None:
    for prop_key in ("primary_voltage", "supply_voltage"):
        s1, d1, c1 = _cpt("240 VA, 400 V", prop_key=prop_key, library_id="iec.power.control_transformer")
        assert rated_primaries(d1, c1) == [400.0, 230.0]
        assert applied_primary(c1) == 400.0
        assert _links(d1, c1) == ("series", _SERIES_LINKS)
        assert _line_spans(d1, c1) == _IEC_SERIES_SPANS
        assert _unknown_findings(s1) == []

        s2, d2, c2 = _cpt("400 VA, 230 V", prop_key=prop_key, library_id="iec.power.control_transformer")
        assert applied_primary(c2) == 230.0
        assert _links(d2, c2) == ("parallel", _PARALLEL_LINKS)
        assert _line_spans(d2, c2) == _IEC_PARALLEL_SPANS
        assert _unknown_findings(s2) == []

        s3, d3, c3 = _cpt("400/400 V", prop_key=prop_key, library_id="iec.power.control_transformer")
        assert _links(d3, c3) == ("series", _SERIES_LINKS)
        assert _unknown_findings(s3) == []

        s4, d4, c4 = _cpt("380 V", prop_key=prop_key, library_id="iec.power.control_transformer")
        assert _links(d4, c4) == ("series", _SERIES_LINKS)
        assert _unknown_findings(s4) == []

        s5, d5, c5 = _cpt("240 VA", prop_key=prop_key, library_id="iec.power.control_transformer")
        p5 = jumper_plan(d5, c5)
        assert p5 is not None and p5.mode == "unknown" and p5.links == ()
        assert jumper_primitives(d5, c5) == []
        assert len(_unknown_findings(s5)) == 1

        for conflict in ("400/230 V", "230 V or 400 V", "400 V or 230 V"):
            sc, dc, cc = _cpt(conflict, prop_key=prop_key, library_id="iec.power.control_transformer")
            pc = jumper_plan(dc, cc)
            assert pc is not None and pc.mode == "unknown" and pc.links == ()
            assert conflict in pc.reason
            assert jumper_primitives(dc, cc) == []
            assert len(_unknown_findings(sc)) == 1


def test_rendered_primitives_match_jumper_state() -> None:
    for library_id, series_supply, parallel_supply, unknown_supply in (
        ("nema.power.control_transformer", "250 VA, 480 V", "500 VA, 240 V", "480/240 V"),
        ("iec.power.control_transformer", "240 VA, 400 V", "400 VA, 230 V", "250 VA"),
    ):
        _s_unk, dev, comp_unk = _cpt(unknown_supply, library_id=library_id)
        _s_ser, _d2, comp_ser = _cpt(series_supply, library_id=library_id)
        _s_par, _d3, comp_par = _cpt(parallel_supply, library_id=library_id)

        p_unk = _RecordingPainter()
        p_ser = _RecordingPainter()
        p_par = _RecordingPainter()
        draw_device(p_unk, dev, comp_unk)
        draw_device(p_ser, dev, comp_ser)
        draw_device(p_par, dev, comp_par)

        # Series adds 1 vertical jumper line + 2 filled dots; parallel adds 2 lines + 4 dots.
        assert len(p_ser.lines) - len(p_unk.lines) == 1
        assert len(p_ser.circles) - len(p_unk.circles) == 2
        assert len(p_par.lines) - len(p_unk.lines) == 2
        assert len(p_par.circles) - len(p_unk.circles) == 4


def test_save_and_reopen_preserves_jumper_plans_primitives_and_warnings(tmp_path: Path) -> None:
    session = Session.create("cpt_roundtrip")
    c_series = session.place(
        "nema.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"primary": "480/240 V", "primary_voltage": "250 VA, 480 V"},
    )
    c_parallel = session.place(
        "nema.power.control_transformer",
        ref="T2",
        x=120,
        y=40,
        properties={"primary": "480/240 V", "supply_voltage": "500 VA, 240 V"},
    )
    c_power_only = session.place(
        "nema.power.control_transformer",
        ref="T3",
        x=200,
        y=40,
        properties={"primary": "480/240 V", "primary_voltage": "250 VA", "supply_voltage": "480 V"},
    )
    c_conflict = session.place(
        "iec.power.control_transformer",
        ref="T4",
        x=280,
        y=40,
        properties={"primary_voltage": "400/230 V"},
    )

    save_path = tmp_path / "transformer_jumpers.pcad.yaml"
    session.save(save_path)
    reopened = Session.open(save_path)
    sheet = reopened.project.sheets[0]

    for comp_id, want_mode, want_prim_count in (
        (c_series.id, "series", 3),
        (c_parallel.id, "parallel", 6),
        (c_power_only.id, "unknown", 0),
        (c_conflict.id, "unknown", 0),
    ):
        comp = sheet.component(comp_id)
        dev = reopened.catalog.get(comp.library_id)
        plan = jumper_plan(dev, comp)
        assert plan is not None
        assert plan.mode == want_mode
        assert len(jumper_primitives(dev, comp)) == want_prim_count

    findings = _unknown_findings(reopened)
    assert {f.ref for f in findings} == {c_power_only.id, c_conflict.id}
    assert all(f.severity == "warning" for f in findings)
