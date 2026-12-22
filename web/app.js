/* Lab Booking System – single-page front end (no framework, no build step). */

// ---------- Helpers ----------
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => Number(n || 0).toLocaleString();
const hm = (s) => (s ? s.slice(11, 16) : "");
const dayLabel = (d) => new Date(d + "T00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
const store = {
  get: (k, d = null) => { try { return localStorage.getItem("labbook." + k) ?? d; } catch { return d; } },
  set: (k, v) => { try { localStorage.setItem("labbook." + k, v); } catch { /* ignore */ } },
};

class ApiError extends Error {
  constructor(message, { offline = false, status = 0 } = {}) { super(message); this.offline = offline; this.status = status; }
}

// Our own question box. The browser's prompt() and confirm() don't exist in some in-app browsers.
// Resolves to the typed text (or true when there is no input), or null if cancelled.
function ask({ title, text = "", error = "", password = false, ok = "Continue", danger = false }) {
  return new Promise((resolve) => {
    const back = document.activeElement, box = document.createElement("div");
    box.className = "ask";
    box.innerHTML = `<form class="notice-card" role="dialog" aria-modal="true" aria-labelledby="ask-title">
      <h2 id="ask-title">${esc(title)}</h2><p>${esc(text)}</p>
      ${password ? `<label class="field">Lab assistant password<input type="password" autocomplete="current-password" required></label>` : ""}
      ${error ? `<p class="err-text" role="alert">${esc(error)}</p>` : ""}
      <div class="row ask-actions"><button type="button" data-no>Cancel</button><button class="${danger ? "danger" : "primary"}">${esc(ok)}</button></div></form>`;
    const done = (v) => { box.remove(); back?.focus?.(); resolve(v); };
    box.onclick = (e) => { if (e.target === box || e.target.closest("[data-no]")) done(null); };
    box.onkeydown = (e) => { if (e.key === "Escape") done(null); };
    $("form", box).onsubmit = (e) => { e.preventDefault(); done(password ? $("input", box).value.trim() || null : true); };
    document.body.appendChild(box);
    (password ? $("input", box) : $("[data-no]", box)).focus();
  });
}
let asking = null;  // one password box at a time, shared by every request waiting for it
function askPassword(wrong) {
  asking ||= ask({ title: "Lab assistants only", text: "Enter the password once to use the clock, simulation and QR codes on this browser.",
    error: wrong ? "That password didn't work. Try again." : "", password: true, ok: "Unlock" }).finally(() => { asking = null; });
  return asking;
}

// fetch wrapper: timeout, readable messages, offline detection, admin token.
// quiet: for background loads, which must not pop up a password box by themselves
async function api(path, body, { timeout = 20000, quiet = false } = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = store.get("adminToken");
  if (token) headers["X-Admin-Token"] = token;
  const opts = body === undefined ? { headers } : { method: "POST", headers, body: JSON.stringify(body) };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  let r;
  try {
    r = await fetch(path, { ...opts, signal: ctrl.signal });
  } catch (e) {
    setOffline(true);
    throw new ApiError(e.name === "AbortError" ? "The server took too long to answer. Try again." : "Can't reach the server. Check your connection and try again.", { offline: true });
  } finally { clearTimeout(timer); }
  setOffline(false);
  const j = await r.json().catch(() => ({}));
  if (r.status === 401) {
    const newer = store.get("adminToken");
    if (newer && newer !== token) return api(path, body, { timeout, quiet });  // unlocked while this request was waiting
    if (token) store.set("adminToken", "");  // rejected, so don't keep sending it
    const t = quiet ? null : await askPassword(!!token);
    if (t) { store.set("adminToken", t); return api(path, body, { timeout }); }
    throw new ApiError("Locked: enter the lab assistant password to use this.", { status: 401 });
  }
  if (!r.ok) throw new ApiError(j.error || `Something went wrong (${r.status}). Try again.`, { status: r.status });
  return j;
}

function setOffline(off) {
  let bar = $("#offline");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "offline";
    bar.setAttribute("role", "alert");
    bar.innerHTML = `<span class="dot"></span><b>Connection lost.</b> Retrying automatically… <button class="small" id="offline-retry">Retry now</button>`;
    document.body.appendChild(bar);
    $("#offline-retry").onclick = () => route();
  }
  bar.classList.toggle("show", off);
}

// Reusable error / empty state
function errorState({ title = "Something went wrong", text = "", art = "machine-late", retry = true } = {}) {
  return `<div class="card state-card fx-pop" role="alert">
    <img src="/illustrations/${art}.svg" alt="" class="${art.startsWith("machine-") ? "icon" : ""}">
    <div><h3>${esc(title)}</h3><p class="muted">${esc(text)}</p>
    ${retry ? `<button class="primary" data-retry>Try again</button>` : ""}<a class="btn" href="#/home" style="margin-left:6px">Go home</a></div></div>`;
}

// ---------- Motion ----------
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const revealObserver = "IntersectionObserver" in window ? new IntersectionObserver((entries) => {
  entries.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); revealObserver.unobserve(e.target); } });
}, { threshold: 0.12, rootMargin: "0px 0px -40px 0px" }) : null;

// Fade/slide elements in as they scroll into view, staggered within each group
function reveal(root, selector = ".section-head, .svc, .tl-step, .split > *, .banner, .booker, .card, .mine-card, .tile") {
  if (reduceMotion || !revealObserver) return;
  const groups = new Map();
  root.querySelectorAll(selector).forEach((el) => {
    if (el.classList.contains("reveal")) return;
    const key = el.parentElement;
    const i = groups.get(key) || 0;
    groups.set(key, i + 1);
    el.style.setProperty("--d", `${Math.min(i, 8) * 70}ms`);
    el.classList.add("reveal");
    revealObserver.observe(el);
  });
}

// Count a number up from its previous value
function countTo(el, to) {
  const from = Number(el.dataset.v ?? 0);
  el.dataset.v = to;
  if (reduceMotion || from === to) { el.textContent = fmt(to); return; }
  const t0 = performance.now(), dur = 700;
  const step = (t) => {
    const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
    el.textContent = fmt(Math.round(from + (to - from) * e));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "show" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = ""), 3500);
}

const PHASE = {
  upcoming: ["Upcoming", "chip"],
  grace: ["Check-in window", "chip warn"],
  running: ["In progress", "chip info"],
  finished: ["Finished", "chip"],
};
const phaseChip = (p) => `<span class="${PHASE[p][1]}">${PHASE[p][0]}</span>`;

// ---------- Global state & clock ----------
let STATE = null;
let viewTimers = [];
const every = (fn, ms) => viewTimers.push(setInterval(() => Promise.resolve().then(fn).catch((e) => console.warn("refresh failed:", e.message)), ms));

async function refreshState() {
  try {
    STATE = await api("/api/state");
  } catch (e) {
    $("#clock-sub").textContent = "Server unreachable";
    return;
  }
  const now = STATE.now;
  $("#clock-time").textContent = hm(now);
  const cs = STATE.current_slot;
  let sub = dayLabel(now.slice(0, 10));
  const otherDay = cs && cs.start_at.slice(0, 10) !== now.slice(0, 10) ? dayLabel(cs.start_at.slice(0, 10)) + " " : "";
  if (cs) sub += cs.phase === "upcoming" ? ` · next slot ${otherDay}${hm(cs.start_at)}` : ` · slot ${hm(cs.start_at)} ${PHASE[cs.phase][0].toLowerCase()}`;
  $("#clock-sub").textContent = sub;
  showCampusTime();
  $("#clock").title = STATE.offset_minutes
    ? `Demo clock: shifted ${STATE.offset_minutes > 0 ? "+" : ""}${fmt(STATE.offset_minutes)} min from real time (lab assistants can change it on the dashboard)`
    : "Campus clock (real time)";
  $("#clock").classList.toggle("shifted", !!STATE.offset_minutes);
}

// The time inside the dashboard's clock card, so clock buttons visibly do something
function showCampusTime() {
  const box = $("#campus-now");
  if (!box || !STATE) return;
  const text = `<b>${hm(STATE.now)}</b> <span>${dayLabel(STATE.now.slice(0, 10))}</span>
    <span class="chip ${STATE.offset_minutes ? "warn" : "good"}">${STATE.offset_minutes ? "Demo time" : "Real time"}</span>`;
  if (box.innerHTML !== text) box.innerHTML = text;
}

// ---------- Router ----------
const routes = { home: viewHome, student: viewStudent, lab: viewLab, forecast: viewForecast, sim: viewSim, about: viewAbout };
let onLabChange = null;  // set by the dashboard: called when another tab checks someone in
async function route() {
  onLabChange = null;
  viewTimers.forEach(clearInterval);
  viewTimers = [];
  const name = (location.hash.replace("#/", "") || "home").split("?")[0];
  const view = routes[name] ? name : null;
  document.querySelectorAll("#nav a").forEach((a) => {
    const on = a.dataset.route === view || (a.dataset.also || "").split(" ").includes(view);
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  // Fresh container so event listeners from the previous page don't pile up
  const old = $("#view"), fresh = old.cloneNode(false);
  old.replaceWith(fresh);
  fresh.classList.add("page-enter");
  fresh.addEventListener("click", (e) => { if (e.target.closest("[data-retry]")) route(); });
  if (!view) {
    fresh.innerHTML = errorState({ title: "Page not found", text: `There's no page called "${name}". It may have moved.`, art: "05-waitlist", retry: false });
    return;
  }
  if (!STATE) await refreshState();
  if (!STATE) {
    fresh.innerHTML = errorState({ title: "Can't reach the booking server", text: "The site is up but the server isn't answering. It will retry by itself, or press Try again.", art: "machine-released" });
    return;
  }
  try {
    await routes[view](fresh);
    reveal(fresh);
  } catch (e) {
    console.error(e);
    fresh.innerHTML = errorState({ title: e.offline ? "You're offline" : "This page couldn't load", text: e.message, art: e.offline ? "machine-released" : "machine-late" });
  }
}
window.addEventListener("hashchange", route);
// Coming back to the tab refreshes the home page (other pages keep their own state and timers)
document.addEventListener("visibilitychange", () => { if (!document.hidden && $(".hero")) route(); });
setInterval(async () => {
  const wasDown = !STATE || $("#offline")?.classList.contains("show");
  await refreshState();
  if (wasDown && STATE && $(".state-card")) route();  // came back online: reload the page that failed
}, 5000);
route();

function defaultDay() {
  // Day of the running or next slot (after 17:00 that's tomorrow)
  if (STATE.current_slot) return STATE.current_slot.start_at.slice(0, 10);
  const today = STATE.now.slice(0, 10);
  return STATE.days.find((d) => d >= today) || STATE.days[STATE.days.length - 1];
}

function weekOf(day) {
  const d = new Date(day + "T00:00");
  const mon = new Date(d);
  mon.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  const end = new Date(mon);
  end.setDate(mon.getDate() + 7);
  return STATE.days.filter((x) => { const t = new Date(x + "T00:00"); return t >= mon && t < end; });
}

// =====================================================================
// Shared bits for the new design
// =====================================================================
const ILL = (name) => `/illustrations/${name}.svg`;
const MACHINE_ICON = { free: "machine-free", booked: "machine-booked", overdue: "machine-late", in_use: "machine-in-use", released: "machine-released", reassigned: "machine-reassigned" };
const clockIcon = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>`;
const addDays = (d, n) => { const x = new Date(d + "T00:00"); x.setDate(x.getDate() + n); return x.toLocaleDateString("sv-SE"); };
const longDay = (d) => new Date(d + "T00:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
const initials = (n) => n.split(" ").map((x) => x[0]).join("").slice(0, 2);
const minutesUntil = (s) => (new Date(s.replace(" ", "T")) - new Date(STATE.now.replace(" ", "T"))) / 60000;

// Tabs shared by the two lab-assistant pages
const staffTabs = (active) => `<div class="staff-tabs" role="tablist" aria-label="Lab assistant tools">
  <a href="#/lab" role="tab" aria-selected="${active === "lab"}" class="${active === "lab" ? "on" : ""}">Live dashboard</a>
  <a href="#/forecast" role="tab" aria-selected="${active === "forecast"}" class="${active === "forecast" ? "on" : ""}">Forecast &amp; predictions</a>
  <a href="#/sim" role="tab" aria-selected="${active === "sim"}" class="${active === "sim" ? "on" : ""}">4-week simulation</a></div>`;

function banner(tint, eyebrow, title, text, art) {
  return `<div class="banner ${tint}"><div><span class="eyebrow">${eyebrow}</span><h1>${title}</h1><p>${text}</p></div>
    <img src="${ILL(art)}" alt=""></div>`;
}

// Pop-up card used for "you got a machine" and confirmations
function showNotice({ art, title, text, actions = "" }) {
  let box = $("#notice");
  if (!box) { box = document.createElement("div"); box.id = "notice"; document.body.appendChild(box); }
  box.innerHTML = `<div class="notice-card" role="dialog" aria-modal="true" aria-labelledby="notice-title">
      <button class="notice-x" data-close aria-label="Close">×</button>
      <img src="${ILL(art)}" alt="" class="${art.startsWith("machine-") ? "icon" : ""}">
      <h2 id="notice-title">${title}</h2><p>${text}</p>
      <div class="row" style="justify-content:center">${actions}<button class="primary" data-close>Got it</button></div>
    </div>`;
  box.className = "show";
  box.onclick = (e) => {
    const sc = e.target.closest("[data-scan-machine]");
    if (sc) { box.className = ""; openScanner({ studentId: sc.dataset.student, machine: sc.dataset.scanMachine }); return; }
    if (e.target === box || e.target.closest("[data-close]")) box.className = "";
  };
  $(".notice-card button.primary", box).focus();
}

// Tell a student when the waitlist hands them a machine (checked on every refresh)
function checkPromotions(info) {
  const key = "seenPromotions." + info.student.id;
  const seen = new Set((store.get(key, "") || "").split(",").filter(Boolean));
  const fresh = info.bookings.filter((b) => b.promoted && b.status === "BOOKED" && !seen.has(String(b.id)));
  if (!fresh.length) return;
  fresh.forEach((b) => seen.add(String(b.id)));
  store.set(key, [...seen].join(","));
  const b = fresh[0];
  showNotice({
    art: "A07-seat-reallocated",
    title: `A machine opened up for you`,
    text: `Someone didn't check in, so <b>${esc(b.machine_id)}</b> on ${dayLabel(b.start_at.slice(0, 10))} at ${hm(b.start_at)} is now yours. Scan its QR code by <b>${hm(b.check_in_deadline)}</b> or it goes to the next student.`,
    actions: `<button data-scan-machine="${esc(b.machine_id)}" data-student="${esc(info.student.id)}">Scan QR code</button>`,
  });
}

