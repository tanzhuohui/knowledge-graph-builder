let state = { entity: null, editing: false, relations: [] };
let focusNode = null;

function switchTab(name, el) {
  if (name !== 'webgl' && wgState && wgState.inited) wgLeave();
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  el.classList.add('active');
  document.querySelectorAll('#dashboard,#detail,#graph,#webgl').forEach(d => d.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  if (name === 'graph') setTimeout(drawGraph, 100);
  if (name === 'webgl') setTimeout(wgInit, 120);
}

// 离开 WebGL tab 时彻底释放渲染器并复位 inited，使切回时能重新初始化（解决「切回不恢复」）
function wgLeave() {
  wgStopLayout();
  try { if (wgState.renderer) wgState.renderer.kill(); } catch (e) {}
  wgState.inited = false;
  wgState.renderer = null;
  wgState.graph = null;
  wgState.sim = null;
  wgState.nodes = null;
}

// 手动「重载」：强行重建 WebGL 视图，作为任何异常后的恢复入口
function wgReload() {
  wgStopLayout();
  try { if (wgState.renderer) wgState.renderer.kill(); } catch (e) {}
  wgState.inited = false;
  wgState.renderer = null;
  wgState.graph = null;
  wgState.sim = null;
  wgState.nodes = null;
  wgInit();
}

// ---- Dashboard ----
fetch('/api/stats').then(r=>r.json()).then(s => {
  const cards = [
    {h:'实体节点',v:s.nodes},{h:'关系边',v:s.edges},{h:'密度',v:s.density},{h:'平均度数',v:s.avg_degree}
  ];
  document.getElementById('dashboard').innerHTML = cards.map(c =>
    `<div class="stat-card"><h3>${c.h}</h3><div class="value">${c.v}</div></div>`
  ).join('');
});

// ---- Entity list ----
let currentPage = 1;
let typeSet = new Set();

function debounceSearch() {
  clearTimeout(window._st);
  window._st = setTimeout(() => loadEntities(1), 200);
}

function loadEntities(page) {
  currentPage = page;
  const q = document.getElementById('search').value;
  const t = document.querySelector('#type-filter select').value;
  fetch(`/api/entities?q=${encodeURIComponent(q)}&page=${page}&per=50&type=${encodeURIComponent(t)}`)
    .then(r=>r.json()).then(d => {
      const list = document.getElementById('entity-list');
      if (d.entities.length === 0) {
        list.innerHTML = '<div style="padding:16px;color:#999;text-align:center">无匹配实体</div>';
      } else {
        list.innerHTML = d.entities.map(e =>
          `<div class="entity-item ${state.entity===e.name?'active':''}" onclick="selectEntity('${escapeHtml(escapeStr(e.name))}')">
            <div><div class="entity-name">${escapeHtml(e.name)}</div><div class="entity-type">${escapeHtml(e.type||'ENTITY')}</div></div>
            <div class="entity-degree">${e.out_degree}→ ${e.in_degree}←</div>
          </div>`
        ).join('');
      }
      d.entities.forEach(e => { if (e.type) e.type.split(', ').forEach(t => typeSet.add(t)); });
      const sel = document.querySelector('#type-filter select');
      const cur = sel.value;
      sel.innerHTML = '<option value="">所有类型</option>' +
        [...typeSet].sort().map(t => `<option value="${t}" ${t===cur?'selected':''}>${t}</option>`).join('');

      const totalPages = Math.ceil(d.total / d.per);
      const pg = document.getElementById('pagination');
      pg.innerHTML = `<span>共${d.total}个</span>`;
      if (totalPages > 1) {
        for (let i = Math.max(1, page-2); i <= Math.min(totalPages, page+2); i++) {
          pg.innerHTML += `<button onclick="loadEntities(${i})" style="padding:2px 8px;${i===page?'background:#4a90d9;color:#fff':''}">${i}</button>`;
        }
      }
    });
}

function selectEntity(name) {
  state.entity = name;
  state.editing = false;
  focusNode = name;
  const cn = document.getElementById('g-center-name');
  if (cn) cn.textContent = name;
  switchTab('detail', document.querySelector('.tab:nth-child(2)'));
  document.querySelectorAll('.entity-item').forEach(e => e.classList.remove('active'));
  const items = document.querySelectorAll('.entity-item');
  for (const item of items) {
    if (item.querySelector('.entity-name').textContent === name) {
      item.classList.add('active'); break;
    }
  }
  loadDetail(name);
}

function loadDetail(name) {
  const el = document.getElementById('detail');
  el.innerHTML = '<div class="loading">加载中...</div>';
  el.classList.add('active');

  fetch(`/api/entity/${encodeURIComponent(name)}`).then(r=>r.json()).then(d => {
    if (d.error) { el.innerHTML = `<div class="error">${escapeHtml(d.error)}</div>`; return; }

    const hasWiki = d.wiki_content && d.wiki_content.length > 20;
    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:start">
        <div>
          <h1>${escapeHtml(d.name)}</h1>
          <div class="type-badge" id="entity-type-badge">${escapeHtml(d.type)}</div>
        </div>
        <div>
          ${hasWiki ? `<button class="sync-btn" onclick="syncWiki('${escapeHtml(escapeStr(d.name))}')">🔄 同步Wiki</button>` : ''}
          <button class="edit-btn" onclick="toggleEdit()">✏️ ${state.editing?'取消':'编辑'}</button>
          <button class="delete-btn" onclick="deleteEntity('${escapeHtml(escapeStr(d.name))}')" style="margin-left:4px">🗑 删除</button>
        </div>
      </div>
      ${hasWiki ? `<div class="wiki-preview">${escapeHtml(d.wiki_content)}</div>` : ''}
      <div id="detail-body">${state.editing ? renderEditForm(d) : renderDetailView(d)}</div>
    `;
    if (state.editing) initEditForm(d);
  });
}

function renderDetailView(d) {
  const outRows = d.outgoing.map(e =>
    `<tr><td><b>${escapeHtml(e.relation)}</b></td><td>→ <a href="#" onclick="selectEntity('${escapeHtml(escapeStr(e.target))}');return false">${escapeHtml(e.target)}</a></td><td>${Number(e.confidence||0).toFixed(2)}</td></tr>`
  ).join('');
  const inRows = d.incoming.map(e =>
    `<tr><td><b>${escapeHtml(e.relation)}</b></td><td>← <a href="#" onclick="selectEntity('${escapeHtml(escapeStr(e.source))}');return false">${escapeHtml(e.source)}</a></td><td>${Number(e.confidence||0).toFixed(2)}</td></tr>`
  ).join('');
  return `
    <h3>出向关系 (${d.outgoing.length})</h3>
    <table class="relation-table"><tr><th>关系</th><th>目标</th><th>置信度</th></tr>${outRows||'<tr><td colspan="3" style="color:#999">无</td></tr>'}</table>
    <h3>入向关系 (${d.incoming.length})</h3>
    <table class="relation-table"><tr><th>关系</th><th>来源</th><th>置信度</th></tr>${inRows||'<tr><td colspan="3" style="color:#999">无</td></tr>'}</table>
  `;
}

function toggleEdit() {
  state.editing = !state.editing;
  if (state.entity) loadDetail(state.entity);
}

function renderEditForm(d) {
  return `
    <div style="margin-bottom:12px">
      <label style="font-size:13px;color:#666">实体类型: </label>
      <input id="edit-type" value="${escapeHtml(d.type)}" style="padding:4px 8px;border:1px solid #ddd;border-radius:4px;font-size:13px">
    </div>
    <h3>出向关系</h3>
    <table class="relation-table" id="edit-outgoing">
      <tr><th>关系</th><th>目标实体</th><th>置信度</th><th></th></tr>
    </table>
    <div class="add-row">
      <select id="new-out-rel" style="width:120px"></select>
      <input id="new-out-target" placeholder="目标实体" style="width:180px">
      <input id="new-out-conf" type="number" step="0.01" min="0" max="1" value="0.9" style="width:60px">
      <button class="edit-btn" onclick="addOutgoingRow()">+ 添加</button>
    </div>
    <h3>入向关系</h3>
    <table class="relation-table" id="edit-incoming">
      <tr><th>关系</th><th>来源实体</th><th>置信度</th><th></th></tr>
    </table>
    <div class="add-row">
      <select id="new-in-rel" style="width:120px"></select>
      <input id="new-in-source" placeholder="来源实体" style="width:180px">
      <input id="new-in-conf" type="number" step="0.01" min="0" max="1" value="0.9" style="width:60px">
      <button class="edit-btn" onclick="addIncomingRow()">+ 添加</button>
    </div>
    <div style="margin-top:16px">
      <button id="save-entity-btn" class="save-btn" onclick="saveEntity()" disabled>💾 保存</button>
      <span id="edit-msg" style="color:#c0392b;font-size:13px;margin-left:10px"></span>
    </div>
  `;
}

function relationOptions(selected) {
  const rels = Array.isArray(state.relations) ? state.relations : [];
  const fallback = selected && !rels.includes(selected) ? [selected] : [];
  return fallback.concat(rels).map(r =>
    `<option value="${escapeHtml(r)}"${r===selected?' selected':''}>${escapeHtml(r)}</option>`
  ).join('');
}

function edgeRowHtml(direction, edge) {
  const isOut = direction === 'out';
  const cls = isOut ? 'edit-out' : 'edit-in';
  const endpointClass = isOut ? 'edit-out-target' : 'edit-in-source';
  const endpoint = isOut ? (edge.target || '') : (edge.source || '');
  const conf = Number.isFinite(Number(edge.confidence)) ? Number(edge.confidence) : 0;
  return `<td><select class="${cls}-rel">${relationOptions(edge.relation)}</select></td>
    <td><input class="${endpointClass}" value="${escapeHtml(endpoint)}"></td>
    <td><input class="${cls}-conf" type="number" step="0.01" min="0" max="1" value="${conf}" style="width:60px"></td>
    <td><button class="delete-btn" onclick="this.closest('tr').remove()">✕</button></td>`;
}

async function initEditForm(d) {
  const saveBtn = document.getElementById('save-entity-btn');
  const msg = document.getElementById('edit-msg');
  try {
    const response = await fetch('/api/relations');
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || '加载关系类型失败');
    state.relations = Array.isArray(data) ? data.filter(r => typeof r === 'string' && r) : [];
    document.getElementById('new-out-rel').innerHTML = relationOptions(state.relations[0]);
    document.getElementById('new-in-rel').innerHTML = relationOptions(state.relations[0]);
    const outTbl = document.getElementById('edit-outgoing');
    d.outgoing.forEach(e => { outTbl.insertRow().innerHTML = edgeRowHtml('out', e); });
    const inTbl = document.getElementById('edit-incoming');
    d.incoming.forEach(e => { inTbl.insertRow().innerHTML = edgeRowHtml('in', e); });
    if (saveBtn) saveBtn.disabled = false;
  } catch (err) {
    if (msg) msg.textContent = '编辑表单初始化失败：' + (err.message || '未知错误');
  }
}

function addOutgoingRow() {
  const tbl = document.getElementById('edit-outgoing');
  const rel = document.getElementById('new-out-rel').value;
  const target = document.getElementById('new-out-target').value.trim();
  const conf = document.getElementById('new-out-conf').value;
  if (!target) return;
  tbl.insertRow().innerHTML = edgeRowHtml('out', {relation: rel, target, confidence: conf});
  document.getElementById('new-out-target').value = '';
}

function addIncomingRow() {
  const tbl = document.getElementById('edit-incoming');
  const rel = document.getElementById('new-in-rel').value;
  const source = document.getElementById('new-in-source').value.trim();
  const conf = document.getElementById('new-in-conf').value;
  if (!source) return;
  tbl.insertRow().innerHTML = edgeRowHtml('in', {relation: rel, source, confidence: conf});
  document.getElementById('new-in-source').value = '';
}

async function writeJsonResponse(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) {
    throw new Error(data.error || `请求失败 (${response.status})`);
  }
  return data;
}

async function saveEntity() {
  const name = state.entity;
  const saveBtn = document.getElementById('save-entity-btn');
  if (!name || (saveBtn && saveBtn.disabled)) return;
  const payload = {
    type: document.getElementById('edit-type').value,
    outgoing: [],
    incoming: [],
  };

  document.querySelectorAll('#edit-outgoing tr:not(:first-child)').forEach(row => {
    const rel = row.querySelector('.edit-out-rel')?.value;
    const target = row.querySelector('.edit-out-target')?.value.trim();
    const conf = Number(row.querySelector('.edit-out-conf')?.value);
    if (!Number.isFinite(conf) || conf < 0 || conf > 1) { alert('置信度必须在 0 到 1 之间'); return; }
    if (target) payload.outgoing.push({relation: rel, target, confidence: conf});
  });
  document.querySelectorAll('#edit-incoming tr:not(:first-child)').forEach(row => {
    const rel = row.querySelector('.edit-in-rel')?.value;
    const source = row.querySelector('.edit-in-source')?.value.trim();
    const conf = Number(row.querySelector('.edit-in-conf')?.value);
    if (!Number.isFinite(conf) || conf < 0 || conf > 1) { alert('置信度必须在 0 到 1 之间'); return; }
    if (source) payload.incoming.push({relation: rel, source, confidence: conf});
  });

  if (saveBtn) saveBtn.disabled = true;
  try {
    const response = await fetch(`/api/entity/${encodeURIComponent(name)}/update`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
      body: JSON.stringify(payload),
    });
    await writeJsonResponse(response);
    state.editing = false;
    loadDetail(name);
    loadEntities(currentPage);
  } catch (err) {
    alert('保存失败: ' + (err.message || '未知错误'));
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function deleteEntity(name) {
  if (!confirm(`确定删除实体 "${name}" 及其所有关系？`)) return;
  try {
    const response = await fetch(`/api/entity/${encodeURIComponent(name)}/delete`, {
      method: 'POST', headers: {'X-Requested-With': 'XMLHttpRequest'},
    });
    await writeJsonResponse(response);
    state.entity = null;
    state.editing = false;
    document.getElementById('detail').innerHTML = '<div class="loading">实体已删除</div>';
    loadEntities(currentPage);
  } catch (err) {
    alert('删除失败: ' + (err.message || '未知错误'));
  }
}

async function syncWiki(name) {
  try {
    const response = await fetch(`/api/entity/${encodeURIComponent(name)}/sync-wiki`, {
      method: 'POST', headers: {'X-Requested-With': 'XMLHttpRequest'},
    });
    const data = await writeJsonResponse(response);
    alert(`同步完成: ${(data.actions || []).join('\\n') || '无变更'}`);
    loadDetail(name);
    loadEntities(currentPage);
  } catch (err) {
    alert('同步失败: ' + (err.message || '未知错误'));
  }
}

// ---- Graph Viz ----
function ensureGraphControls() {
  if (window._gcReady) return;
  window._gcReady = true;
  fetch('/api/relations').then(r=>r.json()).then(rels => {
    const sel = document.getElementById('g-rel-filter');
    if (sel) sel.innerHTML += rels.filter(Boolean).map(r => `<option value="${escapeHtml(r)}">${escapeHtml(r)}</option>`).join('');
  });
  fetch('/api/insights').then(r=>r.json()).then(ins => {
    const sel = document.getElementById('g-comm-filter');
    if (sel) sel.innerHTML += (ins.communities || []).map(c => `<option value="${c.community_id}">社区 #${c.community_id} (${c.members.length})</option>`).join('');
  });
}

let graphSelections = null;

function drawGraph(full) {
  ensureGraphControls();
  const el = document.getElementById('graph-canvas');
  el.style.position = 'relative';
  el.innerHTML = '';

  const viewMode = document.getElementById('g-view-mode').value;
  if (viewMode === 'local') {
    if (!focusNode) {
      el.innerHTML = '<div class="loading">在左侧『实体搜索』选一个实体，或在图谱中点击节点，即可查看其局部图谱（ego 邻域）。</div>';
      return;
    }
    const hops = parseInt(document.getElementById('g-hops').value) || 2;
    fetch('/api/ego/' + encodeURIComponent(focusNode) + '?hops=' + hops).then(r=>r.json()).then(data => {
      if (data.error) { el.innerHTML = '<div class="error">' + data.error + '</div>'; return; }
      renderGraph(data, {isEgo:true, center: focusNode});
    });
    return;
  }

  const params = full ? '?sample=0' : '?sample=1&limit=500';
  fetch('/api/graph-data' + params).then(r=>r.json()).then(data => {
    if (!data.nodes.length) { el.innerHTML = '<div class="loading">图谱为空</div>'; return; }
    renderGraph(data, {isEgo:false, center: null});
  });
}

// ---- 多布局（P2）----
function _adjOf(nodes, edges) {
  const adj = {}; nodes.forEach(n => adj[n.id] = []);
  edges.forEach(e => {
    const s = (typeof e.source === 'object') ? e.source.id : e.source;
    const t = (typeof e.target === 'object') ? e.target.id : e.target;
    if (adj[s]) adj[s].push(t);
    if (adj[t]) adj[t].push(s);
  });
  return adj;
}
function _pickRoot(nodes, opts) {
  if (opts.center) return opts.center;
  let best = nodes[0];
  nodes.forEach(n => { if ((n.degree || 0) > (best.degree || 0)) best = n; });
  return best ? best.id : null;
}
function _computeCircle(nodes, w, h) {
  const cx = w/2, cy = h/2, r = Math.min(w, h)/2 * 0.85;
  const N = nodes.length || 1; const pos = {};
  nodes.forEach((n, i) => { const a = 2*Math.PI*i/N - Math.PI/2; pos[n.id] = { x: cx + r*Math.cos(a), y: cy + r*Math.sin(a) }; });
  return pos;
}
function _computeGrid(nodes, w, h) {
  const N = nodes.length || 1; const cols = Math.ceil(Math.sqrt(N));
  const mx = 40, my = 40;
  const cw = (w - 2*mx) / Math.max(cols, 1);
  const rows = Math.ceil(N/cols); const rh = (h - 2*my) / Math.max(rows, 1);
  const pos = {};
  nodes.forEach((n, i) => { const c = i % cols, r = Math.floor(i/cols); pos[n.id] = { x: mx + c*cw + cw/2, y: my + r*rh + rh/2 }; });
  return pos;
}
function _computeRadial(nodes, edges, rootId, w, h) {
  const adj = _adjOf(nodes, edges);
  const depth = {}; const q = [rootId]; depth[rootId] = 0;
  while (q.length) { const cur = q.shift(); (adj[cur] || []).forEach(nb => { if (depth[nb] === undefined) { depth[nb] = depth[cur]+1; q.push(nb); } }); }
  nodes.forEach(n => { if (depth[n.id] === undefined) depth[n.id] = (Object.keys(depth).length || 1); });
  const maxD = Math.max(...Object.values(depth), 1);
  const byDepth = {}; nodes.forEach(n => { const d = depth[n.id]; (byDepth[d] = byDepth[d] || []).push(n.id); });
  const cx = w/2, cy = h/2, maxR = Math.min(w, h)/2 * 0.85; const pos = {};
  Object.keys(byDepth).forEach(d => {
    const arr = byDepth[d]; const r = d == 0 ? 0 : maxR * (d/maxD);
    arr.forEach((id, i) => { const a = (2*Math.PI*i/arr.length) - Math.PI/2; pos[id] = { x: cx + r*Math.cos(a), y: cy + r*Math.sin(a) }; });
  });
  return pos;
}
function _computeTree(nodes, edges, rootId, w, h) {
  const adj = _adjOf(nodes, edges);
  const parent = {}; const childMap = {}; const visited = {}; const q = [rootId]; visited[rootId] = true; parent[rootId] = null;
  while (q.length) { const cur = q.shift(); (adj[cur] || []).forEach(nb => { if (!visited[nb]) { visited[nb] = true; parent[nb] = cur; (childMap[cur] = childMap[cur] || []).push(nb); q.push(nb); } }); }
  function build(id) { return { id, children: (childMap[id] || []).map(build) }; }
  const root = d3.hierarchy(build(rootId));
  d3.tree().size([Math.max(w-80, 10), Math.max(h-80, 10)])(root);
  const pos = {}; root.each(d => { pos[d.data.id] = { x: (d.x || 0) + 40, y: (d.y || 0) + 40 }; });
  let k = 0;
  nodes.forEach(n => { if (pos[n.id] === undefined) { pos[n.id] = { x: 30 + (k % Math.max(Math.floor(w/30), 1))*30, y: h - 20 }; k++; } });
  return pos;
}
// Gephi Concentric：按度数降序分圈层，度数越高越靠中心（hub 结构直观）
function _computeConcentric(nodes, w, h) {
  const N = nodes.length || 1;
  const rings = Math.min(10, Math.max(2, Math.round(Math.cbrt(N))));
  const per = Math.ceil(N / rings);
  const sorted = nodes.slice().sort((a, b) => (b.degree || 0) - (a.degree || 0));
  const cx = w / 2, cy = h / 2, maxR = Math.min(w, h) / 2 * 0.85;
  const pos = {};
  sorted.forEach((n, i) => {
    const ring = Math.min(rings - 1, Math.floor(i / per));
    const r = ((ring + 0.5) / rings) * maxR; // 中心圈也保留半径，避免重叠
    const a = (2 * Math.PI * (i % per) / per) + (ring % 2) * (Math.PI / per); // 相邻圈错开角度
    pos[n.id] = { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a) };
  });
  return pos;
}
// Gephi Random：随机打散，适合重置视角
function _computeRandom(nodes, w, h) {
  const m = 60, pos = {};
  nodes.forEach(n => { pos[n.id] = { x: m + Math.random() * (w - 2 * m), y: m + Math.random() * (h - 2 * m) }; });
  return pos;
}
function applyLayout(layout, nodes, edges, w, h, opts) {
  let pos = null;
  if (layout === 'circle') pos = _computeCircle(nodes, w, h);
  else if (layout === 'grid') pos = _computeGrid(nodes, w, h);
  else if (layout === 'concentric') pos = _computeConcentric(nodes, w, h);
  else if (layout === 'random') pos = _computeRandom(nodes, w, h);
  else if (layout === 'radial') { const root = _pickRoot(nodes, opts); pos = _computeRadial(nodes, edges, root, w, h); }
  else if (layout === 'tree') { const root = _pickRoot(nodes, opts); pos = _computeTree(nodes, edges, root, w, h); }
  if (!pos) return false;
  nodes.forEach(n => { const p = pos[n.id] || { x: w/2, y: h/2 }; n.x = p.x; n.y = p.y; n.fx = p.x; n.fy = p.y; });
  return true;
}

