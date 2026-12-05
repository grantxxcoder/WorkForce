// The office view: a low-poly room per team, an agent at each desk, live from /office/state.
import * as THREE from "three";
import { OrbitControls } from "/office/static/vendor/OrbitControls.js";

const POLL_MS = 2000;
const ROOM = { width: 11, depth: 9, wall: 4.3, gap: 2.5 };
const BOARD_Y = 2.75; // high on the back wall, clear of the monitors and heads
// Side by side on a wide screen; one behind the other on a phone held upright.
const roomsPerRow = () => (innerWidth < innerHeight ? 1 : 3);
const MONO = 'ui-monospace, "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace';

const THEMES = {
  "midnight-neon": {
    label: "Midnight Neon", floor: 0x1e2450, wall: 0x2c3570, accent: 0x00e5ff, desk: 0x3d4690,
    body: 0x8f7cff, rug: 0x3a1f6b, screen: 0x66f0ff,
  },
  "nordic-wood": {
    label: "Nordic Wood", floor: 0xd8c39c, wall: 0xf0eadc, accent: 0x5f8f6e, desk: 0xb58450,
    body: 0x4f7c8a, rug: 0x9fb8a5, screen: 0xdff3ff,
  },
  "retro-terminal": {
    label: "Retro Terminal", floor: 0x0e1c0e, wall: 0x152a15, accent: 0x33ff66, desk: 0x234523,
    body: 0x3fae5a, rug: 0x0a2f14, screen: 0x4dff7c,
  },
  "sunset-studio": {
    label: "Sunset Studio", floor: 0x4a2a3d, wall: 0xe58a5b, accent: 0xffd166, desk: 0x8a4652,
    body: 0xff7a59, rug: 0xb5485d, screen: 0xffe2a8,
  },
};
// Each agent gets its own colour: its shirt in the room and the stripe on its cards.
const AGENT_COLOURS = [
  0xff6b6b, 0x4dabf7, 0xffd43b, 0x69db7c, 0xda77f2, 0xff922b, 0x38d9a9, 0xf783ac, 0xa9e34b, 0x748ffc,
];
const agentColour = (id) => AGENT_COLOURS[(id ?? 0) % AGENT_COLOURS.length];
const css = (value) => `#${value.toString(16).padStart(6, "0")}`;
const CAPTAIN_THEME_KEY = "workforce.captainTheme";
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

// ---------------------------------------------------------------- scene setup
const canvas = document.getElementById("scene");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0a0c14);
scene.fog = new THREE.Fog(0x0a0c14, 45, 110);

const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 300);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = !reducedMotion;
controls.maxPolarAngle = Math.PI / 2.15;
controls.minDistance = 6;
controls.maxDistance = 90;

scene.add(new THREE.HemisphereLight(0xffffff, 0x4a4f6a, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.5);
sun.position.set(14, 26, 18);
scene.add(sun);

const ground = new THREE.Mesh(
  new THREE.CircleGeometry(160, 48),
  new THREE.MeshStandardMaterial({ color: 0x0d1019, roughness: 1 }),
);
ground.rotation.x = -Math.PI / 2;
ground.position.y = -0.12;
scene.add(ground);

const office = new THREE.Group();
scene.add(office);

function resize() {
  const { innerWidth: width, innerHeight: height } = window;
  renderer.setSize(width, height, false);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}
addEventListener("resize", () => {
  resize();
  if (state && layoutSignature(state) !== layoutKey) {
    framed = false; // the phone was turned: lay the rooms out again and re-centre
    render(state);
  }
});
resize();

// ---------------------------------------------------------------- helpers
const flat = (color, extra = {}) =>
  new THREE.MeshStandardMaterial({ color, flatShading: true, roughness: 0.85, ...extra });

function box(width, height, depth, material, x = 0, y = 0, z = 0) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(width, height, depth), material);
  mesh.position.set(x, y, z);
  return mesh;
}

/** A text label that always faces the camera. `lines` is [{text, font, color}]. */
function makeLabel(lines, { background = "rgba(10,12,20,0.82)", scale = 1 } = {}) {
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false }));
  sprite.renderOrder = 10;
  sprite.userData.scale = scale;
  drawLabel(sprite, lines, background);
  return sprite;
}