// =====================================================================
// Home
// =====================================================================
async function viewHome(el) {
  const cs = STATE.current_slot;
  const otherDay = cs && cs.start_at.slice(0, 10) !== STATE.now.slice(0, 10) ? dayLabel(cs.start_at.slice(0, 10)) + " " : "";
  const live = !cs ? "No slots scheduled" : cs.phase === "upcoming" ? `Next slot ${otherDay}${hm(cs.start_at)}` : `Live now · slot ${hm(cs.start_at)}–${hm(cs.end_at)}`;
  const g = STATE.grace_minutes;
  const svc = (n, title, art, tint, text) => `<article class="svc">
      <h3><small>0${n}</small>${title}</h3>
      <div class="svc-art ${tint}"><img src="${ILL(art)}" alt=""></div>
      <p>${text}</p></article>`;
  const step = (cls, icon, time, title, text) => `<div class="tl-step ${cls}">
      <div class="tl-dot"><img src="${ILL(icon)}" alt="" width="30"></div>
      <div class="tl-time">${time}</div><b>${title}</b><p>${text}</p></div>`;

  el.innerHTML = `
    <section class="hero">
      <div>
        <span class="live-chip" id="live-chip"><i></i>${esc(live)}</span>
        <h1>Every lab machine,<br><em>actually used.</em></h1>
        <p>Book a machine in seconds and scan its QR code when you arrive. If a booked student hasn't checked in ${g} minutes after the start and someone is waiting, the machine goes straight to them.</p>
        <div class="hero-actions"><a class="btn-teal" href="#/student">Book a machine</a><a class="btn-ghost" href="#/lab">I'm a lab assistant</a></div>
      </div>
      <div class="hero-art"><img src="/img/lab-scene.webp" alt="Students working in a lab next to a booking calendar"></div>
      <div class="hero-float" id="hero-float" aria-live="polite"></div>
      <div class="hero-notch"><a role="button" tabindex="0" id="scroll-down" aria-label="Scroll to features">↓</a></div>
    </section>

    <section class="section roles" id="roles" aria-label="Choose your role">
      <div class="section-head"><span class="eyebrow">Two ways to use LabSlot</span><h2>Who are<b>you today?</b></h2></div>
      <div class="role-cards">
        <a class="role-card tint-teal" href="#/student">
          <img src="${ILL("A01-student-at-lab")}" alt="">
          <div><span class="role-pill student">Student</span>
            <h3>I want a machine</h3>
            <ul class="clean"><li>Book a slot and get a specific machine</li><li>Join the waitlist when a slot is full</li><li>Scan the machine's QR code to check in</li><li>See and cancel your bookings</li></ul>
            <span class="role-go">Book a machine →</span></div>
        </a>
        <a class="role-card tint-violet" href="#/lab">
          <img src="${ILL("A02-isometric-lab")}" alt="">
          <div><span class="role-pill staff">Lab assistant</span>
            <h3>I run the labs</h3>
            <ul class="clean"><li>Watch every machine live: free, booked, late, in use</li><li>See the waitlist and who got reassigned</li><li>Release no-shows, move the demo clock, seed or reset data</li><li>Run the 4-week old-vs-new simulation</li></ul>
            <span class="role-go">Open the lab dashboard →</span>
            ${STATE.admin_required ? `<small class="muted">Changing data needs the lab admin password.</small>` : ""}</div>
        </a>
      </div>
    </section>

    <section class="section" id="offer">
      <div class="section-head"><span class="eyebrow">What LabSlot does</span>
        <h2>Booking that frees up<b>machines nobody is using</b></h2></div>
      <div class="stagger">
        ${svc(1, "Book in seconds", "02-select-slot", "tint-teal", "Pick a day and an hour. You get a specific machine, in your favourite lab if one is free.")}
        ${svc(2, "Scan to check in", "A03-scan-hand-and-phone", "tint-violet", `Every machine has its own QR code. Scan it from 10 minutes before your slot to ${g} minutes after.`)}
        ${svc(3, "No-shows don't block you", "A07-seat-reallocated", "tint-orange", "Unclaimed machines go to the next student on the waitlist, who gets a fresh check-in window.")}
        ${svc(4, "A fair waitlist", "A06-waitlist-journey", "tint-navy", "Slot full? Join the queue. Students who often skip their bookings move further down it.")}
      </div>
    </section>

    <section class="section">
      <div class="section-head"><span class="eyebrow">Inside one slot</span><h2>What happens to<b>your machine, minute by minute</b></h2></div>
      <div class="timeline">
        ${step("t1", "machine-booked", "Any time before", "You book", "The machine is held for you.")}
        ${step("t2", "machine-free", "−10 min", "Check-in opens", "Scan the QR code on the machine.")}
        ${step("t3", "machine-in-use", "Slot starts", "You're in", "Checked-in machines are yours for the hour.")}
        ${step("t4", "machine-late", `+${g} min`, "Grace ends", "Nobody waiting? You can still check in late.")}
        ${step("t5", "machine-reassigned", `After +${g} min`, "Handed on", "If someone is waiting, they get the machine.")}
      </div>
    </section>

    <section class="section split">
      <div class="panel-art tint-violet"><img src="${ILL("07-lab-dashboard")}" alt=""></div>
      <div class="card" id="today-card"><span class="spinner"></span></div>
    </section>`;

  $("#scroll-down").onclick = () => $("#roles").scrollIntoView({ behavior: "smooth" });
  $("#scroll-down").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#roles").scrollIntoView({ behavior: "smooth" }); } };

  async function refreshHome() {
    await refreshState();
    const s = STATE.current_slot;
    const hf = $("#hero-float");
    if (!hf) return;  // left the page
    if (s) {
      const od = s.start_at.slice(0, 10) !== STATE.now.slice(0, 10) ? dayLabel(s.start_at.slice(0, 10)) + " " : "";
      $("#live-chip").lastChild.textContent = s.phase === "upcoming" ? `Next slot ${od}${hm(s.start_at)}` : `Live now · slot ${hm(s.start_at)}–${hm(s.end_at)}`;
    }
    if (!s) { hf.innerHTML = `<div><b>–</b><span>no slot</span></div>`; return; }
    // Before a slot starts nobody can be checked in, so show bookings instead
    const started = s.phase !== "upcoming";
    const sameDay = s.start_at.slice(0, 10) === STATE.now.slice(0, 10);
    const when = `${started ? "Now" : "Next slot"} · ${sameDay ? "" : dayLabel(s.start_at.slice(0, 10)) + " "}${hm(s.start_at)}–${hm(s.end_at)}`;
    const keys = started ? [["free", "free"], ["checked_in", "checked in"], ["waiting", "on waitlist"]]
                         : [["booked", "booked"], ["free", "free"], ["waiting", "on waitlist"]];
    const sig = s.id + started;
    if (hf.dataset.sig !== sig) {
      hf.dataset.sig = sig;
      hf.innerHTML = `<div class="hf-when"><i></i>${esc(when)}</div>` + keys.map(([k, l]) => `<div><b data-k="${k}">0</b><span>${l}</span></div>`).join("");
    }
    hf.querySelectorAll("[data-k]").forEach((b) => countTo(b, s[b.dataset.k] || 0));
    const d = await api("/api/slot?id=" + s.id);
    const ds = d.day_stats;
    const tile = (l, v, sub = "") => `<div class="tile"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${sub}</div></div>`;
    $("#today-card").innerHTML = `
      <span class="eyebrow">Today on campus</span>
      <h2 style="font-size:26px;margin:8px 0 4px">${dayLabel(s.start_at.slice(0, 10))}</h2>
      <p class="muted" style="margin-top:0">${ds.slots_started ? `${ds.slots_started} slot${ds.slots_started > 1 ? "s" : ""} so far.` : "No slot has started yet today."}
        Numbers update as students check in.</p>
      <div class="tiles" style="margin:14px 0 18px">
        ${tile("Sessions", fmt(ds.checked_in))}
        ${tile("Reallocated", fmt(ds.reallocated), "from waitlist")}
        ${tile("No-shows", fmt(ds.no_show))}
        ${tile("Utilization", ds.utilization + "%")}
      </div>
      <div class="row"><a class="cta" href="#/lab">Lab dashboard (lab assistants)</a><a class="btn" href="#/sim" style="text-decoration:none">Compare with the old system</a></div>`;
  }
  await refreshHome();
  every(refreshHome, 5000);
}


// =====================================================================
// QR scanner (camera, with photo upload as fallback). Validation happens on the server.
// =====================================================================
const CHECKIN_ART = {
  CHECKED_IN: "A04-digital-lab-pass", ALREADY_CHECKED_IN: "A04-digital-lab-pass", INVALID_QR: "A08-invalid-qr",
  WRONG_MACHINE: "A03-scan-hand-and-phone", RELEASED: "A07-seat-reallocated", TOO_EARLY: "A05-grace-period-timer",
  DEADLINE_PASSED: "A05-grace-period-timer", SLOT_ENDED: "A05-grace-period-timer", WAITLISTED: "A06-waitlist-journey",
  CANCELLED: "A12-no-bookings-yet", NO_BOOKING: "A12-no-bookings-yet",
};
const CHECKIN_TITLE = {
  CHECKED_IN: "You're checked in", ALREADY_CHECKED_IN: "Already checked in", INVALID_QR: "That isn't a valid machine QR code",
  WRONG_MACHINE: "Wrong machine", RELEASED: "Your machine was given away", TOO_EARLY: "Check-in isn't open yet",
  DEADLINE_PASSED: "Check-in has closed", SLOT_ENDED: "This slot is over", WAITLISTED: "You're still on the waitlist",
  CANCELLED: "Booking cancelled", NO_BOOKING: "No booking for this slot", UNKNOWN_STUDENT: "Unknown student",
};
const labChannel = "BroadcastChannel" in window ? new BroadcastChannel("labslot") : null;
if (labChannel) labChannel.onmessage = () => onLabChange?.();

// Download a machine's QR code (the endpoint needs the admin password, so fetch it rather than link to it)
async function downloadQR(machine, fmt) {
  const headers = {};
  const token = store.get("adminToken");
  if (token) headers["X-Admin-Token"] = token;
  try {
    let r = await fetch(`/api/qr?machine=${encodeURIComponent(machine)}&format=${fmt}&download=1`, { headers });
    if (r.status === 401) { await api(`/api/qr?machine=${encodeURIComponent(machine)}&format=json`); return downloadQR(machine, fmt); } // asks for the password
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Download failed");
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: `labslot-${machine}.${fmt}` });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    toast(`Downloaded labslot-${machine}.${fmt}`);
  } catch (err) { toast(err.message, true); }
}

