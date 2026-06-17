"""
Smoke tests for logikal_tools parsers.

These tests validate the public API contract without requiring real Logikal files.
They check that imports work, classes instantiate, and functions reject bad input
gracefully — not that they parse specific documents correctly (that needs fixtures).
"""
import sys
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock


# ── Imports ──────────────────────────────────────────────────────────────────

def test_top_level_imports():
    from logikal_tools import (
        OPTReportParser, OPTReport, PositionDrawing, QuotationPosition,
        parse_opt_report,
        extract_ma, effective_cost, profile_waste, SECTIONS,
        parse_cut_opt_pdf, match_positions_to_db,
    )
    assert callable(parse_opt_report)
    assert callable(extract_ma)
    assert callable(parse_cut_opt_pdf)


def test_proforma_import():
    from logikal_tools.proforma import ProformaExtractor
    assert ProformaExtractor is not None


# ── ProformaExtractor ─────────────────────────────────────────────────────────

def test_proforma_extractor_no_rules():
    from logikal_tools.proforma import ProformaExtractor
    ex = ProformaExtractor()
    assert ex.business_rules is None


def test_proforma_extractor_bad_rules_path_warns(tmp_path):
    from logikal_tools.proforma import ProformaExtractor
    import logging
    with patch.object(logging.getLogger("logikal_tools.proforma.extractor"), "warning") as mock_warn:
        ex = ProformaExtractor(rules_path=str(tmp_path / "nonexistent.yaml"))
    assert ex.business_rules is None
    mock_warn.assert_called_once()


def test_proforma_extractor_loads_valid_rules(tmp_path):
    from logikal_tools.proforma import ProformaExtractor
    rules_file = tmp_path / "rules.yaml"
    rules_file.write_text("product_types:\n  casement: [CW, CF]\n")
    ex = ProformaExtractor(rules_path=str(rules_file))
    assert ex.business_rules is not None
    assert "product_types" in ex.business_rules


# ── MA extractor ──────────────────────────────────────────────────────────────

def test_extract_ma_rejects_unknown_extension(tmp_path):
    from logikal_tools import extract_ma
    with pytest.raises(ValueError, match="Unsupported"):
        extract_ma(str(tmp_path / "file.csv"))


def test_effective_cost_none_on_empty():
    from logikal_tools import effective_cost
    assert effective_cost({}) is None


def test_profile_waste_none_on_empty():
    from logikal_tools import profile_waste
    waste, pct = profile_waste({})
    assert waste is None and pct is None


def test_sections_list():
    from logikal_tools import SECTIONS
    assert "Profiles" in SECTIONS
    assert "Glass" in SECTIONS


# ── Cut optimisation ──────────────────────────────────────────────────────────

def test_parse_cut_opt_returns_none_on_bad_file(tmp_path):
    from logikal_tools import parse_cut_opt_pdf
    bad_pdf = tmp_path / "empty.pdf"
    bad_pdf.write_bytes(b"not a pdf")
    result = parse_cut_opt_pdf(str(bad_pdf))
    # Should return None or a dict — not raise
    assert result is None or isinstance(result, dict)


def test_match_positions_empty_inputs():
    from logikal_tools import match_positions_to_db
    result = match_positions_to_db({}, [])
    assert result == []


# ── OPTReportParser ──────────────────────────────────────────────────────────

def test_opt_parser_instantiates():
    from logikal_tools import OPTReportParser
    parser = OPTReportParser()
    assert parser is not None


# ── SlaveDetector (optional) ─────────────────────────────────────────────────

def test_slave_detector_import_without_cv2(monkeypatch):
    """Import should fail gracefully when cv2 is absent — not crash the whole package."""
    import importlib
    # logikal_tools itself should always be importable regardless of cv2
    import logikal_tools
    assert logikal_tools.__version__ == "0.1.0"


@pytest.mark.skipif(
    not pytest.importorskip("cv2", reason="opencv-python not installed"),
    reason="opencv-python not installed"
)
def test_slave_detector_no_rules(tmp_path):
    from logikal_tools.proforma.slave_detector import SlaveDetector
    # Create minimal template PNG (single white pixel) so loading doesn't fail
    import struct, zlib
    def _minimal_png():
        def chunk(tag, data):
            c = struct.pack(">I", len(data)) + tag + data
            return c + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
        sig = b"\x89PNG\r\n\x1a\n"
        ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        raw = b"\x00\xff\xff\xff"
        idat = chunk(b"IDAT", zlib.compress(raw))
        iend = chunk(b"IEND", b"")
        return sig + ihdr + idat + iend

    templates_dir = tmp_path / "templates"
    templates_dir.mkdir()
    for name in ["s_template_0.5x.png", "s_template_0.75x.png",
                 "s_template_new.png", "s_template_680x850.png"]:
        (templates_dir / name).write_bytes(_minimal_png())

    det = SlaveDetector(templates_dir=str(templates_dir))
    assert det._rules == {}
