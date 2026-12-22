'use strict';

/* Geometry is held in millimetres with the page origin and Y pointing up, the
 * same convention the DXF uses. The SVG draws in "local" space, which is the
 * same millimetres but with Y pointing down, so the scan image lines up. */

const SVGNS = 'http://www.w3.org/2000/svg';
const MM_PER_IN = 25.4;
const CLICK_SLOP_PX = 4;  // a press that moves further than this is a drag (pan), not a click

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
  units: 'in',            // 'in' | 'mm' for Prepare & Scaling
  scaleMode: '2pt',       // '2pt' | 'diam' | 'box'
  scalePick: null,        // null | { active: bool, pts: [[mx,my], ...], hover: [mx,my]|null, snapped: bool,
                          //          ring: [mx,my]|null (snap target of a pin being dragged) }
};

try {
  const u = localStorage.getItem('dxfconv.units');
  if (u === 'in' || u === 'mm') S.units = u;
} catch (_) {}

const SETTINGS = ['mode', 'min_length_mm', 'border_margin_mm', 'simplify_mm',
  'smooth_mm', 'threshold', 'threshold_value', 'flatten_mm', 'close_gaps_mm',
  'mend_breaks_mm', 'min_area_mm2', 'prune_spur_mm'];

const PHOTO_SETTINGS = ['colors', 'upsample'];
const PHOTO_FLAGS = ['circles', 'square'];

const DEFAULTS = {
  colors: 1, circles: true, square: false, upsample: 0, threshold_value: 200,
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

/* ---------- theme & tabs ---------- */

function syncThemeIcons() {
  const dark = document.documentElement.dataset.theme !== 'light';
  $('themeIconDark').hidden = !dark;
  $('themeIconLight').hidden = dark;
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('dxfconv.theme', next); } catch (_) {}
  syncThemeIcons();
}

function switchTab(name) {
  document.querySelectorAll('.tab-btn').forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.querySelectorAll('.tab-pane').forEach((p) => {
    p.hidden = p.id !== `tab-${name}`;
  });
  if (name !== 'prepare' && S.scalePick && S.scalePick.active) cancel2ptPick();
  if (S.page) render();                 // scale points show on Prepare only
}

/* The scale points are drawn, and can be grabbed, only where they're used:
 * elsewhere they'd sit on top of the path points they snapped to. */
function scalePinsShown() {
  return !!S.scalePick && !$('tab-prepare').hidden && S.scaleMode === '2pt';
}

function fmtLen(mm) {
  return S.units === 'in' ? `${(mm / MM_PER_IN).toFixed(3)} in` : `${mm.toFixed(2)} mm`;
}

function toUnitVal(mm) {
  return S.units === 'in' ? mm / MM_PER_IN : mm;
}

function fromUnitVal(v) {
  return S.units === 'in' ? v * MM_PER_IN : v;
}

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

/* ---------- scale ---------- */

function maxExtent() {
  const ext = extents();
  return ext ? Math.max(ext.hi[0] - ext.lo[0], ext.hi[1] - ext.lo[1]) : 0;
}

function syncFitField() {
  if ($('fit_mm').value.trim() && S.paths.length) $('fit_mm').value = maxExtent().toFixed(2);
}

function scaleByFactor(k, toastMsg) {
  if (S.busy || !S.page || !(k > 0) || Math.abs(k - 1) < 1e-6) return;
  snapshot();
  for (const p of S.paths) p.points = p.points.map(([x, y]) => [x * k, y * k]);
  S.page = { ...S.page, width_mm: S.page.width_mm * k, height_mm: S.page.height_mm * k };
  S.rejects = S.rejects.map((r) => ({
    ...r, x_mm: r.x_mm * k, y_mm: r.y_mm * k, w_mm: r.w_mm * k, h_mm: r.h_mm * k }));
  const nextMax = maxExtent();
  if (nextMax > 0) $('fit_mm').value = nextMax.toFixed(2);
  render();
  zoomFit();
  if (toastMsg) toast(toastMsg);
}

function applyFit() {
  const target = parseFloat($('fit_mm').value);
  const current = maxExtent();
  if (!current || !(target > 0)) return;
  scaleByFactor(target / current, `Scaled to ${fmtLen(target)}`);
}

