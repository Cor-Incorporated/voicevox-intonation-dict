"""Untrusted origins must not read or change the intonation dictionary, or drive synthesis.

The extension API is published on loopback. A browser page on another origin can
still call it when that browser allows the connection. These tests send the
cross-origin requests the page would send, including CORS preflights, through
the real ASGI app. They fail while an untrusted origin is allowed to see the
dictionary, replace or delete entries, or deliver a synthesis request.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import voicevox_client


def _untrusted_origin() -> str:
    """Return a fresh origin that is not the local editor."""
    return f"https://{uuid.uuid4().hex}.attacker.example"


def _origin_authorized(headers: Any, origin: str) -> bool:
    """Return whether CORS response headers let this origin read the response.

    A browser exposes the response when ``Access-Control-Allow-Origin`` is
    ``*`` or exactly the requesting origin. Credentialed mode is not required:
    the dictionary API does not use cookies, and a normal ``fetch`` still
    receives the body.
    """
    allow = headers.get("access-control-allow-origin")
    return allow == "*" or allow == origin


def _preflight_authorizes(
    response: Any,
    origin: str,
    method: str,
    request_headers: str | None,
) -> bool:
    """Return whether a browser would send the real request after this preflight."""
    if response.status_code < 200 or response.status_code >= 300:
        return False
    if not _origin_authorized(response.headers, origin):
        return False
    allow_methods = response.headers.get("access-control-allow-methods", "")
    methods = {part.strip().upper() for part in allow_methods.split(",") if part.strip()}
    if "*" not in methods and method.upper() not in methods:
        return False
    if request_headers:
        allow_headers = response.headers.get("access-control-allow-headers", "")
        allowed = {part.strip().lower() for part in allow_headers.split(",") if part.strip()}
        if "*" not in allowed:
            for header in request_headers.split(","):
                if header.strip().lower() not in allowed:
                    return False
    return True


def _saved_entries(path: Path) -> list[dict[str, Any]]:
    """Load dictionary entries from the file the routers write."""
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def client() -> TestClient:
    """ASGI client for the extension server, including middleware."""
    return TestClient(app)


@pytest.fixture
def dict_file(tmp_path: Path) -> Path:
    """Dictionary file containing one saved intonation entry."""
    path = tmp_path / "extended_dict.json"
    path.write_text(
        json.dumps(
            [
                {
                    "word": "ずんだもん",
                    "pronunciation": "ズンダモン",
                    "accent_type": 1,
                    "mora_count": 5,
                    "pitch_values": [6.0, 6.1, 6.2, 6.3, 6.4],
                    "length_values": [0.15, 0.10, 0.15, 0.15, 0.12],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def patched_dict(dict_file: Path) -> Any:
    """Point both routers at the temporary dictionary file."""
    with (
        patch("app.routers.dictionary.get_dict_path", return_value=dict_file),
        patch("app.routers.synthesis.get_dict_path", return_value=dict_file),
    ):
        yield dict_file


@pytest.fixture
def offline_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the engine client at a closed local port so synthesis fails fast.

    The route still runs and attempts the outbound engine call.
    """
    monkeypatch.setattr(
        voicevox_client.settings,
        "voicevox_engine_url",
        "http://127.0.0.1:9",
    )


def _options(
    client: TestClient,
    path: str,
    origin: str,
    method: str,
    request_headers: str | None = None,
) -> Any:
    """Send the CORS preflight a browser sends before a non-simple request."""
    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": method,
    }
    if request_headers is not None:
        headers["Access-Control-Request-Headers"] = request_headers
    return client.options(path, headers=headers)


