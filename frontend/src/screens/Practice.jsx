/**
 * Practice: pick a patient (built-in cases plus the ones this device created), a difficulty, and start.
 * Also the entry to the case creator.
 */
import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, BadgeCheck, Clock3, Plus, Sparkles, Stethoscope, Trash2, UserRound, X } from 'lucide-react'
import { deleteCase, listCases, listPlanned } from '../lib/cases.js'

const LEVELS = ['easy', 'medium', 'hard']
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '')

function Face({ avatar }) {
  const [ok, setOk] = useState(true)
  if (!avatar || !ok)
    return (
      <div className="case-face empty">
        <UserRound size={34} />
      </div>
    )
  return <img className="case-face" src={`/faces/${avatar}/neutral.png`} alt="" onError={() => setOk(false)} />
}

function CaseCard({ c, onStart, onDelete }) {
  const [level, setLevel] = useState('medium')
  return (
    <article className="case-card">
      <Face avatar={c.avatar} />
      <div className="case-body">
        <div className="case-tags">
          {c.builtin ? <span className="tag builtin">Built-in</span> : <span className="tag mine">Yours</span>}
          {c.selftest_ok && (
            <span className="tag tested">
              <BadgeCheck size={12} /> Tested
            </span>
          )}
        </div>
        <h3>{c.title}</h3>
        <p className="case-door">{c.door_note}</p>
        {c.diagnosis && <p className="case-dx">{c.diagnosis}</p>}
        <div className="case-actions">
          <div className="seg" role="radiogroup" aria-label="Difficulty">
            {LEVELS.map((l) => (
              <button key={l} role="radio" aria-checked={level === l} className={level === l ? 'on' : ''} onClick={() => setLevel(l)}>
                {cap(l)}
              </button>
            ))}
          </div>
          <button className="primary-btn" onClick={() => onStart(c, level)}>
            Start <ArrowRight size={16} />
          </button>
          {!c.builtin && (
            <button className="icon-btn" onClick={() => onDelete(c)} aria-label={`Delete ${c.title}`} title="Delete this case">
              <Trash2 size={17} />
            </button>
          )}
        </div>
      </div>
    </article>
  )
}

// Built-in cases in a fixed order (the demo case first); the rest follow alphabetically.
const BUILTIN_ORDER = ['reckmann', 'marquardt']
const order = (c) => (c.builtin ? (BUILTIN_ORDER.indexOf(c.id) + 1 || 50) : 100)

function PlannedCard({ p, onOpen }) {
  // portraits: frontend/public/portraits/<case id>.jpg (320 px, made from Avatars/<id>.png)
  const [ok, setOk] = useState(true)
  return (
    <button className="case-card planned" onClick={() => onOpen(p)}>
      {ok ? (
        <img className="case-face" src={`/portraits/${p.id}.jpg`} alt="" loading="lazy" onError={() => setOk(false)} />
      ) : (
        <div className="case-face empty">
          <UserRound size={30} />
        </div>
      )}
      <div className="case-body">
        <div className="case-tags">
          <span className="tag soon">
            <Clock3 size={12} /> Coming soon
          </span>
        </div>
        <h3>{p.title}</h3>
        <p className="case-door">
          {p.name}, {p.age}
        </p>
        <p className="case-dx">{p.door_note}</p>
      </div>
    </button>
  )
}

function NotBuilt({ p, alt, onTryAlt, onClose }) {
  useEffect(() => {
    const k = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal small" role="dialog" aria-modal="true" aria-labelledby="nb-title">
        <button className="icon-btn modal-close" onClick={onClose} aria-label="Close">
          <X size={18} />
        </button>
        <h2 id="nb-title">This scenario isn't fully built yet</h2>
        <p className="modal-sub nb-sub">
          {p.name}, {p.age}: “{p.title}” is planned. Until it's ready, you can practise with a case that is.
        </p>
        <div className="modal-actions">
          <button className="ghost-btn" onClick={onClose}>
            Close
          </button>
          {alt && (
            <button className="primary-btn" onClick={() => onTryAlt(alt)}>
              Try {alt.title} <ArrowRight size={16} />
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export default function Practice({ onBack, onStart, onCreate }) {
  const [cases, setCases] = useState(null)
  const [planned, setPlanned] = useState({ cases: [], ready_alternative: null })
  const [notBuilt, setNotBuilt] = useState(null)
  const [error, setError] = useState('')

  const load = () =>
    listCases()
      .then(setCases)
      .catch(() => {
        // backend without the cases API yet: Markus is always there
        setCases([{ id: 'reckmann', title: 'Burning chest pain after a late meal', door_note: 'Man, 47, chest pain since yesterday evening', builtin: true, avatar: 'markus' }])
      })

  useEffect(() => {
    load()
    listPlanned()
      .then(setPlanned)
      .catch(() => {})
  }, [])

  const sorted = cases ? [...cases].sort((a, b) => order(a) - order(b)) : null
  const alt = cases?.find((c) => c.id === planned.ready_alternative) || null

  const remove = async (c) => {
    if (!window.confirm(`Delete “${c.title}”? This can't be undone.`)) return
    try {
      await deleteCase(c.id)
      load()
    } catch (e) {
      setError(`Could not delete: ${e.message}`)
    }
  }

  return (
    <div className="page practice">
      <nav className="report-nav">
        <button className="ghost-btn" onClick={onBack}>
          <ArrowLeft size={16} /> Home
        </button>
      </nav>

      <header className="report-head">
        <p className="eyebrow practice-eyebrow">
          <Stethoscope size={14} /> Practice
        </p>
        <h1>Choose your patient</h1>
        <p className="modal-sub">No time limit. Pick a difficulty: the facts stay the same, harder patients make you dig.</p>
      </header>

      {error && <p className="talk-error">{error}</p>}

      <div className="case-grid">
        <button className="case-card create" onClick={onCreate}>
          <span className="create-icon">
            <Plus size={26} />
          </span>
          <h3>Create a case</h3>
          <p>
            Describe a patient in a few lines. <Sparkles size={13} /> Claude writes the full case, you check it, add a
            photo, and practise with them.
          </p>
        </button>
        {cases === null && <p className="empty">Loading patients…</p>}
        {sorted?.map((c) => (
          <CaseCard key={c.id} c={c} onStart={onStart} onDelete={remove} />
        ))}
      </div>

      {planned.cases.length > 0 && (
        <>
          <h2 className="planned-head">
            Coming soon <span>{planned.cases.length} more cases from the exam material</span>
          </h2>
          <div className="case-grid planned-grid">
            {planned.cases.map((p) => (
              <PlannedCard key={p.id} p={p} onOpen={setNotBuilt} />
            ))}
          </div>
        </>
      )}

      {notBuilt && (
        <NotBuilt
          p={notBuilt}
          alt={alt}
          onClose={() => setNotBuilt(null)}
          onTryAlt={(c) => {
            setNotBuilt(null)
            onStart(c, 'medium')
          }}
        />
      )}
    </div>
  )
}
