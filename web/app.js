/* Isle web UI. Plain JavaScript, no build step, no network beyond this Mac. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) n.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined) n.append(kid.nodeType ? kid : String(kid));
  return n;
};
/* The app used to be called iClaude: carry its saved view settings (theme, sidebar sections) over once. */
(() => {
  try {
    for (const k of Object.keys(localStorage)) {
      if (!k.startsWith("iclaude-")) continue;
      const nk = "isle-" + k.slice(8);
      if (localStorage.getItem(nk) === null) localStorage.setItem(nk, localStorage.getItem(k));
      localStorage.removeItem(k);
    }
  } catch {}
})();
/* In Isle's own window (?native=1) the page lays out around the Mac traffic lights. */
(() => {
  try {
    if (new URLSearchParams(location.search).get("native") === "1") sessionStorage.setItem("isle-native", "1");
    if (sessionStorage.getItem("isle-native") === "1") document.documentElement.classList.add("native");
    // Inside the Swift shell (?shell=1) the window's own toolbar has the sidebar and new-chat buttons.
    if (new URLSearchParams(location.search).get("shell") === "1") sessionStorage.setItem("isle-shell", "1");
    if (sessionStorage.getItem("isle-shell") === "1") document.documentElement.classList.add("shell");
  } catch {}
})();

/* The launcher opens this page with a one-time token in the URL fragment (#t=...).
   Browsers never send fragments to servers; we keep it for this tab only and remove it from the URL. */
const TOKEN = (() => {
  const m = location.hash.match(/^#t=([A-Za-z0-9_-]+)/);
  if (m) {
    try { sessionStorage.setItem("isle-token", m[1]); } catch {}
    history.replaceState(null, "", location.pathname);
    return m[1];
  }
  try { return sessionStorage.getItem("isle-token") || ""; } catch { return ""; }
})();
const authHeaders = (extra = {}) => ({ "X-Isle-Token": TOKEN, ...extra });
const api = async (path, opts = {}) => {
  const r = await fetch(path, {
    headers: authHeaders(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
  });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return r.json();
};

const S = {
  chats: [], projects: [], chat: null, messages: [], running: false,
  attachments: [], artifacts: [], artIndex: -1, artView: "code", search: "", learnHandled: new Set(),
  model: { status: "off" }, learning: [],
};

/* ---------------------------------------------------------------- markdown */
marked.setOptions({ gfm: true, breaks: false });
function renderMarkdown(text) {
  const html = DOMPurify.sanitize(marked.parse(text || ""));
  const wrap = el("div", { class: "md" });
  wrap.innerHTML = html;
  wrap.querySelectorAll("pre > code").forEach((code) => {
    const pre = code.parentElement;
    const lang = (code.className.match(/language-([\w+-]+)/) || [])[1] || "";
    const src = code.textContent;
    try {
      if (lang && hljs.getLanguage(lang)) code.innerHTML = hljs.highlight(src, { language: lang }).value;
      else code.innerHTML = hljs.highlightAuto(src).value;
    } catch {}
    const box = el("div", { class: "codeblock" },
      el("div", { class: "cb-head" },
        el("span", { class: "lang" }, lang || "text"),
        ["html", "svg", "markdown", "md"].includes(lang)
          ? el("button", { onclick: () => openArtifact({ name: `snippet.${lang}`, lang, content: src }, "preview") }, "Preview") : null,
        el("button", { onclick: () => openArtifact({ name: `snippet.${lang || "txt"}`, lang, content: src }, "code") }, "Open"),
        el("button", { onclick: (e) => copyText(src, e.target) }, "Copy")));
    pre.replaceWith(box);
    box.append(pre);
  });
  wrap.querySelectorAll("a").forEach((a) => { a.target = "_blank"; a.rel = "noopener"; });
  return wrap;
}
function copyText(text, btn) {
  navigator.clipboard.writeText(text).then(() => {
    if (btn) { const old = btn.textContent; btn.textContent = "Copied"; setTimeout(() => (btn.textContent = old), 1200); }
  });
}
function renderDiff(diff) {
  const pre = el("pre", { class: "diff" });
  for (const line of diff.split("\n")) {
    const cls = line.startsWith("+") && !line.startsWith("+++") ? "add"
      : line.startsWith("-") && !line.startsWith("---") ? "del" : line.startsWith("@@") ? "hunk" : "";
    pre.append(cls ? el("span", { class: cls }, line) : line + "\n");
  }
  return pre;
}
const fmtArgs = (a) => (typeof a === "string" ? a : JSON.stringify(a, null, 2));
function toolSubtitle(name, args) {
  if (!args || typeof args !== "object") return "";
  return args.path || args.command || args.pattern || args.glob || args.task || args.name || args.note
    || (args.code ? args.code.split("\n")[0] : "") || (args.todos ? `${args.todos.length} steps` : "");
}

/* ---------------------------------------------------------------- tool cards */
function toolCard(call) {
  const card = el("details", { class: "tool running" + (call.name === "subagent" ? " subagent" : ""), "data-id": call.id });
  card.append(el("summary", {},
    el("span", { class: "tname" }, call.name),
    el("span", { class: "tsub" }, toolSubtitle(call.name, call.args)),
    el("span", { class: "tstate run" }, "running…")));
  const body = el("div", { class: "tbody" },
    el("div", { class: "tlabel" }, "Input"), el("pre", {}, fmtArgs(call.args)));
  if (call.repairs && call.repairs.length) body.append(el("div", { class: "repairs" }, "Auto-repaired: " + call.repairs.join("; ")));
  body.append(el("div", { class: "sub-events hidden" }));
  card.append(body);
  return card;
}
function fillToolResult(card, res) {
  card.classList.remove("running");
  const st = $(".tstate", card);
  st.className = "tstate " + (res.is_error ? "err" : "ok");
  st.textContent = res.is_error ? "error" : (res.elapsed ? `done · ${res.elapsed}s` : "done");
  const body = $(".tbody", card);
  if (res.diff) { body.append(el("div", { class: "tlabel" }, "Changes"), renderDiff(res.diff)); }
  body.append(el("div", { class: "tlabel" }, "Output"), el("pre", {}, res.output || res.content || ""));
  if (res.is_error) card.open = false;
}

/* ---------------------------------------------------------------- render chat */
function compactionDivider(summary, saved) {
  return el("details", { class: "ctx-divider" },
    el("summary", {}, el("span", { class: "ctx-line" }), el("span", { class: "ctx-label" }, "⟳ Context refreshed: older messages summarized"), el("span", { class: "ctx-line" })),
    el("div", { class: "ctx-summary" }, renderMarkdown(summary || "(no summary)"),
      saved && saved.length ? el("div", { class: "small muted" }, "Saved to project memory: " + saved.join("; ")) : null));
}
function userBubble(m) {
  let text = typeof m.content === "string" ? m.content : (m.content || []).filter((c) => c.type === "text").map((c) => c.text).join("\n");
  const cut = text.indexOf("Attached files (saved in the working folder):");
  if (cut >= 0 && m.attachments) text = text.slice(0, cut).trim();
  const b = el("div", { class: "msg user" }, text);
  if (m.attachments && m.attachments.length) {
    b.append(el("div", { class: "msg-attach" }, m.attachments.map((a) => a.kind === "image" && S.chat
      ? el("img", { class: "thumb big", src: rawUrl(a.path), alt: a.name, title: a.name })
      : el("span", { class: "attach" }, (KIND_ICON[a.kind] || "📎") + " " + a.name))));
  }
  return b;
}
function renderAll() {
  const box = $("#messages");
  box.innerHTML = "";
  $("#empty").classList.toggle("hidden", S.messages.length > 0);
  const cards = {};
  let current = null;
  for (const m of S.messages) {
    if (m.internal) continue;
    if (m.kind === "compaction") { box.append(compactionDivider(m.summary, m.saved_facts)); current = null; continue; }
    if (m.kind === "import") {
      box.append(el("details", { class: "card import-card" },
        el("summary", {}, `↪ Continued from ${m.source === "claude-code" ? "Claude Code" : m.source === "claude.ai" ? "claude.ai" : "a pasted conversation"}: ${m.title} (${m.turns} messages)`),
        el("div", { class: "small muted" }, "Full transcript: " + m.transcript),
        el("div", { class: "ctx-summary" }, renderMarkdown(m.summary))));
      current = null; continue;
    }
    if (m.role === "user") { current = null; box.append(userBubble(m)); continue; }
    if (m.role === "assistant") {
      if (m.notice) { box.append(el("div", { class: "msg notice" }, m.content)); current = null; continue; }
      if (!current) { current = el("div", { class: "msg assistant" }); box.append(current); }
      if (m.via && !$(".via", current)) current.prepend(el("div", { class: "via", title: "Which model answered, and why" }, m.via));
      if (m.thinking) current.append(thinkingBlock(m.thinking, false));
      if (m.content) current.append(renderMarkdown(m.content));
      for (const tc of m.tool_calls || []) {
        let args = tc.function.arguments;
        try { args = JSON.parse(args); } catch {}
        const card = toolCard({ id: tc.id, name: tc.function.name, args });
        cards[tc.id] = card;
        current.append(card);
      }
      continue;
    }
    if (m.role === "tool" && cards[m.tool_call_id]) {
      const card = cards[m.tool_call_id];
      if (m.args && typeof m.args === "object") { $(".tbody pre", card).textContent = fmtArgs(m.args); }
      fillToolResult(card, { ...m, output: m.content });
    }
  }
  box.querySelectorAll(".tool.running").forEach((c) => { c.classList.remove("running"); const st = $(".tstate", c); if (st && st.classList.contains("run")) { st.className = "tstate"; st.textContent = "not run"; } });
  collectArtifacts();
  renderTodos(S.chat ? S.chat.todos : []);
  scrollDown(true);
}
function thinkingBlock(text, open) {
  return el("details", { class: "thinking", open }, el("summary", {}, "Thinking"), el("div", { class: "think-body" }, text));
}
function scrollDown(force) {
  const sc = $("#chat-scroll");
  if (force || sc.scrollHeight - sc.scrollTop - sc.clientHeight < 160) sc.scrollTop = sc.scrollHeight;
}
function renderTodos(todos) {
  const p = $("#todo-panel");
  if (!todos || !todos.length) { p.classList.add("hidden"); return; }
  p.classList.remove("hidden");
  p.innerHTML = "";
  const done = todos.filter((t) => t.status === "done").length;
  p.append(el("div", { class: "muted small" }, `Plan · ${done}/${todos.length} done`));
  for (const t of todos) p.append(el("div", { class: `todo ${t.status}` }, el("span", { class: "tick" }), el("span", {}, t.content)));
}

/* ---------------------------------------------------------------- streaming */
/* ---------------------------------------------------------------- thinking animations */
const REDUCED_MOTION = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const THINK_WORDS = ["Thinking", "Working it out", "Planning the next step", "Connecting the pieces", "Checking the details", "Weighing options"];
function thinker() {
  // the Atoll mark: the ring turns and the core (the model) breathes while it works
  const svg = `<svg class="mark" viewBox="100 100 824 824" aria-hidden="true">
    <rect class="logo-tile" x="100" y="100" width="824" height="824" rx="185" fill="url(#isle-grad)"/>
    <path class="logo-ring" d="M676.7 373.8 A215 215 0 1 1 438.5 310.0" stroke-width="140"/>
    <circle class="logo-core" cx="512" cy="512" r="84"/></svg>`;
  const wrap = el("div", { class: "thinker", role: "status", "aria-live": "polite" });
  wrap.innerHTML = svg;
  const words = el("span", { class: "shimmer" }, THINK_WORDS[0] + "…");
  wrap.append(words);
  let i = 0, custom = "";
  const timer = setInterval(() => {
    if (custom || !document.contains(wrap)) { if (!document.contains(wrap)) clearInterval(timer); return; }
    i = (i + 1) % THINK_WORDS.length;
    words.classList.remove("swap"); void words.offsetWidth; words.classList.add("swap");
    words.textContent = THINK_WORDS[i] + "…";
  }, 2600);
  wrap.say = (t) => { custom = t || ""; words.textContent = (t || THINK_WORDS[i]) + "…"; };
  return wrap;
}
/* Smooth streaming: text arrives in bursts; reveal it at an even pace so it reads calmly. */
function smoothWriter(render) {
  let target = "", shown = 0, raf = 0, last = 0;
  const step = (t) => {
    raf = 0;
    const backlog = target.length - shown;
    if (backlog <= 0) return;
    shown += REDUCED_MOTION ? backlog : Math.max(2, Math.ceil(backlog / 6));
    if (t - last > 33 || shown >= target.length) { render(target.slice(0, shown)); last = t; }
    raf = requestAnimationFrame(step);
  };
  return {
    push(delta) { target += delta; if (!raf) raf = requestAnimationFrame(step); },
    flush() { if (raf) cancelAnimationFrame(raf); raf = 0; shown = target.length; render(target); },
    get text() { return target; },
  };
}

async function send(text) {
  if (!S.chat) await newChat();
  if (S.running) return;
  text = text.trim();
  if (!text) return;
  const attachments = S.attachments.map((a) => a.path);
  S.lastAttach = S.attachments.map((a) => ({ path: a.path, name: a.name, kind: a.kind, size: a.size }));
  S.attachments = []; renderAttachments();
  $("#input").value = ""; autosize();
  S.messages.push({ role: "user", content: text, attachments: S.lastAttach || [] });
  renderAll();
  setRunning(true);

  let live = el("div", { class: "msg assistant" });
  $("#messages").append(live);
  let textNode = null, writer = null, thinkNode = null, thinkBuf = "", thinkStart = 0;
  const cards = {};
  let waiting = thinker();
  live.append(waiting);
  const wait = (on, label) => {
    if (on) { if (!document.contains(waiting)) { waiting = thinker(); live.append(waiting); } if (label !== undefined) waiting.say(label); }
    else waiting.remove();
  };
  const endThinking = () => {
    if (!thinkNode) return;
    thinkNode.open = false;
    const secs = Math.max(1, Math.round((performance.now() - thinkStart) / 1000));
    const sum = $("summary", thinkNode); sum.className = ""; sum.textContent = `Thought for ${secs}s`;
  };
  const newSegment = () => { if (writer) writer.flush(); endThinking(); textNode = null; writer = null; thinkNode = null; thinkBuf = ""; };

  try {
    const resp = await fetch(`/api/chats/${S.chat.id}/send`, {
      method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ text, attachments }),
    });
    if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        if (!chunk.startsWith("data:")) continue;
        const ev = JSON.parse(chunk.slice(5));
        handle(ev);
      }
    }
  } catch (e) {
    $("#messages").append(el("div", { class: "msg error" }, "Error: " + e.message));
  }
  waiting.remove();
  if (writer) writer.flush();
  setRunning(false);
  await loadChat(S.chat.id, false);
  loadChats();

  function handle(ev) {
    switch (ev.type) {
      case "thinking":
        wait(false);
        if (!thinkNode) {
          thinkNode = thinkingBlock("", true); thinkStart = performance.now();
          $("summary", thinkNode).className = "shimmer"; $("summary", thinkNode).textContent = "Thinking…";
          live.append(thinkNode);
        }
        thinkBuf += ev.delta; $(".think-body", thinkNode).textContent = thinkBuf; break;
      case "text":
        wait(false); endThinking();
        if (!textNode) {
          textNode = el("div", { class: "cursor stream" }); live.append(textNode);
          const node = textNode;
          writer = smoothWriter((t) => node.replaceChildren(renderMarkdown(t)));
        }
        writer.push(ev.delta); break;
      case "assistant_done":
        if (textNode) textNode.className = "";
        newSegment(); break;
      case "tool_call": {
        wait(false);
        const card = toolCard(ev); cards[ev.id] = card; live.append(card); setStatus(`Running ${ev.name}…`); break;
      }
      case "tool_result": {
        const card = cards[ev.id];
        if (card) fillToolResult(card, ev);
        if (ev.data && ev.data.todos) { S.chat.todos = ev.data.todos; renderTodos(ev.data.todos); }
        setStatus(""); wait(true, ""); break;
      }
      case "done": wait(false); break;
      case "subagent": {
        const card = cards[ev.parent];
        if (!card) break;
        const sub = $(".sub-events", card); sub.classList.remove("hidden");
        const e = ev.event;
        if (e.type === "tool_call") sub.append(el("div", { class: "small muted" }, `→ ${e.name} ${toolSubtitle(e.name, e.args)}`));
        if (e.type === "tool_result") sub.append(el("div", { class: "small " + (e.is_error ? "err" : "muted") }, `  ${e.is_error ? "✗" : "✓"} ${e.name}`));
        if (e.type === "usage") {
          let m = $(".sub-ctx", card);
          const bar = miniBar(e.used, e.window, `Subagent context: ${Math.round((100 * e.used) / e.window)}%`);
          bar.classList.add("sub-ctx");
          if (m) m.replaceWith(bar); else $("summary", card).insertBefore(bar, $(".tstate", card));
        }
        break;
      }
      case "permission_request": wait(false); live.append(permissionCard(ev)); setStatus("Waiting for your approval…"); break;
      case "model_choice": wait(false); setStatus("Waiting for your choice…"); modelChoice(ev); break;
      case "usage": setRing(ev.used, ev.window, ev.parts); break;
      case "route": if (!$(".via", live)) live.prepend(el("div", { class: "via" }, ev.label)); break;
      case "status": setStatus(ev.text); if (document.contains(waiting)) waiting.say(ev.text.replace(/…$/, "")); break;
      case "compacted": live.append(compactionDivider(ev.summary, ev.saved_facts)); break;
      case "learning": { const have = new Set((S.learning || []).map((x) => x.id)); S.learning = [...(S.learning || []), ...ev.proposals.filter((x) => !have.has(x.id))]; renderLearning(); break; }
      case "error": wait(false); live.append(el("div", { class: "msg error" }, ev.text)); break;
      case "stopped": wait(false); live.append(el("div", { class: "msg notice" }, "Stopped.")); break;
    }
    scrollDown(false);
  }
}
function permissionCard(ev) {
  const what = ev.args.command || ev.args.path || ev.args.code || JSON.stringify(ev.args);
  const card = el("div", { class: "perm" + (ev.destructive ? " destructive" : "") },
    el("div", { class: "ptitle" }, (ev.destructive ? "⚠ " : "") + `Allow ${ev.tool}?`),
    el("div", { class: "small muted" }, ev.reason),
    el("pre", { class: "small" }, String(what).slice(0, 2000)));
  const answer = async (allow, always) => {
    card.classList.add("answered");
    card.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try { await api(`/api/chats/${S.chat.id}/permissions/${ev.request_id}`, { method: "POST", body: { allow, always } }); }
    catch (e) { card.append(el("div", { class: "small" }, e.message)); }
    setStatus("");
  };
  const btns = el("div", { class: "pbtns" },
    el("button", { class: "primary", onclick: () => answer(true, false) }, "Allow once"),
    ev.destructive ? null : el("button", { onclick: () => answer(true, true) }, `Always allow ${ev.tool} in this run`),
    el("button", { onclick: () => answer(false, false) }, "Deny"));
  card.append(btns);
  return card;
}
function setRunning(on) {
  setTimeout(() => typeof showSelfBar === "function" && showSelfBar(), 0);
  S.running = on;
  $("#send").classList.toggle("hidden", on);
  $("#stop").classList.toggle("hidden", !on);
  if (!on) setStatus("");
}
function setStatus(text) {
  const s = $("#status-line");
  s.textContent = text || "";
  s.classList.toggle("hidden", !text);
}
const CTX_PARTS = [
  ["system", "System prompt", "#7dd3fc"], ["memory", "Memory", "#c4b5fd"], ["tools", "Tools", "#fda4af"],
  ["summary", "Summary", "#fcd34d"], ["messages", "Messages", "#5eead4"], ["attachments", "Attachments", "#86efac"],
];
function ctxColor(pct) { return pct >= 0.85 ? "var(--bad)" : pct >= 0.6 ? "var(--warn)" : "var(--accent)"; }
function stackedBar(parts, windowSize, cls = "ctx-stack") {
  const bar = el("div", { class: cls });
  for (const [k, , color] of CTX_PARTS) {
    const v = (parts && parts[k]) || 0;
    if (v > 0) bar.append(el("span", { style: `width:${Math.max(0.5, (100 * v) / windowSize)}%;background:${color}` }));
  }
  return bar;
}
function miniBar(used, windowSize, title) {
  const pct = windowSize ? Math.min(1, used / windowSize) : 0;
  return el("span", { class: "mini-ctx", title: title || `Context ${Math.round(pct * 100)}%` },
    el("span", { style: `width:${pct * 100}%;background:${ctxColor(pct)}` }));
}
/* A tiny context ring for the sidebar's active chat (the full meter lives in the toolbar). */
function miniRing(used, windowSize) {
  const pct = windowSize ? Math.min(1, used / windowSize) : 0;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", "mini-ring");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Context ${Math.round(pct * 100)}% used`);
  const title = document.createElementNS(ns, "title");
  title.textContent = `Context ${Math.round(pct * 100)}% used`;
  const track = document.createElementNS(ns, "circle");
  track.setAttribute("class", "mr-track"); track.setAttribute("cx", "8"); track.setAttribute("cy", "8"); track.setAttribute("r", "6");
  const fill = document.createElementNS(ns, "circle");
  fill.setAttribute("class", "mr-fill"); fill.setAttribute("cx", "8"); fill.setAttribute("cy", "8"); fill.setAttribute("r", "6");
  fill.style.strokeDashoffset = String(37.7 * (1 - pct));
  fill.style.stroke = ctxColor(pct);
  svg.append(title, track, fill);
  return svg;
}
function fitTitle() {
  const i = $("#chat-title");
  i.size = Math.max(6, Math.min(60, i.value.length + 1));
  i.title = i.value;
}
function setRing(used, windowSize, parts) {
  if (!windowSize) return;
  const pct = Math.min(1, used / windowSize);
  const fill = $("#ring-fill");
  fill.style.strokeDashoffset = String(94.25 * (1 - pct));
  fill.style.stroke = ctxColor(pct);
  const ring = $("#ctx-ring");
  ring.classList.toggle("warm", pct >= 0.6 && pct < 0.85);
  ring.classList.toggle("hot", pct >= 0.85);
  ring.classList.remove("bump"); void ring.offsetWidth; ring.classList.add("bump");
  const label = $("#ring-label");
  const from = parseInt(label.textContent, 10) || 0, to = Math.round(pct * 100);
  const t0 = performance.now();
  const tick = (t) => { const k = Math.min(1, (t - t0) / 500); label.textContent = Math.round(from + (to - from) * k) + "%"; if (k < 1) requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
  ring.title = "";
  S.ctx = { used, window: windowSize, parts: parts || (S.ctx && S.ctx.parts) };
  const pop = $("#ctx-pop");
  pop.innerHTML = "";
  pop.append(
    el("div", { class: "ctx-pop-head" }, el("b", {}, `${to}% of context used`), el("span", { class: "muted" }, ` ~${used.toLocaleString()} / ${windowSize.toLocaleString()} tokens`)),
    stackedBar(S.ctx.parts, windowSize),
    el("div", { class: "ctx-legend" }, CTX_PARTS.filter(([k]) => S.ctx.parts && S.ctx.parts[k]).map(([k, name, color]) =>
      el("div", {}, el("span", { class: "sw", style: `background:${color}` }), `${name}`, el("span", { class: "muted" }, ` ${S.ctx.parts[k].toLocaleString()}`)))),
    el("div", { class: "small muted" }, pct >= 0.75 ? "Older messages will be summarized soon so the task can keep going." : "Click to summarize older messages now."));
  if (S.chat) { S.chat.ctx_used = used; S.chat.ctx_window = windowSize; const item = document.querySelector(`#chat-list [data-id="${S.chat.id}"]`); if (item) { const old = $(".mini-ring", item); const ring = miniRing(used, windowSize); if (old) old.replaceWith(ring); else item.insertBefore(ring, $(".del", item)); } }
}

/* ---------------------------------------------------------------- chats & projects */
async function loadChats() {
  [S.chats, S.projects] = await Promise.all([api("/api/chats"), api("/api/projects")]);
  renderSidebar();
}
function renderSidebar() {
  const pl = $("#project-list");
  pl.innerHTML = "";
  for (const p of S.projects) {
    pl.append(el("div", { class: "item", title: p.folder || "", onclick: () => newChat(p.id) },
      el("span", {}, "▣"), el("span", { class: "label" }, p.name),
      el("button", { class: "del", title: "New chat in this project" }, "＋"),
      el("button", { class: "del", title: "Remove project (keeps files)", onclick: async (e) => {
        e.stopPropagation();
        if (confirm(`Remove project "${p.name}"? Its chats and files are kept.`)) { await api(`/api/projects/${p.id}`, { method: "DELETE" }); loadChats(); }
      } }, "✕")));
  }
  const cl = $("#chat-list");
  cl.innerHTML = "";
  const q = S.search.toLowerCase();
  const byProject = new Map();
  for (const c of S.chats.filter((c) => !q || c.title.toLowerCase().includes(q))) {
    const k = c.project_id || "";
    if (!byProject.has(k)) byProject.set(k, []);
    byProject.get(k).push(c);
  }
  if (!byProject.size) {
    cl.append(el("div", { class: "empty-note", role: "status" }, q ? `No chats match “${S.search}”` : "No chats yet. Start one with ⌘N."));
  }
  for (const [pid, list] of byProject) {
    if (pid) cl.append(el("div", { class: "group-label" }, (S.projects.find((p) => p.id === pid) || {}).name || "Project"));
    for (const c of list) {
      cl.append(el("div", { class: "item" + (S.chat && c.id === S.chat.id ? " active" : ""), "data-id": c.id, title: c.title, role: "button", tabindex: "0",
        "aria-current": S.chat && c.id === S.chat.id ? "page" : null, onclick: () => loadChat(c.id),
        onkeydown: (e) => { if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) { e.preventDefault(); loadChat(c.id); } } },
        c.running ? el("span", { class: "dot", title: "running" }) : null,
        el("span", { class: "label" }, c.title),
        c.ctx_window ? miniRing(c.ctx_used, c.ctx_window) : null,
        el("button", { class: "del", title: "Delete chat", onclick: async (e) => {
          e.stopPropagation();
          if (!confirm(`Delete "${c.title}"? (A backup copy is kept.)`)) return;
          await api(`/api/chats/${c.id}`, { method: "DELETE" });
          if (S.chat && S.chat.id === c.id) { S.chat = null; S.messages = []; renderAll(); showChatMeta(); }
          loadChats();
        } }, "✕")));
    }
  }
}
/* Every switch of the open chat gets a number, so a slow load that finishes after you moved on
   (for example the reload at the end of a reply, after you pressed ⌘N) can't switch you back. */