function drawLabel(sprite, lines, background = "rgba(10,12,20,0.82)") {
  const pad = 18;
  const probe = document.createElement("canvas").getContext("2d");
  let width = 0;
  let height = pad;
  for (const line of lines) {
    probe.font = line.font;
    width = Math.max(width, probe.measureText(line.text).width);
    line.size = parseInt(line.font.match(/(\d+)px/)[1], 10);
    height += line.size * 1.3;
  }
  const canvasEl = document.createElement("canvas");
  canvasEl.width = Math.ceil(width + pad * 2);
  canvasEl.height = Math.ceil(height + pad * 0.6);
  const ctx = canvasEl.getContext("2d");
  ctx.fillStyle = background;
  ctx.beginPath();
  ctx.roundRect(0, 0, canvasEl.width, canvasEl.height, 16);
  ctx.fill();
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  let y = pad * 0.7;
  for (const line of lines) {
    ctx.font = line.font;
    ctx.fillStyle = line.color;
    ctx.shadowColor = line.glow || "transparent";
    ctx.shadowBlur = line.glow ? 14 : 0;
    ctx.fillText(line.text, canvasEl.width / 2, y);
    y += line.size * 1.3;
  }
  sprite.material.map?.dispose();
  sprite.material.map = new THREE.CanvasTexture(canvasEl);
  sprite.material.map.colorSpace = THREE.SRGBColorSpace;
  sprite.material.needsUpdate = true;
  const unit = 0.0095 * sprite.userData.scale;
  sprite.scale.set(canvasEl.width * unit, canvasEl.height * unit, 1);
}

const agentLabelLines = (agent) => [
  { text: agent.name, font: "700 44px system-ui, sans-serif", color: "#ffffff" },
  { text: agent.role, font: "400 26px system-ui, sans-serif", color: "#aab3c5" },
  agent.online
    ? { text: "[ONLINE]", font: `700 34px ${MONO}`, color: "#3dff8f", glow: "#3dff8f" }
    : { text: "[OFFLINE]", font: `700 34px ${MONO}`, color: "#ff5468", glow: "#ff5468" },
];

// ---------------------------------------------------------------- the wall board
const BOARD = { width: 6.8, height: 2.3, px: 1360, py: 460, header: 60, pad: 10, cardH: 54, gap: 8 };
const BOARD_ROWS = Math.floor((BOARD.py - BOARD.header - BOARD.pad) / (BOARD.cardH + BOARD.gap));

