import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { setCsrfToken } from '../api/client'
import { ALICE, LIMITS, json, mockApi, projectFixture, renderApp } from '../test/utils'
import ProjectSettingsPage from './ProjectSettingsPage'

afterEach(() => {
  vi.unstubAllGlobals()
  setCsrfToken(null)
})

describe('Mitglieder hinzufügen', () => {
  it('übernimmt einen Benutzer aus der Liste und fügt ihn hinzu', async () => {
    let members = [{ user_id: 'u1', username: 'alice', role: 'owner' }]
    let candidates = [
      { id: 'u2', username: 'bob' },
      { id: 'u3', username: 'carol' },
    ]
    const api = mockApi({
      'GET /api/me': () => json({ user: ALICE, csrf_token: 'csrf', registration_enabled: true, limits: LIMITS }),
      'GET /api/projects/p1': () => json(projectFixture({ my_role: 'owner' })),
      'GET /api/projects/p1/members': () => json(members),
      'GET /api/projects/p1/members/candidates': () => json(candidates),
      'POST /api/projects/p1/members': ({ body }) => {
        const { username, role } = body as { username: string; role: string }
        members = [...members, { user_id: 'u3', username, role }]
        candidates = candidates.filter((c) => c.username !== username)
        return json({ user_id: 'u3', username, role }, 201)
      },
    })
    renderApp(<ProjectSettingsPage />, { route: '/projects/p1/settings', path: '/projects/:id/settings' })
    const user = userEvent.setup()

    await user.click(await screen.findByRole('combobox', { name: 'Benutzer hinzufügen' }))
    await user.click(await screen.findByRole('option', { name: 'carol' }))
    await user.click(screen.getByRole('button', { name: 'Hinzufügen' }))

    await waitFor(() => expect(api.calls.some((c) => c.method === 'POST')).toBe(true))
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ username: 'carol', role: 'editor' })
    const section = screen.getByRole('region', { name: 'Mitglieder' })
    expect(await within(section).findByText('carol')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Benutzer hinzufügen' })).toHaveValue('')

    // Neue Mitglieder tauchen in der Auswahl nicht mehr auf
    await user.click(screen.getByRole('combobox', { name: 'Benutzer hinzufügen' }))
    await waitFor(() =>
      expect(within(screen.getByRole('listbox')).getAllByRole('option').map((o) => o.textContent)).toEqual(['bob']),
    )
  })
})

describe('Archivieren', () => {
  function setup() {
    let archived = false
    const api = mockApi({
      'GET /api/me': () => json({ user: ALICE, csrf_token: 'csrf', registration_enabled: true, limits: LIMITS }),
      'GET /api/projects/p1': () => json(projectFixture({ my_role: 'owner', archived })),
      'GET /api/projects/p1/members': () => json([]),
      'PUT /api/projects/p1/archive': () => {
        archived = true
        return json(null, 204)
      },
    })
    const result = renderApp(<ProjectSettingsPage />, { route: '/projects/p1/settings', path: '/projects/:id/settings' })
    return { api, client: result.client, user: userEvent.setup() }
  }

  it('fragt nach, weil die Namen bei den Messungen endgültig gelöscht werden', async () => {
    const { api, user } = setup()
    await user.click(await screen.findByRole('button', { name: 'Projekt archivieren' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Namen bei allen Messungen werden endgültig gelöscht')
    await user.click(within(dialog).getByRole('button', { name: 'Abbrechen' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.calls.some((c) => c.method === 'PUT')).toBe(false)
  })

  it('archiviert nach Bestätigung und verwirft gecachte Messungen mit Namen', async () => {
    const { api, client, user } = setup()
    const key = ['measurements', 'p1', undefined, undefined, false]
    client.setQueryData(key, [])
    await user.click(await screen.findByRole('button', { name: 'Projekt archivieren' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Archivieren' }))

    expect(await screen.findByRole('button', { name: 'Archivierung aufheben' })).toBeInTheDocument()
    expect(api.calls.filter((c) => c.method === 'PUT').map((c) => c.path)).toEqual(['/api/projects/p1/archive'])
    expect(client.getQueryState(key)?.isInvalidated).toBe(true)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
