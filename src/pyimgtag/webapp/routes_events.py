"""Events and trips UI routes as a reusable APIRouter factory.

Read-and-rename only: detection and album materialization stay in the CLI,
where a run that touches Apple Photos or the filesystem is an explicit act
rather than a side effect of loading a page.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pyimgtag.webapp.nav import DESIGN_CSS as NAV_STYLES
from pyimgtag.webapp.nav import render_nav

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>pyimgtag Events</title>
  <style>
    __NAV_STYLES__
    #summary{padding:14px 32px 0;font-size:13px;color:var(--muted)}
    #cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));
           gap:18px;padding:18px 32px 40px}
    #cards>.load-error{grid-column:1/-1}
    #open-error{margin:0 32px}
    .ev{background:var(--surface);border-radius:var(--radius-md);
        box-shadow:var(--shadow-sm);overflow:hidden;transition:transform .15s,box-shadow .15s}
    .ev:hover{transform:translateY(-2px);box-shadow:var(--shadow-md)}
    .ev-cover{width:100%;height:150px;object-fit:cover;display:block;
              background:var(--bg);cursor:pointer}
    .ev-body{padding:10px 12px 12px}
    .ev-name{font-size:14px;font-weight:600;color:var(--text);cursor:text}
    .ev-name[contenteditable="true"]:focus{outline:2px solid var(--accent);
                                           border-radius:4px;padding:1px 3px}
    .ev-meta{font-size:11px;color:var(--muted);margin-top:4px}
    .ev-trip{display:inline-block;background:#e8f0fe;color:#1a73e8;border-radius:4px;
             padding:1px 6px;font-size:10px;font-weight:600;margin-left:6px}
    .empty{padding:40px 32px;color:var(--muted);font-size:14px}
    .empty code{background:var(--surface);padding:2px 6px;border-radius:4px;
                font-family:ui-monospace,'SF Mono',monospace;font-size:12px}
    #detail{position:fixed;inset:0;background:rgba(0,0,0,.88);display:none;
            flex-direction:column;align-items:center;justify-content:center;gap:12px;z-index:200}
    #detail.open{display:flex}
    #detail-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));
                 gap:10px;max-width:90vw;max-height:74vh;overflow:auto;padding:4px}
    #detail-grid img{width:100%;height:110px;object-fit:cover;border-radius:6px;display:block}
    #detail-title{color:#fff;font-size:17px;font-weight:600}
    #detail-close{position:fixed;top:16px;right:24px;color:#fff;font-size:32px;
                  cursor:pointer;line-height:1;background:none;border:none;padding:0;
                  font-family:inherit}
  </style>
</head>
<body>
__NAV__
<div class="page-hdr">
  <h1 class="page-title">Events</h1>
  <span class="page-meta">Occasions and trips, clustered from capture time and place</span>
</div>
<div id="summary"></div>
<div id="rename-error"></div>
<div id="open-error"></div>
<div id="cards"></div>

<div id="detail" role="dialog" aria-modal="true" aria-labelledby="detail-title"
     onclick="if (event.target === this) closeDetail()">
  <button id="detail-close" type="button" aria-label="Close"
          onclick="closeDetail()">&times;</button>
  <div id="detail-title"></div>
  <div id="detail-grid"></div>
</div>

<script>
const API = '__API_BASE__';
const cards = document.getElementById('cards');
const summary = document.getElementById('summary');

function thumbFor(path, size) {
  return '/review/thumbnail?path=' + encodeURIComponent(path) + '&size=' + size;
}

async function load() {
  let payload;
  try {
    payload = await apiFetch(API + '/api/events');
  } catch (err) {
    // A failed load is not an empty library.
    summary.textContent = 'Could not load events';
    showLoadError(cards, err.message, retryFor(err, load));
    return;
  }
  const events = payload.events || [];
  const s = payload.stats || {};
  summary.textContent = events.length
    ? `${s.events} event(s), ${s.trips} trip(s), ${s.photos} photo(s) assigned`
    : '';

  cards.replaceChildren();
  if (!events.length) {
    const box = document.createElement('div');
    box.className = 'empty';
    box.textContent = 'No events yet. Detect them with:';
    const code = document.createElement('code');
    code.textContent = 'pyimgtag events detect';
    box.appendChild(document.createElement('br'));
    box.appendChild(code);
    cards.appendChild(box);
    return;
  }

  for (const ev of events) {
    const card = document.createElement('div');
    card.className = 'ev';

    const cover = document.createElement('img');
    cover.className = 'ev-cover';
    cover.loading = 'lazy';
    cover.alt = '';
    if (ev.cover) cover.src = thumbFor(ev.cover, 400);
    makeActivatable(cover, 'Open ' + ev.name, () => openDetail(ev, cover));

    const body = document.createElement('div');
    body.className = 'ev-body';

    const name = document.createElement('div');
    name.className = 'ev-name';
    name.contentEditable = 'true';
    name.spellcheck = false;
    name.textContent = ev.name;
    name.dataset.original = ev.name;
    name.onblur = () => rename(ev.id, name);
    name.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); name.blur(); } };

    const meta = document.createElement('div');
    meta.className = 'ev-meta';
    const dates = (ev.started_at || '').slice(0, 10) +
                  (((ev.ended_at || '').slice(0, 10) !== (ev.started_at || '').slice(0, 10))
                    ? ' – ' + (ev.ended_at || '').slice(0, 10) : '');
    const nLabel = ev.photo_count + (ev.photo_count === 1 ? ' photo' : ' photos');
    meta.textContent = [dates, ev.place, nLabel].filter(Boolean).join(' · ');
    if (ev.trip_id !== null && ev.trip_id !== undefined) {
      const trip = document.createElement('span');
      trip.className = 'ev-trip';
      trip.textContent = 'trip';
      meta.appendChild(trip);
    }

    body.appendChild(name);
    body.appendChild(meta);
    card.appendChild(cover);
    card.appendChild(body);
    cards.appendChild(card);
  }
}

// Each event has its own place for an error, so one failure does not hide another.
function errorSlot(id) {
  let slot = document.getElementById('rename-error-' + id);
  if (!slot) {
    slot = document.createElement('div');
    slot.id = 'rename-error-' + id;
    document.getElementById('rename-error').appendChild(slot);
  }
  return slot;
}

// Per event, the number of the latest rename sent and of the latest one saved,
// so that a late answer cannot undo what a newer one did.
const sent = {};
const saved = {};

async function rename(id, el, typed) {
  const value = (typed === undefined ? el.textContent : typed).trim();
  if (!value || value === el.dataset.original) { el.textContent = el.dataset.original; return; }
  const errors = errorSlot(id);
  // What the field shows now; anything typed during the request differs from it.
  const shown = el.textContent;
  const turn = sent[id] = (sent[id] || 0) + 1;
  try {
    await apiFetch(API + '/api/events/' + id + '/name', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: value}),
    });
  } catch (err) {
    if (turn !== sent[id]) return;  // a newer rename has taken its place
    // The former name stays; the typed one is kept for another try.
    if (el.textContent === shown) el.textContent = el.dataset.original;
    showLoadError(errors, 'Could not rename to "' + value + '": ' + err.message,
                  retryFor(err, () => rename(id, el, value)));
    return;
  }
  if (turn < (saved[id] || 0)) return;  // a newer name is already saved
  saved[id] = turn;
  const former = el.dataset.original;
  el.dataset.original = value;
  el.closest('.ev').querySelector('.ev-cover').setAttribute('aria-label', 'Open ' + value);
  if (turn !== sent[id]) {
    // Saved late. A newer request carries what was typed since, and keeps its error.
    if (el.textContent === former) el.textContent = value;
    return;
  }
  errors.replaceChildren();
  if (el.textContent === shown) el.textContent = value;
  // Typed meanwhile and already left: the field's own save saw the former name.
  else if (document.activeElement !== el) rename(id, el);
}

// Focus moves into the dialog when it opens and back to the cover when it closes.
let opener = null;

function closeDetail() {
  document.getElementById('detail').classList.remove('open');
  if (opener && opener.isConnected) opener.focus();
  opener = null;
}

let asked = 0;  // number of the latest event asked for; answers to older ones are dropped
async function openDetail(ev, cover) {
  const turn = ++asked;
  const errors = document.getElementById('open-error');
  let detail;
  try {
    detail = await apiFetch(API + '/api/events/' + ev.id);
  } catch (err) {
    if (turn !== asked) return;
    const name = cover.closest('.ev').querySelector('.ev-name').dataset.original;
    showLoadError(errors, 'Could not open "' + name + '": ' + err.message,
                  retryFor(err, () => openDetail(ev, cover)));
    errors.scrollIntoView({block: 'nearest'});
    return;
  }
  if (turn !== asked) return;
  errors.replaceChildren();
  document.getElementById('detail-title').textContent = detail.name;
  const grid = document.getElementById('detail-grid');
  grid.replaceChildren();
  for (const path of detail.members || []) {
    const img = document.createElement('img');
    img.loading = 'lazy';
    img.alt = '';
    img.src = thumbFor(path, 300);
    grid.appendChild(img);
  }
  opener = cover;
  document.getElementById('detail').classList.add('open');
  document.getElementById('detail-close').focus();
}

window.addEventListener('keydown', (e) => {
  if (!document.getElementById('detail').classList.contains('open')) return;
  if (e.key === 'Escape') closeDetail();
  // Close is the only control in the dialog: Tab stays on it.
  if (e.key === 'Tab') {
    e.preventDefault();
    document.getElementById('detail-close').focus();
  }
});
load();
</script>
</body>
</html>"""