/** A kanban board drawn on a wall. Cards slide to their new column when a task moves. */
class WallBoard {
  constructor(accent) {
    this.accent = css(accent);
    this.canvas = document.createElement("canvas");
    this.canvas.width = BOARD.px;
    this.canvas.height = BOARD.py;
    this.texture = new THREE.CanvasTexture(this.canvas);
    this.texture.colorSpace = THREE.SRGBColorSpace;
    this.texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
    this.mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(BOARD.width, BOARD.height),
      new THREE.MeshBasicMaterial({ map: this.texture }),
    );
    this.cards = new Map(); // task id -> { x, y, tx, ty, alpha, width, card }
    this.columns = [];
    this.dirty = true;
  }

  update(columns) {
    this.columns = columns;
    const columnWidth = BOARD.px / columns.length;
    const seen = new Set();
    columns.forEach((column, index) => {
      const extra = column.cards.length - BOARD_ROWS;
      const shown = extra > 0 || column.hidden ? BOARD_ROWS - 1 : BOARD_ROWS;
      column.more = Math.max(0, column.cards.length - shown) + (column.hidden || 0);
      column.cards.slice(0, shown).forEach((card, row) => {
        const tx = index * columnWidth + BOARD.pad;
        const ty = BOARD.header + row * (BOARD.cardH + BOARD.gap);
        let entry = this.cards.get(card.id);
        if (!entry) {
          entry = { x: tx, y: ty, alpha: 0 };
          this.cards.set(card.id, entry);
        }
        Object.assign(entry, { tx, ty, card, width: columnWidth - BOARD.pad * 2 });
        seen.add(card.id);
      });
    });
    for (const id of [...this.cards.keys()]) if (!seen.has(id)) this.cards.delete(id);
    this.dirty = true;
  }

  tick(dt) {
    let moving = false;
    for (const entry of this.cards.values()) {
      const dx = entry.tx - entry.x;
      const dy = entry.ty - entry.y;
      entry.moving = Math.abs(dx) + Math.abs(dy) > 0.5;
      if (!entry.moving && entry.alpha >= 1) continue;
      moving = true;
      if (reducedMotion) {
        Object.assign(entry, { x: entry.tx, y: entry.ty, alpha: 1, moving: false });
      } else {
        const ease = 1 - Math.exp(-dt * 5);
        entry.x += dx * ease;
        entry.y += dy * ease;
        entry.alpha = Math.min(1, entry.alpha + dt * 3);
      }
    }
    if (moving || this.dirty) this.draw();
    this.dirty = false;
  }

  draw() {
    const ctx = this.canvas.getContext("2d");
    const columnWidth = BOARD.px / Math.max(1, this.columns.length);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#11141d";
    ctx.fillRect(0, 0, BOARD.px, BOARD.py);
    ctx.textBaseline = "middle";
    this.columns.forEach((column, index) => {
      const x = index * columnWidth;
      if (index) {
        ctx.fillStyle = "rgba(255,255,255,0.08)";
        ctx.fillRect(x - 1, 8, 2, BOARD.py - 16);
      }
      ctx.font = `700 26px ${MONO}`;
      ctx.fillStyle = this.accent;
      ctx.textAlign = "left";
      ctx.fillText(column.label.toUpperCase(), x + BOARD.pad + 4, BOARD.header / 2);
      ctx.fillStyle = "#8f98ab";
      ctx.textAlign = "right";
      ctx.fillText(String(column.cards.length + (column.hidden || 0)), x + columnWidth - BOARD.pad - 4,
        BOARD.header / 2);
      if (column.more) {
        ctx.font = `600 22px ${MONO}`;
        ctx.textAlign = "left";
        ctx.fillText(`+${column.more} more`, x + BOARD.pad + 4,
          BOARD.header + (BOARD_ROWS - 1) * (BOARD.cardH + BOARD.gap) + BOARD.cardH / 2);
      }
    });
    const entries = [...this.cards.values()].sort((a, b) => Number(a.moving) - Number(b.moving));
    for (const entry of entries) this.drawCard(ctx, entry);
    this.texture.needsUpdate = true;
  }

  drawCard(ctx, entry) {
    const { x, y, width, card, alpha, moving } = entry;
    ctx.globalAlpha = alpha;
    ctx.shadowColor = moving ? "rgba(0,0,0,0.7)" : "transparent";
    ctx.shadowBlur = moving ? 22 : 0;
    ctx.shadowOffsetY = moving ? 8 : 0;
    ctx.fillStyle = moving ? "#323a52" : "#232838";
    ctx.beginPath();
    ctx.roundRect(x, y, width, BOARD.cardH, 10);
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.fillStyle = card.assignee_id ? css(agentColour(card.assignee_id)) : "#5c6475";
    ctx.beginPath();
    ctx.roundRect(x, y, 12, BOARD.cardH, [10, 0, 0, 10]);
    ctx.fill();
    if (card.blocked) {
      ctx.strokeStyle = "#ff5468";
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.roundRect(x + 2, y + 2, width - 4, BOARD.cardH - 4, 9);
      ctx.stroke();
    }
    ctx.font = "600 20px system-ui, sans-serif";
    ctx.fillStyle = "#eef1f7";
    ctx.textAlign = "left";
    const lines = wrapTwoLines(ctx, `#${card.id} ${card.title}`, width - 32);
    const top = y + BOARD.cardH / 2 - (lines.length - 1) * 11.5 + 1;
    lines.forEach((line, index) => ctx.fillText(line, x + 22, top + index * 23));
    ctx.globalAlpha = 1;
  }
}

