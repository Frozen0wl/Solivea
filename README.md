# Solivea

HackaTUM 2026, Avelios challenge **VIP – Virtual Interview Patient**: a virtual patient that medical students can talk to, to practise history-taking and breaking bad news.

## Repo

| Path | What | Run |
|---|---|---|
| `frontend/` | web app (React + Vite): home, history, stats | `cd frontend && npm install && npm run dev` → http://localhost:5173 |
| `backend/` | app API (FastAPI): `/api/health`, `/api/history`, `/api/stats` (mock data for now) | `cd backend && uv run uvicorn main:app --port 8000` |
| `pipeline/` | patient media layer: photo → avatar, emotional voice + live lip-synced face, student webcam emotion | see [pipeline/README.md](pipeline/README.md); media server on port 8100 |
| `Avelios_Presentation.pdf` | challenge brief | |
| `Düsseldorf Fälle.docx (1).pdf`, `GERD Paktin Protokoll.pdf`, `TVT- 2026 PAKTIN..pdf` | case material | |
| `Boltzmannstraße 3.txt` | team meeting transcript (German) | |

Ports: frontend 5173, backend 8000, media server 8100. The Ditto renderer runs on 8765 on a TUM lab GPU and is reached through an SSH tunnel.

### Using the patient without lab access

Only one person, the **host**, needs the GPU: a TUM lab 5090 reached with their lab login. The host runs
`pipeline/ops/share.sh`, which puts the media server behind a Cloudflare tunnel with an access token and prints
a link. Everyone else:

- **Try the patient:** open the printed `https://….trycloudflare.com/?token=…` link.
- **Build the frontend against it:** put the printed `MEDIA_URL` and `VITE_MEDIA_TOKEN` into `frontend/.env.local`,
  and add the proxy entries from [pipeline/README.md](pipeline/README.md#use-it-from-the-app-frontend).
- **Work offline:** run the media server locally with only a `MISTRAL_API_KEY`. The patient talks with a still
  image instead of the live face.


## Patient media pipeline in one paragraph

A portrait or a frame from a video goes in. It's turned into a set of expression images, one per emotion: neutral, anxious, sad, pain, frustrated, relieved, plus per-case extras. At run time the app calls `speak([{text, emotion}])`. Mistral Voxtral TTS speaks the line with that emotion, and Ditto on a lab RTX 5090 animates the matching face in sync. The first sound arrives in about 1 s, with video locked to it. Between turns the patient idles (blinks, small head motion). If the GPU box is unreachable, the patient keeps talking with a still image. In the browser, the student's webcam is read locally (calm / smiling / concerned / tense / surprised, plus eye contact) as input for the patient's reactions and the feedback.

Demo page: open the host's shared link, or start the media server yourself (`pipeline/README.md` → "Run it") and open http://localhost:8100.

## Secrets

Put API keys in `.env` in the repo root (git-ignored):

```
MISTRAL_API_KEY=...
SIMLI_API_KEY=...      # optional, unused (no face builds left on the free plan)
OPENAI_API_KEY=...     # optional, unused by the pipeline
```

Never commit `.env`. Don't post the share token in public channels: anyone holding it can spend the Mistral credits.
