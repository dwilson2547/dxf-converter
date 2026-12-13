'use strict';

/* Geometry is held in millimetres with the page origin and Y pointing up, the
 * same convention the DXF uses. The SVG draws in "local" space, which is the
 * same millimetres but with Y pointing down, so the scan image lines up. Only
 * two helpers cross between them; everything else stays in model space. */

const SVGNS = 'http://www.w3.org/2000/svg';

const S = {
  id: null,
  page: null,
  paths: [],
  rejects: [],
  report: null,
  sel: new Set(),
  selVert: null,
  view: { k: 1, tx: 0, ty: 0 },
  undo: [],
  redo: [],
  dirty: false,
  inks: [],               // picked ink colours (photo mode); empty = auto
  hiddenLayers: new Set(),
  picking: false,
  pixels: null,           // the photo, drawn to a canvas for the eyedropper
};

const SETTINGS = ['mode', 'min_length_mm', 'border_margin_mm', 'simplify_mm',
  'smooth_mm', 'threshold', 'threshold_value', 'flatten_mm', 'close_gaps_mm',
  'mend_breaks_mm', 'min_area_mm2', 'prune_spur_mm'];

const PHOTO_SETTINGS = ['colors', 'upsample'];
const PHOTO_FLAGS = ['circles', 'square'];

const DEFAULTS = {
  colors: 4, circles: true, square: false, upsample: 0, threshold_value: 200,
  mode: 'outline', min_length_mm: 6, border_margin_mm: 3, simplify_mm: 0.05,
  smooth_mm: 0.6, threshold: 'otsu', flatten_mm: 3, close_gaps_mm: 0,
  mend_breaks_mm: 1, min_area_mm2: 0.3, prune_spur_mm: 1.5,
};

const MODE_HINT = {
  outline: 'Both edges of every stroke. Tracing rides the pen against the '
    + 'object, so the inner edge is the true boundary — measure against that.',
  centerline: 'One curve per stroke, down its middle. Tidier, but sits about '
    + 'half a stroke-width outside the true edge.',
};

/* ---------- coordinate helpers ---------- */

const toLocal = (p) => [p[0], S.page.height_mm - p[1]];
const toModel = (x, y) => [x, S.page.height_mm - y];

function screenToLocal(evt) {
  const g = $('gRoot');
  const pt = new DOMPoint(evt.clientX, evt.clientY);
  const m = g.getScreenCTM();
  if (!m) return [0, 0];
  const p = pt.matrixTransform(m.inverse());
  return [p.x, p.y];
}

/* ---------- undo ---------- */

/* Undo entries hold the paths and the page size together: a rescale changes
 * both, and restoring one without the other would misalign the image. */
const stateNow = () => JSON.stringify({ paths: S.paths, page: S.page });

function restore(entry) {
  const st = JSON.parse(entry);
  S.paths = st.paths;
  S.page = st.page;
  S.sel.clear(); S.selVert = null;
  syncFitField();
  render();
  document.dispatchEvent(new Event('edited'));
}

function pushUndo() {
  S.undo.push(stateNow());
  if (S.undo.length > 60) S.undo.shift();
  S.redo.length = 0;
}

function snapshot() {
  pushUndo();
  S.dirty = true;
  $('editWarn').hidden = false;
  document.dispatchEvent(new Event('edited'));
}

function undo() {
  if (!S.undo.length) return;
  S.redo.push(stateNow());
  restore(S.undo.pop());
}

function redo() {
  if (!S.redo.length) return;
  S.undo.push(stateNow());
  restore(S.redo.pop());
}

/* ---------- scale ----------
 * One control: "Largest dimension". Typing a size rescales what's on screen
 * right away (undoable, edits kept) and is sent as fit_mm on the next detect
 * so a re-detect comes back at the same size. Leaving it empty means "take
 * the scale from the scan's DPI". */

function maxExtent() {
  const ext = extents();
  return ext ? Math.max(ext.hi[0] - ext.lo[0], ext.hi[1] - ext.lo[1]) : 0;
}

function syncFitField() {
  // After undo/redo the field shows the size actually on screen.
  if ($('fit_mm').value.trim() && S.paths.length) $('fit_mm').value = maxExtent().toFixed(2);
}

function applyFit() {
  if (S.busy) return;
  const target = parseFloat($('fit_mm').value);
  const current = maxExtent();
  if (!S.page || !current || !(target > 0) || Math.abs(target - current) < 1e-6) return;
  const k = target / current;
  snapshot();
  for (const p of S.paths) p.points = p.points.map(([x, y]) => [x * k, y * k]);
  S.page = { ...S.page, width_mm: S.page.width_mm * k, height_mm: S.page.height_mm * k };
  S.rejects = S.rejects.map((r) => ({
    ...r, x_mm: r.x_mm * k, y_mm: r.y_mm * k, w_mm: r.w_mm * k, h_mm: r.h_mm * k }));
  render();
  zoomFit();
  toast(`Scaled to ${target.toFixed(2)} mm`);
}