function openScanner({ studentId, machine, onDone }) {
  let stream = null, timer = null, busy = false, closed = false;
  const box = document.createElement("div");
  box.id = "scanner";
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  box.setAttribute("aria-labelledby", "scan-title");
  box.innerHTML = `<div class="scan-card">
      <button class="notice-x" data-x aria-label="Close scanner">×</button>
      <div id="scan-body"></div>
    </div>`;
  document.body.appendChild(box);
  requestAnimationFrame(() => box.classList.add("show"));
  const body = $("#scan-body", box);

  const stop = () => { clearTimeout(timer); timer = null; if (stream) stream.getTracks().forEach((t) => t.stop()); stream = null; };
  const close = () => { closed = true; stop(); box.classList.remove("show"); setTimeout(() => box.remove(), 200); document.removeEventListener("keydown", onKey); onDone?.(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("keydown", onKey);
  box.addEventListener("click", (e) => {
    if (e.target === box || e.target.closest("[data-x]")) close();
    if (e.target.closest("[data-again]")) startCamera();
    if (e.target.closest("[data-upload]")) $("#scan-file", box).click();
  });

  const uploadInput = `<input type="file" id="scan-file" accept="image/*" hidden>`;
  const target = machine ? `<b>${esc(machine)}</b>` : "your machine";

  async function startCamera() {
    if (closed) return;
    stop();
    body.innerHTML = `<h2 id="scan-title">Scan the QR code on ${target}</h2>
      <p class="muted">Hold the sticker inside the frame. It scans automatically.</p>
      <div class="scan-view"><video id="scan-video" playsinline muted></video><div class="scan-frame"><i></i><i></i><i></i><i></i></div>
        <div class="scan-line"></div></div>
      <div class="scan-status" id="scan-status" aria-live="polite">Starting camera…</div>
      <div class="row center"><button data-upload>Upload a photo instead</button></div>${uploadInput}`;
    bindUpload();
    if (!navigator.mediaDevices?.getUserMedia) return noCamera("This browser can't use the camera here" + (window.isSecureContext ? "." : " (the page needs HTTPS)."));
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } }, audio: false });
    } catch (err) {
      return noCamera(err.name === "NotAllowedError" ? "Camera access was blocked." : err.name === "NotFoundError" ? "No camera was found on this device." : "The camera couldn't start.");
    }
    if (closed) return stop();
    const video = $("#scan-video", box);
    video.srcObject = stream;
    await video.play().catch(() => {});
    $("#scan-status", box).textContent = "Looking for a QR code…";
    const tick = async () => {
      if (!stream || busy) return;
      try {
        const frame = LabQR.frameData(video, 720);
        const text = frame && (await LabQR.decodeAsync(video, frame, 1000));
        if (text) return submit(text);
      } catch (e) { console.warn(e); }
      timer = setTimeout(tick, 180);
    };
    tick();
  }

  function noCamera(why) {
    stop();
    body.innerHTML = `<img class="scan-art" src="${ILL("A11-upload-image")}" alt="">
      <h2 id="scan-title">${esc(why)}</h2>
      <p class="muted">Take a photo of the QR code on ${target} and upload it instead. You can also open your phone's camera app and point it at the sticker.</p>
      <div class="row center"><button class="primary" data-upload>Upload QR photo</button><button data-again>Try the camera again</button></div>${uploadInput}`;
    bindUpload();
  }

  function bindUpload() {
    $("#scan-file", box).onchange = async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      stop();
      body.innerHTML = `<div class="scan-wait"><span class="spinner"></span><p>Reading the QR code in your photo…</p></div>`;
      let text = null;
      try { text = await LabQR.decodeFile(file); } catch { text = null; }
      if (!text) {
        return showResult({ ok: false, code: "UNREADABLE", reason: "We couldn't find a QR code in that photo. Get closer so the sticker fills most of the picture, keep it sharp and well lit, and try again." }, "A08-invalid-qr", "No QR code found");
      }
      submit(text);
    };
  }

  async function submit(text) {
    busy = true;
    stop();
    if (navigator.userActivation?.hasBeenActive) navigator.vibrate?.(60);
    body.innerHTML = `<div class="scan-wait"><span class="spinner"></span><p>Checking your booking…</p></div>`;
    let r;
    try { r = await api("/api/checkin", { student_id: studentId, qr: text }); }
    catch (err) { r = { ok: false, code: "OFFLINE", reason: err.message }; }
    busy = false;
    if (r.ok) labChannel?.postMessage({ type: "checkin", machine: r.booking?.machine_id });
    showResult(r);
  }

  function showResult(r, artOverride, titleOverride) {
    const ok = r.ok;
    const art = artOverride || CHECKIN_ART[r.code] || (ok ? "A04-digital-lab-pass" : "machine-late");
    const title = titleOverride || CHECKIN_TITLE[r.code] || (ok ? "You're checked in" : "Check-in failed");
    const b = r.booking;
    const pass = ok && b ? `<dl class="summary-list pass">
        <dt>Machine</dt><dd>${esc(b.machine_id)}</dd><dt>Slot</dt><dd>${hm(b.start_at || "")}${b.end_at ? "–" + hm(b.end_at) : ""}</dd>
        <dt>Checked in</dt><dd>${hm(b.checked_in_at)}${r.late ? " · late" : ""}</dd></dl>` : "";
    const retry = !ok && !["RELEASED", "CANCELLED", "SLOT_ENDED", "WAITLISTED", "NO_BOOKING"].includes(r.code);
    body.innerHTML = `<div class="scan-result ${ok ? "good" : "bad"} fx-pop" role="${ok ? "status" : "alert"}">
        <img class="scan-art" src="${ILL(art)}" alt="">
        <h2 id="scan-title">${esc(title)}</h2>
        <p>${esc((r.reason || "").replace(new RegExp("^" + title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "[.:]\\s*", "i"), ""))}</p>${pass}
        <div class="row center">${retry ? `<button class="primary" data-again>Scan again</button><button data-upload>Upload a photo</button>` : ""}
          <button class="${retry ? "" : "primary"}" data-x>${ok ? "Done" : "Close"}</button></div>${uploadInput}</div>`;
    if (retry) bindUpload();
  }

  startCamera();
}