/** Break text over at most two lines; the second is shortened if there is more. */
function wrapTwoLines(ctx, text, maxWidth) {
  if (ctx.measureText(text).width <= maxWidth) return [text];
  const words = text.split(" ");
  let first = "";
  while (words.length && ctx.measureText(`${first} ${words[0]}`.trim()).width <= maxWidth) {
    first = `${first} ${words.shift()}`.trim();
  }
  if (!first) return [fit(ctx, text, maxWidth)]; // one very long word
  return [first, fit(ctx, words.join(" "), maxWidth)];
}

/** Shorten text with an ellipsis until it fits `maxWidth` in the current font. */
function fit(ctx, text, maxWidth) {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let cut = text.length;
  while (cut > 1 && ctx.measureText(`${text.slice(0, cut)}...`).width > maxWidth) cut -= 1;
  return `${text.slice(0, cut).trimEnd()}...`;
}

// ---------------------------------------------------------------- building rooms
const rooms = new Map(); // room id -> { group, agents: Map(agent id -> figure) }
const figures = new Map(); // agent id -> figure
const pickable = []; // meshes the pointer can hit

function themeFor(room) {
  const key = room.theme || localStorage.getItem(CAPTAIN_THEME_KEY) || "sunset-studio";
  return THEMES[key] || THEMES["midnight-neon"];
}

function buildRoom(room, index) {
  const theme = themeFor(room);
  const group = new THREE.Group();
  const column = index % roomsPerRow();
  const row = Math.floor(index / roomsPerRow());
  group.position.set(column * (ROOM.width + ROOM.gap), 0, row * (ROOM.depth + ROOM.gap));

  const { width, depth, wall } = ROOM;
  group.add(box(width, 0.24, depth, flat(theme.floor), 0, -0.12, 0));
  group.add(box(width, wall, 0.25, flat(theme.wall), 0, wall / 2, -depth / 2));
  group.add(box(0.25, wall, depth, flat(theme.wall), -width / 2, wall / 2, 0));
  const glow = flat(theme.accent, { emissive: theme.accent, emissiveIntensity: 0.9 });
  group.add(box(width, 0.1, 0.3, glow, 0, wall + 0.05, -depth / 2));
  group.add(box(0.3, 0.1, depth, glow, -width / 2, wall + 0.05, 0));
  group.add(box(width * 0.62, 0.03, depth * 0.5, flat(theme.rug), 0.4, 0.02, 0.6));

  // A window and a plant, so rooms are not bare boxes.
  group.add(box(0.06, 1.3, 2.6, flat(0x9fd8ff, { emissive: 0x4a90c2, emissiveIntensity: 0.5 }),
    -width / 2 + 0.16, 1.9, 1.2));
  const plant = new THREE.Group();
  plant.add(box(0.45, 0.45, 0.45, flat(0x7a5a45), 0, 0.22, 0));
  const leaves = new THREE.Mesh(new THREE.IcosahedronGeometry(0.5, 0), flat(0x3f9b5c));
  leaves.position.y = 0.85;
  plant.add(leaves);
  plant.position.set(width / 2 - 0.8, 0, -depth / 2 + 0.8);
  group.add(plant);

  const sign = makeLabel(
    [
      { text: room.name.toUpperCase(), font: `700 40px ${MONO}`, color: "#ffffff" },
      ...(room.paused ? [{ text: "[PAUSED]", font: `700 28px ${MONO}`, color: "#ffb020" }] : []),
    ],
    { scale: 1.5 },
  );
  sign.position.set(0, wall + 1.0, -depth / 2);
  sign.userData.roomId = room.id;
  group.add(sign);
  pickable.push(sign);

  const board = new WallBoard(theme.accent);
  board.mesh.position.set(0.6, BOARD_Y, -depth / 2 + 0.2);
  board.mesh.userData.boardRoomId = room.id;
  board.update(room.board);
  const frame = box(BOARD.width + 0.24, BOARD.height + 0.24, 0.06, flat(0x05060a));
  frame.position.set(0.6, BOARD_Y, -depth / 2 + 0.15);
  group.add(frame);
  group.add(board.mesh);
  pickable.push(board.mesh);

  const entry = { group, agents: new Map(), board };
  room.agents.forEach((agent, seat) => {
    const figure = buildDesk(agent, theme, seat, room.agents.length);
    group.add(figure.group);
    entry.agents.set(agent.id, figure);
    figures.set(agent.id, figure);
  });
  office.add(group);
  rooms.set(room.id, entry);
}

