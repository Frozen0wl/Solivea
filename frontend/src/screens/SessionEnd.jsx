/**
 * Exam results. Shape of `report`: see the contract in backend/reports.py (POST /api/sessions/{id}/end,
 * GET /api/reports/{id}). Every block is optional, so an older/partial report still renders.
 */
import { useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  CheckCircle2,
  Circle,
  CircleDashed,
  Clock,
  Eye,
  HeartPulse,
  Lightbulb,
  OctagonAlert,
  MessageCircleQuestion,
  MessagesSquare,
  RotateCcw,
  Search,
  ShieldCheck,
  Stethoscope,
  XCircle,
} from 'lucide-react'

const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '')

function fmtDuration(sec) {
  if (sec == null) return '–'
  const s = Math.round(sec)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

const tone = (v) => (v >= 75 ? 'good' : v >= 50 ? 'ok' : 'low')

function BigScore({ value }) {
  return (
    <div className={`big-score ${tone(value)}`} style={{ '--p': value }}>
      <div>
        <span className="big-score-value">{value}</span>
        <span className="big-score-max">/ 100</span>
      </div>
    </div>
  )
}

function PartBars({ parts }) {
  const entries = Object.entries(parts)
  const formula = entries.map(([, p]) => `${p.score} × ${p.weight}`).join(' + ')
  return (
    <div className="parts">
      {entries.map(([key, p]) => (
        <div key={key} className="part">
          <div className="part-head">
            <span>{p.label}</span>
            <span className="part-score">
              {p.score}
              <small> · {Math.round(p.weight * 100)}%</small>
            </span>
          </div>
          <div className="bar">
            <i className={tone(p.score)} style={{ width: `${p.score}%` }} />
          </div>
        </div>
      ))}
      <p className="formula" title="How the total is calculated">
        Total = {formula}
      </p>
    </div>
  )
}

const STATUS = {
  asked: { icon: CheckCircle2, label: 'Asked' },
  partial: { icon: CircleDashed, label: 'Partly' },
  missed: { icon: XCircle, label: 'Missed' },
}

function Checklist({ items, onJump }) {
  const [onlyMissed, setOnlyMissed] = useState(false)
  const groups = useMemo(() => {
    const out = []
    for (const it of items) {
      if (onlyMissed && it.status === 'asked') continue
      let g = out.find((x) => x.name === it.group)
      if (!g) out.push((g = { name: it.group, items: [] }))
      g.items.push(it)
    }
    return out
  }, [items, onlyMissed])
  const counts = items.reduce((c, it) => ({ ...c, [it.status]: (c[it.status] || 0) + 1 }), {})

  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <Stethoscope size={18} /> History checklist
        </h3>
        <label className="filter">
          <input type="checkbox" checked={onlyMissed} onChange={(e) => setOnlyMissed(e.target.checked)} />
          Only gaps
        </label>
      </header>
      <p className="checklist-summary">
        <span className="good">{counts.asked || 0} asked</span> ·{' '}
        <span className="ok">{counts.partial || 0} partly</span> ·{' '}
        <span className="low">{counts.missed || 0} missed</span>
      </p>
      {groups.map((g) => (
        <div key={g.name} className="check-group">
          <h4>{g.name}</h4>
          <ul>
            {g.items.map((it) => {
              const St = STATUS[it.status] ?? STATUS.missed
              return (
                <li key={it.id} className={`check ${it.status}`}>
                  <St.icon size={17} className="check-icon" aria-label={St.label} />
                  <div className="check-main">
                    <span className="check-label">
                      {it.label}
                      {it.hidden && <span className="tag hidden">hidden fact</span>}
                      {it.part === 'safety' && <span className="tag safety">red flag</span>}
                    </span>
                    {it.status !== 'asked' && it.tip && <span className="item-tip">{it.tip}</span>}
                    {it.evidence?.quote && (
                      <button className="evidence" onClick={() => onJump(it.evidence.turn)}>
                        “{it.evidence.quote}” <span>· turn {it.evidence.turn}</span>
                      </button>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </div>
      ))}
    </section>
  )
}

function Communication({ items }) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <MessagesSquare size={18} /> Communication
        </h3>
      </header>
      <ul className="comm-list">
        {items.map((c) => (
          <li key={c.id} className={c.ok ? 'ok' : 'no'}>
            {c.ok ? <CheckCircle2 size={16} /> : <Circle size={16} />}
            <span>{c.label}</span>
            {c.detail && <small>{c.detail}</small>}
            {!c.ok && c.tip && <small className="item-tip">{c.tip}</small>}
          </li>
        ))}
      </ul>
    </section>
  )
}

// Rough valence for the mood curve: up = better.
const MOOD_LEVEL = { relieved: 4, neutral: 3, embarrassed: 2, anxious: 2, frustrated: 1, sad: 1, pain: 0 }

function MoodCurve({ mood }) {
  if (!mood?.length) return null
  const w = 320
  const h = 90
  const pad = 12
  const pts = mood.map((m, i) => [
    pad + (i * (w - 2 * pad)) / Math.max(mood.length - 1, 1),
    h - pad - ((MOOD_LEVEL[m.emotion] ?? 2) / 4) * (h - 2 * pad),
  ])
  const line = pts.map(([x, y], i) => `${i ? 'L' : 'M'}${x},${y}`).join(' ')
  const first = mood[0]?.emotion
  const last = mood.at(-1)?.emotion
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <HeartPulse size={18} /> How the patient felt
        </h3>
      </header>
      <svg className="mood" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img"
        aria-label={`Patient mood from ${first} to ${last}`}>
        <line x1={pad} x2={w - pad} y1={h / 2} y2={h / 2} className="mood-mid" />
        <path d={line} className="mood-line" />
        {pts.map(([x, y], i) => (
          <circle key={i} cx={x} cy={y} r="4" className={`mood-dot ${mood[i].emotion}`}>
            <title>{`Turn ${mood[i].turn}: ${mood[i].emotion}`}</title>
          </circle>
        ))}
      </svg>
      <p className="sub mood-caption">
        Started <b>{first}</b>, ended <b>{last}</b>. Up means calmer.
      </p>
    </section>
  )
}

const FACE_LABEL = { calm: 'Calm', smiling: 'Smiling', sad: 'Sad', anxious: 'Worried', surprised: 'Surprised', frustrated: 'Irritated' }

function Nonverbal({ data }) {
  if (!data?.readings) return null
  const total = Object.values(data.states || {}).reduce((a, b) => a + b, 0) || 1
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <Eye size={18} /> Your nonverbal communication
        </h3>
      </header>
      <div className="eye-contact">
        <span className="stat-value">{data.eye_contact_pct}%</span>
        <span className="stat-label">of your questions with eye contact</span>
      </div>
      <div className="face-bars">
        {Object.entries(data.states || {})
          .sort((a, b) => b[1] - a[1])
          .map(([k, v]) => (
            <div key={k} className="face-bar">
              <span>{FACE_LABEL[k] ?? cap(k)}</span>
              <div className="bar">
                <i style={{ width: `${(v / total) * 100}%` }} />
              </div>
              <small>{v}</small>
            </div>
          ))}
      </div>
      <p className="sub">Read on your device from the camera. Not part of the score.</p>
    </section>
  )
}

function Transcript({ turns, highlight, refs }) {
  if (!turns?.length) return null
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <MessageCircleQuestion size={18} /> Conversation
        </h3>
      </header>
      <ol className="report-transcript">
        {turns.map((t) => (
          <li key={t.turn} ref={(el) => (refs.current[t.turn] = el)} className={highlight === t.turn ? 'hl' : ''}>
            <span className="turn-no">{t.turn}</span>
            <div>
              <p className="you">{t.you}</p>
              <p className="patient">
                {t.patient}
                {t.emotion && <span className="tag">{t.emotion}</span>}
              </p>
            </div>
          </li>
        ))}
      </ol>
    </section>
  )
}

const ISSUE_TYPE = {
  disrespect: 'Disrespectful',
  harmful_claim: 'Frightening or unfounded claim',
  patient_left: 'The patient walked out',
}

function ProfessionalismFail({ data, onJump }) {
  return (
    <section className="prof-fail" role="alert">
      <div className="prof-head">
        <OctagonAlert size={22} />
        <div>
          <h2>Failed: unprofessional conduct</h2>
          <p>{data.detail || `${data.label || 'Professional conduct'} was not met, so the score is capped at ${data.cap}.`}</p>
        </div>
      </div>
      {data.issues?.length > 0 && (
        <ul>
          {data.issues.map((it, i) => (
            <li key={i}>
              <span className="prof-type">{it.label || ISSUE_TYPE[it.type] || it.type}</span>
              {it.quote && (
                <button className="evidence" onClick={() => onJump(it.turn)}>
                  “{it.quote}” <span>· turn {it.turn}</span>
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export default function SessionEnd({ summary, onHome, onRetry }) {
  const r = summary ?? {}
  const turnRefs = useRef({})
  const [highlight, setHighlight] = useState(null)

  // Older backend or failed /end: fall back to what the talk screen collected.
  const turns =
    r.transcript ??
    (r.localTranscript || [])
      .reduce((acc, m) => {
        if (m.who === 'you') acc.push({ turn: acc.length + 1, you: m.text, patient: '' })
        else if (acc.length) acc[acc.length - 1].patient = m.text
        return acc
      }, [])
  const duration = r.duration_sec ?? r.seconds
  const safetyItems = (r.checklist || []).filter((it) => it.part === 'safety')
  const redFlags = { total: safetyItems.length, asked: safetyItems.filter((it) => it.status === 'asked').length }
  const questions = r.questions ?? turns.length

  const jump = (turn) => {
    setHighlight(turn)
    turnRefs.current[turn]?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  return (
    <div className="page report">
      <nav className="report-nav">
        <button className="ghost-btn" onClick={onHome}>
          <ArrowLeft size={16} /> Home
        </button>
        {onRetry && (
          <button className="ghost-btn" onClick={onRetry}>
            <RotateCcw size={16} /> New exam
          </button>
        )}
      </nav>

      <header className="report-head">
        <div>
          <p className="eyebrow">
            {cap(r.mode || 'exam')} results · {cap(r.difficulty)}
          </p>
          <h1>{r.door_note || r.doorNote || 'Your patient'}</h1>
          {r.diagnosis && (
            <p className="diagnosis">
              <Stethoscope size={16} /> The case: <b>{r.diagnosis}</b>
            </p>
          )}
        </div>
      </header>

      {r.professionalism && r.professionalism.ok === false && (
        <ProfessionalismFail data={r.professionalism} onJump={jump} />
      )}

      <div className="report-top">
        <section className="panel score-panel">
          {r.score != null ? (
            <>
              <div className="score-col">
                <BigScore value={r.score} />
                {r.score_uncapped != null && r.score < r.score_uncapped && (
                  <p className="capped" title="Unprofessional conduct caps the score">
                    {r.score_uncapped} → capped at {r.score}
                  </p>
                )}
              </div>
              {r.parts && <PartBars parts={r.parts} />}
            </>
          ) : (
            <p className="empty">The detailed score isn't available for this session.</p>
          )}
        </section>

        <section className="panel facts-panel">
          <div className="fact">
            <Clock size={16} />
            <span className="stat-value">{fmtDuration(duration)}</span>
            <span className="stat-label">Time</span>
          </div>
          <div className="fact">
            <MessageCircleQuestion size={16} />
            <span className="stat-value">{questions}</span>
            <span className="stat-label">Questions</span>
          </div>
          <div className={`fact ${r.hidden_fact_found ? 'good' : 'low'}`}>
            <Search size={16} />
            <span className="stat-value">{r.hidden_fact_found ? 'Found' : 'Missed'}</span>
            <span className="stat-label">Hidden fact</span>
          </div>
          {redFlags.total > 0 && (
            <div className={`fact ${tone((redFlags.asked / redFlags.total) * 100)}`}>
              <ShieldCheck size={16} />
              <span className="stat-value">
                {redFlags.asked} of {redFlags.total}
              </span>
              <span className="stat-label">Red-flag checks asked</span>
            </div>
          )}
        </section>
      </div>

      {r.graded_turns != null && r.graded_turns < questions && (
        <p className="graded-note">
          {questions - r.graded_turns} of your last questions were still being checked when the report was written,
          so they may be missing from the checklist.
        </p>
      )}

      {r.tips?.length > 0 && (
        <section className="panel tips">
          <header className="panel-head">
            <h3>
              <Lightbulb size={18} /> Next time
            </h3>
          </header>
          <ul>
            {r.tips.map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
        </section>
      )}

      <div className="report-grid">
        <div className="col">
          {r.checklist?.length > 0 && <Checklist items={r.checklist} onJump={jump} />}
        </div>
        <div className="col">
          {r.communication?.length > 0 && <Communication items={r.communication} />}
          {r.examinations?.length > 0 && (
            <section className="panel">
              <header className="panel-head">
                <h3>
                  <Stethoscope size={18} /> Examinations
                </h3>
              </header>
              <ul className="measured">
                {r.examinations.map((x, i) => (
                  <li key={i}>
                    <span>
                      {x.label} · turn {x.turn}
                    </span>
                    <strong>{x.reading}</strong>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <MoodCurve mood={r.mood} />
          <Nonverbal data={r.nonverbal} />
          {r.notes && (
            <section className="panel">
              <header className="panel-head">
                <h3>Your notes</h3>
              </header>
              <p className="notes-view">{r.notes}</p>
            </section>
          )}
        </div>
      </div>

      <Transcript turns={turns} highlight={highlight} refs={turnRefs} />
    </div>
  )
}
