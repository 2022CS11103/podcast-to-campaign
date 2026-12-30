import os
import time
import itertools
from threading import Lock
from dotenv import load_dotenv
from google import genai

load_dotenv()

MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.1-flash-lite"
# Picking moments is the one judgement call worth a stronger model. Falls back
# to MODEL when unset.
HIGHLIGHT_MODEL = os.getenv("GEMINI_HIGHLIGHT_MODEL") or MODEL
# Hearing a clip word for word is worth the stronger model too, when one is set.
CAPTION_MODEL = os.getenv("GEMINI_CAPTION_MODEL") or HIGHLIGHT_MODEL
MAX_ATTEMPTS = 6
TIMEOUT_SECONDS = 120
# A request that timed out twice will not work on the sixth try either.
MAX_TIMEOUTS = 2

# Collect all available keys (GEMINI_API_KEY_1, _2, _3, ...)
_keys = []
i = 1
while True:
    key = os.getenv(f"GEMINI_API_KEY_{i}")
    if not key:
        break
    _keys.append(key)
    i += 1

# Fallback: if only the old single-key variable exists
if not _keys:
    single = os.getenv("GEMINI_API_KEY")
    if single:
        _keys = [single]

if not _keys:
    raise RuntimeError("No Gemini API keys found in .env")

_key_cycle = itertools.cycle(_keys)
_key_lock = Lock()


def get_client():
    """Returns a fresh client using the next key in rotation."""
    with _key_lock:
        key = next(_key_cycle)
    # Without a limit, one lost connection left the whole campaign waiting forever.
    return genai.Client(api_key=key, http_options={"timeout": TIMEOUT_SECONDS * 1000})


def _timed_out(exc):
    text = f"{type(exc).__name__} {exc}".lower()
    return "timeout" in text or "timed out" in text


def _retryable(exc):
    msg = str(exc).lower()
    code = getattr(exc, "status_code", None)
    if code in (429, 500, 503, 504) or _timed_out(exc):
        return True
    return any(
        token in msg
        for token in (
            "503", "429", "500", "504",
            "unavailable", "overloaded", "resource exhausted",
            "deadline", "temporarily",
        )
    )


def generate_content(prompt: str, model: str = None, json_mode: bool = False, temperature: float = None):
    """Call Gemini, rotating keys and backing off on 503/429."""
    config = {}
    if json_mode:
        config["response_mime_type"] = "application/json"
    if temperature is not None:
        config["temperature"] = temperature
    last = None
    timeouts = 0
    for attempt in range(MAX_ATTEMPTS):
        client = get_client()
        try:
            response = client.models.generate_content(
                model=model or MODEL,
                contents=prompt,
                config=config or None,
            )
            text = getattr(response, "text", None)
            if text:
                return response
            last = RuntimeError("Empty Gemini response")
        except Exception as exc:
            last = exc
            timeouts += _timed_out(exc)
            if not _retryable(exc) or attempt == MAX_ATTEMPTS - 1 or timeouts >= MAX_TIMEOUTS:
                raise
            wait = min(2 ** attempt, 16)
            print(
                f"  Gemini busy ({type(exc).__name__}), "
                f"retry {attempt + 1}/{MAX_ATTEMPTS} in {wait}s..."
            )
            time.sleep(wait)
    raise last


def generate_multimodal(contents, model: str = None):
    """Gemini call that can include audio bytes, with the same retry policy."""
    last = None
    timeouts = 0
    for attempt in range(MAX_ATTEMPTS):
        client = get_client()
        try:
            response = client.models.generate_content(
                model=model or MODEL,
                contents=contents,
                config={"temperature": 0},
            )
            text = getattr(response, "text", None)
            if text:
                return response
            last = RuntimeError("Empty Gemini response")
        except Exception as exc:
            last = exc
            timeouts += _timed_out(exc)
            if not _retryable(exc) or attempt == MAX_ATTEMPTS - 1 or timeouts >= MAX_TIMEOUTS:
                raise
            wait = min(2 ** attempt, 16)
            print(
                f"  Gemini busy ({type(exc).__name__}), "
                f"retry {attempt + 1}/{MAX_ATTEMPTS} in {wait}s..."
            )
            time.sleep(wait)
    raise last