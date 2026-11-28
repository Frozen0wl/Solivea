import { useEffect, useMemo, useRef, useState } from 'react'
import { AvatarStage } from '../lib/avatarStage'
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
 * The patient on screen: still image, idle loop and live frames, with dissolves between them
 * (see lib/avatarStage.ts). A new emotion's face appears when the patient starts speaking it.
 * If the renderer is down, the still image / idle loop + voice still work.
 */
export function PatientAvatar({ client, faceUrl, idleUrl, speaking, video = true, size = 512 }: {
  client: PatientClient
  faceUrl: string | null
  idleUrl?: string | null
  speaking: boolean
  video?: boolean
  size?: number
}) {
  const box = useRef<HTMLDivElement>(null)
  const stage = useRef<AvatarStage | null>(null)
  useEffect(() => {
    const fade = Number(new URLSearchParams(location.search).get('fade') ?? 350)  // ?fade=0 to compare with hard cuts
    const s = new AvatarStage(client, { fadeMs: fade })
    box.current?.appendChild(s.el)
    stage.current = s
    return () => { s.destroy(); stage.current = null }
  }, [client])
  useEffect(() => stage.current?.setLiveVideo(video), [video])
  useEffect(() => stage.current?.setFace(faceUrl, idleUrl ?? null), [faceUrl, idleUrl])
  useEffect(() => stage.current?.setSpeaking(speaking), [speaking])
  return (
    <div className="avatar" ref={box} style={{ width: size, height: size }}>
      <span className={`dot ${speaking ? 'on' : ''}`} style={{ zIndex: 2 }} />
    </div>
  )
}
