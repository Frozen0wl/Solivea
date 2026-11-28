import { useEffect, useState } from 'react'
import Home from './screens/Home.jsx'
import TalkScreen from './screens/TalkScreen.jsx'
import SessionEnd from './screens/SessionEnd.jsx'
import ExamSetup from './components/ExamSetup.jsx'
import { SAMPLE_REPORT } from './lib/sampleReport.js'

export default function App() {
  const [view, setView] = useState(() =>
    // #report-demo shows the results screen with sample data (for design work without an exam).
    location.hash === '#report-demo' ? { name: 'end', summary: SAMPLE_REPORT } : { name: 'home' },
  )
  const [examSetupOpen, setExamSetupOpen] = useState(false)

  useEffect(() => {
    window.scrollTo(0, 0)
  }, [view.name])

  const openReport = async (id) => {
    try {
      const r = await fetch(`/api/reports/${id}`)
      if (!r.ok) throw new Error()
      setView({ name: 'end', summary: await r.json() })
    } catch {
      /* no stored report (e.g. old session): stay on home */
    }
  }

  const goHome = () => {
    if (location.hash) history.replaceState(null, '', location.pathname)
    setView({ name: 'home' })
  }

  if (view.name === 'talk') {
    return (
      <TalkScreen
        config={view.config}
        onEnd={(summary) => setView({ name: 'end', summary })}
      />
    )
  }

  if (view.name === 'end') {
    return (
      <SessionEnd
        summary={view.summary}
        onHome={goHome}
        onRetry={() => {
          goHome()
          setExamSetupOpen(true)
        }}
      />
    )
  }

  return (
    <>
      <Home onExam={() => setExamSetupOpen(true)} onOpenReport={openReport} />
      {examSetupOpen && (
        <ExamSetup
          onClose={() => setExamSetupOpen(false)}
          onStart={(config) => {
            setExamSetupOpen(false)
            setView({ name: 'talk', config: { mode: 'exam', ...config } })
          }}
        />
      )}
    </>
  )
}
