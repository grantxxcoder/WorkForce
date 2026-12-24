// The Notifications view: everything waiting on the owner, and what he has decided.
import { workspaceHeaders } from "./workspace.js";
const list = document.getElementById("inbox-list");
const count = document.getElementById("inbox-count");
const note = document.getElementById("inbox-notice");
const kindPick = document.getElementById("inbox-kind");
const projectPick = document.getElementById("inbox-project");
const tabs = document.querySelector("#inbox-view .tabs");
const REFRESH_MS = 7000;
const NONE = "No project";
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let data = { kinds: {}, waiting: [], history: [] };
let tab = "waiting";
let drawn = "";
let timer = null;

// What can be said to each kind of item. `text` names the box the answer is typed in;
// `needs` makes it compulsory. Every path goes through the office's password.
const ANSWERS = {
  question: [
    { label: "Answer", text: "Your answer", needs: true, path: (id) => `/questions/${id}/answer`, done: "Answer sent." },
  ],
  package: [
    { label: "Approve", path: (id) => `/office/admin/packages/${id}/approve`, done: "Approved. A task adds it; you sign that off as usual." },
    { label: "Decline", text: "Why, or what to use instead", needs: true, path: (id) => `/office/admin/packages/${id}/reject`, done: "Declined. The agent is told." },
  ],
  plan: [
    { label: "Yes, start it", path: (id) => `/office/admin/briefs/${id}/plan-ok`, done: "Approved. The tasks start." },
    { label: "Plan it again", text: "What to change in the plan", needs: true, path: (id) => `/office/admin/briefs/${id}/plan-redo`, done: "Back with the Lead." },
  ],
  signoff: [
    { label: "Approve and merge", path: (id) => `/office/admin/tasks/${id}/approve`, done: "Merged." },
    { label: "Send back", text: "What to change", needs: true, path: (id) => `/tasks/${id}/request-changes`, done: "Sent back." },
  ],
  blocked: [
    { label: "Try again", path: (id) => `/tasks/${id}/retry`, done: "Being tried again." },
    { label: "Drop it", path: (id) => `/tasks/${id}/cancel`, payload: { text: "Dropped from the office" }, done: "Dropped." },
  ],
  failed_request: [
    { label: "Plan it again", path: (id) => `/office/admin/requests/${id}/replan`, done: "Back with the Captain." },
    { label: "Withdraw", path: (id) => `/office/admin/requests/${id}/withdraw`, done: "Withdrawn." },
  ],
  failed_brief: [
    { label: "Plan it again", path: (id) => `/office/admin/briefs/${id}/replan`, done: "Back with the Lead." },
  ],
  training: [
    { label: "Retrain", text: "A condition, if any", path: (id) => `/office/admin/training/retrain/${id}`, done: "Retraining." },
  ],
};

function when(iso) {
  if (!iso) return "";
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / (60 * 24))} d ago`;
}

const kept = (item) =>
  (!kindPick.value || item.kind === kindPick.value)
  && (!projectPick.value || (item.project || NONE) === projectPick.value);

function card(item) {
  const answers = ANSWERS[item.kind] || [];
  const box = answers.find((answer) => answer.text);
  const facts = [item.who, item.about, item.project, when(item.at), item.cost_usd ? `$${item.cost_usd.toFixed(2)} so far` : ""]
    .filter(Boolean).map(escapeHtml).join(" · ");
  return `
    <form class="item ${item.kind}" data-key="${item.key}">
      <h3>${escapeHtml(item.title)}</h3>
      <p class="facts">${facts}</p>
      ${item.why && item.why !== item.title ? `<p class="why">${escapeHtml(item.why)}</p>` : ""}
      ${item.facts ? `<p class="why">${escapeHtml(item.facts)}</p>` : ""}
      ${item.link ? `<p><a href="${escapeHtml(item.link)}" target="_blank" rel="noopener">Pull request</a></p>` : ""}
      ${box ? `<textarea name="text" rows="2" placeholder="${escapeHtml(answers.filter((a) => a.text).map((a) => a.text).join(" / "))}" aria-label="Your reply"></textarea>` : ""}
      <p class="answers">${answers.map((answer, index) =>
        `<button type="button" data-answer="${index}">${answer.label}</button>`).join("")}</p>
      <p class="problem" role="alert" hidden></p>
    </form>`;
}

function draw() {
  const waiting = data.waiting.filter(kept);
  count.textContent = data.waiting.length ? `${data.waiting.length}` : "";
  let html;
  if (tab === "waiting") {
    let heading = "";
    html = waiting.map((item) => {
      const title = item.kind !== heading ? `<h3 class="group">${escapeHtml(data.kinds[item.kind] || item.kind)}</h3>` : "";
      heading = item.kind;
      return title + card(item);
    }).join("") || `<p class="none">Nothing is waiting on you.</p>`;
  } else {
    const entries = data.history.filter((entry) => !projectPick.value || (entry.project || NONE) === projectPick.value);
    html = entries.map((entry) => `
      <div class="item done">
        <p class="facts">${[when(entry.at), entry.project].filter(Boolean).map(escapeHtml).join(" · ")}</p>
        <h3>${escapeHtml(entry.what)}</h3>
        <p class="why">${escapeHtml(entry.about)}</p>
      </div>`).join("") || `<p class="none">Nothing decided yet.</p>`;
  }
  // Leave the list alone while it is unchanged, so a half-typed answer is never wiped.
  if (html === drawn) return;
  const typed = new Map([...list.querySelectorAll("form.item")]
    .map((form) => [form.dataset.key, form.elements.text?.value || ""]));
  drawn = html;
  list.innerHTML = html;
  for (const form of list.querySelectorAll("form.item")) {
    if (form.elements.text && typed.get(form.dataset.key)) form.elements.text.value = typed.get(form.dataset.key);
  }
}

function fill(select, values, labels = {}) {
  const before = select.value;
  select.innerHTML = `<option value="">All</option>`
    + values.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(labels[value] || value)}</option>`).join("");
  select.value = values.includes(before) ? before : "";
}

