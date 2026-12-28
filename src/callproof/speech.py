from __future__ import annotations

import hashlib
from pathlib import Path

import httpx

from callproof.config import env
from callproof.store import DATA, db_path

AUDIO = DATA / "audio"


def cache_folder() -> Path:
    return db_path().parent / "audio"
CARTESIA_VOICE = "6c6e47ac-862e-45ed-9c18-4b5882baa605"
CARTESIA_VERSION = "2024-11-13"


def cartesia_ready() -> bool:
    return bool(env("CARTESIA_API_KEY"))


def deepgram_ready() -> bool:
    return bool(env("DEEPGRAM_API_KEY"))


def speakable(text: str) -> str:
    return " ".join((text or "").split())


def synthesize(text: str) -> bytes:
    if not cartesia_ready():
        raise RuntimeError("Cartesia is not configured.")
    spoken = speakable(text)
    digest = hashlib.sha256(spoken.encode("utf-8")).hexdigest()[:20]
    folder = cache_folder()
    folder.mkdir(parents=True, exist_ok=True)
    cached = folder / f"{digest}.wav"
    if cached.exists():
        return cached.read_bytes()
    response = httpx.post(
        "https://api.cartesia.ai/tts/bytes",
        headers={
            "X-API-Key": env("CARTESIA_API_KEY"),
            "Cartesia-Version": CARTESIA_VERSION,
            "Content-Type": "application/json",
        },
        json={
            "model_id": "sonic-latest",
            "transcript": spoken,
            "voice": {"mode": "id", "id": CARTESIA_VOICE},
            "output_format": {
                "container": "wav",
                "encoding": "pcm_s16le",
                "sample_rate": 22050,
            },
        },
        timeout=30.0,
    )
    response.raise_for_status()
    cached.write_bytes(response.content)
    return response.content


def transcribe(audio: bytes, content_type: str = "audio/wav") -> str:
    if not deepgram_ready():
        raise RuntimeError("Deepgram is not configured.")
    response = httpx.post(
        "https://api.deepgram.com/v1/listen",
        params={"model": "nova-2", "smart_format": "true"},
        headers={
            "Authorization": f"Token {env('DEEPGRAM_API_KEY')}",
            "Content-Type": content_type,
        },
        content=audio,
        timeout=30.0,
    )
    response.raise_for_status()
    payload = response.json()
    channels = payload.get("results", {}).get("channels") or []
    if not channels:
        return ""
    alternatives = channels[0].get("alternatives") or []
    if not alternatives:
        return ""
    return str(alternatives[0].get("transcript") or "").strip()


def audio_path(name: str) -> Path:
    return cache_folder() / name
