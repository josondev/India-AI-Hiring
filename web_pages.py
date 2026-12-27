"""Small dependency-free customer chat and operations console pages."""

CUSTOMER_CHAT_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Delivery support</title>
  <style>
    :root{
      --bg:#f3f5f8;--surface:#ffffff;--border:#d9deea;
      --text:#172033;--muted:#596579;
      --bubble-agent:#edf1f8;--bubble-agent-text:#172033;
      --bubble-customer:#1457c5;--bubble-customer-text:#ffffff;
      --input-bg:#ffffff;--input-border:#aeb8c9;
    }
    @media(prefers-color-scheme:dark){
      :root{
        --bg:#0f1117;--surface:#1c1f26;--border:#2e3340;
        --text:#e8ecf4;--muted:#8c95a8;
        --bubble-agent:#262b35;--bubble-agent-text:#e8ecf4;
        --bubble-customer:#1457c5;--bubble-customer-text:#ffffff;
        --input-bg:#1c1f26;--input-border:#3a4050;
      }
    }
    body{font:16px system-ui,sans-serif;background:var(--bg);margin:0;color:var(--text)}
    main{max-width:680px;margin:2rem auto;padding:1rem}
    #messages{height:60vh;overflow-y:auto;background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:1rem;display:flex;flex-direction:column;gap:.5rem}
    .message{white-space:pre-wrap;overflow-wrap:anywhere;padding:.75rem 1rem;border-radius:12px;max-width:80%;line-height:1.5}
    .agent,.ops{background:var(--bubble-agent);color:var(--bubble-agent-text);align-self:flex-start;border-bottom-left-radius:4px}
    .customer{background:var(--bubble-customer);color:var(--bubble-customer-text);align-self:flex-end;border-bottom-right-radius:4px}
    form{display:flex;gap:.5rem;margin-top:.75rem}
    input{flex:1;padding:.8rem;border:1px solid var(--input-border);border-radius:8px;font:inherit;background:var(--input-bg);color:var(--text)}
    input:focus{outline:2px solid #1457c5;border-color:#1457c5}
    button{padding:.75rem 1rem;border:0;border-radius:8px;background:#1457c5;color:white;font:inherit;cursor:pointer}
    button:disabled{opacity:.6;cursor:not-allowed}
    #status{min-height:1.5rem;color:var(--muted);font-size:.9rem;margin-top:.4rem}
  </style>
</head>
<body>
<main>
  <h1>Delivery support</h1>
  <p>Reply in English, हिंदी, Hinglish, or தமிழ். Type STOP to opt out.</p>
  <div id="messages" role="log" aria-live="polite"></div>
  <p id="status"></p>
  <form id="reply-form">
    <input id="reply" maxlength="4000" autocomplete="off" aria-label="Your message" required>
    <button type="submit">Send</button>
  </form>
</main>
<script>
(() => {
  const token = location.hash.slice(1);
  const messages = document.getElementById("messages");
  const status = document.getElementById("status");
  const input = document.getElementById("reply");
  const seen = new Set();
  const headers = {Authorization: "Bearer " + token, "Content-Type": "application/json"};
  function append(items) {
    let added = false;
    for (const item of items) {
      const key = item.created_at + ":" + item.direction + ":" + item.text;
      if (seen.has(key)) continue;
      const bubble = document.createElement("div");
      bubble.className = "message " + item.direction;
      bubble.textContent = item.text;
      messages.appendChild(bubble);
      seen.add(key);
      added = true;
    }
    if (added) messages.lastElementChild.scrollIntoView({behavior:"smooth", block:"end"});
  }
  async function refresh() {
    if (!token) { status.textContent = "This chat link is incomplete."; return; }
    try {
      const response = await fetch("/api/customer/conversation", {headers});
      if (!response.ok) throw new Error("Chat link expired or unavailable.");
      const data = await response.json();
      append(data.messages);
      if (data.opted_out) {
        input.disabled = true;
        status.textContent = "You have opted out of further messages.";
      }
    } catch (error) { status.textContent = error.message; }
  }
  document.getElementById("reply-form").addEventListener("submit", async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.disabled = true;
    status.textContent = "Sending…";
    try {
      const response = await fetch("/api/customer/messages", {
        method: "POST", headers, body: JSON.stringify({text})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || data.error || "Message could not be sent.");
      append(data.messages);
      await refresh();
      input.value = "";
      status.textContent = "";
    } catch (error) { status.textContent = error.message; }
    finally { input.disabled = false; input.focus(); }
  });
  refresh();
  window.setInterval(refresh, 3000);
})();
</script>
</body>
</html>"""


OPS_CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Dellivery operations</title>
  <style>
    body{font:15px system-ui,sans-serif;color:#172033;margin:0;background:#f4f6fa}
    main{max-width:1200px;margin:auto;padding:1.5rem}
    .metrics,.layout{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.8rem}
    .card,section{background:white;border:1px solid #dbe1ec;border-radius:10px;padding:1rem}
    .layout{grid-template-columns:minmax(260px,1fr) minmax(320px,2fr);margin-top:1rem}
    input,select,button{padding:.55rem;border:1px solid #aeb8c9;border-radius:6px;font:inherit}
    button{cursor:pointer;background:#1457c5;color:white;border:0;margin:.2rem}
    .filters{display:flex;gap:.5rem;flex-wrap:wrap;margin:1rem 0}
    #rows{max-height:70vh;overflow:auto}.row{display:block;width:100%;text-align:left;background:#fff;color:#172033;border:1px solid #dbe1ec;margin:.35rem 0}
    pre{white-space:pre-wrap;overflow-wrap:anywhere}.muted{color:#596579}
    @media(max-width:700px){.layout{grid-template-columns:1fr}}
  </style>
</head>
<body>
<main>
  <h1>Dellivery operations</h1>
  <p class="muted">Customer chat links are manually shared in this pilot; link issuance does not prove a message was delivered.</p>
  <div id="metrics" class="metrics"></div>
  <div class="filters">
    <select id="status"><option value="">All statuses</option><option>active</option><option>action_pending</option><option>resolved</option><option>human_required</option><option>opted_out</option><option>closed</option></select>
    <select id="language"><option value="">All languages</option><option>en</option><option>hi</option><option>hinglish</option><option>ta</option></select>
    <select id="human"><option value="">All cases</option><option value="true">Needs human</option><option value="false">Automated</option></select>
    <input id="search" placeholder="AWB or brand">
    <button id="filter">Filter</button>
  </div>
  <div class="layout">
    <section><h2>Shipments</h2><div id="rows"></div></section>
    <section><h2>Conversation</h2><div id="detail" class="muted">Select a shipment.</div></section>
  </div>
</main>
<script>
(() => {
  const rows = document.getElementById("rows");
  const detail = document.getElementById("detail");
  const metrics = document.getElementById("metrics");
  const el = (tag, text, parent) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  };
  async function request(url, options) {
    const response = await fetch(url, options);
    if (response.status === 401) throw new Error("Operations authentication required. Reload and sign in.");
    if (!response.ok) throw new Error("Operations request failed (" + response.status + ").");
    return response.json();
  }
  async function loadMetrics() {
    const data = await request("/ops/metrics");
    metrics.replaceChildren();
    const entries = [
      ["Total conversations", data.total_conversations],
      ["Chat links issued", data.chat_links_issued],
      ["Customer replies", data.customer_replied],
      ["Resolved (TMS write)", data.resolved],
      ["Median resolve minutes", data.median_minutes_to_tms_write ?? "—"],
      ["Contacted", data.contacted ?? "Not measured"],
      ["Rescued", data.rescued ?? "Not measured"]
    ];
    for (const [label, value] of entries) {
      const card = el("div", undefined, metrics);
      card.className = "card";
      el("strong", String(value), card);
      el("div", label, card);
    }
  }
  async function loadRows() {
    const query = new URLSearchParams();
    for (const name of ["status","language","human","search"]) {
      const value = document.getElementById(name).value;
      if (value) query.set(name === "human" ? "requires_human" : name, value);
    }
    const data = await request("/ops/conversations?" + query);
    rows.replaceChildren();
    for (const item of data.conversations) {
      const button = el("button", undefined, rows);
      button.className = "row";
      button.textContent = item.awb + " · " + item.status + " · " + item.language + (item.requires_human ? " · OPS" : "");
      button.addEventListener("click", () => loadDetail(item.id));
    }
  }
  async function loadDetail(id) {
    const data = await request("/ops/conversations/" + encodeURIComponent(id));
    detail.replaceChildren();
    el("h3", data.conversation.awb + " · " + data.conversation.brand, detail);
    const actions = el("div", undefined, detail);
    const takeover = el("button", "Take over", actions);
    takeover.addEventListener("click", async () => {
      await request("/ops/conversations/" + encodeURIComponent(id) + "/takeover", {method:"POST"});
      await loadDetail(id); await loadRows();
    });
    const link = el("button", "Create customer chat link", actions);
    link.addEventListener("click", async () => {
      const result = await request("/ops/conversations/" + encodeURIComponent(id) + "/customer-link", {method:"POST"});
      const code = el("code", result.url, detail);
      const copy = el("button", "Copy link", detail);
      copy.addEventListener("click", () => navigator.clipboard.writeText(code.textContent));
    });
    el("h3", "Messages", detail);
    for (const message of data.messages) {
      const p = el("p", undefined, detail);
      p.textContent = message.direction + ": " + message.text;
    }
    el("h3", "Timeline", detail);
    const timeline = el("pre", undefined, detail);
    timeline.textContent = data.timeline.map(item => item.event + " · " + JSON.stringify(item.details)).join("\\n");
  }
  document.getElementById("filter").addEventListener("click", () => loadRows().catch(e => alert(e.message)));
  Promise.all([loadMetrics(), loadRows()]).catch(e => alert(e.message));
})();
</script>
</body>
</html>"""
