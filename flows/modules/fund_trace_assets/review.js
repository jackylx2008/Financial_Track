/* 金额全程使用 BigInt 最小货币单位；浏览器中的路径展开同样守恒。 */
(() => {
  'use strict';
  function cents(value) {
    const text = String(value || '0').replace(/,/g, '');
    const negative = text.startsWith('-');
    const parts = text.replace(/^[+-]/, '').split('.');
    const result = BigInt(parts[0] || '0') * 100n + BigInt((parts[1] || '').padEnd(2, '0').slice(0, 2));
    return negative ? -result : result;
  }
  function money(value) {
    let n = typeof value === 'bigint' ? value : cents(value);
    const sign = n < 0n ? '-' : ''; n = n < 0n ? -n : n;
    return sign + (n / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',') + '.' + (n % 100n).toString().padStart(2, '0');
  }
  function split(total, weights) {
    const denominator = weights.reduce((a, b) => a + b, 0n);
    if (total < 0n || total > denominator) throw Error('路径分配超出记录金额');
    if (!denominator) return weights.map(() => 0n);
    const result = weights.map(w => total * w / denominator);
    const order = weights.map((w, i) => ({i, remainder: total * w % denominator}));
    order.sort((a, b) => a.remainder === b.remainder ? a.i - b.i : a.remainder > b.remainder ? -1 : 1);
    const left = Number(total - result.reduce((a, b) => a + b, 0n));
    order.slice(0, left).forEach(x => result[x.i]++);
    return result;
  }
  function indexGraph(scenario) {
    const incoming = new Map(), outgoing = new Map(), rank = new Map();
    scenario.node_order.forEach((id, i) => rank.set(id, i));
    scenario.edges.forEach(edge => {
      if (!incoming.has(edge.target)) incoming.set(edge.target, []);
      if (!outgoing.has(edge.source)) outgoing.set(edge.source, []);
      incoming.get(edge.target).push(edge); outgoing.get(edge.source).push(edge);
    });
    return {incoming, outgoing, rank};
  }
  function projectGraph(nodes, scenario, focal, direction, index = indexGraph(scenario)) {
    const reverse = direction === 'upstream', work = new Map();
    const seeds = new Set(Array.isArray(focal) ? focal : [focal]);
    const amounts = new Map(), edges = new Map(), boundaries = new Map();
    seeds.forEach(id => { amounts.set(id, cents(nodes[id].amount));
      const initial = (reverse ? index.incoming : index.outgoing).get(id) || [];
      initial.forEach(e => work.set(e.edge_id, [[0n, cents(e.allocated_amount)]]));
      const initialTotal = initial.reduce((n, e) => n + cents(e.allocated_amount), 0n);
      if (initialTotal < cents(nodes[id].amount)) boundaries.set(id, cents(nodes[id].amount) - initialTotal);
    });
    const ordered = reverse ? scenario.node_order.slice().reverse() : scenario.node_order;
    for (const id of ordered) {
      if (seeds.has(id)) continue;
      const arrived = (reverse ? index.outgoing : index.incoming).get(id) || [];
      const value = arrived.reduce((n, edge) => n + intervalSize(work.get(edge.edge_id) || []), 0n);
      if (!value) continue;
      amounts.set(id, value);
      if (reverse) {
        if (!(index.incoming.get(id) || []).length) { boundaries.set(id, value); continue; }
        for (const edge of arrived) for (const route of scenario.routes[edge.edge_id] || []) {
          for (const [a, b] of work.get(edge.edge_id) || []) {
            const start = BigInt(route.output_start), left = a > start ? a : start, end = start + BigInt(route.length), right = b < end ? b : end;
            if (left < right) addInterval(work, route.input, BigInt(route.input_start) + left - start, BigInt(route.input_start) + right - start);
          }
        }
      } else {
        let mapped = 0n;
        for (const edge of index.outgoing.get(id) || []) for (const route of scenario.routes[edge.edge_id] || []) {
          for (const [a, b] of work.get(route.input) || []) {
            const start = BigInt(route.input_start), left = a > start ? a : start, end = start + BigInt(route.length), right = b < end ? b : end;
            if (left < right) { addInterval(work, edge.edge_id, BigInt(route.output_start) + left - start, BigInt(route.output_start) + right - start); mapped += right - left; }
          }
        }
        if (mapped < value) boundaries.set(id, value - mapped);
      }
    }
    work.forEach((ranges, id) => edges.set(id, intervalSize(ranges)));
    return {amounts, edges, boundaries, intervals: work};
  }
  function intervalSize(ranges) { return ranges.reduce((n, [a, b]) => n + b - a, 0n); }
  function addInterval(map, key, start, end) {
    const ranges = [...(map.get(key) || []), [start, end]].sort((a, b) => a[0] === b[0] ? 0 : a[0] < b[0] ? -1 : 1), merged = [];
    ranges.forEach(range => { const last = merged[merged.length - 1]; if (last && range[0] <= last[1]) { if (range[1] > last[1]) last[1] = range[1]; } else merged.push([...range]); }); map.set(key, merged);
  }
  function collapsePools(nodes, scenario, focus, index) {
    const labelled = new Map(), merged = new Map();
    for (const id of scenario.node_order) {
      const hidden = nodes[id].kind === 'pool_state';
      if (!hidden) {
        for (const edge of index.incoming.get(id) || []) for (const [a, b, source] of labelled.get(edge.edge_id) || []) {
          const key = `${source}|${id}|${edge.relation}`;
          if (!merged.has(key)) merged.set(key, {source, target: id, relation: edge.relation, evidence: edge.evidence, edge_id: key, value: 0n});
          merged.get(key).value += b - a;
        }
      }
      for (const edge of index.outgoing.get(id) || []) {
        const ranges = focus.get(edge.edge_id) || [];
        if (!ranges.length) continue;
        if (!hidden) { labelled.set(edge.edge_id, ranges.map(([a, b]) => [a, b, id])); continue; }
        const result = [];
        for (const route of scenario.routes[edge.edge_id] || []) for (const [a, b, source] of labelled.get(route.input) || []) {
          const start = BigInt(route.input_start), left = a > start ? a : start, end = start + BigInt(route.length), right = b < end ? b : end;
          if (left >= right) continue;
          const x = BigInt(route.output_start) + left - start, y = BigInt(route.output_start) + right - start;
          for (const [c, d] of ranges) { const low = x > c ? x : c, high = y < d ? y : d; if (low < high) result.push([low, high, source]); }
        }
        labelled.set(edge.edge_id, result);
      }
      for (const edge of index.incoming.get(id) || []) labelled.delete(edge.edge_id);
    }
    return [...merged.values()];
  }
  function displayOrder(ids, edges) {
    const incoming = new Map(ids.map(id => [id, 0])), following = new Map();
    edges.forEach(e => { incoming.set(e.target, incoming.get(e.target) + 1); if (!following.has(e.source)) following.set(e.source, []); following.get(e.source).push(e.target); });
    const result = ids.filter(id => incoming.get(id) === 0);
    for (let i = 0; i < result.length; i++) for (const child of following.get(result[i]) || []) { incoming.set(child, incoming.get(child) - 1); if (!incoming.get(child)) result.push(child); }
    if (result.length !== ids.length) throw Error('展示连接存在循环，请核对转账候选');
    return result;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {cents, money, split, indexGraph, projectGraph, collapsePools};
  if (typeof document === 'undefined') return;

  const data = TRACE_DATA, q = id => document.getElementById(id), nodes = data.nodes;
  const rows = data.event_ids.map(id => nodes[id]), labels = {proportional: '按比例分配', lifo: '最近入账优先', fifo: '先进先出'};
  const kindNames = {opening_balance: '期初资金', unknown_source: '来源缺口', balance_gap: '余额来源缺口', remaining_balance: '账户剩余', balance_adjustment: '未记录去向', deficit_settlement: '弥补负余额', transfer_fee: '转账差额'};
  const relationNames = {model_allocation: '模型分配', statement_pair: '双方流水对应', manual_confirmed: '人工确认', retained_balance: '账户剩余', balance_adjustment: '余额差额', deficit_settlement: '弥补负余额', transfer_fee: '人工确认的转账差额'};
  const indexes = Object.fromEntries(Object.entries(data.scenarios).map(([key, scenario]) => [key, indexGraph(scenario)]));
  const methods = ['proportional', 'lifo']; let current = null, currentChain = null, rowLimit = 200;
  const chains = data.chains, chainByEvent = new Map();
  chains.forEach(chain => chain.event_ids.forEach(id => chainByEvent.set(id, chain)));
  relationNames.transfer_candidate = '待确认互转（仅展示，不计入分配账本）';
  function el(tag, text, cls) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; }
  function svgEl(tag, attrs = {}) { const n = document.createElementNS('http://www.w3.org/2000/svg', tag); Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v)); return n; }
  function truncate(value, limit = 24) { const text = String(value || '—'); return text.length > limit ? text.slice(0, limit - 1) + '…' : text; }
  function dateLabel(item) { return item.date_precision === 'day' ? `${item.datetime.slice(0, 10)}（无时分秒）` : item.datetime || ''; }
  function title(item) { return kindNames[item.kind] || `${item.institution} ${item.account_tail || ''} ${item.direction === 'inflow' ? '转入' : '转出'}`; }
  function destinationKey(row) { return row.direction === 'outflow' ? row.party : `${row.institution} ${row.account_tail}`; }
  function addOptions(id, values) { values.forEach(value => { const o = el('option', value); o.value = value; q(id).append(o); }); }
  q('generated').textContent = `基准：${data.settings.cutoff || '未提供'} · 大额阈值 ${money(data.settings.threshold)} · 生成 ${data.generated_at}`;
  q('methodology').textContent = data.methodology;
  addOptions('institution', [...new Set(rows.map(r => r.institution))].sort());
  addOptions('currency', [...new Set(rows.map(r => r.currency_display))].sort());
  function render() {
    const text = q('search').value.trim().toLowerCase();
    const filtered = chains.filter(chain => chain.event_ids.some(id => { const r = nodes[id]; return (!text || JSON.stringify(r).toLowerCase().includes(text)) && (!q('direction').value || r.direction === q('direction').value) && (!q('institution').value || r.institution === q('institution').value) && (!q('currency').value || r.currency_display === q('currency').value); }));
    const mode = q('sort').value;
    filtered.sort((a, b) => {
      if (mode === 'time-desc') return b.start.localeCompare(a.start);
      if (mode === 'time-asc') return a.start.localeCompare(b.start);
      if (mode === 'destination') return destinationKey(nodes[a.event_ids.at(-1)]).localeCompare(destinationKey(nodes[b.event_ids.at(-1)]), 'zh-CN') || a.start.localeCompare(b.start);
      return cents(a.amount) === cents(b.amount) ? a.start.localeCompare(b.start) : cents(a.amount) > cents(b.amount) ? -1 : 1;
    });
    q('flowList').replaceChildren();
    filtered.slice(0, rowLimit).forEach((chain, i) => {
      const button = el('button', undefined, 'flow-item chain-item'); button.type = 'button'; button.onclick = () => show(chain.anchor_id);
      const head = el('div', undefined, 'chain-heading');
      head.append(el('strong', `资金链 ${i + 1} · ${chain.event_ids.length} 笔大额流水`), el('span', `链内最大单笔 ${money(chain.amount)} ${nodes[chain.anchor_id].currency_display}（不重复累加过账）`), el('span', `${chain.start} — ${chain.end}`));
      if (chain.pending_links) head.append(el('strong', `含 ${chain.pending_links} 处待确认连接`, 'warn'));
      button.append(head, chainDiagram(chain, false), el('span', '展开整条链 · 对比两种分配方案 · 查看各笔凭证')); q('flowList').append(button);
    });
    q('empty').hidden = filtered.length > 0; q('moreRows').hidden = filtered.length <= rowLimit;
    q('summary').textContent = `共 ${filtered.length.toLocaleString()} 条资金链（含 ${filtered.reduce((sum, c) => sum + c.event_ids.length, 0).toLocaleString()} 笔大额流水）；筛选命中一笔即保留整链。按最近入账优先的主要贡献关系分组，比例方案另行对照；小额流水仍参与计算。`;
  }
  function chainDiagram(chain, interactive) {
    const limit = interactive ? Number(q('nodeLimit').value) : 12;
    const ordered = displayOrder(chain.event_ids, chain.links), shown = ordered.slice(0, limit), visible = new Set(shown);
    const links = chain.links.filter(e => visible.has(e.source) && visible.has(e.target)), levels = new Map(), columns = new Map();
    shown.forEach(id => { const level = Math.max(-1, ...links.filter(e => e.target === id).map(e => levels.get(e.source))) + 1; levels.set(id, level); if (!columns.has(level)) columns.set(level, []); columns.get(level).push(id); });
    const height = Math.max(180, Math.max(...[...columns.values()].map(c => c.length)) * 140 + 30), width = Math.max(300, columns.size * 310);
    const box = el('div', undefined, 'chain-diagram'), svg = svgEl('svg', {viewBox: `0 0 ${width} ${height}`, width, height, role: 'img', 'aria-label': '资金链节点与连接'}), positions = new Map();
    const markerId = `chain-arrow-${chain.id}-${interactive ? 'detail' : 'list'}`, defs = svgEl('defs'), marker = svgEl('marker', {id: markerId, markerWidth: 9, markerHeight: 7, refX: 8, refY: 3.5, orient: 'auto'});
    marker.append(svgEl('path', {d: 'M0,0 L9,3.5 L0,7 Z', fill: '#6b91a7'})); defs.append(marker); svg.append(defs);
    columns.forEach((ids, level) => ids.forEach((id, row) => positions.set(id, {x: 15 + level * 310, y: 15 + row * 140})));
    links.forEach(edge => { const a = positions.get(edge.source), b = positions.get(edge.target), x1 = a.x + 220, x2 = b.x, y1 = a.y + 55, y2 = b.y + 55;
      const path = svgEl('path', {d: `M${x1},${y1} C${(x1+x2)/2},${y1} ${(x1+x2)/2},${y2} ${x2},${y2}`, class: `graph-edge ${edge.relation}`, 'marker-end': `url(#${markerId})`});
      const tip = svgEl('title'); tip.textContent = `${relationNames[edge.relation] || edge.relation} ${money(edge.allocated_amount)}`; path.append(tip); svg.append(path);
      const label = svgEl('text', {x: (x1+x2)/2, y: (y1+y2)/2 - 9, class: 'edge-label', 'text-anchor': 'middle'}); label.textContent = edge.relation === 'transfer_candidate' ? '待确认' : edge.relation === 'model_allocation' ? '资金分配' : '本人互转'; svg.append(label);
    });
    shown.forEach(id => { const n = nodes[id], p = positions.get(id), g = svgEl('g', {transform: `translate(${p.x} ${p.y})`, class: `chain-node graph-node ${n.direction}`, 'data-node-id': id}); g.append(svgEl('rect', {width: 220, height: 112, rx: 10}));
      [[title(n), 22], [`${money(n.amount)} ${n.currency_display}`, 46], [n.party, 70], [dateLabel(n), 94]].forEach(([value, y]) => { const t = svgEl('text', {x: 10, y}); t.textContent = truncate(value, 25); g.append(t); });
      if (interactive) { g.setAttribute('role', 'button'); g.setAttribute('tabindex', '0'); g.onclick = () => show(id); g.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); show(id); } }; }
      svg.append(g);
    });
    box.append(svg); if (shown.length < ordered.length) box.append(el('span', `显示 ${shown.length}/${ordered.length} 个节点，展开后可提高节点上限。`)); return box;
  }
  function openButton(id, label) { const b = el('button', label); b.type = 'button'; b.onclick = () => show(id); return b; }
  function renderAudit() {
    const scenario = data.scenarios.proportional;
    q('auditTitle').textContent = `余额差异 ${data.summary.balance_mismatches} 处 · 基准缺失 ${data.summary.accounts_missing_baseline} 个账户币种 · 本人转账待审核 ${data.pending_transfers.length} 对`;
    const box = q('auditBody');
    box.append(el('p', `基准文件：${data.opening_balance_source || '直接传入的基准'}；生成时间：${data.opening_balance_generated_at || '未记录'}`));
    for (const account of scenario.accounts) {
      const item = el('div', undefined, 'audit-item');
      item.append(el('strong', `${account.institution} · ${account.account_tail} · ${account.currency}`));
      item.append(el('div', `期初 ${account.opening_balance === null ? '未知' : money(account.opening_balance)} → 资料末尾 ${account.ending_balance === null ? '未知' : money(account.ending_balance)}；核对差异 ${account.issues} 处`));
      const notes = account.opening_evidence?.warnings || []; if (notes.length) item.append(el('p', notes.join('；'), 'warn'));
      box.append(item);
    }
    const mismatches = Object.values(scenario.analysis).filter(v => v.ledger.status === 'mismatch');
    const details = el('details'); details.append(el('summary', `查看 ${mismatches.length} 处余额差异`));
    mismatches.forEach(value => { const e = value.ledger, n = nodes[e.transaction_id]; const row = el('div', undefined, 'audit-item'); row.append(openButton(n.id, `${n.datetime} ${n.institution}`), el('span', `计算余额 ${money(e.calculated_balance)}；账单余额 ${money(e.statement_balance)}；差额 ${money(e.difference)} ${n.currency_display}`, 'warn')); details.append(row); });
    box.append(details);
    data.pending_transfers.forEach(pair => {
      const row = el('div', undefined, 'audit-item'); row.append(el('div', pair.reason, 'warn'));
      ['outflow_id', 'inflow_id'].forEach(key => { const n = nodes[pair[key]]; if (n) row.append(openButton(n.id, `${title(n)} ${n.datetime} ${money(n.amount)}`)); });
      row.append(el('span', (pair.evidence || []).join('；'))); box.append(row);
    });
    data.issues.forEach(issue => box.append(el('p', `${issue.reason} · ${issue.account_identity || issue.transaction_id || ''}`, 'warn')));
    const skipped = Object.entries(data.summary.skipped).map(([name, count]) => `${name} ${count}`).join('；');
    if (skipped) box.append(el('p', `未纳入流水：${skipped}`, 'hint'));
  }
  function sourceLinks(links) {
    const box = el('div');
    (links || []).forEach(item => { const a = el('a', `打开：${item.label}`); a.href = '#'; a.onclick = event => openSource(event, item.path, a); box.append(a); }); return box;
  }
  async function openSource(event, path, status) {
    event.preventDefault(); if (!/^https?:$/.test(location.protocol)) { status.textContent = '请从 GUI 打开页面后使用本机默认程序'; return; }
    const old = status.textContent; status.textContent = '正在打开…';
    try { const url = new URL('/open-source', location.origin); url.searchParams.set('path', path); url.searchParams.set('token', new URLSearchParams(location.search).get('token') || ''); const res = await fetch(url), result = await res.json(); if (!res.ok) throw Error(result.error || '打开失败'); status.textContent = old; }
    catch (error) { status.textContent = `打开失败：${error.message}`; }
  }
  function showDetail(id, method) {
    const item = nodes[id], box = q('nodeDetail'); box.replaceChildren(el('h3', title(item)));
    box.append(el('p', `${dateLabel(item)} · 原流水 ${money(item.amount)} ${item.currency_display} · ${item.party || ''}`));
    box.append(el('p', `摘要：${item.summary || '—'}；账户：${item.account_identity}`));
    if (item.boundary) box.append(el('p', item.boundary));
    if (item.warnings?.length) box.append(el('p', item.warnings.join('；'), 'warn'));
    for (const choice of methods) {
      const analysis = data.scenarios[choice].analysis[id]; if (!analysis) continue;
      box.append(el('p', `${labels[choice]}：来源未解释金额 ${money(analysis.unknown_amount)} ${item.currency_display}`));
    }
    const entry = data.scenarios[method || 'proportional'].analysis[id]?.ledger;
    if (entry) box.append(el('p', `交易前 ${entry.previous_balance === null ? '未知' : money(entry.previous_balance)}；计算余额 ${entry.calculated_balance === null ? '未知' : money(entry.calculated_balance)}；账单余额 ${entry.statement_balance === null ? '未提供' : money(entry.statement_balance)}；差额 ${entry.difference === null ? '未核对' : money(entry.difference)}`));
    box.append(el('p', `流水标识：${item.flow_hash_sha256 || item.baseline_record_sha256 || id}`, 'hint'));
    if (item.record_fingerprint_sha256) box.append(el('p', `归一化指纹：${item.record_fingerprint_sha256}`, 'hint'));
    box.append(sourceLinks(item.source_links));
    if (id !== current) box.append(openButton(id, '以此节点重新展开完整路径'));
  }
  function boundaryList(projection, heading, method) {
    const box = el('div', undefined, 'boundaries'); box.append(el('h4', heading));
    const list = [...projection.boundaries].sort((a, b) => a[1] === b[1] ? a[0].localeCompare(b[0]) : a[1] > b[1] ? -1 : 1);
    const total = list.reduce((value, [, part]) => value + part, 0n);
    box.append(el('p', `合计 ${money(total)} ${nodes[current].currency_display}（全部路径，含图中折叠部分）`, 'hint'));
    list.forEach(([id, value]) => {
      const n = nodes[id], row = el('div', undefined, 'boundary'), button = el('button', `${title(n)} · ${n.party || n.summary || ''}`);
      button.onclick = () => showDetail(id, method); row.append(button, el('strong', money(value))); box.append(row);
    }); return box;
  }
  function buildGraph(id, method) {
    const scenario = data.scenarios[method], rawIndex = indexes[method];
    const up = projectGraph(nodes, scenario, id, 'upstream', rawIndex), down = projectGraph(nodes, scenario, id, 'downstream', rawIndex);
    const focus = new Map(), amounts = new Map(), members = currentChain?.event_ids || [id];
    ['upstream', 'downstream'].forEach(direction => { const p = projectGraph(nodes, scenario, members, direction, rawIndex);
      p.intervals.forEach((ranges, edge) => ranges.forEach(([a, b]) => addInterval(focus, edge, a, b)));
    });
    scenario.edges.forEach(e => { const value = intervalSize(focus.get(e.edge_id) || []); if (value) { if (!amounts.has(e.source)) amounts.set(e.source, 0n); if (!amounts.has(e.target)) amounts.set(e.target, 0n); } });
    amounts.forEach((_, key) => { const incoming = (rawIndex.incoming.get(key) || []).reduce((n, e) => n + intervalSize(focus.get(e.edge_id) || []), 0n), outgoing = (rawIndex.outgoing.get(key) || []).reduce((n, e) => n + intervalSize(focus.get(e.edge_id) || []), 0n); amounts.set(key, incoming > outgoing ? incoming : outgoing); });
    members.forEach(key => amounts.set(key, cents(nodes[key].amount)));
    const virtual = collapsePools(nodes, scenario, focus, rawIndex);
    (currentChain?.links || []).filter(e => e.relation === 'transfer_candidate').forEach(e => virtual.push({...e, value: cents(e.allocated_amount)}));
    const full = new Set([...amounts.keys()].filter(key => nodes[key].kind !== 'pool_state'));
    const order = displayOrder([...full], virtual), index = indexGraph({node_order: order, edges: virtual});
    const weights = new Map(virtual.map(e => [e.edge_id, e.value]));
    const limit = Number(q('nodeLimit').value), depth = Number(q('depth').value), seeds = [id, ...members.filter(key => key !== id)].slice(0, limit), visible = new Set(seeds), queue = seeds.map(key => [key, 0]);
    for (let i = 0; i < queue.length; i++) {
      const [key, distance] = queue[i]; if (distance >= depth) continue;
      for (const edge of [...(index.incoming.get(key) || []), ...(index.outgoing.get(key) || [])]) {
        if (!weights.has(edge.edge_id)) continue; const next = edge.source === key ? edge.target : edge.source;
        if (!visible.has(next) && visible.size < limit) { visible.add(next); queue.push([next, distance + 1]); }
      }
    }
    const links = virtual.filter(e => visible.has(e.source) && visible.has(e.target));
    const levels = new Map(), columns = new Map();
    order.filter(key => visible.has(key)).forEach(key => {
      const parents = (index.incoming.get(key) || []).filter(e => visible.has(e.source) && weights.has(e.edge_id));
      const level = parents.length ? Math.max(...parents.map(e => levels.get(e.source) || 0)) + 1 : 0;
      levels.set(key, level); if (!columns.has(level)) columns.set(level, []); columns.get(level).push(key);
    });
    const width = Math.max(680, columns.size * 330 + 40), height = Math.max(430, Math.max(...[...columns.values()].map(c => c.length)) * 130 + 60);
    const section = el('section', undefined, 'scenario'); section.append(el('h3', labels[method]));
    section.append(el('div', `显示 ${visible.size} / ${full.size} 个相关节点${visible.size < full.size ? '，可提高深度或节点上限继续展开' : ''}。橙色虚线仅为待确认连接，不参与金额分配；下方组成汇总针对当前选中节点。`, 'scenario-note'));
    const canvas = el('div', undefined, 'trace-map'), svg = svgEl('svg', {viewBox: `0 0 ${width} ${height}`, width, height, role: 'img', 'aria-label': `${labels[method]}：上游资金来源与后续去向`});
    const defs = svgEl('defs'), marker = svgEl('marker', {id: `arrow-${method}`, markerWidth: 9, markerHeight: 7, refX: 8, refY: 3.5, orient: 'auto'});
    marker.append(svgEl('path', {d: 'M0,0 L9,3.5 L0,7 Z', fill: '#6b91a7'})); defs.append(marker); svg.append(defs);
    const positions = new Map(); columns.forEach((keys, level) => keys.forEach((key, i) => positions.set(key, {x: level * 330 + 35, y: 30 + i * 130 + (height - keys.length * 130 - 60) / 2})));
    links.forEach(e => {
      const a = positions.get(e.source), b = positions.get(e.target), x1 = a.x + 220, x2 = b.x, y1 = a.y + 49, y2 = b.y + 49;
      const path = svgEl('path', {d: `M${x1},${y1} C${(x1+x2)/2},${y1} ${(x1+x2)/2},${y2} ${x2},${y2}`, class: `graph-edge ${e.relation}`, 'marker-end': `url(#arrow-${method})`});
      const tip = svgEl('title'); tip.textContent = `${relationNames[e.relation] || e.relation}：${money(weights.get(e.edge_id))}；${(e.evidence || []).join('；')}`; path.append(tip); svg.append(path);
      const label = svgEl('text', {x: (x1+x2)/2, y: (y1+y2)/2 - 5, class: 'edge-label', 'text-anchor': 'middle'}); label.textContent = `${e.relation === 'transfer_candidate' ? '待确认 ' : ''}${money(weights.get(e.edge_id))}`; svg.append(label);
    });
    visible.forEach(key => {
      const item = nodes[key], p = positions.get(key), unknown = ['unknown_source','balance_gap','balance_adjustment'].includes(item.kind);
      const group = svgEl('g', {transform: `translate(${p.x} ${p.y})`, class: `graph-node ${unknown ? 'unknown' : item.direction || 'inflow'}${key === id ? ' selected' : ''}`, role: 'button', tabindex: 0}); group.append(svgEl('rect', {width: 220, height: 100, rx: 12}));
      [[title(item), 'node-title', 22], [`原额 ${money(item.amount)}`, 'node-money', 45], [`本链路 ${money(amounts.get(key) || 0n)}`, '', 66], [dateLabel(item) || item.party || '', '', 86]].forEach(([text, cls, y]) => { const t = svgEl('text', {x: 12, y, class: cls}); t.textContent = truncate(text, 25); group.append(t); });
      group.onclick = () => showDetail(key, method); group.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); showDetail(key, method); } }; svg.append(group);
    });
    canvas.append(svg); section.append(canvas, boundaryList(up, '选中节点的来源组成', method), boundaryList(down, '选中节点的后续去向与账户剩余', method));
    let scale = 1; const resize = () => { svg.style.width = `${width * scale}px`; svg.style.height = `${height * scale}px`; }; resize();
    canvas.addEventListener('wheel', event => { if (!event.ctrlKey) return; event.preventDefault(); const old = scale; scale = Math.max(0.25, Math.min(2.5, scale * (event.deltaY < 0 ? 1.1 : 0.9))); const x = event.clientX - canvas.getBoundingClientRect().left, y = event.clientY - canvas.getBoundingClientRect().top; const left = (canvas.scrollLeft + x) * scale / old - x, top = (canvas.scrollTop + y) * scale / old - y; resize(); canvas.scrollLeft = left; canvas.scrollTop = top; }, {passive: false});
    let drag = null; canvas.onpointerdown = event => { if (event.button || event.target.closest('.graph-node')) return; drag = [event.clientX, event.clientY, canvas.scrollLeft, canvas.scrollTop]; canvas.setPointerCapture(event.pointerId); }; canvas.onpointermove = event => { if (drag) { canvas.scrollLeft = drag[2] - event.clientX + drag[0]; canvas.scrollTop = drag[3] - event.clientY + drag[1]; } }; canvas.onpointerup = () => { drag = null; }; canvas.onpointercancel = () => { drag = null; };
    requestAnimationFrame(() => { const p = positions.get(id); canvas.scrollLeft = (p.x + 110) * scale - canvas.clientWidth / 2; canvas.scrollTop = p.y * scale - 150; });
    return section;
  }
  function show(id) {
    current = id; currentChain = chainByEvent.get(id) || null;
    q('modalTitle').textContent = `${currentChain ? `完整资金链 · ${currentChain.event_ids.length} 笔大额流水 · ` : ''}${title(nodes[id])} · ${money(nodes[id].amount)} ${nodes[id].currency_display}`;
    q('chainOverview').replaceChildren();
    if (currentChain) q('chainOverview').append(el('h3', '整链概览（点击节点查看该笔资金）'), el('p', '下图按最近入账优先的主要贡献关系分组；蓝色实线为凭证连接，灰色虚线为分配假设，橙色虚线待人工确认。'), chainDiagram(currentChain, true));
    q('comparison').replaceChildren(...methods.map(method => buildGraph(id, method)));
    showDetail(id, 'proportional'); if (!q('modal').open) q('modal').showModal();
  }
  ['search','direction','institution','currency','sort'].forEach(id => q(id).addEventListener(id === 'search' ? 'input' : 'change', () => { rowLimit = 200; render(); }));
  ['depth','nodeLimit'].forEach(id => q(id).onchange = () => { if (current) show(current); });
  q('moreRows').onclick = () => { rowLimit += 200; render(); }; q('close').onclick = () => q('modal').close();
  renderAudit(); render();
})();
