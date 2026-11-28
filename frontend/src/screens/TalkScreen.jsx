import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Captions,
  CaptionsOff,
  DoorOpen,
  Keyboard,
  Mic,
  MicOff,
  PhoneOff,
  ScanFace,
  SendHorizontal,
  Square,
  Stethoscope,
  Timer,
} from 'lucide-react'

const SpeechRecognition =
  typeof window !== 'undefined' && (window.SpeechRecognition || window.webkitSpeechRecognition)

const STATUS_TEXT = {
  connecting: 'Patient is coming in…',
  idle: 'Your turn',
  listening: 'Listening to you…',
  thinking: 'Patient is thinking…',
  speaking: 'Patient is speaking',
}

function formatTime(sec) {
  const s = Math.max(0, Math.ceil(sec))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function PatientOrb({ state }) {
  return (
    <div className={`orb-wrap ${state}`} aria-hidden="true">
      <span className="orb-ring r1" />
      <span className="orb-ring r2" />
      <span className="orb-ring r3" />
      <div className="orb" />
    </div>
  )
}

function SelfView({ onError }) {
  const videoRef = useRef(null)
  useEffect(() => {
    let stream
    navigator.mediaDevices
      ?.getUserMedia({ video: { width: 320, height: 240 }, audio: false })
      .then((s) => {
        stream = s
        if (videoRef.current) videoRef.current.srcObject = s
      })
      .catch(() => onError())
    return () => stream?.getTracks().forEach((t) => t.stop())
  }, [onError])
  return (
    <div className="selfview">
      <video ref={videoRef} autoPlay playsInline muted />
      <span className="selfview-tag">
        <ScanFace size={13} /> On this device
      </span>
    </div>
  )
}

function speak(text, { onStart, onEnd }) {
  const synth = window.speechSynthesis
  if (!synth) {
    onStart()
    setTimeout(onEnd, Math.min(6000, 600 + text.length * 45))
    return
  }
  synth.cancel()
  const u = new SpeechSynthesisUtterance(text)
  u.lang = 'en-US'
  u.rate = 1
  const voices = synth.getVoices().filter((v) => v.lang.startsWith('en'))
  const male = voices.find((v) => /daniel|alex|fred|male|david|guy|aaron/i.test(v.name))
  if (male || voices[0]) u.voice = male || voices[0]
  u.onstart = onStart
  u.onend = onEnd
  u.onerror = onEnd
  synth.speak(u)
}

export default function TalkScreen({ config, onEnd }) {
  const [session, setSession] = useState(null)
  const [state, setState] = useState('connecting')
  const [transcript, setTranscript] = useState([])
  const [interim, setInterim] = useState('')
  const [captionsOn, setCaptionsOn] = useState(true)
  const [typing, setTyping] = useState(!SpeechRecognition)
  const [draft, setDraft] = useState('')
  const [notes, setNotes] = useState('')
  const [tab, setTab] = useState('transcript')
  const [remaining, setRemaining] = useState(null)
  const [latency, setLatency] = useState(null)
  const [cameraOn, setCameraOn] = useState(config.camera)
  const [confirmEnd, setConfirmEnd] = useState(false)
  const [error, setError] = useState('')

  const cameraFailed = useCallback(() => setCameraOn(false), [])
  const recRef = useRef(null)
  const startedRef = useRef(false)
  const endedRef = useRef(false)
  const transcriptEndRef = useRef(null)

  // Create the session once.
  useEffect(() => {
    if (startedRef.current) return
    startedRef.current = true
    fetch('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    })
      .then((r) => {
        if (!r.ok) throw new Error()
        return r.json()
      })
      .then((s) => {
        setSession({ ...s, startedAt: Date.now() })
        setRemaining(s.duration_sec)
        setState('idle')
      })
      .catch(() => setError('Could not reach the patient. Is the backend running?'))
  }, [config])

  const finish = useCallback(async () => {
    if (endedRef.current) return
    endedRef.current = true
    recRef.current?.abort()
    window.speechSynthesis?.cancel()
    let result = {}
    if (session) {
      try {
        result = await fetch(`/api/sessions/${session.id}/end`, { method: 'POST' }).then((r) =>
          r.json(),
        )
      } catch {
        /* results screen still works with local data */
      }
    }
    onEnd({
      ...result,
      mode: config.mode,
      difficulty: config.difficulty,
      doorNote: session?.door_note,
      seconds: session ? Math.round((Date.now() - session.startedAt) / 1000) : 0,
      transcript,
      notes,
    })
  }, [session, config, transcript, notes, onEnd])

  // Exam countdown.
  useEffect(() => {
    if (!session?.duration_sec) return
    const id = setInterval(() => {
      const left = session.duration_sec - (Date.now() - session.startedAt) / 1000
      setRemaining(left)
      if (left <= 0) finish()
    }, 250)
    return () => clearInterval(id)
  }, [session, finish])

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [transcript, interim])

  // Keep the stop button from leaving speech running when leaving the screen.
  useEffect(() => () => window.speechSynthesis?.cancel(), [])

  const send = useCallback(
    async (text) => {
      const clean = text.trim()
      if (!clean || !session) return
      setInterim('')
      setTranscript((t) => [...t, { who: 'you', text: clean }])
      setState('thinking')
      const t0 = performance.now()
      try {
        const { reply } = await fetch(`/api/sessions/${session.id}/turn`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: clean }),
        }).then((r) => r.json())
        setLatency((performance.now() - t0) / 1000)
        setTranscript((t) => [...t, { who: 'patient', text: reply }])
        speak(reply, {
          onStart: () => setState('speaking'),
          onEnd: () => setState((s) => (s === 'speaking' ? 'idle' : s)),
        })
      } catch {
        setError('The patient did not answer. Try again.')
        setState('idle')
      }
    },
    [session],
  )

  const toggleMic = () => {
    if (!SpeechRecognition || !session) return
    if (state === 'listening') {
      recRef.current?.stop()
      return
    }
    // Interrupting the patient is allowed, like in a real conversation.
    window.speechSynthesis?.cancel()
    const rec = new SpeechRecognition()
    rec.lang = 'en-US'
    rec.interimResults = true
    rec.continuous = false
    let finalText = ''
    rec.onresult = (e) => {
      let live = ''
      for (const r of e.results) {
        if (r.isFinal) finalText = r[0].transcript
        else live += r[0].transcript
      }
      setInterim(finalText || live)
    }
    rec.onerror = (e) => {
      if (e.error === 'not-allowed') setError('Microphone blocked. Allow it, or type instead.')
    }
    rec.onend = () => {
      recRef.current = null
      if (finalText) send(finalText)
      else {
        setInterim('')
        setState('idle')
      }
    }
    recRef.current = rec
    setError('')
    setState('listening')
    rec.start()
  }

  // Space bar toggles the microphone when not typing.
  useEffect(() => {
    const onKey = (e) => {
      if (e.code !== 'Space' || e.target.closest('input, textarea, button')) return
      e.preventDefault()
      toggleMic()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const lastPatient = [...transcript].reverse().find((m) => m.who === 'patient')
  const lowTime = remaining !== null && remaining <= 180
  const busy = state === 'thinking' || state === 'connecting'

  return (
    <div className="talk">
      <header className="talk-top">
        <div className="talk-left">
          <span className="brand-mark small">
            <Stethoscope size={15} strokeWidth={2.2} />
          </span>
          <span className="talk-mode">
            Exam · <span className="cap">{config.difficulty}</span>
          </span>
        </div>

        <div className="door-note">
          <DoorOpen size={16} />
          <span>{session?.door_note ?? '…'}</span>
        </div>

        <div className="talk-right">
          {remaining !== null && (
            <span className={`timer ${lowTime ? 'low' : ''}`} aria-live="off">
              <Timer size={15} />
              {formatTime(remaining)}
            </span>
          )}
          <button
            className={`icon-btn ${captionsOn ? 'active' : ''}`}
            onClick={() => setCaptionsOn((c) => !c)}
            aria-label={captionsOn ? 'Hide captions' : 'Show captions'}
            title={captionsOn ? 'Hide captions' : 'Show captions'}
          >
            {captionsOn ? <Captions size={18} /> : <CaptionsOff size={18} />}
          </button>
          <button className="end-btn" onClick={() => setConfirmEnd(true)}>
            <PhoneOff size={16} /> End
          </button>
        </div>
      </header>

      <main className="talk-body">
        <section className="stage">
          <PatientOrb state={state} />
          <p className={`status ${state}`}>{STATUS_TEXT[state]}</p>

          <div className={`captions ${captionsOn ? '' : 'hidden'}`} aria-live="polite">
            {state === 'listening' || interim ? (
              <p className="caption you">{interim || <span className="dim">Speak now…</span>}</p>
            ) : lastPatient ? (
              <p className="caption patient">{lastPatient.text}</p>
            ) : state === 'idle' ? (
              <p className="caption hint">Greet your patient to begin.</p>
            ) : null}
          </div>

          {error && <p className="talk-error">{error}</p>}
        </section>

        <aside className="side">
          <div className="tabs" role="tablist">
            <button
              role="tab"
              aria-selected={tab === 'transcript'}
              className={tab === 'transcript' ? 'on' : ''}
              onClick={() => setTab('transcript')}
            >
              Transcript
            </button>
            <button
              role="tab"
              aria-selected={tab === 'notes'}
              className={tab === 'notes' ? 'on' : ''}
              onClick={() => setTab('notes')}
            >
              Notes
            </button>
          </div>
          {tab === 'transcript' ? (
            <div className="transcript">
              {transcript.length === 0 && (
                <p className="empty">The conversation will appear here.</p>
              )}
              {transcript.map((m, i) => (
                <div key={i} className={`bubble ${m.who}`}>
                  <span className="who">{m.who === 'you' ? 'You' : 'Patient'}</span>
                  {m.text}
                </div>
              ))}
              <div ref={transcriptEndRef} />
            </div>
          ) : (
            <textarea
              className="notes"
              placeholder="Jot down what you learn: onset, character, medication, family history…"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          )}
        </aside>
      </main>

      <footer className="talk-controls">
        <div className="controls-row">
          <button
            className={`icon-btn round ${typing ? 'active' : ''}`}
            onClick={() => setTyping((t) => !t)}
            aria-label="Type instead"
            title="Type instead"
          >
            <Keyboard size={20} />
          </button>

          <button
            className={`mic-btn ${state}`}
            onClick={toggleMic}
            disabled={!SpeechRecognition || busy}
            aria-label={state === 'listening' ? 'Stop and send' : 'Start talking'}
            title={
              SpeechRecognition
                ? 'Tap or press Space to talk'
                : 'Voice is not supported in this browser. Use Chrome, or type.'
            }
          >
            {!SpeechRecognition ? (
              <MicOff size={30} />
            ) : state === 'listening' ? (
              <Square size={26} fill="currentColor" />
            ) : (
              <Mic size={30} />
            )}
          </button>

          <span className={`icon-btn round static ${cameraOn ? 'active' : ''}`} title={cameraOn ? 'Expression reading on' : 'Expression reading off'}>
            <ScanFace size={20} />
          </span>
        </div>

        {typing && (
          <form
            className="type-row"
            onSubmit={(e) => {
              e.preventDefault()
              send(draft)
              setDraft('')
            }}
          >
            <input
              autoFocus
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Ask the patient something…"
              disabled={!session}
            />
            <button type="submit" disabled={!draft.trim() || busy} aria-label="Send">
              <SendHorizontal size={18} />
            </button>
          </form>
        )}

        <p className="controls-hint">
          {SpeechRecognition ? 'Tap the mic or press Space to talk' : 'Voice needs Chrome. Typing works everywhere.'}
          {latency !== null && <span className="latency">Reply in {latency.toFixed(1)} s</span>}
        </p>
      </footer>

      {cameraOn && <SelfView onError={cameraFailed} />}

      {confirmEnd && (
        <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && setConfirmEnd(false)}>
          <div className="modal small" role="alertdialog" aria-modal="true">
            <h2>End the exam?</h2>
            <p className="modal-sub">You'll see your results next. You can't continue this conversation.</p>
            <div className="modal-actions">
              <button className="ghost-btn" onClick={() => setConfirmEnd(false)}>
                Keep talking
              </button>
              <button className="danger-btn" onClick={finish}>
                End exam
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
