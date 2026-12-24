// Flows: how work travels through a workspace's teams, written as ordered lists. Each tab
// is one kind of path; the list is edited here and saved in one go. The server checks it
// (see flow.py) and says, in plain words, what is wrong if anything is.
import { iconButton, labelled } from "./icons.js";
import { currentWorkspace, workspaceHeaders } from "./workspace.js";

const view = document.getElementById("flows-view");
const body = document.getElementById("flows-body");
const tabs = view.querySelector(".tabs");
const escapeHtml = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let tab = "task";
let data = null; // /office/flows
let ways = null; // /office/intake: how a request comes in
let asks = null; // /office/asking: how a question travels
let gives = null; // /office/handoffs: who hands work to whom
let picked = "default"; // "default" or a team's id, as text
let draft = null; // the path as edited here, not yet saved
let dirty = false;
let dragging = null; // the index of the step being dragged
let fresh = 0; // for ids of new steps
let revision = 0; // goes up with every edit, so a save that comes back late keeps newer edits
let loads = 0; // the latest load: an answer to an earlier one is dropped
let loadedFor = null; // the workspace the data was read for; null while loading

// ------------------------------------------------------------------ talking to the server
function password() {
  try {
    return sessionStorage.getItem("office-password") || "";
  } catch {
    return "";
  }
}

function headers() {
  return { ...workspaceHeaders(), ...(password() ? { "X-Office-Password": password() } : {}) };
}

/** Read every tab's data for the workspace you are in. With ``keep``, the draft being
 * edited stays as it is (a save came back while you went on editing). */
async function load({ keep = false } = {}) {
  const mine = ++loads;
  const workspace = currentWorkspace();
  loadedFor = null; // nothing can be saved until this workspace's data is in
  const get = (path) => fetch(path, { cache: "no-store", headers: headers() }).then((reply) => reply.json());
  const fresh_ = await Promise.all(
    ["/office/flows", "/office/intake", "/office/asking", "/office/handoffs"].map(get));
  if (mine !== loads || workspace !== currentWorkspace()) return false; // a newer load won
  [data, ways, asks, gives] = fresh_;
  loadedFor = workspace;
  if (picked !== "default" && !data.teams.some((team) => String(team.id) === picked)) picked = "default";
  if (!keep) {
    draft = clone(saved());
    dirty = false;
  }
  return true;
}

/** A change, through the office's controls so the password is asked for if needed. */
function change(path, payload, done, { keepDraft = false } = {}) {
  // What was being edited when the save started: if you edit on, or pick another team or
  // tab, before it comes back, your newer edits are kept rather than replaced. A change
  // that does not save the draft (who receives requests) keeps it too.
  const started = { revision, picked, tab };
  dispatchEvent(new CustomEvent("office:change", { detail: {
    path,
    payload,
    tell: async (ok, reply) => {
      if (ok || /switched workspace/.test(String(reply))) {
        const same = started.revision === revision && started.picked === picked && started.tab === tab;
        if (await load({ keep: ok && (!same || keepDraft) })) draw();
      }
      note(ok ? done(reply) : reply, !ok);
    },
  } }));
}

/** Which workspace a default belongs to, sent with its save so it lands only there. */
const forWorkspace = () => loadedFor ?? currentWorkspace();

function note(text, bad = false) {
  const line = view.querySelector(".flows-note");
  line.textContent = text || "";
  line.hidden = !text;
  line.classList.toggle("bad", bad);
}

// ------------------------------------------------------------------ what is being edited
const clone = (rows) => JSON.parse(JSON.stringify(rows));
const team = () => data.teams.find((one) => String(one.id) === picked) || null;
const teamWays = () => ways.teams.find((one) => String(one.id) === picked) || null;
const teamAsks = () => asks.teams.find((one) => String(one.id) === picked) || null;
const teamGives = () => gives.teams.find((one) => String(one.id) === picked) || null;
const saved = () => {
  if (tab === "handoffs") {
    const here = teamGives();
    return here ? { lead_gives_to: here.lead_gives_to } : { captain_briefs: gives.captain_briefs, lead_gives_to: gives.lead_gives_to };
  }
  if (tab === "question") return teamAsks() ? teamAsks().path : asks.default;
  if (tab === "request") return teamWays() ? teamWays().path : ways.default;
  return team() ? team().path : data.default;
};
const isOwn = (kind) => kind === "do" || kind === "check";

function title(row) {
  if (!isOwn(row.kind)) return data.core[row.kind];
  return `${row.role || "Someone"} · ${data.kinds[row.kind].toLowerCase()}`;
}