let navSeq = 0;
async function newChat(projectId) {
  const seq = ++navSeq;
  const chat = await api("/api/chats", { method: "POST", body: { project_id: projectId || null } });
  if (seq !== navSeq) return chat;
  S.chat = chat; S.messages = [];
  history.replaceState(null, "", `#${chat.id}`);
  showChatMeta(); renderAll(); loadChats();
  $("#input").focus();
  return chat;
}
async function loadChat(id, rerender = true) {
  const seq = ++navSeq;
  const data = await api(`/api/chats/${id}`);
  if (seq !== navSeq) return;
  S.chat = data; S.messages = data.messages;
  history.replaceState(null, "", `#${id}`);
  showChatMeta();
  if (rerender || !S.running) renderAll();
  if (data.usage) setRing(data.usage.used, data.usage.window, data.usage.parts);
  showRules();
  renderSidebar();
  loadLearning();
}
function shortModel(id) { return (id || "").split("/").pop().replace(/-(4|5|6|8)bit$/i, "").replace(/-MXFP4-Q8$/, ""); }
function showChatMeta() {
  const c = S.chat;
  $("#chat-title").value = c ? c.title : "New chat";
  fitTitle();
  $("#workdir").textContent = c ? "📁 " + c.workdir : "";
  $("#mode").value = c ? c.mode : "ask";
  const chosen = (c && c.model) || "";
  const auto = chosen === "auto" || (!chosen && S.autoDefault !== false);
  const id = auto ? "auto" : chosen || S.defaultModel || (S.model && S.model.model) || "";
  $("#model-chip-label").textContent = auto ? "Auto" : shortModel(id) || "Model";
  $("#model-chip").title = `Model for this chat: ${id || "default"}${c && c.context ? `, context ${c.context.toLocaleString()} tokens` : ""}. Click to change.`;
  if (typeof showEffort === "function") showEffort();
  if (typeof showSelfBar === "function") showSelfBar();
  if (!c) setRing(0, 1);
  renderLearning();
}

/* ------------------------------------------------------------- learning loop */
/* After real work (or when you press the bulb), Isle suggests memory and skills. Nothing is
   kept until you press Save; you can edit each suggestion first. */
async function loadLearning() {
  const cid = S.chat && S.chat.id;
  if (!cid) { S.learning = []; renderLearning(); return; }
  try {
    const r = await api(`/api/learning?chat_id=${encodeURIComponent(cid)}`);
    // A refresh that started before you pressed Save or Dismiss can answer late: never bring
    // back a suggestion you have already handled.
    if (S.chat && S.chat.id === cid) { S.learning = r.proposals.filter((x) => !S.learnHandled.has(x.id)); renderLearning(); }
  } catch { /* suggestions are optional */ }
}
function renderLearning() {
  const p = $("#learn-panel");
  const items = (S.learning || []).filter((x) => S.chat && x.chat_id === S.chat.id);
  // Keep the cards already on screen (and anything you typed in them); add new ones, drop gone ones.
  const shown = new Map([...p.querySelectorAll(".learn-item")].map((n) => [n.dataset.id, n]));
  p.replaceChildren();
  p.classList.toggle("hidden", !items.length);
  if (!items.length) return;
  p.append(el("div", { class: "learn-head" },
    el("b", {}, items.length === 1 ? "Isle suggests remembering this" : `Isle suggests remembering ${items.length} things`),
    el("span", { class: "small muted" }, " · nothing is saved until you press Save")));
  for (const x of items) p.append(shown.get(x.id) || learningItem(x));
}
function learningItem(x) {
  const skill = x.kind === "skill";
  const text = el("textarea", { class: "short", "aria-label": skill ? `Skill ${x.name}` : "Memory note", rows: skill ? 6 : 2 });
  text.value = skill ? x.body : x.note;
  const desc = skill ? el("input", { type: "text", value: x.description, "aria-label": "When to use this skill" }) : null;
  const scope = !skill && x.project_id ? el("select", { "aria-label": "Where to remember it" },
    el("option", { value: "project" }, "This project"), el("option", { value: "global" }, "All chats")) : null;
  if (scope) scope.value = x.scope;
  const msg = el("div", { class: "small err" });
  const done = (label) => {
    S.learnHandled.add(x.id);
    S.learning = S.learning.filter((y) => y.id !== x.id);
    renderLearning(); setStatus(label); setTimeout(() => setStatus(""), 2500);
  };
  const item = el("div", { class: "learn-item", "data-kind": x.kind, "data-id": x.id },
    el("div", { class: "small muted" }, skill ? `New skill: ${x.name}` : "Memory"),
    desc, text, msg,
    el("div", { class: "pbtns" },
      scope,
      el("button", { class: "primary", onclick: async () => {
        const body = skill ? { body: text.value, description: desc.value } : { note: text.value, scope: scope ? scope.value : "" };
        try { await api(`/api/learning/${x.id}/save`, { method: "POST", body }); done(skill ? `Saved the ${x.name} skill.` : "Saved to memory."); }
        catch (e) { msg.textContent = e.message; }
      } }, "Save"),
      el("button", { onclick: async () => {
        try { await api(`/api/learning/${x.id}/dismiss`, { method: "POST" }); done("Dismissed."); }
        catch (e) { msg.textContent = e.message; }
      } }, "Dismiss")));
  return item;
}
async function learnNow() {
  if (!S.chat || S.running) return;
  const b = $("#learn"); b.disabled = true;
  setStatus("Looking for things worth remembering…");
  try {
    const r = await api(`/api/chats/${S.chat.id}/learn`, { method: "POST" });
    S.learning = r.proposals; renderLearning();
    setStatus(r.proposals.length ? "" : "Nothing new to remember from this chat.");
    if (!r.proposals.length) setTimeout(() => setStatus(""), 3000);
  } catch (e) { setStatus(e.message); setTimeout(() => setStatus(""), 4000); }
  finally { b.disabled = false; }
}

