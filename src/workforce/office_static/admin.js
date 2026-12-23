// The office's controls: quick actions, teams, roles and the right-click menu.
// Everything that changes something goes through `send`, which carries the password.

import { currentWorkspace, setWorkspace, workspaceHeaders } from "./workspace.js";

const HEADER = "X-Office-Password";
const sheet = document.getElementById("admin");
const body = document.getElementById("admin-body");
const menu = document.getElementById("menu");
const escapeHtml = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

const ROOM_DESKS = 10; // a room seats this many; a bigger team gets a hall (office.js)
let office = null; // the latest /office/state, handed over by office.js
let password = recall();
let view = { name: "home" };
let notice = "";
let pending = null; // a change waiting for the password

addEventListener("office:state", (event) => (office = event.detail));
addEventListener("office:model", (event) => open("agent", { id: event.detail.id }));

function recall() {
  try {
    return sessionStorage.getItem("office-password") || "";
  } catch {
    return "";
  }
}

/** Who is signed in. Told to the rest of the office, which shows that person's things. */
function announce(who) {
  try {
    who ? sessionStorage.setItem("office-who", JSON.stringify(who)) : sessionStorage.removeItem("office-who");
  } catch {
    // Kept for this page only.
  }
  dispatchEvent(new CustomEvent("office:who", { detail: who }));
}

function remember(value) {
  password = value;
  if (!value) announce(null);
  try {
    value ? sessionStorage.setItem("office-password", value) : sessionStorage.removeItem("office-password");
  } catch {
    // Kept for this page only.
  }
}