class TestCrossOriginDictionaryRead:
    """Reading saved pronunciation from another origin."""

    def test_untrusted_origin_cannot_read_dictionary(
        self,
        client: TestClient,
        patched_dict: Path,
    ) -> None:
        """A cross-origin GET must not reveal saved pitch and pronunciation."""
        origin = _untrusted_origin()
        response = client.get("/api/v1/dictionary/", headers={"Origin": origin})

        leaked = False
        if _origin_authorized(response.headers, origin) and response.status_code == 200:
            words = [entry["word"] for entry in response.json()["entries"]]
            pitches = [
                entry.get("pitch_values")
                for entry in response.json()["entries"]
                if entry["word"] == "ずんだもん"
            ]
            leaked = "ずんだもん" in words and pitches == [[6.0, 6.1, 6.2, 6.3, 6.4]]
        assert not leaked, "untrusted origin read saved pronunciation and pitch values"

    def test_untrusted_origin_cannot_search_dictionary(
        self,
        client: TestClient,
        patched_dict: Path,
    ) -> None:
        """A cross-origin search must not return a saved entry."""
        origin = _untrusted_origin()
        response = client.get(
            "/api/v1/dictionary/search",
            params={"word": "ずんだもん"},
            headers={"Origin": origin},
        )

        leaked = False
        if _origin_authorized(response.headers, origin) and response.status_code == 200:
            entries = response.json()["entries"]
            leaked = any(entry["word"] == "ずんだもん" for entry in entries)
        assert not leaked, "untrusted origin searched the intonation dictionary"


class TestCrossOriginDictionaryMutation:
    """Replacing or deleting saved entries from another origin."""

    def test_untrusted_origin_cannot_overwrite_entry(
        self,
        client: TestClient,
        patched_dict: Path,
    ) -> None:
        """A cross-origin upsert must not replace saved pronunciation."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/dictionary/",
            origin,
            "POST",
            "content-type",
        )
        overwritten = False
        if _preflight_authorizes(preflight, origin, "POST", "content-type"):
            response = client.post(
                "/api/v1/dictionary/",
                headers={"Origin": origin, "Content-Type": "application/json"},
                json={
                    "word": "ずんだもん",
                    "pronunciation": "カイザン",
                    "accent_type": 0,
                    "pitch_values": [1.0, 1.0, 1.0, 1.0, 1.0],
                    "length_values": [0.01, 0.01, 0.01, 0.01, 0.01],
                },
            )
            if response.status_code not in (401, 403):
                saved = _saved_entries(patched_dict)
                overwritten = any(
                    entry["word"] == "ずんだもん" and entry["pronunciation"] == "カイザン"
                    for entry in saved
                )
        assert not overwritten, "untrusted origin overwrote the saved pronunciation"

    def test_untrusted_origin_cannot_delete_entry(
        self,
        client: TestClient,
        patched_dict: Path,
    ) -> None:
        """A cross-origin DELETE must not remove a saved entry."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/dictionary/ずんだもん",
            origin,
            "DELETE",
        )
        deleted = False
        if _preflight_authorizes(preflight, origin, "DELETE", None):
            response = client.delete(
                "/api/v1/dictionary/ずんだもん",
                headers={"Origin": origin},
            )
            if response.status_code not in (401, 403):
                saved = _saved_entries(patched_dict)
                deleted = not any(entry["word"] == "ずんだもん" for entry in saved)
        assert not deleted, "untrusted origin deleted a saved dictionary entry"


