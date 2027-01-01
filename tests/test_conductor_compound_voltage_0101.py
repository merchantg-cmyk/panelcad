"""Regression tests for compound, spaced, prefixed, polarity, range, and ambiguous voltage specs."""

from __future__ import annotations

from typing import Any

import pytest

from panelcad import Session
from panelcad.core.conductor import _parse_voltage_spec


def _transformer_control_wire_colors(
    secondary: str,
    *,
    standard: str = "IEC",
    explicit_color: str = "",
) -> tuple[str, str]:
    """Build an isolated control wire from a control transformer to a pilot light."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Transformer Secondary {standard}")
    session.set_title_block(standard=standard)
    session.project.control_voltage = None
    session.project.sheets[0].control_voltage = None

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"secondary": secondary},
    )
    session.place(f"{prefix}.operators.pilot_light", ref="H1", x=160, y=40)

    wire_kwargs: dict[str, Any] = {"net": "CTRL", "number": "101"}
    if explicit_color:
        wire_kwargs["color"] = explicit_color
    wire = session.wire("T1.X1", "H1.X1", **wire_kwargs)

    wl_rows = session.wire_list_rows()
    ft_rows = session.from_to_rows()
    assert len(wl_rows) == 1
    assert len(ft_rows) == 1
    wl_color = next(row["color"] for row in wl_rows if row["wire"] == wire.id)
    ft_color = ft_rows[0]["color"]
    assert wl_color == ft_color
    return wl_color, ft_color


def _device_control_wire_colors(
    control_voltage: str,
    *,
    standard: str = "IEC",
    explicit_color: str = "",
) -> tuple[str, str]:
    """Build an isolated control wire from a pushbutton to a pilot light."""

    prefix = "iec" if standard == "IEC" else "nema"
    pb_pin = "14" if standard == "IEC" else "4"
    session = Session.create(f"Device Control Voltage {standard}")
    session.set_title_block(standard=standard)
    session.project.control_voltage = None
    session.project.sheets[0].control_voltage = None

    session.place(
        f"{prefix}.operators.pb_no",
        ref="S1",
        x=40,
        y=40,
        properties={"control_voltage": control_voltage},
    )
    session.place(f"{prefix}.operators.pilot_light", ref="H1", x=160, y=40)

    wire_kwargs: dict[str, Any] = {"net": "CTRL", "number": "101"}
    if explicit_color:
        wire_kwargs["color"] = explicit_color
    wire = session.wire(f"S1.{pb_pin}", "H1.X1", **wire_kwargs)

    wl_rows = session.wire_list_rows()
    ft_rows = session.from_to_rows()
    assert len(wl_rows) == 1
    assert len(ft_rows) == 1
    wl_color = next(row["color"] for row in wl_rows if row["wire"] == wire.id)
    ft_color = ft_rows[0]["color"]
    assert wl_color == ft_color
    return wl_color, ft_color


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("60 Hz, 120 VAC", (120.0, "ac")),
        ("50 Hz, 120 VAC", (120.0, "ac")),
        ("50/60 Hz 120VAC", (120.0, "ac")),
        ("500 VA, 120 VAC", (120.0, "ac")),
        ("1 kVA, 120 VAC", (120.0, "ac")),
        ("5,000 VA, 120 VAC", (120.0, "ac")),
        ("120 VA, 24 VAC", (24.0, "ac")),
        ("120 VA, 240 VAC", (240.0, "ac")),
        ("120 VA, 24 VDC", (24.0, "dc")),
        ("2 W, 24 VDC", (24.0, "dc")),
        ("1 kW, 120 VAC", (120.0, "ac")),
        ("5 A, 24 VDC", (24.0, "dc")),
        ("50 mA, 24 VDC", (24.0, "dc")),
        ("1-phase, 120 VAC", (120.0, "ac")),
        ("3Ph, 480 VAC", (480.0, "ac")),
        ("3 phase, 240 VAC", (240.0, "ac")),
        ("three phase, 480 VAC", (480.0, "ac")),
        ("1-phase, 50/60 Hz, 500 VA, 120 V AC", (120.0, "ac")),
        ("5 A, 120 AC", (120.0, "ac")),
        ("120 VAC, 500 VA", (120.0, "ac")),
    ],
)
def test_parse_voltage_spec_ignores_non_voltage_quantities(
    spec: str,
    expected: tuple[float, str],
) -> None:
    assert _parse_voltage_spec(spec) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("24VDC", (24.0, "dc")),
        ("24 VDC", (24.0, "dc")),
        ("24 V DC", (24.0, "dc")),
        ("24V DC", (24.0, "dc")),
        ("24 volts DC", (24.0, "dc")),
        ("DC 24V", (24.0, "dc")),
        ("DC 24 V", (24.0, "dc")),
        ("DC 24", (24.0, "dc")),
        ("120VAC", (120.0, "ac")),
        ("120 VAC", (120.0, "ac")),
        ("120 V AC", (120.0, "ac")),
        ("120V AC", (120.0, "ac")),
        ("120 volts AC", (120.0, "ac")),
        ("AC 120 V", (120.0, "ac")),
        ("AC 120V", (120.0, "ac")),
        ("AC 120", (120.0, "ac")),
        ("120 AC", (120.0, "ac")),
        ("24 DC", (24.0, "dc")),
        ("120", (120.0, "")),
        ("120 V", (120.0, "")),
        ("120V", (120.0, "")),
        ("240 VAC", (240.0, "ac")),
        ("+24 VDC", (24.0, "dc")),
        ("-24 VDC", (24.0, "dc")),
        ("+24VDC", (24.0, "dc")),
        ("-24VDC", (24.0, "dc")),
        ("DC +24V", (24.0, "dc")),
        ("DC -24V", (24.0, "dc")),
    ],
)
def test_parse_voltage_spec_spaced_prefixed_bare_and_polarity_forms(
    spec: str,
    expected: tuple[float, str],
) -> None:
    assert _parse_voltage_spec(spec) == expected


@pytest.mark.parametrize(
    ("spec", "expected_kind", "lo_bound", "hi_bound"),
    [
        ("110-120 VAC", "ac", 100.0, 130.0),
        ("110-120VAC", "ac", 100.0, 130.0),
        ("110-120 V AC", "ac", 100.0, 130.0),
        ("100-120 VAC", "ac", 100.0, 130.0),
        ("110-120 V", "", 100.0, 130.0),
        ("12-24 VDC", "dc", 12.0, 24.0),
        ("20-28 VDC", "dc", 20.0, 28.0),
        ("220-240 VAC", "ac", 220.0, 240.0),
    ],
)
def test_parse_voltage_spec_compatible_ranges(
    spec: str,
    expected_kind: str,
    lo_bound: float,
    hi_bound: float,
) -> None:
    parsed = _parse_voltage_spec(spec)
    assert parsed is not None
    volts, kind = parsed
    assert kind == expected_kind
    assert lo_bound <= volts <= hi_bound


@pytest.mark.parametrize(
    "spec",
    [
        "100-240 VAC",
        "110-240 VAC",
        "120-240 VAC",
        "24-120 VAC",
        "24-240 VAC",
        "0-24 VDC",
        "0-10 VDC",
    ],
)
def test_parse_voltage_spec_incompatible_ranges_return_none(spec: str) -> None:
    assert _parse_voltage_spec(spec) is None


@pytest.mark.parametrize(
    "spec",
    [
        "120/240 VAC",
        "240/120 VAC",
        "480Y/120 VAC",
        "208Y/120 VAC",
        "480Y/277 VAC",
        "24 VAC/VDC",
        "24 VDC/VAC",
        "24 VAC/DC",
        "24V AC/DC",
        "AC/DC 24V",
        "120 VAC / 24 VDC",
        "AC 24 VDC",
        "DC 120 VAC",
        "120V / 240V",
        "24V 120V",
    ],
)
def test_parse_voltage_spec_ambiguous_dual_and_conflicting_ac_dc_return_none(spec: str) -> None:
    assert _parse_voltage_spec(spec) is None


@pytest.mark.parametrize(
    "spec",
    [
        "60 Hz",
        "50/60 Hz",
        "50 Hz",
        "500 VA",
        "1 kVA",
        "5,000 VA",
        "2 W",
        "1 kW",
        "5 A",
        "50 mA",
        "1-phase",
        "3Ph",
        "3 phase",
        "three phase",
        "120 VA, 50/60 Hz",
    ],
)
def test_parse_voltage_spec_non_voltage_quantities_alone_return_none(spec: str) -> None:
    assert _parse_voltage_spec(spec) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("120 VAC", (120.0, "ac")),
        ("24 VDC", (24.0, "dc")),
        ("240 VAC", (240.0, "ac")),
        (120, (120.0, "")),
        (24, (24.0, "")),
        (120.5, (120.5, "")),
        (True, None),
        (False, None),
        (None, None),
        ("", None),
        ("   ", None),
        (0, None),
        (0.0, None),
        (-24, None),
        (-120.0, None),
        ("0", None),
        ("0V", None),
        ("0 VAC", None),
        ("0 VDC", None),
    ],
)
def test_parse_voltage_spec_unchanged_basic_numeric_and_nonpositive_inputs(
    raw: Any,
    expected: tuple[float, str] | None,
) -> None:
    assert _parse_voltage_spec(raw) == expected


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize(
    ("secondary", "expected_color"),
    [
        ("60 Hz, 120 VAC", "RD"),
        ("500 VA, 120 VAC", "RD"),
        ("50/60 Hz 120VAC", "RD"),
        ("24 V DC", "BU"),
        ("DC 24V", "BU"),
        ("120 VA, 24 VDC", "BU"),
        ("120 VA, 24 VAC", "TBD"),
        ("120 VA, 240 VAC", "TBD"),
        ("110-120 VAC", "RD"),
        ("120 VAC", "RD"),
        ("24 VDC", "BU"),
        ("240 VAC", "TBD"),
        ("+24 VDC", "BU"),
        ("-24 VDC", "BU"),
    ],
)
def test_transformer_secondary_wire_list_and_from_to_colors(
    standard: str,
    secondary: str,
    expected_color: str,
) -> None:
    wl_color, ft_color = _transformer_control_wire_colors(secondary, standard=standard)
    assert wl_color == expected_color
    assert ft_color == expected_color


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize(
    ("control_voltage", "expected_color"),
    [
        ("120 V AC", "RD"),
        ("60 Hz, 120 VAC", "RD"),
        ("24 V DC", "BU"),
        ("DC 24V", "BU"),
        ("2 W, 24 VDC", "BU"),
        ("120 VAC", "RD"),
        ("24 VDC", "BU"),
        ("240 VAC", "TBD"),
        ("110-120 VAC", "RD"),
        ("+24 VDC", "BU"),
        ("-24 VDC", "BU"),
        ("120/240 VAC", "TBD"),
        ("480Y/120 VAC", "TBD"),
        ("24 VAC/VDC", "TBD"),
        ("24 VDC/VAC", "TBD"),
        ("100-240 VAC", "TBD"),
        ("60 Hz", "TBD"),
        ("500 VA", "TBD"),
    ],
)
def test_device_control_voltage_wire_list_and_from_to_colors(
    standard: str,
    control_voltage: str,
    expected_color: str,
) -> None:
    wl_color, ft_color = _device_control_wire_colors(control_voltage, standard=standard)
    assert wl_color == expected_color
    assert ft_color == expected_color


@pytest.mark.parametrize(
    "secondary",
    [
        "60 Hz",
        "500 VA",
        "120/240 VAC",
        "480Y/120 VAC",
        "24 VAC/VDC",
        "24 VDC/VAC",
        "100-240 VAC",
    ],
)
def test_iec_transformer_ambiguous_and_non_voltage_only_stay_tbd(secondary: str) -> None:
    wl_color, ft_color = _transformer_control_wire_colors(secondary, standard="IEC")
    assert wl_color == "TBD"
    assert ft_color == "TBD"


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_explicit_wire_color_bk_preserved_with_compound_voltage(standard: str) -> None:
    wl_tr, ft_tr = _transformer_control_wire_colors(
        "120 VA, 24 VDC",
        standard=standard,
        explicit_color="BK",
    )
    assert wl_tr == "BK"
    assert ft_tr == "BK"

    wl_dev, ft_dev = _device_control_wire_colors(
        "2 W, 24 VDC",
        standard=standard,
        explicit_color="BK",
    )
    assert wl_dev == "BK"
    assert ft_dev == "BK"


_ROUND2_AMBIGUOUS_SPECS = [
    "480/120 VAC",
    "480Y/277V",
    "208/230V",
    "24V AC/DC",
    "120 VAC / 24 VDC",
    "50/60 Hz",
    "500 VA",
    "10 A",
]


def _transformer_secondary_colors_optional(
    secondary: str | None,
    *,
    standard: str,
) -> tuple[str, str]:
    """Transformer-to-pilot wire colors; None leaves the instance secondary absent."""

    if secondary is not None:
        return _transformer_control_wire_colors(secondary, standard=standard)

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Transformer Secondary Absent {standard}")
    session.set_title_block(standard=standard)
    session.project.control_voltage = None
    session.project.sheets[0].control_voltage = None
    session.place(f"{prefix}.power.control_transformer", ref="T1", x=40, y=40)
    session.place(f"{prefix}.operators.pilot_light", ref="H1", x=160, y=40)
    wire = session.wire("T1.X1", "H1.X1", net="CTRL", number="101")
    wl_color = next(row["color"] for row in session.wire_list_rows() if row["wire"] == wire.id)
    ft_color = session.from_to_rows()[0]["color"]
    return wl_color, ft_color


def _device_colors_beside_transformer(
    control_voltage: str | None,
    *,
    standard: str,
    key: str = "control_voltage",
) -> tuple[str, str]:
    """Pushbutton-to-pilot wire colors on a sheet that also has a 120 V control transformer."""

    prefix = "iec" if standard == "IEC" else "nema"
    pb_pin = "14" if standard == "IEC" else "4"
    session = Session.create(f"Device Beside Transformer {standard}")
    session.set_title_block(standard=standard)
    session.project.control_voltage = None
    session.project.sheets[0].control_voltage = None

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=200,
        properties={"secondary": "120 VAC"},
    )
    session.place(f"{prefix}.operators.pilot_light", ref="H2", x=160, y=200)
    session.wire("T1.X1", "H2.X1", net="CTRL2", number="201")

    props: dict[str, Any] = {} if control_voltage is None else {key: control_voltage}
    session.place(f"{prefix}.operators.pb_no", ref="S1", x=40, y=40, properties=props)
    session.place(f"{prefix}.operators.pilot_light", ref="H1", x=160, y=40)
    wire = session.wire(f"S1.{pb_pin}", "H1.X1", net="CTRL", number="101")

    wl_color = next(row["color"] for row in session.wire_list_rows() if row["wire"] == wire.id)
    ft_colors = {
        row["color"]
        for row in session.from_to_rows()
        if str(row.get("wire_number", row.get("number", ""))) == "101"
    }
    assert len(ft_colors) == 1
    return wl_color, ft_colors.pop()


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("secondary", _ROUND2_AMBIGUOUS_SPECS)
def test_transformer_explicit_ambiguous_secondary_stays_tbd(standard: str, secondary: str) -> None:
    wl_color, ft_color = _transformer_secondary_colors_optional(secondary, standard=standard)
    assert wl_color == "TBD"
    assert ft_color == "TBD"


@pytest.mark.parametrize(
    ("standard", "expected_color"),
    [("IEC", "TBD"), ("NEMA/ANSI", "RD")],
)
@pytest.mark.parametrize("secondary", [None, "", "   "])
def test_transformer_blank_or_absent_secondary_keeps_library_default(
    standard: str,
    expected_color: str,
    secondary: str | None,
) -> None:
    wl_color, ft_color = _transformer_secondary_colors_optional(secondary, standard=standard)
    assert wl_color == expected_color
    assert ft_color == expected_color


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("key", ["control_voltage", "coil", "voltage"])
@pytest.mark.parametrize("control_voltage", _ROUND2_AMBIGUOUS_SPECS)
def test_device_explicit_ambiguous_voltage_does_not_inherit_sheet_voltage(
    standard: str,
    key: str,
    control_voltage: str,
) -> None:
    wl_color, ft_color = _device_colors_beside_transformer(control_voltage, standard=standard, key=key)
    assert wl_color == "TBD"
    assert ft_color == "TBD"


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("control_voltage", [None, "", "   "])
def test_device_blank_or_absent_voltage_still_inherits_sheet_voltage(
    standard: str,
    control_voltage: str | None,
) -> None:
    wl_color, ft_color = _device_colors_beside_transformer(control_voltage, standard=standard)
    assert wl_color == "RD"
    assert ft_color == "RD"


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize(
    ("control_voltage", "expected_color"),
    [("120 VAC", "RD"), ("24 VDC", "BU"), ("120 VA, 24 VDC", "BU"), ("60 Hz, 120 VAC", "RD")],
)
def test_device_readable_voltage_beside_transformer_keeps_own_domain(
    standard: str,
    control_voltage: str,
    expected_color: str,
) -> None:
    wl_color, ft_color = _device_colors_beside_transformer(control_voltage, standard=standard)
    assert wl_color == expected_color
    assert ft_color == expected_color


_ROUND3_AMBIGUOUS_SECONDARIES = [
    "480/120 VAC",
    "480Y/277V",
    "208/230V",
    "24V AC/DC",
    "120 VAC / 24 VDC",
    "50/60 Hz",
    "500 VA",
    "10 A",
    "480V,120VAC",
    "TBD",
]
_MISSING_SECONDARY = object()


def _two_transformer_sheet(
    standard: str,
    secondary: Any,
    *,
    reverse: bool = False,
    second_first: bool = False,
    downstream: bool = False,
    color: str = "",
) -> Session:
    """Two separate control transformers and a separate unmarked device pair on one sheet."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Two Transformers {standard}")
    session.set_title_block(standard=standard)
    session.project.control_voltage = None
    session.project.sheets[0].control_voltage = None

    def healthy() -> None:
        session.place(
            f"{prefix}.power.control_transformer",
            ref="T1",
            x=40,
            y=40,
            properties={"secondary": "120 VAC"},
        )
        session.place(f"{prefix}.operators.pilot_light", ref="H1", x=160, y=40)
        session.wire("T1.X1", "H1.X1", net="CTRL1", number="100")

    def second() -> None:
        properties: dict[str, Any] = {}
        session.place(
            f"{prefix}.power.control_transformer",
            ref="T2",
            x=40,
            y=140,
            properties=properties,
        )
        if secondary is not _MISSING_SECONDARY:
            component = next(c for c in session.project.sheets[0].components if c.id == "T2")
            component.properties["secondary"] = secondary
        session.place(f"{prefix}.operators.pilot_light", ref="H2", x=160, y=140)
        start, end = ("H2.X1", "T2.X1") if reverse else ("T2.X1", "H2.X1")
        kwargs: dict[str, Any] = {"net": "CTRL2", "number": "200"}
        if color:
            kwargs["color"] = color
        session.wire(start, end, **kwargs)
        if downstream:
            session.place(f"{prefix}.operators.pilot_light", ref="H4", x=280, y=140)
            session.wire("H4.X1", "H2.X1", net="CTRL2", number="201")

    if second_first:
        second()
        healthy()
    else:
        healthy()
        second()

    button_pin = "14" if standard == "IEC" else "4"
    session.place(f"{prefix}.operators.pb_no", ref="S1", x=40, y=240)
    session.place(f"{prefix}.operators.pilot_light", ref="H3", x=160, y=240)
    session.wire(f"S1.{button_pin}", "H3.X1", net="CTRL3", number="300")
    return session