// =====================================================================
// Student booking (stepper)
// =====================================================================
async function viewStudent(el) {
  const S = { step: 1, studentId: store.get("student"), day: defaultDay(), slotId: null, lab: store.get("lab", ""), result: null, info: null, slots: [], labs: null };
  const STEPS = ["Student", "Day & time", "Lab", "Confirm"];

  el.innerHTML = `
    <div class="booker">
      <aside class="booker-side">
        <span class="role-pill student">For students</span>
        <h2>Book a machine</h2>
        <ol class="steps" id="steps"></ol>
        <img class="side-art" id="side-art" alt="">
        <div class="help">Need help? Read the <a href="#/about">booking rules</a>.</div>
      </aside>
      <section class="booker-main" id="bmain"></section>
    </div>
    <section class="section" id="mine-section" style="margin-top:44px">
      <div class="row" style="margin-bottom:14px"><h2 style="margin:0">My bookings</h2><span class="spacer"></span><span id="who-mini" class="small muted"></span></div>
      <div id="mine"></div>
    </section>`;

  async function loadStudent() {
    if (!S.studentId) { S.info = null; return; }
    try { S.info = await api("/api/student?id=" + encodeURIComponent(S.studentId)); checkPromotions(S.info); }
    catch { S.info = null; S.studentId = null; store.set("student", ""); }
    if (S.info?.waitlist.length) {
      S.chance = Object.fromEntries(await Promise.all(S.info.waitlist.map(async (w) =>
        [w.slot_id, await api(`/api/ml/waitlist?student_id=${encodeURIComponent(S.studentId)}&slot_id=${w.slot_id}`).catch(() => null)])));
    }
  }
  async function loadSlots() {
    S.slots = (await api(`/api/slots?date=${S.day}` + (S.studentId ? `&student_id=${encodeURIComponent(S.studentId)}` : ""))).slots;
  }
  const slot = () => S.slots.find((s) => s.id === S.slotId);

  function renderSide() {
    $("#steps").innerHTML = STEPS.map((t, i) => {
      const n = i + 1, cls = n < S.step ? "done" : n === S.step ? "current" : "";
      return `<li class="${cls}" ${n < S.step ? `data-act="goto" data-step="${n}" tabindex="0" role="button"` : ""}><span class="num">${n < S.step ? "✓" : n}</span>${t}</li>`;
    }).join("");
    const art = { 1: "A01-student-at-lab", 2: "02-select-slot", 3: "A02-isometric-lab", 4: "A04-digital-lab-pass" }[S.step];
    $("#side-art").src = ILL(art);
  }

  async function render() {
    renderSide();
    const m = $("#bmain");
    if (S.step === 1) { m.innerHTML = step1(); bindSearch(); }
    if (S.step === 2) { await Promise.all([loadSlots(), loadAdvice()]); m.innerHTML = step2(); }
    if (S.step === 3) { S.labs = (await api("/api/slot?id=" + S.slotId)).labs; m.innerHTML = step3(); }
    if (S.step === 4) m.innerHTML = step4();
    renderMine();
  }

  // ---- Step 1: who
  const whoCard = (s) => `<div class="who-card"><div class="avatar">${esc(initials(s.name))}</div>
    <div><b>Hi, ${esc(s.name.split(" ")[0])}</b><div class="small muted">${esc(s.id)} · ${s.no_show_count} past no-show${s.no_show_count === 1 ? "" : "s"}${s.no_show_count ? " (moves you back in waitlists)" : ""}</div></div>
    <span class="spacer"></span><button class="small" data-act="switch">Not you?</button></div>`;
  function step1() {
    const s = S.info?.student;
    return `<div class="panel">
      <div class="panel-head"><h2>Who's booking?</h2></div>
      ${s ? whoCard(s) : `<div class="row"><div class="suggest" style="flex:1;min-width:240px">
          <input id="who" placeholder="Search your name or student ID, e.g. S0042" style="width:100%" autocomplete="off" aria-label="Search students">
          <div class="suggest-list" id="who-list" hidden></div></div>
          <button data-act="random">Pick a random student</button></div>
        <p class="muted small" style="margin:14px 0 0">This demo has no passwords: you can act as any of the 2,000 students.</p>`}
    </div>
    <div class="booker-actions"><button class="primary lg" data-act="next" ${s ? "" : "disabled"}>Next</button></div>`;
  }
  function bindSearch() {
    const who = $("#who"), list = $("#who-list");
    if (!who) return;
    who.focus();
    who.addEventListener("input", async () => {
      const q = who.value.trim();
      if (!q) { list.hidden = true; return; }
      try {
        const { students } = await api("/api/students?q=" + encodeURIComponent(q));
        list.innerHTML = students.map((s) => `<div data-act="choose" data-id="${esc(s.id)}">${esc(s.id)} · ${esc(s.name)}</div>`).join("") || `<div class="muted">No student matches "${esc(q)}"</div>`;
      } catch (e) { list.innerHTML = `<div class="err-text">${esc(e.message)}</div>`; }
      list.hidden = false;
    });
  }
  async function selectStudent(id) {
    S.studentId = id;
    store.set("student", id);
    await loadStudent();
    await render();
  }

  // ---- Step 2: day & time
  // Suggestions and busy levels are extras: if they fail, booking still works
  async function loadAdvice() {
    const [rec, out] = await Promise.all([
      api("/api/ml/recommend?student_id=" + S.studentId).catch(() => null),
      api("/api/ml/outlook?date=" + S.day).catch(() => null)]);
    S.rec = rec;
    S.outlook = Object.fromEntries((out?.slots || []).map((o) => [o.slot_id, o]));
  }
  function suggestions() {
    const list = S.rec?.recommendations || [];
    if (!list.length) return "";
    return `<div class="rec"><div class="rec-head"><b>${S.rec.personal ? "Suggested for you" : "Good slots to start with"}</b>
        <span class="small muted">${S.rec.personal ? "From past visits by you and students like you (demo data)" : "You have no visits yet, so these are popular slots"}</span></div>
      <div class="rec-list">${list.map((r) => `<button class="rec-card ${r.slot_id === S.slotId ? "on" : ""}" data-act="rec" data-slot="${r.slot_id}" data-day="${r.start_at.slice(0, 10)}" data-lab="${r.labs[0]?.id || ""}" aria-pressed="${r.slot_id === S.slotId}">
        ${r.tag ? `<span class="chip ${{ "Best match": "good", "With classmates": "info", "Quiet pick": "warn" }[r.tag] || ""}">${esc(r.tag)}</span>` : ""}
        <span class="rec-when">${dayLabel(r.start_at.slice(0, 10))} · ${hm(r.start_at)}</span>
        <span class="small">${esc(r.labs[0]?.name || "Any lab")} · ${r.free} free</span>
        ${r.why.map((w, i) => `<span class="small ${i ? "muted" : "rec-why"}">${esc(w)}</span>`).join("")}</button>`).join("")}</div></div>`;
  }
  function busyNote(sl) {
    const o = S.outlook?.[sl?.id];
    if (!o || sl.free <= 0 || !["busy", "full"].includes(o.level)) return "";
    return `<div class="callout warn" style="margin-top:12px"><b>${o.level === "full" ? "This slot is expected to fill up." : "This slot is expected to be busy."}</b>
      About ${o.expected} requests for ${sl.total} machines. Book now rather than later.</div>`;
  }
  function slotChip(sl) {
    const b = sl.my_booking, active = b && (b.status === "BOOKED" || b.status === "CHECKED_IN");
    const open = sl.phase === "upcoming" || sl.phase === "grace";
    let cls = "slot", small, dis = false;
    if (active) { cls += " mine"; small = b.status === "CHECKED_IN" ? "Checked in" : "Booked · " + b.machine_id; }
    else if (sl.my_waitlist_position) { cls += " mine"; small = "Waitlist #" + sl.my_waitlist_position; }
    else if (!open) { dis = true; small = sl.phase === "finished" ? "Finished" : "Started"; }
    else if (sl.free > 0) {
      const lv = S.outlook?.[sl.id]?.level;
      small = `${sl.free} free`;
      if (lv === "full" || lv === "busy") { cls += " hot"; small += lv === "full" ? " · fills up" : " · busy"; }
    }
    else { cls += " full"; small = `Full · ${sl.waiting} waiting`; }
    if (sl.id === S.slotId) cls += " on";
    return `<button class="${cls}" data-act="pick" data-slot="${sl.id}" ${dis ? "disabled" : ""} aria-pressed="${sl.id === S.slotId}">${hm(sl.start_at)}<small>${esc(small)}</small></button>`;
  }
  function step2() {
    const week = weekOf(S.day), di = STATE.days.indexOf(S.day);
    const today = STATE.now.slice(0, 10), tomorrow = addDays(today, 1);
    const month = new Date(S.day + "T00:00").toLocaleDateString(undefined, { month: "long", year: "numeric" });
    const days = week.map((d) => {
      const lbl = d === today ? "Today" : d === tomorrow ? "Tomorrow" : new Date(d + "T00:00").toLocaleDateString(undefined, { weekday: "short" });
      return `<button class="day ${d === S.day ? "on" : ""}" data-act="day" data-day="${d}">${lbl}<b>${+d.slice(8)}</b></button>`;
    }).join("");
    const sel = slot();
    const openCount = S.slots.filter((s) => (s.phase === "upcoming" || s.phase === "grace")).length;
    return `<div class="panel">
        <div class="panel-head"><h2>Select day and time</h2>
          <div class="month"><button data-act="prev-week" ${di < 5 ? "disabled" : ""} aria-label="Previous week">‹</button>${month}<button data-act="next-week" ${di + 5 >= STATE.days.length ? "disabled" : ""} aria-label="Next week">›</button></div></div>
        ${suggestions()}
        <div class="days">${days}</div>
        <div class="slots">${S.slots.map(slotChip).join("") || `<div class="muted">No slots on this day.</div>`}</div>
        <div class="small muted" style="margin-top:12px">${openCount} of ${S.slots.length} slots still open for booking</div>
        ${busyNote(sel)}
      </div>
      <div class="selected-bar"><div class="small">Currently selected:</div>
        <b>${clockIcon} ${sel ? `${longDay(S.day)}, ${hm(sel.start_at)} – ${hm(sel.end_at)}` : "Nothing yet. Pick a time above."}</b></div>
      <div class="booker-actions"><button class="lg" data-act="back">Back</button><button class="primary lg" data-act="next" ${sel ? "" : "disabled"}>Next</button></div>`;
  }

  // ---- Step 3: lab
  function step3() {
    const sl = slot();
    const labs = S.labs.map((l) => ({ id: l.id, name: l.name, free: l.machines.filter((m) => m.state === "free").length, total: l.machines.length }));
    const totalFree = labs.reduce((a, l) => a + l.free, 0), total = labs.reduce((a, l) => a + l.total, 0);
    const suggested = S.rec?.personal ? S.rec.labs.find((id) => labs.find((l) => l.id === id && l.free > 0)) : null;
    if (S.lab && totalFree > 0 && !labs.find((l) => l.id === S.lab && l.free > 0)) S.lab = "";  // preferred lab is full
    const card = (id, name, free, tot) => `<button class="lab-card ${S.lab === id ? "on" : ""}" data-act="lab" data-lab="${id}" aria-pressed="${S.lab === id}" ${id && free === 0 && totalFree > 0 ? "disabled" : ""}>
      <b>${esc(name)}${id && id === suggested ? ` <span class="chip good">Suggested</span>` : ""}</b><span class="small muted">${free} of ${tot} free</span><span class="meter"><span style="width:${tot ? (100 * free) / tot : 0}%"></span></span></button>`;
    return `<div class="panel">
        <div class="panel-head"><h2>Choose a lab</h2><span class="chip info">${longDay(S.day)} · ${hm(sl.start_at)}–${hm(sl.end_at)}</span></div>
        ${totalFree === 0
          ? `<div class="callout warn" style="margin-bottom:14px">This slot is full. You'll join the waitlist and get the first machine that frees up, in any lab.</div>`
          : `<p class="muted small" style="margin:-6px 0 14px">You'll get a machine in this lab if one is free, otherwise the first free machine anywhere.</p>`}
        <div class="lab-cards">${card("", "Any lab", totalFree, total)}${labs.map((l) => card(l.id, l.name, l.free, l.total)).join("")}</div>
      </div>
      <div class="booker-actions"><button class="lg" data-act="back">Back</button><button class="primary lg" data-act="next">Next</button></div>`;
  }

  // ---- Step 4: confirm / result
  function step4() {
    if (S.result) return resultView();
    const sl = slot(), s = S.info.student;
    if (!sl) return errorState({ title: "That slot is no longer available", text: "It may have started while you were booking. Pick another time.", retry: false }).replace('href="#/home"', 'href="#/student"').replace("Go home", "Pick another slot");
    const full = sl.free <= 0;
    const labName = S.lab ? STATE.labs.find((l) => l.id === S.lab)?.name : "Any lab";
    return `<div class="panel">
        <div class="panel-head"><h2>Confirm your booking</h2></div>
        <dl class="summary-list">
          <dt>Student</dt><dd>${esc(s.name)} · ${esc(s.id)}</dd>
          <dt>Day</dt><dd>${longDay(S.day)}</dd>
          <dt>Time</dt><dd>${hm(sl.start_at)} – ${hm(sl.end_at)}</dd>
          <dt>Lab</dt><dd>${esc(labName)}</dd>
          <dt>Check in</dt><dd>Scan the machine's QR code between ${hm(addMin(sl.start_at, -10))} and ${hm(addMin(sl.start_at, STATE.grace_minutes))}</dd>
        </dl>
        ${S.error ? `<div class="callout bad fx-shake" role="alert" style="margin-top:16px"><b>Couldn't book:</b> ${esc(S.error)}</div>` : ""}
        ${full ? `<div class="callout warn" style="margin-top:16px">No machine is free right now, so this adds you to the waitlist. ${sl.waiting} student${sl.waiting === 1 ? " is" : "s are"} already waiting.</div>` : ""}
      </div>
      <div class="booker-actions"><button class="lg" data-act="back">Back</button><button class="primary lg" data-act="confirm">${full ? "Join waitlist" : "Confirm booking"}</button></div>`;
  }
  function resultView() {
    const r = S.result;
    const ok = r.ok;
    const art = ok ? "A04-digital-lab-pass" : "A06-waitlist-journey";
    const title = ok ? `Machine ${r.booking.machine_id} is yours` : `You're #${r.position} on the waitlist`;
    const text = ok
      ? `Scan its QR code by <b>${hm(r.booking.check_in_deadline)}</b> on ${longDay(S.day)}. If you're late and someone is waiting, it goes to them.`
      : `If a booked student doesn't check in within ${STATE.grace_minutes} minutes, the top of the list gets their machine. We'll tell you here when it happens.`;
    const scan = ok ? `<div class="scan-cta"><img src="${ILL("A03-scan-hand-and-phone")}" alt=""><div><b>At the lab?</b><p class="muted small">Check-in opens at ${hm(addMin(r.booking.start_at || slot()?.start_at, -10))}. Scan the sticker on ${esc(r.booking.machine_id)} with your camera.</p>
        <button class="primary" data-act="scan" data-machine="${esc(r.booking.machine_id)}">Scan QR code</button></div></div>` : "";
    return `<div class="panel success"><img src="${ILL(art)}" alt=""><div class="big">${esc(title)}</div><p class="muted">${text}</p>${scan}</div>
      <div class="booker-actions"><button class="lg" data-act="again">Book another slot</button><button class="primary lg" data-act="go-mine">See my bookings</button></div>`;
  }

  // ---- My bookings
  function chanceText(slotId) {
    const c = S.chance?.[slotId];
    if (!c) return "";
    const word = c.chance >= 0.8 ? "Very likely" : c.chance >= 0.5 ? "Likely" : c.chance >= 0.2 ? "Possible" : "Unlikely";
    return `<div class="small"><b>${word} to get a machine</b> <span class="muted">(about ${Math.round(c.expected_no_shows)} no-shows expected)</span></div>`;
  }
  function renderMine() {
    const box = $("#mine");
    if (!S.info) {
      $("#who-mini").textContent = "";
      box.innerHTML = `<div class="card empty-art"><img src="${ILL("01-welcome-student")}" alt=""><div><h3>Choose who you are first</h3><p class="muted">Your bookings and waitlist places will show up here.</p></div></div>`;
      return;
    }
    $("#who-mini").textContent = `${S.info.student.name} · ${S.info.student.id}`;
    const active = (b) => b.status === "BOOKED" || b.status === "CHECKED_IN";
    const list = S.info.bookings.filter((b) => b.status !== "CANCELLED");
    const upcoming = list.filter((b) => active(b) && b.phase !== "finished").sort((a, b) => a.start_at.localeCompare(b.start_at));
    const past = list.filter((b) => !upcoming.includes(b)).slice(0, 4);
    const card = (b) => {
      const cls = b.status === "CHECKED_IN" ? "in" : b.status === "NO_SHOW" ? "gone" : "";
      const chip = { BOOKED: `<span class="chip info">Booked</span>`, CHECKED_IN: `<span class="chip good">Checked in</span>`, NO_SHOW: `<span class="chip bad">${b.released ? "Released" : "No-show"}</span>` }[b.status];
      const icon = b.status === "CHECKED_IN" ? "machine-in-use" : b.status === "NO_SHOW" ? "machine-released" : b.promoted ? "machine-reassigned" : minutesUntil(b.check_in_deadline) < 0 ? "machine-late" : "machine-booked";
      let acts = "";
      if (b.status === "BOOKED" && b.phase !== "finished") {
        const open = minutesUntil(b.start_at) <= 10;
        acts = `<button class="small primary-btn" data-act="scan" data-machine="${esc(b.machine_id)}" ${open ? "" : `title="Check-in opens at ${hm(addMin(b.start_at, -10))}"`}>Scan QR code</button>`
          + `<button class="small" data-act="cancel" data-slot="${b.slot_id}">Cancel</button>`;
      }
      return `<div class="mine-card ${cls}">
        <div class="row"><img src="${ILL(icon)}" alt="" width="40"><div><div class="when">${dayLabel(b.start_at.slice(0, 10))} · ${hm(b.start_at)}</div>
          <div class="small muted">Machine <b style="color:var(--navy)">${esc(b.machine_id)}</b>${b.promoted ? " · from waitlist" : ""}</div></div><span class="spacer"></span>${chip}</div>
        ${b.status === "BOOKED" ? `<div class="small muted">Check in ${minutesUntil(b.start_at) > 10 ? `from ${hm(addMin(b.start_at, -10))} ` : ""}by ${hm(b.check_in_deadline)}</div>` : ""}
        ${b.status === "CHECKED_IN" ? `<div class="small muted">Checked in at ${hm(b.checked_in_at)} · ${{ QR: "QR scan", SIM: "simulated", MANUAL: "by lab assistant" }[b.checkin_source] || "checked in"}</div>` : ""}
        <div class="row">${acts}</div></div>`;
    };
    const waits = S.info.waitlist.map((w) => `<div class="mine-card wait">
        <div class="row"><img src="${ILL("machine-released")}" alt="" width="40"><div><div class="when">${dayLabel(w.start_at.slice(0, 10))} · ${hm(w.start_at)}</div>
          <div class="small muted">First free machine is yours</div>${chanceText(w.slot_id)}</div><span class="spacer"></span><span class="chip warn">Waitlist #${w.position}</span></div>
        <div class="row"><button class="small" data-act="cancel" data-slot="${w.slot_id}">Leave waitlist</button></div></div>`).join("");
    const cards = upcoming.map(card).join("") + waits;
    box.innerHTML = (cards ? `<div class="mine-grid">${cards}</div>`
      : `<div class="card empty-art"><img src="${ILL("A12-no-bookings-yet")}" alt=""><div><h3>No upcoming bookings</h3><p class="muted">Pick a slot above to get a machine.</p></div></div>`)
      + (past.length ? `<h3 style="margin:22px 0 10px" class="muted">Earlier</h3><div class="mine-grid">${past.map(card).join("")}</div>` : "");
  }

  // ---- Events
  el.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-act]");
    if (!t) return;
    const a = t.dataset.act;
    try {
      if (a !== "confirm") S.error = null;
      if (a === "goto") { S.step = +t.dataset.step; S.result = null; return render(); }
      if (a === "choose") return selectStudent(t.dataset.id);
      if (a === "random") return selectStudent("S" + String(1 + Math.floor(Math.random() * 2000)).padStart(4, "0"));
      if (a === "switch") { S.studentId = null; S.info = null; store.set("student", ""); S.step = 1; return render(); }
      if (a === "next") { S.step++; return render(); }
      if (a === "back") { S.step--; return render(); }
      if (a === "rec") {
        S.day = t.dataset.day; S.slotId = t.dataset.slot; S.lab = t.dataset.lab;
        return render();
      }
      if (a === "day") { S.day = t.dataset.day; S.slotId = null; return render(); }
      if (a === "prev-week" || a === "next-week") {
        const di = STATE.days.indexOf(S.day);
        S.day = STATE.days[a === "prev-week" ? Math.max(0, di - 5) : Math.min(STATE.days.length - 1, di + 5)];
        S.slotId = null;
        return render();
      }
      if (a === "pick") {
        if (t.classList.contains("mine")) return toast("You already have this slot. Manage it under My bookings.");
        S.slotId = t.dataset.slot;
        $("#bmain").innerHTML = step2();
        return;
      }
      if (a === "lab") { S.lab = t.dataset.lab; store.set("lab", S.lab); $("#bmain").innerHTML = step3(); return; }
      if (a === "confirm") {
        const r = await api("/api/book", { student_id: S.studentId, slot_id: S.slotId, preferred_lab: S.lab });
        if (!r.ok && !r.waitlisted) { S.error = r.reason; await loadSlots(); $("#bmain").innerHTML = step4(); return; }
        S.error = null;
        S.result = r;
        await loadStudent();
        return render();
      }
      if (a === "again") { S.result = null; S.slotId = null; S.step = 2; return render(); }
      if (a === "go-mine") return $("#mine-section").scrollIntoView({ behavior: "smooth" });
      if (a === "scan") {
        return openScanner({ studentId: S.studentId, machine: t.dataset.machine, onDone: async () => { await loadStudent(); renderMine(); } });
      }
      if (a === "cancel") {
        const r = await api("/api/cancel", { student_id: S.studentId, slot_id: t.dataset.slot });
        toast(r.ok ? r.reason + (r.promoted ? ` · machine passed to ${r.promoted.student_id}` : "") : r.reason, !r.ok);
        await loadStudent();
        renderMine();
        if (S.step === 2) { await loadSlots(); $("#bmain").innerHTML = step2(); }
      }
    } catch (err) { toast(err.message, true); }
  });
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("[data-act='goto']")) e.target.click(); });
  document.addEventListener("click", (e) => { const l = $("#who-list"); if (l && !e.target.closest(".suggest")) l.hidden = true; });

  await loadStudent();
  if (S.info) S.step = 2;
  await render();
  every(async () => {
    await loadStudent();
    renderMine();
    if (S.step === 2 && !document.activeElement?.closest?.(".slots")) { await loadSlots(); $("#bmain").innerHTML = step2(); }
  }, 8000);
}

