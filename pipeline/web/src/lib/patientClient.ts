/**
 * Browser side of the patient media server (pipeline/server/app.py).
 *
 * Audio and video arrive separately over one WebSocket. Audio is never blocked on video:
 * a turn's audio starts as soon as frame 0 arrives, or after VIDEO_WAIT_MS, whichever is first.
 * Frame i is shown at turn-audio time i * 40 ms, so late frames are skipped, never shown out of sync.
 */

export type Segment = { text: string; emotion?: string }

/** ElevenLabs (default) or Voxtral voice; see GET /media/voices for the choices. */
export type Voice = { provider: 'elevenlabs' | 'voxtral'; id: string; model?: 'eleven_v3' | 'eleven_flash_v2_5' }

/** Head/eye pose: a preset name (see GET /media/presets), a held pose, or keyframes. Degrees, as the viewer
 * sees it: +yaw head to viewer's right, +pitch chin down, +roll tilt to viewer's right, +gaze_x eyes to
 * viewer's right, +gaze_y eyes up. Turning the head alone keeps the eyes on the camera; add gaze to look away. */
export type PoseFields = { yaw?: number; pitch?: number; roll?: number; gaze_x?: number; gaze_y?: number }
export type Pose =
  | 'neutral' | 'look_away_left' | 'look_away_right' | 'look_down' | 'look_up' | 'avoid_eye_contact'
  | 'tilt_left' | 'tilt_right' | 'lean_in' | 'nod' | 'shake'
  | PoseFields
  | (PoseFields & { t: number })[]

/** Shared-server token: `?token=` in the page URL, else VITE_MEDIA_TOKEN at build time, else none. */
export function mediaToken(): string {
  return new URLSearchParams(location.search).get('token') ?? import.meta.env.VITE_MEDIA_TOKEN ?? ''
}

export type TurnMetrics = {
  tts_first_audio_ms?: number
  first_frame_ms?: number
  frames?: number
  audio_s?: number
  /** measured in the browser: speak() -> sound actually starts */
  playout_ms?: number
  /** true if audio started before any video frame (renderer slow or down) */
  audio_only_start?: boolean
}

export type PatientEvents = {
  status: (s: { connected: boolean; video: boolean }) => void
  turnStart: (t: { turn: number; emotion: string; faceUrl: string; idleUrl: string | null; video: boolean }) => void
  speaking: (speaking: boolean) => void
  turnEnd: (t: { turn: number; interrupted: boolean; metrics: TurnMetrics }) => void
  error: (msg: string) => void
  /** a later sentence of the turn has another emotion (face morphs; idle loop afterwards matches it) */
  turnFace: (t: { turn: number; emotion: string; faceUrl: string; idleUrl: string | null }) => void
  /** the turn's first live frame is on the canvas */
  firstFrame: (t: { turn: number }) => void
  /** live frames stopped mid-turn (renderer taken by another speaker, or down); audio continues */
  videoLost: (t: { turn: number }) => void
}

const AUDIO = 1
const FRAME = 2
const SAMPLE_RATE = 24000
const FPS = 25
const VIDEO_WAIT_MS = 700

type Turn = {
  turn: number
  video: boolean
  sentAt: number
  pending: Float32Array[]
  started: boolean
  playStart: number // AudioContext time of turn-audio t=0
  nextTime: number // where the next audio chunk goes (AudioContext time)
  audioEnd: number
  frames: Map<number, ImageBitmap>
  shown: number
  ended: boolean
  metrics: TurnMetrics
  waitTimer?: number
}

export class PatientClient {
  private ws?: WebSocket
  private ctx?: AudioContext
  private turnSeq = 0
  private cur?: Turn
  private sources = new Set<AudioBufferSourceNode>()
  private primary: Partial<PatientEvents> = {}  // set by on(): one per event, replaced on re-register
  private listeners: { [K in keyof PatientEvents]?: PatientEvents[K][] } = {}  // added by listen()
  /** dispatch: the primary handler, then extra listeners */
  private handlers = new Proxy({} as Partial<PatientEvents>, {
    get: (_t, k: string) => {
      const p = this.primary[k as keyof PatientEvents] as ((...a: unknown[]) => void) | undefined
      const ls = (this.listeners[k as keyof PatientEvents] ?? []) as ((...a: unknown[]) => void)[]
      if (!p && !ls.length) return undefined
      return (...a: unknown[]) => { p?.(...a); ls.forEach((f) => f(...a)) }
    },
  })
  private raf = 0
  private canvas?: HTMLCanvasElement
  private speaking = false
  private closed = false
  video = false
  connected = false

  private url: string

  constructor(url: string) {
    this.url = url
  }

  /** Set the app's handler for an event (replaces a previous one, so re-running a React effect is safe). */
  on<K extends keyof PatientEvents>(k: K, fn: PatientEvents[K]) {
    this.primary[k] = fn
    return this
  }

