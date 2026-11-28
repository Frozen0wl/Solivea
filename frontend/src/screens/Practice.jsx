/**
 * Practice: pick a patient (built-in cases plus the ones this device created), a difficulty, and start.
 * Also the entry to the case creator.
 */
import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, BadgeCheck, Plus, Sparkles, Stethoscope, Trash2, UserRound } from 'lucide-react'
import { deleteCase, listCases } from '../lib/cases.js'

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

export default function Practice({ onBack, onStart, onCreate }) {
  const [cases, setCases] = useState(null)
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
  }, [])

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
        {cases?.map((c) => (
          <CaseCard key={c.id} c={c} onStart={onStart} onDelete={remove} />
        ))}
      </div>
    </div>
  )
}
