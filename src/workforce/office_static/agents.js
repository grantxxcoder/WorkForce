// The Agents view: everyone in the office, a tile each. Click a tile to turn it over.
import { HATTED, lookOf } from "./looks.js";

const view = document.getElementById("agents-view");
const grid = document.getElementById("agents-grid");
const count = document.getElementById("agents-count");
const controls = {
  find: document.getElementById("agents-find"),
  sort: document.getElementById("agents-sort"),
  owner: document.getElementById("agents-owner"),
  team: document.getElementById("agents-team"),
  project: document.getElementById("agents-project"),
  state: document.getElementById("agents-state"),
};
const REFRESH_MS = 7000;
const NONE = "No project";
const STATE_ORDER = ["working", "blocked", "idle"];
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let agents = [];
let drawn = "";
let timer = null;
const turned = new Set(); // ids of the tiles showing their back

const money = (usd) => `$${usd.toFixed(2)}`;

// ---------------------------------------------------------------- portraits
// A portrait shows the agent as it looks in the office: the role's shirt and hair (see
// looks.js), and what that kind of job wears there (the Captain's cap, a Lead's band,
// the Archivist's glasses).
const HAIR = {
  short: (c) => `<path d="M19 27c0-10 6-16 13-16s13 6 13 16c-3-6-7-8-13-8s-10 2-13 8z" fill="${c}"/>`, // short
  parting: (c) => `<path d="M19 28c-1-12 6-18 14-17 8 0 13 6 12 17-2-7-5-10-9-10-6 2-12 3-17 10z" fill="${c}"/>`, // side parting
  bun: (c) => `<circle cx="32" cy="10" r="5" fill="${c}"/><path d="M19 27c0-10 6-15 13-15s13 5 13 15c-3-5-7-7-13-7s-10 2-13 7z" fill="${c}"/>`, // a bun
  long: (c) => `<path d="M18 34c-3-14 4-23 14-23s17 9 14 23c-1-9-3-14-14-14s-13 5-14 14z" fill="${c}"/>`, // long
  spiky: (c) => `<path d="M20 24c2-9 7-12 12-12s10 3 12 12c-4-3-8-4-12-4s-8 1-12 4z" fill="${c}"/><path d="M22 19l3-6 3 5 4-7 4 7 3-5 3 6z" fill="${c}"/>`, // spiky
};
const WORN = {
  captain: `<path d="M20 22c0-8 5-12 12-12s12 4 12 12z" fill="#ffffff"/><rect x="18" y="21" width="28" height="4" rx="2" fill="#1c2333"/>`,
  coach: `<path d="M20 22c0-8 5-12 12-12s12 4 12 12z" fill="#ff4d3d"/><rect x="18" y="21" width="30" height="4" rx="2" fill="#ff4d3d"/><circle cx="32" cy="50" r="2.6" fill="#ffd166"/>`,
  archivist: `<rect x="18" y="19" width="28" height="4" rx="2" fill="#5a6048"/><g fill="none" stroke="#2a2e23" stroke-width="1.6"><circle cx="27" cy="30" r="4"/><circle cx="37" cy="30" r="4"/><path d="M31 30h2"/></g>`,
  lead: `<rect x="19" y="20" width="26" height="4" rx="2" fill="#ffd166"/>`,
  architect: `<path d="M44 16l4 2-9 16-4 1 0-4z" fill="#ffd43b" stroke="#1c2333" stroke-width="1"/>`, // a pencil behind the ear
};

// What a hat chosen in the Studio looks like on a portrait. A cap or beanie hides the hair.
const HATS_DRAWN = {
  cap: (shirt) => `<path d="M20 22c0-8 5-12 12-12s12 4 12 12z" fill="${shirt}"/><rect x="18" y="21" width="28" height="4" rx="2" fill="#1c2333"/>`,
  beanie: (shirt) => `<path d="M19 25c0-9 6-15 13-15s13 6 13 15z" fill="${shirt}"/><rect x="19" y="22" width="26" height="4" rx="2" fill="#1c2333"/><circle cx="32" cy="10" r="2.5" fill="#ffffff"/>`,
  headset: () => `<path d="M18 30c0-11 6-17 14-17s14 6 14 17" fill="none" stroke="#1c2333" stroke-width="2.4"/><rect x="15" y="27" width="5" height="8" rx="2" fill="#1c2333"/><rect x="44" y="27" width="5" height="8" rx="2" fill="#1c2333"/><path d="M17 34c2 5 6 7 10 7" fill="none" stroke="#1c2333" stroke-width="1.6"/>`,
};
const GLASSES = `<g fill="none" stroke="#1c2333" stroke-width="1.6"><circle cx="27" cy="30" r="4"/><circle cx="37" cy="30" r="4"/><path d="M31 30h2"/></g>`;

