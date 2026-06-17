"""
logikal_tools.opt_parser — OPT Report Parser v2.0
==================================================
Parses combined Orgadata Logikal OPT reports (Position Drawing + Quotation).

Extracts Level 1 fields (raw labeled text) from new combined report format.
Compatible with Level 2 (ProformaExtractor) and Level 3 (YAML rules).

Usage::

    from logikal_tools import OPTReportParser, parse_opt_report
    report = parse_opt_report("JobXYZ.pdf")
    for pos in report.positions:
        print(pos.position_id, pos.model)
"""

from dataclasses import dataclass, field
from typing import Optional, List, Dict, Tuple
from datetime import datetime, date
import re
import time
import logging
import pdfplumber
from pathlib import Path
import yaml

logger = logging.getLogger(__name__)


@dataclass
class PositionDrawing:
    """Data extracted from Position Drawing page (Section 1)"""
    position_id: str
    phase: Optional[str]
    model: str
    quantity: str
    system: str
    size: str  # "900 x 2,000 mm"
    view: Optional[str] = None  # Usually "Exterior View"
    customer_ref: Optional[str] = None  # New format only: e.g. "GW-02", "CLEAR OPENING", "GW-01 - PATIO OPTION"


@dataclass
class QuotationPosition:
    """Data extracted from Quotation page (Section 2)"""
    position_id: str
    quantity: str
    description: str
    system: str
    colours: str
    glazing: str
    frame: List[str]  # Can be ["35 mm"] or ["35 mm", "32.3 mm", "20 mm"]
    window_vent: str
    add_on_profile: Optional[str]
    window_hardware: str
    door_hardware: Optional[str] = None  # For sliders
    price: float = 0.0
    total: float = 0.0
    position_type: str = 'drawing'  # 'drawing' | 'text'
    unit: str = 'Pcs'               # 'Pcs' | 'pc' | 'm' | 'm²'

    # Optional fields
    site_rating: Optional[str] = None
    wall_connection: Optional[str] = None
    mullion_transom: Optional[str] = None
    additional_articles: Optional[List[str]] = None
    brief_description: Optional[str] = None
    phase: Optional[str] = None


@dataclass
class OPTReport:
    """Complete parsed OPT report"""
    # Header (from page 1)
    project_name: str
    company_name: str
    address: str
    person_in_charge: str
    date: date

    # Phase grouping
    phases: Dict[Optional[str], List[str]] = field(default_factory=dict)  # phase_name -> [position_ids]

    # Position data
    drawings: Dict[str, PositionDrawing] = field(default_factory=dict)  # position_id -> drawing
    quotations: Dict[str, QuotationPosition] = field(default_factory=dict)  # position_id -> quotation

    # Section boundary (0-indexed page where quotation section begins)
    # Passed to opt_import._extract_images_from_opt_report to avoid independent re-detection.
    quotation_start_page: int = 0


