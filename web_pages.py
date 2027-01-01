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

DEMO_CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Dellivery interactive demo</title>
  <style>
    :root{color-scheme:light dark;--bg:#10131a;--surface:#191e28;--border:#303849;--text:#edf1f8;--muted:#aab4c5;--accent:#4e91ff}
    *{box-sizing:border-box}
    body{margin:0;background:var(--bg);color:var(--text);font:16px system-ui,sans-serif}
    main{max-width:1100px;margin:0 auto;padding:2rem 1.25rem}
    header{display:flex;justify-content:space-between;align-items:center;gap:1rem;flex-wrap:wrap}
    h1{margin:.25rem 0}.notice{padding:1rem;border:1px solid #816619;border-radius:10px;background:#30280f;color:#ffe7a0;margin:1.25rem 0}
    .layout{display:grid;grid-template-columns:minmax(260px,1fr) minmax(320px,1.5fr);gap:1rem}
    section{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:1rem;min-width:0}
    #conversations{display:grid;gap:.65rem;max-height:70vh;overflow:auto}
    .conversation{width:100%;text-align:left;background:#202838;color:var(--text);border:1px solid #43516a;border-radius:9px;padding:.9rem;cursor:pointer;font:inherit}
    .conversation:hover,.conversation:focus{border-color:var(--accent);outline:2px solid transparent}
    .conversation strong,.conversation span{display:block;overflow-wrap:anywhere}.conversation span{font-size:.9rem;color:var(--muted);margin-top:.35rem}
    .actions{display:flex;gap:.5rem;flex-wrap:wrap;margin:.75rem 0}
    a,button{font:inherit}a.button,button{display:inline-block;background:var(--accent);color:#071525;border:0;border-radius:8px;padding:.65rem .9rem;text-decoration:none;cursor:pointer}
    #messages{display:grid;gap:.5rem;max-height:50vh;overflow:auto}
    .message{white-space:pre-wrap;overflow-wrap:anywhere;padding:.75rem .9rem;border-radius:10px;background:#263142}
    .customer{background:#183c68;justify-self:end}
    form{display:flex;gap:.5rem;margin-top:.75rem}
    input{min-width:0;flex:1;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:.7rem;font:inherit}
    #status{min-height:1.5rem;color:var(--muted)}
    @media(max-width:720px){.layout{grid-template-columns:1fr}#conversations{max-height:42vh}}
  </style>
</head>
<body>
<main>
  <header><h1>Dellivery NDR Rescue demo</h1><a href="/" class="button">Operator sign in</a></header>
  <p>Explore sample delivery conversations in English, Hindi, Hinglish, and Tamil.</p>
  <div class="notice"><strong>Live AI demo:</strong> replies are generated in real time using this session's conversation history. Each visitor gets a private temporary session. Shipment profiles are synthetic and all TMS actions are simulated; no real delivery system or customer is contacted. Customer messages are PII-masked before AI processing, but do not enter real personal or shipment data.</div>
  <div class="layout">
    <section><h2>Sample conversations</h2><div id="conversations" aria-label="Sample conversations"></div></section>
    <section><h2>Conversation preview</h2><div id="detail">Choose a sample to inspect its messages and open its customer chat.</div><p id="status" role="status"></p></section>
  </div>
</main>
<script>
(() => {
  const list = document.getElementById("conversations");
  const detail = document.getElementById("detail");
  const status = document.getElementById("status");
  const el = (tag, text, parent) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  };
  async function request(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Demo is temporarily unavailable.");
    return data;
  }
  async function selectConversation(id) {
    try {
      const data = await request("/api/demo/conversations/" + encodeURIComponent(id));
      detail.replaceChildren();
      el("h3", data.conversation.awb + " · " + data.conversation.brand, detail);
      el("p", "Reason: " + data.conversation.reason_code + " · Language: " + data.conversation.language, detail);
      const actions = el("div", undefined, detail);
      actions.className = "actions";
      const link = el("a", "Open customer chat", actions);
      link.className = "button";
      link.href = "/demo/chat/" + encodeURIComponent(id);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const messages = el("div", undefined, detail);
      messages.id = "preview-messages";
      for (const message of data.messages) {
        const bubble = el("div", message.direction + ": " + message.text, messages);
        bubble.className = "message";
      }
      status.textContent = "";
    } catch (error) { status.textContent = error.message; }
  }
  request("/api/demo/conversations").then(data => {
    for (const item of data.conversations) {
      const button = el("button", undefined, list);
      button.type = "button";
      button.className = "conversation";
      button.dataset.conversationId = item.id;
      el("strong", item.awb + " · " + item.brand, button);
      el("span", item.reason_code + " · " + item.language + " · " + item.status, button);
      button.addEventListener("click", () => selectConversation(item.id));
    }
  }).catch(error => { status.textContent = error.message; });
})();
</script>
</body>
</html>"""

DEMO_CHAT_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Try the customer chat · Dellivery demo</title>
  <style>
    :root{color-scheme:light dark;--bg:#10131a;--surface:#191e28;--border:#303849;--text:#edf1f8;--muted:#aab4c5;--accent:#4e91ff}
    *{box-sizing:border-box}
    body{margin:0;background:var(--bg);color:var(--text);font:16px system-ui,sans-serif}
    main{max-width:720px;margin:0 auto;padding:2rem 1.25rem}
    .notice{padding:.8rem 1rem;border:1px solid #816619;border-radius:10px;background:#30280f;color:#ffe7a0}
    #messages{height:55vh;min-height:300px;overflow:auto;display:flex;flex-direction:column;gap:.6rem;background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:1rem}
    .message{max-width:85%;white-space:pre-wrap;overflow-wrap:anywhere;padding:.75rem 1rem;border-radius:12px;line-height:1.5;background:#263142}
    .agent,.ops{align-self:flex-start}.customer{align-self:flex-end;background:#183c68}
    form{display:flex;gap:.5rem;margin-top:.8rem}
    input{min-width:0;flex:1;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:.75rem;font:inherit}
    button{background:var(--accent);color:#071525;border:0;border-radius:8px;padding:.7rem 1rem;font:inherit;cursor:pointer}
    button:disabled,input:disabled{opacity:.6;cursor:not-allowed}
    #status{min-height:1.5rem;color:var(--muted)}
  </style>
</head>
<body>
<main>
  <h1>Customer chat preview</h1>
  <p class="notice">Live AI responses use this conversation's recent context. Your session is private and temporary. Shipment data and TMS actions are simulated; no real delivery system or customer is contacted. Messages are PII-masked before AI processing, but do not enter real personal or shipment data.</p>
  <div id="messages" role="log" aria-live="polite"></div>
  <p id="status" role="status"></p>
  <form id="reply-form"><input id="reply" aria-label="Your message" maxlength="4000" autocomplete="off" required><button type="submit">Send</button></form>
</main>
<script>
(() => {
  const id = decodeURIComponent(location.pathname.split("/").pop());
  const messages = document.getElementById("messages");
  const status = document.getElementById("status");
  const input = document.getElementById("reply");
  const seen = new Set();
  const pending = [];
  let streamedBubble = null;
  function append(items) {
    for (const item of items) {
      const key = item.created_at + ":" + item.direction + ":" + item.text;
      if (seen.has(key)) continue;
      const bubble = document.createElement("div");
      bubble.className = "message " + item.direction;
      bubble.textContent = item.text;
      messages.appendChild(bubble);
      seen.add(key);
    }
    messages.scrollTop = messages.scrollHeight;
  }
  function addPending(text, direction) {
    const bubble = document.createElement("div");
    bubble.className = "message " + direction;
    bubble.textContent = text;
    messages.appendChild(bubble);
    pending.push(bubble);
    messages.scrollTop = messages.scrollHeight;
    return bubble;
  }
  function removePending(bubble) {
    if (!bubble) return;
    bubble.remove();
    const index = pending.indexOf(bubble);
    if (index !== -1) pending.splice(index, 1);
  }
  function clearPending() {
    for (const bubble of pending) bubble.remove();
    pending.length = 0;
    streamedBubble = null;
  }
  async function load() {
    const response = await fetch("/api/demo/conversations/" + encodeURIComponent(id));
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Demo conversation not found.");
    document.title = "Chat for " + data.conversation.awb + " · Dellivery demo";
    append(data.messages);
  }
  document.getElementById("reply-form").addEventListener("submit", async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    let completedWithoutLiveConfirmation = false;
    let finished = false;
    clearPending();
    input.disabled = true;
    status.textContent = "Generating a live AI reply…";
    addPending(text, "customer");
    try {
      const response = await fetch("/api/demo/conversations/" + encodeURIComponent(id) + "/messages/stream", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({text})
      });
      const handleEvent = async item => {
        if (item.type === "assistant_start") {
          streamedBubble = addPending("", "agent");
        } else if (item.type === "assistant_token" && streamedBubble) {
          streamedBubble.textContent += item.text;
          messages.scrollTop = messages.scrollHeight;
        } else if (item.type === "assistant_end" && streamedBubble) {
          streamedBubble.textContent = item.text;
          streamedBubble = null;
        } else if (item.type === "assistant_failed") {
          removePending(streamedBubble);
          streamedBubble = null;
        } else if (item.type === "complete") {
          clearPending();
          append(item.messages);
          input.value = "";
          status.textContent = "Demo only — no real delivery-system write was made.";
          finished = true;
        } else if (item.type === "error") {
          if (item.action_completed) {
            clearPending();
            input.value = "";
            completedWithoutLiveConfirmation = true;
            await load();
            status.textContent = "The simulated action completed, but a live AI confirmation could not be generated. No real delivery system was changed.";
          } else {
            removePending(streamedBubble);
            streamedBubble = null;
            status.textContent = item.message;
          }
          finished = true;
        }
      };
      if (!response.ok || !response.body) {
        clearPending();
        const data = await response.json();
        throw new Error(data.detail || data.message || "Demo reply could not be sent.");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const {value, done} = await reader.read();
        buffer += decoder.decode(value, {stream:!done});
        let boundary;
        while ((boundary = buffer.indexOf("\\n\\n")) !== -1) {
          const frame = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const dataLine = frame.split("\\n").find(line => line.startsWith("data:"));
          if (dataLine) await handleEvent(JSON.parse(dataLine.slice(5).trim()));
        }
        if (done) break;
      }
      if (!finished) throw new Error("The live reply stream ended before completion.");
    } catch (error) {
      removePending(streamedBubble);
      streamedBubble = null;
      status.textContent = error.message;
    }
    finally {
      if (!completedWithoutLiveConfirmation) {
        input.disabled = false;
        input.focus();
      }
    }
  });
  load().catch(error => { status.textContent = error.message; input.disabled = true; });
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