function renderGraph(data, opts) {
  const el = document.getElementById('graph-canvas');

  const colorMode = document.getElementById('g-color-mode').value;
  const typeF = document.getElementById('g-type-filter').value;
  const commF = document.getElementById('g-comm-filter').value;
  const relF = document.getElementById('g-rel-filter').value;
  const minDeg = parseInt(document.getElementById('g-min-degree').value) || 0;
  const showLabels = document.getElementById('g-edge-labels').checked;
  const edgeWeight = document.getElementById('g-edge-weight').checked;

  // 类型过滤下拉（用当前数据填充一次）
  const gtf = document.getElementById('g-type-filter');
  if (gtf && !gtf.dataset.filled) {
    const types = [...new Set(data.nodes.map(n => n.type))].sort();
    gtf.innerHTML += types.map(t => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join('');
    gtf.dataset.filled = '1';
  }
  const slider = document.getElementById('g-min-degree');
  if (slider) slider.max = Math.max(...data.nodes.map(n => n.degree || 0), 1);

  let nodes, edges;
  if (opts.isEgo) {
    // 局部模式：保留完整 ego 邻域，仅按关系类型过滤
    nodes = data.nodes.slice();
    const keep = new Set(nodes.map(n => n.id));
    edges = data.edges.filter(e => keep.has(e.source) && keep.has(e.target) && (relF === '' || e.relation === relF));
  } else {
    nodes = data.nodes.filter(n =>
      (typeF === '' || (n.type||'').split(', ').includes(typeF)) &&
      (commF === '' || String(n.community) === String(commF)) &&
      (n.degree || 0) >= minDeg
    );
    const keep = new Set(nodes.map(n => n.id));
    edges = data.edges.filter(e =>
      keep.has(e.source) && keep.has(e.target) &&
      (relF === '' || e.relation === relF)
    );
  }

  if (data.sampled && !opts.isEgo) {
    const banner = document.createElement('div');
    banner.style.cssText = 'position:absolute;top:8px;left:8px;z-index:10;background:#fffbe6;border:1px solid #ffe58f;padding:6px 10px;border-radius:6px;font-size:12px;max-width:60%';
    banner.innerHTML = `仅显示度数最高的 ${nodes.length} / ${data.total_nodes} 个节点。`
      + ` <a href="#" onclick="drawGraph(true);return false" style="color:#4a90d9">加载全部 ${data.total_nodes} 个</a>`;
    el.appendChild(banner);
  }

  const w = el.clientWidth || 900;
  const h = el.clientHeight || 600;

  const svg = d3.select(el).append('svg').attr('width', w).attr('height', h)
    .call(d3.zoom().on('zoom', (e) => g.attr('transform', e.transform)));
  const g = svg.append('g');

  let nodeColor;
  const legendItems = [];
  if (colorMode === 'community') {
    const commIds = [...new Set(nodes.map(n => n.community))].filter(c => c >= 0).sort((a,b)=>a-b);
    const palette = d3.quantize(d3.interpolateRainbow, Math.max(commIds.length, 1));
    const scale = d3.scaleOrdinal().domain(commIds.map(String)).range(palette);
    nodeColor = d => d.community >= 0 ? scale(String(d.community)) : '#bbbbbb';
    commIds.forEach((c,i) => legendItems.push({label:'社区 #'+c, color:palette[i]}));
    legendItems.push({label:'未分类', color:'#bbbbbb'});
  } else {
    const types = [...new Set(nodes.map(n => n.type))].sort();
    const scale = d3.scaleOrdinal().domain(types).range(d3.schemeCategory10);
    nodeColor = d => scale(d.type);
    types.forEach(t => legendItems.push({label:t, color:scale(t)}));
  }

  const layout = document.getElementById('g-layout').value;
  const fixed = applyLayout(layout, nodes, edges, w, h, opts);

  const sim = d3.forceSimulation(nodes)
    .force('link', d3.forceLink(edges).id(d => d.id).distance(100).strength(fixed ? 0 : 1))
    .force('charge', d3.forceManyBody().strength(fixed ? 0 : -300))
    .force('center', d3.forceCenter(w/2, h/2))
    .force('collision', d3.forceCollide().radius(d => d.size + 10));

  const link = g.append('g').selectAll('line').data(edges).join('line')
    .attr('stroke', '#999')
    .attr('stroke-width', d => edgeWeight ? (1 + (d.confidence||0) * 3) : 1)
    .attr('stroke-opacity', d => edgeWeight ? (0.25 + (d.confidence||0) * 0.6) : 0.5);

  const linkLabels = g.append('g').selectAll('text').data(showLabels ? edges : []).join('text')
    .text(d => d.relation)
    .attr('font-size', '8px').attr('fill', '#888').attr('text-anchor', 'middle');

  const isCenter = (d) => opts.isEgo && opts.center && d.id === opts.center;
  const node = g.append('g').selectAll('circle').data(nodes).join('circle')
    .attr('r', d => Math.max(4, d.size / 2) * (isCenter(d) ? 1.6 : 1))
    .attr('fill', d => nodeColor(d))
    .attr('stroke', d => isCenter(d) ? '#333' : '#fff')
    .attr('stroke-width', d => isCenter(d) ? 3 : 1.5)
    .call(d3.drag()
      .on('start', (e, d) => { if (!e.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
      .on('drag', (e, d) => { d.fx = e.x; d.fy = e.y; })
      .on('end', (e, d) => { if (!e.active) sim.alphaTarget(0); d.fx = null; d.fy = null; })
    )
    .on('click', (e, d) => { e.stopPropagation(); onNodeClick(e, d); })
    .append('title').text(d => `${d.id}\n类型: ${d.type}\n社区: #${d.community}\n度数: ${d.degree}`);

  const label = g.append('g').selectAll('text').data(nodes).join('text')
    .text(d => d.id.length > 15 ? d.id.slice(0, 15) + '...' : d.id)
    .attr('font-size', '10px').attr('dx', 8).attr('dy', 4);

  // 点击空白背景：取消高亮
  svg.on('click', (e) => {
    if (e.target === svg.node()) {
      if (graphSelections) {
        graphSelections.nodeSel
          .attr('opacity', 1)
          .attr('stroke', d => (graphSelections.center && d.id === graphSelections.center) ? '#333' : '#fff')
          .attr('stroke-width', d => (graphSelections.center && d.id === graphSelections.center) ? 3 : 1.5);
        graphSelections.labelSel.attr('opacity', 1);
        graphSelections.linkSel.attr('stroke-opacity', d => graphSelections.edgeWeight ? (0.25 + (d.confidence||0) * 0.6) : 0.5);
      }
      closeNodePopover();
    }
  });

  function updatePositions() {
    link.attr('x1', d => d.source.x).attr('y1', d => d.source.y)
        .attr('x2', d => d.target.x).attr('y2', d => d.target.y);
    linkLabels.attr('x', d => (d.source.x + d.target.x)/2).attr('y', d => (d.source.y + d.target.y)/2);
    node.attr('cx', d => d.x).attr('cy', d => d.y);
    label.attr('x', d => d.x).attr('y', d => d.y);
  }

  if (fixed) { sim.stop(); updatePositions(); }
  else { sim.on('tick', updatePositions); }

  // 图例
  const lg = svg.append('g').attr('transform', `translate(10, ${h - 14 - legendItems.length*16})`);
  legendItems.forEach((it, i) => {
    lg.append('rect').attr('x',0).attr('y',i*16).attr('width',12).attr('height',12).attr('fill',it.color).attr('stroke','#ddd');
    lg.append('text').attr('x',16).attr('y',i*16+10).attr('font-size','11px').attr('fill','#555').text(it.label);
  });

  graphSelections = { nodeSel: node, linkSel: link, labelSel: label, linkLabelSel: linkLabels,
                      nodes, edges, edgeWeight, center: opts.center };
}

function onNodeClick(e, d) {
  focusNode = d.id;
  const cn = document.getElementById('g-center-name');
  if (cn) cn.textContent = d.id;
  showNodePopover(d, e);
  const vm = document.getElementById('g-view-mode').value;
  if (vm === 'local') {
    drawGraph(false);
  } else {
    applyFocusHighlight(d.id);
  }
}

function applyFocusHighlight(centerId) {
  if (!graphSelections) return;
  const s = graphSelections;
  const nb = new Set([centerId]);
  s.edges.forEach(e => {
    const src = e.source.id !== undefined ? e.source.id : e.source;
    const tgt = e.target.id !== undefined ? e.target.id : e.target;
    if (src === centerId) nb.add(tgt);
    if (tgt === centerId) nb.add(src);
  });
  s.nodeSel
    .attr('opacity', n => nb.has(n.id) ? 1 : 0.12)
    .attr('stroke', n => n.id === centerId ? '#333' : '#fff')
    .attr('stroke-width', n => n.id === centerId ? 3 : 1.5);
  s.labelSel.attr('opacity', n => nb.has(n.id) ? 1 : 0.12);
  s.linkSel.attr('stroke-opacity', e => {
    const src = e.source.id !== undefined ? e.source.id : e.source;
    const tgt = e.target.id !== undefined ? e.target.id : e.target;
    return (src === centerId || tgt === centerId) ? (s.edgeWeight ? 0.8 : 0.6) : 0.04;
  });
}

function showNodePopover(d, e) {
  const el = document.getElementById('graph-canvas');
  const old = document.getElementById('node-popover');
  if (old) old.remove();
  const div = document.createElement('div');
  div.id = 'node-popover';
  div.style.cssText = 'position:absolute;z-index:30;background:#fff;border:1px solid #ddd;box-shadow:0 2px 10px rgba(0,0,0,.18);border-radius:6px;padding:8px 10px;font-size:12px;max-width:240px';
  div.innerHTML = `<div style="font-weight:600;margin-bottom:6px">${escapeHtml(d.id)}</div>
    <div style="display:flex;gap:6px">
            <button class="edit-btn" onclick="selectEntity('${escapeHtml(escapeStr(d.id))}');closeNodePopover()">详情</button>
            <button class="edit-btn" onclick="setLocalCenter('${escapeHtml(escapeStr(d.id))}')">局部中心</button>
    </div>`;
  el.appendChild(div);
  const rect = el.getBoundingClientRect();
  div.style.left = ((e.clientX - rect.left) + 10) + 'px';
  div.style.top = ((e.clientY - rect.top) + 10) + 'px';
}

function closeNodePopover() {
  const o = document.getElementById('node-popover');
  if (o) o.remove();
}

function setLocalCenter(name) {
  focusNode = name;
  const cn = document.getElementById('g-center-name');
  if (cn) cn.textContent = name;
  document.getElementById('g-view-mode').value = 'local';
  document.getElementById('g-hops').value = document.getElementById('g-hops').value || '2';
  closeNodePopover();
  drawGraph(false);
}

function onViewModeChange() {
  const vm = document.getElementById('g-view-mode').value;
  if (vm === 'local' && !focusNode && state.entity) {
    focusNode = state.entity;
    const cn = document.getElementById('g-center-name');
    if (cn) cn.textContent = focusNode;
  }
  closeNodePopover();
  drawGraph(false);
}

// ---- RAG Search ----
function switchTabRag() {
  const el = document.getElementById('rag');
  if (el.innerHTML.trim() === '') {
    el.innerHTML = `
      <div style="margin-bottom:16px">
        <div style="display:flex;gap:8px">
          <input id="rag-query" placeholder="输入搜索关键词..." style="flex:1;padding:10px 14px;border:1px solid #ddd;border-radius:6px;font-size:14px;outline:none"
            onkeydown="if(event.key==='Enter') doRagSearch()">
          <button class="save-btn" onclick="doRagSearch()" style="padding:10px 20px">搜索</button>
        </div>
        <div style="margin-top:8px;display:flex;gap:8px;font-size:12px;color:#666">
          <label><input type="checkbox" id="rag-vector" checked> 向量搜索</label>
          <label><input type="checkbox" id="rag-graph" checked> 图谱搜索</label>
        </div>
      </div>
      <div id="rag-results"></div>
    `;
  }
}

let ragTimeout = null;
function doRagSearch() {
  const q = document.getElementById('rag-query').value.trim();
  if (!q) return;
  const res = document.getElementById('rag-results');
  res.innerHTML = '<div class="loading">搜索中...</div>';

  fetch('/api/rag-search?q=' + encodeURIComponent(q) + '&k=8')
    .then(r => r.json()).then(d => {
      let html = '';
      if (d.vector && d.vector.length) {
        html += '<h3>📄 向量搜索结果（文档分块）</h3>';
        d.vector.forEach(r => {
          html += `<div style="background:#fff;border:1px solid #eee;border-radius:6px;padding:10px;margin-bottom:6px">
            <div style="font-size:11px;color:#999;margin-bottom:4px">${escapeHtml(r.source)} · 相似度: ${r.score.toFixed(3)}</div>
            <div style="font-size:13px">${escapeHtml(r.text)}</div>
          </div>`;
        });
      }
      if (d.graph && d.graph.length) {
        html += '<h3>🔗 图谱实体匹配</h3>';
        d.graph.forEach(r => {
          html += `<div style="background:#fff;border:1px solid #eee;border-radius:6px;padding:8px 12px;margin-bottom:4px;display:flex;justify-content:space-between;align-items:center;cursor:pointer"
          onclick="selectEntity('${escapeHtml(escapeStr(r.name))}')">
            <div><span style="font-weight:500">${escapeHtml(r.name)}</span> <span class="type-badge">${escapeHtml(r.type)}</span></div>
            <div class="entity-degree">${r.degree}</div>
          </div>`;
        });
      }
      if (!html) html = '<div style="color:#999;text-align:center;padding:40px">无结果</div>';
      res.innerHTML = html;
    }).catch(e => res.innerHTML = '<div class="error">搜索失败: ' + e + '</div>');
}

// Override switchTab for RAG
const origSwitchTab = window.switchTab;
window.switchTab = function(name, el) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  if (el) el.classList.add('active');
  document.querySelectorAll('#dashboard,#detail,#graph,#webgl,#rag').forEach(d => d.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  if (name === 'rag') { switchTabRag(); }
  if (name === 'graph') setTimeout(drawGraph, 100);
  if (name === 'webgl') wgInit();
};

// ---- Utilities ----
function escapeHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function escapeStr(s) {
  return String(s).replace(/\\/g,'\\\\').replace(/'/g,"\\'").replace(/"/g,'\\"')
    .replace(/\r/g,'\\r').replace(/\n/g,'\\n').replace(/\u2028/g,'\\u2028')
    .replace(/\u2029/g,'\\u2029').replace(/</g,'\\x3c');
}

// ---- P3: WebGL 全量渲染（sigma.js + graphology + d3-force 布局）----
let wgState = { inited:false, renderer:null, graph:null, sim:null, nodes:null, running:false, timer:null, focus:null, minDeg:0, nb:null, layoutAnim:null, simCanvas:null };

function wgShowError(msg) {
  const e = document.getElementById('webgl-error');
  const st = document.getElementById('wg-status');
  if (st) { st.style.color = '#c0392b'; st.textContent = '❌ ' + msg; }
  if (e) { e.style.display = 'block'; e.innerHTML = msg; }
}

function wgInit() {
  if (wgState.inited) return;
  if (typeof Sigma === 'undefined' || typeof graphology === 'undefined') {
    wgShowError('⚠️ 未能加载 WebGL 渲染库（sigma.js / graphology）。请确认 /vendor/sigma.min.js 与 /vendor/graphology.umd.min.js 存在且浏览器可访问。');
    return;
  }
  wgState.inited = true;
  const setStatus = (t, color) => { const st = document.getElementById('wg-status'); if (st) { st.textContent = t; st.style.color = color || '#888'; } };
  setStatus('加载全量图谱中…');
  const controller = ('AbortController' in window) ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), 30000) : null;
  const opts = controller ? { signal: controller.signal } : {};
  fetch('/api/graph-full', opts)
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(data => {
      if (timer) clearTimeout(timer);
      if (!data.nodes || !data.nodes.length) { setStatus('图谱为空'); return; }
      setStatus('已获取 ' + data.nodes.length + ' 节点，正在构建图结构…');
      setTimeout(() => {
        if (wgHasWebGL()) buildWebGL(data, setStatus);
        else buildCanvas(data, setStatus);
      }, 30);
    })
    .catch(err => {
      if (timer) clearTimeout(timer);
      wgShowError('加载失败：' + (err && err.message ? err.message : err));
    });
}

function buildWebGL(data, setStatus) {
  try {
    const Graph = graphology.Graph;
    const g = new Graph();
    const N = data.nodes.length;
    const R = (Math.sqrt(N) * 30) || 300;
    data.nodes.forEach((n, i) => {
      const a = 2 * Math.PI * i / N;
      g.addNode(n.id, {
        x: R * Math.cos(a), y: R * Math.sin(a),
        size: Math.max(2, Math.sqrt(n.degree || 1)),
        label: n.id, type: 'circle', category: n.type, community: n.community, degree: n.degree,
        baseColor: '#888888'
      });
    });
    data.edges.forEach(e => {
      if (g.hasNode(e.source) && g.hasNode(e.target) && e.source !== e.target && !g.hasEdge(e.source, e.target)) {
        g.addEdge(e.source, e.target, { size: 0.5 });
      }
    });
    wgState.graph = g;
    wgState.minDeg = 0;
    wgState.focus = null;
    wgState.nb = null;
    wgRecolor(true);
    if (setStatus) setStatus('图结构就绪（' + N + ' 节点 / ' + g.edges().length + ' 边），正在初始化 WebGL 渲染器（首次渲染 1 万+ 节点可能需要若干秒）…');
    // 让 UI 先刷新状态，再进入可能耗时的 Sigma 首帧渲染
    setTimeout(() => {
      try {
        const container = document.getElementById('webgl-canvas');
        const renderer = new Sigma(g, container, {
          renderEdgeLabels: false,
          defaultNodeColor: '#888888',
          defaultEdgeColor: 'rgba(160,160,180,0.25)',
          labelColor: '#ffffff',
          labelRenderedSizeThreshold: 6,
          // 自定义标签渲染：白色文字 + 黑色阴影。
          // sigma 默认 labelRenderer 是无阴影纯色文字，白字落在浅色类型节点（黄/淡绿等）上会不可见；
          // 阴影方案与其 hover 标签（hoverRenderer）风格一致，保证任意底色下清晰可读。
          labelRenderer: (ctx, data, settings) => {
            if (!data.label) return;
            const size = settings.labelSize, font = settings.labelFont, weight = settings.labelWeight;
            ctx.font = `${weight} ${size}px ${font}`;
            ctx.shadowOffsetX = 0; ctx.shadowOffsetY = 0; ctx.shadowBlur = 8; ctx.shadowColor = '#000';
            ctx.fillStyle = '#ffffff';
            ctx.fillText(data.label, data.x + data.size + 3, data.y + size / 3);
            ctx.shadowBlur = 0;
          },
          // 自定义 hover 飞行标签：透明背景 + 白字黑阴影。
          // sigma 内置 hoverRenderer 会先填充一个纯白 (#FFF) 圆角气泡再画同样白色的文字，
          // 导致"白字在白气泡上"完全不可见；这里改为与普通标签一致的白字+黑阴影，任意底色下清晰。
          hoverRenderer: (ctx, data, settings) => {
            if (!data.label) return;
            const size = settings.labelSize, font = settings.labelFont, weight = settings.labelWeight;
            ctx.font = `${weight} ${size}px ${font}`;
            ctx.shadowOffsetX = 0; ctx.shadowOffsetY = 0; ctx.shadowBlur = 8; ctx.shadowColor = '#000';
            ctx.fillStyle = '#ffffff';
            ctx.fillText(data.label, data.x + data.size + 3, data.y + size / 3);
            ctx.shadowBlur = 0;
          },
          zIndex: true,
          allowInvalidContainer: true,
          enableDragNodes: false,
          nodeReducer: (node, data) => {
            const res = Object.assign({}, data);
            if ((data.degree || 0) < (wgState.minDeg || 0)) { res.hidden = true; return res; }
            const base = data.baseColor || '#888888';
            if (wgState.focus) {
              // 焦点节点用深蓝而非纯白：白色标签（labelColor:'#ffffff'）在其上清晰可读，
              // 且与黑色背景 (#0b1021) 区分明显；纯白会与白色标签同色导致标签不可见。
              if (node === wgState.focus) res.color = '#4169a1';
              else if (wgState.nb && wgState.nb.has(node)) res.color = base;
              else res.color = 'rgba(120,120,140,0.12)';
            } else { res.color = base; }
            return res;
          },
          edgeReducer: (edge, data) => {
            const res = Object.assign({}, data);
            if (wgState.focus) {
              const s = g.source(edge), t = g.target(edge);
              res.color = (s === wgState.focus || t === wgState.focus)
                ? 'rgba(120,200,255,0.7)' : 'rgba(120,120,140,0.05)';
            } else { res.color = 'rgba(160,160,180,0.25)'; }
            return res;
          },
        });
        wgState.renderer = renderer;
        wgState.renderer.refresh();
        const nodes = g.nodes().map(id => ({ id, x: g.getNodeAttribute(id, 'x'), y: g.getNodeAttribute(id, 'y') }));
        const links = g.edges().map(e => ({ source: g.source(e), target: g.target(e) }));
        wgState.nodes = nodes;
        wgState.sim = d3.forceSimulation(nodes)
          .force('link', d3.forceLink(links).id(d => d.id).distance(30).strength(0.2))
          .force('charge', d3.forceManyBody().strength(-30).distanceMax(200))
          .force('center', d3.forceCenter(0, 0))
          .force('collide', d3.forceCollide().radius(d => (d.size || 3) + 2))
          .stop();
        renderer.on('clickNode', ({ node }) => wgFocus(node));
        renderer.on('clickStage', () => wgClearFocus());
        wgFit();
        if (setStatus) setStatus('已加载 ' + N + ' 节点 / ' + g.edges().length + ' 边（WebGL）。点击「运行布局」开始力导向。');
      } catch (e2) {
        wgShowError('WebGL 渲染初始化失败：' + (e2 && e2.message ? e2.message : e2) + '。请确认浏览器支持 WebGL（建议使用 Chrome / Edge 并开启硬件加速）。');
      }
    }, 30);
  } catch (e) {
    wgShowError('构建图谱失败：' + (e && e.message ? e.message : e));
  }
}

function wgHasWebGL() {
  try {
    const c = document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl') || c.getContext('experimental-webgl')));
  } catch (e) { return false; }
}

// Canvas 2D 降级渲染器（当浏览器/环境不支持 WebGL 时使用，可承载全量节点）
function buildCanvas(data, setStatus) {
  try {
    const container = document.getElementById('webgl-canvas');
    const W = container.clientWidth || 800, H = container.clientHeight || 600;
    container.innerHTML = '';
    const cv = document.createElement('canvas');
    cv.width = W; cv.height = H;
    cv.style.width = '100%'; cv.style.height = '100%'; cv.style.display = 'block';
    container.appendChild(cv);
    const ctx = cv.getContext('2d');
    const nodes = data.nodes.map(n => ({
      id: n.id, x: Math.random() * W, y: Math.random() * H,
      degree: n.degree || 1, community: n.community, category: n.type,
      baseColor: '#888888', size: Math.max(2, Math.sqrt(n.degree || 1) * 1.2)
    }));
    const idmap = {}; nodes.forEach(n => idmap[n.id] = n);
    const links = [];
    data.edges.forEach(e => { if (idmap[e.source] && idmap[e.target]) links.push({ source: idmap[e.source], target: idmap[e.target] }); });
    const transform = { k: 1, x: 0, y: 0 };
    wgState.canvasNodes = nodes; wgState.canvasLinks = links;
    wgState.canvasTransform = transform; wgState.canvasCv = cv;
    function colorNodes() {
      const mode = document.getElementById('wg-color-mode').value;
      if (mode === 'community') {
        const commIds = [...new Set(nodes.map(n => n.community))].filter(c => c >= 0).sort((a, b) => a - b);
        const palette = d3.quantize(d3.interpolateRainbow, Math.max(commIds.length, 1));
        const scale = d3.scaleOrdinal().domain(commIds.map(String)).range(palette);
        nodes.forEach(n => n.baseColor = (n.community >= 0 ? scale(String(n.community)) : '#999999'));
      } else {
        const types = [...new Set(nodes.map(n => n.category))].sort();
        const scale = d3.scaleOrdinal().domain(types).range(d3.schemeCategory10);
        nodes.forEach(n => n.baseColor = scale(n.category));
      }
    }
    function fitCanvas() {
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      nodes.forEach(n => { if (n.x < minX) minX = n.x; if (n.y < minY) minY = n.y; if (n.x > maxX) maxX = n.x; if (n.y > maxY) maxY = n.y; });
      const k = Math.max(0.05, Math.min(W / ((maxX - minX) || 1), H / ((maxY - minY) || 1)) * 0.9);
      transform.k = k; transform.x = W / 2 - ((minX + maxX) / 2) * k; transform.y = H / 2 - ((minY + maxY) / 2) * k;
      draw();
    }
    function draw() {
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, W, H);
      ctx.translate(transform.x, transform.y);
      ctx.scale(transform.k, transform.k);
      ctx.lineWidth = 0.6 / transform.k;
      for (const l of links) {
        if (wgState.focus) {
          const on = (l.source.id === wgState.focus || l.target.id === wgState.focus);
          if (!on) continue;
          ctx.strokeStyle = 'rgba(120,200,255,0.6)';
        } else { ctx.strokeStyle = 'rgba(160,160,180,0.25)'; }
        ctx.beginPath(); ctx.moveTo(l.source.x, l.source.y); ctx.lineTo(l.target.x, l.target.y); ctx.stroke();
      }
      for (const n of nodes) {
        if ((n.degree || 0) < (wgState.minDeg || 0)) continue;
        let col = n.baseColor || '#888';
        if (wgState.focus) {
          if (n.id === wgState.focus) col = '#4169a1';
          else if (wgState.nb && wgState.nb.has(n.id)) col = n.baseColor;
          else col = 'rgba(120,120,140,0.12)';
        }
        ctx.beginPath(); ctx.arc(n.x, n.y, (n.size || 3), 0, 2 * Math.PI); ctx.fillStyle = col; ctx.fill();
        // 焦点节点加白色描边圈：黑底上醒目；深蓝底保证白色标签可读
        if (wgState.focus && n.id === wgState.focus) {
          ctx.beginPath(); ctx.arc(n.x, n.y, (n.size || 3) + 3, 0, 2 * Math.PI);
          ctx.strokeStyle = 'rgba(255,255,255,0.85)'; ctx.lineWidth = 1.2 / transform.k; ctx.stroke();
        }
        if (wgState.focus ? (wgState.nb && wgState.nb.has(n.id)) : ((n.degree || 0) > 250)) {
          ctx.font = (10 / transform.k) + 'px sans-serif';
          // 白字 + 黑色阴影：在浅色节点 / 黑色背景上都清晰
          ctx.shadowOffsetX = 0; ctx.shadowOffsetY = 0; ctx.shadowBlur = 4; ctx.shadowColor = 'rgba(0,0,0,0.9)';
          ctx.fillStyle = '#fff';
          ctx.fillText(n.id, n.x + (n.size || 3) + 2, n.y + 3);
          ctx.shadowBlur = 0;
        }
      }
      ctx.restore();
    }
    wgState.canvasRedraw = draw; wgState.canvasFit = fitCanvas; wgState.colorNodes = colorNodes;
    const sim = d3.forceSimulation(nodes)
      .force('link', d3.forceLink(links).id(d => d.id).distance(30).strength(0.2))
      .force('charge', d3.forceManyBody().strength(-30).distanceMax(220))
      .force('center', d3.forceCenter(W / 2, H / 2))
      .force('collide', d3.forceCollide().radius(d => (d.size || 3) + 2))
      .on('tick', draw);
    wgState.renderer && (wgState.renderer = null);
    wgState.simCanvas = sim;
    function hitTest(mx, my) {
      const wx = (mx - transform.x) / transform.k, wy = (my - transform.y) / transform.k;
      for (let i = nodes.length - 1; i >= 0; i--) { const n = nodes[i]; const r = (n.size || 3) + 3; if ((n.x - wx) ** 2 + (n.y - wy) ** 2 <= r * r) return n; }
      return null;
    }
    let dragNode = null, panning = false, last = { x: 0, y: 0 };
    cv.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = cv.getBoundingClientRect();
      const mx = e.clientX - rect.left, my = e.clientY - rect.top;
      const f = e.deltaY < 0 ? 1.1 : 1 / 1.1;
      const wx = (mx - transform.x) / transform.k, wy = (my - transform.y) / transform.k;
      transform.k *= f; transform.x = mx - wx * transform.k; transform.y = my - wy * transform.k;
      draw();
    }, { passive: false });
    cv.addEventListener('mousedown', (e) => {
      const rect = cv.getBoundingClientRect();
      const mx = e.clientX - rect.left, my = e.clientY - rect.top;
      const hit = hitTest(mx, my);
      if (hit) dragNode = hit; else { panning = true; last = { x: mx, y: my }; }
    });
    cv.addEventListener('mousemove', (e) => {
      const rect = cv.getBoundingClientRect();
      const mx = e.clientX - rect.left, my = e.clientY - rect.top;
      if (dragNode) { dragNode.x = (mx - transform.x) / transform.k; dragNode.y = (my - transform.y) / transform.k; sim.alphaTarget(0.3).restart(); draw(); }
      else if (panning) { transform.x += mx - last.x; transform.y += my - last.y; last = { x: mx, y: my }; draw(); }
    });
    cv.addEventListener('mouseup', () => {
      if (dragNode) { wgFocus(dragNode.id); dragNode = null; }
      panning = false;
    });
    const errEl = document.getElementById('webgl-error'); if (errEl) errEl.style.display = 'none';
    if (setStatus) setStatus('已加载 ' + nodes.length + ' 节点 / ' + links.length + ' 边（Canvas 2D 降级渲染，因 WebGL 不可用）。力导向进行中，可拖拽/滚轮缩放。');
    sim.on('end', fitCanvas);
  } catch (e) {
    wgShowError('Canvas 降级渲染失败：' + (e && e.message ? e.message : e));
  }
}

