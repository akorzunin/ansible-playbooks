"""Whispers-compatible transcription API. Compose publishes it on loopback only."""

import asyncio
import json
import tempfile
import time

import gigaam
import soundfile as sf
import torch
from aiohttp import web

MODEL = "multilingual_v2_rnnt"
MAX_SECONDS = 300
routes = web.RouteTableDef()
busy = asyncio.Lock()


@web.middleware
async def local_only(request, handler):
    # The SSH tunnel authenticates clients. Reject browser requests to localhost.
    if "Origin" in request.headers or request.headers.get("Authorization") != "Bearer loopback":
        raise web.HTTPUnauthorized()
    return await handler(request)


@routes.get("/v1/models")
async def models(request):
    return web.json_response({"object": "list", "data": [{"id": MODEL, "object": "model"}]})


def recognize(upload):
    # Decode the upload before letting ffmpeg open a path. Whispers prefers FLAC.
    try:
        with sf.SoundFile(upload) as audio:
            if audio.format not in {"WAV", "FLAC"} or audio.channels > 2:
                raise web.HTTPBadRequest(text="Expected mono/stereo WAV or FLAC")
            rate = audio.samplerate
            if not 8000 <= rate <= 96000 or not 0 < audio.frames <= MAX_SECONDS * rate:
                raise web.HTTPBadRequest(text="Expected up to 5 minutes at 8–96 kHz")
            samples = audio.read(dtype="float32")
    except sf.LibsndfileError as exc:
        raise web.HTTPBadRequest(text="Invalid audio") from exc

    with tempfile.NamedTemporaryFile(suffix=".wav") as wav:
        sf.write(wav.name, samples, rate)
        # Re-detect the language after pauses even on short RU/EN dictations.
        result = model.transcribe_longform(wav.name, merge_gap=0.32, pad=0.16, fr_batch_size=1)
    return result["e2e"].text.strip()


@routes.post("/v1/audio/transcriptions")
async def transcribe(request):
    form = await request.post()
    upload = form.get("file")
    if form.get("model") != MODEL or not isinstance(upload, web.FileField):
        raise web.HTTPBadRequest(text=f"Expected model={MODEL} and file")
    # Vector forwards JSON to Loki. Never log filenames, audio or transcripts.
    started = time.monotonic()
    try:
        # Serialize inference to bound VRAM on the GPU shared with Jellyfin.
        async with busy:
            text = await asyncio.to_thread(recognize, upload.file)
    except Exception as exc:
        print(json.dumps({"level": "error", "event": "transcription_failed", "error": type(exc).__name__}))
        raise
    elapsed_ms = round((time.monotonic() - started) * 1000)
    print(json.dumps({"level": "info", "event": "transcribed", "elapsed_ms": elapsed_ms}))
    return web.json_response({"text": text})


if __name__ == "__main__":
    # Share the GTX 1070 with Jellyfin. This caps PyTorch allocations, not CUDA context overhead.
    torch.cuda.set_per_process_memory_fraction(0.5)
    # Pascal's consumer GPUs have much higher FP32 than FP16 throughput.
    model = gigaam.load_model(MODEL, device="cuda", fp16_encoder=False, language="auto")
    print(json.dumps({"level": "info", "event": "model_loaded", "model": MODEL, "gpu": torch.cuda.get_device_name()}))
    app = web.Application(middlewares=[local_only], client_max_size=24 * 1024**2)
    app.add_routes(routes)
    web.run_app(app, host="0.0.0.0", port=18765, access_log=None, print=None)
