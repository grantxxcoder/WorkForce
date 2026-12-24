// The Studio: one place to make a workspace's workforce your own. How each role looks
// (with a turning 3D preview), how the office looks, the teams, and the rules. Each
// workspace has its own; the Studio always shows the workspace you are in.
import * as THREE from "three";
import { portrait } from "./agents.js";
import { buildBody, buildLegs } from "./figure.js";
import {
  HAIR_COLOURS, HAIR_STYLES, HATS, SHIRTS, SKIN_TONES, defaultLook, lookOf, setLooks,
} from "./looks.js";
import { workspaceHeaders } from "./workspace.js";

const view = document.getElementById("studio-view");
const body = document.getElementById("studio-body");
const tabs = view.querySelector(".tabs");
const escapeHtml = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);
const HAT_WORDS = { none: "None", cap: "Cap", beanie: "Beanie", headset: "Headset" };
const MODE_WORDS = { default: "Default", "smart-operator": "Smart Operator AI" };

let tab = "agents";
let state = null; // /office/state for the workspace you are in
let options = null; // /office/admin/options
let role = ""; // the role being dressed
let draft = null; // its look as changed here, not yet saved
let preview = null; // the turning figure

// ---------------------------------------------------------------- talking to the server
function password() {
  try {
    return sessionStorage.getItem("office-password") || "";
  } catch {
    return "";
  }
}

async function load() {
  const headers = { ...workspaceHeaders(), ...(password() ? { "X-Office-Password": password() } : {}) };
  const [fresh, offered] = await Promise.all([
    fetch("/office/state", { cache: "no-store", headers }).then((reply) => reply.json()),
    fetch("/office/admin/options", { cache: "no-store", headers }).then((reply) => reply.json()),
  ]);
  state = fresh;
  options = offered;
  setLooks(state.looks);
}

/** A change, through the office's controls so the password is asked for if needed. */
function change(path, payload, done) {
  dispatchEvent(new CustomEvent("office:change", { detail: {
    path,
    payload,
    tell: async (ok, reply) => {
      note(ok ? done : reply, !ok);
      if (ok) {
        await load();
        draw();
      }
    },
  } }));
}

function note(text, bad = false) {
  const line = view.querySelector(".studio-note");
  line.textContent = text || "";
  line.hidden = !text;
  line.classList.toggle("bad", bad);
}

// ---------------------------------------------------------------- what is in this workspace
/** The rooms of the workspace you are in. The main one's are the host's own. */
function myRooms() {
  const id = state.summary.workspace?.id ?? null;
  if (id !== null) return state.rooms.filter((room) => room.workspace === id);
  const host = state.rooms.find((room) => room.id === "captain")?.owner;
  return state.rooms.filter((room) => room.workspace == null && (!host || room.owner === host));
}

function rolesHere() {
  const seen = new Map(); // role -> the kind of job its first agent has
  for (const room of myRooms()) {
    for (const agent of room.agents) if (!seen.has(agent.role)) seen.set(agent.role, agent.kind);
  }
  return seen;
}

// ---------------------------------------------------------------- the Agents tab
function swatches(field, colours, chosen) {
  return `<div class="swatches" role="radiogroup" aria-label="${field}">${colours.map((colour) => `
    <button type="button" role="radio" aria-checked="${colour === chosen}" aria-label="${colour}" data-set="${field}" data-value="${colour}" style="background:${colour}"></button>`).join("")}
    <input type="color" value="${chosen}" data-set="${field}" aria-label="Any ${field} colour"></div>`;
}

function chips(field, values, chosen, words = (value) => value) {
  return `<div class="chips" role="radiogroup" aria-label="${field}">${values.map((value) => `
    <button type="button" role="radio" aria-checked="${value === chosen}" data-set="${field}" data-value="${value}">${escapeHtml(words(value))}</button>`).join("")}</div>`;
}

