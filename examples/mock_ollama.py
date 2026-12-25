#!/usr/bin/env python3
"""
Minimal mock Ollama server for pyimgtag demos and output capture.

Usage:
    python3 mock_ollama.py [PORT]
    # defaults to port 11435 to avoid conflict with a real Ollama instance

Responds to POST /api/chat with canned TagResult JSON and to
GET /api/tags with a minimal model listing so pyimgtag preflight
and check_ollama_model succeed against the mock.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import sys
import threading
from typing import Any

DEFAULT_PORT = 11435

# Responses are served in call order. pyimgtag scans a directory alphabetically
# (see scanner.scan_directory, which sorts by name) and makes one model call per
# image, so this list is ordered to line up with the demo fixtures in
# examples/fixtures/ — keeping captured output and recorded demos coherent:
#   0 blurry_screenshot.jpg  1 city_walk.jpg     2 home_dinner.jpg
#   3 mountain_hike.jpg       4 office_meeting.jpg 5 sunset_beach.jpg
_RESPONSES: list[dict[str, Any]] = [
    {
        "tags": ["screenshot", "text", "blurry"],
        "summary": "blurry screenshot of a webpage",
        "scene_category": "other",
        "emotional_tone": "neutral",
        "cleanup_class": "delete",
        "has_text": True,
        "text_summary": "webpage content, partially readable",
        "event_hint": "daily",
        "significance": "low",
    },
    {
        "tags": ["street", "architecture", "city", "people"],
        "summary": "busy Paris street with classic Haussmann buildings",
        "scene_category": "outdoor_travel",
        "emotional_tone": "neutral",
        "cleanup_class": "keep",
        "has_text": False,
        "text_summary": None,
        "event_hint": "travel",
        "significance": "medium",
    },
    {
        "tags": ["food", "dinner", "candles", "family"],
        "summary": "family dinner with candles on a wooden table",
        "scene_category": "indoor_home",
        "emotional_tone": "positive",
        "cleanup_class": "keep",
        "has_text": False,
        "text_summary": None,
        "event_hint": "gathering",
        "significance": "high",
    },
    {
        "tags": ["mountain", "hiking", "snow", "alpine", "trail"],
        "summary": "alpine trail with snow-capped peaks in the background",
        "scene_category": "outdoor_leisure",
        "emotional_tone": "positive",
        "cleanup_class": "keep",
        "has_text": False,
        "text_summary": None,
        "event_hint": "outing",
        "significance": "high",
    },
    {
        "tags": ["office", "meeting", "laptop", "whiteboard"],
        "summary": "office meeting room with whiteboard and laptops",
        "scene_category": "indoor_work",
        "emotional_tone": "neutral",
        "cleanup_class": "review",
        "has_text": True,
        "text_summary": "Q2 roadmap items on whiteboard",
        "event_hint": "work",
        "significance": "medium",
    },
    {
        "tags": ["sunset", "beach", "ocean", "waves", "golden-hour"],
        "summary": "golden hour sunset over the Pacific Ocean",
        "scene_category": "outdoor_leisure",
        "emotional_tone": "positive",
        "cleanup_class": "keep",
        "has_text": False,
        "text_summary": None,
        "event_hint": "outing",
        "significance": "high",
    },
]

_JUDGE_RESPONSES: list[dict[str, Any]] = [
    {"score": 2, "reason": "Blurry screenshot with low visual interest and no clear subject."},
    {"score": 7, "reason": "Crisp street architecture with balanced framing and natural daylight."},
    {
        "score": 8,
        "reason": "Warm candlelit composition with inviting mood and clear subject focus.",
    },
    {
        "score": 9,
        "reason": "Strong alpine depth, clean exposure, and compelling leading trail lines.",
    },
    {
        "score": 5,
        "reason": "Adequately exposed office scene with cluttered background and flat light.",
    },
    {
        "score": 9,
        "reason": "Vibrant golden-hour color, balanced horizon, and clean wave reflections.",
    },
]

_counter: list[int] = [0]
_lock = threading.Lock()

# Mirrors the shape returned by a real Ollama server at GET /api/tags so that
# pyimgtag's check_ollama() and check_ollama_model() succeed against the mock.
_TAGS_RESPONSE: dict[str, Any] = {
    "models": [
        {
            "name": "gemma4:e4b",
            "model": "gemma4:e4b",
            "size": 0,
            "digest": "mock",
            "details": {"family": "gemma", "parameter_size": "4B"},
        }
    ]
}


class MockOllamaHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") == "/api/tags":
            body = json.dumps(_TAGS_RESPONSE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length)
        is_judge = False
        with contextlib.suppress(Exception):
            payload = json.loads(raw_body)
            msgs = payload.get("messages") or []
            prompt = " ".join(str(m.get("content", "")) for m in msgs if isinstance(m, dict))
            is_judge = "photography judge" in prompt.lower()

        with _lock:
            pool = _JUDGE_RESPONSES if is_judge else _RESPONSES
            resp = pool[_counter[0] % len(pool)]
            _counter[0] += 1

        body = json.dumps({"message": {"content": json.dumps(resp)}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        pass


def main(port: int | None = None) -> None:
    if port is None:
        port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    server = http.server.HTTPServer(("127.0.0.1", port), MockOllamaHandler)
    print(f"mock-ollama listening on http://127.0.0.1:{port}", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
