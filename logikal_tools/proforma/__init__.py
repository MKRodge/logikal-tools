"""
logikal_tools.proforma — Logikal proforma invoice parsers.

::

    from logikal_tools.proforma import ProformaExtractor

    extractor = ProformaExtractor()          # text-pattern extraction only
    extractor = ProformaExtractor(           # with YAML rules for product detection
        rules_path="/path/to/rules.yaml"
    )

Optional (requires ``pip install logikal-tools[slave-detection]``)::

    from logikal_tools.proforma import SlaveDetector
"""

from logikal_tools.proforma.extractor import ProformaExtractor  # noqa: F401

__all__ = ["ProformaExtractor"]
