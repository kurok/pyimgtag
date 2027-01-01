"""Image query builder UI routes as a reusable APIRouter factory."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>pyimgtag Query</title>
  <style>
    __NAV_STYLES__
    .filter-card{margin:20px 32px 0;background:var(--surface);
                 border-radius:var(--radius-md);box-shadow:var(--shadow-sm);
                 padding:18px 20px}
    .filter-row{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end}
    .field{display:flex;flex-direction:column;gap:5px}
    .field label{font-size:11px;font-weight:600;color:var(--muted);
                 text-transform:uppercase;letter-spacing:.4px}
    .field input,.field select{padding:8px 10px;border:1px solid var(--border);
                               border-radius:var(--radius-sm);font-size:13px;
                               font-family:inherit;color:var(--text);background:var(--bg);
                               outline:none;transition:border-color .15s,box-shadow .15s}
    .field input:focus,.field select:focus{border-color:var(--accent);
                                           box-shadow:0 0 0 3px rgba(0,113,227,.15)}
    .field input[type=number]{width:80px}
    #count{padding:14px 32px 0;font-size:13px;color:var(--muted)}
    .pager{display:flex;gap:8px;padding:8px 32px 0}
    .pager[hidden]{display:none}
    .pager .btn:disabled{opacity:.4;cursor:not-allowed}
    #results{padding:12px 32px 32px;overflow-x:auto}
    .cleanup-del{background:rgba(255,59,48,.1);color:var(--danger);padding:2px 7px;
                 border-radius:5px;font-size:11px;font-weight:600}
    .cleanup-rev{background:rgba(255,159,10,.1);color:var(--warn);padding:2px 7px;
                 border-radius:5px;font-size:11px;font-weight:600}
    .cleanup-keep{background:rgba(52,199,89,.1);color:var(--ok,#16a34a);padding:2px 7px;
                  border-radius:5px;font-size:11px;font-weight:600}
    .status-ok{color:var(--ok,#16a34a);font-size:11px;font-weight:600}
    .status-error{color:var(--danger);font-size:11px;font-weight:600}
    .err-msg{font-size:11px;color:var(--danger);margin-top:3px;
             font-family:ui-monospace,'SF Mono',monospace;word-break:break-word}
    .date-cell{font-size:12px;color:var(--muted);white-space:nowrap;
               font-variant-numeric:tabular-nums}
    .judge-cell{font-weight:700;font-size:12px;color:var(--text);
                white-space:nowrap}
    .judge-high{color:#16a34a}
    .judge-mid{color:#d97706}
    .judge-low{color:var(--danger)}
    .media-badge{display:inline-block;background:#1d1d1f;color:#fff;border-radius:4px;
                 padding:1px 5px;font-size:10px;font-weight:600;margin-right:5px;
                 font-variant-numeric:tabular-nums}
    .similar-link{font-size:11px;color:var(--accent);text-decoration:none;
                  white-space:nowrap}
    .similar-link:hover{text-decoration:underline}
    .judge-none{color:var(--muted);font-weight:400}
    /* Hover thumbnail floats next to the cursor without re-laying out the row. */
    #hover-thumb{position:fixed;display:none;z-index:1000;pointer-events:none;
                 background:#fff;border:1px solid var(--border);
                 box-shadow:0 4px 18px rgba(0,0,0,.18);border-radius:6px;
                 padding:3px}
    #hover-thumb img{display:block;max-width:280px;max-height:280px;
                     object-fit:contain;border-radius:4px}
    #hover-thumb.placeholder{padding:8px 12px;font-size:11px;color:var(--muted);
                              font-family:ui-monospace,'SF Mono',monospace}
    .tbl tr.row{cursor:default}
  </style>
</head>
<body>
__NAV__
<main id="main">
<div class="page-hdr">
  <h1 class="page-title">Query</h1>
</div>
<div class="filter-card">
  <div class="filter-row">
    <div class="field"><label for="f_tag">Tag</label>
      <input id="f_tag" autocomplete="off" type="text" placeholder="e.g. sunset"></div>
    <div class="field"><label for="f_text">Has text</label>
      <select id="f_text" autocomplete="off">
        <option value="">any</option>
        <option value="true">yes</option>
        <option value="false">no</option>
      </select></div>
    <div class="field"><label for="f_cleanup">Cleanup</label>
      <select id="f_cleanup" autocomplete="off">
        <option value="">any</option>
        <option value="delete">delete</option>
        <option value="review">review</option>
        <option value="keep">keep</option>
      </select></div>
    <div class="field"><label for="f_cat">Category</label>
      <input id="f_cat" autocomplete="off" type="text" placeholder="e.g. landscape"></div>
    <div class="field"><label for="f_city">City</label>
      <input id="f_city" autocomplete="off" type="text" placeholder="e.g. Kyiv"></div>
    <div class="field"><label for="f_country">Country</label>
      <input id="f_country" autocomplete="off" type="text" placeholder="e.g. UA"></div>
    <div class="field"><label for="f_status">Status</label>
      <select id="f_status" autocomplete="off">
        <option value="">any</option>
        <option value="ok">ok</option>
        <option value="error">error</option>
      </select></div>
    <div class="field"><label for="f_bbox">Bbox</label>
      <input id="f_bbox" autocomplete="off" type="text" size="26" placeholder="lat1,lon1,lat2,lon2"
             title="Geographic box; handed over by the Map page's Show as grid"></div>
    <div class="field"><label for="f_year">Year</label>
      <input id="f_year" autocomplete="off" type="text" size="6" placeholder="2024"></div>
    <div class="field"><label for="f_month">Month</label>
      <input id="f_month" autocomplete="off" type="text" size="8" placeholder="2024-03"></div>
    <div class="field"><label for="f_day">Day</label>
      <input id="f_day" autocomplete="off" type="text" size="11" placeholder="2024-03-17"></div>
    <div class="field"><label for="f_min_judge">Judge ≥</label>
      <input id="f_min_judge" autocomplete="off" type="number" min="1" max="10"
             placeholder="1-10"></div>
    <div class="field"><label for="f_max_judge">Judge ≤</label>
      <input id="f_max_judge" autocomplete="off" type="number" min="1" max="10"
             placeholder="1-10"></div>
    <div class="field"><label for="f_judged">Judged</label>
      <select id="f_judged" autocomplete="off">
        <option value="">any</option>
        <option value="true">scored</option>
        <option value="false">not scored</option>
      </select></div>
    <div class="field"><label for="f_sort">Sort</label>
      <select id="f_sort" autocomplete="off">
        <option value="path_asc">Path (A→Z)</option>
        <option value="path_desc">Path (Z→A)</option>
        <option value="newest">Newest processed</option>
        <option value="oldest">Oldest processed</option>
        <option value="shot_desc">Newest taken</option>
        <option value="shot_asc">Oldest taken</option>
        <option value="judge_desc">Judge score (high→low)</option>
        <option value="judge_asc">Judge score (low→high)</option>
      </select></div>
    <div class="field"><label for="f_limit">Limit</label>
      <input id="f_limit" autocomplete="off" type="number" value="100" min="1" max="5000"></div>
    <button class="btn btn-primary" onclick="search()">Search</button>
  </div>
</div>
<div id="hover-thumb"></div>
<div id="count" role="status" tabindex="-1"></div>
<nav id="pager" class="pager" aria-label="Result pages" hidden>
  <button type="button" id="prevPage" class="btn btn-secondary btn-sm"
          onclick="search(Math.max(0, shown.offset - shown.size))">Previous</button>
  <button type="button" id="nextPage" class="btn btn-secondary btn-sm"
          onclick="search(shown.offset + shown.size, {after: shown.last})">Next</button>
</nav>
<div id="results"></div>
<script>
// Enter in any text filter runs the search, like the button. Selects are
// left alone (Enter there picks an option), and so is Enter that confirms
// IME composition.
document.querySelectorAll('.filter-card input').forEach(el => {
  el.addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); search(); }
  });
});

// The page of results on screen: its filters, where it starts, how long it is and
// its last row (path and sort key).
let shown = {filters: '', offset: 0, size: 0, last: null};
let latest = 0;  // number of the newest search; answers to older ones are dropped

// Every filter: its name in the address and in the API, and the id of its field.
const FIELDS = [
  ['tag', 'f_tag'],
  ['has_text', 'f_text'],
  ['cleanup', 'f_cleanup'],
  ['scene_category', 'f_cat'],
  ['city', 'f_city'],
  ['country', 'f_country'],
  ['status', 'f_status'],
  // The Map page's "Show as grid" lands here with ?bbox=…, and the
  // Timeline page's day link with ?day=…; both must pre-fill and run.
  ['bbox', 'f_bbox'],
  ['year', 'f_year'],
  ['month', 'f_month'],
  ['day', 'f_day'],
  ['min_judge_score', 'f_min_judge'],
  ['max_judge_score', 'f_max_judge'],
  ['judged', 'f_judged'],
  ['sort', 'f_sort'],
  ['limit', 'f_limit'],
];

function readFilters() {
  const params = new URLSearchParams();
  for (const [key, id] of FIELDS) {
    const v = document.getElementById(id).value.trim();
    if (v) params.set(key, v);
  }
  return params;
}

// The address holds the filters and the offset of what is on screen, so that a
// reload, Back, Forward and a shared link show the same page.
let addressed = window.location.search;

function writeAddress(filters, offset, replace) {
  const params = new URLSearchParams(filters);
  if (offset > 0) params.set('offset', offset);
  const query = '?' + params.toString();
  if (query !== window.location.search) {
    history[replace ? 'replaceState' : 'pushState'](null, '', query);
  }
  addressed = window.location.search;
}

function showPager(hasPrevious, hasNext) {
  const prev = document.getElementById('prevPage');
  const next = document.getElementById('nextPage');
  const focused = document.activeElement;
  document.getElementById('pager').hidden = !(hasPrevious || hasNext);
  prev.disabled = !hasPrevious;
  next.disabled = !hasNext;
  // A button that goes off or away would lose the keyboard's place.
  if (focused !== prev && focused !== next) return;
  if (!hasPrevious && !hasNext) document.getElementById('count').focus();
  else if (focused === next && !hasNext) prev.focus();
  else if (focused === prev && !hasPrevious) next.focus();
}

// Zero matches and nothing to match are different answers.
async function libraryIsEmpty() {
  try {
    return (await apiFetch('/review/api/stats')).total === 0;
  } catch (_err) {
    return false;
  }
}

// after: the last row on screen, when what follows it is asked for.
// changed: say that the results are not what they were on the page before.
// replace: the address is corrected, not added to the history.
async function search(offset = 0, {after = null, changed = false, replace = false} = {}) {
  const turn = ++latest;
  const params = readFilters();

  // Another filter, sort or limit starts again at the first page.
  const filters = params.toString();
  if (filters !== shown.filters) {
    offset = 0;
    after = null;
  }
  const size = params.has('limit') ? Number(params.get('limit')) : 100;
  params.set('offset', offset);

  const count = document.getElementById('count');
  const wrap = document.getElementById('results');
  count.textContent = 'Searching\u2026';
  const fetchRows = () => apiFetch('__API_BASE__/api/images?' + params.toString());
  const fetchRow = (at) => {
    params.set('limit', 1);
    params.set('offset', at);
    return fetchRows();
  };
  let rows;
  let hasNext = false;
  let moved = false;
  let resumeAt = 0;
  try {
    rows = await fetchRows();
    // Rows that left or joined the list would be skipped or shown again: the file
    // that was last on screen must still stand right before this page.
    if (after !== null) {
      const before = await fetchRow(offset - 1);
      moved = !before.length || before[0].file_path !== after.path;
    }
    // It does not: go on with what follows that file in the sort order. With
    // nothing after it, the page on screen is loaded again.
    if (moved) {
      const cursor = new URLSearchParams(filters);
      cursor.set('after_path', after.path);
      if (after.key !== null) cursor.set('after_key', after.key);
      const position = await apiFetch('__API_BASE__/api/position?' + cursor.toString());
      resumeAt = position.offset < position.total ? position.offset : shown.offset;
    }
    // A full page may have more behind it: ask for the one row after it.
    if (!moved && size > 0 && rows.length === size) {
      hasNext = (await fetchRow(offset + size)).length > 0;
    }
  } catch (err) {
    if (turn !== latest) return;
    // e.g. a 400 for year=abc: show the server's reason, never "undefined results".
    count.textContent = 'Search failed';
    const again = () => search(offset, {after, changed, replace});
    showLoadError(wrap, err.message, retryFor(err, again));
    return;
  }
  if (turn !== latest) return;
  if (moved) return search(resumeAt, {changed: true, replace});
  // The photos of this page are gone meanwhile. Going back page by page could take
  // a request for each, so start again at the first one.
  if (!rows.length && offset > 0) return search(0, {changed: true, replace});
  const libraryEmpty = !rows.length && await libraryIsEmpty();
  if (turn !== latest) return;
  const end = rows[rows.length - 1];
  shown = {filters, offset, size, last: end ? {path: end.file_path, key: end.sort_key} : null};
  let text;
  if (offset > 0 || hasNext) {
    text = rows.length === 1
      ? 'Result ' + (offset + 1)
      : 'Results ' + (offset + 1) + '\u2013' + (offset + rows.length);
  } else {
    text = rows.length === 1 ? '1 result' : rows.length + ' results';
  }
  count.textContent = (changed ? 'The results changed. ' : '') + text;
  writeAddress(filters, offset, replace);
  showPager(offset > 0, hasNext);
  hideHoverThumb();
  wrap.innerHTML = '';
  if (!rows.length) {
    if (libraryEmpty) {
      renderEmpty(wrap, 'No photos in the library yet', 'Tag a folder of photos first:',
                  'pyimgtag run --input-dir <folder>');
    } else {
      renderEmpty(wrap, 'No images match these filters',
                  'Loosen or clear a filter and search again.');
    }
    return;
  }

  const tbl = document.createElement('table');
  tbl.className = 'tbl';
  const hdr = document.createElement('tr');
  for (const h of ['File','Date','Status','Judge','Tags','Category','Cleanup','Location','']) {
    const th = document.createElement('th');
    th.textContent = h;
    hdr.appendChild(th);
  }
  tbl.appendChild(hdr);

  for (const row of rows) {
    const tr = document.createElement('tr');
    tr.className = 'row';
    // Hover the row → show a 280px thumbnail next to the cursor.
    tr.addEventListener('mouseenter', () => showHoverThumb(row));
    tr.addEventListener('mousemove', moveHoverThumb);
    tr.addEventListener('mouseleave', hideHoverThumb);
    const tdFile = document.createElement('td');
    tdFile.className = 'fname';
    tdFile.title = row.file_path;
    // Click-through: open the review page for this single file in a new tab.
    const fileLink = document.createElement('a');
    fileLink.href = '/review?file=' + encodeURIComponent(row.file_path);
    fileLink.target = '_blank';
    fileLink.rel = 'noopener';
    fileLink.textContent = row.file_name;
    fileLink.style.color = 'inherit';
    tdFile.appendChild(fileLink);

    const tdDate = document.createElement('td');
    tdDate.className = 'date-cell';
    tdDate.textContent = formatPhotoDate(row.image_date);
    if (row.image_date) tdDate.title = row.image_date;

    const tdStatus = document.createElement('td');
    const statusEl = document.createElement('span');
    if (row.status === 'error') {
      statusEl.className = 'status-error';
      statusEl.textContent = 'error';
    } else {
      statusEl.className = 'status-ok';
      statusEl.textContent = row.status || 'ok';
    }
    tdStatus.appendChild(statusEl);

    const tdJudge = document.createElement('td');
    const judgeEl = document.createElement('span');
    judgeEl.className = 'judge-cell';
    if (typeof row.judge_score === 'number') {
      judgeEl.classList.add(judgeColour(row.judge_score));
      judgeEl.textContent = row.judge_score + '/10';
      const tip = row.judge_reason || row.judge_verdict;
      if (tip) judgeEl.title = tip;
    } else {
      judgeEl.classList.add('judge-none');
      judgeEl.textContent = '—';
    }
    tdJudge.appendChild(judgeEl);

    const tdTags = document.createElement('td');
    if (row.status === 'error' && row.error_message) {
      const em = document.createElement('div');
      em.className = 'err-msg';
      em.textContent = row.error_message;
      tdTags.appendChild(em);
    } else {
      for (const t of (row.tags_list || [])) {
        const chip = document.createElement('a');
        chip.className = 'tag-chip';
        chip.style.marginRight = '3px';
        chip.style.textDecoration = 'none';
        chip.style.cursor = 'pointer';
        chip.href = '/query?tag=' + encodeURIComponent(t);
        chip.title = 'Search images with this tag';
        chip.textContent = t;
        tdTags.appendChild(chip);
      }
    }

    const tdCat = document.createElement('td');
    tdCat.textContent = row.scene_category || '';

    const tdClean = document.createElement('td');
    if (row.cleanup_class) {
      const badge = document.createElement('span');
      badge.className = row.cleanup_class === 'delete' ? 'cleanup-del'
        : row.cleanup_class === 'review' ? 'cleanup-rev' : 'cleanup-keep';
      badge.textContent = row.cleanup_class;
      tdClean.appendChild(badge);
    } else {
      tdClean.textContent = '\u2014';
    }

    const tdLoc = document.createElement('td');
    tdLoc.textContent = [row.nearest_city, row.nearest_country].filter(Boolean).join(', ');

    // /query is a table with hover thumbnails rather than a grid with a
    // lightbox, so "More like this" lives on the row. It links to /search,
    // which owns the embedding index.
    const tdSimilar = document.createElement('td');
    const similar = document.createElement('a');
    similar.className = 'similar-link';
    similar.href = '/search?similar_to=' + encodeURIComponent(row.file_path);
    similar.title = 'Find photos that look like this one';
    similar.textContent = 'similar';
    tdSimilar.appendChild(similar);

    // A clip is labelled with its length: "is this the 40-minute one?" is the
    // first question anyone asks of a video row.
    if (row.media_type === 'video') {
      const badge = document.createElement('span');
      badge.className = 'media-badge';
      badge.textContent = row.duration_sec ? formatDuration(row.duration_sec) : 'video';
      tdFile.insertBefore(badge, tdFile.firstChild);
    }

    const cells = [tdFile, tdDate, tdStatus, tdJudge, tdTags, tdCat, tdClean, tdLoc, tdSimilar];
    for (const td of cells) tr.appendChild(td);
    tbl.appendChild(tr);
  }
  wrap.appendChild(tbl);
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const m = Math.floor(total / 60);
  const s = String(total % 60).padStart(2, '0');
  return m + ':' + s;
}

function judgeColour(score) {
  if (score >= 8) return 'judge-high';
  if (score >= 6) return 'judge-mid';
  return 'judge-low';
}

// Render the EXIF capture timestamp. The DB stores either an ISO 8601
// string (Pillow path) or the raw "YYYY:MM:DD HH:MM:SS" exiftool form;
// both should render as a short human date. Falls back to em-dash when
// the field is missing (older rows from before migration v8).
function formatPhotoDate(raw) {
  if (!raw) return '—';
  // exiftool keeps colons in the date portion; ISO 8601 uses dashes.
  const iso = String(raw).replace(/^(\\d{4}):(\\d{2}):(\\d{2})/, '$1-$2-$3');
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(raw).slice(0, 10);
  return d.toLocaleDateString(undefined,
    {year:'numeric', month:'short', day:'2-digit'});
}

// --- Hover thumbnail ---------------------------------------------------------
const _hoverThumb = document.getElementById('hover-thumb');

function showHoverThumb(row) {
  if (!row || !row.file_path) return;
  // Reuse the review thumbnail endpoint — it lives at the unified app's
  // /review prefix. The unified webapp serves /review and /query from
  // the same FastAPI app so a relative URL with that absolute prefix
  // resolves cleanly regardless of how the user opened the page.
  _hoverThumb.innerHTML = '';
  _hoverThumb.classList.remove('placeholder');
  const img = document.createElement('img');
  // A clip has no still to hover, so the first frame the thumbnailer can get
  // is what shows; the badge on the row already says it is a video.
  img.src = '/review/thumbnail?path=' + encodeURIComponent(row.file_path) + '&size=400';
  img.alt = row.file_name || '';
  img.addEventListener('error', () => {
    _hoverThumb.innerHTML = '';
    _hoverThumb.classList.add('placeholder');
    _hoverThumb.textContent = row.file_name || 'thumbnail unavailable';
  });
  _hoverThumb.appendChild(img);
  _hoverThumb.style.display = 'block';
}

function moveHoverThumb(e) {
  // Place the preview to the right of the cursor; if it would overflow
  // the viewport, switch to the left side.
  const padding = 16;
  let x = e.clientX + padding;
  const y = Math.min(window.innerHeight - 320, Math.max(0, e.clientY - 140));
  if (x + 320 > window.innerWidth) {
    x = e.clientX - 320 - padding;
  }
  _hoverThumb.style.left = x + 'px';
  _hoverThumb.style.top = y + 'px';
}

function hideHoverThumb() {
  _hoverThumb.style.display = 'none';
  _hoverThumb.innerHTML = '';
}

// Fills the form from the address and runs its search: on page load (e.g.
// /query?tag=sunset from the Tags page) and on Back and Forward. False when
// the address asks for no search.
function showFromAddress() {
  addressed = window.location.search;
  const params = new URLSearchParams(addressed);
  let asked = params.has('offset');
  for (const [key, id] of FIELDS) {
    const el = document.getElementById(id);
    if (el.tagName === 'SELECT') el.selectedIndex = 0;
    else el.value = el.defaultValue;
    const v = params.get(key);
    if (v != null && v !== '') {
      el.value = v;
      asked = true;
    }
  }
  if (!asked) return false;
  const text = params.get('offset') || '';
  const offset = /^\\d+$/.test(text) && Number.isSafeInteger(Number(text)) ? Number(text) : 0;
  // These filters count as the ones on screen, so search() keeps the offset.
  const size = Number(document.getElementById('f_limit').value || 100);
  shown = {filters: readFilters().toString(), offset, size, last: null};
  search(offset, {replace: true});
  return true;
}

window.addEventListener('popstate', () => {
  // A jump within the page (#…) is not another search.
  if (window.location.search === addressed) return;
  if (showFromAddress()) return;
  // Back to the page as it was before the first search.
  latest++;
  shown = {filters: '', offset: 0, size: 0, last: null};
  document.getElementById('count').textContent = '';
  document.getElementById('results').innerHTML = '';
  showPager(false, false);
  hideHoverThumb();
});

showFromAddress();
</script>
</main>
</body>
</html>"""


