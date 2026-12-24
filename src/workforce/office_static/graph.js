// The Rules of engagement view: everyone, the lines they contact each other along, and
// the rule on each line. The picture is drawn as SVG and arranges itself; you can move
// around it, zoom, drag people, and click a line to set its rule.
import { lookOf } from "./looks.js";

const view = document.getElementById("graph-view");
const stage = document.getElementById("graph-stage");
const svg = document.getElementById("graph-svg");
const world = document.getElementById("graph-world");
const edgeLayer = document.getElementById("graph-edges");
const nodeLayer = document.getElementById("graph-nodes");
const panel = document.getElementById("graph-panel");
const flow = document.getElementById("graph-flow");
const help = document.getElementById("graph-help");
const teamPick = document.getElementById("graph-team");
const projectPick = document.getElementById("graph-project");
const tabs = view.querySelector(".tabs");
const SVG = "http://www.w3.org/2000/svg";
const RADIUS = 20;
const SLOT = 135; // room for one person and its name, side by side
const LEVEL_GAP = 170; // the owner at the top, then each level of the chain below
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let data = null;
let nodes = new Map(); // id -> { ...node, x, y, vx, vy, el, fixed }
let edges = []; // { ...edge, a, b, el, hit, label }
let heat = 0; // how much the layout still wants to move
let selected = null; // { kind: "node" | "edge", id }
let tab = "graph";
const camera = { x: 0, y: 0, k: 1 };
const want = { x: 0, y: 0, k: 1 }; // where the camera is gliding to
let frame = null;

// ---------------------------------------------------------------- loading
async function load(keep = true) {
  let fresh;
  try {
    const response = await fetch("/office/graph", { cache: "no-store" });
    if (!response.ok) return;
    fresh = await response.json();
  } catch {
    return; // the office view already says when the server is out of reach
  }
  const old = keep ? nodes : new Map();
  data = fresh;
  build(old);
  fill(teamPick, data.teams);
  fill(projectPick, data.projects);
  dim();
  if (!old.size) fit(true);
  if (selected) show(selected);
  drawFlow();
  wake(old.size ? 0.3 : 1);
}

function fill(select, values) {
  const before = select.value;
  select.innerHTML = `<option value="">All</option>`
    + values.map((value) => `<option>${escapeHtml(value)}</option>`).join("");
  select.value = values.includes(before) ? before : "";
}

const el = (name, attributes = {}) => {
  const made = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) made.setAttribute(key, value);
  return made;
};

