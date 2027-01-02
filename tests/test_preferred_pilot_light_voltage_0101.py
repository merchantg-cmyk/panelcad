"""Regression tests for pilot-light control-voltage filtering in preferred parts."""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.io.bom import grouped_rows
from panelcad.library.parts import CatalogPart
from panelcad.library.preferred import apply_preferred_parts

_BUILTIN_24V_PILOTS = {"GCX1232-24L", "800FD-P3N3R"}


def _by_role(result: dict) -> dict[str, dict]:
    return {str(row["role"]): row for row in result.get("preferred") or []}


def _components_by_id(session: Session, ref: str) -> list:
    found = []
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if comp.id == ref:
                found.append(comp)
    return found


def _bom_catalogs(session: Session) -> set[str]:
    rows = grouped_rows(session.project, session.catalog)
    out: set[str] = set()
    for row in rows:
        for field in ("catalog", "part_number"):
            val = str(row.get(field) or "").strip()
            if val:
                out.add(val)
    return out


def _custom_light(
    *,
    manufacturer: str,
    catalog: str,
    coil_voltage: str = "",
    description: str = "",
    library_id: str = "iec.operators.pilot_light",
    width_mm: float | None = None,
    height_mm: float | None = None,
    depth_mm: float | None = None,
) -> CatalogPart:
    return CatalogPart(
        manufacturer=manufacturer,
        catalog=catalog,
        library_id=library_id,
        category="operator.light",
        description=description,
        verified="partial",
        source="https://example.com/pilot-light",
        coil_voltage=coil_voltage,
        width_mm=width_mm,
        height_mm=height_mm,
        depth_mm=depth_mm,
    )


def _add_part(session: Session, part: CatalogPart) -> None:
    session.parts.parts[part.key()] = part


def _assert_pilot_state(
    session: Session,
    result: dict,
    *,
    roles: tuple[str, ...],
    manufacturer: str,
    expected_catalog: str,
    expected_manufacturer: str | None = None,
) -> None:
    picked = _by_role(result)
    bom = _bom_catalogs(session)
    for role in roles:
        assert role in picked, (role, picked)
        row = picked[role]
        comps = _components_by_id(session, row["id"])
        assert comps, row["id"]
        if expected_catalog:
            want_mfr = expected_manufacturer or manufacturer
            assert row["catalog"] == expected_catalog
            assert row["manufacturer"] == want_mfr
            for comp in comps:
                assert comp.properties.get("catalog") == expected_catalog
                assert comp.properties.get("manufacturer") == want_mfr
            assert expected_catalog in bom
        else:
            assert row["catalog"] == ""
            assert row["reason"] == f"no {manufacturer} operator.light matches this circuit"
            for comp in comps:
                assert not str(comp.properties.get("catalog") or "").strip()
                assert not str(comp.properties.get("part_number") or "").strip()
                assert not str(comp.properties.get("manufacturer") or "").strip()
            assert _BUILTIN_24V_PILOTS.isdisjoint(bom)


@pytest.mark.parametrize("standard", ["NEMA/ANSI", "IEC"])
@pytest.mark.parametrize(
    ("manufacturer", "expected_24v"),
    [
        ("Allen-Bradley", "800FD-P3N3R"),
        ("AutomationDirect", "GCX1232-24L"),
    ],
)
@pytest.mark.parametrize("control_voltage", [None, 24, 120, 230])
def test_reversing_pilot_lights_match_control_voltage_and_bom(
    standard: str,
    manufacturer: str,
    expected_24v: str,
    control_voltage: float | None,
) -> None:
    session = Session.create("Reversing Pilot Voltage")
    result = session.insert_circuit(
        kind="reversing",
        manufacturer=manufacturer,
        control="local",
        fla=4.8,
        voltage=400 if standard == "IEC" else 480,
        control_voltage=control_voltage,
        pilot_lights=True,
        standard=standard,
    )
    expected = expected_24v if control_voltage in (None, 24) else ""
    _assert_pilot_state(
        session,
        result,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer=manufacturer,
        expected_catalog=expected,
    )