function buildDesk(agent, theme, seat, count) {
  const perRow = Math.min(3, Math.max(1, Math.ceil(count / 2)));
  const column = seat % perRow;
  const row = Math.floor(seat / perRow);
  const spacing = 3.2;
  const group = new THREE.Group();
  group.position.set((column - (perRow - 1) / 2) * spacing + 0.4, 0, -1.6 + row * 3.4);

  const desk = flat(theme.desk);
  group.add(box(2.0, 0.1, 1.0, desk, 0, 0.95, 0));
  for (const [x, z] of [[-0.9, -0.4], [0.9, -0.4], [-0.9, 0.4], [0.9, 0.4]]) {
    group.add(box(0.1, 0.95, 0.1, desk, x, 0.475, z));
  }
  group.add(box(0.9, 0.56, 0.06, flat(0x15171f), 0, 1.42, -0.3));
  group.add(box(0.08, 0.2, 0.08, flat(0x15171f), 0, 1.08, -0.3));
  const screen = box(0.8, 0.46, 0.02, new THREE.MeshStandardMaterial({
    color: 0x050608, emissive: theme.screen, emissiveIntensity: 0,
  }), 0, 1.42, -0.26);
  group.add(screen);
  group.add(box(0.7, 0.04, 0.25, flat(0x2a2d38), 0, 1.02, 0.15));

  // The agent: a simple low-poly person sitting behind the desk, facing the screen.
  const person = new THREE.Group();
  person.position.set(0, 0, 0.95);
  const skin = flat(0xf0c8a0);
  const clothes = flat(agentColour(agent.id));
  person.add(box(0.7, 0.12, 0.7, flat(0x2a2d38), 0, 0.55, 0)); // chair seat
  person.add(box(0.7, 0.8, 0.1, flat(0x2a2d38), 0, 1.0, 0.36)); // chair back
  const torso = new THREE.Mesh(new THREE.CylinderGeometry(0.26, 0.32, 0.75, 6), clothes);
  torso.position.y = 1.0;
  const head = new THREE.Mesh(new THREE.IcosahedronGeometry(0.24, 0), skin);
  head.position.y = 1.62;
  const armLeft = box(0.12, 0.12, 0.6, clothes, -0.33, 1.08, -0.32);
  const armRight = box(0.12, 0.12, 0.6, clothes, 0.33, 1.08, -0.32);
  person.add(torso, head, armLeft, armRight);
  if (agent.kind === "captain") {
    const cap = new THREE.Mesh(new THREE.CylinderGeometry(0.27, 0.27, 0.14, 8), flat(0xffffff));
    cap.position.y = 1.86;
    const peak = box(0.4, 0.04, 0.22, flat(0x1c2333), 0, 1.8, -0.26);
    person.add(cap, peak);
  } else if (agent.kind === "lead") {
    const band = new THREE.Mesh(new THREE.TorusGeometry(0.25, 0.04, 4, 8), flat(0xffd166));
    band.rotation.x = Math.PI / 2;
    band.position.y = 1.72;
    person.add(band);
  }
  group.add(person);

  const alert = makeLabel([{ text: "!", font: `900 80px ${MONO}`, color: "#1a1200" }],
    { background: "#ffb020", scale: 0.8 });
  alert.position.set(0.55, 2.55, 0.95);
  alert.visible = false;
  group.add(alert);

  const label = makeLabel(agentLabelLines(agent));
  label.position.set(0, 3.05, 0.95);
  label.userData.agentId = agent.id;
  group.add(label);

  for (const mesh of [torso, head, label]) {
    mesh.userData.agentId = agent.id;
    pickable.push(mesh);
  }
  return {
    group, person, head, torso, arms: [armLeft, armRight], screen, alert, label,
    phase: Math.random() * Math.PI * 2, state: null, online: null,
  };
}

function applyAgent(figure, agent) {
  if (figure.online !== agent.online) {
    drawLabel(figure.label, agentLabelLines(agent));
    figure.online = agent.online;
  }
  figure.state = agent.state;
  figure.alert.visible = agent.state === "blocked";
  figure.screen.material.emissiveIntensity = agent.state === "working" ? 1.1 : 0.05;
  // Idle agents lean back from the desk; working agents sit up to it.
  figure.person.rotation.x = agent.state === "working" ? 0 : 0.16;
  figure.torso.material.opacity = 1;
}

