# PrintStudio

**Customer photo or idea → designed → 3D model → print-ready multi-colour file.**
A self-hosted app for small 3D-print-on-demand shops (Etsy, your own store). Built by Dassjay Labs.

For each step of the pipeline you pick a **cloud API** (best quality) or a **local open-source model**
(free, private, your GPU). The two can be mixed. Steps you haven't set up are greyed out.

| Step | Cloud | Local / no-AI |
|---|---|---|
| ① Order brief + IP screening | Claude | Use the order text as the prompt |
| ② Design images | Gemini "Nano Banana" (Pro / 2.1) | SDXL (GPU worker) · customer photo as-is |
| ③ Image → 3D | Tripo v3.5 (textured, very detailed) | Hunyuan3D-2 shape + Hunyuan paint texture (GPU worker) |
| ④ Print-readiness gate | always local: makes the model solid, watertight, scaled, and flat-based, then checks for thin features | |
| ⑤ Multi-colour | always local: up to 4 filaments from the design (3MF with painted regions) | |
| ⑥ Slicing | always local: PrusaSlicer CLI → G-code + 3MF project | |
| ⑦ Visual QA | Claude inspects renders of what will be printed | skip |

Also included: **photo lithophanes**, and **exact-size parts**: CadQuery templates, or Claude writes CAD code from a description.

### What you get
- **Order management:** customer, channel (Etsy and others), order number, price, notes, and a lifecycle: designing → pick design → building → ready → printing → shipped → delivered. Search and filters, plus a dashboard with order value and API spend.
- **Switch cloud or local in one click:** presets **☁️ All cloud · ⚖️ Hybrid · 🖥️ Fully local · 📷 Photo → local 3D**, a saved default per step, a per-order override, and free connection tests.
- **Background processing:** a separate **runner** service works through a durable Postgres queue. Close the browser and it keeps going. If it crashes or restarts, it resumes where it stopped. Paid cloud jobs are checkpointed, so a retry **never pays twice**.
- **Cost tracking:** every paid API call is recorded on its order: Claude by actual tokens, the others as estimates.
- **REST API** with a bearer token at `/api/docs`, for connecting your store or scripts.
- **Optional login**, health checks, log rotation, memory limits, **backups**, database **migrations**, and tests with CI.

## Quick start (Docker)

```bash
git clone https://github.com/dassjaylabs/printstudio && cd printstudio
cp .env.example .env          # add whichever API keys you have (all optional)
docker compose up -d --build
open http://localhost:7860
```

- Requirements: Docker. Give Docker at least **8 GB of memory**: Tripo models are about 5M triangles.
- Your data: `./data` (orders) and the `pgdata` volume (database). Both survive `docker compose down`.
  `docker compose down -v` deletes the database.
- **⚙️ Settings tab:** pick presets and defaults, see which providers are ready, and test connections.
- Day to day: `make up` · `make logs` · `make backup` · `make update` (pulls and migrates automatically) · `make test`

### Architecture
```
 browser ──► app (FastAPI + Gradio UI + REST API) ──┐
                                                    ├──► Postgres (orders, task queue, settings)
            runner (task queue: brief, designs, ────┘          ▲
            3D, repair, colours, slicing)                       │
                 │  cloud: Claude · Gemini · Tripo               ./data/jobs (files)
                 └─ local: GPU worker (Mac native / NVIDIA container)
```

### API keys (`.env`)

| Key | Get it at | Used for |
|---|---|---|
| `ANTHROPIC_API_KEY` | console.anthropic.com | brief, IP check, QA, custom CAD parts |
| `TRIPO_API_KEY` | platform.tripo3d.ai (API credits are separate from web credits) | image → 3D (~120 credits per model) |
| `GEMINI_API_KEY` | aistudio.google.com | design images |
| or Vertex AI | service account with *Vertex AI User* → `secrets/gcp-service-account.json`, plus `GOOGLE_APPLICATION_CREDENTIALS=/secrets/gcp-service-account.json` and `GOOGLE_CLOUD_PROJECT` | design images |

