import { useEffect, useRef, useState } from 'react'
import { StudentEmotion, type StudentReading } from '../lib/studentEmotion'

/** Hook: webcam -> smoothed student state. `onChange` fires only when the debounced state or eye contact changes. */
export function useStudentEmotion(enabled: boolean, onChange?: (r: StudentReading) => void) {
  const video = useRef<HTMLVideoElement>(null)
  const se = useRef<StudentEmotion | null>(null)
  const [reading, setReading] = useState<StudentReading | null>(null)
  const [error, setError] = useState<string | null>(null)
  const last = useRef<string>('')
  const cb = useRef(onChange)
  cb.current = onChange

  useEffect(() => {
    if (!enabled || !video.current) return
    const s = new StudentEmotion((r) => {
      setReading(r)
      const key = `${r.state}|${r.eyeContact}`
      if (key !== last.current) {
        last.current = key
        cb.current?.(r)
      }
    })
    se.current = s
    s.start(video.current).catch((e) => setError(String(e)))
    return () => { s.stop(); se.current = null }
  }, [enabled])

  return { video, reading, error, recalibrate: () => se.current?.recalibrate() }
}

export function StudentEmotionPanel({ enabled, onChange }: { enabled: boolean; onChange?: (r: StudentReading) => void }) {
  const { video, reading, error, recalibrate } = useStudentEmotion(enabled, onChange)
  return (
    <div className="student">
      <video ref={video} playsInline muted />
      {error && <p className="err">{error}</p>}
      {reading && (
        <>
          <div className="state">
            <b>{reading.state}</b> · {reading.eyeContact ? 'eye contact' : 'looking away'} · {reading.fps} fps ·{' '}
            {reading.source === 'model' ? 'model' : 'fallback rules (media server unreachable)'}{' '}
            <button onClick={recalibrate} title="Sit naturally, look at the screen, then click">recalibrate</button>
          </div>
          <div className="bars">
            {Object.entries(reading.scores).map(([k, v]) => (
              <div key={k} className="bar">
                <span>
                  {k}
                  {reading.delta[k as keyof typeof reading.delta] !== undefined &&
                    ` ${reading.delta[k as keyof typeof reading.delta]! >= 0 ? '+' : ''}${reading.delta[k as keyof typeof reading.delta]!.toFixed(2)}`}
                </span>
                <i style={{ width: `${Math.round(v * 100)}%` }} />
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