/* Points as the user means them: a circle is one entity, not 360 samples. */
const pointCount = (paths) =>
  paths.reduce((n, p) => n + (p.kind === 'circle' ? 1 : p.points.length), 0);

/* ---------- upload / convert ---------- */

async function upload(file) {
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch('/api/upload', { method: 'POST', body: fd });
  if (res.status === 429) throw new Error(tooManyMessage(res));
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'upload failed');
  const data = await res.json();
  S.id = data.id;
  S.imageUrl = `/api/scan/${data.id}`;
  S.scan = null;                 // a new upload is anonymous work until saved
  document.dispatchEvent(new Event('scan-changed'));
  S.inks = []; S.hiddenLayers.clear(); S.pixels = null; S.report = null;
  $('source').value = data.suggested_source || 'scan';
  $('fit_mm').value = '';
  syncLabels();
  renderInks();
  $('fileName').textContent = data.name;
  if (data.pdf_pages > 1) toast(`Using page 1 of ${data.pdf_pages} — save the page you want as its own PDF to use another`);
  // The export is named after the file unless the user changes it.
  $('expName').value = (data.name || 'profile').replace(/\.[^.]+$/, '')
    .replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'profile';
  showView('editor');
  return data;
}

function readSettings() {
  const s = {};
  for (const key of SETTINGS) {
    const el = $(key);
    s[key] = el.type === 'range' ? parseFloat(el.value) : el.value;
  }
  const dpi = $('dpi').value.trim();
  if (dpi) s.dpi = parseFloat(dpi);
  s.source = $('source').value;
  const fit = $('fit_mm').value.trim();
  if (fit) s.fit_mm = parseFloat(fit);
  for (const key of PHOTO_SETTINGS) s[key] = parseInt($(key).value, 10);
  for (const key of PHOTO_FLAGS) s[key] = $(key).checked;
  s.inks = S.inks;
  return s;
}

/* The inverse of readSettings: put a saved version's settings back into the
 * Detection controls, so Re-detect continues from where that version was. */
function applySettings(st) {
  for (const key of SETTINGS) if (st[key] !== undefined && st[key] !== null) $(key).value = st[key];
  for (const key of PHOTO_SETTINGS) if (st[key] !== undefined && st[key] !== null) $(key).value = st[key];
  for (const key of PHOTO_FLAGS) if (st[key] !== undefined) $(key).checked = !!st[key];
  $('source').value = st.source || 'scan';
  $('fit_mm').value = st.fit_mm ? Number(st.fit_mm).toFixed(2) : '';
  $('dpi').value = st.dpi || '';
  S.inks = Array.isArray(st.inks) ? [...st.inks] : [];
  syncLabels();
  renderInks();
}

/* ---------- busy ----------
 * While a detection (or a version load) is in flight, editing is paused:
 * its result replaces the paths, so any edit made meanwhile would be
 * silently thrown away — or, worse, saved over by the result. */

let busySeq = 0;

function setBusy(on, label = 'Detecting…') {
  S.busy = on;
  $('busy').hidden = !on;
  $('busyText').textContent = label;
  $('editor').classList.toggle('busy-lock', on);
  for (const id of ['reconvert', 'pickInk', 'fit_mm', 'delSelected']) $(id).disabled = on;
  if (on && S.picking) setPicking(false);
  $('undo').disabled = on || !S.undo.length;
  $('redo').disabled = on || !S.redo.length;
  if (!on) $('delSelected').disabled = S.sel.size === 0;
  if (typeof setSaveState === 'function') setSaveState();
}

/* mode 'new': a fresh upload — clean slate. mode 'redetect': same image,
 * new settings — the paths being replaced go onto the undo stack, so a
 * re-detect that made things worse is one Ctrl+Z away. */
