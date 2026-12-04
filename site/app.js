// Everything shown here comes from data/results.json, generated from real recorded runs.
"use strict";
const $ = (id) => document.getElementById(id);
const pct = (x) => (x == null ? "–" : (100 * x).toFixed(1) + " %");
const sec = (x) => (x == null ? "–" : Number(x).toFixed(1) + " s");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const ORDER = ["none", "rules", "llm", "hybrid"];
const FAULTS = ["crash", "latency", "error_burst", "memory_leak", "dependency_down", "bad_config"];

function table(rows, cols, hl) {
  const h = "<tr>" + cols.map((c) => `<th>${c[1]}</th>`).join("") + "</tr>";
  const b = rows.map((r) => `<tr class="${hl && hl(r) ? "hl" : ""}">` +
    cols.map((c) => `<td>${c[2] ? c[2](r[c[0]], r) : esc(r[c[0]] ?? "–")}</td>`).join("") + "</tr>").join("");
  return `<table>${h}${b}</table>`;
}

fetch("data/results.json").then((r) => r.json()).then((D) => {
  const S = D.summary.strategies, PF = D.summary.per_fault;
  const ss = ORDER.filter((s) => S[s]);
  const best = ["hybrid", "rules", "llm"].find((s) => S[s]);
  const none = S.none;
  const stat = (v, l) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`;
  if (best) {
    const b = S[best];
    $("headline").innerHTML =
      stat(pct(b.recovery_rate), `of injected faults healed (${b.label}, ${b.trials} trials)`) +
      stat(sec(b.mttr_s_median), "median time to recovery") +
      stat(pct(b.top1), "root cause ranked #1") +
      stat(sec(b.mttd_s_median), "median time to detect") +
      stat(`${b.false_alarms}`, `false alarms in ${b.quiet_minutes} fault-free min`) +
      (none ? stat(pct(none.recovery_rate), "recovered with no healing (baseline)") : "");
  }
  const metrics = [
    ["trials", "trials", (v) => v],
    ["detection_rate", "detection rate", pct],
    ["false_alarms", "false alarms (fault-free)", (v, d) => `${v} in ${d.quiet_minutes} min`],
    ["mttd_s_median", "MTTD median", sec],
    ["top1", "top-1 localisation", pct],
    ["top3", "top-3 localisation", pct],
    ["recovery_rate", "recovered ≤ 60 s", pct],
    ["remediation_success", "healed by an action", pct],
    ["first_action_correct", "first action correct", pct],
    ["actions_per_incident", "actions per incident", (v) => (v == null ? "–" : v)],
    ["mttr_s_median", "MTTR median", sec],
    ["mttr_s_p90", "MTTR p90", sec],
    ["user_failed", "failed user requests", (v, d) => `${v} / ${d.user_requests}`],
    ["llm_calls", "LLM calls", (v) => v],
    ["llm_ms_median", "LLM latency median", (v) => (v == null ? "–" : (v / 1000).toFixed(1) + " s")],
    ["llm_valid_rate", "LLM answers valid", pct],
  ];
  $("overall").innerHTML = "<table><tr><th>metric</th>" + ss.map((s) => `<th>${esc(S[s].label)}</th>`).join("") + "</tr>" +
    metrics.map(([k, l, f]) => `<tr><td>${l}</td>` + ss.map((s) => `<td>${f(S[s][k], S[s])}</td>`).join("") + "</tr>").join("") + "</table>";
  $("perfault").innerHTML = "<table><tr><th>fault</th>" + ss.map((s) => `<th>${esc(S[s].label)}<br><span class="note">recovered · MTTR med · top-1 · failed req/trial</span></th>`).join("") + "</tr>" +
    FAULTS.filter((f) => PF[f]).map((f) => `<tr><td>${f}</td>` + ss.map((s) => {
      const d = PF[f][s]; return d ? `<td>${pct(d.recovered)} · ${sec(d.mttr_s_median)} · ${pct(d.top1)} · ${d.user_failed_per_trial}</td>` : "<td>–</td>";
    }).join("") + "</tr>").join("") + "</table>";

  // trials explorer
  const fs = $("fstrat"), ff = $("ffault");
  fs.innerHTML = `<option value="">all strategies</option>` + ss.map((s) => `<option value="${s}">${esc(S[s].label)}</option>`).join("");
  ff.innerHTML = `<option value="">all faults</option>` + FAULTS.map((f) => `<option>${f}</option>`).join("");
  const tick = (v) => (v === "True" ? '<span class="ok">✓</span>' : v === "False" ? '<span class="bad">✗</span>' : "–");
  const drawTrials = () => {
    const rows = D.trials.filter((r) => (!fs.value || r.strategy === fs.value) && (!ff.value || r.fault === ff.value));
    $("ttable").innerHTML = table(rows, [["strategy", "strategy"], ["fault", "fault"], ["service", "target"], ["detected", "det.", tick],
      ["mttd_s", "MTTD s"], ["localised_as", "ranked #1"], ["top1", "top-1", tick], ["status", "status", (v) => `<span class="pill p-${esc(v)}">${esc(v)}</span>`],
      ["mttr_s", "MTTR s", (v) => v || "–"], ["actions", "actions", (v) => esc(v || "–")], ["first_action_correct", "1st ok", tick],
      ["user_failed", "failed req", (v, r) => `${v}/${r.user_requests}`]]);
  };
  fs.onchange = ff.onchange = drawTrials; drawTrials();

  // live checks
  const L = D.live_checks;
  $("live").innerHTML = L ? `<p><strong>${L.passed}/${L.total}</strong> checks passed (${esc(L.at)}).</p>` +
    table(L.checks, [["ok", "", (v) => (v ? '<span class="ok">PASS</span>' : '<span class="bad">FAIL</span>')], ["feature", "feature"], ["detail", "detail", (v) => `<span class="note">${esc(v)}</span>`]])
    : '<p class="note">Not run yet.</p>';

  setupReplay(D.replay || [], S);
});

const POS = { gateway: [70, 130], orders: [230, 60], inventory: [230, 200], payments: [400, 60], db: [400, 200], bank: [490, 130] };
const EDGES = [["gateway", "orders"], ["gateway", "inventory"], ["orders", "inventory"], ["orders", "payments"]];
const EXT = [["orders", "db"], ["inventory", "db"], ["payments", "bank"]];
let timer = null;

function setupReplay(R, S) {
  if (!R.length) { $("rmeta").textContent = "no recorded incidents yet"; return; }
  const sel = $("rsel");
  sel.innerHTML = R.map((x, i) => `<option value="${i}">${esc(S[x.strategy]?.label || x.strategy)} · ${x.fault} on ${x.target} · ${x.status}</option>`).join("");
  const def = R.findIndex((x) => x.strategy === "hybrid" && x.fault === "dependency_down");
  sel.value = String(def >= 0 ? def : 0);
  const load = () => { clearInterval(timer); render(R[+sel.value], Infinity); };
  sel.onchange = load;
  $("rplay").onclick = () => {
    const inc = R[+sel.value]; clearInterval(timer);
    const end = Math.max(...inc.timeline.map((e) => e.t), 0) + 1;
    let t = -inc.injected_to_detect_s - 0.5;
    timer = setInterval(() => { t += 0.25; render(inc, t); if (t > end) clearInterval(timer); }, 125); // 2x real time
  };
  load();
}

function state(inc, t) {
  const st = {}; let note = "";
  for (const n of Object.keys(POS)) st[n] = "ok";
  if (t >= -inc.injected_to_detect_s) { note = `fault injected: ${inc.fault} on ${inc.target}`; }
  let suspect = null, acting = null, done = null;
  for (const e of inc.timeline) {
    if (e.t > t) break;
    if (e.event === "detected") for (const s of Object.keys(e.trigger || {})) st[s] = "warn";
    if (e.event === "diagnosing") suspect = (e.suspects || [])[0];
    if (e.event === "action_started") acting = `${e.action}(${e.service})`;
    if (e.event === "action_not_verified") acting = `${e.action} ✗${e.undone ? " (undone)" : ""}`;
    if (["resolved", "recovered", "escalated", "closed", "rejected", "proposed_recovered"].includes(e.event)) done = e.event;
  }
  if (suspect) st[suspect] = "bad";
  if (done === "resolved" || done === "recovered") for (const n of Object.keys(st)) st[n] = "ok";
  return { st, note, suspect, acting, done };
}

function render(inc, t) {
  const { st, suspect, acting, done } = state(inc, t);
  const col = { ok: "#15803d", warn: "#a16207", bad: "#b91c1c" };
  const g = [];
  for (const [a, b] of EDGES) { const [x1, y1] = POS[a], [x2, y2] = POS[b]; g.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#94a3b8" stroke-width="2"/>`); }
  for (const [a, b] of EXT) { const [x1, y1] = POS[a], [x2, y2] = POS[b]; g.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#cbd5e1" stroke-dasharray="4 4"/>`); }
  for (const [n, [x, y]] of Object.entries(POS)) {
    const ext = n === "db" || n === "bank";
    const injected = t >= -inc.injected_to_detect_s && n === inc.target && !(done === "resolved" || done === "recovered");
    g.push(`<circle cx="${x}" cy="${y}" r="${ext ? 18 : 30}" fill="#fff" stroke="${ext ? "#cbd5e1" : col[st[n]]}" stroke-width="${n === suspect ? 5 : 3}"/>`);
    if (injected) g.push(`<circle cx="${x}" cy="${y}" r="38" fill="none" stroke="#7e22ce" stroke-dasharray="3 3"/>`);
    g.push(`<text x="${x}" y="${y + 4}" text-anchor="middle">${n}</text>`);
    if (n === suspect) g.push(`<text x="${x}" y="${y - 42}" text-anchor="middle" fill="#b91c1c">suspect #1</text>`);
  }
  const status = done ? done : acting ? "acting: " + acting : suspect ? "diagnosing" : t >= 0 ? "detected" : t >= -inc.injected_to_detect_s ? "fault injected" : "steady";
  g.push(`<text x="10" y="250" fill="#475569">t = ${isFinite(t) ? t.toFixed(1) + " s (from detection)" : "end"} · ${esc(status)}</text>`);
  $("rmap").innerHTML = g.join("");
  $("rmeta").innerHTML = `ground truth: <b>${esc(inc.fault)}</b> on <b>${esc(inc.target)}</b> · detected after ${inc.injected_to_detect_s}s · ` +
    `<span class="pill p-${esc(inc.status)}">${esc(inc.status)}</span>` + (inc.mttr_s ? ` · MTTR ${inc.mttr_s}s` : "") +
    ` · failed user requests ${inc.user_failed}/${inc.user_requests}`;
  $("rrank").innerHTML = "<b>Ranking:</b> " + (inc.ranking || []).map((r) => `${esc(r.service)} (${r.score})`).join(", ") +
    "<br>" + (inc.ranking?.[0]?.evidence || []).map((e) => "• " + esc(e)).join("<br>");
  const d = inc.diagnosis || {};
  $("rdiag").innerHTML = `<p><b>Diagnoser:</b> ${esc(d.diagnoser)}${d.fault_class ? ` · class <b>${esc(d.fault_class)}</b>` : ""}` +
    `${d.llm_ms ? ` · LLM ${(d.llm_ms / 1000).toFixed(1)} s` : ""}<br><b>Plan:</b> ${esc((d.candidates || []).join(" → "))}` +
    `${d.explanation ? `<br><span class="note">${esc(d.explanation)}</span>` : ""}</p>`;
  $("rtl").innerHTML = `<div class="ev ${t >= -inc.injected_to_detect_s ? "on" : ""}"><b>${(-inc.injected_to_detect_s).toFixed(1)}s</b> fault injected (ground truth, hidden from Resilix)</div>` +
    inc.timeline.map((e) => {
      const { t: et, event, ...rest } = e;
      const extra = Object.keys(rest).length ? " " + esc(JSON.stringify(rest).slice(0, 200)) : "";
      return `<div class="ev ${et <= t ? "on" : ""}"><b>+${et.toFixed(1)}s</b> <strong>${esc(event)}</strong><span class="note">${extra}</span></div>`;
    }).join("");
}
