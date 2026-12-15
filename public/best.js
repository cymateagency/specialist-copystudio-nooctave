/* Find the best campaign: shared by Lead Search and Copy Studio, so the deep research runs once per client.
   Thorough research (lib/research.py, mode "thorough") + an argued pick (strategy, thorough) are saved at
   research/<client>, with the campaign chosen to run ("picked"). Whichever page runs it first, the other reuses it:
   the pick fills Lead Search's filters and Copy Studio's brief.

   window.gtmBest = { load, has, run, render, pick, askFor, picked }  */
(() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ls = k => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
  async function post(path, body) {
    let r;
    try { r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "x-gtm-key": ls("gtm:key") }, body: JSON.stringify(body) }); }
    catch { throw new Error("The server didn't answer. Check your connection and try again."); }
    const js = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(js.error || "Server error " + r.status);
    return js;
  }
  const list = x => Array.isArray(x) ? x : x ? [x] : [];
  const linkify = t => esc(t).replace(/https?:\/\/[^\s)<]+/g, u => `<a href="${u}" target="_blank" rel="noopener">${u.length > 60 ? u.slice(0, 57) + "..." : u}</a>`);

  function learnText(L) {  // the client's Smartlead history, short, for the strategy
    if (!L?.performance?.length) return "";
    const perf = L.performance.slice(0, 15).map(r => `${r.name} [${r.status}]: ${r.unique_leads_sent} leads, ${r.reply_rate}% reply, ${r.positive_rate}% positive`).join("\n");
    const copy = (L.copy_of_best_and_worst || []).map(r => `== ${String(r.label || "").toUpperCase()}: ${r.name} (${r.positive_rate}% positive)\n`
      + (r.sequence || []).slice(0, 1).map(s => (s.variants || []).slice(0, 1).map(v => `Subject: ${v.subject}\n${String(v.body || "").slice(0, 700)}`).join("\n")).join("\n")).join("\n\n");
    return (perf + "\n\n" + copy).slice(0, 12000);
  }

  async function load(client) {
    if (!client) return null;
    const r = await post("/api/research", { action: "get", client });
    return r.exists ? r : null;
  }
  const has = R => !!(R?.strategy?.thorough && R?.strategy?.campaigns?.length);
  const picked = R => has(R) && R.picked ? R.strategy.campaigns[R.picked.index] || null : null;

  /* The full run. prog(key, state, text) shows progress; returns the saved research. */
  async function run(client, { website, profile, prog, who }) {
    prog("hist", "run", `Reading ${client}'s past Smartlead campaigns`);
    let history = "";
    try {
      const js = await post("/api/tool", { tool: "smartlead_learnings", input: { client, top: 4, scan: 30 } });
      const L = js.payload || {}; history = learnText(L);
      prog("hist", "ok", L.campaigns_with_100_plus_sent ? `Smartlead: ${L.campaigns_with_100_plus_sent} sent campaigns to learn from` : "Smartlead: " + (L.message || "no sent campaigns yet"));
    } catch (e) { prog("hist", "no", "Smartlead history skipped: " + String(e.message || e).split(". ")[0]); }
    prog("res", "run", `Researching ${website} and its market in depth (10 to 14 web searches; 2 to 3 minutes)`);
    const m = await post("/api/research", { action: "market", client, profile, website, mode: "thorough", who });
    prog("res", "ok", `Research done: ${m.searches} web searches and page reads in ${Math.round(m.seconds / 6) / 10} min${m.site_read ? "" : " (their site blocked reading; worked from the web)"}`);
    prog("pick", "run", "Comparing segments and arguing the best campaign to run first (2 to 3 minutes)");
    await post("/api/research", { action: "strategy", client, profile, brief: m.brief, thorough: true, history, who });
    prog("pick", "ok", "Best campaign picked, with the reasoning and two alternatives");
    return load(client);
  }

  async function pick(client, index, from) {
    return (await post("/api/research", { action: "pick", client, index, from, who: ls("gtm:who") })).picked;
  }

  const askFor = c => [`Campaign: ${c.name}.`, `Who: ${c.icp}`, `Pain: ${c.pain}`, `Angle: ${c.angle}`, c.proof_to_use && `Proof: ${c.proof_to_use}`,
    c.first_test && `First A/B test: ${c.first_test}`, "Goal: book a meeting."].filter(Boolean).join("\n");

  /* The pick and its reasoning. useLabel: the button text; onUse(campaign, index). */
  function render(el, R, { useLabel, onUse }) {
    if (!has(R)) { el.innerHTML = ""; return; }
    const txt = R.strategy.text || "", i = txt.indexOf("Why #1");
    const why = i >= 0 ? txt.slice(i).split(/\n── /)[0].replace(/^Why #1[^\n]*\n/, "").trim() : "";
    const cs = R.strategy.campaigns, pk = R.picked;
    const when = t => t ? new Date(t).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
    const card = (c, k) => `<div class="pick${k === 0 ? " top" : ""}">
        <h3>${k === 0 ? "Run this first: " : `#${k + 1} alternative: `}${esc(c.name)}${pk?.index === k ? ` <span class="chip good">chosen${pk.from ? " in " + esc(pk.from) : ""}</span>` : ""}</h3>
        <div class="note">${esc(c.persona || "")}${c.template ? ` · template: ${esc(c.template)}` : ""}</div>
        ${k === 0 && why ? `<span class="lbl">Why this is the best campaign to run first</span><div style="white-space:pre-wrap">${linkify(why)}</div>` : ""}
        <span class="lbl">Pain</span><div>${esc(c.pain || "")}</div>
        <span class="lbl">Angle</span><div>${esc(c.angle || "")}</div>
        <span class="lbl">Who</span><div>${esc(c.icp || "")}</div>
        ${c.reasoning ? `<span class="lbl">Reasoning</span><div>${esc(c.reasoning)}</div>` : ""}
        ${list(c.evidence).length ? `<span class="lbl">Evidence from the research</span><ul>${list(c.evidence).map(x => `<li>${linkify(x)}</li>`).join("")}</ul>` : ""}
        ${c.proof_to_use ? `<span class="lbl">Proof to use</span><div>${esc(c.proof_to_use)}</div>` : ""}
        ${c.list_size ? `<span class="lbl">List size</span><div>${esc(c.list_size)}</div>` : ""}
        ${list(c.risks).length ? `<span class="lbl">Risks</span><ul>${list(c.risks).map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
        ${c.first_test ? `<span class="lbl">First thing to A/B test</span><div>${esc(c.first_test)}</div>` : ""}
        ${c.vs_others ? `<span class="lbl">${k === 0 ? "Why it beats the other two" : "Why it ranks lower"}</span><div>${esc(c.vs_others)}</div>` : ""}
        <div class="row" style="margin-top:10px"><button type="button" class="btn${k === 0 ? " primary" : ""}" data-usebest="${k}">${esc(useLabel)}</button></div></div>`;
    el.innerHTML = `<p class="note" style="margin:10px 0 0">Research from ${esc(when(R.strategy_at || R.market_at))}${R.market?.searches ? ` · ${R.market.searches} web searches` : ""}. It's shared with ${location.pathname.includes("copy") ? "Lead Search" : "Copy Studio"}, so it isn't run twice.</p>`
      + card(cs[0], 0)
      + `<details style="margin-top:10px"${pk?.index > 0 ? " open" : ""}><summary class="note" style="cursor:pointer">The two alternatives and why they rank lower</summary>${cs.slice(1).map((c, k) => card(c, k + 1)).join("")}</details>`
      + `<details style="margin-top:8px"><summary class="note" style="cursor:pointer">The full research</summary><pre class="brief" style="white-space:pre-wrap">${esc(R.market?.brief || "")}</pre></details>`
      + `<details style="margin-top:8px"><summary class="note" style="cursor:pointer">The full strategy</summary><pre class="brief" style="white-space:pre-wrap">${esc(txt)}</pre></details>`;
    el.querySelectorAll("[data-usebest]").forEach(b => b.onclick = () => onUse(cs[+b.dataset.usebest], +b.dataset.usebest));
  }

  /* Styles for the cards and the two start options, so both pages look the same. */
  const css = `.modes{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:10px 0 4px}
.mode{display:flex;gap:10px;align-items:flex-start;border:1px solid var(--line);border-radius:8px;padding:10px 12px;cursor:pointer;font-weight:400}
.mode:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.mode input{width:auto;margin-top:3px}.mode b{display:block}
.pick{border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin-top:10px}
.pick.top{border:2px solid var(--accent)}.pick h3{margin:0 0 4px;font-size:15px}
.pick ul{margin:4px 0 0 18px;padding:0}.pick .lbl{font-weight:600;margin-top:8px;display:block}
@media (max-width:700px){.modes{grid-template-columns:1fr}}`;
  const st = document.createElement("style"); st.textContent = css; document.head.append(st);

  window.gtmBest = { load, has, run, render, pick, askFor, picked };
})();
