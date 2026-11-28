# Patient avatar pipeline

One photo in, then a talking patient whose face and voice follow an emotion tag. A webcam reads the student's affect.

```
OFFLINE (per patient, ~1-2 min)                     LIVE (per turn)
photo (close-up / portrait / wide frame)            speak([{text, emotion}])
  -> avatar/normalize.py   face detect, upright,      -> Voxtral TTS 3 stream (emotion tag) --> browser audio
                           head-and-shoulders crop                                     \--> Ditto (lab 5090) --> browser frames
  -> avatar/gen_portraits.py  FLUX.2-klein:          browser: audio waits for frame 0 (max 700 ms), frame i at t = i*40 ms
     [--restyle]           studio clean-up +          between turns: pre-baked idle loop per emotion (blinks, head motion)
                           1 image per emotion        renderer down -> still image / idle loop + voice, recovers by itself
  -> render/bake_idle.py   idle loop per emotion
                                                      webcam -> MediaPipe finds the face + head pose (eye contact)
                                                        -> face crop -> /media/fer: trained classifier (8 emotions)
                                                        -> calibrated to the student's resting face -> calm / smiling /
                                                           sad / anxious / surprised / frustrated
```

Models: [Ditto](https://github.com/antgroup/ditto-talkinghead) (Apache-2.0) for lip-sync,
[FLUX.2-klein-4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) (Apache-2.0) for portraits,
Mistral `voxtral-mini-tts-3-0` for the voice, MediaPipe Face Landmarker plus
[EmotiEffLib](https://github.com/sb-ai-lab/EmotiEffLib) `enet_b0_8_best_afew` (Apache-2.0, AffectNet) for the webcam.

## Measured (laptop -> SSH tunnel -> RTX 5090, warm)

| | |
|---|---|
| speak() -> first TTS audio | 330-630 ms (Voxtral TTS 3, ~4x faster than real time) |
| speak() -> first video frame | 740-1060 ms |
| speak() -> sound in browser (waits for frame 0) | 840-1070 ms |
| renderer throughput | 40-54 fps (needs 25) |
| interrupt -> next turn first frame | ~600 ms |
| A/V offset | mouth opens 1 frame (40 ms) before the sound; aligned |
| expression variant | ~7 s each (RTX 5080 with CPU offload) |
| tunnel dropped mid-turn | turn finishes voice-only at once; video back after reconnect |

## Layout

| Path | Runs on | What |
|---|---|---|
| `emotions.py` | everywhere | ground emotion set (neutral, anxious, sad, pain, frustrated, relieved): voice tag, Ditto emotion mix, face prompt. Scenario extras need a `fallback` |
| `scenarios/*.json` | | patient: voice id, appearance, extra emotions (Mark adds `embarrassed`) |
| `assets/faces/<id>/` | | baked expression images (`candidates/` = unused base portraits) |
| `assets/idle/<id>/` | | baked idle loops |
| `avatar/normalize.py` | laptop or box | any photo -> framed square; rejects no face / several faces |
| `avatar/gen_portraits.py` | image box | `base` (text -> portrait candidates), `variants` (photo -> per-emotion faces) |
| `render/ditto_server.py` | 5090 box | Ditto streaming renderer over WebSocket (many clients, one utterance at a time, optional token) |
| `render/restart_ditto.sh` | 5090 box | (re)start it, link faces |
| `render/serve_public.sh` | 5090 box | token + Cloudflare tunnel on the box: exposes only the renderer (`DITTO_URL` for the team) |
| `render/bake_idle.py`, `eval_render.py`, `test_client.py` | laptop | idle loops; renderer checks (A/V offset, interrupt, all faces); latency probe |
| `server/app.py` | laptop | FastAPI media server: TTS, renderer link, browser WebSocket, `/media/fer`, demo page (port **8100**) |
| `server/gestures.py` | laptop | head/gaze presets → Ditto pose keyframes |
| `server/fer.py` | laptop | student expression classifier (16 MB ONNX, downloaded on first use, SHA-256 checked, ~10-20 ms per crop on CPU) |
| `server/smoke.py` | laptop | headless end-to-end check |
| `web/` | browser | `PatientClient` (sync/playback), `<PatientAvatar>`, `StudentEmotion` + demo page |
| `ops/` | | lab-box setup scripts (pinned), self-healing tunnel |

## Run it

**Who needs what.**
- **The box owner** (whoever has a TUM lab login) runs the Ditto renderer on a lab 5090 and exposes **only the
  renderer** through a Cloudflare tunnel on the box, behind a token. No SSH access or API keys are shared.
- **Everyone else** runs the media server on their own laptop with their own `MISTRAL_API_KEY`, pointed at that
  renderer. The voice is generated locally, and only audio and frames travel to and from the box.
- **Without the renderer** the media server still works: voice, still/idle images and webcam emotion, no live face.

### A. Renderer on the box (box owner)

Pick a free 5090 first: run `nvidia-smi` on the `nc-9-*` machines. One-time install: see the header of
`ops/setup_render_box.sh` (installs into `/var/tmp`, ~20 GB).

```bash
rsync -a --exclude .venv --exclude node_modules --exclude web pipeline/ nc-9-3-3:/var/tmp/toyi_solivea/pipeline/
ssh nc-9-3-3 'bash /var/tmp/toyi_solivea/pipeline/render/serve_public.sh'
#  -> prints  DITTO_URL=wss://<random>.trycloudflare.com/?token=<token>   send this line to the team (privately)
ssh nc-9-3-3 'bash /var/tmp/toyi_solivea/pipeline/render/serve_public.sh stop'   # take the public endpoint down
```

- `serve_public.sh` (re)starts Ditto with a token and runs `cloudflared` on the box. It uses HTTP/2, because TUM
  blocks Cloudflare's default QUIC/UDP.
- The token is in `/var/tmp/toyi_solivea/.ditto_token` (mode 600; `/var/tmp` is shared scratch). Delete it and
  rerun to rotate.
- Once a token exists, the renderer never starts without it, even via `restart_ditto.sh`.
- The trycloudflare hostname changes on every start; re-send the `DITTO_URL` line afterwards. A fixed hostname
  needs a named tunnel on a Cloudflare account with a domain.
- Several media servers can stay connected at once. The GPU renders one utterance at a time, and **the latest
  speaker gets the face**: the earlier turn gets `video_lost` and finishes voice-only.
  - This also applies between two tabs or sessions on the same media server.
  - The superseded turn's remaining audio is no longer fed to the renderer. Before, it got mixed into the new
    speaker's lip motion.
  - The page then dissolves to the moving idle loop instead of a frozen still.
  - If several people test at once, the "mouth stopped moving" moments are this. A second renderer (another
    lab 5090) would let two people get the face at the same time.

**Which box (2026-11-29):** the renderer runs on **nc-11-2-1 (RTX 5080)** with face restoration off: 32 fps
in-process, and a 14 s reply streamed through the public URL with no lateness. nc-9-3-3 (5090) still runs, but another
student's training job took its GPU (95%), and it dropped to ~16 fps with restoration, 19 without.
- **Before moving or restarting, check the GPU:** on a box shared with another job, frames fall behind and
  the player skips them. Check `nvidia-smi` and pick a box whose GPU is idle.
- **Ditto alone, in-process:**

  | GPU | restoration on | restoration off |
  |---|---|---|
  | 5090 | 30 fps | 39 fps |
  | 5080 | 22 fps | 32 fps |
  | 5090 shared with a training job | 14 fps | 19 fps |

  Playback needs 25.
- **Moving to a new box:**
  1. `scp ops/setup_render_box.sh` to it and run it there (about 6 min).
  2. Rsync `pipeline/`.
  3. Copy the API-added patient folders and `.ditto_token` from the old box, so the token stays the same.
  4. `echo 0 > $R/.ditto_restore` on a 5080.
  5. Run `serve_public.sh`, and send the team the new `DITTO_URL` line.

### B. Media server on your laptop (everyone)

```bash
# once
uv venv -p 3.12 pipeline/.venv && uv pip install -p pipeline/.venv/bin/python -r pipeline/requirements.txt
(cd pipeline/web && npm install && npm run build)
# repo-root .env:
#   MISTRAL_API_KEY=...
#   DITTO_URL=wss://<random>.trycloudflare.com/?token=<token>     (from the box owner; omit = no live face)
cd pipeline && .venv/bin/uvicorn server.app:app --port 8100
# demo page: http://localhost:8100   (UI dev: cd web && npm run dev -> :5173, proxies to :8100)
# headless check: .venv/bin/python -m server.smoke
```

Box owner alternative: run `pipeline/ops/tunnel.sh nc-9-3-3 &` and set `DITTO_URL=ws://127.0.0.1:8765/?token=<token>`.
The token is needed here too once `serve_public.sh` has created one. In testing, the SSH hop through halle carried
fewer frames per second than the Cloudflare URL, so the public URL is the better default.

Measured with the renderer over the public tunnel: first frame 0.8-1.1 s after speak(), about the same as the SSH
tunnel. Change `/var/tmp/toyi_solivea` (`R=` in the setup scripts, paths in `restart_ditto.sh`, `serve_public.sh`,
`ditto_server.py`) if you set up a box under your own user.

### C. Alternative: share a whole media server (`ops/share.sh`)

`pipeline/ops/share.sh` puts your *media server* (voice plus face) behind a Cloudflare tunnel, with its own
token in `pipeline/.media_token`. Teammates then need no Mistral key, but every turn spends yours.

- It prints a demo link `https://<random>.trycloudflare.com/?token=…`, plus `MEDIA_URL`/`VITE_MEDIA_TOKEN` for
  `frontend/.env.local`.
- It needs `cloudflared` on the laptop. Download `cloudflared-linux-amd64` from
  https://github.com/cloudflare/cloudflared/releases and put it on PATH; on macOS, `brew install cloudflared`.
- Voice starts ~1.2-1.4 s after speak() through it.

## Use it from the app (`frontend/`)

Media server endpoints:
- `GET /media/patients` and `GET /media/status`
- `WS /ws/patient?patient=<id>&token=<token>`
- static `/faces` and `/idle`

The `token` is only needed when the server runs with `MEDIA_TOKEN`, as `share.sh` does.

Proxy them in `frontend/vite.config.js`. The app backend stays on :8000; the media server is either local or
the host's shared URL:

```js
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const media = loadEnv(mode, process.cwd(), '').MEDIA_URL || 'http://localhost:8100'
  const http = { target: media, changeOrigin: true }
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        '/api': 'http://localhost:8000',
        '/media': http, '/faces': http, '/idle': http,
        '/ws': { target: media.replace(/^http/, 'ws'), ws: true, changeOrigin: true },
      },
    },
  }
})
```

`frontend/.env.local` (git-ignored; values printed by `share.sh`):

```
MEDIA_URL=https://<random>.trycloudflare.com
VITE_MEDIA_TOKEN=<token>
```

`web/src/lib/patientClient.ts` and `studentEmotion.ts` have no React dependency and Vite compiles `.ts` inside a JS
project as is. Copy them into the app or import them by relative path, together with `web/src/components/*.tsx` if you
want the ready-made React parts:

```ts
const p = usePatient('mark')                  // or: new PatientClient('ws://host/ws/patient?patient=mark')
await p.client.unlockAudio()                  // once, inside a click handler (browser autoplay rule)
p.client.speak([{ text, emotion: 'anxious' }])                            // one turn
p.client.speak([{ text: s1, emotion: 'sad' }], { turn: 7, final: false })  // sentence streaming from the LLM:
p.client.speak([{ text: s2, emotion: 'sad' }], { turn: 7, final: true })   // same turn, one face
p.client.interrupt()                          // student barged in
<PatientAvatar client={p.client} faceUrl={p.faceUrl} idleUrl={p.idleUrl} speaking={p.speaking} />
<StudentEmotionPanel enabled onChange={(r) => /* r.state, r.eyeContact -> LLM context / feedback */} />
```

- Plug-in point in the app: `frontend/src/screens/TalkScreen.jsx` currently voices replies with the browser's
  `speechSynthesis` in its local `speak(text, { onStart, onEnd })`. Replace that with `client.speak(...)`, and drive
  `onStart`/`onEnd` from the client's `speaking` event. The patient reply then needs an emotion, for example from the
  backend's `/turn` response.
- The turn's face and Ditto emotion come from its first segment. Later segments only change the voice tag.
- Late segments for an interrupted or finished turn are dropped.
- Emotion names: the ground set plus the scenario's extras. Unknown names fall back to `neutral`.
- **Student emotion** (`StudentEmotion` / `<StudentEmotionPanel>`):
  - **States:** `calm`, `smiling`, `sad`, `anxious`, `surprised`, `frustrated`, plus `calibrating` and `no_face`; `eyeContact` separately.
  - **How:** MediaPipe in the browser finds the face. Only a 224 px face crop goes to the media server's `/media/fer` (~6/s), which runs
    the trained 8-class classifier. The media server is normally on the same laptop, so no image leaves the machine.
  - **Calibration:** the first ~2.5 s of the student's *resting* face are the baseline, because resting faces differ (a stern face reads
    ~70% "anger" at rest). The state is the emotion that rose most above that baseline. Ask the student to look at the screen
    neutrally at the start, and call `recalibrate()` (button in the panel) after they move or the lighting changes.
  - **Lag:** about 1.5-2 s by design (smoothing + debounce).
  - **Checked** with labelled faces through a fake camera: 10 of 10 expressions right across two faces. "Anxious" faces read as `sad`;
    the model rarely separates worry from sadness.
  - **Fallback:** if `/media/fer` is unreachable, it switches to cruder MediaPipe blendshape rules. `reading.source` and the panel say so.
  - **For tuning:** `reading.probs` has the raw 8-class output, and `reading.delta` the change from the resting face.
- `PatientClient` takes the token from `?token=` in the page URL or from `VITE_MEDIA_TOKEN`.
- A rejected token is reported through the `error` event, and the client stops retrying.

## Characters (add a patient from one photo)

Every media server can add characters to the shared renderer. Media servers sync with the renderer whenever
they (re)connect, or on `POST /media/sync`, so a character added by one teammate shows up for everyone.

```bash
# 1. create the patient (voice ids: see the Voxtral voice table; Rob/James/Sheila/Margaret/David/Mary in the demo)
curl -X POST localhost:8100/media/patients -H 'Content-Type: application/json' \
     -d '{"id": "ruth", "name": "Ruth", "voice_id": "voice_447", "default_emotion": "neutral"}'
# 2. upload a neutral face: any photo (close-up, portrait, wide video frame); the face is found, straightened, cropped
curl -X PUT --data-binary @photo.jpg localhost:8100/media/patients/ruth/faces/neutral
#  -> {"face_url": "/faces/ruth/neutral.png", "renderer": "ok", "normalize": {...}}
# optional: more expressions (other emotions fall back to neutral; Ditto still adds the expression)
curl -X PUT --data-binary @ruth_sad.png "localhost:8100/media/patients/ruth/faces/sad?normalize_photo=false"
```

The demo page has the same flow under "+ add character".

- Errors are explicit: no or several faces → 422; the renderer can't track the face → `"renderer": "refused: …"`.
- Ids and emotion names are `[a-z0-9_-]{1,32}`. The renderer holds at most 40 patients.
- New characters have no idle loop, so a still image shows between turns. Bake one with `render/bake_idle.py`.
- Better results come from a clean studio portrait plus per-emotion images: see "New patient (offline, best quality)".
- The scenario JSON written by `POST /media/patients` only holds the fields the media server needs (name, voice,
  emotions). Commit it together with the faces if the patient should stay in the repo.

Renderer messages behind this: `put_face`, `put_meta`, `get_face`, and `faces` (with metadata). See the docstring of
`render/ditto_server.py`.

## Voices (ElevenLabs, Voxtral fallback)

With `ELEVENLABS_API_KEY` in `.env`, patients speak with **ElevenLabs**; otherwise with Mistral **Voxtral**.

- **Per patient:** the voice is stored in the scenario, `"voice": {"provider": "elevenlabs", "id": "<voice id>",
  "model": "eleven_v3"}`. The old `"voice_id"` stays as the Voxtral fallback.
- **Defaults:** Markus = Chris, Mark = Eric, Ruth = Matilda (all v3).
- **Models** (measured first audio from the media server):

  | Model | First audio | Emotion |
  |---|---|---|
  | `eleven_v3` | 0.6-0.8 s | most expressive; performs audio tags mapped from the patient emotion (anxious → `[nervous]`, sad → `[sad]`, pain → `[pained]`, ...). Checked by transcribing the output: tags are performed, never read aloud |
  | `eleven_flash_v2_5` | ~0.32 s | fastest; no tags, emotion only from the wording |
  | Voxtral (fallback) | ~0.4 s | its own emotion tags |

- **Fallback:** if ElevenLabs fails before any audio (quota used up, bad voice, network), the sentence is
  spoken with Voxtral instead, so the patient never goes silent. Tested with a non-existent voice id.
- **Library voices:** any voice from the public ElevenLabs voice library works without adding it to the account.
  Paste its id or `elevenlabs.io/voices/<id>` link into the picker's "add" field, or call
  `POST /media/voices {"url": "..."}`. It's stored in `pipeline/voices.json`, shared through git. Added so far:
  John Jay (mature Midwest American male).
- **Choosing a voice:** the demo page has a picker (all ElevenLabs voices on the account plus the Voxtral
  presets, the model, *preview*, *save for patient*, remaining ElevenLabs characters).
- **API:**
  - `GET /media/voices`
  - `POST /media/patients {"id", "voice": {...}}` saves the voice.
  - WebSocket `{"type": "voice", "voice": {...}}` or `client.setVoice(voice)` overrides it for the current
    session only.
- The talk screen needs no change: it uses whatever voice is saved for the patient.
- **Quota:** the current ElevenLabs key is pay-as-you-go with a 10,000-character limit, roughly 50-100
  patient replies. When it runs out, the Voxtral fallback takes over.
- **Saved voices don't sync between teammates.** They're stored per media server. Sync only pulls patients
  someone doesn't have yet, so each teammate picks or saves their own.

## Expression changes (smooth transitions)

**Morph mode (default on the renderer; `DITTO_MORPH=0` turns it off):**
- **One photo animated:** the renderer always animates the patient's `neutral.png`. Each emotion is a keypoint
  offset that Ditto extracts from that emotion's photo (brows, eyes, mouth corners).
- **Continuous changes:** a new emotion eases from the previous one over 0.6 s, so the face changes shape
  instead of crossfading between two photos. The old crossfade looked like a double exposure for very
  different expressions (relieved → pain), with mismatched shoulders.
- **Mid-sentence changes work too:** a later sentence of the same reply with another emotion morphs the face
  during the reply. The browser gets `turn_face`, and the idle loop afterwards matches.
- **Idle loops** are rendered the same way, so idle and live faces match exactly. Between replies the face keeps
  the last emotion; it doesn't reset to neutral.
- **Expression strength:** an offset extracted from a photo comes out weaker than the photo. At rest it's all
  there is, so the face looked almost neutral whenever he wasn't speaking. It's now boosted 1.7× at rest and
  1.15× while talking (Ditto's own emotion motion adds the rest). The two blend smoothly through the lip gate's
  voice activity. Tune with `DITTO_EXPR_GAIN_REST` / `DITTO_EXPR_GAIN_TALK` on the box.
- **Trade-off:** expressions are a bit milder than the photos (wrinkles and skin colour don't transfer, only
  geometry). Identity, framing and body stay the same across every emotion.
- **Measured** in the talk-screen code (anxious → sad → relieved → pain, Chrome screencast): largest jump at
  the start of a reply 11.6-13.2 → ≤5.1. The page also keeps the idle loop playing until the first live frame
  is drawn, so the emotion's still photo never flashes in between.

**Underneath (unchanged):**

`AvatarStage` (`web/src/lib/avatarStage.ts`, framework-free) shows the still image, idle loop and live frames
in one box. Both the demo's `<PatientAvatar>` and the talk screen's `PatientView` use it.

- **Timing:** a new emotion's face is staged and appears when the patient starts *speaking* it. Before, it
  appeared the moment the reply was sent, about 1 s early.
- **Dissolve:** every visible change cross-fades over 350 ms: idle → live, live → idle, and one expression to
  the next. Idle videos are preloaded and swapped in, never re-created mid-transition.
- **Alignment matters:** a dissolve only looks like a change of expression if the expression images line up.
  `avatar/align_set.py <dir>` aligns every expression image to `neutral.png` on landmarks that don't move with
  expression (eye corners, nose bridge, nose tip). Markus's separately generated images were up to ~26 px
  apart, which showed as a doubled shoulder outline; aligned, they're within 1-3 px. Run it after adding
  expression images, then re-bake the idle loops.
- **Measured** with Chrome's screencast during an anxious → sad reply:

  | | Largest single-frame change |
  |---|---|
  | hard cut | 19.5 (the whole change in one frame) |
  | dissolve | 4.7 |
  | dissolve + aligned faces | 3.7 (no doubled outline) |

- **Still per turn:** a turn's face is fixed by its first segment, so the expression changes between replies,
  not mid-sentence.
- `?fade=<ms>` on the demo page changes the dissolve length (`?fade=0` = hard cuts, for comparison).

## Head pose and gaze

Head turn, tilt, nod and gaze run inside Ditto, so they stay in sync with the lip movement.

```ts
p.client.speak([{ text, emotion: 'sad' }], { pose: 'look_down' })        // hold a pose while speaking
p.client.gesture('nod', { seconds: 2 })                                  // silent move, e.g. while the student talks
p.client.gesture([{ t: 0, yaw: -20, gaze_x: -15 }, { t: 1.5, yaw: 0, gaze_x: 0 }], { seconds: 2 })  // keyframes
p.client.setPose('tilt_right')  /  p.client.setPose({ yaw: 10, roll: -6 })   // live, during the current turn
```

| Preset | What |
|---|---|
| `nod`, `shake` | rhythmic yes / no |
| `look_away_left`, `look_away_right` | head and eyes turn away (avoidance, thinking) |
| `look_down`, `look_up` | head and eyes down / up |
| `avoid_eye_contact` | eyes only, head stays |
| `tilt_left`, `tilt_right`, `lean_in` | head tilt / slight forward lean |
| `neutral` | back to centre |

- Fields are in degrees, as the viewer sees them: `yaw` (+ head to the viewer's right, max 35), `pitch`
  (+ chin down, 25), `roll` (+ tilt to the viewer's right, 25), `gaze_x` (+ eyes to the viewer's right, 30) and
  `gaze_y` (+ eyes up, 25; down is capped at −15, because further reads as closed eyes). `GET /media/presets`
  lists them.
- Turning only the head keeps the eyes on the camera (Ditto's gaze correction). To look away, add gaze in the
  same direction, as the presets do.
- Changes ease in over ~0.2 s.
- Live `setPose` affects frames that haven't been rendered yet. Rendering runs ahead of playback by about the
  length of the TTS audio already received, so for exact timing, pass the pose with `speak`/`gesture`.
- A gesture is a silent turn: it interrupts whatever the patient is saying.
- Checked by measuring landmarks on rendered frames: tilt reaches ±12-13° and eases back, and the nod shows two
  down-up cycles.
- **Sharpness:** Ditto animates by warping one photo, so its output is softer than the photo, and softer the further
  the head turns. Measured by Laplacian variance on the face: 46 at rest, 28 at 30° yaw, against 127 for the photo.
  The renderer now sharpens every frame, more strongly the further the head is turned, and encodes JPEG at
  quality 92. That gives 100-115 at every pose, at 41 fps and ~43 KB/frame (~8.6 Mbit/s while talking).
  Tune with `ditto_server.py --sharpen` (0 = off) and `--jpeg-q`.
- Presets keep head angles moderate (yaw 18°, pitch 11°, roll 11°) and let the eyes carry the rest of the
  look. Past ~25° yaw, the far side of the face starts to look painted-on even when sharpened.
- **Mouth at rest:** Ditto's speech model keeps the lips slightly parted in silence, so the mouth started open
  and hung open in pauses.
  - **Fix:** a per-frame voice-activity gate from the utterance audio pulls only the lip keypoints back to the
    photo's closed mouth in silence. It opens 40 ms before a sound and closes 120 ms after.
  - **Also fixed:** Ditto's own `ctrl_vad` computed a lip mask but blended the whole face, which would also
    freeze blinks and emotion in pauses.
  - **Measured on Markus:** first frames 0.044 → 0.001 (lip gap / face height); pauses 0.012 → 0.002; speech
    unchanged (0.058). Mouth/loudness correlation went from 0.55 to 0.61.
  - Idle loops were re-baked with it, so the face between turns also has a closed mouth.
  - `--no-lip-gate` turns it off.
- **Face restoration (on by default on the box):** GFPGAN v1.4 (Apache-2.0) re-synthesizes eye, skin and hair
  detail on every frame, after Ditto. Higher-resolution source photos alone don't help the face, because Ditto
  always renders the face region through a 512 px decoder (about 220 px of face height); this is the "upscale"
  step.
  - **Blend weight 0.5:** at full strength it smooths expression wrinkles (an anxious forehead goes flat), so
    half keeps the emotion readable.
  - **Settings live in files on the box:** `$R/.ditto_restore` (0 = off) and `$R/.ditto_steps` (motion-model
    diffusion steps, 6). Both are read by `restart_ditto.sh`.
  - **Speed:** about 17 ms per frame. It's GFPGAN's network in bfloat16, with landmarks detected every 3rd
    frame and a fast paste-back, on 2 worker threads. fp16 makes GFPGAN output a flat brown face, so the
    renderer self-tests at startup and falls back to fp32. A per-frame guard also sends Ditto's own frame if
    a restoration looks broken.
  - **Measured on the 5090 (in-process):**

    | | fps |
    |---|---|
    | restoration off, 10 steps | 39 |
    | restoration on, 10 steps | 27 |
    | restoration on, 6 steps | 30 |

    Lip-sync at 6 steps: mouth-opening vs. loudness correlation 0.63, against 0.61 at 10 steps.
  - Through the public tunnel: first frame ~0.55 s, smooth playback.
  - The SSH tunnel via halle topped out at ~27 fps of frames in one test; the Cloudflare URL delivered 40, so
    prefer the public `DITTO_URL` even on the box owner's laptop.

## New patient (offline, best quality)

```bash
# on the image box (ops/setup_image_box.sh), from /var/tmp/toyi_solivea/pipeline/avatar
python gen_portraits.py variants --scenario ../scenarios/<id>.json --out ../../out/<id> --base photo.jpg --restyle
#   any photo works: close-up, portrait, or a wide frame (face is found, straightened, cropped).
#   --restyle re-renders it as a clean studio portrait; use it for tight crops and busy backgrounds.
# no photo? generate candidates from the scenario's "appearance" and pick one as --base:
python gen_portraits.py base --scenario ../scenarios/<id>.json --out ../../out/<id> --n 4
```

Then:
1. Copy `out/<id>/*.png` (minus `normalized.png`) to `pipeline/assets/faces/<id>/`.
2. Sync the box and run `restart_ditto.sh`.
3. Stop the media server and run `render/bake_idle.py --patient <id>`.

## Known limits

- One utterance renders at a time, and the latest speaker wins. Run `bake_idle.py` / `eval_render.py` while nobody else is talking to the patient.
- Voxtral TTS returns HTTP 500 for many short lines (under ~40 chars) with an emotion tag such as `anxious`. It's not a rate limit: the
  responses are 500 "Service unavailable", not 429, and untagged requests at the same pace never fail. `server/tts.py` races a tagged and
  an untagged request for short lines and uses the tagged one when it works, so no latency is added. Short lines may then come out
  without the explicit tag.
- The public renderer runs from the box owner's lab account. Check that this fits TUM's rules for the lab machines, and stop it when
  not needed (`serve_public.sh stop`).
- The lab boxes are shared student PCs, reachable only via `halle`. Check `nvidia-smi` before using one, and stop your renderer when done (it holds ~7 GB of GPU memory).
- There is no hosted backup: Simli needs ~4 h per face build and the free plan has none left. If the lab box is unavailable, the fallback is voice plus still image.
- Student emotion was checked on generated faces through a fake camera, not yet on real webcams across people and lighting.
  If a state fires too easily or too rarely, tune `threshold` (default 0.15) in `StudentEmotion`'s options.
- `ops/setup_render_box.sh` captures the hand-built setup, but hasn't been run on a fresh box yet.
