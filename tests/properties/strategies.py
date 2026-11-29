"""Reusable Hypothesis strategies built on real PanelCAD models and catalogs."""

from __future__ import annotations

import math
from typing import Any

from hypothesis import strategies as st

from panelcad.api.session import Session
from panelcad.core.models import Component, Wire

# Verified NEMA and IEC catalog IDs with their exact left/right pin pairs.
NEMA_CONTACTS: tuple[tuple[str, str, str], ...] = (
    ("nema.operators.pb_no", "3", "4"),
    ("nema.operators.pb_nc", "1", "2"),
    ("nema.operators.estop", "1", "2"),
    ("nema.operators.selector_no", "3", "4"),
    ("nema.contactors.aux_no", "3", "4"),
    ("nema.timers.contact_notc", "3", "4"),
    ("nema.timers.contact_ncto", "1", "2"),
)

NEMA_LOADS: tuple[tuple[str, str, str], ...] = (
    ("nema.contactors.coil", "A1", "A2"),
    ("nema.relays.cr", "A1", "A2"),
    ("nema.operators.pilot_light", "X1", "X2"),
    ("nema.timers.off_delay", "A1", "A2"),
)

IEC_CONTACTS: tuple[tuple[str, str, str], ...] = (
    ("iec.operators.pb_no", "13", "14"),
    ("iec.contactors.aux_no", "13", "14"),
    ("iec.operators.selector_no", "13", "14"),
    ("iec.timers.contact_notc", "15", "18"),
    ("iec.timers.contact_ncto", "15", "16"),
)

IEC_LOADS: tuple[tuple[str, str, str], ...] = (
    ("iec.contactors.coil", "A1", "A2"),
    ("iec.relays.cr", "A1", "A2"),
    ("iec.operators.pilot_light", "X1", "X2"),
    ("iec.timers.off_delay", "A1", "A2"),
)

QUESTION_MARK_TAGS = st.sampled_from(["?", "??", "???", "?1", "?PB1", "?K1", " ? ", "?M1-13", ""])

VALID_NEMA_TAGS = st.sampled_from(["PB1", "PB2", "PB3", "ES1", "CR1", "CR2", "M1", "M2", "PL1", "PL2", "TR1", "FU1", "OL1"])

IEC_ASPECT_TAGS = st.sampled_from(["-K1", "-K2", "-S1", "-Q1", "-F1", "-X1:3", "-X2-4", "=A1-K1", "K1:14", "KA1-14", "TR1-13", "OL1-95"])

RAIL_NAME_TAGS = st.sampled_from(["L1", "L2", "L3", "24V", "0V", "X1", "X2", "PE", "GND"])

NON_FINITE_FLOATS = st.sampled_from([float("nan"), float("inf"), float("-inf"), "nan", "inf", "-inf", ".nan", ".inf", "-.inf"])

WIRE_NUMBERS = st.sampled_from(["101", "102", "103", "104", "107", "108", "109", "201", "W101", "101A", "2-15", "1"])

VOLTAGE_BANDS_120 = st.sampled_from([110, 115, 120, 110.0, 115.0, 120.0])
VOLTAGE_BANDS_240 = st.sampled_from([220, 230, 240, 220.0, 230.0, 240.0])


@st.composite
def nema_ladder_spec(draw: st.DrawFn, min_rungs: int = 1, max_rungs: int = 4) -> dict[str, Any]:
    """Generate a valid parameterized NEMA control ladder specification."""
    n_rungs = draw(st.integers(min_value=min_rungs, max_value=max_rungs))
    rungs: list[dict[str, Any]] = []
    for idx in range(n_rungs):
        n_contacts = draw(st.integers(min_value=1, max_value=3))
        contacts = [draw(st.sampled_from(NEMA_CONTACTS)) for _ in range(n_contacts)]
        load = draw(st.sampled_from(NEMA_LOADS))
        seal_in = draw(st.booleans()) if n_contacts >= 1 else False
        rungs.append({
            "index": idx + 1,
            "contacts": contacts,
            "load": load,
            "seal_in": seal_in,
        })
    return {
        "standard": "NEMA/ANSI",
        "rungs": rungs,
        "include_transformer": draw(st.booleans()),
        "include_sec_fuse": draw(st.booleans()),
    }