// ---------------------------------------------------------------- state from the server
let state = null;
let layoutKey = "";
let selected = null; // { kind: "agent" | "room", id }
let framed = false;

function layoutSignature(data) {
  const captainTheme = localStorage.getItem(CAPTAIN_THEME_KEY) || "";
  return JSON.stringify([
    captainTheme,
    roomsPerRow(),
    data.rooms.map((room) => [room.id, room.name, room.theme, room.paused,
      room.agents.map((agent) => [agent.id, agent.name, agent.role, agent.kind])]),
  ]);
}

function rebuild(data) {
  for (const child of [...office.children]) office.remove(child);
  rooms.clear();
  figures.clear();
  pickable.length = 0;
  data.rooms.forEach(buildRoom);
  for (const figure of figures.values()) figure.online = null; // force labels to redraw
}

function frameOffice(count) {
  const columns = Math.min(count, roomsPerRow());
  const rowsCount = Math.ceil(count / roomsPerRow());
  const spanX = columns * (ROOM.width + ROOM.gap) - ROOM.gap;
  const spanZ = rowsCount * (ROOM.depth + ROOM.gap) - ROOM.gap;
  const centre = new THREE.Vector3((spanX - ROOM.width) / 2, 1, (spanZ - ROOM.depth) / 2);
  const portrait = innerWidth < innerHeight;
  const reach = portrait
    ? Math.max(spanX * 2.4, spanZ * 1.45) + 6
    : Math.max(spanX * 0.8, spanZ * 1.25) + 6;
  controls.target.copy(centre);
  camera.position.set(centre.x + reach * 0.18, reach * 0.72, centre.z + reach * 0.8);
  controls.update();
}

function render(data) {
  state = data;
  const key = layoutSignature(data);
  if (key !== layoutKey) {
    layoutKey = key;
    rebuild(data);
  }
  if (!framed && data.rooms.length) {
    frameOffice(data.rooms.length);
    framed = true;
  }
  for (const room of data.rooms) {
    rooms.get(room.id)?.board.update(room.board);
    for (const agent of room.agents) {
      const figure = figures.get(agent.id);
      if (figure) applyAgent(figure, agent);
    }
  }
  renderSummary(data.summary);
  if (selected) renderPanel();
}

async function poll() {
  try {
    const response = await fetch("/office/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    render(await response.json());
    document.getElementById("offline").hidden = true;
  } catch (error) {
    document.getElementById("offline").hidden = false;
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

// ---------------------------------------------------------------- HUD and panel
const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

function renderSummary(summary) {
  document.getElementById("summary").innerHTML = `
    <li class="working"><b>${summary.working}</b> working</li>
    <li class="blocked"><b>${summary.blocked}</b> blocked</li>
    <li class="waiting"><b>${summary.waiting_on_owner}</b> waiting on you</li>
    <li>today <b>$${summary.spent_today_usd.toFixed(2)}</b></li>`;
}

const clock = (iso) =>
  new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`)
    .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function findAgent(id) {
  for (const room of state.rooms) {
    const agent = room.agents.find((candidate) => candidate.id === id);
    if (agent) return agent;
  }
  return null;
}

function agentPanel(agent) {
  const status = agent.online
    ? '<span class="status online">[ONLINE]</span>'
    : '<span class="status offline">[OFFLINE]</span>';
  const blocked = agent.state === "blocked" ? '<span class="status blocked-tag">BLOCKED</span>' : "";
  const task = agent.task
    ? `<p>#${agent.task.id} ${escapeHtml(agent.task.title)}</p>
       <p class="none">${escapeHtml(agent.task.status.replaceAll("_", " "))}</p>`
    : '<p class="none">No task assigned.</p>';
  const log = agent.log.length
    ? `<ul class="log">${agent.log.map((entry) => `
        <li class="${entry.ok ? "" : "failed"}">
          <span class="meta">${clock(entry.at)} &middot; ${escapeHtml(entry.about)}
            &middot; $${entry.cost_usd.toFixed(3)}${entry.ok ? "" : " &middot; FAILED"}</span>
          <span class="text">${escapeHtml(entry.text)}</span>
        </li>`).join("")}</ul>`
    : '<p class="none">Nothing yet.</p>';
  return `
    <h2>${escapeHtml(agent.name)}</h2>
    <p class="role">${escapeHtml(agent.role)}</p>
    <p>${status}${blocked}</p>
    <h3>Right now</h3>
    <p>${agent.doing ? escapeHtml(agent.doing) : '<span class="none">Not running.</span>'}</p>
    <h3>Current task</h3>${task}
    <h3>Recent output</h3>${log}`;
}

function roomPanel(room) {
  const current = room.theme || localStorage.getItem(CAPTAIN_THEME_KEY) || "sunset-studio";
  const swatches = state.themes.map((key) => {
    const theme = THEMES[key];
    return `<button type="button" data-theme="${key}" aria-pressed="${key === current}">
      <span class="swatch" style="background:linear-gradient(135deg, ${css(theme.wall)} 50%,
        ${css(theme.accent)} 50%)"></span>${theme.label}</button>`;
  }).join("");
  const members = room.agents.map((agent) => `
    <li><button type="button" data-agent="${agent.id}">${escapeHtml(agent.name)}</button>
      <span class="none">${escapeHtml(agent.role)}</span></li>`).join("");
  return `
    <h2>${escapeHtml(room.name)}</h2>
    <p class="role">${room.paused ? "Paused" : `${room.agents.length} in this room`}</p>
    <h3>Theme</h3><div class="themes">${swatches}</div>
    <h3>Who is here</h3><ul class="members">${members}</ul>`;
}

