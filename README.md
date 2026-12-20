<<<<<<< HEAD
# CreatorAI — scene-to-scene video production

CreatorAI uses hosted API providers for scripts, storyboards, scene-specific drawing programs, and narration. The browser UI and API routes are blocked until `OPENROUTER_API_KEY` is configured. `GROQ_API_KEY` is an optional additional hosted text provider. If hosted generation fails, the job reports the provider error instead of switching to a local model or generic storyboard.

The generated drawing programs are validated and rendered frame by frame with Python/Pillow. FFmpeg encodes and assembles the MP4 locally; rendering and encoding do not require a hosted video-generation service.

## Requirements

- Python 3.9 or newer
- `OPENROUTER_API_KEY` in `.env` (required for app access and narration)
- `GROQ_API_KEY` in `.env` (optional additional text provider)
- Internet access for hosted API calls and browser ESM/font imports
- FFmpeg is provisioned through `imageio-ffmpeg` when Python dependencies are installed

## Run locally

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Add your API keys to `.env`. Keep `TEXT_PROVIDER=auto` to try Groq and then OpenRouter, or select `groq` / `openrouter`. `OPENROUTER_API_KEY` is still required even when Groq is selected because narration uses OpenRouter TTS.

```sh
python -m uvicorn backend.app:app --reload --port 8000
```

Open <http://localhost:8000>. If the required key is missing, the UI remains blocked and `/api/health` reports that API access is not ready. API keys stay on the server.

## Create a video

1. Click **Create a new video**.
2. Choose a niche and topic, or paste your own script.
3. Review the generated storyboard, cast, props, camera directions, and continuity.
4. Choose Shorts or landscape format and review the render settings.
5. Start generation. The hosted text API creates scene-specific artwork instructions, OpenRouter creates narration, and local Python/FFmpeg renders the MP4.

## CPU-only cartoon / anime workflow

The **Animation Lab** is a separate module. Hosted APIs create a safe, scene-specific drawing program for each narration beat and provide narration through OpenRouter TTS. Pillow and FFmpeg render the 24 fps video locally. See [the CPU cartoon pipeline guide](docs/cpu-cartoon-pipeline.md) for stack notes and performance guidance.

## Cinematic camera assembly

The **Cinematic Studio** uses the user-provided cinema camera GLB in `frontend/assets/cinema-camera.glb`. Its 42 camera and lens meshes are animated directly from scroll progress. Embedded textures are reduced for web delivery. Three.js and its GLTF loader are imported from jsDelivr at runtime, while the model itself is served locally by FastAPI. If WebGL or CDN modules are unavailable, the CSS illustration is the fallback.

## Providers and rendering

- Text: hosted Groq and OpenRouter APIs, controlled by `TEXT_PROVIDER`.
- Narration: OpenRouter TTS, controlled by `OPENROUTER_TTS_MODEL` and optional `OPENROUTER_TTS_VOICE`.
- Scene art: validated drawing programs authored by the configured hosted text API. A provider failure stops the job with a visible error.
- Rendering: `ProceduralSceneArtwork` draws the validated API-authored shapes; FFmpeg assembles clips and mixes narration.
- API keys are read from server-side `.env` and never sent to the browser.

The React app uses ESM CDN imports in `frontend/index.html`; no frontend package installation is required for this local prototype. Provider and account rate limits can make a generation fail; retry after the provider recovers or adjust the configured provider/model.

## API

- `GET /api/health` — provider and API-key readiness
- `POST /api/storyboards` — create a script and editable continuity-aware scene plan
- `POST /api/jobs` — enqueue approved scenes for video generation
- `GET /api/jobs/{id}` — poll job status, script, clip credits, and output links
- `GET /api/jobs/{id}/video` — stream the MP4
- `POST /api/cpu-pipeline/jobs` — start a separate CPU-rendered cartoon video using hosted APIs
- `GET /api/cpu-pipeline/jobs/{id}` — read Animation Lab render status
- `GET /api/cpu-pipeline/jobs/{id}/video` — stream or download its MP4
=======
# Youtube_Agentic_Flow
An AI-powered, multi-tenant SaaS platform that automates YouTube channel management, content creation, video production, SEO optimization, publishing, analytics, and growth intelligence using AI-driven workflows.
>>>>>>> origin/Develop
