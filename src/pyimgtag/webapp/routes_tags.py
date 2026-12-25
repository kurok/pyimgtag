"""Tags management UI routes as a reusable APIRouter factory."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>pyimgtag Tags</title>
  <style>
    __NAV_STYLES__
    .tags-toolbar{padding:16px 32px;display:flex;align-items:center;gap:12px}
    .search-inp{padding:8px 12px;border:1px solid var(--border);border-radius:var(--radius-sm);
                font-size:13px;font-family:inherit;color:var(--text);background:var(--surface);
                outline:none;box-shadow:var(--shadow-sm);width:260px;
                transition:border-color .15s,box-shadow .15s}
    .search-inp:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(0,113,227,.15)}
    #list{padding:0 32px 32px;display:flex;flex-direction:column;gap:4px}
    .row{display:flex;align-items:center;gap:8px;padding:10px 14px;
         background:var(--surface);border-radius:var(--radius-sm);
         box-shadow:var(--shadow-sm);transition:box-shadow .15s}
    .row:hover{box-shadow:var(--shadow-md)}
    .tag-name{flex:1;font-size:13px;font-weight:500}
    .tag-name a{color:var(--text);text-decoration:none;
                 border-bottom:1px dotted transparent;cursor:pointer}
    .tag-name a:hover{color:var(--accent);border-bottom-color:var(--accent)}
    .cnt{font-size:12px;color:var(--muted);min-width:56px;text-align:right}
    .row-btn{padding:5px 10px;font-size:12px;font-weight:500;border-radius:6px;
             border:1px solid var(--border);background:transparent;color:var(--muted);
             cursor:pointer;transition:all .15s}
    .row-btn:hover{border-color:var(--accent);color:var(--accent)}
    .row-btn.danger{color:var(--danger);border-color:rgba(255,59,48,.3)}
    .row-btn.danger:hover{background:rgba(255,59,48,.05)}
  </style>
</head>
<body>
__NAV__
<main id="main">
__MODAL_HTML__
__MODAL_JS__
<div class="page-hdr">
  <h1 class="page-title">Tags</h1>
  <span id="status" class="page-meta">Loading\u2026</span>
</div>
<div class="tags-toolbar">
  <input class="search-inp" id="search" aria-label="Filter tags" placeholder="Filter tags\u2026"
         oninput="filterTags(this.value)">
</div>
<div id="list"></div>
<script>
let allTags = [];

// Sends a rename/merge/delete. On success the modal closes and the list
// reloads; on any failure the server's reason stays visible in the modal.
async function postChange(path, body) {
  try {
    await apiFetch('__API_BASE__' + path, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
  } catch (err) {
    showModalError(err.message);
    return;
  }
  closeModal();
  load();
}

async function load() {
  const status = document.getElementById('status');
  status.textContent = 'Loading\u2026';
  try {
    allTags = await apiFetch('__API_BASE__/api/tags');
  } catch (err) {
    status.textContent = 'Could not load tags';
    showLoadError('list', err.message, retryFor(err, load));
    return;
  }
  status.textContent = allTags.length + ' tags';
  render(allTags);
}

function render(tags) {
  const el = document.getElementById('list');
  el.innerHTML = '';
  if (!allTags.length) {
    renderEmpty(el, 'No tags yet', 'Tag your photos first:', 'pyimgtag run --input-dir <folder>');
    return;
  }
  if (!tags.length) {
    renderEmpty(el, 'No tags match this filter');
    return;
  }
  for (const t of tags) {
    const row = document.createElement('div');
    row.className = 'row';

    const nameEl = document.createElement('span');
    nameEl.className = 'tag-name';
    // Click the tag name to open the Query page filtered to images with
    // this tag. textContent on the anchor keeps unescaped tag values
    // safe (no innerHTML interpolation).
    const nameLink = document.createElement('a');
    nameLink.href = '/query?tag=' + encodeURIComponent(t.tag);
    nameLink.title = 'Search images with this tag';
    nameLink.textContent = t.tag;
    nameEl.appendChild(nameLink);
    const cntEl = document.createElement('span');
    cntEl.className = 'cnt';
    cntEl.textContent = t.count + '\u00a0img';

    const renBtn = document.createElement('button');
    renBtn.className = 'row-btn';
    renBtn.textContent = 'Rename';
    renBtn.addEventListener('click', () => {
      openModal(
        'Rename tag',
        'Renaming "' + t.tag + '" will update all ' + t.count + ' images.',
        '<input class="inp" id="m-inp" aria-label="New tag name" />',
        'Rename', 'btn-primary',
        async () => {
          const val = document.getElementById('m-inp').value.trim();
          await postChange('/api/tags/rename', {old_tag: t.tag, new_tag: val});
        }
      );
      document.getElementById('m-inp').value = t.tag;
      setTimeout(() => document.getElementById('m-inp').focus(), 50);
    });

    const merBtn = document.createElement('button');
    merBtn.className = 'row-btn';
    merBtn.textContent = 'Merge into';
    merBtn.addEventListener('click', () => {
      openModal(
        'Merge tag',
        'Merge "' + t.tag + '" into which tag? The source tag is removed.',
        '<input class="inp" id="m-inp" aria-label="Merge into tag" placeholder="Target tag" />',
        'Merge', 'btn-primary',
        async () => {
          const val = document.getElementById('m-inp').value.trim();
          await postChange('/api/tags/merge', {source_tag: t.tag, target_tag: val});
        }
      );
      setTimeout(() => document.getElementById('m-inp').focus(), 50);
    });

    const delBtn = document.createElement('button');
    delBtn.className = 'row-btn danger';
    delBtn.textContent = 'Delete';
    delBtn.addEventListener('click', () => {
      openModal(
        'Delete tag',
        'Remove "' + t.tag + '" from all ' + t.count + ' images? Cannot be undone.',
        '',
        'Delete', 'btn-danger-text',
        async () => {
          await postChange('/api/tags/delete', {tag: t.tag});
        }
      );
    });

    row.appendChild(nameEl);
    row.appendChild(cntEl);
    row.appendChild(renBtn);
    row.appendChild(merBtn);
    row.appendChild(delBtn);
    el.appendChild(row);
  }
}

function filterTags(q) {
  const lower = q.toLowerCase();
  render(lower ? allTags.filter(t => t.tag.toLowerCase().includes(lower)) : allTags);
}

load();
</script>
</main>
</body>
</html>"""


