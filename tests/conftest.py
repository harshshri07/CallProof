import os
import sys
import tempfile
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Never let tests load or use the developer's credentials or database.
_initial = Path(tempfile.mkdtemp(prefix="callproof-tests-"))
os.environ["CALLPROOF_DB"] = str(_initial / "callproof.db")

import callproof.config as config

config.load_env = lambda *args, **kwargs: None

from fastapi.testclient import TestClient

from callproof import security
from callproof.app import app
from callproof.schedule import normalize_slot

TEST_PASSWORD = "test-password-for-callproof"
TEST_TOKEN = "test-twilio-token"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith(("TWILIO_", "CALLPROOF_", "SMTP_", "NTFY_", "ALERT_", "ONCALL_", "PUBLIC_BASE_")) or key in {
            "DEEPGRAM_API_KEY", "CARTESIA_API_KEY",
        }:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CALLPROOF_DB", str(tmp_path / "callproof.db"))
    monkeypatch.setenv("CALLPROOF_ADMIN_PASSWORD", TEST_PASSWORD)
    monkeypatch.setenv("CALLPROOF_DISABLE_WORKER", "1")
    security._failures.clear()

    def no_network(*args, **kwargs):
        raise RuntimeError("Network access is disabled in tests.")

    import httpx

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    yield


def tomorrow(time: str) -> str:
    return normalize_slot(f"Tomorrow {time}")


class SignedClient(TestClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cookies.set(security.COOKIE, security.create_session())

    def request(self, method, url, *args, **kwargs):
        # Each test module sets its own database in setup_function.
        self.cookies.set(security.COOKIE, security.create_session())
        if str(url).startswith("/twilio/") and config.env("TWILIO_AUTH_TOKEN"):
            data = kwargs.get("data") or {}
            base = config.env("PUBLIC_BASE_URL").rstrip("/") or "http://testserver"
            headers = dict(kwargs.get("headers") or {})
            headers["X-Twilio-Signature"] = security.twilio_signature(
                base + str(url), list(data.items()), config.env("TWILIO_AUTH_TOKEN")
            )
            kwargs["headers"] = headers
        return super().request(method, url, *args, **kwargs)
