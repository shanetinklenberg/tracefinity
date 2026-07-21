import type { Point } from '@/types'
import { snapToGrid as snapToGridUtil } from '@/lib/svg'

// ---- Types ----

export interface AlignmentGuide {
  type: 'vertical' | 'horizontal'
  /** mm coordinate: x for vertical lines, y for horizontal lines */
  position: number
  /** mm: start of the guide line span along the perpendicular axis */
  start: number
  /** mm: end of the guide line span */
  end: number
}

export interface SnapResult {
  dx: number
  dy: number
  guides: AlignmentGuide[]
}

// ---- AABB utilities ----

export interface AABB {
  minX: number
  minY: number
  maxX: number
  maxY: number
}

/** Compute axis-aligned bounding box from outer polygon points only. */
export function getBoundingBox(points: Point[]): AABB {
  if (points.length === 0) return { minX: 0, minY: 0, maxX: 0, maxY: 0 }
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity
  for (const p of points) {
    minX = Math.min(minX, p.x)
    minY = Math.min(minY, p.y)
    maxX = Math.max(maxX, p.x)
    maxY = Math.max(maxY, p.y)
  }
  return { minX, minY, maxX, maxY }
}

/** Compute an AABB for a tool at its proposed new position. */
export function getProposedBoundingBox(
  origPoints: Point[],
  dx: number,
  dy: number,
): AABB {
  if (origPoints.length === 0) return { minX: dx, minY: dy, maxX: dx, maxY: dy }
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity
  for (const p of origPoints) {
    const px = p.x + dx
    const py = p.y + dy
    minX = Math.min(minX, px)
    minY = Math.min(minY, py)
    maxX = Math.max(maxX, px)
    maxY = Math.max(maxY, py)
  }
  return { minX, minY, maxX, maxY }
}

/** Get the center of an AABB. */
export function aabbCenter(bbox: AABB): { x: number; y: number } {
  return {
    x: (bbox.minX + bbox.maxX) / 2,
    y: (bbox.minY + bbox.maxY) / 2,
  }
}

// ---- Edge helpers ----

type EdgeKey = 'left' | 'right' | 'top' | 'bottom'

function edgeValue(bbox: AABB, edge: EdgeKey): number {
  switch (edge) {
    case 'left': return bbox.minX
    case 'right': return bbox.maxX
    case 'top': return bbox.minY
    case 'bottom': return bbox.maxY
  }
}

// ---- Guide construction ----

/** Guide line padding (mm) added to each end for visual clarity */
const GUIDE_PADDING_MM = 5

function makeVertGuide(position: number, spanMin: number, spanMax: number): AlignmentGuide {
  return {
    type: 'vertical',
    position,
    start: spanMin - GUIDE_PADDING_MM,
    end: spanMax + GUIDE_PADDING_MM,
  }
}

function makeHorizGuide(position: number, spanMin: number, spanMax: number): AlignmentGuide {
  return {
    type: 'horizontal',
    position,
    start: spanMin - GUIDE_PADDING_MM,
    end: spanMax + GUIDE_PADDING_MM,
  }
}

// ---- Main snap computation ----

export interface SnapConfig {
  /** The unsnapped delta from drag start in mm */
  rawDx: number
  rawDy: number
  /** Original points of the dragged tool (before any move) */
  draggedToolOrigPoints: Point[]
  /** Points of all other placed tools in the bin */
  otherToolPointsList: Point[][]
  binWidthMm: number
  binHeightMm: number
  snapGrid: number
  snapEnabled: boolean
  threshold: number
}

/**
 * Compute the best alignment-aware snap for a dragged tool.
 *
 * For each axis (X and Y independently), evaluates:
 *   1. Bin center alignment
 *   2. Edge-to-edge alignment (against every other tool)
 *   3. Center-to-center alignment (against every other tool)
 *   4. Grid snap (fallback)
 *
 * Returns the snapped deltas and guide lines to render.
 */