/** An agent's portrait, as SVG: the same look as in the office. Also used by the Studio. */
export function portrait(agent, look = lookOf(agent.role)) {
  const shirt = look.shirt;
  const hatted = HATTED.includes(agent.kind);
  const hat = hatted ? "none" : look.hat || "none";
  const hair = hat === "cap" || hat === "beanie" || hatted ? "" : HAIR[look.style](look.hair);
  return `
    <svg class="portrait" viewBox="0 0 64 64" aria-hidden="true">
      <circle cx="32" cy="32" r="32" fill="${shirt}" opacity="0.16"/>
      <path d="M10 64c0-13 9-20 22-20s22 7 22 20z" fill="${shirt}"/>
      <rect x="28" y="38" width="8" height="8" fill="${look.skin}" opacity="0.85"/>
      <circle cx="32" cy="28" r="13" fill="${look.skin}"/>
      ${hair}
      <circle cx="27" cy="30" r="1.5" fill="#1c2333"/><circle cx="37" cy="30" r="1.5" fill="#1c2333"/>
      <path d="M28 35c2 2 6 2 8 0" fill="none" stroke="#1c2333" stroke-width="1.4" stroke-linecap="round"/>
      ${HATS_DRAWN[hat] ? HATS_DRAWN[hat](shirt) : ""}
      ${look.glasses && agent.kind !== "archivist" ? GLASSES : ""}
      ${WORN[agent.kind] || ""}
    </svg>`;
}
const STATE_WORDS = { working: "Working", blocked: "Blocked", idle: "Idle" };

function ago(iso) {
  if (!iso) return "never";
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / (60 * 24))} d ago`;
}

/** What each sort groups by, and the heading shown above the group. */
const GROUPS = {
  owner: (agent) => agent.owner,
  team: (agent) => agent.team,
  project: (agent) => agent.project || NONE,
  role: (agent) => agent.role,
  state: (agent) => agent.state,
  model: (agent) => agent.model,
  name: () => "",
};

function chosen() {
  const text = controls.find.value.trim().toLowerCase();
  const kept = agents.filter((agent) =>
    (!controls.owner.value || agent.owner === controls.owner.value)
    && (!controls.team.value || agent.team === controls.team.value)
    && (!controls.project.value || (agent.project || NONE) === controls.project.value)
    && (!controls.state.value || agent.state === controls.state.value)
    && (!text || `${agent.name} ${agent.role} ${agent.team}`.toLowerCase().includes(text)));
  const key = GROUPS[controls.sort.value];
  const rank = (agent) => (controls.sort.value === "state" ? STATE_ORDER.indexOf(agent.state) : key(agent));
  return kept.sort((a, b) => {
    const [left, right] = [rank(a), rank(b)];
    if (left !== right) return left < right ? -1 : 1;
    return a.name.localeCompare(b.name);
  });
}

function fill(select, values, all) {
  const before = select.value;
  select.innerHTML = `<option value="">${all}</option>`
    + values.map((value) => `<option>${escapeHtml(value)}</option>`).join("");
  select.value = values.includes(before) ? before : "";
}

const row = (label, value) => `<dt>${label}</dt><dd>${value}</dd>`;

function tile(agent) {
  const task = agent.task ? `#${agent.task.id} ${escapeHtml(agent.task.title)}` : "None";
  const status = agent.state === "working" && agent.doing ? `Working: ${escapeHtml(agent.doing)}` : STATE_WORDS[agent.state];
  const fitness = agent.fitness ? `${agent.fitness.passed} of ${agent.fitness.total} drills passed` : "Not tested yet";
  const scope = agent.write_scope.length ? agent.write_scope.map(escapeHtml).join(", ") : "Nothing";
  const tools = agent.tools.length ? agent.tools.map(escapeHtml).join(", ") : "None";
  const flipped = turned.has(agent.id);
  return `
    <article class="tile ${agent.state}${flipped ? " turned" : ""}" data-id="${agent.id}" tabindex="0"
        role="button" aria-pressed="${flipped}" aria-label="${escapeHtml(agent.name)}, ${escapeHtml(agent.role)}, ${escapeHtml(agent.team)}">
      <div class="inner">
        <div class="front">
          <span class="dot">${agent.online ? "ONLINE" : agent.state === "blocked" ? "BLOCKED" : "OFFLINE"}</span>
          ${portrait(agent)}
          <h3>${escapeHtml(agent.name)}</h3>
          <p class="role">${escapeHtml(agent.role)}</p>
          <p class="team">${escapeHtml(agent.team)}</p>
          <p class="whose">${escapeHtml(agent.owner)}'s</p>
        </div>
        <div class="back">
          <dl>
            ${row("Task", task)}
            ${row("Status", status)}
            ${row("Model", escapeHtml(agent.model))}
            ${row("Tools", tools + (agent.internet ? ", internet" : ""))}
            ${row("May change", scope)}
            ${row("Spent, 7 days", money(agent.spend_week_usd))}
            ${row("Fitness", fitness)}
            ${row("Last active", ago(agent.last_active))}
          </dl>
          <p class="links">
            <button type="button" data-find="${agent.id}">Find in office</button>
            <button type="button" data-model="${agent.id}">Change model</button>
          </p>
        </div>
      </div>
    </article>`;
}