function pathBounds(p) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of p.points) {
    if (x < x0) x0 = x;
    if (y < y0) y0 = y;
    if (x > x1) x1 = x;
    if (y > y1) y1 = y;
  }
  return Number.isFinite(x0) ? { x0, y0, x1, y1, w: x1 - x0, h: y1 - y0 } : null;
}

function getDiameterCandidate() {
  if (!S.paths.length) return null;
  if (S.sel.size === 1) {
    const idx = [...S.sel][0];
    const p = S.paths[idx];
    if (p && visible(p)) {
      const b = pathBounds(p);
      if (b) return { idx, path: p, diam: Math.max(b.w, b.h), source: p.kind === 'circle' ? 'Selected circle' : 'Selected shape' };
    }
  }
  // Prefer largest true circle, then largest closed shape, then overall bounding box.
  let bestCircle = null, bestClosed = null;
  S.paths.forEach((p, idx) => {
    if (!visible(p)) return;
    const b = pathBounds(p);
    if (!b) return;
    const d = Math.max(b.w, b.h);
    if (p.kind === 'circle' && (!bestCircle || d > bestCircle.diam)) {
      bestCircle = { idx, path: p, diam: d, source: 'Detected circle' };
    }
    if (p.closed && (!bestClosed || d > bestClosed.diam)) {
      bestClosed = { idx, path: p, diam: d, source: 'Largest closed shape' };
    }
  });
  if (bestCircle) return bestCircle;
  if (bestClosed) return bestClosed;
  const ext = extents();
  if (!ext) return null;
  return { idx: -1, path: null, diam: Math.max(ext.hi[0] - ext.lo[0], ext.hi[1] - ext.lo[1]), source: 'Overall width/height' };
}

function updateScalePanel() {
  document.querySelectorAll('.unit-lbl').forEach((el) => { el.textContent = S.units; });
  $('unitIn').classList.toggle('active', S.units === 'in');
  $('unitMm').classList.toggle('active', S.units === 'mm');

  // Outer diameter readout
  const cand = getDiameterCandidate();
  if (cand && cand.diam > 0) {
    $('diamSourceLbl').textContent = `${cand.source}:`;
    $('diamMeasured').textContent = fmtLen(cand.diam);
    $('applyDiamBtn').disabled = S.busy;
  } else {
    $('diamSourceLbl').textContent = 'Current outer diameter:';
    $('diamMeasured').textContent = '—';
    $('applyDiamBtn').disabled = true;
  }

  // Overall size placeholder
  const curMax = maxExtent();
  $('overallTarget').placeholder = curMax > 0 ? toUnitVal(curMax).toFixed(S.units === 'in' ? 2 : 1) : 'e.g. 10.0';

  // 2-Point readout
  if (S.scalePick && S.scalePick.pts.length === 2) {
    const [a, b] = S.scalePick.pts;
    const dMm = Math.hypot(b[0] - a[0], b[1] - a[1]);
    $('twoPtMeasuredRow').hidden = false;
    $('twoPtMeasured').textContent = `${fmtLen(dMm)} (${dMm.toFixed(1)} mm)`;
    $('apply2ptBtn').disabled = S.busy || dMm <= 0;
  } else {
    $('twoPtMeasuredRow').hidden = true;
    $('apply2ptBtn').disabled = true;
  }
  $('cancel2ptBtn').hidden = !S.scalePick;
  $('cancel2ptBtn').textContent = S.scalePick && S.scalePick.active ? 'Cancel' : 'Clear points';
}

function setScaleMode(m) {
  S.scaleMode = m;
  document.querySelectorAll('[data-scale-mode]').forEach((b) => {
    b.classList.toggle('active', b.dataset.scaleMode === m);
  });
  $('scalePane2pt').hidden = m !== '2pt';
  $('scalePaneDiam').hidden = m !== 'diam';
  $('scalePaneBox').hidden = m !== 'box';
  if (m !== '2pt' && S.scalePick && S.scalePick.active) cancel2ptPick();
  updateScalePanel();
  if (S.page) render();
}

