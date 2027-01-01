"""Regression tests for enclosure heat rating unit, fraction, and comma parsing."""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.core.enclosure import (
    SizingOptions,
    device_heat,
    hp_to_kw,
    loss_from_output,
    parse_hp,
    parse_kw,
    parse_va,
    parse_watts_value,
)
from tests.support import confirm_layout_occupants


@pytest.fixture(autouse=True)
def _confirm_before_enclosure_size(monkeypatch):
    from panelcad.api.session import Session as SessionCls
    from panelcad.core import enclosure as enc_mod

    orig_sess = SessionCls.recommend_enclosure
    orig_core = enc_mod.recommend_enclosure

    def _sess(self, *args, **kwargs):
        confirm_layout_occupants(self)
        return orig_sess(self, *args, **kwargs)

    def _core(project, catalog, **kwargs):
        confirm_layout_occupants(project=project, catalog=catalog)
        return orig_core(project, catalog, **kwargs)

    monkeypatch.setattr(SessionCls, "recommend_enclosure", _sess)
    monkeypatch.setattr(enc_mod, "recommend_enclosure", _core)


def _device_row(rec: dict, ref: str) -> dict:
    return next(row for row in rec["heat"]["devices"] if row["ref"] == ref)


def test_shipped_hp_drives_report_vfd_heat_instead_of_unknown():
    """Shipped drives with HP in Pn report estimated heat in device_heat and recommend_enclosure."""

    opts = SizingOptions()

    s_es1 = Session.create("Drive ES1")
    u_es1 = s_es1.place("adc.ironhorse.es1_3a_n4", ref="U1", x=20, y=20)
    watts_es1, src_es1 = device_heat(s_es1.catalog.get(u_es1.library_id), u_es1, opts)
    expected_es1 = loss_from_output(hp_to_kw(0.75) * 1000.0, opts.vfd_efficiency)
    assert src_es1 == "vfd_estimate"
    assert watts_es1 == pytest.approx(expected_es1, abs=1e-6)
    assert round(watts_es1, 2) == pytest.approx(17.30)

    rec_es1 = s_es1.recommend_enclosure()
    row_es1 = _device_row(rec_es1, "U1")
    assert row_es1["source"] == "vfd_estimate"
    assert row_es1["watts"] == pytest.approx(17.30)
    assert rec_es1["heat"]["watts_known"] == pytest.approx(17.30)
    assert rec_es1["heat"]["unknown_count"] == 0

    s_gs21 = Session.create("Drive GS21")
    u_gs21 = s_gs21.place("adc.durapulse.gs21_20p5", ref="U1", x=20, y=20)
    watts_gs21, src_gs21 = device_heat(s_gs21.catalog.get(u_gs21.library_id), u_gs21, opts)
    expected_gs21 = loss_from_output(hp_to_kw(0.5) * 1000.0, opts.vfd_efficiency)
    assert src_gs21 == "vfd_estimate"
    assert watts_gs21 == pytest.approx(expected_gs21, abs=1e-6)
    assert round(watts_gs21, 2) == pytest.approx(11.54)

    rec_gs21 = s_gs21.recommend_enclosure()
    row_gs21 = _device_row(rec_gs21, "U1")
    assert row_gs21["source"] == "vfd_estimate"
    assert row_gs21["watts"] == pytest.approx(11.54)
    assert rec_gs21["heat"]["watts_known"] == pytest.approx(11.54)
    assert rec_gs21["heat"]["unknown_count"] == 0


def test_vfd_pn_units_kw_watts_and_hp_in_enclosure_recommendation():
    """Pn written in kW, W, or HP converts accurately and flags cooling when over limit."""

    s_kw = Session.create("VFD 7.5kW")
    s_kw.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"Pn": "7.5kW"})
    rec_kw = s_kw.recommend_enclosure()

    s_w = Session.create("VFD 7500 W")
    s_w.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"Pn": "7500 W"})
    rec_w = s_w.recommend_enclosure()

    for rec in (rec_kw, rec_w):
        row = _device_row(rec, "U1")
        assert row["source"] == "vfd_estimate"
        assert row["watts"] == pytest.approx(231.96)
        assert rec["heat"]["watts_known"] == pytest.approx(231.96)
        assert rec["heat"]["rise_k"] == pytest.approx(86.93)
        assert rec["heat"]["ok"] is False
        assert rec["heat"]["cooling"] == "fan_filter"

    assert rec_w["heat"]["watts_known"] == rec_kw["heat"]["watts_known"]
    assert rec_w["heat"]["rise_k"] == rec_kw["heat"]["rise_k"]

    s_hp = Session.create("VFD 10 HP")
    s_hp.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"Pn": "10 HP"})
    rec_hp = s_hp.recommend_enclosure()
    row_hp = _device_row(rec_hp, "U1")
    assert row_hp["source"] == "vfd_estimate"
    assert row_hp["watts"] == pytest.approx(230.72)
    assert rec_hp["heat"]["watts_known"] == pytest.approx(230.72)
    assert rec_hp["heat"]["ok"] is False
    assert rec_hp["heat"]["cooling"] == "fan_filter"