const initials = (node) => (node.id === "owner" ? "You"
  : node.label.split(/[\s(]+/).filter(Boolean).slice(0, 2).map((word) => word[0]).join("").toUpperCase());

/** A first place for everyone: each under the one it asks, so no lines cross. */
function firstPlaces() {
  const under = new Map();
  for (const edge of data.edges) under.set(edge.to, [...(under.get(edge.to) || []), edge.from]);
  const places = new Map();
  let slot = 0;
  const place = (id) => {
    const below = (under.get(id) || []).map(place);
    const x = below.length ? (below[0] + below.at(-1)) / 2 : slot++ * SLOT;
    places.set(id, x);
    return x;
  };
  // Everyone at the top (you, and anyone else with a Captain here) heads a tree of their own.
  const asks = new Set(data.edges.map((edge) => edge.from));
  const tops = data.nodes.filter((node) => !asks.has(node.id)).map((node) => place(node.id));
  const middle = (Math.min(...tops) + Math.max(...tops)) / 2;
  for (const [id, x] of places) places.set(id, x - middle);
  return places;
}

function build(old) {
  edgeLayer.replaceChildren();
  nodeLayer.replaceChildren();
  const places = firstPlaces();
  nodes = new Map();
  for (const node of data.nodes) {
    const was = old.get(node.id);
    const group = el("g", { class: `node ${node.kind}`, tabindex: 0, "data-node": node.id });
    const colour = node.kind === "owner" ? "#e8ecf4" : lookOf(node.role).shirt;
    group.append(
      el("circle", { r: RADIUS, fill: colour }),
      Object.assign(el("text", { class: "mark", dy: 5 }), { textContent: initials(node) }),
      Object.assign(el("text", { class: "name", dy: RADIUS + 16 }),
        { textContent: node.id === "owner" ? "" : node.label }),
      Object.assign(el("text", { class: "sub", dy: RADIUS + 31 }), { textContent: node.team || "" }),
    );
    nodeLayer.append(group);
    nodes.set(node.id, {
      ...node,
      // A first place by level, so the picture opens tidy and then settles.
      x: was ? was.x : places.get(node.id) ?? 0,
      y: was ? was.y : node.level * LEVEL_GAP,
      vx: 0, vy: 0, fixed: was ? was.fixed : false, el: group,
    });
  }
  edges = data.edges.map((edge) => {
    const line = el("line", { class: "edge", "marker-end": "url(#arrow)" });
    const hit = el("line", { class: "hit", "data-edge": edge.from });
    const label = el("text", { class: "about" });
    edgeLayer.append(line, hit, label);
    return { ...edge, a: nodes.get(edge.from), b: nodes.get(edge.to), el: line, hit, label };
  }).filter((edge) => edge.a && edge.b);
  for (const edge of edges) {
    edge.el.classList.toggle("ruled", Boolean(edge.rule));
    edge.el.classList.toggle("noisy", edge.noisy);
    edge.el.style.strokeWidth = 1.5 + Math.min(4, edge.week / 4);
    edge.label.textContent = [edge.rule ? ruleWords(edge.rule) : "", edge.today ? `${edge.today} today` : ""]
      .filter(Boolean).join(" · ");
  }
}

function ruleWords(rule) {
  const parts = [];
  if (rule.check_first.length) parts.push(`checks ${rule.check_first.length} first`);
  if (rule.guidance) parts.push("has guidance");
  if (rule.per_day) parts.push(`${rule.per_day} a day`);
  return parts.join(", ") || "rule";
}

// ---------------------------------------------------------------- layout
/** One step of the arranging: people push apart, lines pull together, levels hold. */
function settle() {
  const list = [...nodes.values()];
  for (let i = 0; i < list.length; i += 1) {
    for (let j = i + 1; j < list.length; j += 1) {
      const [a, b] = [list[i], list[j]];
      let dx = b.x - a.x;
      let dy = b.y - a.y;
      const distance = Math.max(12, Math.hypot(dx, dy));
      // Side by side on one level: far enough apart that their names do not run together.
      if (a.level === b.level && Math.abs(dx) < SLOT) {
        const apart = (SLOT - Math.abs(dx)) * 0.03 * (dx < 0 ? -1 : 1);
        a.vx -= apart; b.vx += apart;
      }
      if (distance > 420) continue;
      // Teammates stand a little closer than strangers.
      const push = (a.team && a.team === b.team ? 2600 : 5200) / (distance * distance);
      dx /= distance;
      dy /= distance;
      a.vx -= dx * push; a.vy -= dy * push;
      b.vx += dx * push; b.vy += dy * push;
    }
  }
  for (const { a, b } of edges) {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const distance = Math.max(1, Math.hypot(dx, dy));
    const pull = (distance - LEVEL_GAP) * 0.012;
    a.vx += (dx / distance) * pull; a.vy += (dy / distance) * pull;
    b.vx -= (dx / distance) * pull; b.vy -= (dy / distance) * pull;
  }
  for (const node of list) {
    node.vy += (node.level * LEVEL_GAP - node.y) * 0.06; // each level keeps its height
    node.vx += -node.x * 0.004;
    if (node.fixed) {
      node.vx = 0; node.vy = 0;
      continue;
    }
    node.vx *= 0.82; node.vy *= 0.82;
    node.x += node.vx * heat;
    node.y += node.vy * heat;
  }
  heat *= 0.985;
}

function wake(amount = 0.6) {
  heat = Math.max(heat, amount);
  if (frame === null) frame = requestAnimationFrame(tick);
}

function tick() {
  frame = null;
  if (view.hidden) return;
  if (heat > 0.02) settle();
  // The camera glides to where it was sent.
  camera.x += (want.x - camera.x) * 0.25;
  camera.y += (want.y - camera.y) * 0.25;
  camera.k += (want.k - camera.k) * 0.25;
  paint();
  const gliding = Math.abs(want.k - camera.k) > 0.001
    || Math.abs(want.x - camera.x) > 0.3 || Math.abs(want.y - camera.y) > 0.3;
  if (heat > 0.02 || gliding || dragging) frame = requestAnimationFrame(tick);
}

function paint() {
  world.setAttribute("transform", `translate(${camera.x} ${camera.y}) scale(${camera.k})`);
  // How much is written depends on how close you are.
  svg.classList.toggle("far", camera.k < 0.55);
  svg.classList.toggle("near", camera.k > 1.25);
  for (const node of nodes.values()) node.el.setAttribute("transform", `translate(${node.x} ${node.y})`);
  for (const edge of edges) {
    const { a, b } = edge;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const distance = Math.max(1, Math.hypot(dx, dy));
    const [ux, uy] = [dx / distance, dy / distance];
    const ends = { x1: a.x + ux * RADIUS, y1: a.y + uy * RADIUS, x2: b.x - ux * (RADIUS + 3), y2: b.y - uy * (RADIUS + 3) };
    for (const line of [edge.el, edge.hit]) {
      for (const [key, value] of Object.entries(ends)) line.setAttribute(key, value);
    }
    edge.label.setAttribute("x", (a.x + b.x) / 2 + 8);
    edge.label.setAttribute("y", (a.y + b.y) / 2);
  }
}

// ---------------------------------------------------------------- moving around
function fit(now = false) {
  const list = [...nodes.values()];
  if (!list.length) return;
  const box = stage.getBoundingClientRect();
  const xs = list.map((node) => node.x);
  const ys = list.map((node) => node.y);
  const [left, right, top, bottom] = [Math.min(...xs) - 90, Math.max(...xs) + 90, Math.min(...ys) - 60, Math.max(...ys) + 80];
  const k = Math.min(1.4, box.width / (right - left), box.height / (bottom - top));
  want.k = k;
  want.x = box.width / 2 - ((left + right) / 2) * k;
  want.y = box.height / 2 - ((top + bottom) / 2) * k;
  if (now) Object.assign(camera, want);
  wake(0);
}

function zoomAt(x, y, factor) {
  const k = Math.min(3, Math.max(0.25, want.k * factor));
  // Keep the point under the cursor where it is.
  want.x = x - ((x - want.x) / want.k) * k;
  want.y = y - ((y - want.y) / want.k) * k;
  want.k = k;
  wake(0);
}

const spot = (event) => {
  const box = svg.getBoundingClientRect();
  return { x: event.clientX - box.left, y: event.clientY - box.top };
};

svg.addEventListener("wheel", (event) => {
  event.preventDefault();
  const { x, y } = spot(event);
  zoomAt(x, y, Math.exp(-event.deltaY * 0.0015));
}, { passive: false });

const fingers = new Map();
let dragging = null; // { node } or { pan: true }
let moved = 0;
let pinch = 0;
let pressed = null; // what the pointer went down on; later events all report the drawing

svg.addEventListener("pointerdown", (event) => {
  svg.setPointerCapture(event.pointerId);
  fingers.set(event.pointerId, spot(event));
  moved = 0;
  pressed = event.target;
  if (fingers.size === 2) {
    const [a, b] = [...fingers.values()];
    pinch = Math.hypot(a.x - b.x, a.y - b.y);
    dragging = { pan: true };
    return;
  }
  const group = event.target.closest("[data-node]");
  dragging = group ? { node: nodes.get(group.dataset.node) } : { pan: true };
  if (dragging.node) dragging.node.fixed = true;
});

svg.addEventListener("pointermove", (event) => {
  if (!fingers.has(event.pointerId)) return;
  const before = fingers.get(event.pointerId);
  const now = spot(event);
  fingers.set(event.pointerId, now);
  const [dx, dy] = [now.x - before.x, now.y - before.y];
  moved += Math.abs(dx) + Math.abs(dy);
  if (fingers.size === 2) {
    const [a, b] = [...fingers.values()];
    const apart = Math.hypot(a.x - b.x, a.y - b.y);
    if (pinch) zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, apart / pinch);
    pinch = apart;
    return;
  }
  if (dragging?.node) {
    dragging.node.x += dx / camera.k;
    dragging.node.y += dy / camera.k;
    wake(0.5);
  } else if (dragging?.pan) {
    want.x += dx; want.y += dy;
    camera.x += dx; camera.y += dy;
    wake(0);
  }
});