async function get(path) {
  // Signed in, what is asked for is yours; otherwise it is the host's.
  const response = await fetch(path, {
    cache: "no-store",
    headers: { ...(password ? { [HEADER]: password } : {}), ...workspaceHeaders() },
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

/** Make a change. Asks for the password first if there is none, or it was wrong. */
async function send(path, payload, done) {
  if (!password) return askPassword({ path, payload, done });
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", [HEADER]: password, ...workspaceHeaders() },
    body: JSON.stringify(payload ?? {}),
  });
  if (response.status === 401) {
    remember("");
    return askPassword({ path, payload, done }, "That password was not right.");
  }
  const reply = await response.json().catch(() => ({}));
  if (!response.ok) {
    notice = typeof reply.detail === "string" ? reply.detail : "That did not go through.";
    return show(view);
  }
  notice = done ? done(reply) : "Done.";
  return show(view);
}

/** A change asked for by another view: the same password, and the view is told how it went. */
async function sendFor(change) {
  if (!password) return askPassword(change);
  const response = await fetch(change.path, {
    method: "POST",
    headers: { "Content-Type": "application/json", [HEADER]: password, ...workspaceHeaders() },
    body: JSON.stringify(change.payload ?? {}),
  });
  if (response.status === 401) {
    remember("");
    return askPassword(change, "That password was not right.");
  }
  const reply = await response.json().catch(() => ({}));
  const problem = typeof reply.detail === "string" ? reply.detail : "That did not go through.";
  change.tell(response.ok, response.ok ? reply : problem);
}
addEventListener("office:change", (event) => sendFor({ ...event.detail, outside: true }));
// Another view (the Studio) opens one of these panels.
addEventListener("office:admin", (event) => {
  const { name, ...more } = event.detail;
  view = { name, ...more };
  open(name, more);
});

function askPassword(change, problem = "") {
  pending = change;
  body.innerHTML = `
    <h2>Password</h2>
    <p class="role">Changing things from the office needs the office password.</p>
    ${problem ? `<p class="warn">${escapeHtml(problem)}</p>` : ""}
    <form data-form="password">
      <input type="password" name="password" autocomplete="current-password" aria-label="Office password" required>
      <button type="submit">Unlock</button>
    </form>`;
  sheet.hidden = false;
  body.querySelector("input").focus();
}

// ---------------------------------------------------------------- views
const back = `<button type="button" class="back" data-go="home">&larr; Actions</button>`;
const flash = () => (notice ? `<p class="notice" role="status">${escapeHtml(notice)}</p>` : "");

const VIEWS = {
  async home() {
    const inbox = await get("/inbox");
    const waiting = inbox.questions.length + inbox.awaiting_signoff.length + inbox.blocked.length;
    const stuck = (await get("/office/admin/training")).needs_you.length;
    return `
      <h2>Actions</h2>
      ${flash()}
      <div class="tiles">
        <button type="button" data-go="request">New request</button>
        <button type="button" data-go="waiting">Waiting on you${waiting ? ` <b>${waiting}</b>` : ""}</button>
        <button type="button" data-go="agents">Agents</button>
        <button type="button" data-go="teams">Teams</button>
        <button type="button" data-go="roles">Roles</button>
        <button type="button" data-go="training">Training${stuck ? ` <b>${stuck}</b>` : ""}</button>
        <button type="button" data-go="machine">Machine share</button>
        <button type="button" data-go="runs">Runs</button>
        <button type="button" data-go="info">What can I do here?</button>
        ${password ? `<button type="button" data-do="lock">Lock</button>` : ""}
      </div>`;
  },

  async request({ team } = {}) {
    const options = await get("/office/admin/options");
    const teams = options.teams.filter((candidate) => !candidate.retired);
    return `
      ${back}<h2>New request</h2>${flash()}
      <form data-form="request">
        <label>To <select name="to">
          <option value="">The Captain</option>
          ${teams.map((candidate) => `<option value="${candidate.id}" ${String(candidate.id) === String(team) ? "selected" : ""}>${escapeHtml(candidate.name)}</option>`).join("")}
        </select></label>
        <label>What you want done <textarea name="text" rows="5" required></textarea></label>
        <button type="submit">Send</button>
      </form>`;
  },

  async waiting() {
    const inbox = await get("/inbox");
    const questions = inbox.questions.map(({ question, asker, about }) => `
      <form class="card" data-form="answer" data-id="${question.id}">
        <p><b>${escapeHtml(asker)}</b> ${about ? `about ${escapeHtml(about)}` : ""}</p>
        <p>${escapeHtml(question.text)}</p>
        <textarea name="text" rows="2" aria-label="Your answer" required></textarea>
        <button type="submit">Answer</button>
      </form>`);
    const signoffs = inbox.awaiting_signoff.map((task) => `
      <form class="card" data-form="changes" data-id="${task.id}">
        <p><b>#${task.id}</b> ${escapeHtml(task.title)}</p>
        ${task.pr_url ? `<p><a href="${escapeHtml(task.pr_url)}" target="_blank" rel="noopener">Pull request</a></p>` : ""}
        <button type="button" data-do="approve" data-id="${task.id}">Approve and merge</button>
        <textarea name="text" rows="2" aria-label="What to change" placeholder="What to change"></textarea>
        <button type="submit">Send back</button>
      </form>`);
    const blocked = inbox.blocked.map((task) => `
      <div class="card">
        <p><b>#${task.id}</b> ${escapeHtml(task.title)}</p>
        <button type="button" data-do="retry" data-id="${task.id}">Try again</button>
        <button type="button" data-do="cancel-task" data-id="${task.id}">Drop it</button>
      </div>`);
    const section = (title, items) => (items.length ? `<h3>${title}</h3>${items.join("")}` : "");
    const any = questions.length + signoffs.length + blocked.length;
    return `
      ${back}<h2>Waiting on you</h2>${flash()}
      ${any ? "" : `<p class="none">Nothing is waiting on you.</p>`}
      ${section("Questions", questions)}${section("To sign off", signoffs)}${section("Blocked", blocked)}`;
  },

  async flow({ team: teamId, fresh } = {}) {
    const [steps, options] = await Promise.all([get(`/office/teams/${teamId}/flow`), get("/office/admin/options")]);
    const points = steps.points;
    const byPoint = (point) => steps.steps.map((step, index) => ({ ...step, index })).filter((step) => step.at === point);
    const roleOptions = options.roles.map((role) => `<option value="${escapeHtml(role.name)}">${escapeHtml(role.name)}</option>`).join("");
    const card = (step) => `
      <li class="step${fresh && step.role === fresh ? " fresh" : ""}">
        <p><b>${escapeHtml(step.role)}</b> ${step.staffed ? "" : `<span class="warn">nobody on the team is a ${escapeHtml(step.role)}, so this step is skipped</span>`}</p>
        <p class="role">${escapeHtml(step.does)}</p>
        <p class="row">
          <button type="button" data-do="flow-move" data-team="${teamId}" data-index="${step.index}" data-by="-1" aria-label="Earlier">&uarr;</button>
          <button type="button" data-do="flow-move" data-team="${teamId}" data-index="${step.index}" data-by="1" aria-label="Later">&darr;</button>
          <button type="button" data-do="flow-remove" data-team="${teamId}" data-index="${step.index}">Remove</button>
        </p>
      </li>`;
    const slot = (point) => `
      <div class="slot">
        <p class="point">${escapeHtml(points[point])}</p>
        <ul class="steps">${byPoint(point).map(card).join("")}</ul>
        <details><summary>Add a step here</summary>
          <form data-form="flow-add" data-team="${teamId}" data-at="${point}">
            <label>Who <select name="role">${roleOptions}</select></label>
            <label>What they do <input name="does" maxlength="300" required placeholder="Write tests for what changed"></label>
            <button type="submit">Add</button>
          </form>
        </details>
      </div>`;
    const stage = (name, words) => `<div class="stage"><b>${name}</b><span class="role">${words}</span></div>`;
    const hasDocs = steps.steps.some((step) => step.role === "Documenter");
    return `
      <button type="button" class="back" data-go="teams">&larr; Teams</button>
      <h2>${escapeHtml(steps.team)}: flow</h2>${flash()}
      <p class="role">How work travels through this team. The middle line is the same for every team; the steps between are this team's own. Code moves each task along it, so the order costs no tokens. A step is done on the work's own branch and pull request.</p>
      ${hasDocs ? "" : `
      <div class="card tutorial">
        <p><b>First step: a Documenter just before your sign-off</b></p>
        <ol>
          <li>A Documenter joins ${escapeHtml(steps.team)} (made for you if there is none; it may only change docs/ and *.md files).</li>
          <li>A step goes in at <i>After the Lead, just before your sign-off</i>: bring the README and docs up to date with what the change does.</li>
          <li>From then on, every finished task gets its docs updated on the same pull request before it reaches you.</li>
        </ol>
        <button type="button" class="go" data-do="flow-documenter" data-team="${teamId}">Set it up</button>
      </div>`}
      <div class="flow">
        ${stage("The work", "the task's own worker")}
        ${slot("after_work")}
        ${stage("QA", "checks and review")}
        ${slot("after_qa")}
        ${stage("The Lead", "approves")}
        ${slot("before_signoff")}
        ${stage("You", "sign off and merge")}
      </div>`;
  },

  async stop() {
    const state = (await get("/office/state")).summary.stopped;
    return `
      ${back}<h2>${state ? "Everything is stopped" : "Stop everything"}</h2>${flash()}
      ${state ? `
        <p>Since ${escapeHtml((state.since || "").replace("T", " ").slice(0, 16))} UTC, from ${escapeHtml(state.by || "the office")}.${state.why ? ` Why: ${escapeHtml(state.why)}.` : ""}</p>
        <p class="role">Nothing new starts in any workspace. Anything that was already running has finished or is finishing.</p>
        <button type="button" class="go" data-do="go">Start everything again</button>` : `
        <p class="role">One switch for every workspace. Nothing new starts: no agent, no experiment, no check. Anything already running finishes; each agent run is short and capped. Commands keep working, and <code>!go</code> in Discord starts it again too.</p>
        <form data-form="stop">
          <label>Why (optional) <input name="text" maxlength="200" placeholder="Spending too fast"></label>
          <button type="submit" class="danger">Stop everything now</button>
        </form>`}`;
  },

  async workspaces({ editing } = {}) {
    const [{ workspaces: list, key_prefix: prefix }, options] = await Promise.all([
      get("/office/workspaces"),
      get("/office/admin/options"),
    ]);
    const here = currentWorkspace();
    const money = (usd) => `$${Number(usd).toFixed(2)}`;
    const cap = (usd) => (usd ? money(usd) : "no cap");
    const card = (row) => {
      const id = row.id ?? "";
      const key = row.main ? "the office login" : `${prefix}${row.credential}`;
      const state = row.held ? `<p class="warn">Holding all new work: ${escapeHtml(row.held)}.</p>`
        : row.main || row.key_present ? "" : `<p class="warn">${escapeHtml(key)} is not in workforce.env, so it does no work.</p>`;
      const settings = String(editing) === String(id) ? `
        <form data-form="workspace-settings" data-id="${row.id ?? 0}">
          <label>Name <input name="name" value="${escapeHtml(row.name)}" maxlength="30" required></label>
          ${row.main ? "" : `<label>Key in workforce.env <span class="role">${escapeHtml(prefix)}…</span>
            <input name="credential" value="${escapeHtml(row.credential)}" maxlength="31" required></label>`}
          <label>Monthly cap in dollars (0 for none) <input type="number" name="monthly" min="0" step="1" value="${row.monthly_cap_usd}"></label>
          <label>Daily cap in dollars (0 for none) <input type="number" name="daily" min="0" step="0.5" value="${row.daily_cap_usd}"></label>
          <label>Discord channel id (empty: your private conversation with the bot)
            <input name="channel" inputmode="numeric" value="${escapeHtml(row.discord_channel)}"></label>
          <button type="submit">Save</button>
          <button type="button" data-go="workspaces">Cancel</button>
        </form>` : `
        <button type="button" data-do="workspace-switch" data-id="${id}" data-name="${escapeHtml(row.name)}" ${String(id) === here ? "disabled" : ""}>${String(id) === here ? "You are here" : "Switch to it"}</button>
        <button type="button" data-do="workspace-edit" data-id="${id}">Key, caps and channel</button>`;
      return `
      <div class="card">
        <p><b>${escapeHtml(row.name)}</b> <span class="role">${row.main ? "main workspace" : "workspace"} · ${row.teams} ${row.teams === 1 ? "team" : "teams"}</span></p>
        <p class="role">Runs on ${escapeHtml(key)}. Today ${money(row.spent_today_usd)} of ${cap(row.daily_cap_usd)}; this month ${money(row.spent_month_usd)} of ${cap(row.monthly_cap_usd)}.${row.discord_channel ? " Has its own Discord channel." : ""}</p>
        ${state}${settings}
      </div>`;
    };
    const live = options.teams.filter((team) => !team.retired);
    return `
      ${back}<h2>Workspaces</h2>${flash()}
      <p class="role">Each workspace has its own Claude key, budget caps, Captain, teams, scorecard and floor. Roles, drills and lessons are shared by all of them. The office, the inbox and new requests follow the workspace you are in.</p>
      ${list.map(card).join("")}
      <h3>New workspace</h3>
      <form data-form="workspace-new">
        <label>Name <input name="name" maxlength="30" placeholder="Personal" required></label>
        <label>Its key's name in workforce.env <span class="role">${escapeHtml(prefix)}…</span>
          <input name="credential" maxlength="31" placeholder="PERSONAL" required></label>
        <p class="role">Add the key yourself: <code>${escapeHtml(prefix)}PERSONAL=…</code> in workforce.env, then <code>docker compose up -d</code>. The office never sees it.</p>
        <label>Monthly cap in dollars (0 for none) <input type="number" name="monthly" min="0" step="1" value="20"></label>
        <label>Daily cap in dollars (0 for none) <input type="number" name="daily" min="0" step="0.5" value="5"></label>
        <label>Discord channel id (optional) <input name="channel" inputmode="numeric"></label>
        <label>Captain's name (empty: one is chosen) <input name="captain" maxlength="30"></label>
        <label>First team's name (optional) <input name="team" maxlength="40"></label>
        <label>Built like <select name="template">
          ${live.map((team) => `<option value="${team.id}">${escapeHtml(team.name)} (${team.members})</option>`).join("")}
        </select></label>
        <label>Working on <select name="project">
          ${options.projects.map((project) => `<option value="${project.id}">${escapeHtml(project.name)}</option>`).join("")}
        </select></label>
        <button type="submit">Make it</button>
      </form>`;
  },

  async people({ confirm } = {}) {
    const { people } = await get("/office/people");
    const card = (person) => `
      <div class="card">
        <p><b>${escapeHtml(person.name)}</b>${person.host ? " (the host: you)" : ""}</p>
        <p class="role">${person.teams} team(s), ${person.agents} agent(s) · rank ${person.rank}${person.can_sign_in ? "" : " · cannot sign in yet: no password"}</p>
        ${person.host ? "" : `
          <form data-form="person-password" data-id="${person.id}">
            <input type="password" name="text" autocomplete="new-password" minlength="8" placeholder="${person.can_sign_in ? "A new password" : "Set a password"}" aria-label="Password for ${escapeHtml(person.name)}" required>
            <button type="submit">Set</button>
          </form>
          <form data-form="person-rank" data-id="${person.id}">
            <input type="number" name="rank" min="0" max="99" value="${person.rank}" aria-label="Rank of ${escapeHtml(person.name)}">
            <button type="submit">Set rank</button>
          </form>
          <button type="button" data-do="person-remove" data-id="${person.id}" data-name="${escapeHtml(person.name)}">Remove</button>`}
      </div>`;
    return `
      ${back}<h2>People</h2>${flash()}
      <p class="role">Everyone with agents of their own in this office. A team or a Captain is given to someone in the seed file, with <code>person = "Name"</code>.</p>
      ${confirm ? `
        <div class="card confirm"><p>${escapeHtml(confirm.text)}</p>
          <button type="button" data-do="${confirm.action}" ${Object.entries(confirm.data).map(([key, value]) => `data-${key}="${escapeHtml(value)}"`).join(" ")}>Yes, go ahead</button>
          <button type="button" data-go="people">No</button></div>` : ""}
      ${people.map(card).join("")}
      <p><a href="/office/join" target="_blank" rel="opener">Open the lobby in a new tab</a> to add someone together with their company, Captain and first team.</p>
      <h3>Add someone</h3>
      <form data-form="person-add">
        <label>Name <input name="name" required maxlength="40"></label>
        <label>Their password (at least 8 characters; you tell it to them)
          <input type="password" name="password" autocomplete="new-password" minlength="8"></label>
        <label>Rank (0 to 99; higher outranks lower, and you are above everyone)
          <input type="number" name="rank" min="0" max="99" value="0"></label>
        <button type="submit">Add</button>
      </form>`;
  },

  async teams({ confirm, rename } = {}) {
    const options = await get("/office/admin/options");
    const live = options.teams.filter((team) => !team.retired);
    const people = (team) => team.people || [];
    const count = (team) => team.members;
    const isLead = (member) => member.kind === "lead";
    const roster = (team) => `
      <ul class="people">${people(team).map((member) => `
        <li><span>${escapeHtml(member.shown)}${isLead(member) ? ` <span class="role">${escapeHtml(member.role)}</span>` : ""}</span>
          ${isLead(member) ? "" : `<button type="button" data-do="member-remove" data-id="${member.id}" data-name="${escapeHtml(member.shown)}" data-team="${escapeHtml(team.name)}">Remove</button>`}</li>`).join("")}
      </ul>
      <form data-form="add-member" data-id="${team.id}">
        <select name="role" aria-label="Role of the new member">
          ${options.roles.filter((role) => role.hireable).map((role) => `<option value="${role.id}">${escapeHtml(role.name)}</option>`).join("")}
        </select>
        <button type="submit">Add member</button>
      </form>`;
    // Over ROOM_DESKS a team's room becomes a hall; the most a team may have is the hall's.
    const size = (team) => `
      <form data-form="team-size" data-id="${team.id}" class="size">
        <label><span>Up to</span> <input type="number" name="size" min="${Math.max(1, count(team))}" max="${options.max_team_size}" value="${team.max_agents}" aria-label="Most agents ${escapeHtml(team.name)} may have"> <span>agents</span></label>
        <button type="submit">Set</button>
        <span class="role">A room seats ${ROOM_DESKS}. With more agents than that it becomes a hall for up to ${options.max_team_size}.</span>
      </form>`;
    const rows = options.teams.map((team) => `
      <div class="card">
        <p><b>${escapeHtml(team.name)}</b> <span class="role">${team.workspace && options.workspaces > 1 ? `${escapeHtml(team.workspace)} · ` : ""}${count(team)} agents${team.retired ? ", removed" : team.paused ? ", paused" : ""}</span></p>
        ${team.retired
          ? `<button type="button" data-do="restore" data-id="${team.id}">Bring back</button>
             <button type="button" class="danger" data-do="team-delete" data-id="${team.id}" data-name="${escapeHtml(team.name)}" data-members="${count(team)}">Delete for good</button>`
          : String(team.id) === String(rename)
          ? `<form data-form="rename" data-id="${team.id}">
               <input name="text" value="${escapeHtml(team.name)}" maxlength="40" aria-label="New name for ${escapeHtml(team.name)}" required>
               <button type="submit">Save name</button>
             </form>
             <button type="button" data-go="teams">Cancel</button>`
          : `<button type="button" data-go-flow="${team.id}">Flow</button>
             <button type="button" data-do="${team.paused ? "resume" : "pause"}" data-id="${team.id}">${team.paused ? "Resume" : "Pause"}</button>
             <button type="button" data-do="rename" data-id="${team.id}">Rename</button>
             <button type="button" data-do="retire" data-id="${team.id}" data-name="${escapeHtml(team.name)}">Remove</button>`}
        ${team.retired ? "" : size(team) + roster(team)}
      </div>`);
    const former = options.former.length ? `
      <h3>Former agents</h3>
      <p class="role">Taken off their team; their history is still kept.</p>
      <ul class="people">${options.former.map((agent) => `
        <li><span>${escapeHtml(agent.name)} <span class="role">${escapeHtml(agent.role)}</span></span>
          <button type="button" class="danger" data-do="agent-delete" data-id="${agent.id}" data-name="${escapeHtml(agent.name)}">Delete for good</button></li>`).join("")}
      </ul>` : "";
    // Deleting for good cannot be undone, so the name is typed, not just clicked.
    const sure = !confirm ? "" : confirm.typed ? `
      <form class="card confirm" data-form="${confirm.action}" ${Object.entries(confirm.data).map(([key, value]) => `data-${key}="${escapeHtml(value)}"`).join(" ")}>
        <p>${escapeHtml(confirm.text)}</p>
        <label><span>Type <b>${escapeHtml(confirm.typed)}</b> to confirm</span>
          <input name="typed" autocomplete="off" required data-want="${escapeHtml(confirm.typed)}"></label>
        <button type="submit" class="danger">Delete for good</button>
        <button type="button" data-go="teams">No</button>
      </form>` : `
      <div class="card confirm">
        <p>${escapeHtml(confirm.text)}</p>
        <button type="button" data-do="${confirm.action}" ${Object.entries(confirm.data).map(([key, value]) => `data-${key}="${escapeHtml(value)}"`).join(" ")}>Yes, go ahead</button>
        <button type="button" data-go="teams">No</button>
      </div>`;
    return `
      ${back}<h2>Teams</h2>${flash()}${sure}
      <h3>Add teams</h3>
      <form data-form="copy">
        <label>Name of the new team <input name="name" maxlength="40" placeholder="${escapeHtml(live[0]?.name ?? "")}" required></label>
        <label>Same structure as <select name="template">
          ${live.map((team) => `<option value="${team.id}" data-name="${escapeHtml(team.name)}" data-members="${count(team)}" data-project="${team.project_id}">${escapeHtml(team.name)} (${count(team)})</option>`).join("")}
        </select></label>
        <label>How many <input type="number" name="count" min="1" max="${options.max_copies}" value="1" required></label>
        <label>Working on <select name="project">
          ${options.projects.map((project) => `<option value="${project.id}">${escapeHtml(project.name)}</option>`).join("")}
        </select></label>
        <button type="submit">Add</button>
      </form>
      <h3>Your teams</h3>${rows.join("")}${former}`;
  },

  async roles({ role } = {}) {
    const options = await get("/office/admin/options");
    const chosen = options.roles.find((candidate) => String(candidate.id) === String(role)) || options.roles[0];
    if (!chosen) return `${back}<h2>Roles</h2><p class="none">There are no roles yet.</p>`;
    return `
      ${back}<h2>Roles</h2>${flash()}
      <label>Role <select data-pick="role">
        ${options.roles.map((candidate) => `<option value="${candidate.id}" ${candidate.id === chosen.id ? "selected" : ""}>${escapeHtml(candidate.name)}</option>`).join("")}
      </select></label>
      <form data-form="role" data-id="${chosen.id}">
        <label>Files it may change, one pattern per line
          <textarea name="scope" rows="5" spellcheck="false">${escapeHtml(chosen.write_scope.join("\n"))}</textarea></label>
        <p class="role">Examples: docs/*, README.md, src/*. Empty means it may change nothing.</p>
        <fieldset><legend>Tools</legend>
          ${options.tools.map((tool) => `<label class="tick"><input type="checkbox" name="tool" value="${tool}" ${chosen.allowed_tools.includes(tool) ? "checked" : ""}> ${tool}</label>`).join("")}
        </fieldset>
        <button type="submit">Save</button>
      </form>
      <p class="role">Everyone with this role gets the change from their next job. Secrets files and protected files stay off limits whatever is written here.</p>`;
  },

  async training({ role, confirm } = {}) {
    const data = await get("/office/admin/training");
    const fitness = data.fitness;
    const when = fitness && new Date(fitness.at).toLocaleDateString(undefined, { day: "numeric", month: "short" });
    const needs = data.needs_you.map((item) => `
      <form class="card" data-form="retrain" data-id="${item.id}">
        <p><b>${escapeHtml(item.who)}</b> failed &ldquo;${escapeHtml(item.drill)}&rdquo; ${item.rounds} times</p>
        <p class="role">${escapeHtml(item.why)}</p>
        <textarea name="text" rows="2" aria-label="A condition to add to the role" placeholder="Add a condition to the role (optional)"></textarea>
        <button type="submit">Retrain</button>
        <button type="button" data-do="drill-remove" data-id="${item.drill_id}" data-name="${escapeHtml(item.drill)}">Remove this drill</button>
      </form>`);
    const lessons = data.lessons.map((group) => `
      <details><summary>${escapeHtml(group.role)} <span class="role">${group.rules.length}</span></summary>
        ${group.rules.map((rule) => `
          <div class="card rule"><p>${escapeHtml(rule.text)}</p>
            <button type="button" data-do="lesson-remove" data-id="${rule.id}">Remove</button></div>`).join("")}
      </details>`);
    const busy = [
      data.retraining ? `${data.retraining} retraining` : "",
      data.waiting ? `${data.waiting} waiting for the Coach` : "",
    ].filter(Boolean).join(", ");
    return `
      ${back}<h2>Training</h2>${flash()}
      ${fitness
        ? `<p class="role">Fitness: ${fitness.passed} of ${fitness.total} drills passing. Last run ${when}.</p>`
        : `<p class="role">The fitness test has not been run yet.</p>`}
      ${confirm ? `<div class="card confirm"><p>${escapeHtml(confirm.text)}</p>
        <button type="button" data-do="${confirm.action}" ${Object.entries(confirm.data).map(([key, value]) => `data-${key}="${escapeHtml(value)}"`).join(" ")}>Yes, go ahead</button>
        <button type="button" data-go="training">No</button></div>` : ""}
      <h3>Needs you</h3>
      ${needs.join("") || `<p class="none">Nobody is stuck.</p>`}
      <h3>Report a mistake</h3>
      <form data-form="mistake">
        <label>Who <select name="role">
          ${data.roles.map((name) => `<option ${name === role ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}
        </select></label>
        <label>What went wrong <textarea name="text" rows="3" required></textarea></label>
        <button type="submit">Send to the Coach</button>
      </form>
      <h3>Set a standard</h3>
      <form data-form="standard">
        <label>A rule everyone follows <textarea name="text" rows="2" required></textarea></label>
        <button type="submit">Set</button>
      </form>
      <h3>Lessons</h3>
      ${lessons.join("") || `<p class="none">No lessons have been added to any role.</p>`}
      <p class="role">${busy ? `In progress: ${busy}. ` : ""}The Training Room's board shows each one.</p>`;
  },

  async agents() {
    const rooms = (office?.rooms || []).filter((room) => room.agents.length);
    const status = (agent) => agent.state === "blocked"
      ? `<span class="dot stuck">blocked</span>`
      : agent.online
      ? `<span class="dot on">working</span>`
      : `<span class="dot">idle</span>`;
    const count = rooms.reduce((sum, room) => sum + room.agents.length, 0);
    return `
      ${back}<h2>Agents</h2>
      <p class="role">${count} agents. Click one and the view follows them; drag the view to stop.</p>
      ${rooms.map((room) => `
        <h3>${escapeHtml(room.name)}</h3>
        <ul class="people">${room.agents.map((agent) => `
          <li><button type="button" data-do="track" data-id="${agent.id}">
            <span>${escapeHtml(agent.name)}${agent.task ? ` <span class="role">#${agent.task.id}</span>` : ""}</span>
            ${status(agent)}</button></li>`).join("")}
        </ul>`).join("") || `<p class="none">The office has not loaded yet.</p>`}`;
  },

  async agent({ id }) {
    const options = await get("/office/admin/options");
    const agent = (office?.rooms || []).flatMap((room) => room.agents).find((one) => one.id === Number(id));
    if (!agent) return `${back}<p class="none">That agent is not in the office.</p>`;
    const role = options.roles.find((one) => one.name === agent.role);
    return `
      ${back}<h2>${escapeHtml(agent.name)}</h2>${flash()}
      <p class="role">Runs on <b>${escapeHtml(agent.model)}</b>, ${agent.model_own ? "chosen for this agent" : "from its role"}.</p>
      <form data-form="model" data-id="${agent.id}">
        <label>Model <select name="model">
          <option value="">The role's own${role?.model ? ` (${escapeHtml(role.model)})` : ""}</option>
          ${options.models.map((model) => `<option ${agent.model_own && model === agent.model ? "selected" : ""}>${escapeHtml(model)}</option>`).join("")}
        </select></label>
        <button type="submit">Save</button>
      </form>
      <p class="role">Applies from this agent's next job. Conversation in Discord stays on the chat model. A bigger model costs more per job.</p>`;
  },

  async machine({ confirm } = {}) {
    const options = await get("/office/admin/options");
    const box = office?.factory?.machine;
    return `
      ${back}<h2>Machine share</h2>${flash()}
      ${box ? `<p class="role">${box.cores} cores, ${box.memory_gb} GB. Agents' runs may use ${box.allowed_cores} cores and ${box.allowed_memory_gb} GB.</p>` : ""}
      ${confirm ? `<div class="card confirm"><p>At 100% nothing is kept back for you while runs are going. Sure?</p>
        <button type="button" data-do="share" data-percent="100">Yes, use it all</button>
        <button type="button" data-go="machine">No</button></div>` : ""}
      <form data-form="machine">
        <label>Share agents may use: <output>${options.share}%</output>
          <input type="range" name="percent" min="10" max="100" step="5" value="${options.share}"></label>
        <button type="submit">Set</button>
      </form>
      <h3>Or exact amounts</h3>
      <form data-form="exact">
        <label>Cores <input type="number" name="cores" min="1" ${box ? `max="${box.cores}"` : ""} placeholder="leave empty to keep"></label>
        <label>Memory, GB <input type="number" name="memory" min="0.5" step="0.5" ${box ? `max="${box.memory_gb}"` : ""} placeholder="leave empty to keep"></label>
        <button type="submit">Set exactly</button>
      </form>
      <p class="role">Setting a share again clears exact amounts. The sandbox container's own limit (SANDBOX_CPUS, SANDBOX_MEMORY) still applies on top.</p>`;
  },

  async runs() {
    const factory = office?.factory || { running: [], queued: [] };
    const line = (job) => `${escapeHtml(job.name)} <span class="role">${escapeHtml(job.team)}, ${job.cores} cores, ${job.memory_gb} GB</span>`;
    const queued = factory.queued.map((job) => `
      <div class="card"><p><b>#${job.id}</b> ${line(job)}</p>
        <button type="button" data-do="run-first" data-id="${job.id}">Move to the front</button>
        <button type="button" data-do="run-cancel" data-id="${job.id}">Cancel</button></div>`);
    const running = factory.running.map((job) => `<div class="card"><p><b>#${job.id}</b> ${line(job)}</p></div>`);
    return `
      ${back}<h2>Runs</h2>${flash()}
      <h3>Waiting</h3>${queued.join("") || `<p class="none">Nothing is waiting.</p>`}
      <h3>Running</h3>${running.join("") || `<p class="none">Nothing is running.</p>`}
      <p class="role">A run that has started is left to finish.</p>`;
  },

  async info() {
    const help = await get("/office/help");
    return `
      ${back}<h2>What can I do here?</h2>
      <h3>In the office</h3>
      <ul class="plain">
        <li><b>The menu</b> (top left) holds everything: <b>Views</b> to change what you are looking at, <b>Actions</b> to change things.</li>
        <li><b>Actions</b>: send a request, answer questions, approve or send back work, drop or retry a blocked task.</li>
        <li><b>Notifications</b> (under Views): everything waiting for your yes, no or answer in one list, and what you have decided. The number on the menu button is how many wait.</li>
        <li><b>Rules of engagement</b> (under Views): everyone and the lines they contact each other along. Click a line to say what an agent checks before it asks, and how many questions a day are too many. <b>Flow</b> shows how a request and a question travel.</li>
        <li><b>Agents</b> (under Views): everyone in the office, a tile each. Click a tile to turn it over; sort and filter at the top.</li>
        <li><b>Click an agent</b>, then <b>Change model</b> to run that one agent on a different model, or <b>Follow</b>.</li>
        <li><b>People:</b> add someone else who will have agents of their own here, with a password and a rank. Their teams and Captain are given to them in the seed file.</li>
        <li><b>Teams:</b> add several teams with the same structure as one you have; rename, pause, remove or bring back a team; set how many agents it may have (up to 40: over 10 its room becomes a hall); delete a removed team, or a former agent, for good.</li>
        <li><b>Roles:</b> change which files a role may edit and which tools it has.</li>
        <li><b>Training:</b> see who is stuck and retrain them, report a mistake, set a standard, remove a lesson or a drill.</li>
        <li><b>Machine share:</b> how much of the machine agents' runs may use.</li>
        <li><b>Runs:</b> move a waiting run to the front, or cancel it.</li>
        <li><b>Right-click</b> an agent, a room, a crate or the factory gauge for the actions that fit it.</li>
        <li><b>Click</b> anything for its details. Click a room for its look.</li>
      </ul>
      <h3>In Discord</h3>
      <ul class="plain">
        <li>Just talk: ask for work, answer a question, "drop task 15", "you can use 80% of the laptop".</li>
        <li>Start with a Lead's name to talk to that Lead. <code>/leads</code> lists them.</li>
        <li>Start with the Architect's name to think a whole project through: it reads everything, changes nothing, and hands a plan to the Captain only when you say go. <code>/architect new</code> starts a fresh conversation.</li>
        <li><code>/inbox</code> what is waiting on you. <code>/status</code> how things stand.</li>
        <li><code>/approve 12</code>, <code>/reject 12 what to change</code>, <code>/cancel 12</code>, <code>/retry 12</code>, <code>/reassign 12 Ada</code>.</li>
        <li><code>/runs</code>, <code>/run first 3</code>, <code>/run cancel 3</code>, <code>/machine 80%</code>.</li>
        <li><code>/packages</code>, <code>/package approve 2</code>.</li>
        <li><code>/pause Team</code>, <code>/resume Team</code>, <code>/retire Team</code>, <code>/restore Team</code>, <code>/rename Team: New name</code>.</li>
        <li><code>/incident Ada: what went wrong</code>, <code>/standard a rule</code>, <code>/training</code>, <code>/lessons</code>.</li>
        <li><code>/help</code> lists everything.</li>
      </ul>
      <h3>When WorkForce changes itself</h3>
      <ul class="plain">
        <li>Try the change beside the real one first, from the WorkForce folder: <code>scripts/second-copy try &lt;pull request number&gt;</code>. It opens at port 8001 on a copy of your data, with no secrets and no agents.</li>
        <li>Merge it on GitHub, then <code>scripts/second-copy promote</code>: the database is backed up, and the old version comes back if the new one does not start.</li>
        <li>A project's <code>owner_only</code> files can be changed by no agent, only by you.</li>
      </ul>
      <h3>What costs tokens</h3>
      <ul class="plain">
        <li>Nothing runs by itself. Tokens are spent only on work and conversation you start.</li>
        <li>The daily brief, the daily binder sweep and training from agents' own mistakes are off. <code>/morning</code>, <code>/binder</code> and <code>/train</code> each run once, when you ask.</li>
        <li>To switch one on for good, add <code>WORKFORCE_BRIEF_DAILY=true</code>, <code>WORKFORCE_BINDER_DAILY=true</code> or <code>WORKFORCE_TRAINING_AUTO=true</code> to <code>workforce.env</code> and restart.</li>
      </ul>
      <h3>Every Discord command</h3>
      <pre class="help">${escapeHtml(help.chat)}</pre>
      <h3>In the terminal</h3>
      <p>From the WorkForce folder: <code>docker compose run --rm api workforce &lt;command&gt;</code>. Add <code>--help</code> to see a command's options.</p>
      <ul class="plain">
        ${help.terminal.map((entry) => `<li><code>${escapeHtml(entry.name)}</code> ${escapeHtml(entry.does)}</li>`).join("")}
      </ul>`;
  },
};

async function show(next) {
  view = next;
  closeMenu();
  try {
    body.innerHTML = await VIEWS[next.name](next);
  } catch {
    body.innerHTML = `${back}<p class="warn">Could not reach the server.</p>`;
  }
  notice = "";
  sheet.hidden = false;
}

function open(name, more = {}) {
  notice = "";
  return show({ name, ...more });
}

// ---------------------------------------------------------------- doing things
const ACTIONS = {
  lock: () => {
    remember("");
    notice = "Locked.";
    return show({ name: "home" });
  },
  approve: ({ id }) => send(`/office/admin/tasks/${id}/approve`, {}, () => `Task ${id} merged.`),
  retry: ({ id }) => send(`/tasks/${id}/retry`, {}, () => `Task ${id} is being tried again.`),
  "cancel-task": ({ id }) => send(`/tasks/${id}/cancel`, { text: "Dropped from the office" }, () => `Task ${id} dropped.`),
  pause: ({ id }) => send(`/office/admin/teams/${id}/pause`, {}, (reply) => `${reply.team} is paused.`),
  resume: ({ id }) => send(`/office/admin/teams/${id}/resume`, {}, (reply) => `${reply.team} is working again.`),
  rename: ({ id }) => show({ name: "teams", rename: id }),
  restore: ({ id }) => send(`/office/admin/teams/${id}/restore`, {}, (reply) => `${reply.team} is back.`),
  retire: ({ id, name }) => show({ name: "teams", confirm: {
    text: `Remove ${name}? Its unfinished tasks are cancelled and its room leaves the office. Nothing is deleted; it can be brought back.`,
    action: "retire-sure", data: { id } } }),
  "retire-sure": ({ id }) => {
    view = { name: "teams" };
    return send(`/office/admin/teams/${id}/retire`, {}, (reply) => `${reply.team} removed. ${reply.cancelled} tasks cancelled.`);
  },
  "member-remove": ({ id, name, team }) => show({ name: "teams", confirm: {
    text: `Remove ${name} from ${team}? Their history is kept.`,
    action: "member-remove-sure", data: { id, name } } }),
  "person-remove": ({ id, name }) => show({ name: "people", confirm: {
    text: `Remove ${name}? They can no longer sign in. Someone who still has teams or agents is not removed.`,
    action: "person-remove-sure", data: { id } } }),
  "person-remove-sure": ({ id }) => {
    view = { name: "people" };
    return send(`/office/admin/people/${id}/remove`, {}, (reply) => `${reply.name} removed.`);
  },
  "team-delete": ({ id, name, members }) => show({ name: "teams", confirm: {
    text: `Delete ${name} for good? ${agentCount(members)}, its tasks, questions, run records and notes all go. Drills the Coach wrote stay. This cannot be undone.`,
    typed: name, action: "team-delete-sure", data: { id } } }),
  "agent-delete": ({ id, name }) => show({ name: "teams", confirm: {
    text: `Delete ${name} for good? Their run records, questions, mistakes and notes all go. Work they finished stays with the team, as nobody's. Drills the Coach wrote stay. This cannot be undone.`,
    typed: name, action: "agent-delete-sure", data: { id } } }),
  "workspace-switch": ({ id, name }) => {
    setWorkspace(id, name);
    notice = `You are in ${name}. New requests, Notifications and the scorecard are its own.`;
    return show({ name: "workspaces" });
  },
  "workspace-edit": ({ id }) => show({ name: "workspaces", editing: id }),
  "flow-documenter": ({ team }) => {
    view = { name: "flow", team };
    return sendFor({
      path: `/office/admin/teams/${team}/flow/documenter`,
      payload: {},
      tell: (ok, reply) => {
        notice = ok
          ? `Done.${reply.hired ? ` ${reply.hired} joined the team.` : ""} The Documenter's step is in place, just before your sign-off. Its first task shows on the board as "Documenter for #…" when the next piece of work reaches it.`
          : reply;
        show({ name: "flow", team, fresh: ok ? "Documenter" : undefined });
      },
    });
  },
  "flow-move": ({ team, index, by }) => changeFlow(team, (steps) => {
    const from = Number(index);
    const to = from + Number(by);
    // Past the first or last step of a point, a step moves to the point before or after.
    const order = ["after_work", "after_qa", "before_signoff"];
    if (to < 0 || to >= steps.length || steps[to].at !== steps[from].at) {
      const point = order.indexOf(steps[from].at) + Number(by);
      if (point >= 0 && point < order.length) steps[from].at = order[point];
      return steps;
    }
    [steps[from], steps[to]] = [steps[to], steps[from]];
    return steps;
  }),
  "flow-remove": ({ team, index }) => changeFlow(team, (steps) => steps.filter((_, at) => at !== Number(index))),
  go: () => {
    view = { name: "stop" };
    return send("/office/admin/go", {}, () => "Everything is running again.");
  },
  "member-remove-sure": ({ id, name }) => {
    view = { name: "teams" };
    return send(`/office/admin/agents/${id}/remove`, {}, () => `${name} removed.`);
  },
  "copy-sure": ({ template, name, count, project }) => {
    view = { name: "teams" };
    return send("/office/admin/teams/copy",
      { template_id: Number(template), name, count: Number(count), project_id: Number(project) },
      (reply) => `Added ${reply.teams.join(", ")}. ${reply.note}`);
  },
  share: ({ percent }) => {
    view = { name: "machine" };
    return send("/office/admin/machine", { text: `${percent}%` }, (reply) => `Agents' runs may now use ${reply.share}% of the machine.`);
  },
  "drill-remove": ({ id, name }) => show({ name: "training", confirm: {
    text: `Remove the drill "${name}"? Nobody will be asked to take it again. Past results are kept.`,
    action: "drill-remove-sure", data: { id } } }),
  "drill-remove-sure": ({ id }) => {
    view = { name: "training" };
    return send(`/office/admin/training/drills/${id}/remove`, {}, (reply) => `Removed the drill "${reply.drill}".`);
  },
  "lesson-remove": ({ id }) => send(`/office/admin/training/lessons/${id}/remove`, {}, () => "Lesson removed."),
  "standard-sure": ({ text }) => {
    view = { name: "training" };
    return send("/office/admin/training/standard", { text }, () => "Passed to the Coach. One agent per role will retrain.");
  },
  track: ({ id }) => {
    dispatchEvent(new CustomEvent("office:track", { detail: { id: Number(id) } }));
    sheet.hidden = true;
  },
  "run-first": ({ id }) => send(`/office/admin/runs/${id}/first`, {}, () => `Run ${id} goes next.`),
  "run-cancel": ({ id }) => send(`/office/admin/runs/${id}/cancel`, {}, () => `Run ${id} cancelled.`),
};

const agentCount = (count) => (Number(count) === 1 ? "Its 1 agent" : `Its ${count} agents`);

/** Change a team's flow: read it, change the list of steps, save it, show it again. */
async function changeFlow(team, change) {
  view = { name: "flow", team };
  const now = await get(`/office/teams/${team}/flow`);
  const steps = change(now.steps.map(({ id, role, at, does }) => ({ id, role, at, does })));
  return send(`/office/admin/teams/${team}/flow`, { steps }, () => "Flow saved.");
}

/** The name typed to confirm a deletion, exactly as asked for. */
function typedRight(form) {
  const field = form.elements.typed;
  if (field.value.trim() === field.dataset.want) return true;
  notice = "The name did not match, so nothing was deleted.";
  return false;
}

const FORMS = {
  password: async (data) => {
    const response = await fetch("/office/admin/unlock", { method: "POST", headers: { [HEADER]: data.get("password") } });
    const change = pending;
    if (response.status === 403) {
      const reply = await response.json();
      pending = null;
      body.innerHTML = `${back}<h2>No password is set</h2><p>${escapeHtml(reply.detail)}</p>`;
      return;
    }
    if (!response.ok) return askPassword(change, "That password was not right.");
    remember(data.get("password"));
    const who = await response.json().catch(() => null);
    if (who?.person) announce({ person: who.person, host: who.host });
    pending = null;
    if (change?.outside) {
      sheet.hidden = true;
      return sendFor(change);
    }
    return change ? send(change.path, change.payload, change.done) : show({ name: "home" });
  },
  request: (data) => {
    const text = data.get("text").trim();
    const team = data.get("to");
    return team
      ? send("/briefs", { team_id: Number(team), text }, () => "Sent to the team's Lead.")
      : send("/directives", { text }, () => "Sent to the Captain.");
  },
  "person-add": (data) => {
    view = { name: "people" };
    return send("/office/admin/people",
      { name: data.get("name"), password: data.get("password"), rank: Number(data.get("rank")) || 0 },
      (reply) => `${reply.name} added.`);
  },
  "person-password": (data, form) => {
    view = { name: "people" };
    return send(`/office/admin/people/${form.dataset.id}/password`, { text: data.get("text") },
      (reply) => `${reply.name} has a new password. The old one no longer works.`);
  },
  "person-rank": (data, form) => {
    view = { name: "people" };
    return send(`/office/admin/people/${form.dataset.id}/rank`, { rank: Number(data.get("rank")) || 0 },
      (reply) => `${reply.name} is now rank ${reply.rank}.`);
  },
  rename: (data, form) => {
    view = { name: "teams" };
    return send(`/office/admin/teams/${form.dataset.id}/rename`, { text: data.get("text") }, (reply) => `The room is now called ${reply.team}.`);
  },
  "flow-add": (data, form) => changeFlow(form.dataset.team, (steps) => [
    ...steps,
    { role: data.get("role"), at: form.dataset.at, does: data.get("does").trim() },
  ]),
  stop: (data) => {
    view = { name: "stop" };
    return send("/office/admin/stop", { text: data.get("text").trim() }, () => "Stopped. Nothing new starts until you start it again.");
  },
  "workspace-new": (data) => {
    view = { name: "workspaces" };
    const team = data.get("team").trim();
    return send("/office/admin/workspaces", {
      name: data.get("name").trim(),
      credential: data.get("credential").trim(),
      monthly_cap_usd: Number(data.get("monthly")) || 0,
      daily_cap_usd: Number(data.get("daily")) || 0,
      discord_channel: data.get("channel").trim(),
      captain_name: data.get("captain").trim(),
      team_name: team,
      template_id: team ? Number(data.get("template")) : null,
      project_id: team ? Number(data.get("project")) : null,
    }, (reply) => `${reply.name} is made, with ${reply.captain} as Captain${reply.team ? ` and the team ${reply.team}` : ""}.`
      + (reply.key_present ? "" : " It does no work until its key is in workforce.env."));
  },
  "workspace-settings": (data, form) => {
    view = { name: "workspaces" };
    const payload = {
      monthly_cap_usd: Number(data.get("monthly")) || 0,
      daily_cap_usd: Number(data.get("daily")) || 0,
      discord_channel: data.get("channel").trim(),
    };
    if (data.has("credential")) payload.credential = data.get("credential").trim();
    payload.name = data.get("name").trim();
    return send(`/office/admin/workspaces/${form.dataset.id}/settings`, payload, (reply) => {
      // Renamed while you are in it: the menu and the header use the new name.
      const id = form.dataset.id === "0" ? "" : form.dataset.id;
      if (id === currentWorkspace()) {
        dispatchEvent(new CustomEvent("office:workspace", { detail: { id, name: reply.name } }));
      }
      return `${reply.name} saved.`;
    });
  },
  "team-delete-sure": (data, form) => {
    view = { name: "teams" };
    if (!typedRight(form)) return show({ name: "teams" });
    return send(`/office/admin/teams/${form.dataset.id}/delete`, {},
      (reply) => `${reply.team} and ${agentCount(reply.agents).toLowerCase()} are gone for good.`);
  },
  "agent-delete-sure": (data, form) => {
    view = { name: "teams" };
    if (!typedRight(form)) return show({ name: "teams" });
    return send(`/office/admin/agents/${form.dataset.id}/delete`, {}, (reply) => `${reply.name} is gone for good.`);
  },
  "team-size": (data, form) => {
    view = { name: "teams" };
    return send(`/office/admin/teams/${form.dataset.id}/size`, { size: Number(data.get("size")) },
      (reply) => `${reply.team} may now have up to ${reply.size} agents${reply.size > ROOM_DESKS ? `. Its room becomes a hall once it has more than ${ROOM_DESKS}` : ""}.`);
  },
  "add-member": (data, form) => {
    view = { name: "teams" };
    return send(`/office/admin/teams/${form.dataset.id}/members`,
      { role_id: Number(data.get("role")) }, (reply) => `${reply.shown} joined ${reply.team}.`);
  },
  answer: (data, form) => send(`/questions/${form.dataset.id}/answer`, { text: data.get("text").trim() }, () => "Answer sent."),
  changes: (data, form) => {
    const text = data.get("text").trim();
    if (!text) {
      notice = "Say what to change first.";
      return show(view);
    }
    return send(`/tasks/${form.dataset.id}/request-changes`, { text }, () => `Task ${form.dataset.id} sent back.`);
  },
  copy: (data, form) => {
    const chosen = form.elements.template.selectedOptions[0];
    const name = data.get("name").trim();
    if (!name) {
      notice = "Please give the new team a name.";
      return show({ name: "teams" });
    }
    const count = Number(data.get("count"));
    const agents = count * Number(chosen.dataset.members);
    return show({ name: "teams", confirm: {
      text: `Add "${name}"${count > 1 ? ` and ${count - 1} more` : ""} (${agents} agents) like ${chosen.dataset.name}? They cost nothing until they are given work.`,
      action: "copy-sure", data: { template: data.get("template"), name, count, project: data.get("project") } } });
  },
  role: (data, form) => send(`/office/admin/roles/${form.dataset.id}`, {
    write_scope: data.get("scope").split("\n").map((line) => line.trim()).filter(Boolean),
    allowed_tools: data.getAll("tool"),
  }, (reply) => `${reply.name} saved.`),
  retrain: (data, form) => send(`/office/admin/training/retrain/${form.dataset.id}`,
    { text: data.get("text").trim() }, (reply) => `${reply.who} will take the drill again.`),
  mistake: (data) => send("/office/admin/training/incident",
    { role: data.get("role"), text: data.get("text").trim() }, () => "Sent to the Coach."),
  standard: (data) => show({ name: "training", confirm: {
    text: "Set this standard? One agent in each role retrains on it, a few cents per role.",
    action: "standard-sure", data: { text: data.get("text").trim() } } }),
  model: (data, form) => send(`/office/admin/agents/${form.dataset.id}/model`,
    { text: data.get("model") }, (reply) => `${reply.who} now runs on ${reply.model}.`),
  exact: (data) => {
    const words = [data.get("cores") && `${data.get("cores")} cores`, data.get("memory") && `${data.get("memory")} GB`].filter(Boolean).join(" ");
    if (!words) {
      notice = "Give a number of cores, memory, or both.";
      return show(view);
    }
    return send("/office/admin/machine", { text: words }, (reply) => `Agents' runs may now use ${reply.cores} cores and ${reply.memory_gb} GB.`);
  },
  machine: (data) => {
    const percent = Number(data.get("percent"));
    return percent >= 100 ? show({ name: "machine", confirm: true }) : ACTIONS.share({ percent });
  },
};

sheet.addEventListener("click", (event) => {
  if (event.target.closest("#admin-close")) return (sheet.hidden = true);
  const flowOf = event.target.closest("[data-go-flow]");
  if (flowOf) return open("flow", { team: flowOf.dataset.goFlow });
  const go = event.target.closest("[data-go]");
  if (go) return open(go.dataset.go);
  const act = event.target.closest("[data-do]");
  if (act) return ACTIONS[act.dataset.do]({ ...act.dataset });
});
sheet.addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.target;
  FORMS[form.dataset.form](new FormData(form), form);
});
sheet.addEventListener("change", (event) => {
  if (event.target.dataset.pick === "role") open("roles", { role: event.target.value });
  if (event.target.name === "template" && event.target.form?.dataset.form === "copy") {
    event.target.form.elements.name.placeholder = event.target.selectedOptions[0].dataset.name;
  }
});
sheet.addEventListener("input", (event) => {
  const output = event.target.type === "range" && event.target.parentElement.querySelector("output");
  if (output) output.textContent = `${event.target.value}%`;
});

