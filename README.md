# Solivea

HackaTUM 2026, Avelios challenge **VIP – Virtual Interview Patient**: a virtual patient that medical students can talk to, to practise history-taking and breaking bad news.

## Repo

| Path | What | Run |
|---|---|---|
| `frontend/` | web app (React + Vite): home, history, stats | `cd frontend && npm install && npm run dev` → http://localhost:5173 |
| `backend/` | app API (FastAPI): `/api/health`, `/api/history`, `/api/stats` (mock data for now) | `cd backend && uv run uvicorn main:app --port 8000` |
| `pipeline/` | patient media layer: photo → avatar, emotional voice + live lip-synced face, student webcam emotion | see [pipeline/README.md](pipeline/README.md); media server on port 8100 |
| `presentation/` | pitch deck (`intro.html`): filmed intro, Retry, the live demo embedded and signed in, the proof slide (patient eval numbers), the name reveal; the older pitch slides follow as Q&A backup | `python3 presentation/serve.py` → http://127.0.0.1:8200 (needs `DEMO_PASSWORD` in `.env`) |
| `Avelios_Presentation.pdf` | challenge brief | |
| `Düsseldorf Fälle.docx (1).pdf`, `GERD Paktin Protokoll.pdf`, `TVT- 2026 PAKTIN..pdf` | case material | |
| `Boltzmannstraße 3.txt` | team meeting transcript (German) | |

Ports: frontend 5173, backend 8000, media server 8100. The Ditto renderer runs on 8765 on a TUM lab GPU and is reached through an SSH tunnel.

### Using the patient without lab access

Only the box owner needs a TUM lab login. They run the Ditto renderer on a lab GPU and expose **only the
renderer** through a Cloudflare tunnel on the box, with a token (`pipeline/render/serve_public.sh`). That prints
one line to send to the team privately:

```
DITTO_URL=wss://<random>.trycloudflare.com/?token=<token>
```

Everyone else:
1. Put `MISTRAL_API_KEY` and that `DITTO_URL` in `.env` in the repo root.
2. Run the media server: `cd pipeline && .venv/bin/uvicorn server.app:app --port 8100`. The voice is generated
   locally with your own key, and the face comes from the box.
3. Try the patient at http://localhost:8100. For the app, add the proxy entries from
   [pipeline/README.md](pipeline/README.md#use-it-from-the-app-frontend) to `frontend/vite.config.js`.

Add more patients from one photo (`POST /media/patients` + `PUT /media/patients/{id}/faces/neutral`, or the demo page's "+ add character"). Characters are shared through the renderer. Control head and eyes with `speak(..., { pose })`, `gesture('nod')` and `setPose(...)`. Without `DITTO_URL` everything works except the live face (still image instead). Several people can be connected
at once; the latest speaker gets the face. Details: [pipeline/README.md](pipeline/README.md#run-it).


## Patient media pipeline in one paragraph

A portrait or a frame from a video goes in. It's turned into a set of expression images, one per emotion: neutral, anxious, sad, pain, frustrated, relieved, plus per-case extras. At run time the app calls `speak([{text, emotion}])`. Mistral Voxtral TTS speaks the line with that emotion, and Ditto on a lab RTX 5090 animates the matching face in sync. The first sound arrives in about 1 s, with video locked to it. Between turns the patient idles (blinks, small head motion). If the GPU box is unreachable, the patient keeps talking with a still image. The student's webcam is read locally, by a trained expression classifier calibrated to their resting face (calm / smiling / sad / anxious / surprised / frustrated, plus eye contact), as input for the patient's reactions and the feedback.

Demo page: open the host's shared link, or start the media server yourself (`pipeline/README.md` → "Run it") and open http://localhost:8100.

## Secrets

Put API keys in `.env` in the repo root (git-ignored):

```
MISTRAL_API_KEY=...
DITTO_URL=wss://...trycloudflare.com/?token=...   # from the box owner; omit = no live face
SIMLI_API_KEY=...      # optional, unused (no face builds left on the free plan)
OPENAI_API_KEY=...     # optional, unused by the pipeline
DEMO_PASSWORD=...      # pitch deck: the hosted site's gate password, so the embedded demo signs in
```

Never commit `.env`. Keep `DITTO_URL` (it contains the renderer token) and share tokens out of public channels.