@pytest.mark.parametrize(
    ("props", "expected_hp"),
    [
        ({"Pn": "", "hp": "3/4 HP"}, 0.75),
        ({"Pn": "", "hp": 0.75}, 0.75),
        ({"Pn": "", "hp": "0.75"}, 0.75),
        ({"Pn": "", "hp": "1/2"}, 0.5),
        ({"Pn": "", "hp": "1/2 HP"}, 0.5),
        ({"Pn": "", "hp": "1 1/2 HP"}, 1.5),
        ({"Pn": "", "hp": "1-1/2 HP"}, 1.5),
        ({"Pn": "", "hp": "\u00bd"}, 0.5),
        ({"Pn": "", "hp": "\u00bd HP"}, 0.5),
        ({"Pn": "", "hp": "1\u00bd HP"}, 1.5),
        ({"Pn": "", "HP": "3/4 HP"}, 0.75),
        ({"Pn": "", "horsepower": "1-1/2 HP"}, 1.5),
        ({"Pn": "3/4 HP"}, 0.75),
        ({"Pn": "1/2 HP"}, 0.5),
        ({"Pn": "1 1/2 HP"}, 1.5),
        ({"Pn": "1-1/2 HP"}, 1.5),
        ({"Pn": "\u00bd HP"}, 0.5),
        ({"Pn": "1\u00bd HP"}, 1.5),
        ({"Pn": "0.75hp"}, 0.75),
    ],
)
def test_vfd_fractional_and_decimal_hp_forms(props: dict, expected_hp: float):
    """Fractional and decimal HP markings work in both HP fields and Pn."""

    opts = SizingOptions()
    s = Session.create("VFD Fractional HP")
    u = s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties=props)
    watts, source = device_heat(s.catalog.get(u.library_id), u, opts)
    expected_w = loss_from_output(hp_to_kw(expected_hp) * 1000.0, opts.vfd_efficiency)
    assert source == "vfd_estimate"
    assert watts == pytest.approx(expected_w, abs=1e-6)

    if expected_hp == 0.75:
        rec = s.recommend_enclosure()
        assert _device_row(rec, "U1")["watts"] == pytest.approx(17.30)


def test_explicit_units_override_field_default_and_bare_keeps_default():
    """Explicit kW, W, and HP units convert accurately regardless of field; bare keeps field unit."""

    opts = SizingOptions()
    s = Session.create("Field Defaults")
    expected_7k5 = loss_from_output(7500.0, opts.vfd_efficiency)
    expected_10hp = loss_from_output(hp_to_kw(10.0) * 1000.0, opts.vfd_efficiency)

    for idx, props in enumerate(
        (
            {"Pn": 7.5},
            {"Pn": "7.5"},
            {"Pn": "7,5 kW"},
            {"Pn": "7,500 W"},
            {"Pn": "", "kw": "7500 W"},
            {"Pn": "", "hp": "7.5 kW"},
            {"Pn": "", "hp": "7500 W"},
        ),
        start=1,
    ):
        u = s.place("iec.drives.vfd_1k5", ref=f"U{idx}", x=20 * idx, y=20, properties=props)
        watts, source = device_heat(s.catalog.get(u.library_id), u, opts)
        assert source == "vfd_estimate", props
        assert watts == pytest.approx(expected_7k5, abs=1e-6), props

    for idx, props in enumerate(
        (
            {"Pn": "", "hp": 10},
            {"Pn": "", "hp": "10"},
            {"Pn": "", "hp": "10 HP"},
            {"Pn": "10 HP"},
            {"Pn": "", "kw": "10 HP"},
        ),
        start=20,
    ):
        u = s.place("iec.drives.vfd_1k5", ref=f"U{idx}", x=20 * idx, y=60, properties=props)
        watts, source = device_heat(s.catalog.get(u.library_id), u, opts)
        assert source == "vfd_estimate", props
        assert watts == pytest.approx(expected_10hp, abs=1e-6), props


