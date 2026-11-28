/**
 * Film-style subtitles for the patient: the reply is split into short chunks (sentences, long ones at
 * commas) that follow along while he speaks, at roughly his speaking rate. The box has a fixed size,
 * so a long reply never pushes the layout around; the full text is in the transcript.
 */
import { useEffect, useMemo, useState } from 'react'

const MAX_CHUNK = 90 // characters, about two lines
const CHARS_PER_SEC = 14 // ElevenLabs eleven_v3 reads ~2.6 words/s

function chunk(text) {
  const sentences = text.match(/[^.!?…]+[.!?…]+["')\]]*|[^.!?…]+$/g)?.map((s) => s.trim()).filter(Boolean) ?? [text]
  const out = []
  for (const s of sentences) {
    if (s.length <= MAX_CHUNK) {
      out.push(s)
      continue
    }
    // long sentence: break at commas/dashes, then pack pieces back up to MAX_CHUNK
    let cur = ''
    for (const part of s.split(/(?<=[,;:–—])\s+/)) {
      if (cur && (cur + ' ' + part).length > MAX_CHUNK) {
        out.push(cur)
        cur = part
      } else cur = cur ? `${cur} ${part}` : part
    }
    if (cur) out.push(cur)
  }
  return out
}

const LINGER_MS = 3000 // after he stops, the last line stays a moment, then fades

export default function Subtitles({ text, speaking }) {
  const chunks = useMemo(() => (text ? chunk(text) : []), [text])
  const [i, setI] = useState(0)
  const [gone, setGone] = useState(false)

  // new reply: start from the first chunk
  useEffect(() => {
    setI(0)
    setGone(false)
  }, [chunks])

  // While he speaks, advance through the chunks; each stays up in proportion to its length.
  // When he stops, keep the current line for a moment, then fade it out.
  useEffect(() => {
    if (!speaking) {
      const t = setTimeout(() => setGone(true), LINGER_MS)
      return () => clearTimeout(t)
    }
    setGone(false)
    if (chunks.length < 2) return
    const timers = []
    let t = 0
    chunks.slice(0, -1).forEach((c, k) => {
      t += Math.max(1200, (c.length / CHARS_PER_SEC) * 1000)
      timers.push(setTimeout(() => setI(k + 1), t))
    })
    return () => timers.forEach(clearTimeout)
  }, [chunks, speaking])

  if (!chunks.length) return null
  return (
    <p className={`subtitle ${gone ? 'gone' : ''}`} key={`${text}-${i}`}>
      {chunks[Math.min(i, chunks.length - 1)]}
    </p>
  )
}