## Local models

Local models run in a separate **GPU worker** (`worker/`). The app calls it over HTTP (`LOCAL_WORKER_URL`).

### Apple Silicon (M1–M5)
Docker on macOS **can't use the Mac GPU**, so the worker runs natively next to the Docker app:

```bash
./scripts/setup_worker_mac.sh --texture   # one-time: ~40 GB of models; --texture needs Xcode
./scripts/start_worker_mac.sh             # serves http://127.0.0.1:8765
./scripts/install_worker_service_mac.sh   # optional: auto-start at login, restart on crash
```
Keep `LOCAL_WORKER_URL=http://host.docker.internal:8765` in `.env`.
Shape generation takes about 1–2 min on MPS. Texture painting (MLX port) takes about 2–4 min and peaks around 40–55 GB of unified memory, so 64 GB is recommended.

### NVIDIA (Linux / WSL2)
```bash
# .env: LOCAL_WORKER_URL=http://worker:8765
docker compose --profile gpu up -d --build
```
Needs the NVIDIA Container Toolkit and about 24 GB of VRAM for texturing.

### No GPU?
Use the cloud providers. Repair, colours, and slicing run on any CPU.

## Running without Docker
```bash
python3.11 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
# install PrusaSlicer (or set PRUSA_SLICER=/path/to/prusa-slicer)
set -a; source .env; set +a; python -m printstudio     # SQLite in ./data when DATABASE_URL is unset
```

## Printing the result

- **Multi-colour:** open `print_color.3mf` in your printer's slicer (Anycubic SlicerNext, OrcaSlicer, Bambu Studio, PrusaSlicer), choose your printer, and load filaments in the slot order shown.
- **Single colour:** open `print.3mf`.
- `print.gcode` comes from a **generic** profile. It's for estimates, so don't send it to a printer blind.
- Printer profiles are in `profiles/*.ini` (PrusaSlicer format). Add your own and they appear in the UI.

## Project layout
```
printstudio/            app (Gradio UI, DB, pipeline)
  providers/            claude, gemini, tripo, local (GPU worker client)
  pipeline/             repair gate, multicolour, slicer, lithophane, CAD, renders
worker/                 local GPU worker (Hunyuan3D-2, SDXL, MLX/CUDA texture)
profiles/               PrusaSlicer profiles
docker/                 Dockerfiles (app: CPU; gpu: CUDA worker)
scripts/                Mac worker setup, import of old job folders
```

## REST API
Set `API_TOKEN` in `.env`, then see the interactive docs at `/api/docs`.
```bash
curl -H "Authorization: Bearer $API_TOKEN" -F text="corgi figurine, red collar" -F photo=@dog.jpg \
     -F preset=cloud -F channel=Etsy -F external_id=3141 http://localhost:7860/api/orders
# then: POST /api/orders/{id}/designs, POST /api/orders/{id}/build, GET /api/orders/{id}, files under /api/orders/{id}/files/
```

## Backups
`./scripts/backup.sh` writes the database and order files to `./backups/<time>/`. `./scripts/restore.sh backups/<time>` restores them.
Backups contain customer data and are git-ignored.

## Security notes
- Set `ADMIN_PASSWORD` to require a login. Without it the UI is open, which is fine only on `127.0.0.1`, the default.
  To expose the app, put HTTPS (a reverse proxy) in front as well.
- Keys stay in `.env` and `secrets/`, which are git-ignored.
- Free-form CAD runs model-written CadQuery code in a subprocess inside the container.

## Licenses
This project's code is [MIT](LICENSE). Models and tools it downloads have their **own licenses**. Read
[THIRD_PARTY.md](THIRD_PARTY.md) before selling prints. In particular, the Tencent Hunyuan 3D 2.0 Community License
excludes the EU, UK and South Korea and has usage limits.
