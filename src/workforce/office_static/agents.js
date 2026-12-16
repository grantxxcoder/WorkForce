// The Agents view: everyone in the office, a tile each. Click a tile to turn it over.
const view = document.getElementById("agents-view");
const grid = document.getElementById("agents-grid");
const count = document.getElementById("agents-count");
const controls = {
  find: document.getElementById("agents-find"),
  sort: document.getElementById("agents-sort"),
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
    (!controls.team.value || agent.team === controls.team.value)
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
          <h3>${escapeHtml(agent.name)}</h3>
          <p class="role">${escapeHtml(agent.role)}</p>
          <p class="team">${escapeHtml(agent.team)}</p>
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