@pytest.mark.parametrize(
    ("kind", "roles"),
    [
        ("star_delta", ("pilot_run",)),
        ("soft_starter", ("pilot_run", "pilot_fault")),
        ("plc_motor", ("pilot_run",)),
    ],
)
@pytest.mark.parametrize("standard", ["NEMA/ANSI", "IEC"])
@pytest.mark.parametrize(
    ("manufacturer", "expected_24v"),
    [
        ("Allen-Bradley", "800FD-P3N3R"),
        ("AutomationDirect", "GCX1232-24L"),
    ],
)
@pytest.mark.parametrize("control_voltage", [None, 24, 120, 230])
def test_other_pilot_light_circuits_respect_control_voltage(
    kind: str,
    roles: tuple[str, ...],
    standard: str,
    manufacturer: str,
    expected_24v: str,
    control_voltage: float | None,
) -> None:
    session = Session.create(f"Pilot Voltage {kind}")
    result = session.insert_circuit(
        kind=kind,
        manufacturer=manufacturer,
        control="local",
        fla=4.8,
        voltage=400 if standard == "IEC" else 480,
        control_voltage=control_voltage,
        pilot_lights=True,
        standard=standard,
    )
    expected = expected_24v if control_voltage in (None, 24) else ""
    _assert_pilot_state(
        session,
        result,
        roles=roles,
        manufacturer=manufacturer,
        expected_catalog=expected,
    )


@pytest.mark.parametrize("coil_text", ["120 VAC", "120V"])
def test_custom_120v_coil_voltage_light_assigned_on_120v_only(coil_text: str) -> None:
    part = _custom_light(
        manufacturer="AutomationDirect",
        catalog="PL-CUSTOM-120",
        coil_voltage=coil_text,
        description="22 mm green LED pilot light",
    )

    s120 = Session.create("Custom 120V")
    _add_part(s120, part)
    r120 = s120.insert_circuit(
        kind="reversing",
        manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s120,
        r120,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="AutomationDirect",
        expected_catalog="PL-CUSTOM-120",
    )
    assert "GCX1232-24L" not in _bom_catalogs(s120)

    s24 = Session.create("Custom 24V")
    _add_part(s24, part)
    r24 = s24.insert_circuit(
        kind="reversing",
        manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=24,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s24,
        r24,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="AutomationDirect",
        expected_catalog="GCX1232-24L",
    )

    s230 = Session.create("Custom 230V")
    _add_part(s230, part)
    r230 = s230.insert_circuit(
        kind="reversing",
        manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=400,
        control_voltage=230,
        pilot_lights=True,
        standard="IEC",
    )
    _assert_pilot_state(
        s230,
        r230,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="AutomationDirect",
        expected_catalog="",
    )


def test_custom_light_voltage_only_in_description_and_ignores_non_voltage_numbers() -> None:
    desc_120 = _custom_light(
        manufacturer="Allen-Bradley",
        catalog="PL-DESC-120",
        coil_voltage="",
        description="22 mm metal LED pilot light, IP65, model M230-24L, green, 120 VAC",
    )

    s120 = Session.create("Desc 120V")
    _add_part(s120, desc_120)
    r120 = s120.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s120,
        r120,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="Allen-Bradley",
        expected_catalog="PL-DESC-120",
    )

    s230 = Session.create("Desc 230V")
    _add_part(s230, desc_120)
    r230 = s230.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        control="local",
        fla=4.8,
        voltage=400,
        control_voltage=230,
        pilot_lights=True,
        standard="IEC",
    )
    _assert_pilot_state(
        s230,
        r230,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="Allen-Bradley",
        expected_catalog="",
    )

    # A 24 V light whose description contains model/size/IP numbers like 120 or 230
    # must not match 120 V or 230 V.
    tricky_24 = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-TRICKY-24",
        coil_voltage="",
        description="Series 120, 22 mm, IP65, model 230A, 24 VAC/VDC, green LED",
    )
    for cv, expected in ((24, "PL-TRICKY-24"), (120, ""), (230, "")):
        session = Session.create(f"Tricky {cv}")
        _add_part(session, tricky_24)
        res = session.insert_circuit(
            kind="reversing",
            manufacturer="LS Electric",
            secondary_manufacturer="none",
            control="local",
            fla=4.8,
            voltage=480,
            control_voltage=cv,
            pilot_lights=True,
        )
        _assert_pilot_state(
            session,
            res,
            roles=("pilot_fwd", "pilot_rev"),
            manufacturer="LS Electric",
            expected_catalog=expected,
        )


