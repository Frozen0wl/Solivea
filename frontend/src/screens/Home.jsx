import { useEffect, useState } from 'react'
import { getDeviceId } from '../lib/device.js'
import {
  Activity,
  ArrowRight,
  ClipboardCheck,
  Clock,
  History as HistoryIcon,
  Lightbulb,
  Search,
  Shuffle,
  Stethoscope,
  Target,
  Timer,
  TrendingUp,
} from 'lucide-react'

function greeting() {
  const h = new Date().getHours()
  if (h < 12) return 'Good morning'
  if (h < 18) return 'Good afternoon'
  return 'Good evening'
}

function relativeDay(iso) {
  const d = new Date(iso)
  const today = new Date()
  const days = Math.round(
    (new Date(today.toDateString()) - new Date(d.toDateString())) / 86400000,
  )
  if (days === 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return `${days} days ago`
}

const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '')

function ModeCard({ variant, icon: Icon, title, text, chips, cta, onClick }) {
  return (
    <button className={`mode-card mode-${variant}`} type="button" onClick={onClick}>
      <div className="mode-icon">
        <Icon size={28} strokeWidth={1.8} />
      </div>
      <h2>{title}</h2>
      <p>{text}</p>
      <ul className="chips">
        {chips.map(({ icon: ChipIcon, label }) => (
          <li key={label}>
            <ChipIcon size={14} strokeWidth={2} />
            {label}
          </li>
        ))}
      </ul>
      <span className="mode-cta">
        {cta} <ArrowRight size={18} />
      </span>
    </button>
  )
}

function ScoreRing({ value }) {
  const tone = value >= 75 ? 'good' : value >= 60 ? 'ok' : 'low'
  return (
    <div className={`score-ring ${tone}`} style={{ '--p': value }}>
      <span>{value}</span>
    </div>
  )
}

function Sparkline({ values }) {
  if (!values?.length) return null
  const w = 280
  const h = 64
  const pad = 6
  const min = Math.min(...values) - 5
  const max = Math.max(...values) + 5
  const pts = values.map((v, i) => [
    pad + (i * (w - 2 * pad)) / Math.max(values.length - 1, 1),
    h - pad - ((v - min) / (max - min)) * (h - 2 * pad),
  ])
  const line = pts.map(([x, y], i) => `${i ? 'L' : 'M'}${x},${y}`).join(' ')
  const area = `${line} L${pts.at(-1)[0]},${h} L${pts[0][0]},${h} Z`
  return (
    <svg className="sparkline" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
      <defs>
        <linearGradient id="spark-fill" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor="var(--teal)" stopOpacity="0.25" />
          <stop offset="100%" stopColor="var(--teal)" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={area} fill="url(#spark-fill)" />
      <path d={line} fill="none" stroke="var(--teal)" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={pts.at(-1)[0]} cy={pts.at(-1)[1]} r="4" fill="var(--teal)" />
    </svg>
  )
}