function agentsTab() {
  const here = rolesHere();
  const others = options.roles.map((r) => r.name).filter((name) => !here.has(name));
  if (!role || !(here.has(role) || others.includes(role))) {
    // Start with someone whose look can all be changed: not the Captain or Coach, who keep their caps.
    const plain = [...here.keys()].find((name) => !["captain", "coach"].includes(here.get(name)));
    role = plain || [...here.keys()][0] || others[0] || "";
  }
  draft = draft && draft.role === role ? draft : { role, ...lookOf(role) };
  const kind = here.get(role) || "worker";
  const list = (names) => names.map((name) => `
    <li><button type="button" data-role="${escapeHtml(name)}" aria-pressed="${name === role}">
      ${portrait({ kind: here.get(name) || "worker" }, lookOf(name))}<span>${escapeHtml(name)}</span></button></li>`).join("");
  const changed = JSON.stringify(state.looks?.[role] || {}) !== "{}";
  return `
    <div class="studio-agents">
      <nav class="studio-roles" aria-label="Roles">
        <p class="studio-small">In this workspace</p>
        <ul>${list([...here.keys()]) || "<li class='studio-small'>No agents yet</li>"}</ul>
        ${others.length ? `<p class="studio-small">Other roles</p><ul>${list(others)}</ul>` : ""}
      </nav>
      <section class="studio-dresser" aria-label="${escapeHtml(role)}">
        <div class="studio-preview">
          <canvas id="studio-figure" width="360" height="420" aria-label="${escapeHtml(role)}, turning"></canvas>
          <div class="studio-portrait">${portrait({ kind }, draft)}</div>
        </div>
        <div class="studio-controls">
          <h3>${escapeHtml(role)} <span class="studio-small">${changed ? "changed for this workspace" : "as worked out from its name"}</span></h3>
          <p class="studio-small">Everyone with this role looks the same, in the office, on their tile and in the Rules drawing.</p>
          <h4>Shirt</h4>${swatches("shirt", SHIRTS, draft.shirt)}
          <h4>Hair</h4>${chips("style", HAIR_STYLES, draft.style)}${swatches("hair", HAIR_COLOURS, draft.hair)}
          <h4>Skin</h4>${swatches("skin", SKIN_TONES, draft.skin)}
          <h4>Hat</h4>${chips("hat", HATS, draft.hat, (value) => HAT_WORDS[value])}
          <label class="studio-tick"><input type="checkbox" data-set="glasses" ${draft.glasses ? "checked" : ""}> Glasses</label>
          ${kind === "captain" || kind === "coach" ? `<p class="studio-small">The ${kind === "captain" ? "Captain" : "Coach"} keeps their own cap, so hair and hats are hidden.</p>` : ""}
          <p class="studio-buttons">
            <button type="button" class="go" data-studio="save-look">Save for this workspace</button>
            <button type="button" data-studio="reset-look" ${changed ? "" : "disabled"}>Back to its usual look</button>
          </p>
        </div>
      </section>
    </div>`;
}

/** Only what differs from the usual look is kept. */
function changes(look) {
  const usual = defaultLook(look.role);
  const kept = {};
  for (const field of ["shirt", "hair", "style", "skin", "hat", "glasses"]) {
    if (look[field] !== usual[field]) kept[field] = look[field];
  }
  return kept;
}

// ---------------------------------------------------------------- the turning preview
function startPreview() {
  stopPreview();
  const canvas = document.getElementById("studio-figure");
  if (!canvas) return;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xffffff, 0x334455, 2.2));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6);
  sun.position.set(2, 4, -3);
  scene.add(sun);
  const camera = new THREE.PerspectiveCamera(30, canvas.width / canvas.height, 0.1, 50);
  camera.position.set(0, 1.7, -6.4);
  camera.lookAt(0, 1.2, 0);
  const figure = new THREE.Group();
  scene.add(figure);
  const floor = new THREE.Mesh(new THREE.CircleGeometry(0.8, 32), new THREE.MeshStandardMaterial({ color: 0x1c2132 }));
  floor.rotation.x = -Math.PI / 2;
  scene.add(floor);
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  preview = { renderer, scene, camera, figure, frame: 0, kind: rolesHere().get(role) || "worker" };
  dress();
  const spin = () => {
    if (!preview) return;
    if (!still) figure.rotation.y += 0.012;
    renderer.render(scene, camera);
    preview.frame = requestAnimationFrame(spin);
  };
  figure.rotation.y = Math.PI + 0.5;
  spin();
}

function dress() {
  if (!preview) return;
  preview.figure.clear();
  const { body } = buildBody(draft, preview.kind);
  body.position.y = 0.44; // standing, as in the office
  body.rotation.y = Math.PI; // the office's figures face away from the camera's side
  const legs = buildLegs();
  preview.figure.add(body, legs);
  const card = view.querySelector(".studio-portrait");
  if (card) card.innerHTML = portrait({ kind: preview.kind }, draft);
}

function stopPreview() {
  if (!preview) return;
  cancelAnimationFrame(preview.frame);
  preview.renderer.dispose();
  preview = null;
}

// ---------------------------------------------------------------- the other tabs
function officeTab() {
  const themes = state.themes || [];
  const rooms = myRooms().filter((room) => room.type);
  return `
    <div class="studio-cards">
      <section class="studio-card">
        <h3>The office's look</h3>
        <p class="studio-small">For this workspace only.</p>
        <select data-studio="mode">${(state.modes || []).map((mode) => `<option value="${mode.key}" ${mode.key === state.mode ? "selected" : ""}>${escapeHtml(mode.label || MODE_WORDS[mode.key] || mode.key)}</option>`).join("")}</select>
      </section>
      <section class="studio-card">
        <h3>Rooms</h3>
        ${rooms.length ? `<ul class="studio-list">${rooms.map((room) => `
          <li><span>${escapeHtml(room.name)}</span>
            <select data-studio="theme" data-room="${room.id}">${themes.map((theme) => `<option value="${theme}" ${theme === room.theme ? "selected" : ""}>${escapeHtml(theme.replaceAll("-", " "))}</option>`).join("")}</select></li>`).join("")}</ul>`
          : `<p class="studio-small">No team rooms in this workspace yet.</p>`}
      </section>
      <section class="studio-card">
        <h3>Sky and weather</h3>
        <p class="studio-small">Day and night, and the weather, are in the menu under Views.</p>
      </section>
    </div>`;
}