/* ---------------------------------------------------------------- improve Isle */
function openImprove() {
  const ta = el("textarea", { class: "short", placeholder: "e.g. Show the token count next to the context ring" });
  const msg = el("div", { class: "small muted" });
  modal("Improve Isle",
    el("div", { class: "small muted" }, "Describe a change to Isle itself. It's built on a separate branch (the app you're using isn't touched), then tested. You see the result and decide whether to apply it. Your chats, memory, settings and Keychain are never part of an update."),
    ta, msg,
    el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
      try {
        const r = await api("/api/self/start", { method: "POST", body: { request: ta.value } });
        $("#modal").close(); await loadChats(); await loadChat(r.chat.id); send(r.message);
      } catch (e) { msg.textContent = e.message; }
    } }, "Start")));
}
function showSelfBar() {
  const bar = $("#self-bar");
  const on = S.chat && S.chat.self_slug && !S.running;
  bar.classList.toggle("hidden", !on);
  if (!on) return;
  bar.innerHTML = "";
  bar.append(el("span", { class: "small" }, "✨ This chat changes Isle on its own branch."),
    el("button", { class: "primary", onclick: checkUpdate }, "Check & prepare update"),
    el("button", { onclick: async () => { if (confirm("Throw this change away?")) { await api(`/api/chats/${S.chat.id}/self/discard`, { method: "POST" }); S.chat.self_slug = ""; showSelfBar(); } } }, "Discard"));
}
async function checkUpdate() {
  const cid = S.chat.id;
  modal("Checking the update…", el("div", { class: "thinker-wrap" }, thinker()), el("div", { class: "small muted" }, "Running the tests, ruff and a quick headless start. This can take a few minutes."));
  let r;
  try { r = await api(`/api/chats/${cid}/self/check`, { method: "POST" }); }
  catch (e) { modal("Couldn't check the update", el("div", {}, e.message)); return; }
  const c = r.check;
  const steps = c.steps.map((st) => el("details", { class: "step" }, el("summary", {}, `${st.ok ? "✓" : "✗"} ${st.name}`), el("pre", {}, st.output || "")));
  const applyBtn = el("button", { class: "primary", disabled: !c.ok || undefined, onclick: async () => {
    let confirm_security = false, approve_dependencies = false;
    if (c.touches_security.length) {
      if (!confirm("This update changes security code:\n" + c.touches_security.join("\n") + "\n\nApply it?")) return;
      if (!confirm("Second confirmation: apply a change to Isle's security code?")) return;
      confirm_security = true;
    }
    if (c.new_dependencies.length) {
      if (!confirm("This update adds new packages, installed into Isle's own folder only:\n" + c.new_dependencies.join(", ") + "\n\nAllow them?")) return;
      approve_dependencies = true;
    }
    try {
      await api(`/api/chats/${cid}/self/apply`, { method: "POST", body: { confirm_security, approve_dependencies } });
      S.chat.self_slug = ""; showSelfBar();
      modal("Update applied", el("div", {}, "The previous version was tagged and your data was backed up. Restart to finish: Isle checks that the new version starts, and goes back automatically if it doesn't."),
        el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => { await api("/api/self/restart", { method: "POST" }); document.body.innerHTML = '<p class="pad">Restarting Isle…</p>'; } }, "Restart to finish")));
    } catch (e) { alert(e.message); }
  } }, "Apply");
  modal("Update ready",
    el("div", { class: "ctx-summary" }, renderMarkdown(r.summary || "(no summary)")),
    c.weakens_guards.length ? el("div", { class: "mcp-err" }, "Refused: this change removes destructive-action guards (" + c.weakens_guards.join(", ") + ").") : null,
    c.touches_security.length ? el("div", { class: "sec-warn" }, "⚠ Touches security: " + c.touches_security.join(", ") + ". Applying needs a second confirmation.") : null,
    c.new_dependencies.length ? el("div", { class: "mcp-auth" }, "Adds packages: " + c.new_dependencies.join(", ")) : null,
    el("div", { class: "small" }, `${c.files.length} file(s): ${c.files.join(", ")}`),
    el("h3", {}, c.ok ? "Checks passed" : "Checks failed: Apply is off"), ...steps,
    el("h3", {}, "Changes"), renderDiff(c.diff),
    el("div", { class: "row" }, applyBtn, el("button", { onclick: () => $("#modal").close() }, "Not now")));
}
async function selfHistorySection() {
  const h = (await api("/api/self/history")).history;
  const msg = el("div", { class: "small muted" });
  return [el("h3", {}, "Isle updates"),
    h.length ? el("div", { class: "small" }, h.slice(0, 10).map((x) => `• ${x.applied} — ${x.summary.split("\n")[0] || x.slug} (${x.status})`).join("\n")) : el("div", { class: "small muted" }, "No self-updates yet."),
    el("div", { class: "row" }, el("button", { disabled: !h.some((x) => x.status === "applied") || undefined, onclick: async () => {
      if (!confirm("Undo the last update and go back to the previous version? Isle will restart.")) return;
      try { await api("/api/self/undo", { method: "POST" }); await api("/api/self/restart", { method: "POST" }); document.body.innerHTML = '<p class="pad">Going back to the previous version and restarting…</p>'; }
      catch (e) { msg.textContent = e.message; }
    } }, "Undo last update")), msg];
}

/* ---------------------------------------------------------------- continue from Claude */
async function openBridge() {
  const msg = el("div", { class: "small muted", role: "status" });
  const say = (t) => { msg.textContent = t; };
  async function finish(r) {
    $("#modal").close();
    await loadChats(); await loadChat(r.chat.id);
    send(r.continue);
  }
  // (a) paste
  const prompt = (await api("/api/bridge/prompt")).prompt;
  const ta = el("textarea", { spellcheck: "false", placeholder: "Paste the whole conversation, or the handoff Claude wrote for you." });
  const title = el("input", { type: "text", placeholder: "Title (optional)" });
  const paste = el("div", { class: "mcp-list" },
    el("div", { class: "small" }, "1. In Claude, send it this prompt so it writes a handoff (best results):"),
    el("pre", { class: "handoff" }, prompt),
    el("div", { class: "row" }, el("button", { onclick: (e) => copyText(prompt, e.target) }, "Copy handoff prompt")),
    el("div", { class: "small" }, "2. Paste Claude's answer (or the whole conversation) here:"),
    ta, el("div", { class: "form-grid" }, el("label", {}, "Title"), title),
    el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
      try { await finish(await api("/api/bridge/paste", { method: "POST", body: { text: ta.value, title: title.value } })); } catch (e) { say(e.message); }
    } }, "Import and continue")));
  // (b) claude.ai export + (c) Claude Code: a list to pick from
  function picker(convs, withFolder) {
    const box = el("div", { class: "mcp-list" });
    const q = el("input", { type: "text", class: "search", placeholder: "Filter by title" });
    const rows = el("div", { class: "mcp-list" });
    const draw = () => {
      rows.innerHTML = "";
      for (const c of convs.filter((x) => !q.value || x.title.toLowerCase().includes(q.value.toLowerCase())).slice(0, 150)) {
        const folder = withFolder ? el("input", { type: "text", value: c.folder || "", placeholder: "Working folder (optional)", "aria-label": "Working folder" }) : null;
        rows.append(el("div", { class: "card model-row" },
          el("div", { class: "meta" }, el("b", {}, c.title),
            el("div", { class: "small muted" }, `${c.updated || c.created} · ${c.messages} messages${c.project ? " · " + c.project : ""}`),
            withFolder && c.folder && !c.folder_exists ? el("div", { class: "small why red" }, "That folder no longer exists; pick another or leave it empty.") : null,
            folder),
          el("div", { class: "acts" }, el("button", { class: "primary", onclick: async () => {
            try { await finish(await api("/api/bridge/import", { method: "POST", body: { id: c.id, folder: folder ? folder.value : "" } })); } catch (e) { say(e.message); }
          } }, "Import and continue"))));
      }
    };
    q.oninput = draw; draw();
    box.append(q, rows);
    return box;
  }
  const fileIn = el("input", { type: "file", accept: ".json,.zip" });
  const exportList = el("div", { class: "mcp-list" });
  fileIn.onchange = async () => {
    if (!fileIn.files.length) return;
    const fd = new FormData(); fd.append("file", fileIn.files[0]);
    say("Reading the export…");
    try { const r = await api("/api/bridge/export", { method: "POST", body: fd }); exportList.replaceChildren(picker(r.conversations, false)); say(`${r.conversations.length} conversations found.`); }
    catch (e) { say(e.message); }
  };
  const exp = el("div", { class: "mcp-list" },
    el("div", { class: "small" }, "In claude.ai: Settings → Privacy → Export data. You'll get an email with a zip. Choose the zip (or the conversations.json inside it):"),
    fileIn, exportList);
  const ccList = el("div", { class: "mcp-list" });
  const cc = el("div", { class: "mcp-list" },
    el("div", { class: "small" }, "Claude Code keeps each session on this Mac (in ~/.claude/projects). Isle only reads them when you click."),
    el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
      say("Looking for Claude Code sessions…");
      try { const r = await api("/api/bridge/claude-code/scan", { method: "POST" }); ccList.replaceChildren(picker(r.conversations, true)); say(`${r.conversations.length} sessions found.`); }
      catch (e) { say(e.message); }
    } }, "List my Claude Code sessions")), ccList);
  const panes = { paste, export: exp, code: cc };
  const tabs = el("div", { class: "mcp-tabs" });
  for (const [k, label] of [["paste", "Paste"], ["export", "claude.ai export"], ["code", "Claude Code"]])
    tabs.append(el("button", { class: "tab" + (k === "paste" ? " active" : ""), "data-k": k, onclick: () => {
      tabs.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.k === k));
      for (const [pk, pane] of Object.entries(panes)) pane.classList.toggle("hidden", pk !== k);
    } }, label));
  exp.classList.add("hidden"); cc.classList.add("hidden");
  modal("Continue from Claude",
    el("div", { class: "small muted" }, "Out of Claude usage? Bring the work here. Isle makes a new chat with a summary of where things stand, keeps the full transcript as a file, and carries on. Nothing is read from the web and no passwords or cookies are used."),
    tabs, msg, paste, exp, cc);
}

/* ---------------------------------------------------------------- rules chip */
async function showRules() {
  const chip = $("#rules-chip");
  if (!S.chat) { chip.classList.add("hidden"); return; }
  try {
    const r = await api(`/api/chats/${S.chat.id}/rules`);
    S.rules = r.rules;
    chip.classList.toggle("hidden", !r.rules.length);
    chip.textContent = `📏 Rules · ${r.rules.length}`;
    chip.title = "Always followed in this chat:\n" + r.rules.map((x) => `• ${x.label}${x.path ? " (" + x.path + ")" : ""}`).join("\n") + "\nClick to edit rules.";
  } catch { chip.classList.add("hidden"); }
}

/* ---------------------------------------------------------------- skills & rules */
async function openSkills() {
  const projectId = S.chat && S.chat.project_id;
  const list = el("div", { class: "mcp-list" });
  const msg = el("div", { class: "small muted", role: "status" });
  const say = (t) => { msg.textContent = t; };
  const g = el("textarea", { class: "short", spellcheck: "false", placeholder: "Rules for every chat, e.g. 'Always explain changes in plain language. Use uv, not pip.'" });
  const pr = projectId ? el("textarea", { class: "short", spellcheck: "false", placeholder: "Rules for this project's chats only" }) : null;
  g.value = (await api("/api/rules")).text;
  if (pr) pr.value = (await api(`/api/rules?project_id=${projectId}`)).text;
  async function render(skills) {
    list.innerHTML = "";
    for (const sk of skills) {
      const t = el("input", { type: "checkbox", "aria-label": `Use skill ${sk.name}` }); t.checked = sk.enabled;
      t.onchange = async () => { const r = await api(`/api/skills/${encodeURIComponent(sk.name)}/enabled`, { method: "POST", body: { enabled: t.checked } }); render(r.skills); };
      list.append(el("div", { class: "card mcp-card" },
        el("div", { class: "mcp-top" }, el("b", {}, sk.name), el("span", { class: "badge" + (sk.source === "yours" ? " local" : "") }, sk.source),
          el("span", { class: "spacer" }), el("label", { class: "switch" }, t, sk.enabled ? "On" : "Off")),
        el("div", { class: "small muted" }, sk.description),
        el("div", { class: "row" },
          el("button", { onclick: () => edit(sk.name) }, "Edit"),
          sk.source === "yours" ? el("button", { class: "danger", onclick: async () => { if (confirm(`Delete the skill ${sk.name}?`)) { const r = await api(`/api/skills/${encodeURIComponent(sk.name)}`, { method: "DELETE" }); render(r.skills); } } }, "Delete") : null)));
    }
  }
  async function edit(name) {
    const r = await api(`/api/skills/${encodeURIComponent(name)}`);
    const ta = el("textarea", { spellcheck: "false" }); ta.value = r.text;
    const m = el("div", { class: "small muted" }, "The header's description is what Isle sees when deciding whether to load the skill. Editing a bundled skill saves your own copy.");
    modal(`Skill: ${name}`, m, ta, el("div", { class: "row" },
      el("button", { class: "primary", onclick: async () => { try { await api(`/api/skills/${encodeURIComponent(name)}`, { method: "PUT", body: { text: ta.value } }); openSkills(); } catch (e) { m.textContent = e.message; } } }, "Save"),
      el("button", { onclick: openSkills }, "Back")));
  }
  const nName = el("input", { type: "text", placeholder: "e.g. python-tests" });
  const nDesc = el("input", { type: "text", placeholder: "Use when… (one line: when should Isle load this?)" });
  const nBody = el("textarea", { class: "short", spellcheck: "false", placeholder: "Step-by-step instructions" });
  const importBox = el("div", { class: "mcp-list" });
  const importBtn = el("button", { onclick: async () => {
    importBox.innerHTML = "";
    const r = await api(`/api/skills/import/scan${S.chat ? `?chat_id=${S.chat.id}` : ""}`, { method: "POST" });
    if (!r.found.length) { importBox.append(el("div", { class: "muted small" }, "No skills found in ~/.claude/skills.")); return; }
    const checks = [];
    for (const f of r.found) {
      const c = el("input", { type: "checkbox", value: f.id }); if (f.exists) c.disabled = true; else checks.push(c);
      importBox.append(el("label", { class: "card import-item" }, c, el("div", {}, el("b", {}, f.name), f.exists ? el("span", { class: "small muted" }, "  already here") : null, el("div", { class: "small muted" }, f.description), el("div", { class: "small muted" }, f.source))));
    }
    if (checks.length) importBox.append(el("button", { class: "primary", onclick: async () => {
      const ids = checks.filter((c) => c.checked).map((c) => c.value);
      const res = await api("/api/skills/import", { method: "POST", body: { ids } });
      say(`Imported ${res.added.join(", ") || "nothing"}${res.skipped.length ? `; skipped ${res.skipped.join(", ")}` : ""}.`);
      render(res.skills); importBox.innerHTML = "";
    } }, "Import ticked skills"));
  } }, "Import from ~/.claude/skills");
  modal("Skills & rules",
    el("h3", {}, "Rules"),
    el("div", { class: "small muted" }, "Always in Isle's instructions. Isle also reads CLAUDE.md, AGENTS.md and .isle/rules.md from each chat's working folder automatically."),
    el("label", { class: "small" }, "Global rules"), g,
    pr ? el("label", { class: "small" }, "This project's rules") : null, pr,
    el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
      await api("/api/rules", { method: "PUT", body: { text: g.value } });
      if (pr) await api(`/api/rules?project_id=${projectId}`, { method: "PUT", body: { text: pr.value } });
      say("Rules saved."); showRules();
    } }, "Save rules")),
    msg,
    el("h3", {}, "Skills"),
    el("div", { class: "small muted" }, "Instructions Isle loads when a task fits, like Claude's skills. It sees each enabled skill's name and description, and suggests the best match for each request."),
    list,
    el("h3", {}, "New skill"),
    el("div", { class: "form-grid" }, el("label", {}, "Name"), nName, el("label", {}, "When to use"), nDesc, el("label", {}, "Instructions"), nBody),
    el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
      try { const r = await api("/api/skills", { method: "POST", body: { name: nName.value, description: nDesc.value, body: nBody.value } }); render(r.skills); nName.value = nDesc.value = nBody.value = ""; say("Skill created."); }
      catch (e) { say(e.message); }
    } }, "Create skill"), importBtn),
    importBox);
  render((await api("/api/skills")).skills);
}