def render_tags_html(api_base: str = "") -> str:
    """Return the tags UI HTML with the given API base prefix inserted."""
    from pyimgtag.webapp.nav import MODAL_HTML, MODAL_JS, NAV_STYLES, render_nav

    return (
        _HTML_TEMPLATE.replace("__API_BASE__", api_base)
        .replace("__NAV__", render_nav("tags"))
        .replace("__NAV_STYLES__", NAV_STYLES)
        .replace("__MODAL_HTML__", MODAL_HTML)
        .replace("__MODAL_JS__", MODAL_JS)
    )


def build_tags_router(db: "ProgressDB", api_base: str = "") -> Any:
    """Build and return a FastAPI APIRouter for the tags management UI.

    Args:
        db: An open ProgressDB instance.
        api_base: URL prefix inserted into HTML (e.g. ``"/tags"`` or ``""``).

    Returns:
        A configured APIRouter ready to be included in a FastAPI app.

    Raises:
        ImportError: If fastapi is not installed.
    """
    try:
        from fastapi import APIRouter, Body, HTTPException
        from fastapi.responses import HTMLResponse
        from pydantic import BaseModel
    except ImportError as exc:
        raise ImportError(
            "fastapi is required for the tags UI. Install with: pip install 'pyimgtag[review]'"
        ) from exc

    class _RenameBody(BaseModel):
        old_tag: str
        new_tag: str

    class _MergeBody(BaseModel):
        source_tag: str
        target_tag: str

    class _DeleteBody(BaseModel):
        tag: str

    router = APIRouter()

    def _checked(write: Any, source: str, target: str | None = None) -> int:
        """Check then write in one locked step; 404 unknown tag, 422 no-op.

        Holding the DB lock across both keeps a concurrent delete from landing
        between the check and the write and turning it into a silent 0.
        """
        from pyimgtag.tag_changes import TagChangeError, check_tag_change

        with db._lock:
            try:
                check_tag_change(db.get_tag_counts(), source, target)
            except TagChangeError as exc:
                status = 404 if exc.kind == "not_found" else 422
                raise HTTPException(status_code=status, detail=str(exc)) from None
            return int(write())

    @router.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return render_tags_html(api_base)

    @router.get("/api/tags")
    async def list_tags() -> list[dict]:
        counts = await asyncio.to_thread(db.get_tag_counts)
        return [{"tag": t, "count": c} for t, c in counts]

    async def rename_tag(body: _RenameBody = Body(...)) -> dict:
        # Tag mutations rewrite every tagged row: run them off the event loop.
        count = await asyncio.to_thread(
            _checked, lambda: db.rename_tag(body.old_tag, body.new_tag), body.old_tag, body.new_tag
        )
        return {"ok": True, "count": count}

    rename_tag.__annotations__["body"] = _RenameBody
    router.post("/api/tags/rename")(rename_tag)

    async def merge_tags(body: _MergeBody = Body(...)) -> dict:
        count = await asyncio.to_thread(
            _checked,
            lambda: db.merge_tags(body.source_tag, body.target_tag),
            body.source_tag,
            body.target_tag,
        )
        return {"ok": True, "count": count}

    merge_tags.__annotations__["body"] = _MergeBody
    router.post("/api/tags/merge")(merge_tags)

    async def delete_tag(body: _DeleteBody = Body(...)) -> dict:
        count = await asyncio.to_thread(_checked, lambda: db.delete_tag(body.tag), body.tag)
        return {"ok": True, "count": count}

    delete_tag.__annotations__["body"] = _DeleteBody
    router.post("/api/tags/delete")(delete_tag)

    return router
