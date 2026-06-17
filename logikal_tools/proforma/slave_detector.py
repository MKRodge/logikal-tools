#!/usr/bin/env python3
"""
Slave detection using hybrid multi-template + multi-scale template matching
Detects 'S' markings on bifold panels to determine slave configuration
"""
import logging
import yaml

import cv2
import numpy as np
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


def _load_slave_detection_rules(rules_path=None) -> dict:
    """Load slave_detection tuning parameters from a YAML rules file.

    Returns an empty dict if rules_path is None or the file cannot be read;
    callers fall back to hardcoded defaults.
    """
    if rules_path is None:
        return {}
    try:
        with open(rules_path, 'r') as f:
            rules = yaml.safe_load(f)
        return rules.get('slave_detection', {})
    except Exception as e:
        logger.warning(f"Could not load slave_detection rules from {rules_path}: {e}")
        return {}


class SlaveDetector:
    """Detects slave configuration by finding 'S' markings in bifold images using hybrid approach"""

    def __init__(self, templates_dir: Optional[str] = None, rules_path=None):
        """
        Initialize detector with multiple 'S' templates for different scales.

        Args:
            templates_dir: Directory containing template images. Defaults to the
                ``templates/`` sub-directory alongside this module.
            rules_path: Optional path to a YAML rules file with a ``slave_detection``
                section. When None, sensible built-in defaults are used.
        """
        if templates_dir is None:
            templates_dir = Path(__file__).parent / "templates"

        self.templates_dir = Path(templates_dir)
        self._rules = _load_slave_detection_rules(rules_path)
        self.templates = {}
        self.templates_binary = {}
        self._load_templates()

    def _load_templates(self):
        """Load and preprocess all 'S' templates for multi-template detection"""
        # Template files for different scales
        template_files = {
            '0.5x': 's_template_0.5x.png',    # 8x7 pixels - very wide bifolds
            '0.75x': 's_template_0.75x.png',  # 12x12 pixels - medium aspect
            '1.0x': 's_template_new.png',     # 14x16 pixels - standard
            '1.5x': 's_template_680x850.png', # 20x22 pixels - tall/narrow French doors
        }

        for scale, filename in template_files.items():
            template_path = self.templates_dir / filename

            if not template_path.exists():
                logger.warning(f"Template {scale} not found at {template_path}")
                continue

            # Load template as grayscale
            template_img = cv2.imread(str(template_path), cv2.IMREAD_GRAYSCALE)

            if template_img is None:
                logger.warning(f"Could not load template {scale}")
                continue

            # Store original and binary version
            self.templates[scale] = template_img
            _bin_thresh = self._rules.get('binary_threshold', 127)
            _, self.templates_binary[scale] = cv2.threshold(template_img, _bin_thresh, 255, cv2.THRESH_BINARY_INV)

            logger.debug(f"Template {scale:>5} loaded: {template_img.shape[1]:2d}x{template_img.shape[0]:2d} pixels")

        if not self.templates:
            raise FileNotFoundError(f"No templates found in {self.templates_dir}")

    def _detect_multi_template(self, img_binary: np.ndarray) -> Tuple[float, str]:
        """
        Multi-template detection: try all templates and return best match

        Args:
            img_binary: Preprocessed binary image

        Returns:
            Tuple of (best_score, best_template_name)
        """
        best_score = 0.0
        best_template = None

        for scale, template in self.templates_binary.items():
            # Skip if template is larger than image
            if template.shape[0] > img_binary.shape[0] or template.shape[1] > img_binary.shape[1]:
                continue

            # Template matching
            result = cv2.matchTemplate(img_binary, template, cv2.TM_CCOEFF_NORMED)
            max_val = cv2.minMaxLoc(result)[1]

            if max_val > best_score:
                best_score = max_val
                best_template = scale

        return best_score, best_template

    def _detect_multi_scale(self, img_binary: np.ndarray, base_template_key: str = '1.0x') -> Tuple[float, float]:
        """
        Multi-scale detection: scale one template to different sizes (fail-safe method)

        Args:
            img_binary: Preprocessed binary image
            base_template_key: Which template to use as base for scaling

        Returns:
            Tuple of (best_score, best_scale_factor)
        """
        if base_template_key not in self.templates_binary:
            return 0.0, 1.0

        base_template = self.templates_binary[base_template_key]
        scales = self._rules.get('scale_factors', [0.5, 0.75, 1.0, 1.25, 1.5, 2.0])

        best_score = 0.0
        best_scale = 1.0

        for scale in scales:
            new_width = int(base_template.shape[1] * scale)
            new_height = int(base_template.shape[0] * scale)

            # Skip invalid sizes
            _min_size = self._rules.get('min_image_size', 5)
            if new_width < _min_size or new_height < _min_size:
                continue
            if new_width > img_binary.shape[1] or new_height > img_binary.shape[0]:
                continue

            # Resize and match
            scaled_template = cv2.resize(base_template, (new_width, new_height))
            result = cv2.matchTemplate(img_binary, scaled_template, cv2.TM_CCOEFF_NORMED)
            max_val = cv2.minMaxLoc(result)[1]

            if max_val > best_score:
                best_score = max_val
                best_scale = scale

        return best_score, best_scale

    def detect_slave(self, image_bytes: bytes, threshold: float = None) -> bool:
        """
        Detect if image contains 'S' marking using hybrid approach:
        - Primary: Multi-template detection (4 native-scale templates)
        - Fail-safe: Multi-scale detection (if primary result is borderline)

        Args:
            image_bytes: Image data as bytes (PNG/JPEG)
            threshold: Primary threshold (default 0.70 for high accuracy)

        Returns:
            True if 'S' marking detected, False otherwise
        """
        if threshold is None:
            threshold = self._rules.get('confidence_thresholds', {}).get('default', 0.70)

        # Decode image from bytes
        img_array = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)

        if img is None:
            logger.warning("Could not decode image for slave detection")
            return False

        # Preprocess image
        _bin_thresh = self._rules.get('binary_threshold', 127)
        _, img_binary = cv2.threshold(img, _bin_thresh, 255, cv2.THRESH_BINARY_INV)

        # Step 1: Multi-template detection (primary method)
        score_mt, template_used = self._detect_multi_template(img_binary)

        _thresholds = self._rules.get('confidence_thresholds', {})
        _high = _thresholds.get('high', 0.75)
        _low = _thresholds.get('low', 0.60)

        # High confidence - trust multi-template
        if score_mt >= _high:
            logger.debug(f"Multi-template: {score_mt:.3f} with {template_used} → SLAVE DETECTED")
            return True

        # Low confidence - no slave
        if score_mt < _low:
            logger.debug(f"Multi-template: {score_mt:.3f} with {template_used} → No slave")
            return False

        # Borderline (0.60-0.75) - use multi-scale as fail-safe
        logger.debug(f"Multi-template: {score_mt:.3f} (borderline), trying multi-scale...")
        score_ms, scale_used = self._detect_multi_scale(img_binary)

        # Use the higher of the two scores
        final_score = max(score_mt, score_ms)
        has_slave = final_score >= threshold

        if has_slave:
            logger.debug(f"Hybrid result: {final_score:.3f} (mt={score_mt:.3f}, ms={score_ms:.3f}) → SLAVE DETECTED")
        else:
            logger.debug(f"Hybrid result: {final_score:.3f} (mt={score_mt:.3f}, ms={score_ms:.3f}) → No slave")

        return has_slave

    def detect_slave_from_file(self, image_path: str, threshold: float = 0.70) -> bool:
        """
        Detect slave from image file path

        Args:
            image_path: Path to image file
            threshold: Detection threshold

        Returns:
            True if 'S' marking detected
        """
        with open(image_path, 'rb') as f:
            image_bytes = f.read()

        return self.detect_slave(image_bytes, threshold)