  /** Add an extra listener (e.g. AvatarStage) alongside the app's handler; remove it with unlisten(). */
  listen<K extends keyof PatientEvents>(k: K, fn: PatientEvents[K]) {
    const ls = (this.listeners[k] ?? []) as PatientEvents[K][]
    ls.push(fn)
    this.listeners[k] = ls as never
    return this
  }

  unlisten<K extends keyof PatientEvents>(k: K, fn: PatientEvents[K]) {
    this.listeners[k] = (this.listeners[k] ?? []).filter((f) => f !== fn) as never
  }

  attachCanvas(c: HTMLCanvasElement | null) {
    this.canvas = c ?? undefined
  }

  connect() {
    this.closed = false
    const ws = new WebSocket(this.url)
    ws.binaryType = 'arraybuffer'
    ws.onopen = () => {
      this.connected = true
      this.emitStatus()
    }
    ws.onclose = (ev) => {
      this.connected = false
      this.emitStatus()
      if (ev.code === 4401 || ev.code === 4404) {
        // wrong/missing token or unknown patient: retrying won't help
        this.handlers.error?.(ev.reason || `rejected (${ev.code})`)
        return
      }
      if (!this.closed) setTimeout(() => this.connect(), 1500)
    }
    ws.onmessage = (ev) => (typeof ev.data === 'string' ? this.onJson(JSON.parse(ev.data)) : this.onBinary(ev.data))
    this.ws = ws
    this.loop()
  }

  close() {
    this.closed = true
    cancelAnimationFrame(this.raf)
    this.ws?.close()
    this.ctx?.close()
  }

  /** Must be called from a user gesture once (browser autoplay policy). */
  async unlockAudio() {
    if (!this.ctx) this.ctx = new AudioContext({ sampleRate: SAMPLE_RATE })
    if (this.ctx.state !== 'running') await this.ctx.resume()
  }

  /**
   * Make the patient speak. Call several times with the same `turn` and final=false to stream
   * sentences from an LLM; the face/emotion of a turn is fixed by its first segment.
   */
  speak(segments: Segment[], opts: { turn?: number; final?: boolean; pose?: Pose } = {}) {
    const turn = opts.turn ?? ++this.turnSeq
    this.turnSeq = Math.max(this.turnSeq, turn)
    if (!this.cur || this.cur.turn !== turn) this.resetTurn(turn)
    this.send({ type: 'speak', turn, segments, final: opts.final ?? true, ...(opts.pose ? { pose: opts.pose } : {}) })
    return turn
  }

  /** Silent head/eye movement (nod, look away, ...) rendered live, e.g. while the student is talking. */
  gesture(pose: Pose, opts: { seconds?: number; emotion?: string } = {}) {
    const turn = ++this.turnSeq
    this.resetTurn(turn)
    this.send({ type: 'gesture', turn, pose, seconds: opts.seconds ?? 2, emotion: opts.emotion })
    return turn
  }

  /** Use another voice for this session (preview). Persist it with POST /media/patients {"id", "voice"}. */
  setVoice(voice: Voice) {
    this.send({ type: 'voice', voice })
  }

  /** Change head/eyes during the current turn (affects frames not rendered yet). Held presets or a pose. */
  setPose(pose: Exclude<Pose, unknown[]>) {
    this.send({ type: 'pose', pose })
  }

  interrupt() {
    this.send({ type: 'interrupt' })
    this.stopAudio()
    if (this.cur) this.cur.ended = true
    this.setSpeaking(false)
  }

  // ---------------------------------------------------------------- internals

