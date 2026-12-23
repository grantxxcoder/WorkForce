// The Scorecard view: the three numbers that say whether the workforce earns its keep,
// this week against last, with eight weeks of history and a line per team.
import { workspaceHeaders } from "./workspace.js";
const view = document.getElementById("scorecard-view");
const tiles = document.getElementById("score-tiles");
const extra = document.getElementById("score-extra");
const tip = document.getElementById("score-tip");
const REFRESH_MS = 30000;
const escapeHtml = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

let timer = null;
let drawn = "";

const pct = (share) => (share == null ? "–" : `${Math.round(share * 100)}%`);
const usd = (value) => (value == null ? "–" : `$${value.toFixed(2)}`);
const wait = (minutes) => {
  if (minutes == null) return "–";
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 60 * 24) return `${(minutes / 60).toFixed(1)} h`;
  return `${(minutes / 60 / 24).toFixed(1)} d`;
};
const shortDate = (iso) =>
  new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });

// Each number, and which way is better. `value` reads a week; `say` writes it.
const METRICS = [
  {
    key: "pass", title: "First-time pass", better: "up",
    value: (week) => week.pass_rate, say: pct,
    under: (week) => (week.merged ? `${week.first_time} of ${week.merged} merged went through first time` : "Nothing merged yet"),
  },
  {
    key: "cost", title: "Cost per merged change", better: "down",
    value: (week) => week.cost_per_merge_usd, say: usd,
    under: (week) => `${usd(week.spend_usd)} spent in all`,
  },
  {
    key: "you", title: "Needed you", better: "down",
    value: (week) => week.needed_you, say: (value) => String(value ?? "–"),
    under: (week) => {
      const kinds = week.needed_you_by_kind;
      return `${kinds.questions} questions · ${kinds.signoffs} sign-offs · ${kinds.blocked} stuck · median wait ${wait(week.median_wait_minutes)}`;
    },
  },
];

function change(metric, now, before) {
  const a = metric.value(now);
  const b = metric.value(before);
  if (a == null || b == null || a === b) return "";
  const better = metric.better === "up" ? a > b : a < b;
  const words = metric.key === "pass" ? `${Math.abs(Math.round((a - b) * 100))} pts`
    : metric.key === "cost" ? usd(Math.abs(a - b)) : String(Math.abs(a - b));
  return `<span class="delta ${better ? "good" : "bad"}">${a > b ? "▲" : "▼"} ${words} <span>vs last week</span></span>`;
}

/** Eight weeks as thin columns, oldest on the left; this week marked as so far. */
function history(metric, weeks) {
  const rows = [...weeks].reverse();
  const values = rows.map(metric.value);
  const top = Math.max(...values.filter((value) => value != null), metric.key === "pass" ? 1 : 0) || 1;
  const width = 280;
  const height = 64;
  const gap = 6;
  const bar = (width - gap * (rows.length - 1)) / rows.length;
  const columns = rows.map((week, index) => {
    const value = values[index];
    const x = index * (bar + gap);
    const label = `${shortDate(week.week_of)}${week.so_far ? " (so far)" : ""}: ${value == null ? "nothing yet" : metric.say(value)}`;
    const h = value == null ? 0 : Math.max(2, (value / top) * (height - 4));
    const shape = value == null
      ? `<line x1="${x}" x2="${x + bar}" y1="${height - 1}" y2="${height - 1}" class="empty"/>`
      : `<path d="${roundedTop(x, height - h, bar, h)}" class="${week.so_far ? "now" : ""}"/>`;
    // The hit area is the whole column, taller and wider than the mark.
    return `${shape}<rect x="${x - gap / 2}" y="0" width="${bar + gap}" height="${height}" class="hit" data-tip="${escapeHtml(label)}"/>`;
  }).join("");
  return `<svg viewBox="0 0 ${width} ${height}" class="spark" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(metric.title)}, last ${rows.length} weeks">${columns}</svg>`;
}

function roundedTop(x, y, w, h) {
  const r = Math.min(4, w / 2, h);
  return `M${x} ${y + h}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h}Z`;
}

function draw(card) {
  const [now, before] = card.weeks;
  tiles.innerHTML = METRICS.map((metric) => `
    <article class="score">
      <h3>${metric.title}</h3>
      <p class="big">${metric.say(metric.value(now))}</p>
      ${before ? change(metric, now, before) : ""}
      <p class="under">${escapeHtml(metric.under(now))}</p>
      ${history(metric, card.weeks)}
    </article>`).join("");

  const rung = now.ladder;
  const climbed = [
    ["handed_on", "handed on"], ["retried", "retried"], ["bigger_model", "on a bigger model"],
    ["asked_up", "asked up the chain"],
  ].filter(([key]) => rung[key]).map(([key, words]) => `${rung[key]} ${words}`);
  const teams = now.teams.length ? `
    <table>
      <caption>By team, this week</caption>
      <thead><tr><th scope="col">Team</th><th scope="col">Merged</th><th scope="col">First time</th><th scope="col">Spent</th><th scope="col">Per merge</th></tr></thead>
      <tbody>${now.teams.map((team) => `
        <tr><th scope="row">${escapeHtml(team.team)}</th><td>${team.merged}</td><td>${pct(team.pass_rate)}</td>
          <td>${usd(team.spend_usd)}</td><td>${usd(team.cost_per_merge_usd)}</td></tr>`).join("")}</tbody>
    </table>` : `<p class="none">No team has done anything this week yet.</p>`;
  extra.innerHTML = `
    <section>
      <h3>When work failed</h3>
      <p>${climbed.length ? escapeHtml(climbed.join(", ")) : "Nothing failed this week."}
        ${rung.settled_below_you || rung.reached_you ? `<br>Asked up the chain: ${rung.settled_below_you} settled without you, ${rung.reached_you} reached you.` : ""}</p>
    </section>
    <section>${teams}</section>
    <p class="note">Week of ${shortDate(now.week_of)}${now.so_far ? ", so far" : ""}. Worked out from the records, no tokens spent. Columns show the last ${card.weeks.length} weeks; the brightest is this one.</p>`;
}

async function load() {
  let key = "";
  try {
    key = sessionStorage.getItem("office-password") || "";
  } catch {
    key = "";
  }
  try {
    const response = await fetch("/office/scorecard?weeks=8", {
      cache: "no-store",
      headers: { ...(key ? { "X-Office-Password": key } : {}), ...workspaceHeaders() },
    });
    if (!response.ok) return;
    const text = await response.text();
    if (text === drawn) return;
    drawn = text;
    draw(JSON.parse(text));
  } catch {
    // the office view already says when the server is out of reach
  }
}

view.addEventListener("pointerover", (event) => {
  const hit = event.target.closest("[data-tip]");
  tip.hidden = !hit;
  if (!hit) return;
  tip.textContent = hit.dataset.tip;
  const box = hit.getBoundingClientRect();
  tip.style.left = `${Math.min(innerWidth - 180, Math.max(8, box.left + box.width / 2 - 80))}px`;
  tip.style.top = `${box.top - 34}px`;
});
view.addEventListener("pointerleave", () => (tip.hidden = true));

// Each workspace has its own scorecard.
addEventListener("office:workspace", () => {
  if (!timer) return;
  drawn = "";
  load();
});

addEventListener("office:view", (event) => {
  clearInterval(timer);
  timer = null;
  if (event.detail.name !== "scorecard") return;
  drawn = "";
  load();
  timer = setInterval(load, REFRESH_MS);
});