function workforceTab() {
  const mine = new Set(myRooms().map((room) => room.name));
  const teams = options.teams.filter((team) => !team.retired && mine.has(team.name));
  return `
    <div class="studio-cards">
      <section class="studio-card wide">
        <h3>Teams</h3>
        ${teams.length ? `<ul class="studio-list">${teams.map((team) => `
          <li><span><b>${escapeHtml(team.name)}</b> <span class="studio-small">${team.members} of up to ${team.max_agents} agents</span></span>
            <span><button type="button" data-studio="team-flow" data-team="${team.id}">Flow</button>
            <button type="button" data-studio="open" data-admin-open="teams">Members and size</button></span></li>`).join("")}</ul>`
          : `<p class="studio-small">No teams in this workspace yet. Add one under Actions, Teams.</p>`}
      </section>
      <section class="studio-card">
        <h3>Roles</h3>
        <p class="studio-small">Where each role may write, and its tools.</p>
        <button type="button" data-studio="open" data-admin-open="roles">Open roles</button>
      </section>
      <section class="studio-card">
        <h3>Training</h3>
        <p class="studio-small">Drills, lessons and standards: shared by every workspace.</p>
        <button type="button" data-studio="open" data-admin-open="training">Open training</button>
      </section>
    </div>`;
}

function rulesTab() {
  return `
    <div class="studio-cards">
      <section class="studio-card wide">
        <h3>Rules of engagement</h3>
        <p class="studio-small">Who may ask whom, and what they check first. The drawing shows every line; click one to set its rule.</p>
        <button type="button" data-studio="rules">Open the drawing</button>
      </section>
    </div>`;
}

// ---------------------------------------------------------------- drawing
function draw() {
  if (!state) return;
  stopPreview();
  const where = state.summary.workspace?.name || "";
  view.querySelector(".studio-where").textContent = where ? `· ${where}` : "";
  for (const button of tabs.querySelectorAll("[data-show]")) button.setAttribute("aria-selected", String(button.dataset.show === tab));
  body.innerHTML = { agents: agentsTab, office: officeTab, workforce: workforceTab, rules: rulesTab }[tab]();
  if (tab === "agents") startPreview();
}

tabs.addEventListener("click", (event) => {
  const picked = event.target.closest("[data-show]");
  if (!picked) return;
  tab = picked.dataset.show;
  note("");
  draw();
});

body.addEventListener("click", (event) => {
  const pick = event.target.closest("[data-role]");
  if (pick) {
    role = pick.dataset.role;
    draft = null;
    note("");
    return draw();
  }
  const set = event.target.closest("button[data-set]");
  if (set) {
    draft[set.dataset.set] = set.dataset.value;
    for (const other of set.parentElement.querySelectorAll("[data-set]")) {
      if (other.tagName === "BUTTON") other.setAttribute("aria-checked", String(other === set));
      else other.value = set.dataset.value;
    }
    return dress();
  }
  const action = event.target.closest("[data-studio]")?.dataset.studio;
  if (action === "save-look") {
    return change("/office/admin/looks", { role, look: changes(draft) }, `${role} saved for this workspace.`);
  }
  if (action === "reset-look") {
    draft = null;
    return change("/office/admin/looks", { role, look: {} }, `${role} is back to its usual look.`);
  }
  if (action === "team-flow") return dispatchEvent(new CustomEvent("office:go-view", { detail: { name: "flows", team: event.target.closest("[data-team]").dataset.team } }));
  if (action === "open") return dispatchEvent(new CustomEvent("office:admin", { detail: { name: event.target.closest("[data-admin-open]").dataset.adminOpen } }));
  if (action === "rules") return dispatchEvent(new CustomEvent("office:go-view", { detail: { name: "graph" } }));
});

body.addEventListener("input", (event) => {
  const field = event.target.dataset.set;
  if (!field) return;
  draft[field] = event.target.type === "checkbox" ? event.target.checked : event.target.value;
  if (event.target.type === "color") {
    for (const swatch of event.target.parentElement.querySelectorAll("button")) swatch.setAttribute("aria-checked", "false");
  }
  dress();
});

body.addEventListener("change", async (event) => {
  const what = event.target.dataset.studio;
  if (what === "mode") {
    await fetch("/office/mode", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...workspaceHeaders() },
      body: JSON.stringify({ text: event.target.value }),
    });
    note("The office's look is changed for this workspace.");
    await load();
  }
  if (what === "theme") {
    await fetch(`/office/teams/${event.target.dataset.room}/theme`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: event.target.value }),
    });
    note("Room changed.");
    await load();
  }
});

addEventListener("office:view", async (event) => {
  if (event.detail.name !== "studio") return stopPreview();
  note("");
  draft = null;
  await load();
  draw();
});
addEventListener("office:workspace", async () => {
  if (view.hidden) return;
  draft = null;
  role = "";
  await load();
  draw();
});
