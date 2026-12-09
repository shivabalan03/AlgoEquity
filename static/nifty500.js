(() => {
  const REFRESH_MS = 60000;
  const snapshots = [];
  const palette = ['#006b5e', '#285ac2', '#a23b00', '#7c3ca8', '#b52b54',
    '#546800', '#007a99', '#9c4a71', '#6650b5', '#865d00'];
  const colors = new Map();
  const charts = [
    { svg: document.getElementById('bumpChart'), hint: document.getElementById('chartHint'), key: 'rows', direction: 'positive' },
    { svg: document.getElementById('loserBumpChart'), hint: document.getElementById('loserChartHint'), key: 'losers', direction: 'negative' }
  ];
  const status = document.getElementById('feedStatus');
  const errorBox = document.getElementById('feedError');
  const clock = new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
  });
  const number = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const percent = value => `${value > 0 ? '+' : ''}${number.format(value)}%`;
  let busy = false;

  function color(symbol) {
    if (!colors.has(symbol)) colors.set(symbol, palette[colors.size % palette.length]);
    return colors.get(symbol);
  }

  function element(tag, attributes, text) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function drawChart(chart) {
    const { svg, hint, key, direction } = chart;
    const chartWrap = svg.parentElement;
    const atEnd = chartWrap.scrollLeft + chartWrap.clientWidth >= chartWrap.scrollWidth - 1;
    const width = Math.max(1200, 285 + (snapshots.length - 1) * 80);
    svg.setAttribute('viewBox', `0 0 ${width} 510`);
    svg.style.minWidth = `${width}px`;
    svg.querySelectorAll('g').forEach(node => node.remove());
    const group = element('g', {});
    svg.appendChild(group);
    const left = 55, right = width - 230, top = 30, bottom = 440;
    const first = Date.parse(snapshots[0].fetched_at);
    const last = Date.parse(snapshots[snapshots.length - 1].fetched_at);
    const x = snapshot => left + (Date.parse(snapshot.fetched_at) - first) / Math.max(last - first, 1) * (right - left);
    const y = rank => top + (rank - 1) * (bottom - top) / 9;
    for (let rank = 1; rank <= 10; rank++) {
      group.appendChild(element('line', { x1: left, x2: right, y1: y(rank), y2: y(rank), stroke: '#dce3eb' }));
      group.appendChild(element('text', { x: 30, y: y(rank) + 5, 'text-anchor': 'end', fill: '#59677b' }, rank));
    }
    snapshots.forEach((snapshot, index) => {
      if (index % Math.max(1, Math.ceil(snapshots.length / 6)) === 0 || index === snapshots.length - 1) {
        group.appendChild(element('text', {
          x: x(snapshot), y: 475, 'text-anchor': 'middle', 'font-size': 12, fill: '#59677b'
        }, clock.format(new Date(snapshot.fetched_at))));
      }
    });
    const symbols = new Set(snapshots.flatMap(snapshot => snapshot[key].map(row => row.symbol)));
    for (const symbol of symbols) {
      let previous = null;
      snapshots.forEach(snapshot => {
        const index = snapshot[key].findIndex(row => row.symbol === symbol);
        if (index === -1) {
          previous = null;
          return;
        }
        const point = { x: x(snapshot), y: y(index + 1) };
        if (previous) {
          const middle = (previous.x + point.x) / 2;
          group.appendChild(element('path', {
            d: `M${previous.x},${previous.y} C${middle},${previous.y} ${middle},${point.y} ${point.x},${point.y}`,
            fill: 'none', stroke: color(symbol), 'stroke-width': 5
          }));
        }
        const dot = element('circle', { cx: point.x, cy: point.y, r: 4, fill: color(symbol) });
        dot.appendChild(element('title', {}, `${symbol}: #${index + 1}, ${percent(snapshot[key][index].change_percent)}, ${clock.format(new Date(snapshot.fetched_at))} IST`));
        group.appendChild(dot);
        previous = point;
      });
    }
    const latest = snapshots[snapshots.length - 1];
    latest[key].forEach((row, index) => {
      group.appendChild(element('text', {
        x: x(latest) + 12, y: y(index + 1) + 5, fill: color(row.symbol), 'font-size': 13, 'font-weight': 600
      }, `${row.symbol} ${percent(row.change_percent)}`));
    });
    hint.textContent = latest[key].length
      ? 'Observation times are in IST. Hover a dot for its stock, rank and percentage change.'
      : `No stocks have a ${direction} percentage change in the latest NSE response.`;
    if (atEnd) chartWrap.scrollLeft = chartWrap.scrollWidth;
  }

  async function refresh() {
    if (busy) return;
    busy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 25000);
    try {
      const response = await fetch('/api/nifty500', { cache: 'no-store', signal: controller.signal });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'NSE request failed.');
      snapshots.push(data);
      if (snapshots.length > 60) snapshots.shift();
      charts.forEach(drawChart);
      errorBox.hidden = true;
      status.textContent = `Last successful fetch: ${clock.format(new Date(data.fetched_at))} IST. Refreshes every 60 seconds. NSE quotes may be delayed or from the previous session.`;
    } catch (error) {
      errorBox.hidden = false;
      errorBox.textContent = `${error.name === 'AbortError' ? 'NSE request timed out.' : error.message} Displayed results, if any, are stale; the next scheduled refresh will retry.`;
      status.textContent = snapshots.length
        ? `Feed unavailable. Last successful fetch: ${clock.format(new Date(snapshots[snapshots.length - 1].fetched_at))} IST.`
        : 'Feed unavailable. No observations collected yet.';
    } finally {
      clearTimeout(timeout);
      busy = false;
    }
  }

  refresh();
  setInterval(refresh, REFRESH_MS);
})();