/* ---------------------------------------------------------------- connectors */
async function openConnectors() {
  const q = el("input", { type: "text", class: "search", placeholder: "Search connectors", "aria-label": "Search connectors" });
  const cat = el("select", { "aria-label": "Category" }, el("option", { value: "" }, "All categories"));
  let filter = "all";
  const filters = el("div", { class: "mcp-tabs" });
  const grid = el("div", { class: "conn-grid" });
  const msg = el("div", { class: "small muted", role: "status" });
  let data = null;
  const signLabel = (c) => c.sign_in === "none" ? null : el("span", { class: "badge" }, "🔑 " + c.sign_in);
  const kindBadge = (c) => c.kind === "remote" ? el("span", { class: "badge net" }, "🌐 internet") : c.internet ? el("span", { class: "badge net", title: "Runs on this Mac but reaches the web" }, "local · uses web") : el("span", { class: "badge local" }, "local");
  async function add(c, fromRegistry) {
    if (c.id === "robinhood-trading" && !confirm("Robinhood Trading can place real trades. Isle will add it switched off, and you should keep every order tool on 'Always ask'. Continue?")) return;
    const inputs = {};
    for (const i of c.inputs || []) {
      const v = prompt(`${c.name}: ${i.label}`, i.default || "");
      if (v === null) return;
      inputs[i.id] = v;
    }
    try {
      const r = fromRegistry
        ? await api("/api/mcp/servers", { method: "POST", body: { name: c.name.replace(/[^\w.-]+/g, "-").slice(0, 40), entry: c.entry } })
        : await api("/api/connectors/add", { method: "POST", body: { id: c.id, inputs } });
      msg.textContent = r.added.length ? `Added ${r.added.join(", ")}. It's off until you review and turn it on in MCP servers.` : `Skipped: a server named ${r.skipped.join(", ")} already exists.`;
      if (!fromRegistry) await load();
    } catch (e) { msg.textContent = e.message; }
  }
  function card(c, fromRegistry) {
    const state = c.installed ? el("span", { class: "small " + (c.status === "connected" ? "ok" : "muted") }, c.status === "connected" ? "✓ connected" : c.status === "needs_auth" ? "needs sign-in" : c.enabled ? c.status : "added (off)") : null;
    return el("div", { class: "card conn-card" },
      el("div", { class: "mcp-top" }, el("span", { class: "conn-letter" }, c.letter || c.name[0].toUpperCase()), el("b", {}, c.name)),
      el("div", { class: "small" }, c.description || ""),
      el("div", { class: "row" }, kindBadge(c), fromRegistry ? el("span", { class: "badge warn-badge" }, "community, unverified") : signLabel(c)),
      c.note ? el("div", { class: "small muted" }, c.note) : null,
      el("div", { class: "row conn-foot" },
        c.source ? el("a", { class: "small", href: c.source, target: "_blank", rel: "noopener" }, fromRegistry ? "source" : "verified source ↗") : null,
        el("span", { class: "spacer" }),
        state || el("button", { class: "primary", onclick: () => add(c, fromRegistry) }, "Add")));
  }
  function draw() {
    grid.innerHTML = "";
    const text = q.value.toLowerCase();
    const items = data.connectors.filter((c) =>
      (!cat.value || c.category === cat.value) &&
      (filter === "all" || (filter === "installed" && c.installed) || (filter === "signin" && c.sign_in !== "none")) &&
      (!text || (c.name + " " + c.description + " " + c.category).toLowerCase().includes(text)));
    if (!items.length) grid.append(el("div", { class: "muted small" }, "Nothing matches."));
    let lastCat = null;
    for (const c of items.sort((a, b) => a.category.localeCompare(b.category) || a.name.localeCompare(b.name))) {
      if (c.category !== lastCat) { grid.append(el("h3", { class: "conn-cat" }, c.category)); lastCat = c.category; }
      grid.append(card(c, false));
    }
  }
  async function load() { data = await api("/api/connectors"); if (cat.options.length === 1) for (const k of data.categories) cat.append(el("option", { value: k }, k)); draw(); }
  for (const [k, label] of [["all", "All"], ["installed", "Installed"], ["signin", "Needs sign-in"]])
    filters.append(el("button", { class: "tab" + (k === "all" ? " active" : ""), "data-k": k, onclick: (e) => { filter = k; filters.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.k === k)); draw(); } }, label));
  q.oninput = () => data && draw(); cat.onchange = () => data && draw();

  // Browse more: the official MCP Registry, only on click (uses the internet)
  const rq = el("input", { type: "text", class: "search", placeholder: "e.g. postgres, figma, weather", "aria-label": "Search the MCP Registry" });
  const rgrid = el("div", { class: "conn-grid" });
  const rbtn = el("button", { onclick: async () => {
    rbtn.disabled = true; rgrid.innerHTML = ""; rgrid.append(el("div", { class: "muted small" }, "Searching the MCP Registry…"));
    try {
      const r = await api(`/api/connectors/registry?q=${encodeURIComponent(rq.value)}`);
      rgrid.innerHTML = "";
      if (!r.results.length) rgrid.append(el("div", { class: "muted small" }, "No results."));
      for (const c of r.results) rgrid.append(card(c, true));
    } catch (e) { rgrid.innerHTML = ""; msg.textContent = e.message; }
    rbtn.disabled = false;
  } }, "Search the MCP Registry (uses the internet)");
  const catalogPane = el("div", { class: "mcp-list" }, el("div", { class: "row" }, q, cat, filters), grid);
  const browsePane = el("div", { class: "mcp-list hidden" },
    el("div", { class: "small muted" }, "Listings from the official MCP Registry. Anyone can publish there, so treat results as community and unverified: check the source before you add one. Added servers stay off until you review them."),
    el("div", { class: "row" }, rq, rbtn), rgrid);
  const tabs = el("div", { class: "mcp-tabs" });
  for (const [k, label, pane] of [["catalog", "Verified catalog", catalogPane], ["browse", "Browse more", browsePane]])
    tabs.append(el("button", { class: "tab" + (k === "catalog" ? " active" : ""), "data-k": k, onclick: () => {
      tabs.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.k === k));
      catalogPane.classList.toggle("hidden", k !== "catalog"); browsePane.classList.toggle("hidden", k !== "browse");
    } }, label));
  modal("Connectors",
    el("div", { class: "small muted" }, "Give Isle more tools. Every catalog entry was checked against an official source (linked). New connectors are added switched off: you review them in MCP servers, then sign in if needed."),
    tabs, msg, catalogPane, browsePane);
  await load();
}

/* ---------------------------------------------------------------- statistics */
const SERIES = [["prompt", "Prompt"], ["completion", "Completion"], ["reasoning", "Reasoning"]];
const SVGNS = "http://www.w3.org/2000/svg";
const sv = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
const fmtN = (n) => (n == null ? "–" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e4 ? Math.round(n / 1e3) + "K" : Math.round(n).toLocaleString());
function niceStep(v) { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)), m = v / p; return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p; }
function niceMax(v, ticks = 4) { return niceStep(v / ticks) * ticks; }
function chartTip() { return el("div", { class: "chart-tip hidden", role: "status" }); }
function showTip(tip, evt, lines) {
  tip.innerHTML = ""; for (const l of lines) tip.append(el("div", {}, l));
  const box = tip.parentElement.getBoundingClientRect();
  tip.style.left = Math.min(evt.clientX - box.left + 12, box.width - 180) + "px";
  tip.style.top = evt.clientY - box.top + 12 + "px";
  tip.classList.remove("hidden");
}
function dayChart(byDay) {
  const W = 640, H = 220, L = 46, B = 26, T = 10, R = 8;
  const wrap = el("div", { class: "chart" });
  const tip = chartTip();
  if (!byDay.length) { wrap.append(el("div", { class: "muted small" }, "No model calls recorded yet.")); return wrap; }
  const totals = byDay.map((d) => SERIES.reduce((a, [k]) => a + (d[k] || 0), 0));
  const max = niceMax(Math.max(...totals));
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Tokens per day, stacked by prompt, completion and reasoning" });
  for (let i = 0; i <= 4; i++) {
    const y = T + ((H - T - B) * i) / 4;
    svg.append(sv("line", { x1: L, x2: W - R, y1: y, y2: y, class: "grid" }), sv("text", { x: L - 6, y: y + 4, class: "axis", "text-anchor": "end" }, fmtN(max * (1 - i / 4))));
  }
  const n = byDay.length, slot = (W - L - R) / n, bw = Math.max(3, Math.min(28, slot * 0.6));
  byDay.forEach((d, i) => {
    const x = L + i * slot + (slot - bw) / 2;
    let y = H - B;
    const g = sv("g", { class: "bar-group", tabindex: "0" });
    SERIES.forEach(([k], si) => {
      const v = d[k] || 0; if (!v) return;
      const h = ((H - T - B) * v) / max;
      g.append(sv("rect", { x, y: y - h, width: bw, height: Math.max(0, h - 2), rx: si === SERIES.length - 1 || !SERIES.slice(si + 1).some(([kk]) => d[kk]) ? 3 : 0, class: "s" + si }));
      y -= h;
    });
    g.append(sv("rect", { x: L + i * slot, y: T, width: slot, height: H - T - B, class: "hit" }));
    const lines = [d.day, ...SERIES.map(([k, name]) => `${name}: ${fmtN(d[k] || 0)}`), `${d.calls || 0} calls${d.compactions ? `, ${d.compactions} compactions` : ""}`];
    g.addEventListener("mousemove", (e) => showTip(tip, e, lines));
    g.addEventListener("mouseleave", () => tip.classList.add("hidden"));
    svg.append(g);
    if (n <= 10 || i % Math.ceil(n / 8) === 0) svg.append(sv("text", { x: x + bw / 2, y: H - 8, class: "axis", "text-anchor": "middle" }, d.day.slice(5)));
  });
  wrap.append(el("div", { class: "legend" }, SERIES.map(([, name], si) => el("span", {}, el("i", { class: "sw s" + si }), name))), svg, tip);
  return wrap;
}
function modelChart(byModel) {
  const rows = byModel.map((m) => ({ name: shortModel(m.model) || "(unknown)", v: (m.prompt || 0) + (m.completion || 0) + (m.reasoning || 0), m })).sort((a, b) => b.v - a.v).slice(0, 8);
  const wrap = el("div", { class: "chart" });
  const tip = chartTip();
  if (!rows.length) return wrap;
  const W = 640, rh = 26, L = 170, H = rows.length * rh + 6, max = niceMax(rows[0].v);
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Total tokens by model" });
  rows.forEach((r, i) => {
    const y = 3 + i * rh, w = Math.max(2, ((W - L - 70) * r.v) / max);
    const g = sv("g", { class: "bar-group" });
    g.append(sv("text", { x: L - 8, y: y + 15, class: "axis", "text-anchor": "end" }, r.name.slice(0, 26)),
      sv("rect", { x: L, y: y + 4, width: w, height: rh - 10, rx: 3, class: "s0" }),
      sv("text", { x: L + w + 6, y: y + 15, class: "val" }, fmtN(r.v)),
      sv("rect", { x: 0, y, width: W, height: rh, class: "hit" }));
    const lines = [r.m.model || "(unknown)", `${fmtN(r.v)} tokens in ${r.m.calls || 0} calls`, `avg ${r.m.tps ? r.m.tps.toFixed(1) : "–"} tok/s, first token ${r.m.ttft ? r.m.ttft.toFixed(2) + "s" : "–"}`];
    g.addEventListener("mousemove", (e) => showTip(tip, e, lines));
    g.addEventListener("mouseleave", () => tip.classList.add("hidden"));
    svg.append(g);
  });
  wrap.append(svg, tip);
  return wrap;
}
function sortableTable(rows, cols) {
  let key = cols[1][0], dir = -1;
  const table = el("table", { class: "stats" });
  const draw = () => {
    table.innerHTML = "";
    const sorted = [...rows].sort((a, b) => { const x = a[key], y = b[key]; return (typeof x === "string" ? String(x).localeCompare(y) : (x || 0) - (y || 0)) * dir; });
    table.append(el("thead", {}, el("tr", {}, cols.map(([k, label]) => el("th", { "aria-sort": k === key ? (dir > 0 ? "ascending" : "descending") : "none" },
      el("button", { onclick: () => { if (key === k) dir = -dir; else { key = k; dir = -1; } draw(); } }, label + (k === key ? (dir > 0 ? " ▲" : " ▼") : "")))))));
    table.append(el("tbody", {}, sorted.map((r) => el("tr", {}, cols.map(([k, , f]) => el("td", {}, f ? f(r[k], r) : r[k] ?? "–"))))));
  };
  draw();
  return table;
}
async function openStats() {
  const daysSel = el("select", { "aria-label": "Time range" }, [[7, "Last 7 days"], [30, "Last 30 days"], [365, "Last year"]].map(([v, t]) => el("option", { value: v }, t)));
  daysSel.value = "30";
  const body = el("div", { class: "mcp-list" });
  const render = async () => {
    const d = await api(`/api/stats?days=${daysSel.value}`);
    const t = d.totals;
    const all = (t.prompt || 0) + (t.completion || 0) + (t.reasoning || 0);
    const withTotal = (rs) => rs.map((r) => ({ ...r, total: (r.prompt || 0) + (r.completion || 0) + (r.reasoning || 0) }));
    const n = (v) => fmtN(v), sec = (v) => (v == null ? "–" : v.toFixed(2) + "s"), tps = (v) => (v == null ? "–" : v.toFixed(1));
    body.innerHTML = "";
    body.append(
      el("div", { class: "tiles" },
        [["Tokens", n(all)], ["Model calls", n(t.calls || 0)], ["Avg speed", (t.tps ? t.tps.toFixed(1) : "–") + " tok/s"], ["Avg first token", sec(t.ttft)], ["Context summaries", n(t.compactions || 0)]]
          .map(([k, v]) => el("div", { class: "tile" }, el("div", { class: "tile-v" }, v), el("div", { class: "tile-k" }, k)))),
      el("h3", {}, "Tokens per day"), dayChart(d.by_day),
      el("h3", {}, "Tokens by model"), modelChart(d.by_model),
      el("h3", {}, "By chat"), sortableTable(withTotal(d.by_chat), [["title", "Chat"], ["total", "Tokens", n], ["prompt", "Prompt", n], ["completion", "Completion", n], ["reasoning", "Reasoning", n], ["calls", "Calls"], ["compactions", "Summaries"], ["tps", "tok/s", tps]]),
      el("h3", {}, "By model"), sortableTable(withTotal(d.by_model), [["model", "Model", (v) => shortModel(v) || "(unknown)"], ["total", "Tokens", n], ["calls", "Calls"], ["tps", "tok/s", tps], ["ttft", "First token", sec], ["seconds", "Time", (v) => (v ? Math.round(v) + "s" : "–")]]),
      el("h3", {}, "Auto routing decisions"), d.routes && d.routes.length ? sortableTable(d.routes, [["model", "Model", (v) => shortModel(v)], ["times", "Times"], ["reason", "Why"]]) : el("div", { class: "muted small" }, "No routing decisions yet."),
      el("h3", {}, "By effort"), sortableTable(withTotal(d.by_effort), [["effort", "Effort", (v) => v || "(not set)"], ["total", "Tokens", n], ["calls", "Calls"], ["reasoning", "Reasoning", n], ["tps", "tok/s", tps]]));
  };
  daysSel.onchange = render;
  modal("Token statistics", el("div", { class: "row" }, daysSel, el("span", { class: "small muted" }, "Every model call is counted on this Mac. Nothing is sent anywhere.")), body);
  await render();
}