document.getElementById("side").addEventListener("click", (event) => {
  const button = event.target.closest("[data-admin]");
  if (!button) return;
  // Signing in changes nothing: it only tells the office whose things to show.
  if (button.dataset.admin === "signin") return askPassword(null);
  open(button.dataset.admin);
});

// ---------------------------------------------------------------- right-click menu
function closeMenu() {
  menu.hidden = true;
}

function menuFor({ kind, id }) {
  const rooms = office?.rooms || [];
  const details = { label: "Details", run: () => dispatchEvent(new CustomEvent("office:select", { detail: { kind, id } })) };
  const forTeam = (room) => (typeof room?.id === "number"
    ? [
        { label: `New request for ${room.name}`, run: () => open("request", { team: room.id }) },
        { label: room.paused ? "Resume this team" : "Pause this team", run: () => ACTIONS[room.paused ? "resume" : "pause"]({ id: room.id }) },
        { label: "Rename this room", run: () => ACTIONS.rename({ id: room.id }) },
        { label: "Remove this team", run: () => ACTIONS.retire({ id: room.id, name: room.name }) },
      ]
    : [{ label: "New request to the Captain", run: () => open("request") }]);
  if (kind === "agent") {
    const room = rooms.find((candidate) => candidate.agents.some((agent) => agent.id === id));
    const agent = room?.agents.find((candidate) => candidate.id === id);
    if (room?.id === "training") return [{ label: "Training", run: () => open("training") }, details];
    return [
      ...forTeam(room),
      { label: "Follow", run: () => ACTIONS.track({ id }) },
      { label: "Change model", run: () => open("agent", { id }) },
      { label: "Report a mistake", run: () => open("training", { role: agent?.role }) },
      { label: "Roles and limits", run: () => open("roles") },
      details,
    ];
  }
  if (kind === "room" || kind === "board") {
    const room = rooms.find((candidate) => candidate.id === id);
    if (id === "training") return [{ label: "Training", run: () => open("training") }, details];
    return [...forTeam(room), { label: "Waiting on you", run: () => open("waiting") }, details];
  }
  if (kind === "run") {
    const waiting = (office?.factory?.queued || []).some((job) => job.id === id);
    return [
      ...(waiting
        ? [{ label: "Move to the front", run: () => ACTIONS["run-first"]({ id }) },
           { label: "Cancel this run", run: () => ACTIONS["run-cancel"]({ id }) }]
        : []),
      { label: "All runs", run: () => open("runs") },
      details,
    ];
  }
  return [
    { label: "Machine share", run: () => open("machine") },
    { label: "All runs", run: () => open("runs") },
    details,
  ];
}

let items = [];
addEventListener("office:menu", (event) => {
  items = menuFor(event.detail);
  menu.innerHTML = items.map((item, index) => `<button type="button" role="menuitem" data-item="${index}">${escapeHtml(item.label)}</button>`).join("");
  menu.hidden = false;
  const { width, height } = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(event.detail.x, innerWidth - width - 8)}px`;
  menu.style.top = `${Math.min(event.detail.y, innerHeight - height - 8)}px`;
  menu.querySelector("button").focus();
});
menu.addEventListener("click", (event) => {
  const button = event.target.closest("[data-item]");
  if (!button) return;
  const item = items[Number(button.dataset.item)];
  closeMenu();
  view = { name: "home" };
  item.run();
});
addEventListener("pointerdown", (event) => !menu.contains(event.target) && closeMenu());
addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  closeMenu();
  sheet.hidden = true;
});
