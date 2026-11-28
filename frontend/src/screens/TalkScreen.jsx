import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Captions,
  CaptionsOff,
  DoorOpen,
  Keyboard,
  Mic,
  PanelRightClose,
  PanelRightOpen,
  PhoneOff,
  RotateCcw,
  ScanFace,
  SendHorizontal,
  Stethoscope,
  Timer,
} from 'lucide-react'
import { StudentEmotion } from '@pipeline/studentEmotion'
import { PatientView, usePatientMedia } from '../components/Patient.jsx'
import Subtitles from '../components/Subtitles.jsx'
import ExamTools from '../components/ExamTools.jsx'
import { recordUtterance, releaseMic, transcribe, warmMic } from '../lib/recorder.js'
import { getDeviceId } from '../lib/device.js'

const PATIENT_AVATAR = 'markus'

const STATUS_TEXT = {
  connecting: 'Patient is coming in…',
  idle: 'Your turn',
  listening: 'Listening…',
  transcribing: 'Got it…',
  thinking: 'Patient is thinking…',
  speaking: 'Patient is speaking',
}

function formatTime(sec) {
  const s = Math.max(0, Math.ceil(sec))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** Webcam self-view. Expressions are read on this device (MediaPipe) and only a label is kept. */
const READING_TEXT = {
  calibrating: 'Learning your resting face…',
  no_face: 'No face found',
  calm: 'Calm',
  smiling: 'Smiling',
  sad: 'Sad',
  anxious: 'Worried',
  surprised: 'Surprised',
  frustrated: 'Irritated',
}

function SelfView({ onReading, onError }) {
  const videoRef = useRef(null)
  const seRef = useRef(null)
  const [reading, setReading] = useState(null)
  useEffect(() => {
    // Start on the next tick: React dev mode mounts effects twice, and two starts racing on the
    // same <video> abort each other's play() ("fetching process ... aborted").
    let cancelled = false
    let se = null
    const timer = setTimeout(() => {
      se = new StudentEmotion((r) => {
        if (cancelled) return
        setReading(r)
        onReading(r)
      })
      seRef.current = se
      se.start(videoRef.current)
        .then(() => cancelled && se.stop()) // unmounted while starting: release the camera
        .catch((e) => {
          if (cancelled || e?.name === 'AbortError') return
          onError(e)
        })
    }, 0)
    return () => {
      cancelled = true
      clearTimeout(timer)
      se?.stop()
      seRef.current = null
    }
  }, [onReading, onError])
  // Re-learn the resting face, e.g. after moving or a change in lighting.
  const recalibrate = () => {
    seRef.current?.recalibrate()
    setReading((r) => (r ? { ...r, state: 'calibrating' } : r))
  }
  const face = reading && !['calibrating', 'no_face'].includes(reading.state)
  return (
    <div className="selfview">
      <video ref={videoRef} autoPlay playsInline muted />
      <span className="selfview-tag">
        <ScanFace size={13} />
        {!reading
          ? 'Starting camera…'
          : READING_TEXT[reading.state] ?? reading.state}
        {face && (reading.eyeContact ? ' · eye contact' : ' · looking away')}
      </span>
      {reading && (
        <button
          className="selfview-recal"
          onClick={recalibrate}
          title="Recalibrate: look at the screen with a relaxed face for 3 seconds"
          aria-label="Recalibrate expression reading"
        >
          <RotateCcw size={13} />
        </button>
      )}
    </div>
  )
}

export default function TalkScreen({ config, onEnd }) {
  // Avatar on the media server (pipeline/assets/faces/<id>): the chosen case's, else Markus (Reckmann).
  // Known up front from the case list; the session response can correct it.
  const [avatarId, setAvatarId] = useState(config.avatar || PATIENT_AVATAR)
  const media = usePatientMedia(avatarId)
  const { say, stop: stopVoice, unlock } = media
  const [session, setSession] = useState(null)
  const [state, setState] = useState('connecting')
  const [transcript, setTranscript] = useState([])
  const [interim, setInterim] = useState('')
  const [level, setLevel] = useState(0)
  const [captionsOn, setCaptionsOn] = useState(true)
  const [typing, setTyping] = useState(false)
  const [draft, setDraft] = useState('')
  const [notes, setNotes] = useState('')
  const [tab, setTab] = useState('transcript')
  // bedside tools (backend /api/tools) and what was measured so far (Background tab, reading card)
  const [toolList, setToolList] = useState({ tools: [], abdomen_regions: [] })
  const [readings, setReadings] = useState([])
  const [readingCard, setReadingCard] = useState(null)
  // transcript/notes panel: open on wide screens, hidden on smaller ones so the patient gets the room
  const [sideOpen, setSideOpen] = useState(() => window.innerWidth >= 1200)
  const [remaining, setRemaining] = useState(null)
  const [timing, setTiming] = useState(null)
  const [cameraOn, setCameraOn] = useState(config.camera)
  const [confirmEnd, setConfirmEnd] = useState(false)
  const [ending, setEnding] = useState(false)
  const [error, setError] = useState('')

  const startedRef = useRef(false)
  const endedRef = useRef(false)
  const recRef = useRef(null)
  const studentRef = useRef(null)
  const transcriptEndRef = useRef(null)

  useEffect(() => {
    fetch('/api/tools')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => d && setToolList(d))
      .catch(() => {})
  }, [])

  // the reading card in the picture fades after a while
  useEffect(() => {
    if (!readingCard) return
    const t = setTimeout(() => setReadingCard(null), 8000)
    return () => clearTimeout(t)
  }, [readingCard])

  const cameraFailed = useCallback((e) => {
    setCameraOn(false)
    studentRef.current = null
    console.error('Expression reading failed:', e)
    const name = e?.name
    let msg
    if (name === 'NotAllowedError') msg = 'Camera blocked. Allow it in the browser (camera icon in the address bar), then click the face icon again.'
    else if (name === 'NotReadableError') msg = 'Camera is busy. Close other apps using it (Zoom, FaceTime, Photo Booth), then try again.'
    else if (name === 'NotFoundError') msg = 'No camera found.'
    else if (e instanceof Event) msg = 'Could not load the face model files (/mediapipe). Reload the page.'
    else msg = `Could not start expression reading: ${e?.message || name || e}`
    setError(msg)
  }, [])
  const onStudent = useCallback((r) => {
    studentRef.current = { state: r.state, eyeContact: r.eyeContact }
  }, [])

  // Create the session once.
  useEffect(() => {
    if (startedRef.current) return
    startedRef.current = true
    fetch('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...config, device: getDeviceId() }),
    })
      .then((r) => {
        if (!r.ok) throw new Error()
        return r.json()
      })
      .then((s) => {
        setSession({ ...s, startedAt: Date.now() })
        if (s.avatar && s.avatar !== avatarId) setAvatarId(s.avatar)
        setRemaining(s.duration_sec)
        setState('idle')
      })
      .catch(() => setError('Could not reach the patient. Is the backend running?'))
  }, [config])

  // Leaving without "End" (presentation going back, reload, tab closed): free the exam room now,
  // otherwise it stays taken until the backend's idle timeout (10 min) and rehearsals run out of rooms.
  const sessionIdRef = useRef(null)
  sessionIdRef.current = session?.id ?? null
  useEffect(() => {
    const abandon = () => {
      const id = sessionIdRef.current
      if (!id || endedRef.current) return
      endedRef.current = true
      navigator.sendBeacon?.(`/api/sessions/${id}/abandon`) ||
        fetch(`/api/sessions/${id}/abandon`, { method: 'POST', keepalive: true }).catch(() => {})
    }
    window.addEventListener('pagehide', abandon)
    return () => {
      window.removeEventListener('pagehide', abandon)
      recRef.current?.cancel()
      releaseMic()
      abandon()
    }
  }, [])

  const finish = useCallback(async () => {
    if (endedRef.current) return
    endedRef.current = true
    recRef.current?.cancel()
    stopVoice()
    setConfirmEnd(false)
    setEnding(true) // grading may need a few seconds to tag the last questions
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
    // result = the report from POST /end (see SessionEnd.jsx); local data fills gaps if it failed.
    onEnd({
      mode: config.mode,
      difficulty: config.difficulty,
      doorNote: session?.door_note,
      seconds: session ? Math.round((Date.now() - session.startedAt) / 1000) : 0,
      localTranscript: transcript,
      notes,
      ...(result && !result.detail ? result : {}),
    })
  }, [session, config, transcript, notes, onEnd, stopVoice])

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

  const send = useCallback(
    async (text, sttMs = null) => {
      const clean = text.trim()
      if (!clean || !session) return
      setInterim('')
      setTranscript((t) => [...t, { who: 'you', text: clean }])
      setState('thinking')
      const t0 = performance.now()
      try {
        const { reply, emotion, pose } = await fetch(`/api/sessions/${session.id}/turn`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: clean, student: studentRef.current }),
        }).then((r) => r.json())
        const replyMs = performance.now() - t0
        setTranscript((t) => [...t, { who: 'patient', text: reply }])
        say(reply, emotion, {
          pose,
          onStart: () => {
            setState('speaking')
            setTiming({ stt: sttMs, reply: replyMs, voice: performance.now() - t0 - replyMs })
          },
          onEnd: () => setState((s) => (s === 'speaking' ? 'idle' : s)),
        })
      } catch {
        setError('The patient did not answer. Try again.')
        setState('idle')
      }
    },
    [session, say],
  )

  // Examine with a bedside tool: the reading goes on screen (card, transcript, Background tab);
  // the patient only reacts to how it feels and never says the number.
  const examine = useCallback(
    async (tool, region) => {
      if (!session) return
      unlock()
      if (state === 'speaking') stopVoice()
      const t = toolList.tools.find((x) => x.id === tool)
      const r = toolList.abdomen_regions.find((x) => x.id === region)
      const pending = r ? `Pressing on the belly, ${r.label}` : t?.label || tool
      setError('')
      setTranscript((tr) => [...tr, { who: 'you', text: pending, tool: true }])
      setState('thinking')
      const t0 = performance.now()
      try {
        const res = await fetch(`/api/sessions/${session.id}/tool`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ tool, ...(region ? { region } : {}), student: studentRef.current }),
        })
        if (!res.ok) throw new Error()
        const d = await res.json()
        const replyMs = performance.now() - t0
        const label = d.label || pending
        setTranscript((tr) => {
          const copy = [...tr]
          const i = copy.length - 1
          if (copy[i]?.tool) copy[i] = { ...copy[i], text: label, reading: d.reading }
          return [...copy, { who: 'patient', text: d.reply }]
        })
        if (d.reading) {
          setReadings((rs) => [...rs, { label, reading: d.reading, tool, region, at: Date.now() }])
          setReadingCard({ label, reading: d.reading, key: Date.now() })
        }
        say(d.reply, d.emotion, {
          pose: d.pose,
          onStart: () => {
            setState('speaking')
            setTiming({ stt: null, reply: replyMs, voice: performance.now() - t0 - replyMs })
          },
          onEnd: () => setState((st) => (st === 'speaking' ? 'idle' : st)),
        })
      } catch {
        setError('That examination did not work. Try again.')
        setState('idle')
      }
    },
    [session, state, toolList, say, stopVoice, unlock],
  )
  const usedTools = new Set(readings.map((r) => (r.region ? `abdomen:${r.region}` : r.tool)))

  // Push-to-talk: hold Space (or the mic button) while you speak, release to send at once.
  const holdRef = useRef(false)

  const startTalk = async () => {
    if (!session || holdRef.current) return
    if (state === 'thinking' || state === 'transcribing') return
    holdRef.current = true
    unlock()
    // Interrupting the patient is allowed, like in a real conversation.
    if (state === 'speaking') stopVoice()
    setError('')
    setInterim('')
    setState('listening')
    try {
      const rec = await recordUtterance({
        autoStop: false,
        onLevel: setLevel,
        onDone: async (blob) => {
          recRef.current = null
          if (!blob) {
            setError("I didn't hear anything. Hold Space and speak.")
            setState('idle')
            return
          }
          setState('transcribing')
          try {
            const { text, ms } = await transcribe(blob)
            if (!text) {
              setError("Didn't catch that. Hold Space while you speak.")
              setState('idle')
              return
            }
            send(text, ms)
          } catch {
            setError('Speech recognition failed. Is the backend running?')
            setState('idle')
          }
        },
      })
      recRef.current = rec
      if (!holdRef.current) rec.stop() // released before the mic was ready
    } catch {
      holdRef.current = false
      setError('Microphone blocked. Allow it, or type instead.')
      setState('idle')
    }
  }

  const stopTalk = () => {
    if (!holdRef.current) return
    holdRef.current = false
    recRef.current?.stop()
  }

  // Open the mic once the session starts, so the first press doesn't lose your first word.
  useEffect(() => {
    if (session) warmMic().catch(() => {})
  }, [session])

  // Hold Space to talk (anywhere except text fields).
  useEffect(() => {
    const typingTarget = (e) => e.target?.closest?.('input, textarea')
    const down = (e) => {
      if (e.code !== 'Space' || typingTarget(e)) return
      e.preventDefault() // also stops Space from "clicking" a focused button
      if (!e.repeat) startTalk()
    }
    const up = (e) => {
      if (e.code !== 'Space' || typingTarget(e)) return
      e.preventDefault()
      stopTalk()
    }
    const blur = () => stopTalk() // window lost focus while holding
    window.addEventListener('keydown', down)
    window.addEventListener('keyup', up)
    window.addEventListener('blur', blur)
    return () => {
      window.removeEventListener('keydown', down)
      window.removeEventListener('keyup', up)
      window.removeEventListener('blur', blur)
    }
  })

  const lastPatient = [...transcript].reverse().find((m) => m.who === 'patient')
  const lastYou = [...transcript].reverse().find((m) => m.who === 'you')
  const lowTime = remaining !== null && remaining <= 180
  const busy = state === 'thinking' || state === 'connecting' || state === 'transcribing'

  // What the subtitle area shows: the patient's words while/after he speaks, your recognised
  // question while he thinks, otherwise nothing (status pill says whose turn it is).
  let subtitle = null
  if (state === 'transcribing') subtitle = <p className="subtitle you">…</p>
  else if (state === 'thinking' && lastYou)
    subtitle = <p className="subtitle you">{lastYou.tool ? `${lastYou.text}…` : `“${lastYou.text}”`}</p>
  else if ((state === 'speaking' || state === 'idle') && lastPatient)
    subtitle = <Subtitles text={lastPatient.text} speaking={state === 'speaking'} />
  else if (state === 'idle' && !lastPatient) subtitle = <p className="subtitle hint">Greet your patient to begin.</p>

  return (
    <div className="talk">
      <header className="talk-top">
        <div className="talk-left">
          <span className="brand-mark small">
            <Stethoscope size={15} strokeWidth={2.2} />
          </span>
          <span className="talk-mode">
            <span className="cap">{config.mode || 'exam'}</span> · <span className="cap">{config.difficulty}</span>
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
            className={`icon-btn ${sideOpen ? 'active' : ''}`}
            onClick={() => setSideOpen((o) => !o)}
            aria-label={sideOpen ? 'Hide transcript and notes' : 'Show transcript and notes'}
            title={sideOpen ? 'Hide transcript and notes' : 'Show transcript and notes'}
          >
            {sideOpen ? <PanelRightClose size={18} /> : <PanelRightOpen size={18} />}
          </button>
          <button
            className={`icon-btn ${captionsOn ? 'active' : ''}`}
            onClick={() => setCaptionsOn((c) => !c)}
            aria-label={captionsOn ? 'Hide captions' : 'Show captions'}
            title={captionsOn ? 'Hide captions' : 'Show captions'}
          >
            {captionsOn ? <Captions size={18} /> : <CaptionsOff size={18} />}
          </button>
        </div>
      </header>

      <main className={`talk-body ${sideOpen ? '' : 'no-side'}`}>
        <section className="stage">
          <div className="stage-fit">
            <div className={`call ${state}`}>
              <PatientView media={media} state={state} />
              <span className={`call-status ${state}`}>
                <i aria-hidden="true" />
                {STATUS_TEXT[state]}
              </span>
              {readingCard && (
                <div className="reading-card" key={readingCard.key} role="status">
                  <span>{readingCard.label}</span>
                  <strong>{readingCard.reading}</strong>
                </div>
              )}
              <div className={`subtitles ${captionsOn ? '' : 'off'}`} aria-live="polite">
                {subtitle}
              </div>
              {cameraOn && <SelfView onReading={onStudent} onError={cameraFailed} />}
              {error && <p className="call-error">{error}</p>}
            </div>
          </div>
        </section>

        <aside className="side" hidden={!sideOpen}>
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
            <button
              role="tab"
              aria-selected={tab === 'background'}
              className={tab === 'background' ? 'on' : ''}
              onClick={() => setTab('background')}
            >
              Background
            </button>
          </div>
          {tab === 'transcript' ? (
            <div className="transcript">
              {transcript.length === 0 && (
                <p className="empty">The conversation will appear here.</p>
              )}
              {transcript.map((m, i) =>
                m.tool ? (
                  <div key={i} className="exam-line">
                    <span className="who">Examination</span>
                    <strong>{m.text}</strong>
                    {m.reading && <span>{m.reading}</span>}
                  </div>
                ) : (
                  <div key={i} className={`bubble ${m.who}`}>
                    <span className="who">{m.who === 'you' ? 'You' : 'Patient'}</span>
                    {m.text}
                  </div>
                ),
              )}
              <div ref={transcriptEndRef} />
            </div>
          ) : tab === 'background' ? (
            <div className="background">
              <h4>Reception form</h4>
              {session?.sheet ? (
                <dl className="sheet">
                  {config.mode === 'practice' && config.title && (
                    <>
                      <dt>Case</dt>
                      <dd>{config.title}</dd>
                    </>
                  )}
                  <dt>Name</dt>
                  <dd>{session.sheet.name}</dd>
                  <dt>Born</dt>
                  <dd>
                    {session.sheet.date_of_birth}
                    {session.sheet.age != null && ` (${session.sheet.age})`}
                  </dd>
                  <dt>Sex</dt>
                  <dd className="cap">{session.sheet.sex}</dd>
                  <dt>Reason for visit</dt>
                  <dd>{session.sheet.reason_for_visit}</dd>
                </dl>
              ) : (
                <p className="empty">{session?.door_note || '…'}</p>
              )}
              <h4>Measured</h4>
              {readings.length === 0 ? (
                <p className="sub">Nothing yet. Use the stethoscope button to examine the patient.</p>
              ) : (
                <ul className="measured">
                  {readings.map((r, i) => (
                    <li key={i}>
                      <span>{r.label}</span>
                      <strong>{r.reading}</strong>
                    </li>
                  ))}
                </ul>
              )}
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
          <ExamTools
            tools={toolList.tools}
            regions={toolList.abdomen_regions}
            disabled={!session || state === 'thinking' || state === 'transcribing' || state === 'listening'}
            onUse={examine}
            used={usedTools}
          />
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
            style={{ '--level': level }}
            onPointerDown={(e) => {
              e.preventDefault()
              e.currentTarget.setPointerCapture?.(e.pointerId)
              startTalk()
            }}
            onPointerUp={stopTalk}
            onPointerCancel={stopTalk}
            onContextMenu={(e) => e.preventDefault()}
            disabled={busy}
            aria-label="Hold to talk"
            title="Hold Space (or this button) while you speak. Release to send."
          >
            <Mic size={30} />
          </button>

          <button
            className={`icon-btn round ${cameraOn ? 'active' : ''}`}
            onClick={() => {
              if (cameraOn) studentRef.current = null
              setError('')
              setCameraOn((c) => !c)
            }}
            aria-pressed={cameraOn}
            aria-label="Read my facial expressions"
            title={cameraOn ? 'Expression reading on (click to turn off)' : 'Expression reading off (click to turn on)'}
          >
            <ScanFace size={20} />
          </button>

          <button className="end-call" onClick={() => setConfirmEnd(true)} aria-label="End the exam" title="End the exam">
            <PhoneOff size={20} />
          </button>
        </div>

        <div className="controls-line">
          {typing ? (
            <form
              className="type-row"
              onSubmit={(e) => {
                e.preventDefault()
                unlock()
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
          ) : (
            <p className="controls-hint">
              Hold <kbd>Space</kbd> while you speak, release to send.
              {timing && (
                <span className="latency" title="Speech recognition · patient reply · voice start">
                  {timing.stt !== null && `hear ${(timing.stt / 1000).toFixed(1)}s · `}
                  reply {(timing.reply / 1000).toFixed(1)}s · voice {(timing.voice / 1000).toFixed(1)}s
                </span>
              )}
            </p>
          )}
        </div>
      </footer>

      {ending && (
        <div className="overlay" role="status" aria-live="polite">
          <div className="modal small writing">
            <span className="spinner" aria-hidden="true" />
            <h2>Writing your report…</h2>
            <p className="modal-sub">Checking which questions you asked. This takes a few seconds.</p>
          </div>
        </div>
      )}

      {confirmEnd && (
        <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && setConfirmEnd(false)}>
          <div className="modal small" role="alertdialog" aria-modal="true">
            <h2>End the {config.mode === 'practice' ? 'session' : 'exam'}?</h2>
            <p className="modal-sub">You'll see your results next. You can't continue this conversation.</p>
            <div className="modal-actions">
              <button className="ghost-btn" onClick={() => setConfirmEnd(false)}>
                Keep talking
              </button>
              <button className="danger-btn" onClick={finish}>
                End {config.mode === 'practice' ? 'session' : 'exam'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