async function load() {
  try {
    // Signed in, the list is yours; otherwise it is the host's.
    let key = "";
    try {
      key = sessionStorage.getItem("office-password") || "";
    } catch {
      key = "";
    }
    const headers = { ...(key ? { "X-Office-Password": key } : {}), ...workspaceHeaders() };
    const response = await fetch("/office/inbox", { cache: "no-store", headers });
    if (!response.ok) return;
    data = await response.json();
  } catch {
    return; // the office view already says when the server is out of reach
  }
  fill(kindPick, [...new Set(data.waiting.map((item) => item.kind))], data.kinds);
  fill(projectPick, [...new Set([...data.waiting, ...data.history].map((item) => item.project || NONE))].sort());
  draw();
}

function say(text) {
  note.textContent = text;
  note.hidden = !text;
}

// Another workspace has its own inbox.
addEventListener("office:workspace", () => {
  if (timer) load();
});

addEventListener("office:view", (event) => {
  clearInterval(timer);
  timer = null;
  if (event.detail.name !== "inbox") return;
  say("");
  load();
  timer = setInterval(load, REFRESH_MS);
});

tabs.addEventListener("click", (event) => {
  const picked = event.target.closest("[data-show]");
  if (!picked) return;
  tab = picked.dataset.show;
  for (const button of tabs.querySelectorAll("[data-show]")) {
    button.setAttribute("aria-selected", String(button === picked));
  }
  kindPick.parentElement.hidden = tab !== "waiting";
  draw();
});
kindPick.addEventListener("input", draw);
projectPick.addEventListener("input", draw);

list.addEventListener("click", (event) => {
  const button = event.target.closest("[data-answer]");
  if (!button) return;
  const form = button.closest("form.item");
  const item = data.waiting.find((candidate) => candidate.key === form.dataset.key);
  const answer = ANSWERS[item.kind][Number(button.dataset.answer)];
  const problem = form.querySelector(".problem");
  const text = (form.elements.text?.value || "").trim();
  problem.hidden = true;
  if (answer.needs && !text) {
    problem.textContent = `${answer.text} first.`;
    problem.hidden = false;
    return form.elements.text.focus();
  }
  // A plan's answer names the plan it was about, so a yes to a replaced plan is refused.
  const payload = { ...(answer.payload || (answer.text ? { text } : {})), ...(item.round ? { round: item.round } : {}) };
  for (const other of form.querySelectorAll("button")) other.disabled = true;
  dispatchEvent(new CustomEvent("office:change", { detail: {
    path: answer.path(item.id),
    payload,
    tell: (ok, reply) => {
      if (ok) {
        say(`${item.title}: ${answer.done}`);
        return load();
      }
      for (const other of form.querySelectorAll("button")) other.disabled = false;
      problem.textContent = reply;
      problem.hidden = false;
    },
  } }));
});

// Someone else signed in (or out): the list is now theirs.
addEventListener("office:who", () => !document.getElementById("inbox-view").hidden && load());