// =====================================================================
// Lab dashboard (admin + live campus simulation)
// =====================================================================
async function viewLab(el) {
  let follow = true;
  let slotId = STATE.current_slot?.id;
  let day = slotId ? STATE.current_slot.start_at.slice(0, 10) : defaultDay();
  let auto = 0, autoBusy = false;
  let lastData = null, prevStates = {};

  // Predicted no-shows for the slot on screen. Loaded separately so the grid never waits for it.
  let risks = null, riskAt = 0, riskBusy = false;
  async function loadRisks(id) {
    if (riskBusy || (risks?.slot === id && Date.now() - riskAt < 10000)) return;
    riskBusy = true;
    try {
      const r = await api("/api/ml/risks?slot_id=" + id, undefined, { quiet: true });
      if (id === slotId) { risks = { slot: id, ...r }; riskAt = Date.now(); showRisks(); }
    } catch (e) { riskAt = Date.now(); risks = { slot: id, error: e.message, locked: e.status === 401 }; showRisks(); }
    riskBusy = false;
  }
  const RISK = { high: ["High", "bad"], medium: ["Medium", "warn"], low: ["Low", "good"] };
  const showRisks = () => { if ($("#risk-box")) $("#risk-box").innerHTML = subjectBox() + riskBox(); };
  function subjectBox() {
    const list = risks?.subjects || [];
    if (!list.length) return "";
    const top = list.slice(0, 6), max = top[0].students, rest = list.length - top.length;
    return `<div class="card" style="margin-bottom:16px"><h2>What students are working on <span class="muted small">(so you can have the right software and help ready)</span></h2>
      ${top.map((s) => `<div class="imp"><span>${esc(s.name)}</span><span class="row" style="flex-wrap:nowrap"><span class="meter" style="flex:1"><span style="width:${(100 * s.students) / max}%"></span></span><b style="min-width:28px;text-align:right">${s.students}</b></span></div>`).join("")}
      <p class="small muted" style="margin:10px 0 0">${rest > 0 ? `And ${rest} more subject${rest === 1 ? "" : "s"}. ` : ""}From a demo class timetable, not real enrolments.</p></div>`;
  }
  function riskBox() {
    if (risks?.locked) return `<div class="card row" style="margin-bottom:16px"><span>Subjects and predicted no-shows are for lab assistants.</span><span class="spacer"></span><button class="primary" data-unlock>Unlock with password</button></div>`;
    if (!risks || risks.error) return risks?.error ? `<div class="card small muted" style="margin-bottom:16px">Predictions unavailable: ${esc(risks.error)}</div>` : "";
    const n = risks.bookings.length;
    if (!n) return "";
    const [lo, hi] = risks.range;
    return `<div class="card" style="margin-bottom:16px"><h2>Predicted no-shows <span class="muted small">(${n} booked and not here yet)</span></h2>
      <p style="margin:0 0 10px">About <b>${Math.round(risks.expected_no_shows)}</b> of ${n} are likely to miss this slot${lo !== hi ? ` (probably ${lo}–${hi})` : ""}.</p>
      <div class="table-wrap"><table><thead><tr><th>Most at risk</th><th>Machine</th><th>Chance of no-show</th><th>Why</th></tr></thead><tbody>
      ${risks.bookings.slice(0, 5).map((b) => `<tr><td>${esc(b.student_id)}</td><td><button class="small" data-machine="${esc(b.machine_id)}">${esc(b.machine_id)}</button></td>
        <td><span class="chip ${RISK[b.level][1]}">${RISK[b.level][0]} · ${Math.round(b.risk * 100)}%</span></td><td class="small muted">${esc(b.why.join(", "))}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted" style="margin:10px 0 0">For planning and reminders only. The booking rules don't use it. Based on randomised demo history.</p></div>`;
  }

  const SOURCE = { QR: ["QR scan", "chip good"], SIM: ["Simulated", "chip"], MANUAL: ["Manual (lab assistant)", "chip warn"] };
  async function openMachine(id) {
    const m = lastData?.labs.flatMap((l) => l.machines).find((x) => x.id === id);
    if (!m) return;
    const key = m.promoted ? "reassigned" : m.state === "free" && m.was_released ? "released" : m.state;
    const label = { free: "Free", released: "Free (released)", booked: "Booked, not here yet", overdue: "Past grace, not here", in_use: "Checked in", reassigned: m.state === "in_use" ? "Checked in (from waitlist)" : "From waitlist, not here yet" }[key];
    const src = SOURCE[m.checkin_source];
    const rk = risks?.bookings?.find((b) => b.machine_id === id && b.student_id === m.student_id);
    const work = m.student_id && risks?.by_machine?.[id];
    const rows = m.student_id ? `
        <dt>Student</dt><dd>${esc(m.student_id)} · ${esc(m.student_name)}</dd>
        ${work ? `<dt>Working on</dt><dd>${esc(work.subject)} <span class="muted small">${esc(work.course)}, year ${work.year}</span></dd>` : ""}
        <dt>Booked</dt><dd>${m.booked_at ? dayLabel(m.booked_at.slice(0, 10)) + " " + hm(m.booked_at) : "–"}${m.promoted ? " · from waitlist" : ""}</dd>
        <dt>Deadline</dt><dd>${hm(m.deadline)}</dd>
        ${rk ? `<dt>No-show risk</dt><dd><span class="chip ${RISK[rk.level][1]}">${RISK[rk.level][0]} · ${Math.round(rk.risk * 100)}%</span></dd>` : ""}
        <dt>Checked in</dt><dd>${m.checked_in_at ? `${hm(m.checked_in_at)} <span class="${src?.[1] || "chip"}">${src?.[0] || "–"}</span>` : "Not yet"}</dd>`
      : `<dt>Booking</dt><dd>Nobody has this machine in this slot.</dd>`;
    let box = $("#notice");
    if (!box) { box = document.createElement("div"); box.id = "notice"; document.body.appendChild(box); }
    box.innerHTML = `<div class="notice-card machine-card" role="dialog" aria-modal="true" aria-labelledby="notice-title">
        <button class="notice-x" data-close aria-label="Close">×</button>
        <div class="mc-grid">
          <div class="mc-qr" id="mc-qr"><span class="spinner"></span></div>
          <div class="mc-info">
            <span class="eyebrow">${esc(id.startsWith("L") ? "Lab " + id.split("-")[0].slice(1) : "")} · machine</span>
            <h2 id="notice-title">${esc(m.id)} <img src="${ILL(MACHINE_ICON[key])}" alt="" width="34" style="vertical-align:middle"></h2>
            <div class="chip ${m.state === "in_use" ? "good" : m.state === "overdue" ? "warn" : m.state === "booked" ? "info" : ""}">${label}</div>
            <dl class="summary-list">${rows}</dl>
          </div>
        </div>
        <div class="row mc-actions">
          <button data-dl="png">Download PNG</button><button data-dl="svg">Download SVG</button>
          <a class="btn" href="/qr-sheet?lab=${esc("LAB" + id.split("-")[0].slice(1))}" target="_blank">Print Lab ${esc(id.split("-")[0].slice(1))} stickers</a>
          <span class="spacer"></span>
          ${m.state === "booked" || m.state === "overdue" ? `<button data-manual="${esc(m.student_id)}" title="For a student whose phone can't scan">Check in manually</button>` : ""}
          <button class="primary" data-close>Close</button>
        </div>
        <p class="small muted" style="margin:10px 0 0">The same code works in every slot; the server checks whose booking it is at scan time.</p>
      </div>`;
    box.className = "show";
    box.onclick = async (e) => {
      if (e.target === box || e.target.closest("[data-close]")) { box.className = ""; return; }
      const dl = e.target.closest("[data-dl]");
      if (dl) return downloadQR(id, dl.dataset.dl);
      const man = e.target.closest("[data-manual]");
      if (man) {
        if (!(await ask({ title: "Check in without a scan?", text: `${man.dataset.manual} on ${id}. It is recorded as a manual check-in.`, ok: "Check in" }))) return;
        try {
          const r = await api("/api/checkin/manual", { student_id: man.dataset.manual, machine_id: id });
          toast(r.ok ? r.reason : r.reason, !r.ok);
          if (r.ok) { box.className = ""; render(); }
        } catch (err) { toast(err.message, true); }
      }
    };
    try {
      const q = await api(`/api/qr?machine=${encodeURIComponent(id)}&format=json`);
      $("#mc-qr").innerHTML = q.svg + `<div class="mc-url" title="${esc(q.payload)}">${esc(q.payload)}</div>`;
    } catch (err) {
      $("#mc-qr").innerHTML = `<img src="${ILL("A10-qr-sticker-sheet")}" alt=""><p class="small err-text">${esc(err.message)}</p>`;
    }
  }

  el.innerHTML = `
    ${banner("tint-teal", "For lab assistants · Live campus", "Lab dashboard", "Every machine in every lab, right now: who's booked, who's late, who's in. Students don't need this page; they book and check in from the Book page and the machine QR codes. Seed random students, then fast-forward the clock to watch check-ins, releases and waitlist hand-offs.", "07-lab-dashboard")}
    ${staffTabs("lab")}
    <div class="card row" style="margin-bottom:18px">
      <b>Showing</b>
        <select id="day-sel">${STATE.days.map((d) => `<option value="${d}">${dayLabel(d)}</option>`).join("")}</select>
        <select id="slot-sel"></select>
        <label class="row small"><input type="checkbox" id="follow" checked> Follow current slot</label>
    </div>
    <div class="grid cols-2" style="margin-bottom:16px">
      <div class="card">
        <h2>Campus clock ${STATE.admin_required ? `<span class="chip warn" title="Clock, seeding and reset need the admin password">Admin only</span>` : ""}</h2>
        <p class="small muted card-note">For demos: jump ahead to watch check-ins, no-shows and waitlist hand-offs happen.</p>
        <div id="campus-now" aria-live="polite"></div>
        <div class="row">
          <button data-clock="1">+1 min</button><button data-clock="5">+5 min</button>
          <button data-clock="15">+15 min</button><button data-clock="60">+1 hour</button>
          <button data-clock="next">Next slot</button><button data-clock="real">Real time</button>
        </div>
        <div class="row" style="margin-top:10px">
          <span class="small muted">Auto-play</span>
          <div class="seg" id="auto">
            <button data-auto="0" class="on">Off</button><button data-auto="1">1 min / s</button><button data-auto="5">5 min / s</button>
          </div>
        </div>
        <div class="row" style="margin-top:10px">
          <label class="small muted" for="clock-at">Jump to</label>
          <input type="datetime-local" id="clock-at" step="60"><button id="clock-set">Set</button>
        </div>
      </div>
      <div class="card">
        <h2>Simulate students</h2>
        <p class="small muted card-note">Fills the chosen day with random made-up students, so you can see a busy lab.</p>
        <div class="form-grid">
          <label class="field">Peak requests / slot<input id="seed-peak" type="number" value="330" min="0"></label>
          <label class="field">Off-peak requests / slot<input id="seed-off" type="number" value="190" min="0"></label>
          <label class="field">No-show rate %<input id="seed-ns" type="number" value="50" min="0" max="100"></label>
        </div>
        <div class="row" style="margin-top:10px">
          <button class="primary" id="seed-btn">Seed random demand for this day</button>
          <button id="release-btn" title="Normally runs every minute automatically">Run release now</button>
          <div class="spacer"></div>
          <button class="danger" id="reset-btn">Clear all data</button>
        </div>
      </div>
    </div>
    <div id="lab-body"><div class="card empty"><span class="spinner"></span></div></div>`;

  showCampusTime();

  const daySel = $("#day-sel"), slotSel = $("#slot-sel");

  async function loadSlots() {
    daySel.value = day;
    const { slots } = await api("/api/slots?date=" + day);
    slotSel.innerHTML = slots.map((s) => `<option value="${s.id}">${hm(s.start_at)}–${hm(s.end_at)}</option>`).join("");
    if (!slots.find((s) => s.id === slotId)) slotId = slots[0]?.id;
    slotSel.value = slotId;
  }
  daySel.onchange = async () => { follow = false; $("#follow").checked = false; day = daySel.value; slotId = null; await loadSlots(); render(); };
  slotSel.onchange = () => { follow = false; $("#follow").checked = false; slotId = slotSel.value; render(); };
  $("#follow").onchange = (e) => { follow = e.target.checked; render(); };

  async function render() {
    if (follow) {
      await refreshState();
      const cs = STATE.current_slot;
      if (cs && cs.id !== slotId) { slotId = cs.id; day = cs.start_at.slice(0, 10); await loadSlots(); }
    }
    if (!slotId) return;
    let d;
    try { d = await api("/api/slot?id=" + slotId); } catch (e) { if (!e.offline) toast(e.message, true); return; }
    const prevSlot = lastData?.summary?.id;
    lastData = d;
    const s = d.summary, ds = d.day_stats;
    if (prevSlot !== s.id) { prevStates = {}; risks = null; }
    loadRisks(s.id);
    const tile = (label, value, sub = "") => `<div class="tile"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
    $("#lab-body").innerHTML = `
      <div class="row" style="margin-bottom:10px"><h2 style="margin:0">${dayLabel(s.start_at.slice(0, 10))}, ${hm(s.start_at)}–${hm(s.end_at)}</h2> ${phaseChip(s.phase)}
        <span class="muted small">check-in closes ${hm(addMin(s.start_at, STATE.grace_minutes))} for original bookings</span></div>
      <div class="tiles" style="margin-bottom:16px">
        ${tile("Free", fmt(s.free), `of ${s.total}`)}
        ${tile("Booked, not here yet", fmt(s.booked - s.overdue))}
        ${tile("Past grace, not here", fmt(s.overdue), "kept: nobody waiting")}
        ${tile("Checked in", fmt(s.checked_in), `${s.utilization}% utilization`)}
        ${tile("Released", fmt(s.released), "no-shows taken back")}
        ${tile("Reallocated", fmt(s.reallocated), `of ${fmt(s.promoted)} promoted`)}
        ${tile("Waitlist", fmt(s.waiting), "still waiting")}
      </div>
      <div id="risk-box">${subjectBox()}${riskBox()}</div>
      <div class="grid cols-3-1">
        <div class="card">
          <div class="row" style="margin-bottom:12px">
            <div class="legend icons">
              <span><img src="${ILL("machine-free")}" alt="">Free</span>
              <span><img src="${ILL("machine-booked")}" alt="">Booked</span>
              <span><img src="${ILL("machine-late")}" alt="">Past grace</span>
              <span><img src="${ILL("machine-in-use")}" alt="">Checked in</span>
              <span><img src="${ILL("machine-reassigned")}" alt="">From waitlist (ringed)</span>
              <span><i class="sw sw-sim"></i>Simulated check-in (striped)</span>
            </div>
            <div class="spacer"></div><span class="small muted">Click a machine for details and its QR code</span>
            <a class="btn small-btn" href="/qr-sheet" target="_blank">Print all QR stickers</a>
          </div>
          <div class="labs">${d.labs.map((l) => {
            const inUse = l.machines.filter((m) => m.state === "in_use").length;
            return `<div class="lab"><h3><span>${esc(l.name)}</span><span class="muted small">${inUse}/${l.machines.length} in use</span></h3>
              <div class="machines">${l.machines.map((m) => `<button class="m ${m.state} ${m.promoted ? "promoted" : ""} ${m.state === "in_use" ? "src-" + (m.checkin_source || "SIM").toLowerCase() : ""} ${m.state === "in_use" && prevStates[m.id] && prevStates[m.id] !== "in_use" ? "flash" : ""}" data-machine="${m.id}"
                title="${esc(m.id)}${m.student_id ? ` · ${esc(m.student_id)} ${esc(m.student_name)}` : " · free"}${m.state === "booked" || m.state === "overdue" ? ` · check in by ${hm(m.deadline)}` : ""}${m.checked_in_at ? ` · checked in ${hm(m.checked_in_at)} (${(SOURCE[m.checkin_source] || ["simulated"])[0]})` : ""}${m.was_released ? " · released once" : ""}"
                aria-label="${esc(m.id)} ${m.state}">${m.id.split("-M")[1]}</button>`).join("")}</div></div>`;
          }).join("")}</div>
          ${(() => { prevStates = Object.fromEntries(d.labs.flatMap((l) => l.machines).map((m) => [m.id, m.state])); return ""; })()}
          <div class="small muted" style="margin-top:12px">Today so far (${ds.slots_started} slots started): ${fmt(ds.checked_in)} sessions ·
            ${fmt(ds.no_show)} no-shows · ${fmt(ds.released)} released · ${fmt(ds.reallocated)} reallocated · ${ds.utilization}% utilization</div>
        </div>
        <div class="stack">
          <div class="card">
            <h2>Waitlist <span class="muted small">(ranked: earliest request, −10 min per past no-show)</span></h2>
            ${d.waitlist.length ? `<table><thead><tr><th>#</th><th>Student</th><th class="num">Asked</th><th class="num">No-shows</th></tr></thead><tbody>
              ${d.waitlist.slice(0, 12).map((w) => `<tr><td>${w.rank}</td><td>${esc(w.student_id)} <span class="muted small">${esc(w.name)}</span></td>
              <td class="num small">${w.requested_at.slice(5, 16)}</td><td class="num">${w.no_show_count}</td></tr>`).join("")}</tbody></table>
              ${d.waitlist.length > 12 ? `<div class="small muted" style="margin-top:6px">+${d.waitlist.length - 12} more</div>` : ""}`
              : `<div class="muted small">Nobody waiting.</div>`}
          </div>
          <div class="card">
            <h2>Activity in this slot</h2>
            ${d.events.length ? `<ul class="feed">${d.events.map(eventLine).join("")}</ul>` : `<div class="muted small">Nothing yet.</div>`}
          </div>
        </div>
      </div>`;
  }

  el.addEventListener("click", async (e) => {
    const m = e.target.closest("[data-machine]");
    if (m) { openMachine(m.dataset.machine); return; }
    if (e.target.closest("[data-unlock]")) {
      try { risks = { slot: slotId, ...(await api("/api/ml/risks?slot_id=" + slotId)) }; riskAt = Date.now(); toast("Unlocked"); showRisks(); }
      catch (err) { toast(err.message, true); }
      return;
    }
    const c = e.target.closest("[data-clock]");
    if (c) {
      const v = c.dataset.clock;
      const body = v === "next" ? { action: "next_slot" } : v === "real" ? { action: "real" } : { action: "advance", minutes: +v };
      if (v === "real" || v === "next") { follow = true; $("#follow").checked = true; }
      c.disabled = true;
      try {
        const r = await api("/api/clock", body);
        if (r.ok) clockMoved(r.now); else toast(r.reason, true);
        await refreshState();
        await render();
      } catch (err) { toast(err.message, true); }
      c.disabled = false;
      return;
    }
    const a = e.target.closest("[data-auto]");
    if (a) {
      auto = +a.dataset.auto;
      document.querySelectorAll("#auto button").forEach((b) => b.classList.toggle("on", b === a));
      if (auto) { follow = true; $("#follow").checked = true; }
      toast(auto ? `Auto-play on: ${auto} campus minute${auto > 1 ? "s" : ""} every second` : "Auto-play off");
    }
  });

  const clockMoved = (now) => toast(`Campus clock is now ${hm(now)}, ${dayLabel(now.slice(0, 10))}`);
  $("#clock-set").onclick = async () => {
    const v = $("#clock-at").value;
    if (!v) return toast("Pick a date and time first", true);
    try { clockMoved((await api("/api/clock", { action: "set", at: v })).now); } catch (err) { return toast(err.message, true); }
    follow = true; $("#follow").checked = true;
    render();
  };
  $("#seed-btn").onclick = async (e) => {
    e.target.disabled = true;
    try {
      const r = await api("/api/seed", { date: day, peak_demand: +$("#seed-peak").value, offpeak_demand: +$("#seed-off").value, no_show_rate: +$("#seed-ns").value / 100 });
      toast(r.slots ? `${fmt(r.requests)} requests in ${r.slots} slots: ${fmt(r.booked)} booked, ${fmt(r.waitlisted)} waitlisted` : "All slots on this day have already started");
    } catch (err) { toast(err.message, true); }
    e.target.disabled = false;
    render();
  };
  $("#release-btn").onclick = async () => {
    try { const r = await api("/api/release", {}); toast(`${r.released} released, ${r.reassigned} reassigned`); }
    catch (err) { toast(err.message, true); }
    render();
  };
  $("#reset-btn").onclick = async () => {
    if (!(await ask({ title: "Clear all data?", text: "This deletes every booking, waitlist and activity record and resets the clock. It can't be undone. Labs, students and slots are kept.", ok: "Delete everything", danger: true }))) return;
    try { await api("/api/reset", {}); toast("All booking data cleared"); }
    catch (err) { toast(err.message, true); return; }
    follow = true; $("#follow").checked = true;
    render();
  };

  await loadSlots();
  await render();
  // Re-render the moment anything happens: another tab's scan (BroadcastChannel) or any server event (cheap poll)
  let lastV = null, lastFull = Date.now();
  onLabChange = () => { if (!auto) render(); };
  every(async () => {
    if (auto) return;
    const { v } = await api("/api/changes");
    if (lastV !== null && v !== lastV) { lastFull = Date.now(); await render(); }
    else if (Date.now() - lastFull > 15000) { lastFull = Date.now(); await render(); }  // deadlines pass without events
    lastV = v;
  }, 1500);
  every(async () => {
    if (!auto || autoBusy) return;
    autoBusy = true;
    try { await api("/api/clock", { action: "advance", minutes: auto }); await render(); }
    catch (err) {
      toast(err.message, true);
      if (err.status === 401 || err.offline) { auto = 0; document.querySelectorAll("#auto button").forEach((b) => b.classList.toggle("on", b.dataset.auto === "0")); }
    }
    autoBusy = false;
  }, 1000);
}

function addMin(s, m) {
  const d = new Date(s.replace(" ", "T"));
  d.setMinutes(d.getMinutes() + m);
  return d.toLocaleString("sv-SE").replace("T", " ");
}

const EVENT_TEXT = {
  BOOKED: (e) => `${who(e)} booked ${e.machine_id}`,
  WAITLISTED: (e) => `${who(e)} joined the waitlist (${esc(e.detail)})`,
  CANCELLED: (e) => `${who(e)} cancelled ${e.machine_id}`,
  LEFT_WAITLIST: (e) => `${who(e)} left the waitlist`,
  CHECKED_IN: (e) => {
    const d = e.detail || "";
    const tag = d.startsWith("QR") ? `<span class="chip good">QR scan</span>` : d.startsWith("Lab assistant") ? `<span class="chip warn">manual</span>` : `<span class="chip">simulated</span>`;
    return `${tag} ${who(e)} checked in at ${e.machine_id}${d.includes("late") ? " · late" : ""}`;
  },
  RELEASED: (e) => `<span class="chip bad">released</span> ${e.machine_id} taken from ${who(e)} (no check-in)`,
  PROMOTED: (e) => `<span class="chip info">promoted</span> ${who(e)} got ${e.machine_id} · ${esc(e.detail)}`,
  LATE_TURNED_AWAY: (e) => `<span class="chip warn">late</span> ${who(e)} arrived after grace; ${e.machine_id} was reassigned`,
  SLOT_CLOSED: (e) => `Slot closed: ${esc(e.detail)}`,
  SEEDED: (e) => `Seeded demand: ${esc(e.detail)}`,
};
const who = (e) => `<b>${esc(e.student_id)}</b>`;
const eventLine = (e) => `<li><span class="t">${hm(e.at)}</span>${(EVENT_TEXT[e.kind] || ((x) => esc(x.kind + " " + (x.detail || ""))))(e)}</li>`;

// =====================================================================
// Forecast & predictions (lab assistants)
// =====================================================================
async function viewForecast(el) {
  const [f, info] = await Promise.all([api("/api/ml/forecast?weeks=12"), api("/api/ml/info")]);
  const pct = (v, d = 0) => (100 * v).toFixed(d) + "%";
  const LEVEL = { peak: ["Peak", "bad"], busy: ["Busy", "warn"], normal: ["Normal", "info"], quiet: ["Quiet", ""] };
  const KIND = { break: "Semester break", midterm: "Mid-term exams", final: "Final exams", normal: "Teaching" };
  const wk = (w) => new Date(w.start + "T00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const peaks = f.weeks.filter((w) => w.level === "peak" || w.level === "busy");
  const worst = f.weeks.reduce((a, w) => (w.requests > a.requests ? w : a));
  let sel = Math.max(0, f.weeks.indexOf(worst));
  const nm = info.no_show, rec = info.recommend, dm = info.demand;
  const bestNo = nm.models.find((m) => m.model === nm.best), bestD = dm.models.find((m) => m.model === dm.best);
  const cf = rec.hit_rate.find((h) => h.method.startsWith("Collab")), pop = rec.hit_rate.find((h) => h.method.startsWith("Most"));
  const maxImp = Math.max(...nm.importance.map((i) => i[1])) || 1;

  el.innerHTML = `
    ${banner("tint-violet", "For lab assistants · Planning ahead", "Forecast & predictions", "Which weeks will be busy, which slots will fill up, and how well the predictions do on weeks they never saw.", "A09-simulation-layers")}
    ${staffTabs("forecast")}
    <div class="callout" style="margin-bottom:16px"><b>Trained on randomised data.</b> There is no real booking history yet, so ${fmt(info.history.bookings)} invented bookings (${esc(info.history.from)} to ${esc(info.history.to)}), an invented exam calendar and random weather stand in for it. The numbers show that the method works, not how your students behave.</div>
    <div class="stack">
      <div class="card">
        <h2>Expected demand, next 12 weeks</h2>
        <p style="margin:0 0 12px">${peaks.length ? `Busiest week: <b>${wk(worst)}</b> (${KIND[worst.kind].toLowerCase()}), with ${worst.over_capacity_slots} of 40 slots expected to get more requests than there are machines.` : "No week in this period is expected to run out of machines."}</p>
        <div id="fc-weeks"></div>
        <div class="legend" style="margin-top:6px"><span><i style="background:var(--series-1)"></i>Requests that fit</span><span><i style="background:var(--orange)"></i>Requests beyond capacity</span><span>Click a week for its hours</span></div>
      </div>
      <div class="card"><div id="fc-grid"></div></div>
      <div class="grid cols-2">
        <div class="card"><h2>No-show predictor</h2>
          <p style="margin:0 0 10px">Given one student who misses and one who comes, it ranks them correctly <b>${pct(bestNo.auc)}</b> of the time (AUC). Guessing gives 50%, and ${pct(nm.best_possible_auc)} is the most this random data allows. It is typically ${nm.slot_count_error.toFixed(1)} off when counting a slot's no-shows (average ${nm.avg_no_shows_per_slot.toFixed(0)}).</p>
          <div class="table-wrap"><table><thead><tr><th>Model</th><th class="num">AUC</th><th class="num">Correct</th><th class="num">Brier error</th></tr></thead><tbody>
          ${nm.models.map((m) => `<tr class="${m.model === nm.best ? "total" : ""}"><td>${esc(m.model)}${m.model === nm.best ? ` <span class="chip good">In use</span>` : ""}</td><td class="num">${m.auc.toFixed(3)}</td><td class="num">${pct(m.accuracy, 1)}</td><td class="num">${m.brier.toFixed(3)}</td></tr>`).join("")}</tbody></table></div>
          <h3 style="margin:16px 0 8px">What it relies on</h3>
          ${nm.importance.map(([n, v]) => `<div class="imp"><span>${esc(n)}</span><span class="meter"><span style="width:${(100 * v) / maxImp}%"></span></span></div>`).join("")}</div>
        <div class="stack">
          <div class="card"><h2>Slot recommendations</h2>
            <p style="margin:0 0 10px">Collaborative filtering: students with similar habits point to slots you may like. A student's next visit is among its 5 suggested weekly times <b>${pct(cf.value)}</b> of the time, against ${pct(pop.value)} for just showing popular slots.</p>
            <div class="table-wrap"><table><thead><tr><th>Method</th><th class="num">Next visit in top 5</th></tr></thead><tbody>${rec.hit_rate.map((h) => `<tr class="${h === cf ? "total" : ""}"><td>${esc(h.method)}</td><td class="num">${pct(h.value, 1)}</td></tr>`).join("")}</tbody></table></div></div>
          <div class="card"><h2>Demand forecast</h2>
            <p style="margin:0 0 10px">Typically <b>${bestD.mae.toFixed(0)}</b> requests off per slot (average ${dm.avg_demand.toFixed(0)}). It spotted ${pct(bestD.full_slots_found)} of the slots that ran out of machines.</p>
            <div class="table-wrap"><table><thead><tr><th>Model</th><th class="num">Avg. error</th><th class="num">Full slots found</th></tr></thead><tbody>${dm.models.map((m) => `<tr class="${m.model === dm.best ? "total" : ""}"><td>${esc(m.model)}${m.model === dm.best ? ` <span class="chip good">In use</span>` : ""}</td><td class="num">${m.mae.toFixed(1)}</td><td class="num">${pct(m.full_slots_found)}</td></tr>`).join("")}</tbody></table></div></div>
        </div>
      </div>
      <p class="small muted">Scores are from ${esc(info.history.test_from)} onwards, weeks kept out of training. The model in use was picked on earlier weeks, so it may not top every column.</p>
    </div>`;

  function drawWeeks() {
    const W = 960, H = 250, L = 52, R = 8, T = 22, B = 44, ph = H - T - B, gw = (W - L - R) / f.weeks.length;
    const step = 2000, top = Math.ceil(Math.max(...f.weeks.map((w) => w.requests)) / step) * step, y = (v) => T + ph - (v / top) * ph;
    let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="group" aria-label="Expected booking requests per week">`;
    for (let v = 0; v <= top; v += step) svg += `<line class="grid-line" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${fmt(v)}</text>`;
    f.weeks.forEach((w, i) => {
      const bw = Math.min(44, gw - 14), x = L + gw * i + (gw - bw) / 2, fit = w.requests - w.unmet_requests;
      const tip = `${wk(w)} · ${KIND[w.kind]} · ${fmt(w.requests)} requests · ${w.over_capacity_slots} slots over capacity`;
      svg += `<g class="wk ${i === sel ? "on" : ""}" data-week="${i}" tabindex="0" role="button" aria-label="${esc(tip)}" data-tip="${esc(tip)}">
        <rect class="hit" x="${L + gw * i + 2}" y="${T - 18}" width="${gw - 4}" height="${H - T + 16}" rx="10"/>
        <rect x="${x}" y="${y(fit)}" width="${bw}" height="${T + ph - y(fit)}" rx="3" fill="var(--series-1)"/>
        ${w.unmet_requests ? `<rect x="${x}" y="${y(w.requests) - 2}" width="${bw}" height="${Math.max(2, y(fit) - y(w.requests))}" rx="3" fill="var(--orange)"/>` : ""}
        <text x="${x + bw / 2}" y="${H - 26}" text-anchor="middle">${wk(w)}</text>
        <text x="${x + bw / 2}" y="${H - 11}" text-anchor="middle" class="${w.level}">${LEVEL[w.level][0]}</text></g>`;
    });
    const box = $("#fc-weeks");
    box.innerHTML = svg + "</svg>";
    let tip = $(".chart-tip");
    if (!tip) { tip = document.createElement("div"); tip.className = "chart-tip"; document.body.appendChild(tip); }
    box.onmousemove = (e) => {
      const t = e.target.closest("[data-tip]");
      if (!t) { tip.style.display = "none"; return; }
      tip.textContent = t.dataset.tip; tip.style.display = "block";
      tip.style.left = Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8) + "px"; tip.style.top = e.clientY - 34 + "px";
    };
    box.onmouseleave = () => (tip.style.display = "none");
  }
  function drawGrid() {
    const w = f.weeks[sel];
    const cell = (v) => { const r = v / f.capacity; return r >= 1 ? "c4" : r >= 0.8 ? "c3" : r >= 0.4 ? "c2" : "c1"; };
    $("#fc-grid").innerHTML = `<h2>Week of ${wk(w)} <span class="chip ${LEVEL[w.level][1]}">${LEVEL[w.level][0]}</span> <span class="muted small">${KIND[w.kind]}${w.semester_week ? ` · semester week ${w.semester_week}` : ""}</span></h2>
      <p class="muted small" style="margin:0 0 10px">Expected requests per slot. There are ${f.capacity} machines.</p>
      <div class="table-wrap"><table class="heat"><thead><tr><th></th>${f.hours.map((h) => `<th>${h}</th>`).join("")}</tr></thead>
      <tbody>${w.grid.map((row, d) => `<tr><th>${f.days[d]}</th>${row.map((v) => `<td class="${cell(v)}">${v}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
      <div class="legend" style="margin-top:8px"><span><i class="c1"></i>Quiet</span><span><i class="c2"></i>Normal</span><span><i class="c3"></i>Busy (80%+)</span><span><i class="c4"></i>Will fill up</span></div>`;
  }
  const pick = (e) => { const g = e.target.closest("[data-week]"); if (!g) return; sel = +g.dataset.week; drawWeeks(); drawGrid(); $(`[data-week="${sel}"]`).focus(); };
  $("#fc-weeks").addEventListener("click", pick);
  $("#fc-weeks").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(e); } });
  drawWeeks();
  drawGrid();
}

