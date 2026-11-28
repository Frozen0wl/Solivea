/**
 * Smooth avatar display: still image, idle loop and live Ditto frames in one box, with a dissolve
 * between whatever is on screen and what comes next. Framework-free (React wrappers call it).
 *
 * Why: switching emotion swapped images instantly (and ~1 s before the patient spoke), and the idle
 * video was re-created between turns, so expression changes looked like cuts. Now:
 *  - a new emotion's face/idle is *staged* and only shown when the patient starts speaking it
 *    (or right away when there is no live video, e.g. renderer down);
 *  - every visible change is a dissolve: the current picture is snapshotted onto an overlay canvas
 *    that fades out over the new one (~0.35 s), so faces blend instead of jumping;
 *  - idle videos are preloaded and kept, never re-created mid-transition.
 */
import type { PatientClient } from './patientClient'

type Face = { still: string | null; idle: string | null }

export class AvatarStage {
  readonly el: HTMLDivElement
  private img = document.createElement('img')
  private idle = document.createElement('video')
  private next = document.createElement('video') // preloads the upcoming idle loop
  private live = document.createElement('canvas')
  private fade = document.createElement('canvas')
  private shown: Face = { still: null, idle: null }
  private staged: Face | null = null
  private speaking = false
  private liveVideo = false
  private fadeMs: number
  private fadeTimer = 0
  private turnHasVideo = true
  private awaitingFrame = false  // speaking, but the live canvas has no frame yet: keep the idle loop
  private unsub: () => void

  constructor(client: PatientClient, opts: { fadeMs?: number } = {}) {
    this.fadeMs = opts.fadeMs ?? 350
    this.el = document.createElement('div')
    this.el.className = 'avatar-stage'
    Object.assign(this.el.style, { position: 'absolute', inset: '0', overflow: 'hidden' })
    for (const v of [this.idle, this.next]) {
      v.muted = true
      v.loop = true
      v.playsInline = true
      v.preload = 'auto'
    }
    this.next.style.display = 'none'
    for (const e of [this.img, this.idle, this.live, this.fade]) {
      Object.assign(e.style, { position: 'absolute', inset: '0', width: '100%', height: '100%', objectFit: 'cover' })
    }
    this.live.style.opacity = '0'
    this.idle.style.opacity = '0'
    this.fade.style.opacity = '0'
    this.fade.style.pointerEvents = 'none'
    this.img.alt = 'Patient'
    this.el.append(this.img, this.idle, this.next, this.live, this.fade)
    client.attachCanvas(this.live)
    // live frames gone mid-turn (another speaker took the shared renderer, or it went down):
    // show the moving idle loop instead of a frozen still; next turn starts with video again
    const onLost = () => {
      this.turnHasVideo = false
      this.awaitingFrame = false
      if (this.speaking) this.dissolve(() => this.layout())
    }
    // first live frame drawn: now dissolve from the (still playing) idle loop to the live face
    const onFirst = () => {
      if (!this.speaking || !this.awaitingFrame) return
      this.awaitingFrame = false
      this.dissolve(() => {
        if (this.staged) this.apply(this.staged)
        this.layout()
      })
    }
    const onStart = (t: { video: boolean }) => { this.turnHasVideo = t.video }
    // emotion changed mid-turn: the live face morphs on the renderer; stage the matching idle loop
    const onFace = (t: { faceUrl: string; idleUrl: string | null }) => this.setFace(t.faceUrl, t.idleUrl)
    client.listen('videoLost', onLost).listen('turnStart', onStart).listen('turnFace', onFace).listen('firstFrame', onFirst)
    this.unsub = () => {
      client.unlisten('videoLost', onLost); client.unlisten('turnStart', onStart)
      client.unlisten('turnFace', onFace); client.unlisten('firstFrame', onFirst)
    }
  }

  /** The face/idle loop for the current emotion. Shown immediately the first time, otherwise staged
   * until the patient starts speaking (or immediately if `now`). */
  setFace(still: string | null, idle: string | null, now = false) {
    const f = { still, idle }
    if (!this.shown.still || now || !this.liveVideo) return this.show(f)
    if (f.still === this.shown.still && f.idle === this.shown.idle) {
      this.staged = null
      return
    }
    this.staged = f
    if (f.idle) {
      this.next.src = f.idle // start loading now; swapped in when the turn starts
      this.next.load()
    }
    if (f.still) new Image().src = f.still
  }

