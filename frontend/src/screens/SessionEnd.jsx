import { CheckCircle2, Clock, Home, MessageCircleQuestion, Search, XCircle } from 'lucide-react'

// Placeholder until the real results screen is designed.
export default function SessionEnd({ summary, onHome }) {
  const mins = Math.floor(summary.seconds / 60)
  const secs = String(summary.seconds % 60).padStart(2, '0')
  const found = summary.hidden_fact_found
  return (
    <div className="page end-page">
      <div className="panel end-card">
        <h1>Exam finished</h1>
        <p className="modal-sub">{summary.doorNote}</p>
        <div className="stat-grid three">
          <div className="stat-tile">
            <Clock size={16} className="stat-icon" />
            <span className="stat-value">
              {mins}:{secs}
            </span>
            <span className="stat-label">Time taken</span>
          </div>
          <div className="stat-tile">
            <MessageCircleQuestion size={16} className="stat-icon" />
            <span className="stat-value">{summary.questions ?? summary.transcript.length / 2}</span>
            <span className="stat-label">Questions asked</span>
          </div>
          <div className="stat-tile">
            <Search size={16} className="stat-icon" />
            <span className={`stat-value ${found ? 'good' : 'low'}`}>
              {found ? <CheckCircle2 size={24} /> : <XCircle size={24} />}
            </span>
            <span className="stat-label">Hidden fact {found ? 'found' : 'missed'}</span>
          </div>
        </div>
        <p className="empty">Detailed feedback is coming in the results screen.</p>
        <button className="start-btn" onClick={onHome}>
          <Home size={18} /> Back to home
        </button>
      </div>
    </div>
  )
}