@pytest.mark.parametrize(
    ("va_val", "expected_va"),
    [
        (5000, 5000.0),
        ("5000 VA", 5000.0),
        ("5,000 VA", 5000.0),
        ("5 kVA", 5000.0),
        ("5kVA", 5000.0),
        ("1,500 VA", 1500.0),
        ("1,5 kVA", 1500.0),
        ("0,5 kVA", 500.0),
        ("0,5 VA", 0.5),
    ],
)
def test_transformer_va_comma_and_kva_parsing(va_val, expected_va: float):
    """parse_va and transformer device_heat convert kVA and comma-formatted VA accurately."""

    assert parse_va(va_val) == pytest.approx(expected_va, abs=1e-6)

    opts = SizingOptions()
    s = Session.create("Transformer VA")
    t = s.place("iec.power.control_transformer", ref="T1", x=20, y=20, properties={"VA": va_val})
    watts, source = device_heat(s.catalog.get(t.library_id), t, opts)
    expected_w = loss_from_output(expected_va, opts.transformer_efficiency)
    assert source == "transformer_estimate"
    assert watts == pytest.approx(expected_w, abs=1e-6)


@pytest.mark.parametrize("va_val", [5000, "5000 VA", "5,000 VA", "5 kVA"])
def test_transformer_with_default_vfd_enclosure_heat_totals(va_val):
    """5000, 5000 VA, 5,000 VA, and 5 kVA match on heat totals, rise, ok, and cooling."""

    s = Session.create("Transformer + VFD")
    s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20)
    s.place("iec.power.control_transformer", ref="T1", x=80, y=20, properties={"VA": va_val})
    rec = s.recommend_enclosure()

    t1 = _device_row(rec, "T1")
    u1 = _device_row(rec, "U1")
    assert t1["source"] == "transformer_estimate"
    assert t1["watts"] == pytest.approx(263.16)
    assert u1["source"] == "vfd_estimate"
    assert u1["watts"] == pytest.approx(46.39)
    assert rec["heat"]["watts_known"] == pytest.approx(309.55)
    assert rec["heat"]["rise_k"] == pytest.approx(90.66)
    assert rec["heat"]["ok"] is False
    assert rec["heat"]["cooling"] == "fan_filter"


def test_psu_current_ma_matches_amps():
    """Supply current marked in mA converts to amps and matches the equivalent A rating."""

    opts = SizingOptions()
    s = Session.create("PSU mA")
    g_a = s.place("iec.power.psu_24v_5a", ref="G1", x=20, y=20, properties={"Iout": "5A"})
    g_ma = s.place("iec.power.psu_24v_5a", ref="G2", x=60, y=20, properties={"Iout": "5000 mA"})
    g_comma = s.place("iec.power.psu_24v_5a", ref="G3", x=100, y=20, properties={"Iout": "5,000 mA"})

    w_a, src_a = device_heat(s.catalog.get(g_a.library_id), g_a, opts)
    w_ma, src_ma = device_heat(s.catalog.get(g_ma.library_id), g_ma, opts)
    w_comma, src_comma = device_heat(s.catalog.get(g_comma.library_id), g_comma, opts)

    assert (src_a, src_ma, src_comma) == ("psu_estimate", "psu_estimate", "psu_estimate")
    assert w_ma == pytest.approx(w_a, abs=1e-6)
    assert w_comma == pytest.approx(w_a, abs=1e-6)


def test_explicit_heat_key_and_zero_precedence_preserved():
    """Explicit heat keys and numeric zero values retain precedence over fallback ratings."""

    opts = SizingOptions()
    s = Session.create("Precedence")

    u_zero_w = s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"watts": 0, "Pn": "7.5kW"})
    assert device_heat(s.catalog.get(u_zero_w.library_id), u_zero_w, opts) == (0.0, "library")

    u_explicit_w = s.place(
        "adc.ironhorse.es1_3a_n4", ref="U2", x=60, y=20, properties={"heat_w": "12.5 W"}
    )
    assert device_heat(s.catalog.get(u_explicit_w.library_id), u_explicit_w, opts) == (12.5, "library")

    u_zero_pn = s.place(
        "iec.drives.vfd_1k5", ref="U3", x=100, y=20, properties={"Pn": 0, "hp": "10 HP"}
    )
    assert device_heat(s.catalog.get(u_zero_pn.library_id), u_zero_pn, opts) == (0.0, "vfd_estimate")

    t_zero_va = s.place(
        "iec.power.control_transformer", ref="T1", x=140, y=20, properties={"VA": 0}
    )
    assert device_heat(s.catalog.get(t_zero_va.library_id), t_zero_va, opts) == (
        0.0,
        "transformer_estimate",
    )

    g_zero_i = s.place("iec.power.psu_24v_5a", ref="G1", x=180, y=20, properties={"Iout": 0})
    assert device_heat(s.catalog.get(g_zero_i.library_id), g_zero_i, opts) == (0.0, "psu_estimate")