function draw() {
  const list = chosen();
  const key = GROUPS[controls.sort.value];
  let heading = null;
  let html = "";
  for (const agent of list) {
    const group = key(agent);
    if (group !== heading) {
      heading = group;
      const size = list.filter((other) => key(other) === group).length;
      if (group) html += `<h3 class="group">${escapeHtml(group)} <span>${size}</span></h3>`;
    }
    html += tile(agent);
  }
  if (!list.length) html = `<p class="none">Nobody matches.</p>`;
  count.textContent = list.length === agents.length ? `${agents.length}` : `${list.length} of ${agents.length}`;
  if (html === drawn) return; // nothing changed: leave the tiles (and a turning one) alone
  drawn = html;
  grid.innerHTML = html;
}

async function load() {
  try {
    const response = await fetch("/office/agents", { cache: "no-store" });
    if (!response.ok) return;
    agents = (await response.json()).agents;
  } catch {
    return; // the office view already says when the server is out of reach
  }
  const unique = (pick) => [...new Set(agents.map(pick))].sort();
  const owners = unique((agent) => agent.owner);
  fill(controls.owner, owners, "All");
  // With one person in the office there is nothing to choose between.
  controls.owner.parentElement.hidden = owners.length < 2;
  view.classList.toggle("shared", owners.length > 1);
  fill(controls.team, unique((agent) => agent.team), "All");
  fill(controls.project, unique((agent) => agent.project || NONE), "All");
  draw();
}

addEventListener("office:view", (event) => {
  clearInterval(timer);
  timer = null;
  if (event.detail.name !== "agents") return;
  load();
  timer = setInterval(load, REFRESH_MS);
});

for (const control of Object.values(controls)) control.addEventListener("input", draw);

function turn(card) {
  const id = Number(card.dataset.id);
  const now = !turned.has(id);
  if (now) turned.add(id);
  else turned.delete(id);
  card.classList.toggle("turned", now);
  card.setAttribute("aria-pressed", String(now));
  drawn = ""; // the tiles no longer match what was last drawn
}

grid.addEventListener("click", (event) => {
  const find = event.target.closest("[data-find]");
  if (find) return dispatchEvent(new CustomEvent("office:track", { detail: { id: Number(find.dataset.find) } }));
  const model = event.target.closest("[data-model]");
  if (model) return dispatchEvent(new CustomEvent("office:model", { detail: { id: Number(model.dataset.model) } }));
  const card = event.target.closest(".tile");
  if (card) turn(card);
});
grid.addEventListener("keydown", (event) => {
  if ((event.key === "Enter" || event.key === " ") && event.target.classList.contains("tile")) {
    event.preventDefault();
    turn(event.target);
  }
});
