/* iClaude web UI. Plain JavaScript, no build step, no network beyond this Mac. */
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
const api = async (path, opts = {}) => {
  const r = await fetch(path, {
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {},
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
  attachments: [], artifacts: [], artIndex: -1, artView: "code", search: "",
  model: { status: "off" },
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
  const card = el("details", { class: "tool", "data-id": call.id });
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
  const st = $(".tstate", card);
  st.className = "tstate " + (res.is_error ? "err" : "ok");
  st.textContent = res.is_error ? "error" : (res.elapsed ? `done · ${res.elapsed}s` : "done");
  const body = $(".tbody", card);
  if (res.diff) { body.append(el("div", { class: "tlabel" }, "Changes"), renderDiff(res.diff)); }
  body.append(el("div", { class: "tlabel" }, "Output"), el("pre", {}, res.output || res.content || ""));
  if (res.is_error) card.open = false;
}

/* ---------------------------------------------------------------- render chat */
function renderAll() {
  const box = $("#messages");
  box.innerHTML = "";
  $("#empty").classList.toggle("hidden", S.messages.length > 0);
  const cards = {};
  let current = null;
  for (const m of S.messages) {
    if (m.internal) continue;
    if (m.role === "user") { current = null; box.append(el("div", { class: "msg user" }, m.content)); continue; }
    if (m.role === "assistant") {
      if (m.notice) { box.append(el("div", { class: "msg notice" }, m.content)); current = null; continue; }
      if (!current) { current = el("div", { class: "msg assistant" }); box.append(current); }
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
async function send(text) {
  if (!S.chat) await newChat();
  if (S.running) return;
  text = text.trim();
  if (!text) return;
  const attachments = S.attachments.map((a) => a.path);
  S.attachments = []; renderAttachments();
  $("#input").value = ""; autosize();
  S.messages.push({ role: "user", content: text + (attachments.length ? `\n\n📎 ${attachments.join(", ")}` : "") });
  renderAll();
  setRunning(true);

  let live = el("div", { class: "msg assistant" });
  $("#messages").append(live);
  let textNode = null, textBuf = "", thinkNode = null, thinkBuf = "";
  const cards = {};
  const newSegment = () => { textNode = null; textBuf = ""; thinkNode = null; thinkBuf = ""; };

  try {
    const resp = await fetch(`/api/chats/${S.chat.id}/send`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, attachments }),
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
  setRunning(false);
  await loadChat(S.chat.id, false);
  loadChats();

  function handle(ev) {
    switch (ev.type) {
      case "thinking":
        if (!thinkNode) { thinkNode = thinkingBlock("", true); live.append(thinkNode); }
        thinkBuf += ev.delta; $(".think-body", thinkNode).textContent = thinkBuf; break;
      case "text":
        if (thinkNode) thinkNode.open = false;
        if (!textNode) { textNode = el("div", { class: "cursor" }); live.append(textNode); }
        textBuf += ev.delta;
        textNode.replaceChildren(renderMarkdown(textBuf)); textNode.className = "cursor"; break;
      case "assistant_done":
        if (textNode) textNode.className = ""; newSegment(); break;
      case "tool_call": {
        const card = toolCard(ev); cards[ev.id] = card; live.append(card); setStatus(`Running ${ev.name}…`); break;
      }
      case "tool_result": {
        const card = cards[ev.id];
        if (card) fillToolResult(card, ev);
        if (ev.data && ev.data.todos) { S.chat.todos = ev.data.todos; renderTodos(ev.data.todos); }
        setStatus(""); break;
      }
      case "subagent": {
        const card = cards[ev.parent];
        if (!card) break;
        const sub = $(".sub-events", card); sub.classList.remove("hidden");
        const e = ev.event;
        if (e.type === "tool_call") sub.append(el("div", { class: "small muted" }, `→ ${e.name} ${toolSubtitle(e.name, e.args)}`));
        if (e.type === "tool_result") sub.append(el("div", { class: "small " + (e.is_error ? "err" : "muted") }, `  ${e.is_error ? "✗" : "✓"} ${e.name}`));
        break;
      }
      case "permission_request": live.append(permissionCard(ev)); setStatus("Waiting for your approval…"); break;
      case "usage": setRing(ev.used, ev.window); break;
      case "status": setStatus(ev.text); break;
      case "compacted": live.append(el("div", { class: "msg notice" }, "Older messages were compacted into a summary to free up context.")); break;
      case "error": live.append(el("div", { class: "msg error" }, ev.text)); break;
      case "stopped": live.append(el("div", { class: "msg notice" }, "Stopped.")); break;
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
function setRing(used, windowSize) {
  if (!windowSize) return;
  const pct = Math.min(1, used / windowSize);
  const fill = $("#ring-fill");
  fill.style.strokeDashoffset = String(94.25 * (1 - pct));
  fill.style.stroke = pct > 0.85 ? "var(--bad)" : pct > 0.65 ? "var(--warn)" : "var(--accent)";
  $("#ring-label").textContent = Math.round(pct * 100) + "%";
  $("#ctx-ring").title = `Context: about ${used.toLocaleString()} of ${windowSize.toLocaleString()} tokens. Click to compact now.`;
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
  for (const [pid, list] of byProject) {
    if (pid) cl.append(el("div", { class: "group-label" }, (S.projects.find((p) => p.id === pid) || {}).name || "Project"));
    for (const c of list) {
      cl.append(el("div", { class: "item" + (S.chat && c.id === S.chat.id ? " active" : ""), onclick: () => loadChat(c.id) },
        c.running ? el("span", { class: "dot", title: "running" }) : null,
        el("span", { class: "label" }, c.title),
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
async function newChat(projectId) {
  const chat = await api("/api/chats", { method: "POST", body: { project_id: projectId || null } });
  S.chat = chat; S.messages = [];
  history.replaceState(null, "", `#${chat.id}`);
  showChatMeta(); renderAll(); loadChats();
  $("#input").focus();
  return chat;
}
async function loadChat(id, rerender = true) {
  const data = await api(`/api/chats/${id}`);
  S.chat = data; S.messages = data.messages;
  history.replaceState(null, "", `#${id}`);
  showChatMeta();
  if (rerender || !S.running) renderAll();
  if (data.usage) setRing(data.usage.used, data.usage.window);
  renderSidebar();
}
function showChatMeta() {
  const c = S.chat;
  $("#chat-title").value = c ? c.title : "New chat";
  $("#workdir").textContent = c ? "📁 " + c.workdir : "";
  $("#mode").value = c ? c.mode : "ask";
  if (!c) setRing(0, 1);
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
  const r = await fetch(`/api/chats/${S.chat.id}/file?path=${encodeURIComponent(a.path)}`);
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
  } catch { document.body.className = "model-error"; }
}

/* ---------------------------------------------------------------- modals */
function modal(title, ...content) {
  $("#modal-title").textContent = title;
  const body = $("#modal-body");
  body.innerHTML = "";
  body.append(...content);
  $("#modal").showModal();
}
async function openSettings() {
  const settings = await api("/api/settings");
  const status = await api("/api/status");
  const mem = await api("/api/memory");
  const projectId = S.chat && S.chat.project_id;
  const pmem = projectId ? await api(`/api/memory?project_id=${projectId}`) : null;
  const cfg = el("textarea", { spellcheck: "false" }); cfg.value = JSON.stringify(settings, null, 2);
  const g = el("textarea", { spellcheck: "false", placeholder: "Facts iClaude should always know about you." }); g.value = mem.text;
  const p = pmem ? el("textarea", { spellcheck: "false" }) : null; if (p) p.value = pmem.text;
  const msg = el("div", { class: "small muted" });
  const theme = document.documentElement.dataset.theme;
  modal("Settings & memory",
    el("div", { class: "row" },
      el("button", { onclick: () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark") }, "Toggle light/dark"),
      el("span", { class: "small muted" }, `Theme: ${theme}. Data folder: ${status.data_dir}`)),
    el("h3", {}, "Global memory"), g,
    p ? el("h3", {}, "Project memory") : null, p,
    el("button", { class: "primary", onclick: async () => {
      await api("/api/memory", { method: "PUT", body: { text: g.value } });
      if (p) await api(`/api/memory?project_id=${projectId}`, { method: "PUT", body: { text: p.value } });
      msg.textContent = "Memory saved.";
    } }, "Save memory"),
    el("h3", {}, "Skills"),
    el("div", { class: "small" }, status.skills.length ? status.skills.map((s) => `• ${s.name}: ${s.description}`).join("\n") : "No skills yet. Add .md files to the skills folder in your data folder."),
    el("h3", {}, "MCP servers"),
    el("div", { class: "small" }, status.mcp.length ? status.mcp.map((m) => `• ${m.name}: ${m.error ? "error: " + m.error : m.tools.join(", ")}`).join("\n") : "None configured. Add them under mcp_servers below."),
    el("h3", {}, "Configuration (model, permissions, MCP, update sources)"), cfg,
    el("button", { class: "primary", onclick: async () => {
      try { await api("/api/settings", { method: "PUT", body: JSON.parse(cfg.value) }); msg.textContent = "Settings saved."; pollStatus(); }
      catch (e) { msg.textContent = "Could not save: " + e.message; }
    } }, "Save settings"),
    el("button", { class: "danger", onclick: () => { if (confirm("Quit iClaude and stop the model?")) api("/api/quit", { method: "POST" }).then(() => { document.body.innerHTML = '<p class="pad">iClaude has quit. You can close this tab.</p>'; }); } }, "Quit iClaude"),
    msg);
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
        el("p", { class: "small" }, el("b", {}, "For iClaude: "), it.iclaude_version),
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
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("iclaude-theme", t); } catch {}
}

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
function renderAttachments() {
  const box = $("#attach-list"); box.innerHTML = "";
  S.attachments.forEach((a, i) => box.append(el("span", { class: "attach" }, "📎 " + a.name, " ",
    el("button", { class: "icon-btn small", onclick: () => { S.attachments.splice(i, 1); renderAttachments(); } }, "✕"))));
}

/* ---------------------------------------------------------------- wiring */
function autosize() { const t = $("#input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 240) + "px"; }
function bind() {
  $("#input").addEventListener("input", autosize);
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
  $("#chat-title").onchange = async (e) => { if (S.chat) { await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { title: e.target.value } }); loadChats(); } };
  $("#mode").onchange = async (e) => { if (!S.chat) await newChat(); S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { mode: e.target.value } }); };
  $("#workdir").onclick = async () => {
    if (!S.chat) return;
    const wd = prompt("Working folder for this chat (tools act only here unless you approve):", S.chat.workdir);
    if (wd && wd !== S.chat.workdir) { S.chat = await api(`/api/chats/${S.chat.id}`, { method: "PATCH", body: { workdir: wd } }); showChatMeta(); }
  };
  $("#refresh").onclick = async () => {
    if (!S.chat || S.running) return;
    if (!confirm("Start a fresh context? The history stays visible, and the system prompt and memory are kept.")) return;
    const r = await api(`/api/chats/${S.chat.id}/refresh`, { method: "POST" });
    setRing(r.usage.used, r.usage.window); S.chat.todos = []; renderTodos([]);
    $("#messages").append(el("div", { class: "msg notice" }, "Context refreshed. The model starts clean from here (memory kept)."));
  };
  $("#ctx-ring").onclick = async () => {
    if (!S.chat || S.running) return;
    setStatus("Compacting…");
    try { const r = await api(`/api/chats/${S.chat.id}/compact`, { method: "POST" }); setRing(r.usage.used, r.usage.window); setStatus(r.compacted ? "Compacted older messages into a summary." : "Nothing to compact yet."); setTimeout(() => setStatus(""), 2500); }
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
  $("#collapse-sidebar").onclick = () => $("#app").classList.add("no-sidebar");
  $("#show-sidebar").onclick = () => $("#app").classList.remove("no-sidebar");
  $("#open-settings").onclick = openSettings;
  $("#open-updates").onclick = openUpdates;
  $("#modal-close").onclick = () => $("#modal").close();
  $("#file-input").onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ""; };
  document.querySelectorAll(".chip").forEach((c) => (c.onclick = () => send(c.textContent)));
  const main = $("#main");
  main.addEventListener("dragover", (e) => e.preventDefault());
  main.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files]); });
  document.addEventListener("keydown", (e) => {
    if (e.metaKey && e.key === "k") { e.preventDefault(); newChat(); }
    if (e.metaKey && e.key === "\\") { e.preventDefault(); $("#app").classList.toggle("no-sidebar"); }
    if (e.metaKey && e.key === ".") { e.preventDefault(); $("#toggle-artifacts").click(); }
    if (e.key === "Escape" && S.running) $("#stop").click();
  });
}

(async function init() {
  try { const t = localStorage.getItem("iclaude-theme"); if (t) setTheme(t); } catch {}
  bind();
  pollStatus();
  setInterval(pollStatus, 2000);
  await loadChats();
  const id = location.hash.slice(1);
  if (id && S.chats.some((c) => c.id === id)) await loadChat(id);
  else showChatMeta();
  $("#input").focus();
})();