  private send(m: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(m))
    else this.handlers.error?.('patient server not connected')
  }

  private emitStatus() {
    this.handlers.status?.({ connected: this.connected, video: this.video })
  }

  private resetTurn(turn: number) {
    this.stopAudio()
    if (this.cur?.waitTimer) clearTimeout(this.cur.waitTimer)
    this.cur?.frames.forEach((b) => b.close())
    // transparent canvas -> the still emotion image underneath shows until this turn's first frame
    this.canvas?.getContext('2d')?.clearRect(0, 0, this.canvas.width, this.canvas.height)
    this.cur = {
      turn, video: false, sentAt: performance.now(), pending: [], started: false,
      playStart: 0, nextTime: 0, audioEnd: 0, frames: new Map(), shown: -1, ended: false, metrics: {},
    }
  }

  private onJson(m: any) {
    switch (m.type) {
      case 'turn_face':
        if (this.cur && this.cur.turn === m.turn)
          this.handlers.turnFace?.({ turn: m.turn, emotion: m.emotion, faceUrl: m.face_url, idleUrl: m.idle_url ?? null })
        break
      case 'video_lost':
        if (this.cur && this.cur.turn === m.turn) this.dropVideo(this.cur)
        break
      case 'status':
        this.video = !!m.video
        if (!this.video && this.cur) this.dropVideo(this.cur)
        this.emitStatus()
        break
      case 'turn_start': {
        if (!this.cur || this.cur.turn !== m.turn) this.resetTurn(m.turn)
        this.cur!.video = !!m.video
        this.handlers.turnStart?.({ turn: m.turn, emotion: m.emotion, faceUrl: m.face_url, idleUrl: m.idle_url ?? null, video: m.video })
        break
      }
      case 'turn_end': {
        const t = this.cur
        if (t && t.turn === m.turn) {
          if (!t.started && t.pending.length) this.startPlayback(t) // very short turn
          t.ended = true
          Object.assign(t.metrics, m.metrics)
          if (m.interrupted) this.stopAudio()
          this.handlers.turnEnd?.({ turn: m.turn, interrupted: m.interrupted, metrics: t.metrics })
        }
        break
      }
      case 'error':
        this.handlers.error?.(m.msg)
        break
    }
  }

  private onBinary(buf: ArrayBuffer) {
    const t = this.cur
    if (!t || t.ended) return
    const kind = new Uint8Array(buf, 0, 1)[0]
    if (kind === AUDIO) {
      const pcm = new Float32Array(buf.slice(1))
      if (t.started) this.schedule(t, pcm)
      else {
        t.pending.push(pcm)
        if (!t.video) this.startPlayback(t)
        else if (!t.waitTimer) t.waitTimer = window.setTimeout(() => this.startPlayback(t), VIDEO_WAIT_MS)
      }
    } else if (kind === FRAME) {
      const dv = new DataView(buf, 1, 8)
      const turn = dv.getUint32(0, true)
      const idx = dv.getUint32(4, true)
      if (turn !== t.turn) return
      createImageBitmap(new Blob([buf.slice(9)], { type: 'image/jpeg' })).then((bmp) => {
        if (this.cur !== t) return bmp.close()
        t.frames.set(idx, bmp)
        if (idx === 0 && !t.started && t.pending.length) this.startPlayback(t)
      })
    }
  }

  /** Renderer gone (down or taken by another user): show the still/idle image, keep the audio. */
  private dropVideo(t: Turn) {
    if (t.video) this.handlers.videoLost?.({ turn: t.turn })
    t.video = false
    t.frames.forEach((bmp) => bmp.close())
    t.frames.clear()
    this.canvas?.getContext('2d')?.clearRect(0, 0, this.canvas.width, this.canvas.height)
    if (!t.started && t.pending.length) this.startPlayback(t)
  }

  private startPlayback(t: Turn) {
    if (t.started || !this.ctx) return
    if (t.waitTimer) clearTimeout(t.waitTimer)
    t.started = true
    t.metrics.audio_only_start = t.video && !t.frames.has(0)
    t.metrics.playout_ms = Math.round(performance.now() - t.sentAt)
    t.playStart = t.nextTime = this.ctx.currentTime + 0.05
    for (const p of t.pending) this.schedule(t, p)
    t.pending = []
    this.setSpeaking(true)
  }

  private schedule(t: Turn, pcm: Float32Array) {
    const ctx = this.ctx!
    if (t.nextTime < ctx.currentTime + 0.01) {
      // underrun: TTS fell behind. Shift the whole timeline so video stays locked to audio.
      const gap = ctx.currentTime + 0.02 - t.nextTime
      t.nextTime += gap
      t.playStart += gap
    }
    const b = ctx.createBuffer(1, pcm.length, SAMPLE_RATE)
    b.copyToChannel(pcm as Float32Array<ArrayBuffer>, 0)
    const src = ctx.createBufferSource()
    src.buffer = b
    src.connect(ctx.destination)
    src.start(t.nextTime)
    src.onended = () => this.sources.delete(src)
    this.sources.add(src)
    t.nextTime += b.duration
    t.audioEnd = t.nextTime
  }

  private stopAudio() {
    for (const s of this.sources) {
      try { s.stop() } catch { /* already stopped */ }
    }
    this.sources.clear()
  }

  private setSpeaking(v: boolean) {
    if (v === this.speaking) return
    this.speaking = v
    this.handlers.speaking?.(v)
  }

  private loop = () => {
    this.raf = requestAnimationFrame(this.loop)
    const t = this.cur
    if (!t || !t.started || !this.ctx) return
    const now = this.ctx.currentTime
    if (t.ended && now >= t.audioEnd) {
      this.setSpeaking(false)
      return
    }
    const want = Math.floor((now - t.playStart) * FPS)
    let best = -1
    for (const k of t.frames.keys()) if (k <= want && k > best) best = k
    if (best >= 0 && best !== t.shown && this.canvas) {
      const bmp = t.frames.get(best)!
      const c = this.canvas
      if (c.width !== bmp.width) { c.width = bmp.width; c.height = bmp.height }
      c.getContext('2d')!.drawImage(bmp, 0, 0)
      if (t.shown < 0) this.handlers.firstFrame?.({ turn: t.turn })
      t.shown = best
      for (const [k, b] of t.frames) if (k < best) { b.close(); t.frames.delete(k) }
    }
  }
}
