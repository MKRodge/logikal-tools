"""
Proforma Invoice Data Extractor
Based on VBMacro learning from 54 training samples

Extracts AUTO-DETECTABLE fields from Logikal Proforma Invoices.
Does NOT extract fields requiring user input (cill, trickle vents, cylinder type, etc.)
"""

import logging
import re
import yaml
from pathlib import Path
from typing import Dict, Optional, Tuple, Any

logger = logging.getLogger(__name__)


class ProformaExtractor:
    """
    Extract structured data from proforma invoice text.

    Based on patterns learned from VBMacro/proforma_learning.yaml
    """

    def __init__(self, rules_path=None):
        """Initialize the extractor with pattern definitions and business rules.

        Args:
            rules_path: Optional path to a YAML rules file. When None, YAML-driven
                detection features return None/empty but all other extraction works.
        """
        self._rules_path = rules_path
        self.business_rules = self._load_business_rules()

    def _load_business_rules(self) -> Optional[Dict]:
        """Load YAML business rules for dynamic extraction."""
        if self._rules_path is None:
            return None
        try:
            with open(self._rules_path, 'r') as f:
                return yaml.safe_load(f)
        except (FileNotFoundError, yaml.YAMLError) as e:
            logger.warning(f"Could not load business rules from {self._rules_path}: {e}")
            return None

    def _detect_casement_dummy_sash(self, hardware: str, product_type: str) -> Dict[str, Any]:
        """
        Detect dummy sash configuration for casement windows from hardware field.

        A dummy sash is a non-operable sash that looks like an opener but doesn't open.
        CASEMENT 001 hardware indicates a dummy sash configuration.

        Args:
            hardware: Hardware field string (e.g., "CASEMENT 001", "CASEMENT 001, CASEMENT 003")
            product_type: Normalized product type (e.g., "casement")

        Returns:
            Dict with:
                - is_fixed_frame: bool - True if no operable hardware
                - dummy_sash: bool - True if CASEMENT 001 present
                - display_suffix: str - e.g., "WITH DUMMY SASH"
        """
        # Only applies to casement product types
        if product_type.lower() not in ('casement', 'flush_casement'):
            return {'is_fixed_frame': False, 'dummy_sash': False, 'display_suffix': ''}

        # Load rules from YAML
        rules = []
        if self.business_rules:
            rules = self.business_rules.get('casement_dummy_sash_rules', [])

        # Parse hardware into list
        hardware_list = []
        if hardware and hardware.strip():
            hardware_list = [h.strip().upper() for h in hardware.split(',')]

        # Determine condition based on hardware
        if not hardware_list:
            condition = 'hardware_empty'
        elif len(hardware_list) == 1 and 'CASEMENT 001' in hardware_list[0]:
            condition = 'casement_001_only'
        elif any('CASEMENT 001' in h for h in hardware_list) and len(hardware_list) > 1:
            condition = 'casement_001_plus_others'
        else:
            condition = 'other_hardware'

        # Find matching rule from YAML
        for rule in rules:
            if rule.get('condition') == condition:
                return {
                    'is_fixed_frame': rule.get('is_fixed_frame', False),
                    'dummy_sash': rule.get('dummy_sash', False),
                    'display_suffix': rule.get('display_suffix', '')
                }

        # Fallback if no rules loaded - use hardcoded logic
        if condition == 'hardware_empty':
            return {'is_fixed_frame': True, 'dummy_sash': False, 'display_suffix': ''}
        elif condition == 'casement_001_only':
            return {'is_fixed_frame': True, 'dummy_sash': True, 'display_suffix': 'WITH DUMMY SASH'}
        elif condition == 'casement_001_plus_others':
            return {'is_fixed_frame': False, 'dummy_sash': True, 'display_suffix': 'WITH DUMMY SASH'}
        else:
            return {'is_fixed_frame': False, 'dummy_sash': False, 'display_suffix': ''}

    def extract_all(self, proforma_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Extract all auto-detectable fields from proforma data.

        Args:
            proforma_data: Raw proforma data dict with keys:
                - model_description: str (e.g., "440 RH OPEN OUT LT 4000 mm x 2100 mm")
                - system: str (e.g., "Cortizo Plegable Bifold [New]")
                - full_description: str (multi-line description with all details)
                - colours_raw: str (e.g., "RAL 9005CM (Jet black)")
                - glazing_raw: str (e.g., "4 x 2x4mm Tuff planitherm BLACK Spacer")
                - hardware: str (e.g., "PLEGABLEBIFOLD-AUßEN-1-HR (Black)")
                - wall_connection: str (e.g., "150 mm drainage subcill")
                - profiles: dict with frame, window_vent, add_on_profile
                - quantity: int
                - unit_price: Decimal
                - total_price: Decimal

        Returns:
            Dict with structured fields ready for database storage
        """
        model_desc = proforma_data.get('model_description', '')
        full_desc = proforma_data.get('full_description', '')
        system = proforma_data.get('system', '')
        colours_raw = proforma_data.get('colours_raw', '')
        glazing_raw = proforma_data.get('glazing_raw', '')
        hardware = proforma_data.get('hardware', '')
        wall_connection = proforma_data.get('wall_connection', '')
        size = proforma_data.get('size', '')  # OPT Report format

        result = {
            # Core identification
            'product_type': self.extract_product_type(system or full_desc),
            'is_fixed_frame': False,  # Set True if hardware field is empty (primary) or model_description contains "FIXED FRAME"/"SHAPED FRAME" (backup)
            'dummy_sash': False,  # Set True if casement with CASEMENT 001 hardware (dummy sash indicator)
            'dummy_sash_suffix': '',  # Display suffix like "WITH DUMMY SASH"
            'description': self.extract_description(model_desc),

            # Dimensions
            'width': None,
            'height': None,

            # Configuration
            'sash_config': None,
            'direction': None,
            'handedness': None,
            'slave': False,
            'master_position': None,
            'threshold': 'standard',  # Defaults to 'standard', set to 'low' if LT detected
            'cill': None,  # Can extract when wall_connection info present
            'roller_type': None,  # 'full' or 'half' for bifolds, None for other products

            # Colors
            'colour_option': None,  # 'single', 'dual', 'different'
            'frame_colour_internal': None,
            'frame_colour_external': None,
            'handle_colour': None,  # Deprecated - use handle_colour_internal/external
            'handle_colour_internal': None,
            'handle_colour_external': None,

            # Glass
            'glazed': True,  # Default to glazed, set False if "prepared for" detected
            'glass_type': None,
            'glass_unit_thickness': None,  # Extracted from "prepared for thickness" or product default
            'glass_description': glazing_raw,

            # Hardware (stored under both keys for compatibility)
            'hardware': hardware,           # Level 3 service reads this key for direction detection
            'hardware_description': hardware,

            # Keep originals
            'system': system,
            'model_description': model_desc,
            'full_description': full_desc,
            'brief_description': proforma_data.get('brief_description', ''),
        }

        # ===========================================================================
        # FIXED FRAME DETECTION - PRIORITY ORDER
        # ===========================================================================
        # 1. For CASEMENT: Use dummy sash detection from hardware field
        #    - CASEMENT 001 only = fixed frame with dummy sash
        #    - CASEMENT 001 + others = operable with dummy sash
        #    - Other hardware = normal operable
        #    - No hardware = pure fixed frame
        # 2. For OTHER products: Empty hardware = fixed frame (RELIABLE - from PDF)
        #    Fixed frames have no handles/locking hardware, so hardware field is empty
        # 3. SECONDARY: Model description contains "FIXED FRAME" or "SHAPED FRAME" (backup)
        #    Model description is user-entered, less reliable, but can catch edge cases
        # ===========================================================================
        product_type_normalized = self.normalize_product_type(result.get('product_type', ''))

        # Flush casement detection: identical system name to standard casement;
        # distinguished by frame profile depth (YAML-driven rule).
        # profiles.frame is a list e.g. ['35 mm', '35 mm'] — check any value matches.
        if product_type_normalized == 'casement':
            flush_depths = self.business_rules.get('flush_casement_frame_depths', []) if self.business_rules else []
            flush_depths_norm = {re.sub(r'\s+', ' ', d.strip()) for d in flush_depths}
            frame_list = proforma_data.get('profiles', {}).get('frame', [])
            if not isinstance(frame_list, list):
                frame_list = [frame_list] if frame_list else []
            frame_norm = {re.sub(r'\s+', ' ', str(f).strip()) for f in frame_list}
            if frame_norm & flush_depths_norm:
                product_type_normalized = 'flush_casement'
                # Store display system name (YAML-driven) so the UI shows "Cortizo FLUSH CASEMENT"
                # and normalize_product_type() maps it back to flush_casement via keywords.
                display_name = (self.business_rules or {}).get(
                    'flush_casement_system_name', 'Cortizo FLUSH CASEMENT'
                )
                result['product_type'] = display_name

        if product_type_normalized in ('casement', 'flush_casement'):
            # Use casement-specific dummy sash detection
            dummy_sash_result = self._detect_casement_dummy_sash(hardware, product_type_normalized)
            result['is_fixed_frame'] = dummy_sash_result['is_fixed_frame']
            result['dummy_sash'] = dummy_sash_result['dummy_sash']
            result['dummy_sash_suffix'] = dummy_sash_result['display_suffix']
        elif not hardware or hardware.strip() == '':
            result['is_fixed_frame'] = True
        else:
            # Backup: check model_description (user-entered, less reliable)
            model_upper = model_desc.upper() if model_desc else ''
            if 'FIXED FRAME' in model_upper or 'SHAPED FRAME' in model_upper:
                result['is_fixed_frame'] = True

        # Extract dimensions (checks size field first for OPT Report, then model_desc for old format)
        width, height = self.extract_dimensions(model_desc, size)
        result['width'] = width
        result['height'] = height

        # Extract sash count from glazing field
        sash_count = self.extract_sash_count(glazing_raw)

        # Get slave value if already provided (from OCR or manual input)
        slave = proforma_data.get('slave', False)

        # Extract configuration (sash, direction, handedness, slave/master, threshold, cill)
        config = self.extract_configuration(model_desc, hardware, system, glazing_raw, slave)
        result.update(config)

        # Add sash_count to result
        if sash_count:
            result['sash_count'] = sash_count

        # Extract cill from wall_connection field
        wall_conn_text = f"Wall Connection:\n{wall_connection}" if wall_connection else ""
        threshold_info = self.extract_threshold_and_cill(model_desc, wall_conn_text)
        result.update(threshold_info)

        # Detect threshold from profiles.frame list (YAML-driven, primary method).
        # profiles.frame is a Logikal system-generated list e.g. ['35 mm', '20 mm', '20 mm'].
        # Overrides the default set by extract_threshold_and_cill.
        profiles = proforma_data.get('profiles', {})
        result['threshold'] = self._detect_threshold_from_yaml(profiles)

        # Extract colours from colours_raw field
        colours = self.extract_colours(colours_raw, hardware)
        result.update(colours)

        # Extract glazed status and unit thickness from glazing_raw field
        glazed, extracted_thickness = self.extract_glazed_status(glazing_raw)
        result['glazed'] = glazed

        # Determine glass_unit_thickness: extracted value takes priority, then YAML default
        if extracted_thickness:
            result['glass_unit_thickness'] = extracted_thickness
        else:
            normalized = self.normalize_product_type(result.get('product_type', ''))
            result['glass_unit_thickness'] = self._get_glass_unit_thickness_from_yaml(normalized, glazing_raw)

        # Only extract glass type if actually glazed
        if glazed:
            glass_type = self.extract_glass_type(glazing_raw)
            result['glass_type'] = glass_type
        else:
            result['glass_type'] = None

        return result

    def extract_product_type(self, full_description: str) -> Optional[str]:
        """
        Extract product type from full description.

        Pattern: "Cortizo Plegable Bifold [New]" → "Cortizo Plegable Bifold [New]"
                 "Cortizo 4700 Sliding Door" → "Cortizo 4700 Sliding Door"

        Returns the full product line name (system).
        """
        if not full_description:
            return None

        # Look for Cortizo product lines
        pattern = r'Cortizo\s+[^\n]+'
        match = re.search(pattern, full_description, re.IGNORECASE)
        if match:
            return match.group().strip()

        return None

    def normalize_product_type(self, system_name: str) -> str:
        """
        Normalize system name to product_type using rules.yaml product_type_keywords.

        Reads keywords from YAML — no hardcoded product name strings here.
        Returns the PARENT SYSTEM TYPE (never 'fixed_frame'/'shaped_frame' — those
        are detected via the is_fixed_frame boolean).

        Examples:
            "Cortizo Plegable Bifold [New]" → "bifold"
            "Cortizo 4700 Sliding Door" → "slider"
            "Cortizo COR 70 HO" → "tilt_and_turn"
        """
        if not system_name:
            return 'bifold'

        system_lower = system_name.lower()

        if self.business_rules:
            keywords_map = self.business_rules.get('product_type_keywords', {})
            for product_type, keywords in keywords_map.items():
                if any(kw.lower() in system_lower for kw in keywords):
                    return product_type

        logger.warning(
            f"product_type_keywords not loaded from rules.yaml — cannot normalize '{system_name}', defaulting to bifold"
        )
        return 'bifold'

    def extract_description(self, model_description: str) -> Optional[str]:
        """
        Extract position description from model description.

        Pattern: "440 RH OPEN OUT LT 4000 mm x 2100 mm" → "440 RH OPEN OUT LT"
                 "2 SECTION -1LH 1 FIXED 3000 mm x 2000 mm" → "2 SECTION -1LH 1 FIXED"

        Returns everything before the dimensions.
        """
        if not model_description:
            return None

        # Match everything before dimensions (nnnn mm x nnnn mm)
        pattern = r'^(.+?)\s+\d{3,5}\s*mm\s*x\s*\d{3,5}\s*mm'
        match = re.search(pattern, model_description, re.IGNORECASE)
        if match:
            return match.group(1).strip()

        # If no dimensions found, return the whole description
        return model_description.strip()

    def extract_dimensions(self, model_description: str, size: str = None) -> Tuple[Optional[str], Optional[str]]:
        """
        Extract width and height from model description or size field.

        Patterns:
        - Old format: "4000 mm x 2100 mm" or "4000mm x 2100mm"
        - New OPT format: "900 x 2,000 mm" or "2,665 x 2,070 mm" (with commas)

        Args:
            model_description: Model description text (may contain dimensions)
            size: Optional separate size field from OPT Report (e.g., "900 x 2,000 mm")

        Returns: (width, height) as strings without units (e.g., ("4000", "2100"))
        """
        # Try size field first (OPT Report format)
        if size:
            # Match pattern like "900 x 2,000 mm" or "2,665 x 2,070 mm" (with commas)
            pattern = r'([\d,]+)\s*x\s*([\d,]+)\s*mm'
            match = re.search(pattern, size, re.IGNORECASE)
            if match:
                width = match.group(1).replace(',', '').strip()
                height = match.group(2).replace(',', '').strip()
                return (width, height)

        # Try model_description (old proforma format)
        if model_description:
            # Match pattern like "4000 mm x 2100 mm"
            pattern = r'(\d{3,5})\s*mm\s*x\s*(\d{3,5})\s*mm'
            match = re.search(pattern, model_description, re.IGNORECASE)
            if match:
                width = match.group(1).strip()
                height = match.group(2).strip()
                return (width, height)

        return (None, None)

    def extract_sash_count(self, glazing_raw: str) -> Optional[int]:
        """
        Extract sash count from glazing_raw field.

        Works for both glazed and unglazed:
        - Glazed: "4 x 2x4mm Tuff planitherm..." → 4
        - Unglazed: "3 x prepared for a thickness of 28mm" → 3

        Args:
            glazing_raw: Raw glazing field text

        Returns:
            Sash count as integer, or None if not found
        """
        if not glazing_raw:
            return None

        # Pattern: "N x ..." where N is the sash count.
        # No ^ anchor — re.search finds the first match anywhere so leading
        # whitespace or newlines from pdfplumber don't break the match.
        pattern = r'(\d+)\s*x\s+'
        match = re.search(pattern, glazing_raw, re.IGNORECASE)
        if match:
            return int(match.group(1))

        logger.debug(
            f"extract_sash_count: no count prefix found in glazing_raw={repr(glazing_raw[:80])}"
        )
        return None

    def extract_glazed_status(self, glazing_raw: str) -> Tuple[bool, Optional[int]]:
        """
        Detect if position is glazed and extract unit thickness.

        Patterns:
        - "3 x prepared for a thickness of 28mm" → (False, 28)
        - "2 x prepared for a thickness of 30mm" → (False, 30)
        - "4 x 2x4mm Tuff planitherm..." → (True, None) - actual glass specs

        Args:
            glazing_raw: Raw glazing field text

        Returns:
            Tuple of (is_glazed: bool, unit_thickness: Optional[int])
            - is_glazed: False if "prepared for" detected, True otherwise
            - unit_thickness: Extracted thickness in mm, or None if glazed
        """
        if not glazing_raw:
            return (True, None)  # Default to glazed with no thickness

        glazing_upper = glazing_raw.upper()

        # Check for "prepared for a thickness of NNmm" pattern (unglazed)
        if 'PREPARED FOR' in glazing_upper:
            # Extract unit thickness from "prepared for a thickness of NNmm"
            thickness_pattern = r'PREPARED\s+FOR\s+A\s+THICKNESS\s+OF\s+(\d+)\s*MM'
            match = re.search(thickness_pattern, glazing_upper)
            if match:
                unit_thickness = int(match.group(1))
                return (False, unit_thickness)
            # "prepared for" found but couldn't extract thickness
            return (False, None)

        # No "prepared for" found - position is glazed
        return (True, None)

    def _detect_sash_config_from_yaml(self, slave: bool, sash_count: Optional[int], model_upper: str) -> Optional[str]:
        """
        Detect sash_config using YAML sash_config_detection rules.

        Args:
            slave: Whether slave is detected (from OCR or manual input)
            sash_count: Number of sashes (from glazing_raw)
            model_upper: Uppercased model description (for fallback)

        Returns:
            Sash config: 'french', 'single', 'even', 'odd', or None
        """
        if not self.business_rules:
            return None

        # Get sash_config_detection rules for bifold
        detection_rules = self.business_rules.get('sash_config_detection', {}).get('bifold', {})
        if not detection_rules:
            return None

        rules = detection_rules.get('rules', [])

        # Apply rules in order (first match wins)
        for rule in rules:
            conditions = rule.get('conditions', {})
            result = rule.get('result')

            # Check all conditions
            match = True

            # Check slave condition
            if 'slave' in conditions:
                if conditions['slave'] != slave:
                    match = False

            # Check sash_count condition
            if 'sash_count' in conditions:
                if sash_count is None or conditions['sash_count'] != sash_count:
                    match = False

            # Check sash_count_is_even condition
            if 'sash_count_is_even' in conditions:
                if sash_count is None or (sash_count % 2 != 0):
                    match = False

            # Check sash_count_is_odd condition
            if 'sash_count_is_odd' in conditions:
                if sash_count is None or (sash_count % 2 != 1):
                    match = False

            # If all conditions match, return result
            if match:
                return result

        # If no rule matched, try fallback
        fallback = detection_rules.get('fallback', {})
        if fallback.get('method') == 'model_description':
            logger.warning(
                f"sash_config: sash_count unavailable — falling back to model_description "
                f"(unreliable). Investigate why sash_count was not stored for this position."
            )
            patterns = fallback.get('patterns', [])
            for pattern_rule in patterns:
                pattern = pattern_rule.get('pattern', '')
                if pattern and pattern in model_upper:
                    return pattern_rule.get('result')
            return 'UNKNOWN'

        return None

    def extract_configuration(self, model_description: str, hardware: str = '', system: str = '', glazing_raw: str = '', slave: bool = False) -> Dict[str, Any]:
        """
        Extract configuration: sash type, direction, handedness, slave/master.

        Uses YAML direction_detection rules for reliable direction extraction.

        Patterns learned from VBMacro:
        - "SINGLE RH OPEN OUT" → sash: single, handedness: right_hand, direction: open_out
        - "FRENCH DOOR RHM OPEN OUT" → sash: french, master: right, slave: true
        - "440 RH OPEN OUT" → sash: even (4 panels, 4 in position), handedness: right
        - "413 RH OPEN OUT" → sash: odd (4 panels total, 1+3 config)

        Args:
            model_description: Model description text
            hardware: Hardware field (e.g., "PLEGABLEBIFOLD-AUßEN-1 (Black)")
            system: System name (e.g., "Cortizo Plegable Bifold [New]")
        """
        if not model_description:
            return {
                'sash_config': None,
                'direction': None,
                'handedness': None,
                'slave': False,
                'master_position': None,
            }

        model_upper = model_description.upper()

        result = {
            'sash_config': None,
            'direction': None,
            'handedness': None,
            'slave': slave,  # Use provided slave value (from OCR or manual input)
            'master_position': None,
        }

        # Extract sash count from glazing field
        sash_count = self.extract_sash_count(glazing_raw)

        # Detect sash_config using YAML rules
        result['sash_config'] = self._detect_sash_config_from_yaml(slave, sash_count, model_upper)

        # Detect handedness (RH/LH) from model description
        if 'RH' in model_upper and 'LH' not in model_upper:
            result['handedness'] = 'right_hand'
        elif 'LH' in model_upper:
            result['handedness'] = 'left_hand'

        # Detect master position (RHM/LHM) for French doors and sliders
        if 'RHM' in model_upper:
            result['master_position'] = 'right_hand'
            result['handedness'] = 'right_hand'  # Override handedness with master position
        elif 'LHM' in model_upper:
            result['master_position'] = 'left_hand'
            result['handedness'] = 'left_hand'  # Override handedness with master position

        # Detect SLIDER configuration
        if 'SECTION' in model_upper or 'SLIDING' in model_upper:
            result['sash_config'] = 'slider'
            # Slider handedness from LHM/RHM
            if 'RHM' in model_upper:
                result['master_position'] = 'right_hand'
            elif 'LHM' in model_upper:
                result['master_position'] = 'left_hand'

        # Detect direction using YAML rules (hardware-based detection)
        direction_result = self._detect_direction_from_yaml(system, hardware, model_description)
        if direction_result:
            result.update(direction_result)

        # Calculate roller type based on sash config, slave, and sash count (bifold-specific)
        roller_type = self._calculate_roller_type(result['sash_config'], slave, sash_count)
        if roller_type:
            result['roller_type'] = roller_type

        return result

    def _detect_direction_from_yaml(self, system: Optional[str], hardware: str, model_description: str) -> Optional[Dict[str, Any]]:
        """
        Detect direction (and possibly product_type) using YAML direction_detection rules.

        This method reads from rules.yaml and applies hardware-based detection for reliability.

        Args:
            system: System name (e.g., "Cortizo Plegable Bifold [New]"), can be None
            hardware: Hardware field (e.g., "PLEGABLEBIFOLD-AUßEN-1 (Black)")
            model_description: Model description (fallback if hardware doesn't match)

        Returns:
            Dict with 'direction' and optionally 'product_type' fields, or None
        """
        if not self.business_rules or 'direction_detection' not in self.business_rules:
            logger.warning(
                f"direction_detection missing from rules.yaml — returning UNKNOWN. "
                f"Hardware was: {repr(hardware)}"
            )
            return {'direction': 'UNKNOWN'}

        direction_rules = self.business_rules['direction_detection']

        # Handle None system - cannot detect direction without system name
        if not system:
            logger.warning(
                f"direction: system is None — returning UNKNOWN. "
                f"Hardware was: {repr(hardware)}"
            )
            return {'direction': 'UNKNOWN'}

        # Look up rules by canonical product type (normalize_product_type handles all
        # system name variants including "[New]" suffix)
        product_type = self.normalize_product_type(system)
        system_rules = direction_rules.get(product_type)

        if not system_rules:
            # No direction_detection entry for this product type — direction not applicable.
            # (Only bifold has an entry; casement/slider/corvision/tilt_and_turn intentionally absent.)
            logger.debug(
                f"direction: no rules for product type '{product_type}' — skipping."
            )
            return None

        # Check method
        method = system_rules.get('method', 'hardware_keyword')

        if method == 'hardware_keyword':
            # Apply keyword-based detection
            mappings = system_rules.get('mappings', [])

            for mapping in mappings:
                keyword = mapping.get('keyword')
                result_data = mapping.get('result', {})

                # Check if keyword matches
                if keyword == 'null' or keyword is None:
                    # Check if hardware is None or empty
                    if not hardware or hardware.strip() == '':
                        return result_data
                elif isinstance(keyword, str) and hardware:
                    # Check if keyword is in hardware field
                    if keyword.upper() in hardware.upper():
                        return result_data

            # No keyword matched
            logger.warning(
                f"direction: no hardware keyword matched — returning UNKNOWN. "
                f"Hardware was: {repr(hardware)}"
            )
            return {'direction': 'UNKNOWN'}

        return None

    def _apply_fallback_direction_detection(self, fallback_rules: Optional[Dict], model_description: str) -> Optional[Dict[str, Any]]:
        """OBSOLETE — no longer called. model_description must not be used for direction detection.
        _detect_direction_from_yaml() now returns UNKNOWN directly when no hardware keyword matches."""
        if not fallback_rules:
            return None

        method = fallback_rules.get('method')
        if method == 'model_description':
            patterns = fallback_rules.get('patterns', [])
            model_upper = model_description.upper()

            for pattern_rule in patterns:
                pattern = pattern_rule.get('pattern', '')
                result_data = pattern_rule.get('result', {})

                if pattern and pattern.upper() in model_upper:
                    return result_data

        return None

    def _calculate_roller_type(self, sash_config: Optional[str], slave: bool, sash_count: Optional[int]) -> Optional[str]:
        """
        Calculate roller type based on YAML business rules.

        Roller logic (bifolds only):
        - FULL ROLLER:
          - ODD sashes + NO slave (e.g., 303 = 3 panels)
          - Any sashes + slave with ODD slave count (e.g., 413 = 4 total, 3 slaves)

        - HALF ROLLER:
          - EVEN sashes + NO slave (e.g., 440 = 4 symmetric)
          - Any sashes + slave with EVEN slave count (e.g., 312 = 3 total, 2 slaves)

        - NONE: Single or French doors (no roller applicable)

        Args:
            sash_config: Sash configuration ('single', 'french', 'even', 'odd')
            slave: Whether position has a slave
            sash_count: Total number of sashes

        Returns:
            'full', 'half', or None
        """
        # No roller for single/french doors
        if sash_config in ['single', 'french']:
            return None

        # Can't determine without sash count
        if sash_count is None:
            return None

        # If slave is present, slave count parity determines roller type
        if slave:
            slave_count = sash_count - 1  # Total sashes minus master
            if slave_count % 2 == 1:  # ODD slave count
                return 'full'
            else:  # EVEN slave count
                return 'half'

        # No slave: sash count parity determines roller type
        if sash_count % 2 == 1:  # ODD sash count
            return 'full'
        else:  # EVEN sash count
            return 'half'

    def _detect_threshold_from_yaml(self, profiles: dict) -> str:
        """
        Detect threshold type using rules.yaml threshold_detection rules.

        Primary source: profiles.frame list (Logikal system-generated, reliable).
        model_description is NEVER used — it is user-editable and has changed
        historically (e.g. 'LT' → 'LOW THRESH'), making it unreliable.

        Args:
            profiles: Dict with 'frame' key containing list of profile values
                      e.g. {'frame': ['35 mm', '20 mm', '20 mm'], ...}

        Returns:
            'low' or 'standard'
        """
        if not self.business_rules or 'threshold_detection' not in self.business_rules:
            logger.warning("threshold_detection missing from rules.yaml — defaulting to standard")
            return 'standard'

        rules = self.business_rules['threshold_detection'].get('bifold', {})
        low_values = rules.get('low_threshold_frame_values', [])

        frame_list = profiles.get('frame', []) if isinstance(profiles, dict) else []
        if isinstance(frame_list, list):
            for fval in frame_list:
                if any(lv in fval for lv in low_values):
                    return 'low'

        return rules.get('default', 'standard')

    def _get_glass_unit_thickness_from_yaml(self, normalized_product_type: str, glazing_raw: str = '') -> int:
        """
        Get default glass unit thickness (mm) from rules.yaml glass_unit_thickness_defaults.

        Args:
            normalized_product_type: e.g. 'corvision', 'bifold'
            glazing_raw: Raw glazing field text — used to detect triple glazing for
                         non-fixed product types (bifold, slider, casement, etc.)

        Returns:
            Thickness in mm (int)
        """
        if not self.business_rules or 'glass_unit_thickness_defaults' not in self.business_rules:
            logger.warning("glass_unit_thickness_defaults missing from rules.yaml — defaulting to 28mm")
            return 28

        defaults = self.business_rules['glass_unit_thickness_defaults']

        # Fixed product types: always 30mm regardless of glazing spec
        _glass_config = self.business_rules.get('glass_unit_thickness_config', {})
        _fixed_types = _glass_config.get('fixed_types', ['corvision', 'tilt_and_turn'])
        if normalized_product_type in _fixed_types:
            return defaults.get(normalized_product_type, 30)

        # Triple glazed detection: Logikal uses "TRIPLE" keyword and/or "3xNmm" pane-count prefix
        if glazing_raw:
            glazing_upper = glazing_raw.upper()
            if 'TRIPLE' in glazing_upper or re.search(r'\b3X\d+MM', glazing_upper):
                return defaults.get('triple_glazed', 32)

        return defaults.get('default', 28)

    def extract_threshold_and_cill(self, model_description: str, full_description: str = '') -> Dict[str, Optional[str]]:
        """
        Extract cill information from the Wall Connection field.

        NOTE: Threshold detection has been moved to _detect_threshold_from_yaml(),
        which is called separately in extract_all() using profiles.frame list.
        model_description is NOT used for threshold — it is user-editable.

        Returns dict with:
        - threshold: 'standard' (placeholder — overwritten by _detect_threshold_from_yaml)
        - cill: Parsed cill size (e.g., "150MM", "180MM") or None
        """
        result = {
            'threshold': 'standard',
            'cill': None,
        }

        # Extract cill from Wall Connection field if present
        if full_description:
            wall_conn_pattern = r'Wall Connection:\s*\n?\s*([^\n]+)'
            match = re.search(wall_conn_pattern, full_description, re.IGNORECASE)
            if match:
                cill_text = match.group(1).strip()
                cill_size_match = re.search(r'(\d+)\s*mm', cill_text, re.IGNORECASE)
                if cill_size_match:
                    result['cill'] = f"{cill_size_match.group(1)}MM"
                else:
                    result['cill'] = cill_text

        return result

    def extract_colours(self, colours_raw: str, hardware: str) -> Dict[str, Optional[str]]:
        """
        Extract colour information from colours_raw field and hardware.

        Patterns learned from VBMacro:
        - Dual: "inside:RAL P9016B,outside:RAL 7016CM (Anthracite grey)" → colour_option: dual
        - Single: "RAL P7038B" or "RAL 9005CM (Jet black)" → colour_option: single
        - Hardware colour: "PLEGABLEBIFOLD-AUßEN-1 (Black)" → handle: Black

        Args:
            colours_raw: Content from "Colours:" field (e.g., "RAL 9005CM (Jet black)")
            hardware: Content from "Window Hardware:" field

        Returns dict with:
        - colour_option: 'single', 'dual', or 'different'
        - frame_colour_internal
        - frame_colour_external
        - handle_colour
        """
        result = {
            'colour_option': None,
            'frame_colour_internal': None,
            'frame_colour_external': None,
            'handle_colour': None,  # Deprecated - for backward compatibility
            'handle_colour_internal': None,
            'handle_colour_external': None,
        }

        if not colours_raw:
            return result

        # Check for dual colour format
        dual_pattern = r'inside:\s*(RAL[^,\n]+),\s*outside:\s*(RAL[^,\n]+)'
        dual_match = re.search(dual_pattern, colours_raw, re.IGNORECASE)

        if dual_match:
            result['colour_option'] = 'dual'
            result['frame_colour_internal'] = dual_match.group(1).strip()
            result['frame_colour_external'] = dual_match.group(2).strip()
        else:
            # Single colour format - match full text including color name in parentheses
            single_pattern = r'RAL\s+[\w\d]+[^\n]*'
            single_match = re.search(single_pattern, colours_raw, re.IGNORECASE)

            if single_match:
                result['colour_option'] = 'single'
                colour = single_match.group().strip()
                result['frame_colour_internal'] = colour
                result['frame_colour_external'] = colour  # Same for both

        # Default handle colour to match frame colour
        # (Hardware field contains hinges/trims, not handle colours)
        if result.get('frame_colour_internal'):
            result['handle_colour_internal'] = result['frame_colour_internal']
            result['handle_colour'] = result['frame_colour_internal']  # Backward compat
        if result.get('frame_colour_external'):
            result['handle_colour_external'] = result['frame_colour_external']

        return result

    def extract_glass_type(self, glazing_raw: str) -> Optional[str]:
        """
        Extract glass type from glazing description.

        Patterns learned from VBMacro:
        - "2x4mm Tuff planitherm BLACK Spacer" → "4mm clear tuff planitherm"
        - "2x4mm 4MM ULTRA LOW E 1U Tuff Black Spacer" → "4mm clear tuff ULTRA LOW E planitherm"
        - "2x4mm 4mm ARTIC Tuff Black Spacer" → "4mm artic obscure tuff planitherm"
        - "2x4mm 4mm Satin Tuff planitherm" → "4mm satin obscure tuff planitherm"
        - "3x4mm TRIPLE Tuff planitherm" → "4mm clear tuff planitherm TRIPLE"
        - "6+4mm 6.4 Lam tuff planitherm Black Spacer" → "6+4mm laminated clear tuff planitherm"

        Returns simplified glass type description.
        """
        if not glazing_raw:
            return None

        glass_desc_upper = glazing_raw.upper()

        # Extract thickness — "2x4mm" → "4mm" (same-thickness panes)
        # or "6+4mm" → "6+4mm" (mixed-thickness laminated panes)
        thickness_x_match = re.search(r'(\d+)X(\d+)MM', glass_desc_upper)
        thickness_plus_match = re.search(r'(\d+)\+(\d+)MM', glass_desc_upper)
        if thickness_x_match:
            thickness = f"{thickness_x_match.group(2)}mm"
        elif thickness_plus_match:
            thickness = f"{thickness_plus_match.group(1)}+{thickness_plus_match.group(2)}mm"
        else:
            thickness = "4mm"

        # Detect glass variations
        parts = [thickness]

        # Laminated glass modifier
        if 'LAM' in glass_desc_upper:
            parts.append('laminated')

        # Detect obscure types
        if 'ARTIC' in glass_desc_upper:
            parts.append('artic obscure')
        elif 'SATIN' in glass_desc_upper:
            parts.append('satin obscure')
        else:
            parts.append('clear')

        # Base glass type
        if 'TUFF' in glass_desc_upper:
            parts.append('tuff')

        # Special variants
        if 'ULTRA LOW E' in glass_desc_upper:
            parts.append('ULTRA LOW E')

        if 'PLANITHERM' in glass_desc_upper:
            parts.append('planitherm')

        # TRIPLE modifier
        if 'TRIPLE' in glass_desc_upper:
            parts.append('TRIPLE')

        return ' '.join(parts).lower()
