import { useEffect, useMemo, useRef, useState } from 'react'

interface Role {
  id: string
  name: string
}

interface Props {
  value: string
  onChange: (value: string) => void
  onEnter: () => void
  roles: Role[]
  placeholder?: string
  disabled?: boolean
  rows?: number
}

export default function MentionTextarea({ value, onChange, onEnter, roles, placeholder, disabled, rows = 1 }: Props) {
  const ref = useRef<HTMLTextAreaElement | null>(null)
  const [query, setQuery] = useState<string | null>(null)
  const [anchor, setAnchor] = useState(0)
  const [active, setActive] = useState(0)

  const ALL_ROLE: Role = { id: '*', name: '所有人' }

  const matches = useMemo(() => {
    if (query === null) return []
    const keyword = query.trim().toLowerCase()
    return [ALL_ROLE, ...roles]
      .filter((role) => {
        if (!keyword) return true
        if (role.name.toLowerCase().includes(keyword) || role.id.toLowerCase().includes(keyword)) return true
        // 输入 all / 全体 / 大家 也能命中"所有人"
        return role.id === '*' && ['all', '全体', '大家'].some((word) => word.includes(keyword) || keyword.includes(word))
      })
      .slice(0, 9)
  }, [query, roles])

  useEffect(() => {
    setActive(0)
  }, [query])

  const detect = (text: string, caret: number) => {
    const before = text.slice(0, caret)
    const match = /(^|\s)@([^\s@]*)$/.exec(before)
    if (match) {
      setQuery(match[2])
      setAnchor(caret - match[2].length - 1)
    } else {
      setQuery(null)
    }
  }

  const handleChange = (event: React.ChangeEvent<HTMLTextAreaElement>) => {
    onChange(event.target.value)
    detect(event.target.value, event.target.selectionStart ?? event.target.value.length)
  }

  const choose = (role: Role) => {
    const next = `${value.slice(0, anchor)}@${role.name} ${value.slice(anchor + (query?.length ?? 0) + 1)}`
    onChange(next)
    setQuery(null)
    const caret = anchor + role.name.length + 2
    requestAnimationFrame(() => {
      const element = ref.current
      if (!element) return
      element.focus()
      element.setSelectionRange(caret, caret)
    })
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (query !== null && matches.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setActive((index) => (index + 1) % matches.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setActive((index) => (index - 1 + matches.length) % matches.length)
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault()
        choose(matches[active])
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setQuery(null)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      onEnter()
    }
  }

  return (
    <div className="mention-wrap">
      {query !== null && matches.length > 0 && (
        <div className="mention-list" role="listbox">
          {matches.map((role, index) => (
            <button
              type="button"
              key={role.id}
              className={`mention-item ${index === active ? 'active' : ''}`}
              onMouseDown={(event) => {
                event.preventDefault()
                choose(role)
              }}
            >
              <span>{role.name}</span>
              <small className="muted">{role.id}</small>
            </button>
          ))}
        </div>
      )}
      <textarea
        ref={ref}
        rows={rows}
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        onChange={handleChange}
        onKeyDown={handleKeyDown}
        onBlur={() => setQuery(null)}
        onClick={(event) => detect(value, event.currentTarget.selectionStart ?? 0)}
      />
    </div>
  )
}
