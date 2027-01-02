"""Unit tests for ``panelcad.core.ratings`` and AST guardrail against local parser duplication.

PRs #116, #118, #119, #122, #125, #126, #128, #129, #130, #133, #142, #143,
#144, and #145 repeatedly patched one-off copies of Unicode vulgar fraction
tables, mixed/simple fraction regexes, thousands-separator validators, prefix
guards, unit scalers, and phase parsers across ten modules.

Canonical implementations live in ``panelcad.core.ratings``, and the AST
guardrail in this file rejects any new local copy outside that module.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from panelcad.core.ratings import (
    HP_TO_KW,
    HP_TO_KW_NOMINAL,
    VULGAR_FRACTIONS,
    QuantityPolicy,
    eval_quantity_match,
    first_present,
    has_invalid_slash_prefix,
    has_unary_minus,
    is_present,
    normalize_rating_text,
    parse_apparent_power_va,
    parse_current_amps,
    parse_decimal_number,
    parse_phases,
    parse_power_kw,
    parse_power_watts,
    parse_quantity,
    preceded_by_numeric_slash,
    quantity_pattern,
    scale_si_unit,
)

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "panelcad"
CANONICAL_PATH = "src/panelcad/core/ratings.py"

# Functions that represent duplicated local electrical rating/quantity parsers.
# Keyed by regex -> recommended replacement in panelcad.core.ratings.
_FORBIDDEN_FUNC_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^_?(?:eval_.*quantity|parse_qty_token|parse_rating_token)$"),
        "panelcad.core.ratings.eval_quantity_match / parse_quantity",
    ),
    (
        re.compile(r"^_?amp_qty_pattern$"),
        "panelcad.core.ratings.quantity_pattern",
    ),
    (
        re.compile(r"^_?normalize_rating_text$"),
        "panelcad.core.ratings.normalize_rating_text",
    ),
    (
        re.compile(r"^_?has_unary_minus$"),
        "panelcad.core.ratings.has_unary_minus",
    ),
    (
        re.compile(r"^_?(?:supply_)?preceded_by_numeric_slash$"),
        "panelcad.core.ratings.preceded_by_numeric_slash",
    ),
    (
        re.compile(r"^_?has_invalid_slash_prefix$"),
        "panelcad.core.ratings.has_invalid_slash_prefix",
    ),
    (
        re.compile(r"^_?parse_power_kw$"),
        "panelcad.core.ratings.parse_power_kw",
    ),
    (
        re.compile(r"^_?parse_apparent_power_va$"),
        "panelcad.core.ratings.parse_apparent_power_va",
    ),
    (
        re.compile(r"^_?parse_current_(?:a|amps)$"),
        "panelcad.core.ratings.parse_current_amps",
    ),
    (
        re.compile(r"^_?parse_power_watts$"),
        "panelcad.core.ratings.parse_power_watts",
    ),
    (
        re.compile(r"^_?parse_unit_(?:quantity|value)$"),
        "panelcad.core.ratings.parse_unit_quantity",
    ),
    (
        re.compile(r"^_?parse_phases$"),
        "panelcad.core.ratings.parse_phases",
    ),
    (
        re.compile(r"^_?is_present$"),
        "panelcad.core.ratings.is_present",
    ),
    (
        re.compile(r"^_?first_present(?:_prop)?$"),
        "panelcad.core.ratings.first_present",
    ),
)

_VULGAR_TABLE_NAME_RE = re.compile(r"VULGAR_FRACTION", re.IGNORECASE)
_FRACTION_GRAMMAR_GROUP_RE = re.compile(r"\(\?P<[^>]*(?:m_whole|mv_whole|mv_frac|v_frac)>")
_VULGAR_CHAR_SET = frozenset(VULGAR_FRACTIONS)


def scan_duplicate_rating_parsers(
    src_root: Path = SRC_ROOT,
    base: Path = ROOT,
) -> list[str]:
    """Scan Python modules under ``src_root`` for local rating-parser duplicates."""

    violations: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        rel = path.relative_to(base).as_posix()
        if rel == CANONICAL_PATH:
            continue
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        violations.extend(_scan_module_ast(tree, rel))
    return violations


def _scan_module_ast(tree: ast.Module, rel: str) -> list[str]:
    hits: list[str] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                for pat, replacement in _FORBIDDEN_FUNC_RULES:
                    if pat.match(child.name):
                        hits.append(
                            f"{rel}:{child.lineno}: duplicate rating parser `{qual}`. "
                            f"Use {replacement} instead."
                        )
                        break
                walk(child, qual)
            elif isinstance(child, ast.ClassDef):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                walk(child, qual)
            else:
                if isinstance(child, (ast.Assign, ast.AnnAssign)):
                    targets = (
                        child.targets
                        if isinstance(child, ast.Assign)
                        else [child.target]
                    )
                    for target in targets:
                        if isinstance(target, ast.Name) and _VULGAR_TABLE_NAME_RE.search(
                            target.id
                        ):
                            hits.append(
                                f"{rel}:{child.lineno}: duplicate vulgar-fraction table `{target.id}`. "
                                "Import VULGAR_FRACTIONS from panelcad.core.ratings instead."
                            )
                if isinstance(child, ast.Dict):
                    vulgar_keys = [
                        k.value
                        for k in child.keys
                        if isinstance(k, ast.Constant)
                        and isinstance(k.value, str)
                        and k.value in _VULGAR_CHAR_SET
                    ]
                    if len(vulgar_keys) >= 2:
                        hits.append(
                            f"{rel}:{child.lineno}: inline vulgar-fraction mapping ({len(vulgar_keys)} entries). "
                            "Import VULGAR_FRACTIONS from panelcad.core.ratings instead."
                        )
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    if _FRACTION_GRAMMAR_GROUP_RE.search(child.value):
                        hits.append(
                            f"{rel}:{child.lineno}: inline mixed/vulgar-fraction regex grammar. "
                            "Use panelcad.core.ratings.quantity_pattern instead."
                        )
                walk(child, prefix)

    walk(tree, "")
    return hits


# ---------------------------------------------------------------------------
# Guardrail test
# ---------------------------------------------------------------------------


def test_no_duplicate_rating_parsers_in_src() -> None:
    violations = scan_duplicate_rating_parsers()
    assert violations == [], "\n".join(violations)


def test_guardrail_catches_local_vulgar_tables_regex_and_helpers(tmp_path: Path) -> None:
    bad = tmp_path / "src" / "panelcad" / "sample.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        'import re\n'
        '_VULGAR_FRACTIONS = {"\\u00bc": 0.25, "\\u00bd": 0.5}\n'
        '_PAT = r"(?P<m_whole>\\d+)-(?P<m_num>\\d+)/(?P<m_den>\\d+)"\n'
        'def _eval_quantity(m):\n'
        '    return 1.0\n'
        'def _parse_power_kw(v):\n'
        '    return None\n'
        'def _parse_phases(v):\n'
        '    return 3\n',
        encoding="utf-8",
    )
    hits = scan_duplicate_rating_parsers(tmp_path / "src" / "panelcad", base=tmp_path)
    joined = "\n".join(hits)
    assert "duplicate vulgar-fraction table `_VULGAR_FRACTIONS`" in joined
    assert "inline vulgar-fraction mapping" in joined
    assert "inline mixed/vulgar-fraction regex grammar" in joined
    assert "duplicate rating parser `_eval_quantity`" in joined
    assert "duplicate rating parser `_parse_power_kw`" in joined
    assert "duplicate rating parser `_parse_phases`" in joined
    assert "panelcad.core.ratings" in joined


# ---------------------------------------------------------------------------
# Direct unit tests for panelcad.core.ratings
# ---------------------------------------------------------------------------


def test_present_and_normalize_helpers() -> None:
    assert is_present(None) is False
    assert is_present("") is False
    assert is_present("   ") is False
    assert is_present(0) is True
    assert is_present(False) is True
    assert is_present(False, allow_bool=False) is False
    assert first_present({"a": "", "b": "  ", "c": 0, "d": 5}, "a", "b", "c", "d") == 0
    assert normalize_rating_text(" 1\u20442 ") == "1/2"
    assert normalize_rating_text("\u22125 A") == "-5 A"
    assert normalize_rating_text("NaN") is None
    assert normalize_rating_text("inf kW") is None


def test_parse_decimal_number_validates_thousands_euro_and_plain() -> None:
    assert parse_decimal_number("1,200.5") == pytest.approx(1200.5)
    assert parse_decimal_number(".5") == pytest.approx(0.5)
    assert parse_decimal_number("1,23") is None
    assert parse_decimal_number("1,0000") is None
    assert parse_decimal_number("0,500") is None
    assert parse_decimal_number("1.2.3") is None
    assert parse_decimal_number("7,5", allow_euro_decimal=True) == pytest.approx(7.5)
    assert parse_decimal_number("0,5", allow_euro_decimal=True) == pytest.approx(0.5)
    assert parse_decimal_number("1,500,5", allow_euro_decimal=True) is None
    assert parse_decimal_number("5.", allow_trailing_dot=True) == pytest.approx(5.0)
    assert parse_decimal_number("5.", allow_trailing_dot=False) is None


def test_parse_quantity_policies_for_fractions_and_vulgar_chars() -> None:
    assert parse_quantity("1-1/2") == pytest.approx(1.5)
    assert parse_quantity("1 1/2") == pytest.approx(1.5)
    assert parse_quantity("1\u20131/2") == pytest.approx(1.5)
    assert parse_quantity("1\u00bd") == pytest.approx(1.5)
    assert parse_quantity("\u00be") == pytest.approx(0.75)
    assert parse_quantity("1\u20442") == pytest.approx(0.5)
    assert parse_quantity("1/0") is None
    assert parse_quantity("-1/2") is None
    assert parse_quantity("-1/2", policy=QuantityPolicy(allow_negative=True)) == pytest.approx(-0.5)

    strict_nameplate = QuantityPolicy(
        allow_vulgar=False,
        proper_fraction_only=True,
        reduced_fraction_only=True,
        require_positive_whole=True,
        allowed_denominators=frozenset({2, 3, 4, 5, 6, 8, 16}),
        single_digit_numerator=True,
        reject_leading_zero_frac=True,
    )
    assert parse_quantity("3/4", policy=strict_nameplate) == pytest.approx(0.75)
    assert parse_quantity("1,000-1/2", policy=strict_nameplate) == pytest.approx(1000.5)
    assert parse_quantity("2/4", policy=strict_nameplate) is None
    assert parse_quantity("3/2", policy=strict_nameplate) is None
    assert parse_quantity("1/7", policy=strict_nameplate) is None
    assert parse_quantity("01/2", policy=strict_nameplate) is None
    assert parse_quantity("\u00bd", policy=strict_nameplate) is None


def test_prefix_guards_and_si_scaling() -> None:
    assert has_unary_minus("-5 A", 1) is True
    assert has_unary_minus("10-20 A", 3) is False
    assert has_unary_minus("24V, -5 A", 6) is True
    assert preceded_by_numeric_slash("10/5 A", 3) is True
    assert preceded_by_numeric_slash("24VDC/5 A", 6) is False
    assert has_invalid_slash_prefix("24VDC/") is False
    assert has_invalid_slash_prefix("24VDC/1/") is True
    assert scale_si_unit(500.0, "mA") == pytest.approx(0.5)
    assert scale_si_unit(1.5, "kW") == pytest.approx(1500.0)
    assert scale_si_unit(2.0, "MW") == pytest.approx(2_000_000.0)
    assert scale_si_unit(5.0, "milliwatts") == pytest.approx(0.005)


def test_unit_convenience_parsers_and_eval_quantity_match() -> None:
    assert parse_power_kw("1/2 HP", hp_to_kw=HP_TO_KW) == pytest.approx(0.5 * HP_TO_KW)
    assert parse_power_kw("3/4 HP", hp_to_kw=HP_TO_KW_NOMINAL) == pytest.approx(
        0.75 * HP_TO_KW_NOMINAL
    )
    assert parse_power_kw("7,5 kW", allow_euro_decimal=True, strict_prefix=True) == pytest.approx(7.5)
    assert parse_power_watts("1/2 kW") == pytest.approx(500.0)
    assert parse_apparent_power_va("1-1/2 kVA") == pytest.approx(1500.0)
    assert parse_current_amps("500 mA") == pytest.approx(0.5)

    pat = re.compile(quantity_pattern("x_"))
    m = pat.fullmatch("2-3/4")
    assert m is not None
    assert eval_quantity_match(m, "x_") == pytest.approx(2.75)


def test_parse_phases_lenient_and_strict() -> None:
    for form in (1, "1", "1Ph", "1-phase", "single phase", "Single-Phase"):
        assert parse_phases(form, strict=True) == 1
        assert parse_phases(form, strict=False) == 1
    for form in (3, "3", "3Ph", "3-phase", "three phase", "Three-Phase", "", None):
        assert parse_phases(form, strict=True) == 3
        assert parse_phases(form, strict=False) == 3
    for bad in ("2Ph", "TBD", 0, 2, True):
        with pytest.raises(ValueError, match="Invalid Phases"):
            parse_phases(bad, strict=True)
    assert parse_phases("TBD", strict=False) == 3
    assert parse_phases(0, strict=False) == 3


_INTERNAL_DECIMAL_WHITESPACE = [
    "1 2",
    "120 240",
    "24 12",
    "100 500",
    "1 2.5",
    "1 000",
    "1, 000",
    "1 .5",
    "1. 5",
] + [
    f"24{chr(sep)}12"
    for sep in (9, 10, 13, 0x85, 0xA0, 0x1680, 0x2000, 0x2009, 0x2028, 0x202F, 0x205F, 0x3000)
]
_INTERNAL_DECIMAL_WHITESPACE += [
    f"+24{chr(sep)}12" for sep in (32, 0xA0, 0x2009, 0x202F)
]


@pytest.mark.parametrize("raw", _INTERNAL_DECIMAL_WHITESPACE)
def test_internal_decimal_whitespace_is_rejected(raw: str) -> None:
    from panelcad.core.power_budget import _bare_number, _parse_voltage_field

    assert parse_decimal_number(raw) is None
    assert parse_decimal_number(raw, allow_euro_decimal=True, allow_trailing_dot=True) is None
    assert _bare_number(raw) is None
    assert _parse_voltage_field(raw) == (None, "")


@pytest.mark.parametrize("pad", [" ", "\t", "\n", "\u00a0", "\u2009", "\u202f"])
@pytest.mark.parametrize(("raw", "expected"), [("24", 24.0), ("1,200.5", 1200.5), (".5", 0.5)])
def test_outer_decimal_whitespace_is_trimmed(pad: str, raw: str, expected: float) -> None:
    from panelcad.core.power_budget import _bare_number, _parse_voltage_field

    value = f"{pad}{raw}{pad}"
    assert parse_decimal_number(value) == pytest.approx(expected)
    assert _bare_number(value) == pytest.approx(expected)
    assert _parse_voltage_field(value) == (pytest.approx(expected), "")


def test_whitespace_after_sign_preserves_enclosure_watts() -> None:
    from panelcad.core.enclosure import parse_watts_value

    assert parse_decimal_number("+ 24") == 24.0
    assert parse_decimal_number("- 24", allow_negative=True) == -24.0
    assert parse_watts_value("+ 24 W") == 24.0
    assert parse_watts_value("+ 2 kW") == 2000.0
    assert parse_decimal_number("- 24", allow_negative=False) is None
    for sep in (" ", "\u00a0", "\u2009", "\u202f"):
        assert parse_decimal_number(f"-24{sep}12", allow_negative=True) is None


@pytest.mark.parametrize("raw", [
    "1 2",
    "120 240",
    "24 12",
    "100 500",
    "1 2.5",
    "120\u00a0240",
    "120\u2009240",
    "120\u202f240",
])
def test_internal_voltage_whitespace_does_not_cause_false_power_overload(
    raw: str, tmp_path: Path
) -> None:
    import csv

    from panelcad import Session

    session = Session.create("Whitespace voltage")
    session.place("nema.power.psu_24v_5a", ref="PS1", x=30.0, y=30.0)
    session.place("iec.loads.fan_24v", ref="FAN1", x=170.0, y=30.0)
    session.wire("PS1.plus", "FAN1.Lplus", net="24V")
    session.wire("FAN1.M", "PS1.minus", net="0V")
    sheet = session.project.sheets[0]
    supply = sheet.component("PS1")
    supply.properties.clear()
    supply.properties.update({"Vout": raw, "power_w": "1000 W"})
    load = sheet.component("FAN1")
    load.properties.clear()
    load.properties.update({
        "power_origin": "catalog",
        "power_source": "https://example.invalid/load",
        "current_a": "1.5 A",
    })

    report = session.power_budget()
    row = next(item for item in report["supplies"] if item["ref"] == "PS1")
    assert row["voltage"] == pytest.approx(24.0)
    assert row["steady_va"] == pytest.approx(36.0)
    assert row["ok_margin"] is True
    assert report["failed"] is False
    assert not [
        check for check in session.design_checks()
        if check["ref"] == "PS1" and str(check["check"]).startswith("control_power_")
    ]

    csv_path = tmp_path / "power_budget.csv"
    session.export_power_budget(csv_path)
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["voltage"] == "24"
    assert rows[0]["steady_va"] == "36"
    assert rows[0]["ok_margin"] == "yes"