function start2ptPick() {
  clearError('scale2ptErr');
  if (S.picking) setPicking(false);
  S.scalePick = { active: true, pts: [], hover: null, snapped: false, ring: null };
  $('pick2ptBtn').classList.add('active');
  $('pick2ptBtn').textContent = 'Picking…';
  $('cancel2ptBtn').hidden = false;
  $('svg').classList.add('scaling-pick');
  $('status').textContent = 'Click point 1 (snaps near vertices) · drag to pan, scroll to zoom…';
  updateScalePanel();
  render();
}

function cancel2ptPick() {
  S.scalePick = null;
  $('pick2ptBtn').classList.remove('active');
  $('pick2ptBtn').textContent = 'Pick 2 points';
  $('cancel2ptBtn').hidden = true;
  $('svg').classList.remove('scaling-pick');
  updateScalePanel();
  render();
}

function snapModelPoint(lx, ly) {
  const m = toModel(lx, ly);
  const tolMm = 12 / S.view.k;
  let best = { d: tolMm, pt: m, snapped: false };
  for (const p of S.paths) {
    if (!visible(p)) continue;
    for (const q of p.points) {
      const d = Math.hypot(q[0] - m[0], q[1] - m[1]);
      if (d < best.d) best = { d, pt: [q[0], q[1]], snapped: true };
    }
  }
  return best;
}

/* A click (press and release without dragging) while picking places the next
 * point. Both placed, picking ends; the points stay, and can be dragged. */
function placeScalePoint(lx, ly) {
  const sp = S.scalePick;
  sp.pts.push(snapModelPoint(lx, ly).pt);
  if (sp.pts.length === 1) {
    $('status').textContent = 'Click point 2 · drag to pan, scroll to zoom…';
    return;
  }
  sp.active = false;
  sp.hover = null;
  $('pick2ptBtn').classList.remove('active');
  $('pick2ptBtn').textContent = 'Re-pick 2 points';
  $('svg').classList.remove('scaling-pick');
  updateScalePanel();
  $('twoPtTarget').focus();
}

function apply2ptScale() {
  clearError('scale2ptErr');
  if (!S.scalePick || S.scalePick.pts.length !== 2) {
    showError('scale2ptErr', 'Pick two points on the drawing first.');
    return;
  }
  const val = parseFloat($('twoPtTarget').value);
  if (!(val > 0)) {
    showError('scale2ptErr', 'Enter a positive distance.');
    return;
  }
  const [a, b] = S.scalePick.pts;
  const currentMm = Math.hypot(b[0] - a[0], b[1] - a[1]);
  const targetMm = fromUnitVal(val);
  if (!(currentMm > 0)) return;
  const k = targetMm / currentMm;
  S.scalePick = null;
  $('pick2ptBtn').classList.remove('active');
  $('pick2ptBtn').textContent = 'Pick 2 points';
  $('cancel2ptBtn').hidden = true;
  $('svg').classList.remove('scaling-pick');
  $('twoPtTarget').value = '';
  scaleByFactor(k, `Scaled distance to ${fmtLen(targetMm)}`);
}

function applyDiamScale() {
  clearError('scaleDiamErr');
  const cand = getDiameterCandidate();
  if (!cand || !(cand.diam > 0)) {
    showError('scaleDiamErr', 'No shape found to measure.');
    return;
  }
  const val = parseFloat($('diamTarget').value);
  if (!(val > 0)) {
    showError('scaleDiamErr', 'Enter a positive outer diameter.');
    return;
  }
  const targetMm = fromUnitVal(val);
  $('diamTarget').value = '';
  scaleByFactor(targetMm / cand.diam, `Scaled outer diameter to ${fmtLen(targetMm)}`);
}

