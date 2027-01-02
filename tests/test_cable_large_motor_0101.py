"""Regression tests for field cable gauge sizing on large NEMA and IEC motors."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.cables import pull_rows, schedule_row


def _place_terminal(session: Session, ref: str, y: float, *, strip: str, terminal: str) -> None:
    library = "iec.terminals.pe_4" if terminal.upper() in {"G", "PE"} else "iec.terminals.x_2p5"
    session.place(
        library,
        ref=ref,
        x=180,
        y=y,
        properties={"strip": strip, "terminal": terminal},
        snap=False,
    )


def _motor_strip(
    *,
    standard: str = "NEMA/ANSI",
    fla: float | None = None,
    wire_gauges: tuple[str | None, str | None, str | None] | None = None,
    device_wire_size: str | None = None,
) -> Session:
    session = Session.create("Large motor cable sizing")
    session.project.title_block.standard = standard
    iec = standard == "IEC"
    motor_lib = "iec.loads.motor_3ph" if iec else "nema.loads.motor_3ph"
    pins = ("U1", "V1", "W1") if iec else ("T1", "T2", "T3")
    strip = "X1" if iec else "TB1"
    ground_term = "PE" if iec else "G"

    session.place(motor_lib, ref="M1", x=280, y=40, snap=False)
    motor = session.sheet().component("M1")
    if fla is not None:
        motor.properties["FLA"] = fla
    if device_wire_size is not None:
        motor.properties["wire_size"] = device_wire_size

    for index, pin in enumerate(pins, start=1):
        ref = f"{strip}-{index}"
        _place_terminal(session, ref, 20 + index * 16, strip=strip, terminal=str(index))
        gauge = None if wire_gauges is None else wire_gauges[index - 1]
        session.wire(f"{ref}.B", f"M1.{pin}", gauge=gauge)
    _place_terminal(session, f"{strip}-{ground_term}", 90, strip=strip, terminal=ground_term)
    return session


def _assert_single_cable_and_pull(session: Session, expected_type: str, expected_gauge: str) -> None:
    assert len(session.project.cables) == 1
    cable = session.project.cables[0]
    assert cable.cable_type == expected_type
    assert cable.gauge == expected_gauge

    sched = schedule_row(cable)
    assert sched["cable_type"] == expected_type
    assert sched["gauge"] == expected_gauge

    pulls = pull_rows(session.project)
    assert len(pulls) == 1
    assert pulls[0]["cable_type"] == expected_type
    assert pulls[0]["gauge"] == expected_gauge


@pytest.mark.parametrize(
    ("fla", "expected_type", "expected_gauge"),
    [
        (7.6, "3C+G #14 TC-ER", "#14"),
        (65, "3C+G #4 TC-ER", "#4"),
        (76, "3C+G #4 TC-ER", "#4"),
        (77, "3C+G #3 TC-ER", "#3"),
        (81, "3C+G #2 TC-ER", "#2"),
        (96, "3C+G #1 TC-ER", "#1"),
        (105, "3C+G 1/0 AWG TC-ER", "1/0 AWG"),
        (124, "3C+G 2/0 AWG TC-ER", "2/0 AWG"),
        (156, "3C+G 3/0 AWG TC-ER", "3/0 AWG"),
        (180, "3C+G 4/0 AWG TC-ER", "4/0 AWG"),
        (200, "3C+G 250 kcmil TC-ER", "250 kcmil"),
        (304, "3C+G 500 kcmil TC-ER", "500 kcmil"),
        (305, "3C+G TC-ER", ""),
        (320, "3C+G TC-ER", ""),
    ],
)
def test_nema_large_motor_boundary_gauges(fla: float, expected_type: str, expected_gauge: str) -> None:
    session = _motor_strip(standard="NEMA/ANSI", fla=fla)
    result = session.propose_cables()
    assert result["count"] == 1
    _assert_single_cable_and_pull(session, expected_type, expected_gauge)


@pytest.mark.parametrize(
    ("fla", "expected_type", "expected_gauge"),
    [
        (7.6, "3C+G 2.5 mm² TC-ER", "2.5 mm²"),
        (21, "3C+G 4 mm² TC-ER", "4 mm²"),
        (65, "3C+G 25 mm² TC-ER", "25 mm²"),
        (80.8, "3C+G 25 mm² TC-ER", "25 mm²"),
        (80.9, "3C+G TC-ER", ""),
        (81, "3C+G TC-ER", ""),
        (96, "3C+G TC-ER", ""),
        (124, "3C+G TC-ER", ""),
    ],
)
def test_iec_large_motor_boundary_gauges(fla: float, expected_type: str, expected_gauge: str) -> None:
    session = _motor_strip(standard="IEC", fla=fla)
    result = session.propose_cables()
    assert result["count"] == 1
    _assert_single_cable_and_pull(session, expected_type, expected_gauge)


@pytest.mark.parametrize("standard", ["NEMA/ANSI", "IEC"])
def test_missing_fla_leaves_gauge_blank(standard: str) -> None:
    session = _motor_strip(standard=standard, fla=None)
    result = session.propose_cables()
    assert result["count"] == 1
    _assert_single_cable_and_pull(session, "3C+G TC-ER", "")


def test_explicit_wire_and_device_gauges_are_preserved() -> None:
    nema_wire = _motor_strip(
        standard="NEMA/ANSI",
        fla=7.6,
        wire_gauges=("2/0 AWG", "2/0 AWG", "2/0 AWG"),
    )
    nema_wire.propose_cables()
    _assert_single_cable_and_pull(nema_wire, "3C+G 2/0 AWG TC-ER", "2/0 AWG")

    nema_kcmil = _motor_strip(
        standard="NEMA/ANSI",
        fla=320,
        wire_gauges=("250 kcmil", "250 kcmil", "250 kcmil"),
    )
    nema_kcmil.propose_cables()
    _assert_single_cable_and_pull(nema_kcmil, "3C+G 250 kcmil TC-ER", "250 kcmil")

    iec_wire = _motor_strip(
        standard="IEC",
        fla=124,
        wire_gauges=("35 mm²", "35 mm²", "35 mm²"),
    )
    iec_wire.propose_cables()
    _assert_single_cable_and_pull(iec_wire, "3C+G 35 mm² TC-ER", "35 mm²")

    device_prop = _motor_strip(
        standard="NEMA/ANSI",
        fla=124,
        device_wire_size="#6",
    )
    device_prop.propose_cables()
    _assert_single_cable_and_pull(device_prop, "3C+G #6 TC-ER", "#6")


def test_replacement_proposal_updates_gauge_when_motor_fla_changes() -> None:
    nema = _motor_strip(standard="NEMA/ANSI", fla=7.6)
    nema.propose_cables()
    _assert_single_cable_and_pull(nema, "3C+G #14 TC-ER", "#14")

    nema.sheet().component("M1").properties["FLA"] = 124
    nema.propose_cables(replace=True)
    _assert_single_cable_and_pull(nema, "3C+G 2/0 AWG TC-ER", "2/0 AWG")

    nema.sheet().component("M1").properties["FLA"] = 200
    nema.propose_cables(replace=True)
    _assert_single_cable_and_pull(nema, "3C+G 250 kcmil TC-ER", "250 kcmil")

    nema.sheet().component("M1").properties["FLA"] = 320
    nema.propose_cables(replace=True)
    _assert_single_cable_and_pull(nema, "3C+G TC-ER", "")

    iec = _motor_strip(standard="IEC", fla=80.8)
    iec.propose_cables()
    _assert_single_cable_and_pull(iec, "3C+G 25 mm² TC-ER", "25 mm²")

    iec.sheet().component("M1").properties["FLA"] = 124
    iec.propose_cables(replace=True)
    _assert_single_cable_and_pull(iec, "3C+G TC-ER", "")

    iec.sheet().component("M1").properties["FLA"] = 7.6
    iec.propose_cables(replace=True)
    _assert_single_cable_and_pull(iec, "3C+G 2.5 mm² TC-ER", "2.5 mm²")


@pytest.mark.parametrize(
    ("standard", "fla", "expected_type", "expected_gauge"),
    [
        ("NEMA/ANSI", 124, "3C+G 2/0 AWG TC-ER", "2/0 AWG"),
        ("NEMA/ANSI", 200, "3C+G 250 kcmil TC-ER", "250 kcmil"),
        ("NEMA/ANSI", 320, "3C+G TC-ER", ""),
        ("IEC", 124, "3C+G TC-ER", ""),
    ],
)
def test_save_and_reopen_preserves_proposed_gauge(
    tmp_path: Path,
    standard: str,
    fla: float,
    expected_type: str,
    expected_gauge: str,
) -> None:
    session = _motor_strip(standard=standard, fla=fla)
    session.propose_cables()
    _assert_single_cable_and_pull(session, expected_type, expected_gauge)

    path = tmp_path / f"motor_{standard.lower().replace('/', '_')}_{fla}.pcad.yaml"
    session.save(path)

    reopened = Session.open(path)
    _assert_single_cable_and_pull(reopened, expected_type, expected_gauge)
