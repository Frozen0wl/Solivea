import { useState } from 'react'
import Home from './screens/Home.jsx'
import TalkScreen from './screens/TalkScreen.jsx'
import SessionEnd from './screens/SessionEnd.jsx'
import ExamSetup from './components/ExamSetup.jsx'

export default function App() {
  const [view, setView] = useState({ name: 'home' })
  const [examSetupOpen, setExamSetupOpen] = useState(false)

  if (view.name === 'talk') {
    return (
      <TalkScreen
        config={view.config}
        onEnd={(summary) => setView({ name: 'end', summary })}
      />
    )
  }

  if (view.name === 'end') {
    return <SessionEnd summary={view.summary} onHome={() => setView({ name: 'home' })} />
  }

  return (
    <>
      <Home onExam={() => setExamSetupOpen(true)} />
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
