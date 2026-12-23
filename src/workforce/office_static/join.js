// The lobby: set someone up before their agents enter the office. A page of its own,
// one short step at a time. Nothing is written until the last step, and then all at once.
const HEADER = "X-Office-Password";
const escapeHtml = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);
const $ = (selector, root = document) => root.querySelector(selector);

const TITLES = { person: "Who", company: "Company", captain: "Captain", team: "Team", review: "Check" };
const NEW = "new"; // the chip for someone, or a company, not yet in the office

let key = "";
let me = null; // { person, host } from /office/admin/unlock
let offered = null; // /office/join/options
let order = []; // the steps this visitor goes through
let at = "";
let pick = {};

// ---------------------------------------------------------------- talking to the server
async function post(path, body, password = key) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", [HEADER]: password },
    body: JSON.stringify(body ?? {}),
  });
  const reply = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(reply.detail) ? reply.detail.map((part) => part.msg).join("; ") : reply.detail;
    throw new Error(detail || "That did not go through.");
  }
  return reply;
}

const stored = (name) => {
  try {
    return sessionStorage.getItem(name) || "";
  } catch {
    return "";
  }
};
const store = (name, value) => {
  try {
    sessionStorage.setItem(name, value);
  } catch {
    // This page only; the office will ask for the password itself.
  }
};

// ---------------------------------------------------------------- moving between steps
function go(step) {
  at = step;
  for (const section of document.querySelectorAll("[data-step]")) section.hidden = section.dataset.step !== step;
  const progress = $("#progress");
  progress.hidden = !order.includes(step);
  progress.innerHTML = order.map((name, index) => {
    const state = name === step ? "now" : order.indexOf(step) > index ? "done" : "";
    return `<li class="${state}" ${state === "now" ? 'aria-current="step"' : ""}>${TITLES[name]}</li>`;
  }).join("");
  const section = $(`[data-step="${step}"]`);
  complain(section, "");
  if (step === "review") summarise();
  const first = section.querySelector("input:not([type=hidden]):not([type=range]), button.go");
  // On a phone the keyboard would jump up over the chips; only focus fields on a wide screen.
  if (first && matchMedia("(min-width: 700px)").matches) first.focus();
  scrollTo({ top: 0, behavior: "smooth" });
}

const next = () => go(order[order.indexOf(at) + 1]);
document.addEventListener("click", (event) => {
  if (event.target.closest("button.back")) go(order[Math.max(0, order.indexOf(at) - 1)]);
});

