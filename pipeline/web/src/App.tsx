/**
 * Demo / test harness for the media layer. The real app replaces the text box with the
 * patient LLM: it calls client.speak([{ text, emotion }]) and reads student emotion events.
 */
import { useEffect, useState } from 'react'
import { PatientAvatar, usePatient, type PatientInfo } from './components/PatientAvatar'
import { StudentEmotionPanel } from './components/StudentEmotionPanel'
import type { StudentReading } from './lib/studentEmotion'
import { mediaToken, type Pose, type Voice } from './lib/patientClient'
import { AddPatient } from './components/AddPatient'
import { VoicePicker } from './components/VoicePicker'

const GESTURES: Pose[] = ['nod', 'shake', 'look_away_left', 'look_away_right', 'look_down', 'look_up',
  'avoid_eye_contact', 'tilt_left', 'tilt_right']
const SPEAK_POSES = ['', 'look_down', 'look_away_left', 'avoid_eye_contact', 'tilt_left', 'lean_in']

const SAMPLES: [string, string][] = [
  ['anxious', "Honestly, it's probably nothing. It's this burning in my chest, since last night."],
  ['embarrassed', "I had a pizza and two coffees, that's all. Maybe three."],
  ['sad', "My brother had a heart attack last year. We're twins, you know."],
  ['pain', 'There, right there. It burns when I lie down.'],
  ['frustrated', "Look, I've been taking those antacids for a week and nothing helps."],
  ['relieved', "Okay. Okay, that's good to hear. Thank you, doctor."],
]

export default function App() {
  const [patients, setPatients] = useState<PatientInfo[]>([])
  const [pid, setPid] = useState('mark')
  const p = usePatient(pid)
  const [text, setText] = useState(SAMPLES[0][1])
  const [emotion, setEmotion] = useState(SAMPLES[0][0])
  const [cam, setCam] = useState(false)
  const [log, setLog] = useState<string[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [speakPose, setSpeakPose] = useState('')
  const [reload, setReload] = useState(0)

  useEffect(() => {
    fetch(`/media/patients?token=${encodeURIComponent(mediaToken())}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status === 401 ? 'media token missing or wrong (add ?token=…)' : `patients: HTTP ${r.status}`))))
      .then((ps: PatientInfo[]) => {
        if (!Array.isArray(ps)) throw new Error('unexpected /media/patients response')
        setPatients(ps)
        const me = ps.find((x) => x.id === pid)
        if (me) { p.setFaceUrl(me.emotions[me.default_emotion]); p.setIdleUrl(me.idle?.[me.default_emotion] ?? null) }
      })
      .catch((e: Error) => setLoadError(e.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid, reload])

  const info = patients.find((x) => x.id === pid)
  const say = async (t = text, e = emotion) => {
    await p.client.unlockAudio()
    p.client.speak([{ text: t, emotion: e }], speakPose ? { pose: speakPose as Pose } : {})
  }
  const gesture = async (g: Pose) => {
    await p.client.unlockAudio()
    p.client.gesture(g, { seconds: 2.2, emotion })
  }
  const onStudent = (r: StudentReading) =>
    setLog((l) => [`${new Date().toLocaleTimeString()} student: ${r.state}, ${r.eyeContact ? 'eye contact' : 'looking away'}`, ...l].slice(0, 12))

  return (
    <main>
      <header>
        <h1>Patient avatar pipeline</h1>
        <span className={p.status.connected ? 'ok' : 'bad'}>server {p.status.connected ? 'connected' : 'offline'}</span>
        <span className={p.status.video ? 'ok' : 'warn'}>renderer {p.status.video ? 'live' : 'down (voice + still image)'}</span>
        <select value={pid} onChange={(e) => setPid(e.target.value)}>
          {patients.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
        </select>
      </header>

      <section className="grid">
        <div>
          <PatientAvatar client={p.client} faceUrl={p.faceUrl} idleUrl={p.idleUrl} speaking={p.speaking} video={p.status.video} />
          <div className="metrics">
            {p.emotion && <span>emotion <b>{p.emotion}</b></span>}
            {p.lastMetrics && (
              <span>
                voice {p.lastMetrics.playout_ms} ms · TTS {p.lastMetrics.tts_first_audio_ms} ms · video{' '}
                {p.lastMetrics.first_frame_ms ?? '–'} ms{p.lastMetrics.audio_only_start ? ' (audio led)' : ''}
              </span>
            )}
            {p.error && <span className="err">{p.error}</span>}
            {loadError && <span className="err">{loadError}</span>}
          </div>
        </div>

        <div className="controls">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} />
          <div className="row">
            <select value={emotion} onChange={(e) => setEmotion(e.target.value)}>
              {Object.keys(info?.emotions ?? { neutral: '' }).map((k) => <option key={k}>{k}</option>)}
            </select>
            <select value={speakPose} onChange={(e) => setSpeakPose(e.target.value)} title="head pose while speaking">
              {SPEAK_POSES.map((k) => <option key={k} value={k}>{k || 'pose: natural'}</option>)}
            </select>
            <button onClick={() => say()}>Speak</button>
            <button onClick={() => p.client.interrupt()} disabled={!p.speaking}>Interrupt</button>
          </div>
          <div className="samples">
            {SAMPLES.map(([e, t]) => (
              <button key={e} onClick={() => { setText(t); setEmotion(e); say(t, e) }}>{e}</button>
            ))}
          </div>
          <VoicePicker client={p.client} patientId={pid} current={(info as PatientInfo & { voice?: Voice } | undefined)?.voice}
            previewText={text} previewEmotion={emotion} onSaved={() => setReload((n) => n + 1)} />
          <div className="samples">
            {GESTURES.map((g) => <button key={String(g)} className="ghost" onClick={() => gesture(g)}>{String(g).replaceAll('_', ' ')}</button>)}
          </div>
          <AddPatient onAdded={(id) => { setReload((n) => n + 1); setPid(id) }} />
          <label><input type="checkbox" checked={cam} onChange={(e) => setCam(e.target.checked)} /> student webcam emotion</label>
          <StudentEmotionPanel enabled={cam} onChange={onStudent} />
          <ul className="log">{log.map((l, i) => <li key={i}>{l}</li>)}</ul>
        </div>
      </section>
    </main>
  )
}