function release(event) {
  fingers.delete(event.pointerId);
  if (fingers.size) return;
  const was = dragging;
  dragging = null;
  pinch = 0;
  if (moved > 6) return; // that was a drag, not a click
  const line = pressed?.closest("[data-edge]");
  const group = pressed?.closest("[data-node]");
  if (line) show({ kind: "edge", id: line.dataset.edge });
  else if (group) show({ kind: "node", id: group.dataset.node });
  else if (was?.pan) show(null);
}
svg.addEventListener("pointerup", release);
svg.addEventListener("pointercancel", release);
svg.addEventListener("keydown", (event) => {
  const group = event.target.closest("[data-node]");
  if (group && (event.key === "Enter" || event.key === " ")) show({ kind: "node", id: group.dataset.node });
});
document.getElementById("graph-fit").addEventListener("click", () => {
  for (const node of nodes.values()) node.fixed = false;
  wake(1);
  setTimeout(fit, 500);
});

// ---------------------------------------------------------------- filters
const shown = (node) => node.kind === "owner" || node.kind === "captain"
  || ((!teamPick.value || node.team === teamPick.value)
    && (!projectPick.value || node.project === projectPick.value));

function dim() {
  for (const node of nodes.values()) node.el.classList.toggle("dim", !shown(node));
  for (const edge of edges) {
    const off = !shown(edge.a) || !shown(edge.b);
    for (const part of [edge.el, edge.label]) part.classList.toggle("dim", off);
  }
}
for (const pick of [teamPick, projectPick]) {
  pick.addEventListener("input", () => {
    dim();
    drawFlow();
  });
}

