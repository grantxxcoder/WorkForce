// Small line icons drawn in the office's own style: 24x24, stroked with the text colour.
// icon(name) is the bare picture; iconButton(...) a button that shows it, with its words
// as the tooltip and for screen readers.
const PATHS = {
  up: "M12 19V5M5 12l7-7 7 7",
  down: "M12 5v14M5 12l7 7 7-7",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6",
  close: "M6 6l12 12M18 6L6 18",
  check: "M5 12l5 5 9-10",
  plus: "M12 5v14M5 12h14",
  pencil: "M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4",
  pause: "M8 5v14M16 5v14",
  play: "M7 5l12 7-12 7z",
  flow: "M6 4v6a4 4 0 004 4h4M6 4a2 2 0 100 4 2 2 0 000-4zM18 14a2 2 0 100 4 2 2 0 000-4zM6 20v-6",
  save: "M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6",
  undo: "M9 7L4 12l5 5M4 12h11a5 5 0 010 10h-3",
  restore: "M4 12a8 8 0 108-8M4 4v5h5",
  remove: "M5 12h14",
  users: "M9 11a3 3 0 100-6 3 3 0 000 6zM3 20a6 6 0 0112 0M17 11a3 3 0 100-6M21 20a6 6 0 00-4-5.6",
  role: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21a8 8 0 0116 0",
  eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 15a3 3 0 100-6 3 3 0 000 6z",
  stop: "M6 6h12v12H6z",
  gear: "M12 15a3 3 0 100-6 3 3 0 000 6zM19 12a7 7 0 00-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 00-2-1.2L14 3h-4l-.5 2.6a7 7 0 00-2 1.2l-2.4-1-2 3.4 2 1.6A7 7 0 005 12a7 7 0 00.1 1.2l-2 1.6 2 3.4 2.4-1a7 7 0 002 1.2L10 21h4l.5-2.6a7 7 0 002-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z",
  chat: "M4 5h16v11H9l-5 4z",
  office: "M3 21V8l9-5 9 5v13M9 21v-6h6v6",
  bell: "M6 16V11a6 6 0 0112 0v5l2 2H4zM10 20a2 2 0 004 0",
  graph: "M5 6a2 2 0 100-4 2 2 0 000 4zM19 13a2 2 0 100-4 2 2 0 000 4zM5 22a2 2 0 100-4 2 2 0 000 4zM6.5 5.5l11 5M6.5 18.5l11-5",
  chart: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  send: "M4 12l16-8-6 16-3-7z",
  inbox: "M4 13l3-8h10l3 8v6H4zM4 13h5l1 2h4l1-2h5",
  workspace: "M3 7h18v12H3zM8 7V5h8v2",
  machine: "M5 5h14v10H5zM9 19h6M12 15v4",
  runs: "M12 7v5l3 3M12 21a9 9 0 100-18 9 9 0 000 18z",
  info: "M12 21a9 9 0 100-18 9 9 0 000 18zM12 11v5M12 8h.01",
  grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  training: "M3 9l9-5 9 5-9 5zM7 11v5c3 2 7 2 10 0v-5",
  back: "M15 5l-7 7 7 7",
  signin: "M10 17l5-5-5-5M15 12H3M14 4h5v16h-5",
  palette: "M12 3a9 9 0 100 18c1 0 1.5-.8 1.5-1.5S13 18 13 17a2 2 0 012-2h2a4 4 0 004-4c0-4.4-4-8-9-8zM7.5 11a1 1 0 100-2M12 7.5a1 1 0 100-2M16.5 10a1 1 0 100-2",
};

const escape = (text) => String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

/** The bare picture, hidden from screen readers: the words go on whatever holds it. */
export function icon(name) {
  const d = PATHS[name] || PATHS.plus;
  return `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="${d}"/></svg>`;
}

/** A button showing only an icon. ``attrs`` is the rest of the button's attributes. */
export function iconButton(name, words, attrs = "", extraClass = "") {
  return `<button type="button" class="icon ${extraClass}" title="${escape(words)}" aria-label="${escape(words)}" ${attrs}>${icon(name)}</button>`;
}

/** A button with an icon and its words, for the main action in a place. */
export function labelled(name, words) {
  return `${icon(name)}<span>${escape(words)}</span>`;
}

// What each menu entry shows beside its words.
export const MENU_ICONS = {
  office: "office", agents: "users", inbox: "bell", flows: "flow", graph: "graph",
  scorecard: "chart", studio: "palette", stop: "stop", request: "send", waiting: "inbox",
  workspaces: "workspace", teams: "users", people: "role", roles: "role", training: "training",
  machine: "machine", runs: "runs", info: "info", home: "grid", signin: "signin",
};

/** Put each menu entry's icon before its words, once. */
export function decorate(root) {
  for (const button of root.querySelectorAll("[data-view], [data-admin], a.menu-link")) {
    if (button.querySelector("svg.ic")) continue;
    const link = button.getAttribute("href") || "";
    const name = button.matches("a")
      ? (link.includes("join") ? "plus" : "grid")
      : MENU_ICONS[button.dataset.view || button.dataset.admin];
    if (name) button.insertAdjacentHTML("afterbegin", icon(name));
  }
}
