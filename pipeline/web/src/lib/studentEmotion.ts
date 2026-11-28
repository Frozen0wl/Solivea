/**
 * Student affect from the webcam.
 *
 * - MediaPipe Face Landmarker (in the browser) finds the face and gives head pose -> eye contact.
 * - The face crop (224 px JPEG, never the full frame) goes to the media server's /media/fer, a trained
 *   expression classifier (EmotiEffLib EfficientNet-B0, AffectNet, 8 classes). The media server normally
 *   runs on the same laptop, so the image never leaves the machine.
 * - Per-student calibration: resting faces differ a lot (a stern resting face reads ~70% "anger"), so the
 *   first seconds of the student's resting face are the baseline, and the state is whichever emotion rose
 *   most above it (by more than `threshold`); otherwise "calm".
 * - Smoothed (~0.8 s) and debounced (~0.8 s).
 * - If the media server is unreachable, it falls back to MediaPipe blendshape rules (cruder: `source` says which).
 */
import { FaceLandmarker, FilesetResolver } from '@mediapipe/tasks-vision'
import { mediaToken } from './patientClient'

export type StudentState =
  'calibrating' | 'calm' | 'smiling' | 'sad' | 'anxious' | 'surprised' | 'frustrated' | 'no_face'
type Scored = 'calm' | 'smiling' | 'sad' | 'anxious' | 'surprised' | 'frustrated'
const SCORED: Scored[] = ['calm', 'smiling', 'sad', 'anxious', 'surprised', 'frustrated']

export type StudentReading = {
  state: StudentState
  /** smoothed probability per state (model), or rule scores (fallback) */
  scores: Record<Scored, number>
  /** change vs. this student's resting face; empty while calibrating */
  delta: Partial<Record<Scored, number>>
  /** raw smoothed 8-class model output, for debugging */
  probs?: Record<string, number>
  source: 'model' | 'blendshapes'
  eyeContact: boolean
  yawDeg: number
  pitchDeg: number
  fps: number
}

// model classes -> states (EmotiEffLib order)
const CLASSES = ['anger', 'contempt', 'disgust', 'fear', 'happiness', 'neutral', 'sadness', 'surprise']
const GROUP: Record<Scored, number[]> = {
  calm: [5], smiling: [4], sad: [6], anxious: [3], surprised: [7], frustrated: [0, 1, 2],
}

function headAngles(m: number[]) {
  // column-major 4x4 facial transformation matrix
  const yaw = Math.atan2(-m[2], Math.hypot(m[6], m[10]))
  const pitch = Math.atan2(m[6], m[10])
  return { yawDeg: (yaw * 180) / Math.PI, pitchDeg: (pitch * 180) / Math.PI }
}

// ---- fallback: blendshape rules (used only when /media/fer is unreachable) ----
type BS = Record<string, number>
const avg = (b: BS, ...k: string[]) => k.reduce((s, n) => s + (b[n] ?? 0), 0) / k.length
const clamp = (x: number) => Math.max(0, Math.min(1, x))
function ruleScores(b: BS): Record<Scored, number> {
  const smiling = clamp((avg(b, 'mouthSmileLeft', 'mouthSmileRight') - 0.3) / 0.35)
  const surprised = clamp((Math.min(avg(b, 'eyeWideLeft', 'eyeWideRight'), (b.jawOpen ?? 0) * 1.5) - 0.15) / 0.3)
  const frustrated = clamp((avg(b, 'browDownLeft', 'browDownRight') - 0.35) / 0.3) * (1 - smiling)
  const anxious = clamp(((b.mouthRollLower ?? 0) + avg(b, 'mouthPressLeft', 'mouthPressRight') - 0.3) / 0.3) * (1 - smiling)
  const calm = clamp(1 - Math.max(smiling, surprised, frustrated, anxious) * 1.2)
  return { calm, smiling, sad: 0, anxious, surprised, frustrated }
}

type Opts = {
  hz: number            // landmark / eye-contact rate
  ferUrl: string        // media server endpoint
  tauS: number          // smoothing of model output
  switchAfterS: number  // debounce
  calibrateS: number    // resting-face calibration window
  threshold: number     // min rise above resting level to leave "calm"
  eyeContactYawDeg: number
  base: string          // MediaPipe assets
}

