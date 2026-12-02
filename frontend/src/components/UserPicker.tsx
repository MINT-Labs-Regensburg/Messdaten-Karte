import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useId, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { api } from '../api/client'
import type { MemberCandidate } from '../api/types'
import { useDebounced } from '../lib/hooks'

const LIMIT = 20

interface UserPickerProps {
  projectId: string
  label: string
  value: string
  onChange: (username: string) => void
  placeholder?: string
}

/**
 * Namensfeld mit Vorschlagsliste: Ein Klick zeigt die aktiven Benutzer, die noch kein Mitglied
 * sind; beim Tippen wird entprellt gesucht. Freie Eingabe bleibt möglich.
 */
export function UserPicker({ projectId, label, value, onChange, placeholder }: UserPickerProps) {
  const { t } = useTranslation()
  const id = useId()
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const search = useDebounced(value.trim(), 250)

  const candidates = useQuery({
    queryKey: ['project', projectId, 'member-candidates', search],
    queryFn: () => api.get<MemberCandidate[]>(`/projects/${projectId}/members/candidates`, { q: search, limit: LIMIT }),
    enabled: open,
    placeholderData: keepPreviousData,
  })
  const items = candidates.data ?? []

  const show = () => setOpen(true)
  const close = () => {
    setOpen(false)
    setActive(-1)
  }
  const choose = (username: string) => {
    onChange(username)
    close()
  }

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!open) return show()
      const step = event.key === 'ArrowDown' ? 1 : -1
      setActive((i) => Math.max(0, Math.min(items.length - 1, i + step)))
    } else if (event.key === 'Enter' && open && items[active]) {
      event.preventDefault()
      choose(items[active].username)
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      close()
    }
  }

  const listId = `${id}-list`
  const optionId = (i: number) => `${id}-opt-${i}`

  return (
    <div className="field grow user-picker">
      <label htmlFor={`${id}-input`}>{label}</label>
      <input
        id={`${id}-input`}
        className="input"
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && items[active] ? optionId(active) : undefined}
        autoComplete="off"
        autoCapitalize="none"
        value={value}
        placeholder={placeholder}
        required
        onFocus={show}
        onClick={show}
        onBlur={close}
        onKeyDown={onKeyDown}
        onChange={(e) => {
          onChange(e.target.value)
          setActive(-1)
          show()
        }}
      />
      {open && (
        <div className="user-picker-popup card float-shadow">
          <ul id={listId} role="listbox" aria-label={label} className="plain-list">
            {items.map((u, i) => (
              <li
                key={u.id}
                id={optionId(i)}
                role="option"
                aria-selected={i === active}
                className="user-picker-option"
                // mousedown würde sonst das Feld verlassen und die Liste schließen, bevor der Klick ankommt
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(u.username)}
              >
                {u.username}
              </li>
            ))}
          </ul>
          {candidates.isPending ? (
            <p className="help user-picker-note">{t('common.loading')}</p>
          ) : candidates.isError ? (
            <p className="help user-picker-note">{t('settings.member_search_failed')}</p>
          ) : items.length === 0 ? (
            <p className="help user-picker-note">{t('settings.member_search_empty')}</p>
          ) : (
            items.length >= LIMIT && <p className="help user-picker-note">{t('settings.member_search_more')}</p>
          )}
        </div>
      )}
    </div>
  )
}