function boardPanel(room) {
  const title = room.id === "captain" ? "All teams" : escapeHtml(room.name);
  const columns = room.board.map((column) => {
    const cards = column.cards.map((card) => {
      const who = card.assignee_id ? findAgent(card.assignee_id)?.label : null;
      return `<li class="${card.blocked ? "stuck" : ""}"
          style="border-left-color:${card.assignee_id ? css(agentColour(card.assignee_id)) : "#5c6475"}">
        <span class="text">#${card.id} ${escapeHtml(card.title)}</span>
        <span class="meta">${escapeHtml(who || "unassigned")}${card.blocked ? " &middot; BLOCKED" : ""}</span>
      </li>`;
    }).join("");
    const more = column.hidden ? `<p class="none">+${column.hidden} older</p>` : "";
    return `<h3>${column.label} &middot; ${column.cards.length + (column.hidden || 0)}</h3>
      ${cards ? `<ul class="log cards">${cards}</ul>` : '<p class="none">Nothing here.</p>'}${more}`;
  }).join("");
  return `<h2>${title}</h2><p class="role">Task board</p>${columns}`;
}

function renderPanel() {
  const body = document.getElementById("panel-body");
  const scroll = document.getElementById("panel").scrollTop;
  if (selected.kind === "board") {
    const room = state.rooms.find((candidate) => candidate.id === selected.id);
    if (!room) return closePanel();
    body.innerHTML = boardPanel(room);
  } else if (selected.kind === "agent") {
    const agent = findAgent(selected.id);
    if (!agent) return closePanel();
    body.innerHTML = agentPanel(agent);
  } else {
    const room = state.rooms.find((candidate) => candidate.id === selected.id);
    if (!room) return closePanel();
    body.innerHTML = roomPanel(room);
  }
  document.getElementById("panel").hidden = false;
  document.getElementById("panel").scrollTop = scroll;
}

function select(kind, id) {
  selected = { kind, id };
  document.getElementById("panel").scrollTop = 0;
  renderPanel();
  document.getElementById("hint").style.opacity = 0;
}

function closePanel() {
  selected = null;
  document.getElementById("panel").hidden = true;
}

document.getElementById("close").addEventListener("click", closePanel);
addEventListener("keydown", (event) => event.key === "Escape" && closePanel());

