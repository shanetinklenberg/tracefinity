'use client'

import { useEffect, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export interface ContextMenuItem {
  label: string
  icon?: ReactNode
  onClick: () => void
  destructive?: boolean
}

interface Props {
  x: number
  y: number
  open: boolean
  onClose: () => void
  items: ContextMenuItem[]
}

const MENU_WIDTH = 180
const ITEM_HEIGHT = 32
const PADDING = 8

export function ContextMenu({ x, y, open, onClose, items }: Props) {
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return

    const handleClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        onClose()
      }
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }

    // delay registration so the right-click event itself doesnʼt trigger close
    const ticket = setTimeout(() => {
      document.addEventListener('mousedown', handleClick)
      document.addEventListener('keydown', handleKey)
    }, 0)

    return () => {
      clearTimeout(ticket)
      document.removeEventListener('mousedown', handleClick)
      document.removeEventListener('keydown', handleKey)
    }
  }, [open, onClose])

  if (!open) return null

  const menuHeight = items.length * ITEM_HEIGHT + PADDING * 2

  // clamp to viewport edges
  const left = Math.min(x, window.innerWidth - MENU_WIDTH - 8)
  const top = Math.min(y, window.innerHeight - menuHeight - 8)

  return createPortal(
    <div
      ref={menuRef}
      className="fixed z-[100] rounded-[10px] shadow-xl py-2 min-w-[160px]"
      style={{
        left,
        top,
        background: 'rgba(15, 23, 42, 0.95)',
        backdropFilter: 'blur(16px)',
        WebkitBackdropFilter: 'blur(16px)',
        border: '1px solid rgba(255, 255, 255, 0.08)',
      }}
    >
      {items.map((item, i) => (
        <button
          key={i}
          onClick={() => {
            item.onClick()
            onClose()
          }}
          className={`w-full text-left px-3 py-1.5 text-[12px] flex items-center gap-2 transition-colors cursor-pointer
            ${item.destructive
              ? 'text-red-400 hover:bg-red-900/20 hover:text-red-300'
              : 'text-text-secondary hover:bg-white/5 hover:text-text-primary'
            }`}
        >
          {item.icon && <span className="w-3.5 h-3.5 flex-shrink-0">{item.icon}</span>}
          <span className="truncate">{item.label}</span>
        </button>
      ))}
    </div>,
    document.body,
  )
}
