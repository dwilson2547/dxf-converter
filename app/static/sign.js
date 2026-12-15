'use strict';

/* Multi-colour signs from the visible paths.
 *
 * Preview posts the visible paths (with their layers and colours) to
 * /api/sign/preview and fills each colour's region on the canvas. Each colour
 * gets a swatch: changing it previews again, and two layers set to the same
 * (or a close) colour print as one filament. The base colour starts as the
 * photo's biggest non-ink colour. Settings persist in localStorage; colours
 * belong to the scan and reset with it. A preview is dropped as soon as the
 * geometry, the visible layers or a setting changes, so the download always
 * matches what's drawn. */

const SG_KEY = 'dxfconv.sign';
const SG_DEFAULTS = { style: 'flush', backing_mm: 2, layer_mm: 0.6, merge_de: 12 };
const SG_FIELDS = { backing_mm: 'sgBacking', layer_mm: 'sgLayer', merge_de: 'sgMerge' };

S.sign = null;                           // { body, data, sig }
S.signColors = {};                       // layer -> '#rrggbb' the user picked
S.signBase = null;                       // the user's base colour, if picked
let sgReq = 0;
let sgFor = null;                        // the conversion the picks above were made on

function sgLoad() {
  try {
    return { ...SG_DEFAULTS, ...JSON.parse(localStorage.getItem(SG_KEY) || '{}') };
  } catch { return { ...SG_DEFAULTS }; }
}

function sgShow(v) {
  $('sgStyle').value = v.style;
  for (const [key, id] of Object.entries(SG_FIELDS)) $(id).value = v[key];
}

function sgRead() {
  const v = { style: $('sgStyle').value };
  for (const [key, id] of Object.entries(SG_FIELDS)) v[key] = parseFloat($(id).value);
  return v;
}

/* Picks are keyed by layer name, and a new conversion (re-detect, another
 * version) can give INK1 a different ink: start its picks afresh. */
function sgPicksFor(report) {
  if (sgFor === report) return;
  S.signColors = {};
  S.signBase = null;
  sgFor = report;
}

function sgBaseColor() {
  const pal = S.report && S.report.palette;
  return S.signBase || (pal && pal.substrate) || '#ffffff';
}

/* Changes with the geometry or with which layers are shown. */
function sgSig() {
  return `${stSig()}|${[...S.hiddenLayers].sort().join(',')}`;
}

function sgDrop(why) {
  sgReq++;
  if (!S.sign) return;
  S.sign = null;
  sgRenderList(why);
}

/* ---------- preview ---------- */

