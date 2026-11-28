/**
 * Records one utterance from the mic. Push-to-talk: recording runs while the key/button is held
 * and is sent the moment it is released (autoStop: false). With autoStop it ends by itself after
 * a short silence. The audio goes to the backend, which runs Whisper large-v3-turbo locally.
 */

const SILENCE_MS = 900 // pause that ends your question
const MAX_MS = 30000
const SPEECH_RMS = 0.02 // level that counts as talking
const SPEECH_FRAMES = 6 // ~100 ms above that level, so a click or bump doesn't count

let stream // keep the mic open between questions: no permission prompt or warm-up each time

async function getStream() {
  if (stream?.active) return stream
  stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  })
  return stream
}

/** Open the mic ahead of time, so the first press records from the very first word. */
export async function warmMic() {
  await getStream()
}

export function releaseMic() {
  stream?.getTracks().forEach((t) => t.stop())
  stream = undefined
}

/**
 * Start recording. Returns { stop, cancel }.
 * onLevel(0..1) drives the mic animation; onDone(blob) fires once the utterance is complete.
 */
export async function recordUtterance({ onLevel, onDone, onSpeechStart, autoStop = true }) {
  const s = await getStream()
  const mime = ['audio/webm;codecs=opus', 'audio/mp4'].find((m) => MediaRecorder.isTypeSupported(m))
  const rec = new MediaRecorder(s, mime ? { mimeType: mime } : undefined)
  const chunks = []
  const ctx = new AudioContext()
  const src = ctx.createMediaStreamSource(s)
  const analyser = ctx.createAnalyser()
  analyser.fftSize = 1024
  src.connect(analyser)
  const buf = new Float32Array(analyser.fftSize)

  let spoke = false
  let loudFrames = 0
  let lastLoud = performance.now()
  const started = performance.now()
  let raf = 0
  let cancelled = false

  const tick = () => {
    analyser.getFloatTimeDomainData(buf)
    let sum = 0
    for (const v of buf) sum += v * v
    const rms = Math.sqrt(sum / buf.length)
    onLevel?.(Math.min(1, rms * 12))
    const now = performance.now()
    if (rms > SPEECH_RMS) {
      loudFrames++
      if (!spoke && loudFrames >= SPEECH_FRAMES) {
        spoke = true
        onSpeechStart?.()
      }
      lastLoud = now
    }
    if ((autoStop && spoke && now - lastLoud > SILENCE_MS) || now - started > MAX_MS) return stop()
    raf = requestAnimationFrame(tick)
  }

  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data)
  rec.onstop = () => {
    cancelAnimationFrame(raf)
    ctx.close()
    onLevel?.(0)
    // Only send if the level showed speech: Whisper invents text from silence.
    if (!cancelled) onDone(spoke ? new Blob(chunks, { type: rec.mimeType }) : null)
  }

  function stop() {
    cancelAnimationFrame(raf)
    if (rec.state !== 'inactive') rec.stop()
  }
  function cancel() {
    cancelled = true
    stop()
  }

  rec.start()
  raf = requestAnimationFrame(tick)
  return { stop, cancel }
}

export async function transcribe(blob) {
  const form = new FormData()
  form.append('audio', blob, blob.type.includes('mp4') ? 'q.mp4' : 'q.webm')
  const r = await fetch('/api/transcribe', { method: 'POST', body: form })
  if (!r.ok) throw new Error('transcription failed')
  return r.json() // { text, ms }
}
