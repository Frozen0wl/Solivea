import { useEffect, useState } from 'react'
import { ArrowRight, ClipboardCheck, ScanFace, ShieldCheck, Timer, X } from 'lucide-react'

const LEVELS = [
  {
    id: 'easy',
    label: 'Easy',
    text: 'Talkative patient. Tells you a lot without being asked.',
    bars: 1,
  },
  {
    id: 'medium',
    label: 'Medium',
    text: 'Answers what you ask. Some details you have to dig for.',
    bars: 2,
  },
  {
    id: 'hard',
    label: 'Hard',
    text: 'Short, vague answers. The key fact is well hidden.',
    bars: 3,
  },
]

export default function ExamSetup({ onClose, onStart }) {
  const [difficulty, setDifficulty] = useState('medium')
  const [camera, setCamera] = useState(false)

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="exam-setup-title">
        <button className="icon-btn modal-close" onClick={onClose} aria-label="Close">
          <X size={20} />
        </button>

        <div className="modal-head">
          <span className="modal-icon exam">
            <ClipboardCheck size={24} strokeWidth={1.8} />
          </span>
          <div>
            <h2 id="exam-setup-title">Exam</h2>
            <p className="modal-sub">
              <Timer size={14} /> 18 minutes · unknown patient · no hints
            </p>
          </div>
        </div>

        <fieldset className="field">
          <legend>Difficulty</legend>
          <div className="level-grid" role="radiogroup">
            {LEVELS.map((l) => (
              <button
                key={l.id}
                type="button"
                role="radio"
                aria-checked={difficulty === l.id}
                className={`level ${difficulty === l.id ? 'selected' : ''}`}
                onClick={() => setDifficulty(l.id)}
              >
                <span className="level-top">
                  <strong>{l.label}</strong>
                  <span className="bars" aria-hidden="true">
                    {[1, 2, 3].map((b) => (
                      <i key={b} className={b <= l.bars ? 'on' : ''} />
                    ))}
                  </span>
                </span>
                <span className="level-text">{l.text}</span>
              </button>
            ))}
          </div>
        </fieldset>

        <div className={`toggle-row ${camera ? 'on' : ''}`}>
          <span className="toggle-icon">
            <ScanFace size={22} strokeWidth={1.8} />
          </span>
          <div className="toggle-copy">
            <strong>Read my facial expressions</strong>
            <span>The patient reacts to your nonverbal communication, like a real one would.</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={camera}
            aria-label="Read my facial expressions"
            className="switch"
            onClick={() => setCamera((c) => !c)}
          >
            <span />
          </button>
        </div>
        {camera && (
          <p className="consent">
            <ShieldCheck size={15} />
            Your camera is analysed on this device only. Nothing is recorded or uploaded.
          </p>
        )}

        <button className="start-btn" type="button" onClick={() => onStart({ difficulty, camera })}>
          Start exam <ArrowRight size={18} />
        </button>
      </div>
    </div>
  )
}