export class StudentEmotion {
  private lm?: FaceLandmarker
  private video?: HTMLVideoElement
  private stream?: MediaStream
  private timer = 0
  private canvas = document.createElement('canvas')
  private inflight = false
  private failures = 0
  private retryModelAt = 0
  private source: 'model' | 'blendshapes' = 'model'
  private ema: number[] | null = null     // smoothed 8-class probs
  private lastFerT = 0
  private calib: number[][] = []
  private calibStart = 0
  private rest: Record<Scored, number> | null = null
  private state: StudentState = 'calibrating'
  private candidate: StudentState = 'calibrating'
  private candidateSince = 0
  private lastT = 0
  private fpsEma = 0
  private angles = { yawDeg: 0, pitchDeg: 0 }
  private onReading: (r: StudentReading) => void
  private opts: Opts = {
    hz: 8, ferUrl: '/media/fer', tauS: 0.8, switchAfterS: 0.8, calibrateS: 2.5, threshold: 0.15,
    eyeContactYawDeg: 20, base: '/mediapipe',
  }

  constructor(onReading: (r: StudentReading) => void, opts: Partial<Opts> = {}) {
    this.onReading = onReading
    this.opts = { ...this.opts, ...opts }
    this.canvas.width = this.canvas.height = 224
  }

