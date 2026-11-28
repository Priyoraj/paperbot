// PaperBot's live demo page. The request page (left) sends its email to PaperBot (right), which
// runs in worker.js. Everything on the right comes from PaperBot's own records (Demo.state()).
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// One of each case: a publisher PaperBot downloads from, an arXiv preprint (free), a
// ScienceDirect paper (that site needs a person), and a title to pick from Crossref's matches.
const EXAMPLES = ["10.1038/nature14539", "arXiv:1706.03762", "10.1016/j.compeleceng.2023.108995",
                  "Deep residual learning for image recognition"].join("\n");

const REQUEST = { held: ["waiting for your OK", "warn"], queued: ["in progress", ""],
                  done: ["answered", "ok"], denied: ["blocked", "bad"], ignored: ["ignored", "bad"] };
const ITEM = { new: ["waiting", ""], resolved: ["identified", ""], fetched: ["ready to send", ""],
               sent: ["sent", "ok"], manual: ["needs you", "warn"], failed: ["not sent", "bad"] };

const worker = new Worker("worker.js", { type: "module" });
const waiting = new Map();
let nextId = 1;
let busy = 0;

function call(method, ...args) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    worker.postMessage({ id, method, args });
  });
}

worker.onmessage = (e) => {
  const m = e.data;
  if (m.type === "progress") { $("boot").textContent = m.text; return; }
  if (m.type === "ready") { $("boot").hidden = true; return; }
  if (m.type === "fatal") {
    $("boot").textContent = "Sorry, Python couldn't start in this browser: " + m.text;
    $("boot").classList.add("bad");
    return;
  }
  if (m.type === "event") { addEvent(m.event); return; }
  const w = waiting.get(m.id);
  if (!w) return;
  waiting.delete(m.id);
  if (m.ok) w.resolve(m.state); else w.reject(new Error(m.error));
};

// While PaperBot works, its buttons wait (one action at a time, as in the app).
function applyBusy() {
  document.querySelectorAll("#check, #reset, [data-act]").forEach((b) => { b.disabled = busy > 0; });
}

function setBusy(delta, label) {
  busy = Math.max(0, busy + delta);
  const el = $("busy");
  if (busy > 0) { el.textContent = label || "Working…"; el.className = "working"; }
  else if (el.className === "working") { el.textContent = ""; el.className = ""; }
  applyBusy();
}

async function act(label, method, ...args) {
  setBusy(+1, label);
  let s = null, error = null;
  try { s = await call(method, ...args); } catch (err) { error = err; }
  setBusy(-1);
  if (s) render(s);
  if (error) { $("busy").textContent = error.message; $("busy").className = "bad"; }
  return s;
}

// Scrolls el to the top of the window and resolves when the scroll has finished.
function bringIntoView(el) {
  const top = el.getBoundingClientRect().top;
  if (top >= 0 && top < 120) return Promise.resolve();
  const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  return new Promise((resolve) => {
    const done = () => { clearTimeout(timer); removeEventListener("scrollend", done); resolve(); };
    const timer = setTimeout(done, 1000);      // browsers without the scrollend event
    addEventListener("scrollend", done);
    el.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
  });
}

// ---- the colleague's side ---------------------------------------------------------------
const frame = $("request");

window.addEventListener("message", async (e) => {
  if (e.origin !== location.origin || e.source !== frame.contentWindow) return;
  const m = e.data || {};
  if (m.type === "paperbot-height") frame.style.height = Math.max(360, m.height + 2) + "px";
  if (m.type === "paperbot-request") {
    const sent = await act("Delivering the email…", "send_request",
                           $("from-name").value, $("from-email").value, m.body, m.subject);
    if (!sent) return;
    // On narrow screens PaperBot's side is below the request page: bring it into view first
    // (the page changing while PaperBot works would cut a smooth scroll short).
    if (window.innerWidth < 1100) await bringIntoView($("h-bot"));
    await act("PaperBot is checking the mailbox…", "check");
  }
});

$("examples").addEventListener("click", () => {
  frame.contentWindow.postMessage({ type: "paperbot-fill", text: EXAMPLES }, location.origin);
  frame.scrollIntoView({ behavior: "smooth", block: "start" });
});

const showName = () => { $("colleague-name").textContent = $("from-name").value.trim() || "The colleague"; };
$("from-name").addEventListener("input", showName);

// ---- PaperBot's side --------------------------------------------------------------------
$("check").addEventListener("click", () => act("PaperBot is checking the mailbox…", "check"));
$("reset").addEventListener("click", () => act("Starting over…", "reset"));

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const { act: what, email, id } = b.dataset;
  if (what === "approve") act(`Approving ${email}…`, "approve", email);
  else if (what === "block") act(`Blocking ${email}…`, "block", email);
  else if (what === "reply") act("Replying \"yes\" to PaperBot's email…", "reply_to_prompt", email, "Yes");
  else if (what === "downloaded") act("PaperBot is emailing it on…", "downloaded", Number(id));
  else if (what === "give-up") act("PaperBot is telling the colleague…", "give_up", Number(id));
});

const time = (iso) => {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};

function addEvent(ev) {
  const list = $("events");
  list.insertAdjacentHTML("beforeend",
    `<li class="k-${esc(ev.kind)}"><time>${esc(ev.at)}</time><span>${esc(ev.text)}</span></li>`);
  list.scrollTop = list.scrollHeight;
}