class TestCrossOriginSynthesis:
    """Driving speech synthesis from another origin."""

    def test_untrusted_origin_cannot_synthesize(
        self,
        client: TestClient,
        patched_dict: Path,
        offline_engine: None,
    ) -> None:
        """A cross-origin synthesis POST must not reach the engine client."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/synthesize",
            origin,
            "POST",
            "content-type",
        )
        delivered = False
        if _preflight_authorizes(preflight, origin, "POST", "content-type"):
            response = client.post(
                "/api/v1/synthesize",
                headers={"Origin": origin, "Content-Type": "application/json"},
                json={"text": "ずんだもん", "speaker": 1},
            )
            delivered = response.status_code not in (401, 403, 422)
        assert not delivered, "untrusted origin delivered a synthesis request"

    def test_untrusted_origin_cannot_synthesize_debug(
        self,
        client: TestClient,
        patched_dict: Path,
        offline_engine: None,
    ) -> None:
        """A cross-origin debug synthesis POST must not reach the engine client."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/synthesize/debug",
            origin,
            "POST",
            "content-type",
        )
        delivered = False
        if _preflight_authorizes(preflight, origin, "POST", "content-type"):
            response = client.post(
                "/api/v1/synthesize/debug",
                headers={"Origin": origin, "Content-Type": "application/json"},
                json={"text": "ずんだもん", "speaker": 1},
            )
            delivered = response.status_code not in (401, 403, 422)
        assert not delivered, "untrusted origin delivered a debug synthesis request"

    def test_untrusted_origin_cannot_preview(
        self,
        client: TestClient,
        patched_dict: Path,
        offline_engine: None,
    ) -> None:
        """A cross-origin preview POST must not reach the engine client."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/synthesize/preview",
            origin,
            "POST",
            "content-type",
        )
        delivered = False
        if _preflight_authorizes(preflight, origin, "POST", "content-type"):
            response = client.post(
                "/api/v1/synthesize/preview",
                headers={"Origin": origin, "Content-Type": "application/json"},
                json={"audio_query": {"accent_phrases": []}, "speaker": 1},
            )
            delivered = response.status_code not in (401, 403, 422)
        assert not delivered, "untrusted origin delivered a preview synthesis request"

    def test_untrusted_origin_cannot_apply_dictionary(
        self,
        client: TestClient,
        patched_dict: Path,
    ) -> None:
        """A cross-origin apply call must not return the dictionary-adjusted query."""
        origin = _untrusted_origin()
        preflight = _options(
            client,
            "/api/v1/synthesize/apply",
            origin,
            "POST",
            "content-type",
        )
        exposed = False
        if _preflight_authorizes(preflight, origin, "POST", "content-type"):
            response = client.post(
                "/api/v1/synthesize/apply",
                headers={"Origin": origin, "Content-Type": "application/json"},
                json={
                    "audio_query": {"accent_phrases": []},
                    "text": "ずんだもん",
                    "speaker": 1,
                },
            )
            exposed = (
                response.status_code == 200
                and _origin_authorized(response.headers, origin)
                and "audio_query" in response.json()
            )
        assert not exposed, "untrusted origin received a dictionary-adjusted audio query"


class TestCrossOriginEngineReads:
    """Other routes behind the same cross-origin policy."""

    def test_untrusted_origin_cannot_read_engine_version(
        self,
        client: TestClient,
        offline_engine: None,
    ) -> None:
        """A cross-origin version read must not be exposed to the page."""
        origin = _untrusted_origin()
        response = client.get(
            "/api/v1/dictionary/voicevox/version",
            headers={"Origin": origin},
        )
        exposed = (
            _origin_authorized(response.headers, origin)
            and response.status_code not in (401, 403)
        )
        assert not exposed, "untrusted origin read the engine version response"

    def test_untrusted_origin_cannot_read_speakers(
        self,
        client: TestClient,
        offline_engine: None,
    ) -> None:
        """A cross-origin speaker list must not be exposed to the page."""
        origin = _untrusted_origin()
        response = client.get(
            "/api/v1/dictionary/voicevox/speakers",
            headers={"Origin": origin},
        )
        exposed = (
            _origin_authorized(response.headers, origin)
            and response.status_code not in (401, 403)
        )
        assert not exposed, "untrusted origin read the speaker list response"

    def test_untrusted_origin_cannot_read_synthesis_health(
        self,
        client: TestClient,
        patched_dict: Path,
        offline_engine: None,
    ) -> None:
        """A cross-origin health read must not reveal the dictionary size."""
        origin = _untrusted_origin()
        response = client.get("/api/v1/health", headers={"Origin": origin})
        exposed = (
            _origin_authorized(response.headers, origin)
            and response.status_code not in (401, 403)
        )
        assert not exposed, "untrusted origin read the synthesis health response"

    @pytest.mark.parametrize("path", ["/", "/health"])
    def test_untrusted_origin_cannot_read_status_routes(
        self,
        client: TestClient,
        path: str,
    ) -> None:
        """Status routes share the same cross-origin policy as the dictionary."""
        origin = _untrusted_origin()
        response = client.get(path, headers={"Origin": origin})
        exposed = (
            _origin_authorized(response.headers, origin)
            and response.status_code not in (401, 403)
        )
        assert not exposed, f"untrusted origin read {path}"