  async start(video: HTMLVideoElement) {
    const fileset = await FilesetResolver.forVisionTasks(this.opts.base)
    this.lm = await FaceLandmarker.createFromOptions(fileset, {
      baseOptions: { modelAssetPath: `${this.opts.base}/face_landmarker.task`, delegate: 'GPU' },
      runningMode: 'VIDEO',
      numFaces: 1,
      outputFaceBlendshapes: true,
      outputFacialTransformationMatrixes: true,
    })
    this.stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480 }, audio: false })
    video.srcObject = this.stream
    video.muted = true
    await video.play()
    this.video = video
    this.timer = window.setInterval(() => this.tick(), 1000 / this.opts.hz)
  }

  /** Re-measure the resting face (after the student moves, changes lighting, or a new student sits down). */
  recalibrate() {
    this.calib = []
    this.calibStart = 0
    this.rest = null
    this.ema = null
    this.state = this.candidate = 'calibrating'
  }

  stop() {
    clearInterval(this.timer)
    this.stream?.getTracks().forEach((t) => t.stop())
    this.lm?.close()
  }

  private tick() {
    const v = this.video
    if (!v || !this.lm || v.readyState < 2) return
    const now = performance.now()
    const dt = this.lastT ? (now - this.lastT) / 1000 : 1 / this.opts.hz
    this.lastT = now
    this.fpsEma = this.fpsEma ? 0.9 * this.fpsEma + 0.1 / dt : 1 / dt
    const res = this.lm.detectForVideo(v, now)
    const lms = res.faceLandmarks?.[0]
    if (!lms) return this.emit('no_face', now)
    const m = res.facialTransformationMatrixes?.[0]?.data
    if (m) this.angles = headAngles(Array.from(m))

    if (this.source === 'blendshapes' && now >= this.retryModelAt) this.source = 'model'
    if (this.source === 'model') {
      if (!this.inflight) this.classify(v, lms, now)
      return this.decide(now)
    }
    // fallback path
    const b: BS = {}
    for (const c of res.faceBlendshapes?.[0]?.categories ?? []) b[c.categoryName] = c.score
    const s = ruleScores(b)
    const top = (Object.entries(s).sort((p, q) => q[1] - p[1])[0][0]) as StudentState
    this.emit(top, now, s)
  }

  /** crop the face (landmark box + 10%) to 224x224 and ask the media server */
  private classify(v: HTMLVideoElement, lms: { x: number; y: number }[], now: number) {
    let x0 = 1, y0 = 1, x1 = 0, y1 = 0
    for (const p of lms) { x0 = Math.min(x0, p.x); x1 = Math.max(x1, p.x); y0 = Math.min(y0, p.y); y1 = Math.max(y1, p.y) }
    const W = v.videoWidth, H = v.videoHeight
    const mx = (x1 - x0) * 0.1, my = (y1 - y0) * 0.1
    const sx = Math.max(0, (x0 - mx) * W), sy = Math.max(0, (y0 - my) * H)
    const sw = Math.min(W, (x1 + mx) * W) - sx, sh = Math.min(H, (y1 + my) * H) - sy
    if (sw < 24 || sh < 24) return
    this.canvas.getContext('2d')!.drawImage(v, sx, sy, sw, sh, 0, 0, 224, 224)
    this.inflight = true
    this.canvas.toBlob(async (blob) => {
      try {
        if (!blob) throw new Error('crop failed')
        const tok = mediaToken()
        const r = await fetch(`${this.opts.ferUrl}${tok ? `?token=${encodeURIComponent(tok)}` : ''}`, {
          method: 'POST', body: blob, headers: { 'Content-Type': 'image/jpeg' },
        })
        if (!r.ok) throw new Error(`fer ${r.status}`)
        const { probs } = (await r.json()) as { probs: number[] }
        this.failures = 0
        this.update(probs, performance.now())
      } catch {
        if (++this.failures >= 3) {
          this.source = 'blendshapes'
          this.retryModelAt = now + 10_000
          this.failures = 0
        }
      } finally {
        this.inflight = false
      }
    }, 'image/jpeg', 0.85)
  }

  private grouped(p: number[]): Record<Scored, number> {
    const g = {} as Record<Scored, number>
    for (const s of SCORED) g[s] = GROUP[s].reduce((a, i) => a + p[i], 0)
    return g
  }

  private update(probs: number[], now: number) {
    const dt = this.lastFerT ? (now - this.lastFerT) / 1000 : 0.15
    this.lastFerT = now
    const a = 1 - Math.exp(-dt / this.opts.tauS)
    this.ema = this.ema ? this.ema.map((e, i) => e + a * (probs[i] - e)) : [...probs]
    if (!this.rest) {
      if (!this.calibStart) this.calibStart = now
      this.calib.push(probs)
      if (now - this.calibStart >= this.opts.calibrateS * 1000 && this.calib.length >= 5) {
        const mean = CLASSES.map((_, i) => this.calib.reduce((s, p) => s + p[i], 0) / this.calib.length)
        this.rest = this.grouped(mean)
      }
    } else {
      // absorb slow drift (posture, lighting) over ~2 min; a held expression barely moves it
      const g = this.grouped(probs), r = 1 - Math.exp(-dt / 120)
      for (const s of SCORED) this.rest[s] += r * (g[s] - this.rest[s])
    }
  }

  private decide(now: number) {
    if (!this.ema) return this.emit('calibrating', now)
    const g = this.grouped(this.ema)
    if (!this.rest) return this.emit('calibrating', now, g)
    // A state counts if it rose by more than `threshold`, or (ceiling case: a stern resting face already
    // reads ~0.85 "frustrated", so a real frown can only add ~0.13) if it used up most of the remaining
    // headroom above the resting level, with a small absolute floor against noise. Rank by headroom used.
    const delta: Partial<Record<Scored, number>> = {}
    let best: Scored = 'calm', bestN = -1
    for (const s of SCORED) {
      if (s === 'calm') continue
      const d = g[s] - this.rest[s]
      const n = d / Math.max(1 - this.rest[s], 0.25)
      delta[s] = Math.round(d * 100) / 100
      const qualifies = d > this.opts.threshold || (d > 0.07 && n > 0.45)
      if (qualifies && n > bestN) { best = s; bestN = n }
    }
    this.emit(best, now, g, delta)
  }

  private emit(top: StudentState, now: number, scores?: Record<Scored, number>, delta: Partial<Record<Scored, number>> = {}) {
    if (top !== this.candidate) {
      this.candidate = top
      this.candidateSince = now
    }
    if (top === 'calibrating') this.state = top
    else if (top !== this.state && now - this.candidateSince >= this.opts.switchAfterS * 1000) this.state = top
    const face = top !== 'no_face'
    this.onReading({
      state: this.state,
      scores: scores ?? { calm: 0, smiling: 0, sad: 0, anxious: 0, surprised: 0, frustrated: 0 },
      delta,
      probs: this.ema ? Object.fromEntries(CLASSES.map((c, i) => [c, Math.round(this.ema![i] * 100) / 100])) : undefined,
      source: this.source,
      eyeContact: face && Math.abs(this.angles.yawDeg) < this.opts.eyeContactYawDeg && Math.abs(this.angles.pitchDeg) < 20,
      yawDeg: Math.round(this.angles.yawDeg),
      pitchDeg: Math.round(this.angles.pitchDeg),
      fps: Math.round(this.fpsEma),
    })
  }
}