def render_events_html(api_base: str = "") -> str:
    """Render the events page with the nav shell and API base injected."""
    return (
        _HTML_TEMPLATE.replace("__API_BASE__", api_base)
        .replace("__NAV__", render_nav("events"))
        .replace("__NAV_STYLES__", NAV_STYLES)
    )


def build_events_router(db: ProgressDB, api_base: str = "") -> Any:
    """Build a FastAPI APIRouter for the events UI.

    Args:
        db: An open ProgressDB instance.
        api_base: URL prefix inserted into the HTML (e.g. ``"/events"``).

    Returns:
        A configured APIRouter ready to be included in a FastAPI app.

    Raises:
        ImportError: If fastapi is not installed.
    """
    try:
        from fastapi import APIRouter, Body, HTTPException
        from fastapi.responses import HTMLResponse
    except ImportError as exc:
        raise ImportError(
            "fastapi is required for the events UI. Install with: pip install 'pyimgtag[review]'"
        ) from exc

    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return render_events_html(api_base)

    @router.get("/api/events")
    async def list_events() -> dict:
        """Every event with a cover photo for the card grid."""
        events = db.list_events()
        return {"events": events, "stats": db.event_stats()}

    _MAX_SQLITE_INT = (1 << 63) - 1

    @router.get("/api/events/{event_id}")
    async def get_event(event_id: int) -> dict:
        if event_id < 0 or event_id > _MAX_SQLITE_INT:
            raise HTTPException(status_code=404, detail=f"no event with id {event_id}")
        event = db.get_event(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail=f"no event with id {event_id}")
        return event

    @router.post("/api/events/{event_id}/name")
    async def rename_event(event_id: int, payload: dict = Body(...)) -> dict:
        if event_id < 0 or event_id > _MAX_SQLITE_INT:
            raise HTTPException(status_code=404, detail=f"no event with id {event_id}")
        raw_name = payload.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            raise HTTPException(status_code=400, detail="name must not be empty")
        if not db.rename_event(event_id, name[:120]):
            raise HTTPException(status_code=404, detail=f"no event with id {event_id}")
        return {"ok": True, "id": event_id, "name": name[:120]}

    return router
