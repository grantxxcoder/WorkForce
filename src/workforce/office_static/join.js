// The lobby: set someone up before their agents enter the office. A page of its own.
const HEADER = "X-Office-Password";
const steps = {
  key: document.getElementById("step-key"),
  form: document.getElementById("step-form"),
  done: document.getElementById("step-done"),
};
const form = document.getElementById("join-form");
const newPerson = document.getElementById("new-person");
const brandNew = document.getElementById("brand-new");
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let key = "";
let me = null; // { person, host }

function show(name) {
  for (const [step, section] of Object.entries(steps)) section.hidden = step !== name;
}

function complain(id, text) {
  const line = document.getElementById(id);
  line.textContent = text;
  line.hidden = !text;
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", [HEADER]: key },
    body: JSON.stringify(body ?? {}),
  });
  const reply = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(reply.detail) ? reply.detail.map((part) => part.msg).join("; ") : reply.detail;
    throw new Error(detail || "That did not go through.");
  }
  return reply;
}

const options = (list, label) =>
  list.map((item) => `<option value="${item.id}">${escapeHtml(label(item))}</option>`).join("");

async function open() {
  const offered = await (await fetch("/office/join/options", { cache: "no-store" })).json();
  form.elements.template_id.innerHTML = options(offered.templates, (team) => `${team.name}: ${team.roles}`);
  form.elements.project_id.innerHTML = options(offered.projects, (project) => project.name);
  document.getElementById("companies").innerHTML =
    offered.companies.map((name) => `<option value="${escapeHtml(name)}">`).join("");
  form.elements.company.value = offered.companies[0] || "";
  newPerson.hidden = !me.host;
  if (me.host) {
    const waiting = offered.people.filter((person) => !person.set_up);
    form.elements.person.innerHTML =
      `<option value="">Someone new</option>` + options(waiting, (person) => `${person.name} (already added)`);
    brandNew.hidden = false;
  }
  document.getElementById("who").textContent = me.host
    ? "2. Who is joining, and with what?"
    : `2. ${me.person}, set up your agents`;
  show("form");
}

document.getElementById("key-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  key = document.getElementById("key").value;
  complain("key-problem", "");
  try {
    me = await post("/office/admin/unlock");
    await open();
  } catch (error) {
    complain("key-problem", error.message === "Wrong password." ? "That password was not right." : error.message);
  }
});

form.elements.person.addEventListener("input", () => {
  brandNew.hidden = form.elements.person.value !== "";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  complain("join-problem", "");
  const fields = new FormData(form);
  try {
    let personId = null;
    if (me.host) {
      personId = Number(fields.get("person")) || null;
      if (!personId) {
        if (!fields.get("name").trim() || !fields.get("password")) {
          throw new Error("Give the new person a name and a password.");
        }
        const made = await post("/office/admin/people", {
          name: fields.get("name"),
          password: fields.get("password"),
          rank: Number(fields.get("rank")) || 0,
        });
        personId = made.id;
        // If the next step fails they are still added, so offer them by name from now on.
        form.elements.person.insertAdjacentHTML("beforeend",
          `<option value="${made.id}">${escapeHtml(made.name)} (already added)</option>`);
        form.elements.person.value = String(made.id);
        brandNew.hidden = true;
      }
    }
    const joined = await post("/office/join", {
      person_id: personId,
      company: fields.get("company"),
      captain_name: fields.get("captain_name"),
      personality: fields.get("personality"),
      team_name: fields.get("team_name"),
      template_id: Number(fields.get("template_id")),
      project_id: Number(fields.get("project_id")),
    });
    document.getElementById("done-words").textContent =
      `${joined.person} has a floor of their own in ${joined.company}, with ${joined.captain} as Captain and the team ${joined.team}. ${joined.note || ""}`;
    show("done");
  } catch (error) {
    complain("join-problem", error.message);
  }
});

document.getElementById("again").addEventListener("click", () => {
  form.reset();
  open();
});