@pytest.mark.parametrize(
    "bad_val",
    [
        -1,
        -0.5,
        "-5",
        "-5 kW",
        "- 5 kW",
        "-7500 W",
        "-10 HP",
        "-3/4 HP",
        "- 3/4 HP",
        "-1 1/2 HP",
        "-1-1/2 HP",
        "-\u00bd HP",
        "-5,000 VA",
        "-5 kVA",
        "\u22125 kW",
        "\u22123/4 HP",
        "\u22125,000 VA",
        True,
        False,
        None,
        "",
        "   ",
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "NaN kW",
        "NaN HP",
        "NaN VA",
        "inf",
        "inf kW",
        "-inf HP",
        "infinity kVA",
        "1/0",
        "1/0 HP",
        "0/0 HP",
        "1 1/0 HP",
        "1-1/0 HP",
        "3/00 HP",
        "1/0 kW",
        "1/0 VA",
        "1/0 kVA",
        "500 mW",
        "7500 mW",
        "500mW",
        "500 MW",
        "1/2/3 HP",
        "1.5/2 HP",
        "1/2.5 HP",
        "1-5 HP",
        "0.5-1.5 kW",
        "1/2-3/4 HP",
        ",500 VA",
        "1,2345 VA",
        "1,500,5 VA",
        "1,,500 VA",
        "1,5.2 kVA",
        "1.500,5 VA",
        "1.5.2 kW",
        "unreadable",
    ],
)
def test_invalid_ratings_are_rejected_across_parsers_and_device_heat(bad_val):
    """Negatives, booleans, nonfinite values, zero denominators, mW, and malformed ratings stay unknown."""

    assert parse_kw(bad_val) is None
    assert parse_hp(bad_val) is None
    assert parse_va(bad_val) is None
    assert parse_watts_value(bad_val) is None

    opts = SizingOptions()
    s = Session.create("Reject Bad")
    u_pn = s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"Pn": bad_val})
    assert device_heat(s.catalog.get(u_pn.library_id), u_pn, opts) == (None, "unknown")

    u_hp = s.place("iec.drives.vfd_1k5", ref="U2", x=60, y=20, properties={"Pn": "", "hp": bad_val})
    assert device_heat(s.catalog.get(u_hp.library_id), u_hp, opts) == (None, "unknown")

    t_va = s.place("iec.power.control_transformer", ref="T1", x=100, y=20, properties={"VA": bad_val})
    assert device_heat(s.catalog.get(t_va.library_id), t_va, opts) == (None, "unknown")


def test_va_and_watts_units_are_never_confused():
    """VA/kVA is never parsed as W/kW, and W/kW/mW is never parsed as VA/kVA."""

    assert parse_kw("5000 VA") is None
    assert parse_kw("5 kVA") is None
    assert parse_kw("500 mW") is None
    assert parse_watts_value("5000 VA") is None
    assert parse_watts_value("5 kVA") is None
    assert parse_watts_value("500 mW") is None
    assert parse_va("5000 W") is None
    assert parse_va("5 kW") is None
    assert parse_va("500 mW") is None
    assert parse_va("230VAC") is None
    assert parse_va("10 HP") is None

    opts = SizingOptions()
    s = Session.create("No Unit Confusion")
    u = s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"Pn": "5000 VA"})
    assert device_heat(s.catalog.get(u.library_id), u, opts) == (None, "unknown")

    u_mw = s.place("iec.drives.vfd_1k5", ref="U2", x=60, y=20, properties={"Pn": "7500 mW"})
    assert device_heat(s.catalog.get(u_mw.library_id), u_mw, opts) == (None, "unknown")

    t = s.place("iec.power.control_transformer", ref="T1", x=100, y=20, properties={"VA": "5000 W"})
    assert device_heat(s.catalog.get(t.library_id), t, opts) == (None, "unknown")