// ---------------------------------------------------------------- the panel
const WHO = {
  agent: (node) => node.label,
  role: (node) => `everyone with the role ${node.role}`,
  team: (node) => `everyone in ${node.team}`,
  kind: (node) => `every ${node.kind}`,
  owner: () => "you",
};
const kindOf = (selector) => selector.split(":")[0];

function show(what) {
  selected = what;
  for (const node of nodes.values()) node.el.classList.toggle("picked", what?.kind === "node" && what.id === node.id);
  for (const edge of edges) edge.el.classList.toggle("picked", what?.kind === "edge" && what.id === edge.from);
  panel.hidden = !what;
  stage.classList.toggle("with-panel", Boolean(what));
  if (!what) return;
  panel.innerHTML = what.kind === "edge" ? edgePanel(edges.find((edge) => edge.from === what.id))
    : nodePanel(nodes.get(what.id));
}

function nodePanel(node) {
  if (!node) return "";
  const up = edges.find((edge) => edge.from === node.id);
  const down = edges.filter((edge) => edge.to === node.id);
  const line = (edge, other) => `
    <li><button type="button" data-open="${edge.from}">${escapeHtml(other.label)}</button>
      <span>${edge.rule ? escapeHtml(ruleWords(edge.rule)) : "no rule"}${edge.today ? ` · ${edge.today} today` : ""}</span></li>`;
  return `
    <button type="button" class="shut" aria-label="Close">&times;</button>
    <h3>${escapeHtml(node.label)}</h3>
    <p class="facts">${[node.role, node.team, node.project].filter(Boolean).map(escapeHtml).join(" · ")}</p>
    ${up ? `<h4>Asks</h4><ul>${line(up, up.b)}</ul>` : ""}
    ${down.length ? `<h4>Is asked by</h4><ul>${down.map((edge) => line(edge, edge.a)).join("")}</ul>` : ""}
    <p class="facts">Click a line, or a name above, to set its rule.</p>`;
}