@pytest.mark.parametrize(
    ("coil_voltage", "description"),
    [
        ("110/120 VAC", "22 mm LED indicator"),
        ("", "22 mm LED indicator, 110/120 VAC, IP65"),
    ],
)
def test_slash_voltage_110_120_matches_exact_values_only(
    coil_voltage: str,
    description: str,
) -> None:
    part = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-SLASH-110-120",
        coil_voltage=coil_voltage,
        description=description,
    )
    for cv, expected in (
        (120, "PL-SLASH-110-120"),
        (110, "PL-SLASH-110-120"),
        (115, ""),
        (24, ""),
        (230, ""),
    ):
        session = Session.create(f"Slash {cv}")
        _add_part(session, part)
        res = session.insert_circuit(
            kind="reversing",
            manufacturer="LS Electric",
            secondary_manufacturer="none",
            control="local",
            fla=4.8,
            voltage=480,
            control_voltage=cv,
            pilot_lights=True,
        )
        _assert_pilot_state(
            session,
            res,
            roles=("pilot_fwd", "pilot_rev"),
            manufacturer="LS Electric",
            expected_catalog=expected,
        )


@pytest.mark.parametrize(
    ("coil_voltage", "description"),
    [
        ("100-130 VAC", "22 mm LED indicator"),
        ("", "22 mm LED indicator, 100-130 VAC, IP65"),
        ("100-120 VAC", "22 mm LED indicator"),
    ],
)
def test_range_100_130_assigned_at_120v_only(coil_voltage: str, description: str) -> None:
    part = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-RANGE-100-130",
        coil_voltage=coil_voltage,
        description=description,
    )
    for cv, expected in ((120, "PL-RANGE-100-130"), (24, ""), (230, "")):
        session = Session.create(f"Range {cv}")
        _add_part(session, part)
        res = session.insert_circuit(
            kind="reversing",
            manufacturer="LS Electric",
            secondary_manufacturer="none",
            control="local",
            fla=4.8,
            voltage=480,
            control_voltage=cv,
            pilot_lights=True,
        )
        _assert_pilot_state(
            session,
            res,
            roles=("pilot_fwd", "pilot_rev"),
            manufacturer="LS Electric",
            expected_catalog=expected,
        )


def test_range_12_24_vdc_assigned_at_24v_and_not_120v() -> None:
    part = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-RANGE-12-24",
        coil_voltage="12-24 VDC",
        description="22 mm LED indicator, green",
    )
    s24 = Session.create("Range 24V")
    _add_part(s24, part)
    r24 = s24.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=24,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s24,
        r24,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="PL-RANGE-12-24",
    )

    s120 = Session.create("Range 120V")
    _add_part(s120, part)
    r120 = s120.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s120,
        r120,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="",
    )


def test_no_published_voltage_skipped_when_control_voltage_specified() -> None:
    no_volt = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-000-NOVOLT",
        coil_voltage="",
        description="22 mm LED pilot light, green, IP65",
        width_mm=22.0,
        height_mm=22.0,
    )

    s_only = Session.create("No Voltage Only")
    _add_part(s_only, no_volt)
    r_only = s_only.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_only,
        r_only,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="",
    )

    # Even when the no-voltage light has a footprint and sorts first, a compatible
    # 120 V candidate must be selected instead.
    compat = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-ZZZ-120",
        coil_voltage="120 VAC",
        description="22 mm LED pilot light, green",
    )
    s_both = Session.create("No Voltage Plus Compatible")
    _add_part(s_both, no_volt)
    _add_part(s_both, compat)
    r_both = s_both.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_both,
        r_both,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="PL-ZZZ-120",
    )


@pytest.mark.parametrize(
    ("coil_voltage", "description"),
    [
        ("TBD", "22 mm LED pilot light, 120 VAC"),
        ("universal", "22 mm LED pilot light"),
        ("130-100 VAC", "inverted range"),
        ("120", "bare number without volt unit"),
        ("120 VA", "apparent power is not voltage"),
        ("", "22 mm LED pilot light, 120, IP65"),
        ("", "22 mm LED pilot light, 120 VA, IP65"),
        ("", "22 mm LED pilot light, 130-100 VAC, IP65"),
    ],
)
def test_unreadable_voltage_skipped_when_control_voltage_specified(
    coil_voltage: str,
    description: str,
) -> None:
    part = _custom_light(
        manufacturer="LS Electric",
        catalog="PL-UNREADABLE",
        coil_voltage=coil_voltage,
        description=description,
    )
    session = Session.create("Unreadable Voltage")
    _add_part(session, part)
    res = session.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        session,
        res,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="",
    )