function wgRecolor(silent) {
  if (wgState.graph) {
    const g = wgState.graph;
    const mode = document.getElementById('wg-color-mode').value;
    if (mode === 'community') {
      const commIds = [...new Set(g.nodes().map(id => g.getNodeAttribute(id, 'community')))]
        .filter(c => c >= 0).sort((a, b) => a - b);
      const palette = d3.quantize(d3.interpolateRainbow, Math.max(commIds.length, 1));
      const scale = d3.scaleOrdinal().domain(commIds.map(String)).range(palette);
      g.forEachNode((id) => {
        const c = g.getNodeAttribute(id, 'community');
        g.setNodeAttribute(id, 'baseColor', c >= 0 ? scale(String(c)) : '#999999');
      });
    } else {
      const types = [...new Set(g.nodes().map(id => g.getNodeAttribute(id, 'category')))].sort();
      const scale = d3.scaleOrdinal().domain(types).range(d3.schemeCategory10);
      g.forEachNode((id) => g.setNodeAttribute(id, 'baseColor', scale(g.getNodeAttribute(id, 'category'))));
    }
    if (wgState.renderer) wgState.renderer.refresh();
  } else if (wgState.colorNodes) {
    wgState.colorNodes();
    if (wgState.canvasRedraw) wgState.canvasRedraw();
  }
}

