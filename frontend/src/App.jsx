import { useEffect, useState } from 'react'
import Home from './screens/Home.jsx'
import TalkScreen from './screens/TalkScreen.jsx'
import SessionEnd from './screens/SessionEnd.jsx'
import ExamSetup from './components/ExamSetup.jsx'
import Practice from './screens/Practice.jsx'
import CaseCreator from './screens/CaseCreator.jsx'
import { SAMPLE_REPORT } from './lib/sampleReport.js'

const EMBEDDED = new URLSearchParams(location.search).has('embed')

export default function App() {
  const [view, setView] = useState(() =>
    // #report-demo shows the results screen with sample data (for design work without an exam).
    location.hash === '#report-demo' ? { name: 'end', summary: SAMPLE_REPORT } : { name: 'home' },
  )
  const [examSetupOpen, setExamSetupOpen] = useState(false)

  useEffect(() => {
    window.scrollTo(0, 0)
  }, [view.name])

  // Dev only: #creator-demo opens the creator's review step with Markus's real case as the draft.
  useEffect(() => {
    if (!import.meta.env.DEV || location.hash !== '#creator-demo') return
    import('../../backend/cases/reckmann.json').then((m) => setView({ name: 'creator', demoDraft: m.default }))
  }, [])

  // Embed mode (?embed=1): the presentation (presentation/intro.html) shows the live app in an iframe.
  // It sends {type: 'solivea:start', difficulty, camera} to open the talk screen and
  // {type: 'solivea:reset'} to go back home; Esc here tells it to take over again.
  useEffect(() => {
    if (!EMBEDDED) return
    const toParent = (msg) => window.parent.postMessage(msg, location.origin)
    const onMessage = (e) => {
      if (e.origin !== location.origin || e.source !== window.parent) return
      if (e.data?.type === 'solivea:start') {
        setExamSetupOpen(false)
        setView({
          name: 'talk',
          config: { mode: 'exam', difficulty: e.data.difficulty || 'medium', camera: !!e.data.camera },
          key: Date.now(),
        })
      } else if (e.data?.type === 'solivea:reset') {
        setExamSetupOpen(false)
        setView({ name: 'home' })
      }
    }
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      toParent({ type: 'solivea:back' })
    }
    window.addEventListener('message', onMessage)
    window.addEventListener('keydown', onKey, true) // capture: before modals use Esc
    toParent({ type: 'solivea:ready' })
    return () => {
      window.removeEventListener('message', onMessage)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [])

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
        key={view.key}
        config={view.config}
        onEnd={(summary) => setView({ name: 'end', summary })}
      />
    )
  }

  const startPractice = (c, difficulty) =>
    setView({
      name: 'talk',
      config: { mode: 'practice', difficulty, camera: false, case_id: c.id, avatar: c.avatar || undefined, title: c.title },
      key: Date.now(),
    })

  if (view.name === 'practice') {
    return <Practice onBack={goHome} onStart={startPractice} onCreate={() => setView({ name: 'creator' })} />
  }

  if (view.name === 'creator') {
    return <CaseCreator onBack={() => setView({ name: 'practice' })} onPlay={startPractice} demoDraft={view.demoDraft} />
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
      <Home onExam={() => setExamSetupOpen(true)} onPractice={() => setView({ name: 'practice' })} onOpenReport={openReport} />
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