/** Keep the list one the server will take: what can only follow an own step, and where
 * failed work can go, are put right after every move. */
function tidy() {
  if (tab !== "task") return;
  draft.forEach((row, index) => {
    const above = draft[index - 1];
    if (row.with_above && !(row.kind === "check" && above && above.kind === "check")) row.with_above = false;
    if (row.on_fail && !["work", "ask"].includes(row.on_fail)) {
      const earlier = draft.slice(0, index).find((step) => step.id === row.on_fail && step.kind === "do");
      if (!earlier) row.on_fail = "work";
    }
  });
}

function edited() {
  dirty = true;
  revision += 1;
  tidy();
  draw();
}

function move(from, to) {
  // The first and last steps stay where they are. On the way in, those who look at a
  // request stay before the Lead's plan.
  const plan = draft.findIndex((row) => row.kind === "plan");
  // A question's list has no fixed first step: only you, at the end, stay put.
  const first = tab === "question" ? 0 : 1;
  const last = tab === "request" ? plan - 1 : draft.length - 2;
  to = Math.max(first, Math.min(last, to));
  if (from < first || from > last) return;
  if (from === to) return;
  const [row] = draft.splice(from, 1);
  draft.splice(to, 0, row);
  edited();
}

// ------------------------------------------------------------------ drawing
function conditionFields(row, index) {
  const when = row.when || { if: "always", value: "" };
  const needs = ["files", "no_files", "few", "many", "title"].includes(when.if);
  const placeholder = { files: "src/auth", no_files: "src/auth", few: "3", many: "10", title: "login" }[when.if] || "";
  return `
    <label>When <select data-field="when.if" data-index="${index}">${Object.entries(data.conditions).map(([key, words]) =>
      `<option value="${key}"${key === when.if ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select></label>
    ${needs ? `<input type="${["few", "many"].includes(when.if) ? "number" : "text"}" data-field="when.value" data-index="${index}"
      value="${escapeHtml(when.value)}" placeholder="${placeholder}" aria-label="Which" maxlength="100" style="width:${["few", "many"].includes(when.if) ? 80 : 150}px">` : ""}`;
}

function failField(row, index) {
  const back = draft.slice(0, index).filter((step) => step.kind === "do");
  const options = [["work", "Back to the work"], ...back.map((step) => [step.id, `Back to ${step.role}'s step`]), ["ask", "Stop and ask"]];
  return `<label>If it fails <select data-field="on_fail" data-index="${index}">${options.map(([key, words]) =>
    `<option value="${escapeHtml(key)}"${key === (row.on_fail || "work") ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select></label>`;
}

function rowHtml(row, index) {
  const fixed = row.kind === "work" || row.kind === "signoff";
  const own = isOwn(row.kind);
  const here = team();
  const unstaffed = own && here && row.role && !here.on_team.includes(row.role);
  const number = draft.slice(0, index + 1).filter((step) => !step.with_above).length;
  const classes = ["flow-row", own ? row.kind : "core", row.on === false ? "off" : "", row.with_above ? "alongside" : ""];
  let fields = "";
  if (row.kind === "work") fields = `<p class="flows-small">Always first: whoever the task is given to does it, on its own branch and pull request.</p>`;
  else if (row.kind === "signoff") fields = `<p class="flows-small">Always last: it reaches you to merge or send back.</p>`;
  else if (!own) {
    fields = `<div class="fields">
      <label><input type="checkbox" data-field="on" data-index="${index}"${row.on === false ? "" : " checked"}> On</label>
      ${row.on === false ? "" : conditionFields(row, index) + failField(row, index)}</div>`;
  } else {
    const above = draft[index - 1];
    fields = `
      <div class="fields">
        <select data-field="kind" data-index="${index}" aria-label="What kind of step">${Object.entries(data.kinds).map(([key, words]) =>
          `<option value="${key}"${key === row.kind ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select>
        <label>Who <select data-field="role" data-index="${index}">${data.roles.map((name) =>
          `<option${name === row.role ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></label>
      </div>
      <textarea data-field="does" data-index="${index}" maxlength="300" placeholder="What they do in this step"
        aria-label="What they do">${escapeHtml(row.does)}</textarea>
      <div class="fields">
        ${conditionFields(row, index)}
        ${row.kind === "check" ? failField(row, index) : ""}
        ${row.kind === "check" ? `<label title="Only checks run at the same time: they read the work and change nothing">
          <input type="checkbox" data-field="with_above" data-index="${index}"${row.with_above ? " checked" : ""}
          ${above && above.kind === "check" ? "" : "disabled"}> At the same time as the check above</label>` : ""}
      </div>
      ${unstaffed ? `<p class="warn">Nobody on ${escapeHtml(here.team)} is a ${escapeHtml(row.role)}, so this step is skipped until one joins.</p>` : ""}`;
  }
  return `
    <li class="${classes.filter(Boolean).join(" ")}" data-index="${index}"${fixed ? "" : " data-movable"}>
      <span class="flow-grip${fixed ? " fixed" : ""}" title="${fixed ? "This step stays where it is" : "Drag to move"}" aria-hidden="true">&#8942;&#8942;</span>
      <span class="flow-num">${row.with_above ? "&#8627;" : number}</span>
      <div class="flow-main"><span class="title">${escapeHtml(title(row))}</span>${fields}</div>
      <div class="flow-moves">${fixed ? "" : `
        ${iconButton("up", "Move earlier", `data-act="up" data-index="${index}" ${index <= 1 ? "disabled" : ""}`)}
        ${iconButton("down", "Move later", `data-act="down" data-index="${index}" ${index >= draft.length - 2 ? "disabled" : ""}`)}
        ${own ? iconButton("trash", "Remove this step", `data-act="remove" data-index="${index}"`, "danger") : ""}`}
      </div>
    </li>`;
}

function taskTab() {
  const here = team();
  const tutorial = here && !draft.some((row) => row.role === "Documenter") ? `
    <div class="flows-tutorial">
      <p><b>Try it: a Documenter just before your sign-off</b></p>
      <ol>
        <li>A Documenter joins ${escapeHtml(here.team)} (made if there is none; it may only change docs/ and *.md files).</li>
        <li>A step goes in just before your sign-off, only when more than docs changed: bring the README and docs up to date.</li>
        <li>Then drag it anywhere in the list, or change when it runs. Save, and new work follows it.</li>
      </ol>
      <button type="button" class="go" data-act="documenter">${labelled("check", "Set it up")}</button>
    </div>` : "";
  const full = draft.length - 4 >= data.max_steps ? "disabled" : "";
  return shell(here, `
    <p class="flows-small" style="margin:-4px 0 10px">Work already on its way finishes on the path it started on.</p>
    ${tutorial}
    <ol class="flow-path">${draft.map(rowHtml).join("")}</ol>
    <div class="flow-add">
      <button type="button" data-act="add" data-kind="do" ${full}>${labelled("plus", "A step that does a part")}</button>
      <button type="button" data-act="add" data-kind="check" ${full}>${labelled("plus", "A step that checks it")}</button>
    </div>`, "How a task travels");
}

// ------------------------------------------------------------------ how a request comes in
function requestRow(row, index) {
  const fixed = row.kind !== "advise";
  const plan = draft.findIndex((step) => step.kind === "plan");
  const conditions = (kinds) => `
    <label>When <select data-field="when.if" data-index="${index}">${Object.entries(ways.conditions)
      .filter(([key]) => kinds.includes(key)).map(([key, words]) =>
        `<option value="${key}"${key === (row.when?.if || "always") ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select></label>
    ${["mentions", "long", "many_tasks"].includes(row.when?.if) ? `<input type="${row.when.if === "mentions" ? "text" : "number"}"
      data-field="when.value" data-index="${index}" value="${escapeHtml(row.when.value)}" aria-label="Which"
      placeholder="${{ mentions: "login", long: "200", many_tasks: "3" }[row.when.if]}" style="width:${row.when.if === "mentions" ? 150 : 90}px">` : ""}`;
  let fields = "";
  if (row.kind === "arrives") fields = `<p class="flows-small">From the Captain, or straight from you.</p>`;
  else if (row.kind === "plan") {
    fields = `<div class="fields"><label>At most <input type="number" min="0" max="20" data-field="max_tasks" data-index="${index}"
      value="${row.max_tasks || 0}" style="width:70px"> tasks (0: as many as it takes)</label></div>`;
  } else if (row.kind === "approve") {
    fields = `<div class="fields">
      <label><input type="checkbox" data-field="on" data-index="${index}"${row.on ? " checked" : ""}> On</label>
      ${row.on ? conditions(["always", "urgent", "mentions", "long", "many_tasks"]) : ""}</div>
      ${row.on ? `<p class="flows-small">The tasks wait on the board until you say yes: in Notifications, or /plan-ok in chat.</p>` : ""}`;
  } else if (row.kind === "assign") {
    fields = `<div class="fields"><select data-field="how" data-index="${index}" aria-label="How tasks are handed out">${Object.entries(ways.assign).map(([key, words]) =>
      `<option value="${key}"${key === row.how ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select></div>`;
  } else {
    fields = `
      <div class="fields"><label>Who <select data-field="role" data-index="${index}">${ways.roles.map((name) =>
        `<option${name === row.role ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></label></div>
      <textarea data-field="does" data-index="${index}" maxlength="300" placeholder="What they look at, e.g. sketch the design and name the files"
        aria-label="What they look at">${escapeHtml(row.does)}</textarea>
      <div class="fields">${conditions(["always", "urgent", "mentions", "long"])}</div>`;
  }
  const title = row.kind === "advise" ? `${row.role || "Someone"} · ${ways.kinds.advise.charAt(0).toLowerCase()}${ways.kinds.advise.slice(1)}` : ways.core[row.kind];
  return `
    <li class="flow-row ${row.kind === "advise" ? "do" : "core"}${row.kind === "approve" && !row.on ? " off" : ""}" data-index="${index}"${fixed ? "" : " data-movable"}>
      <span class="flow-grip${fixed ? " fixed" : ""}" aria-hidden="true">&#8942;&#8942;</span>
      <span class="flow-num">${index + 1}</span>
      <div class="flow-main"><span class="title">${escapeHtml(title)}</span>${fields}</div>
      <div class="flow-moves">${fixed ? "" : `
        ${iconButton("up", "Move earlier", `data-act="up" data-index="${index}" ${index <= 1 ? "disabled" : ""}`)}
        ${iconButton("down", "Move later", `data-act="down" data-index="${index}" ${index >= plan - 1 ? "disabled" : ""}`)}
        ${iconButton("trash", "Remove this step", `data-act="remove" data-index="${index}"`, "danger")}`}
      </div>
    </li>`;
}

function requestTab() {
  const here = teamWays();
  const receiver = `
    <div class="flows-tutorial" style="border-color: var(--edge)">
      <label class="flows-small">Your requests go to
        <select data-receiver aria-label="Who your requests go to">
          <option value="captain"${ways.receiver === "captain" ? " selected" : ""}>The Captain, who splits them between teams</option>
          ${ways.teams.map((one) => `<option value="${one.id}"${String(ways.receiver) === String(one.id) ? " selected" : ""}>Straight to ${escapeHtml(one.team)}'s Lead</option>`).join("")}
        </select></label>
      <p class="flows-small" style="margin-top:6px">Straight to a team skips the Captain, so rules for how agents work and the machine's share go through the menu instead.</p>
    </div>`;
  const advisers = draft.filter((row) => row.kind === "advise").length;
  return shell(here, `
    ${here ? "" : receiver}
    <ol class="flow-path">${draft.map(requestRow).join("")}</ol>
    <div class="flow-add">
      <button type="button" data-act="advise" ${advisers >= ways.max_advisers ? "disabled" : ""}>${labelled("plus", "Someone looks at it before the Lead plans")}</button>
    </div>`, "How a request comes in");
}

// ------------------------------------------------------------------ how a question travels
function questionRow(row, index) {
  const you = row.kind === "you";
  const title = row.kind === "role" ? `${row.role || "Someone"}` : asks.core[row.kind];
  let fields;
  if (you) {
    fields = `<p class="flows-small">Always last. Anything nobody above could answer reaches you.</p>
      <div class="fields"><label>How you hear <select data-field="reach" data-index="${index}">${Object.entries(asks.reach).map(([key, words]) =>
        `<option value="${key}"${key === row.reach ? " selected" : ""}>${escapeHtml(words)}</option>`).join("")}</select></label></div>`;
  } else {
    const answers = new Set(row.answers || ["anything"]);
    const any = answers.has("anything");
    fields = `
      ${row.kind === "role" ? `<div class="fields"><label>Who <select data-field="role" data-index="${index}">${asks.roles.map((name) =>
        `<option${name === row.role ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></label></div>` : ""}
      <div class="fields">
        <label><input type="checkbox" data-field="on" data-index="${index}"${row.on === false ? "" : " checked"}> On</label>
        <span class="flows-small">May answer:</span>
        ${Object.entries(asks.questions).map(([key, words]) => `
          <label><input type="checkbox" data-answer="${key}" data-index="${index}"${answers.has(key) ? " checked" : ""}
            ${any && key !== "anything" ? "disabled" : ""}> ${escapeHtml(words)}</label>`).join("")}
      </div>`;
  }
  const movable = !you;
  return `
    <li class="flow-row ${row.kind === "role" ? "check" : "core"}${row.on === false ? " off" : ""}" data-index="${index}"${movable ? " data-movable" : ""}>
      <span class="flow-grip${movable ? "" : " fixed"}" aria-hidden="true">&#8942;&#8942;</span>
      <span class="flow-num">${index + 1}</span>
      <div class="flow-main"><span class="title">${escapeHtml(title)}</span>${fields}</div>
      <div class="flow-moves">${movable ? `
        ${iconButton("up", "Move earlier", `data-act="up" data-index="${index}" ${index === 0 ? "disabled" : ""}`)}
        ${iconButton("down", "Move later", `data-act="down" data-index="${index}" ${index >= draft.length - 2 ? "disabled" : ""}`)}
        ${iconButton("trash", "Remove this step", `data-act="remove" data-index="${index}"`, "danger")}` : ""}
      </div>
    </li>`;
}

function questionTab() {
  const here = teamAsks();
  const extra = draft.filter((row) => row.kind === "role").length;
  const missing = ["lead", "captain"].filter((kind) => !draft.some((row) => row.kind === kind));
  return shell(here, `
    <p class="flows-small" style="margin:-4px 0 10px">A stuck agent asks the first one on this list that may answer that kind of question.
      Whoever cannot answer passes it on to the next. The kind is read from the question's words: money, deleting things,
      passwords and keys, design, or otherwise how to build it.</p>
    <ol class="flow-path">${draft.map(questionRow).join("")}</ol>
    <div class="flow-add">
      <button type="button" data-act="someone" ${extra >= asks.max_extra ? "disabled" : ""}>${labelled("plus", "Someone with a role")}</button>
      ${missing.map((kind) => `<button type="button" data-act="bring" data-kind="${kind}">${labelled("plus", asks.core[kind])}</button>`).join("")}
    </div>`, "How a question travels");
}

// ------------------------------------------------------------------ who hands work to whom
function ticks(name, options, chosen, every) {
  const all = chosen.includes(every.key) || chosen === every.key;
  return `
    <label><input type="checkbox" data-gives="${name}" data-value="${every.key}"${all ? " checked" : ""}> ${escapeHtml(every.words)}</label>
    ${options.map(([key, words]) => `
      <label><input type="checkbox" data-gives="${name}" data-value="${escapeHtml(key)}"${!all && chosen.map(String).includes(String(key)) ? " checked" : ""}
        ${all ? "disabled" : ""}> ${escapeHtml(words)}</label>`).join("")}`;
}

function summary(kind) {
  const team = { task: data, request: ways, question: asks }[kind].teams.find((one) => String(one.id) === picked);
  const path = team ? team.path : [];
  if (kind === "request") {
    const looks = path.filter((row) => row.kind === "advise").map((row) => row.role);
    const yes = path.find((row) => row.kind === "approve")?.on;
    return `${looks.length ? `${looks.join(", ")} look${looks.length === 1 ? "s" : ""} at it first. ` : ""}The Lead plans it${yes ? ", and you approve the plan" : ""}.`;
  }
  if (kind === "task") {
    const own = path.filter((row) => row.kind === "do" || row.kind === "check");
    return own.length ? own.map((row) => `${row.role} ${row.kind === "do" ? "does a part" : "checks it"}`).join("; ") : "Only the work, QA and the Lead.";
  }
  const names = { lead: "the Lead", captain: "the Captain", you: "you" };
  return path.filter((row) => row.on !== false).map((row) => names[row.kind] || row.role).join(" → ");
}

function handoffsTab() {
  const here = teamGives();
  const roles = gives.roles.map((name) => [name, name]);
  const lead = `
    <li class="flow-row core"><span class="flow-grip fixed" aria-hidden="true">&#8942;&#8942;</span><span class="flow-num">&#8594;</span>
      <div class="flow-main"><span class="title">${here ? "The Lead gives" : "Leads give"} tasks to</span>
        <div class="fields">${ticks("lead_gives_to", roles, draft.lead_gives_to || ["anyone"], { key: "anyone", words: "Anyone on the team" })}</div>
        <p class="flows-small">Code gives each task to someone on this list who may change its files. Someone left out still does their step of a task's path.</p>
      </div><div></div></li>`;
  const captain = here ? "" : `
    <li class="flow-row core"><span class="flow-grip fixed" aria-hidden="true">&#8942;&#8942;</span><span class="flow-num">&#8594;</span>
      <div class="flow-main"><span class="title">The Captain gives requests to</span>
        <div class="fields">${ticks("captain_briefs", gives.teams.map((one) => [one.id, one.team]),
          draft.captain_briefs === "every" ? "every" : draft.captain_briefs || [], { key: "every", words: "Every team" })}</div>
      </div><div></div></li>`;
  const shown = (title, words, where, extra = "") => `
    <li class="flow-row"><span class="flow-grip fixed" aria-hidden="true">&#8942;&#8942;</span><span class="flow-num">&#8594;</span>
      <div class="flow-main"><span class="title">${title}</span><p class="flows-small">${escapeHtml(words)}</p></div>
      <div class="flow-moves">${iconButton("pencil", "Change this", `data-act="goto" data-tab="${where}" ${extra}`)}</div></li>`;
  const more = here ? `
    ${shown("The Captain gives it requests", here.briefed ? "Yes." : "No: set on Workspace default.", "handoffs", 'data-default="1"')}
    ${shown("A request on its way in", summary("request"), "request")}
    ${shown("Steps of a task's path", summary("task"), "task")}
    ${shown("A question goes to", summary("question"), "question")}` : "";
  return shell(here, `
    <p class="flows-small" style="margin:-4px 0 10px">The same lines the Rules of engagement draw. Change who hands work here; the rest is shown from the other tabs.</p>
    <ol class="flow-path">${captain}${lead}${more}</ol>`, "Who hands work to whom");
}

/** The part every tab shares: whose path, the buttons to save it, and the list. */
function shell(here, inner, label) {
  const who = (key, name, sub) => `
    <li><button type="button" data-pick="${key}" aria-pressed="${key === picked}">${escapeHtml(name)}<span>${escapeHtml(sub)}</span></button></li>`;
  const teamsHere = { request: ways.teams, question: asks.teams, handoffs: gives.teams }[tab] || data.teams;
  return `
    <div class="flows-grid">
      <nav class="flows-who" aria-label="Whose path">
        <ul>${who("default", "Workspace default", "teams follow it unless they have their own")}</ul>
        <p class="flows-small">Teams</p>
        <ul>${teamsHere.map((one) => who(String(one.id), one.team, one.own ? "its own" : "follows the default")).join("") ||
          "<li class='flows-small'>No teams in this workspace</li>"}</ul>
      </nav>
      <section aria-label="${label}">
        <div class="flows-head">
          <h3>${here ? escapeHtml(here.team) : "Workspace default"}</h3>
          ${dirty ? `<span class="flows-dirty">Not saved</span>` : ""}
          <button type="button" data-act="undo" ${dirty ? "" : "disabled"}>${labelled("undo", "Undo")}</button>
          <button type="button" class="go" data-act="save" ${dirty && loadedFor !== null ? "" : "disabled"}>${labelled("save", "Save")}</button>
        </div>
        <p class="flows-small" style="margin-bottom:10px">${here && !here.own
          ? "Follows the workspace default. Change anything and save, and this team gets its own."
          : here
          ? `Its own. <button type="button" data-act="follow">${labelled("restore", "Follow the workspace default again")}</button>`
          : "Every team in this workspace follows this, unless it has its own."}</p>
        ${inner}
      </section>
    </div>`;
}

const TABS = { task: taskTab, request: requestTab, question: questionTab, handoffs: handoffsTab };

function draw() {
  if (!data) return;
  for (const button of tabs.querySelectorAll("[data-show]")) {
    button.setAttribute("aria-selected", String(button.dataset.show === tab));
  }
  view.querySelector(".flows-where").textContent = data.workspace ? `· ${data.workspace}` : "";
  body.innerHTML = (TABS[tab] || taskTab)();
}

// ------------------------------------------------------------------ doing things
function save() {
  if (loadedFor === null || loadedFor !== currentWorkspace()) {
    note("Still loading this workspace's flows: try again in a moment.", true);
    return null;
  }
  if (tab === "handoffs") {
    const here = teamGives();
    const path = here ? `/office/admin/teams/${here.id}/handoffs` : "/office/admin/handoffs/default";
    return change(path, here ? draft : { ...draft, for_workspace: forWorkspace() },
      () => (here ? `Who hands ${here.team} work is saved.` : "The workspace default is saved."));
  }
  if (tab === "question") {
    const here = teamAsks();
    const path = here ? `/office/admin/teams/${here.id}/asking` : "/office/admin/asking/default";
    return change(path, here ? { path: draft } : { path: draft, for_workspace: forWorkspace() }, () =>
      (here ? `How a question travels in ${here.team} is saved.` : "The workspace default is saved."));
  }
  if (tab === "request") {
    const here = teamWays();
    const path = here ? `/office/admin/teams/${here.id}/intake` : "/office/admin/intake/default";
    return change(path, here ? { path: draft } : { path: draft, for_workspace: forWorkspace() }, () =>
      (here ? `How a request comes in to ${here.team} is saved.` : "The workspace default is saved."));
  }
  const here = team();
  const path = here ? `/office/admin/teams/${here.id}/flow` : "/office/admin/flows/default";
  return change(path, here ? { path: draft } : { path: draft, for_workspace: forWorkspace() }, () => (here ? `${here.team}'s path saved. New work follows it.` : "The workspace default is saved."));
}

const ACTS = {
  up: (index) => move(index, index - 1),
  down: (index) => move(index, index + 1),
  remove: (index) => {
    draft.splice(index, 1);
    edited();
  },
  add: (_, button) => {
    fresh += 1;
    const kind = button.dataset.kind;
    draft.splice(draft.length - 1, 0, {
      id: `${kind}-${Date.now() % 100000}-${fresh}`,
      kind,
      role: data.roles[0] || "",
      does: "",
      when: { if: "always", value: "" },
      with_above: false,
      on: true,
      ...(kind === "check" ? { on_fail: "work" } : {}),
    });
    edited();
  },
  undo: () => {
    draft = clone(saved());
    dirty = false;
    draw();
  },
  save,
  follow: () => change(`/office/admin/teams/${team().id}/${{ request: "intake", question: "asking", handoffs: "handoffs" }[tab] || "flow"}`,
    tab === "handoffs" ? { lead_gives_to: null } : { path: null },
    () => `${team().team} follows the workspace default again.`),
  someone: () => {
    fresh += 1;
    const role = asks.roles.includes("Architect") ? "Architect" : asks.roles.find((name) => name !== "Captain");
    draft.splice(draft.length - 1, 0, { id: `ask-${Date.now() % 100000}-${fresh}`, kind: "role", role: role || "", on: true, answers: ["design"] });
    edited();
  },
  bring: (_, button) => {
    draft.splice(draft.length - 1, 0, { id: button.dataset.kind, kind: button.dataset.kind, role: "", on: true, answers: ["anything"] });
    edited();
  },
  goto: (_, button) => {
    if (dirty && !confirm("Leave without saving your changes?")) return;
    tab = button.dataset.tab;
    if (button.dataset.default) picked = "default"; // set for the whole workspace
    draft = clone(saved());
    dirty = false;
    note("");
    draw();
  },
  advise: () => {
    fresh += 1;
    const plan = draft.findIndex((row) => row.kind === "plan");
    const architect = ways.roles.includes("Architect") ? "Architect" : ways.roles.find((name) => name !== "Captain");
    draft.splice(plan, 0, {
      id: `look-${Date.now() % 100000}-${fresh}`, kind: "advise", role: architect || "",
      does: "", when: { if: "always", value: "" },
    });
    edited();
  },
  documenter: () => {
    const here = team();
    if (dirty && !confirm("Setting up the Documenter saves the path with its step added, and drops your unsaved changes. Go on?")) return;
    change(`/office/admin/teams/${here.id}/flow/documenter`, {}, (reply) =>
      `Done.${reply.hired ? ` ${reply.hired} joined ${here.team}.` : ""} The Documenter's step is just before your sign-off. Drag it to move it.`);
  },
};

body.addEventListener("click", (event) => {
  const pick = event.target.closest("[data-pick]");
  if (pick) {
    if (dirty && !confirm("Leave without saving your changes?")) return;
    picked = pick.dataset.pick;
    draft = clone(saved());
    dirty = false;
    note("");
    return draw();
  }
  const act = event.target.closest("[data-act]");
  if (act && !act.disabled) ACTS[act.dataset.act]?.(Number(act.dataset.index), act);
});

function setField(target) {
  const index = Number(target.dataset.index);
  const row = draft[index];
  const field = target.dataset.field;
  const value = target.type === "checkbox" ? target.checked : target.value;
  if (field.startsWith("when.")) {
    row.when = { ...(row.when || { if: "always", value: "" }), [field.slice(5)]: value };
    if (field === "when.if") row.when.value = "";
  } else row[field] = field === "max_tasks" ? Number(value) || 0 : value;
  if (field === "kind") row.on_fail = value === "check" ? "work" : undefined;
}

// Typing changes the list without drawing it again, so the cursor stays where it is.
body.addEventListener("input", (event) => {
  const target = event.target.closest("[data-field]");
  if (!target || target.tagName === "SELECT" || target.type === "checkbox") return;
  setField(target);
  revision += 1;
  if (!dirty) {
    dirty = true;
    view.querySelector('[data-act="save"]').disabled = false;
    view.querySelector('[data-act="undo"]').disabled = false;
  }
});
body.addEventListener("change", (event) => {
  const to = event.target.closest("[data-receiver]");
  if (to) {
    const value = to.value === "captain" ? "captain" : Number(to.value);
    return change("/office/admin/intake/default", { receiver: value, for_workspace: forWorkspace() }, () =>
      (value === "captain" ? "Your requests go to the Captain." : "Your requests go straight to that team's Lead."),
    { keepDraft: dirty });
  }
  const give = event.target.closest("[data-gives]");
  if (give) {
    const name = give.dataset.gives;
    const every = name === "captain_briefs" ? "every" : "anyone";
    const value = name === "captain_briefs" && give.dataset.value !== "every" ? Number(give.dataset.value) : give.dataset.value;
    let chosen = draft[name] === every || (Array.isArray(draft[name]) && draft[name].includes(every)) ? [] : [...(draft[name] || [])];
    if (value === every) draft[name] = give.checked ? (name === "captain_briefs" ? "every" : ["anyone"]) : [];
    else {
      chosen = give.checked ? [...chosen, value] : chosen.filter((one) => one !== value);
      draft[name] = chosen;
    }
    return edited();
  }
  const answer = event.target.closest("[data-answer]");
  if (answer) {
    const row = draft[Number(answer.dataset.index)];
    const chosen = new Set(row.answers || []);
    if (answer.checked) chosen.add(answer.dataset.answer);
    else chosen.delete(answer.dataset.answer);
    row.answers = chosen.has("anything") ? ["anything"] : [...chosen];
    return edited();
  }
  const target = event.target.closest("[data-field]");
  if (!target) return;
  setField(target);
  if (target.tagName === "SELECT" || target.type === "checkbox") edited();
});

// Dragging a step to a new place in the list, by its grip only, so text in its fields can
// still be selected.
body.addEventListener("pointerdown", (event) => {
  const grip = event.target.closest(".flow-grip:not(.fixed)");
  const row = grip?.closest(".flow-row[data-movable]");
  if (row) row.draggable = true;
});
body.addEventListener("pointerup", () => {
  for (const row of body.querySelectorAll(".flow-row[draggable]")) row.removeAttribute("draggable");
});
body.addEventListener("dragstart", (event) => {
  const row = event.target.closest?.(".flow-row[draggable]");
  if (!row) return;
  dragging = Number(row.dataset.index);
  row.classList.add("dragging");
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData("text/plain", String(dragging));
});
body.addEventListener("dragover", (event) => {
  const row = event.target.closest(".flow-row");
  if (dragging === null || !row) return;
  event.preventDefault();
  const below = event.clientY > row.getBoundingClientRect().top + row.offsetHeight / 2;
  for (const other of body.querySelectorAll(".drop-above, .drop-below")) other.classList.remove("drop-above", "drop-below");
  row.classList.add(below ? "drop-below" : "drop-above");
});
body.addEventListener("drop", (event) => {
  const row = event.target.closest(".flow-row");
  if (dragging === null || !row) return;
  event.preventDefault();
  const over = Number(row.dataset.index);
  const below = row.classList.contains("drop-below");
  let to = below ? over + 1 : over;
  if (to > dragging) to -= 1;
  const from = dragging;
  dragging = null;
  move(from, to);
});
body.addEventListener("dragend", () => {
  dragging = null;
  for (const row of body.querySelectorAll(".flow-row[draggable]")) row.removeAttribute("draggable");
  for (const other of body.querySelectorAll(".dragging, .drop-above, .drop-below")) {
    other.classList.remove("dragging", "drop-above", "drop-below");
  }
});

tabs.addEventListener("click", (event) => {
  const button = event.target.closest("[data-show]");
  if (!button) return;
  if (dirty && !confirm("Leave without saving your changes?")) return;
  tab = button.dataset.show;
  draft = clone(saved());
  dirty = false;
  note("");
  draw();
});

// Opened from the menu, or from a team's Flow button elsewhere in the office.
addEventListener("office:go-view", (event) => {
  if (event.detail.name === "flows" && event.detail.team) {
    picked = String(event.detail.team);
    tab = "task";
    if (!view.hidden && data) {
      draft = clone(saved());
      dirty = false;
      draw();
    }
  }
});
addEventListener("office:view", async (event) => {
  if (event.detail.name !== "flows") return;
  note("");
  try {
    if (await load()) draw();
  } catch {
    body.innerHTML = `<p class="flows-small">Could not load the flows. Try again in a moment.</p>`;
  }
});
addEventListener("office:workspace", () => {
  if (view.hidden) return;
  loadedFor = null; // the old workspace's draft can no longer be saved
  if (data) draw();
  dispatchEvent(new CustomEvent("office:view", { detail: { name: "flows" } }));
});
