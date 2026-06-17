"""
logikal_tools — Python parsers for Orgadata Logikal file formats.

Quick imports::

    from logikal_tools import OPTReportParser, parse_opt_report
    from logikal_tools import extract_ma, effective_cost, profile_waste
    from logikal_tools import parse_cut_opt_pdf, match_positions_to_db
    from logikal_tools.proforma import ProformaExtractor
    # Optional (requires opencv-python + numpy):
    from logikal_tools.proforma import SlaveDetector
"""

from logikal_tools.opt_parser import (  # noqa: F401
    OPTReportParser,
    OPTReport,
    PositionDrawing,
    QuotationPosition,
    parse_opt_report,
)
from logikal_tools.ma_extract import (  # noqa: F401
    extract_ma,
    effective_cost,
    profile_waste,
    SECTIONS,
)
from logikal_tools.cut_optimisation import (  # noqa: F401
    parse_cut_opt_pdf,
    match_positions_to_db,
)

__version__ = "0.1.0"
__author__ = "Mark Rodgers"