async function detect(mode = 'new') {
  const seq = ++busySeq;
  $('status').textContent = 'Detecting…';
  setBusy(true, 'Detecting…');
  clearError('detectErr');
  try {
    // A saved scan re-detects on its stored image (logged in); anonymous work
    // on the upload. Both return the same shape.
    const data = S.scan
      ? await api(`/api/scans/${S.scan.id}/convert`,
        { method: 'POST', auth: true, json: { settings: readSettings() } })
      : await api(`/api/convert/${S.id}`, { method: 'POST', json: readSettings() });
    if (seq !== busySeq) return;            // a newer detection superseded this one

    if (mode === 'redetect' && S.paths.length) {
      pushUndo();
    } else {
      S.undo.length = 0;
      S.redo.length = 0;
    }
    S.page = data.page;
    S.paths = data.paths.map((p) => ({
      points: p.points, closed: p.closed, layer: p.layer, color: p.color, kind: p.kind,
    }));
    S.rejects = data.rejects;
    S.report = data.report;
    S.sel.clear(); S.selVert = null;
    // A re-detect on a saved scan is an unsaved change; a fresh upload isn't.
    S.dirty = mode === 'redetect' && !!S.scan;
    $('editWarn').hidden = true;
    document.dispatchEvent(new Event('edited'));

    render();
    zoomFit();
    renderInks();
    $('status').textContent = `${S.paths.length} paths · ${pointCount(S.paths)} points`;
  } catch (err) {
    if (seq !== busySeq) return;
    $('status').textContent = 'Detection failed';
    if (err.status === 404 && S.paths.length && !S.scan) {
      showError('detectErr', 'The server restarted and lost the uploaded image. Your edits '
        + 'are still here and can be downloaded; re-upload the image to detect again.');
    } else {
      showError('detectErr', err.message);
    }
  } finally {
    if (seq === busySeq) setBusy(false);
  }
}

/* ---------- layers ---------- */

const visible = (p) => !S.hiddenLayers.has(p.layer);

function layers() {
  const seen = new Map();
  for (const p of S.paths) {
    const key = p.layer || 'PROFILE';
    if (!seen.has(key)) seen.set(key, { name: key, color: p.color, n: 0 });
    seen.get(key).n += 1;
  }
  return [...seen.values()];
}

function renderLayers() {
  const ls = layers();
  $('expLayerRow').hidden = ls.length > 1;   // naming applies to single-layer exports
  $('layersSection').hidden = ls.length < 2;
  const list = $('layerList');
  list.innerHTML = '';
  for (const l of ls) {
    const row = document.createElement('label');
    row.className = 'layer-row';
    row.innerHTML = `<input type="checkbox" ${S.hiddenLayers.has(l.name) ? '' : 'checked'}>
      <span class="swatch" style="background:${l.color || '#2fbf71'}"></span>
      <span>${l.name}</span><span class="count">${l.n}</span>`;
    row.querySelector('input').addEventListener('change', (e) => {
      if (e.target.checked) S.hiddenLayers.delete(l.name);
      else S.hiddenLayers.add(l.name);
      S.sel.clear(); S.selVert = null;
      render();
    });
    list.appendChild(row);
  }
}

/* ---------- eyedropper ---------- */

function renderInks() {
  const box = $('inkChips');
  box.innerHTML = '';
  const auto = !S.inks.length;
  const shown = auto ? ((S.report && S.report.palette && S.report.palette.inks) || []) : S.inks;
  for (const hex of shown) {
    const chip = document.createElement('span');
    chip.className = 'chip' + (auto ? ' auto' : '');
    chip.innerHTML = `<span class="swatch" style="background:${hex}"></span>${hex}`;
    if (!auto) {
      chip.title = 'Remove';
      chip.onclick = () => {
        S.inks = S.inks.filter((h) => h !== hex);
        renderInks();
        redetect();
      };
    }
    box.appendChild(chip);
  }
  if (auto && !shown.length) box.innerHTML = '<span class="muted">auto</span>';
  $('inkHint').hidden = !auto;
}

function loadPixels() {
  if (S.pixels) return Promise.resolve(S.pixels);
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = img.naturalWidth; c.height = img.naturalHeight;
      const ctx = c.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(img, 0, 0);
      S.pixels = { ctx, w: c.width, h: c.height };
      resolve(S.pixels);
    };
    img.onerror = () => reject(new Error('could not read the image for picking'));
    img.src = S.imageUrl;
  });
}

async function pickAt(lx, ly) {
  const px = await loadPixels();
  const x = Math.round(lx / S.page.width_mm * px.w);
  const y = Math.round(ly / S.page.height_mm * px.h);
  // Median of a small patch, so one noisy pixel doesn't become the ink.
  const r = 2;
  const d = px.ctx.getImageData(Math.max(0, x - r), Math.max(0, y - r), 2 * r + 1, 2 * r + 1).data;
  const ch = [[], [], []];
  for (let i = 0; i < d.length; i += 4) for (let k = 0; k < 3; k++) ch[k].push(d[i + k]);
  const med = ch.map((v) => v.sort((a, b) => a - b)[v.length >> 1]);
  const hex = '#' + med.map((v) => v.toString(16).padStart(2, '0')).join('');
  // The first pick adds to what auto found rather than replacing it.
  if (!S.inks.length && S.report && S.report.palette) S.inks = [...S.report.palette.inks];
  if (!S.inks.includes(hex)) S.inks.push(hex);
  setPicking(false);
  renderInks();
  redetect();
}