function applyBoxScale() {
  clearError('scaleBoxErr');
  const current = maxExtent();
  if (!(current > 0)) {
    showError('scaleBoxErr', 'No geometry to scale.');
    return;
  }
  const val = parseFloat($('overallTarget').value);
  if (!(val > 0)) {
    showError('scaleBoxErr', 'Enter a positive size.');
    return;
  }
  const targetMm = fromUnitVal(val);
  $('overallTarget').value = '';
  scaleByFactor(targetMm / current, `Scaled largest dimension to ${fmtLen(targetMm)}`);
}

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
  S.scan = null;
  document.dispatchEvent(new Event('scan-changed'));
  S.inks = []; S.hiddenLayers.clear(); S.pixels = null; S.report = null; S.scalePick = null;
  $('source').value = data.suggested_source || 'scan';
  $('fit_mm').value = '';
  syncLabels();
  renderInks();
  $('fileName').textContent = data.name;
  if (data.pdf_pages > 1) toast(`Using page 1 of ${data.pdf_pages} — save the page you want as its own PDF to use another`);
  const stem = (data.name || 'profile').replace(/\.[^.]+$/, '')
    .replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'profile';
  $('expName').value = stem;
  if ($('stName')) $('stName').value = `${stem}-stencil`;
  if ($('sgName')) $('sgName').value = `${stem}-sign`;
  switchTab('prepare');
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

/* ---------- busy ---------- */

let busySeq = 0;

function setBusy(on, label = 'Detecting…') {
  S.busy = on;
  $('busy').hidden = !on;
  $('busyText').textContent = label;
  $('editor').classList.toggle('busy-lock', on);
  for (const id of ['reconvert', 'pickInk', 'signPickInk', 'fit_mm', 'delSelected']) {
    if ($(id)) $(id).disabled = on;
  }
  if (on && S.picking) setPicking(false);
  $('undo').disabled = on || !S.undo.length;
  $('redo').disabled = on || !S.redo.length;
  if (!on) $('delSelected').disabled = S.sel.size === 0;
  if (typeof setSaveState === 'function') setSaveState();
}

