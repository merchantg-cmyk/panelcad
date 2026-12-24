"""Synthetic regression tests for DIN-rail seating and door reference exclusions."""

from __future__ import annotations

from panelcad.core.checks import run_checks
from panelcad.core.layout import clip_offset, sits_fully_on_a_rail
from panelcad.core.models import Component, Device, PanelFootprint, Project, Rail, Sheet
from panelcad.library.catalog import default_catalog


def _din_comp(ref: str, lib_id: str, x: float, y: float, w: float, h: float, scale: float = 1.0, **extra) -> Component:
    props = {
        "width_mm": w,
        "height_mm": h,
        "depth_mm": 60.0,
        "mount": "din_rail",
        "din_rail": True,
        "in_panel": True,
        "incabinet": True,
        "dim_source": "measured",
        "envelope_confirmed": True,
        "envelope_confirmed_width_mm": w,
        "envelope_confirmed_height_mm": h,
        "envelope_confirmed_depth_mm": 60.0,
        "envelope_confirmed_mount": "din_rail",
    }
    props.update(extra)
    return Component(id=ref, library_id=lib_id, x=x, y=y, scale=scale, properties=props)


def test_clip_aligned_and_centered_din_devices_pass_while_off_rail_fails():
    cat = default_catalog()
    br_dev = cat.get("iec.breakers.mcb_1p_16a")
    tm_dev = cat.get("iec.terminals.feed_through")
    scale = 0.4
    rail = Rail(id="r1", x=40.0, y=100.0, length_mm=180.0, height_mm=14.0)

    # 1. Clip-aligned breaker
    clip_y = rail.y - clip_offset(br_dev, _din_comp("Q1", br_dev.library_id, 50.0, 0.0, 18.0, 100.0, scale))
    q_clip = _din_comp("Q1", br_dev.library_id, 50.0, clip_y, 18.0, 100.0, scale)
    assert sits_fully_on_a_rail(q_clip, br_dev, [rail])

    # 2. Body-centered on rail centerline
    q_center = _din_comp("Q2", br_dev.library_id, 70.0, rail.y - (100.0 * scale) / 2.0, 18.0, 100.0, scale)
    assert sits_fully_on_a_rail(q_center, br_dev, [rail])

    # 3. Body-centered within 3.0 mm passes; 7.0 mm off-center is flagged.
    q_near = _din_comp("Q3", br_dev.library_id, 90.0, rail.y + 2.0 - (105.0 * scale) / 2.0, 35.4, 105.0, scale)
    t_near = _din_comp("X1-1", tm_dev.library_id, 120.0, rail.y + 2.0 - (47.0 * scale) / 2.0, 5.0, 47.0, scale)
    assert sits_fully_on_a_rail(q_near, br_dev, [rail])
    assert sits_fully_on_a_rail(t_near, tm_dev, [rail])

    q_band_edge = _din_comp("Q_EDGE", br_dev.library_id, 105.0, rail.y + 7.0 - (105.0 * scale) / 2.0, 12.0, 105.0, scale)
    assert not sits_fully_on_a_rail(q_band_edge, br_dev, [rail])

    # 4. Genuinely off-rail: shifted down off rail band
    q_low = _din_comp("Q_LOW", br_dev.library_id, 140.0, rail.y + 30.0, 18.0, 80.0, scale)
    assert not sits_fully_on_a_rail(q_low, br_dev, [rail])

    # 5. Genuinely off-rail: overhangs right end of rail
    q_over = _din_comp("Q_OVER", br_dev.library_id, rail.x + rail.length_mm - 2.0, rail.y - 16.0, 18.0, 80.0, scale)
    assert not sits_fully_on_a_rail(q_over, br_dev, [rail])

    # 6. Genuinely off-rail: terminal floating above rail
    t_high = _din_comp("X1-BAD", tm_dev.library_id, 150.0, rail.y - 40.0, 5.0, 47.0, scale)
    assert not sits_fully_on_a_rail(t_high, tm_dev, [rail])

    proj = Project(
        name="RailSeating",
        sheets=[
            Sheet(
                id="layout",
                title="Backplate",
                kind="panel_layout",
                rails=[rail],
                components=[q_clip, q_center, q_near, t_near, q_band_edge, q_low, q_over, t_high],
            )
        ],
    )
    flagged = {f.ref for f in run_checks(proj, cat) if f.check == "device_off_din_rail"}
    assert flagged == {"Q_EDGE", "Q_LOW", "Q_OVER", "X1-BAD"}

    # Empty rails must still flag DIN devices.
    proj_empty = proj.model_copy(deep=True)
    proj_empty.sheets[0].rails = []
    flagged_empty = {f.ref for f in run_checks(proj_empty, cat) if f.check == "device_off_din_rail"}
    assert "Q1" in flagged_empty and "Q2" in flagged_empty


def test_door_reference_footprint_excluded_from_device_off_din_rail():
    cat = default_catalog()
    cat.devices["synth.door_sw"] = Device(
        library_id="synth.door_sw",
        id="door_sw",
        name="Door Switch",
        category="protection.disconnect",
        panel=PanelFootprint(width_mm=65.0, height_mm=65.0, depth_mm=30.0, din_rail=False, in_panel=False, mount="door"),
    )
    rail = Rail(id="r1", x=40.0, y=100.0, length_mm=180.0, height_mm=14.0)
    proj = Project(
        name="DoorRef",
        sheets=[
            Sheet(
                id="layout",
                title="Backplate",
                kind="panel_layout",
                rails=[rail],
                components=[
                    _din_comp(
                        "QS1",
                        "synth.door_sw",
                        50.0,
                        20.0,
                        65.0,
                        65.0,
                        scale=0.4,
                        description="Footprint shown for reference only (mounted on door)",
                        envelope_confirmed_mount="door",
                    )
                ],
            ),
            Sheet(
                id="door",
                title="Door",
                kind="door_layout",
                components=[Component(id="QS1", library_id="synth.door_sw", x=80.0, y=80.0, scale=0.4)],
            ),
        ],
    )
    off = [f for f in run_checks(proj, cat) if f.check == "device_off_din_rail"]
    assert off == []


def test_centered_din_rail_offsets_tolerance():
    cat = default_catalog()
    br_dev = cat.get("iec.breakers.mcb_1p_16a")
    rail = Rail(id="r1", x=20.0, y=100.0, length_mm=200.0, height_mm=35.0)
    comps = []
    for idx, offset in enumerate((0.0, 2.0, 5.0, 10.0, 18.0)):
        ref = f"Q_{int(offset)}"
        comp = _din_comp(ref, br_dev.library_id, 30.0 + idx * 25.0, rail.y + offset - 40.0, 18.0, 80.0, scale=1.0)
        comps.append(comp)
        expected = offset <= 3.0
        assert sits_fully_on_a_rail(comp, br_dev, [rail]) is expected, (offset, expected)

    proj = Project(
        name="RailOffsets",
        sheets=[
            Sheet(
                id="layout",
                title="Backplate",
                kind="panel_layout",
                rails=[rail],
                components=comps,
            )
        ],
    )
    flagged = {f.ref for f in run_checks(proj, cat) if f.check == "device_off_din_rail"}
    assert flagged == {"Q_5", "Q_10", "Q_18"}
