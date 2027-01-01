"""CLI-01 and CLI-42: ``preflight`` and ``prompt show``, what to check before a run."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tests.e2e_support import free_port, run_cli
from tests.workflows.library_seed import OBIDOS, Album, FakeModel, save_photo, serve

#: What the reply parser needs; every prompt has to ask for it.
SCHEMA = ("tags", "summary", "scene_category", "cleanup_class", "JSON")


@pytest.mark.workflow("CLI-01", case="success", kind="simulated")
def test_preflight_passes_for_a_ready_service_and_folder(tmp_path: Path) -> None:
    for number in (1, 2):
        save_photo(tmp_path / "photos" / f"{number}.jpg", number)
    with serve(FakeModel()) as model:
        args = ["--ollama-url", model.url, "--input-dir", str(tmp_path / "photos")]
        result = run_cli("preflight", *args, home=tmp_path)
    assert result.returncode == 0, result.stdout
    assert "[PASS] Ollama is running (1 models available)" in result.stdout
    assert "[PASS] Model 'gemma4:e4b' is available" in result.stdout
    assert "[PASS] Directory accessible (2 files)" in result.stdout
    assert "[FAIL]" not in result.stdout


@pytest.mark.workflow("CLI-01", case="safety", kind="real")
def test_preflight_says_how_to_start_the_service(tmp_path: Path) -> None:
    url = f"http://127.0.0.1:{free_port()}"
    result = run_cli("preflight", "--ollama-url", url, home=tmp_path)
    assert result.returncode == 1
    assert f"[FAIL] Ollama is not reachable at {url}. Start it with 'ollama serve'" in result.stdout
    assert "[SKIP] model not checked" in result.stdout


@pytest.mark.workflow("CLI-01", case="safety", kind="simulated")
def test_preflight_names_a_missing_model_and_folder(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with serve(FakeModel(models=("other:1b",))) as model:
        args = ["--ollama-url", model.url, "--input-dir", str(missing)]
        result = run_cli("preflight", *args, home=tmp_path)
        locked = None
        if sys.platform != "win32" and os.geteuid() != 0:
            missing.mkdir(mode=0)
            locked = run_cli("preflight", *args, home=tmp_path)
            missing.chmod(0o755)
    assert result.returncode == 1
    assert "[FAIL] model 'gemma4:e4b' is not pulled. Run 'ollama pull gemma4:e4b'" in result.stdout
    assert "[FAIL] Directory not found" in result.stdout
    if locked is not None:
        assert locked.returncode == 1
        assert "[FAIL] Directory not readable" in locked.stdout


@pytest.mark.workflow("CLI-42", case="success", kind="real")
def test_prompt_show_prints_the_template_and_its_rendering(tmp_path: Path) -> None:
    template = run_cli("prompt", "show", home=tmp_path)
    rendered = run_cli("prompt", "show", "--rendered", home=tmp_path)
    assert template.returncode == rendered.returncode == 0
    for name in ("context", "vocabulary", "language", "fields"):
        assert f"{{{name}}}" in template.stdout
        assert f"{{{name}}}" not in rendered.stdout
    assert template.stdout.splitlines()[0] == rendered.stdout.splitlines()[0]
    assert all(word in rendered.stdout for word in SCHEMA)


@pytest.mark.workflow("CLI-42", case="success", kind="simulated")
def test_the_shown_template_is_what_a_run_sends(tmp_path: Path) -> None:
    """Shown, saved and used unchanged; then with a vocabulary and a language."""
    album = Album(tmp_path)
    save_photo(album.photos / "1.jpg", 1, date="2026:05:01 10:00:00", gps=OBIDOS)
    template = tmp_path / "template.txt"
    template.write_text(run_cli("prompt", "show", home=tmp_path).stdout, encoding="utf-8")
    vocabulary = tmp_path / "vocabulary.json"
    vocabulary.write_text(json.dumps({"tags": ["castle", "harbour"]}), encoding="utf-8")
    custom = ["--vocabulary", str(vocabulary), "--tag-language", "Portuguese"]
    with serve(FakeModel()) as model:
        for options in ([], ["--prompt-template", str(template)], custom):
            result = album.tag(model, "--dry-run", *options)
            assert result.returncode == 0, result.stderr
        plain, same, rich = model.prompts
    assert plain == same
    for text in ("2026-05-01", "Óbidos, Leiria, Portugal"):
        assert text in plain and text in rich
    for text in ("harbour", "Portuguese"):
        assert text not in plain and text in rich
    assert all(word in rich for word in SCHEMA)


BAD_TEMPLATES = [
    pytest.param("Tag it. {fields} {subject}", "unknown placeholder(s) {subject}", id="unknown"),
    pytest.param("Tag it. {fields", "malformed placeholder syntax", id="unclosed"),
    pytest.param("Tag it. {max_tags:s} {fields}", "invalid format", id="format"),
    pytest.param("  \n", "prompt template is empty", id="empty"),
]


@pytest.mark.workflow("CLI-42", case="safety", kind="simulated")
@pytest.mark.parametrize(("text", "message"), BAD_TEMPLATES)
def test_a_malformed_template_stops_the_run(tmp_path: Path, text: str, message: str) -> None:
    album = Album(tmp_path)
    save_photo(album.photos / "1.jpg", 1)
    template = tmp_path / "template.txt"
    template.write_text(text, encoding="utf-8")
    with serve(FakeModel()) as model:
        result = album.tag(model, "--prompt-template", str(template))
        assert not model.calls
    assert result.returncode == 1
    assert message in result.stderr
    assert not album.db.exists()


@pytest.mark.workflow("CLI-42", case="safety", kind="simulated")
def test_a_template_without_the_schema_gets_it_back(tmp_path: Path) -> None:
    album = Album(tmp_path)
    save_photo(album.photos / "1.jpg", 1)
    template = tmp_path / "template.txt"
    template.write_text("Only name the birds.", encoding="utf-8")
    with serve(FakeModel()) as model:
        result = album.tag(model, "--dry-run", "--prompt-template", str(template))
        assert result.returncode == 0, result.stderr
        (prompt,) = model.prompts
    assert prompt.startswith("Only name the birds.")
    assert all(word in prompt for word in SCHEMA)
