import type { Point, FingerHole } from '@/types'

// Symmetry helpers for the tool editor.
//
// A traced outline is never perfectly symmetric, so symmetry must first be
// *established* (symmetrize: mirror one half onto the other) before it can be
// *maintained* during live editing. `symmetrize` produces a polygon in a fixed
// canonical order so that the mirror partner of any vertex is a pure index
// function (`partnerIndex`):
//
//   [ A, k_1, k_2, ..., k_m, B, r_m, ..., r_1 ]
//
// where A and B are the two seam points lying on the axis, k_i are the kept-side
// vertices and r_i = reflect(k_i). With n = 2m + 2 total points, partner(i) =
// (n - i) % n, an involution whose only fixed points are the seams at 0 and n/2.
//
// The mirror axis is defined by two arbitrary endpoints (x1,y1) and (x2,y2),
// allowing any angle. The directed line from (x1,y1) to (x2,y2) determines which
// side is "low" (left) and "high" (right) via the cross product.

export type KeepSide = 'low' | 'high' // low = left of directed line, high = right

export interface SymmetryAxis {
  x1: number // first endpoint (mm)
  y1: number
  x2: number // second endpoint (mm)
  y2: number
}

export interface SymmetrizeResult {
  points: Point[]
  fingerHoles: FingerHole[]
}

const SEAM_EPS = 1e-4
const HOLE_AXIS_TOL = 0.5 // mm

// ---- line geometry helpers ----

/** direction vector of the axis line */
function axisDir(axis: SymmetryAxis): { dx: number; dy: number; len2: number } {
  const dx = axis.x2 - axis.x1
  const dy = axis.y2 - axis.y1
  return { dx, dy, len2: dx * dx + dy * dy }
}

/**
 * Signed distance-like value: cross(D, P - A).
 * positive = left of directed line, negative = right, zero = on the line.
 */
function sideValue(p: Point, axis: SymmetryAxis): number {
  const { dx, dy } = axisDir(axis)
  return dx * (p.y - axis.y1) - dy * (p.x - axis.x1)
}

/** project point P onto the infinite line defined by the axis endpoints */
function projectOntoLine(p: Point, axis: SymmetryAxis): Point {
  const { dx, dy, len2 } = axisDir(axis)
  if (len2 < 1e-12) return { x: axis.x1, y: axis.y1 } // degenerate
  const t = ((p.x - axis.x1) * dx + (p.y - axis.y1) * dy) / len2
  return { x: axis.x1 + t * dx, y: axis.y1 + t * dy }
}

export function reflectPoint(p: Point, axis: SymmetryAxis): Point {
  const proj = projectOntoLine(p, axis)
  return { x: 2 * proj.x - p.x, y: 2 * proj.y - p.y }
}

export function constrainToAxis(p: Point, axis: SymmetryAxis): Point {
  return projectOntoLine(p, axis)
}

export function partnerIndex(i: number, n: number): number {
  return (n - i) % n
}

/** reflect a finger hole across the axis */
export function reflectHole(fh: FingerHole, axis: SymmetryAxis, id: string): FingerHole {
  const c = reflectPoint({ x: fh.x, y: fh.y }, axis)
  const rot = fh.rotation ?? 0
  // reflection negates orientation angle; also rotate by 2×axis angle so
  // the hole's local coordinate system is correctly mirrored
  const axisAngle = Math.atan2(axis.y2 - axis.y1, axis.x2 - axis.x1)
  const newRot = ((-rot + 2 * axisAngle * (180 / Math.PI)) % 360 + 360) % 360
  return { ...fh, id, x: c.x, y: c.y, rotation: newRot }
}

function signedArea(pts: Point[]): number {
  let a = 0
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i]
    const q = pts[(i + 1) % pts.length]
    a += p.x * q.y - q.x * p.y
  }
  return a / 2
}

// ---- clipping ----

/** Sutherland–Hodgman clip of poly to the kept half-plane */
function clipHalfPlane(poly: Point[], axis: SymmetryAxis, keep: KeepSide): Point[] {
  const inside = (p: Point) =>
    keep === 'low' ? sideValue(p, axis) <= SEAM_EPS : sideValue(p, axis) >= -SEAM_EPS

  // intersection of segment a→b with the axis line
  const intersect = (a: Point, b: Point): Point => {
    const { dx, dy } = axisDir(axis)
    // line-line intersection of axis with segment a→b
    const x1 = axis.x1, y1 = axis.y1
    const x2 = axis.x2, y2 = axis.y2
    const denom = (x1 - x2) * (a.y - b.y) - (y1 - y2) * (a.x - b.x)
    if (Math.abs(denom) < 1e-12) return a
    const t = ((x1 - a.x) * (a.y - b.y) - (y1 - a.y) * (a.x - b.x)) / denom
    return { x: a.x + t * (b.x - a.x), y: a.y + t * (b.y - a.y) }
  }

  const out: Point[] = []
  const n = poly.length
  for (let i = 0; i < n; i++) {
    const cur = poly[i]
    const prev = poly[(i + n - 1) % n]
    const curIn = inside(cur)
    const prevIn = inside(prev)
    if (curIn) {
      if (!prevIn) out.push(intersect(prev, cur))
      out.push(cur)
    } else if (prevIn) {
      out.push(intersect(prev, cur))
    }
  }
  return out
}

