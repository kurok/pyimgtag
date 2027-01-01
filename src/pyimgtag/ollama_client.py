"""Ollama vision model client for image tagging.

Makes exactly one API call per image with a compact prompt to minimise token
usage.  Images are resized and JPEG-compressed before encoding.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import os
import re
import threading
from typing import Any

import requests
from PIL import Image, ImageOps

from pyimgtag._http_retry import MAX_ATTEMPTS, RETRY_STATUSES, post_with_retry
from pyimgtag.heic_converter import convert_heic_to_jpeg, is_heic, sips_available
from pyimgtag.models import JudgeScores, TagResult, normalize_tags
from pyimgtag.ollama_defaults import (  # noqa: F401 — re-exported
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
)
from pyimgtag.place_names import distinct_place_parts
from pyimgtag.raw_converter import (
    convert_raw_with_rawpy,
    extract_raw_thumbnail,
    is_raw,
    rawpy_available,
)

with contextlib.suppress(ImportError):
    import pillow_heif

    pillow_heif.register_heif_opener()  # pragma: no cover - only runs with the [heic] extra

_MODEL_TEMPERATURE: float = 0.3
# Bumped from 512: smaller models hitting the cap mid-JSON were the most
# common source of "Could not parse JSON from model response" — the full
# rich response (tags + summary + 7 enum-ish fields) often spans 700–900
# tokens once the model includes whitespace and short text_summary
# strings.
_MODEL_MAX_TOKENS: int = 1024

# JPEG quality used when compressing images before sending to the model.
# 85 balances quality vs. payload size well for typical photo resolutions.
_JPEG_QUALITY: int = 85

# Length of the raw-response snippet included in parse-error messages so
# callers can tell whether the reply was truncated, prose, or a refusal.
_ERROR_SNIPPET_LEN: int = 160


_PROMPT_FIELDS = """\
Reply with ONLY a valid JSON object — no markdown, no explanation. Required fields:
- tags: list of 1-5 short lowercase noun phrases (no names, no location guesses from image)
- summary: one sentence describing the image
- scene_category: indoor_home | indoor_work | outdoor_leisure | outdoor_travel | transport | other
- emotional_tone: one of positive | neutral | negative | mixed
- cleanup_class: keep (clear value) | review (uncertain) | delete (blurry/duplicate/junk)
- has_text: true or false
- text_summary: visible text description if has_text is true, otherwise null
- event_hint: one of outing | gathering | work | travel | daily | other
- significance: one of high | medium | low"""

_PROMPT_BASE = "Tag this image for a photo gallery.\n\n" + _PROMPT_FIELDS

_JUDGE_PROMPT = """\
You are a professional photography judge. Evaluate the provided image and \
assign a single integer score from 1 to 10.

Evaluation criteria (internal use only):
- Impact / Creativity / Storytelling (emotional effect, originality, narrative)
- Technical Quality (focus, sharpness, exposure, lighting, color, editing)
- Composition (framing, balance, subject placement, visual structure)

Scoring scale:
1–3 = poor (major technical flaws, no clear idea)
4–6 = average (some strengths but noticeable issues)
7–8 = strong (good quality and composition)
9 = excellent (near professional level)
10 = outstanding (competition-level, no obvious flaws)

Output format (STRICT):
Return ONLY valid JSON. No extra text.

