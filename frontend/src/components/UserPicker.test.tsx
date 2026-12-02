import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { json, mockApi, newQueryClient } from '../test/utils'
import { UserPicker } from './UserPicker'

const USERS = [
  { id: 'u2', username: 'bob' },
  { id: 'u3', username: 'carol' },
  { id: 'u4', username: 'carlos' },
]

function setup() {
  const api = mockApi({
    'GET /api/projects/p1/members/candidates': ({ search }) => {
      const q = (search.get('q') ?? '').toLowerCase()
      return json(USERS.filter((u) => u.username.includes(q)))
    },
  })
  let current = ''
  function Harness() {
    const [value, setValue] = useState('')
    current = value
    return <UserPicker projectId="p1" label="Benutzer hinzufügen" value={value} onChange={setValue} />
  }
  render(
    <QueryClientProvider client={newQueryClient()}>
      <Harness />
    </QueryClientProvider>,
  )
  const candidateCalls = () => api.calls.filter((c) => c.path.endsWith('/candidates'))
  return { user: userEvent.setup(), candidateCalls, value: () => current }
}

afterEach(() => vi.unstubAllGlobals())

describe('Benutzerauswahl beim Hinzufügen von Mitgliedern', () => {
  it('lädt erst beim Klick ins Feld und zeigt dann alle Kandidaten', async () => {
    const { user, candidateCalls } = setup()
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(candidateCalls()).toHaveLength(0)

    await user.click(screen.getByRole('combobox', { name: 'Benutzer hinzufügen' }))
    const options = await screen.findAllByRole('option')
    expect(options.map((o) => o.textContent)).toEqual(['bob', 'carol', 'carlos'])
    expect(candidateCalls()[0].search.get('q')).toBeNull()
  })

  it('sucht beim Tippen entprellt und filtert die Liste', async () => {
    const { user, candidateCalls } = setup()
    const input = screen.getByRole('combobox', { name: 'Benutzer hinzufügen' })
    await user.click(input)
    await screen.findAllByRole('option')
    await user.type(input, 'car')

    await waitFor(() => expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['carol', 'carlos']))
    // Entprellt: keine Anfrage pro Tastendruck, sondern eine für den fertigen Begriff
    expect(candidateCalls().map((c) => c.search.get('q'))).toEqual([null, 'car'])
  })

  it('übernimmt den gewählten Benutzer per Klick und schließt die Liste', async () => {
    const { user, value } = setup()
    await user.click(screen.getByRole('combobox', { name: 'Benutzer hinzufügen' }))
    await user.click(await screen.findByRole('option', { name: 'carol' }))
    expect(value()).toBe('carol')
    expect(screen.getByRole('combobox')).toHaveValue('carol')
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  it('lässt sich mit der Tastatur bedienen', async () => {
    const { user, value } = setup()
    await user.click(screen.getByRole('combobox', { name: 'Benutzer hinzufügen' }))
    await screen.findAllByRole('option')
    await user.keyboard('{ArrowDown}{ArrowDown}')
    expect(screen.getByRole('option', { name: 'carol' })).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{Enter}')
    expect(value()).toBe('carol')

    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('listbox')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  it('meldet, wenn niemand passt', async () => {
    const { user } = setup()
    const input = screen.getByRole('combobox', { name: 'Benutzer hinzufügen' })
    await user.click(input)
    await user.type(input, 'zzz')
    expect(await screen.findByText('Keine passenden Benutzer')).toBeInTheDocument()
    expect(screen.queryAllByRole('option')).toHaveLength(0)
  })
})