let statusBeforePick = '';
function setPicking(on) {
  if (on && !S.picking) statusBeforePick = $('status').textContent;
  S.picking = on;
  $('pickInk').classList.toggle('active', on);
  $('svg').classList.toggle('picking', on);
  $('status').textContent = on ? 'Click an ink colour on the image…' : statusBeforePick;
}

async function redetect() {
  if (S.dirty) {
    const ok = await confirmDialog({
      title: 'Re-detect?',
      body: 'Re-detecting replaces the paths, including your hand edits. '
        + 'You can bring them back afterwards with Undo (Ctrl+Z).',
      confirmLabel: 'Re-detect',
    });
    if (!ok) return;
  }
  await detect('redetect');
}

/* ---------- geometry ---------- */

function pathLength(p) {
  let total = 0;
  for (let i = 1; i < p.points.length; i++) {
    total += Math.hypot(p.points[i][0] - p.points[i - 1][0],
                        p.points[i][1] - p.points[i - 1][1]);
  }
  if (p.closed && p.points.length > 2) {
    const a = p.points[0], b = p.points[p.points.length - 1];
    total += Math.hypot(a[0] - b[0], a[1] - b[1]);
  }
  return total;
}

function extents() {
  let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity];
  for (const p of S.paths) {
    for (const q of p.points) {
      lo = [Math.min(lo[0], q[0]), Math.min(lo[1], q[1])];
      hi = [Math.max(hi[0], q[0]), Math.max(hi[1], q[1])];
    }
  }
  return Number.isFinite(lo[0]) ? { lo, hi } : null;
}

/* pageH: the page height the points were measured on. A compared version
 * may have been scaled differently, so it flips Y on its own page. */
function dParam(p, pageH = null) {
  const h = pageH ?? S.page.height_mm;
  const pts = p.points.map(([x, y]) => [x, h - y]);
  if (!pts.length) return '';
  let d = `M ${pts[0][0].toFixed(3)} ${pts[0][1].toFixed(3)}`;
  for (let i = 1; i < pts.length; i++) {
    d += ` L ${pts[i][0].toFixed(3)} ${pts[i][1].toFixed(3)}`;
  }
  return d + (p.closed ? ' Z' : '');
}

/* ---------- render ---------- */

function el(name, attrs, cls) {
  const node = document.createElementNS(SVGNS, name);
  for (const k in attrs) node.setAttribute(k, attrs[k]);
  if (cls) node.setAttribute('class', cls);
  return node;
}

