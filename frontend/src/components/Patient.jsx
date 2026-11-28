/**
 * The patient on screen: Mark's face from the media pipeline (pipeline/), one expression per emotion,
 * an idle loop between turns, and lip-synced video while speaking when the GPU renderer is up.
 * Voice: the media server (Voxtral) when it works, otherwise the browser's own speech.
 * If the media server is not running at all, the patient falls back to the orb.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AvatarStage } from '@pipeline/avatarStage'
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

/** Background for the sides of the call: the photo's wall colour at its left and right edges. */
function useWallColour(url) {
  const [bg, setBg] = useState(null)
  useEffect(() => {
    if (!url) return
    let alive = true
    const img = new Image()
    img.onload = () => {
      try {
        const n = 32
        const c = document.createElement('canvas')
        c.width = c.height = n
        const g = c.getContext('2d', { willReadFrequently: true })
        g.drawImage(img, 0, 0, n, n)
        const avg = (x0, x1, y0, y1) => {
          const d = g.getImageData(x0, y0, x1 - x0, y1 - y0).data
          const sum = [0, 0, 0]
          for (let i = 0; i < d.length; i += 4) for (let k = 0; k < 3; k++) sum[k] += d[i + k]
          const px = d.length / 4
          return `rgb(${sum.map((v) => Math.round(v / px)).join(',')})`
        }
        // upper corners are wall; lower corners are a little darker towards the floor
        const lt = avg(0, 3, 0, 12), rt = avg(n - 3, n, 0, 12)
        const lb = avg(0, 3, 14, 22), rb = avg(n - 3, n, 14, 22)
        if (alive)
          setBg(
            `linear-gradient(180deg, transparent, rgba(0,0,0,0.04)), ` +
              `linear-gradient(90deg, ${lt}, ${lt} 18%, transparent 50%, ${rt} 82%, ${rt}), ` +
              `linear-gradient(90deg, ${lb}, ${rb})`,
          )
      } catch {
        /* cross-origin or decode issue: keep the default background */
      }
    }
    img.src = url
    return () => {
      alive = false
    }
  }, [url])
  return bg
}

export function PatientView({ media, state }) {
  // Still image, idle loop and live frames in one stage with dissolves between them, so a change of
  // expression blends instead of cutting; the new emotion's face appears when the patient starts
  // speaking it (pipeline/web/src/lib/avatarStage.ts).
  const frame = useRef(null)
  const stage = useRef(null)
  const [broken, setBroken] = useState(false)
  const show = Boolean(media.faceUrl) && !broken
  const wall = useWallColour(media.faceUrl)
  const latest = useRef(media)
  latest.current = media

  useEffect(() => {
    if (!show || !frame.current) return
    const s = new AvatarStage(media.client)
    s.el.querySelector('img')?.addEventListener('error', () => setBroken(true))
    frame.current.appendChild(s.el)
    stage.current = s
    // a stage built later (patient connection re-created, e.g. reconnect) must get the current face
    // now: the effects below only run when these values change, so it would otherwise stay blank
    s.setLiveVideo(Boolean(latest.current.video))
    s.setFace(latest.current.faceUrl, latest.current.idleUrl, true)
    return () => {
      s.destroy()
      stage.current = null
    }
  }, [media.client, show])
  useEffect(() => stage.current?.setLiveVideo(Boolean(media.video)), [media.video, show])
  useEffect(() => stage.current?.setFace(media.faceUrl, media.idleUrl), [media.faceUrl, media.idleUrl, show])
  useEffect(() => stage.current?.setSpeaking(Boolean(media.speaking)), [media.speaking, show])

  if (!show) {
    return (
      <div className="pt-call orb-only">
        <Orb state={state} />
      </div>
    )
  }

  // 16:9 call view. The avatar is square (Ditto renders square frames): it is centred, slightly
  // zoomed (a little less shirt, the head is never cut), and its left/right edges are feathered into a
  // gradient sampled from the photo's own wall, so the room seems to continue to both sides.
  return (
    <div className={`pt-call ${state}`} style={wall ? { background: wall } : undefined}>
      <div className="patient-frame" ref={frame} />
    </div>
  )
}