async function detect(mode = 'new') {
  const seq = ++busySeq;
  $('status').textContent = 'Detecting…';
  setBusy(true, 'Detecting…');
  clearError('detectErr');
  try {
    const data = S.scan
      ? await api(`/api/scans/${S.scan.id}/convert`,
        { method: 'POST', auth: true, json: { settings: readSettings() } })
      : await api(`/api/convert/${S.id}`, { method: 'POST', json: readSettings() });
    if (seq !== busySeq) return;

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

function renderLayerListInto(listEl, ls) {
  if (!listEl) return;
  listEl.innerHTML = '';
  for (const l of ls) {
    const row = document.createElement('label');
    row.className = 'layer-row';
    row.innerHTML = `<input type="checkbox" ${S.hiddenLayers.has(l.name) ? '' : 'checked'}>
      <span class="swatch" style="background:${l.color || '#4cc38a'}"></span>
      <span>${escapeHtml(l.name)}</span><span class="count">${l.n}</span>`;
    row.querySelector('input').addEventListener('change', (e) => {
      if (e.target.checked) S.hiddenLayers.delete(l.name);
      else S.hiddenLayers.add(l.name);
      S.sel.clear(); S.selVert = null;
      render();
    });
    listEl.appendChild(row);
  }
}

function renderLayers() {
  const ls = layers();
  $('expLayerRow').hidden = ls.length > 1;
  $('cadLayersCard').hidden = ls.length < 2;
  renderLayerListInto($('layerList'), ls);
  renderLayerListInto($('signLayerList'), ls);
  const photo = $('source').value === 'photo';
  $('signPhotoInks').hidden = !photo;
}

/* ---------- eyedropper ---------- */

function renderInkChipsInto(box, allowHint) {
  if (!box) return;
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
  if (allowHint) $('inkHint').hidden = !auto;
}

function renderInks() {
  renderInkChipsInto($('inkChips'), true);
  renderInkChipsInto($('signInkChips'), false);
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
  const r = 2;
  const d = px.ctx.getImageData(Math.max(0, x - r), Math.max(0, y - r), 2 * r + 1, 2 * r + 1).data;
  const ch = [[], [], []];
  for (let i = 0; i < d.length; i += 4) for (let k = 0; k < 3; k++) ch[k].push(d[i + k]);
  const med = ch.map((v) => v.sort((a, b) => a - b)[v.length >> 1]);
  const hex = '#' + med.map((v) => v.toString(16).padStart(2, '0')).join('');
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
  if ($('signPickInk')) $('signPickInk').classList.toggle('active', on);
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
    if (!visible(p)) continue;
    for (const q of p.points) {
      lo = [Math.min(lo[0], q[0]), Math.min(lo[1], q[1])];
      hi = [Math.max(hi[0], q[0]), Math.max(hi[1], q[1])];
    }
  }
  return Number.isFinite(lo[0]) ? { lo, hi } : null;
}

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

function renderScaleOverlay(g, k) {
  if (!scalePinsShown()) return;
  const pts = S.scalePick.pts;
  const end = pts.length === 2 ? pts[1] : (S.scalePick.active ? S.scalePick.hover : null);
  if (pts.length >= 1 && end) {
    const [ax, ay] = toLocal(pts[0]);
    const [bx, by] = toLocal(end);
    g.appendChild(el('line', {
      x1: ax, y1: ay, x2: bx, y2: by,
      'stroke-width': 2 / k, 'stroke-dasharray': `${5 / k} ${3 / k}`,
    }, 'measure-line'));
    const dMm = Math.hypot(end[0] - pts[0][0], end[1] - pts[0][1]);
    if (dMm > 0) {
      const lbl = el('text', {
        x: (ax + bx) / 2, y: (ay + by) / 2 - 6 / k,
        'text-anchor': 'middle', 'font-size': 13 / k, 'stroke-width': 3 / k,
      }, 'measure-lbl');
      lbl.textContent = fmtLen(dMm);
      g.appendChild(lbl);
    }
  }
  // Handles like a path's points: drag one to move it. Hollow, so the spot
  // it marks stays visible under it; a dark halo keeps it readable on paper.
  pts.forEach((p, n) => {
    const [lx, ly] = toLocal(p);
    g.appendChild(el('circle', { cx: lx, cy: ly, r: 4.5 / k, 'stroke-width': 3.5 / k }, 'measure-halo'));
    const pin = el('circle', { cx: lx, cy: ly, r: 4.5 / k, 'stroke-width': 1.8 / k }, 'measure-pin');
    pin.dataset.pin = n;
    g.appendChild(pin);
  });
  const ring = S.scalePick.ring
    || (S.scalePick.active && S.scalePick.snapped ? S.scalePick.hover : null);
  if (ring) {
    const [lx, ly] = toLocal(ring);
    g.appendChild(el('circle', { cx: lx, cy: ly, r: 7 / k, 'stroke-width': 1.5 / k }, 'snap-ring'));
  }
}

function render() {
  const svg = $('svg');
  svg.innerHTML = '';
  if (!S.page) return;

  const { k, tx, ty } = S.view;
  const g = el('g', { id: 'gRoot', transform: `translate(${tx},${ty}) scale(${k})` });
  svg.appendChild(g);

  if ($('showScan').checked) {
    g.appendChild(el('image', {
      href: S.imageUrl, x: 0, y: 0,
      width: S.page.width_mm, height: S.page.height_mm,
      opacity: 0.35, preserveAspectRatio: 'none',
    }));
  }

  for (const r of S.rejects) {
    if (r.reason !== 'mended') continue;
    g.appendChild(el('circle', {
      cx: r.x_mm + r.w_mm / 2, cy: S.page.height_mm - r.y_mm - r.h_mm / 2,
      r: Math.max(r.w_mm, r.h_mm) / 2 + 2, 'stroke-width': 1.4 / k,
    }, 'mend'));
  }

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

  renderScaleOverlay(g, k);
  renderStats();
  renderLayers();
  renderPathList();
  updateScalePanel();
  if ($('stSelCount')) {
    const selVis = [...S.sel].filter((i) => S.paths[i] && visible(S.paths[i])).length;
    $('stSelCount').textContent = `${selVis} ${selVis === 1 ? 'path' : 'paths'}`;
  }
  if (!S.busy && !S.picking && !(S.scalePick && S.scalePick.active)) {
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
  const ext = extents();
  const wMm = ext ? ext.hi[0] - ext.lo[0] : 0;
  const hMm = ext ? ext.hi[1] - ext.lo[1] : 0;
  const sizePrimary = ext ? `${toUnitVal(wMm).toFixed(S.units === 'in' ? 2 : 1)} × ${toUnitVal(hMm).toFixed(S.units === 'in' ? 2 : 1)} ${S.units}` : '—';
  const sizeAlt = ext && S.units === 'in' ? `${wMm.toFixed(1)} × ${hMm.toFixed(1)} mm`
    : (ext ? `${(wMm / MM_PER_IN).toFixed(2)} × ${(hMm / MM_PER_IN).toFixed(2)} in` : '');

  if ($('cadSizeSummary')) {
    $('cadSizeSummary').innerHTML = `<span class="muted">Export size:</span> <strong class="mono">${wMm.toFixed(2)} × ${hMm.toFixed(2)} mm</strong>`;
  }

  const r = S.report;
  const verts = pointCount(S.paths);
  if (!r) {
    $('stats').innerHTML = `<span class="k">Size</span><span class="v big">${sizePrimary}</span>`;
    return;
  }
  const extra = sizeAlt ? `<span class="k"></span><span class="v muted">${sizeAlt}</span>` : '';
  if (r.source === 'photo') {
    $('stats').innerHTML = `
      <span class="k">Size</span><span class="v big">${sizePrimary}</span>${extra}
      <span class="k">Paths</span><span class="v">${S.paths.length} (${S.paths.filter((p) => p.kind === 'circle').length} circles)</span>
      <span class="k">Points</span><span class="v">${verts}</span>`;
    return;
  }
  $('stats').innerHTML = `
    <span class="k">Size</span><span class="v big">${sizePrimary}</span>${extra}
    <span class="k">Scan</span><span class="v">${r.dpi} DPI</span>
    <span class="k">Paths</span><span class="v">${S.paths.length} · ${verts} pts</span>
    <span class="k">Mended</span><span class="v">${r.mended || 0}</span>`;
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
      S.paths.length ? 'Every layer is hidden — tick one under CAD or Sign.'
        : photo ? 'Nothing detected. Pick an ink colour on the image, or raise Colours.'
          : 'Nothing detected. Try lowering Min length under Detection Settings.'}</div>`;
  }
  for (const row of rows) {
    const div = document.createElement('div');
    div.className = 'path-row' + (S.sel.has(row.i) ? ' sel' : '');
    div.innerHTML = `
      <span>#${row.i}</span>
      ${row.p.color ? `<span class="swatch" style="background:${row.p.color}"></span>` : ''}
      <span class="tag">${row.p.kind === 'circle' ? 'circle' : (row.closed ? 'closed' : 'open')}</span>
      <span class="tag">${row.n} pts</span>
      <span class="len">${fmtLen(row.len)}</span>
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

    // A scale point is dragged like a path's point, picking or not.
    if (S.scalePick && target.dataset.pin !== undefined) {
      mode = 'pin';
      start = { pin: +target.dataset.pin };
      S.scalePick.hover = null;
      return;
    }

    // Picking: decided on release, so a drag can pan to the spot first.
    if (S.scalePick && S.scalePick.active) {
      mode = 'pick';
      start = { x: e.clientX, y: e.clientY, tx: S.view.tx, ty: S.view.ty, moved: false };
      return;
    }

    if (target.classList.contains('vert')) {
      const pi = +target.dataset.path, vi = +target.dataset.index;
      S.selVert = { path: pi, index: vi };
      snapshot();
      S.paths[pi].kind = 'poly';
      mode = 'vert';
      start = { pi, vi };
      render();
      return;
    }

    if (target.classList.contains('geom-hit')) {
      const pi = +target.dataset.path;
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
      $('coords').textContent = S.units === 'in'
        ? `${(m[0] / MM_PER_IN).toFixed(3)}, ${(m[1] / MM_PER_IN).toFixed(3)} in`
        : `${m[0].toFixed(2)}, ${m[1].toFixed(2)} mm`;
      if (S.scalePick && S.scalePick.active && mode !== 'pin') {
        const snap = snapModelPoint(lx, ly);
        S.scalePick.hover = snap.pt;
        S.scalePick.snapped = snap.snapped;
        if (!mode) { render(); return; }
      }
    }
    if (!mode) return;

    if (mode === 'pick') {
      if (!start.moved && Math.hypot(e.clientX - start.x, e.clientY - start.y) > CLICK_SLOP_PX) {
        start.moved = true;
        svg.classList.add('panning');
      }
      if (start.moved) {
        S.view.tx = start.tx + (e.clientX - start.x);
        S.view.ty = start.ty + (e.clientY - start.y);
      }
      render();
    } else if (mode === 'pin') {
      if (!S.scalePick) { mode = null; return; }   // cleared mid-drag (Escape)
      const [lx, ly] = screenToLocal(e);
      const snap = snapModelPoint(lx, ly);
      S.scalePick.pts[start.pin] = snap.pt;
      S.scalePick.ring = snap.snapped ? snap.pt : null;
      render();
    } else if (mode === 'pan') {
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
    } else if (mode === 'pick' && !start.moved && S.scalePick && S.scalePick.active) {
      placeScalePoint(...screenToLocal(e));
    } else if (mode === 'pin' && S.scalePick) {
      S.scalePick.ring = null;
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
    const inside = p.points.every(([mx, my]) => {
      const [lx, ly] = toLocal([mx, my]);
      return lx >= lo[0] && lx <= hi[0] && ly >= lo[1] && ly <= hi[1];
    });
    if (inside) S.sel.add(i);
  });
  S.selVert = null;
}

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
  p.kind = 'poly';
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
  const single = layers().length === 1;
  const send = single ? out.map((p) => ({ ...p, layer: $('expLayer').value.trim() || 'PROFILE' })) : out;
  $('export').disabled = true;
  try {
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
  $('colorsVal').textContent = +$('colors').value < 2 ? 'Auto' : $('colors').value;
  const photo = $('source').value === 'photo';
  $('photoOpts').hidden = !photo;
  $('scanOpts').hidden = photo;
  $('fitHint').textContent = photo
    ? 'Photos have no real scale — measure the object and apply it above.'
    : 'Optional — overrides the scan DPI.';
}