{
  "score": <integer from 1 to 10>,
  "reason": "<2–4 concise sentences explaining the score>"
}"""


def _build_prompt_with_context(context: dict) -> str:
    """Build a context-enriched prompt from EXIF/geocoding data."""
    ctx_lines = []
    if context.get("date"):
        ctx_lines.append(f"- Date: {context['date']}")
    loc_parts = distinct_place_parts(
        context.get("city"), context.get("region"), context.get("country")
    )
    if loc_parts:
        ctx_lines.append(f"- Location: {', '.join(loc_parts)}")
    if context.get("lat") is not None and context.get("lon") is not None:
        ctx_lines.append(f"- GPS: {context['lat']}, {context['lon']}")
    if not ctx_lines:
        return _PROMPT_BASE
    ctx_block = "\n".join(ctx_lines)
    return (
        "Tag this image for a photo gallery.\n\n"
        "Context (use to improve tag relevance, not as tags themselves):\n"
        f"{ctx_block}\n\n"
        "Prefer broad useful tags. Ignore small background objects. "
        "No place guesses from image content "
        "(location context above is from GPS metadata).\n\n" + _PROMPT_FIELDS
    )


logger = logging.getLogger(__name__)

# Reasons a judge call failed, as reported by ``last_error``.
JUDGE_IMAGE_UNREADABLE = "image could not be loaded"
JUDGE_UNPARSEABLE = "response could not be parsed"


def short_request_error(exc: requests.RequestException) -> str:
    """Name a request failure in a few words: ``request failed: <reason>``."""
    if isinstance(exc, OllamaRateLimited):
        # Same wording as the cloud backends' exhausted retry.
        return f"request failed: {exc}"
    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None) is not None:
        reason = f"HTTP {response.status_code}"
    elif isinstance(exc, requests.Timeout):
        reason = "timed out"
    elif isinstance(exc, requests.ConnectionError):
        reason = "could not connect"
    else:
        reason = type(exc).__name__
    return f"request failed: {reason}"


def describe_ollama_error(
    exc: requests.RequestException, base_url: str, model: str, timeout: float
) -> str:
    """Return a one-line, actionable reason a tag request to Ollama failed,
    followed (on a second line) by the raw exception for --verbose and the DB.

    The first line is what the default per-image output shows; the second
    keeps the urllib3/requests detail for anyone debugging.
    """
    if isinstance(exc, OllamaRateLimited):
        # Same wording as the cloud backends' exhausted retry (#401); the
        # exception text is already the whole story, so no detail line.
        return f"Ollama request failed: {exc}"
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None) if response is not None else None
    if code is not None:
        reason = getattr(response, "reason", "") or ""
        summary = f"Ollama returned HTTP {code}" + (f" ({reason})" if reason else "")
        # Ollama explains most failures in its JSON body ("model requires more
        # system memory", "does not support images"): that is the useful part.
        detail = _ollama_error_body(response)
        if detail:
            summary += f": {detail}"
        elif code == 404:
            summary += f" — is the model pulled? (ollama pull {model})"
        elif code >= 500:
            summary += " — is the model loaded? (ollama ps)"
    elif isinstance(exc, requests.exceptions.SSLError):
        summary = (
            f"TLS error talking to Ollama at {base_url} — check the URL scheme and certificate"
        )
    elif isinstance(exc, (requests.ConnectTimeout, requests.ConnectionError)):
        # ConnectTimeout is also a Timeout, but it means "nobody answered the
        # connection", not "the model is slow": treat it as unreachable.
        summary = f"Ollama is not reachable at {base_url} — start it with 'ollama serve'"
    elif isinstance(exc, requests.Timeout):
        summary = (
            f"Ollama did not answer within {timeout:g}s — the model may still be "
            "loading; retry, or raise --timeout"
        )
    else:
        summary = f"Ollama request failed ({type(exc).__name__})"
    return f"{summary}\n{type(exc).__name__}: {exc}"


def _ollama_error_body(response: object) -> str | None:
    """Return Ollama's ``{"error": ...}`` text from an error response, if any."""
    try:
        body = response.json()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — a non-JSON or unreadable body has no detail
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error.strip() if isinstance(error, str) and error.strip() else None


class JudgeErrorMixin:
    """Per-thread ``last_error`` for ``judge_image``, which returns only ``None``.

    ``judge -j N`` calls one client from several worker threads, so the reason
    is kept per thread: a worker reads the reason for its own call.
    """

    @property
    def _judge_error_slot(self) -> threading.local:
        slot = self.__dict__.get("_judge_error_local")
        if slot is None:
            slot = self.__dict__.setdefault("_judge_error_local", threading.local())
        return slot

    @property
    def last_error(self) -> str | None:
        """Why this thread's last ``judge_image`` returned ``None``; else ``None``."""
        return getattr(self._judge_error_slot, "value", None)

    def _judge_failed(self, reason: str) -> None:
        self._judge_error_slot.value = reason

    def _judge_ok(self) -> None:
        self._judge_error_slot.value = None