def _assert_sheet_colors(session: Session, second_color: str, *, downstream: bool = False) -> None:
    expected = {"100": "RD", "200": second_color, "300": "RD"}
    if downstream:
        expected["201"] = second_color
    wire_list = {str(row["number"]): row["color"] for row in session.wire_list_rows()}
    from_to = {str(row["wire_number"]): row["color"] for row in session.from_to_rows()}
    assert wire_list == expected
    assert from_to == expected


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("secondary", _ROUND3_AMBIGUOUS_SECONDARIES)
def test_ambiguous_transformer_beside_120v_transformer_stays_tbd(
    standard: str, secondary: str
) -> None:
    _assert_sheet_colors(_two_transformer_sheet(standard, secondary), "TBD")


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("secondary", _ROUND3_AMBIGUOUS_SECONDARIES)
def test_ambiguous_transformer_network_is_order_independent(standard: str, secondary: str) -> None:
    session = _two_transformer_sheet(
        standard, secondary, reverse=True, second_first=True, downstream=True
    )
    _assert_sheet_colors(session, "TBD", downstream=True)


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("secondary", ["480/120 VAC", "TBD"])
def test_ambiguous_transformer_beside_120v_keeps_explicit_wire_color(
    standard: str, secondary: str
) -> None:
    _assert_sheet_colors(_two_transformer_sheet(standard, secondary, color="BK"), "BK")


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("secondary", [_MISSING_SECONDARY, None, "", "   "])
def test_blank_transformer_secondary_beside_120v_uses_library_default(
    standard: str, secondary: Any
) -> None:
    expected = "TBD" if standard == "IEC" else "RD"
    _assert_sheet_colors(_two_transformer_sheet(standard, secondary), expected)


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("library_secondary", ["", "480/120 VAC", "TBD", "120V"])
@pytest.mark.parametrize("secondary", [_MISSING_SECONDARY, "", "   ", "24 VDC", "TBD"])
def test_library_secondary_with_blank_or_explicit_instance_beside_120v(
    standard: str,
    library_secondary: str,
    secondary: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import copy

    from panelcad.core import conductor

    session = _two_transformer_sheet(standard, secondary)
    original = conductor._device_of

    def device_of(catalog: Any, component: Any) -> Any:
        device = original(catalog, component)
        if device is not None and component is not None and component.id == "T2":
            device = copy.deepcopy(device)
            for key in conductor._SECONDARY_KEYS:
                device.properties.pop(key, None)
            device.properties["secondary"] = library_secondary
        return device

    monkeypatch.setattr(conductor, "_device_of", device_of)
    if secondary == "24 VDC":
        expected = "BU"
    elif secondary == "TBD":
        expected = "TBD"
    else:
        expected = "RD" if library_secondary == "120V" else "TBD"
    _assert_sheet_colors(session, expected)