@pytest.mark.parametrize(
    ("library_id", "expected_source", "equivalent_props"),
    [
        (
            "iec.drives.vfd_1k5",
            "vfd_estimate",
            [
                {"Pn": 7.5},
                {"Pn": "7.5kW"},
                {"Pn": "7.5 kW"},
                {"Pn": "7,5 kW"},
                {"Pn": "7500 W"},
                {"Pn": "7,500 W"},
                {"Pn": "", "hp": "7.5 kW"},
                {"Pn": "", "hp": "7500 W"},
            ],
        ),
        (
            "iec.drives.vfd_1k5",
            "vfd_estimate",
            [
                {"Pn": "0.75hp"},
                {"Pn": "0.75 HP"},
                {"Pn": "3/4 HP"},
                {"Pn": "\u00be HP"},
                {"Pn": "", "hp": 0.75},
                {"Pn": "", "hp": "0.75"},
                {"Pn": "", "hp": "3/4"},
                {"Pn": "", "hp": "3/4 HP"},
            ],
        ),
        (
            "iec.drives.vfd_1k5",
            "vfd_estimate",
            [
                {"Pn": "1.5 HP"},
                {"Pn": "1 1/2 HP"},
                {"Pn": "1-1/2 HP"},
                {"Pn": "1\u00bd HP"},
                {"Pn": "", "hp": 1.5},
                {"Pn": "", "hp": "1 1/2"},
                {"Pn": "", "hp": "1-1/2"},
                {"Pn": "", "hp": "1 1/2 HP"},
                {"Pn": "", "hp": "1-1/2 HP"},
            ],
        ),
        (
            "iec.power.control_transformer",
            "transformer_estimate",
            [
                {"VA": 5000},
                {"VA": "5000"},
                {"VA": "5,000"},
                {"VA": "5000 VA"},
                {"VA": "5,000 VA"},
                {"VA": "5 kVA"},
                {"VA": "5kVA"},
                {"VA": "5,0 kVA"},
            ],
        ),
        (
            "iec.power.control_transformer",
            "transformer_estimate",
            [
                {"VA": 1500},
                {"VA": "1500 VA"},
                {"VA": "1,500 VA"},
                {"VA": "1.5 kVA"},
                {"VA": "1,5 kVA"},
            ],
        ),
        (
            "iec.power.psu_24v_5a",
            "psu_estimate",
            [
                {"Vout": "24VDC", "Iout": 5},
                {"Vout": "24VDC", "Iout": "5A"},
                {"Vout": "24VDC", "Iout": "5000 mA"},
                {"Vout": "24VDC", "Iout": "5,000 mA"},
            ],
        ),
    ],
)
def test_guard_equivalent_unit_and_comma_ratings_yield_identical_heat(
    library_id: str,
    expected_source: str,
    equivalent_props: list[dict],
):
    """Regression guard: equivalent ratings across units, fractions, and commas give identical heat."""

    opts = SizingOptions()
    s = Session.create("Equivalence Guard")
    baseline_watts: float | None = None
    for idx, props in enumerate(equivalent_props, start=1):
        comp = s.place(library_id, ref=f"D{idx}", x=20 * idx, y=20, properties=props)
        watts, source = device_heat(s.catalog.get(comp.library_id), comp, opts)
        assert source == expected_source, props
        assert watts is not None and watts > 0, props
        if baseline_watts is None:
            baseline_watts = watts
        else:
            assert watts == pytest.approx(baseline_watts, abs=1e-9), (props, watts, baseline_watts)


@pytest.mark.parametrize(
    ("parser", "raw", "forbidden_value"),
    [
        (parse_va, "5,000 VA", 0.0),
        (parse_va, "1,500 VA", 500.0),
        (parse_va, ",500 VA", 500.0),
        (parse_va, "1,2345 VA", 2345.0),
        (parse_va, "1,500,5 VA", 5.0),
        (parse_va, "1.500,5 VA", 5.0),
        (parse_va, "1,,500 VA", 500.0),
        (parse_hp, "3/4 HP", 4.0),
        (parse_hp, "1 1/2 HP", 0.5),
        (parse_hp, "1-1/2 HP", 0.5),
        (parse_hp, "1/0 HP", 0.0),
        (parse_kw, "1,500 W", 0.5),
        (parse_kw, ",500 W", 0.5),
        (parse_kw, "1.5.2 kW", 2.0),
        (parse_kw, "7500 mW", 7.5),
    ],
)
def test_guard_never_returns_trailing_partial_match_after_delimiter(parser, raw: str, forbidden_value: float):
    """Regression guard: numeric parsing never starts after a comma, dot, or slash to read tail digits."""

    parsed = parser(raw)
    assert parsed != pytest.approx(forbidden_value, abs=1e-9), (parser.__name__, raw, parsed)