/* ---------------------------------------------------------------- other apps' models */
function modelChoice(ev) {
  const cid = S.chat.id;
  const remember = el("input", { type: "checkbox", id: "remember-app" });
  const answer = async (choice) => {
    try { await api(`/api/chats/${cid}/model-choice/${ev.request_id}`, { method: "POST", body: { choice, remember: remember.checked } }); } catch {}
    $("#modal").close(); setStatus("");
  };
  modal(ev.kind === "foreign_model" ? `${ev.app} is using this model` : "Memory is tight",
    el("div", { class: "sec-warn info" }, ev.kind === "foreign_model" ? "🤝 Shared model" : "🧠 Other apps are holding memory"),
    el("p", {}, ev.text),
    el("div", { class: "small muted" }, `Model: ${shortModel(ev.model)} · ${ev.app} holds about ${ev.held_gb} GB. Isle never stops or closes another app.`),
    el("div", { class: "choice-list" }, ev.options.map((o) => el("button", { class: o.id === "cancel" ? "" : o.id === ev.options[0].id ? "primary" : "", onclick: () => answer(o.id) }, o.label))),
    el("label", { class: "small", for: "remember-app" }, remember, ` Remember for ${ev.app} (change it in Settings)`));
  const dlg = $("#modal");
  const onClose = () => { dlg.removeEventListener("close", onClose); if (dlg.dataset.answered !== ev.request_id) api(`/api/chats/${cid}/model-choice/${ev.request_id}`, { method: "POST", body: { choice: "cancel" } }).catch(() => {}); };
  dlg.addEventListener("close", onClose);
  for (const b of dlg.querySelectorAll(".choice-list button")) b.addEventListener("click", () => { dlg.dataset.answered = ev.request_id; });
}
async function sharingSection() {
  const r = await api("/api/sharing");
  const entries = Object.entries(r.remembered);
  const box = el("div", { class: "small" }, entries.length ? entries.map(([app, c]) => `• ${app}: ${{ share: "share its model", wait: "wait", smaller: "use a smaller model", cancel: "cancel" }[c] || c}`).join("\n") : "No remembered choices.");
  return [el("h3", {}, "Models shared with other apps"),
    el("div", { class: "small muted" }, "What Isle does without asking when another app (like Pattern Tutor) has a model loaded."),
    box,
    entries.length ? el("button", { onclick: async () => { await api("/api/sharing/reset", { method: "POST" }); box.textContent = "No remembered choices. Isle will ask again."; } }, "Ask me again") : null];
}

/* ---------------------------------------------------------------- effort */
const EFFORT_HELP = {
  low: "Low: no thinking, up to 15 steps, no subagents. Fastest.",
  medium: "Medium: short thinking (≈1K tokens), up to 30 steps, 1 subagent.",
  high: "High: longer thinking (≈4K), up to 50 steps, checks its work, 2 subagents.",
  max: "Max: deep thinking (≈16K), up to 100 steps, checks its work, 4 subagents. Slowest.",
};
function showEffort() {
  const v = (S.chat && S.chat.effort) || S.defaultEffort || "medium";
  $("#effort").value = v;
  for (const b of document.querySelectorAll("#effort-seg button")) {
    b.setAttribute("aria-checked", String(b.dataset.v === v));
    b.tabIndex = b.dataset.v === v ? 0 : -1;
    b.title = EFFORT_HELP[b.dataset.v];
  }
}

/* ---------------------------------------------------------------- models */
const CONTEXTS = [8192, 16384, 32768, 65536, 131072];
async function openModels() {
  const ctxSel = el("select", { "aria-label": "Context size" }, CONTEXTS.map((n) => el("option", { value: n }, `${n / 1024}K tokens`)));
  const body = el("div", { class: "mcp-list" });
  const msg = el("div", { class: "small muted", role: "status" });
  const chatCtx = S.chat && S.chat.context;
  let data = null;
  const fitBadge = (f) => f ? el("span", { class: "fit " + f.level, title: f.message }, { green: "fits", amber: "tight", red: "won't fit", loaded: "loaded" }[f.level]) : el("span", { class: "small muted" }, "size unknown");
  const compareLine = (c) => {
    if (!c) return el("div", { class: "compare muted" }, "Comparable to: no verified comparison");
    const nums = c.benchmark ? `${c.benchmark} ${c.score}` : "source";
    return el("div", { class: "compare", title: c.detail || "" }, c.tier.startsWith("No verified") ? "" : "Comparable to: ", el("b", {}, c.tier), " ",
      el("a", { href: c.source, target: "_blank", rel: "noopener" }, `(${nums}${c.vendor_reported ? ", vendor-reported" : ""})`));
  };

  async function choose(m, makeDefault) {
    const f = m.fit;
    if (f && f.level === "red") { msg.textContent = f.message; return; }
    if (f && f.level === "amber" && !confirm(`${m.name}: ${f.message}\n\nUse it anyway?`)) return;
    const context = +ctxSel.value;
    if (makeDefault) {
      await api("/api/models/default", { method: "POST", body: { model: m.id, context } });
      S.defaultModel = m.id; msg.textContent = `${m.name} is now the default for new chats.`;
    } else {
      if (!S.chat) await newChat();
      S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { model: m.id, context } });
      msg.textContent = `This chat now uses ${m.name}. It loads when you send the next message.`;
    }
    showChatMeta();
  }
  function row(m, kind) {
    const f = m.fit;
    const red = f && f.level === "red";
    const acts = [];
    if (kind === "catalog" && !m.downloaded) {
      const dl = data.download;
      const busy = dl && dl.status === "downloading";
      const paused = m.partial_gb !== null && m.partial_gb !== undefined && !(busy && dl.repo === m.id);
      const left = paused ? Math.max(0.1, m.size_gb - m.partial_gb).toFixed(1) : m.size_gb;
      acts.push(el("button", { class: "primary", disabled: busy || undefined, onclick: async () => {
        const warn = red ? `\n\nRight now it would NOT fit: ${f.message}` : "";
        if (!confirm(`${paused ? "Resume" : "Download"} ${m.name}: about ${left} GB from Hugging Face. Use a fast, unmetered connection (not a phone hotspot).${warn}`)) return;
        try { await api("/api/models/download", { method: "POST", body: { repo: m.id } }); refresh(); } catch (e) { msg.textContent = e.message; }
      } }, paused ? `Resume (${left} GB left)` : `Download (${m.size_gb} GB)`));
    } else if (m.runnable !== false || m.base_url) {
      acts.push(el("button", { class: "primary", disabled: red || undefined, title: red ? f.message : "", onclick: () => choose(m, false) }, "Use in this chat"));
      acts.push(el("button", { disabled: red || undefined, onclick: () => choose(m, true) }, "Make default"));
    }
    return el("div", { class: "card model-row" },
      el("div", { class: "meta" },
        el("div", { class: "mcp-top" }, el("b", {}, m.name), fitBadge(f),
          m.size_gb ? el("span", { class: "badge" }, `${m.size_gb} GB`) : null,
          m.id === data.default ? el("span", { class: "badge local" }, "default") : null,
          kind === "catalog" && m.downloaded ? el("span", { class: "badge local" }, "on this Mac") : null,
          kind === "catalog" && !m.downloaded && m.partial_gb != null ? el("span", { class: "badge net", title: "Not usable until it finishes. Auto won't use it." }, `Paused (${m.partial_gb} of ${m.size_gb} GB)`) : null),
        m.note ? el("div", { class: "small muted" }, m.note) : null,
        compareLine(m.compare),
        f ? el("div", { class: "why " + f.level }, f.message) : null),
      el("div", { class: "acts" }, acts));
  }
  async function refresh() {
    try { data = await api(`/api/models?context=${ctxSel.value}`); } catch (e) { msg.textContent = e.message; return; }
    const m = data.memory;
    body.innerHTML = "";
    const used = m.total_gb - m.available_gb;
    body.append(el("div", { class: "card" },
      el("div", { class: "small" }, `This Mac: ${m.total_gb} GB memory · the GPU may use up to ${m.gpu_limit_gb} GB · ~${m.available_gb} GB free right now`),
      el("div", { class: "mem-bar", title: "used / free" },
        el("span", { style: `width:${(100 * used) / m.total_gb}%;background:var(--muted)` }),
        el("span", { style: `width:${(100 * m.available_gb) / m.total_gb}%;background:var(--accent)` })),
      m.servers.length ? el("div", { class: "small muted" }, "Model servers already running: " + m.servers.map((s) => `${shortModel(s.model) || s.kind} on port ${s.port} (${s.rss_gb} GB)`).join(", ")) : null));
    const dl = data.download;
    if (dl && dl.status !== "done") body.append(el("div", { class: "card" },
      el("div", { class: "small" }, `${dl.status === "downloading" ? "Downloading" : dl.status} ${dl.repo}: ${dl.gb} of ${dl.total_gb} GB (${dl.percent}%) ${dl.error || ""}`),
      el("div", { class: "progress" }, el("span", { style: `width:${dl.percent}%` })),
      dl.status === "downloading" ? el("button", { onclick: async () => { await api("/api/models/download/cancel", { method: "POST" }); refresh(); } }, "Cancel download") : null));
    const chatAuto = S.chat ? (S.chat.model === "auto" || (!S.chat.model && S.autoDefault !== false)) : S.autoDefault !== false;
    body.append(el("div", { class: "card model-row auto-card" },
      el("div", { class: "meta" },
        el("div", { class: "mcp-top" }, el("b", {}, "✦ Auto"), el("span", { class: "badge local" }, "recommended"), chatAuto ? el("span", { class: "badge local" }, "in use") : null),
        el("div", { class: "small muted" }, "Isle picks a model for each task: the strongest for hard or High-effort work, a fast agentic one for tool-heavy coding, one that can see for pictures, a fast one for short questions and subagents. It loads models when needed and unloads idle ones (after " + (S.idleMinutes || 10) + " min) to make room. It only uses models that are installed and fit.")),
      el("div", { class: "acts" },
        el("button", { class: "primary", onclick: async () => { if (!S.chat) await newChat(); S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { model: "auto" } }); msg.textContent = "This chat now uses Auto."; showChatMeta(); } }, "Use Auto in this chat"),
        el("button", { onclick: async () => { await api("/api/models/default", { method: "POST", body: { model: "auto", context: +ctxSel.value } }); S.autoDefault = true; msg.textContent = "Auto is now the default for new chats."; showChatMeta(); } }, "Make Auto the default"))));
    try {
      const pool = await api("/api/pool");
      S.idleMinutes = pool.idle_unload_minutes;
      body.append(el("h3", {}, "Models in memory"));
      if (!pool.loaded.length) body.append(el("div", { class: "muted small" }, "None loaded by Isle right now."));
      for (const m of pool.loaded) {
        body.append(el("div", { class: "card model-row" },
          el("div", { class: "meta" },
            el("div", { class: "mcp-top" }, el("b", {}, shortModel(m.model)),
              el("span", { class: "badge" + (m.busy ? " net" : " local") }, m.busy ? "busy" : m.state === "loading" ? "loading" : `idle ${Math.round(m.idle_s / 60)} min`),
              m.shared ? el("span", { class: "badge", title: "Served by another app (like Pattern Tutor). Isle never stops it." }, "shared") : null,
              m.shared_with && m.shared_with.length ? el("span", { class: "badge net", title: "Another app is connected to this model, so Isle won't unload it on its own." }, "also used by " + m.shared_with.join(", ")) : null,
              m.rss_gb ? el("span", { class: "badge" }, `${m.rss_gb} GB`) : null,
              el("span", { class: "small muted" }, `port ${m.port}`))),
          el("div", { class: "acts" }, m.shared || (m.shared_with && m.shared_with.length) ? null : el("button", { disabled: m.busy || undefined, title: m.busy ? "It's answering right now" : "", onclick: async () => {
            try { await api("/api/pool/unload", { method: "POST", body: { model: m.model } }); refresh(); } catch (e) { msg.textContent = e.message; }
          } }, "Unload"))));
      }
    } catch {}
    body.append(el("h3", {}, "On this Mac"));
    if (!data.local.length) body.append(el("div", { class: "muted small" }, "No MLX models found in the Hugging Face cache or LM Studio."));
    for (const x of data.local) body.append(row(x, "local"));
    if (data.served.length) { body.append(el("h3", {}, "Running in other apps")); for (const x of data.served) body.append(row(x, "served")); }
    body.append(el("h3", {}, "Recommended downloads"));
    for (const x of data.catalog) body.append(row(x, "catalog"));
  }
  ctxSel.value = String(chatCtx && CONTEXTS.includes(chatCtx) ? chatCtx : 32768);
  ctxSel.onchange = refresh;
  modal("Model",
    el("div", { class: "small muted" }, "Pick the model for this chat. Isle checks it fits in memory before loading, and never touches another app's model."),
    el("div", { class: "row" }, el("label", { class: "small" }, "Context size "), ctxSel),
    msg, body);
  asPopover($("#model-chip"));
  await refresh();
  const timer = setInterval(() => { if (!$("#modal").open || !document.contains(body)) { clearInterval(timer); return; } if (data && data.download && data.download.status === "downloading") refresh(); }, 2000);
}