def render_query_html(api_base: str = "") -> str:
    """Return the query UI HTML with the given API base prefix inserted."""
    from pyimgtag.webapp.nav import NAV_STYLES, render_nav

    return (
        _HTML_TEMPLATE.replace("__API_BASE__", api_base)
        .replace("__NAV__", render_nav("query"))
        .replace("__NAV_STYLES__", NAV_STYLES)
    )


def build_query_router(db: "ProgressDB", api_base: str = "") -> Any:
    """Build and return a FastAPI APIRouter for the image query builder UI.

    Args:
        db: An open ProgressDB instance.
        api_base: URL prefix inserted into HTML (e.g. ``"/query"`` or ``""``).

    Returns:
        A configured APIRouter ready to be included in a FastAPI app.

    Raises:
        ImportError: If fastapi is not installed.
    """
    try:
        from fastapi import APIRouter, Depends, HTTPException, Query
        from fastapi.responses import HTMLResponse
    except ImportError as exc:
        raise ImportError(
            "fastapi is required for the query UI. Install with: pip install 'pyimgtag[review]'"
        ) from exc

    from pyimgtag.filters import parse_bbox, parse_day, parse_month, parse_year

    def _parsed(parser: Any, raw: str | None) -> Any:
        """Run a ``filters`` parser, turning a bad value into a 400."""
        if not raw:
            return None
        try:
            return parser(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return render_query_html(api_base)

    def asked(
        tag: str | None = None,
        has_text: str | None = None,
        cleanup: str | None = None,
        scene_category: str | None = None,
        city: str | None = None,
        country: str | None = None,
        status: str | None = None,
        min_judge_score: int | None = Query(default=None, ge=-(1 << 63), le=(1 << 63) - 1),
        max_judge_score: int | None = Query(default=None, ge=-(1 << 63), le=(1 << 63) - 1),
        judged: str | None = None,
        bbox: str | None = None,
        year: str | None = None,
        month: str | None = None,
        day: str | None = None,
    ) -> dict[str, Any]:
        """The filters of a request, as ``ProgressDB.query_images`` takes them."""
        box = _parsed(parse_bbox, bbox)
        # Most specific date wins so ?month=…&day=… cannot contradict itself.
        date_prefix = (
            _parsed(parse_day, day) or _parsed(parse_month, month) or _parsed(parse_year, year)
        )
        has_text_bool: bool | None = None
        if has_text == "true":
            has_text_bool = True
        elif has_text == "false":
            has_text_bool = False
        judged_bool: bool | None = None
        if judged == "true":
            judged_bool = True
        elif judged == "false":
            judged_bool = False
        return {
            "tag": tag or None,
            "has_text": has_text_bool,
            "cleanup_class": cleanup or None,
            "scene_category": scene_category or None,
            "city": city or None,
            "country": country or None,
            "status": status or None,
            "min_judge_score": min_judge_score,
            "max_judge_score": max_judge_score,
            "judged": judged_bool,
            "bbox": box,
            "date_prefix": date_prefix,
        }

    @router.get("/api/images")
    async def query_images(
        filters: dict[str, Any] = Depends(asked),
        limit: int | None = Query(default=100, ge=0, le=10_000),
        offset: int = Query(default=0, ge=0, le=(1 << 63) - 1),
        sort: str = "path_asc",
    ) -> list[dict]:
        return db.query_images(**filters, limit=limit, offset=offset, sort=sort, with_sort_key=True)

    @router.get("/api/position")
    async def query_position(
        after_path: str,
        after_key: str | None = None,
        sort: str = "path_asc",
        filters: dict[str, Any] = Depends(asked),
    ) -> dict[str, int]:
        """Where a row read earlier stands in the results, also when it has left them."""
        key: str | float | None = after_key
        if after_key is not None and sort.startswith("judge_"):
            key = _parsed(float, after_key)
        before, total = db.query_position(after_path, key, sort, **filters)
        return {"offset": before, "total": total}

    return router