def test_secondary_manufacturer_fallback_compatible_and_incompatible() -> None:
    sec_120 = _custom_light(
        manufacturer="AutomationDirect",
        catalog="GCX-SEC-120L",
        coil_voltage="120 VAC",
        description="22 mm LED indicating light, green, 120 VAC",
    )

    # Explicit secondary_manufacturer with compatible 120 V light is assigned as fallback.
    s_hit = Session.create("Secondary Hit")
    _add_part(s_hit, sec_120)
    r_hit = s_hit.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        secondary_manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_hit,
        r_hit,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="Allen-Bradley",
        expected_catalog="GCX-SEC-120L",
        expected_manufacturer="AutomationDirect",
    )
    picked_hit = _by_role(r_hit)
    for role in ("pilot_fwd", "pilot_rev"):
        assert picked_hit[role]["catalog_fallback"] == "yes"
        assert picked_hit[role]["catalog_primary"] == "Allen-Bradley"

    # Default secondary (AutomationDirect) also supplies the compatible 120 V light.
    s_def = Session.create("Default Secondary Hit")
    _add_part(s_def, sec_120)
    r_def = s_def.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_def,
        r_def,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="Allen-Bradley",
        expected_catalog="GCX-SEC-120L",
        expected_manufacturer="AutomationDirect",
    )

    # When secondary only has incompatible lights (24 V built-in + 230 V custom),
    # the pilot stays generic and reports no primary operator.light matches.
    sec_230 = _custom_light(
        manufacturer="AutomationDirect",
        catalog="GCX-SEC-230L",
        coil_voltage="230 VAC",
        description="22 mm LED indicating light, green, 230 VAC",
    )
    s_miss = Session.create("Secondary Miss")
    _add_part(s_miss, sec_230)
    r_miss = s_miss.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        secondary_manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_miss,
        r_miss,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="Allen-Bradley",
        expected_catalog="",
    )


def test_pilot_ranking_and_unknown_control_voltage_behavior() -> None:
    # Footprint ranks before no-footprint among compatible lights, then catalog.
    s_rank = Session.create("Pilot Ranking")
    _add_part(
        s_rank,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-AAA-NOFP",
            coil_voltage="120 VAC",
            description="No footprint",
        ),
    )
    _add_part(
        s_rank,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-MMM-FP",
            coil_voltage="120 VAC",
            description="With footprint",
            width_mm=22.0,
            height_mm=22.0,
        ),
    )
    _add_part(
        s_rank,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-ZZZ-FP",
            coil_voltage="120 VAC",
            description="Later catalog with footprint",
            width_mm=22.0,
            height_mm=22.0,
        ),
    )
    r_rank = s_rank.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_rank,
        r_rank,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="PL-MMM-FP",
    )

    # Matching library_id suffix beats non-matching suffix even when non-matching has footprint.
    s_suffix = Session.create("Pilot Suffix Ranking")
    _add_part(
        s_suffix,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-000-OTHER-LIB",
            coil_voltage="120 VAC",
            library_id="iec.operators.pb_no",
            description="Different library suffix with footprint",
            width_mm=22.0,
            height_mm=22.0,
        ),
    )
    _add_part(
        s_suffix,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-ZZZ-MATCH-LIB",
            coil_voltage="120 VAC",
            library_id="iec.operators.pilot_light",
            description="Matching library suffix without footprint",
        ),
    )
    r_suffix = s_suffix.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_suffix,
        r_suffix,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="PL-ZZZ-MATCH-LIB",
    )

    # 240 VAC must not match 24 V (no loose substring matching).
    s_sub = Session.create("No Substring Match")
    _add_part(
        s_sub,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-ONLY-240",
            coil_voltage="240 VAC",
            description="240 VAC pilot light",
        ),
    )
    r_sub = s_sub.insert_circuit(
        kind="reversing",
        manufacturer="LS Electric",
        secondary_manufacturer="none",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=24,
        pilot_lights=True,
    )
    _assert_pilot_state(
        s_sub,
        r_sub,
        roles=("pilot_fwd", "pilot_rev"),
        manufacturer="LS Electric",
        expected_catalog="",
    )

    # When no control_voltage is known and there is no PSU in the circuit,
    # existing behavior is preserved (a light without a published voltage can still match).
    s_none = Session.create("Unknown Control Voltage")
    _add_part(
        s_none,
        _custom_light(
            manufacturer="LS Electric",
            catalog="PL-GENERIC-NOVOLT",
            coil_voltage="",
            description="22 mm LED pilot light, green",
        ),
    )
    s_none.place("nema.operators.pilot_light", ref="PL1", x=40, y=40)
    fake_result = {
        "kind": "reversing",
        "standard": "NEMA/ANSI",
        "components": [
            {"id": "PL1", "role": "pilot_fwd", "library_id": "nema.operators.pilot_light"}
        ],
    }
    preferred = apply_preferred_parts(
        s_none,
        fake_result,
        "LS Electric",
        control_voltage=None,
        secondary_manufacturer="none",
    )
    assert preferred[0]["catalog"] == "PL-GENERIC-NOVOLT"


