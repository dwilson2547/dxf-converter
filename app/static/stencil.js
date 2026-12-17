'use strict';

/* Quilt stencils for the selected shapes.
 *
 * Preview posts the selection to /api/stencil/preview and draws, for each
 * shape, the stencil (orange) and the line the machine will sew (pink dashes).
 * Each shape gets a choice — inside, outside or leave out — defaulting to the
 * one that sews closest to the shape; the downloads send those choices back
 * with the same paths. Settings are kept in millimetres and shown in the
 * chosen units; they persist in localStorage. A preview is dropped as soon as
 * the geometry or a setting changes, so a download always matches what's
 * drawn. */

const ST_KEY = 'dxfconv.stencil';
const ST_UNIT_MM = { in: 25.4, mm: 1 };
const ST_TRUE_MM = 0.5;                  // matches stencil.TRUE_MM on the server
const ST_DEFAULTS = {                    // 1/4 in foot; thickness and border: starting points
  units: 'in', offset_mm: 6.35, kind: 'both', thickness_mm: 6.35, border_mm: 25.4,
};
const ST_FIELDS = { offset_mm: 'stOffset', thickness_mm: 'stThick', border_mm: 'stBorder' };
const ST_LIMITS = {                      // match StencilRequest on the server
  offset_mm: { name: 'Needle offset', min: 0, max: 50 },
  thickness_mm: { name: 'Thickness', min: 0.5, max: 50 },
  border_mm: { name: 'Plate border', min: 2, max: 100 },
};
const ST_KINDS = ['both', 'inside', 'outside'];
const ST_STEP = { in: 0.125, mm: 0.5 };  // per arrow press; "any" would step a whole inch

S.stencil = null;                        // { body, data, choice: [], sig }
let stShownUnits = 'in';
let stReq = 0;                           // bumped by each preview and settings change

const stInRange = (key, mm) =>
  Number.isFinite(mm) && mm >= ST_LIMITS[key].min && mm <= ST_LIMITS[key].max;

/* Stored settings, with anything the server would refuse back at its default:
 * a bad value kept here would fail every preview, reload or not. */
function stLoad() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(ST_KEY) || '{}') || {}; } catch { /* defaults */ }
  v = { ...ST_DEFAULTS, ...v };
  if (!(v.units in ST_UNIT_MM)) v.units = ST_DEFAULTS.units;
  if (!ST_KINDS.includes(v.kind)) v.kind = ST_DEFAULTS.kind;
  for (const key of Object.keys(ST_FIELDS)) if (!stInRange(key, v[key])) v[key] = ST_DEFAULTS[key];
  return v;
}

/* What's wrong with the sizes, naming the field and its range in the units
 * shown; '' when the server will take them. */
function stProblem(v) {
  const k = ST_UNIT_MM[v.units];
  for (const [key, { name, min, max }] of Object.entries(ST_LIMITS)) {
    if (stInRange(key, v[key])) continue;
    // Rounded inwards, so the limits as printed are accepted.
    const lo = Math.ceil(min / k * 100) / 100, hi = Math.floor(max / k * 100) / 100;
    const now = Number.isFinite(v[key]) ? `is ${+(v[key] / k).toFixed(3)} ${v.units}` : 'is empty';
    return `${name} ${now}: set it between ${lo} and ${hi} ${v.units}.`;
  }
  return '';
}

function stShow(v) {
  stShownUnits = v.units;
  $('stUnits').value = v.units;
  $('stKind').value = v.kind;
  const k = ST_UNIT_MM[v.units];
  for (const [key, id] of Object.entries(ST_FIELDS)) {
    $(id).step = ST_STEP[v.units];
    $(id).value = +(v[key] / k).toFixed(v.units === 'in' ? 3 : 2);
  }
  $('stBorderRow').hidden = v.kind === 'outside';
}

/* The settings in millimetres, from the fields as shown. */
function stRead() {
  const k = ST_UNIT_MM[stShownUnits];
  const v = { units: stShownUnits, kind: $('stKind').value };
  for (const [key, id] of Object.entries(ST_FIELDS)) v[key] = parseFloat($(id).value) * k;
  return v;
}

function stFmt(mm) {
  return stShownUnits === 'in' ? `${(mm / 25.4).toFixed(2)} in` : `${mm.toFixed(1)} mm`;
}

/* Changes whenever any point moves, is added or removed. */
function stSig() {
  let n = 0, sum = 0;
  for (const p of S.paths) for (const q of p.points) { n++; sum += q[0] * 1.37 + q[1]; }
  return `${S.paths.length}:${n}:${sum.toFixed(4)}`;
}

function stDrop(why) {
  stReq++;                               // and any preview still on its way is stale
  if (!S.stencil) return;
  S.stencil = null;
  stRenderList(why);
}

/* ---------- preview ---------- */