/* ---------------------------------------------------------------- artifacts */
function collectArtifacts() {
  const items = [];
  const files = new Map();
  for (const m of S.messages) {
    if (m.role === "assistant" && m.content) {
      const re = /```([\w+-]*)\n([\s\S]*?)```/g;
      let mm, n = 0;
      while ((mm = re.exec(m.content))) {
        if (mm[2].split("\n").length < 4) continue;
        n++;
        items.push({ name: `${mm[1] || "text"} snippet ${items.length + 1}`, lang: mm[1], content: mm[2] });
      }
    }
    if (m.role === "tool" && (m.name === "write_file" || m.name === "edit_file") && !m.is_error && m.args && m.args.path) {
      files.set(m.args.path, { name: m.args.path, path: m.args.path, lang: m.args.path.split(".").pop() });
    }
  }
  S.artifacts = [...files.values(), ...items];
  const sel = $("#art-select");
  sel.innerHTML = "";
  S.artifacts.forEach((a, i) => sel.append(el("option", { value: i }, (a.path ? "📄 " : "‹› ") + a.name)));
  if (S.artIndex >= S.artifacts.length) S.artIndex = -1;
  if (S.artIndex >= 0) sel.value = S.artIndex;
}
function syncArtClass() { $("#app").classList.toggle("with-artifacts", !$("#artifacts").classList.contains("hidden")); }
async function openArtifact(a, view) {
  $("#artifacts").classList.remove("hidden"); syncArtClass();
  if (a) {
    const idx = S.artifacts.findIndex((x) => x.content === a.content && x.name === a.name);
    if (idx >= 0) S.artIndex = idx; else { S.artifacts.push(a); S.artIndex = S.artifacts.length - 1; collectSelect(); }
  }
  if (view) S.artView = view;
  await showArtifact();
}
function collectSelect() {
  const sel = $("#art-select"); sel.innerHTML = "";
  S.artifacts.forEach((a, i) => sel.append(el("option", { value: i }, (a.path ? "📄 " : "‹› ") + a.name)));
  sel.value = S.artIndex;
}
async function artifactContent(a) {
  if (a.content !== undefined) return a.content;
  const r = await fetch(`/api/chats/${S.chat.id}/file?path=${encodeURIComponent(a.path)}`, { headers: authHeaders() });
  return r.ok ? r.text() : `(could not read ${a.path})`;
}
async function showArtifact() {
  const body = $("#art-body");
  document.querySelectorAll(".art-tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.view === S.artView));
  const a = S.artifacts[S.artIndex];
  if (!a) { body.innerHTML = '<p class="muted pad">Code blocks and files from this chat appear here.</p>'; return; }
  $("#art-select").value = S.artIndex;
  const content = await artifactContent(a);
  const lang = (a.lang || "").toLowerCase();
  body.innerHTML = "";
  if (S.artView === "preview") {
    if (["html", "htm", "svg"].includes(lang)) {
      const frame = el("iframe", { sandbox: "allow-scripts allow-forms allow-modals", title: "Preview" });
      if (a.path && S.chat) frame.src = `/api/chats/${S.chat.id}/raw/${a.path.split("/").map(encodeURIComponent).join("/")}`;
      else frame.srcdoc = content;
      body.append(frame); return;
    }
    if (["md", "markdown"].includes(lang)) { body.append(renderMarkdown(content)); return; }
  }
  const code = el("code");
  try { code.innerHTML = lang && hljs.getLanguage(lang) ? hljs.highlight(content, { language: lang }).value : hljs.highlightAuto(content).value; }
  catch { code.textContent = content; }
  body.append(el("pre", {}, code));
}

/* ---------------------------------------------------------------- model status */
async function pollStatus() {
  try {
    const st = await api("/api/status");
    S.model = st.model;
    const s = st.model.status;
    document.body.className = "model-" + s;
    $("#model-light").className = "light " + s;
    $("#model-label").textContent = { off: "Model off", loading: "Loading…", ready: "Ready", error: "Model error" }[s] || s;
    $("#model-toggle").title = `${st.model.model}\n${st.model.detail || ""}\nClick to turn ${s === "off" || s === "error" ? "on" : "off"}.`;
    $("#hint").textContent = s === "ready" ? "" : s === "loading" ? "The model is loading. You can type meanwhile." : s === "off" ? "The model is off. Turn it on to chat." : st.model.detail;
    const nb = $("#notice");
    if (st.notice) {
      nb.innerHTML = ""; nb.append("ℹ " + st.notice, el("button", { onclick: async () => { await api("/api/notice/dismiss", { method: "POST" }); nb.classList.add("hidden"); } }, "OK"));
      nb.classList.remove("hidden");
    }
    const mw = $("#mem-warning");
    const p = st.memory && st.memory.pressure;
    if (p && p !== "normal" && st.running.length) {
      mw.innerHTML = "";
      mw.append(`⚠ macOS is ${p === "critical" ? "critically " : ""}short of memory${st.memory.swap_used_gb ? ` (${st.memory.swap_used_gb} GB in swap)` : ""}. Things may slow right down.`,
        el("button", { onclick: async () => { for (const id of st.running) await api(`/api/chats/${id}/stop`, { method: "POST" }).catch(() => {}); } }, "Stop generating"));
      mw.classList.remove("hidden");
    } else mw.classList.add("hidden");
    S.autoDefault = st.auto_default;
    if (!S.chat || !S.chat.model) { $("#model-chip-label").textContent = st.auto_default ? "Auto" : shortModel(st.model.model); }
  } catch { document.body.className = "model-error"; }
}

/* ---------------------------------------------------------------- modals */
function modal(title, ...content) {
  const dlg = $("#modal");
  dlg.classList.remove("popover", "settings-window");
  $("#modal-title").textContent = title;
  const body = $("#modal-body");
  body.innerHTML = "";
  body.append(...content.filter((c) => c !== null && c !== undefined && c !== false));
  if (!$("#modal").open) $("#modal").showModal();
}
/* Show the open sheet as a popover under a toolbar button (the model picker). */
function asPopover(anchor) {
  const dlg = $("#modal"), r = anchor.getBoundingClientRect();
  dlg.classList.add("popover");
  const w = Math.min(560, window.innerWidth * 0.92);
  if (!r.width) {  // the native shell: the button is in the macOS toolbar, just above the page's right side
    dlg.style.setProperty("--pop-top", "6px");
    dlg.style.setProperty("--pop-left", `${Math.max(8, window.innerWidth - w - 12)}px`);
    return;
  }
  dlg.style.setProperty("--pop-top", `${r.bottom + 6}px`);
  dlg.style.setProperty("--pop-left", `${Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2))}px`);
}
async function openSettings(tab = "general") {
  const [settings, status] = await Promise.all([api("/api/settings"), api("/api/status")]);
  const msg = el("div", { class: "small muted", role: "status" });
  const say = (t) => { msg.textContent = t; };
  const save = async (patch, done = "Saved.") => {
    try { await api("/api/settings", { method: "PUT", body: { ...settings, ...patch } }); Object.assign(settings, patch); say(done); pollStatus(); }
    catch (e) { say("Couldn't save: " + e.message); }
  };
  const segmented = (options, value, onPick, label) => {
    const box = el("div", { class: "segmented", role: "radiogroup", "aria-label": label });
    for (const [v, text] of options) {
      const b = el("button", { role: "radio", "aria-checked": String(v === value), onclick: () => {
        box.querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b))); onPick(v);
      } }, text);
      box.append(b);
    }
    return box;
  };
  const panes = {
    async general() {
      const mem = await api("/api/memory");
      const projectId = S.chat && S.chat.project_id;
      const pmem = projectId ? await api(`/api/memory?project_id=${projectId}`) : null;
      const g = el("textarea", { class: "short", spellcheck: "false", placeholder: "Facts Isle should always know about you." }); g.value = mem.text;
      const p = pmem ? el("textarea", { class: "short", spellcheck: "false" }) : null; if (p) p.value = pmem.text;
      return [
        el("div", { class: "form-row" },
          el("label", {}, "Appearance:"), segmented([["auto", "Auto"], ["light", "Light"], ["dark", "Dark"]], currentTheme(), setTheme, "Appearance"),
          el("label", {}, "Default effort:"), segmented([["low", "Low"], ["medium", "Medium"], ["high", "High"], ["max", "Max"]], settings.default_effort || "medium", (v) => { S.defaultEffort = v; save({ default_effort: v }); showEffort(); }, "Default effort"),
          el("label", {}, "Data folder:"), el("span", { class: "small mcp-target" }, status.data_dir)),
        el("h3", {}, "Memory"), el("div", { class: "small muted" }, "Facts Isle always knows. It can add to them with the remember tool."),
        g, p ? el("div", { class: "small muted" }, "This project only:") : null, p,
        el("div", { class: "row" }, el("button", { onclick: async () => {
          await api("/api/memory", { method: "PUT", body: { text: g.value } });
          if (p) await api(`/api/memory?project_id=${projectId}`, { method: "PUT", body: { text: p.value } });
          say("Memory saved.");
        } }, "Save Memory"), el("span", { class: "spacer", style: "flex:1" }),
          el("button", { class: "danger", onclick: () => { if (confirm("Quit Isle? Models Isle started are stopped; other apps are left alone.")) api("/api/quit", { method: "POST" }).then(() => { document.body.innerHTML = '<p class="pad">Isle has quit.</p>'; }); } }, "Quit Isle")),
      ];
    },
    async models() {
      const idle = el("input", { type: "text", value: String(settings.idle_unload_minutes ?? 10), style: "width:60px", "aria-label": "Minutes" });
      const routing = el("textarea", { spellcheck: "false", "aria-label": "Auto routing" }); routing.value = JSON.stringify(settings.auto_routing || {}, null, 2);
      return [
        el("div", { class: "form-row" },
          el("label", {}, "Default model:"), el("div", { class: "row" }, el("span", {}, (settings.default_model || "auto") === "auto" ? "Auto" : shortModel(settings.default_model)), el("button", { onclick: () => { $("#modal").close(); openModels(); } }, "Choose…")),
          el("label", {}, "Unload idle models after:"), el("div", { class: "row" }, idle, el("span", {}, "minutes"), el("button", { onclick: () => save({ idle_unload_minutes: Math.max(1, +idle.value || 10) }) }, "Apply"))),
        el("h3", {}, "Auto routing"),
        el("div", { class: "small muted" }, "Overrides for Auto mode's rules, model traits and switch penalty (JSON). Leave {} for the defaults."),
        routing,
        el("div", { class: "row" }, el("button", { onclick: () => { try { save({ auto_routing: JSON.parse(routing.value || "{}") }, "Routing saved."); } catch (e) { say("That isn't valid JSON: " + e.message); } } }, "Save Routing")),
      ];
    },
    async connectors() {
      return [
        el("div", { class: "small muted" }, "Tools from MCP servers, skills and rules."),
        el("div", { class: "form-row" },
          el("label", {}, "MCP servers:"), el("span", {}, status.mcp.length ? `${status.mcp.filter((m) => m.status === "connected").length} of ${status.mcp.length} connected` : "None yet"),
          el("label", {}, "Skills:"), el("span", {}, `${status.skills.length} enabled`)),
        el("div", { class: "row" },
          el("button", { onclick: () => { $("#modal").close(); openConnectors(); } }, "Connectors…"),
          el("button", { onclick: () => { $("#modal").close(); openMCP(); } }, "MCP Servers…"),
          el("button", { onclick: () => { $("#modal").close(); openSkills(); } }, "Skills & Rules…")),
      ];
    },
    async privacy() {
      const mode = el("select", { class: "popup", "aria-label": "Default permission mode" },
        el("option", { value: "ask" }, "Ask Every Time"), el("option", { value: "auto" }, "Auto in Folder"), el("option", { value: "readonly" }, "Read-Only"));
      mode.value = settings.default_permission_mode || "ask";
      mode.onchange = () => save({ default_permission_mode: mode.value });
      return [
        el("div", { class: "form-row" },
          el("label", {}, "New chats start in:"), mode,
          el("label", {}, "Destructive actions:"), el("span", {}, "Always ask (can't be turned off)"),
          el("label", {}, "Secrets:"), el("span", {}, "Stored in your macOS Keychain")),
        el("div", { class: "small muted" }, "Everything stays on this Mac unless you use something that's online: downloads, remote connectors, the MCP Registry search or Claude updates."),
        ...(await sharingSection()),
        ...(await selfHistorySection()),
      ];
    },
    async advanced() {
      const cfg = el("textarea", { spellcheck: "false", "aria-label": "Configuration" }); cfg.value = JSON.stringify(settings, null, 2);
      return [
        el("div", { class: "small muted" }, "The full configuration (secrets are shown as ••••••)."),
        cfg,
        el("div", { class: "row" },
          el("button", { onclick: async () => { try { await api("/api/settings", { method: "PUT", body: JSON.parse(cfg.value) }); say("Settings saved."); pollStatus(); } catch (e) { say("Couldn't save: " + e.message); } } }, "Save Configuration"),
          el("button", { onclick: () => { $("#modal").close(); openUpdates(); } }, "Check Claude Updates…")),
      ];
    },
  };
  const TABS = [["general", "General", "i-gear"], ["models", "Models", "i-cpu"], ["connectors", "Connectors", "i-puzzle"], ["privacy", "Privacy & Security", "i-shield"], ["advanced", "Advanced", "i-wrench"]];
  const bar = el("div", { class: "settings-tabs", role: "tablist", "aria-label": "Settings" });
  const pane = el("div", { class: "settings-pane", role: "tabpanel" });
  const show = async (k) => {
    bar.querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.k === k)));
    pane.replaceChildren(...(await panes[k]()).filter(Boolean));
    $("#modal-title").textContent = TABS.find((t) => t[0] === k)[1];
  };
  for (const [k, label, icon] of TABS) {
    const b = el("button", { role: "tab", "data-k": k, onclick: () => show(k) });
    b.innerHTML = `<svg class="ic"><use href="#${icon}"/></svg>`;
    b.append(label);
    bar.append(b);
  }
  bar.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const keys = TABS.map((t) => t[0]), cur = keys.indexOf(bar.querySelector('[aria-selected="true"]').dataset.k);
    const next = keys[(cur + (e.key === "ArrowRight" ? 1 : keys.length - 1)) % keys.length];
    show(next); bar.querySelector(`[data-k="${next}"]`).focus();
  });
  modal("Settings", bar, pane, msg);
  $("#modal").classList.add("settings-window");
  await show(tab);
}
async function openUpdates() {
  const list = el("div", { class: "row", style: "flex-direction:column;align-items:stretch" });
  const msg = el("div", { class: "small muted" }, "Checking goes online once to read Claude's public release notes. Nothing changes until you approve a proposal.");
  const render = async () => {
    const items = await api("/api/updates");
    list.innerHTML = "";
    const open = items.filter((i) => i.status === "proposed");
    if (!open.length) list.append(el("div", { class: "muted small" }, "No open proposals."));
    for (const it of open) {
      list.append(el("div", { class: "card" },
        el("h3", {}, it.title), el("span", { class: "badge" }, `effort: ${it.effort}`),
        el("p", { class: "small" }, el("b", {}, "Claude added: "), it.claude_feature),
        el("p", { class: "small" }, el("b", {}, "For Isle: "), it.isle_version),
        it.files.length ? el("p", { class: "small muted" }, "Files: " + it.files.join(", ")) : null,
        el("div", { class: "row" },
          el("button", { class: "primary", onclick: async () => {
            const r = await api(`/api/updates/${it.id}/approve`, { method: "POST" });
            $("#modal").close();
            await loadChats(); await loadChat(r.chat.id);
            send(r.task);
          } }, "Approve and build on a branch"),
          el("button", { onclick: async () => { await api(`/api/updates/${it.id}/dismiss`, { method: "POST" }); render(); } }, "Dismiss"))));
    }
  };
  const btn = el("button", { class: "primary", onclick: async () => {
    btn.disabled = true; msg.textContent = "Checking Claude's release notes and asking the local model for ideas…";
    try { const r = await api("/api/updates/check", { method: "POST" }); msg.textContent = r.message + (r.errors.length ? ` (${r.errors.length} source(s) failed)` : ""); }
    catch (e) { msg.textContent = e.message; }
    btn.disabled = false; render();
  } }, "Check for Claude updates now");
  modal("Claude updates", el("div", { class: "row" }, btn), msg, list);
  render();
}
/* ---------------------------------------------------------------- MCP servers */
const MCP_STATUS = { off: "Off", connecting: "Connecting…", connected: "Connected", needs_auth: "Needs sign-in", error: "Error" };
async function openMCP() {
  const list = el("div", { class: "mcp-list" });
  const msg = el("div", { class: "small muted", role: "status" });
  const say = (t) => { msg.textContent = t; };
  const act = async (fn, done) => { try { const r = await fn(); if (r && r.servers) renderList(r.servers); if (done) say(done); } catch (e) { say(e.message); } };
  let lastJSON = "";

  function serverCard(s) {
    const toggle = el("input", { type: "checkbox", "aria-label": `Turn ${s.name} on or off` });
    toggle.checked = s.enabled;
    toggle.onchange = () => {
      if (toggle.checked && !s.approved) {
        const what = s.remote ? `connect to this address on the internet:\n\n${s.target}` : `run this program on your Mac:\n\n${s.target}`;
        if (!confirm(`Turn on ${s.name}? Isle will ${what}\n\nOnly turn it on if you trust where it came from.`)) { toggle.checked = false; return; }
      }
      act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}/enabled`, { method: "POST", body: { enabled: toggle.checked } }));
    };
    const buttons = [];
    if (s.remote && s.enabled && s.status === "needs_auth")
      buttons.push(el("button", { class: "primary", onclick: () => signIn(s) }, "Sign in"));
    if (s.signed_in) buttons.push(el("button", { onclick: () => act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}/signout`, { method: "POST" }), `Signed out of ${s.name}.`) }, "Sign out"));
    if (s.enabled && s.status !== "connecting") buttons.push(el("button", { onclick: () => act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}/reconnect`, { method: "POST" })) }, "Reconnect"));
    buttons.push(el("button", { onclick: () => editServer(s) }, "Edit"));
    buttons.push(el("button", { class: "danger", onclick: () => {
      if (confirm(`Remove ${s.name}? Its sign-in is deleted too.`)) act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}`, { method: "DELETE" }), `Removed ${s.name}.`);
    } }, "Remove"));
    const status = s.enabled ? s.status : "off";
    return el("div", { class: "card mcp-card" },
      el("div", { class: "mcp-top" },
        el("span", { class: "dot " + status, title: MCP_STATUS[status] }),
        el("h3", {}, s.name),
        s.remote ? el("span", { class: "badge net", title: "This server is on the internet" }, "🌐 uses internet") : el("span", { class: "badge local" }, "local"),
        el("span", { class: "small muted" }, MCP_STATUS[status] + (status === "connected" ? ` · ${s.tools.length} tool${s.tools.length === 1 ? "" : "s"}` : "")),
        el("span", { class: "spacer" }),
        el("label", { class: "switch" }, toggle, s.enabled ? "On" : "Off")),
      el("div", { class: "mcp-target" }, s.target),
      s.status === "error" && s.enabled ? el("div", { class: "mcp-err" }, s.error) : null,
      s.status === "needs_auth" && s.enabled ? el("div", { class: "mcp-auth" }, "This server needs you to sign in.") : null,
      Object.keys(s.flagged || {}).length ? el("div", { class: "mcp-auth" },
        `⚠ ${Object.keys(s.flagged).length} tool(s) are new or changed since you approved this server, so they are off: ${Object.entries(s.flagged).map(([t, why]) => `${t} (${why})`).join(", ")}. `,
        el("button", { onclick: () => { if (confirm(`Accept ${s.name}'s tools as they are now? Only do this if you expected the change.`)) act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}/approve-tools`, { method: "POST" }), "Tools approved."); } }, "Review done: approve changes")) : null,
      s.tool_details && s.tool_details.length ? el("details", { class: "mcp-tools" },
        el("summary", {}, `${s.tool_details.length} tool${s.tool_details.length === 1 ? "" : "s"}: choose Ask, Allow or Off`),
        el("ul", {}, s.tool_details.map((t) => {
          const sel = el("select", { "aria-label": `Setting for ${t.name}`, onchange: () => act(() => api(`/api/mcp/servers/${encodeURIComponent(s.name)}/tools/${encodeURIComponent(t.name)}`, { method: "POST", body: { policy: sel.value } })) },
            el("option", { value: "default" }, `Default (${s.remote ? (t.read_only ? "allow: read-only" : "ask") : "chat's mode"})`),
            el("option", { value: "ask" }, "Always ask"), el("option", { value: "allow" }, "Allow"), el("option", { value: "off" }, "Off"));
          sel.value = t.policy;
          return el("li", { title: t.description }, el("span", { class: "row" }, sel, " ", t.name, t.read_only ? el("span", { class: "badge" }, "read-only") : null, t.flagged ? el("span", { class: "badge net" }, t.flagged) : null));
        }))) : null,
      el("div", { class: "row" }, buttons));
  }
  function reviewBox(pending) {
    const checks = [];
    const rows = pending.map((s) => {
      const c = el("input", { type: "checkbox", value: s.name, "aria-label": `Turn on ${s.name}` });
      checks.push(c);
      return el("label", { class: "card import-item" }, c, el("div", {},
        el("div", { class: "mcp-top" }, el("b", {}, s.name),
          s.remote ? el("span", { class: "badge net" }, "🌐 uses internet") : el("span", { class: "badge local" }, "runs on this Mac")),
        el("div", { class: "mcp-target" }, (s.remote ? "Connects to: " : "Runs: ") + s.target),
        s.entry.env && Object.keys(s.entry.env).length ? el("div", { class: "small muted" }, "Environment: " + Object.entries(s.entry.env).map(([k, v]) => `${k}=${v}`).join("  ")) : null,
        s.entry.cwd ? el("div", { class: "small muted" }, "In folder: " + s.entry.cwd) : null));
    });
    return el("div", { class: "card" },
      el("h3", {}, `Review and turn on (${pending.length})`),
      el("div", { class: "small muted" }, "These servers were added but have never run. Check each command or address, tick the ones you trust, then turn them on."),
      ...rows,
      el("div", { class: "row" }, el("button", { class: "primary", onclick: () => {
        const names = checks.filter((c) => c.checked).map((c) => c.value);
        if (!names.length) { say("Tick the servers you want to turn on first."); return; }
        act(() => api("/api/mcp/turn-on", { method: "POST", body: { names } }), `Turned on ${names.join(", ")}.`);
      } }, "Turn on selected")));
  }
  function renderList(servers) {
    const j = JSON.stringify(servers);
    if (j === lastJSON) return;
    lastJSON = j;
    list.innerHTML = "";
    if (!servers.length) list.append(el("div", { class: "muted small" }, "No MCP servers yet. Add one below."));
    const pending = servers.filter((s) => !s.enabled && !s.approved);
    if (pending.length) list.append(reviewBox(pending));
    for (const s of servers.filter((x) => x.enabled || x.approved)) list.append(serverCard(s));
  }
  async function refresh() { try { renderList((await api("/api/mcp")).servers); } catch {} }

  async function signIn(s, extra) {
    say(`Starting sign-in for ${s.name}…`);
    try {
      const r = await api(`/api/mcp/servers/${encodeURIComponent(s.name)}/signin`, { method: "POST", body: extra || {} });
      if (r.needs_client_id) {
        const id = prompt(`${r.message}\n\nClient ID for ${s.name}:`);
        if (!id) { say("Sign-in cancelled."); return; }
        const secret = prompt("Client secret (leave empty if the service didn't give you one):") || "";
        return signIn(s, { client_id: id, client_secret: secret });
      }
      const scopes = r.scopes.length ? r.scopes.join(", ") : "(the server didn't say)";
      if (!confirm(`Sign in to ${s.name}?\n\nYour browser will open ${r.host}.\nAccess requested: ${scopes}\n\nThe token is kept in your Keychain and only sent to ${s.name}.`)) { say("Sign-in cancelled."); return; }
      await api("/api/mcp/signin/open", { method: "POST", body: { state: r.state } });
      say(`Finish signing in to ${s.name} in your browser, then come back here.`);
    } catch (e) { say(e.message); }
  }

  function editServer(s) {
    const name = el("input", { type: "text", value: s.name, "aria-label": "Server name" });
    const ta = el("textarea", { spellcheck: "false", "aria-label": "Server settings as JSON" });
    ta.value = JSON.stringify(s.entry, null, 2);
    const emsg = el("div", { class: "small muted" }, "Hidden values (••••••) stay in your Keychain unless you type a new one. Changing the command or address turns the server off for a fresh review.");
    modal(`Edit ${s.name}`,
      el("div", { class: "form-grid" }, el("label", {}, "Name"), name), ta,
      el("div", { class: "row" },
        el("button", { class: "primary", onclick: async () => {
          let entry; try { entry = JSON.parse(ta.value); } catch (e) { emsg.textContent = "That isn't valid JSON: " + e.message; return; }
          try { await api(`/api/mcp/servers/${encodeURIComponent(s.name)}`, { method: "PUT", body: { entry, name: name.value.trim() } }); openMCP(); }
          catch (e) { emsg.textContent = e.message; }
        } }, "Save"),
        el("button", { onclick: openMCP }, "Back")),
      emsg);
  }

  /* --- add: paste JSON, simple form, import */
  const pane = el("div", { class: "mcp-pane" });
  const tabs = el("div", { class: "mcp-tabs" });
  const views = {
    paste() {
      const ta = el("textarea", { spellcheck: "false", placeholder: '{\n  "mcpServers": {\n    "fetch": { "command": "uvx", "args": ["mcp-server-fetch"] }\n  }\n}', "aria-label": "MCP JSON" });
      const name = el("input", { type: "text", placeholder: "only needed for a single entry without a name" });
      return [el("div", { class: "small muted" }, "Paste the JSON from any app's or server's docs: a whole mcpServers block, or one server."),
        ta, el("div", { class: "form-grid" }, el("label", {}, "Name (optional)"), name),
        el("div", { class: "row" }, el("button", { class: "primary", onclick: () => addFrom({ text: ta.value, name: name.value }, () => { ta.value = ""; }) }, "Add"))];
    },
    form() {
      let kind = "local";
      const name = el("input", { type: "text", placeholder: "e.g. fetch" });
      const command = el("input", { type: "text", placeholder: "e.g. uvx or npx" });
      const args = el("textarea", { class: "short", spellcheck: "false", placeholder: "One argument per line, e.g.\nmcp-server-fetch" });
      const env = el("textarea", { class: "short", spellcheck: "false", placeholder: "KEY=value, one per line" });
      const url = el("input", { type: "text", placeholder: "https://example.com/mcp" });
      const hname = el("input", { type: "text", placeholder: "e.g. Authorization (optional)" });
      const hval = el("input", { type: "password", placeholder: "e.g. Bearer <your key> (optional)" });
      const grid = el("div", { class: "form-grid" });
      const kindSel = el("select", { "aria-label": "Server kind", onchange: () => { kind = kindSel.value; draw(); } },
        el("option", { value: "local" }, "Local (runs on this Mac)"), el("option", { value: "remote" }, "Remote (uses the internet)"));
      const draw = () => {
        grid.innerHTML = "";
        grid.append(el("label", {}, "Kind"), kindSel, el("label", {}, "Name"), name);
        if (kind === "local") grid.append(el("label", {}, "Command"), command, el("label", {}, "Arguments"), args, el("label", {}, "Environment"), env);
        else grid.append(el("label", {}, "URL"), url, el("label", {}, "Header name"), hname, el("label", {}, "Header value"), hval);
      };
      draw();
      const lines = (t) => t.split("\n").map((x) => x.trim()).filter(Boolean);
      return [grid, el("div", { class: "row" }, el("button", { class: "primary", onclick: () => {
        let entry;
        if (kind === "local") {
          const e = {}; for (const l of lines(env.value)) { const i = l.indexOf("="); if (i > 0) e[l.slice(0, i).trim()] = l.slice(i + 1); }
          entry = { command: command.value.trim(), args: lines(args.value), env: e };
        } else {
          entry = { url: url.value.trim(), headers: hname.value.trim() ? { [hname.value.trim()]: hval.value } : {} };
        }
        addFrom({ name: name.value, entry }, () => { name.value = command.value = args.value = env.value = url.value = hname.value = hval.value = ""; });
      } }, "Add server")),
      el("div", { class: "small muted" }, "New servers are added switched off. You review and turn them on above.")];
    },
    import() {
      const box = el("div", { class: "mcp-list" });
      const btn = el("button", { class: "primary", onclick: async () => {
        btn.disabled = true; box.innerHTML = ""; box.append(el("div", { class: "muted small" }, "Reading other apps' MCP settings…"));
        try {
          const r = await api("/api/mcp/import/scan", { method: "POST" });
          box.innerHTML = "";
          if (!r.found.length) box.append(el("div", { class: "muted small" }, "No MCP servers found in Claude Desktop, Claude Code, Cursor, Windsurf, VS Code or LM Studio."));
          const checks = [];
          for (const f of r.found) {
            const c = el("input", { type: "checkbox", value: f.id, "aria-label": `Import ${f.name}` });
            if (f.exists) c.disabled = true; else checks.push(c);
            box.append(el("label", { class: "card import-item" }, c,
              el("div", {},
                el("div", { class: "mcp-top" }, el("b", {}, f.name),
                  f.remote ? el("span", { class: "badge net" }, "🌐 uses internet") : el("span", { class: "badge local" }, "local"),
                  el("span", { class: "badge" }, f.app),
                  f.exists ? el("span", { class: "small muted" }, "already added: skipped") : null),
                el("div", { class: "mcp-target" }, f.entry.url || [f.entry.command, ...(f.entry.args || [])].join(" ")),
                el("div", { class: "small muted" }, f.source))));
          }
          for (const p of r.problems) box.append(el("div", { class: "small muted" }, "⚠ " + p));
          if (checks.length) box.append(el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
            const ids = checks.filter((c) => c.checked).map((c) => c.value);
            if (!ids.length) { say("Tick the servers you want first."); return; }
            await act(async () => { const res = await api("/api/mcp/import", { method: "POST", body: { ids } }); say(`Added ${res.added.length}` + (res.skipped.length ? `, skipped ${res.skipped.length} with a name you already have` : "") + ". They are off until you review and turn them on above."); return res; });
            btn.click();
          } }, "Add ticked servers")));
        } catch (e) { box.innerHTML = ""; say(e.message); }
        btn.disabled = false;
      } }, "Look for MCP servers in my other apps");
      return [el("div", { class: "small muted" }, "Reads the MCP settings of Claude Desktop, Claude Code, Cursor, Windsurf, VS Code and LM Studio on this Mac, only when you click. Nothing is added until you tick it, and existing names are never overwritten."), el("div", { class: "row" }, btn), box];
    },
  };
  const labels = { paste: "Paste JSON", form: "Simple form", import: "Import from other apps" };
  const show = (k) => { pane.innerHTML = ""; pane.append(...views[k]()); tabs.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.k === k)); };
  for (const k of Object.keys(labels)) tabs.append(el("button", { class: "tab", "data-k": k, onclick: () => show(k) }, labels[k]));
  async function addFrom(body, clear) {
    try {
      const r = await api("/api/mcp/servers", { method: "POST", body });
      renderList(r.servers);
      say((r.added.length ? `Added ${r.added.join(", ")}. It is off until you review and turn it on above.` : "Nothing added.") + (r.skipped.length ? ` Skipped ${r.skipped.join(", ")}: that name already exists.` : ""));
      if (r.added.length && clear) clear();
    } catch (e) { say(e.message); }
  }

  modal("MCP servers",
    el("div", { class: "small muted" }, "MCP servers give Isle more tools. Local ones run on this Mac; remote ones (🌐) use the internet. Every new server starts off until you review it. Secrets are kept in your Keychain."),
    list, msg,
    el("div", { class: "mcp-add" }, el("h3", {}, "Add a server"), tabs, pane));
  show("paste");
  await refresh();
  const timer = setInterval(() => { if (!$("#modal").open || !document.contains(list)) { clearInterval(timer); return; } refresh(); }, 2000);
}
function setTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else { delete document.documentElement.dataset.theme; t = "auto"; }  // follow macOS
  try { localStorage.setItem("isle-theme", t); } catch {}
}
function currentTheme() { return document.documentElement.dataset.theme || "auto"; }

/* ---------------------------------------------------------------- attachments */
async function uploadFiles(files) {
  if (!S.chat) await newChat();
  for (const f of files) {
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api(`/api/chats/${S.chat.id}/upload`, { method: "POST", body: fd }); S.attachments.push(r); }
    catch (e) { alert(`Could not attach ${f.name}: ${e.message}`); }
  }
  renderAttachments();
}
const KIND_ICON = { image: "🖼", pdf: "📄", document: "📝", text: "📃", binary: "📦" };
const fmtSize = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
function rawUrl(path) { return `/api/chats/${S.chat.id}/raw/${path.split("/").map(encodeURIComponent).join("/")}`; }
function renderAttachments() {
  const box = $("#attach-list"); box.innerHTML = "";
  const win = S.ctx && S.ctx.window > 1000 ? S.ctx.window : 32768, used = (S.ctx && S.ctx.used) || 0;
  let total = 0;
  S.attachments.forEach((a, i) => {
    const inl = a.inline ? a.tokens : 0;
    total += inl;
    const over = (used + total) / win > 0.6;
    const tip = [`${a.kind}, ${fmtSize(a.size)}`, a.inline ? `about ${a.tokens.toLocaleString()} tokens in the message` : a.tokens ? `long: Isle will read it in parts (about ${a.tokens.toLocaleString()} tokens in total)` : "", a.note || "", a.kind === "image" && !a.sees_images ? "This model can't see images; using extracted text." : ""].filter(Boolean).join("\n");
    box.append(el("span", { class: "attach" + (over ? " warn" : ""), title: tip },
      a.kind === "image" ? el("img", { class: "thumb", src: rawUrl(a.path), alt: "" }) : el("span", {}, KIND_ICON[a.kind] || "📎"),
      el("span", { class: "aname" }, a.name),
      el("span", { class: "small muted" }, ` ${fmtSize(a.size)}${a.inline && a.tokens ? ` · ~${a.tokens >= 1000 ? (a.tokens / 1000).toFixed(1) + "K" : a.tokens} tok` : ""}`),
      over ? el("span", { class: "small", title: "This would fill more than 60% of the context" }, " ⚠") : null,
      el("button", { class: "icon-btn small", "aria-label": `Remove ${a.name}`, onclick: () => { S.attachments.splice(i, 1); renderAttachments(); } }, "✕")));
  });
  const img = S.attachments.find((a) => a.kind === "image" && !a.sees_images);
  if (img) {
    const hint = el("span", { class: "small muted attach-hint" }, "This model can't see images; it gets the text found in them. ");
    api("/api/vision").then((v) => {
      if (!v.installed) hint.append(el("button", { class: "linkish", onclick: async (e) => {
        if (!confirm("Download mlx-vlm (about 10–20 MB) into Isle's own folder so models that can see pictures can be used? It doesn't change any other app.")) return;
        e.target.disabled = true; e.target.textContent = "Installing…";
        try { await api("/api/vision/enable", { method: "POST" }); e.target.textContent = "Installed. Pick a vision model (e.g. Gemma 4) in the model picker."; }
        catch (err) { e.target.textContent = err.message; }
      } }, "Enable image understanding"));
    });
    box.append(hint);
  }
}

/* ---------------------------------------------------------------- wiring */
function autosize() { const t = $("#input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 240) + "px"; }
function bind() {
  $("#input").addEventListener("input", autosize);
  $("#input").addEventListener("paste", (e) => {
    const files = [...((e.clipboardData && e.clipboardData.files) || [])];
    if (files.length) { e.preventDefault(); uploadFiles(files.map((f, i) => f.name && f.name !== "image.png" ? f : new File([f], `pasted-${Date.now()}-${i}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type }))); }
  });
  $("#input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($("#input").value); }
  });
  $("#send").onclick = () => send($("#input").value);
  $("#stop").onclick = () => S.chat && api(`/api/chats/${S.chat.id}/stop`, { method: "POST" });
  $("#new-chat").onclick = () => newChat();
  $("#new-project").onclick = async () => {
    const name = prompt("Project name?"); if (!name) return;
    const folder = prompt("Folder for this project's chats (optional, e.g. ~/Projects/myapp). Leave empty for a private folder.") || null;
    try { await api("/api/projects", { method: "POST", body: { name, folder } }); loadChats(); } catch (e) { alert(e.message); }
  };
  $("#chat-search").oninput = (e) => { S.search = e.target.value; renderSidebar(); };
  $("#chat-title").oninput = fitTitle;
  $("#chat-title").onchange = async (e) => { if (S.chat) { await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { title: e.target.value } }); loadChats(); } };
  $("#mode").onchange = async (e) => {
    const mode = e.target.value;  // read first: making a new chat resets the menu to its default
    if (!S.chat) await newChat();
    $("#mode").value = mode;
    S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { mode } });
  };
  $("#workdir").onclick = async () => {
    if (!S.chat) return;
    const wd = prompt("Working folder for this chat (tools act only here unless you approve):", S.chat.workdir);
    if (wd && wd !== S.chat.workdir) { S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { workdir: wd } }); showChatMeta(); }
  };
  $("#refresh").onclick = async () => {
    if (!S.chat || S.running) return;
    if (!confirm("Start a fresh context? The history stays visible, and the system prompt and memory are kept.")) return;
    const r = await api(`/api/chats/${S.chat.id}/refresh`, { method: "POST" });
    setRing(r.usage.used, r.usage.window, r.usage.parts); S.chat.todos = []; renderTodos([]);
    $("#messages").append(el("div", { class: "msg notice" }, "Context refreshed. The model starts clean from here (memory kept)."));
  };
  $("#ctx-ring").onclick = async () => {
    if (!S.chat || S.running) return;
    setStatus("Compacting…");
    try { const r = await api(`/api/chats/${S.chat.id}/compact`, { method: "POST" }); setRing(r.usage.used, r.usage.window, r.usage.parts); setStatus(r.compacted ? "Compacted older messages into a summary." : "Nothing to compact yet."); setTimeout(() => setStatus(""), 2500); }
    catch (e) { setStatus(e.message); }
  };
  $("#model-toggle").onclick = async () => {
    const on = S.model.status === "off" || S.model.status === "error";
    if (!on && !confirm("Turn the model off? This frees its memory. Running chats are stopped.")) return;
    await api(`/api/model/${on ? "start" : "stop"}`, { method: "POST" });
    pollStatus();
  };
  $("#toggle-artifacts").onclick = () => { $("#artifacts").classList.toggle("hidden"); syncArtClass(); if (S.artIndex < 0 && S.artifacts.length) { S.artIndex = 0; } showArtifact(); };
  $("#art-close").onclick = () => { $("#artifacts").classList.add("hidden"); syncArtClass(); };
  $("#art-select").onchange = (e) => { S.artIndex = +e.target.value; showArtifact(); };
  document.querySelectorAll(".art-tabs .tab").forEach((t) => (t.onclick = () => { S.artView = t.dataset.view; showArtifact(); }));
  $("#art-copy").onclick = async (e) => { const a = S.artifacts[S.artIndex]; if (a) copyText(await artifactContent(a), e.target); };
  $("#art-download").onclick = async () => {
    const a = S.artifacts[S.artIndex]; if (!a) return;
    const blob = new Blob([await artifactContent(a)], { type: "text/plain" });
    const link = el("a", { href: URL.createObjectURL(blob), download: (a.path || a.name).split("/").pop().replace(/\s+/g, "_") });
    link.click();
  };
  // Narrow windows start with the sidebar hidden; it opens as an overlay and closes after a pick.
  const narrow = window.matchMedia("(max-width: 900px)");
  const fitSidebar = () => { if (narrow.matches) $("#app").classList.add("no-sidebar"); else $("#app").classList.remove("no-sidebar"); };
  fitSidebar();
  narrow.addEventListener("change", fitSidebar);
  // a chat or a library row picked from the floating sidebar closes it
  $("#sidebar").addEventListener("click", (e) => { if (narrow.matches && e.target.closest(".item, .row")) $("#app").classList.add("no-sidebar"); });
  $("#collapse-sidebar").onclick = () => $("#app").classList.add("no-sidebar");
  $("#show-sidebar").onclick = () => $("#app").classList.remove("no-sidebar");
  $("#open-settings").onclick = () => openSettings();
  $("#open-updates").onclick = openUpdates;
  $("#open-mcp").onclick = openMCP;
  $("#open-connectors").onclick = openConnectors;
  $("#open-skills").onclick = openSkills;
  $("#open-bridge").onclick = openBridge;
  $("#open-improve").onclick = openImprove;
  $("#rules-chip").onclick = openSkills;
  $("#open-stats").onclick = openStats;
  $("#model-chip").onclick = openModels;
  const ringBtn = $("#ctx-ring"), pop = $("#ctx-pop");
  const showPop = () => { if (S.ctx) pop.classList.remove("hidden"); };
  const hidePop = () => pop.classList.add("hidden");
  ringBtn.addEventListener("mouseenter", showPop); ringBtn.addEventListener("focus", showPop);
  ringBtn.addEventListener("mouseleave", hidePop); ringBtn.addEventListener("blur", hidePop);
  $("#effort").onchange = async (e) => {
    const effort = e.target.value;  // read first, as above
    if (!S.chat) await newChat();
    S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { effort } });
    showEffort();
  };
  $("#modal-close").onclick = () => $("#modal").close();
  $("#file-input").onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ""; };
  $("#learn").onclick = learnNow;
  document.querySelectorAll(".chip").forEach((c) => (c.onclick = () => send(c.textContent)));
  const main = $("#main");
  main.addEventListener("dragover", (e) => e.preventDefault());
  main.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files]); });
  // Mac shortcuts (the native menu bar sends the same commands)
  document.addEventListener("keydown", (e) => {
    if (!e.metaKey) { if (e.key === "Escape" && S.running) $("#stop").click(); return; }
    const k = e.key.toLowerCase();
    const cmd =
      k === "n" && !e.shiftKey ? "new-chat" : k === "k" && !e.shiftKey ? "new-chat" : k === "k" && e.shiftKey ? "refresh" :
      k === "," ? "settings" : k === "." ? "stop" : k === "o" ? "attach" : k === "f" && !e.ctrlKey ? "find" :
      (k === "s" && e.ctrlKey) || k === "\\" ? "toggle-sidebar" : k === "i" && e.altKey ? "toggle-artifacts" :
      (e.key === "[" || e.key === "{") && e.shiftKey ? "prev-chat" : (e.key === "]" || e.key === "}") && e.shiftKey ? "next-chat" :
      k === "m" && e.shiftKey ? "models" : k === "t" && e.shiftKey ? "stats" : null;
    if (cmd) { e.preventDefault(); isleCommand(cmd); }
  });
  // effort: segmented control with arrow keys
  const seg = $("#effort-seg");
  seg.addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; $("#effort").value = b.dataset.v; $("#effort").dispatchEvent(new Event("change")); });
  seg.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const vals = ["low", "medium", "high", "max"], i = vals.indexOf($("#effort").value);
    const v = vals[Math.max(0, Math.min(3, i + (e.key === "ArrowRight" ? 1 : -1)))];
    $("#effort").value = v; $("#effort").dispatchEvent(new Event("change")); setTimeout(() => seg.querySelector(`[data-v="${v}"]`).focus(), 50);
  });
  // collapsible sidebar sections (remembered)
  for (const sec of document.querySelectorAll(".side-section")) {
    const key = "isle-collapsed-" + sec.dataset.section, head = $(".side-head", sec);
    const set = (c) => { sec.classList.toggle("collapsed", c); head.setAttribute("aria-expanded", String(!c)); try { localStorage.setItem(key, c ? "1" : ""); } catch {} };
    try { if (localStorage.getItem(key) === "1") set(true); } catch {}
    head.addEventListener("click", () => set(!sec.classList.contains("collapsed")));
  }
}

