/**
 * Student affect from the webcam, fully in the browser (MediaPipe Face Landmarker, no video leaves the device).
 *
 * MediaPipe gives 52 ARKit-style blendshapes, not emotions, and resting values differ a lot between
 * faces (brow-down at rest measured 0.64 on one face, 0.16 on another). So we calibrate a per-student
 * baseline over the first seconds (and keep adapting it slowly), score *changes* from that resting
 * face, smooth over ~1.5 s and only switch state after it leads for ~1 s.
 *
 * States are limited to what blendshapes measurably carry: smiling, concerned (brow lowering/squint),
 * tense (lips pressed/rolled), surprised, calm. "Sad" is not offered: browInnerUp/mouthFrown stay near
 * zero in MediaPipe even on clearly sad faces. Eye contact (head yaw/pitch) is tracked separately.
 */
import { FaceLandmarker, FilesetResolver } from '@mediapipe/tasks-vision'

export type StudentState = 'calibrating' | 'calm' | 'smiling' | 'concerned' | 'tense' | 'surprised' | 'no_face'
type Scored = 'calm' | 'smiling' | 'concerned' | 'tense' | 'surprised'

export type StudentReading = {
  state: StudentState
  scores: Record<Scored, number>
  eyeContact: boolean
  yawDeg: number
  pitchDeg: number
  fps: number
}

type BS = Record<string, number>

const USED = ['mouthSmileLeft', 'mouthSmileRight', 'browDownLeft', 'browDownRight', 'eyeSquintLeft', 'eyeSquintRight',
  'mouthPressLeft', 'mouthPressRight', 'mouthRollLower', 'mouthShrugLower', 'eyeWideLeft', 'eyeWideRight', 'jawOpen']

const avg = (b: BS, ...k: string[]) => k.reduce((s, n) => s + (b[n] ?? 0), 0) / k.length
const clamp = (x: number) => Math.max(0, Math.min(1, x))

/** Evidence per state from blendshape deltas above the student's own resting face. */
function rawScores(d: BS): Record<Scored, number> {
  const smiling = clamp((avg(d, 'mouthSmileLeft', 'mouthSmileRight') - 0.15) / 0.35)
  const surprised = clamp((Math.min(avg(d, 'eyeWideLeft', 'eyeWideRight'), (d.jawOpen ?? 0) * 1.5) - 0.1) / 0.3)
  const concerned = clamp((avg(d, 'browDownLeft', 'browDownRight') + 0.5 * avg(d, 'eyeSquintLeft', 'eyeSquintRight') - 0.08) / 0.2)
    * (1 - smiling)
  const tense = clamp(((d.mouthRollLower ?? 0) + (d.mouthShrugLower ?? 0) + avg(d, 'mouthPressLeft', 'mouthPressRight') - 0.1) / 0.25)
    * (1 - smiling) * (1 - surprised)
  const calm = clamp(1 - Math.max(smiling, surprised, concerned, tense) * 1.2)
  return { calm, smiling, concerned, tense, surprised }
}

function headAngles(m: number[]) {
  // column-major 4x4 facial transformation matrix
  const yaw = Math.atan2(-m[2], Math.hypot(m[6], m[10]))
  const pitch = Math.atan2(m[6], m[10])
  return { yawDeg: (yaw * 180) / Math.PI, pitchDeg: (pitch * 180) / Math.PI }
}

export class StudentEmotion {
  private lm?: FaceLandmarker
  private video?: HTMLVideoElement
  private stream?: MediaStream
  private timer = 0
  private ema: Record<string, number> = {}
  private base: BS = {}
  private calib: BS[] = []
  private state: StudentState = 'calibrating'
  private candidate: StudentState = 'no_face'
  private candidateSince = 0
  private lastT = 0
  private fpsEma = 0

  private onReading: (r: StudentReading) => void
  private opts = { hz: 8, tauS: 1.5, switchAfterS: 1.0, eyeContactYawDeg: 20, base: '/mediapipe', calibrateS: 2.5 }

  constructor(onReading: (r: StudentReading) => void, opts: Partial<StudentEmotion['opts']> = {}) {
    this.onReading = onReading
    this.opts = { ...this.opts, ...opts }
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

  /** Re-measure the resting face (e.g. after the student changes position or lighting). */
  recalibrate() {
    this.calib = []
    this.base = {}
    this.ema = {}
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
    const cats = res.faceBlendshapes?.[0]?.categories
    if (!cats) return this.emit('no_face', { yawDeg: 0, pitchDeg: 0 }, now)
    const b: BS = {}
    for (const c of cats) b[c.categoryName] = c.score
    const ang = res.facialTransformationMatrixes?.[0]?.data
    const angles = ang ? headAngles(Array.from(ang)) : { yawDeg: 0, pitchDeg: 0 }
    // calibration: median of the first frames = this student's resting face
    if (this.calib.length < this.opts.calibrateS * this.opts.hz) {
      this.calib.push(b)
      if (this.calib.length >= this.opts.calibrateS * this.opts.hz) {
        for (const k of USED) {
          const v = this.calib.map((x) => x[k] ?? 0).sort((p, q) => p - q)
          this.base[k] = v[Math.floor(v.length / 2)]
        }
      }
      return this.emit('calibrating', angles, now)
    }
    // keep adapting so posture/lighting drift is absorbed: down ~20 s, up ~90 s (an expression held for
    // a few seconds barely moves it)
    const d: BS = {}
    for (const k of USED) {
      const x = b[k] ?? 0
      const r = x < this.base[k] ? 1 - Math.exp(-dt / 20) : 1 - Math.exp(-dt / 90)
      this.base[k] += r * (x - this.base[k])
      d[k] = Math.max(0, x - this.base[k])
    }
    const raw = rawScores(d)
    const a = 1 - Math.exp(-dt / this.opts.tauS)
    for (const [k, x] of Object.entries(raw)) this.ema[k] = (this.ema[k] ?? x) + a * (x - (this.ema[k] ?? x))
    const top = Object.entries(this.ema).sort((p, q) => q[1] - p[1])[0][0] as StudentState
    this.emit(top, angles, now)
  }

  private emit(top: StudentState, ang: { yawDeg: number; pitchDeg: number }, now: number) {
    if (top !== this.candidate) {
      this.candidate = top
      this.candidateSince = now
    }
    if (top === 'calibrating') this.state = top
    else if (top !== this.state && now - this.candidateSince >= this.opts.switchAfterS * 1000) this.state = top
    this.onReading({
      state: this.state,
      scores: { calm: 0, smiling: 0, concerned: 0, tense: 0, surprised: 0, ...this.ema } as Record<Scored, number>,
      eyeContact: top !== 'no_face' && top !== 'calibrating' && Math.abs(ang.yawDeg) < this.opts.eyeContactYawDeg && Math.abs(ang.pitchDeg) < 20,
      yawDeg: Math.round(ang.yawDeg),
      pitchDeg: Math.round(ang.pitchDeg),
      fps: Math.round(this.fpsEma),
    })
  }
}