// =====================================================================
// 4-week simulation
// =====================================================================
let SIM_LAST = null;
const SIM_LIMITS = { seed: [0, 1e9], weeks: [1, 8], peak_demand: [0, 3000], offpeak_demand: [0, 3000], grace_minutes: [1, 30] };
const SIM_FIELDS = [
  ["seed", "Random seed", 1],
  ["weeks", "Weeks", 1],
  ["peak_demand", "Peak requests / slot", 1],
  ["offpeak_demand", "Off-peak requests / slot", 1],
  ["no_show_rate", "No-show rate %", 100],
  ["late_rate", "Late arrivals % (of those who come)", 100],
  ["cancel_rate_peak", "Cancellations % (peak)", 100],
  ["cancel_rate_offpeak", "Cancellations % (off-peak)", 100],
  ["promoted_show_rate", "Promoted students who come %", 100],
  ["grace_minutes", "Grace period (min)", 1],
];

async function viewSim(el) {
  const { params } = await api("/api/simulate/defaults");
  const p = SIM_LAST ? SIM_LAST.params : params;
  el.innerHTML = `
    ${banner("tint-violet", "For lab assistants · Old system vs new", "4-week simulation", `The same random students, requests, cancellations and arrivals go through both systems, using the real booking engine. ${params.labs} labs × ${params.machines_per_lab} machines, ${params.slots_per_day} one-hour slots a day, ${params.days} days a week.`, "A09-simulation-layers")}
    ${staffTabs("sim")}
    <div class="card" style="margin-bottom:16px">
      <div class="form-grid">${SIM_FIELDS.map(([k, label, mul]) => `<label class="field">${label}
        <input type="number" id="p-${k}" value="${+(p[k] * mul).toFixed(2)}" step="${mul === 100 ? 1 : 1}" min="0"></label>`).join("")}</div>
      <div class="row" style="margin-top:12px">
        <button class="primary" id="run-sim">Run simulation</button>
        <button id="rand-seed">New random seed</button>
        <span id="sim-status" class="muted small"></span>
      </div>
    </div>
    <div id="sim-out">${SIM_LAST ? "" : `<div class="card empty-art"><img src="${ILL("08-simulation-ready")}" alt=""><div><h3>Ready when you are</h3><p class="muted">Press <b>Run simulation</b> to compare the existing manual system with the proposed one, week by week. It takes about 10 seconds.</p></div></div>`}</div>`;

  $("#rand-seed").onclick = () => { $("#p-seed").value = Math.floor(Math.random() * 100000); };
  $("#run-sim").onclick = async (e) => {
    const body = {};
    let bad = 0;
    SIM_FIELDS.forEach(([k, , mul]) => {
      const input = $("#p-" + k), v = input.value.trim(), n = Number(v);
      const [lo, hi] = SIM_LIMITS[k] || [0, mul === 100 ? 100 : 1e9];
      const msg = v === "" || !Number.isFinite(n) ? "Enter a number" : n < lo || n > hi ? `Use ${lo}–${hi}` : "";
      input.classList.toggle("invalid", !!msg);
      input.setAttribute("aria-invalid", msg ? "true" : "false");
      let hint = input.parentElement.querySelector(".field-err");
      if (msg) { if (!hint) { hint = document.createElement("span"); hint.className = "field-err"; input.after(hint); } hint.textContent = msg; bad++; }
      else hint?.remove();
      body[k] = n / mul;
    });
    if (bad) { toast(`Fix ${bad} field${bad > 1 ? "s" : ""} before running`, true); $(".invalid")?.focus(); return; }
    e.target.disabled = true;
    const t0 = Date.now();
    const status = $("#sim-status");
    const tick = setInterval(() => (status.innerHTML = `<span class="spinner"></span> Simulating ${body.weeks} weeks… ${Math.round((Date.now() - t0) / 1000)}s`), 250);
    try {
      SIM_LAST = await api("/api/simulate", body);
      status.textContent = `Done in ${SIM_LAST.elapsed_seconds}s`;
      renderSim(SIM_LAST);
    } catch (err) {
      status.textContent = "";
      $("#sim-out").innerHTML = errorState({ title: "The simulation didn't finish", text: err.message, art: "08-simulation-ready", retry: false });
    }
    clearInterval(tick);
    e.target.disabled = false;
  };
  if (SIM_LAST) renderSim(SIM_LAST);
}