async function leaveEditor() {
  if (S.dirty && !(await confirmDialog({
    title: 'Leave this file?', body: 'Your hand edits on this file will be lost.',
    confirmLabel: 'Discard edits', danger: true }))) return false;
  S.id = null; S.paths = []; S.page = null; S.dirty = false; S.scan = null; S.compare = null; S.scalePick = null;
  document.dispatchEvent(new Event('scan-changed'));
  $('file').value = '';
  return true;
}

function init() {
  syncThemeIcons();
  $('themeToggle').addEventListener('click', toggleTheme);

  document.querySelectorAll('.tab-btn').forEach((b) => {
    b.addEventListener('click', () => switchTab(b.dataset.tab));
  });
  document.addEventListener('view-changed', (e) => {
    $('topbarFile').hidden = e.detail !== 'editor';
  });
  document.addEventListener('scan-changed', () => {
    $('versionsTabBtn').hidden = !S.scan;
  });

  // Units & scaling
  document.querySelectorAll('[data-unit]').forEach((b) => {
    b.addEventListener('click', () => {
      S.units = b.dataset.unit;
      try { localStorage.setItem('dxfconv.units', S.units); } catch (_) {}
      render();
    });
  });
  document.querySelectorAll('[data-scale-mode]').forEach((b) => {
    b.addEventListener('click', () => setScaleMode(b.dataset.scaleMode));
  });
  $('pick2ptBtn').addEventListener('click', start2ptPick);
  $('cancel2ptBtn').addEventListener('click', cancel2ptPick);
  $('apply2ptBtn').addEventListener('click', apply2ptScale);
  $('applyDiamBtn').addEventListener('click', applyDiamScale);
  $('applyBoxBtn').addEventListener('click', applyBoxScale);
  $('twoPtTarget').addEventListener('keydown', (e) => { if (e.key === 'Enter') apply2ptScale(); });
  $('diamTarget').addEventListener('keydown', (e) => { if (e.key === 'Enter') applyDiamScale(); });
  $('overallTarget').addEventListener('keydown', (e) => { if (e.key === 'Enter') applyBoxScale(); });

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
  if ($('signPickInk')) $('signPickInk').addEventListener('click', () => setPicking(!S.picking));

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
      e.preventDefault(); return;
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault(); deleteSelection();
    } else if (e.key === 'Escape') {
      if (S.picking) setPicking(false);
      if (scalePinsShown()) cancel2ptPick();      // stops picking, or clears the points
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