function render() {
  const svg = $('svg');
  svg.innerHTML = '';
  if (!S.page) return;

  const { k, tx, ty } = S.view;
  const g = el('g', { id: 'gRoot', transform: `translate(${tx},${ty}) scale(${k})` });
  svg.appendChild(g);

  // Scan underlay.
  if ($('showScan').checked) {
    g.appendChild(el('image', {
      href: S.imageUrl, x: 0, y: 0,
      width: S.page.width_mm, height: S.page.height_mm,
      opacity: 0.35, preserveAspectRatio: 'none',
    }));
  }

  // Breaks the converter joined: always shown, since it added ink there.
  for (const r of S.rejects) {
    if (r.reason !== 'mended') continue;
    g.appendChild(el('circle', {
      cx: r.x_mm + r.w_mm / 2, cy: S.page.height_mm - r.y_mm - r.h_mm / 2,
      r: Math.max(r.w_mm, r.h_mm) / 2 + 2, 'stroke-width': 1.4 / k,
    }, 'mend'));
  }

  // What the filters threw away.
  if ($('showRejects').checked) {
    for (const r of S.rejects) {
      if (r.reason === 'mended') continue;
      g.appendChild(el('rect', {
        x: r.x_mm - 1, y: S.page.height_mm - r.y_mm - r.h_mm - 1,
        width: r.w_mm + 2, height: r.h_mm + 2,
        'stroke-width': 1.2 / k,
      }, 'reject'));
    }
  }

  // Compare: the other version as a ghost. Flipped, it's drawn on top in
  // full colour and the current geometry becomes the ghost.
  const cmp = S.compare;
  const drawCompare = (front) => {
    const layer = el('g', { opacity: cmp.opacity }, 'compare-layer');
    for (const p of cmp.paths) {
      if (!visible(p)) continue;
      const line = el('path', { d: dParam(p, cmp.pageH), 'stroke-width': (front ? 1.6 : 1.4) / k,
                                'stroke-dasharray': front ? 'none' : `${4 / k} ${3 / k}` },
                      front ? 'geom compare-front' : 'ghost-path');
      if (front && p.color) line.style.stroke = p.color;
      layer.appendChild(line);
    }
    g.appendChild(layer);
  };
  if (cmp && !cmp.flip) drawCompare(false);

  // Geometry: a fat invisible hit line under a thin visible one.
  S.paths.forEach((p, i) => {
    if (!visible(p)) return;
    const d = dParam(p);
    const hit = el('path', { d, 'stroke-width': 8 / k }, 'geom-hit');
    hit.dataset.path = i;
    g.appendChild(hit);
    const ghosted = cmp && cmp.flip;
    const line = el('path', { d, 'stroke-width': 1.6 / k },
                    (ghosted ? 'ghost-path current-ghost' : 'geom') + (S.sel.has(i) ? ' sel' : ''));
    if (ghosted) line.setAttribute('stroke-dasharray', `${4 / k} ${3 / k}`);
    else if (p.color && !S.sel.has(i)) line.style.stroke = p.color;
    g.appendChild(line);
  });
  if (cmp && cmp.flip) drawCompare(true);
  if (typeof renderStencilOverlay === 'function') renderStencilOverlay(g, k);
  if (typeof renderSignOverlay === 'function') renderSignOverlay(g, k);

  // Vertices of the selection only — all of them at once is unreadable.
  if ($('showVerts').checked) {
    for (const i of S.sel) {
      const p = S.paths[i];
      if (!p) continue;
      p.points.forEach((q, j) => {
        const [lx, ly] = toLocal(q);
        const isSel = S.selVert && S.selVert.path === i && S.selVert.index === j;
        const c = el('circle', {
          cx: lx, cy: ly, r: 3.2 / k, 'stroke-width': 1.2 / k,
        }, 'vert' + (isSel ? ' sel' : ''));
        c.dataset.path = i;
        c.dataset.index = j;
        g.appendChild(c);
      });
    }
  }

  renderStats();
  renderLayers();
  renderPathList();
  // The status bar follows the geometry (it used to keep the last detection's
  // counts after edits). Messages like "Detecting…" own it while busy/picking.
  if (!S.busy && !S.picking) {
    const head = S.scan ? `${S.scan.name} · ${S.scan.current ? `v${S.scan.current}` : 'unsaved'}`
      + `${S.dirty ? ' (edited)' : ''} · ` : '';
    $('status').textContent = `${head}${S.paths.length} paths · ${pointCount(S.paths)} points`;
  }
  if (S.compare && typeof updateCompareStats === 'function') updateCompareStats();
  $('delSelected').disabled = S.busy || S.sel.size === 0;
  $('undo').disabled = S.busy || !S.undo.length;
  $('redo').disabled = S.busy || !S.redo.length;
}

function renderStats() {
  const r = S.report;
  if (!r) return;
  const ext = extents();
  const size = ext
    ? `${(ext.hi[0] - ext.lo[0]).toFixed(2)} × ${(ext.hi[1] - ext.lo[1]).toFixed(2)} mm`
    : '—';
  const verts = pointCount(S.paths);

  if (r.source === 'photo') {
    $('stats').innerHTML = `
      <span class="k">Size</span><span class="v big">${size}</span>
      <span class="k">Scale</span><span class="v">${r.dpi_source}</span>
      <span class="k">Paths</span><span class="v">${S.paths.length}</span>
      <span class="k">Circles</span><span class="v">${S.paths.filter((p) => p.kind === 'circle').length}</span>
      <span class="k">Points</span><span class="v">${verts}</span>
      <span class="k">Specks</span><span class="v">${r.dropped_small}</span>
      <span class="k">Halo slivers</span><span class="v">${r.dropped_halo}</span>
      <span class="k">Low contrast</span><span class="v">${r.dropped_contrast}</span>`;
    return;
  }
  $('stats').innerHTML = `
    <span class="k">Size</span><span class="v big">${size}</span>
    <span class="k">Scan</span><span class="v">${r.dpi} DPI</span>
    <span class="k">Paths</span><span class="v">${S.paths.length}</span>
    <span class="k">Points</span><span class="v">${verts}</span>
    <span class="k">Border artifacts</span><span class="v">${r.dropped_border}</span>
    <span class="k">Specks</span><span class="v">${r.dropped_small}</span>
    <span class="k">Breaks mended</span><span class="v">${r.mended || 0}</span>
    <span class="k">Too short</span><span class="v">${r.dropped_short}</span>`;
}