function complain(section, text, fields = {}) {
  const line = section.querySelector(".problem");
  if (line) {
    line.textContent = text;
    line.hidden = !text;
  }
  for (const input of section.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
  for (const name of Object.keys(fields)) section.querySelector(`[name="${name}"]`)?.setAttribute("aria-invalid", "true");
}

/** Ask the server about this step's fields; true when there is nothing wrong. */
async function checked(section, fields) {
  try {
    const { problems } = await post("/office/join/check", fields);
    complain(section, Object.values(problems).join(" "), problems);
    return Object.keys(problems).length === 0;
  } catch (error) {
    complain(section, error.message);
    return false;
  }
}

// ---------------------------------------------------------------- chips
function chips(holder, items, chosen, onPick) {
  holder.innerHTML = items.map((item) =>
    `<button type="button" role="radio" aria-checked="${item.value === chosen}" data-value="${escapeHtml(item.value)}">${escapeHtml(item.label)}</button>`).join("");
  holder.onclick = (event) => {
    const button = event.target.closest("[data-value]");
    if (!button) return;
    for (const other of holder.querySelectorAll("[data-value]")) other.setAttribute("aria-checked", String(other === button));
    onPick(button.dataset.value);
  };
}

// ---------------------------------------------------------------- 0. the password
async function unlock(password) {
  me = await post("/office/admin/unlock", {}, password);
  key = password;
  offered = await (await fetch("/office/join/options", { cache: "no-store" })).json();
  start();
}

$('[data-form="key"]').addEventListener("submit", async (event) => {
  event.preventDefault();
  const section = $('[data-step="key"]');
  try {
    await unlock(event.target.elements.key.value);
  } catch (error) {
    complain(section, error.message === "Wrong password." ? "That password was not right." : error.message);
  }
});

function start() {
  pick = {
    personId: null,
    name: "",
    password: "",
    rank: 0,
    company: offered.companies[0] || "",
    captain_name: offered.suggested_captain || "",
    personality: offered.personalities?.[0] || "",
    team_name: "",
    template_id: offered.templates[0]?.id ?? null,
    project_id: offered.projects[0]?.id ?? null,
  };
  if (!me.host && offered.people.some((person) => person.name === me.person && person.set_up)) {
    return finished(`${me.person}, you are already set up. Open the office and sign in with your password to see your floor.`, "You are already in");
  }
  order = me.host ? ["person", "company", "captain", "team", "review"] : ["company", "captain", "team", "review"];
  fillPerson();
  fillCompany();
  fillCaptain();
  fillTeam();
  go(order[0]);
}

// ---------------------------------------------------------------- 1. the person (host only)
const personForm = $('[data-form="person"]');

function fillPerson() {
  const waiting = offered.people.filter((person) => !person.set_up);
  chips($("#person-chips"), [
    { value: NEW, label: "Someone new" },
    ...waiting.map((person) => ({ value: String(person.id), label: `${person.name} (added, not set up)` })),
  ], NEW, (value) => {
    pick.personId = value === NEW ? null : Number(value);
    $("#brand-new").hidden = value !== NEW;
  });
  $("#brand-new").hidden = false;
  personForm.reset();
  personForm.elements["rank-shown"].value = "0";
}

personForm.elements.rank.addEventListener("input", (event) => {
  personForm.elements["rank-shown"].value = event.target.value;
});
$(".eye", personForm).addEventListener("click", (event) => {
  const field = personForm.elements.password;
  field.type = field.type === "password" ? "text" : "password";
  event.target.textContent = field.type === "password" ? "Show" : "Hide";
});

personForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const section = $('[data-step="person"]');
  if (pick.personId === null) {
    pick.name = personForm.elements.name.value.trim();
    pick.password = personForm.elements.password.value;
    pick.rank = Number(personForm.elements.rank.value) || 0;
    if (!(await checked(section, { new_person: true, name: pick.name, password: pick.password }))) return;
  } else {
    pick.name = offered.people.find((person) => person.id === pick.personId)?.name || "";
    pick.password = "";
  }
  if (!pick.team_name) {
    pick.team_name = `${pick.name.split(" ")[0]}'s team`;
    $('[data-form="team"]').elements.team_name.value = pick.team_name;
  }
  next();
});

// ---------------------------------------------------------------- 2. the company
const companyForm = $('[data-form="company"]');

function fillCompany() {
  const items = offered.companies.map((name) => ({ value: name, label: name }));
  const chosen = items.length ? pick.company : NEW;
  chips($("#company-chips"), [...items, { value: NEW, label: "A new company" }], chosen, (value) => {
    $("#new-company").hidden = value !== NEW;
    pick.company = value === NEW ? companyForm.elements.company.value.trim() : value;
    if (value === NEW) companyForm.elements.company.focus();
  });
  $("#new-company").hidden = chosen !== NEW;
  companyForm.elements.company.value = "";
}

companyForm.elements.company.addEventListener("input", (event) => {
  pick.company = event.target.value.trim();
});

companyForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!pick.company) return complain($('[data-step="company"]'), "Pick a company or name a new one.", { company: true });
  next();
});

// ---------------------------------------------------------------- 3. the Captain
const captainForm = $('[data-form="captain"]');

function fillCaptain() {
  captainForm.elements.captain_name.value = pick.captain_name;
  captainForm.elements.personality.value = pick.personality;
  const items = (offered.personalities || []).map((words) => ({ value: words, label: words }));
  chips($("#personality-chips"), items, pick.personality, (value) => {
    pick.personality = value;
    captainForm.elements.personality.value = value;
  });
}

captainForm.elements.personality.addEventListener("input", (event) => {
  pick.personality = event.target.value;
  for (const chip of $("#personality-chips").querySelectorAll("[data-value]")) {
    chip.setAttribute("aria-checked", String(chip.dataset.value === event.target.value));
  }
});

captainForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  pick.captain_name = captainForm.elements.captain_name.value.trim();
  pick.personality = captainForm.elements.personality.value.trim();
  if (pick.captain_name && !(await checked($('[data-step="captain"]'), { captain_name: pick.captain_name }))) return;
  next();
});

// ---------------------------------------------------------------- 4. the team
const teamForm = $('[data-form="team"]');

