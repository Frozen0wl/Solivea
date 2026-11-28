import { useEffect, useRef, useState } from 'react'
import { StudentEmotion, type StudentReading } from '../lib/studentEmotion'

/** Hook: webcam -> smoothed student state. `onChange` fires only when the debounced state changes. */
export function useStudentEmotion(enabled: boolean, onChange?: (r: StudentReading) => void) {
  const video = useRef<HTMLVideoElement>(null)
  const [reading, setReading] = useState<StudentReading | null>(null)
  const [error, setError] = useState<string | null>(null)
  const last = useRef<string>('')
  const cb = useRef(onChange)
  cb.current = onChange

  useEffect(() => {
    if (!enabled || !video.current) return
    const se = new StudentEmotion((r) => {
      setReading(r)
      const key = `${r.state}|${r.eyeContact}`
      if (key !== last.current) {
        last.current = key
        cb.current?.(r)
      }
    })
    se.start(video.current).catch((e) => setError(String(e)))
    return () => se.stop()
  }, [enabled])

  return { video, reading, error }
}

export function StudentEmotionPanel({ enabled, onChange }: { enabled: boolean; onChange?: (r: StudentReading) => void }) {
  const { video, reading, error } = useStudentEmotion(enabled, onChange)
  return (
    <div className="student">
      <video ref={video} playsInline muted />
      {error && <p className="err">{error}</p>}
      {reading && (
        <>
          <div className="state">
            <b>{reading.state}</b> · {reading.eyeContact ? 'eye contact' : 'looking away'} · {reading.fps} fps
          </div>
          <div className="bars">
            {Object.entries(reading.scores).map(([k, v]) => (
              <div key={k} className="bar">
                <span>{k}</span>
                <i style={{ width: `${Math.round(v * 100)}%` }} />
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