async function signPreview() {
  clearError('signErr');
  sgPicksFor(S.report);
  const v = sgRead();
  if (!(v.backing_mm >= 0) || !(v.layer_mm >= 0.1) || !(v.merge_de >= 0)) {
    showError('signErr', 'Set a backing of 0 or more, a colour layer of at least 0.1 mm, '
      + 'and a merge of 0 or more.');
    return;
  }
  if (v.style === 'raised' && v.backing_mm === 0) {
    showError('signErr', 'Raised colours need a backing to stand on: set a backing, or choose Flush.');
    return;
  }
  localStorage.setItem(SG_KEY, JSON.stringify(v));
  const shown = S.paths.filter((p) => visible(p));
  if (!shown.length) {
    showError('signErr', 'Nothing to print: every layer is hidden, or nothing was detected yet.');
    return;
  }
  const body = {
    paths: shown.map((p) => ({ points: p.points, closed: p.closed, layer: p.layer, color: p.color })),
    base_color: sgBaseColor(), colors: { ...S.signColors },
    style: v.style, backing_mm: v.backing_mm, layer_mm: v.layer_mm, merge_de: v.merge_de,
    filename: ($('sgName') && $('sgName').value.trim()) || `${$('expName').value || 'profile'}-sign`,
  };
  const token = ++sgReq;
  const sig = sgSig();
  $('sgPreview').disabled = true;
  try {
    const res = await fetch('/api/sign/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (res.status === 429) throw new Error(tooManyMessage(res));
    if (!res.ok) throw new Error(sgDetail(await res.json().catch(() => ({}))) || 'preview failed');
    const data = await res.json();
    if (token !== sgReq) return;
    S.sign = { body, data, sig };
    sgRenderList();
    render();
  } catch (err) {
    showError('signErr', err.message);
  } finally {
    $('sgPreview').disabled = false;
  }
}

function sgDetail(body) {
  if (typeof body.detail === 'string') return body.detail;
  if (Array.isArray(body.detail)) return 'Check the colours and sizes.';
  return '';
}

function sgArea(mm2) {
  return mm2 >= 100 ? `${(mm2 / 100).toFixed(1)} cm²` : `${mm2.toFixed(1)} mm²`;
}

function sgRenderList(why) {
  const box = $('sgResults');
  box.innerHTML = '';
  const sg = S.sign;
  $('sg3mf').disabled = !sg;
  if (!sg) {
    if (why) box.innerHTML = `<p class="hint">${escapeHtml(why)}</p>`;
    return;
  }
  const d = sg.data;
  const head = document.createElement('p');
  head.className = `hint ${d.colours > d.max_colours ? 'warn' : ''}`;
  head.textContent = `${d.width_mm.toFixed(1)} × ${d.height_mm.toFixed(1)} mm, `
    + `${d.thickness_mm} mm thick · ${d.colours} colour${d.colours > 1 ? 's' : ''}`
    + (d.colours > d.max_colours
      ? ` — more than ${d.max_colours}: raise Merge similar colours, or give two of them the same colour.`
      : '');
  box.appendChild(head);

  const row = (label, color, note, onPick) => {
    const r = document.createElement('div');
    r.className = 'sg-colour';
    r.innerHTML = `<input type="color" value="${color}" title="Change this colour">
      <div><strong>${escapeHtml(label)}</strong> <span class="muted">${escapeHtml(color)}</span>
      <div class="hint">${escapeHtml(note)}</div></div>`;
    r.querySelector('input').addEventListener('change', (e) => onPick(e.target.value));
    box.appendChild(r);
  };
  const merged = d.base.layers.length ? ` Takes in ${d.base.layers.join(', ')} (close to it).` : '';
  row('Base', d.base.color, `${sgArea(d.base.area_mm2)} of the face; the backing too.${merged}`,
    (c) => { S.signBase = c; signPreview(); });
  d.groups.forEach((g, n) => {
    row(`Colour ${n + 1}`, g.color, `${sgArea(g.area_mm2)} · layer${g.layers.length > 1 ? 's' : ''} `
      + `${g.layers.join(', ')}`, (c) => {
      for (const l of g.layers) S.signColors[l] = c;
      signPreview();
    });
  });

  const notes = [];
  const specks = d.apart.filter((a) => a.speck).length;
  if (d.apart.length) {
    notes.push(`${d.apart.length} piece${d.apart.length > 1 ? 's stand' : ' stands'} apart from the rest`
      + (specks ? ` (${specks} tiny, likely specks: select and delete them)` : '') + '.');
  }
  if (d.skipped.length) notes.push(`${d.skipped.length} open line${d.skipped.length > 1 ? 's' : ''} left out.`);
  notes.push('Bambu Studio asks which filament each colour gets when it opens the file.');
  const foot = document.createElement('p');
  foot.className = 'hint';
  foot.textContent = notes.join(' ');
  box.appendChild(foot);
}

/* ---------- overlay (called from render) ---------- */

function renderSignOverlay(g, k) {
  const sg = S.sign;
  if (!sg) return;
  if (sg.sig !== sgSig()) { sgDrop('The paths or layers changed since the preview — Preview again.'); return; }
  const ringsD = (rings) => rings.map((ring) => {
    const pts = ring.map(toLocal);
    return `M ${pts.map((p) => `${p[0].toFixed(3)} ${p[1].toFixed(3)}`).join(' L ')} Z`;
  }).join(' ');
  const layer = el('g', {}, 'sg-layer');
  const fill = (rings, color) => {
    if (!rings.length) return;
    const path = el('path', { d: ringsD(rings) }, 'sg-fill');
    path.style.fill = color;
    layer.appendChild(path);
  };
  fill(sg.data.base.rings, sg.data.base.color);
  for (const grp of sg.data.groups) fill(grp.rings, grp.color);
  layer.appendChild(el('path', { d: ringsD(sg.data.outline), 'stroke-width': 1.2 / k }, 'sg-outline'));
  for (const a of sg.data.apart.filter((x) => x.speck)) {
    const [x, y] = toLocal([a.x_mm, a.y_mm]);
    layer.appendChild(el('circle', { cx: x, cy: y, r: 10 / k, 'stroke-width': 2 / k }, 'sg-speck'));
  }
  g.appendChild(layer);
}

/* ---------- download ---------- */

async function signDownload() {
  const sg = S.sign;
  if (!sg) return;
  clearError('signErr');
  $('sg3mf').disabled = true;
  try {
    const res = await fetch('/api/sign/export/3mf', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sg.body),
    });
    if (res.status === 429) throw new Error(tooManyMessage(res));
    if (!res.ok) throw new Error(sgDetail(await res.json().catch(() => ({}))) || 'download failed');
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement('a');
    a.href = url;
    a.download = `${sg.body.filename}.3mf`;
    a.click();
    URL.revokeObjectURL(url);
    toast('3MF downloaded — open it in Bambu Studio and pick a filament per colour');
  } catch (err) {
    showError('signErr', err.message);
  } finally {
    $('sg3mf').disabled = !S.sign;
  }
}

/* ---------- wiring ---------- */

function signInit() {
  sgShow(sgLoad());
  const changed = () => { sgDrop('Settings changed — Preview again.'); render(); };
  $('sgStyle').addEventListener('change', changed);
  for (const id of Object.values(SG_FIELDS)) $(id).addEventListener('input', changed);
  $('sgPreview').addEventListener('click', signPreview);
  $('sg3mf').addEventListener('click', signDownload);
  document.addEventListener('scan-changed', () => {
    S.signColors = {};
    S.signBase = null;
    sgDrop();
  });
}

signInit();
