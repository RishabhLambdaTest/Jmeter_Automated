// Sample k6 API test for HyperExecute.
// Load (VUs / duration / ramp-up) is set by the trigger payload, not here:
// HyperExecute runs `k6 run --stage ...` or `--vus/--duration` for you.
// Pass inputs with --env KEY=VALUE and read them via __ENV.KEY.
import http from 'k6/http';
import { check, group, sleep } from 'k6';
import { textSummary } from 'https://jslib.k6.io/k6-summary/0.1.0/index.js';

const BASE_URL = __ENV.BASE_URL || 'https://quickpizza.grafana.com';

export const options = {
  // Thresholds are allowed and mark the run failed if crossed.
  thresholds: {
    http_req_failed: ['rate<0.05'],
    http_req_duration: ['p(95)<2000'],
  },
};

export default function () {
  group('Home page', () => {
    const res = http.get(`${BASE_URL}/`, { tags: { name: 'GET /' } });
    check(res, { 'home 200': (r) => r.status === 200 });
  });

  group('Pizza API', () => {
    const res = http.post(
      `${BASE_URL}/api/pizza`,
      JSON.stringify({ maxCaloriesPerSlice: 1000, mustBeVegetarian: false }),
      {
        headers: { 'Content-Type': 'application/json', Authorization: 'token abcdef0123456789' },
        tags: { name: 'POST /api/pizza' },
      },
    );
    check(res, {
      'pizza 200': (r) => r.status === 200,
      'has pizza name': (r) => !!(r.json('pizza') || {}).name,
    });
  });

  sleep(1);
}

// ---------------------------------------------------------------------------
// Reports: write k6-report-summary.json/.html (k6 does not create folders).
// hyperexecute_k6_automation.py collects k6-report-* as the "k6-report" artifact.
// ---------------------------------------------------------------------------
export function handleSummary(data) {
  return {
    stdout: textSummary(data, { indent: ' ', enableColors: false }),
    'k6-report-summary.json': JSON.stringify(data, null, 2),
    'k6-report-summary.html': htmlReport(data),
  };
}

function fmt(v, unit) {
  if (typeof v !== 'number') return '-';
  return unit === 'ms' ? `${v.toFixed(2)} ms` : `${Math.round(v * 100) / 100}`;
}

function htmlReport(data) {
  const m = data.metrics;
  const val = (name, key) => (m[name] && m[name].values ? m[name].values[key] : undefined);
  const failRate = val('http_req_failed', 'rate') || 0;
  const thresholds = [];
  Object.keys(m).forEach((name) => {
    Object.entries(m[name].thresholds || {}).forEach(([expr, t]) => {
      thresholds.push(`<tr><td>${name}</td><td>${expr}</td><td class="${t.ok ? 'ok' : 'bad'}">${t.ok ? 'PASS' : 'FAIL'}</td></tr>`);
    });
  });
  const trendRows = Object.keys(m)
    .filter((n) => m[n].type === 'trend')
    .map((n) => {
      const v = m[n].values;
      const u = m[n].contains === 'time' ? 'ms' : '';
      return `<tr><td>${n}</td><td>${fmt(v.avg, u)}</td><td>${fmt(v.min, u)}</td><td>${fmt(v.med, u)}</td><td>${fmt(v['p(90)'], u)}</td><td>${fmt(v['p(95)'], u)}</td><td>${fmt(v.max, u)}</td></tr>`;
    }).join('');
  const checks = [];
  (function walk(g) {
    (g.checks || []).forEach((c) => checks.push(`<tr><td>${g.path || '/'}</td><td>${c.name}</td><td>${c.passes}</td><td class="${c.fails ? 'bad' : ''}">${c.fails}</td></tr>`));
    (g.groups || []).forEach(walk);
  })(data.root_group);

  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>k6 report</title>
<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222}h1{margin:0 0 4px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}.card{border:1px solid #ddd;border-radius:8px;padding:12px 16px;min-width:140px}
.card b{display:block;font-size:22px}table{border-collapse:collapse;margin:8px 0 24px;width:100%}
td,th{border:1px solid #e3e3e3;padding:6px 10px;text-align:left;font-size:14px}th{background:#f6f6f6}
.ok{color:#137333;font-weight:600}.bad{color:#c5221f;font-weight:600}</style></head><body>
<h1>k6 load test report</h1><div>Generated ${new Date().toISOString()}</div>
<div class="cards">
<div class="card">Requests<b>${val('http_reqs', 'count') || 0}</b>${fmt(val('http_reqs', 'rate'))}/s</div>
<div class="card">Failed<b>${(failRate * 100).toFixed(2)}%</b></div>
<div class="card">p95 response<b>${fmt(val('http_req_duration', 'p(95)'), 'ms')}</b></div>
<div class="card">Iterations<b>${val('iterations', 'count') || 0}</b></div>
<div class="card">Max VUs<b>${val('vus_max', 'max') || val('vus_max', 'value') || '-'}</b></div>
</div>
<h2>Thresholds</h2><table><tr><th>Metric</th><th>Threshold</th><th>Result</th></tr>${thresholds.join('') || '<tr><td colspan=3>none</td></tr>'}</table>
<h2>Timings</h2><table><tr><th>Metric</th><th>avg</th><th>min</th><th>med</th><th>p90</th><th>p95</th><th>max</th></tr>${trendRows}</table>
<h2>Checks</h2><table><tr><th>Group</th><th>Check</th><th>Passes</th><th>Fails</th></tr>${checks.join('') || '<tr><td colspan=4>none</td></tr>'}</table>
</body></html>`;
}
