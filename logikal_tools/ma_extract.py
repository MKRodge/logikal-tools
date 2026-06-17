#!/usr/bin/env python3
"""
logikal_tools.ma_extract — Material Analysis cost extractor
============================================================
Parse a Logikal Material Analysis (PDF or xlsx export) into structured cost
figures so pricing tools can read real material cost from the documents.

Import directly::

    from logikal_tools.ma_extract import extract_ma, effective_cost, profile_waste

Every MA, PDF and xlsx alike, lays out the same sections — Profiles, Hardware,
Accessories, Gaskets, Glass — each ending in a section line:

    Sum:  <weight kg>   <Required £>   <Total £>

and the document ends with a grand line:

    Total: <weight kg>  <Required £>   <Total £>

  * Required £ = cost of the material actually USED on the job.
  * Total £    = cost of WHOLE 6.5 m bars / whole rolls & boxes (waste-inclusive).

The gap between them is the offcut / waste exposure — reusable on the next job
for a bulk (stock) colour, but scrap for a one-off special (powder-coated) colour.

`extract_ma(path)` returns a dict:
    {
      'included':  raw "Included Positions" string (or ''),
      'codes':     [position codes parsed from it],
      'colour':    representative profile colour string,
      'coating':   'Special' | 'Bulk'  (Special = powder-coated one-off),
      'sections':  {'Profiles': (req, total), 'Hardware': (req, total), ...},
      'grand':     (required £, total £),
      'source':    absolute path,
    }

Standalone use (quick probe):
    python -m logikal_tools.ma_extract "<path to an MA pdf/xlsx>"
"""

import re
import sys
from pathlib import Path

__all__ = ["SECTIONS", "extract_ma", "effective_cost", "profile_waste"]

SECTIONS = ('Profiles', 'Hardware', 'Accessories', 'Gaskets', 'Glass')

_SUM_RE   = re.compile(r'^Sum:\s*([\d.,]+)\s+([\d.,]+)\s+([\d.,]+)\s*$')
_TOTAL_RE = re.compile(r'^Total:\s*([\d.,]+)\s*kg\s+([\d.,]+)\s+([\d.,]+)\s*$')
_CODE_RE  = re.compile(r'[A-Z]{2,}\d+[A-Z]?')   # e.g. CW1, TTF246, GAPBD399


def _num(s):
    try:
        return float(str(s).replace(',', '').strip())
    except (ValueError, AttributeError):
        return None


def _parse_codes(included: str) -> list:
    """Pull position codes out of an 'Included Positions' string."""
    if not included:
        return []
    codes = _CODE_RE.findall(included.upper())
    # de-dup, preserve order
    seen, out = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c); out.append(c)
    return out


def _coating_from_colour(colour: str) -> str:
    """'Special' if the profile is powder-coated as a one-off, else 'Bulk'."""
    return 'Special' if 'special' in (colour or '').lower() else 'Bulk'


# ─────────────────────────────────────────────────────────────────────────────
# PDF
# ─────────────────────────────────────────────────────────────────────────────

def _extract_pdf(path: str) -> dict:
    import pdfplumber
    included, colour = '', ''
    sections, grand = {}, None
    current = None

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for raw in (page.extract_text() or '').split('\n'):
                line = raw.strip()
                if not line:
                    continue
                if line.startswith('Included Positions:'):
                    included = line[len('Included Positions:'):].strip()
                    continue
                if line in SECTIONS:
                    current = line
                    continue
                # capture a representative profile colour for Bulk/Special
                if current == 'Profiles' and not colour:
                    m = re.search(r'(Special[^\d]*\d\w*|RAL\s*P?\w+|COR_\w+)', line)
                    if m:
                        colour = m.group(1).strip()
                m = _SUM_RE.match(line)
                if m and current:
                    sections[current] = (_num(m.group(2)), _num(m.group(3)))
                    continue
                g = _TOTAL_RE.match(line)
                if g:
                    grand = (_num(g.group(2)), _num(g.group(3)))

    return _assemble(path, included, colour, sections, grand)


# ─────────────────────────────────────────────────────────────────────────────
# xlsx (Logikal "Material analysis" export — sheet 'General')
# ─────────────────────────────────────────────────────────────────────────────

# 1-based columns in the Logikal MA export
_C_SECTION = 3   # C — section header / 'Sum:' label
_C_SUMFLAG = 2   # B — 'Sum'
_C_WEIGHT  = 19  # S
_C_REQ     = 22  # V — Required £
_C_TOTAL   = 23  # W — Total £
_C_GRAND   = 17  # Q — 'Total:' label on the grand row


