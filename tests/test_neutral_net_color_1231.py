"""Regression tests for propagating neutral conductor color across wire networks."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest

from panelcad import Session

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "panels"


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.parametrize(
    ("example_file", "neutral_number"),
    [
        ("01_dol_motor_starter.pcad.yaml", "100N"),
        ("02_vfd_plc_conveyor_panel.pcad.yaml", "120N"),
        ("03_booster_pump_control_panel.pcad.yaml", "100N"),
    ],
)
def test_panel_examples_neutral_wire_color_consistent_iec_and_nema(
    tmp_path: Path,
    example_file: str,
    neutral_number: str,
) -> None:
    """Examples 01, 02, and 03 resolve all neutral segments to BU (IEC) and WH (NEMA)."""

    src = EXAMPLES_DIR / example_file
    assert src.is_file()

    # 1. Shipped IEC example
    iec_session = Session.open(src)
    iec_ft = [row for row in iec_session.from_to_rows() if row["wire_number"] == neutral_number]
    assert len(iec_ft) >= 2
    assert all(row["color"] == "BU" for row in iec_ft), iec_ft

    iec_wl = [row for row in iec_session.wire_list_rows() if row["number"] == neutral_number]
    assert len(iec_wl) >= 2
    assert all(row["color"] == "BU" for row in iec_wl), iec_wl

    iec_wires_csv = tmp_path / f"{example_file}.iec.wires.csv"
    iec_session.export_wire_list(iec_wires_csv)
    iec_csv_rows = [row for row in _read_csv_rows(iec_wires_csv) if row["number"] == neutral_number]
    assert len(iec_csv_rows) == len(iec_wl)
    assert all(row["color"] == "BU" for row in iec_csv_rows), iec_csv_rows

    iec_markers_csv = tmp_path / f"{example_file}.iec.markers.csv"
    iec_session.export_wire_markers(iec_markers_csv, target="generic")
    iec_markers = [row for row in _read_csv_rows(iec_markers_csv) if row["text"] == neutral_number]
    assert len(iec_markers) == 2 * len(iec_ft)
    assert all(row["color"] == "BU" for row in iec_markers), iec_markers

    # 2. Copy to temp directory before converting IEC -> NEMA
    copied = tmp_path / example_file
    shutil.copy2(src, copied)
    nema_out = tmp_path / f"nema_{example_file}"
    conv_session = Session.open(copied)
    result = conv_session.convert_standard("nema", out=nema_out)
    assert result["done"] is True

    nema_session = Session.open(nema_out)
    nema_ft = [row for row in nema_session.from_to_rows() if row["wire_number"] == neutral_number]
    assert len(nema_ft) >= 2
    assert all(row["color"] == "WH" for row in nema_ft), nema_ft

    nema_wl = [row for row in nema_session.wire_list_rows() if row["number"] == neutral_number]
    assert len(nema_wl) >= 2
    assert all(row["color"] == "WH" for row in nema_wl), nema_wl

    nema_wires_csv = tmp_path / f"{example_file}.nema.wires.csv"
    nema_session.export_wire_list(nema_wires_csv)
    nema_csv_rows = [row for row in _read_csv_rows(nema_wires_csv) if row["number"] == neutral_number]
    assert len(nema_csv_rows) == len(nema_wl)
    assert all(row["color"] == "WH" for row in nema_csv_rows), nema_csv_rows

    nema_markers_csv = tmp_path / f"{example_file}.nema.markers.csv"
    nema_session.export_wire_markers(nema_markers_csv, target="generic")
    nema_markers = [row for row in _read_csv_rows(nema_markers_csv) if row["text"] == neutral_number]
    assert len(nema_markers) == 2 * len(nema_ft)
    assert all(row["color"] == "WH" for row in nema_markers), nema_markers


@pytest.mark.parametrize(("standard", "expected_color"), [("IEC", "BU"), ("NEMA/ANSI", "WH")])
def test_multihop_terminal_chain_propagates_neutral_color(
    tmp_path: Path,
    standard: str,
    expected_color: str,
) -> None:
    """Multi-hop terminal chain T1:X2 -> X1:3 -> X1:4 -> G1:N propagates neutral color to all hops."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Multi-Hop Neutral {standard}")
    session.set_title_block(standard=standard)
    session.set_net_wire_spec("control", color="RD")
    session.set_net_wire_spec("*", color="GY")

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"secondary": "120V"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-3", x=120, y=40)
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-4", x=200, y=40)
    session.place(f"{prefix}.power.psu_24v_5a", ref="G1", x=280, y=40)

    w1 = session.wire("T1.X2", "X1-3.A", number="100N")
    w2 = session.wire("X1-3.B", "X1-4.A", number="100N")
    w3 = session.wire("X1-4.B", "G1.N", number="100N")

    wl_by_id = {row["wire"]: row for row in session.wire_list_rows()}
    assert wl_by_id[w1.id]["color"] == expected_color
    assert wl_by_id[w2.id]["color"] == expected_color
    assert wl_by_id[w3.id]["color"] == expected_color

    ft_rows = session.from_to_rows()
    assert len(ft_rows) == 3
    assert all(row["color"] == expected_color for row in ft_rows), ft_rows

    markers_csv = tmp_path / f"multihop_{prefix}.csv"
    session.export_wire_markers(markers_csv, target="generic")
    marker_rows = _read_csv_rows(markers_csv)
    assert len(marker_rows) == 6
    assert all(row["color"] == expected_color for row in marker_rows), marker_rows


