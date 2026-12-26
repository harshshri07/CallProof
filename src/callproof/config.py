from __future__ import annotations

import os
from pathlib import Path

from callproof.store import ROOT

ENV_PATH = ROOT / ".env"


def load_env(path: Path = ENV_PATH) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def configured() -> dict[str, bool]:
    return {
        "twilio": bool(env("TWILIO_ACCOUNT_SID") and env("TWILIO_AUTH_TOKEN") and env("TWILIO_PHONE_NUMBER")),
        "deepgram": bool(env("DEEPGRAM_API_KEY")),
        "cartesia": bool(env("CARTESIA_API_KEY")),
        "oncall": bool(env("ONCALL_PHONE_NUMBER")),
        "public_base_url": bool(env("PUBLIC_BASE_URL")),
    }
