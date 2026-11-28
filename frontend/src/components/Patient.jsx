/**
 * The patient on screen: Mark's face from the media pipeline (pipeline/), one expression per emotion,
 * an idle loop between turns, and lip-synced video while speaking when the GPU renderer is up.
 * Voice: the media server (Voxtral) when it works, otherwise the browser's own speech.
 * If the media server is not running at all, the patient falls back to the orb.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { PatientClient } from '@pipeline/patientClient'

function browserSpeak(text, onStart, onEnd) {
  const synth = window.speechSynthesis
  if (!synth) {
    onStart()
    setTimeout(onEnd, Math.min(6000, 600 + text.length * 45))
    return
  }
  synth.cancel()
  const u = new SpeechSynthesisUtterance(text)
  u.lang = 'en-US'
  const voices = synth.getVoices().filter((v) => v.lang.startsWith('en'))
  const male = voices.find((v) => /daniel|alex|fred|male|david|guy|aaron/i.test(v.name))
  if (male || voices[0]) u.voice = male || voices[0]
  u.onstart = onStart
  u.onend = onEnd
  u.onerror = onEnd
  synth.speak(u)
}

export function usePatientMedia(patientId = 'mark') {
  const client = useMemo(() => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    return new PatientClient(`${proto}://${location.host}/ws/patient?patient=${patientId}`)
  }, [patientId])
  const [info, setInfo] = useState(null)
  const [connected, setConnected] = useState(false)
  const [video, setVideo] = useState(false)
  const [emotion, setEmotion] = useState(null)
  const [speaking, setSpeaking] = useState(false)
  const voiceOk = useRef(true)
  const turn = useRef(null) // { text, onStart, onEnd, started }

  useEffect(() => {
    fetch('/media/patients')
      .then((r) => (r.ok ? r.json() : []))
      .then((ps) => {
        const me = ps.find((p) => p.id === patientId)
        if (me) {
          setInfo(me)
          setEmotion((e) => e ?? me.default_emotion)
        }
      })
      .catch(() => {})

    const fallback = () => {
      const t = turn.current
      if (!t || t.fellBack) return
      t.fellBack = true
      browserSpeak(t.text, t.onStart, t.onEnd)
    }
    client
      .on('status', (s) => {
        setConnected(s.connected)
        setVideo(s.video)
      })
      .on('speaking', (on) => {
        setSpeaking(on)
        const t = turn.current
        if (!t || t.fellBack) return
        if (on) t.onStart()
        else t.onEnd()
      })
      .on('error', () => {
        // Voice service unavailable (e.g. no API key): use browser speech from now on.
        voiceOk.current = false
        fallback()
      })
    client.connect()
    return () => client.close()
  }, [client, patientId])

  /** Call inside a click/keypress handler once, so audio may play. */
  const unlock = useCallback(() => {
    client.unlockAudio().catch(() => {})
  }, [client])

  const say = useCallback(
    (text, emo, { onStart, onEnd, pose }) => {
      if (emo) setEmotion(emo)
      const t = {
        text,
        onStart: () => {
          setSpeaking(true)
          onStart()
        },
        onEnd: () => {
          setSpeaking(false)
          onEnd()
        },
      }
      turn.current = t
      if (connected && voiceOk.current) {
        // pose: head/eye gesture preset (nod, look_down, ...) held or played while speaking.
        client.speak([{ text, emotion: emo || undefined }], pose ? { pose } : {})
      } else {
        t.fellBack = true
        browserSpeak(text, t.onStart, t.onEnd)
      }
    },
    [client, connected],
  )

  const stop = useCallback(() => {
    turn.current = null
    client.interrupt()
    window.speechSynthesis?.cancel()
    setSpeaking(false)
  }, [client])

  const faceUrl = info && emotion ? info.emotions[emotion] ?? info.emotions[info.default_emotion] : null
  const idleUrl = info && emotion ? info.idle?.[emotion] ?? null : null

  return { client, info, connected, video, emotion, speaking, faceUrl, idleUrl, say, stop, unlock }
}

function Orb({ state }) {
  return (
    <div className={`orb-wrap ${state}`} aria-hidden="true">
      <span className="orb-ring r1" />
      <span className="orb-ring r2" />
      <span className="orb-ring r3" />
      <div className="orb" />
    </div>
  )
}

export function PatientView({ media, state }) {
  const canvas = useRef(null)
  const [broken, setBroken] = useState(false)
  useEffect(() => media.client.attachCanvas(canvas.current), [media.client, media.info])

  if (!media.faceUrl || broken) return <Orb state={state} />

  return (
    <div className={`pt-avatar ${state}`}>
      <span className="patient-ring r1" />
      <span className="patient-ring r2" />
      <div className="patient-frame">
        <img key={media.faceUrl} src={media.faceUrl} alt="Patient" onError={() => setBroken(true)} />
        {media.idleUrl && !media.speaking && (
          <video key={media.idleUrl} src={media.idleUrl} autoPlay loop muted playsInline />
        )}
        <canvas ref={canvas} style={{ opacity: media.speaking && media.video ? 1 : 0 }} />
      </div>
    </div>
  )
}