def _extract_xlsx(path: str) -> dict:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb['General'] if 'General' in wb.sheetnames else wb.worksheets[0]

    included, colour = '', ''
    sections, grand = {}, None
    current = None
    for r in range(1, ws.max_row + 1):
        c_sec = ws.cell(r, _C_SECTION).value
        b_val = ws.cell(r, _C_SUMFLAG).value
        q_val = ws.cell(r, _C_GRAND).value

        if isinstance(c_sec, str):
            s = c_sec.strip()
            if s in SECTIONS:
                current = s
            if s.startswith('Included Positio'):
                # value sits to the right (varies) — grab the first non-empty cell after C
                for cc in range(_C_SECTION + 1, ws.max_column + 1):
                    v = ws.cell(r, cc).value
                    if v:
                        included = str(v).strip(); break

        # representative colour: column Q on profile rows holds "... 9005CM" / "Special ..."
        if current == 'Profiles' and not colour:
            cv = ws.cell(r, 17).value
            if isinstance(cv, str) and cv.strip() and cv.strip() not in ('Colour', 'Colour Inside/Outside'):
                colour = cv.strip()

        if isinstance(b_val, str) and b_val.strip() == 'Sum' and current:
            sections[current] = (_num(ws.cell(r, _C_REQ).value), _num(ws.cell(r, _C_TOTAL).value))
        if isinstance(q_val, str) and q_val.strip() == 'Total:':
            grand = (_num(ws.cell(r, _C_REQ).value), _num(ws.cell(r, _C_TOTAL).value))

    return _assemble(path, included, colour, sections, grand)


# ─────────────────────────────────────────────────────────────────────────────
# Assembly + cost model
# ─────────────────────────────────────────────────────────────────────────────

def _assemble(path, included, colour, sections, grand):
    # Fall back to summing sections if no grand total line was found.
    if grand is None and sections:
        req = sum(v[0] for v in sections.values() if v[0] is not None)
        tot = sum(v[1] for v in sections.values() if v[1] is not None)
        grand = (round(req, 2), round(tot, 2))
    return {
        'source':   str(Path(path)),
        'included': included,
        'codes':    _parse_codes(included),
        'colour':   colour,
        'coating':  _coating_from_colour(colour),
        'sections': sections,
        'grand':    grand,
    }


def effective_cost(rec: dict):
    """Realistic per-job material cost.

    Consumables (hardware/accessories/gaskets/glass) are drawn from stock, so
    their REQUIRED figure is the honest cost. Profiles are bought in whole 6.5 m
    bars: for a bulk (stock) colour the offcut is reused → Required; for a
    special (one-off powder-coat) colour the offcut is scrap → Total.
    """
    if not rec.get('grand'):
        return None
    grand_req = rec['grand'][0]
    if grand_req is None:
        return None
    prof = rec['sections'].get('Profiles')
    if rec['coating'] == 'Special' and prof and None not in prof:
        return round(grand_req + (prof[1] - prof[0]), 2)   # + profile waste
    return round(grand_req, 2)


def profile_waste(rec: dict):
    """(£, %) of profile offcut exposure = Profiles Total − Required."""
    prof = rec.get('sections', {}).get('Profiles')
    if not prof or None in prof or not prof[1]:
        return (None, None)
    waste = round(prof[1] - prof[0], 2)
    pct = round(waste / prof[1], 4) if prof[1] else None
    return (waste, pct)


def extract_ma(path: str) -> dict:
    """Dispatch on file type. Returns the structured dict (see module docstring)."""
    ext = Path(path).suffix.lower()
    if ext == '.pdf':
        return _extract_pdf(path)
    if ext in ('.xlsx', '.xlsm'):
        return _extract_xlsx(path)
    raise ValueError(f"Unsupported MA file type: {path}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m logikal_tools.ma_extract <MA pdf/xlsx>")
    rec = extract_ma(sys.argv[1])
    print(f"source   : {rec['source']}")
    print(f"included : {rec['included']}")
    print(f"codes    : {rec['codes']}")
    print(f"colour   : {rec['colour']!r}  -> {rec['coating']}")
    for sec in SECTIONS:
        if sec in rec['sections']:
            req, tot = rec['sections'][sec]
            print(f"  {sec:12} Required £{req}   Total £{tot}")
    print(f"grand    : Required £{rec['grand'][0]}  Total £{rec['grand'][1]}")
    print(f"effective: £{effective_cost(rec)}   profile waste {profile_waste(rec)}")