function renderSim(r) {
  const m = r.manual.totals, p = r.proposed.totals;
  const good = r.verdict.startsWith("Proposed system performs better");
  const tile = (label, value, sub = "") => `<div class="tile"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
  const cols = [
    ["requests", "Total requests"], ["booked", "Successful bookings"], ["waitlisted", "Waitlisted"],
    ["cancellations", "Cancelled"], ["no_shows", "No-shows"], ["reallocated", "Reallocated"], ["used", "Machines used"],
  ];
  const weekTable = (data, title, color) => `
    <div class="card">
      <h2><i style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${color};margin-right:6px"></i>${title}</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Week</th>${cols.map(([, l]) => `<th class="num">${l}</th>`).join("")}<th class="num">Utilization</th></tr></thead>
        <tbody>${data.weeks.map((w) => `<tr><td>Week ${w.week}</td>${cols.map(([k]) => `<td class="num">${fmt(w[k])}</td>`).join("")}<td class="num">${w.utilization}%</td></tr>`).join("")}
        <tr class="total"><td>Total</td>${cols.map(([k]) => `<td class="num">${fmt(data.totals[k])}</td>`).join("")}<td class="num">${data.totals.utilization}%</td></tr></tbody>
      </table></div>
    </div>`;
  const cmp = [
    ["Machine-slots actually used", m.used, p.used],
    ["Utilization %", m.utilization, p.utilization],
    ["Booked machines left empty", m.idle_booked, p.idle_booked],
    ["Waitlisted students served", 0, p.reallocated],
    ["Waitlist requests never served", m.unserved_waitlist, p.unserved_waitlist],
    ["Waitlist promotions offered", 0, p.promoted],
    ["Late arrivals turned away", 0, p.late_turned_away],
    ["Average session (minutes)", m.used ? +(m.minutes_used / m.used).toFixed(1) : 0, p.used ? +(p.minutes_used / p.used).toFixed(1) : 0],
  ];
  const diff = (a, b) => { const d = +(b - a).toFixed(1); return d > 0 ? `+${fmt(d)}` : fmt(d); };

  $("#sim-out").innerHTML = `
    <div class="stack">
      <div class="callout ${good ? "good" : "warn"}"><b>${esc(r.verdict)}.</b> ${esc(r.summary[0])}</div>
      <div class="tiles">
        ${tile("Utilization", `${m.utilization}% → ${p.utilization}%`, "manual → proposed")}
        ${tile("Extra machine-slots used", diff(m.used, p.used), `over ${r.params.weeks} weeks`)}
        ${tile("Waitlisted students served", fmt(p.reallocated), `manual: 0 of ${fmt(m.waitlisted)}`)}
        ${tile("Promotion success", p.promoted ? Math.round((100 * p.reallocated) / p.promoted) + "%" : "–", `${fmt(p.promoted)} offers`)}
        ${tile("Late students turned away", fmt(p.late_turned_away), `arrived after ${r.params.grace_minutes} min with someone waiting`)}
      </div>
      ${weekTable(r.manual, "Existing manual system (no automatic release)", "var(--series-2)")}
      ${weekTable(r.proposed, `Proposed system (${r.params.grace_minutes}-minute grace + waitlist reallocation)`, "var(--series-1)")}
      <div class="grid cols-2">
        <div class="card"><h2>Utilization by week</h2>${legend()}<div id="chart-week"></div></div>
        <div class="card"><h2>Utilization by hour of day</h2>${legend()}<div id="chart-hour"></div>
          <div class="small muted">Peak hours: ${r.hours.filter((_, i) => r.peak_hours[i]).join(", ")}</div></div>
      </div>
      <div class="grid cols-2">
        <div class="card"><h2>Comparison (${r.params.weeks} weeks)</h2>
          <table><thead><tr><th>Metric</th><th class="num">Manual</th><th class="num">Proposed</th><th class="num">Change</th></tr></thead>
          <tbody>${cmp.map(([l, a, b]) => `<tr><td>${l}</td><td class="num">${fmt(a)}</td><td class="num">${fmt(b)}</td><td class="num">${diff(a, b)}</td></tr>`).join("")}</tbody></table>
        </div>
        <div class="card"><h2>Summary</h2><ul class="clean">${r.summary.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
          <h3 style="margin-top:14px">Problems observed</h3><ul class="clean">${r.observations.map((s) => `<li>${esc(s)}</li>`).join("")}</ul></div>
      </div>
    </div>`;

  const series = (key) => [
    { name: "Manual", color: "var(--series-2)", values: r.manual[key] },
    { name: "Proposed", color: "var(--series-1)", values: r.proposed[key] },
  ];
  barChart($("#chart-week"), r.manual.weeks.map((w) => "Week " + w.week),
    [{ name: "Manual", color: "var(--series-2)", values: r.manual.weeks.map((w) => w.utilization) },
     { name: "Proposed", color: "var(--series-1)", values: r.proposed.weeks.map((w) => w.utilization) }]);
  barChart($("#chart-hour"), r.hours, series("by_hour"));
}

const legend = () => `<div class="legend" style="margin-bottom:6px"><span><i style="background:var(--series-2)"></i>Manual</span><span><i style="background:var(--series-1)"></i>Proposed</span></div>`;

// Grouped bar chart (SVG) with hover tooltip
function barChart(el, cats, series) {
  const W = 560, H = 240, L = 40, R = 8, T = 10, B = 28;
  const pw = W - L - R, ph = H - T - B;
  const max = Math.max(10, ...series.flatMap((s) => s.values));
  const top = Math.ceil(max / 20) * 20;  // ticks every top/4: always whole numbers
  const y = (v) => T + ph - (v / top) * ph;
  const gw = pw / cats.length;
  const bw = Math.min(26, (gw - 14) / series.length - 2);
  const path = (x, yy, w, h, r = 4) => { r = Math.min(r, w / 2, h); return `M${x},${yy + h}V${yy + r}Q${x},${yy} ${x + r},${yy}H${x + w - r}Q${x + w},${yy} ${x + w},${yy + r}V${yy + h}Z`; };
  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Utilization chart">`;
  for (let i = 0; i <= 4; i++) {
    const v = (top / 4) * i, yy = y(v);
    svg += `<line class="grid-line" x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}"/><text x="${L - 6}" y="${yy + 4}" text-anchor="end">${v}%</text>`;
  }
  svg += `<line class="axis" x1="${L}" x2="${W - R}" y1="${T + ph}" y2="${T + ph}"/>`;
  cats.forEach((c, i) => {
    const gx = L + gw * i + (gw - (bw + 2) * series.length + 2) / 2;
    series.forEach((s, j) => {
      const v = s.values[i] || 0, x = gx + j * (bw + 2), h = T + ph - y(v);
      svg += `<path d="${path(x, y(v), bw, h)}" fill="${s.color}" data-tip="${esc(c)} · ${s.name}: ${v}%"/>`;
    });
    svg += `<rect x="${L + gw * i}" y="${T}" width="${gw}" height="${ph}" fill="transparent" data-tip="${esc(c)} · ${series.map((s) => `${s.name} ${s.values[i]}%`).join(" · ")}"/>`;
    svg += `<text x="${L + gw * i + gw / 2}" y="${H - 8}" text-anchor="middle">${esc(c)}</text>`;
  });
  svg += `</svg>`;
  el.innerHTML = svg;
  let tip = $(".chart-tip");
  if (!tip) { tip = document.createElement("div"); tip.className = "chart-tip"; document.body.appendChild(tip); }
  el.onmousemove = (e) => {
    const t = e.target.closest("[data-tip]");
    if (!t) { tip.style.display = "none"; return; }
    tip.textContent = t.dataset.tip;
    tip.style.display = "block";
    tip.style.left = e.clientX + 12 + "px";
    tip.style.top = e.clientY - 30 + "px";
  };
  el.onmouseleave = () => (tip.style.display = "none");
}

// =====================================================================
// How it works
// =====================================================================
async function viewAbout(el) {
  el.innerHTML = `
    ${banner("tint-orange", "The rules", "How it works", "What the booking engine enforces, from the moment you book to the moment your machine is handed on.", "A05-grace-period-timer")}
    <div class="grid cols-2">
      <div class="card">
        <h2>Booking rules</h2>
        <ul class="clean">
          <li><b>One booking per student per slot.</b> A second request for the same slot is refused, enforced by a unique database index.</li>
          <li><b>One student per machine per slot.</b> Also a unique index, so two simultaneous requests can never get the same machine.</li>
          <li><b>Machine choice:</b> first free machine, trying your preferred lab first.</li>
          <li><b>Full slot:</b> you join that slot's waitlist.</li>
          <li><b>Cancel:</b> the machine goes straight to the top of the waitlist.</li>
        </ul>
        <h2 style="margin-top:16px">Check-in and release</h2>
        <ul class="clean">
          <li>Each machine has a QR code that opens <span class="kbd">/checkin?machine=L1-M05</span>. Check-in opens 10 minutes before the slot.</li>
          <li>You have <b>${STATE.grace_minutes} minutes</b> after the slot starts to check in.</li>
          <li>A job runs every minute. If your grace period has passed <b>and someone is waiting</b>, your booking is released and the machine is offered to the top waitlisted student, who gets a fresh ${STATE.grace_minutes}-minute window.</li>
          <li>If nobody is waiting, your booking stays open and you can still check in late.</li>
          <li>At the end of the slot, unclaimed bookings count as no-shows and remaining waitlist requests expire.</li>
        </ul>
        <h2 style="margin-top:16px">Waitlist ranking</h2>
        <p>Earliest request first, but each past no-show moves a student 10 minutes back. Students who often don't turn up drop down the list.</p>
      </div>
      <div class="stack">
        <div class="card">
          <h2>Who does what</h2>
          <table class="roles-table">
            <thead><tr><th></th><th><span class="role-pill student">Student</span></th><th><span class="role-pill staff">Lab assistant</span></th></tr></thead>
            <tbody>
              <tr><td>Book a slot, get a machine</td><td>✓</td><td></td></tr>
              <tr><td>Join / leave a waitlist</td><td>✓</td><td></td></tr>
              <tr><td>Cancel own booking</td><td>✓</td><td></td></tr>
              <tr><td>Check in by scanning the machine QR</td><td>✓</td><td></td></tr>
              <tr><td>See live machine grid, waitlist, activity</td><td></td><td>✓</td></tr>
              <tr><td>Release no-shows now</td><td></td><td>✓ <small>admin</small></td></tr>
              <tr><td>Move the demo clock, seed or reset data</td><td></td><td>✓ <small>admin</small></td></tr>
              <tr><td>Run the 4-week simulation</td><td></td><td>✓</td></tr>
            </tbody>
          </table>
          <p class="muted" style="margin-bottom:0"><b>Students:</b> <a href="#/student">Book &amp; my bookings</a> and the QR on each machine. <b>Lab assistants:</b> <a href="#/lab">Lab dashboard</a> and <a href="#/sim">Simulation</a>. ${STATE.admin_required ? "Actions marked admin need the lab admin password." : "Set ADMIN_TOKEN on the server to lock the admin actions."}</p>
        </div>
        <div class="card">
          <h2>Data model</h2>
          <table><tbody>
            <tr><td><b>labs</b></td><td>id, name</td></tr>
            <tr><td><b>machines</b></td><td>id, lab_id, active</td></tr>
            <tr><td><b>students</b></td><td>id, name, no_show_count</td></tr>
            <tr><td><b>slots</b></td><td>id, start_at, end_at, closed</td></tr>
            <tr><td><b>bookings</b></td><td>student_id, slot_id, machine_id, status (BOOKED / CHECKED_IN / NO_SHOW / CANCELLED), check_in_deadline, checked_in_at, promoted, released</td></tr>
            <tr><td><b>waitlist</b></td><td>student_id, slot_id, preferred_lab, requested_at, status</td></tr>
            <tr><td><b>events</b></td><td>audit log of every action</td></tr>
          </tbody></table>
        </div>
        <div class="card">
          <h2>Tech</h2>
          <p>Python standard library (http.server + SQLite) and plain JavaScript. No packages to install. The same engine functions run the website, the live campus and the 4-week simulation.</p>
        </div>
      </div>
    </div>`;
}