function renderPathList() {
  const list = $('pathList');
  list.innerHTML = '';
  $('pathCount').textContent = S.paths.length ? `(${S.paths.length})` : '';

  const rows = S.paths
    .map((p, i) => ({ i, p, len: pathLength(p), n: p.points.length, closed: p.closed }))
    .filter((row) => visible(row.p))
    .sort((a, b) => a.len - b.len);

  if (!rows.length) {
    const photo = S.report && S.report.source === 'photo';
    list.innerHTML = `<div class="empty">${
      S.paths.length ? 'Every layer is hidden — tick one under Layers.'
        : photo ? 'Nothing detected. Pick an ink colour on the image, or raise Colours.'
          : 'Nothing detected. Try lowering Min length or Border margin.'}</div>`;
  }
  for (const row of rows) {
    const div = document.createElement('div');
    div.className = 'path-row' + (S.sel.has(row.i) ? ' sel' : '');
    div.innerHTML = `
      <span>#${row.i}</span>
      ${row.p.color ? `<span class="swatch" style="background:${row.p.color}"></span>` : ''}
      <span class="tag">${row.p.kind === 'circle' ? 'circle' : (row.closed ? 'closed' : 'open')}</span>
      <span class="tag">${row.n} pts</span>
      <span class="len">${row.len.toFixed(1)} mm</span>
      <span class="del" title="Delete">✕</span>`;
    div.onclick = (e) => {
      if (e.target.classList.contains('del')) {
        snapshot();
        S.paths.splice(row.i, 1);
        S.sel.clear(); S.selVert = null;
        render();
        return;
      }
      if (!e.shiftKey) S.sel.clear();
      S.sel.add(row.i);
      S.selVert = null;
      render();
    };
    list.appendChild(div);
  }
}

/* ---------- view ---------- */

function zoomFit() {
  const svg = $('svg');
  const rect = svg.getBoundingClientRect();
  const ext = extents();
  let w, h, cx, cy;
  if (ext) {
    const pad = 8;
    w = ext.hi[0] - ext.lo[0] + pad * 2;
    h = ext.hi[1] - ext.lo[1] + pad * 2;
    cx = ext.lo[0] - pad;
    cy = S.page.height_mm - ext.hi[1] - pad;
  } else {
    w = S.page.width_mm; h = S.page.height_mm; cx = 0; cy = 0;
  }
  const k = Math.min(rect.width / w, rect.height / h) || 1;
  S.view = {
    k,
    tx: -cx * k + (rect.width - w * k) / 2,
    ty: -cy * k + (rect.height - h * k) / 2,
  };
  render();
}

/* ---------- interaction ---------- */

function setupCanvas() {
  const svg = $('svg');
  let mode = null;      // 'pan' | 'vert' | 'band'
  let start = null;
  let bandEl = null;

  svg.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (!S.page) return;
    const rect = svg.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const factor = Math.exp(-e.deltaY * 0.0015);
    const k = Math.max(0.05, Math.min(400, S.view.k * factor));
    const scale = k / S.view.k;
    S.view.tx = mx - (mx - S.view.tx) * scale;
    S.view.ty = my - (my - S.view.ty) * scale;
    S.view.k = k;
    render();
  }, { passive: false });

  svg.addEventListener('pointerdown', (e) => {
    if (!S.page) return;
    if (S.picking) {
      const [lx, ly] = screenToLocal(e);
      pickAt(lx, ly).catch((err) => showError('detectErr', err.message));
      return;
    }
    svg.setPointerCapture(e.pointerId);
    const target = e.target;

    if (target.classList.contains('vert')) {
      const pi = +target.dataset.path, vi = +target.dataset.index;
      S.selVert = { path: pi, index: vi };
      snapshot();
      S.paths[pi].kind = 'poly';   // a hand-moved point means it's no longer a circle
      mode = 'vert';
      start = { pi, vi };
      render();
      return;
    }

    if (target.classList.contains('geom-hit')) {
      const pi = +target.dataset.path;
      // Ctrl/Cmd+click (or Alt+click, which some Linux desktops grab for
      // window dragging) adds a point on the segment; keep the button down
      // to drag it straight away.
      if (e.ctrlKey || e.metaKey || e.altKey) {
        const vi = insertPoint(pi, screenToLocal(e));
        mode = 'vert';
        start = { pi, vi };
        return;
      }
      if (!e.shiftKey) S.sel.clear();
      S.sel.has(pi) ? S.sel.delete(pi) : S.sel.add(pi);
      S.selVert = null;
      render();
      return;
    }

    if (e.shiftKey) {
      mode = 'band';
      start = screenToLocal(e);
      bandEl = el('rect', { 'stroke-width': 1 / S.view.k }, 'band');
      $('gRoot').appendChild(bandEl);
      return;
    }

    mode = 'pan';
    start = { x: e.clientX, y: e.clientY, tx: S.view.tx, ty: S.view.ty };
    svg.classList.add('panning');
  });

  svg.addEventListener('pointermove', (e) => {
    if (S.page) {
      const [lx, ly] = screenToLocal(e);
      const m = toModel(lx, ly);
      $('coords').textContent = `${m[0].toFixed(2)}, ${m[1].toFixed(2)} mm`;
    }
    if (!mode) return;

    if (mode === 'pan') {
      S.view.tx = start.tx + (e.clientX - start.x);
      S.view.ty = start.ty + (e.clientY - start.y);
      render();
    } else if (mode === 'vert') {
      const [lx, ly] = screenToLocal(e);
      S.paths[start.pi].points[start.vi] = toModel(lx, ly);
      render();
    } else if (mode === 'band') {
      const [lx, ly] = screenToLocal(e);
      bandEl.setAttribute('x', Math.min(start[0], lx));
      bandEl.setAttribute('y', Math.min(start[1], ly));
      bandEl.setAttribute('width', Math.abs(lx - start[0]));
      bandEl.setAttribute('height', Math.abs(ly - start[1]));
    }
  });

  svg.addEventListener('pointerup', (e) => {
    if (mode === 'band') {
      const [lx, ly] = screenToLocal(e);
      selectInBand(start[0], start[1], lx, ly, e.ctrlKey || e.metaKey);
      bandEl = null;
    }
    mode = null;
    svg.classList.remove('panning');
    render();
  });
}