def build_nema_ladder_session(spec: dict[str, Any], name: str = "PropLadder") -> Session:
    """Materialize a NEMA ladder Session from ``nema_ladder_spec``."""
    session = Session.create(name)
    sheet = session.sheet()
    sheet.drawing_style = "ladder"
    sheet.rails = ["L1", "L2"]
    session.project.title_block.standard = "NEMA/ANSI"
    session.project.title_block.drawing_style = "ladder"

    comp_counts: dict[str, int] = {}
    wire_counter = 100

    def next_ref(prefix: str) -> str:
        comp_counts[prefix] = comp_counts.get(prefix, 0) + 1
        return f"{prefix}{comp_counts[prefix]}"

    for r_idx, rung in enumerate(spec["rungs"]):
        y = 40.0 + r_idx * 36.0
        x = 55.0
        rung_refs: list[tuple[str, str, str]] = []
        for lib_id, p_left, p_right in rung["contacts"]:
            prefix = "PB" if "pb" in lib_id else "ES" if "estop" in lib_id else "TR" if "timer" in lib_id else "CR"
            ref = next_ref(prefix)
            session.place(lib_id, ref=ref, x=x, y=y)
            rung_refs.append((ref, p_left, p_right))
            x += 42.0

        load_lib, l_left, l_right = rung["load"]
        l_prefix = "PL" if "pilot" in load_lib else "TR" if "timer" in load_lib else "CR"
        load_ref = next_ref(l_prefix)
        session.place(load_lib, ref=load_ref, x=320.0, y=y)

        # Wire left rail -> contacts -> load -> right rail
        first_ref, first_l, _ = rung_refs[0]
        wire_counter += 1
        session.wire("L1", f"{first_ref}.{first_l}", number=str(wire_counter))

        for i in range(len(rung_refs) - 1):
            a_ref, _, a_r = rung_refs[i]
            b_ref, b_l, _ = rung_refs[i + 1]
            wire_counter += 1
            session.wire(f"{a_ref}.{a_r}", f"{b_ref}.{b_l}", number=str(wire_counter))

        last_ref, _, last_r = rung_refs[-1]
        wire_counter += 1
        session.wire(f"{last_ref}.{last_r}", f"{load_ref}.{l_left}", number=str(wire_counter))
        wire_counter += 1
        session.wire(f"{load_ref}.{l_right}", "L2", number=str(wire_counter))

        if rung.get("seal_in") and rung_refs:
            seal_ref = next_ref("CR")
            session.place("nema.contactors.aux_no", ref=seal_ref, x=55.0, y=y + 18.0)
            session.wire("L1", f"{seal_ref}.3", number="101")
            session.wire(f"{seal_ref}.4", f"{first_ref}.{rung_refs[0][2]}", number=str(wire_counter - 1))

    return session


@st.composite
def iec_ladder_spec(draw: st.DrawFn, min_rungs: int = 1, max_rungs: int = 3) -> dict[str, Any]:
    """Generate a valid parameterized IEC control schematic specification."""
    n_rungs = draw(st.integers(min_value=min_rungs, max_value=max_rungs))
    rungs = []
    for idx in range(n_rungs):
        contact = draw(st.sampled_from(IEC_CONTACTS))
        load = draw(st.sampled_from(IEC_LOADS))
        rungs.append({"index": idx + 1, "contact": contact, "load": load})
    return {"standard": "IEC", "rungs": rungs}


def build_iec_ladder_session(spec: dict[str, Any], name: str = "PropIEC") -> Session:
    """Materialize an IEC control Session from ``iec_ladder_spec``."""
    session = Session.create(name)
    sheet = session.sheet()
    sheet.drawing_style = "iec"
    sheet.rails = ["24V", "0V"]
    session.project.title_block.standard = "IEC"
    session.project.title_block.drawing_style = "iec"

    for idx, rung in enumerate(spec["rungs"]):
        x = 60.0 + idx * 70.0
        c_lib, c_in, c_out = rung["contact"]
        l_lib, l_in, l_out = rung["load"]
        c_ref = f"-S{idx + 1}"
        l_ref = f"-K{idx + 1}" if "pilot" not in l_lib else f"-H{idx + 1}"
        session.place(c_lib, ref=c_ref, x=x, y=55.0)
        session.place(l_lib, ref=l_ref, x=x, y=130.0)
        session.wire("24V", f"{c_ref}.{c_in}", number=f"24V")
        session.wire(f"{c_ref}.{c_out}", f"{l_ref}.{l_in}", number=str(idx + 1))
        session.wire(f"{l_ref}.{l_out}", "0V", number="0V")

    return session


@st.composite
def enclosure_dims_mm(draw: st.DrawFn) -> tuple[float, float, float]:
    """Generate realistic NEMA/IEC panel enclosure dimensions (W, H, D mm)."""
    w = draw(st.floats(min_value=400.0, max_value=1200.0, allow_nan=False, allow_infinity=False))
    h = draw(st.floats(min_value=400.0, max_value=1500.0, allow_nan=False, allow_infinity=False))
    d = draw(st.floats(min_value=150.0, max_value=400.0, allow_nan=False, allow_infinity=False))
    return (round(w, 1), round(h, 1), round(d, 1))


@st.composite
def confirmed_part_footprint(draw: st.DrawFn) -> tuple[float, float, float, str]:
    """Generate valid confirmed part dimensions (W, H, D mm, mount)."""
    w = draw(st.floats(min_value=12.0, max_value=120.0, allow_nan=False, allow_infinity=False))
    h = draw(st.floats(min_value=40.0, max_value=130.0, allow_nan=False, allow_infinity=False))
    d = draw(st.floats(min_value=40.0, max_value=150.0, allow_nan=False, allow_infinity=False))
    mount = draw(st.sampled_from(["din_rail", "panel"]))
    return (round(w, 1), round(h, 1), round(d, 1), mount)


@st.composite
def quarter_scores_matrix(draw: st.DrawFn) -> dict[int, float]:
    """Generate 4-quarter OCR score dictionaries {0, 90, 180, 270}."""
    return {
        0: draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)),
        90: draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)),
        180: draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)),
        270: draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)),
    }


def is_finite_positive(val: Any) -> bool:
    """Return True iff val is a finite positive number."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and num > 0.0