class OllamaRateLimited(requests.HTTPError):
    """Ollama still answered 429/503 after every retry."""


def _raise_for_ollama_status(resp: requests.Response) -> None:
    """``raise_for_status``, naming an exhausted 429/503 retry as a rate limit."""
    status = getattr(resp, "status_code", None)
    if status in RETRY_STATUSES:
        raise OllamaRateLimited(
            f"rate limited (HTTP {status}) after {MAX_ATTEMPTS} attempts", response=resp
        )
    resp.raise_for_status()


class OllamaClient(JudgeErrorMixin):
    """Client for local Ollama vision model."""

    #: Optional :class:`pyimgtag.prompt_template.PromptBuilder`. When set,
    #: it renders the tagging prompt (vocabulary / template / language);
    #: otherwise the built-in prompt is used.
    prompt_builder: Any = None

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        base_url: str = DEFAULT_OLLAMA_URL,
        max_dim: int = 1280,
        timeout: int = 120,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.max_dim = max_dim
        self.timeout = timeout
        self._session = requests.Session()

    def tag_image(self, file_path: str, context: dict | None = None) -> TagResult:
        """Tag an image using the vision model.  One call per image.

        Args:
            file_path: Path to the image to tag.
            context: Optional EXIF/geocoding hints with keys ``date``, ``city``,
                ``region``, ``country``, ``lat``, ``lon`` used to enrich the prompt.

        Returns:
            A TagResult. Failures (image load, request, parse) are returned as
            ``TagResult(error=...)`` rather than raised.
        """
        try:
            img_b64 = self._prepare_image(file_path)
        except (OSError, ValueError, RuntimeError) as e:
            return TagResult(error=f"Image load failed: {e}")

        if self.prompt_builder is not None:
            prompt = self.prompt_builder.render(context)
        else:
            prompt = _build_prompt_with_context(context) if context else _PROMPT_BASE
        try:
            resp = self._post_chat(prompt, img_b64)
        except requests.RequestException as e:
            logger.debug("Ollama tag request failed for %s", file_path, exc_info=True)
            return TagResult(
                error=describe_ollama_error(e, self.base_url, self.model, self.timeout)
            )

        try:
            text = resp.json().get("message", {}).get("content", "")
            parsed = _parse_response(text)
        except (KeyError, ValueError, AttributeError) as e:
            return TagResult(error=f"Response parse failed: {e}")
        return parsed

    def judge_image(self, file_path: str) -> JudgeScores | None:
        """Score an image with the photo-judge rubric.

        Returns None on failure; :attr:`last_error` then says why (image load,
        request or parse) and is cleared by the next success.
        """
        try:
            img_b64 = self._prepare_image(file_path)
        except (OSError, ValueError, RuntimeError):
            self._judge_failed(JUDGE_IMAGE_UNREADABLE)
            return None

        try:
            resp = self._post_chat(_JUDGE_PROMPT, img_b64)
        except requests.RequestException as e:
            self._judge_failed(short_request_error(e))
            return None

        try:
            text = resp.json().get("message", {}).get("content", "")
            scores = _parse_judge_response(text)
        except (KeyError, ValueError, AttributeError):
            scores = None
        if scores is None:
            self._judge_failed(JUDGE_UNPARSEABLE)
            return None
        self._judge_ok()
        return scores

    def _post_chat(self, prompt: str, img_b64: str) -> requests.Response:
        """Send a single chat request to Ollama and return the raw Response.

        Raises :class:`requests.RequestException` on network/HTTP failure.

        A busy or remote Ollama answering 429/503 is retried with the same
        backoff as the cloud backends (:func:`post_with_retry`); every attempt
        honours the process-wide ``--max-rps`` bucket (a no-op when unset).
        """
        resp = post_with_retry(
            self._session,
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [
                    {"role": "user", "content": prompt, "images": [img_b64]},
                ],
                "format": "json",
                "stream": False,
                "think": False,
                "options": {
                    "temperature": _MODEL_TEMPERATURE,
                    "num_predict": _MODEL_MAX_TOKENS,
                },
            },
            timeout=self.timeout,
            label="ollama",
        )
        _raise_for_ollama_status(resp)
        return resp

    def generate_text(self, prompt: str, max_tokens: int = 60) -> str:
        """Ask the model a text-only question and return its reply.

        Used by ``pyimgtag events name``, which describes an event in words
        the tagger already extracted and asks for an album name. No image is
        sent -- that is what makes naming cheap enough to run over a whole
        library and lets a small local text model do it.

        Raises:
            requests.RequestException: On network or HTTP failure.
        """
        resp = post_with_retry(
            self._session,
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                # No "format": "json" -- the answer is a phrase, not a document.
                "stream": False,
                "think": False,
                "options": {"temperature": _MODEL_TEMPERATURE, "num_predict": max_tokens},
            },
            timeout=self.timeout,
            label="ollama",
        )
        _raise_for_ollama_status(resp)
        payload = resp.json()
        return str(payload.get("message", {}).get("content", "")).strip()

    def _prepare_image(self, file_path: str) -> str:
        """Backwards-compatible wrapper around :func:`prepare_image_b64`."""
        return prepare_image_b64(file_path, self.max_dim)

    def close(self) -> None:
        self._session.close()