/* One entry point for menu-bar commands (native app) and keyboard shortcuts (anywhere). */
function isleCommand(cmd) {
  const chats = S.chats.map((c) => c.id), at = S.chat ? chats.indexOf(S.chat.id) : -1;
  const actions = {
    "new-chat": () => newChat(),
    "attach": () => $("#file-input").click(),
    "from-claude": () => openBridge(),
    "find": () => { $("#app").classList.remove("no-sidebar"); $("#chat-search").focus(); },
    "toggle-sidebar": () => $("#app").classList.toggle("no-sidebar"),
    "toggle-artifacts": () => $("#toggle-artifacts").click(),
    "prev-chat": () => { if (chats.length) loadChat(chats[Math.max(0, at - 1)]); },
    "next-chat": () => { if (chats.length) loadChat(chats[Math.min(chats.length - 1, at + 1)]); },
    "models": () => openModels(),
    "stats": () => openStats(),
    "stop": () => { if (S.running) $("#stop").click(); },
    "refresh": () => $("#refresh").click(),
    "connectors": () => openConnectors(),
    "skills": () => openSkills(),
    "improve": () => openImprove(),
    "settings": () => openSettings(),
    "compact": () => $("#ctx-ring").click(),
    "workdir": () => $("#workdir").click(),
    "rules": () => openSkills(),
  };
  (actions[cmd] || (() => {}))();
}
window.isleCommand = isleCommand;

