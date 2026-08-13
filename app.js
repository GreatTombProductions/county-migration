// County Migration Patterns — client app
// MD5-sharded detail data with top origin/destination counties
// Three search modes: county name, state browse, proximity

(function () {
  'use strict';

  const $ = (sel, ctx) => (ctx || document).querySelector(sel);
  const $$ = (sel, ctx) => [...(ctx || document).querySelectorAll(sel)];

  const DATA_BASE = 'data';

  // ── State ──
  let meta = null;
  let searchCache = {};
  let detailCache = {};
  let stateCache = {};
  let proxCache = {};
  let lastResults = [];
  let currentDetail = null;

  // ── Formatting helpers ──
  // Escape helper — all external strings (geocoder results, user input) pass
  // through this before touching innerHTML. Prevents injection via the
  // Nominatim display_name path.
  function esc(s) {
    if (s == null) return '';
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtNum(val) {
    if (val == null) return '—';
    return val.toLocaleString();
  }

  function fmtCompact(val) {
    if (val == null) return '—';
    const abs = Math.abs(val);
    if (abs >= 1000000) return (val / 1000000).toFixed(1) + 'M';
    if (abs >= 10000) return (val / 1000).toFixed(0) + 'K';
    if (abs >= 1000) return (val / 1000).toFixed(1) + 'K';
    return val.toString();
  }

  function fmtDollars(val) {
    if (val == null || val === 0) return '—';
    const abs = Math.abs(val);
    if (abs >= 1000000) return '$' + (val / 1000000).toFixed(1) + 'B';
    if (abs >= 1000) return '$' + (val / 1000).toFixed(1) + 'M';
    return '$' + val.toLocaleString() + 'K';
  }

  function netClass(val) {
    if (val > 0) return 'positive';
    if (val < 0) return 'negative';
    return '';
  }

  function netSign(val) {
    if (val > 0) return '+' + fmtCompact(val);
    if (val < 0) return '−' + fmtCompact(Math.abs(val));
    return '0';
  }

  // ── Init ──
  async function init() {
    try {
      const resp = await fetch(`${DATA_BASE}/meta.json`);
      meta = await resp.json();
      renderIntro();
      populateStates();
    } catch (e) {
      console.error('Failed to load meta:', e);
      $('#intro-stats').innerHTML = '<p>Loading data…</p>';
    }
  }

  function renderIntro() {
    if (!meta) return;
    const inflowStr = meta.totalInflowReturns ? meta.totalInflowReturns.toLocaleString() : '—';
    const outflowStr = meta.totalOutflowReturns ? meta.totalOutflowReturns.toLocaleString() : '—';
    $('#intro-stats').innerHTML = `
      <div style="display:flex;gap:24px;justify-content:center;flex-wrap:wrap;margin-bottom:12px;">
        <div><strong>${meta.counties ? meta.counties.toLocaleString() : '—'}</strong> counties</div>
        <div><strong style="color:#16a34a">${inflowStr}</strong> total inflow returns</div>
        <div><strong style="color:#dc2626">${outflowStr}</strong> total outflow returns</div>
      </div>
      <p>The IRS tracks county-to-county migration based on tax return address changes.
      These flows show where households moved <strong>from</strong> and <strong>to</strong> between the 2010 and 2011 tax years.
      Each "return" represents a household. Dollar amounts in thousands.
      Search by county name, browse by state, or find migration data near any address.</p>
      <p style="font-size:0.8rem;margin-top:6px;color:#999;">Note: Data covers 2010–2011, the most recent year for which the IRS published county-to-county migration flows in this format. More recent data is available only at the state level.</p>
    `;
  }

  async function populateStates() {
    try {
      const resp = await fetch(`${DATA_BASE}/states/_index.json`);
      const data = await resp.json();
      const sorted = Object.keys(data).sort();
      const sel = $('#state-select');
      sorted.forEach(s => {
        const info = data[s];
        const opt = document.createElement('option');
        opt.value = s;
        opt.textContent = `${info.name} (${info.countyCount} counties)`;
        sel.appendChild(opt);
      });
    } catch (e) {
      console.error('Failed to populate states:', e);
    }
  }

  // ── Tab switching ──
  $$('.tab').forEach(btn => {
    btn.addEventListener('click', () => {
      $$('.tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      $$('.search-panel').forEach(p => p.classList.remove('active'));
      $(`#${btn.dataset.tab}-search`).classList.add('active');
    });
  });

  // ── Name search ──
  let searchTimeout = null;
  $('#search-input').addEventListener('input', () => {
    clearTimeout(searchTimeout);
    const q = $('#search-input').value.trim();
    if (q.length < 1) {
      $('#search-results').innerHTML = '';
      return;
    }
    searchTimeout = setTimeout(() => doNameSearch(q), 150);
  });

  async function doNameSearch(q) {
    const first = q[0].toLowerCase();
    if (!/[a-z]/.test(first)) return;

    if (!searchCache[first]) {
      try {
        const resp = await fetch(`${DATA_BASE}/search/${first}.json`);
        searchCache[first] = await resp.json();
      } catch (e) {
        $('#search-results').innerHTML = '<p class="no-results">No results.</p>';
        return;
      }
    }

    const data = searchCache[first];
    const qLower = q.toLowerCase();
    let matches = data.filter(c =>
      c.county.toLowerCase().includes(qLower)
    );

    matches.sort((a, b) => {
      const aStarts = a.county.toLowerCase().startsWith(qLower);
      const bStarts = b.county.toLowerCase().startsWith(qLower);
      if (aStarts && !bStarts) return -1;
      if (!aStarts && bStarts) return 1;
      return a.county.localeCompare(b.county);
    });

    lastResults = matches.slice(0, 50);
    renderSearchResults(lastResults);
  }

  function renderSearchResults(results) {
    if (!results.length) {
      $('#search-results').innerHTML = '<p class="no-results">No counties found.</p>';
      return;
    }
    let html = '';
    results.forEach(c => {
      const net = c.net || 0;
      const cls = netClass(net);
      html += `<div class="result-item" data-fips="${c.fips}">
        <div class="left">
          <div class="name">${c.county}, ${c.state}</div>
        </div>
        <div class="right">
          <div class="migration ${cls}">${netSign(net)} net</div>
        </div>
      </div>`;
    });
    $('#search-results').innerHTML = html;

    $$('.result-item', $('#search-results')).forEach(card => {
      card.addEventListener('click', () => loadDetail(card.dataset.fips));
    });
  }

  // ── State browse ──
  $('#state-select').addEventListener('change', async () => {
    const state = $('#state-select').value;
    if (!state) {
      $('#state-results').innerHTML = '';
      return;
    }

    if (!stateCache[state]) {
      try {
        const resp = await fetch(`${DATA_BASE}/states/${state.toLowerCase()}.json`);
        stateCache[state] = await resp.json();
      } catch (e) {
        $('#state-results').innerHTML = '<p class="no-results">No data for this state.</p>';
        return;
      }
    }

    const data = stateCache[state];
    lastResults = data.counties;
    renderStateResults(data);
  });

  function renderStateResults(data) {
    let html = `<div class="state-header">
      <strong>${data.stateName}</strong>
      <div class="state-summary">${data.counties.length} counties · Net migration: <span style="color:${data.totalNet >= 0 ? '#16a34a' : '#dc2626'}">${netSign(data.totalNet)}</span> · Inflow: ${fmtCompact(data.totalInflow)} · Outflow: ${fmtCompact(data.totalOutflow)}</div>
    </div>`;

    if (!data.counties.length) {
      html += '<p class="no-results">No counties found.</p>';
      $('#state-results').innerHTML = html;
      return;
    }

    html += '<table class="state-county-table"><thead><tr><th>Rank</th><th>County</th><th class="num">Net</th><th class="num">Inflow</th><th class="num">Outflow</th></tr></thead><tbody>';
    data.counties.forEach((c, i) => {
      const cls = netClass(c.net);
      html += `<tr data-fips="${c.fips}">
        <td>${i + 1}</td>
        <td>${c.county}</td>
        <td class="num"><span class="migration ${cls}">${netSign(c.net)}</span></td>
        <td class="num">${fmtCompact(c.inflow)}</td>
        <td class="num">${fmtCompact(c.outflow)}</td>
      </tr>`;
    });
    html += '</tbody></table>';
    $('#state-results').innerHTML = html;

    $$('tr[data-fips]', $('#state-results')).forEach(row => {
      row.addEventListener('click', () => loadDetail(row.dataset.fips));
    });
  }

  // ── Proximity search ──
  $('#nearby-btn').addEventListener('click', doNearbySearch);
  $('#addr-input').addEventListener('keydown', e => {
    if (e.key === 'Enter') doNearbySearch();
  });

  async function doNearbySearch() {
    const addr = $('#addr-input').value.trim();
    if (!addr) return;

    $('#nearby-results').innerHTML = '<p class="loading">Geocoding address…</p>';

    try {
      const geoResp = await fetch(
        `https://nominatim.openstreetmap.org/search?format=json&q=${encodeURIComponent(addr)}&limit=1&countrycodes=us`
      );
      const geoData = await geoResp.json();
      if (!geoData.length) {
        $('#nearby-results').innerHTML = '<p class="no-results">Address not found. Try a city name or ZIP code.</p>';
        return;
      }

      const lat = parseFloat(geoData[0].lat);
      const lon = parseFloat(geoData[0].lon);
      const displayName = geoData[0].display_name;
      const radius = parseFloat($('#radius-select').value);

      $('#nearby-results').innerHTML = `<p class="loading">Searching within ${radius} miles of ${esc(displayName.split(',')[0])}…</p>`;

      // Load proximity files for all states
      const proxFiles = await getProxStateList();
      const allCounties = [];
      for (const state of proxFiles) {
        if (!proxCache[state]) {
          try {
            const resp = await fetch(`${DATA_BASE}/proximity/${state.toLowerCase()}.json`);
            proxCache[state] = await resp.json();
          } catch (e) { continue; }
        }
        for (const c of proxCache[state]) {
          const d = haversineKm(lat, lon, c.lat, c.lon);
          const dMi = d * 0.621371;
          if (dMi <= radius) {
            allCounties.push({ ...c, distance: dMi });
          }
        }
      }

      allCounties.sort((a, b) => a.distance - b.distance);
      lastResults = allCounties.slice(0, 50);
      renderProxResults(allCounties.slice(0, 50), displayName);
    } catch (e) {
      console.error(e);
      $('#nearby-results').innerHTML = '<p class="no-results">Search failed. Try again.</p>';
    }
  }

  async function getProxStateList() {
    // Use state index to get the list
    if (!stateCache._index) {
      try {
        const resp = await fetch(`${DATA_BASE}/states/_index.json`);
        stateCache._index = await resp.json();
      } catch (e) { return []; }
    }
    return Object.keys(stateCache._index);
  }

  function renderProxResults(results, addr) {
    if (!results.length) {
      $('#nearby-results').innerHTML = '<p class="no-results">No counties found within this radius.</p>';
      return;
    }
    let html = `<p style="color:var(--text-secondary);font-size:0.85rem;margin-bottom:8px;">Counties near ${esc(addr.split(',')[0])}:</p>`;
    results.forEach(c => {
      const cls = netClass(c.net);
      html += `<div class="result-item" data-fips="${esc(c.fips)}">
        <div class="left">
          <div class="name">${esc(c.county)}, ${esc(c.state)} <span style="color:var(--text-secondary);font-size:0.8rem;">${c.distance.toFixed(1)} mi</span></div>
        </div>
        <div class="right">
          <div class="migration ${cls}">${netSign(c.net)} net</div>
        </div>
      </div>`;
    });
    $('#nearby-results').innerHTML = html;

    $$('.result-item', $('#nearby-results')).forEach(card => {
      card.addEventListener('click', () => loadDetail(card.dataset.fips));
    });
  }

  function haversineKm(lat1, lon1, lat2, lon2) {
    const R = 6371;
    const dLat = (lat2 - lat1) * Math.PI / 180;
    const dLon = (lon2 - lon1) * Math.PI / 180;
    const a = Math.sin(dLat / 2) ** 2 +
      Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
      Math.sin(dLon / 2) ** 2;
    return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  // ── Detail loading ──
  async function loadDetail(fips) {
    const shard = md5Shard(fips);
    if (!detailCache[fips]) {
      if (!detailCache._shards) detailCache._shards = {};
      if (!detailCache._shards[shard]) {
        try {
          const resp = await fetch(`${DATA_BASE}/details/${shard}.json`);
          detailCache._shards[shard] = await resp.json();
        } catch (e) {
          console.error('Failed to load detail shard:', e);
          return;
        }
      }
      detailCache[fips] = detailCache._shards[shard][fips];
    }

    const d = detailCache[fips];
    if (!d) return;
    currentDetail = d;

    renderDetail(d);
    $('#intro').classList.add('hidden');
    $$('.search-panel').forEach(p => p.classList.add('hidden'));
    $('#detail').classList.remove('hidden');
    window.scrollTo(0, 0);
  }

  // ── MD5 (matches Python hashlib.md5) ──
  function md5Shard(key) {
    return md5hex(key).substring(0, 2);
  }

  function md5hex(str) {
    function rotl(x, n) { return (x << n) | (x >>> (32 - n)); }
    function add32(a, b) { return ((a + b) & 0xFFFFFFFF) >>> 0; }

    const bytes = new TextEncoder().encode(str);
    const len = bytes.length;

    const padded = new Uint8Array(((len + 8) >>> 6 << 6) + 64);
    padded.set(bytes);
    padded[len] = 0x80;
    const view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, (len * 8) % 0x100000000, true);
    view.setUint32(padded.length - 4, Math.floor(len * 8 / 0x100000000), true);

    let a = 0x67452301, b = 0xEFCDAB89, c = 0x98BADCFE, d = 0x10325476;

    const K = [];
    for (let i = 0; i < 64; i++) {
      K[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 0x100000000) >>> 0;
    }
    const S = [7,12,17,22, 7,12,17,22, 7,12,17,22, 7,12,17,22,
               5,9,14,20, 5,9,14,20, 5,9,14,20, 5,9,14,20,
               4,11,16,23, 4,11,16,23, 4,11,16,23, 4,11,16,23,
               6,10,15,21, 6,10,15,21, 6,10,15,21, 6,10,15,21];

    const words = new Uint32Array(padded.buffer);
    for (let i = 0; i < words.length; i += 16) {
      let A = a, B = b, C = c, D = d;
      for (let j = 0; j < 64; j++) {
        let F, g;
        if (j < 16) { F = (B & C) | (~B & D); g = j; }
        else if (j < 32) { F = (D & B) | (~D & C); g = (5 * j + 1) % 16; }
        else if (j < 48) { F = B ^ C ^ D; g = (3 * j + 5) % 16; }
        else { F = C ^ (B | ~D); g = (7 * j) % 16; }
        F = (F + A + K[j] + words[i + g]) >>> 0;
        A = D; D = C; C = B;
        B = (B + rotl(F, S[j])) >>> 0;
      }
      a = (a + A) >>> 0;
      b = (b + B) >>> 0;
      c = (c + C) >>> 0;
      d = (d + D) >>> 0;
    }

    function hex(v) { return ('00' + v.toString(16)).slice(-2); }
    const harr = new Uint8Array(16);
    const hview = new DataView(harr.buffer);
    hview.setUint32(0, a, true);
    hview.setUint32(4, b, true);
    hview.setUint32(8, c, true);
    hview.setUint32(12, d, true);
    return [...harr].map(b => hex(b)).join('');
  }

  // ── Detail rendering ──
  function renderDetail(d) {
    const topOrigins = d.topOrigins || [];
    const topDest = d.topDestinations || [];

    // Origin table
    let originsHTML = '';
    if (topOrigins.length > 0) {
      originsHTML = '<div class="flow-section"><h3>📍 Top Origins — Where People Moved From</h3><table class="flow-table"><thead><tr><th>Rank</th><th>County</th><th class="num">Returns</th><th class="num">People</th><th class="num">Avg AGI</th></tr></thead><tbody>';
      topOrigins.forEach((o, i) => {
        const avgAgi = o.returns > 0 ? Math.round(o.agi / o.returns) : 0;
        originsHTML += `<tr data-fips="${o.fips}" style="cursor:pointer">
          <td>${i + 1}</td>
          <td>${o.county}, ${o.state}</td>
          <td class="num">${fmtCompact(o.returns)}</td>
          <td class="num">${fmtCompact(o.exemptions)}</td>
          <td class="num">${fmtDollars(avgAgi)}</td>
        </tr>`;
      });
      originsHTML += '</tbody></table></div>';
    }

    // Destination table
    let destHTML = '';
    if (topDest.length > 0) {
      destHTML = '<div class="flow-section"><h3>🚀 Top Destinations — Where People Moved To</h3><table class="flow-table"><thead><tr><th>Rank</th><th>County</th><th class="num">Returns</th><th class="num">People</th><th class="num">Avg AGI</th></tr></thead><tbody>';
      topDest.forEach((o, i) => {
        const avgAgi = o.returns > 0 ? Math.round(o.agi / o.returns) : 0;
        destHTML += `<tr data-fips="${o.fips}" style="cursor:pointer">
          <td>${i + 1}</td>
          <td>${o.county}, ${o.state}</td>
          <td class="num">${fmtCompact(o.returns)}</td>
          <td class="num">${fmtCompact(o.exemptions)}</td>
          <td class="num">${fmtDollars(avgAgi)}</td>
        </tr>`;
      });
      destHTML += '</tbody></table></div>';
    }

    const net = d.net || 0;
    const netCls = netClass(net);
    const netStr = net > 0 ? '+' + fmtCompact(net) : fmtCompact(net);

    // Some counties have high non-migrant rates
    const totalFlow = (d.inflow || 0) + (d.outflow || 0);
    const churn = totalFlow > 0 ? 'Churn: ' + fmtCompact(totalFlow) + ' total moves' : '';

    let html = `
      <div class="detail-header">
        <h2>${d.county}, ${d.stateName}</h2>
        <div class="migration-summary">
          <div class="stat-card inflow">
            <div class="stat-value">${fmtCompact(d.inflow)}</div>
            <div class="stat-label">Inflow (moved in)</div>
          </div>
          <div class="stat-card outflow">
            <div class="stat-value">${fmtCompact(d.outflow)}</div>
            <div class="stat-label">Outflow (moved out)</div>
          </div>
          <div class="stat-card net">
            <div class="stat-value ${netCls}">${netStr}</div>
            <div class="stat-label">Net Migration</div>
          </div>
        </div>
        <p style="margin-top:12px;color:var(--text-secondary);font-size:0.85rem;">${churn}</p>
      </div>
      ${originsHTML}
      ${destHTML}
      <p style="color:var(--text-secondary);font-size:0.8rem;margin-top:24px;">Data: IRS Statistics of Income, 2010–2011 tax years. Returns = tax-filing households. AGI = Adjusted Gross Income in thousands. Only the top 15 origin and destination counties are shown. Click any county to see its migration patterns.</p>
    `;

    $('#detail-content').innerHTML = html;

    // Make origin/destination rows clickable
    $$('tr[data-fips]', $('#detail-content')).forEach(row => {
      row.addEventListener('click', (e) => {
        e.stopPropagation();
        loadDetail(row.dataset.fips);
      });
    });
  }

  // ── Back button ──
  $('#back-btn').addEventListener('click', () => {
    $('#detail').classList.add('hidden');
    $('#intro').classList.remove('hidden');
    const activeTab = $('.tab.active');
    if (activeTab) {
      $$('.search-panel').forEach(p => p.classList.remove('active'));
      const panelId = activeTab.dataset.tab + '-search';
      const panel = $('#' + panelId);
      if (panel) panel.classList.add('active');
    }
    window.scrollTo(0, 0);
  });

  // ── Keyboard shortcut for back ──
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('#detail.hidden')) {
      $('#back-btn').click();
    }
  });

  // ── Start ──
  init();
})();
