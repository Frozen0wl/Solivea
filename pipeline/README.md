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
                                                      webcam -> MediaPipe blendshapes, calibrated to the student's resting
                                                      face -> calm / smiling / concerned / tense / surprised + eye contact
                                                      (runs in the browser, no video leaves the device)
```

Models: [Ditto](https://github.com/antgroup/ditto-talkinghead) (Apache-2.0) for lip-sync,
[FLUX.2-klein-4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) (Apache-2.0) for portraits,
Mistral `voxtral-mini-tts-3-0` for the voice, MediaPipe Face Landmarker for the webcam.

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
| `render/ditto_server.py` | 5090 box | Ditto streaming renderer over WebSocket (one client at a time) |
| `render/restart_ditto.sh` | 5090 box | (re)start it, link faces |
| `render/bake_idle.py`, `eval_render.py`, `test_client.py` | laptop | idle loops; renderer checks (A/V offset, interrupt, all faces); latency probe |
| `server/app.py` | laptop | FastAPI media server: TTS, renderer link, browser WebSocket, demo page (port **8100**) |
| `server/smoke.py` | laptop | headless end-to-end check |
| `web/` | browser | `PatientClient` (sync/playback), `<PatientAvatar>`, `StudentEmotion` + demo page |
| `ops/` | | lab-box setup scripts (pinned), self-healing tunnel |

## Run it

Needs: `.env` in the repo root with `MISTRAL_API_KEY`; SSH access to the TUM lab machines through `halle`
(`ssh nc-9-3-3` must work). Pick a free 5090 first: `nvidia-smi` on `nc-9-*`.

```bash
# 0. once per machine
#    GPU box: see the header of ops/setup_render_box.sh (installs into /var/tmp, ~20 GB)
uv venv -p 3.12 pipeline/.venv && uv pip install -p pipeline/.venv/bin/python -r pipeline/requirements.txt
(cd pipeline/web && npm install && npm run build)

# 1. renderer on the box (faces come from pipeline/assets/faces)
rsync -a --exclude .venv --exclude node_modules --exclude web pipeline/ nc-9-3-3:/var/tmp/toyi_solivea/pipeline/
ssh nc-9-3-3 'bash /var/tmp/toyi_solivea/pipeline/render/restart_ditto.sh'      # "[ditto] serving" when ready

# 2. tunnel + media server on the laptop
pipeline/ops/tunnel.sh nc-9-3-3 &
cd pipeline && .venv/bin/uvicorn server.app:app --port 8100
# demo page: http://localhost:8100   (UI dev: cd web && npm run dev -> :5173, proxies to :8100)
# headless check: .venv/bin/python -m server.smoke
```

Without the lab box everything still runs; the page shows "renderer down" and the patient talks with a still image.
Change `/var/tmp/toyi_solivea` (`R=` in the setup scripts, paths in `restart_ditto.sh`/`ditto_server.py`) if you
set up a box under your own user.

## Use it from the app (`frontend/`)

Media server endpoints: `GET /media/patients`, `GET /media/status`, `WS /ws/patient?patient=<id>`, static `/faces`, `/idle`.
Add to `frontend/vite.config.js` next to the `/api` proxy (the app backend stays on :8000):

```js
'/media': 'http://localhost:8100',
'/faces': 'http://localhost:8100',
'/idle': 'http://localhost:8100',
'/ws': { target: 'ws://localhost:8100', ws: true },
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

- The turn's face and Ditto emotion come from its first segment. Later segments only change the voice tag.
- Late segments for an interrupted or finished turn are dropped.
- Emotion names: the ground set plus the scenario's extras. Unknown names fall back to `neutral`.
- Student emotion needs ~2.5 s of a resting face to calibrate (state `calibrating`), then lags ~2 s by design (smoothing + debounce).
- `recalibrate()` resets it after the student moves or the lighting changes.
- "sad" is not offered for the student: MediaPipe's brow/frown blendshapes barely move even on clearly sad faces.

## New patient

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

- The renderer serves one client at a time. Stop the media server before `bake_idle.py` / `eval_render.py` / `test_client.py`.
- The lab boxes are shared student PCs, reachable only via `halle`. Check `nvidia-smi` before using one, and stop your renderer when done (it holds ~7 GB of GPU memory).
- There is no hosted backup: Simli needs ~4 h per face build and the free plan has none left. If the lab box is unavailable, the fallback is voice plus still image.
- Webcam thresholds were checked on test faces fed as a fake camera, not on a real webcam yet. Expect to tune `rawScores()` in `studentEmotion.ts` on the demo laptop.
- `ops/setup_render_box.sh` captures the hand-built setup, but hasn't been run on a fresh box yet.