function wgApplyFilter() {
  wgState.minDeg = parseInt(document.getElementById('wg-min-degree').value) || 0;
  if (wgState.renderer && wgState.graph) { wgState.renderer.refresh(); return; }
  if (wgState.canvasRedraw) wgState.canvasRedraw();
}

function wgFocus(nodeId) {
  wgState.focus = nodeId;
  const nb = new Set([nodeId]);
  if (wgState.graph) {
    wgState.graph.forEachNeighbor(nodeId, n => nb.add(n));
  } else if (wgState.canvasLinks) {
    wgState.canvasLinks.forEach(l => {
      if (l.source.id === nodeId) nb.add(l.target.id);
      else if (l.target.id === nodeId) nb.add(l.source.id);
    });
  } else { return; }
  wgState.nb = nb;
  if (wgState.renderer) wgState.renderer.refresh();
  if (wgState.canvasRedraw) wgState.canvasRedraw();
  const deg = wgState.graph ? (wgState.graph.getNodeAttribute(nodeId, 'degree') || 0)
    : ((wgState.canvasNodes.find(n => n.id === nodeId) || {}).degree || 0);
  document.getElementById('wg-status').textContent =
    `聚焦：${nodeId}（度数 ${deg}，邻居 ${nb.size - 1}）`;
}