function edgePanel(edge) {
  if (!edge) return "";
  const rule = edge.rule || { guidance: "", check_first: [], per_day: 0 };
  // Every pair of selectors this line answers to, the most exact first.
  const scopes = [];
  for (const from of edge.selectors.from) {
    for (const to of edge.selectors.to) {
      // One named agent pairs with one named agent; a group pairs with a group.
      const mixed = (kindOf(from) === "agent") !== (kindOf(to) === "agent");
      if (mixed && kindOf(to) !== "owner") continue;
      scopes.push({ value: `${from}|${to}`, words: `${WHO[kindOf(from)](edge.a)} asking ${WHO[kindOf(to)](edge.b)}` });
    }
  }
  const current = edge.rule ? `${edge.rule.source}|${edge.rule.target}` : scopes.at(-1).value;
  const first = (text) => text.charAt(0).toUpperCase() + text.slice(1);
  return `
    <button type="button" class="shut" aria-label="Close">&times;</button>
    <h3>${escapeHtml(edge.a.label)} asks ${escapeHtml(edge.b.label)}</h3>
    <p class="facts">${edge.today} today · ${edge.week} in 7 days${edge.noisy ? " · <b class=\"loud\">over its limit today</b>" : ""}</p>
    <p class="facts">Part of the chain of command, so the line itself is fixed. The rule on it is yours.</p>
    <form id="rule-form" data-edge="${edge.from}" ${edge.rule ? `data-rule="${edge.rule.id}"` : ""}>
      <label>This rule is for
        <select name="scope">${scopes.map((scope) =>
          `<option value="${escapeHtml(scope.value)}" ${scope.value === current ? "selected" : ""}>${escapeHtml(first(scope.words))}</option>`).join("")}</select>
      </label>
      <fieldset><legend>Look here before asking</legend>
        ${Object.entries(data.checks).map(([key, words]) => `
          <label class="tick"><input type="checkbox" name="check" value="${key}" ${rule.check_first.includes(key) ? "checked" : ""}> ${escapeHtml(first(words))}</label>`).join("")}
      </fieldset>
      <label>In your words: when to ask, and when not to
        <textarea name="guidance" rows="3" maxlength="600">${escapeHtml(rule.guidance)}</textarea>
      </label>
      <label>More questions than this in a day is too many (0 for no limit)
        <input type="number" name="per_day" min="0" max="1000" value="${rule.per_day}">
      </label>
      <p class="facts">A rule never stops a question. An agent who has looked and is still unsure asks; a line over its limit turns red so you can see it.</p>
      <p class="buttons">
        <button type="submit">Save the rule</button>
        ${edge.rule ? `<button type="button" data-remove="${edge.rule.id}">Remove it${reach(edge.rule)}</button>` : ""}
      </p>
      ${edge.under?.length ? `
        <h4>Also on this line</h4>
        <p class="facts">Wider rules the one above overrides. Removing the one above brings the first of these in, so the line stays coloured until every one is gone.</p>
        <ul class="under">${edge.under.map((rule) => `
          <li><span>${escapeHtml(first(scopeWords(rule)))}: ${escapeHtml(ruleWords(rule) || "no wording")}</span>
            <button type="button" data-remove="${rule.id}">Remove${reach(rule)}</button></li>`).join("")}</ul>` : ""}
      <p class="problem" role="alert" hidden></p>
    </form>`;

  function scopeWords(rule) {
    return scopes.find((scope) => scope.value === `${rule.source}|${rule.target}`)?.words
      ?? `${rule.source} asking ${rule.target}`;
  }
}