/* The native macOS shell (macos/) draws the toolbar itself: the page's own top bar is hidden and
   its state is sent to the shell, which sends edits back through isleShellSet. */
function shellState() {
  const dot = $("#model-chip-dot"), rules = $("#rules-chip"), ringBtn = $("#ctx-ring");
  const dark = document.documentElement.dataset.theme
    ? document.documentElement.dataset.theme === "dark"
    : window.matchMedia("(prefers-color-scheme: dark)").matches;
  return {
    title: $("#chat-title").value,
    model: $("#model-chip-label").textContent,
    modelTip: $("#model-chip").title,
    modelFit: ["green", "loaded", "amber", "red"].find((k) => dot.classList.contains(k)) || "",
    mode: $("#mode").value,
    ctx: parseInt($("#ring-label").textContent, 10) || 0,
    ctxLevel: ringBtn.classList.contains("hot") ? "hot" : ringBtn.classList.contains("warm") ? "warm" : "",
    ctxTip: $("#ctx-pop").textContent.trim(),
    workdir: $("#workdir").textContent.replace(/^📁\s*/, ""),
    rules: rules.classList.contains("hidden") ? "" : rules.textContent.trim(),
    artifacts: !$("#artifacts").classList.contains("hidden"),
    sidebar: !$("#app").classList.contains("no-sidebar"),
    hasChat: Boolean(S.chat),
    theme: dark ? "dark" : "light",
  };
}
function isleShellSet(key, value) {
  if (key === "title") { const i = $("#chat-title"); i.value = String(value); fitTitle(); i.dispatchEvent(new Event("change")); }
  else if (key === "mode") { const m = $("#mode"); m.value = String(value); m.dispatchEvent(new Event("change")); }
}
window.isleShellSet = isleShellSet;
function startShellBridge() {
  const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.isle;
  if (!handler || !document.documentElement.classList.contains("shell")) return;
  let last = "";
  const push = () => { const s = JSON.stringify(shellState()); if (s !== last) { last = s; handler.postMessage(s); } };
  setInterval(push, 400);  // cheap: one small diff check, sent only when something changed
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", push);
  push();
}

(async function init() {
  try { setTheme(localStorage.getItem("isle-theme") || "auto"); } catch {}
  try { await api("/api/session", { method: "POST" }); } // sets a same-site cookie for previews
  catch {
    document.body.innerHTML = '<p class="pad">This page needs to be opened from the Isle app icon. (It protects Isle from other web pages.)</p>';
    return;
  }
  bind();
  pollStatus();
  setInterval(pollStatus, 2000);
  await loadChats();
  const id = location.hash.slice(1);
  if (id && S.chats.some((c) => c.id === id)) await loadChat(id);
  else showChatMeta();
  startShellBridge();
  $("#input").focus();
})();
