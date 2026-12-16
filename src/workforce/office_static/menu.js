// The side menu: one drawer holding every view and every action.
const button = document.getElementById("menu-btn");
const side = document.getElementById("side");
const agentsView = document.getElementById("agents-view");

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
  const agents = name === "agents";
  if (agentsView.hidden !== agents) return;
  agentsView.hidden = !agents;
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

agentsView.addEventListener("click", (event) => {
  if (event.target.closest('[data-view="office"]')) showView("office");
});
// Following an agent, or opening a room's details, is done in the office.
addEventListener("office:track", () => showView("office"));

addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!side.hidden) setOpen(false);
  else if (!agentsView.hidden) showView("office");
});
addEventListener("pointerdown", (event) => {
  if (!side.hidden && !side.contains(event.target) && !button.contains(event.target)) setOpen(false);
});
