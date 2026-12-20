# CPU-only cartoon and anime pipeline

CreatorAI already has the core of this pipeline: safe scene drawing instructions, Pillow-based procedural cartoon artwork, FFmpeg assembly, captions, and optional voiceover. This guide documents a repeatable local path and the limits of the current implementation.

The separate **Animation Lab** tab uses `backend/cpu_cartoon.py` and `/api/cpu-pipeline/*` routes. It accepts a title and 1–8 narration lines (one scene per line), asks the configured text model to author a validated drawing program for every scene, and renders the result frame by frame at 24 fps with `ProceduralSceneArtwork`. The prompt includes the entire short script for context and asks for shot-specific settings, props, and actions; it does not force a recurring mascot. A configured text model is required, and a job reports a clear error if it cannot produce safe scene art. Narration defaults to the configured OpenRouter TTS model for a smoother voice; choose local system speech for the offline option. The online voice requires `OPENROUTER_API_KEY` and an internet connection, while video frames stay local. Jobs run in a dedicated single-worker pool and are kept in memory until the server restarts. Character asset import, music, and advanced motion controls remain future work.

## Recommended stack

| Stage | Primary choice | Why |
|---|---|---|
| Animation | CreatorAI's Python/Pillow procedural renderer, encoded and muxed with FFmpeg | It is already integrated, CPU-only, browserless, and supports Shorts and landscape output. Best for clean motion-graphics / anime-lite scenes and abstract characters. |
| Character assets | Reusable procedural character drawings and palette/pose data | Fits the current renderer and avoids a new rendering dependency. It is not a full anime paper-doll system yet. For detailed literal anime faces, use layered SVG artwork as a future asset route; the current app does not load/swap SVG expression layers. |
| Voice | Existing optional CreatorAI voice provider; for the standalone demo use the local OS speech tool (`say` on macOS, `espeak-ng` on Linux) | Local speech avoids a service dependency. Voice quality and available voices depend on the operating system. Hosted TTS remains optional and requires its configured provider/key. |
| Audio and MP4 | FFmpeg (`imageio-ffmpeg` supplies the executable) | One CPU tool handles H.264/AAC encoding and muxing. |

**Fallback:** Manim with Cairo and FFmpeg for precise vector/explainer scenes. It is CPU-capable, but adds a separate project/runtime and is less directly suited to CreatorAI's storyboard-to-scene workflow. For hand-drawn anime motion, use pre-rendered sprite sheets and composite them with the existing FFmpeg path.

No GPU is required for the recommended path. Local ComfyUI and hosted models in the app are optional and are not part of the CPU-only guarantee. `imageio-ffmpeg` packages an FFmpeg binary; verify your platform has an available H.264 encoder if your environment's build differs.

## Choose a route

```text
Can you draw or prepare character art?
├─ Yes, and you want literal anime faces
│  └─ Prepare aligned layered SVG parts and expressions; render/composite them per shot.
│     This requires adding SVG layer import to CreatorAI; it is not wired in today.
├─ Yes, and abstract/cartoon characters are fine
│  └─ Use CreatorAI's procedural Pillow drawing programs and shared continuity bible.
└─ No
   ├─ Abstract characters acceptable → use procedural shapes and palette/pose presets.
   └─ Literal anime desired → commission/create reusable art or use sprite sheets;
      code-only rendering cannot invent polished, consistent character art by itself.

Short (9:16) → render at 720×1280, 24 fps for a fast draft; upscale only for final.
Long-form (16:9) → use the same scene workflow at 1280×720 and keep scene durations
short enough to review continuity. More runtime means more frames and encoding time.
```

## Run the minimal local demo

The script draws one placeholder character, creates a one-line local voice track, and writes an MP4. It needs Pillow and an FFmpeg executable. In this repo, install `requirements.txt`; on macOS the built-in `say` command supplies speech. On Linux install `espeak-ng` and ensure `ffmpeg` is on `PATH`.

```sh
python examples/cpu_cartoon_short.py --output /tmp/creatorai-demo.mp4
```

On Linux, optionally select a voice with `--voice en-us`. The script uses a deliberately simple scene to demonstrate plumbing, not production art direction. The app's richer renderer is in `backend/production.py` (`ProceduralSceneArtwork` and `GeneratedClipAssembler`).

## Asset pipeline and naming

For the current procedural route, keep reusable character definitions as data and drawing helpers in source control. A practical layout is:

```text
assets/characters/
  luna/
    character.json          # stable id, palette, proportions, default pose
    palette.json            # named colors used by all expressions
    poses/
      neutral.json
      wave.json
    expressions/
      neutral.json
      happy.json
      surprised.json
  shared/
    props/
      star.json
```

Use lowercase stable IDs (`luna`), pose/expression names in lowercase, and reference those IDs from scene data. Keep character geometry anchored to a shared normalized canvas so scenes can change resolution without redrawing. Do not encode expression-specific color changes into the base palette.

For a future layered-SVG importer, use this compatible naming convention and consistent `viewBox`/canvas across every part:

```text
assets/characters/luna/svg/
  base.svg
  hair/back.svg
  face.svg
  eyes/neutral.svg
  eyes/happy.svg
  mouth/neutral.svg
  mouth/smile.svg
  outfit/body.svg
  outfit/accessory.svg
```

The renderer would layer `hair/back`, `body`, `face`, selected eyes/mouth, then foreground hair/accessories. Keep part origins aligned; expression variants must share identical dimensions and anchor points. This is a documented extension point, not a feature claimed to exist in the current app.

## CPU performance

- Frame count and output dimensions dominate: pixels processed scale roughly with width × height × fps × duration. Draft at 720p/24 fps; use 1080p only when needed.
- Let FFmpeg do encoding and compositing. Avoid Python loops that redraw every pixel or repeatedly resize full-resolution assets.
- Reuse static backgrounds and character layers; render animation at the internal half-resolution used by the current renderer, then let FFmpeg scale/encode.
- Prefer `libx264` `fast` or `veryfast` for drafts and moderate CRF (around 23–26). A slower preset improves compression but increases render time.
- Keep worker parallelism modest on laptops. Multiple concurrent encoders can make memory pressure and thermal throttling worse.
- Avoid large blur/shadow passes on every frame. Cache static effects and only animate the parts that change.
- Under five minutes for a 60-second Short is a target, not a guarantee: CPU model, scene complexity, FFmpeg build, and resolution all matter. Benchmark a representative minute on the target machine.

## Three common failure modes

1. **Timing drift:** scene length is estimated from narration or rounded independently. Use explicit durations, a single project timebase, and pad/trim audio against final video duration.
2. **Captions miss speech:** scene-level captions do not track spoken word timing. For word highlighting, generate word timestamps from the TTS/alignment stage and validate the final mux; otherwise use readable phrase-level captions.
3. **Character inconsistency or weak speech:** ad hoc geometry changes make faces drift, while rushed TTS sounds flat. Reuse normalized character data, anchors, palette and expression assets; split narration into short sentences, add punctuation, and preview the selected system voice before rendering a full batch.

Other visual issue to watch: SVG scaling artifacts can appear when rasterizing at a small size and enlarging. Rasterize at final or higher resolution and keep all layers on the same viewBox.