@pytest.mark.parametrize(("standard", "expected_color"), [("IEC", "BU"), ("NEMA/ANSI", "WH")])
def test_offpage_link_propagates_neutral_color_across_sheets(
    tmp_path: Path,
    standard: str,
    expected_color: str,
) -> None:
    """Neutral status propagates across sheets joined by an off-page link."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Offpage Neutral {standard}")
    session.set_title_block(standard=standard)

    s1 = session.project.sheets[0]
    s1.id = "power"
    s2 = session.add_sheet("supply", title="Supply", kind="schematic", make_active=False)

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        sheet_id=s1.id,
        properties={"secondary": "120V"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-3", x=120, y=40, sheet_id=s1.id)
    session.place(
        "iec.connection.offpage",
        ref="OP1",
        x=200,
        y=40,
        sheet_id=s1.id,
        properties={"link": "NEUT_120"},
    )
    w1 = session.wire("T1.X2", "X1-3.A", number="100N", sheet_id=s1.id)
    w2 = session.wire("X1-3.B", "OP1.A", number="100N", sheet_id=s1.id)

    session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=40,
        y=40,
        sheet_id=s2.id,
        properties={"link": "NEUT_120"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-4", x=120, y=40, sheet_id=s2.id)
    session.place(f"{prefix}.power.psu_24v_5a", ref="G1", x=200, y=40, sheet_id=s2.id)
    w3 = session.wire("OP2.A", "X1-4.A", number="100N", sheet_id=s2.id)
    w4 = session.wire("X1-4.B", "G1.N", number="100N", sheet_id=s2.id)

    wl_by_id = {row["wire"]: row for row in session.wire_list_rows()}
    for wire in (w1, w2, w3, w4):
        assert wl_by_id[wire.id]["color"] == expected_color, wl_by_id[wire.id]

    ft_rows = session.from_to_rows()
    assert len(ft_rows) == 3
    assert all(row["color"] == expected_color for row in ft_rows), ft_rows

    markers_csv = tmp_path / f"offpage_{prefix}.csv"
    session.export_wire_markers(markers_csv, target="generic")
    marker_rows = _read_csv_rows(markers_csv)
    assert len(marker_rows) == 6
    assert all(row["color"] == expected_color for row in marker_rows), marker_rows


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_ungrounded_x2_return_without_neutral_stays_tbd(standard: str) -> None:
    """An ungrounded transformer X2 return with no N pin and no neutral token stays TBD."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Ungrounded X2 {standard}")
    session.set_title_block(standard=standard)

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"secondary": "120V"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-3", x=120, y=40)
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-4", x=200, y=40)
    session.place(f"{prefix}.operators.pilot_light", ref="H1", x=280, y=40)

    w_hot = session.wire("T1.X1", "H1.X1", net="120VAC_X1", number="101")
    w_ret_1 = session.wire("T1.X2", "X1-3.A", net="120VAC_X2", number="X2")
    w_ret_2 = session.wire("X1-3.B", "X1-4.A", net="120VAC_X2", number="X2")
    w_ret_3 = session.wire("X1-4.B", "H1.X2", net="120VAC_X2", number="X2")

    wl_by_id = {row["wire"]: row for row in session.wire_list_rows()}
    assert wl_by_id[w_hot.id]["color"] == "RD"
    assert wl_by_id[w_ret_1.id]["color"] == "TBD"
    assert wl_by_id[w_ret_2.id]["color"] == "TBD"
    assert wl_by_id[w_ret_3.id]["color"] == "TBD"

    ft_ret = [row for row in session.from_to_rows() if row["wire_number"] == "X2"]
    assert len(ft_ret) == 3
    assert all(row["color"] == "TBD" for row in ft_ret), ft_ret

    markers_ret = [row for row in session.wire_marker_rows() if row["text"] == "X2"]
    assert len(markers_ret) == 6
    assert all(row["color"] == "TBD" for row in markers_ret), markers_ret