function itemMeta(it) {
  const bits = [it.authors, it.year, it.doi ? "DOI " + it.doi : (it.arxiv ? "arXiv:" + it.arxiv : "")]
    .filter(Boolean).map(esc);
  if (it.how) bits.push(esc(it.how));
  if (it.link) {
    const label = it.how.startsWith("free copy") ? "open the free copy" : "the paper's page";
    bits.push(`<a href="${esc(it.link)}" target="_blank" rel="noopener">${label}</a>`);
  }
  return bits.join(" · ");
}

function renderApprovals(s) {
  $("approvals").innerHTML = s.people.filter((p) => p.status === "pending").map((p) => `
    <section class="panel attention">
      <h3>Waiting for your OK</h3>
      <p><b>${esc(p.name || p.email)}</b> (${esc(p.email)}) is asking for papers for the first time.
        PaperBot has emailed you about it (see ${esc(s.owner.name)}'s inbox) and holds the request
        until you decide.</p>
      <div class="row">
        <button type="button" class="primary" data-act="approve" data-email="${esc(p.email)}">Approve</button>
        <button type="button" data-act="block" data-email="${esc(p.email)}">Block</button>
        <button type="button" class="quiet" data-act="reply" data-email="${esc(p.email)}">Reply "yes" to the email instead</button>
      </div>
    </section>`).join("");
}

function renderNeeds(s) {
  if (!s.needs_you.length) { $("needs").innerHTML = ""; return; }
  $("needs").innerHTML = `
    <section class="panel attention">
      <h3>Needs you</h3>
      <p>These publishers' sites want a person. In the app, one click opens the paper in an ordinary
        browser window through the institute's access; you download the PDF and PaperBot emails it on.</p>
      <ul class="needs">${s.needs_you.map((it) => `
        <li>
          <div><div class="title">${esc(it.title || it.raw)}</div>
            <div class="meta">for ${esc(it.sender_name || it.sender)} · ${itemMeta(it)}</div></div>
          <div class="row">
            <button type="button" class="primary" data-act="downloaded" data-id="${it.id}">I've downloaded it</button>
            <button type="button" data-act="give-up" data-id="${it.id}">Give up on it</button>
          </div>
        </li>`).join("")}
      </ul>
    </section>`;
}

function renderRequests(s) {
  if (!s.requests.length) { $("requests").innerHTML = '<p class="empty">No requests yet.</p>'; return; }
  $("requests").innerHTML = s.requests.map((r) => {
    const [label, cls] = REQUEST[r.status] || [r.status, ""];
    return `<article class="request">
      <header><b>${esc(r.name || r.sender)}</b><span class="chip ${cls}">${esc(label)}</span>
        <time>${time(r.created)}</time></header>
      <ol class="items">${r.items.map((it) => {
        // a blocked person's papers are never looked at
        const [l, c] = ["denied", "ignored"].includes(r.status) && ["new", "resolved"].includes(it.status)
          ? ["ignored", "bad"] : (ITEM[it.status] || [it.status, ""]);
        return `<li><span class="chip ${c}">${esc(l)}</span><div>
          <div class="title">${esc(it.title || it.raw)}</div>
          <div class="meta">${itemMeta(it)}</div>
          ${it.reason ? `<div class="reason">${esc(it.reason)}</div>` : ""}</div></li>`;
      }).join("")}</ol></article>`;
  }).join("");
}

function renderLimits(s) {
  const L = s.limits;
  const bar = (n, cap) => `<div class="bar" aria-hidden="true"><span style="width:${Math.min(100, (100 * n) / cap)}%"></span></div>`;
  $("limits").innerHTML = `<div class="limits">
    <div><b>${L.today}</b> of ${L.day_cap} downloads through the institute's access today
      <span class="meta">(${L.colleague_cap} for colleagues, ${L.day_cap - L.colleague_cap} kept for ${esc(s.owner.name)})</span>${bar(L.today, L.day_cap)}</div>
    <div><b>${L.hour}</b> of ${L.hour_cap} in the last hour${bar(L.hour, L.hour_cap)}</div>
    <p class="meta" style="margin:0">At most ${L.person_cap} papers a day for each person. Free copies don't count.</p>
  </div>`;
}

function mailHtml(m) {
  return `<article class="mail">
    <div class="subject">${esc(m.subject)}</div>
    <div class="meta">From ${esc(m.from)} · to ${esc(m.to)}</div>
    <pre>${esc(m.body)}</pre>
    ${m.attachments.length ? `<ul class="attachments">${m.attachments.map((a) => `
      <li>📎 <b>${esc(a.name)}</b>${a.how ? ` <span class="meta">· ${esc(a.how)}</span>` : ""}${a.link
        ? ` · <a href="${esc(a.link)}" target="_blank" rel="noopener">${a.how.startsWith("free copy") ? "open the free copy" : "the paper's page"}</a>` : ""}</li>`).join("")}</ul>` : ""}
  </article>`;
}

function renderMail(s) {
  const toOwner = s.mail.filter((m) => m.to_owner).reverse();
  const toColleague = s.mail.filter((m) => !m.to_owner).reverse();
  $("owner-mail").innerHTML = toOwner.length ? toOwner.map(mailHtml).join("")
    : '<p class="empty">Nothing yet.</p>';
  $("colleague-mail").innerHTML = toColleague.length ? toColleague.map(mailHtml).join("")
    : '<p class="empty">PaperBot\'s replies arrive here.</p>';
}

function render(s) {
  renderApprovals(s);
  renderNeeds(s);
  renderRequests(s);
  renderLimits(s);
  renderMail(s);
  $("events").innerHTML = "";
  s.events.forEach(addEvent);
  applyBusy();
}

showName();
act("Starting PaperBot…", "state");