function wgClearFocus() {
  wgState.focus = null;
  wgState.nb = null;
  if (wgState.renderer) wgState.renderer.refresh();
  if (wgState.canvasRedraw) wgState.canvasRedraw();
}

// Gephi 微调操作：扩张/收缩 = 视图缩放（sigma 按 min/max 归一化坐标，整体缩放坐标会被抵消，须走相机）；
// 旋转 = 节点坐标绕当前 bbox 中心旋转（归一化不抵消旋转），带平滑动画。
function wgZoom(factor) {
  if (wgState.renderer) {
    wgState.renderer.getCamera().animatedZoom({ factor }, { duration: 300 });
  } else if (wgState.canvasCv && wgState.canvasTransform) {
    // 降级路径：以视口中心为锚缩放 transform.k
    const cv = wgState.canvasCv, t = wgState.canvasTransform;
    const mx = cv.width / 2, my = cv.height / 2;
    const wx = (mx - t.x) / t.k, wy = (my - t.y) / t.k;
    t.k *= factor; t.x = mx - wx * t.k; t.y = my - wy * t.k;
    if (wgState.canvasRedraw) wgState.canvasRedraw();
  }
}

function wgRotate(deg) {
  const th = (deg || 15) * Math.PI / 180, cos = Math.cos(th), sin = Math.sin(th);
  const st = document.getElementById('wg-status');
  if (wgState.graph && wgState.renderer) {
    const g = wgState.graph; const ids = g.nodes();
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    ids.forEach(id => { const a = g.getNodeAttributes(id);
      if (a.x < minX) minX = a.x; if (a.x > maxX) maxX = a.x;
      if (a.y < minY) minY = a.y; if (a.y > maxY) maxY = a.y; });
    if (!isFinite(minX)) return;
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    const startMap = {}, positions = {};
    ids.forEach(id => {
      const a = g.getNodeAttributes(id);
      startMap[id] = { x: a.x, y: a.y };
      const dx = a.x - cx, dy = a.y - cy;
      positions[id] = { x: cx + dx * cos - dy * sin, y: cy + dx * sin + dy * cos };
    });
    wgRunAnim(startMap, positions, 400,
      (id, x, y) => { g.setNodeAttribute(id, 'x', x); g.setNodeAttribute(id, 'y', y); },
      () => wgState.renderer.refresh(),
      () => {
        if (wgState.sim && wgState.nodes) wgState.nodes.forEach(n => { const p = positions[n.id]; if (p) { n.x = p.x; n.y = p.y; } });
        if (st) st.textContent = '已旋转 ' + deg + '°。';
      }
    );
  } else if (wgState.canvasNodes) {
    const nodes = wgState.canvasNodes;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    nodes.forEach(n => {
      if (n.x < minX) minX = n.x; if (n.x > maxX) maxX = n.x;
      if (n.y < minY) minY = n.y; if (n.y > maxY) maxY = n.y; });
    if (!isFinite(minX)) return;
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    const byId = {}; nodes.forEach(n => byId[n.id] = n);
    const startMap = {}, positions = {};
    nodes.forEach(n => {
      startMap[n.id] = { x: n.x, y: n.y };
      const dx = n.x - cx, dy = n.y - cy;
      positions[n.id] = { x: cx + dx * cos - dy * sin, y: cy + dx * sin + dy * cos };
    });
    wgRunAnim(startMap, positions, 400,
      (id, x, y) => { const n = byId[id]; if (n) { n.x = x; n.y = y; } },
      () => { if (wgState.canvasRedraw) wgState.canvasRedraw(); },
      () => { if (st) st.textContent = '已旋转 ' + deg + '°。'; }
    );
  }
}