@pytest.mark.parametrize(("standard", "expected_neutral"), [("IEC", "BU"), ("NEMA/ANSI", "WH")])
def test_explicit_wire_color_override_wins_over_propagated_neutral(
    standard: str,
    expected_neutral: str,
) -> None:
    """Explicit wire colors win over propagated neutral color while uncolored hops stay neutral."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"Neutral Overrides {standard}")
    session.set_title_block(standard=standard)

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"secondary": "120V"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-3", x=120, y=40)
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-4", x=200, y=40)
    session.place(f"{prefix}.power.psu_24v_5a", ref="G1", x=280, y=40)

    w_override_x2 = session.wire("T1.X2", "X1-3.A", number="100N", color="GY")
    w_mid = session.wire("X1-3.B", "X1-4.A", number="100N")
    w_n_pin = session.wire("X1-4.B", "G1.N", number="100N", color="OG")

    wl_by_id = {row["wire"]: row for row in session.wire_list_rows()}
    assert wl_by_id[w_override_x2.id]["color"] == "GY"
    assert wl_by_id[w_mid.id]["color"] == expected_neutral
    assert wl_by_id[w_n_pin.id]["color"] == "OG"

    ft_by_ends = {tuple(sorted((row["from"], row["to"]))): row for row in session.from_to_rows()}
    assert ft_by_ends[tuple(sorted(("T1:X2", "X1:3")))]["color"] == "GY"
    assert ft_by_ends[tuple(sorted(("X1:3", "X1:4")))]["color"] == expected_neutral
    assert ft_by_ends[tuple(sorted(("X1:4", "G1:N")))]["color"] == "OG"

    markers_by_end = {
        (row["text"], f"{row['device']}:{row['pin']}", row["color"]) for row in session.wire_marker_rows()
    }
    assert ("100N", "T1:X2", "GY") in markers_by_end
    assert ("100N", "X1:4", expected_neutral) in markers_by_end
    assert ("100N", "G1:N", "OG") in markers_by_end


@pytest.mark.parametrize(("standard", "expected_neutral"), [("IEC", "BU"), ("NEMA/ANSI", "WH")])
def test_pe_classification_keeps_priority_on_neutral_network(
    standard: str,
    expected_neutral: str,
) -> None:
    """Protective earth keeps GN/YE priority even when bonded to a neutral network."""

    prefix = "iec" if standard == "IEC" else "nema"
    session = Session.create(f"PE Priority {standard}")
    session.set_title_block(standard=standard)

    session.place(
        f"{prefix}.power.control_transformer",
        ref="T1",
        x=40,
        y=40,
        properties={"secondary": "120V"},
    )
    session.place(f"{prefix}.terminals.x_2p5", ref="X1-3", x=120, y=40)
    session.place(f"{prefix}.power.psu_24v_5a", ref="G1", x=220, y=40)
    session.place(f"{prefix}.connection.ground", ref="PE1", x=120, y=120)

    w_seg1 = session.wire("T1.X2", "X1-3.A", number="100N")
    w_seg2 = session.wire("X1-3.B", "G1.N", number="100N")
    w_pe_bond = session.wire("G1.N", "PE1.A", number="PE")

    wl_by_id = {row["wire"]: row for row in session.wire_list_rows()}
    assert wl_by_id[w_seg1.id]["color"] == expected_neutral
    assert wl_by_id[w_seg2.id]["color"] == expected_neutral
    assert wl_by_id[w_pe_bond.id]["color"] == "GN/YE"

    ft_by_ends = {tuple(sorted((row["from"], row["to"]))): row for row in session.from_to_rows()}
    assert ft_by_ends[tuple(sorted(("T1:X2", "X1:3")))]["color"] == expected_neutral
    assert ft_by_ends[tuple(sorted(("X1:3", "G1:N")))]["color"] == expected_neutral
    assert ft_by_ends[tuple(sorted(("G1:N", "PE1:A")))]["color"] == "GN/YE"