class OPTReportParser:
    """
    Parse combined Logikal OPT reports (Position Drawing + Quotation).

    Extracts Level 1 fields (raw labeled text) from new report format.
    """

    def __init__(self):
        self.pdf = None
        self.pdf_path = None
        _config_path = Path(__file__).parent / 'parsing_config.yaml'
        with open(_config_path, 'r') as _f:
            self._parsing_config = yaml.safe_load(_f)

    def parse(self, pdf_path: str) -> OPTReport:
        """
        Main entry point: Parse complete OPT report.

        Args:
            pdf_path: Path to the OPT report PDF

        Returns:
            OPTReport with all positions, drawings, and quotations
        """
        self.pdf_path = Path(pdf_path)

        if not self.pdf_path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")

        last_error = None
        for attempt in range(2):
            try:
                with pdfplumber.open(str(self.pdf_path)) as pdf:
                    self.pdf = pdf
                    return self._parse_pdf(pdf)
            except Exception as e:
                last_error = e
                if attempt == 0:
                    logger.warning(f"Failed to open PDF (attempt 1): {e} — retrying in 1s")
                    time.sleep(1)
        raise last_error

    def _parse_pdf(self, pdf) -> OPTReport:
        """Parse the already-opened PDF. Called by parse() inside the retry loop."""
        total_pages = len(pdf.pages)
        logger.debug(f"Opened PDF: {self.pdf_path.name} ({total_pages} pages)")

        # 1. Identify section boundary
        quotation_start_page = self._find_quotation_start()

        # 2. Parse header from page 1 and extract date from quotation section
        if quotation_start_page > 0:
            header = self._parse_header(pdf.pages[0])
        else:
            # Text-only PDF: quotation starts at page 0 — no drawing pages exist.
            # _parse_header() is designed for drawing pages; running it on the quotation
            # page produces garbage in the address field. Return safe defaults.
            # Company name and date are extracted by the dedicated quotation extractors below.
            header = {
                'project_name': '',
                'company_name': '',
                'address': '',
                'person_in_charge': '',
                'date': datetime.now().date()
            }
        quotation_date = self._extract_date_from_quotation(range(quotation_start_page, total_pages))
        if quotation_date:
            header['date'] = quotation_date

        # Override company name from Quotation page (clean single-line format,
        # avoids column-merging issues in Position Drawing header)
        company_from_quotation = self._extract_company_from_quotation(quotation_start_page)
        if company_from_quotation:
            header['company_name'] = company_from_quotation
            header['project_name'] = company_from_quotation

        logger.debug(f"Company name resolved: {header.get('company_name')!r}")

        # 3. Parse Position Drawings (Section 1)
        drawings = self._parse_position_drawings(range(0, quotation_start_page))

        # 4. Parse Quotation (Section 2)
        quotations = self._parse_quotation(range(quotation_start_page, total_pages))

        # 4b. Propagate customer_ref from drawings → quotations as brief_description.
        # The drawing page Position: line has the full unambiguous customer ref on one line
        # (e.g. "GW-01 - PATIO OPTION - SCH156"); quotation cells wrap, making reconstruction
        # unreliable there. This acts as a reliable fallback for multi-line Position cells.
        for pos_id, drawing in drawings.items():
            if drawing.customer_ref and pos_id in quotations:
                q = quotations[pos_id]
                if not q.brief_description:
                    q.brief_description = drawing.customer_ref

        # 5. Group by phase
        phases = self._group_by_phase(drawings)

        # 6. Validate positions match
        self._validate_positions(drawings, quotations)

        return OPTReport(
            project_name=header['project_name'],
            company_name=header['company_name'],
            address=header['address'],
            person_in_charge=header['person_in_charge'],
            date=header['date'],
            phases=phases,
            drawings=drawings,
            quotations=quotations,
            quotation_start_page=quotation_start_page,
        )

    def _parse_header(self, first_page) -> Dict[str, any]:
        """
        Parse report header from first page.

        Returns:
            Dict with project_name, company_name, address, person_in_charge, date
        """
        text = first_page.extract_text()
        lines = text.split('\n')

        header = {
            'project_name': '',
            'company_name': '',
            'address': '',
            'person_in_charge': '',
            'date': datetime.now().date()
        }

        # Company name comes from Quotation page (_extract_company_from_quotation),
        # so we only need person_in_charge and address from the header.
        person_in_charge_line_idx = None

        for i, line in enumerate(lines):
            if 'Person in Charge:' in line:
                person_in_charge_line_idx = i
                header['person_in_charge'] = line.split('Person in Charge:')[1].strip()
                break

        # Address: lines after the Person in Charge line (or company name line),
        # before position data keywords
        address_parts = []
        _addr_cfg = self._parsing_config.get('address_extraction', {})
        position_keywords = _addr_cfg.get('position_start_keywords', ['Position:', 'Model:', 'Quantity:', 'System:'])
        skip_keywords = _addr_cfg.get('skip_keywords', ['Project Name:', 'Person in Charge:', 'Position Drawing'])

        if person_in_charge_line_idx is not None:
            # Standard case: address starts after "Person in Charge:" line
            start_idx = person_in_charge_line_idx + 1
        else:
            # Fallback: no "Person in Charge:" found.
            # Address starts after the company name line (line after "Project Name:" line).
            # Find the "Project Name:" line, then skip past it and the full company name line.
            start_idx = None
            for i, line in enumerate(lines):
                if 'Project Name:' in line:
                    # Next line is typically the full company name,
                    # then address follows. Skip to i+2.
                    start_idx = i + 2
                    break
            if start_idx is None:
                start_idx = 2  # Last resort: skip first 2 lines (header)

        for i in range(start_idx, len(lines)):
            line = lines[i].strip()
            if any(kw in line for kw in position_keywords):
                break
            if line and not any(kw in line for kw in skip_keywords):
                address_parts.append(line)

        header['address'] = ' '.join(address_parts)

        return header

    def _find_quotation_start(self) -> int:
        """
        Find page number (0-indexed) where 'Quotation' header appears.

        Returns:
            Page index where quotation section starts
        """
        for i, page in enumerate(self.pdf.pages):
            text = page.extract_text()
            text_upper = text.upper() if text else ''
            if text_upper and 'QUOTATION' in text_upper and 'PROJECT:' in text_upper:
                return i

        # Fallback — warn so this shows up in logs if the PDF format changes
        fallback = len(self.pdf.pages) // 2
        logger.warning(
            f"Could not find 'Quotation' header in PDF — using page {fallback} as fallback. "
            f"PDF may have an unexpected structure."
        )
        return fallback

    @property
    def _quotation_field_prefixes(self) -> tuple:
        """Field prefixes on the Quotation page — loaded from parsing_config.yaml."""
        prefixes = self._parsing_config.get('quotation_parsing', {}).get(
            'quotation_field_prefixes',
            # Fallback if config is unavailable — keeps parser working offline
            ['DATE:', 'PERSON IN CHARGE:', 'QUOTATION NO:', 'REFERENCE:',
             'CURRENCY:', 'PAYMENT TERMS:', 'VAT:', 'PROJECT:', 'QUOTATION',
             'POSITION'],
        )
        return tuple(p.upper() for p in prefixes)

    def _is_quotation_field_line(self, line: str) -> bool:
        """Return True if line starts a new Quotation-page field (not a continuation)."""
        upper = line.upper()
        return any(upper.startswith(prefix) for prefix in self._quotation_field_prefixes)

    def _extract_company_from_quotation(self, page_idx: int) -> Optional[str]:
        """
        Extract company name from the Quotation page's "Project:" line.

        Handles company names that wrap onto a second line, e.g.:
            Project: OBSIDIAN GLASS GLAZING WINDOWS AND DOORS
            LTD

        Reads the Project: line then appends subsequent non-blank, non-field
        lines until a blank line or a new field heading is encountered.

        Returns:
            Full company name, or None if not found
        """
        if page_idx >= len(self.pdf.pages):
            return None

        text = self.pdf.pages[page_idx].extract_text()
        if not text:
            return None

        lines = text.split('\n')
        for i, line in enumerate(lines):
            line = line.strip()
            if line.upper().startswith('PROJECT:'):
                company = line[len('PROJECT:'):].strip()
                # Collect any continuation lines (wrapped long company names)
                for next_line in lines[i + 1:]:
                    next_line = next_line.strip()
                    if not next_line:
                        break  # blank line ends the field
                    if self._is_quotation_field_line(next_line):
                        break  # next field starts
                    company = (company + ' ' + next_line).strip()
                if company:
                    logger.debug(f"Extracted company name from quotation page: {company!r}")
                    return company

        return None

    def _parse_position_drawings(self, pages_range) -> Dict[str, PositionDrawing]:
        """
        Parse all Position Drawing pages (Section 1).

        Returns:
            Dict mapping position_id -> PositionDrawing
        """
        drawings = {}

        for page_idx in pages_range:
            if page_idx >= len(self.pdf.pages):
                break

            page = self.pdf.pages[page_idx]
            text = page.extract_text()

            if not text:
                continue

            # Extract fields from this position drawing page
            drawing_data = self._extract_position_drawing_fields(text)

            if drawing_data and drawing_data['position_id']:
                position_id = drawing_data['position_id']
                drawings[position_id] = PositionDrawing(
                    position_id=position_id,
                    phase=drawing_data.get('phase'),
                    model=drawing_data.get('model', ''),
                    quantity=drawing_data.get('quantity', ''),
                    system=drawing_data.get('system', ''),
                    size=drawing_data.get('size', ''),
                    view=drawing_data.get('view'),
                    customer_ref=drawing_data.get('customer_ref')
                )

        return drawings

    def _extract_position_drawing_fields(self, text: str) -> Dict[str, any]:
        """
        Extract fields from Position Drawing page text.

        Returns:
            Dict with position_id, phase, model, quantity, system, size, view
        """
        lines = text.split('\n')
        data = {
            'position_id': None,
            'phase': None,
            'customer_ref': None,
            'model': '',
            'quantity': '',
            'system': '',
            'size': '',
            'view': None
        }

        _known_prefixes = ('Position:', 'Model:', 'Quantity:', 'System:', 'Size:', 'View:')
        last_field = None

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # Position: 001, Slider or Position: 001, Slider, Phase: BiFold Profile Types
            if line.startswith('Position:'):
                position_id, phase, customer_ref = self._extract_position_id_and_phase(line)
                data['position_id'] = position_id
                data['phase'] = phase
                data['customer_ref'] = customer_ref
                last_field = 'phase'

            elif line.startswith('Model:'):
                data['model'] = line.split('Model:')[1].strip()
                last_field = 'model'

            elif line.startswith('Quantity:'):
                data['quantity'] = line.split('Quantity:')[1].strip()
                last_field = 'quantity'

            elif line.startswith('System:'):
                data['system'] = line.split('System:')[1].strip()
                last_field = 'system'

            elif line.startswith('Size:'):
                data['size'] = line.split('Size:')[1].strip()
                last_field = 'size'

            elif line.startswith('View:'):
                data['view'] = line.split('View:')[1].strip()
                last_field = 'view'

            elif (last_field == 'phase'
                  and data['phase'] is not None
                  and not any(line.startswith(p) for p in _known_prefixes)):
                # Continuation of a wrapped Phase value
                data['phase'] = (data['phase'] + ' ' + line).strip()

        return data

    def _extract_position_id_and_phase(self, position_field: str) -> Tuple[str, Optional[str], Optional[str]]:
        """
        Extract position ID, phase, and customer_ref from Position field.

        Examples:
            "Position: 001, Slider" → ("001", None, None)
            "Position: GW-02 - SCH148, Phase: PROJECT ARBORA" → ("SCH148", "PROJECT ARBORA", "GW-02")
            "Position: GW-01 - PATIO OPTION - SCH156, Phase: ..." → ("SCH156", ..., "GW-01 - PATIO OPTION")

        Returns:
            (position_id, phase_name, customer_ref)
        """
        # Remove "Position:" prefix
        position_field = position_field.replace('Position:', '').strip()

        parts = [p.strip() for p in position_field.split(',')]

        if not parts:
            return None, None, None

        first_part = parts[0]  # e.g. "GW-02 - SCH148" or "GW-01 - PATIO OPTION - SCH156"

        # New format: internal ref is the ` - ` separated segment that is pure letters+digits
        # e.g. SCH148, GAPPY1, MCW3 — customer-abbreviation agnostic
        internal_ref = None
        customer_ref = None
        if ' - ' in first_part:
            segments = [s.strip() for s in first_part.split(' - ')]
            for i in range(len(segments) - 1, -1, -1):
                segment = segments[i]
                if re.match(r'^[A-Za-z]{2,}\d+$', segment):
                    internal_ref = segment
                    # Customer ref = all segments before the internal ref
                    customer_ref = ' - '.join(segments[:i]) or None
                    break

        if internal_ref:
            position_id = internal_ref
        else:
            position_id = self._normalize_position_id(first_part)  # old-format fallback

        # Check for phase in remaining parts
        phase = None
        for part in parts:
            if part.startswith('Phase:'):
                phase = part.replace('Phase:', '').strip()
                break

        return position_id, phase, customer_ref

    def _normalize_position_id(self, position_id: str) -> str:
        """
        Normalize position ID by removing semantic suffixes.

        Examples:
            "BiFold23a - Unglazed" → "BiFold23a"
            "Door21 - Glazed" → "Door21"
            "001" → "001"
        """
        if not position_id:
            return position_id

        # Strip semantic suffixes like " - Unglazed", " - Glazed"
        # Capture position IDs with optional space-separated numeric suffix
        # Examples: "CORVISION 1", "CORVISION", "001", "Door21", "BiFold23a"
        match = re.match(r'^([A-Za-z0-9&]+(?:\s+\d+)?)', position_id)
        if match:
            return match.group(1)

        return position_id

    def _parse_quotation(self, pages_range) -> Dict[str, QuotationPosition]:
        """
        Parse Quotation section (Section 2).

        Handles positions that span multiple pages by concatenating all
        quotation text first, then splitting by position ID markers.

        Returns:
            Dict mapping position_id -> QuotationPosition
        """
        self._extract_date_from_quotation(pages_range)
        skip_words = set(self._parsing_config.get('quotation_parsing', {}).get('skip_words', []))

        all_text, phase_headers = self._collect_quotation_text_and_phases(pages_range, skip_words)
        if not all_text:
            return {}

        default_phase = phase_headers[0][1] if phase_headers else None

        position_pattern = re.compile(
            r'^([A-Za-z0-9][A-Za-z0-9\-\s&]*?)\s+(\d+\s+[Pp][Cc][Ss])(?:\s+([\d,\.]+)\s+([\d,\.]+))?\s*$',
            re.MULTILINE
        )
        matches = list(position_pattern.finditer(all_text))
        if not matches:
            logger.debug("No drawing positions found in quotation section — checking for text positions.")

        quotations = self._parse_drawing_positions(all_text, matches)
        quotations.update(self._parse_text_positions(all_text, phase_headers, default_phase, quotations, skip_words))

        if not quotations:
            logger.warning(
                "No positions found in quotation section (neither drawing nor text). "
                "PDF format may have changed."
            )
            logger.warning("Quotation section extracted text (for diagnosis):\n%s", all_text)

        return quotations

    def _collect_quotation_text_and_phases(self, pages_range, skip_words: set):
        """Concatenate all quotation page text and detect phase headers.

        Step 1: Bold phase-header detection on first page only.
        Step 1b: Text-pattern fallback when bold detection finds nothing.

        Returns:
            (all_text, phase_headers) where phase_headers = [(offset, name), ...]
        """
        all_text = ""
        phase_headers = []

        for enum_idx, page_idx in enumerate(pages_range):
            if page_idx >= len(self.pdf.pages):
                break
            page = self.pdf.pages[page_idx]
            page_text = page.extract_text() or ''
            # Guard 1: position rows live ONLY in the table body, which begins at the
            # bold "Position Quantity Description ..." column header. Drop everything
            # above that header on each quotation page so the letterhead furniture
            # (company name, address, date, "Quotation", "Project:") can never be
            # parsed as a position. Symptom this prevents: an address line such as
            # "Unit 44a Avenue 2," (ends in a number) was fabricated into a phantom
            # text position "Unit 44". Falls through untouched if no header is found
            # on the page (don't lose content).
            _hdr = re.search(r'^[ \t]*Position[ \t]+Quantity\b', page_text, re.MULTILINE)
            if _hdr:
                page_text = page_text[_hdr.start():]
            cumulative_offset = len(all_text)
            # Bold phase-header detection: first page only, and only if phase not yet known.
            # Later pages contain bold dimension values (e.g. "55 mm", "32.3 mm") that would
            # otherwise be mis-detected as phase headers → phantom text positions.
            if enum_idx == 0 and not phase_headers:
                for bold_text in self._extract_bold_phase_headers(page):
                    words = bold_text.split()
                    if not words or not words[0][0].isalnum():
                        continue
                    if words[0] in skip_words:
                        continue
                    # A bold line qualifies as a phase header if it has a word with ≥3
                    # alphabetic characters (e.g. "PROJECT ARBORA") OR an alphanumeric
                    # code mixing letters and digits (e.g. "1XV", "2A"). This still
                    # filters measurement units ("mm"), single-char tokens ("x"), and
                    # pure-numeric dimension fragments ("2100", "55") that appear on
                    # bold wrapped lines.
                    _has_long_word = max(sum(1 for c in w if c.isalpha()) for w in words) >= 3
                    _has_alnum_code = any(
                        any(c.isalpha() for c in w) and any(c.isdigit() for c in w)
                        for w in words
                    )
                    if not (_has_long_word or _has_alnum_code):
                        continue
                    pattern = r'\s+'.join(re.escape(w) for w in words)
                    m = re.search(pattern, page_text)
                    if m:
                        phase_headers.append((cumulative_offset + m.start(), ' '.join(words)))
            if page_text:
                all_text += page_text + "\n"

        # Step 1b: Text-pattern fallback — used when bold font detection returns nothing.
        if not phase_headers and all_text:
            _phase_header_re = re.compile(
                r'^([A-Za-z]{2,}\d+[ \t]+[A-Za-z][A-Za-z \t]*)[ \t]*$',
                re.MULTILINE
            )
            for _ph_m in _phase_header_re.finditer(all_text):
                _ph_name = ' '.join(_ph_m.group(1).split())
                if _ph_name.split()[0] not in skip_words:
                    phase_headers.append((_ph_m.start(), _ph_name))
            phase_headers.sort(key=lambda x: x[0])

        return all_text, phase_headers

    def _parse_drawing_positions(self, all_text: str, matches: list) -> Dict[str, QuotationPosition]:
        """Parse drawing positions from position_pattern matches (Step 3).

        Returns:
            Dict of position_id -> QuotationPosition for drawing (Pcs) positions.
        """
        quotations = {}
        for idx, match in enumerate(matches):
            potential_id = match.group(1)
            if potential_id in ['Position', 'Positions', 'Total', 'Project']:
                continue

            start = match.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(all_text)
            quotation_data = self._extract_quotation_fields(all_text[start:end])

            if quotation_data and quotation_data['position_id']:
                position_id = quotation_data['position_id']
                qty_raw = quotation_data.get('quantity', '')
                unit_match = re.search(r'[Pp][Cc][Ss]', qty_raw)
                unit = unit_match.group(0) if unit_match else 'Pcs'
                quotations[position_id] = QuotationPosition(
                    position_id=position_id,
                    quantity=qty_raw,
                    description=quotation_data.get('description', ''),
                    system=quotation_data.get('system', ''),
                    colours=quotation_data.get('colours', ''),
                    glazing=quotation_data.get('glazing', ''),
                    frame=quotation_data.get('frame', []),
                    window_vent=quotation_data.get('window_vent', ''),
                    add_on_profile=quotation_data.get('add_on_profile'),
                    window_hardware=quotation_data.get('window_hardware', ''),
                    door_hardware=quotation_data.get('door_hardware'),
                    price=quotation_data.get('price', 0.0),
                    total=quotation_data.get('total', 0.0),
                    wall_connection=quotation_data.get('wall_connection'),
                    mullion_transom=quotation_data.get('mullion_transom'),
                    brief_description=quotation_data.get('brief_description'),
                    unit=unit,
                )
        return quotations

    def _parse_text_positions(self, all_text: str, phase_headers: list, default_phase,
                               drawing_quotations: dict, skip_words: set) -> Dict[str, QuotationPosition]:
        """Find text/supplementary positions not captured as drawing positions (Step 4).

        Scans all quotation text for rows with bare quantities (no "Pcs").
        Applies guards: skip_words, no-digit pos_id, single-char pos_id.

        Returns:
            Dict of new text position_id -> QuotationPosition (IDs already in
            drawing_quotations are skipped).
        """
        text_positions = {}
        text_pos_row_pattern = re.compile(
            r'^([A-Za-z0-9][A-Za-z0-9\- \t]*?)[ \t]+([\d,\.]+)(?:[ \t]+([Pp][Cc]))?(?:[ \t]+([\d,\.]+)[ \t]+([\d,\.]+))?[ \t]*$',
            re.MULTILINE
        )

        logger.debug("TEXT_POS _phase_headers=%r  _default_phase=%r", phase_headers, default_phase)
        row_matches = list(text_pos_row_pattern.finditer(all_text))
        _code_re = re.compile(r'^[A-Za-z]{2,}\d+$')

        for row_idx, row_match in enumerate(row_matches):
            pos_id_raw = row_match.group(1)
            if pos_id_raw in skip_words:
                continue

            # Step A: strip merged bold phase prefix from pos_id_raw
            effective_raw = pos_id_raw
            _phase_from_merge = None
            for _, bold_phase in phase_headers:
                if effective_raw.startswith(bold_phase + ' '):
                    _phase_from_merge = bold_phase
                    effective_raw = effective_raw[len(bold_phase):].strip()
                    break

            # Step B: rightmost position code + ' - ' customer reference logic
            _segs = [s for s in re.split(r'[\s\-]+', effective_raw) if s]
            pos_id = None
            _customer_ref = None
            for _rev_i, _seg in enumerate(reversed(_segs)):
                if _code_re.match(_seg):
                    pos_id = _seg
                    _fwd_idx = len(_segs) - 1 - _rev_i
                    _prefix = _segs[:_fwd_idx]
                    if ' - ' in effective_raw and _prefix:
                        _customer_ref = ' '.join(_prefix)
                    break
            # Track whether a "- CODE" continuation line was consumed so we can
            # strip it from desc_text below (it belongs to the position header, not description).
            _continuation_line = None

            if pos_id is None:
                pos_id = self._normalize_position_id(effective_raw)
                if not any(c.isdigit() for c in pos_id):
                    # pdfplumber sometimes wraps the position code onto the next line with a
                    # "- " prefix, e.g.:
                    #   "CORNER POST 1 pc 105.00 105.00"   ← pos_id_raw = "CORNER POST"
                    #   "- GAPOL6"                          ← actual code on next line
                    # Peek at the first line after the row match and extract the code.
                    _peek_end = (
                        row_matches[row_idx + 1].start()
                        if row_idx + 1 < len(row_matches)
                        else len(all_text)
                    )
                    _peek = all_text[row_match.end():_peek_end].lstrip('\n')
                    _first_peek_line = _peek.split('\n')[0].strip() if _peek else ''
                    _cont_match = re.match(r'^[-–]\s*(.+)', _first_peek_line) if _first_peek_line else None
                    if _cont_match:
                        _cont_segs = [s for s in re.split(r'[\s\-]+', _cont_match.group(1).strip()) if s]
                        for _seg in reversed(_cont_segs):
                            if _code_re.match(_seg):
                                pos_id = _seg
                                _customer_ref = effective_raw  # e.g. "CORNER POST"
                                _continuation_line = _first_peek_line
                                logger.debug(
                                    "TEXT_POS: resolved wrapped code %r from continuation line %r "
                                    "(description prefix: %r)",
                                    pos_id, _first_peek_line, _customer_ref,
                                )
                                break
                    if not any(c.isdigit() for c in pos_id):
                        # Multi-line position name: code appears on a bare subsequent line
                        # without a "- " prefix, e.g.:
                        #   "TRIPLE 1 pc 506.00 506.00"   ← pos_id_raw = "TRIPLE"
                        #   "GLAZED UNIT -"                ← continuation (part of name)
                        #   "MBA4"                          ← standalone code, no dash prefix
                        _all_peek_lines = [l.strip() for l in _peek.split('\n') if l.strip()]
                        for _line_idx, _peek_line in enumerate(_all_peek_lines[:5]):
                            if _code_re.match(_peek_line):
                                pos_id = _peek_line
                                # Consumed lines (including the code itself) are stored so
                                # they get stripped from desc_text below.
                                _continuation_line = '\n'.join(_all_peek_lines[:_line_idx + 1])
                                # Build human-readable brief_description from position name
                                _parts = [effective_raw.strip('-').strip()]
                                for _pl in _all_peek_lines[:_line_idx]:
                                    _clean = _pl.strip('-').strip()
                                    if _clean:
                                        _parts.append(_clean)
                                _customer_ref = ' '.join(p for p in _parts if p)
                                logger.debug(
                                    "TEXT_POS: resolved multi-line position name "
                                    "code=%r from line %d customer_ref=%r",
                                    pos_id, _line_idx, _customer_ref,
                                )
                                break
                if not any(c.isdigit() for c in pos_id):
                    logger.debug("TEXT_POS: skipping %r — fallback pos_id %r has no digits", pos_id_raw, pos_id)
                    continue
                if len(pos_id) == 1:
                    logger.debug("TEXT_POS: skipping %r — single-char pos_id %r is a dimension fragment", pos_id_raw, pos_id)
                    continue

            _phase = _phase_from_merge
            if not _phase:
                for _ph_offset, _ph_name in reversed(phase_headers):
                    if _ph_offset < row_match.start():
                        _phase = _ph_name
                        break
            if not _phase:
                _phase = default_phase

            if pos_id in drawing_quotations:
                continue

            # Guard 2: a genuine Logikal position code never contains whitespace
            # (KEY3, MBA4, GAPOL6). A spaced id here means the row was page furniture
            # the _normalize_position_id fallback turned into a fragment (e.g. address
            # line "Unit 44a Avenue 2," -> "Unit 44"), not a real position. Legitimate
            # text positions always resolve to a bare code via Step B or the peek logic.
            if ' ' in pos_id or '\t' in pos_id:
                logger.debug("TEXT_POS: skipping %r — resolved id %r is not a bare Logikal code (has whitespace)",
                             pos_id_raw, pos_id)
                continue

            logger.debug("TEXT_POS row: pos_id_raw=%r  effective_raw=%r  _phase_from_merge=%r  pos_id=%r  _customer_ref=%r",
                         pos_id_raw, effective_raw, _phase_from_merge, pos_id, _customer_ref)

            qty_str = row_match.group(2)
            if qty_str.startswith('0'):
                continue
            unit = row_match.group(3) or ''
            # Guard 3: a genuine text position is a priced line item with an explicit
            # singular unit ("pc") — that is the system's defining rule for a text
            # position. A row without a unit is description furniture: e.g. a customer/
            # room reference like "WF07-14 BED 2" whose trailing room number ("2") got
            # matched as a quantity, fabricating a phantom code "WF07". Require the unit.
            if not unit:
                logger.debug("TEXT_POS: skipping %r (id=%r) — no 'pc' unit, not a real line item",
                             pos_id_raw, pos_id)
                continue
            try:
                price = float(row_match.group(4).replace(',', '')) if row_match.group(4) else 0.0
                total = float(row_match.group(5).replace(',', '')) if row_match.group(5) else 0.0
            except ValueError:
                price = 0.0
                total = 0.0

            desc_start = row_match.end()
            desc_end = (
                row_matches[row_idx + 1].start()
                if row_idx + 1 < len(row_matches)
                else len(all_text)
            )
            desc_text = all_text[desc_start:desc_end].strip()

            # If the continuation line ("- GAPOL6") was consumed as the position code,
            # remove it from desc_text so it doesn't appear in the description.
            if _continuation_line and desc_text.startswith(_continuation_line):
                desc_text = desc_text[len(_continuation_line):].strip()

            page_header = re.compile(r'^\s*Position\s+Quantity', re.MULTILINE)
            hdr_match = page_header.search(desc_text)
            if hdr_match:
                desc_text = desc_text[:hdr_match.start()].strip()

            # Fallback: use first line of description as brief_description when the
            # position name had no pre-code prefix (e.g. "BJG550" alone gives no prefix).
            if not _customer_ref and desc_text:
                _customer_ref = desc_text.split('\n')[0].strip()

            text_positions[pos_id] = QuotationPosition(
                position_id=pos_id,
                quantity=qty_str,
                description=desc_text,
                system='',
                colours='',
                glazing='',
                frame=[],
                window_vent='',
                add_on_profile=None,
                window_hardware='',
                price=price,
                total=total,
                position_type='text',
                unit=unit,
                brief_description=_customer_ref,
                phase=_phase,
            )
            logger.info(f"Found text position: {pos_id} (qty={qty_str}, price={price})")

        return text_positions

    def _extract_bold_phase_headers(self, page) -> list:
        """Return text of bold-only lines on this page (phase headers in quotation table).

        Phase headers in Logikal quotation tables are always rendered bold.
        Address lines, position rows, and description text are not bold.
        Uses y_tolerance=1 to keep adjacent rows separate even when pdfplumber
        would merge them with its default y_tolerance=3.
        """
        if not page.chars:
            return []
        line_chars = {}
        for char in page.chars:
            if char['text'] in ('', '\n', '\r', '\t', '\x00'):
                continue
            y = round(char['top'])
            matched_y = None
            for by in line_chars:
                if abs(by - y) <= 1:
                    matched_y = by
                    break
            if matched_y is None:
                matched_y = y
                line_chars[matched_y] = []
            line_chars[matched_y].append(char)
        result = []
        for y in sorted(line_chars):
            chars = sorted(line_chars[y], key=lambda c: c['x0'])
            # Extract leading bold segment — stops at first non-bold char.
            # This handles the case where pdfplumber merges a bold phase header
            # row with the following non-bold position row (y-coords within 1pt).
            bold_chars = []
            for c in chars:
                if 'bold' in c.get('fontname', '').lower():
                    bold_chars.append(c)
                else:
                    break
            if bold_chars:
                line_text = ''.join(c['text'] for c in bold_chars).strip()
                if line_text:
                    result.append(line_text)
        return result

    def _extract_date_from_quotation(self, pages_range) -> Optional[date]:
        """Extract date from quotation section header."""
        if not pages_range:
            return None

        first_page_idx = list(pages_range)[0]
        if first_page_idx >= len(self.pdf.pages):
            return None

        text = self.pdf.pages[first_page_idx].extract_text()

        # Look for "Date: DD/MM/YYYY" (case-insensitive — Logikal uses "DATE:")
        match = re.search(r'Date:\s*(\d{2}/\d{2}/\d{4})', text, re.IGNORECASE)
        if match:
            date_str = match.group(1)
            try:
                return datetime.strptime(date_str, '%d/%m/%Y').date()
            except ValueError:
                pass

        return None

    def _extract_quotation_fields(self, text: str) -> Dict[str, any]:
        """
        Extract fields from Quotation page text.

        Returns:
            Dict with position_id, quantity, description, system, colours, glazing,
            frame, window_vent, add_on_profile, hardware, price, total
        """
        raw_lines = text.split('\n')

        # Pre-processing: join lines where a position name (ending with a Logikal code)
        # is on its own line and the quantity ("1 Pcs ...") wraps to the next line.
        # Example split by pdfplumber:
        #   "1ST FLOOR BED2 - GAPBOU34"   ← position name, no qty
        #   "1 Pcs 810.33 810.33"          ← qty only
        # Without merging, neither line matches position_match → position silently missed.
        _logikal_code_end = re.compile(r'^[A-Za-z0-9][A-Za-z0-9\-\s&]*[A-Za-z]{2,}\d+\s*$')
        _qty_line_start   = re.compile(r'^\d+\s+[Pp][Cc][Ss]')
        merged = []
        mi = 0
        while mi < len(raw_lines):
            cur = raw_lines[mi].strip()
            if (mi + 1 < len(raw_lines)
                    and _logikal_code_end.match(cur)
                    and _qty_line_start.match(raw_lines[mi + 1].strip())):
                merged.append(cur + ' ' + raw_lines[mi + 1].strip())
                mi += 2
            else:
                merged.append(cur)
                mi += 1
        lines = merged

        data = {
            'position_id': None,
            'quantity': '',
            'description': '',
            'brief_description': None,
            'system': '',
            'colours': '',
            'glazing': '',
            'frame': [],
            'window_vent': '',
            'add_on_profile': None,
            'window_hardware': '',
            'door_hardware': None,
            'price': 0.0,
            'total': 0.0,
            'wall_connection': None,
            'mullion_transom': None
        }

        # State tracking for multi-line fields
        current_section = None
        hardware_lines = []  # Accumulate multiple hardware lines
        _seen_dims = False
        _looking_for_sch = False  # True after position match; looking for wrapped internal ref
        _pending_customer_ref = None  # Accumulated customer ref text while looking for SCH code
        _last_sch_found = None  # Tentative code from a line ending with '-' (keep looking)

        for i, line in enumerate(lines):
            line_stripped = line.strip()

            # Position ID and price/total - can be numeric format or text format
            # Format 1: "001 1 Pcs 810.33 810.33" (numeric position IDs with prices)
            # Format 2: "Door21 1 Pcs 278.10 278.10" (text position IDs with prices)
            # Format 3: "BiFold23a - Unglazed 1 Pcs 278.10 278.10" (with semantic suffix)
            # Format 4: "BiFold23a - 1 Pcs 847.89 847.89" (with separator only, no suffix word)
            # Format 5: "MF31 1 Pcs" (position ID without prices - prices may be elsewhere)
            # Format 6: "CORVISION 1 1 Pcs 422.50 422.50" (space-separated numeric suffix)
            # Format 7: "PTWL4 2 pc 1,828.00 3,656.00" — lowercase singular "pc" is a text position, handled in Step 4
            # Handle alphanumeric IDs (BiFold23a) and space-separated IDs (CORVISION 1)
            position_match = re.match(
                r'^([A-Za-z0-9][A-Za-z0-9\-\s&]*?)\s+(\d+\s+[Pp][Cc][Ss])(?:\s+([\d,\.]+)\s+([\d,\.]+))?\s*$',
                line_stripped
            )
            if position_match:
                # Validate this looks like a position line (not a random match)
                potential_id = position_match.group(1).strip()
                # Skip if this looks like a section header (e.g., "Positions" or common words)
                if potential_id not in ['Position', 'Positions', 'Total', 'Project']:
                    qty_raw = position_match.group(2)  # e.g., "1 Pcs"
                    qty_match = re.search(r'(\d+)', qty_raw)
                    data['quantity'] = qty_match.group(1) if qty_match else qty_raw
                    # Prices are optional - default to 0.0 if not on same line
                    data['price'] = float(position_match.group(3).replace(',', '')) if position_match.group(3) else 0.0
                    data['total'] = float(position_match.group(4).replace(',', '')) if position_match.group(4) else 0.0

                    # New format: Position cell may contain full dual-ref on one line
                    # e.g. "GD-01 - SCH149 1 Pcs …" → potential_id = "GD-01 - SCH149"
                    internal_ref = None
                    if ' - ' in potential_id:
                        segments = [s.strip() for s in potential_id.split(' - ')]
                        for i in range(len(segments) - 1, -1, -1):
                            seg = segments[i]
                            if re.match(r'^[A-Za-z]{2,}\d+$', seg):
                                internal_ref = seg
                                customer_text = ' - '.join(segments[:i]).strip()
                                if customer_text:
                                    data['brief_description'] = customer_text
                                break

                    if internal_ref:
                        data['position_id'] = internal_ref
                        _looking_for_sch = False  # Already resolved — no need to scan ahead
                    else:
                        data['position_id'] = self._normalize_position_id(potential_id)
                        # Save trimmed customer text as seed for multi-line accumulation
                        _pending_customer_ref = potential_id.rstrip(' -').strip() or None
                        _last_sch_found = None  # Reset fallback for this position
                        _looking_for_sch = True  # Next lines may contain wrapped internal ref
                continue

            # Internal reference override: in new format, the Logikal ref appears on a
            # wrapped line (e.g. "SCH148", "GAPPY1", "SCH155 -"). Stop looking when dims.
            # If a code-like token is on a line ending with ' -' (e.g. "BED2 -" in
            # "1ST FLOOR BED2 - GAPBOU34"), treat it as a customer description continuation
            # and store as a tentative fallback; the real code follows on the next line.
            if _looking_for_sch:
                if re.search(r'\d+\s*mm', line_stripped):
                    # Reached dims — use tentative code if nothing better was committed
                    if _last_sch_found:
                        data['position_id'] = _last_sch_found
                        if _pending_customer_ref and not data['brief_description']:
                            data['brief_description'] = _pending_customer_ref
                    _looking_for_sch = False  # reached dims — old format or no wrapped ref
                else:
                    ref_match = re.search(r'(?:^|[-–]\s*)([A-Za-z]{2,}\d+)\b', line_stripped)
                    if ref_match:
                        # Capture customer text before the position code on this wrapped line
                        # e.g. "Patio - PSL187" → pre_code="Patio"; "GC-01 - Patio Door - POS123" → "GC-01 - Patio Door"
                        pre_code = line_stripped[:ref_match.start()].rstrip('- ').strip()
                        if pre_code:
                            if not _pending_customer_ref:
                                _pending_customer_ref = pre_code
                            elif _pending_customer_ref in pre_code:
                                # pre_code is a superset — use it directly
                                _pending_customer_ref = pre_code
                            elif pre_code not in _pending_customer_ref:
                                _pending_customer_ref = f"{_pending_customer_ref} - {pre_code}"
                        if line_stripped.rstrip().endswith('-'):
                            # Line ends with '-': this is a customer description segment
                            # (e.g. "BED2 -"), not the terminal Logikal code. Store as
                            # tentative fallback and keep looking for the real code.
                            _last_sch_found = ref_match.group(1)
                        else:
                            # Terminal code — commit immediately
                            data['position_id'] = ref_match.group(1)
                            if _pending_customer_ref and not data['brief_description']:
                                data['brief_description'] = _pending_customer_ref
                            _looking_for_sch = False
                    else:
                        # Continuation of Position cell content — accumulate into customer ref
                        continuation = line_stripped.rstrip(' -').strip()
                        if continuation and _pending_customer_ref is not None:
                            _pending_customer_ref = (_pending_customer_ref + ' ' + continuation).strip()
                # fall through: don't skip normal processing

            # Dimensions lines (model + dims, may wrap). Track any line with digits+mm before system.
            if data['position_id'] and not data['system'] and re.search(r'\d+\s*mm', line_stripped):
                _seen_dims = True
                if not data['description'] and re.search(r'\d+\s*mm\s*x\s*\d+\s*mm', line_stripped):
                    data['description'] = line_stripped
                continue

            # Brief description: first non-empty, non-dims line after dims, before system
            if (data['position_id'] and _seen_dims and line_stripped
                    and not data['brief_description'] and not data['system']
                    and 'Cortizo' not in line_stripped and '[New]' not in line_stripped):
                data['brief_description'] = line_stripped
                continue

            # System
            if 'Cortizo' in line_stripped or '[New]' in line_stripped:
                if not data['system']:
                    data['system'] = line_stripped
                continue

            # Colours section (can be multi-line)
            if line_stripped == 'Colours:':
                current_section = 'colours'
                continue
            elif current_section == 'colours':
                if line_stripped and not line_stripped.endswith(':') and 'Profiles:' not in line_stripped and 'Glazing:' not in line_stripped:
                    # Accumulate multi-line colours
                    if data['colours']:
                        data['colours'] += ' ' + line_stripped
                    else:
                        data['colours'] = line_stripped
                    # Continue to next section if we hit a new section header
                    continue
                elif line_stripped.endswith(':'):
                    # New section starting
                    current_section = None

            # Glazing section (can be multi-line)
            if line_stripped == 'Glazing:':
                current_section = 'glazing'
                continue
            elif current_section == 'glazing':
                if line_stripped and not line_stripped.endswith(':') and 'Profiles:' not in line_stripped:
                    # Accumulate multi-line glazing
                    if data['glazing']:
                        data['glazing'] += ' ' + line_stripped
                    else:
                        data['glazing'] = line_stripped
                    continue
                elif line_stripped.endswith(':'):
                    # New section starting
                    current_section = None

            # Profiles section
            if line_stripped == 'Profiles:':
                current_section = 'profiles'
                continue
            elif current_section == 'profiles':
                if line_stripped.startswith('Frame:'):
                    frame_text = line_stripped.split('Frame:')[1].strip()
                    data['frame'] = self._extract_frame_values(frame_text)
                elif line_stripped.startswith('Window Vent:'):
                    data['window_vent'] = line_stripped.split('Window Vent:')[1].strip()
                elif line_stripped.startswith('Mullion/Transom:'):
                    data['mullion_transom'] = line_stripped.split('Mullion/Transom:')[1].strip()
                elif line_stripped.startswith('Add-On Profile:'):
                    data['add_on_profile'] = line_stripped.split('Add-On Profile:')[1].strip()
                elif line_stripped and not line_stripped.endswith(':'):
                    # End of profiles section
                    current_section = None

            # Window Hardware section (can be multi-line)
            if line_stripped == 'Window Hardware:':
                current_section = 'window_hardware'
                continue
            elif current_section == 'window_hardware' and line_stripped and not line_stripped.endswith(':'):
                # Stop if we've hit the price table column headers
                if line_stripped in ('Position Quantity Description Price Total', '[£] [£]'):
                    current_section = None
                else:
                    hardware_lines.append(line_stripped)
                continue
            elif current_section == 'window_hardware' and line_stripped.endswith(':'):
                # New section starting - stop accumulating hardware
                current_section = None

            # Door Hardware section (sliders only)
            if line_stripped == 'Door Hardware:':
                current_section = 'door_hardware'
                continue
            elif current_section == 'door_hardware' and line_stripped and not line_stripped.endswith(':'):
                data['door_hardware'] = line_stripped
                current_section = None
                continue

            # Wall Connection (optional)
            if line_stripped.startswith('Wall Connection:'):
                data['wall_connection'] = line_stripped.split('Wall Connection:')[1].strip()

        # Join accumulated hardware lines (preserves multi-line entries like "CASEMENT 003, CASEMENT 001")
        if hardware_lines:
            data['window_hardware'] = ', '.join(hardware_lines)

        return data

    def _extract_frame_values(self, frame_text: str) -> List[str]:
        """
        Extract frame profile values (can be 1-3 values).

        Examples:
            "35 mm" → ["35 mm"]
            "35 mm, 32.3 mm" → ["35 mm", "32.3 mm"]
            "35 mm, 20 mm, 20 mm" → ["35 mm", "20 mm", "20 mm"]
        """
        if not frame_text:
            return []
        return [v.strip() for v in frame_text.split(',')]

    def _group_by_phase(self, drawings: Dict[str, PositionDrawing]) -> Dict[Optional[str], List[str]]:
        """
        Group positions by phase/customer reference.

        Returns:
            Dict mapping phase_name -> [position_ids]
        """
        phases = {}

        for position_id, drawing in drawings.items():
            phase = drawing.phase
            if phase not in phases:
                phases[phase] = []
            phases[phase].append(position_id)

        return phases

    def _validate_positions(self, drawings: Dict[str, PositionDrawing],
                           quotations: Dict[str, QuotationPosition]) -> None:
        """
        Validate position consistency between drawing and quotation sections.

        Rules:
        - Every drawing position MUST have a matching quotation.
        - Extra quotation-only positions are valid text positions (no drawing).

        Raises:
            ValueError: If a drawing position has no matching quotation.
        """
        drawing_ids = set(drawings.keys())
        quotation_ids = set(quotations.keys())

        # Drawing positions must have matching quotations
        missing_quotations = drawing_ids - quotation_ids
        if missing_quotations:
            raise ValueError(
                f"Missing quotations for drawing positions: {missing_quotations}"
            )

        # Extra quotation-only positions are text positions — log for info only
        text_only = quotation_ids - drawing_ids
        if text_only:
            logger.info(
                f"Text positions found (no drawing): {text_only}"
            )


def parse_opt_report(pdf_path: str) -> OPTReport:
    """
    Convenience function to parse OPT report.

    Args:
        pdf_path: Path to the OPT report PDF

    Returns:
        OPTReport with all parsed data
    """
    parser = OPTReportParser()
    return parser.parse(pdf_path)