/** How many other lines a rule also covers, said on its remove button. */
function reach(rule) {
  const lines = edges.filter((edge) => edge.rule?.id === rule.id || edge.under?.some((under) => under.id === rule.id)).length;
  return lines > 1 ? ` (from all ${lines} lines)` : "";
}

function change(path, payload, form) {
  const problem = form.querySelector(".problem");
  problem.hidden = true;
  dispatchEvent(new CustomEvent("office:change", { detail: {
    path,
    payload,
    tell: (ok, reply) => {
      if (ok) return load();
      problem.textContent = reply;
      problem.hidden = false;
    },
  } }));
}

panel.addEventListener("click", (event) => {
  if (event.target.closest(".shut")) return show(null);
  const open = event.target.closest("[data-open]");
  if (open) return show({ kind: "edge", id: open.dataset.open });
  const remove = event.target.closest("[data-remove]");
  if (remove) change(`/office/admin/graph/rules/${remove.dataset.remove}/remove`, {}, remove.closest("form"));
});
panel.addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.target;
  const fields = new FormData(form);
  const [source, target] = fields.get("scope").split("|");
  change("/office/admin/graph/rules", {
    source,
    target,
    guidance: fields.get("guidance").trim(),
    check_first: fields.getAll("check"),
    per_day: Number(fields.get("per_day")) || 0,
  }, form);
});

// ---------------------------------------------------------------- the flow chart
// How work and questions travel for the team chosen above: drawn from its flows as set
// on the Flows page, so the two always agree. The rules on each hop are set here.
const WHEN = {
  urgent: "only for error reports", mentions: "only if it mentions", long: "only if longer than",
  many_tasks: "only if more than", files: "only if files changed in", no_files: "only if no files changed in",
  docs: "only if docs changed", code: "only if more than docs changed", few: "only if at most",
  many: "only if more than", title: "only if the title mentions",
};
const when = (row) => (row.when && row.when.if && row.when.if !== "always"
  ? `${WHEN[row.when.if] || row.when.if}${row.when.value ? ` ${row.when.value}` : ""}` : "");