def prepare_image_b64(file_path: str, max_dim: int) -> str:
    """Load *file_path*, resize to ``max_dim`` longest edge, encode as JPEG b64.

    Handles HEIC and RAW inputs by routing through ``sips`` / exiftool / rawpy
    first and cleaning up the intermediate JPEG. The same helper backs every
    image-model client (Ollama, Anthropic, OpenAI, Gemini) so they all see the
    exact same bytes for a given input.
    """
    temp_jpeg: str | None = None
    open_path = file_path

    if is_heic(file_path) and sips_available():
        temp_jpeg_path = convert_heic_to_jpeg(file_path)
        temp_jpeg = str(temp_jpeg_path)
        open_path = temp_jpeg
    elif is_raw(file_path):
        try:
            temp_jpeg_path = extract_raw_thumbnail(file_path)
        except RuntimeError:
            if rawpy_available():
                temp_jpeg_path = convert_raw_with_rawpy(file_path)
            else:
                raise
        temp_jpeg = str(temp_jpeg_path)
        open_path = temp_jpeg

    try:
        with Image.open(open_path) as raw:
            transposed = ImageOps.exif_transpose(raw) or raw
            converted = transposed.convert("RGB")
            w, h = converted.size
            if max(w, h) > max_dim:
                ratio = max_dim / max(w, h)
                converted = converted.resize(
                    (max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.LANCZOS
                )
            buf = io.BytesIO()
            converted.save(buf, format="JPEG", quality=_JPEG_QUALITY)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        if temp_jpeg is not None:
            with contextlib.suppress(OSError):
                os.unlink(temp_jpeg)
                temp_dir = os.path.dirname(temp_jpeg)
                if temp_dir and not os.listdir(temp_dir):
                    os.rmdir(temp_dir)


_SCENE_CATEGORY_ALLOWED = frozenset(
    {"indoor_home", "indoor_work", "outdoor_leisure", "outdoor_travel", "transport", "other"}
)
_EMOTIONAL_TONE_ALLOWED = frozenset({"positive", "neutral", "negative", "mixed"})
_CLEANUP_CLASS_ALLOWED = frozenset({"keep", "review", "delete"})
_EVENT_HINT_ALLOWED = frozenset({"outing", "gathering", "work", "travel", "daily", "other"})
_SIGNIFICANCE_ALLOWED = frozenset({"high", "medium", "low"})


def _validated_enum(value: object, allowed: frozenset[str]) -> str | None:
    """Return value if it is a string in allowed, else None."""
    if isinstance(value, str) and value in allowed:
        return value
    return None


def _parse_model_json(text: str, kind: str) -> dict | None:
    """Three-phase JSON extraction shared by tag and judge parsers.

    1. Direct ``json.loads``.
    2. Markdown code-fence strip, then ``json.loads``.
    3. Character-scan with optional truncation repair.

    Returns the parsed dict, or ``None`` (and appends to the parse-error
    log) if all three phases fail.
    """
    raw = text.strip()
    parsed = _try_json(raw)
    if parsed is None:
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        if m:
            parsed = _try_json(m.group(1))
    if parsed is None:
        parsed = _extract_first_json_object(raw)
    if parsed is None:
        _log_parse_error(raw, kind=kind)
    return parsed


def _parse_response(text: str) -> TagResult:
    raw = text.strip()
    parsed = _parse_model_json(raw, kind="tag")
    if parsed is None:
        # Include a short prefix of the model's actual reply so the user can
        # tell whether it was truncated, prose, or a refusal — much more
        # diagnostic than the bare "Could not parse JSON" alone.
        snippet = raw[:_ERROR_SNIPPET_LEN] + ("…" if len(raw) > _ERROR_SNIPPET_LEN else "")
        return TagResult(
            raw_response=raw,
            error=f"Could not parse JSON from model response: {snippet!r}",
        )

    raw_tags = parsed.get("tags", [])
    if not isinstance(raw_tags, list):
        raw_tags = []
    tags = normalize_tags(raw_tags)

    summary_raw = parsed.get("summary")
    if isinstance(summary_raw, str):
        summary: str | None = summary_raw
    elif summary_raw is None or isinstance(summary_raw, (bool, list, dict)):
        summary = None
    else:
        summary = str(summary_raw)

    scene_category = _validated_enum(parsed.get("scene_category"), _SCENE_CATEGORY_ALLOWED)
    emotional_tone = _validated_enum(parsed.get("emotional_tone"), _EMOTIONAL_TONE_ALLOWED)
    cleanup_class = _validated_enum(parsed.get("cleanup_class"), _CLEANUP_CLASS_ALLOWED)

    has_text_raw = parsed.get("has_text", False)
    has_text = bool(has_text_raw) if isinstance(has_text_raw, (bool, int)) else False

    text_summary_raw = parsed.get("text_summary")
    if isinstance(text_summary_raw, str):
        text_summary: str | None = text_summary_raw
    elif text_summary_raw is None or isinstance(text_summary_raw, (bool, list, dict)):
        text_summary = None
    else:
        text_summary = str(text_summary_raw)
    if not has_text:
        text_summary = None

    event_hint = _validated_enum(parsed.get("event_hint"), _EVENT_HINT_ALLOWED)
    significance = _validated_enum(parsed.get("significance"), _SIGNIFICANCE_ALLOWED)

    return TagResult(
        tags=tags,
        summary=summary,
        raw_response=raw,
        scene_category=scene_category,
        emotional_tone=emotional_tone,
        cleanup_class=cleanup_class,
        has_text=has_text,
        text_summary=text_summary,
        event_hint=event_hint,
        significance=significance,
    )


def _parse_judge_response(text: str) -> JudgeScores | None:
    """Parse a judge model reply: ``{"score": int, "reason": str}``.

    Returns:
        The scores, or None for a reply without a usable score. A missing score
        or one outside 1 to 10 is not repaired: a made-up number would replace
        the rating that the photo already has.
    """
    parsed = _parse_model_json(text.strip(), kind="judge")
    if parsed is None:
        return None

    import math

    def _score(val: object) -> int | None:
        if isinstance(val, bool) or val is None:
            return None
        try:
            f = float(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f) or not 1 <= f <= 10:
            return None
        return int(round(f))

    reason_raw = parsed.get("reason", "")
    reason = reason_raw if isinstance(reason_raw, str) else ""
    verdict_raw = parsed.get("verdict", "")
    verdict = verdict_raw if isinstance(verdict_raw, str) else ""

    # Accept both the current single-score shape and the legacy 13-criterion
    # shape (pick any field as a representative score).
    _LEGACY = (
        "impact",
        "story_subject",
        "composition_center",
        "lighting",
        "creativity_style",
        "color_mood",
        "presentation_crop",
        "technical_excellence",
        "focus_sharpness",
        "exposure_tonal",
        "noise_cleanliness",
        "subject_separation",
        "edit_integrity",
    )
    if "score" in parsed:
        score = _score(parsed["score"])
        if score is None:
            return None
    else:
        vals = [v for k in _LEGACY if k in parsed and (v := _score(parsed[k])) is not None]
        if not vals:
            return None
        score = round(sum(vals) / len(vals))
    return JudgeScores(score=score, verdict=verdict, reason=reason)


def _try_json(text: str) -> dict | None:
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


def _log_parse_error(raw: str, *, kind: str) -> None:
    """Append the raw model reply to the parse-error log if opt-in.

    Logging is disabled by default. Set the ``PYIMGTAG_PARSE_ERROR_LOG``
    environment variable to a file path to enable it. The log may contain
    photo descriptions, so it should not be stored in a synced or shared
    directory.

    Best-effort: a write failure must never bubble up into the run / judge
    path, so all OS errors are swallowed.
    """
    import contextlib
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    target = os.environ.get("PYIMGTAG_PARSE_ERROR_LOG")
    if not target:
        return
    line = (
        f"--- {_dt.now(_tz.utc).isoformat(timespec='seconds')} kind={kind} len={len(raw)}\n{raw}\n"
    )
    with contextlib.suppress(OSError):
        with open(target, "a", encoding="utf-8") as f:
            f.write(line)


def _extract_first_json_object(text: str) -> dict | None:
    """Scan text character-by-character and return the first valid JSON object found.

    Handles model responses that include {word} placeholders, thinking tokens, or other
    prose before the actual JSON — cases where a greedy regex would capture too much.
    Also retries with :func:`_repair_truncated_json` if the response was cut off
    mid-value (a frequent failure mode when the model hits ``num_predict``).
    """
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        if text[i] == "{":
            # Phase 1: standard decode from this position.
            try:
                obj, _ = decoder.raw_decode(text, i)
                if isinstance(obj, dict):
                    return obj
            except (json.JSONDecodeError, ValueError):
                pass  # fall through to truncation-repair below
            # Phase 2: attempt truncation repair on the suffix.
            repaired = _repair_truncated_json(text[i:])
            if repaired is not None:
                return repaired
        i += 1
    return None


def _repair_truncated_json(text: str) -> dict | None:
    """Best-effort recovery for JSON that was cut off mid-value.

    Walks the prefix ``text`` honouring strings and escapes, tracking brace
    and bracket depth. When the input ends mid-key/value, trims back to the
    last successfully-closed item and synthesises the missing closing
    brackets so the prefix becomes valid JSON. Returns ``None`` if nothing
    parseable can be salvaged.
    """
    in_string = False
    escape = False
    stack: list[str] = []
    last_safe = -1  # position right after the last completed value at depth 1
    for i, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if in_string:
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch == "}" or ch == "]":
            if stack and stack[-1] == ch:
                stack.pop()
                if len(stack) == 0:
                    # Whole object closed cleanly — return whatever the
                    # standard decoder gives us; if that fails we fall
                    # through to the truncation path.
                    try:
                        result = json.loads(text[: i + 1])
                        return result if isinstance(result, dict) else None
                    except (json.JSONDecodeError, ValueError):
                        pass
        elif ch == "," and len(stack) == 1:
            last_safe = i  # one past the value we just finished

    if last_safe < 0 or not stack:
        return None
    # last_safe was recorded at depth 1, so the trimmed prefix has exactly one
    # unclosed container — the top-level one. Closers for nested containers
    # opened after last_safe were trimmed away with their openers.
    candidate = text[:last_safe] + stack[0]
    try:
        obj = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None
