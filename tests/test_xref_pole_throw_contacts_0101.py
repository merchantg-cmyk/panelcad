"""Regression tests for pole-and-throw relay contact count checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.xref import (
    _built_in_contacts,
    _family_contact_allowance,
    _parse_contact_count,
    xref_families,
)


def _contact_warnings(session: Session) -> list[dict[str, object]]:
    return [row for row in session.design_checks() if row["check"] == "contact_count_exceeded"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("SPST", 1),
        ("SPDT", 1),
        ("DPST", 2),
        ("DPDT", 2),
        ("3PDT", 3),
        ("3PST", 3),
        ("4PDT", 4),
        ("4PST", 4),
        ("6PDT", 6),
        ("10PST", 10),
        ("spst", 1),
        ("spdt", 1),
        ("dpst", 2),
        ("dpdt", 2),
        ("3pdt", 3),
        ("3pst", 3),
        ("4pdt", 4),
        ("4pst", 4),
        ("SpDt", 1),
        ("dPdT", 2),
        ("3PdT", 3),
        ("4pSt", 4),
        ("  SPDT  ", 1),
        ("\tDPDT\n", 2),
        ("  3PDT ", 3),
        (" 4PST\t", 4),
        ("SP DT", 1),
        ("SP ST", 1),
        ("DP DT", 2),
        ("DP ST", 2),
        ("3P DT", 3),
        ("3 PDT", 3),
        ("3 P D T", 3),
        ("4 P S T", 4),
        ("  dp  dt  ", 2),
    ],
)
def test_parse_contact_count_pole_throw_forms(raw: str, expected: int) -> None:
    assert _parse_contact_count(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1NO", 1),
        ("1NC", 1),
        ("1NO1NC", 2),
        ("3NO", 3),
        ("2CO", 2),
        ("2 C/O", 2),
        ("2 changeover", 2),
        ("1NO + 1NC", 2),
        ("1NO/1NC", 2),
        ("1NO, 1NC", 2),
        ("1 NO and 1 NC", 2),
        ("0", 0),
        ("1", 1),
        ("2", 2),
        (" 4 ", 4),
        ("0NO", 0),
        (0, 0),
        (0.0, 0),
        (1, 1),
        (2, 2),
        (3.0, 3),
        (-1, 0),
    ],
)
def test_parse_contact_count_preserves_numeric_syntax(raw: object, expected: int) -> None:
    assert _parse_contact_count(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        True,
        False,
        "unknown",
        "N/A",
        "NO",
        "NC",
        "CO",
        "DPDT relay",
        "relay SPDT",
        "XSPDT",
        "SPDTX",
        "SPST-NO",
        "DPST-NC",
        "SP\nDT",
    ],
)
def test_parse_contact_count_rejects_empty_and_unrecognized(raw: object) -> None:
    assert _parse_contact_count(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected_count", "expected_phrase"),
    [
        ("8-pin DPDT", 8, "8"),
        ("SPDT (1 C)", 1, "1"),
        ("DPDT-2CO", 2, "2 CO"),
        ("3PDT (3 CO)", 6, "3 CO"),
        ("4PDT 10A", 14, "14"),
        ("0PDT", 0, "0"),
        ("0PST", 0, "0"),
        ("1P3T", 4, "4"),
        ("1 2 PDT", 3, "3"),
    ],
)
def test_partial_pole_throw_keeps_base_numeric_fallback(
    raw: str,
    expected_count: int,
    expected_phrase: str,
) -> None:
    assert _parse_contact_count(raw) == expected_count
    phrase = _built_in_contacts(raw, expected_count)
    assert phrase == expected_phrase
    assert "SPDT" not in phrase
    assert "DPDT" not in phrase
    assert "PDT" not in phrase
    assert "PST" not in phrase


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("3 NO (10 A)", 13),
        ("2NO 10A", 12),
        ("1 NC 250 V", 251),
        ("2CO 10 A 250 VAC", 262),
        ("8-pin DPDT", 8),
        ("SPDT (1 C)", 1),
        ("2 Form C", 2),
        ("1 Form C", 1),
        ("1 NO/NC", 1),
        ("1NO/NC", 1),
        ("2NO/NC", 2),
        ("2 x NO", 2),
        ("1N/O", 1),
        ("aux 2NO", 2),
        ("1NO (aux)", 1),
        ("2NO; 2NC", 4),
        ("NO 13-14", 27),
        ("NC 21-22", 43),
        ("4PDT 10A", 14),
        ("1NO extra", 1),
        ("24VDC", 24),
        ("10A", 10),
        ("0PDT", 0),
        ("0PST", 0),
        ("1P3T", 4),
        ("DPDT-2CO", 2),
        ("3PDT (3 CO)", 6),
        ("1 2 PDT", 3),
        ("unknown", None),
        ("N/A", None),
        ("DPDT relay", None),
        ("SPST-NO", None),
    ],
)
def test_non_pole_throw_strings_preserve_base_numeric_results(
    raw: str,
    expected: int | None,
) -> None:
    assert _parse_contact_count(raw) == expected


@pytest.mark.parametrize(
    ("raw", "count", "expected"),
    [
        ("SPDT", 1, "1 CO (SPDT)"),
        ("DPDT", 2, "2 CO (DPDT)"),
        ("3PDT", 3, "3 CO (3PDT)"),
        ("4PDT", 4, "4 CO (4PDT)"),
        ("  sp dt  ", 1, "1 CO (SPDT)"),
        (" dpdt ", 2, "2 CO (DPDT)"),
        ("SPST", 1, "1 contact (SPST)"),
        ("DPST", 2, "2 contacts (DPST)"),
        ("3PST", 3, "3 contacts (3PST)"),
        ("4PST", 4, "4 contacts (4PST)"),
        (" sp st ", 1, "1 contact (SPST)"),
        ("2CO", 2, "2 CO"),
        ("1NO1NC", 2, "1 NO and 1 NC"),
        ("1NO", 1, "1 NO"),
        ("1NC", 1, "1 NC"),
        ("3NO", 3, "3 NO"),
        ("2 C/O", 2, "2 CO"),
        ("2", 2, "2"),
    ],
)
def test_built_in_contacts_phrasing(raw: str, count: int, expected: str) -> None:
    phrase = _built_in_contacts(raw, count)
    assert phrase == expected
    if raw.strip().upper().endswith("ST"):
        assert "CO" not in phrase
        assert "C/O" not in phrase
        assert "changeover" not in phrase.lower()


@pytest.mark.parametrize(
    ("catalog_no", "expected_allowance", "expected_phrase"),
    [
        ("700-HA32A1", 2, "2 CO (DPDT)"),
        ("700-HA32Z24", 2, "2 CO (DPDT)"),
        ("700-HK36A1", 1, "1 CO (SPDT)"),
        ("700-HK36Z24", 1, "1 CO (SPDT)"),
    ],
)
@pytest.mark.parametrize("drawn", [1, 2, 3, 4, 5])
def test_builtin_relays_contact_count_exceeded_iec(
    catalog_no: str,
    expected_allowance: int,
    expected_phrase: str,
    drawn: int,
) -> None:
    session = Session.create("IEC relay check")
    session.set_title_block(standard="IEC")
    session.place("iec.relays.k_4co_24vdc", ref="K1", x=30, y=30)
    session.assign_part("K1", catalog_no, manufacturer="Allen-Bradley")
    for index in range(drawn):
        session.place(
            "iec.contactors.aux_no",
            ref=f"K1-{index + 1}3",
            x=80 + 40 * index,
            y=60,
        )

    family = xref_families(session.project, session.catalog)["K1"]
    assert _family_contact_allowance(family) == (
        expected_allowance,
        f"Allen-Bradley {catalog_no}",
        expected_phrase,
    )

    warnings = _contact_warnings(session)
    if drawn <= expected_allowance:
        assert warnings == []
    else:
        assert len(warnings) == 1
        message = str(warnings[0]["message"])
        assert message == (
            f"K1 uses {drawn} contacts. Allen-Bradley {catalog_no} has {expected_phrase} built in. "
            "Add an auxiliary contact block or pick a part with more contacts."
        )


@pytest.mark.parametrize(
    ("config", "expected_allowance", "expected_phrase"),
    [
        ("SPST", 1, "1 contact (SPST)"),
        ("DPST", 2, "2 contacts (DPST)"),
    ],
)
def test_single_throw_relay_warning_avoids_changeover(
    config: str,
    expected_allowance: int,
    expected_phrase: str,
) -> None:
    session = Session.create("Single throw check")
    session.set_title_block(standard="IEC")
    session.place(
        "iec.relays.k_4co_24vdc",
        ref="K1",
        x=30,
        y=30,
        properties={
            "catalog_key": f"generic:{config.lower()}",
            "manufacturer": "Generic",
            "catalog": f"RLY-{config}",
            "contact_config": config,
        },
    )
    for index in range(expected_allowance):
        session.place("iec.contactors.aux_no", ref=f"K1-{index + 1}3", x=80 + 40 * index, y=60)
    assert _contact_warnings(session) == []

    session.place(
        "iec.contactors.aux_no",
        ref=f"K1-{expected_allowance + 1}3",
        x=80 + 40 * expected_allowance,
        y=60,
    )
    warnings = _contact_warnings(session)
    assert len(warnings) == 1
    message = str(warnings[0]["message"])
    assert expected_phrase in message
    assert "CO" not in message
    assert "changeover" not in message.lower()
    assert "auxiliary contact block" in message


def test_nema_and_cross_sheet_relay_contacts() -> None:
    nema_spdt = Session.create("NEMA SPDT")
    nema_spdt.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    nema_spdt.place("nema.relays.k_4co_24vdc", ref="CR1", x=40, y=40)
    nema_spdt.assign_part("CR1", "700-HK36Z24", manufacturer="Allen-Bradley")
    nema_spdt.place("nema.contactors.aux_no", ref="CR1-13", x=80, y=80)
    assert _contact_warnings(nema_spdt) == []

    nema_spdt.add_sheet("aux", kind="schematic", title="Auxiliary")
    nema_spdt.place("nema.contactors.aux_no", ref="CR1-23", x=80, y=80, sheet_id="aux")
    warnings = _contact_warnings(nema_spdt)
    assert len(warnings) == 1
    message = str(warnings[0]["message"])
    assert "Allen-Bradley 700-HK36Z24" in message
    assert "1 CO (SPDT)" in message
    assert "auxiliary contact block" in message

    nema_dpdt = Session.create("NEMA DPDT")
    nema_dpdt.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    nema_dpdt.place("nema.relays.cr", ref="CR2", x=40, y=40)
    nema_dpdt.assign_part("CR2", "700-HA32A1", manufacturer="Allen-Bradley")
    nema_dpdt.place("nema.contactors.aux_no", ref="CR2-13", x=80, y=80)
    nema_dpdt.add_sheet("aux", kind="schematic", title="Auxiliary")
    nema_dpdt.place("nema.contactors.aux_nc", ref="CR2-21", x=80, y=80, sheet_id="aux")
    assert _contact_warnings(nema_dpdt) == []

    nema_dpdt.place("nema.contactors.aux_no", ref="CR2-33", x=120, y=80, sheet_id="aux")
    warnings = _contact_warnings(nema_dpdt)
    assert len(warnings) == 1
    message = str(warnings[0]["message"])
    assert "Allen-Bradley 700-HA32A1" in message
    assert "2 CO (DPDT)" in message
    assert "auxiliary contact block" in message

    iec_cross = Session.create("IEC cross sheet")
    iec_cross.set_title_block(standard="IEC")
    iec_cross.place("iec.relays.k_4co_24vdc", ref="K1", x=40, y=40)
    iec_cross.assign_part("K1", "700-HK36A1", manufacturer="Allen-Bradley")
    iec_cross.place("iec.contactors.aux_no", ref="K1-13", x=80, y=80)
    iec_cross.add_sheet("page2", kind="schematic", title="Page 2")
    iec_cross.place("iec.contactors.aux_nc", ref="K1-21", x=80, y=80, sheet_id="page2")
    warnings = _contact_warnings(iec_cross)
    assert len(warnings) == 1
    message = str(warnings[0]["message"])
    assert "Allen-Bradley 700-HK36A1" in message
    assert "1 CO (SPDT)" in message
    assert "auxiliary contact block" in message


def test_save_and_reopen_preserves_pole_throw_contact_checks(tmp_path: Path) -> None:
    iec_path = tmp_path / "iec_relay.pcad.yaml"
    iec = Session.create("IEC save reopen")
    iec.set_title_block(standard="IEC")
    iec.place("iec.relays.k_4co_24vdc", ref="K1", x=30, y=30)
    iec.assign_part("K1", "700-HK36Z24", manufacturer="Allen-Bradley")
    iec.place("iec.contactors.aux_no", ref="K1-13", x=80, y=60)
    iec.add_sheet("aux", kind="schematic", title="Aux")
    iec.place("iec.contactors.aux_no", ref="K1-23", x=80, y=60, sheet_id="aux")
    before_iec = _contact_warnings(iec)
    assert len(before_iec) == 1
    iec.save(iec_path)

    reopened_iec = Session.open(iec_path)
    after_iec = _contact_warnings(reopened_iec)
    assert len(after_iec) == 1
    assert after_iec[0]["message"] == before_iec[0]["message"]
    assert "Allen-Bradley 700-HK36Z24" in str(after_iec[0]["message"])
    assert "1 CO (SPDT)" in str(after_iec[0]["message"])

    nema_path = tmp_path / "nema_relay.pcad.yaml"
    nema = Session.create("NEMA save reopen")
    nema.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    nema.place("nema.relays.k_4co_24vdc", ref="CR1", x=30, y=30)
    nema.assign_part("CR1", "700-HA32Z24", manufacturer="Allen-Bradley")
    for index in range(3):
        nema.place("nema.contactors.aux_no", ref=f"CR1-{index + 1}3", x=80 + 40 * index, y=60)
    before_nema = _contact_warnings(nema)
    assert len(before_nema) == 1
    nema.save(nema_path)

    reopened_nema = Session.open(nema_path)
    after_nema = _contact_warnings(reopened_nema)
    assert len(after_nema) == 1
    assert after_nema[0]["message"] == before_nema[0]["message"]
    assert "Allen-Bradley 700-HA32Z24" in str(after_nema[0]["message"])
    assert "2 CO (DPDT)" in str(after_nema[0]["message"])


def test_unassigned_coils_and_operators_keep_base_behavior() -> None:
    coil_iec = Session.create("Unassigned IEC coil")
    coil_iec.place("iec.contactors.coil", ref="K1", x=30, y=30)
    for index in range(4):
        coil_iec.place("iec.contactors.aux_no", ref=f"K1-{index + 1}3", x=80 + 40 * index, y=60)
    assert _family_contact_allowance(xref_families(coil_iec.project, coil_iec.catalog)["K1"]) is None
    assert _contact_warnings(coil_iec) == []

    coil_nema = Session.create("Unassigned NEMA coil")
    coil_nema.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    coil_nema.place("nema.contactors.coil", ref="M1", x=30, y=30)
    for index in range(4):
        coil_nema.place("nema.contactors.aux_no", ref=f"M1-{index + 1}3", x=80 + 40 * index, y=60)
    assert _family_contact_allowance(xref_families(coil_nema.project, coil_nema.catalog)["M1"]) is None
    assert _contact_warnings(coil_nema) == []

    plain_cr = Session.create("Unassigned NEMA relay")
    plain_cr.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    plain_cr.place("nema.relays.cr", ref="CR1", x=30, y=30)
    for index in range(4):
        plain_cr.place("nema.contactors.aux_no", ref=f"CR1-{index + 1}3", x=80 + 40 * index, y=60)
    assert _family_contact_allowance(xref_families(plain_cr.project, plain_cr.catalog)["CR1"]) is None
    assert _contact_warnings(plain_cr) == []

    generic_relay = Session.create("Unassigned generic relay")
    generic_relay.place("iec.relays.k_4co_24vdc", ref="K2", x=30, y=30)
    generic_relay.place("iec.contactors.aux_no", ref="K2-13", x=80, y=60)
    generic_relay.place("iec.contactors.aux_no", ref="K2-23", x=120, y=60)
    assert _family_contact_allowance(xref_families(generic_relay.project, generic_relay.catalog)["K2"]) == (
        2,
        "",
        "",
    )
    assert _contact_warnings(generic_relay) == []
    generic_relay.place("iec.contactors.aux_no", ref="K2-33", x=160, y=60)
    warnings = _contact_warnings(generic_relay)
    assert len(warnings) == 1
    assert warnings[0]["message"] == "main:K2 uses 3 contacts; library allows 2"

    pb = Session.create("Operator PB")
    pb.place("iec.operators.pb_no", ref="PB1", x=30, y=30)
    pb.place("iec.contactors.aux_no", ref="PB1-13", x=80, y=60)
    pb.place("iec.contactors.aux_nc", ref="PB1-21", x=120, y=60)
    pb.place("iec.contactors.aux_no", ref="PB1-33", x=160, y=60)
    assert _family_contact_allowance(xref_families(pb.project, pb.catalog)["PB1"]) is None
    assert _contact_warnings(pb) == []

    sel = Session.create("Operator selector")
    sel.place(
        "nema.operators.selector_3pos",
        ref="SEL1",
        x=30,
        y=30,
        properties={
            "catalog_key": "generic:sel",
            "manufacturer": "Generic",
            "catalog": "SEL-1",
            "contact_config": "SPDT",
        },
    )
    sel.place("nema.contactors.aux_no", ref="SEL1-13", x=80, y=60)
    sel.place("nema.contactors.aux_nc", ref="SEL1-21", x=120, y=60)
    assert _family_contact_allowance(xref_families(sel.project, sel.catalog)["SEL1"]) is None
    assert _contact_warnings(sel) == []