function drawFlow() {
  if (!data) return;
  const team = teamPick.value || data.teams[0] || "";
  const paths = (data.paths || {})[team];
  const members = [...nodes.values()].filter((node) => node.team === team);
  const lead = members.find((node) => node.kind === "lead");
  const workers = members.filter((node) => node.kind === "worker");
  const captain = [...nodes.values()].find((node) => node.kind === "captain");
  const names = (list) => [...new Set(list.map((node) => node.role))].join(", ") || "a worker";
  const step = (who, by, title, more = "") => `
    <li class="${by}"><span class="by">${{ you: "You", agent: "Agent", code: "Code" }[by]}</span>
      <b>${escapeHtml(who)}</b><span class="what">${escapeHtml(title)}</span>
      ${more ? `<span class="more">${escapeHtml(more)}</span>` : ""}</li>`;
  const hop = (edge) => {
    if (!edge) return "";
    const rule = edge.rule ? ruleWords(edge.rule) : "no rule set";
    return `<li class="hop${edge.noisy ? " loud" : ""}"><button type="button" data-open="${edge.from}">${escapeHtml(edge.a.label)} asks ${escapeHtml(edge.b.label)}</button>
      <span class="more">${escapeHtml(rule)} · ${edge.today} today · ${edge.week} in 7 days</span></li>`;
  };
  const up = (node) => edges.find((edge) => node && edge.from === node.id);
  if (!paths) {
    flow.innerHTML = `<p class="facts">There are no teams yet.</p>`;
    return;
  }
  const leadName = lead ? lead.label : "The Lead";
  const gives = paths.handoffs.lead_gives_to.includes("anyone") ? names(workers) : paths.handoffs.lead_gives_to.join(", ");
  const request = paths.request.map((row) => ({
    arrives: () => step("You", "you", "say what you want", paths.receiver === "captain" ? "In chat, or New request." : `Sent straight to ${paths.receiver_name || "one team"}.`)
      + (paths.receiver === "captain" ? step(captain ? captain.label : "The Captain", "agent", "plans it and briefs a team") : ""),
    advise: () => step(row.role, "agent", "looks at it before the Lead plans", [row.does, when(row)].filter(Boolean).join(" · ")),
    plan: () => step(leadName, "agent", "splits it into tasks", row.max_tasks ? `At most ${row.max_tasks}.` : ""),
    approve: () => (row.on ? step("You", "you", "approve the plan", when(row)) : ""),
    assign: () => step("Routing", "code", row.how === "least_busy" ? "gives each task to whoever is least busy" : "gives each task to whom the Lead picked", `Only to: ${gives}.`),
  }[row.kind] || (() => ""))()).join("");
  const task = paths.task.filter((row) => row.on !== false).map((row) => ({
    work: () => step(gives, "agent", "does the task in a copy of its own", "Then the project's checks run."),
    qa: () => step("QA", "agent", "reviews the change", when(row)),
    lead: () => step(leadName, "agent", "approves it", when(row)),
    do: () => step(row.role, "agent", row.does, [row.with_above ? "at the same time as the step above" : "", when(row)].filter(Boolean).join(" · ")),
    check: () => step(row.role, "agent", `checks it: ${row.does}`, [row.with_above ? "at the same time as the step above" : "", when(row)].filter(Boolean).join(" · ")),
    signoff: () => step("You", "you", "sign it off", "It appears under Notifications. Merging is yours."),
  }[row.kind] || (() => ""))()).join("");
  const asked = paths.question.filter((row) => row.on !== false);
  const kinds = (row) => (row.answers || ["anything"]).includes("anything") ? "" : `Answers: ${row.answers.join(", ")}.`;
  const question = step(names(workers), "agent", "is unsure and asks, after looking where its rule says")
    + hop(up(workers[0]))
    + asked.map((row) => ({
      lead: () => step(leadName, "agent", "answers, or passes it on", kinds(row)),
      captain: () => step(captain ? captain.label : "The Captain", "agent", "answers, or passes it on", kinds(row)),
      role: () => step(row.role, "agent", "answers, or passes it on", kinds(row)),
      you: () => step("You", "you", "answer", { urgent: "Told at once.", inbox: "Only in Notifications." }[row.reach] || "The answer goes back down and the work resumes."),
    }[row.kind] || (() => ""))()).join("");
  flow.innerHTML = `
    <p class="facts">Shown for ${escapeHtml(team)}. Pick another team above. Change these on the Flows page.</p>
    <div class="lanes">
      <section><h3>How a request comes in</h3><ol>${request}</ol></section>
      <section><h3>How a task travels</h3><ol>${task}</ol></section>
      <section><h3>How a question travels</h3><ol>${question}</ol>
      <p class="facts">Click a hop to set its rule. Nothing is ever held back: a rule says where to look first.</p></section>
    </div>`;
}
flow.addEventListener("click", (event) => {
  const open = event.target.closest("[data-open]");
  if (open) show({ kind: "edge", id: open.dataset.open });
});

tabs.addEventListener("click", (event) => {
  const picked = event.target.closest("[data-show]");
  if (!picked) return;
  tab = picked.dataset.show;
  for (const button of tabs.querySelectorAll("[data-show]")) button.setAttribute("aria-selected", String(button === picked));
  svg.style.display = tab === "graph" ? "" : "none";
  help.hidden = tab !== "graph";
  flow.hidden = tab !== "flow";
  show(null); // a panel belongs to the tab it was opened on
  if (tab === "graph") wake(0);
});

addEventListener("office:view", (event) => {
  if (event.detail.name !== "graph") return;
  load(nodes.size > 0);
});
addEventListener("resize", () => !view.hidden && wake(0));
