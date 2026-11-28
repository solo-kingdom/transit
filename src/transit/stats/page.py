"""
内嵌零构建只读接口访问统计 HTML 页面（GET /stats）

单文件自包含（原生 HTML + CSS + Vanilla JS + SVG 图表，无外部 CDN 依赖），
受 LANOnly 门禁保护，携带 API Token 访问返回 403。
"""

import html


def render_stats_page(service: str, version: str) -> str:
    safe_service = html.escape(service)
    safe_version = html.escape(version)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{safe_service} · 接口访问统计</title>
<style>
  :root {{
    --bg: #f6f7f9;
    --surface: #ffffff;
    --inset: #f0f2f5;
    --border: #e2e6ec;
    --text: #181c24;
    --muted: #5c667a;
    --accent: #2563eb;
    --ok: #15803d;
    --warn: #b45309;
    --err: #b91c1c;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: var(--sans);
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
    font-size: 14px;
  }}
  .wrap {{ max-width: 1200px; margin: 0 auto; padding: 20px 24px 48px; }}
  header {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-bottom: 18px;
  }}
  .title-block h1 {{ margin: 0; font-size: 20px; font-weight: 600; }}
  .title-block .sub {{ color: var(--muted); font-size: 12px; margin-top: 2px; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: #dbeafe;
    color: #1d4ed8;
    margin-left: 8px;
  }}
  .controls {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
    margin-bottom: 16px;
  }}
  .range-group {{ display: inline-flex; background: var(--inset); border-radius: 8px; padding: 3px; gap: 2px; }}
  .range-btn, .tab-btn, .btn {{
    border: none;
    background: transparent;
    color: var(--muted);
    padding: 6px 12px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 13px;
    font-weight: 500;
  }}
  .range-btn.active, .tab-btn.active {{
    background: var(--surface);
    color: var(--text);
    box-shadow: 0 1px 2px rgba(0,0,0,0.06);
  }}
  .btn {{
    background: var(--inset);
    color: var(--text);
    border: 1px solid var(--border);
  }}
  .btn:hover {{ background: #e6e9ef; }}
  select, input {{
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 13px;
    background: var(--surface);
    color: var(--text);
  }}
  .tabs {{
    display: flex;
    gap: 6px;
    background: var(--inset);
    padding: 4px;
    border-radius: 9px;
    width: fit-content;
    margin-bottom: 16px;
  }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
  }}
  .kpi-label {{ font-size: 12px; color: var(--muted); }}
  .kpi-val {{ font-size: 22px; font-weight: 600; margin-top: 4px; font-variant-numeric: tabular-nums; }}
  .kpi-sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .split-grid {{
    display: grid;
    grid-template-columns: 2fr 1fr;
    gap: 14px;
    margin-bottom: 16px;
  }}
  @media (max-width: 900px) {{ .split-grid {{ grid-template-columns: 1fr; }} }}
  .section-title {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin: 0 0 10px;
    font-size: 14px;
    font-weight: 600;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  th, td {{
    text-align: left;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    vertical-align: middle;
  }}
  th {{ color: var(--muted); font-weight: 500; font-size: 12px; }}
  tr.clickable {{ cursor: pointer; }}
  tr.clickable:hover {{ background: var(--inset); }}
  .mono {{ font-family: var(--mono); font-size: 12px; }}
  .pill {{
    display: inline-block;
    padding: 2px 7px;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 600;
  }}
  .pill-ok {{ background: #dcfce7; color: var(--ok); }}
  .pill-warn {{ background: #fef3c7; color: var(--warn); }}
  .pill-err {{ background: #fee2e2; color: var(--err); }}
  .pill-muted {{ background: var(--inset); color: var(--muted); }}
  .bar-row {{ display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }}
  .bar-label {{ width: 92px; font-size: 12px; color: var(--muted); }}
  .bar-track {{ flex: 1; height: 8px; background: var(--inset); border-radius: 999px; overflow: hidden; }}
  .bar-fill {{ height: 100%; background: var(--accent); border-radius: 999px; }}
  .bar-num {{ width: 52px; text-align: right; font-variant-numeric: tabular-nums; font-size: 12px; }}
  .empty {{ padding: 24px; text-align: center; color: var(--muted); }}
  .err-banner {{
    background: #fee2e2;
    color: var(--err);
    border: 1px solid #fecaca;
    padding: 10px 14px;
    border-radius: 8px;
    margin-bottom: 14px;
    display: none;
  }}
  .hidden {{ display: none; }}
  .drill-box {{
    margin-top: 16px;
    border: 1px solid #bfdbfe;
    background: #f8fbff;
    border-radius: 10px;
    padding: 16px;
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="title-block">
      <h1>{safe_service} · 接口访问统计 <span class="badge">LANOnly</span></h1>
      <div class="sub">版本 v{safe_version} · 只读统计面板（已脱敏，绝不回显明文 Token）</div>
    </div>
    <div style="display:flex;gap:8px;align-items:center;">
      <a class="btn" href="/" style="text-decoration:none;">返回首页</a>
      <button class="btn" id="refreshBtn" type="button">刷新</button>
    </div>
  </header>

  <div id="errBanner" class="err-banner"></div>

  <div class="controls">
    <div class="range-group" id="rangeGroup">
      <button class="range-btn" data-range="1h" type="button">1h</button>
      <button class="range-btn active" data-range="24h" type="button">24h</button>
      <button class="range-btn" data-range="7d" type="button">7d</button>
      <button class="range-btn" data-range="30d" type="button">30d</button>
    </div>
    <select id="filterMethod">
      <option value="">全部方法</option>
      <option value="GET">GET</option>
      <option value="POST">POST</option>
      <option value="PUT">PUT</option>
      <option value="HEAD">HEAD</option>
    </select>
    <select id="filterStatus">
      <option value="">全部状态</option>
      <option value="2xx">2xx</option>
      <option value="3xx">3xx</option>
      <option value="4xx">4xx</option>
      <option value="5xx">5xx</option>
    </select>
    <select id="filterAuth">
      <option value="">全部来源</option>
      <option value="api_key">api_key</option>
      <option value="anonymous">anonymous</option>
      <option value="invalid_key">invalid_key</option>
    </select>
    <input id="filterRoute" type="text" placeholder="按路由模板筛选，如 /pages/publish" style="min-width:220px;" />
    <button class="btn" id="clearFiltersBtn" type="button">重置筛选</button>
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="overview" type="button">概览</button>
    <button class="tab-btn" data-tab="tokens" type="button">Token 专项</button>
  </div>

  <section id="tabOverview">
    <div class="kpi-grid" id="overviewKpis"></div>
    <div class="split-grid">
      <div class="card">
        <div class="section-title">
          <span>请求量与错误趋势</span>
          <span class="kpi-label" id="seriesHint"></span>
        </div>
        <div id="overviewChart"></div>
      </div>
      <div class="card">
        <div class="section-title"><span>状态码 &amp; 调用来源</span></div>
        <div id="statusDist"></div>
        <hr style="border:none;border-top:1px solid var(--border);margin:12px 0;" />
        <div id="authDist"></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="section-title">
        <span>Top 接口排行（点击行按路由筛选）</span>
        <div>
          <select id="routeSort">
            <option value="count">按调用量</option>
            <option value="error_rate">按错误率</option>
            <option value="p95">按 P95 延迟</option>
          </select>
        </div>
      </div>
      <div id="routesTable"></div>
    </div>

    <div class="card">
      <div class="section-title"><span>最近错误明细（status &gt;= 400）</span></div>
      <div id="errorsTable"></div>
    </div>
  </section>

  <section id="tabTokens" class="hidden">
    <div class="kpi-grid" id="tokenKpis"></div>
    <div class="card">
      <div class="section-title">
        <span>READ / WRITE Token 用量排行（点击行下钻）</span>
        <button class="btn" id="invalidDrillBtn" type="button">查看 401 无效 Token 尝试 (__invalid__)</button>
      </div>
      <div id="tokensTable"></div>
    </div>
    <div id="tokenDrill" class="drill-box hidden"></div>
  </section>
</div>

<script>
(function() {{
  const state = {{
    range: "24h",
    tab: "overview",
    method: "",
    status_class: "",
    auth_type: "",
    route: "",
    sort: "count",
    selectedKeyId: null
  }};

  function esc(v) {{
    if (v === null || v === undefined) return "";
    return String(v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }}

  function fmtPct(v) {{ return ((v || 0) * 100).toFixed(2) + "%"; }}
  function fmtMs(v) {{ return (v || 0).toFixed(1) + " ms"; }}

  function buildParams(extra) {{
    const p = new URLSearchParams();
    p.set("range", state.range);
    if (state.method) p.set("method", state.method);
    if (state.status_class) p.set("status_class", state.status_class);
    if (state.auth_type) p.set("auth_type", state.auth_type);
    if (state.route) p.set("route", state.route);
    if (extra) {{
      Object.keys(extra).forEach(k => {{
        if (extra[k] !== undefined && extra[k] !== null && extra[k] !== "") p.set(k, extra[k]);
      }});
    }}
    return p.toString();
  }}

  async function apiGet(path) {{
    const res = await fetch(path, {{ credentials: "same-origin" }});
    if (!res.ok) {{
      let msg = "HTTP " + res.status;
      try {{
        const body = await res.json();
        if (body && body.detail) msg += ": " + body.detail;
      }} catch (_) {{}}
      throw new Error(msg);
    }}
    return res.json();
  }}

  function renderSvgSeries(series) {{
    if (!series || !series.length) return '<div class="empty">当前时间窗口暂无数据</div>';
    const w = 680, h = 190, padL = 36, padR = 14, padT = 14, padB = 26;
    const iw = w - padL - padR, ih = h - padT - padB;
    const maxVal = Math.max(1, ...series.map(d => d.total || 0));
    const stepX = series.length > 1 ? iw / (series.length - 1) : iw;

    const ptsTotal = series.map((d, i) => {{
      const x = padL + (series.length === 1 ? iw / 2 : i * stepX);
      const y = padT + ih - ((d.total || 0) / maxVal) * ih;
      return x.toFixed(1) + "," + y.toFixed(1);
    }}).join(" ");

    const ptsErr = series.map((d, i) => {{
      const x = padL + (series.length === 1 ? iw / 2 : i * stepX);
      const err = (d.error_4xx || 0) + (d.error_5xx || 0);
      const y = padT + ih - (err / maxVal) * ih;
      return x.toFixed(1) + "," + y.toFixed(1);
    }}).join(" ");

    const firstLbl = esc(series[0].bucket.slice(11, 16) || series[0].bucket.slice(0, 10));
    const lastLbl = esc(series[series.length - 1].bucket.slice(11, 16) || series[series.length - 1].bucket.slice(0, 10));

    return `<svg viewBox="0 0 ${{w}} ${{h}}" style="width:100%;height:auto;display:block;">
      <line x1="${{padL}}" y1="${{padT}}" x2="${{padL}}" y2="${{padT+ih}}" stroke="#e2e6ec" />
      <line x1="${{padL}}" y1="${{padT+ih}}" x2="${{w-padR}}" y2="${{padT+ih}}" stroke="#e2e6ec" />
      <polyline fill="none" stroke="#2563eb" stroke-width="2.2" points="${{ptsTotal}}" />
      <polyline fill="none" stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4 3" points="${{ptsErr}}" />
      <text x="4" y="${{padT+10}}" fill="#5c667a" font-size="11">${{maxVal}}</text>
      <text x="4" y="${{padT+ih}}" fill="#5c667a" font-size="11">0</text>
      <text x="${{padL}}" y="${{h-6}}" fill="#5c667a" font-size="11">${{firstLbl}}</text>
      <text x="${{w-padR-36}}" y="${{h-6}}" fill="#5c667a" font-size="11">${{lastLbl}}</text>
    </svg>
    <div style="font-size:12px;color:var(--muted);margin-top:4px;">
      <span style="color:#2563eb;">━━ 总请求</span> &nbsp;
      <span style="color:#dc2626;">┄┄ 4xx/5xx 错误</span>
    </div>`;
  }}

  function renderBars(rows, keyName, colorMap) {{
    if (!rows || !rows.length) return '<div class="empty">暂无分布数据</div>';
    const max = Math.max(1, ...rows.map(r => r.count || 0));
    return rows.map(r => {{
      const pct = Math.round(((r.count || 0) / max) * 100);
      const color = (colorMap && colorMap[r[keyName]]) || "var(--accent)";
      return `<div class="bar-row">
        <div class="bar-label mono">${{esc(r[keyName])}}</div>
        <div class="bar-track"><div class="bar-fill" style="width:${{pct}}%;background:${{color}};"></div></div>
        <div class="bar-num">${{r.count}}</div>
      </div>`;
    }}).join("");
  }}

  function renderOverview(overview, routes, errors) {{
    const s = overview.summary || {{}};
    document.getElementById("overviewKpis").innerHTML = [
      ["总请求量", s.total_requests ?? 0, "RPS: " + (s.rps ?? 0)],
      ["成功率", fmtPct(s.success_rate), "4xx: " + fmtPct(s.error_4xx_rate) + " · 5xx: " + fmtPct(s.error_5xx_rate)],
      ["P95 / P99 延迟", fmtMs(s.p95_ms), "P50: " + fmtMs(s.p50_ms) + " · P99: " + fmtMs(s.p99_ms)],
      ["平均延迟", fmtMs(s.avg_duration_ms), "活跃路由: " + (s.active_routes ?? 0)]
    ].map(([label, val, sub]) => `<div class="card">
      <div class="kpi-label">${{esc(label)}}</div>
      <div class="kpi-val">${{esc(val)}}</div>
      <div class="kpi-sub">${{esc(sub)}}</div>
    </div>`).join("");

    document.getElementById("seriesHint").textContent = (overview.series || []).length + " 个时间桶";
    document.getElementById("overviewChart").innerHTML = renderSvgSeries(overview.series || []);
    document.getElementById("statusDist").innerHTML = renderBars(overview.status_distribution, "status_class", {{
      "2xx": "#16a34a", "3xx": "#2563eb", "4xx": "#d97706", "5xx": "#dc2626"
    }});
    document.getElementById("authDist").innerHTML = renderBars(overview.auth_sources, "auth_type", {{
      "api_key": "#2563eb", "anonymous": "#64748b", "invalid_key": "#dc2626"
    }});

    const routeItems = (routes && routes.items) || [];
    if (!routeItems.length) {{
      document.getElementById("routesTable").innerHTML = '<div class="empty">暂无路由统计</div>';
    }} else {{
      document.getElementById("routesTable").innerHTML = `<table>
        <thead><tr><th>方法</th><th>路由模板</th><th>调用量</th><th>4xx</th><th>5xx</th><th>错误率</th><th>Avg</th><th>P95</th><th>P99</th></tr></thead>
        <tbody>${{routeItems.map(it => `<tr class="clickable" data-route="${{esc(it.route_template)}}">
          <td><span class="pill pill-muted mono">${{esc(it.method)}}</span></td>
          <td class="mono">${{esc(it.route_template)}}</td>
          <td>${{it.count}}</td>
          <td>${{it.error_4xx}}</td>
          <td>${{it.error_5xx}}</td>
          <td>${{fmtPct(it.error_rate)}}</td>
          <td>${{fmtMs(it.avg_ms)}}</td>
          <td>${{fmtMs(it.p95_ms)}}</td>
          <td>${{fmtMs(it.p99_ms)}}</td>
        </tr>`).join("")}}</tbody>
      </table>`;
      document.querySelectorAll("#routesTable tr.clickable").forEach(tr => {{
        tr.addEventListener("click", () => {{
          state.route = tr.getAttribute("data-route") || "";
          document.getElementById("filterRoute").value = state.route;
          refreshAll();
        }});
      }});
    }}

    const errItems = (errors && errors.items) || [];
    if (!errItems.length) {{
      document.getElementById("errorsTable").innerHTML = '<div class="empty">当前窗口无 >=400 错误</div>';
    }} else {{
      document.getElementById("errorsTable").innerHTML = `<table>
        <thead><tr><th>时间 (UTC)</th><th>方法</th><th>路由</th><th>状态</th><th>来源</th><th>Token</th><th>耗时</th><th>错误码</th></tr></thead>
        <tbody>${{errItems.map(e => `<tr>
          <td class="mono">${{esc(e.occurred_at)}}</td>
          <td class="mono">${{esc(e.method)}}</td>
          <td class="mono">${{esc(e.route_template)}}</td>
          <td><span class="pill ${{e.status_code >= 500 ? "pill-err" : "pill-warn"}}">${{e.status_code}}</span></td>
          <td class="mono">${{esc(e.auth_type)}}</td>
          <td class="mono">${{esc(e.api_key_name || e.api_key_prefix || "-")}}</td>
          <td>${{e.duration_ms}} ms</td>
          <td class="mono">${{esc(e.error_code || "-")}}</td>
        </tr>`).join("")}}</tbody>
      </table>`;
    }}
  }}

  function renderTokens(keysData) {{
    const s = keysData.summary || {{}};
    document.getElementById("tokenKpis").innerHTML = [
      ["Token 总调用", s.total_key_requests ?? 0, "当前生效 Token 调用"],
      ["活跃 Token 数", s.active_key_count ?? 0, "在窗口内有访问记录"],
      ["401 无效尝试", s.unauthorized_401_count ?? 0, "含缺失与非法 Token"],
      ["403 禁访拦截", s.forbidden_403_count ?? 0, "含 /stats* 越权拦截"]
    ].map(([label, val, sub]) => `<div class="card">
      <div class="kpi-label">${{esc(label)}}</div>
      <div class="kpi-val">${{esc(val)}}</div>
      <div class="kpi-sub">${{esc(sub)}}</div>
    </div>`).join("");

    const items = keysData.items || [];
    if (!items.length) {{
      document.getElementById("tokensTable").innerHTML = '<div class="empty">暂无 Token 调用记录</div>';
    }} else {{
      document.getElementById("tokensTable").innerHTML = `<table>
        <thead><tr><th>前缀</th><th>名称</th><th>状态</th><th>调用量</th><th>占比</th><th>4xx</th><th>5xx</th><th>P95</th><th>最近活跃</th></tr></thead>
        <tbody>${{items.map(k => `<tr class="clickable" data-key="${{esc(k.api_key_id)}}">
          <td class="mono">${{esc(k.api_key_prefix)}}</td>
          <td class="mono">${{esc(k.api_key_name)}}</td>
          <td><span class="pill ${{k.status === "active" ? "pill-ok" : "pill-muted"}}">${{esc(k.status)}}</span></td>
          <td>${{k.count}}</td>
          <td>${{fmtPct(k.share)}}</td>
          <td>${{k.error_4xx}}</td>
          <td>${{k.error_5xx}}</td>
          <td>${{fmtMs(k.p95_ms)}}</td>
          <td class="mono">${{esc(k.last_seen_at || "-")}}</td>
        </tr>`).join("")}}</tbody>
      </table>`;
      document.querySelectorAll("#tokensTable tr.clickable").forEach(tr => {{
        tr.addEventListener("click", () => loadKeyDrill(tr.getAttribute("data-key")));
      }});
    }}
  }}

  async function loadKeyDrill(keyId) {{
    if (!keyId) return;
    state.selectedKeyId = keyId;
    const box = document.getElementById("tokenDrill");
    box.classList.remove("hidden");
    box.innerHTML = '<div class="empty">加载下钻详情中...</div>';
    try {{
      const d = await apiGet("/stats/api/api-keys/" + encodeURIComponent(keyId) + "?" + buildParams());
      const k = d.key || {{}};
      box.innerHTML = `
        <div class="section-title">
          <span>Token 下钻：<span class="mono">${{esc(k.api_key_name || keyId)}}</span> (${{esc(k.api_key_prefix || "-")}})</span>
          <button class="btn" id="closeDrillBtn" type="button">关闭</button>
        </div>
        <div style="font-size:12px;color:var(--muted);margin-bottom:10px;">
          状态: <b>${{esc(k.status)}}</b> · 调用量: <b>${{k.count ?? 0}}</b> · 4xx: <b>${{k.error_4xx ?? 0}}</b> · 5xx: <b>${{k.error_5xx ?? 0}}</b> · P95: <b>${{fmtMs(k.p95_ms)}}</b>
        </div>
        <div style="margin-bottom:12px;">${{renderSvgSeries(d.series || [])}}</div>
        <div class="split-grid" style="margin-bottom:0;">
          <div class="card">
            <div class="section-title"><span>Top 路由</span></div>
            ${{(d.top_routes || []).length ? `<table><thead><tr><th>方法</th><th>路由</th><th>次数</th><th>P95</th></tr></thead><tbody>${{
              d.top_routes.map(r => `<tr><td class="mono">${{esc(r.method)}}</td><td class="mono">${{esc(r.route_template)}}</td><td>${{r.count}}</td><td>${{fmtMs(r.p95_ms)}}</td></tr>`).join("")
            }}</tbody></table>` : '<div class="empty">无记录</div>'}}
          </div>
          <div class="card">
            <div class="section-title"><span>最近错误</span></div>
            ${{(d.recent_errors || []).length ? `<table><thead><tr><th>时间</th><th>状态</th><th>路由</th></tr></thead><tbody>${{
              d.recent_errors.slice(0, 15).map(e => `<tr><td class="mono">${{esc(e.occurred_at.slice(11,19))}}</td><td>${{e.status_code}}</td><td class="mono">${{esc(e.route_template)}}</td></tr>`).join("")
            }}</tbody></table>` : '<div class="empty">无错误</div>'}}
          </div>
        </div>
      `;
      document.getElementById("closeDrillBtn").addEventListener("click", () => {{
        state.selectedKeyId = null;
        box.classList.add("hidden");
      }});
    }} catch (err) {{
      box.innerHTML = '<div class="empty">加载失败: ' + esc(err.message) + '</div>';
    }}
  }}

  async function refreshAll() {{
    const banner = document.getElementById("errBanner");
    banner.style.display = "none";
    try {{
      if (state.tab === "overview") {{
        const [ov, rt, er] = await Promise.all([
          apiGet("/stats/api/overview?" + buildParams()),
          apiGet("/stats/api/routes?" + buildParams({{ sort: state.sort, limit: 50 }})),
          apiGet("/stats/api/errors?" + buildParams({{ limit: 100 }}))
        ]);
        renderOverview(ov, rt, er);
      }} else {{
        const keys = await apiGet("/stats/api/api-keys?" + buildParams());
        renderTokens(keys);
        if (state.selectedKeyId) await loadKeyDrill(state.selectedKeyId);
      }}
    }} catch (err) {{
      banner.textContent = "统计数据加载失败：" + err.message;
      banner.style.display = "block";
    }}
  }}

  document.querySelectorAll(".range-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll(".range-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      state.range = btn.getAttribute("data-range");
      refreshAll();
    }});
  }});

  document.querySelectorAll(".tab-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      state.tab = btn.getAttribute("data-tab");
      document.getElementById("tabOverview").classList.toggle("hidden", state.tab !== "overview");
      document.getElementById("tabTokens").classList.toggle("hidden", state.tab !== "tokens");
      refreshAll();
    }});
  }});

  document.getElementById("filterMethod").addEventListener("change", e => {{ state.method = e.target.value; refreshAll(); }});
  document.getElementById("filterStatus").addEventListener("change", e => {{ state.status_class = e.target.value; refreshAll(); }});
  document.getElementById("filterAuth").addEventListener("change", e => {{ state.auth_type = e.target.value; refreshAll(); }});
  document.getElementById("filterRoute").addEventListener("change", e => {{ state.route = e.target.value.trim(); refreshAll(); }});
  document.getElementById("routeSort").addEventListener("change", e => {{ state.sort = e.target.value; refreshAll(); }});
  document.getElementById("refreshBtn").addEventListener("click", refreshAll);
  document.getElementById("invalidDrillBtn").addEventListener("click", () => loadKeyDrill("__invalid__"));
  document.getElementById("clearFiltersBtn").addEventListener("click", () => {{
    state.method = ""; state.status_class = ""; state.auth_type = ""; state.route = "";
    document.getElementById("filterMethod").value = "";
    document.getElementById("filterStatus").value = "";
    document.getElementById("filterAuth").value = "";
    document.getElementById("filterRoute").value = "";
    refreshAll();
  }});

  refreshAll();
}})();
</script>
</body>
</html>
"""
