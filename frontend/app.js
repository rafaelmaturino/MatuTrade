/* ============================================================
   ROBÔ MARTINGALE PRO — dashboard client
   ============================================================ */
(() => {
  'use strict';

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  const S = {
    snapshot: null,
    markets: [],
    symbol: 'BTCUSDT',
    interval: '15',
    mode: 'paper',
    selected: new Set(),
    filter: '',
    showIndicators: true,
    candles: [],
    lastChartUpdate: 0,
    lastDealSignature: '',
    logs: [],
    config: null,
    wsOk: false,
    addSelection: new Set(),
    activeSymbols: [],
    external: [],
    externalTs: 0,
  };

  // ---------------------------------------------------------------- utils
  const fmt = {
    usd(v, d = 2) {
      const n = Number(v) || 0;
      return (n < 0 ? '-$' : '$') + Math.abs(n).toLocaleString('en-US', {
        minimumFractionDigits: d, maximumFractionDigits: d,
      });
    },
    price(v) {
      const n = Number(v) || 0;
      if (n >= 1000) return n.toLocaleString('en-US', { maximumFractionDigits: 2 });
      if (n >= 1) return n.toLocaleString('en-US', { maximumFractionDigits: 4 });
      if (n >= 0.01) return n.toFixed(5);
      return n.toPrecision(4);
    },
    pct(v, d = 2) {
      const n = Number(v) || 0;
      return (n > 0 ? '+' : '') + n.toFixed(d) + '%';
    },
    compact(v) {
      const n = Number(v) || 0;
      if (!n) return '—';
      const units = ['', 'K', 'M', 'B', 'T'];
      let i = 0, x = Math.abs(n);
      while (x >= 1000 && i < units.length - 1) { x /= 1000; i++; }
      return (n < 0 ? '-' : '') + x.toFixed(x >= 100 ? 0 : 1) + units[i];
    },
    time(iso) {
      if (!iso) return '—';
      const d = new Date(iso);
      return d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    },
    cls(v) { return v > 0 ? 'positive' : v < 0 ? 'negative' : 'neutral'; },
  };

  function toast(title, msg = '', kind = 'info', ms = 4200) {
    const el = h('div', { class: `toast ${kind}` }, h('b', { text: title }), msg ? h('span', { text: msg }) : null);
    $('#toasts').append(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transform = 'translateX(20px)';
      el.style.transition = 'all .3s';
      setTimeout(() => el.remove(), 320);
    }, ms);
  }

  /** Cria elementos DOM com segurança (sem innerHTML). */
  function h(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, val] of Object.entries(attrs || {})) {
      if (val === null || val === undefined || val === false) continue;
      if (key === 'class') node.className = val;
      else if (key === 'text') node.textContent = String(val);
      else if (key === 'dataset') Object.assign(node.dataset, val);
      else if (key.startsWith('on') && typeof val === 'function') node.addEventListener(key.slice(2).toLowerCase(), val);
      else node.setAttribute(key, String(val));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  const br = () => document.createElement('br');

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
    if (!res.ok) {
      let msg = data && (data.detail || data.message);
      if (Array.isArray(msg)) msg = msg.map((m) => m.msg || JSON.stringify(m)).join('; ');
      throw new Error(msg || `HTTP ${res.status}`);
    }
    return data;
  }

  // -------------------------------------------------------------- charts
  let chart, candleSeries, stUpSeries, stDownSeries;
  let equityChart, equitySeries;
  let btChart, btSeries;
  let priceLines = [];

  function chartReady() {
    return typeof window.LightweightCharts !== 'undefined';
  }

  function baseOptions() {
    const L = window.LightweightCharts;
    return {
      layout: {
        background: { type: L.ColorType.Solid, color: 'transparent' },
        textColor: '#8b93a7',
        fontFamily: "'JetBrains Mono', monospace",
        fontSize: 10,
      },
      grid: {
        vertLines: { color: 'rgba(255,255,255,0.035)' },
        horzLines: { color: 'rgba(255,255,255,0.035)' },
      },
      rightPriceScale: {
        borderColor: 'rgba(255,255,255,0.07)',
        scaleMargins: { top: 0.12, bottom: 0.12 },
      },
      timeScale: {
        borderColor: 'rgba(255,255,255,0.07)',
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 3,
        barSpacing: 7,
      },
      crosshair: {
        mode: L.CrosshairMode.Normal,
        vertLine: { color: 'rgba(139,147,167,0.35)', width: 1, style: L.LineStyle.Dashed, labelBackgroundColor: '#6d5efc' },
        horzLine: { color: 'rgba(139,147,167,0.35)', width: 1, style: L.LineStyle.Dashed, labelBackgroundColor: '#6d5efc' },
      },
      handleScale: { axisPressedMouseMove: true },
    };
  }

  function initCharts() {
    if (!chartReady()) {
      $('#chartFallback').classList.remove('hidden');
      $('#chart').style.display = 'none';
      return;
    }
    const L = window.LightweightCharts;

    chart = L.createChart($('#chart'), { ...baseOptions(), autoSize: true });
    candleSeries = chart.addCandlestickSeries({
      upColor: '#16d18a', downColor: '#ff4d6d',
      borderVisible: false, wickUpColor: '#16d18a', wickDownColor: '#ff4d6d',
      priceLineVisible: false, lastValueVisible: true,
    });
    stUpSeries = chart.addLineSeries({
      color: '#16d18a', lineWidth: 2, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });
    stDownSeries = chart.addLineSeries({
      color: '#ff4d6d', lineWidth: 2, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });

    equityChart = L.createChart($('#equityChart'), {
      ...baseOptions(),
      autoSize: true,
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.2, bottom: 0.1 } },
      timeScale: { visible: false },
      crosshair: { mode: L.CrosshairMode.Normal },
    });
    equitySeries = equityChart.addAreaSeries({
      lineColor: '#00e0ff',
      topColor: 'rgba(0,224,255,0.32)',
      bottomColor: 'rgba(0,224,255,0.01)',
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
    });
  }

  async function loadChart() {
    if (!chartReady() || !candleSeries) return;
    try {
      const res = await api(`/api/candles?symbol=${encodeURIComponent(S.symbol)}&interval=${S.interval}&limit=320`);
      S.candles = res.candles || [];
      candleSeries.setData(S.candles.map((c) => ({
        time: c.time, open: c.open, high: c.high, low: c.low, close: c.close,
      })));
      if (S.showIndicators) {
        const up = [];
        const down = [];
        let prevDir = null;
        for (const p of (res.supertrend || [])) {
          if (p.direction > 0) {
            up.push({ time: p.time, value: p.value });
            if (prevDir === -1) down.push({ time: p.time });
          } else {
            down.push({ time: p.time, value: p.value });
            if (prevDir === 1) up.push({ time: p.time });
          }
          prevDir = p.direction;
        }
        stUpSeries.setData(up);
        stDownSeries.setData(down);
      } else {
        stUpSeries.setData([]);
        stDownSeries.setData([]);
      }
      const total = S.candles.length;
      if (total > 2) chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, total - 110), to: total + 2 });
      await loadMarkers();
      renderDealLines();
    } catch (err) {
      toast('Gráfico', err.message, 'error');
    }
  }

  async function loadMarkers() {
    if (!candleSeries || !S.candles.length) return;
    try {
      const res = await api(`/api/trades?symbol=${encodeURIComponent(S.symbol)}&limit=80`);
      const first = S.candles[0].time;
      const markers = [];
      for (const t of (res.trades || []).reverse()) {
        const time = Math.floor(Date.parse(t.ts) / 1000);
        if (!Number.isFinite(time) || time < first) continue;
        if (t.kind === 'base') {
          markers.push({
            time,
            position: t.side === 'long' ? 'belowBar' : 'aboveBar',
            color: t.side === 'long' ? '#16d18a' : '#ff4d6d',
            shape: t.side === 'long' ? 'arrowUp' : 'arrowDown',
            text: t.side === 'long' ? 'BUY' : 'SELL',
          });
        } else if (t.kind === 'safety') {
          markers.push({ time, position: 'belowBar', color: '#ffb020', shape: 'circle', text: 'DCA' });
        } else if (t.kind === 'close') {
          markers.push({
            time,
            position: t.pnl >= 0 ? 'aboveBar' : 'belowBar',
            color: t.pnl >= 0 ? '#16d18a' : '#ff4d6d',
            shape: 'square',
            text: (t.pnl >= 0 ? '+' : '') + Number(t.pnl).toFixed(1),
          });
        }
      }
      markerCache = markers.sort((a, b) => a.time - b.time);
      candleSeries.setMarkers(markerCache);
    } catch { /* silencioso */ }
  }
  let markerCache = [];

  function clearLines() {
    for (const l of priceLines) {
      try { candleSeries.removePriceLine(l); } catch { /* ignore */ }
    }
    priceLines = [];
  }

  function addLine(price, color, title, style) {
    if (!Number.isFinite(price) || price <= 0) return;
    const L = window.LightweightCharts;
    priceLines.push(candleSeries.createPriceLine({
      price, color, lineWidth: 1,
      lineStyle: style ?? L.LineStyle.Dashed,
      axisLabelVisible: true, title,
    }));
  }

  function renderDealLines() {
    if (!candleSeries || !S.snapshot) return;
    const deal = (S.snapshot.deals || []).find((d) => d.symbol === S.symbol);
    const sig = deal ? `${deal.id}:${deal.avg_price}:${deal.take_profit_price}:${deal.stop_loss_price}:${deal.next_safety_price}:${deal.trailing_stop_price}` : 'none';
    if (sig === S.lastDealSignature) return;
    S.lastDealSignature = sig;
    clearLines();
    if (!deal) { candleSeries.setMarkers(markerCache); return; }
    addLine(deal.avg_price, '#6d5efc', 'AVG');
    addLine(deal.take_profit_price, '#16d18a', 'TP');
    if (deal.stop_loss_price) addLine(deal.stop_loss_price, '#ff4d6d', 'SL');
    if (deal.next_safety_price) addLine(deal.next_safety_price, '#ffb020', 'DCA', window.LightweightCharts.LineStyle.Dotted);
    if (deal.trailing_stop_price) addLine(deal.trailing_stop_price, '#00e0ff', 'TRAIL', window.LightweightCharts.LineStyle.Solid);
  }

  function updateLiveCandle() {
    if (!candleSeries || !S.candles.length || !S.snapshot) return;
    const price = S.snapshot.prices?.[S.symbol];
    if (!price) return;
    const now = Date.now();
    if (now - S.lastChartUpdate < 1200) return;
    S.lastChartUpdate = now;
    const last = { ...S.candles[S.candles.length - 1] };
    last.close = price;
    last.high = Math.max(last.high, price);
    last.low = Math.min(last.low, price);
    S.candles[S.candles.length - 1] = last;
    try {
      candleSeries.update({ time: last.time, open: last.open, high: last.high, low: last.low, close: last.close });
    } catch { /* ignore */ }
  }

  async function loadEquity() {
    if (!equitySeries) return;
    try {
      const res = await api('/api/equity?limit=1500');
      const rows = res.history || [];
      if (!rows.length) return;
      const data = rows.map((r) => ({
        time: Math.floor(Date.parse(r.ts) / 1000),
        value: Number(r.equity),
      })).filter((d) => Number.isFinite(d.time));
      const dedup = [];
      let prev = -1;
      for (const d of data) if (d.time !== prev) { dedup.push(d); prev = d.time; }
      equitySeries.setData(dedup);
      equityChart.timeScale().fitContent();
    } catch { /* ignore */ }
  }

  async function loadBtChart(points, times) {
    if (!chartReady()) return;
    if (!btChart) {
      btChart = window.LightweightCharts.createChart($('#btChart'), {
        ...baseOptions(), autoSize: true,
        rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.15, bottom: 0.1 } },
        timeScale: { visible: false },
      });
      btSeries = btChart.addAreaSeries({
        lineColor: '#16d18a', topColor: 'rgba(22,209,138,0.3)',
        bottomColor: 'rgba(22,209,138,0.01)', lineWidth: 2,
        priceLineVisible: false, lastValueVisible: true,
      });
    }
    const data = points.map((v, i) => ({ time: times[i], value: v })).filter((d) => d.time);
    const dedup = [];
    let prev = -1;
    for (const d of data) if (d.time !== prev) { dedup.push(d); prev = d.time; }
    btSeries.setData(dedup);
    btChart.timeScale().fitContent();
  }

  // -------------------------------------------------------------- markets
  async function loadMarkets(force = false) {
    try {
      const res = await api(`/api/markets${force ? '?force=true' : ''}`);
      S.markets = res.markets || [];
      renderMarkets();
      renderSymbolPicker();
    } catch (err) {
      toast('Mercados', err.message, 'error');
    }
  }

  function drawSpark(canvas, values, up) {
    if (!canvas || !values || values.length < 2) return;
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 46;
    const h = canvas.clientHeight || 20;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const color = up ? '#16d18a' : '#ff4d6d';
    ctx.beginPath();
    values.forEach((v, i) => {
      const x = (i / (values.length - 1)) * w;
      const y = h - 2 - ((v - min) / span) * (h - 4);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    ctx.lineJoin = 'round';
    ctx.stroke();
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, up ? 'rgba(22,209,138,0.28)' : 'rgba(255,77,109,0.28)');
    grad.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = grad;
    ctx.fill();
  }

  function marketPrice(m) {
    const live = S.snapshot?.prices?.[m.bybit_symbol];
    return live && live > 0 ? live : m.price;
  }

  function marketChange(m) {
    return Number(m.change_24h) || 0;
  }

  function renderMarkets() {
    const list = $('#marketList');
    const rows = S.markets.filter((m) => {
      if (!S.filter) return true;
      const q = S.filter.toLowerCase();
      return m.symbol.toLowerCase().includes(q) || (m.name || '').toLowerCase().includes(q);
    });
    list.replaceChildren();
    if (!rows.length) {
      list.append(h('div', { class: 'empty-state' }, h('p', { text: 'Nenhum ativo encontrado' })));
      return;
    }
    for (const m of rows) {
      const price = marketPrice(m);
      const change = marketChange(m);
      const icon = m.image
        ? h('img', { src: m.image, alt: '', loading: 'lazy' })
        : h('span', { class: 'coin-placeholder', text: m.symbol.slice(0, 2) });
      if (m.image) icon.addEventListener('error', () => icon.remove());
      const row = h('div', {
        class: 'market-row' + (m.bybit_symbol === S.symbol ? ' active' : ''),
        dataset: { sym: m.bybit_symbol },
      },
        h('span', { class: 'rank', text: m.rank }),
        icon,
        h('div', { class: 'm-symbol' },
          h('b', { text: m.symbol }),
          h('small', { text: m.name || '' }),
        ),
        h('canvas', { class: 'spark' }),
        h('div', { class: 'm-price' },
          h('b', { dataset: { price: '1' }, text: price ? fmt.price(price) : '—' }),
          h('span', {
            class: fmt.cls(change),
            dataset: { change: '1' },
            text: change ? fmt.pct(change) : '—',
          }),
        ),
      );
      row.addEventListener('click', () => selectSymbol(m.bybit_symbol));
      list.append(row);
      drawSpark(row.querySelector('canvas'), m.sparkline, change >= 0);
    }
    updateMarketPrices();
  }

  function updateMarketPrices() {
    if (!S.snapshot) return;
    for (const row of $$('#marketList .market-row')) {
      const sym = row.dataset.sym;
      const price = S.snapshot.prices?.[sym];
      const m = S.markets.find((x) => x.bybit_symbol === sym);
      if (price && m) {
        const p = row.querySelector('[data-price]');
        if (p) p.textContent = fmt.price(price);
        const ch = row.querySelector('[data-change]');
        if (ch) {
          ch.textContent = fmt.pct(marketChange(m));
          ch.className = fmt.cls(marketChange(m));
        }
      }
    }
  }

  function selectSymbol(sym) {
    S.symbol = sym;
    S.lastDealSignature = '';
    $('#chartSymbol').textContent = sym;
    for (const row of $$('#marketList .market-row')) {
      row.classList.toggle('active', row.dataset.sym === sym);
    }
    loadChart();
    if (S.snapshot) renderChartHeader(S.snapshot);
  }

  function renderChartHeader(snap) {
    const m = S.markets.find((x) => x.bybit_symbol === S.symbol);
    const price = snap.prices?.[S.symbol] ?? (m ? m.price : 0);
    $('#chartSymbol').textContent = S.symbol;
    $('#chartPrice').textContent = price ? '$' + fmt.price(price) : '—';
    const change = m ? marketChange(m) : 0;
    const el = $('#chartChange');
    el.textContent = fmt.pct(change);
    el.className = 'change pill ' + (change >= 0 ? 'green' : 'red');
  }

  // ------------------------------------------------------------- snapshot
  function applySnapshot(snap) {
    S.snapshot = snap;
    renderKPIs(snap);
    renderDeals(snap);
    renderRisk(snap);
    renderEngine(snap);
    renderActiveSymbols(snap);
    renderChartHeader(snap);
    updateMarketPrices();
    updateLiveCandle();
    renderDealLines();
    updateControls(snap.state);
    pollExternal();
  }

  function renderKPIs(snap) {
    const p = snap.portfolio || {};
    const st = snap.stats || {};
    $('#kpiEquity').textContent = fmt.usd(p.equity);
    $('#kpiBalance').textContent = `saldo ${fmt.usd(p.balance)}`;
    const un = Number(p.unrealized) || 0;
    $('#kpiUnrealized').textContent = (un >= 0 ? '+' : '') + fmt.usd(un);
    $('#kpiUnrealized').className = 'mono ' + fmt.cls(un);
    $('#kpiExposure').textContent = `exposição ${(p.exposure_pct || 0).toFixed(0)}%`;
    const today = Number(p.realized_today) || 0;
    $('#kpiToday').textContent = (today >= 0 ? '+' : '') + fmt.usd(today);
    $('#kpiToday').className = 'mono ' + fmt.cls(today);
    $('#kpiRealized').textContent = `total ${fmt.usd(p.realized_total)}`;
    $('#kpiWinrate').textContent = `${(st.win_rate || 0).toFixed(1)}%`;
    $('#kpiDeals').textContent = `${st.closed_deals || 0} deals · PF ${Number(st.profit_factor || 0).toFixed(2)}`;
    const dd = Number(p.drawdown_pct) || 0;
    $('#kpiDD').textContent = dd.toFixed(2) + '%';
    $('#kpiDD').className = 'mono ' + (dd > 10 ? 'negative' : dd > 5 ? 'neutral' : 'positive');
    $('#kpiPeak').textContent = `pico ${fmt.usd(p.peak_equity)}`;

    $('#modeLabel').textContent = (snap.state?.mode || 'paper').toUpperCase();
    $('#feedLabel').textContent = snap.feed === 'ws' ? 'ws live' : snap.feed;
  }

  function updateControls(state) {
    const running = !!state?.running;
    $('#btnStart').disabled = running;
    $('#btnStop').disabled = !running;
    $('#liveDot').classList.toggle('on', running);
    $('#connLabel').textContent = S.wsOk ? (running ? 'online' : 'standby') : 'offline';
  }

  let _dealsSig = '';

  function dealSignature(deals, external) {
    return JSON.stringify({
      d: deals.map((d) => [
        d.id, d.symbol, d.side, d.leverage, d.safety_filled, d.avg_price,
        d.take_profit_price, d.stop_loss_price, d.next_safety_price, d.qty, d.cost, d.take_profit_pct,
      ]),
      e: (external || []).map((p) => [p.symbol, p.side, p.size]),
    });
  }

  /** Atualiza apenas os valores que mudam a cada tick (sem recriar os botões). */
  function updateDealLive(snap) {
    const list = $('#dealList');
    for (const card of list.querySelectorAll('.deal-card[data-sym]')) {
      const d = (snap.deals || []).find((x) => x.symbol === card.dataset.sym);
      if (!d) continue;
      const price = snap.prices?.[d.symbol] || d.avg_price;
      const pnl = Number(d.unrealized_pnl) || 0;
      const pnlEl = card.querySelector('[data-pnl]');
      if (pnlEl) {
        pnlEl.textContent = (pnl >= 0 ? '+' : '') + fmt.usd(pnl);
        pnlEl.className = 'deal-pnl ' + fmt.cls(pnl);
      }
      const tpProg = Math.max(0, Math.min(1,
        Math.abs(price - d.avg_price) / Math.abs(d.take_profit_price - d.avg_price || 1))) * 100;
      const fill = card.querySelector('[data-tp-fill]');
      if (fill) fill.style.width = tpProg.toFixed(0) + '%';
      const foot = card.querySelector('[data-tp-foot]');
      if (foot) foot.textContent = `alvo ${(d.take_profit_pct || 0).toFixed(2)}% · ${tpProg.toFixed(0)}%`;
    }
  }

  function renderDeals(snap) {
    const list = $('#dealList');
    const deals = snap.deals || [];
    const sig = dealSignature(deals, S.external);
    if (sig === _dealsSig) {
      updateDealLive(snap);
      return;
    }
    _dealsSig = sig;
    const prevScroll = list.scrollTop; // não "pula" para o topo a cada snapshot
    $('#dealsCount').textContent = deals.length;
    if (!deals.length) {
      list.replaceChildren(
        h('div', { class: 'empty-state' },
          h('svg', { viewBox: '0 0 24 24', width: '28', height: '28' },
            h('path', { d: 'M3 3h18v18H3z', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4' }),
            h('path', { d: 'M3 12h18M12 3v18', stroke: 'currentColor', 'stroke-width': '1.4', opacity: '.4' }),
          ),
          h('p', { text: 'Nenhuma posição aberta' }),
          h('small', { text: 'Inicie o robô para começar' }),
        ),
      );
      return;
    }
    const maxSo = snap.strategy?.max_safety_orders ?? 0;
    const maxTp = snap.strategy?.take_profit_pct ?? 1;
    const cards = [];
    if (S.external.length) {
      cards.push(h('div', { class: 'orphan-box' },
        h('div', { class: 'orphan-head', text: `${S.external.length} posição(ões) na Bybit fora do robô` }),
        ...S.external.map((p) => h('div', { class: 'orphan-row' },
          h('span', { class: 'orphan-info' },
            h('b', { text: p.symbol }),
            ` ${p.side} ${p.size}`,
            h('span', { class: fmt.cls(p.unrealized_pnl), text: ` ${fmt.usd(p.unrealized_pnl)}` }),
          ),
          h('button', {
            class: 'btn tiny ghost danger', text: 'Fechar',
            onclick: () => closeExternal(p.symbol),
          }),
        )),
      ));
    }
    cards.push(...deals.map((d) => {
      const price = snap.prices?.[d.symbol] || d.avg_price;
      const pnl = Number(d.unrealized_pnl) || 0;
      const tpProg = Math.max(0, Math.min(1, Math.abs(price - d.avg_price) / Math.abs(d.take_profit_price - d.avg_price || 1))) * 100;
      const soProg = maxSo > 0 ? (d.safety_filled / maxSo) * 100 : 0;
      const stat = (label, value, cls) => h('span', {}, label + ' ', h('b', { class: cls || '', text: value }));
      return h('div', { class: 'deal-card', dataset: { sym: d.symbol } },
        h('div', { class: 'deal-top' },
          h('span', { class: 'sym', text: d.symbol }),
          h('span', { class: `side-tag ${d.side}`, text: `${d.side.toUpperCase()} · ${d.leverage}x` }),
          h('span', {
            class: `deal-pnl ${fmt.cls(pnl)}`,
            dataset: { pnl: '1' },
            text: (pnl >= 0 ? '+' : '') + fmt.usd(pnl),
          }),
        ),
        h('div', { class: 'deal-grid' },
          stat('Preço médio', fmt.price(d.avg_price)),
          stat('Qtd', fmt.price(d.qty)),
          stat('TP', fmt.price(d.take_profit_price), 'positive'),
          stat('SL', d.stop_loss_price ? fmt.price(d.stop_loss_price) : '—', 'negative'),
          stat('Próx. DCA', d.next_safety_price ? fmt.price(d.next_safety_price) : '—'),
          stat('Notional', fmt.usd(d.cost)),
        ),
        h('div', { class: 'deal-progress' }, h('span', { class: 'tp-fill', dataset: { tpFill: '1' }, style: `width:${tpProg.toFixed(0)}%` })),
        h('div', { class: 'deal-foot' },
          h('span', { dataset: { tpFoot: '1' }, text: `alvo ${(d.take_profit_pct || maxTp).toFixed(2)}% · ${tpProg.toFixed(0)}%` }),
          h('span', {}, 'DCA ', h('b', { text: `${d.safety_filled}/${maxSo}` })),
        ),
        h('div', { class: 'deal-progress', style: 'margin-top:4px' },
          h('span', { class: 'so-fill', style: `width:${soProg.toFixed(0)}%` })),
        h('div', { class: 'deal-actions' },
          h('button', {
            class: 'btn tiny ghost danger', text: 'Fechar',
            onclick: (e) => { e.stopPropagation(); closeDeal(d.symbol); },
          }),
          h('button', {
            class: 'btn tiny ghost', text: 'Trocar ativo',
            onclick: (e) => { e.stopPropagation(); swapDeal(d.symbol); },
          }),
        ),
      );
    }));
    list.replaceChildren(...cards);
    list.scrollTop = prevScroll;
  }


  // ------------------------------------------------------- ativos do robô
  function chipGrid(box, markets, selected, onToggle) {
    if (!markets.length) {
      box.replaceChildren(h('div', { class: 'empty-state small' }, h('p', { text: 'Nenhum ativo disponível' })));
      return;
    }
    box.replaceChildren(...markets.map((m) => {
      const sel = selected.has(m.bybit_symbol);
      const icon = m.image ? h('img', { src: m.image, alt: '', loading: 'lazy' }) : null;
      if (icon) icon.addEventListener('error', () => icon.remove());
      const chip = h('div', { class: `sym-chip ${sel ? 'selected' : ''}`, dataset: { sym: m.bybit_symbol } },
        icon, h('span', { text: m.symbol }), h('span', { class: 'chk', text: '✓' }));
      chip.addEventListener('click', () => onToggle(m.bybit_symbol, chip, selected));
      return chip;
    }));
  }

  let _activeSig = '';

  function renderActiveSymbols(snap) {
    const list = $('#activeSymbols');
    const active = snap.state?.symbols || [];
    const deals = snap.deals || [];
    const sig = JSON.stringify([snap.state?.running, active, deals.map((d) => d.symbol).sort()]);
    if (sig === _activeSig) return;
    _activeSig = sig;
    const prevScroll = list.scrollTop;
    const max = snap.risk_config?.max_open_deals ?? 0;
    S.activeSymbols = active;
    $('#activeCount').textContent = active.length;
    $('#activeHint').textContent = `Posições abertas ${deals.length}/${max}`;
    $('#btnAddSymbol').disabled = !snap.state?.running;
    $('#btnManageSymbols').disabled = !snap.state?.running;

    if (!snap.state?.running) {
      list.replaceChildren(h('div', { class: 'empty-state small' }, h('p', { text: 'Inicie o robô para gerenciar' })));
      return;
    }
    if (!active.length) {
      list.replaceChildren(h('div', { class: 'empty-state small' }, h('p', { text: 'Nenhum ativo no robô' })));
      return;
    }
    const chips = active.map((sym) => {
      const hasDeal = deals.some((d) => d.symbol === sym);
      return h('div', { class: `active-chip ${hasDeal ? 'has-deal' : ''}`, dataset: { sym } },
        h('span', { class: 'a-dot' + (hasDeal ? ' live' : '') }),
        h('button', { class: 'a-sym', title: 'Ver gráfico', text: sym.replace('USDT', ''), onclick: () => selectSymbol(sym) }),
        h('button', {
          class: 'a-x', title: hasDeal ? 'Fechar posição e remover' : 'Remover do robô', text: '×',
          onclick: (e) => { e.stopPropagation(); removeSymbol(sym, hasDeal); },
        }),
      );
    });
    list.replaceChildren(...chips);
    list.scrollTop = prevScroll;
  }

  async function pollExternal() {
    const snap = S.snapshot;
    if (!snap?.state?.running || snap.state.mode === 'paper') {
      S.external = [];
      return;
    }
    if (Date.now() - S.externalTs < 8000) return;
    S.externalTs = Date.now();
    try {
      const res = await api('/api/positions/external');
      S.external = res.positions || [];
    } catch {
      S.external = [];
    }
  }

  function closeExternal(sym) {
    askConfirm(
      'Fechar posição externa',
      `A posição de ${sym} existe na Bybit mas não é gerida pelo robô. Fechar a mercado?`,
      async () => {
        try {
          await api(`/api/positions/${encodeURIComponent(sym)}/close`, { method: 'POST' });
          S.external = S.external.filter((p) => p.symbol !== sym);
          toast('Posição externa fechada', sym, 'success');
          S.externalTs = 0;
        } catch (err) {
          toast('Falha ao fechar', err.message, 'error', 7000);
        }
      },
    );
  }

  function closeDeal(sym) {
    const running = !!S.snapshot?.state?.running;
    askConfirm(
      'Fechar posição',
      running
        ? `Fechar ${sym} a mercado e REMOVER o ativo do robô? Assim ele não reabre sozinho (você pode adicionar de novo depois em "Ativos do robô").`
        : `Fechar ${sym} a mercado?`,
      async () => {
        try {
          if (running) {
            await api('/api/bot/symbols', {
              method: 'POST',
              body: JSON.stringify({ remove: [sym], close_removed: true }),
            });
            toast('Posição fechada', `${sym} · ativo removido do robô`, 'success');
          } else {
            await api(`/api/deals/${encodeURIComponent(sym)}/close`, { method: 'POST' });
            toast('Posição fechada', sym, 'success');
          }
        } catch (err) {
          toast('Falha ao fechar', err.message, 'error', 9000);
        }
      },
    );
  }

  function swapDeal(sym) {
    const running = !!S.snapshot?.state?.running;
    askConfirm(
      'Trocar ativo',
      running
        ? `Fechar ${sym} a mercado e remover do robô para escolher outro ativo?`
        : `Fechar ${sym} a mercado? (o robô está parado)`,
      async () => {
        try {
          if (running) {
            await api('/api/bot/symbols', {
              method: 'POST',
              body: JSON.stringify({ remove: [sym], close_removed: true }),
            });
          } else {
            await api(`/api/deals/${encodeURIComponent(sym)}/close`, { method: 'POST' });
          }
          toast('Posição fechada', 'Escolha o novo ativo', 'success');
          if (running) setTimeout(() => openAddSymbolModal(), 400);
        } catch (err) {
          toast('Falha na troca', err.message, 'error', 9000);
        }
      },
    );
  }

  function removeSymbol(sym, hasDeal) {
    askConfirm(
      hasDeal ? 'Fechar e remover' : 'Remover ativo',
      hasDeal
        ? `Fechar a posição de ${sym} a mercado e remover o ativo do robô?`
        : `Remover ${sym} do robô? Nenhuma posição será afetada.`,
      async () => {
        try {
          const res = await api('/api/bot/symbols', {
            method: 'POST',
            body: JSON.stringify({ remove: [sym], close_removed: hasDeal }),
          });
          toast('Ativo removido', `${sym}${(res.closed || []).length ? ' · posição fechada' : ''}`, 'success');
        } catch (err) {
          toast('Erro', err.message, 'error', 7000);
        }
      },
    );
  }

  function openAddSymbolModal() {
    if (!S.snapshot?.state?.running) {
      toast('Robô parado', 'Inicie o robô para adicionar ativos', 'warn');
      return;
    }
    S.addSelection = new Set();
    $('#maxDealsInput').value = S.snapshot?.risk_config?.max_open_deals ?? 5;
    renderAddPicker();
    updateAddSummary();
    openModal('#addSymbolModal');
  }

  function renderAddPicker() {
    const active = new Set(S.snapshot?.state?.symbols || []);
    const available = S.markets.filter((m) => !active.has(m.bybit_symbol));
    chipGrid($('#addSymbolPicker'), available, S.addSelection, (sym, chip, selected) => {
      if (selected.has(sym)) selected.delete(sym); else selected.add(sym);
      chip.classList.toggle('selected');
      updateAddSummary();
    });
  }

  function updateAddSummary() {
    const n = S.addSelection.size;
    const max = Number($('#maxDealsInput').value) || 5;
    const open = (S.snapshot?.deals || []).length;
    const active = (S.snapshot?.state?.symbols || []).length;
    const { strategy } = readConfigForm();
    let notional = Number(strategy.base_order_usd) || 0;
    for (let i = 0; i < (Number(strategy.max_safety_orders) || 0); i++) {
      notional += (Number(strategy.safety_order_usd) || 0) * Math.pow(Number(strategy.safety_order_scale) || 1, i);
    }
    const parts = [
      'Ativos no robô: ', h('b', { text: String(active) }),
      ' · posições: ', h('b', { text: `${open}/${max}` }),
      ' · selecionados: ', h('b', { text: String(n) }), br(),
      'Notional máx por deal: ', h('b', { text: fmt.usd(notional, 0) }),
    ];
    if (open >= max) {
      parts.push(h('div', {
        class: 'risk-warn',
        text: 'Limite de posições atingido — feche uma posição (abaixo em "Posições abertas") ou aumente o limite acima.',
      }));
    }
    if (active + n > max) {
      parts.push(h('div', {
        class: 'risk-warn',
        text: `Serão ${active + n} ativos para ${max} posições: novas entradas abrem conforme as posições fecharem.`,
      }));
    }
    $('#addSymbolSummary').replaceChildren(...parts);
    $('#btnConfirmAddSymbols').disabled = n === 0;
    $('#maxDealsHint').textContent = `Aberto agora: ${open} de ${max}`;
  }

  async function confirmAddSymbols() {
    const syms = Array.from(S.addSelection);
    if (!syms.length) return;
    const btn = $('#btnConfirmAddSymbols');
    btn.disabled = true;
    try {
      const res = await api('/api/bot/symbols', { method: 'POST', body: JSON.stringify({ add: syms }) });
      closeModal('#addSymbolModal');
      const added = (res.added || []).join(', ');
      toast('Ativos adicionados', added || 'Nenhum novo ativo', added ? 'success' : 'warn');
    } catch (err) {
      toast('Erro ao adicionar', err.message, 'error', 7000);
    } finally {
      btn.disabled = false;
    }
  }

  async function saveMaxDeals() {
    const n = Number($('#maxDealsInput').value);
    if (!Number.isFinite(n) || n < 1) { toast('Valor inválido', 'Informe ao menos 1', 'warn'); return; }
    try {
      const res = await api('/api/bot/limits', { method: 'POST', body: JSON.stringify({ max_open_deals: Math.round(n) }) });
      if (S.snapshot) S.snapshot.risk_config.max_open_deals = res.max_open_deals;
      if (S.config) S.config.risk = { ...(S.config.risk || {}), max_open_deals: res.max_open_deals };
      toast('Limite atualizado', `Máx. posições simultâneas: ${res.max_open_deals}`, 'success');
      updateAddSummary();
      updateStartSummary();
    } catch (err) {
      toast('Erro', err.message, 'error');
    }
  }

  function renderRisk(snap) {
    const r = snap.risk || {};
    const p = snap.portfolio || {};
    const cfg = snap.risk_config || {};
    const el = $('#riskStatus');
    el.className = 'pill ' + (r.status === 'halted' ? 'bad' : r.status === 'warning' ? 'warn' : 'ok');
    el.textContent = r.status === 'halted' ? 'PARADO' : r.status === 'warning' ? 'ALERTA' : 'OK';

    const dd = Number(p.drawdown_pct) || 0;
    const ddLimit = Number(cfg.max_drawdown_pct) || 25;
    const ddPct = Math.min(100, (dd / ddLimit) * 100);
    const exposure = Number(p.exposure_pct) || 0;
    const expLimit = Number(cfg.max_exposure_pct) || 300;

    const parts = [
      h('div', { class: 'risk-line' }, h('span', { text: 'Drawdown' }), h('b', { text: `${dd.toFixed(2)}% / ${ddLimit}%` })),
      h('div', { class: 'risk-bar' }, h('span', { style: `width:${ddPct}%` })),
      h('div', { class: 'risk-line' }, h('span', { text: 'Exposição' }), h('b', { text: `${exposure.toFixed(0)}% / ${expLimit}%` })),
      h('div', { class: 'risk-line' }, h('span', { text: 'Deals abertos' }), h('b', { text: `${(snap.deals || []).length} / ${cfg.max_open_deals}` })),
      h('div', { class: 'risk-line' }, h('span', { text: 'Perda diária' }), h('b', { text: `${fmt.usd(p.realized_today)} / ${fmt.usd(-((cfg.max_daily_loss_pct || 0) / 100) * (p.balance || 0), 0)}` })),
    ];
    if (r.reason) parts.push(h('div', { class: 'risk-warn', text: r.reason }));
    for (const w of (r.warnings || [])) parts.push(h('div', { class: 'risk-warn', text: w }));
    $('#riskBody').replaceChildren(...parts);
  }

  function renderEngine(snap) {
    const state = snap.state || {};
    const rows = [
      ['Modo', (state.mode || 'paper').toUpperCase()],
      ['Status', state.running ? 'RODANDO' : 'PARADO'],
      ['Ativos', (state.symbols || []).length],
      ['Deals', `${(snap.deals || []).length} / ${snap.risk_config?.max_open_deals ?? '—'}`],
      ['Feed', snap.feed],
    ];
    $('#engineTicks').textContent = state.running ? 'online' : 'idle';
    $('#engineInfo').replaceChildren(...rows.map(([k, v]) =>
      h('div', {}, h('span', { text: k }), h('b', { text: String(v) }))));

    const st = snap.strategy || {};
    let notional = Number(st.base_order_usd) || 0;
    for (let i = 0; i < (st.max_safety_orders || 0); i++) {
      notional += (st.safety_order_usd || 0) * Math.pow(st.safety_order_scale || 1, i);
    }
    const lastDev = (st.max_safety_orders || 0) > 0
      ? (st.price_deviation_pct || 0) * Math.pow(st.deviation_scale || 1, st.max_safety_orders - 1)
      : 0;
    $('#enginePlan').replaceChildren(
      'Plano: ', h('b', { text: fmt.usd(notional, 0) }), ' notional máx · ',
      h('b', { text: String(st.max_safety_orders || 0) }), ' DCA · desvio máx ',
      h('b', { text: lastDev.toFixed(2) + '%' }), ' · TP ',
      h('b', { text: (st.take_profit_pct || 0).toFixed(2) + '%' }),
    );
  }

  // ------------------------------------------------------------------ logs
  function addLog(entry, animate = true) {
    S.logs.push(entry);
    if (S.logs.length > 500) S.logs.shift();
    const box = $('#logList');
    const line = h('div', { class: `log-line ${entry.level || 'info'}` },
      h('span', { class: 't', text: fmt.time(entry.ts) }),
      h('span', { class: 'lvl', text: entry.level || 'info' }),
      h('span', { class: 'msg', text: entry.message || '' }),
    );
    if (!animate) line.style.animation = 'none';
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    box.append(line);
    while (box.children.length > 400) box.firstChild.remove();
    $('#logCount').textContent = S.logs.length;
    if (atBottom) box.scrollTop = box.scrollHeight;
  }

  function renderLogs(list) {
    const box = $('#logList');
    box.replaceChildren();
    S.logs = [];
    for (const l of list) addLog(l, false);
    box.scrollTop = box.scrollHeight;
  }

  // ---------------------------------------------------------------- config
  const CONFIG_FIELDS = {
    strategy: [
      'side', 'both_sides', 'entry_mode', 'trend_indicator', 'candle_interval', 'base_order_usd', 'leverage', 'safety_order_usd',
      'safety_order_scale', 'max_safety_orders', 'price_deviation_pct', 'deviation_scale',
      'take_profit_pct', 'tp_scale', 'use_stop_loss', 'stop_loss_pct',
      'trailing_enabled', 'trailing_activation_pct', 'trailing_deviation_pct', 'cooldown_sec',
    ],
    risk: ['max_open_deals', 'max_exposure_pct', 'max_daily_loss_pct', 'max_drawdown_pct', 'max_consecutive_losses', 'cooldown_after_loss_sec'],
  };

  async function loadConfig() {
    try {
      S.config = await api('/api/config');
      fillConfigForm();
      updatePlanPreview();
    } catch (err) {
      toast('Config', err.message, 'error');
    }
  }

  function fillConfigForm() {
    if (!S.config) return;
    const form = $('#configForm');
    for (const group of ['strategy', 'risk']) {
      const data = S.config[group] || {};
      for (const key of CONFIG_FIELDS[group]) {
        const el = form.elements[key];
        if (!el) continue;
        if (el.type === 'checkbox') el.checked = !!data[key];
        else el.value = data[key] ?? '';
      }
    }
    S.mode = S.config.mode || S.mode;
  }

  function readConfigForm() {
    const form = $('#configForm');
    const strategy = {};
    const risk = {};
    for (const group of ['strategy', 'risk']) {
      for (const key of CONFIG_FIELDS[group]) {
        const el = form.elements[key];
        if (!el) continue;
        let val;
        if (el.type === 'checkbox') val = el.checked;
        else if (el.type === 'number') val = Number(el.value);
        else val = el.value;
        (group === 'strategy' ? strategy : risk)[key] = val;
      }
    }
    return { strategy, risk };
  }

  function updatePlanPreview() {
    const { strategy } = readConfigForm();
    let notional = Number(strategy.base_order_usd) || 0;
    for (let i = 0; i < (Number(strategy.max_safety_orders) || 0); i++) {
      notional += (Number(strategy.safety_order_usd) || 0) * Math.pow(Number(strategy.safety_order_scale) || 1, i);
    }
    const lastDev = (Number(strategy.max_safety_orders) || 0) > 0
      ? (Number(strategy.price_deviation_pct) || 0) * Math.pow(Number(strategy.deviation_scale) || 1, Number(strategy.max_safety_orders) - 1)
      : 0;
    $('#planPreview').replaceChildren(
      'Notional máximo por deal: ', h('b', { text: fmt.usd(notional, 0) }), br(),
      'Ordens de segurança: ', h('b', { text: String(strategy.max_safety_orders) }),
      ' · desvio final ', h('b', { text: lastDev.toFixed(2) + '%' }), br(),
      'TP sobre preço médio: ', h('b', { text: Number(strategy.take_profit_pct || 0).toFixed(2) + '%' }),
      ' · SL: ', h('b', { text: strategy.use_stop_loss ? Number(strategy.stop_loss_pct).toFixed(1) + '%' : 'desligado' }),
    );
  }

  async function saveConfig() {
    const payload = readConfigForm();
    try {
      const res = await api('/api/config', { method: 'PUT', body: JSON.stringify(payload) });
      S.config = { ...S.config, ...res };
      toast('Configuração salva', 'Parâmetros aplicados ao motor', 'success');
      closeDrawer();
    } catch (err) {
      toast('Erro ao salvar', err.message, 'error');
    }
  }

  // ------------------------------------------------------------------ start
  function openStartModal() {
    S.startMode = S.mode || 'paper';
    const max = S.config?.risk?.max_open_deals ?? S.snapshot?.risk_config?.max_open_deals ?? 5;
    const input = $('#startMaxDeals');
    if (input) input.value = max;
    syncModeButtons();
    renderSymbolPicker();
    updateStartSummary();
    openModal('#startModal');
  }

  function syncModeButtons() {
    for (const b of $$('#modeSelect button')) {
      b.classList.toggle('active', b.dataset.mode === S.startMode);
    }
  }

  function renderSymbolPicker() {
    const box = $('#symbolPicker');
    if (!box || !S.markets.length) return;
    if (!S.selected.size) {
      for (const m of S.markets.slice(0, 5)) S.selected.add(m.bybit_symbol);
    }
    chipGrid(box, S.markets, S.selected, (sym, chip, selected) => {
      if (selected.has(sym)) selected.delete(sym); else selected.add(sym);
      chip.classList.toggle('selected');
      updateStartSummary();
    });
  }

  function updateStartSummary() {
    const cfg = readConfigForm();
    const n = S.selected.size;
    const max = Number($('#startMaxDeals')?.value) || cfg.risk.max_open_deals || 5;
    let notional = Number(cfg.strategy.base_order_usd) || 0;
    for (let i = 0; i < (Number(cfg.strategy.max_safety_orders) || 0); i++) {
      notional += (Number(cfg.strategy.safety_order_usd) || 0) * Math.pow(Number(cfg.strategy.safety_order_scale) || 1, i);
    }
    const parts = [
      'Ambiente: ', h('b', { text: S.startMode.toUpperCase() }), ' · Símbolos: ',
      h('b', { text: String(n) }), ' · Máx. posições: ', h('b', { text: String(max) }), br(),
      'Notional máx por deal: ', h('b', { text: fmt.usd(notional, 0) }),
      ' · total teórico: ', h('b', { text: fmt.usd(notional * n, 0) }), br(),
      'Direção: ', h('b', { text: cfg.strategy.side.toUpperCase() }),
      ' · TP ', h('b', { text: Number(cfg.strategy.take_profit_pct).toFixed(2) + '%' }),
      ' · DD máx ', h('b', { text: Number(cfg.risk.max_drawdown_pct).toFixed(0) + '%' }),
    ];
    if (n > max) {
      parts.push(h('div', {
        class: 'risk-warn',
        text: `Você escolheu ${n} ativos, mas só ${max} posições ficam abertas ao mesmo tempo. As demais entram quando uma posição fechar — ajuste o limite acima se quiser mais.`,
      }));
    }
    $('#startSummary').replaceChildren(...parts);
    $('#btnConfirmStart').disabled = n === 0;
  }

  async function confirmStart() {
    if (!S.selected.size) { toast('Selecione ao menos 1 ativo', '', 'warn'); return; }
    const { strategy, risk } = readConfigForm();
    const maxDeals = Number($('#startMaxDeals')?.value);
    if (Number.isFinite(maxDeals) && maxDeals >= 1) risk.max_open_deals = Math.round(maxDeals);
    const btn = $('#btnConfirmStart');
    btn.disabled = true;
    btn.textContent = 'Iniciando…';
    try {
      await api('/api/bot/start', {
        method: 'POST',
        body: JSON.stringify({
          symbols: Array.from(S.selected),
          mode: S.startMode,
          strategy,
          risk,
        }),
      });
      closeModal('#startModal');
      toast('Robô iniciado', `${S.selected.size} ativo(s) em ${S.startMode.toUpperCase()}`, 'success');
    } catch (err) {
      toast('Falha ao iniciar', err.message, 'error', 7000);
    } finally {
      btn.disabled = false;
      btn.textContent = '▶ Iniciar robô';
    }
  }

  async function stopBot() {
    try {
      await api('/api/bot/stop', { method: 'POST' });
      toast('Robô parado', 'Posições abertas foram mantidas', 'warn');
    } catch (err) {
      toast('Erro', err.message, 'error');
    }
  }

  function askConfirm(title, text, onYes) {
    $('#confirmTitle').textContent = title;
    $('#confirmText').textContent = text;
    openModal('#confirmModal');
    const yes = $('#btnConfirmYes');
    const no = $('#btnConfirmNo');
    const cleanup = () => { yes.onclick = null; no.onclick = null; closeModal('#confirmModal'); };
    yes.onclick = async () => { cleanup(); await onYes(); };
    no.onclick = cleanup;
  }

  function panic() {
    askConfirm(
      'Fechar tudo?',
      'Isso envia ordens a mercado para fechar TODAS as posições abertas e para o robô imediatamente.',
      async () => {
        try {
          const res = await api('/api/bot/panic', { method: 'POST' });
          toast('Panic executado', `${res.closed} posição(ões) fechada(s)`, 'success');
        } catch (err) {
          toast('Erro no panic', err.message, 'error');
        }
      },
    );
  }

  // --------------------------------------------------------------- backtest
  async function runBacktest() {
    closeDrawer();
    const { strategy } = readConfigForm();
    openModal('#backtestModal');
    $('#btSubtitle').textContent = `${S.symbol} · ${S.interval}m · calculando…`;
    $('#btReturn').textContent = '—';
    try {
      const res = await api('/api/backtest', {
        method: 'POST',
        body: JSON.stringify({ symbol: S.symbol, interval: S.interval, limit: 1000, strategy }),
      });
      $('#btSubtitle').textContent = `${res.symbol} · ${res.interval}m · ${res.candles} candles`;
      const set = (id, text, cls) => {
        const el = $(id); el.textContent = text;
        if (cls) el.className = cls; else el.className = '';
      };
      set('#btReturn', fmt.pct(res.return_pct), fmt.cls(res.return_pct));
      set('#btPnl', fmt.usd(res.total_pnl), fmt.cls(res.total_pnl));
      set('#btTrades', `${res.trades} (${res.wins}W/${res.losses}L)`);
      set('#btWin', `${res.win_rate}%`);
      set('#btPf', Number(res.profit_factor).toFixed(2));
      set('#btDd', `${res.max_drawdown_pct}%`, res.max_drawdown_pct > 20 ? 'negative' : '');
      $('#btSymbols').replaceChildren();
      await loadBtChart(res.equity_curve, res.timestamps);
    } catch (err) {
      $('#btSubtitle').textContent = 'Falha no backtest';
      toast('Backtest', err.message, 'error', 7000);
    }
  }

  async function runPortfolioBacktest() {
    closeDrawer();
    openModal('#backtestModal');
    $('#btSubtitle').textContent = 'Top 20 · baixando candles e simulando…';
    $('#btSymbols').replaceChildren();
    const set = (id, text, cls) => {
      const el = $(id); el.textContent = text;
      if (cls) el.className = cls; else el.className = '';
    };
    set('#btReturn', '…'); set('#btPnl', '—'); set('#btTrades', '—');
    set('#btWin', '—'); set('#btPf', '—'); set('#btDd', '—');
    try {
      const res = await api('/api/backtest/portfolio', {
        method: 'POST',
        body: JSON.stringify({ interval: S.interval, candles: 3000 }),
      });
      $('#btSubtitle').textContent =
        `Top ${res.symbols_count} · ${res.interval}m · ${res.candles} candles · ${res.days} dias`;
      set('#btReturn', fmt.pct(res.return_pct), fmt.cls(res.return_pct));
      set('#btPnl', fmt.usd(res.total_pnl), fmt.cls(res.total_pnl));
      set('#btTrades', `${res.trades} (${res.wins}W/${res.losses}L)`);
      set('#btWin', `${res.win_rate}%`);
      set('#btPf', Number(res.profit_factor).toFixed(2));
      set('#btDd', `${res.max_drawdown_pct}%`, res.max_drawdown_pct > 20 ? 'negative' : '');
      $('#btSymbols').replaceChildren(
        h('div', { class: 'bt-sym-row head' },
          h('span', { text: 'Ativo' }), h('span', { text: 'Trades' }),
          h('span', { text: 'Win%' }), h('span', { text: 'PnL' })),
        ...res.per_symbol.map((p) => h('div', { class: 'bt-sym-row' },
          h('span', { text: p.symbol }),
          h('span', { text: String(p.trades) }),
          h('span', { text: p.trades ? (p.wins / p.trades * 100).toFixed(0) + '%' : '—' }),
          h('span', { class: fmt.cls(p.pnl), text: (p.pnl >= 0 ? '+' : '') + fmt.usd(p.pnl, 2) }),
        )),
      );
      await loadBtChart(res.equity_curve, res.timestamps);
      toast('Backtest Top 20 concluído', `${res.trades} trades · ${fmt.pct(res.return_pct)}`, res.return_pct >= 0 ? 'success' : 'warn', 6000);
    } catch (err) {
      $('#btSubtitle').textContent = 'Falha no backtest';
      toast('Backtest Top 20', err.message, 'error', 9000);
    }
  }

  // ------------------------------------------------------------------- WS
  let ws = null;
  let wsRetry = 0;

  function connectWS() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    try {
      ws = new WebSocket(`${proto}://${location.host}/ws`);
    } catch {
      scheduleReconnect();
      return;
    }
    ws.onopen = () => {
      S.wsOk = true;
      wsRetry = 0;
      $('#connLabel').textContent = 'online';
      updateControls(S.snapshot?.state);
    };
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      handleEvent(msg);
    };
    ws.onclose = () => {
      S.wsOk = false;
      $('#connLabel').textContent = 'reconectando…';
      $('#liveDot').classList.remove('on');
      scheduleReconnect();
    };
    ws.onerror = () => { try { ws.close(); } catch { /* ignore */ } };
  }

  function scheduleReconnect() {
    wsRetry = Math.min(wsRetry + 1, 6);
    setTimeout(connectWS, 800 * wsRetry);
  }

  function handleEvent(msg) {
    switch (msg.type) {
      case 'snapshot':
        applySnapshot(msg.data);
        break;
      case 'logs':
        renderLogs(msg.data || []);
        break;
      case 'log':
        addLog(msg);
        break;
      case 'markets':
        S.markets = msg.data || [];
        renderMarkets();
        renderSymbolPicker();
        break;
      case 'state':
        if (S.snapshot) {
          S.snapshot.state = { ...S.snapshot.state, running: msg.running, mode: msg.mode };
          updateControls(S.snapshot.state);
        }
        loadEquity();
        break;
      case 'deal_closed':
        toast(
          `Deal fechado · ${msg.symbol}`,
          `${msg.reason} · ${fmt.usd(msg.pnl)}`,
          msg.pnl >= 0 ? 'success' : 'error',
        );
        loadEquity();
        loadMarkers();
        break;
      default:
        break;
    }
  }

  // -------------------------------------------------------------- modais
  function openModal(sel) {
    $(sel).classList.add('open');
    $(sel).setAttribute('aria-hidden', 'false');
  }
  function closeModal(sel) {
    $(sel).classList.remove('open');
    $(sel).setAttribute('aria-hidden', 'true');
  }
  function openDrawer() {
    $('#drawer').classList.add('open');
    $('#overlay').classList.add('show');
    $('#drawer').setAttribute('aria-hidden', 'false');
  }
  function closeDrawer() {
    $('#drawer').classList.remove('open');
    $('#overlay').classList.remove('show');
    $('#drawer').setAttribute('aria-hidden', 'true');
  }

  // ----------------------------------------------------------------- init
  function bind() {
    $('#btnStart').addEventListener('click', openStartModal);
    $('#btnStop').addEventListener('click', stopBot);
    $('#btnPanic').addEventListener('click', panic);
    $('#btnSettings').addEventListener('click', () => { loadConfig(); openDrawer(); });
    $('#btnCloseDrawer').addEventListener('click', closeDrawer);
    $('#overlay').addEventListener('click', closeDrawer);
    $('#btnSaveConfig').addEventListener('click', saveConfig);
    $('#btnBacktest').addEventListener('click', runBacktest);
    $('#btnBacktestPortfolio').addEventListener('click', runPortfolioBacktest);
    $('#btnResetRisk').addEventListener('click', async () => {
      try {
        await api('/api/risk/reset', { method: 'POST' });
        toast('Risco resetado', 'Limites e cooldowns liberados', 'success');
      } catch (err) { toast('Erro', err.message, 'error'); }
    });
    $('#btnCloseStart').addEventListener('click', () => closeModal('#startModal'));
    $('#btnConfirmStart').addEventListener('click', confirmStart);
    $('#btnCloseBacktest').addEventListener('click', () => closeModal('#backtestModal'));
    $('#btnRefreshMarkets').addEventListener('click', () => loadMarkets(true));
    $('#btnAddSymbol').addEventListener('click', openAddSymbolModal);
    $('#btnManageSymbols').addEventListener('click', openAddSymbolModal);
    $('#btnCloseAddSymbol').addEventListener('click', () => closeModal('#addSymbolModal'));
    $('#btnConfirmAddSymbols').addEventListener('click', confirmAddSymbols);
    $('#btnSaveMaxDeals').addEventListener('click', saveMaxDeals);
    $('#maxDealsInput').addEventListener('input', updateAddSummary);
    $('#btnAddAll').addEventListener('click', () => {
      const active = new Set(S.snapshot?.state?.symbols || []);
      S.addSelection = new Set(S.markets.filter((m) => !active.has(m.bybit_symbol)).map((m) => m.bybit_symbol));
      renderAddPicker();
      updateAddSummary();
    });
    $('#btnAddNone').addEventListener('click', () => {
      S.addSelection = new Set();
      renderAddPicker();
      updateAddSummary();
    });
    $('#startMaxDeals').addEventListener('input', updateStartSummary);
    $('#btnClearLogs').addEventListener('click', () => {
      $('#logList').replaceChildren();
      S.logs = [];
      $('#logCount').textContent = '0';
    });

    for (const b of $$('#modeSelect button')) {
      b.addEventListener('click', () => {
        S.startMode = b.dataset.mode;
        syncModeButtons();
        updateStartSummary();
      });
    }

    for (const b of $$('#tfGroup button')) {
      b.addEventListener('click', () => {
        for (const x of $$('#tfGroup button')) x.classList.remove('active');
        b.classList.add('active');
        S.interval = b.dataset.tf;
        loadChart();
      });
    }

    $('#btnIndicators').addEventListener('click', (e) => {
      S.showIndicators = !S.showIndicators;
      e.currentTarget.classList.toggle('active', S.showIndicators);
      loadChart();
    });

    $('#btnSelectAll').addEventListener('click', () => {
      S.selected = new Set(S.markets.map((m) => m.bybit_symbol));
      renderSymbolPicker(); updateStartSummary();
    });
    $('#btnSelectNone').addEventListener('click', () => {
      S.selected = new Set();
      renderSymbolPicker(); updateStartSummary();
    });
    $('#btnSelectTop5').addEventListener('click', () => {
      S.selected = new Set(S.markets.slice(0, 5).map((m) => m.bybit_symbol));
      renderSymbolPicker(); updateStartSummary();
    });

    $('#marketFilter').addEventListener('input', (e) => {
      S.filter = e.target.value.trim();
      renderMarkets();
    });

    $('#configForm').addEventListener('input', updatePlanPreview);

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        closeDrawer();
        for (const m of $$('.modal.open')) m.classList.remove('open');
      }
    });

    window.addEventListener('resize', () => {
      if (chart && chart.timeScale) chart.timeScale().applyOptions({});
    });
  }

  async function boot() {
    bind();
    try {
      const health = await api('/api/health');
      S.version = health.version || '—';
      $('#versionLabel').textContent = `v${S.version}`;
    } catch { /* ignore */ }
    initCharts();
    await loadConfig();
    await loadMarkets();
    await loadChart();
    await loadEquity();
    connectWS();

    const initial = S.markets.find((m) => m.bybit_symbol === 'BTCUSDT') || S.markets[0];
    if (initial) selectSymbol(initial.bybit_symbol);

    setInterval(() => loadEquity(), 30000);
    setInterval(() => { if (!S.wsOk) loadMarkets(); }, 120000);
    setInterval(() => { if (S.wsOk) return; }, 1000);
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