# Test the detector
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    logger.info("="*80)
    logger.info("HYBRID SLAVE DETECTOR - Multi-Template + Multi-Scale Test")
    logger.info("="*80)

    # Initialize detector
    detector = SlaveDetector()

    # Test on images WITH slave markings
    logger.info("\n1. Testing images WITH slave markings:")
    logger.info("-" * 80)

    slave_images = [
        ("413 OPEN OUT LT", "/private/tmp/bifold_images/analysis/413 OPEN OUT LT_Bifold35.png"),
        ("413 OPEN OUT", "/private/tmp/bifold_images/analysis/413 OPEN OUT_BiFoldMaster24.png"),
        ("431 OPEN OUT", "/private/tmp/bifold_images/analysis/431 OPEN OUT_BiFoldMaster24a.png"),
        ("French Door LHM", "/private/tmp/bifold_images/analysis/FRENCH DOOR LHM OPEN OUT LT_BiFold31.png"),
        ("French Door RHM", "/private/tmp/bifold_images/analysis/6 ODD SASH BIFOLDS OPEN IN LT_BiFold53.png"),
        ("633 Wide Bifold", "/private/tmp/bifold_images/analysis/633 LH OPEN OUT_BiFold27.png"),
    ]

    for name, img_path in slave_images:
        if not Path(img_path).exists():
            logger.info(f"\n{name}: FILE NOT FOUND")
            continue

        logger.info(f"\n{name}:")
        result = detector.detect_slave_from_file(img_path, threshold=0.70)
        logger.info(f"  Result: slave = {result} {'✓ CORRECT' if result else '✗ MISSED'}")

    # Test on images WITHOUT slave markings
    logger.info("\n" + "="*80)
    logger.info("2. Testing images WITHOUT slave markings:")
    logger.info("-" * 80)

    non_slave_images = [
        ("303 RH OPEN OUT", "/private/tmp/bifold_images/analysis/303 RH OPEN OUT_BiFold23.png"),
        ("330 LH OPEN OUT", "/private/tmp/bifold_images/analysis/330 LH OPEN OUT_BiFold23b.png"),
        ("440 RH OPEN OUT", "/private/tmp/bifold_images/analysis/4 EVEN SASH BIFOLDS ON HALF ROLLER WITH LOW THRESHOLD LT_BiFold41.png"),
        ("Single RH", "/private/tmp/bifold_images/analysis/6 ODD SASH BIFOLDS OPEN IN LT_BiFold51.png"),
        ("Single LH", "/private/tmp/bifold_images/analysis/6 ODD SASH BIFOLDS OPEN IN LT_BiFold52.png"),
    ]

    for name, img_path in non_slave_images:
        if not Path(img_path).exists():
            logger.info(f"\n{name}: FILE NOT FOUND")
            continue

        logger.info(f"\n{name}:")
        result = detector.detect_slave_from_file(img_path, threshold=0.70)
        logger.info(f"  Result: slave = {result} {'✗ FALSE POSITIVE' if result else '✓ CORRECT'}")

    logger.info("\n" + "="*80)
    logger.info("Test complete!")
    logger.info("="*80)
