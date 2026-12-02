import { useId, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'

/** Kleinster Radius laut Backend-Validierung (`radius_m >= 1`). */
export const MIN_RADIUS = 1
const SLIDER_MIN = 10
const SLIDER_STEP = 10

interface RadiusFieldProps {
  radius: number
  maxRadius: number
  disabled?: boolean
  onChange: (radius: number) => void
}

/**
 * Radius per Regler (10-m-Schritte) oder Zahlenfeld (beliebige ganze Meter). Während des Tippens
 * werden nur gültige Werte übernommen, sonst erscheint ein Hinweis; beim Verlassen des Felds
 * (oder mit Enter) wird auf die Grenzen begrenzt bzw. eine unbrauchbare Eingabe verworfen.
 */
export function RadiusField({ radius, maxRadius, disabled, onChange }: RadiusFieldProps) {
  const { t } = useTranslation()
  const id = useId()
  const [draft, setDraft] = useState<string | null>(null)

  const parse = (text: string): number | null => (/^\d+$/.test(text.trim()) ? Number(text.trim()) : null)
  const valid = (value: number | null): value is number => value !== null && value >= MIN_RADIUS && value <= maxRadius
  const invalid = draft !== null && !valid(parse(draft))

  const type = (text: string) => {
    setDraft(text)
    const value = parse(text)
    if (valid(value) && value !== radius) onChange(value)
  }
  const commit = () => {
    if (draft === null) return
    const value = parse(draft)
    if (value !== null) {
      const clamped = Math.min(maxRadius, Math.max(MIN_RADIUS, value))
      if (clamped !== radius) onChange(clamped)
    }
    setDraft(null)
  }
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      // Erst übernehmen; ein Formular soll nicht mit einem veralteten Radius abgeschickt werden
      event.preventDefault()
      commit()
    }
  }

  const hintId = `${id}-hint`
  return (
    <div className="field grow">
      <span>{t('area.radius', { max: maxRadius })}</span>
      <span className="row">
        <input
          type="range"
          className="range"
          min={SLIDER_MIN}
          max={maxRadius}
          step={SLIDER_STEP}
          value={Math.min(radius, maxRadius)}
          aria-label={t('area.radius_label')}
          onChange={(e) => onChange(Number(e.target.value))}
          disabled={disabled}
        />
        <span className="row radius-value">
          <input
            className="input radius-input"
            inputMode="numeric"
            value={draft ?? String(radius)}
            aria-label={t('area.radius_input')}
            aria-invalid={invalid}
            aria-describedby={invalid ? hintId : undefined}
            disabled={disabled}
            onChange={(e) => type(e.target.value)}
            onBlur={commit}
            onKeyDown={onKeyDown}
          />
          <span aria-hidden="true">{t('area.unit_m')}</span>
        </span>
      </span>
      {invalid && (
        <small id={hintId} className="error-text">
          {t('area.radius_invalid', { min: MIN_RADIUS, max: maxRadius })}
        </small>
      )}
    </div>
  )
}