// ---- main symmetrize ----
// Simple robust approach: clip polygon to the kept half-plane, then mirror
// the result and combine. No arc detection — works for any outline the axis
// actually passes through.

export function symmetrize(
  points: Point[],
  fingerHoles: FingerHole[],
  axis: SymmetryAxis,
  keep: KeepSide,
  newId: (seed: string) => string,
): SymmetrizeResult | null {
  if (points.length < 3) return null
  const { len2 } = axisDir(axis)
  if (len2 < 1e-8) return null

  // clip the original polygon to the kept half-plane
  const kept = clipHalfPlane(points, axis, keep)
  if (kept.length < 3) return null

  // if the axis didn't actually intersect the polygon, bail
  let hasBothSides = false
  for (const p of points) {
    const s = sideValue(p, axis)
    if (keep === 'low' ? s > SEAM_EPS : s < -SEAM_EPS) { hasBothSides = true; break }
  }
  if (!hasBothSides) return null

  // snap the seam endpoints exactly onto the axis — the clip intersection
  // math has floating-point imprecision that creates a hairline gap at the
  // seam when the two halves are joined.
  const seamA = constrainToAxis(kept[0], axis)
  const seamB = constrainToAxis(kept[kept.length - 1], axis)
  const clean = [seamA, ...kept.slice(1, -1), seamB]

  // mirror the kept half
  const mirrored = clean.map(p => reflectPoint(p, axis))
  mirrored.reverse()

  // combine: kept half + mirrored half (omit duplicate axis seam points)
  const full = [...clean, ...mirrored.slice(1, -1)]

  // if the winding flipped, reverse kept + mirror again
  if (Math.sign(signedArea(full)) !== Math.sign(signedArea(points))) {
    const rkept = [...clean].reverse()
    const rseamA = constrainToAxis(rkept[0], axis)
    const rseamB = constrainToAxis(rkept[rkept.length - 1], axis)
    const rclean = [rseamA, ...rkept.slice(1, -1), rseamB]
    const rmirrored = rclean.map(p => reflectPoint(p, axis))
    rmirrored.reverse()
    const rfull = [...rclean, ...rmirrored.slice(1, -1)]
    const holes = symmetrizeHoles(fingerHoles, axis, keep, newId)
    return { points: rfull, fingerHoles: holes }
  }

  const holes = symmetrizeHoles(fingerHoles, axis, keep, newId)
  return { points: full, fingerHoles: holes }
}

function symmetrizeHoles(
  holes: FingerHole[],
  axis: SymmetryAxis,
  keep: KeepSide,
  newId: (seed: string) => string,
): FingerHole[] {
  const result: FingerHole[] = []
  for (const fh of holes) {
    const s = sideValue({ x: fh.x, y: fh.y }, axis)
    if (Math.abs(s) < HOLE_AXIS_TOL) {
      result.push({ ...fh, ...constrainToAxis({ x: fh.x, y: fh.y }, axis) })
    } else if (keep === 'low' ? s < 0 : s > 0) {
      result.push(fh)
      result.push(reflectHole(fh, axis, newId(fh.id)))
    }
  }
  return result
}

// ---- editing helpers ----

export function insertMirroredVertex(
  points: Point[],
  edgeIdx: number,
  v: Point,
  axis: SymmetryAxis,
): Point[] {
  const n = points.length
  const next = (edgeIdx + 1) % n
  const vm = reflectPoint(v, axis)
  const pA = partnerIndex(edgeIdx, n)
  const pB = partnerIndex(next, n)

  const edgeStart = (a: number, b: number) =>
    (a === n - 1 && b === 0) || (b === n - 1 && a === 0) ? n - 1 : Math.min(a, b)

  const clickedStart = edgeIdx
  const mirrorStart = edgeStart(pA, pB)

  const out: Point[] = []
  for (let i = 0; i < n; i++) {
    out.push(points[i])
    if (i === clickedStart) out.push(v)
    if (i === mirrorStart && mirrorStart !== clickedStart) out.push(vm)
  }
  return out
}

export function deleteMirroredVertex(points: Point[], i: number): Point[] | null {
  const n = points.length
  const j = partnerIndex(i, n)
  if (j === i) return null
  if (n - 2 < 4) return null
  const [hi, lo] = [i, j].sort((a, b) => b - a)
  const out = [...points]
  out.splice(hi, 1)
  out.splice(lo, 1)
  return out
}

export function findHolePartner(
  fh: FingerHole,
  holes: FingerHole[],
  axis: SymmetryAxis,
): FingerHole | undefined {
  const t = reflectPoint({ x: fh.x, y: fh.y }, axis)
  return holes.find(h => h.id !== fh.id && Math.hypot(h.x - t.x, h.y - t.y) < HOLE_AXIS_TOL)
}

export function isHoleOnAxis(fh: FingerHole, axis: SymmetryAxis): boolean {
  return Math.abs(sideValue({ x: fh.x, y: fh.y }, axis)) < HOLE_AXIS_TOL
}