function selectInBand(x0, y0, x1, y1, additive) {
  const lo = [Math.min(x0, x1), Math.min(y0, y1)];
  const hi = [Math.max(x0, x1), Math.max(y0, y1)];
  if (!additive) S.sel.clear();
  S.paths.forEach((p, i) => {
    if (!visible(p)) return;
    // A path counts as selected when every point of it is inside the band,
    // so brushing past a big curve doesn't sweep it up with the dirt.
    const inside = p.points.every(([mx, my]) => {
      const [lx, ly] = toLocal([mx, my]);
      return lx >= lo[0] && lx <= hi[0] && ly >= lo[1] && ly <= hi[1];
    });
    if (inside) S.sel.add(i);
  });
  S.selVert = null;
}

/* Adds a point on the segment nearest the click, placed exactly on that
 * segment so the shape is unchanged until the point is moved. Returns its
 * index. */
function insertPoint(pi, [lx, ly]) {
  const p = S.paths[pi];
  const target = toModel(lx, ly);
  let best = { d: Infinity, at: 1, pt: target };

  const n = p.points.length;
  const last = p.closed ? n : n - 1;
  for (let i = 0; i < last; i++) {
    const a = p.points[i], b = p.points[(i + 1) % n];
    const vx = b[0] - a[0], vy = b[1] - a[1];
    const len2 = vx * vx + vy * vy;
    let t = len2 ? ((target[0] - a[0]) * vx + (target[1] - a[1]) * vy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    const on = [a[0] + t * vx, a[1] + t * vy];
    const d = Math.hypot(on[0] - target[0], on[1] - target[1]);
    if (d < best.d) best = { d, at: i + 1, pt: on };
  }

  snapshot();
  p.kind = 'poly';               // an added point means it's no longer a true circle
  p.points.splice(best.at, 0, best.pt);
  S.sel.clear(); S.sel.add(pi);
  S.selVert = { path: pi, index: best.at };
  render();
  return best.at;
}

function deleteSelection() {
  if (S.selVert) {
    const p = S.paths[S.selVert.path];
    if (p && p.points.length > 2) {
      snapshot();
      p.kind = 'poly';
      p.points.splice(S.selVert.index, 1);
      S.selVert = null;
      render();
    } else {
      toast('A path needs at least two points — delete the whole path instead.');
    }
    return;
  }
  if (!S.sel.size) return;
  snapshot();
  const doomed = [...S.sel].sort((a, b) => b - a);
  for (const i of doomed) S.paths.splice(i, 1);
  S.sel.clear();
  render();
}

/* ---------- export ---------- */

async function exportDxf() {
  clearError('exportErr');
  const out = S.paths.filter(visible);
  if (!out.length) {
    showError('exportErr', 'Nothing to export — every path is hidden or deleted.');
    return;
  }
  // One layer (a pen scan): it takes the name from the Layer box.
  const single = layers().length === 1;
  const send = single ? out.map((p) => ({ ...p, layer: $('expLayer').value.trim() || 'PROFILE' })) : out;
  $('export').disabled = true;
  try {
    // Stateless: needs only the paths, so it works even if the server has
    // restarted and lost the upload.
    const res = await fetch('/api/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        paths: send,
        origin: $('expOrigin').value,
        entity: $('expEntity').value,
        scale: 1,
        filename: $('expName').value || 'profile',
      }),
    });
    if (res.status === 429) throw new Error(tooManyMessage(res));
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'export failed');

    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = ($('expName').value || 'profile') + '.dxf';
    a.click();
    URL.revokeObjectURL(url);
    toast('DXF downloaded');
  } catch (err) {
    showError('exportErr', err.message);
  } finally {
    $('export').disabled = false;
  }
}