function fillTeam() {
  const holder = $("#template-cards");
  holder.innerHTML = offered.templates.map((team) => `
    <button type="button" role="radio" aria-checked="${team.id === pick.template_id}" data-value="${team.id}">
      <b>${escapeHtml(team.name)}</b><span>${escapeHtml(team.roles)}</span></button>`).join("")
    || `<p class="small">There is no team to copy yet. Add one in the office first.</p>`;
  holder.onclick = (event) => {
    const card = event.target.closest("[data-value]");
    if (!card) return;
    for (const other of holder.querySelectorAll("[data-value]")) other.setAttribute("aria-checked", String(other === card));
    pick.template_id = Number(card.dataset.value);
  };
  teamForm.elements.project_id.innerHTML = offered.projects
    .map((project) => `<option value="${project.id}">${escapeHtml(project.name)}</option>`).join("");
  teamForm.elements.team_name.value = pick.team_name;
}

teamForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  pick.team_name = teamForm.elements.team_name.value.trim();
  pick.project_id = Number(teamForm.elements.project_id.value) || null;
  const section = $('[data-step="team"]');
  if (!pick.template_id) return complain(section, "Pick a team to copy.");
  const fields = { team_name: pick.team_name, template_id: pick.template_id, project_id: pick.project_id };
  if (await checked(section, fields)) next();
});

// Names are checked as they are typed, so a clash shows before Next is pressed.
function liveCheck(form, field) {
  let timer = null;
  form.elements[field].addEventListener("input", (event) => {
    clearTimeout(timer);
    const value = event.target.value.trim();
    if (!value) return;
    timer = setTimeout(() => checked(form.closest("section"), { [field]: value }), 350);
  });
}
liveCheck(captainForm, "captain_name");
liveCheck(teamForm, "team_name");

// ---------------------------------------------------------------- 5. check and go
function summarise() {
  const template = offered.templates.find((team) => team.id === pick.template_id);
  const project = offered.projects.find((item) => item.id === pick.project_id);
  const rows = [
    me.host ? ["Who", `${pick.name}${pick.personId === null ? ` (new, rank ${pick.rank})` : ""}`] : ["Who", me.person],
    ["Company", pick.company],
    ["Captain", `${pick.captain_name || "a name chosen for you"}: ${pick.personality || "calm and decisive"}`],
    ["Team", `${pick.team_name}, built like ${template?.name ?? "?"} (${template?.roles ?? ""})`],
    ["Working on", project?.name ?? "?"],
  ];
  $("#summary").innerHTML = rows.map(([term, words]) =>
    `<div><dt>${term}</dt><dd>${escapeHtml(words)}</dd></div>`).join("");
}

$('[data-form="review"]').addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("button.go", event.target);
  button.disabled = true;
  button.textContent = "Setting them up…";
  try {
    const brandNew = me.host && pick.personId === null;
    const joined = await post("/office/join", {
      person_id: me.host ? pick.personId : null,
      name: brandNew ? pick.name : "",
      password: brandNew ? pick.password : "",
      rank: brandNew ? pick.rank : 0,
      company: pick.company,
      captain_name: pick.captain_name,
      personality: pick.personality,
      team_name: pick.team_name,
      template_id: pick.template_id,
      project_id: pick.project_id,
    });
    // Their own password is known only if it was set here, or it is the visitor's own.
    const theirs = brandNew ? pick.password : me.host ? "" : key;
    finished(
      `${joined.person} has a floor of their own in ${joined.company}, with ${joined.captain} as Captain and the team ${joined.team}. ${joined.note || ""}`,
      `${joined.person} is in`,
      theirs ? { person: joined.person, password: theirs } : null,
    );
  } catch (error) {
    complain($('[data-step="review"]'), `${error.message} Nothing was saved; go back and change it.`);
  } finally {
    button.disabled = false;
    button.textContent = "Enter the office";
  }
});

function finished(words, title, signIn = null) {
  order = [];
  $("#done-title").textContent = title;
  $("#done-words").textContent = words;
  const enter = $("#enter-as");
  enter.hidden = !signIn;
  $("#again").hidden = !me.host;
  $("#back-to-office").textContent = me.host ? "Back to the office as yourself" : "Open the office";
  if (signIn) {
    enter.textContent = `Walk in as ${signIn.person}`;
    enter.onclick = () => {
      // Signed in on this tab only: the office opens on their floor.
      store("office-password", signIn.password);
      store("office-who", JSON.stringify({ ok: true, person: signIn.person, host: false }));
      location.href = "/office";
    };
  }
  go("done");
}

$("#again").addEventListener("click", async () => {
  offered = await (await fetch("/office/join/options", { cache: "no-store" })).json();
  start();
});

// ---------------------------------------------------------------- opening
// Opened from the office, this tab already knows the password: no need to type it again.
(async () => {
  const known = stored("office-password");
  if (known) {
    try {
      return await unlock(known);
    } catch {
      // Out of date: ask for it.
    }
  }
  go("key");
})();