  /** Whether lip-synced frames are expected (renderer up). Without them, faces change right away. */
  setLiveVideo(on: boolean) {
    this.liveVideo = on
    if (!on && this.staged) this.show(this.staged)
  }

  setSpeaking(on: boolean) {
    if (on === this.speaking) return
    this.speaking = on
    if (on && this.liveVideo && this.turnHasVideo) {
      // wait for the first live frame (onFirst) instead of showing the new emotion's still photo,
      // which would flash between the idle loop and the live face
      this.awaitingFrame = true
      return
    }
    this.awaitingFrame = false
    this.dissolve(() => {
      if (this.staged) this.apply(this.staged)  // on: the new emotion starts; off: idle matches the last one
      this.layout(!on)
    })
  }

  /** which layer shows: live frames while speaking with video, otherwise the (playing) idle loop */
  private layout(restartIdle = false) {
    const live = this.speaking && this.liveVideo && this.turnHasVideo && !this.awaitingFrame
    this.live.style.opacity = live ? '1' : '0'
    this.idle.style.opacity = !live && this.idle.src ? '1' : '0'
    if (!live && this.idle.src) {
      if (restartIdle) this.idle.currentTime = 0
      this.idle.play().catch(() => {})
    }
  }

  destroy() {
    this.unsub()
    clearTimeout(this.fadeTimer)
    this.el.remove()
  }

  // ------------------------------------------------------------------------------------------------

  private show(f: Face) {
    this.dissolve(() => this.apply(f))
  }

  private apply(f: Face) {
    this.staged = null
    if (f.still && f.still !== this.shown.still) this.img.src = f.still
    if (f.idle !== this.shown.idle) {
      if (f.idle && this.next.src.endsWith(f.idle) && this.next.readyState >= 2) {
        // swap the preloaded element in: no reload, no blank frame
        const old = this.idle
        this.idle = this.next
        this.next = old
        this.idle.style.display = ''
        this.idle.style.opacity = old.style.opacity
        this.next.style.display = 'none'
        this.next.pause()
        this.el.insertBefore(this.idle, this.live)
      } else if (f.idle) {
        this.idle.src = f.idle
      } else {
        this.idle.removeAttribute('src')
        this.idle.style.opacity = '0'
      }
      if (f.idle && !this.speaking) {
        this.idle.style.opacity = '1'
        this.idle.play().catch(() => {})
      }
    }
    this.shown = f
  }

  /** Snapshot what is visible now onto the overlay, run `change`, then fade the snapshot out. */
  private dissolve(change: () => void) {
    const w = this.el.clientWidth || 512
    const h = this.el.clientHeight || 512
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    this.fade.width = Math.round(w * dpr)
    this.fade.height = Math.round(h * dpr)
    const ctx = this.fade.getContext('2d')!
    let drew = false
    for (const layer of [this.img, this.idle, this.live] as const) {
      if (layer.style.opacity === '0') continue
      if (layer instanceof HTMLImageElement && !(layer.complete && layer.naturalWidth)) continue
      if (layer instanceof HTMLVideoElement && layer.readyState < 2) continue
      if (layer instanceof HTMLCanvasElement && !layer.width) continue
      drawCover(ctx, layer, this.fade.width, this.fade.height)
      drew = true
    }
    change()
    if (!drew) return
    clearTimeout(this.fadeTimer)
    this.fade.style.transition = 'none'
    this.fade.style.opacity = '1'
    void this.fade.offsetWidth // commit opacity 1 before transitioning
    this.fade.style.transition = `opacity ${this.fadeMs}ms ease`
    this.fade.style.opacity = '0'
  }
}

function drawCover(ctx: CanvasRenderingContext2D, src: CanvasImageSource & { width?: number }, W: number, H: number) {
  const sw = src instanceof HTMLVideoElement ? src.videoWidth : src instanceof HTMLImageElement ? src.naturalWidth : (src as HTMLCanvasElement).width
  const sh = src instanceof HTMLVideoElement ? src.videoHeight : src instanceof HTMLImageElement ? src.naturalHeight : (src as HTMLCanvasElement).height
  if (!sw || !sh) return
  const s = Math.max(W / sw, H / sh)
  const dw = sw * s, dh = sh * s
  ctx.drawImage(src, (W - dw) / 2, (H - dh) / 2, dw, dh)
}