async function stencilPreview() {
  clearError('stencilErr');
  const v = stRead();
  // The border isn't used or shown for an outside stencil, so it can't be the problem.
  if (v.kind === 'outside' && !stInRange('border_mm', v.border_mm)) v.border_mm = ST_DEFAULTS.border_mm;
  // An offset of 0 is allowed: the stencil is then the shape itself, to trace.
  const problem = stProblem(v);
  if (problem) {
    showError('stencilErr', problem);
    return;
  }
  localStorage.setItem(ST_KEY, JSON.stringify(v));
  const chosen = [...S.sel].filter((i) => S.paths[i] && visible(S.paths[i])).sort((a, b) => a - b);
  if (!chosen.length) {
    showError('stencilErr', 'Select the shapes first: click a line, or Shift+drag a box round a shape.');
    return;
  }
  const body = {
    paths: chosen.map((i) => S.paths[i]),
    offset_mm: v.offset_mm, kind: v.kind, thickness_mm: v.thickness_mm, border_mm: v.border_mm,
    filename: ($('stName') && $('stName').value.trim()) || `${$('expName').value || 'profile'}-stencil`,
  };
  const token = ++stReq;
  const sig = stSig();                   // the geometry as sent, not as it is on return
  $('stPreview').disabled = true;
  try {
    const res = await fetch('/api/stencil/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (res.status === 429) throw new Error(tooManyMessage(res));
    if (!res.ok) throw new Error(stDetail(await res.json().catch(() => ({}))) || 'preview failed');
    const data = await res.json();
    if (token !== stReq) return;         // settings changed or a newer preview went out
    if (!data.shapes.length) {
      S.stencil = null;
      stRenderList();
      showError('stencilErr', 'None of the selected lines encloses a shape. If a shape is drawn as '
        + 'one line, turn up Close gaps (Advanced) and Re-detect.');
      render();
      return;
    }
    S.stencil = { body, data, choice: data.shapes.map((s) => s.best || 'none'), sig };
    stRenderList();
    render();
  } catch (err) {
    showError('stencilErr', err.message);
  } finally {
    $('stPreview').disabled = false;
  }
}

function stDetail(body) {
  if (typeof body.detail === 'string') return body.detail;
  if (Array.isArray(body.detail)) {       // the request didn't validate: say which part
    return `The server refused the request: ${body.detail.slice(0, 3)
      .map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ')}`;
  }
  return '';
}

function stVerdict(kind, r) {
  if (!r.ok) return { cls: 'warn', text: r.summary };
  if (S.stencil.body.offset_mm === 0) return { cls: 'ok', text: r.summary };
  if (r.max_off_mm <= ST_TRUE_MM) return { cls: 'ok', text: 'Sews true.' };
  const what = kind === 'outside' ? 'Points come out rounded' : 'Notches come out rounded';
  const extra = r.notes.length ? ` ${r.notes.join(' ')}` : '';
  return { cls: 'warn', text: `${what}: up to ${stFmt(r.max_off_mm)} off the line.${extra}` };
}

const ST_LABEL = { inside: 'Inside', outside: 'Outside' };

function stRenderList(why) {
  const box = $('stResults');
  box.innerHTML = '';
  const st = S.stencil;
  $('st3mf').disabled = $('stDxf').disabled = !st || st.choice.every((c) => c === 'none');
  if (!st) {
    if (why) box.innerHTML = `<p class="hint">${escapeHtml(why)}</p>`;
    return;
  }
  st.data.shapes.forEach((shape, n) => {
    const row = document.createElement('div');
    row.className = 'st-shape';
    const kinds = ['inside', 'outside'].filter((k) => shape[k]);
    const opts = kinds.map((k) => {
      const r = shape[k];
      const tag = !r.ok ? 'not possible' : st.body.offset_mm === 0 ? 'exact shape, to trace'
        : r.max_off_mm <= ST_TRUE_MM ? 'sews true' : `off by up to ${stFmt(r.max_off_mm)}`;
      return `<option value="${k}" ${r.ok ? '' : 'disabled'}>${ST_LABEL[k]} — ${tag}</option>`;
    }).join('');
    row.innerHTML = `
      <div class="st-head"><strong>Shape ${shape.number}</strong>
        <span class="muted">${stFmt(shape.width_mm)} × ${stFmt(shape.height_mm)}</span></div>
      <select data-n="${n}">${opts}<option value="none">Leave out</option></select>
      <div class="hint verdict"></div>`;
    const sel = row.querySelector('select');
    sel.value = st.choice[n];
    const showVerdict = () => {
      const k = sel.value;
      const v = k === 'none' ? { cls: '', text: 'Not exported.' } : stVerdict(k, shape[k]);
      const el = row.querySelector('.verdict');
      el.className = `hint verdict ${v.cls}`;
      el.textContent = v.text;
    };
    sel.addEventListener('change', () => {
      st.choice[n] = sel.value;
      showVerdict();
      $('st3mf').disabled = $('stDxf').disabled = st.choice.every((c) => c === 'none');
      render();
    });
    showVerdict();
    box.appendChild(row);
  });
  const skipped = st.data.skipped.length;
  const foot = document.createElement('p');
  foot.className = 'hint';
  foot.textContent = (skipped
    ? `${skipped} selected line${skipped > 1 ? 's' : ''} left out: open, or not enclosing anything `
      + '(Close gaps under Advanced joins a broken line). '
    : '') + (st.body.offset_mm === 0 ? 'Orange: the stencil, the shape itself.'
    : 'Orange: the stencil. Pink dashes: the line the machine will sew.');
  box.appendChild(foot);
}

/* ---------- overlay (called from render) ---------- */

function renderStencilOverlay(g, k) {
  const st = S.stencil;
  if (!st) return;
  if (st.sig !== stSig()) { stDrop('The shapes were edited since the preview — Preview again.'); return; }
  const ringsD = (rings) => rings.map((ring) => {
    const pts = ring.map(toLocal);
    return `M ${pts.map((p) => `${p[0].toFixed(3)} ${p[1].toFixed(3)}`).join(' L ')} Z`;
  }).join(' ');
  const layer = el('g', {}, 'st-layer');
  st.data.shapes.forEach((shape, n) => {
    const kind = st.choice[n];
    const r = shape[kind];
    if (kind === 'none' || !r || !r.ok) return;
    layer.appendChild(el('path', { d: ringsD(r.solid), 'stroke-width': 1.2 / k }, 'st-solid'));
    layer.appendChild(el('path', {
      d: ringsD(r.sewn), 'stroke-width': 1.4 / k, 'stroke-dasharray': `${5 / k} ${3 / k}`,
    }, 'st-sewn'));
    const xs = r.solid.flat().map((p) => p[0]);
    const ys = r.solid.flat().map((p) => p[1]);
    const [lx, ly] = toLocal([Math.min(...xs), Math.max(...ys)]);
    const label = el('text', { x: lx, y: ly - 2 / k, 'font-size': 14 / k }, 'st-label');
    label.textContent = shape.number;
    layer.appendChild(label);
  });
  g.appendChild(layer);
}

/* ---------- downloads ---------- */

async function stencilDownload(fmt) {
  const st = S.stencil;
  if (!st) return;
  clearError('stencilErr');
  const btn = fmt === '3mf' ? $('st3mf') : $('stDxf');
  btn.disabled = true;
  try {
    const res = await fetch(`/api/stencil/export/${fmt}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...st.body, choices: st.choice }),
    });
    if (res.status === 429) throw new Error(tooManyMessage(res));
    if (!res.ok) throw new Error(stDetail(await res.json().catch(() => ({}))) || 'download failed');
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement('a');
    a.href = url;
    a.download = `${st.body.filename}.${fmt}`;
    a.click();
    URL.revokeObjectURL(url);
    toast(fmt === '3mf' ? '3MF downloaded — open it in Bambu Studio' : 'Stencil DXF downloaded');
  } catch (err) {
    showError('stencilErr', err.message);
  } finally {
    btn.disabled = false;
  }
}

/* ---------- wiring ---------- */

function stencilInit() {
  stShow(stLoad());
  $('stUnits').addEventListener('change', () => {
    const v = stRead();                  // still in the units that were shown
    v.units = $('stUnits').value;
    stShow(v);
    localStorage.setItem(ST_KEY, JSON.stringify(v));
    if (S.stencil) stRenderList();       // same geometry, new units
  });
  $('stKind').addEventListener('change', () => {
    $('stBorderRow').hidden = $('stKind').value === 'outside';
    stDrop('Settings changed — Preview again.');
    render();
  });
  for (const id of Object.values(ST_FIELDS)) {
    $(id).addEventListener('input', () => { stDrop('Settings changed — Preview again.'); render(); });
  }
  $('stPreview').addEventListener('click', stencilPreview);
  $('st3mf').addEventListener('click', () => stencilDownload('3mf'));
  $('stDxf').addEventListener('click', () => stencilDownload('dxf'));
  if ($('stSelectAll')) {
    $('stSelectAll').addEventListener('click', () => {
      S.sel.clear();
      S.paths.forEach((p, i) => { if (p.closed && visible(p)) S.sel.add(i); });
      S.selVert = null;
      render();
    });
  }
  if ($('stClearSel')) {
    $('stClearSel').addEventListener('click', () => {
      S.sel.clear();
      S.selVert = null;
      render();
    });
  }
  // A new scan, version or detection replaces the geometry; stSig catches
  // edits, this catches the page itself changing.
  document.addEventListener('scan-changed', () => stDrop());
}

stencilInit();
