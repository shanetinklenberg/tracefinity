from __future__ import annotations

import cv2
import logging
import math
import numpy as np
from pathlib import Path

from app.constants import PAPER_SIZES, PaperSize

logger = logging.getLogger(__name__)

PX_PER_MM = 10

# ArUco fiducial marker detection
_ARUCO_DICT = cv2.aruco.DICT_4X4_50
_MARKER_MM = 15.0                     # printed marker side length (mm)
_MARKER_INSET_MM = 15.0               # distance from paper edge to nearest marker edge
_MARKER_CENTER_OFFSET = _MARKER_INSET_MM + _MARKER_MM / 2.0  # 22.5 mm from paper corner to marker centre

# Paper-size-specific marker IDs: (TL, TR, BR, BL)
# Each paper size gets a unique set so the detector can auto-identify
# which sheet was printed.
_PAPER_MARKER_IDS: dict[PaperSize, tuple[int, int, int, int]] = {
    "letter":  (0, 1, 2, 3),
    "a4":      (4, 5, 6, 7),
    "a3":      (8, 9, 10, 11),
    "tabloid": (12, 13, 14, 15),
}

# Reverse lookup: marker set → paper size
_MARKER_IDS_TO_SIZE: dict[tuple[int, ...], PaperSize] = {
    v: k for k, v in _PAPER_MARKER_IDS.items()
}

# All expected marker IDs (for quick subset checks)
_ALL_EXPECTED_IDS: set[int] = set()
for ids in _PAPER_MARKER_IDS.values():
    _ALL_EXPECTED_IDS.update(ids)


def _quad_aspect_ratio(
    corners: list[tuple[float, float]], principal_point: tuple[float, float]
) -> float | None:
    """estimate width/height of the rectangle behind a projected quad.

    Zhang & He, "Whiteboard scanning and image enhancement": with the
    principal point assumed at the image centre, the focal length and the
    rectangle's aspect ratio have a closed-form solution from the four
    corners. falls back to the affine formula when the quad has no
    perspective (vanishing points at infinity). returns None when degenerate.

    corners ordered TL, TR, BR, BL."""
    u0, v0 = principal_point
    tl, tr, br, bl = corners
    m1 = np.array([tl[0], tl[1], 1.0])
    m2 = np.array([tr[0], tr[1], 1.0])
    m3 = np.array([bl[0], bl[1], 1.0])
    m4 = np.array([br[0], br[1], 1.0])

    denom2 = np.cross(m2, m4) @ m3
    denom3 = np.cross(m3, m4) @ m2
    if abs(denom2) < 1e-9 or abs(denom3) < 1e-9:
        return None
    k2 = (np.cross(m1, m4) @ m3) / denom2
    k3 = (np.cross(m1, m4) @ m2) / denom3

    n2 = k2 * m2 - m1
    n3 = k3 * m3 - m1

    # n[2] = k - 1 is the depth disparity along that edge pair
    flat2 = abs(n2[2]) < 1e-4
    flat3 = abs(n3[2]) < 1e-4

    if flat2 and flat3:
        # paper parallel to the image plane: ratio is the px length ratio
        len2 = math.hypot(n2[0], n2[1])
        len3 = math.hypot(n3[0], n3[1])
        if len3 < 1e-9:
            return None
        return len2 / len3

    if flat2 or flat3:
        # one edge pair parallel to the image plane: focal length (and with
        # it the ratio) is indeterminate from the quad alone
        return None

    f_sq = -(
        (n2[0] * n3[0] - (n2[0] * n3[2] + n2[2] * n3[0]) * u0 + n2[2] * n3[2] * u0 * u0)
        + (n2[1] * n3[1] - (n2[1] * n3[2] + n2[2] * n3[1]) * v0 + n2[2] * n3[2] * v0 * v0)
    ) / (n2[2] * n3[2])
    if not np.isfinite(f_sq) or f_sq <= 1.0:
        return None
    f = math.sqrt(f_sq)

    a = np.array([[f, 0.0, u0], [0.0, f, v0], [0.0, 0.0, 1.0]])
    ata_inv = np.linalg.inv(a @ a.T)
    num = float(n2 @ ata_inv @ n2)
    den = float(n3 @ ata_inv @ n3)
    if den <= 0 or num <= 0:
        return None
    return math.sqrt(num / den)