/* ---------- wiring ---------- */

function syncLabels() {
  const pairs = {
    min_length_mm: 'minLengthVal', border_margin_mm: 'borderVal',
    simplify_mm: 'simplifyVal', smooth_mm: 'smoothVal',
    flatten_mm: 'flattenVal', close_gaps_mm: 'gapsVal', mend_breaks_mm: 'mendVal',
    min_area_mm2: 'areaVal', prune_spur_mm: 'spurVal',
  };
  for (const key in pairs) {
    const unit = key === 'min_area_mm2' ? ' mm²' : ' mm';
    $(pairs[key]).textContent = parseFloat($(key).value).toFixed(2) + unit;
  }
  $('thresholdValueVal').textContent = $('threshold_value').value;
  $('thresholdValueRow').hidden = $('threshold').value !== 'fixed';
  $('modeHint').textContent = MODE_HINT[$('mode').value];
  $('colorsVal').textContent = $('colors').value;
  const photo = $('source').value === 'photo';
  $('photoOpts').hidden = !photo;
  $('scanOpts').hidden = photo;
  $('fitHint').textContent = photo
    ? 'A photo has no real scale: measure the object (e.g. a badge\'s diameter) and enter it.'
    : 'Optional — overrides the scan DPI.';
}

/* Going Home from the editor. Unsaved hand edits are lost, so ask. */
async function leaveEditor() {
  if (S.dirty && !(await confirmDialog({
    title: 'Leave this file?', body: 'Your hand edits on this file will be lost.',
    confirmLabel: 'Discard edits', danger: true }))) return false;
  S.id = null; S.paths = []; S.page = null; S.dirty = false; S.scan = null; S.compare = null;
  document.dispatchEvent(new Event('scan-changed'));
  $('file').value = '';
  return true;
}

function init() {
  for (const key in DEFAULTS) {
    if (PHOTO_FLAGS.includes(key)) $(key).checked = DEFAULTS[key];
    else $(key).value = DEFAULTS[key];
  }
  syncLabels();

  for (const key of [...SETTINGS, ...PHOTO_SETTINGS, 'source']) {
    $(key).addEventListener('input', syncLabels);
  }
  $('fit_mm').addEventListener('change', applyFit);
  $('pickInk').addEventListener('click', () => setPicking(!S.picking));

  const drop = $('drop');
  const handle = async (file) => {
    if (!file) return;
    clearError('dropErr');
    try {
      await upload(file);
      await detect();
    } catch (err) { showError('dropErr', err.message); }
  };

  ['dragenter', 'dragover'].forEach((ev) =>
    drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach((ev) =>
    drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', (e) => handle(e.dataTransfer.files[0]));
  $('file').addEventListener('change', (e) => handle(e.target.files[0]));

  $('reconvert').addEventListener('click', redetect);
  $('export').addEventListener('click', exportDxf);
  $('delSelected').addEventListener('click', deleteSelection);
  $('zoomFit').addEventListener('click', zoomFit);
  $('undo').addEventListener('click', undo);
  $('redo').addEventListener('click', redo);
  $('brand').addEventListener('click', async (e) => {
    e.preventDefault();
    if (currentView === 'home') return;
    if (currentView === 'editor' && !(await leaveEditor())) return;
    showView('home');
  });

  for (const id of ['showScan', 'showRejects', 'showVerts']) {
    $(id).addEventListener('change', render);
  }

  document.addEventListener('keydown', (e) => {
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (S.busy && (e.key === 'Delete' || e.key === 'Backspace' || e.key.toLowerCase() === 'z')) {
      e.preventDefault(); return;           // editing is paused while detecting
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault(); deleteSelection();
    } else if (e.key === 'Escape') {
      if (S.picking) setPicking(false);
      S.sel.clear(); S.selVert = null; render();
    } else if ((e.key === 'b' || e.key === 'B') && !e.ctrlKey && !e.metaKey && S.compare
               && currentView === 'editor') {
      e.preventDefault(); flipCompare();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      e.shiftKey ? redo() : undo();
    }
  });

  window.addEventListener('resize', () => { if (S.page) render(); });
  initAuth();
  fetch('/api/version').then((r) => r.json())
    .then((v) => { $('version').textContent = `v${v.version}`; }).catch(() => {});
  setupCanvas();
}

init();
