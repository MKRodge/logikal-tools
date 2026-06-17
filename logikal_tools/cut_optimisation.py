"""
Cut Optimisation PDF Parser

Parses Logikal Cut Optimisation PDFs to extract position names.

PDF format (page 1) — two variants:
    With phase prefix:    Included Positions: <PROFILE_TYPE>: <pos1>, <pos2>, <pos3>
    Without phase prefix: Included Positions: <pos1>, <pos2>, <pos3>

The phase prefix (profile/system name) is optional — some Logikal exports omit it.
The line may wrap across multiple text lines in the extracted text.
"""

import logging
import re
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def parse_cut_opt_pdf(file_path: str) -> Optional[Dict]:
    """
    Parse a Cut Optimisation PDF and extract position names.

    Args:
        file_path: Path to the Cut Optimisation PDF

    Returns:
        Dict with keys:
            'positions': List[str] - extracted position names
            'phase': str - profile type / phase name
        Or None if parsing fails.
    """
    import pdfplumber

    try:
        with pdfplumber.open(file_path) as pdf:
            if not pdf.pages:
                logger.warning(f"Empty PDF: {file_path}")
                return None

            # Extract text from page 1 (summary page)
            text = pdf.pages[0].extract_text()
            if not text:
                logger.warning(f"No text on page 1: {file_path}")
                return None

        return _parse_included_positions(text)

    except Exception as e:
        logger.error(f"Failed to parse cut opt PDF: {e}", exc_info=True)
        return None


def _parse_included_positions(text: str) -> Optional[Dict]:
    """
    Extract positions from the 'Included Positions:' line.

    Formats:
        With phase:    "Included Positions: PHASE_NAME: pos1, pos2, pos3"
        Without phase: "Included Positions: pos1, pos2, pos3"

    The phase prefix is optional — some Logikal exports omit it (phase returned as '').
    The line may wrap across multiple lines in the extracted text.
    """
    lines = text.split('\n')

    # Find the line starting with "Included Positions:"
    included_text = None
    for i, line in enumerate(lines):
        if 'Included Positions:' in line:
            # Collect this line and any continuation lines
            # Continuation lines don't start with known headers
            included_text = line.strip()
            for j in range(i + 1, len(lines)):
                next_line = lines[j].strip()
                # Stop at known section headers or empty lines
                if not next_line:
                    break
                if any(next_line.startswith(h) for h in [
                    'No.', 'Profile', 'Article', 'Residual', 'Date',
                    'Person', 'Project', 'Total'
                ]):
                    break
                # Continuation of the Included Positions line
                included_text += ' ' + next_line
            break

    if not included_text:
        logger.warning("No 'Included Positions:' line found in text")
        return None

    # Parse: "Included Positions: PHASE: pos1, pos2, pos3"
    # Fallback: "Included Positions: pos1, pos2, pos3"  (no phase prefix)
    match = re.match(r'Included Positions:\s*(.+?):\s*(.+)', included_text)
    if match:
        phase = match.group(1).strip()
        positions_str = match.group(2).strip()
    else:
        # No phase prefix — positions listed directly after "Included Positions:"
        simple_match = re.match(r'Included Positions:\s*(.+)', included_text)
        if not simple_match:
            logger.warning(f"Could not parse Included Positions line: {included_text[:100]}")
            return None
        phase = ''
        positions_str = simple_match.group(1).strip()

    # Split on commas and clean up
    positions = [p.strip() for p in positions_str.split(',') if p.strip()]

    logger.info(f"Parsed cut opt: phase='{phase}', {len(positions)} positions: {positions}")

    return {
        'positions': positions,
        'phase': phase,
    }


def match_positions_to_db(
    extracted_names: List[str],
    db_positions: list
) -> List[Dict]:
    """
    Match extracted position names from Cut Opt PDF to database positions.

    Strategy (in priority order):
    1. Exact match: extracted == db_position.position_id
    2. DB name in extracted: db_position.position_id in extracted_name
    3. Extracted in DB: extracted_name in db_position.position_id
    4. Normalized: strip common suffixes, compare
    5. Longest match wins (prevents JPS110 matching before JPS110a)

    Args:
        extracted_names: Position names from the PDF
        db_positions: List of Position ORM objects (fabfenix Position model)

    Returns:
        List of dicts with keys: 'extracted_name', 'db_name', 'db_position'
        Only includes successful matches.
    """
    matched = []
    used_db_positions = set()  # Prevent double-matching

    # Common suffixes to strip for normalized matching
    STRIP_SUFFIXES = [' - Copy - C', ' - Copy', ' - C']

    def normalize(name: str) -> str:
        n = name.strip()
        for suffix in STRIP_SUFFIXES:
            if n.endswith(suffix):
                n = n[:-len(suffix)].strip()
        return n

    for extracted in extracted_names:
        best_match = None
        best_match_len = 0

        for db_pos in db_positions:
            if db_pos.pk in used_db_positions:
                continue

            db_name = db_pos.position_id

            # Strategy 1: Exact match
            if extracted == db_name:
                best_match = db_pos
                best_match_len = len(db_name) + 1000  # Exact match always wins
                break

            # Strategy 2: DB name in extracted
            if db_name in extracted and len(db_name) > best_match_len:
                best_match = db_pos
                best_match_len = len(db_name)

            # Strategy 3: Extracted in DB name
            if extracted in db_name and len(extracted) > best_match_len:
                best_match = db_pos
                best_match_len = len(extracted)

            # Strategy 4: Normalized comparison
            if normalize(extracted) == normalize(db_name) and len(db_name) > best_match_len:
                best_match = db_pos
                best_match_len = len(db_name)

        if best_match:
            matched.append({
                'extracted_name': extracted,
                'db_name': best_match.position_id,
                'db_position': best_match,
            })
            used_db_positions.add(best_match.pk)
        else:
            logger.warning(f"No DB match for extracted position: '{extracted}'")

    return matched