def test_contactors_pushbuttons_psu_and_undo_unchanged() -> None:
    # AutomationDirect 120 V reversing: 120 V contactors, pushbuttons, overload, breaker, and undo.
    ad_120 = Session.create("AD 120V Unchanged")
    initial_sheets = len(ad_120.project.sheets)
    r_ad_120 = ad_120.insert_circuit(
        kind="reversing",
        manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    p_ad_120 = _by_role(r_ad_120)
    assert p_ad_120["fwd"]["catalog"] == "GH15BN-3-10A"
    assert p_ad_120["rev"]["catalog"] == "GH15BN-3-10A"
    assert p_ad_120["overload"]["catalog"] == "RTD32-600"
    assert p_ad_120["breaker"]["catalog"] == "FAZ-C6-3-NA-L"
    assert p_ad_120["fwd_pb"]["catalog"] == "GCX1102"
    assert p_ad_120["rev_pb"]["catalog"] == "GCX1102"
    assert p_ad_120["stop"]["catalog"] == "GCX1101"
    assert p_ad_120["pilot_fwd"]["catalog"] == ""
    assert p_ad_120["pilot_rev"]["catalog"] == ""

    assert ad_120.undo()
    assert len(ad_120.project.sheets) == initial_sheets
    assert all(not sheet.components for sheet in ad_120.project.sheets)

    # Allen-Bradley 120 V reversing: 120 V contactors and one-step undo.
    ab_120 = Session.create("AB 120V Unchanged")
    ab_sheets = len(ab_120.project.sheets)
    r_ab_120 = ab_120.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        control="local",
        fla=4.8,
        voltage=480,
        control_voltage=120,
        pilot_lights=True,
    )
    p_ab_120 = _by_role(r_ab_120)
    assert p_ab_120["fwd"]["catalog"] == "100-C09D10"
    assert p_ab_120["rev"]["catalog"] == "100-C09D10"
    assert p_ab_120["pilot_fwd"]["catalog"] == ""
    assert p_ab_120["pilot_rev"]["catalog"] == ""
    assert ab_120.undo()
    assert len(ab_120.project.sheets) == ab_sheets
    assert all(not sheet.components for sheet in ab_120.project.sheets)

    # Default control (PSU -> 24 V) preserves PSU, 24 V contactors, pushbuttons, and 24 V pilots.
    ad_24 = Session.create("AD 24V Unchanged")
    r_ad_24 = ad_24.insert_circuit(
        kind="reversing",
        manufacturer="AutomationDirect",
        control="local",
        fla=4.8,
        voltage=480,
        pilot_lights=True,
    )
    p_ad_24 = _by_role(r_ad_24)
    assert p_ad_24["psu"]["catalog"] == "PSP24-060S"
    assert p_ad_24["fwd"]["catalog"] == "SC-E02PG-24VDC"
    assert p_ad_24["rev"]["catalog"] == "SC-E02PG-24VDC"
    assert p_ad_24["fwd_pb"]["catalog"] == "GCX1102"
    assert p_ad_24["stop"]["catalog"] == "GCX1101"
    assert p_ad_24["pilot_fwd"]["catalog"] == "GCX1232-24L"
    assert p_ad_24["pilot_rev"]["catalog"] == "GCX1232-24L"

    ab_24 = Session.create("AB 24V Unchanged")
    r_ab_24 = ab_24.insert_circuit(
        kind="reversing",
        manufacturer="Allen-Bradley",
        control="local",
        fla=4.8,
        voltage=480,
        pilot_lights=True,
    )
    p_ab_24 = _by_role(r_ab_24)
    assert p_ab_24["psu"]["catalog"] == "1606-XLE120E"
    assert p_ab_24["fwd"]["catalog"] == "100-C09EJ10"
    assert p_ab_24["pilot_fwd"]["catalog"] == "800FD-P3N3R"
    assert p_ab_24["pilot_rev"]["catalog"] == "800FD-P3N3R"