export function computeAlignmentSnap(config: SnapConfig): SnapResult {
  const {
    rawDx, rawDy,
    draggedToolOrigPoints,
    otherToolPointsList,
    binWidthMm, binHeightMm,
    snapGrid, snapEnabled, threshold,
  } = config

  // Compute bounding boxes
  const draggedBboxOrig = getBoundingBox(draggedToolOrigPoints)
  const draggedBbox = getProposedBoundingBox(draggedToolOrigPoints, rawDx, rawDy)
  const otherBboxes = otherToolPointsList.map(pts => getBoundingBox(pts))

  const origCenter = aabbCenter(draggedBboxOrig)
  const proposedCenter = aabbCenter(draggedBbox)
  const binCX = binWidthMm / 2
  const binCY = binHeightMm / 2

  let bestDx = rawDx
  let bestDy = rawDy
  const guides: AlignmentGuide[] = []

  // ---- Bin center snap ----
  const toBinCX = binCX - proposedCenter.x
  const toBinCY = binCY - proposedCenter.y
  let snappedToBinX = false
  let snappedToBinY = false

  if (Math.abs(toBinCX) <= threshold) {
    bestDx = rawDx + toBinCX
    snappedToBinX = true
  }
  if (Math.abs(toBinCY) <= threshold) {
    bestDy = rawDy + toBinCY
    snappedToBinY = true
  }

  // ---- Edge snaps ----
  let bestEdgeGapX = threshold
  let bestEdgeGapY = threshold

  for (const otherBbox of otherBboxes) {
    // Horizontal edges (X axis): compare left/right
    const xPairs: [EdgeKey, EdgeKey][] = [
      ['left', 'left'], ['left', 'right'], ['right', 'left'], ['right', 'right'],
    ]
    for (const [dEdge, oEdge] of xPairs) {
      const dVal = edgeValue(draggedBbox, dEdge)
      const oVal = edgeValue(otherBbox, oEdge)
      const gap = dVal - oVal
      if (Math.abs(gap) < Math.abs(bestEdgeGapX)) {
        bestEdgeGapX = gap
      }
    }

    // Vertical edges (Y axis): compare top/bottom
    const yPairs: [EdgeKey, EdgeKey][] = [
      ['top', 'top'], ['top', 'bottom'], ['bottom', 'top'], ['bottom', 'bottom'],
    ]
    for (const [dEdge, oEdge] of yPairs) {
      const dVal = edgeValue(draggedBbox, dEdge)
      const oVal = edgeValue(otherBbox, oEdge)
      const gap = dVal - oVal
      if (Math.abs(gap) < Math.abs(bestEdgeGapY)) {
        bestEdgeGapY = gap
      }
    }
  }

  // Apply edge snaps if they beat bin center (smaller deviation)
  if (Math.abs(bestEdgeGapX) < threshold && (!snappedToBinX || Math.abs(bestEdgeGapX) < Math.abs(toBinCX))) {
    bestDx = rawDx - bestEdgeGapX
    snappedToBinX = false
  }
  if (Math.abs(bestEdgeGapY) < threshold && (!snappedToBinY || Math.abs(bestEdgeGapY) < Math.abs(toBinCY))) {
    bestDy = rawDy - bestEdgeGapY
    snappedToBinY = false
  }

  // ---- Center snaps ----
  let bestCenterDistX = threshold
  let bestCenterDistY = threshold

  for (const otherBbox of otherBboxes) {
    const otherCenter = aabbCenter(otherBbox)
    const cDistX = proposedCenter.x - otherCenter.x
    const cDistY = proposedCenter.y - otherCenter.y
    if (Math.abs(cDistX) < Math.abs(bestCenterDistX)) {
      bestCenterDistX = cDistX
    }
    if (Math.abs(cDistY) < Math.abs(bestCenterDistY)) {
      bestCenterDistY = cDistY
    }
  }

  // Center snaps only apply if no edge or bin-center snap already matched
  const hasXAlignment = snappedToBinX || Math.abs(bestEdgeGapX) < threshold
  const hasYAlignment = snappedToBinY || Math.abs(bestEdgeGapY) < threshold

  if (!hasXAlignment && Math.abs(bestCenterDistX) < threshold) {
    bestDx = rawDx - bestCenterDistX
  }
  if (!hasYAlignment && Math.abs(bestCenterDistY) < threshold) {
    bestDy = rawDy - bestCenterDistY
  }

  // ---- Grid snap (fallback) ----
  if (snapEnabled) {
    const anyAlignmentX = snappedToBinX || Math.abs(bestEdgeGapX) < threshold || Math.abs(bestCenterDistX) < threshold
    const anyAlignmentY = snappedToBinY || Math.abs(bestEdgeGapY) < threshold || Math.abs(bestCenterDistY) < threshold

    if (!anyAlignmentX) {
      const snappedCX = snapToGridUtil(proposedCenter.x, snapGrid)
      bestDx = snappedCX - origCenter.x
    }
    if (!anyAlignmentY) {
      const snappedCY = snapToGridUtil(proposedCenter.y, snapGrid)
      bestDy = snappedCY - origCenter.y
    }
  }

  // ---- Generate alignment guides ----
  const finalBbox = getProposedBoundingBox(draggedToolOrigPoints, bestDx, bestDy)

  // Bin center guides
  if (snappedToBinX) {
    guides.push(makeVertGuide(binCX, Math.min(finalBbox.minY, 0), Math.max(finalBbox.maxY, binHeightMm)))
  }
  if (snappedToBinY) {
    guides.push(makeHorizGuide(binCY, Math.min(finalBbox.minX, 0), Math.max(finalBbox.maxX, binWidthMm)))
  }

  // Edge guides
  if (Math.abs(bestEdgeGapX) < threshold && !snappedToBinX) {
    // Find which edge the snap is on and build a guide
    const allY = [finalBbox.minY, finalBbox.maxY, ...otherBboxes.map(b => b.minY), ...otherBboxes.map(b => b.maxY)]
    const spanMin = Math.min(...allY)
    const spanMax = Math.max(...allY)
    // The guide position is the aligned edge on the final bbox
    guides.push(makeVertGuide(finalBbox.minX, spanMin, spanMax))
  }
  if (Math.abs(bestEdgeGapY) < threshold && !snappedToBinY) {
    const allX = [finalBbox.minX, finalBbox.maxX, ...otherBboxes.map(b => b.minX), ...otherBboxes.map(b => b.maxX)]
    const spanMin = Math.min(...allX)
    const spanMax = Math.max(...allX)
    guides.push(makeHorizGuide(finalBbox.minY, spanMin, spanMax))
  }

  // Center guides
  if (Math.abs(bestCenterDistX) < threshold && !snappedToBinX && Math.abs(bestEdgeGapX) >= threshold) {
    const allY = [finalBbox.minY, finalBbox.maxY, ...otherBboxes.map(b => b.minY), ...otherBboxes.map(b => b.maxY)]
    const spanMin = Math.min(...allY)
    const spanMax = Math.max(...allY)
    guides.push(makeVertGuide(aabbCenter(finalBbox).x, spanMin, spanMax))
  }
  if (Math.abs(bestCenterDistY) < threshold && !snappedToBinY && Math.abs(bestEdgeGapY) >= threshold) {
    const allX = [finalBbox.minX, finalBbox.maxX, ...otherBboxes.map(b => b.minX), ...otherBboxes.map(b => b.maxX)]
    const spanMin = Math.min(...allX)
    const spanMax = Math.max(...allX)
    guides.push(makeHorizGuide(aabbCenter(finalBbox).y, spanMin, spanMax))
  }

  return { dx: bestDx, dy: bestDy, guides }
}
