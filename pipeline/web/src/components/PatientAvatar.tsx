import { useEffect, useMemo, useRef, useState } from 'react'
import { PatientClient, mediaToken, type TurnMetrics } from '../lib/patientClient'

export type PatientInfo = {
  id: string
  name: string
  default_emotion: string
  emotions: Record<string, string>
  idle: Record<string, string | null>
}

/** Hook: one PatientClient per patient id. Reconnects on its own. */
export function usePatient(patientId: string, base = '') {
  const client = useMemo(() => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const host = base ? new URL(base).host : location.host
    const tok = mediaToken()
    return new PatientClient(
      `${proto}://${host}/ws/patient?patient=${encodeURIComponent(patientId)}${tok ? `&token=${encodeURIComponent(tok)}` : ''}`,
    )
  }, [patientId, base])
  const [status, setStatus] = useState({ connected: false, video: false })
  const [speaking, setSpeaking] = useState(false)
  const [emotion, setEmotion] = useState<string | null>(null)
  const [faceUrl, setFaceUrl] = useState<string | null>(null)
  const [idleUrl, setIdleUrl] = useState<string | null>(null)
  const [lastMetrics, setLastMetrics] = useState<TurnMetrics | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    client
      .on('status', setStatus)
      .on('speaking', setSpeaking)
      .on('turnStart', (t) => { setEmotion(t.emotion); setFaceUrl(base + t.faceUrl); setIdleUrl(t.idleUrl ? base + t.idleUrl : null) })
      .on('turnEnd', (t) => { if (!t.interrupted) setLastMetrics({ ...t.metrics }) })
      .on('error', setError)
    client.connect()
    return () => client.close()
  }, [client, base])

  return { client, status, speaking, emotion, faceUrl, idleUrl, lastMetrics, error, setFaceUrl, setIdleUrl }
}

/**
 * Layers, bottom to top: still emotion image, pre-baked idle loop (blinks, small head motion),
 * live Ditto frames while speaking. If the renderer is down, still image/idle loop + voice still work.
 */
export function PatientAvatar({ client, faceUrl, idleUrl, speaking, size = 512 }: {
  client: PatientClient
  faceUrl: string | null
  idleUrl?: string | null
  speaking: boolean
  size?: number
}) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => client.attachCanvas(canvas.current), [client])
  return (
    <div className="avatar" style={{ width: size, height: size }}>
      {faceUrl && <img src={faceUrl} alt="patient" />}
      {idleUrl && <video key={idleUrl} src={idleUrl} autoPlay loop muted playsInline />}
      <canvas ref={canvas} style={{ opacity: speaking ? 1 : 0 }} />
      <span className={`dot ${speaking ? 'on' : ''}`} />
    </div>
  )
}
