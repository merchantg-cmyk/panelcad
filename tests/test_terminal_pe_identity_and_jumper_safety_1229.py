"""Regression tests for non-numeric terminal identity, strip sequencing, and PE jumper safety."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.cli.main import app
from panelcad.core.checks import _is_terminal_block_tag
from panelcad.core.electrical import terminal_identity
from panelcad.core.jumper import apply_jumper
from panelcad.core.models import Component
from panelcad.examples.panels import EXAMPLE_PANELS, example_panel_path
from panelcad.io.yaml_format import dump_project
from panelcad.library.catalog import default_catalog


def test_terminal_identity_numeric_and_non_numeric_suffixes() -> None:
    catalog = default_catalog()
    term_dev = catalog.get("iec.terminals.x_2p5")
    pe_dev = catalog.get("iec.terminals.pe_4")
    contact_dev = catalog.get("nema.contactors.aux_no")

    cases = [
        ("X1-1", {}, term_dev, ("X1", "1")),
        ("X1-10", {}, term_dev, ("X1", "10")),
        ("-X1:1", {}, term_dev, ("X1", "1")),
        ("X1.2", {}, term_dev, ("X1", "2")),
        ("X1-PE", {}, pe_dev, ("X1", "PE")),
        ("X1-PE", {"strip": "X1"}, pe_dev, ("X1", "PE")),
        ("TB2-PE", {"strip": "TB2"}, catalog.get("nema.terminals.pe"), ("TB2", "PE")),
        ("X1-GND", {}, term_dev, ("X1", "GND")),
        ("X1-SH", {}, term_dev, ("X1", "SH")),
        ("X1-SHLD", {}, term_dev, ("X1", "SHLD")),
        ("X1-E", {}, term_dev, ("X1", "E")),
        ("X1-N", {}, term_dev, ("X1", "N")),
        ("X1-L1", {}, term_dev, ("X1", "L1")),
        ("X1-L2", {}, term_dev, ("X1", "L2")),
        ("X1-L3", {}, term_dev, ("X1", "L3")),
        ("X1-24V", {}, term_dev, ("X1", "24V")),
        ("X1-0V", {}, term_dev, ("X1", "0V")),
        ("X1-PE1", {}, pe_dev, ("X1", "PE1")),
        ("-X1:PE", {}, pe_dev, ("X1", "PE")),
        ("-X1.PE1", {}, pe_dev, ("X1", "PE1")),
        ("TB2:GND", {}, term_dev, ("TB2", "GND")),
        ("X1.SHLD", {}, term_dev, ("X1", "SHLD")),
        # Explicit properties still take precedence over parsed id parts.
        ("X1-PE", {"strip": "TB2"}, pe_dev, ("TB2", "PE")),
        ("X1-PE", {"terminal": "E1"}, pe_dev, ("X1", "E1")),
        ("X1-PE", {"strip": "TB2", "terminal": "9"}, pe_dev, ("TB2", "9")),
        # Fallback to "1" only when the id genuinely carries no terminal suffix.
        ("X1", {}, term_dev, ("X1", "1")),
        ("GND", {}, pe_dev, ("GND", "1")),
    ]
    for ref, props, dev, expected in cases:
        comp = Component(id=ref, library_id=dev.library_id, x=0.0, y=0.0, properties=dict(props))
        assert terminal_identity(comp, dev) == expected, ref

    # Non-terminal contacts are never treated as strip terminals.
    for contact_ref in ("M1-2", "CR1-13", "M1-PE"):
        comp = Component(id=contact_ref, library_id=contact_dev.library_id, x=0.0, y=0.0)
        assert terminal_identity(comp, contact_dev) is None
        assert not _is_terminal_block_tag(contact_ref, catalog)


def _assert_strip_csv_clean(csv_path: Path, strip_name: str, pe_ref: str) -> None:
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    seen_per_strip: dict[str, set[str]] = {}
    for row in rows:
        strip = row["strip"]
        term = row["terminal"]
        seen = seen_per_strip.setdefault(strip, set())
        assert term not in seen, f"duplicate terminal {term!r} on strip {strip!r}"
        seen.add(term)
    strip_rows = [row for row in rows if row["strip"] == strip_name]
    pe_row = next(row for row in strip_rows if row["ref"] == pe_ref)
    assert pe_row["terminal"] == "PE"
    assert [row["ref"] for row in strip_rows] == [
        f"{strip_name}-1",
        f"{strip_name}-2",
        f"{strip_name}-3",
        pe_ref,
    ]


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_example_panels_terminal_strip_rows_and_csv_preserve_pe_iec_and_nema(
    spec,
    tmp_path: Path,
) -> None:
    iec_session = Session.open(example_panel_path(spec.id))
    iec_rows = iec_session.terminal_strip_rows()
    iec_pairs = [(row["strip"], row["terminal"]) for row in iec_rows]
    assert len(iec_pairs) == len(set(iec_pairs)), iec_pairs
    x1_pe = next(row for row in iec_rows if row["ref"] == "X1-PE")
    assert x1_pe["strip"] == "X1"
    assert x1_pe["terminal"] == "PE"
    iec_csv = tmp_path / f"{spec.id}_iec_terminals.csv"
    iec_session.export_terminal_strips(iec_csv)
    _assert_strip_csv_clean(iec_csv, "X1", "X1-PE")

    nema_path = tmp_path / f"{spec.id}_nema.pcad.yaml"
    iec_session.convert_standard("nema", out=nema_path)
    nema_session = Session.open(nema_path)
    nema_rows = nema_session.terminal_strip_rows()
    nema_pairs = [(row["strip"], row["terminal"]) for row in nema_rows]
    assert len(nema_pairs) == len(set(nema_pairs)), nema_pairs
    tb2_pe = next(row for row in nema_rows if row["ref"] == "TB2-PE")
    assert tb2_pe["strip"] == "TB2"
    assert tb2_pe["terminal"] == "PE"
    nema_csv = tmp_path / f"{spec.id}_nema_terminals.csv"
    nema_session.export_terminal_strips(nema_csv)
    _assert_strip_csv_clean(nema_csv, "TB2", "TB2-PE")


def test_sequence_terminal_strip_preserves_pe_and_non_numeric_with_undo_redo(tmp_path: Path) -> None:
    # 1. Shipped example (IEC): X1-PE stays X1-PE on schematic and panel footprint.
    iec = Session.open(example_panel_path("01_dol_motor_starter"))
    before_iec = dump_project(iec.project)
    rows_no_rename = iec.sequence_terminal_strip("X1", rename=False)
    assert [(r["ref"], r["terminal"]) for r in rows_no_rename] == [
        ("X1-1", "1"),
        ("X1-2", "2"),
        ("X1-3", "3"),
        ("X1-PE", "PE"),
    ]
    pe_schem = iec.project.sheet("power").component("X1-PE")
    assert "terminal" not in pe_schem.properties
    assert iec.project.sheet("enclosure").component("X1-PE").id == "X1-PE"
    assert iec.undo()
    assert dump_project(iec.project) == before_iec

    rows_renamed = iec.sequence_terminal_strip("X1", rename=True)
    after_iec = dump_project(iec.project)
    assert [(r["ref"], r["terminal"]) for r in rows_renamed] == [
        ("X1-1", "1"),
        ("X1-2", "2"),
        ("X1-3", "3"),
        ("X1-PE", "PE"),
    ]
    assert iec.project.sheet("power").component("X1-PE").id == "X1-PE"
    assert iec.project.sheet("enclosure").component("X1-PE").id == "X1-PE"
    assert iec.undo()
    assert dump_project(iec.project) == before_iec
    assert iec.redo()
    assert dump_project(iec.project) == after_iec

    # 2. NEMA-converted example: TB2-PE stays TB2-PE on schematic and panel footprint.
    nema_path = tmp_path / "01_nema.pcad.yaml"
    Session.open(example_panel_path("01_dol_motor_starter")).convert_standard("nema", out=nema_path)
    nema = Session.open(nema_path)
    nema_rows = nema.sequence_terminal_strip("TB2", rename=True)
    assert [(r["ref"], r["terminal"]) for r in nema_rows] == [
        ("TB2-1", "1"),
        ("TB2-2", "2"),
        ("TB2-3", "3"),
        ("TB2-PE", "PE"),
    ]
    assert nema.project.sheet("power").component("TB2-PE").id == "TB2-PE"
    assert nema.project.sheet("enclosure").component("TB2-PE").id == "TB2-PE"

    # 3. Synthetic mixed strip with out-of-order/gapped numeric terminals and named terminals.
    s = Session.create("Mixed strip")
    s.place("iec.terminals.x_2p5", ref="X1-9", x=40, y=20)
    s.place("iec.terminals.pe_4", ref="X1-PE", x=40, y=50)
    s.place("iec.terminals.x_2p5", ref="X1-5", x=40, y=80)
    s.place("iec.terminals.x_2p5", ref="X1-GND", x=40, y=110)
    s.place("iec.terminals.x_2p5", ref="X1-2", x=40, y=140)
    s.place("iec.terminals.x_2p5", ref="X1-N", x=40, y=170)

    before_mixed = dump_project(s.project)
    res_no_rename = s.sequence_terminal_strip("X1", rename=False)
    assert [(r["ref"], r["terminal"]) for r in res_no_rename] == [
        ("X1-9", "1"),
        ("X1-PE", "PE"),
        ("X1-5", "2"),
        ("X1-GND", "GND"),
        ("X1-2", "3"),
        ("X1-N", "N"),
    ]
    for named_ref in ("X1-PE", "X1-GND", "X1-N"):
        assert "terminal" not in s.sheet().component(named_ref).properties

    assert s.undo()
    assert dump_project(s.project) == before_mixed

    res_rename = s.sequence_terminal_strip("X1", rename=True)
    after_rename = dump_project(s.project)
    assert [(r["ref"], r["terminal"]) for r in res_rename] == [
        ("X1-1", "1"),
        ("X1-PE", "PE"),
        ("X1-2", "2"),
        ("X1-GND", "GND"),
        ("X1-3", "3"),
        ("X1-N", "N"),
    ]
    assert s.sheet().component("X1-1").y == 20
    assert s.sheet().component("X1-2").y == 80
    assert s.sheet().component("X1-3").y == 140
    assert s.undo()
    assert dump_project(s.project) == before_mixed
    assert s.redo()
    assert dump_project(s.project) == after_rename


def test_jumper_rejects_live_to_pe_with_zero_mutation_and_allows_pe_to_pe(tmp_path: Path) -> None:
    # IEC example: live X1-1 to X1-PE rejected with zero mutation and no undo entry.
    iec = Session.open(example_panel_path("01_dol_motor_starter"))
    before_iec = dump_project(iec.project)
    undo_before = len(iec.undo_command_names())
    with pytest.raises(ValueError, match=r"X1-PE") as exc_info:
        iec.jumper_terminals(["X1-1", "X1-PE"])
    assert "pe" in str(exc_info.value).lower()
    assert dump_project(iec.project) == before_iec
    assert len(iec.undo_command_names()) == undo_before

    # NEMA example: live TB2-1 to TB2-PE rejected with zero mutation.
    nema_path = tmp_path / "01_nema.pcad.yaml"
    Session.open(example_panel_path("01_dol_motor_starter")).convert_standard("nema", out=nema_path)
    nema = Session.open(nema_path)
    before_nema = dump_project(nema.project)
    with pytest.raises(ValueError, match=r"TB2-PE"):
        nema.jumper_terminals(["TB2-1", "TB2-PE"])
    assert dump_project(nema.project) == before_nema

    # Normal-to-normal still allowed on a strip that also has PE, and a later
    # rejected live-to-PE call (even targeting the same group) leaves J1 intact.
    ok_live = iec.jumper_terminals(["X1-1", "X1-2"])
    assert ok_live["jumper"] == "J1"
    assert ok_live["refs"] == ["X1-1", "X1-2"]
    after_live = dump_project(iec.project)
    undo_after_live = len(iec.undo_command_names())
    with pytest.raises(ValueError, match=r"X1-PE"):
        iec.jumper_terminals(["X1-2", "X1-PE"], group="J1")
    assert dump_project(iec.project) == after_live
    assert len(iec.undo_command_names()) == undo_after_live

    # PE-to-PE jumper is allowed, while normal-to-PE is rejected.
    s = Session.create("PE jumper")
    s.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=20)
    s.place("iec.terminals.x_2p5", ref="X1-2", x=40, y=50)
    s.place("iec.terminals.pe_4", ref="X1-PE1", x=40, y=80)
    s.place("iec.terminals.pe_4", ref="X1-PE2", x=40, y=110)

    pe_ok = s.jumper_terminals(["X1-PE1", "X1-PE2"])
    assert pe_ok["jumper"] == "J1"
    assert pe_ok["refs"] == ["X1-PE1", "X1-PE2"]
    live_ok = s.jumper_terminals(["X1-1", "X1-2"])
    assert live_ok["jumper"] == "J2"
    assert live_ok["refs"] == ["X1-1", "X1-2"]
    snap = dump_project(s.project)
    with pytest.raises(ValueError, match=r"X1-PE1"):
        s.jumper_terminals(["X1-2", "X1-PE1"])
    assert dump_project(s.project) == snap


def test_jumper_rejects_intermediate_pe_suffix_pe_and_catalog_none() -> None:
    # 1. Intermediate PE terminal inside ordered[lo:hi+1] span is rejected.
    s = Session.create("Intermediate PE")
    s.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=20)
    s.place("iec.terminals.pe_4", ref="X1-PE", x=40, y=50)
    s.place("iec.terminals.x_2p5", ref="X1-2", x=40, y=80)
    snap = dump_project(s.project)
    with pytest.raises(ValueError, match=r"X1-PE"):
        s.jumper_terminals(["X1-1", "X1-2"])
    assert dump_project(s.project) == snap

    # 2. PE detected by suffix even on a generic terminal symbol (X1-GND), and
    #    by PE library/type even on a numeric ref (X2-2).
    s2 = Session.create("Suffix and type PE")
    s2.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=20)
    s2.place("iec.terminals.x_2p5", ref="X1-GND", x=40, y=50)
    s2.place("iec.terminals.x_2p5", ref="X2-1", x=100, y=20)
    s2.place("iec.terminals.pe_4", ref="X2-2", x=100, y=50)
    snap2 = dump_project(s2.project)
    with pytest.raises(ValueError, match=r"X1-GND"):
        s2.jumper_terminals(["X1-1", "X1-GND"])
    with pytest.raises(ValueError, match=r"X2-2"):
        s2.jumper_terminals(["X2-1", "X2-2"])
    assert dump_project(s2.project) == snap2

    # 3. catalog=None path of apply_jumper rejects live-to-PE with zero mutation
    #    and still permits PE-to-PE.
    s3 = Session.create("No catalog")
    s3.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=20)
    s3.place("iec.terminals.pe_4", ref="X1-PE1", x=40, y=50)
    s3.place("iec.terminals.pe_4", ref="X1-PE2", x=40, y=80)
    snap3 = dump_project(s3.project)
    with pytest.raises(ValueError, match=r"X1-PE1"):
        apply_jumper(s3.project, None, ["X1-1", "X1-PE1"])
    assert dump_project(s3.project) == snap3
    pe_res = apply_jumper(s3.project, None, ["X1-PE1", "X1-PE2"])
    assert pe_res["jumper"] == "J1"
    assert pe_res["refs"] == ["X1-PE1", "X1-PE2"]


def test_jumper_cli_and_agent_surface_pe_rejection_cleanly(tmp_path: Path) -> None:
    proj_path = tmp_path / "dol.pcad.yaml"
    src = Session.open(example_panel_path("01_dol_motor_starter"))
    src.save(proj_path)
    before_bytes = proj_path.read_bytes()

    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        ["electrical", "strip-jumper", str(proj_path), "--refs", "X1-1,X1-PE"],
    )
    assert cli_res.exit_code != 0
    assert "X1-PE" in cli_res.output
    assert proj_path.read_bytes() == before_bytes

    agent = Agent()
    opened = agent.handle({"id": 1, "op": "open", "path": str(proj_path)})
    assert opened["ok"] is True
    assert agent.session is not None
    before_yaml = dump_project(agent.session.project)
    rejected = agent.handle({"id": 2, "op": "jumper_terminals", "refs": ["X1-1", "X1-PE"]})
    assert rejected["ok"] is False
    assert "X1-PE" in rejected["error"]
    assert dump_project(agent.session.project) == before_yaml
    assert not agent.session.can_undo()
