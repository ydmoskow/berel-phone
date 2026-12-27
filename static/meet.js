// Meeting Berel (Twilio build): the meeting bot's camera page.
// Recall.ai runs this page inside its meeting bot: getUserMedia here is the meeting's audio, and whatever this
// page plays is heard by everyone in the meeting. We place ONE Twilio Voice SDK call to our TwiML App, whose
// Voice URL answers with <Connect><ConversationRelay>. From then on Twilio listens to the room (speech-to-text),
// handles turn-taking and barge-in, and speaks Berel's replies (text-to-speech). The server decides when Berel
// answers (only when someone says "Berel") and sends this page small JSON messages over the same call
// (Voice SDK user-defined messages): state changes and the source card of the passage he fetched from Sefaria.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const T = new URLSearchParams(location.search).get("t") || "";
  const DEBUG = /[?&]debug=1/.test(location.search);
  let device = null, call = null, state = "starting", thinkingSince = 0, speakingUntil = 0, ended = false;
  let maxMinutes = 55, startedAt = 0, lvl = 0;

  const LABELS = {
    starting: ["wait", "Getting ready…"],
    connecting: ["wait", "Connecting…"],
    listening: ["ear", "Listening"],
    thinking: ["book", "Looking it up…"],
    speaking: ["speak", "Speaking"],
    leaving: ["wave", "Leaving the meeting"],
    left: ["wave", "Left the meeting"],
    error: ["warn", "Can't hear the meeting"],
  };
  function setState(s, txt) {
    state = s;
    document.body.dataset.state = s === "left" || s === "leaving" ? "listening" : s;
    const [ico, label] = LABELS[s] || LABELS.listening;
    $("stateIco").setAttribute("href", "#i-" + ico);
    $("stateTxt").textContent = txt || label;
    if (s === "thinking") thinkingSince = Date.now();
  }
  function beat(ev, detail) {
    try {
      navigator.sendBeacon("/api/meet/log?t=" + encodeURIComponent(T),
        new Blob([JSON.stringify({ ev, detail: String(detail || "").slice(0, 300) })], { type: "application/json" }));
    } catch (e) { /* ignore */ }
    if (DEBUG) console.log("[meet]", ev, detail || "");
  }

  // ---------- messages from the server (Voice SDK user-defined messages) ----------
  const NS = "http://www.w3.org/2000/svg";
  const icon = (name) => { const v = document.createElementNS(NS, "svg"); v.setAttribute("aria-hidden", "true");
    const u = document.createElementNS(NS, "use"); u.setAttribute("href", "#i-" + name); v.appendChild(u); return v; };
  function showCard(m) {
    const card = document.createElement("div");
    card.className = "card fresh";
    const ref = document.createElement("div"); ref.className = "ref";
    ref.appendChild(icon("book")); ref.appendChild(document.createTextNode(m.ref || ""));
    card.appendChild(ref);
    if (m.he) { const he = document.createElement("div"); he.className = "he"; he.lang = "he"; he.textContent = m.he; card.appendChild(he); }
    if (m.en) { const en = document.createElement("div"); en.className = "en"; en.textContent = m.en; card.appendChild(en); }
    if (m.lock) { const l = document.createElement("div"); l.className = "lock"; l.appendChild(icon("lock")); l.appendChild(document.createTextNode(m.lock)); card.appendChild(l); }
    const box = $("cards"); box.innerHTML = ""; box.appendChild(card);   // one compact card: newest replaces the last
    $("srcs").hidden = false; document.body.classList.add("has-src");
  }
  function onMessage(msg) {
    let m = msg && msg.content;
    if (typeof m === "string") { try { m = JSON.parse(m); } catch (e) { return; } }
    if (!m || typeof m !== "object") return;
    if (m.t === "state") {
      if (m.asked) { const a = $("asked"); a.hidden = false; a.innerHTML = ""; a.appendChild(icon("ask")); a.appendChild(document.createTextNode(m.asked)); }
      if (m.s === "thinking") setState("thinking");
      else if (m.s === "leaving") setState("leaving");
      else if (m.s === "listening" && state !== "speaking") setState("listening");
    } else if (m.t === "card") {
      showCard(m);
    } else if (m.t === "said") {
      $("said").textContent = m.text || "";
      if (state === "thinking") setState("listening");
    }
  }

  // ---------- his portrait moves with his voice (call 'volume' event: outputVolume = what Twilio plays) ----------
  function onVolume(inV, outV) {
    lvl = lvl * 0.6 + Math.min(1, outV * 3) * 0.4;
    const face = $("face");
    face.style.setProperty("--lv", lvl.toFixed(3));
    face.style.setProperty("--tilt", ((Math.sin(Date.now() / 260) * lvl) * 2).toFixed(2));
    const now = Date.now();
    if (outV > 0.02) {
      speakingUntil = now + 900;
      if (state !== "speaking" && state !== "leaving") setState("speaking");
    } else if (state === "speaking" && now > speakingUntil) {
      setState("listening");
    } else if (state === "thinking" && now - thinkingSince > 45000) {
      setState("listening");
    }
    if (startedAt && now - startedAt > maxMinutes * 60000 && call) { beat("cap", maxMinutes); call.disconnect(); }
  }

  async function getToken() {
    const r = await fetch("/api/meet/token?t=" + encodeURIComponent(T), { cache: "no-store" });
    if (!r.ok) throw new Error("token " + r.status);
    return r.json();
  }

  async function start() {
    if (!window.Twilio || !Twilio.Device) { setState("error", "Voice SDK didn't load"); beat("error", "no sdk"); return; }
    setState("connecting");
    let info;
    try { info = await getToken(); } catch (e) { setState("error", "Not set up yet"); beat("error", e.message); return; }
    maxMinutes = info.max_minutes || 55;
    $("pname").textContent = info.name || "Berel";
    device = new Twilio.Device(info.token, { codecPreferences: ["opus", "pcmu"], closeProtection: false, logLevel: DEBUG ? 1 : 3 });
    // No ring / hang-up tones in the meeting.
    try { device.audio.outgoing(false); device.audio.disconnect(false); device.audio.incoming(false); } catch (e) { /* older SDK */ }
    device.on("error", (err) => { beat("device-error", (err && (err.code + " " + err.message)) || err); });
    device.on("tokenWillExpire", async () => { try { device.updateToken((await getToken()).token); } catch (e) { beat("token-refresh", e.message); } });
    try {
      call = await device.connect({ params: { t: T } });
    } catch (e) { setState("error"); beat("connect-failed", e.message); return; }
    call.on("accept", () => { startedAt = Date.now(); setState("listening"); beat("accept", call.parameters && call.parameters.CallSid); });
    call.on("volume", onVolume);
    call.on("messageReceived", onMessage);
    call.on("warning", (name) => beat("warning", name));
    call.on("error", (err) => { beat("call-error", (err && (err.code + " " + err.message)) || err); });
    call.on("disconnect", () => {
      if (ended) return; ended = true;
      setState("left"); beat("disconnect", "");
      fetch("/api/meet/leave?t=" + encodeURIComponent(T), { method: "POST", keepalive: true }).catch(() => {});
    });
  }

  if (DEBUG) window.__meet = { onMessage, setState, onVolume };
  setState("starting");
  start();
})();
