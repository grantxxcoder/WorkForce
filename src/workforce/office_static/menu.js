// The side menu: one drawer holding every view and every action.
import { decorate } from "./icons.js";
const button = document.getElementById("menu-btn");
const side = document.getElementById("side");
// The views laid over the 3D office. "office" is none of them.
const pages = {
  agents: document.getElementById("agents-view"),
  inbox: document.getElementById("inbox-view"),
  graph: document.getElementById("graph-view"),
  studio: document.getElementById("studio-view"),
  flows: document.getElementById("flows-view"),
  scorecard: document.getElementById("scorecard-view"),
};
let showing = "office";

function setOpen(open) {
  side.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
}

function showTab(name) {
  for (const tab of side.querySelectorAll("[data-tab]")) {
    tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
  }
  for (const panel of side.querySelectorAll("[data-panel]")) panel.hidden = panel.dataset.panel !== name;
}

/** Which view fills the page: the 3D office, or a view laid over it. */
function showView(name) {
  if (name === showing) return;
  showing = name;
  for (const [key, page] of Object.entries(pages)) page.hidden = key !== name;
  dispatchEvent(new CustomEvent("office:view", { detail: { name } }));
}

button.addEventListener("click", () => setOpen(side.hidden));

side.addEventListener("click", (event) => {
  const tab = event.target.closest("[data-tab]");
  if (tab) return showTab(tab.dataset.tab);
  const picked = event.target.closest("[data-view], [data-room], [data-admin]");
  if (!picked) return;
  // Going to a room means looking at the office; an action's sheet opens over any view.
  if (picked.dataset.view) showView(picked.dataset.view);
  else if (picked.dataset.room) showView("office");
  setOpen(false);
});

for (const page of Object.values(pages)) {
  page.addEventListener("click", (event) => {
    if (event.target.closest('[data-view="office"]')) showView("office");
  });
}

// How many things wait on the owner: on the menu button and beside Notifications.
addEventListener("office:state", (event) => {
  const waiting = event.detail.summary.waiting_on_owner;
  for (const badge of document.querySelectorAll("[data-waiting]")) {
    badge.textContent = waiting;
    badge.hidden = !waiting;
  }
});
// The "waiting on you" count in the header opens the list it counts.
document.getElementById("summary").addEventListener("click", (event) => {
  if (event.target.closest(".waiting")) showView("inbox");
});
// Another view asks for this one (the Studio opening the Rules drawing).
addEventListener("office:go-view", (event) => showView(event.detail.name));
// Following an agent, or opening a room's details, is done in the office.
addEventListener("office:track", () => showView("office"));

addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!side.hidden) setOpen(false);
  else if (showing !== "office" && document.getElementById("admin").hidden) showView("office");
});
addEventListener("pointerdown", (event) => {
  // The resize grip sits just outside the menu's edge: using it is not clicking away.
  if (event.target.closest?.(".grip")) return;
  if (!side.hidden && !side.contains(event.target) && !button.contains(event.target)) setOpen(false);
});

// Who is signed in, and which workspace this tab is in, shown at the top of the menu.
let workspaceName = sessionStorage.getItem("office-workspace-name") || "";
function showWho(who) {
  const where = workspaceName ? ` · in ${workspaceName}` : "";
  document.getElementById("whoami-name").textContent = who
    ? `Signed in as ${who.person}${who.host ? " (host)" : ""}${where}`
    : `Not signed in${where}`;
}
addEventListener("office:who", (event) => showWho(event.detail));
addEventListener("office:workspace", (event) => {
  workspaceName = event.detail.id ? event.detail.name : "";
  try {
    sessionStorage.setItem("office-workspace-name", workspaceName);
  } catch {
    // This page only.
  }
  showWho(JSON.parse(sessionStorage.getItem("office-who") || "null"));
});
try {
  showWho(JSON.parse(sessionStorage.getItem("office-who") || "null"));
} catch {
  showWho(null);
}

// Every menu entry and every "Back to the office" gets its icon.
decorate(document);
