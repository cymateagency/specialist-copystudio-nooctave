/* The session bar on every page: which client, which job, where you are, and the one next step.
   A session is one client + one journey (lib/sessions.py). The current one is kept in this browser
   (localStorage "gtm:session"); ?s=<id> in a link switches to it. Step states come from the server, so they
   are true for everyone on the team. Pages read window.gtmSession (client, search_id) to fill themselves in. */
/* Links the team fills in once. payloadVideo: the Loom showing how to paste the in-app payload in AI Ark. */
window.GTM_LINKS = Object.assign({ payloadVideo: "" }, window.GTM_LINKS || {});
/* For now this (no-Octave) terminal is for copy only. The other stages stay in the code but are hidden
   and blocked. To turn a stage back on, add it here: "context", "pmf", "leads", "setup". */
window.GTM_STAGES_ON = ["copy"];

(() => {
  const KEY = "gtm:session";
  const ls = { get: k => { try { return localStorage.getItem(k) || ""; } catch { return ""; } },
               set: (k, v) => { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch {} } };
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const qs = new URLSearchParams(location.search);
  if (qs.get("s")) ls.set(KEY, qs.get("s"));

  const pageNow = () => {
    const p = location.pathname;
    if (p.endsWith("/context.html")) return "context";
    if (p.endsWith("/pmf.html")) return "pmf";
    if (p.endsWith("/leads.html")) return "leads";
    if (p.endsWith("/signals.html")) return "leads";  // picking target companies is part of the lead list now
    if (p.endsWith("/copy.html")) return "copy";
    if (p.endsWith("/build.html")) return { "#emails": "copy", "#setup": "setup" }[location.hash] || "leads";
    return "home";
  };
  let PAGE = pageNow();
  const ON = k => k === "home" || window.GTM_STAGES_ON.includes(k);
  const stageOf = href => {  // which stage a link goes to (null for anything that isn't a stage page)
    let u; try { u = new URL(href, location.href); } catch { return null; }
    if (u.origin !== location.origin) return null;
    const p = u.pathname;
    if (p.endsWith("/context.html")) return "context";
    if (p.endsWith("/pmf.html")) return "pmf";
    if (p.endsWith("/copy.html")) return "copy";
    if (p.endsWith("/leads.html") || p.endsWith("/signals.html")) return "leads";
    if (p.endsWith("/build.html")) return { "#emails": "copy", "#setup": "setup" }[u.hash] || "leads";
    return null;
  };
  const lock = () => {
    if (!ON(PAGE)) {  // a stage that's off: show a note instead of the page
      if (!document.getElementById("stageOff")) {
        const st = document.createElement("style");
        st.textContent = "body.stage-off .wrap > :not(header):not(#sbar):not(#stageOff){display:none!important}";
        document.head.append(st);
        const p = document.createElement("section"); p.className = "panel"; p.id = "stageOff";
        p.innerHTML = `<h2>This isn't available here for now</h2><p>For now this terminal is for writing copy only.</p>
          <p style="margin-top:12px"><a class="btn primary" href="/copy.html">Open Copy Studio</a></p>`;
        const h = document.querySelector(".wrap > header"); if (h) h.after(p); else document.body.prepend(p);
      }
      document.body.classList.add("stage-off");
    } else document.body.classList.remove("stage-off");
    // hide every link and button that goes to a stage that's off
    document.querySelectorAll("a[href]").forEach(a => { const k = stageOf(a.getAttribute("href")); if (k && !ON(k)) a.hidden = true; });
  };
  const lockSoon = () => { lock(); new MutationObserver(() => lock()).observe(document.body, { childList: true, subtree: true }); };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", lockSoon); else lockSoon();
  const ICON = { done: "✓", waiting: "…", doing: "●", todo: "" };

  async function api(body) {
    const r = await fetch("/api/sessions", { method: "POST", headers: { "Content-Type": "application/json", "x-gtm-key": ls.get("gtm:key") }, body: JSON.stringify(body) });
    const js = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(js.error || "Server error " + r.status), { status: r.status });
    return js;
  }

  let current = null, list = [], readyResolve;
  const ready = new Promise(r => { readyResolve = r; });

  function nav() {
    const s = current;
    const q = s ? `client=${encodeURIComponent(s.client)}` : "";
    const step = k => s?.steps?.find(x => x.key === k)?.url;
    const links = [["home", "/", "Home"], ["context", step("context") || "/context.html" + (q ? "?" + q : ""), "Client context"],
      ["pmf", step("pmf") || "/pmf.html" + (q ? "?" + q : ""), "PMF matrix"],
      ["leads", step("leads") || "/leads.html#new", "Lead list"], ["copy", step("copy") || "/copy.html" + (q ? "?" + q : ""), "Copy"],
      ["setup", step("setup") || "/leads.html#list", "Smartlead setup"]];
    return links.filter(([k]) => ON(k)).map(([k, href, t]) => `<a href="${esc(href)}"${PAGE === k ? ' aria-current="page"' : ""}>${t}</a>`).join("");
  }

  function render() {
    const header = document.querySelector("header.top, .wrap > header");
    if (header) {  // one navigation on every page
      header.querySelectorAll(":scope > nav, :scope > a[href]").forEach(e => e.remove());
      let n = header.querySelector(".gtm-nav");
      if (!n) { n = document.createElement("nav"); n.className = "gtm-nav"; n.setAttribute("aria-label", "Stages"); header.querySelector("h1")?.after(n); }
      n.innerHTML = nav();
    }
    if (PAGE === "home") return;
    let bar = document.getElementById("sbar");
    if (!bar) {
      bar = document.createElement("section"); bar.id = "sbar"; bar.className = "sbar"; bar.setAttribute("aria-label", "Session");
      const wrap = document.querySelector(".wrap");
      const after = wrap?.querySelector(":scope > header");
      if (after) after.after(bar); else if (wrap) wrap.prepend(bar); else document.body.prepend(bar);
    }
    const s = current;
    if (!s) {
      bar.innerHTML = `<div class="sbar-top"><span class="sbar-k">No session</span><span class="hint">Start one on Home: pick the client and tick what you're doing, and every step is laid out for you.</span><a class="btn primary sm" href="/">Start a session</a></div>`;
      return;
    }
    const others = list.filter(x => x.id !== s.id);
    const nx = s.next, here = s.steps.find(x => x.key === PAGE);
    let next = "";
    if (!nx) next = `<span class="chip good">All done</span>`;
    else if (here && here.then && nx.key === PAGE) next = `<a class="btn primary" href="${esc(here.then)}">Next: each lead's emails →</a>`;
    else if (here && here.state !== "done" && nx.key === PAGE && new URL(nx.url, location.origin).pathname !== location.pathname)
      next = `<a class="btn primary" href="${esc(nx.url)}">${esc(nx.label)} →</a>`;  // this step goes on on another page
    else if (here && here.state !== "done" && nx.key === PAGE) next = `<span class="sbar-now">You're on this step: ${esc(here.label)}</span>`;
    else next = `<a class="btn primary" href="${esc(nx.url)}">Next: ${esc(nx.name)} →</a>`;
    bar.innerHTML = `
      <div class="sbar-top">
        <span class="sbar-k">Session</span><b class="sbar-client">${esc(s.client)}</b><span class="chip acc">${esc(s.journey_name)}</span>
        ${s.campaign ? `<span class="hint">${esc(s.campaign)}</span>` : ""}
        <span class="sbar-sw"><label for="sbarSwitch" class="hint" style="margin:0">Switch</label>
          <select id="sbarSwitch"><option value="">${others.length ? "Another session…" : "No other sessions"}</option>${others.map(o => `<option value="${esc(o.id)}">${esc(o.client)} · ${esc(o.journey_name)} (${o.done}/${o.total})</option>`).join("")}</select>
          <a class="btn sm" href="/">New session</a><button type="button" class="btn sm" id="sbarDel">Delete</button></span>
      </div>
      <ol class="sbar-steps">${s.steps.map((x, i) => `<li class="st-${x.state}${x.key === PAGE ? " here" : ""}${x.optional && x.state === "todo" ? " opt" : ""}${x.recommended ? " rec" : ""}"><a href="${esc(x.url)}"${x.why ? ` title="${esc(x.why)}"` : ""}><span class="n">${ICON[x.state] || i + 1}</span><span><b>${esc(x.name)}</b><small>${esc(x.label)}</small></span></a></li>`).join("")}</ol>
      <div class="sbar-next">${next}</div>`;
    bar.querySelector("#sbarSwitch").onchange = e => {
      const id = e.target.value; if (!id) return;
      ls.set(KEY, id);
      const o = list.find(x => x.id === id);
      const u = new URL(o?.next?.url || o?.steps?.[0]?.url || "/", location.origin);
      u.searchParams.set("s", id);  // a new address, so the page always loads fresh for the other client
      location.href = u.pathname + u.search + u.hash;
    };
    bar.querySelector("#sbarDel").onclick = async () => {
      try { if (await window.gtmSession.remove(s)) location.href = "/"; } catch (e) { alert(e.message); }
    };
  }

  async function load() {
    const id = ls.get(KEY);
    try {
      const [one, all] = await Promise.all([id ? api({ action: "get", id }).catch(e => (e.status === 400 ? (ls.set(KEY, ""), null) : null)) : null,
                                            api({ action: "list" }).catch(() => ({ sessions: [] }))]);
      current = one?.session || null; list = all.sessions || [];
    } catch { current = null; }
    render(); readyResolve(current);
    document.dispatchEvent(new CustomEvent("gtm:session", { detail: current }));
    if (current?.hint_due) {  // does this campaign need its companies picked first? read once from the client context
      try {
        const r = await api({ action: "hint", id: current.id, who: ls.get("gtm:who") });
        if (r.session && current && r.session.id === current.id) {
          current = r.session; render();
          document.dispatchEvent(new CustomEvent("gtm:session", { detail: current }));
        }
      } catch {}
    }
  }

  /* The one "what now" box every step shows: title, a line of why, the main button, optional second button. */
  window.gtmNext = (title, text, main, second) => `<div class="nextbox" role="status"><span class="nextbox-k">Next step</span>
    <b>${esc(title)}</b>${text ? `<p>${text}</p>` : ""}${main || second ? `<div class="nextbox-row">${main ? `<a class="btn primary" href="${esc(main.href)}"${main.id ? ` id="${esc(main.id)}"` : ""}>${esc(main.label)} →</a>` : ""}${second ? `<a class="btn" href="${esc(second.href)}"${second.id ? ` id="${esc(second.id)}"` : ""}>${esc(second.label)}</a>` : ""}</div>` : ""}</div>`;

  /* The lead list roadmap: the same six steps on every lead list page (leads, signals, build), with where you are and
     what to do now. here: brief | companies | contacts | review | export | done. companies: "done" | "skip" | "maybe". */
  const RM = [
    ["brief", "Describe the campaign", "Who you want to reach, in words. The AI picks the best way to find them, or you build it yourself."],
    ["companies", "Target companies", "Only when the campaign needs a signal AI Ark can't filter on: get the companies, check a 20 company trial, approve the rest."],
    ["contacts", "Contacts", "Titles, seniority and location of the people to reach, with the payload showing how many match."],
    ["review", "Send for revision", "Copy the payload and send it over. When it comes back, paste the revised payload (if anything changed) and export."],
    ["export", "Export and verify", "The app exports from AI Ark, removes people already contacted and verifies every email."],
    ["done", "Ready", "The verified leads stay in the app for each lead's emails and the Smartlead upload. No CSV needed."],
  ];
  window.gtmRoadmap = (here, opts = {}) => {
    let el = document.getElementById("roadmap");
    if (!el) {
      el = document.createElement("section"); el.id = "roadmap"; el.className = "roadmap"; el.setAttribute("aria-label", "Lead list steps");
      const anchor = document.getElementById("sbar") || document.querySelector(".wrap > header");
      if (anchor) anchor.after(el); else document.querySelector(".wrap")?.prepend(el);
    }
    const at = RM.findIndex(x => x[0] === here);
    el.innerHTML = `<span class="rm-k">Lead list: the steps</span><ol>${RM.map(([k, name, about], i) => {
      const skip = k === "companies" && opts.companies === "skip" && i !== at;
      const st = skip ? "skip" : k === "companies" && opts.companies === "done" && i < at ? "done" : i < at ? "done" : i === at ? "here" : "todo";
      return `<li class="rm-${st}" title="${esc(about)}"><span class="n">${st === "done" ? "✓" : st === "skip" ? "–" : i + 1}</span><span><b>${esc(name)}</b>${st === "skip" ? "<small>Not needed</small>" : k === "companies" && st === "todo" ? "<small>If needed</small>" : ""}</span></li>`;
    }).join("")}</ol><p class="rm-now"><b>Now:</b> ${opts.now ? opts.now : esc(RM[at]?.[2] || "")}</p>`;
  };

  window.gtmSession = {
    ready, get page() { return PAGE; },
    get current() { return current; },
    refresh: load,
    async update(patch) { if (!current) return null; try { current = (await api({ action: "update", id: current.id, ...patch })).session; render(); } catch {} return current; },
    async start(body) { const s = (await api({ action: "create", ...body })).session; ls.set(KEY, s.id); current = s; return s; },
    use(id) { ls.set(KEY, id); },
    list: () => api({ action: "list" }),
    /* Asks first. Only the session goes: its search, list, copy and jobs stay. Returns true when deleted. */
    async remove(s) {
      if (!confirm(`Delete the ${s.client} session (${s.journey_name})?\n\nIts copy and PMF matrix are cleared too, so the next session starts fresh (a backup is kept). The lead search, list and Smartlead draft stay.`)) return false;
      const who = ls.get("gtm:who") || prompt("Your name") || "";
      if (!who.trim()) return false;
      try { localStorage.setItem("gtm:who", who.trim()); } catch {}
      await api({ action: "delete", id: s.id, who });
      try {  // this browser's copy of the Copy Studio work, or it would fill the page again
        const sl = String(s.client || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 80);
        localStorage.removeItem("studio:" + sl);
        if (localStorage.getItem("studio:last") === s.client) localStorage.removeItem("studio:last");
      } catch {}
      if (ls.get(KEY) === s.id) { ls.set(KEY, ""); current = null; }
      list = list.filter(x => x.id !== s.id);
      return true;
    },
  };

  const st = document.createElement("style");
  st.textContent = `
.gtm-nav{display:flex;gap:14px;font-size:13px;flex-wrap:wrap}
.gtm-nav a{color:var(--muted);text-decoration:none;border-bottom:2px solid transparent;padding-bottom:2px}
.gtm-nav a:hover{color:var(--ink)}
.gtm-nav a[aria-current=page]{color:var(--ink);border-bottom-color:var(--accent)}
.sbar{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--accent);padding:12px 14px;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px 16px;align-items:center}
.sbar-top{grid-column:1/-1;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.sbar-k{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--accent)}
.sbar-client{font-size:16px}
.sbar-sw{margin-left:auto;display:flex;gap:8px;align-items:center}
.sbar-sw select{width:auto;max-width:260px;background:var(--sunk);border:1px solid var(--line);padding:4px 8px;color:var(--ink)}
.sbar-steps{list-style:none;margin:0;padding:0;display:flex;gap:6px;flex-wrap:wrap;min-width:0}
.sbar-steps li{flex:1 1 150px;min-width:0}
.sbar-steps a{display:flex;gap:8px;align-items:flex-start;text-decoration:none;color:var(--ink);border:1px solid var(--line);padding:7px 9px;height:100%}
.sbar-steps a:hover{border-color:var(--accent)}
.sbar-steps .opt a{border-style:dashed;opacity:.8}
.sbar-steps .rec a{border-color:var(--accent)}
.sbar-steps .n{flex:none;width:20px;height:20px;display:grid;place-items:center;border:1px solid var(--line);font-size:11px;color:var(--muted)}
.sbar-steps b{display:block;font-size:13px;font-weight:600}
.sbar-steps small{display:block;font-size:11.5px;color:var(--muted);line-height:1.35}
.sbar-steps .st-done .n{background:var(--good);border-color:var(--good);color:#000}
.sbar-steps .st-doing .n,.sbar-steps .st-waiting .n{border-color:var(--accent);color:var(--accent)}
.sbar-steps .st-waiting small{color:var(--warn)}
.sbar-steps .here a{border-color:var(--accent);background:var(--sunk)}
.sbar-next{display:flex;align-items:center}
.sbar-now{font-size:12.5px;color:var(--muted);max-width:240px}
.roadmap{background:var(--panel);border:1px solid var(--line);padding:10px 14px}
.roadmap .rm-k{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--accent)}
.roadmap ol{list-style:none;margin:8px 0 0;padding:0;display:flex;gap:6px;flex-wrap:wrap}
.roadmap li{flex:1 1 130px;display:flex;gap:8px;align-items:flex-start;border:1px solid var(--line);padding:6px 8px;min-width:0;font-size:13px}
.roadmap li b{display:block;font-weight:600}
.roadmap li small{display:block;font-size:11px;color:var(--muted)}
.roadmap .n{flex:none;width:20px;height:20px;display:grid;place-items:center;border:1px solid var(--line);font-size:11px;color:var(--muted)}
.roadmap .rm-done .n{background:var(--good);border-color:var(--good);color:#000}
.roadmap .rm-here{border-color:var(--accent);background:var(--sunk)}
.roadmap .rm-here .n{border-color:var(--accent);color:var(--accent)}
.roadmap .rm-skip{opacity:.5;border-style:dashed}
.roadmap .rm-now{margin:8px 0 0;font-size:13px;color:var(--muted)}
.roadmap .rm-now b{color:var(--ink)}
.nextbox{border:1px solid var(--accent);background:var(--sunk);padding:12px 14px;margin:12px 0;display:flex;flex-direction:column;gap:4px}
.nextbox-k{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--accent)}
.nextbox b{font-size:15px}
.nextbox p{margin:0;font-size:13px;color:var(--muted)}
.nextbox-row{display:flex;gap:8px;flex-wrap:wrap;margin-top:6px}
@media (max-width:860px){.sbar{grid-template-columns:1fr}.sbar-sw{margin-left:0}}`;
  document.head.append(st);
  window.addEventListener("hashchange", () => { PAGE = pageNow(); render(); lock(); });
  window.addEventListener("focus", () => load());
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load); else load();
})();