def pick_paper_orientation(
    corners: list[tuple[float, float]],
    width_mm: float,
    height_mm: float,
    principal_point: tuple[float, float] | None = None,
) -> tuple[float, float]:
    """return (w, h) with the paper's long axis matched to the photographed quad.

    px edge lengths lie under perspective: a foreshortened long edge can
    project shorter than the short edge, flipping a naive comparison. the
    rectangle's true aspect ratio is recovered from the quad instead and
    matched against the paper's two orientations."""
    src = np.array(corners, dtype=np.float64)
    if principal_point is None:
        principal_point = (float(src[:, 0].mean()), float(src[:, 1].mean()))

    estimated = _quad_aspect_ratio(corners, principal_point)
    if estimated is not None and estimated > 0:
        ratio = width_mm / height_mm
        if abs(math.log(estimated / ratio)) <= abs(math.log(estimated * ratio)):
            return width_mm, height_mm
        return height_mm, width_mm

    # degenerate quad: fall back to the px edge comparison
    top = np.linalg.norm(src[1] - src[0])
    left = np.linalg.norm(src[3] - src[0])
    return (height_mm, width_mm) if top > left else (width_mm, height_mm)


class ImageProcessor:
    def __init__(self):
        from rembg import new_session
        from app.services.ort_runtime import get_onnx_providers
        logger.info("loading U2-Net Portable for paper detection")
        self._tool_mask_session = new_session("u2netp", providers=get_onnx_providers())

    def _get_tool_mask(self, image_path: str) -> np.ndarray:
        """get a rough tool mask via U2-Net Portable for paper detection."""
        from rembg import remove
        from PIL import Image

        img = Image.open(image_path).convert("RGB")
        result = remove(img, session=self._tool_mask_session)
        alpha = np.array(result)[:, :, 3]
        _, mask = cv2.threshold(alpha, 127, 255, cv2.THRESH_BINARY)
        return mask

    def _detect_markers_on_image(
        self, gray: np.ndarray, aruco_dict, aruco_params,
    ) -> tuple[list[np.ndarray] | None, np.ndarray | None]:
        """run ArUco detection on a grayscale image. returns (corners, ids).

        ids is normalised to a 1-D array (newer OpenCV returns 1-D;
        older cv2.aruco.detectMarkers returns (N,1))."""
        try:
            detector = cv2.aruco.ArucoDetector(aruco_dict, aruco_params)
            corners_list, ids, _rejected = detector.detectMarkers(gray)
        except AttributeError:
            corners_list, ids, _rejected = cv2.aruco.detectMarkers(
                gray, aruco_dict, parameters=aruco_params
            )
        if ids is not None and ids.ndim > 1:
            ids = ids.flatten()
        return corners_list, ids

    def detect_fiducial_markers(
        self, image: str | np.ndarray, paper_size: PaperSize = "letter",
    ) -> tuple[list[tuple[float, float]] | None, PaperSize | None]:
        """detect paper corners using ArUco fiducial markers at the four corners.

        *image* may be a path to an image file or a pre-loaded BGR numpy array.

        tries multiple preprocessing strategies to handle varied lighting
        and auto-detects the paper size from the marker IDs found.

        returns (corners, detected_paper_size) where corners are 4 ordered
        corners (TL, TR, BR, BL) in image-pixel coordinates and
        detected_paper_size is the paper format that was identified.
        returns (None, None) if fewer than 4 markers for any paper size
        are found."""
        if isinstance(image, str):
            img = cv2.imread(image)
        else:
            img = image
        if img is None:
            return None, None

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        aruco_dict = cv2.aruco.getPredefinedDictionary(_ARUCO_DICT)

        # shared detection params tuned for printed 15 mm markers
        aruco_params = cv2.aruco.DetectorParameters()
        aruco_params.adaptiveThreshWinSizeMin = 3
        aruco_params.adaptiveThreshWinSizeMax = 31
        aruco_params.adaptiveThreshWinSizeStep = 4
        aruco_params.minMarkerPerimeterRate = 0.02
        aruco_params.polygonalApproxAccuracyRate = 0.05
        aruco_params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX

        # try a sequence of preprocessing strategies
        strategies: list[tuple[str, np.ndarray]] = [
            ("raw", gray),
        ]

        # CLAHE (local histogram equalisation — helps with shadows)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        strategies.append(("clahe", clahe.apply(gray)))

        # gamma correction to lift dark shadows
        for gamma in (0.5, 0.35, 0.6):
            lookup = np.array(
                [((i / 255.0) ** gamma) * 255 for i in range(256)]
            ).astype(np.uint8)
            strategies.append((f"gamma={gamma}", cv2.LUT(gray, lookup)))

        # auto-levels (percentile stretch)
        p2, p98 = np.percentile(gray, (2, 98))
        if p98 - p2 > 30:  # only if there's meaningful range
            stretched = np.clip(
                (gray.astype(float) - p2) * 255.0 / (p98 - p2), 0, 255
            ).astype(np.uint8)
            strategies.append(("autolevel", stretched))

        for name, proc in strategies:
            corners_list, ids = self._detect_markers_on_image(
                proc, aruco_dict, aruco_params,
            )
            if ids is None or len(ids) < 4:
                if ids is not None and len(ids) > 0:
                    logger.info(
                        "fiducial detection (%s): found %d markers (IDs: %s) — "
                        "need 4 matching a paper size",
                        name, len(ids), sorted(int(i) for i in ids),
                    )
                elif ids is not None:
                    logger.info(
                        "fiducial detection (%s): no markers found", name,
                    )
                continue

            # check each paper size's marker set
            found_ids = set(int(i) for i in ids)
            for ps, expected_ids in _PAPER_MARKER_IDS.items():
                if set(expected_ids).issubset(found_ids):
                    logger.info(
                        "fiducial detection (%s): found %s markers "
                        "(IDs: %s, paper=%s)",
                        name, ps, sorted(found_ids & _ALL_EXPECTED_IDS), ps,
                    )
                    return self._marker_corners_from_detections(
                        corners_list, ids, ps, expected_ids,
                    ), ps

            logger.info(
                "fiducial detection (%s): found %d markers but no "
                "complete paper-size set (have: %s)",
                name, len(ids), sorted(found_ids),
            )

        return None, None

    def _marker_corners_from_detections(
        self,
        corners_list: list[np.ndarray],
        ids: np.ndarray,
        paper_size: PaperSize,
        expected_ids: tuple[int, int, int, int],
    ) -> list[tuple[float, float]] | None:
        """map detected ArUco marker centres to paper corner positions.

        four marker centres in the image and their known positions on the
        paper define a perspective transform.  the inverse maps the paper
        corners back to image pixels.  orientation is recovered from the
        marker quad's true aspect ratio to survive foreshortening.

        *expected_ids* encodes (TL, TR, BR, BL) marker IDs for the paper
        size that was detected.

        returns ordered corners (TL, TR, BR, BL) or None if any expected
        ID is missing."""
        expected_set = set(expected_ids)

        # --- collect marker centres mapped by corner position --------------
        # marker ID → corner index (0=TL, 1=TR, 2=BR, 3=BL)
        id_to_corner: dict[int, int] = {
            mid: idx for idx, mid in enumerate(expected_ids)
        }
        corner_centers: dict[int, tuple[float, float]] = {}
        for marker_corners, marker_id in zip(corners_list, ids):
            mid = int(marker_id)
            if mid in id_to_corner:
                center = tuple(marker_corners[0].mean(axis=0))
                corner_centers[id_to_corner[mid]] = (
                    float(center[0]), float(center[1]),
                )

        if len(corner_centers) < 4:
            logger.debug(
                "fiducial detection: missing expected IDs, have %s",
                sorted(corner_centers.keys()),
            )
            return None

        # reject degenerate detections (marker edge shorter than 1 px)
        for marker_corners, marker_id in zip(corners_list, ids):
            mid = int(marker_id)
            if mid not in expected_set:
                continue
            pts = marker_corners[0]
            if float(np.linalg.norm(pts[0] - pts[1])) < 1.0:
                return None

        # --- infer orientation from the marker quad's true aspect ratio ----
        src_ordered = np.array(
            [corner_centers[i] for i in range(4)], dtype=np.float32
        )
        principal = (
            float(src_ordered[:, 0].mean()),
            float(src_ordered[:, 1].mean()),
        )
        estimated = _quad_aspect_ratio(
            [(float(p[0]), float(p[1])) for p in src_ordered], principal
        )

        w_mm, h_mm = PAPER_SIZES[paper_size]
        if estimated is not None and estimated > 0:
            ratio = w_mm / h_mm
            if abs(math.log(estimated / ratio)) > abs(math.log(estimated * ratio)):
                w_mm, h_mm = h_mm, w_mm  # landscape
        else:
            # degenerate quad — fall back to pixel-edge comparison
            top_edge = float(np.linalg.norm(src_ordered[1] - src_ordered[0]))
            left_edge = float(np.linalg.norm(src_ordered[3] - src_ordered[0]))
            if top_edge > left_edge:
                w_mm, h_mm = h_mm, w_mm

        # --- known marker positions on paper (mm from top-left) ------------
        offset = _MARKER_CENTER_OFFSET
        marker_positions_mm = np.array(
            [
                [offset, offset],                     # TL
                [w_mm - offset, offset],              # TR
                [w_mm - offset, h_mm - offset],       # BR
                [offset, h_mm - offset],              # BL
            ],
            dtype=np.float32,
        )

        # --- perspective transform: image px → paper mm --------------------
        M = cv2.getPerspectiveTransform(src_ordered, marker_positions_mm)

        # invert: paper mm → image px
        M_inv = np.linalg.inv(M)

        # map the four paper corners from mm into image pixels
        paper_corners_mm = np.array(
            [[0, 0], [w_mm, 0], [w_mm, h_mm], [0, h_mm]],
            dtype=np.float32,
        ).reshape(-1, 1, 2)
        paper_corners_px = cv2.perspectiveTransform(paper_corners_mm, M_inv)

        return [
            (float(paper_corners_px[i][0][0]), float(paper_corners_px[i][0][1]))
            for i in range(4)
        ]

    def detect_paper_corners(
        self, image_path: str, paper_size: PaperSize = "letter",
    ) -> tuple[list[tuple[float, float]] | None, str | None, PaperSize | None]:
        """detect paper corners using fiducial markers first, falling back to
        visual paper boundary detection, and finally to a full-frame
        assumption when the paper fills most of the image.

        returns (corners, detection_method, detected_paper_size) where
        detection_method is "fiducial", "visual", or None, and
        detected_paper_size is the auto-detected paper format (fiducial)
        or the user's selection (visual fallback)."""
        img = cv2.imread(image_path)
        if img is None:
            return None, None, None

        # attempt 1: fiducial markers (reuse already-loaded img)
        try:
            marker_corners, detected_ps = self.detect_fiducial_markers(
                img, paper_size,
            )
            if marker_corners is not None and detected_ps is not None:
                logger.info(
                    "paper corners detected via ArUco fiducial markers (%s)",
                    detected_ps,
                )
                return marker_corners, "fiducial", detected_ps
        except Exception:
            logger.warning(
                "fiducial marker detection raised exception, falling back",
                exc_info=True,
            )

        # attempt 2: visual paper boundary detection
        logger.info("fiducial markers not found, falling back to visual detection")
        tool_mask = self._get_tool_mask(image_path)
        total_px = tool_mask.size
        tool_px = int(np.count_nonzero(tool_mask > 0))

        # if the tool mask covers most of the image the saliency model is
        # hallucinating — skip masking so we don't destroy the paper edges
        if tool_px > total_px * 0.4:
            logger.info(
                "tool mask covers %.0f%% of image — skipping, may be a "
                "false positive from the saliency model",
                tool_px / total_px * 100,
            )
            masked_img = img
        else:
            masked_img = img.copy()
            masked_img[tool_mask > 0] = [0, 0, 0]

        visual_corners = self._detect_paper(masked_img)

        # fallback: if masking broke detection, try the raw image
        if visual_corners is None and tool_px > 0 and masked_img is not img:
            logger.info("visual detection failed on masked image, retrying raw")
            visual_corners = self._detect_paper(img)

        # last resort: if the image is mostly bright content (paper fills
        # the frame), use the full image with a small margin as the paper
        if visual_corners is None:
            h, w = img.shape[:2]
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            bright_ratio = int(np.count_nonzero(gray > 80)) / gray.size
            if bright_ratio > 0.4:
                margin = int(min(w, h) * 0.03)
                visual_corners = [
                    (float(margin), float(margin)),
                    (float(w - margin), float(margin)),
                    (float(w - margin), float(h - margin)),
                    (float(margin), float(h - margin)),
                ]
                logger.info(
                    "visual detection: using full frame as paper "
                    "(%.0f%% bright, margin=%dpx)", bright_ratio * 100, margin,
                )

        method = "visual" if visual_corners is not None else None
        return visual_corners, method, paper_size

    def _detect_paper(self, img: np.ndarray) -> list[tuple[float, float]] | None:
        """core paper detection on an image (possibly with tools blacked out)."""
        h, w = img.shape[:2]
        min_area = (h * w) * 0.05
        max_area = (h * w) * 0.85
        edge_margin = int(min(h, w) * 0.02)

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        bright_result = self._detect_bright_region(img, gray, min_area, max_area, edge_margin, h, w)
        if bright_result:
            return bright_result

        strategies = [
            self._detect_canny(gray, 50, 150),
            self._detect_canny(gray, 30, 100),
            self._detect_canny(gray, 75, 200),
            self._detect_adaptive_threshold(gray),
            self._detect_saturation(img),
        ]

        for edges in strategies:
            if edges is None:
                continue
            result = self._find_paper_contour(edges, min_area, max_area, edge_margin, h, w)
            if result:
                return result

        return None

    def _detect_bright_region(
        self, img: np.ndarray, gray: np.ndarray,
        min_area: float, max_area: float, margin: int, h: int, w: int
    ) -> list[tuple[float, float]] | None:
        """detect paper by finding bright white region"""
        # try all thresholds and pick the largest valid candidate
        best_result = None
        best_area = 0
        for thresh_val in [200, 190, 180]:
            result, area = self._try_brightness_threshold(
                gray, thresh_val, min_area, max_area, margin, h, w
            )
            if result and area > best_area:
                best_result = result
                best_area = area
        return best_result

    def _try_brightness_threshold(
        self, gray: np.ndarray, thresh_val: int,
        min_area: float, max_area: float, margin: int, h: int, w: int
    ) -> tuple[list[tuple[float, float]] | None, float]:
        """try to find paper at a specific brightness threshold. returns (corners, area)."""
        _, thresh = cv2.threshold(gray, thresh_val, 255, cv2.THRESH_BINARY)

        # two-stage close: small kernel for noise, large kernel to bridge tool gaps
        small_kernel = np.ones((3, 3), np.uint8)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, small_kernel, iterations=1)
        large_k = max(5, int(max(h, w) * 0.02) | 1)  # ~2% of image, must be odd
        large_kernel = np.ones((large_k, large_k), np.uint8)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, large_kernel, iterations=1)

        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        # build candidate list: individual contours + merged convex hull
        # the hull bridges gaps where tools split paper into separate bright regions
        candidates = list(sorted(contours, key=cv2.contourArea, reverse=True)[:10])
        min_fragment = (h * w) * 0.005
        fragments = [c for c in contours if cv2.contourArea(c) >= min_fragment]
        if len(fragments) >= 2:
            hull = cv2.convexHull(np.vstack(fragments))
            candidates.insert(0, hull)

        best = None
        best_area = 0

        for contour in candidates:
            area = cv2.contourArea(contour)
            if area < min_area or area > max_area:
                continue

            rect = cv2.minAreaRect(contour)
            box = cv2.boxPoints(rect)
            box = np.int32(box)

            # skip if any corner touches image boundary
            box_margin = margin * 2
            if np.any(box[:, 0] < box_margin) or np.any(box[:, 0] > w - box_margin):
                continue
            if np.any(box[:, 1] < box_margin) or np.any(box[:, 1] > h - box_margin):
                continue

            rect_mask = np.zeros(gray.shape, dtype=np.uint8)
            cv2.fillPoly(rect_mask, [box], 255)
            bright_pixels = cv2.countNonZero(cv2.bitwise_and(thresh, rect_mask))
            total_pixels = cv2.countNonZero(rect_mask)
            fill_ratio = bright_pixels / total_pixels if total_pixels > 0 else 0
            if fill_ratio < 0.35:
                logger.debug("paper candidate rejected: fill_ratio=%.2f at thresh=%d", fill_ratio, thresh_val)
                continue

            # check aspect ratio is paper-like (A4/A3=0.707, Letter=0.773, Tabloid=0.647)
            rect_w, rect_h = rect[1]
            if rect_w == 0 or rect_h == 0:
                continue
            aspect = min(rect_w, rect_h) / max(rect_w, rect_h)
            if aspect < 0.55 or aspect > 0.85:
                continue

            # prefer the largest valid candidate
            if area > best_area:
                best = (box, aspect, fill_ratio)
                best_area = area

        if best:
            box, aspect, fill_ratio = best
            corners = self._order_corners(box.astype(float))
            result = [(float(c[0]), float(c[1])) for c in corners]
            logger.info("paper detected: thresh=%d aspect=%.2f fill=%.2f area=%.0f", thresh_val, aspect, fill_ratio, best_area)
            return result, best_area

        logger.debug("no paper found at thresh=%d", thresh_val)
        return None, 0

    def _find_paper_contour(
        self, edges: np.ndarray, min_area: float, max_area: float, margin: int, h: int, w: int
    ) -> list[tuple[float, float]] | None:
        """find paper rectangle from edge image"""
        kernel = np.ones((3, 3), np.uint8)
        edges = cv2.dilate(edges, kernel, iterations=2)
        edges = cv2.erode(edges, kernel, iterations=1)

        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:10]:
            area = cv2.contourArea(contour)
            if area < min_area or area > max_area:
                continue

            # skip if touching image boundary
            x, y, cw, ch = cv2.boundingRect(contour)
            if x < margin or y < margin or x + cw > w - margin or y + ch > h - margin:
                continue

            peri = cv2.arcLength(contour, True)
            approx = cv2.approxPolyDP(contour, 0.02 * peri, True)

            if len(approx) == 4 and self._is_roughly_rectangular(approx):
                corners = self._order_corners(approx.reshape(4, 2))
                return [(float(c[0]), float(c[1])) for c in corners]

        return None

    def _is_roughly_rectangular(self, approx: np.ndarray) -> bool:
        """check if 4-point contour is roughly rectangular (not too skewed)"""
        pts = approx.reshape(4, 2)
        # check angles are roughly 90 degrees
        for i in range(4):
            p1 = pts[i]
            p2 = pts[(i + 1) % 4]
            p3 = pts[(i + 2) % 4]
            v1 = p1 - p2
            v2 = p3 - p2
            cos_angle = np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-6)
            # angle should be close to 90 degrees (cos ~= 0), allow up to 30 degree deviation
            if abs(cos_angle) > 0.5:
                return False
        return True

    def _detect_canny(self, gray: np.ndarray, low: int, high: int) -> np.ndarray:
        """standard canny edge detection"""
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        return cv2.Canny(blur, low, high)

    def _detect_adaptive_threshold(self, gray: np.ndarray) -> np.ndarray | None:
        """adaptive threshold for varying lighting conditions"""
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        thresh = cv2.adaptiveThreshold(
            blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 11, 2
        )
        return cv2.Canny(thresh, 50, 150)

    def _detect_saturation(self, img: np.ndarray) -> np.ndarray | None:
        """detect paper using saturation channel (paper is usually low saturation)"""
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1]
        _, thresh = cv2.threshold(sat, 30, 255, cv2.THRESH_BINARY_INV)
        return cv2.Canny(thresh, 50, 150)

    def _order_corners(self, pts: np.ndarray) -> np.ndarray:
        """order corners: top-left, top-right, bottom-right, bottom-left"""
        rect = np.zeros((4, 2), dtype="float32")
        s = pts.sum(axis=1)
        rect[0] = pts[np.argmin(s)]
        rect[2] = pts[np.argmax(s)]
        diff = np.diff(pts, axis=1)
        rect[1] = pts[np.argmin(diff)]
        rect[3] = pts[np.argmax(diff)]
        return rect

    def apply_perspective_correction(
        self,
        image_path: str,
        corners: list[tuple[float, float]],
        paper_size: PaperSize,
    ) -> tuple[str, float]:
        """warp image to top-down view and return output path + scale factor.
        includes the full visible area beyond the paper so oversized tools
        are captured. paper is used for scale only."""
        img = cv2.imread(image_path)
        src = np.array(corners, dtype="float32")

        width_mm, height_mm = PAPER_SIZES[paper_size]
        h_img, w_img = img.shape[:2]
        width_mm, height_mm = pick_paper_orientation(
            corners, width_mm, height_mm, principal_point=(w_img / 2, h_img / 2)
        )

        paper_w = round(width_mm * PX_PER_MM)
        paper_h = round(height_mm * PX_PER_MM)

        dst = np.array(
            [
                [0, 0],
                [paper_w, 0],
                [paper_w, paper_h],
                [0, paper_h],
            ],
            dtype="float32",
        )

        M = cv2.getPerspectiveTransform(src, dst)

        # transform full source image corners to find how much area is visible
        h_src, w_src = img.shape[:2]
        img_corners = np.array(
            [[0, 0], [w_src, 0], [w_src, h_src], [0, h_src]],
            dtype="float32",
        ).reshape(-1, 1, 2)
        warped_corners = cv2.perspectiveTransform(img_corners, M).reshape(-1, 2)

        # cap to avoid extreme warp artifacts at vanishing points
        max_extent = max(paper_w, paper_h) * 3
        warped_corners = np.clip(warped_corners, -max_extent, max_extent)

        min_x = min(0.0, float(warped_corners[:, 0].min()))
        min_y = min(0.0, float(warped_corners[:, 1].min()))
        max_x = max(float(paper_w), float(warped_corners[:, 0].max()))
        max_y = max(float(paper_h), float(warped_corners[:, 1].max()))

        # translate so all coords are positive
        tx, ty = -min_x, -min_y
        T = np.array([[1, 0, tx], [0, 1, ty], [0, 0, 1]], dtype="float64")
        M_full = T @ M

        out_w = int(np.ceil(max_x + tx))
        out_h = int(np.ceil(max_y + ty))

        warped = cv2.warpPerspective(img, M_full, (out_w, out_h))

        base = Path(image_path)
        output_dir = base.parent.parent / "processed"
        output_path = output_dir / f"{base.stem}_corrected{base.suffix}"
        cv2.imwrite(str(output_path), warped)

        scale_factor = 1.0 / PX_PER_MM
        return str(output_path), scale_factor

    def debug_contour_detection(
        self, image_path: str, output_dir: Path
    ) -> dict:
        """run contour detection and save debug images for each step"""
        img = cv2.imread(image_path)
        if img is None:
            return {"error": "could not read image"}

        h, w = img.shape[:2]
        results = {}

        # step 1: grayscale
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        cv2.imwrite(str(output_dir / "01_gray.jpg"), gray)
        results["gray"] = "01_gray.jpg"

        # step 2: CLAHE normalized
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        normalized = clahe.apply(gray)
        cv2.imwrite(str(output_dir / "02_clahe.jpg"), normalized)
        results["clahe"] = "02_clahe.jpg"

        # step 3: blur
        blur = cv2.GaussianBlur(normalized, (7, 7), 0)
        cv2.imwrite(str(output_dir / "03_blur.jpg"), blur)
        results["blur"] = "03_blur.jpg"

        # step 4: canny edges
        edges = cv2.Canny(blur, 30, 100)
        cv2.imwrite(str(output_dir / "04_canny.jpg"), edges)
        results["canny"] = "04_canny.jpg"

        # step 5: dilate edges
        kernel = np.ones((5, 5), np.uint8)
        dilated = cv2.dilate(edges, kernel, iterations=2)
        cv2.imwrite(str(output_dir / "05_dilated.jpg"), dilated)
        results["dilated"] = "05_dilated.jpg"

        # step 6: close gaps
        closed = cv2.morphologyEx(dilated, cv2.MORPH_CLOSE, kernel, iterations=3)
        cv2.imwrite(str(output_dir / "06_closed.jpg"), closed)
        results["closed"] = "06_closed.jpg"

        # step 7: flood fill from corners
        filled = closed.copy()
        mask = np.zeros((h + 2, w + 2), np.uint8)
        cv2.floodFill(filled, mask, (0, 0), 255)
        filled_inv = cv2.bitwise_not(filled)
        final_mask = closed | filled_inv
        cv2.imwrite(str(output_dir / "07_filled.jpg"), final_mask)
        results["filled"] = "07_filled.jpg"

        # step 8: cleanup
        final_clean = cv2.morphologyEx(final_mask, cv2.MORPH_OPEN, kernel, iterations=1)
        cv2.imwrite(str(output_dir / "08_final.jpg"), final_clean)
        results["final"] = "08_final.jpg"

        # step 9: contours on original
        contours, _ = cv2.findContours(final_clean, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contour_img = img.copy()
        cv2.drawContours(contour_img, contours, -1, (0, 255, 0), 2)
        cv2.imwrite(str(output_dir / "09_contours.jpg"), contour_img)
        results["contours"] = "09_contours.jpg"
        results["contour_count"] = len(contours)
        results["contour_areas"] = sorted([cv2.contourArea(c) for c in contours], reverse=True)[:10]

        return results

