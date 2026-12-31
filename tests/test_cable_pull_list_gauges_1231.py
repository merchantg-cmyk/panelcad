"""Regression tests for cable pull-list grouping by gauge, conductors, and shield."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.cables import PULL_COLUMNS, pull_length, pull_rows
from panelcad.core.coerce import format_fixed
from panelcad.core.models import Cable
from panelcad.examples.panels import EXAMPLE_PANELS, example_panel_path
from panelcad.render.print_package import extract_pdf_text


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def _motor_strip_session(*, standard: str) -> Session:
    session = Session.create(f"Motor Panel ({standard})")
    session.project.title_block.standard = standard
    unit = "m" if standard == "IEC" else "ft"
    gauge = "2.5 mm²" if standard == "IEC" else "#14"
    for motor_idx in (1, 2):
        motor_ref = f"M{motor_idx}"
        strip = f"TB{motor_idx}"
        y_base = 20 + (motor_idx - 1) * 100
        session.place("nema.loads.motor_3ph", ref=motor_ref, x=280, y=y_base + 20, snap=False)
        for pin_idx, pin in enumerate(("T1", "T2", "T3"), start=1):
            tref = f"{strip}-{pin_idx}"
            session.place(
                "iec.terminals.x_2p5",
                ref=tref,
                x=180,
                y=y_base + pin_idx * 16,
                properties={"strip": strip, "terminal": str(pin_idx)},
                snap=False,
            )
            session.wire(f"{tref}.B", f"{motor_ref}.{pin}", gauge=gauge)
        session.place(
            "iec.terminals.pe_4",
            ref=f"{strip}-G",
            x=180,
            y=y_base + 68,
            properties={"strip": strip, "terminal": "G"},
            snap=False,
        )
    session.propose_cables()
    for cable in session.project.cables:
        assert cable.length_unit == unit
    return session


def test_same_cable_type_splits_by_gauge_conductors_and_shield() -> None:
    session = Session.create("SOOW Split")
    session.add_cable(
        tag="W101",
        to_device="M1",
        to_kind="motor",
        cable_type="SOOW",
        gauge="#14",
        conductors=3,
        shield=False,
        length=30,
        slack_pct=10,
        length_unit="ft",
    )
    session.add_cable(
        tag="W102",
        to_device="M2",
        to_kind="motor",
        cable_type="SOOW",
        gauge="#10",
        conductors=4,
        shield=False,
        length=70,
        slack_pct=10,
        length_unit="ft",
    )
    session.add_cable(
        tag="W103",
        to_device="M3",
        to_kind="motor",
        cable_type="SOOW",
        gauge="#14",
        conductors=4,
        shield=False,
        length=45,
        slack_pct=0,
        length_unit="ft",
    )
    session.add_cable(
        tag="W104",
        to_device="M4",
        to_kind="motor",
        cable_type="SOOW",
        gauge="#14",
        conductors=4,
        shield=True,
        length=55,
        slack_pct=0,
        length_unit="ft",
    )
    session.add_cable(
        tag="W105",
        to_device="M5",
        to_kind="motor",
        cable_type="SOOW",
        gauge="",
        conductors=3,
        shield=False,
        length=20,
        slack_pct=0,
        length_unit="ft",
    )

    rows = pull_rows(session.project)
    assert [tuple(row.keys()) for row in rows] == [PULL_COLUMNS] * 5
    assert rows == [
        {
            "cable_type": "SOOW",
            "gauge": "#14",
            "cables": "1",
            "unit": "ft",
            "run_length": "30",
            "pull_length": "33",
            "missing_length": "",
        },
        {
            "cable_type": "SOOW",
            "gauge": "#10",
            "cables": "1",
            "unit": "ft",
            "run_length": "70",
            "pull_length": "77",
            "missing_length": "",
        },
        {
            "cable_type": "SOOW",
            "gauge": "#14",
            "cables": "1",
            "unit": "ft",
            "run_length": "45",
            "pull_length": "45",
            "missing_length": "",
        },
        {
            "cable_type": "SOOW",
            "gauge": "#14",
            "cables": "1",
            "unit": "ft",
            "run_length": "55",
            "pull_length": "55",
            "missing_length": "",
        },
        {
            "cable_type": "SOOW",
            "gauge": "",
            "cables": "1",
            "unit": "ft",
            "run_length": "20",
            "pull_length": "20",
            "missing_length": "",
        },
    ]


def test_upsized_auto_described_cable_does_not_merge_with_original_gauge() -> None:
    session = _motor_strip_session(standard="NEMA/ANSI")
    assert len(session.project.cables) == 2
    first_tag, second_tag = session.project.cables[0].tag, session.project.cables[1].tag
    assert session.project.cables[0].cable_type == "3C+G #14 TC-ER"
    assert session.project.cables[1].cable_type == "3C+G #14 TC-ER"

    session.update_cable(first_tag, length=35, slack_pct=10)
    session.update_cable(second_tag, gauge="#10", length=65, slack_pct=10)

    rows = pull_rows(session.project)
    assert rows == [
        {
            "cable_type": "3C+G #14 TC-ER",
            "gauge": "#14",
            "cables": "1",
            "unit": "ft",
            "run_length": "35",
            "pull_length": "38.5",
            "missing_length": "",
        },
        {
            "cable_type": "3C+G #14 TC-ER",
            "gauge": "#10",
            "cables": "1",
            "unit": "ft",
            "run_length": "65",
            "pull_length": "71.5",
            "missing_length": "",
        },
    ]


def test_gauge_normalization_merges_equivalent_and_preserves_distinct_sizes() -> None:
    session = Session.create("Gauge Normalization")
    # Direct Cable objects preserve raw whitespace so pull_rows normalization is exercised.
    session.project.cables.extend(
        [
            Cable(
                tag="W101",
                cable_type="  SOOW  ",
                gauge="  #14  ",
                conductors=3,
                shield=False,
                length=15,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W102",
                cable_type="SOOW",
                gauge="14 AWG",
                conductors=3,
                shield=False,
                length=25,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W103",
                cable_type="soow",
                gauge="# 14",
                conductors=3,
                shield=False,
                length=10,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W104",
                cable_type="H07RN-F",
                gauge=" 2.5  mm² ",
                conductors=4,
                shield=False,
                length=12,
                slack_pct=0,
                length_unit="m",
            ),
            Cable(
                tag="W105",
                cable_type="H07RN-F",
                gauge="2.5mm2",
                conductors=4,
                shield=False,
                length=18,
                slack_pct=0,
                length_unit="m",
            ),
            Cable(
                tag="W106",
                cable_type="H07RN-F",
                gauge="2.50 mm^2",
                conductors=4,
                shield=False,
                length=5,
                slack_pct=0,
                length_unit="m",
            ),
            # Distinct sizes that must never merge with one another.
            Cable(
                tag="W107",
                cable_type="FEEDER",
                gauge="#4",
                conductors=4,
                shield=False,
                length=20,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W108",
                cable_type="FEEDER",
                gauge="4 mm²",
                conductors=4,
                shield=False,
                length=21,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W109",
                cable_type="FEEDER",
                gauge="4",
                conductors=4,
                shield=False,
                length=22,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W110",
                cable_type="FEEDER",
                gauge="#0",
                conductors=3,
                shield=False,
                length=30,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W111",
                cable_type="FEEDER",
                gauge="#00",
                conductors=3,
                shield=False,
                length=40,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W112",
                cable_type="FEEDER",
                gauge="1/0 AWG",
                conductors=3,
                shield=False,
                length=10,
                slack_pct=0,
                length_unit="ft",
            ),
            Cable(
                tag="W113",
                cable_type="FEEDER",
                gauge="2/0 AWG",
                conductors=3,
                shield=False,
                length=15,
                slack_pct=0,
                length_unit="ft",
            ),
        ]
    )

    rows = pull_rows(session.project)
    assert rows == [
        {
            "cable_type": "SOOW",
            "gauge": "#14",
            "cables": "3",
            "unit": "ft",
            "run_length": "50",
            "pull_length": "50",
            "missing_length": "",
        },
        {
            "cable_type": "H07RN-F",
            "gauge": "2.5 mm²",
            "cables": "3",
            "unit": "m",
            "run_length": "35",
            "pull_length": "35",
            "missing_length": "",
        },
        {
            "cable_type": "FEEDER",
            "gauge": "#4",
            "cables": "1",
            "unit": "ft",
            "run_length": "20",
            "pull_length": "20",
            "missing_length": "",
        },
        {
            "cable_type": "FEEDER",
            "gauge": "4 mm²",
            "cables": "1",
            "unit": "ft",
            "run_length": "21",
            "pull_length": "21",
            "missing_length": "",
        },
        {
            "cable_type": "FEEDER",
            "gauge": "4",
            "cables": "1",
            "unit": "ft",
            "run_length": "22",
            "pull_length": "22",
            "missing_length": "",
        },
        {
            "cable_type": "FEEDER",
            "gauge": "#0",
            "cables": "2",
            "unit": "ft",
            "run_length": "40",
            "pull_length": "40",
            "missing_length": "",
        },
        {
            "cable_type": "FEEDER",
            "gauge": "#00",
            "cables": "2",
            "unit": "ft",
            "run_length": "55",
            "pull_length": "55",
            "missing_length": "",
        },
    ]


def test_grouping_units_tag_fallback_missing_lengths_and_first_seen_order() -> None:
    session = Session.create("Grouping Rules")
    session.project.cables.extend(
        [
            # Group 1 (first seen): 3C TC-ER #14 ft - two identical cables interleaved later.
            Cable(
                tag="W101",
                cable_type="3C TC-ER",
                gauge="#14",
                conductors=3,
                shield=False,
                length=20,
                slack_pct=10,
                length_unit="ft",
            ),
            # Group 2: same cable spec in meters must stay separate from ft.
            Cable(
                tag="W102",
                cable_type="3C TC-ER",
                gauge="#14",
                conductors=3,
                shield=False,
                length=10,
                slack_pct=10,
                length_unit="m",
            ),
            # Group 3: blank cable_type falls back to tag W103.
            Cable(
                tag="W103",
                cable_type="",
                gauge="#16",
                conductors=2,
                shield=False,
                length=15,
                slack_pct=0,
                length_unit="ft",
            ),
            # Group 4: whitespace-only cable_type falls back to tag W104.
            Cable(
                tag="W104",
                cable_type="   ",
                gauge="#16",
                conductors=2,
                shield=False,
                length=25,
                slack_pct=0,
                length_unit="ft",
            ),
            # Back into Group 1: verifies first-seen order is preserved and slack sums cleanly.
            Cable(
                tag="W105",
                cable_type="3C TC-ER",
                gauge="#14",
                conductors=3,
                shield=False,
                length=30,
                slack_pct=20,
                length_unit="ft",
            ),
            # Group 5: all lengths missing -> run and pull stay blank.
            Cable(
                tag="W106",
                cable_type="2PR #18 shielded instrument",
                gauge="#18",
                conductors=4,
                shield=True,
                length=None,
                length_unit="ft",
            ),
            Cable(
                tag="W107",
                cable_type="2PR #18 shielded instrument",
                gauge="#18",
                conductors=4,
                shield=True,
                length=None,
                length_unit="ft",
            ),
            # Group 6: mixed known and missing lengths -> run/pull sum known and missing counts 1.
            Cable(
                tag="W108",
                cable_type="4C #12 TC-ER",
                gauge="#12",
                conductors=4,
                shield=False,
                length=40,
                slack_pct=10,
                length_unit="ft",
            ),
            Cable(
                tag="W109",
                cable_type="4C #12 TC-ER",
                gauge="#12",
                conductors=4,
                shield=False,
                length=None,
                length_unit="ft",
            ),
            # Group 7: zero length is valid (not missing) when paired with a missing cable.
            Cable(
                tag="W110",
                cable_type="2C #18 TC-ER",
                gauge="#18",
                conductors=2,
                shield=False,
                length=0,
                slack_pct=10,
                length_unit="ft",
            ),
            Cable(
                tag="W111",
                cable_type="2C #18 TC-ER",
                gauge="#18",
                conductors=2,
                shield=False,
                length=None,
                length_unit="ft",
            ),
        ]
    )

    rows = pull_rows(session.project)
    assert rows == [
        {
            "cable_type": "3C TC-ER",
            "gauge": "#14",
            "cables": "2",
            "unit": "ft",
            "run_length": "50",
            "pull_length": "58",
            "missing_length": "",
        },
        {
            "cable_type": "3C TC-ER",
            "gauge": "#14",
            "cables": "1",
            "unit": "m",
            "run_length": "10",
            "pull_length": "11",
            "missing_length": "",
        },
        {
            "cable_type": "W103",
            "gauge": "#16",
            "cables": "1",
            "unit": "ft",
            "run_length": "15",
            "pull_length": "15",
            "missing_length": "",
        },
        {
            "cable_type": "W104",
            "gauge": "#16",
            "cables": "1",
            "unit": "ft",
            "run_length": "25",
            "pull_length": "25",
            "missing_length": "",
        },
        {
            "cable_type": "2PR #18 shielded instrument",
            "gauge": "#18",
            "cables": "2",
            "unit": "ft",
            "run_length": "",
            "pull_length": "",
            "missing_length": "2",
        },
        {
            "cable_type": "4C #12 TC-ER",
            "gauge": "#12",
            "cables": "2",
            "unit": "ft",
            "run_length": "40",
            "pull_length": "44",
            "missing_length": "1",
        },
        {
            "cable_type": "2C #18 TC-ER",
            "gauge": "#18",
            "cables": "2",
            "unit": "ft",
            "run_length": "0",
            "pull_length": "0",
            "missing_length": "1",
        },
    ]


@pytest.mark.parametrize(
    ("standard", "unit", "other_unit", "base_gauge", "upsize_gauge", "base_type"),
    [
        ("IEC", "m", "ft", "2.5 mm²", "4 mm²", "H07RN-F"),
        ("NEMA/ANSI", "ft", "m", "#14", "#10", "SOOW"),
    ],
)
def test_pull_csv_exchange_package_and_pdf_exports_iec_and_nema(
    tmp_path: Path,
    standard: str,
    unit: str,
    other_unit: str,
    base_gauge: str,
    upsize_gauge: str,
    base_type: str,
) -> None:
    session = _motor_strip_session(standard=standard)
    tag_1, tag_2 = session.project.cables[0].tag, session.project.cables[1].tag
    # Upsize the second auto-proposed motor cable while keeping the first unchanged.
    session.update_cable(tag_1, length=31, slack_pct=0)
    session.update_cable(tag_2, gauge=upsize_gauge, length=68, slack_pct=0)

    # Identical pair that should group and sum cleanly (14 + 23 = 37).
    session.add_cable(
        to_device="P1",
        to_kind="motor",
        cable_type=base_type,
        gauge=base_gauge,
        conductors=3,
        shield=False,
        length=14,
        slack_pct=0,
        length_unit=unit,
    )
    session.add_cable(
        to_device="P2",
        to_kind="motor",
        cable_type=base_type,
        gauge=base_gauge,
        conductors=3,
        shield=False,
        length=23,
        slack_pct=0,
        length_unit=unit,
    )
    # Same cable_type and gauge, different conductor count.
    session.add_cable(
        to_device="P3",
        to_kind="motor",
        cable_type=base_type,
        gauge=base_gauge,
        conductors=4,
        shield=False,
        length=41,
        slack_pct=0,
        length_unit=unit,
    )
    # Same cable_type, gauge, and conductors, different shield state.
    session.add_cable(
        to_device="P4",
        to_kind="motor",
        cable_type=base_type,
        gauge=base_gauge,
        conductors=4,
        shield=True,
        length=52,
        slack_pct=0,
        length_unit=unit,
    )
    # Same cable_type, gauge, conductors, and shield, different length unit.
    session.add_cable(
        to_device="P5",
        to_kind="motor",
        cable_type=base_type,
        gauge=base_gauge,
        conductors=3,
        shield=False,
        length=19,
        slack_pct=0,
        length_unit=other_unit,
    )

    expected = pull_rows(session.project)
    assert len(expected) == 6
    assert [row["run_length"] for row in expected] == ["31", "68", "37", "41", "52", "19"]
    assert [row["cables"] for row in expected] == ["1", "1", "2", "1", "1", "1"]

    # 1. Session pull-list CSV export
    pull_csv = tmp_path / f"pull_{standard.lower().replace('/', '_')}.csv"
    session.export_cable_pull_list(pull_csv)
    raw_bytes = pull_csv.read_bytes()
    assert b"\r\n" in raw_bytes
    assert b"\r\r\n" not in raw_bytes
    headers, csv_rows = _read_csv_rows(pull_csv)
    assert tuple(headers) == PULL_COLUMNS
    assert csv_rows == expected

    # 2. Exchange package cable_pull.csv
    pack_dir = tmp_path / f"pack_{standard.lower().replace('/', '_')}"
    session.export_package(pack_dir, pdf=False)
    pack_pull = pack_dir / "cable_pull.csv"
    assert pack_pull.is_file()
    pack_headers, pack_rows = _read_csv_rows(pack_pull)
    assert tuple(pack_headers) == PULL_COLUMNS
    assert pack_rows == expected

    # 3. Cable schedule PDF PULL LIST section
    pdf_path = tmp_path / f"schedule_{standard.lower().replace('/', '_')}.pdf"
    session.export_cable_schedule_pdf(pdf_path)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 0
    pdf_text = extract_pdf_text(pdf_path)
    assert "PULL LIST" in pdf_text
    pull_section = pdf_text.split("PULL LIST", 1)[1]
    assert base_gauge in pull_section
    assert upsize_gauge in pull_section
    assert base_type in pull_section
    for value in ("31", "68", "37", "41", "52", "19"):
        assert value in pull_section
    # Corrupted merged totals (31+68=99 or 37+41+52=130) must not appear in PULL LIST.
    assert "99" not in pull_section
    assert "130" not in pull_section


def _assert_pull_rows_match_cables(session: Session) -> None:
    rows = pull_rows(session.project)
    cables = session.project.cables
    for row in rows:
        assert tuple(row.keys()) == PULL_COLUMNS
    assert sum(int(row["cables"]) for row in rows) == len(cables)
    expected_missing = sum(1 for cable in cables if cable.length is None)
    assert sum(int(row["missing_length"] or 0) for row in rows) == expected_missing

    run_by_unit: dict[str, float] = {}
    pull_by_unit: dict[str, float] = {}
    for cable in cables:
        if cable.length is None:
            continue
        unit = cable.length_unit or "ft"
        run_by_unit[unit] = run_by_unit.get(unit, 0.0) + float(cable.length)
        pl = pull_length(cable)
        assert pl is not None
        pull_by_unit[unit] = pull_by_unit.get(unit, 0.0) + float(pl)

    row_run_by_unit: dict[str, float] = {}
    row_pull_by_unit: dict[str, float] = {}
    for row in rows:
        if row["run_length"]:
            unit = row["unit"]
            row_run_by_unit[unit] = row_run_by_unit.get(unit, 0.0) + float(row["run_length"])
            row_pull_by_unit[unit] = row_pull_by_unit.get(unit, 0.0) + float(row["pull_length"])

    assert set(row_run_by_unit) == set(run_by_unit)
    for unit, total in run_by_unit.items():
        assert format_fixed(row_run_by_unit[unit]) == format_fixed(total)
        assert format_fixed(row_pull_by_unit[unit]) == format_fixed(pull_by_unit[unit])


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_shipped_examples_iec_and_nema_pull_lists_exports_and_pdfs(
    tmp_path: Path,
    spec,
    standard: str,
) -> None:
    src = example_panel_path(spec.id)
    copied = tmp_path / f"{spec.id}_{standard.lower()}.pcad.yaml"
    shutil.copy2(src, copied)

    session = Session.open(copied)
    if standard == "NEMA":
        converted = tmp_path / f"{spec.id}_nema_converted.pcad.yaml"
        session.convert_standard("nema", out=converted)

    expected_unit = "m" if standard == "IEC" else "ft"
    session.propose_cables()
    _assert_pull_rows_match_cables(session)
    for row in pull_rows(session.project):
        assert row["unit"] == expected_unit

    # Exercise realistic cable sizing edits on examples that have proposed field cables.
    if session.project.cables:
        small_gauge = "1.5 mm²" if standard == "IEC" else "#16"
        large_gauge = "4 mm²" if standard == "IEC" else "#10"
        by_type: dict[str, list[Cable]] = {}
        for index, cable in enumerate(session.project.cables):
            session.update_cable(cable.tag, gauge=small_gauge, length=10 + index * 5, slack_pct=10)
            by_type.setdefault(cable.cable_type, []).append(cable)

        for group in by_type.values():
            if len(group) >= 4:
                # Split same cable_type across gauge, conductors, and shield state.
                session.update_cable(group[1].tag, gauge=large_gauge)
                session.update_cable(group[2].tag, conductors=group[2].conductors + 2)
                session.update_cable(group[3].tag, shield=not group[3].shield)
                # Leave one identical pair to confirm grouping still works.
                assert len(pull_rows(session.project)) >= 4

    _assert_pull_rows_match_cables(session)
    expected_rows = pull_rows(session.project)

    # Pull-list CSV export
    pull_csv = tmp_path / f"{spec.id}_{standard.lower()}_pull.csv"
    session.export_cable_pull_list(pull_csv)
    headers, csv_rows = _read_csv_rows(pull_csv)
    assert tuple(headers) == PULL_COLUMNS
    assert csv_rows == expected_rows

    # Exchange package cable_pull.csv
    pack_dir = tmp_path / f"{spec.id}_{standard.lower()}_pack"
    session.export_package(pack_dir, pdf=False)
    pack_pull = pack_dir / "cable_pull.csv"
    assert pack_pull.is_file()
    if expected_rows:
        pack_headers, pack_rows = _read_csv_rows(pack_pull)
        assert tuple(pack_headers) == PULL_COLUMNS
        assert pack_rows == expected_rows
    else:
        assert pack_pull.read_text(encoding="utf-8") == ""

    # Cable schedule PDF
    pdf_path = tmp_path / f"{spec.id}_{standard.lower()}_cables.pdf"
    session.export_cable_schedule_pdf(pdf_path)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 0
    pdf_text = extract_pdf_text(pdf_path)
    if expected_rows:
        assert "PULL LIST" in pdf_text
        pull_section = pdf_text.split("PULL LIST", 1)[1]
        for row in expected_rows:
            assert row["cable_type"] in pull_section
            if row["gauge"]:
                assert row["gauge"] in pull_section
            if row["run_length"]:
                assert row["run_length"] in pull_section
    else:
        assert "No field cables" in pdf_text