function HistoryPanel({ sessions, onOpen }) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <HistoryIcon size={18} /> History
        </h3>
      </header>
      {sessions === null && <p className="empty">Loading…</p>}
      {sessions?.length === 0 && (
        <p className="empty">No sessions yet. Your first patient is waiting.</p>
      )}
      <ul className="history-list">
        {sessions?.map((s) => {
          const mins = s.duration_min ?? (s.duration_sec != null ? Math.floor(s.duration_sec / 60) : null)
          return (
            <li key={s.id}>
              <button className="history-row" type="button" onClick={() => onOpen(s.id)} title="Open the report">
                <span className={`mode-pill ${s.mode}`}>{cap(s.mode)}</span>
                <div className="history-main">
                  <strong>{s.title || s.door_note}</strong>
                  <span className="meta">
                    {[cap(s.difficulty), cap(s.emotion), mins != null && (mins < 1 ? '<1 min' : `${mins} min`)]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </div>
                <span className="history-date">{relativeDay(s.started_at)}</span>
                {s.score != null ? <ScoreRing value={s.score} /> : <span className="score-none">–</span>}
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function StatsPanel({ stats }) {
  const tiles = stats
    ? [
        { icon: Activity, label: 'Sessions', value: stats.sessions },
        { icon: Clock, label: 'Minutes talked', value: stats.minutes },
        { icon: Target, label: 'Average score', value: stats.avg_score ?? '–' },
        { icon: Search, label: 'Hidden fact found', value: stats.hidden_fact_rate != null ? `${stats.hidden_fact_rate}%` : '–' },
      ]
    : []
  return (
    <section className="panel">
      <header className="panel-head">
        <h3>
          <TrendingUp size={18} /> Statistics
        </h3>
      </header>
      {!stats && <p className="empty">Loading…</p>}
      {stats && !stats.sessions && (
        <p className="empty">Statistics appear after your first exam.</p>
      )}
      {stats?.sessions > 0 && (
        <>
          <div className="stat-grid">
            {tiles.map(({ icon: Icon, label, value }) => (
              <div key={label} className="stat-tile">
                <Icon size={16} className="stat-icon" />
                <span className="stat-value">{value}</span>
                <span className="stat-label">{label}</span>
              </div>
            ))}
          </div>
          {stats.score_trend?.length > 1 && (
            <div className="trend">
              <span className="sub">Score over your last {stats.score_trend.length} sessions</span>
              <Sparkline values={stats.score_trend} />
            </div>
          )}
          {stats.safety_trend?.length > 1 && (
            <div className="trend">
              <span className="sub">Dangerous causes ruled out, per exam</span>
              <Sparkline values={stats.safety_trend} />
            </div>
          )}
          {stats.most_missed?.length > 0 && <div className="missed">
            <span className="sub">Most often missed</span>
            <ul className="chips muted">
              {stats.most_missed.map((m) => (
                <li key={m}>{m}</li>
              ))}
            </ul>
          </div>}
        </>
      )}
    </section>
  )
}

export default function Home({ onPractice, onExam, onOpenReport }) {
  const [sessions, setSessions] = useState(null)
  const [stats, setStats] = useState(null)

  useEffect(() => {
    const device = encodeURIComponent(getDeviceId())
    fetch(`/api/history?device=${device}&limit=5`)
      .then((r) => r.json())
      .then(setSessions)
      .catch(() => setSessions([]))
    fetch(`/api/stats?device=${device}`)
      .then((r) => r.json())
      .then(setStats)
      .catch(() => setStats(null))
  }, [])

  return (
    <div className="page">
      <nav className="topbar">
        <div className="brand">
          <span className="brand-mark">
            <Stethoscope size={18} strokeWidth={2.2} />
          </span>
          Solivea
        </div>
        <div className="avatar" title="Student">
          MY
        </div>
      </nav>

      <header className="hero">
        <h1>{greeting()}.</h1>
        <p>Who would you like to see today?</p>
      </header>

      <div className="modes">
        <ModeCard
          variant="practice"
          icon={Stethoscope}
          title="Practice"
          text="Pick a case, a difficulty and the patient's mood. Take your time, hints help you along."
          chips={[
            { icon: Lightbulb, label: 'Hints on' },
            { icon: Clock, label: 'No time limit' },
          ]}
          cta="Start practice"
          onClick={onPractice}
        />
        <ModeCard
          variant="exam"
          icon={ClipboardCheck}
          title="Exam"
          text="An unknown patient behind the door. Only a short note, no hints, just like the real exam."
          chips={[
            { icon: Timer, label: '18 minutes' },
            { icon: Shuffle, label: 'Random patient' },
          ]}
          cta="Start exam"
          onClick={onExam}
        />
      </div>

      <div className="panels">
        <HistoryPanel sessions={sessions} onOpen={onOpenReport} />
        <StatsPanel stats={stats} />
      </div>
    </div>
  )
}