// 几何布局平滑过渡动画：rAF 逐帧在起始/目标坐标间插值（easeInOutCubic，约 1.2s）。
// vendor sigma 未暴露 animateNodes，这里自行实现等价效果，两条渲染路径共用。
function wgRunAnim(startMap, positions, duration, applyFn, onFrame, done) {
  if (wgState.layoutAnim) { cancelAnimationFrame(wgState.layoutAnim); wgState.layoutAnim = null; }
  const t0 = performance.now(), dur = duration || 1200;
  function ease(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
  function frame(now) {
    const t = Math.min(1, (now - t0) / dur), e = ease(t);
    for (const id in positions) {
      const p = positions[id], st = startMap[id];
      applyFn(id, st.x + (p.x - st.x) * e, st.y + (p.y - st.y) * e);
    }
    if (onFrame) onFrame();
    if (t < 1) { wgState.layoutAnim = requestAnimationFrame(frame); }
    else { wgState.layoutAnim = null; if (done) done(); }
  }
  wgState.layoutAnim = requestAnimationFrame(frame);
}

function wgApplyLayout() {
  const layout = document.getElementById('wg-layout').value;
  const st = document.getElementById('wg-status');
  const sel = document.getElementById('wg-layout').selectedOptions[0];
  const label = sel ? sel.text : layout;
  if (layout === 'force') {
    // 力导向：取消几何布局动画与固定位置，交由「运行布局」模拟
    if (wgState.layoutAnim) { cancelAnimationFrame(wgState.layoutAnim); wgState.layoutAnim = null; }
    if (wgState.nodes) wgState.nodes.forEach(n => { n.fx = null; n.fy = null; });
    if (wgState.canvasNodes) wgState.canvasNodes.forEach(n => { n.fx = null; n.fy = null; });
    if (wgState.running) wgStopLayout();
    if (st) st.textContent = '力导向布局：点击「▶ 运行布局」开始模拟。';
    return;
  }
  if (wgState.graph && wgState.renderer) {
    const g = wgState.graph;
    const ids = g.nodes();
    const nodes = ids.map(id => ({ id, degree: g.getNodeAttribute(id, 'degree') || 0 }));
    const edges = g.edges().map(e => { const ext = g.extremities(e); return { source: ext[0], target: ext[1] }; });
    const container = document.getElementById('webgl-canvas');
    const w = container.clientWidth || 1200, h = container.clientHeight || 800;
    // 起始坐标取 graph 当前值（动画中切换布局可自然接续）
    const startMap = {}; ids.forEach(id => { const a = g.getNodeAttributes(id); startMap[id] = { x: a.x || 0, y: a.y || 0 }; });
    if (!applyLayout(layout, nodes, edges, w, h, {})) return;
    const positions = {}; nodes.forEach(n => positions[n.id] = { x: n.x, y: n.y });
    if (wgState.running) wgStopLayout();
    if (st) st.textContent = '正在应用「' + label + '」布局…';
    wgRunAnim(startMap, positions, 1200,
      (id, x, y) => { g.setNodeAttribute(id, 'x', x); g.setNodeAttribute(id, 'y', y); },
      () => wgState.renderer.refresh(),
      () => {
        // 同步 d3 模拟节点状态并解除固定，保证「运行布局」从新位置自由模拟
        if (wgState.sim && wgState.nodes) {
          wgState.nodes.forEach(n => { const p = positions[n.id]; if (p) { n.x = p.x; n.y = p.y; n.fx = null; n.fy = null; } });
        }
        wgFit();
        if (st) st.textContent = '已应用「' + label + '」布局。';
      }
    );
  } else if (wgState.canvasNodes) {
    const nodes = wgState.canvasNodes;
    const edges = (wgState.canvasLinks || []).map(l => ({ source: l.source.id, target: l.target.id }));
    const cv = wgState.canvasCv;
    const w = cv.width || 1200, h = cv.height || 800;
    if (wgState.simCanvas) wgState.simCanvas.stop(); // 动画期间暂停力导向，避免坐标被模拟覆盖
    const startMap = {}; nodes.forEach(n => startMap[n.id] = { x: n.x, y: n.y });
    if (!applyLayout(layout, nodes, edges, w, h, {})) return;
    const positions = {}; nodes.forEach(n => positions[n.id] = { x: n.x, y: n.y });
    const byId = {}; nodes.forEach(n => byId[n.id] = n);
    if (st) st.textContent = '正在应用「' + label + '」布局…';
    wgRunAnim(startMap, positions, 1200,
      (id, x, y) => { const n = byId[id]; if (n) { n.x = x; n.y = y; } },
      () => { if (wgState.canvasRedraw) wgState.canvasRedraw(); },
      () => {
        nodes.forEach(n => { n.fx = null; n.fy = null; });
        if (wgState.canvasFit) wgState.canvasFit();
        if (st) st.textContent = '已应用「' + label + '」布局。';
      }
    );
  } else { return; }
}

function wgToggle() {
  if (!wgState.graph) return;
  // 用户主动启动力导向时，取消进行中的几何布局动画，避免 rAF 继续改写坐标
  if (wgState.layoutAnim) { cancelAnimationFrame(wgState.layoutAnim); wgState.layoutAnim = null; }
  if (wgState.running) { wgStopLayout(); return; }
  wgState.running = true;
  document.getElementById('wg-run').textContent = '⏸ 停止布局';
  const sim = wgState.sim;
  let ticks = 0; const maxTicks = 300; const perStep = 6;
  function step() {
    if (!wgState.running) return;
    try {
      for (let i = 0; i < perStep; i++) sim.tick();
      for (const n of wgState.nodes) {
        wgState.graph.setNodeAttribute(n.id, 'x', n.x);
        wgState.graph.setNodeAttribute(n.id, 'y', n.y);
      }
      if (wgState.renderer) wgState.renderer.refresh();
    } catch (err) {
      // 任意渲染异常都不应让循环静默卡死，且必须复位 running，保证「运行」按钮可再次使用
      wgStopLayout();
      try { if (wgState.renderer) wgState.renderer.getCamera().animatedReset(); } catch (e2) {}
      const st = document.getElementById('wg-status');
      if (st) st.textContent = '布局中断（渲染异常，已恢复视图并可重试）';
      return;
    }
    ticks += perStep;
    if (ticks < maxTicks && sim.alpha() > 0.02) {
      wgState.timer = setTimeout(step, 0);
    } else {
      wgStopLayout();
      wgFit();
      document.getElementById('wg-status').textContent += ' · 布局完成';
    }
  }
  step();
}

function wgStopLayout() {
  wgState.running = false;
  if (wgState.timer) { clearTimeout(wgState.timer); wgState.timer = null; }
  const btn = document.getElementById('wg-run'); if (btn) btn.textContent = '▶ 运行布局';
}

function wgFit() {
  if (wgState.renderer && wgState.graph) {
    // sigma 相机坐标系是归一化 [0,1]（图经 createNormalizationFunction 归一化到 [0,1]），
    // animatedReset 直接回到初始全图视图（等价于 {x:.5,y:.5,ratio:1}），可正确适配全图。
    wgState.renderer.getCamera().animatedReset();
  } else if (wgState.canvasFit) {
    wgState.canvasFit();
  }
}

function wgSearch() {
  const q = (document.getElementById('wg-search').value || '').trim();
  if (!q) return;
  if (wgState.graph) {
    const g = wgState.graph;
    let id = g.findNode(n => n === q);
    if (!id) id = g.findNode(n => n.indexOf(q) >= 0);
    if (!id) { document.getElementById('wg-status').textContent = `未找到「${q}」`; return; }
    // 节点原始坐标（graph 空间）必须经归一化才对应相机 [0,1] 坐标系，否则会偏到屏幕外
    const pos = wgState.renderer.normalizationFunction(g.getNodeAttributes(id));
    wgState.renderer.getCamera().animate({ x: pos.x, y: pos.y, ratio: 0.2 }, { duration: 600 });
    wgFocus(id);
  } else if (wgState.canvasNodes) {
    let node = wgState.canvasNodes.find(n => n.id === q);
    if (!node) node = wgState.canvasNodes.find(n => n.id.indexOf(q) >= 0);
    if (!node) { document.getElementById('wg-status').textContent = `未找到「${q}」`; return; }
    wgFocus(node.id);
    const cv = wgState.canvasCv, t = wgState.canvasTransform;
    t.k = 0.5; t.x = cv.width / 2 - node.x * t.k; t.y = cv.height / 2 - node.y * t.k;
    if (wgState.canvasRedraw) wgState.canvasRedraw();
  }
}

// Init
loadEntities(1);
