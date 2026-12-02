import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'

import { RadiusField } from './RadiusField'

function setup(initial = 500, disabled = false) {
  const changes: number[] = []
  function Harness() {
    const [radius, setRadius] = useState(initial)
    return (
      <>
        <RadiusField
          radius={radius}
          maxRadius={5000}
          disabled={disabled}
          onChange={(r) => {
            changes.push(r)
            setRadius(r)
          }}
        />
        <button type="button">woanders</button>
      </>
    )
  }
  render(<Harness />)
  return {
    user: userEvent.setup(),
    changes,
    input: screen.getByRole('textbox', { name: 'Radius in Metern eingeben' }),
    slider: screen.getByRole('slider', { name: 'Radius in Metern' }),
  }
}

describe('Radius', () => {
  it('Tippen setzt einen beliebigen ganzen Wert, der Regler folgt', async () => {
    const { user, input, slider, changes } = setup()
    await user.clear(input)
    await user.type(input, '1234')
    expect(changes.at(-1)).toBe(1234)
    expect(slider).toHaveValue('1234')
    await user.click(screen.getByRole('button', { name: 'woanders' }))
    expect(input).toHaveValue('1234')
  })

  it('der Regler aktualisiert das Zahlenfeld', async () => {
    const { input, slider } = setup()
    fireEvent.change(slider, { target: { value: '2500' } })
    expect(input).toHaveValue('2500')
  })

  it('zu große Werte: Hinweis beim Tippen, Begrenzung erst beim Verlassen', async () => {
    const { user, input, changes } = setup()
    await user.clear(input)
    await user.type(input, '9000')
    expect(input).toHaveValue('9000') // kein stilles Abschneiden während des Tippens
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Bitte eine ganze Zahl von 1 bis 5000 m eingeben.')).toBeInTheDocument()
    expect(changes).not.toContain(9000)

    await user.tab()
    expect(input).toHaveValue('5000')
    expect(changes.at(-1)).toBe(5000)
    expect(input).toHaveAttribute('aria-invalid', 'false')
  })

  it('zu kleine Werte werden auf das Minimum begrenzt', async () => {
    const { user, input, changes } = setup()
    await user.clear(input)
    await user.type(input, '0')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    await user.tab()
    expect(input).toHaveValue('1')
    expect(changes.at(-1)).toBe(1)
  })

  it('leere oder ungültige Eingaben zeigen einen Hinweis und werden beim Verlassen verworfen', async () => {
    const { user, input, changes } = setup()
    await user.clear(input)
    expect(screen.getByText('Bitte eine ganze Zahl von 1 bis 5000 m eingeben.')).toBeInTheDocument()
    await user.type(input, 'abc')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    await user.tab()
    expect(input).toHaveValue('500')
    expect(changes).toEqual([])
  })

  it('Kommazahlen sind keine ganzen Meter', async () => {
    const { user, input } = setup()
    await user.clear(input)
    await user.type(input, '12,5')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Bitte eine ganze Zahl von 1 bis 5000 m eingeben.')).toBeInTheDocument()
  })

  it('Enter übernimmt den begrenzten Wert sofort', async () => {
    const { user, input, changes } = setup()
    await user.clear(input)
    await user.type(input, '7000{Enter}')
    expect(input).toHaveValue('5000')
    expect(changes.at(-1)).toBe(5000)
  })

  it('ist ohne Mittelpunkt gesperrt', () => {
    const { input, slider } = setup(500, true)
    expect(input).toBeDisabled()
    expect(slider).toBeDisabled()
  })
})