document.getElementById("panel-body").addEventListener("click", async (event) => {
  const agentButton = event.target.closest("[data-agent]");
  if (agentButton) return select("agent", Number(agentButton.dataset.agent));
  const themeButton = event.target.closest("[data-theme]");
  if (!themeButton || !selected) return;
  if (selected.id === "captain") {
    localStorage.setItem(CAPTAIN_THEME_KEY, themeButton.dataset.theme);
    render(state);
    return;
  }
  await fetch(`/office/teams/${selected.id}/theme`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: themeButton.dataset.theme }),
  });
  const response = await fetch("/office/state", { cache: "no-store" });
  if (response.ok) render(await response.json());
});

// ---------------------------------------------------------------- picking
const raycaster = new THREE.Raycaster();
let pressedAt = null;

canvas.addEventListener("pointerdown", (event) => {
  pressedAt = { x: event.clientX, y: event.clientY };
});

canvas.addEventListener("pointerup", (event) => {
  if (!pressedAt || Math.hypot(event.clientX - pressedAt.x, event.clientY - pressedAt.y) > 6) return;
  const pointer = new THREE.Vector2(
    (event.clientX / innerWidth) * 2 - 1,
    -(event.clientY / innerHeight) * 2 + 1,
  );
  raycaster.setFromCamera(pointer, camera);
  const hit = raycaster.intersectObjects(pickable, false)[0];
  if (!hit) return;
  const { agentId, roomId, boardRoomId } = hit.object.userData;
  if (agentId !== undefined) select("agent", agentId);
  else if (roomId !== undefined) select("room", roomId);
  else if (boardRoomId !== undefined) select("board", boardRoomId);
});

// ---------------------------------------------------------------- animation
const timer = new THREE.Clock();
const scratch = new THREE.Vector3();
let time = 0;

function animate() {
  const dt = Math.min(timer.getDelta(), 0.1);
  time += dt;
  for (const room of rooms.values()) room.board.tick(dt);
  for (const figure of figures.values()) {
    const t = time * 9 + figure.phase;
    if (figure.state === "working" && !reducedMotion) {
      figure.arms[0].position.y = 1.08 + Math.sin(t) * 0.035;
      figure.arms[1].position.y = 1.08 + Math.cos(t * 1.15) * 0.035;
      figure.head.rotation.y = Math.sin(time * 0.9 + figure.phase) * 0.18;
      figure.screen.material.emissiveIntensity = 1.0 + Math.sin(t * 0.6) * 0.18;
    } else {
      figure.arms[0].position.y = figure.arms[1].position.y = 1.08;
      figure.head.rotation.y = 0;
      // A slow breath, so idle agents do not look frozen.
      figure.torso.scale.y = reducedMotion ? 1 : 1 + Math.sin(time * 1.2 + figure.phase) * 0.012;
    }
    if (figure.alert.visible && !reducedMotion) {
      figure.alert.position.y = 2.55 + Math.sin(time * 4 + figure.phase) * 0.08;
    }
    // Name tags fade as the camera comes close, so they never hide the wall board.
    const distance = camera.position.distanceTo(figure.label.getWorldPosition(scratch));
    figure.label.material.opacity = THREE.MathUtils.clamp((distance - 6) / 6, 0, 1);
  }
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(animate);
}

function toScreen(object) {
  const point = object.getWorldPosition(new THREE.Vector3()).project(camera);
  return { x: ((point.x + 1) / 2) * innerWidth, y: ((1 - point.y) / 2) * innerHeight };
}

// A small handle for scripting the view (used by its tests).
window.workforceOffice = {
  select,
  closePanel,
  screenPositionOf(agentId) {
    return toScreen(figures.get(agentId).head);
  },
  screenPositionOfBoard(roomId) {
    return toScreen(rooms.get(roomId).board.mesh);
  },
  isBoardMoving(roomId) {
    return [...rooms.get(roomId).board.cards.values()].some((entry) => entry.moving);
  },
  /** Move the camera to face one room's wall board. */
  faceBoard(roomId) {
    const centre = rooms.get(roomId).board.mesh.getWorldPosition(new THREE.Vector3());
    controls.target.copy(centre);
    camera.position.set(centre.x, centre.y + 0.6, centre.z + 7.2);
    controls.update();
  },
};

setTimeout(() => (document.getElementById("hint").style.opacity = 0), 9000);
poll();
animate();
