'use client'

import { useRef, useCallback } from 'react'
import { Undo2, Redo2 } from 'lucide-react'

interface Props {
  entries: unknown[]
  index: number
  onJumpTo: (i: number) => void
  onUndo: () => void
  onRedo: () => void
  canUndo: boolean
  canRedo: boolean
}

export function HistoryTimeline({
  entries,
  index,
  onJumpTo,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
}: Props) {
  const trackRef = useRef<HTMLDivElement>(null)
  const dragging = useRef(false)

  const handlePointerDown = useCallback((e: React.PointerEvent) => {
    dragging.current = true
    const el = trackRef.current
    if (!el || entries.length < 2) return
    updateFromEvent(e, el)
    el.setPointerCapture(e.pointerId)
  }, [entries.length])

  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    if (!dragging.current) return
    const el = trackRef.current
    if (!el) return
    updateFromEvent(e, el)
  }, [])

  const handlePointerUp = useCallback((e: React.PointerEvent) => {
    dragging.current = false
    const el = trackRef.current
    if (el) el.releasePointerCapture(e.pointerId)
  }, [])

  const updateFromEvent = (e: React.PointerEvent, el: HTMLDivElement) => {
    const rect = el.getBoundingClientRect()
    const fraction = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width))
    const i = Math.round(fraction * (entries.length - 1))
    onJumpTo(i)
  }

  const percentage = entries.length > 1 ? (index / (entries.length - 1)) * 100 : 0

  return (
    <div className="glass-toolbar px-3 py-2 flex items-center gap-2 select-none">
      <button
        onClick={onUndo}
        disabled={!canUndo}
        className="p-1 rounded-[6px] text-text-muted hover:text-text-secondary disabled:opacity-30 transition-colors"
        title="Undo (Ctrl+Z)"
      >
        <Undo2 className="w-3.5 h-3.5" />
      </button>

      {/* timeline track */}
      <div
        ref={trackRef}
        className="flex-1 h-6 relative cursor-pointer touch-none"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
      >
        {/* track background */}
        <div className="absolute top-1/2 -translate-y-1/2 left-0 right-0 h-1.5 rounded-full bg-elevated border border-border-subtle" />

        {/* filled portion */}
        <div
          className="absolute top-1/2 -translate-y-1/2 left-0 h-1.5 rounded-full bg-accent/60"
          style={{ width: `${percentage}%` }}
        />

        {/* tick marks */}
        {entries.length > 1 && entries.map((_, i) => {
          const pct = entries.length > 1 ? (i / (entries.length - 1)) * 100 : 50
          const isPast = i <= index
          return (
            <div
              key={i}
              className="absolute top-1/2 -translate-y-1/2 w-0.5 rounded"
              style={{
                left: `${pct}%`,
                height: i === index ? '16px' : '8px',
                background: isPast ? 'rgb(56, 189, 248)' : 'rgb(100, 116, 139)',
                opacity: isPast ? 0.8 : 0.4,
              }}
            />
          )
        })}

        {/* scrubber thumb */}
        <div
          className="absolute top-1/2 -translate-y-1/2 w-3.5 h-3.5 rounded-full bg-accent border-2 border-white shadow-md"
          style={{ left: `calc(${percentage}% - 7px)` }}
        />
      </div>

      <button
        onClick={onRedo}
        disabled={!canRedo}
        className="p-1 rounded-[6px] text-text-muted hover:text-text-secondary disabled:opacity-30 transition-colors"
        title="Redo (Ctrl+Shift+Z)"
      >
        <Redo2 className="w-3.5 h-3.5" />
      </button>

      <span className="text-[10px] text-text-muted min-w-[36px] text-center tabular-nums">
        {index + 1}/{entries.length}
      </span>
    </div>
  )
}
