/**
 * Bedside tools for the talk screen: a button in the control bar opens a tray above it (so the
 * layout never moves). "Press on the belly" switches the tray to a belly diagram with six regions.
 * The diagram is drawn as seen from the doctor: the patient's right is on the left of the screen.
 */
import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowLeft, Droplet, Gauge, Hand, HeartPulse, Stethoscope, Wind, X } from 'lucide-react'

const ICONS = {
  blood_pressure: Gauge,
  pulse: Activity,
  oximeter: Droplet,
  heart: HeartPulse,
  lungs: Wind,
  abdomen: Hand,
}

// grid cells (viewer's perspective): patient's right = screen left
const BELLY_LAYOUT = [
  ['upper_right', 'upper_middle', 'upper_left'],
  [null, 'around_navel', null],
  ['lower_right', null, 'lower_left'],
]

const SHORT = {
  upper_right: 'Upper right',
  upper_middle: 'Upper middle',
  upper_left: 'Upper left',
  around_navel: 'Navel',
  lower_right: 'Lower right',
  lower_left: 'Lower left',
}

export default function ExamTools({ tools, regions, disabled, onUse, used }) {
  const [open, setOpen] = useState(false)
  const [belly, setBelly] = useState(false)
  const box = useRef(null)

  // close on outside click / Esc
  useEffect(() => {
    if (!open) return
    const onDown = (e) => box.current && !box.current.contains(e.target) && setOpen(false)
    const onKey = (e) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('pointerdown', onDown)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('pointerdown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  if (!tools?.length) return null
  const regionIds = new Set(regions.map((r) => r.id))
  const use = (tool, region) => {
    setOpen(false)
    setBelly(false)
    onUse(tool, region)
  }

  return (
    <div className="exam-tools" ref={box}>
      <button
        className={`icon-btn round ${open ? 'active' : ''}`}
        onClick={() => {
          setOpen((o) => !o)
          setBelly(false)
        }}
        disabled={disabled}
        aria-expanded={open}
        aria-label="Examine the patient"
        title="Examine: blood pressure, pulse, stethoscope, belly"
      >
        <Stethoscope size={20} />
      </button>

      {open && (
        <div className="tool-tray" role="dialog" aria-label={belly ? 'Where to press' : 'Examine'}>
          {!belly ? (
            <>
              <div className="tray-head">
                <strong>Examine</strong>
                <button className="icon-btn" onClick={() => setOpen(false)} aria-label="Close">
                  <X size={16} />
                </button>
              </div>
              <div className="tool-grid">
                {tools.map((t) => {
                  const Icon = ICONS[t.id] || Stethoscope
                  return (
                    <button
                      key={t.id}
                      className={used?.has(t.id) ? 'used' : ''}
                      onClick={() => (t.id === 'abdomen' ? setBelly(true) : use(t.id))}
                    >
                      <Icon size={20} />
                      <span>{t.label}</span>
                    </button>
                  )
                })}
              </div>
            </>
          ) : (
            <>
              <div className="tray-head">
                <button className="ghost-btn small" onClick={() => setBelly(false)}>
                  <ArrowLeft size={14} /> Tools
                </button>
                <strong>Where do you press?</strong>
                <span />
              </div>
              <div className="belly">
                <div className="belly-grid">
                  {BELLY_LAYOUT.flat().map((id, i) =>
                    id && regionIds.has(id) ? (
                      <button
                        key={id}
                        className={`zone ${used?.has(`abdomen:${id}`) ? 'used' : ''}`}
                        onClick={() => use('abdomen', id)}
                        title={regions.find((r) => r.id === id)?.label}
                      >
                        {SHORT[id] || id}
                      </button>
                    ) : (
                      <span key={i} />
                    ),
                  )}
                </div>
                <p className="belly-side">
                  <span>Patient's right</span>
                  <span>Patient's left</span>
                </p>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
