// The office view: a themed low-poly room per team, an agent at each desk, live from
// /office/state. Furniture lives in props.js; shared drawing helpers in kit.js.
import * as THREE from "three";
import { OrbitControls } from "/office/static/vendor/OrbitControls.js";
import { MONO, blob, box, css, cylinder, drawLabel, flat, glow, makeLabel } from "./kit.js";
import * as props from "./props.js";
import * as campus from "./campus.js";
import * as factoryFloor from "./factory.js";
import * as siteParts from "./site.js";
import { createWorld } from "./world.js";
import { HATTED, SKIN, asNumber, lookOf } from "./looks.js";

const POLL_MS = 2000;
const ROOM = { width: 14, depth: 11, wall: 4.3, gap: 1.2, corridor: 3.4 };
const PITCH = { x: ROOM.width + ROOM.gap, z: ROOM.depth + ROOM.corridor + 0.6 };
const BOARD_AT = { x: -2.4, y: 2.75 }; // high on the back wall, clear of monitors and heads
const WALK_SPEED = 2.6; // units per second, for an agent with nowhere it has to be
const WALK_PACE = [0.7, 1.3]; // each agent's own share of that speed
const REST_SECONDS = [20, 110]; // how long an idle agent stays in one place
const LINGER_SECONDS = [2, 25]; // how long it stays at its desk once work ends
const between = (low, high) => low + Math.random() * (high - low);
// An agent who is called to work runs, and no run is allowed to take longer than this:
// work can be over in seconds, and the desk must be reached while the agent is online.
const RUN_SPEED = 6.5;
const LONGEST_RUN_SECONDS = 4;
// The rooms form two wings either side of an open atrium, with the Captain's office at
// its head. The shape is the same in a tall window; only the camera stands further back.
const ATRIUM_HALF = 10; // half the width of the open space between the wings
const WING_X = ATRIUM_HALF + ROOM.corridor + ROOM.depth / 2;
const HEAD_Z = -(8 + ROOM.corridor + ROOM.depth / 2);
/** Where a room stands and which way its door faces. Every door opens onto the atrium:
 * the Captain's from the head, the left wing's to the right, the right wing's to the left. */
function roomPlace(index) {
  if (index === 0) return { x: 0, z: HEAD_Z, turn: 0 };
  const wing = index - 1;
  const left = wing % 2 === 0;
  return { x: left ? -WING_X : WING_X, z: Math.floor(wing / 2) * PITCH.x, turn: left ? Math.PI / 2 : -Math.PI / 2 };
}
const wingLength = (count) => Math.max(1, Math.ceil((count - 1) / 2)) * PITCH.x;
/** A place given in one group's own coordinates, as seen from the whole office, and back. */
const toWorld = (group, spot) => {
  const point = group.localToWorld(new THREE.Vector3(spot.x, 0, spot.z));
  return { ...spot, x: point.x, z: point.z, face: (spot.face || 0) + group.rotation.y };
};
const toLocal = (group, spot) => {
  const point = group.worldToLocal(new THREE.Vector3(spot.x, 0, spot.z));
  return { ...spot, x: point.x, z: point.z, face: (spot.face || 0) - group.rotation.y };
};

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
  // The whole-office look chosen with the theme switch: the Smart Operator design
  // system's cream base (Bone 2 floor, Bone 3 rug) with its earthy greens (Olive walls,
  // Sage trim, Ink furniture) and Clay as the one warm accent.
  "smart-operator": {
    label: "Smart Operator AI", floor: 0xefead9, wall: 0x5a6048, accent: 0xa7b08a, desk: 0x2a2e23,
    body: 0xb86b3f, rug: 0xe4dec7, screen: 0xf7f5ed,
  },
  // The Burrow, where the Archivist keeps the binder: earth, lamplight and old paper.
  // Like the gym, it is not offered as a team theme.
  burrow: {
    label: "The Burrow", floor: 0x3b2c20, wall: 0x6e4f36, accent: 0xc48b2b, desk: 0x4a3524,
    body: 0xb86b3f, rug: 0x8e3b1a, screen: 0xf3e5c6,
  },
  // The Training Room always looks like this; it is not offered as a team theme.
  "iron-gym": {
    label: "Iron Gym", floor: 0x23262e, wall: 0x3b404d, accent: 0xff4d3d, desk: 0x2b2f3a,
    body: 0xff4d3d, rug: 0x14161b, screen: 0xffb199,
  },
};
const TRAINING_ROOM = "training";
const BURROW = "burrow";
// What furnishes each theme, beyond the sofa and coffee corner every room has:
// something against the left wall, something in the corner, and one thing for fun.
const FURNISHING = {
  "midnight-neon": { wall: props.bookshelf, corner: props.standingLamp, fun: props.arcade },
  "nordic-wood": { wall: props.bookshelf, corner: props.coatRack, fun: props.pingPong },
  "retro-terminal": { wall: props.filingCabinets, corner: props.standingLamp, fun: props.vendingMachine },
  "sunset-studio": { wall: props.filingCabinets, corner: props.coatRack, fun: props.beanBags },
  "iron-gym": { wall: props.dumbbellRack, corner: props.punchBag, fun: props.weightBench },
  burrow: { wall: props.bookshelf, corner: props.standingLamp, fun: props.beanBags },
};
const SO_MODE = "smart-operator";
const SO_POSTER = { background: "#F7F5ED", accent: "#5A6048", text: "#2A2E23", soft: "#A7B08A" };
// In the Smart Operator look every room shares one palette, so the furniture is what
// tells rooms apart: each room draws its own combination, the same one every time.
const SO_CHOICES = {
  wall: [props.bookshelf, props.filingCabinets],
  corner: [props.standingLamp, props.coatRack],
  fun: [props.arcade, props.pingPong, props.vendingMachine, props.beanBags],
};
// Six characters from the one palette: which green or cream is on the walls, which earthy
// colour is the accent, what the furniture is made of, and what kind of rug is down.
const INK = 0x2a2e23, MOSS = 0x3e4433, OLIVE = 0x5a6048, OLIVE_2 = 0x6e7556, SAGE = 0xa7b08a;
const BONE = 0xf7f5ed, BONE_2 = 0xefead9, BONE_3 = 0xe4dec7, PAPER = 0xfbf9f2;
const CLAY = 0xb86b3f, CLAY_2 = 0xd97b43, RUST = 0x8e3b1a, AMBER = 0xc48b2b;
const SO_ROOMS = [
  { wall: OLIVE, accent: SAGE, desk: INK, floor: BONE_2, rug: BONE_3, rugStyle: "bordered", rug2: OLIVE_2 },
  { wall: MOSS, accent: CLAY_2, desk: INK, floor: BONE, rug: SAGE, rugStyle: "rings", rug2: BONE_3 },
  { wall: BONE_3, accent: OLIVE, desk: MOSS, floor: PAPER, rug: SAGE, rugStyle: "stripes", rug2: OLIVE_2 },
  { wall: INK, accent: AMBER, desk: CLAY, floor: BONE_2, rug: OLIVE_2, rugStyle: "plain", rug2: OLIVE_2 },
  { wall: OLIVE_2, accent: RUST, desk: INK, floor: BONE_3, rug: CLAY, rugStyle: "rings", rug2: BONE },
  { wall: SAGE, accent: MOSS, desk: INK, floor: BONE, rug: BONE_3, rugStyle: "stripes", rug2: CLAY },
];
let officeMode = "default";

/** The colours for one room. In the Smart Operator look, rooms take turns through the
 * six characters so neighbours never match. */
function roomTheme(room, index, key) {
  if (officeMode !== SO_MODE) return THEMES[key];
  return { ...THEMES[SO_MODE], ...SO_ROOMS[index % SO_ROOMS.length] };
}

/** The rug under the desks. Other looks only use the plain one. */
function addRug(group, theme) {
  const [x, z, width, depth] = [BOARD_AT.x, 0.2, 8.6, 6.2];
  const style = theme.rugStyle || "plain";
  if (style === "rings") {
    [3.1, 2.4, 1.7, 1.0, 0.4].forEach((radius, ring) => {
      const colour = ring % 2 ? theme.rug2 : theme.rug;
      group.add(cylinder(radius, radius, 0.03, flat(colour), x, 0.02 + ring * 0.004, z, 28));
    });
    return;
  }
  group.add(box(width, 0.03, depth, flat(theme.rug), x, 0.02, z));
  if (style === "bordered") {
    group.add(box(width - 0.9, 0.03, depth - 0.9, flat(theme.rug2), x, 0.024, z));
    group.add(box(width - 1.3, 0.03, depth - 1.3, flat(theme.rug), x, 0.028, z));
  }
  if (style === "stripes") {
    for (let stripe = 0; stripe < 5; stripe += 1) {
      group.add(box(0.55, 0.03, depth, flat(theme.rug2), x - 3.2 + stripe * 1.6, 0.024, z));
    }
  }
}

/** Extra touches that differ from room to room in the Smart Operator look. */
function addCharacter(group, room, theme) {
  const seed = roomSeed(room);
  const { width, depth } = ROOM;
  // One to three extra plants, in different corners and of different kinds.
  const corners = [[-6.2, -4.7], [3.7, 4.5], [-4.6, 4.5], [6.3, -2.6]];
  const count = 1 + (seed % 3);
  for (let plant = 0; plant < count; plant += 1) {
    const [x, z] = corners[(seed + plant * 3) % corners.length];
    const made = (seed >>> plant) % 2 ? props.tallPlant(theme) : props.potPlant(theme);
    made.position.set(x, 0, z);
    group.add(made);
  }
  // Wall art on the left wall: rings, a row of colour swatches, or nothing.
  const art = [props.ringArt, props.swatchArt, null][(seed >>> 4) % 3];
  if (art && !isCaptainsOffice(room)) {
    const made = art(theme);
    made.rotation.y = Math.PI / 2;
    made.position.set(-width / 2 + 0.17, 2.3, 1.2);
    group.add(made);
  }
  // A band of the accent colour along the back wall, at one of two heights, in some rooms.
  if ((seed >>> 6) % 2) {
    const height = (seed >>> 7) % 2 ? 0.35 : 1.15;
    group.add(box(width - 0.3, 0.12, 0.05, flat(theme.accent), 0, height, -depth / 2 + 0.15));
  }
}

/** A small repeatable number from a room's id, so its layout never changes on reload. */
function roomSeed(room) {
  let seed = 7;
  for (const char of String(room.id) + room.name) seed = (seed * 31 + char.charCodeAt(0)) >>> 0;
  return seed;
}

function furnishingFor(room, key) {
  if (room.id === TRAINING_ROOM) return FURNISHING["iron-gym"];
  if (room.id === BURROW) return FURNISHING.burrow;
  if (officeMode !== SO_MODE) return FURNISHING[key];
  const seed = roomSeed(room);
  const pick = (list, shift) => list[(seed >>> shift) % list.length];
  return { wall: pick(SO_CHOICES.wall, 0), corner: pick(SO_CHOICES.corner, 3), fun: pick(SO_CHOICES.fun, 5) };
}

// Where the fun item goes: [x, z, rotation].
const FUN_PLACE = new Map([
  [props.arcade, [6.35, 3.3, -Math.PI / 2]],
  [props.vendingMachine, [6.4, 3.3, -Math.PI / 2]],
  [props.pingPong, [4.75, 3.5, 0]],
  [props.beanBags, [5.6, 3.3, -Math.PI / 2]],
  [props.weightBench, [4.9, 3.0, 0]],
]);

// An agent's colour is its role's: its shirt in the room, its portrait on its tile and
// the stripe on its cards. Everyone in the same role wears the same.
const roleOf = new Map(); // agent id -> role, from the latest state
const agentColour = (id) => asNumber(lookOf(roleOf.get(id)).shirt);

/** Hair on a figure's head, in the style its role wears. The figure faces -z. */
function hairFor(style, colour) {
  const hair = flat(asNumber(colour));
  const top = blob(0.26, hair, 0, 1.76, 0.03);
  top.scale.set(1.04, 0.55, 1.04);
  const extra = {
    short: [],
    parting: [box(0.24, 0.09, 0.12, hair, -0.09, 1.79, -0.19)],
    bun: [blob(0.11, hair, 0, 1.98, 0.02)],
    long: [box(0.42, 0.42, 0.12, hair, 0, 1.52, 0.2)],
    spiky: [-0.12, 0, 0.12].map((x) => cylinder(0, 0.07, 0.18, hair, x, 1.93, 0, 5)),
  };
  return [top, ...(extra[style] || [])];
}
const CAPTAIN_THEME_KEY = "workforce.captainTheme";
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

// ---------------------------------------------------------------- scene setup
const canvas = document.getElementById("scene");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
const scene = new THREE.Scene();

const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 300);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = !reducedMotion;
controls.maxPolarAngle = Math.PI / 2.15;
controls.minDistance = 6;
controls.maxDistance = 460; // far enough back to see every building on the campus
// Like a map: drag slides across the floor, right-drag (or two fingers) turns the view.
controls.screenSpacePanning = false;
const DRAG_KEY = "workforce.dragTurns";
/** What a plain drag does: slide across the floor, or turn the view. The other one is
 * always on right-drag, Shift+drag, or two fingers. */
function setDragTurns(turns) {
  const { PAN, ROTATE, DOLLY } = THREE.MOUSE;
  controls.mouseButtons = { LEFT: turns ? ROTATE : PAN, MIDDLE: DOLLY, RIGHT: turns ? PAN : ROTATE };
  controls.touches = {
    ONE: turns ? THREE.TOUCH.ROTATE : THREE.TOUCH.PAN,
    TWO: turns ? THREE.TOUCH.DOLLY_PAN : THREE.TOUCH.DOLLY_ROTATE,
  };
  localStorage.setItem(DRAG_KEY, turns ? "1" : "");
  const button = document.getElementById("drag-mode");
  button.textContent = turns ? "Drag: turn" : "Drag: move";
  button.setAttribute("aria-pressed", String(turns));
}
const dragTurns = () => localStorage.getItem(DRAG_KEY) === "1";
controls.addEventListener("start", () => {
  flight = null; // the user takes over
  if (tracked !== null) {
    tracked = null;
    renderPanel();
  }
});

const world = createWorld(scene, camera, controls);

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

// ---------------------------------------------------------------- labels
const agentLabelLines = (agent) => [
  { text: agent.name, font: "700 44px system-ui, sans-serif", color: "#ffffff" },
  { text: agent.named ? agent.role : "", font: "400 26px system-ui, sans-serif", color: "#aab3c5" },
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
const rooms = new Map(); // room id -> { group, board, spots, extras }
const figures = new Map(); // agent id -> figure
const pickable = []; // meshes the pointer can hit

// The host's Captain has the office at the head of the atrium ("captain"); anyone else's
// Captain has one of its own among the rooms ("captain-<person>"), fitted out the same.
const isCaptainsOffice = (room) => String(room.id).startsWith("captain");

function themeKey(room) {
  if (officeMode === SO_MODE) return SO_MODE;
  if (room.id === TRAINING_ROOM) return "iron-gym";
  if (room.id === BURROW) return "burrow";
  const key = room.theme || localStorage.getItem(CAPTAIN_THEME_KEY) || "sunset-studio";
  return THEMES[key] ? key : "midnight-neon";
}

/** Put a prop in a room and return its idle spots in the room's coordinates. */
function place(parent, prop, x, z, rotation = 0) {
  prop.position.set(x, 0, z);
  prop.rotation.y = rotation;
  parent.add(prop);
  const cos = Math.cos(rotation);
  const sin = Math.sin(rotation);
  return (prop.userData.spots || []).map((spot) => ({
    x: x + spot.x * cos + spot.z * sin,
    z: z - spot.x * sin + spot.z * cos,
    face: spot.face + rotation,
    pose: spot.pose,
  }));
}

function buildRoom(room, index) {
  const key = themeKey(room);
  const theme = roomTheme(room, index, key);
  const { width, depth, wall, corridor } = ROOM;
  const isCaptain = isCaptainsOffice(room);
  const group = new THREE.Group();
  const placed = roomPlace(index);
  group.position.set(placed.x, 0, placed.z);
  group.rotation.y = placed.turn;

  // Shell: floor, two walls with a glowing trim, a rug under the desks.
  const wallMaterial = flat(theme.wall);
  group.add(box(width, 0.24, depth, flat(theme.floor), 0, -0.12, 0));
  group.add(box(width, wall, 0.25, wallMaterial, 0, wall / 2, -depth / 2));
  // In the left wing this side wall stands between the usual camera and the room, so it
  // is drawn as a ghost: you see through it, and what hangs on it stays put.
  const sideWall = placed.turn > 0
    ? flat(theme.wall, { transparent: true, opacity: 0.16, depthWrite: false })
    : wallMaterial;
  group.add(box(0.25, wall, depth, sideWall, -width / 2, wall / 2, 0));
  group.add(box(width, 0.1, 0.3, glow(theme.accent), 0, wall + 0.05, -depth / 2));
  group.add(box(0.3, 0.1, depth, glow(theme.accent), -width / 2, wall + 0.05, 0));
  addRug(group, theme);
  if (officeMode === SO_MODE) addCharacter(group, room, theme);
  group.add(campus.levelUpgrades(room.level || 1, theme, ROOM));
  group.add(box(0.06, 1.3, 2.6, glow(0x9fd8ff, 0.5), -width / 2 + 0.16, 2.0, isCaptain ? 1.0 : -1.5));

  // Front: a low wall with a doorway onto the corridor.
  const front = depth / 2;
  group.add(box(8.2, 0.9, 0.2, wallMaterial, -2.9, 0.45, front));
  group.add(box(3.6, 0.9, 0.2, wallMaterial, 5.2, 0.45, front));
  const door = props.doorway(theme);
  door.position.set(2.3, 0, front);
  group.add(door);
  const plant = new THREE.Group();
  plant.add(box(0.45, 0.45, 0.45, flat(0x7a5a45), 0, 0.22, 0), blob(0.5, flat(0x3f9b5c), 0, 0.85, 0));
  plant.position.set(0.6, 0, front - 0.7);
  group.add(plant);

  // Corridor segment in front of this room; neighbours' segments join up.
  const hall = front + corridor / 2;
  group.add(box(PITCH.x, 0.2, corridor, flat(0x1b1e2b), 0, -0.14, hall));
  group.add(box(PITCH.x, 0.03, 1.3, flat(0x2d3350), 0, -0.02, hall));
  group.add(box(PITCH.x, 0.3, 0.14, flat(0x2a2e3f), 0, 0.1, front + corridor));
  group.add(cylinder(0.12, 0.12, 0.05, glow(theme.accent, 0.9), 2.3, 0.0, hall, 12));

  // Wall board, neon sign, and the floating room sign that opens the room panel.
  const board = new WallBoard(theme.accent);
  board.mesh.position.set(BOARD_AT.x, BOARD_AT.y, -front + 0.2);
  board.mesh.userData.boardRoomId = room.id;
  board.update(room.board);
  group.add(box(BOARD.width + 0.24, BOARD.height + 0.24, 0.06, flat(0x05060a), BOARD_AT.x, BOARD_AT.y, -front + 0.15));
  group.add(board.mesh);
  pickable.push(board.mesh);

  const neon = props.neonSign(room.name.toUpperCase(), theme);
  neon.position.set(4.7, 3.3, -front + 0.17);
  group.add(neon);

  const sign = makeLabel(
    [
      { text: room.name.toUpperCase(), font: `700 40px ${MONO}`, color: "#ffffff" },
      ...(room.paused ? [{ text: "[PAUSED]", font: `700 28px ${MONO}`, color: "#ffb020" }] : []),
    ],
    { scale: 1.5 },
  );
  sign.position.set(0, wall + 1.0, -front);
  sign.userData.roomId = room.id;
  group.add(sign);
  pickable.push(sign);

  // Lounge on the right: sofa and table, coffee corner, one fun thing, two extras.
  const furnishing = furnishingFor(room, key);
  const isTraining = room.id === TRAINING_ROOM;
  if (officeMode === SO_MODE) {
    // Two posters around the office: rooms alternate between them. Each hangs on the
    // back wall beside the coffee corner, where it faces the usual camera.
    const draw = index % 2
      ? props.drawBadgerPoster(SO_POSTER)
      : props.drawNamePoster(SO_POSTER, ["SMART", "OPERATOR", "AI"]);
    const poster = props.poster(1.2, 1.6, draw);
    poster.position.set(6.25, 1.95, -depth / 2 + 0.17);
    group.add(poster);
  }
  const sofaSpots = isTraining
    ? place(group, props.treadmill(theme), 6.1, -0.5, -Math.PI / 2)
    : place(group, props.sofa(theme), 6.2, -0.6, -Math.PI / 2);
  const matSpots = place(group, isTraining ? props.kettlebells(theme) : props.coffeeTable(theme),
    4.4, -0.6, Math.PI / 2);
  const coffeeSpots = place(group, props.coffeeCounter(theme), 5.1, -front + 0.55);
  const funSpots = place(group, furnishing.fun(theme), ...FUN_PLACE.get(furnishing.fun));
  const wallSpots = place(group, furnishing.wall(theme), -width / 2 + 0.5, 3.9, Math.PI / 2);
  // The punch bag needs room to swing, so it stands on the open floor by the door.
  const cornerSpots = place(group, furnishing.corner(theme), ...(isTraining ? [-1.4, 3.3] : [6.4, 1.3]));
  // Idle agents spread out: sofa, coffee, fun, then the second place at each.
  // In the Training Room the equipment is for visitors, so the Coach only idles at the coffee.
  const spots = isTraining
    ? coffeeSpots
    : [sofaSpots[0], coffeeSpots[0], funSpots[0], sofaSpots[1], funSpots[1], coffeeSpots[1]];
  // Where visiting agents take their drills: one place each.
  const trainSpots = isTraining
    ? [funSpots[0], cornerSpots[0], sofaSpots[0], wallSpots[0], funSpots[1], ...matSpots]
    : [];

  const extras = {};
  if (isCaptain) {
    extras.whiteboard = props.whiteboard();
    extras.whiteboard.position.set(-width / 2 + 0.2, 2.4, -2.9);
    extras.whiteboard.rotation.y = Math.PI / 2;
    extras.meter = props.spendMeter();
    extras.meter.position.set(1.95, 1.0, -front + 0.2);
    extras.beacon = props.beacon();
    extras.beacon.position.set(-width / 2 + 0.5, wall + 0.1, -front + 0.5);
    extras.fame = campus.wallOfFame(agentColour);
    extras.fame.rotation.y = Math.PI / 2;
    extras.fame.position.set(-width / 2 + 0.17, 3.05, 3.7);
    group.add(extras.whiteboard, extras.meter, extras.beacon, extras.fame);
  }
  if (room.id === BURROW) {
    // More shelves than anywhere else, and a honey badger who has read all of them.
    extras.shelves = props.bookshelf(theme);
    extras.shelves.position.set(-width / 2 + 0.5, 0, 0.9);
    extras.shelves.rotation.y = Math.PI / 2;
    extras.badger = props.honeyBadger();
    extras.badger.position.set(-1.6, 0, 3.0);
    extras.badger.rotation.y = -Math.PI / 4;
    group.add(extras.shelves, extras.badger);
  }
  // Every room has an alarm light for urgent work, on the far end of its back wall.
  extras.alarm = props.beacon();
  extras.alarm.position.set(width / 2 - 0.6, wall + 0.1, -front + 0.5);
  group.add(extras.alarm);

  room.agents.forEach((agent, seat) => {
    const figure = buildDesk(group, agent, theme, seat, room.agents.length);
    // A place of its own to relax, or none: nobody shares a seat. With more agents than
    // places, the rest stay at their desks.
    figure.idleSpot = spots[seat] || null;
    figure.seat = agent.id;
    figures.set(agent.id, figure);
  });
  office.add(group);
  rooms.set(room.id, { group, board, extras, trainSpots });
}

function buildDesk(room, agent, theme, seat, count) {
  const perRow = Math.min(3, count);
  const column = seat % 3;
  const row = Math.floor(seat / 3);
  const x = (column - (perRow - 1) / 2) * 3.0 + BOARD_AT.x;
  const z = count <= 3 ? -1.4 : -2.8 + row * 3.6;
  const desk = new THREE.Group();
  desk.position.set(x, 0, z);
  room.add(desk);

  const wood = flat(theme.desk);
  desk.add(box(2.0, 0.1, 1.0, wood, 0, 0.95, 0));
  for (const [legX, legZ] of [[-0.9, -0.4], [0.9, -0.4], [-0.9, 0.4], [0.9, 0.4]]) {
    desk.add(box(0.1, 0.95, 0.1, wood, legX, 0.475, legZ));
  }
  const shell = flat(0x15171f);
  const screenMaterial = () =>
    new THREE.MeshStandardMaterial({ color: 0x050608, emissive: theme.screen, emissiveIntensity: 0 });
  const screens = [box(0.8, 0.46, 0.02, screenMaterial(), -0.05, 1.42, -0.26)];
  desk.add(box(0.9, 0.56, 0.06, shell, -0.05, 1.42, -0.3), box(0.08, 0.2, 0.08, shell, -0.05, 1.08, -0.3));
  desk.add(screens[0], box(0.7, 0.04, 0.25, flat(0x2a2d38), -0.05, 1.02, 0.15));
  desk.add(box(0.7, 0.12, 0.7, flat(0x2a2d38), 0, 0.55, 0.95), box(0.7, 0.8, 0.1, flat(0x2a2d38), 0, 1.0, 1.31));

  const lamp = props.deskLamp(theme);
  lamp.position.set(-0.82, 1.0, -0.28);
  const papers = props.paperStack();
  papers.position.set(0.74, 1.0, 0.22);
  desk.add(lamp, papers);
  if (agent.kind === "lead") {
    const second = props.secondMonitor(theme);
    second.position.set(0.78, 1.0, -0.26);
    second.rotation.y = -0.5;
    desk.add(second);
    screens.push(second.userData.screen);
  }

  // The agent. `person` walks about the room; `body` rises when standing.
  const person = new THREE.Group();
  const home = { x, z: z + 0.95, face: 0, pose: "sit" };
  // Where a visitor stands to talk to whoever sits here: beside the chair, facing it.
  const guest = { x: x + 1.5, z: z + 0.95, face: Math.PI / 2, pose: "stand" };
  person.position.set(home.x, 0, home.z);
  const look = lookOf(agent.role);
  const clothes = flat(asNumber(look.shirt));
  const torso = cylinder(0.26, 0.32, 0.75, clothes, 0, 1.0, 0, 6);
  const head = blob(0.24, flat(asNumber(SKIN)), 0, 1.62, 0);
  const arms = [box(0.12, 0.12, 0.6, clothes, -0.33, 1.08, -0.32), box(0.12, 0.12, 0.6, clothes, 0.33, 1.08, -0.32)];
  const body = new THREE.Group();
  body.add(torso, head, ...arms);
  if (!HATTED.includes(agent.kind)) body.add(...hairFor(look.style, look.hair));
  if (agent.kind === "architect") {
    // A pencil behind the ear.
    const pencil = box(0.04, 0.04, 0.34, flat(0xffd43b), 0.25, 1.72, -0.02);
    pencil.rotation.x = -0.5;
    body.add(pencil);
  }
  if (agent.kind === "captain") {
    body.add(cylinder(0.27, 0.27, 0.14, flat(0xffffff), 0, 1.86, 0), box(0.4, 0.04, 0.22, flat(0x1c2333), 0, 1.8, -0.26));
  } else if (agent.kind === "coach") {
    body.add(
      cylinder(0.26, 0.26, 0.12, flat(0xff4d3d), 0, 1.84, 0),
      box(0.36, 0.04, 0.2, flat(0xff4d3d), 0, 1.8, -0.26),
      blob(0.06, flat(0xffd166), 0, 1.28, -0.3), // the whistle
    );
  } else if (agent.kind === "archivist") {
    const rim = flat(0x2a2e23);
    const lens = (x) => {
      const ring = new THREE.Mesh(new THREE.TorusGeometry(0.07, 0.015, 4, 10), rim);
      ring.position.set(x, 1.66, -0.23);
      return ring;
    };
    body.add(
      lens(-0.09), lens(0.09), // reading glasses
      box(0.42, 0.03, 0.2, flat(0x5a6048), 0, 1.84, -0.18), // a green visor
    );
  } else if (agent.kind === "lead") {
    const band = new THREE.Mesh(new THREE.TorusGeometry(0.25, 0.04, 4, 8), flat(0xffd166));
    band.rotation.x = Math.PI / 2;
    band.position.y = 1.72;
    body.add(band);
  }
  const phones = props.headphones(theme);
  phones.position.set(0, 1.66, 0);
  phones.visible = false;
  body.add(phones);
  const legs = new THREE.Group();
  legs.add(box(0.17, 0.72, 0.2, flat(0x2a2d38), -0.14, 0.36, 0), box(0.17, 0.72, 0.2, flat(0x2a2d38), 0.14, 0.36, 0));
  legs.visible = false;

  const alert = makeLabel([{ text: "!", font: `900 80px ${MONO}`, color: "#1a1200" }],
    { background: "#ffb020", scale: 0.8 });
  alert.position.set(0.55, 2.55, 0);
  alert.visible = false;
  const label = makeLabel(agentLabelLines(agent));
  label.position.set(0, 3.05, 0);
  person.add(body, legs, alert, label);
  room.add(person);

  for (const mesh of [torso, head, label]) {
    mesh.userData.agentId = agent.id;
    pickable.push(mesh);
  }
  return {
    person, body, legs, head, torso, arms, screens, lamp, papers, phones, alert, label, home,
    guest, visits: new Map(), visiting: null, idleSpot: null, placed: false, phase: Math.random() * Math.PI * 2, state: null, online: null,
    // Each agent keeps its own time: how briskly it walks, where it is resting and until when.
    pace: between(...WALK_PACE), rest: null, restUntil: 0,
  };
}

function applyAgent(figure, agent) {
  if (figure.online !== agent.online) {
    drawLabel(figure.label, agentLabelLines(agent));
    figure.online = agent.online;
  }
  const working = agent.state === "working" && !agent.training;
  if (agent.state === "idle" && figure.state !== null && figure.state !== "idle") {
    // Work just ended: stay at the desk a little, each for a different while.
    figure.rest = figure.home;
    figure.restUntil = time + between(...LINGER_SECONDS);
  }
  figure.state = agent.state;
  figure.training = agent.training;
  figure.meeting = agent.meeting;
  figure.alert.visible = agent.state === "blocked";
  figure.lamp.userData.setLit(working);
  figure.papers.userData.setCount(agent.open_tasks);
  figure.phones.visible = working;
  for (const screen of figure.screens) screen.material.emissiveIntensity = working ? 1.1 : 0.05;
}

/** Where a figure should be. Whoever is online is at their desk, with one exception: an
 * agent taking a drill does it in the Training Room. Only an agent who is not running
 * goes anywhere else: to a meeting, or somewhere to relax. */
const destination = (figure) => {
  if (figure.training && figure.gymSpot) return figure.gymSpot;
  if (figure.state === "working") return figure.home;
  if (figure.visiting) return figure.visiting;
  if (figure.state !== "idle") return figure.home;
  return restingPlace(figure);
};

/** Where an idle agent is spending its time. Each one moves on by its own clock, to a
 * place picked by chance: mostly its room's fun item or sofa, now and then the kitchen
 * or the terrace, sometimes back to its desk. So no two get up at the same moment. */
function restingPlace(figure) {
  const places = [figure.idleSpot, figure.idleSpot, figure.socialSpot, figure.home].filter(Boolean);
  if (time >= figure.restUntil || !places.includes(figure.rest)) {
    const elsewhere = places.filter((place) => place !== figure.rest);
    const choices = elsewhere.length ? elsewhere : places;
    figure.rest = choices[Math.floor(Math.random() * choices.length)];
    figure.restUntil = time + between(...REST_SECONDS);
  }
  return figure.rest;
}

const POSE_HEIGHT = { sit: 0, lounge: -0.16, stand: 0.44 };

function setPose(figure, pose) {
  figure.body.position.y = POSE_HEIGHT[pose];
  figure.legs.visible = pose === "stand";
  figure.label.position.y = 3.05 + POSE_HEIGHT[pose];
}

/** Which room a point in the office lies in, or null for the atrium and corridors. */
function roomAround(point) {
  for (const [id, { group }] of rooms) {
    const inside = group.worldToLocal(new THREE.Vector3(point.x, 0, point.z));
    if (Math.abs(inside.x) <= ROOM.width / 2 && Math.abs(inside.z) <= ROOM.depth / 2) return id;
  }
  return null;
}

/** The stops on the way from where a figure stands to a place in another part of the
 * office: out through the door, along a lane, across if needed, and in through the door
 * at the other end. Nobody walks through a wall. Stops are in the office's coordinates. */
function wayAcrossOffice(from, to) {
  const stops = [];
  const leaving = roomAround(from);
  const entering = roomAround(to);
  if (leaving === entering) return stops;
  let here = from;
  if (leaving !== null) {
    const door = doorOf(leaving, ROOM.depth / 2 - 0.7);
    stops.push(door.inside, door.outside);
    here = door.outside;
  }
  const arrive = entering !== null ? doorOf(entering, ROOM.depth / 2 - 0.7) : null;
  const meet = arrive ? arrive.outside : to;
  const laneOut = laneFor(here.x);
  const laneIn = laneFor(meet.x);
  stops.push({ x: laneOut, z: here.z });
  if (laneOut !== laneIn) stops.push({ x: laneOut, z: CROSSING_Z }, { x: laneIn, z: CROSSING_Z });
  stops.push({ x: laneIn, z: meet.z });
  if (arrive) stops.push(arrive.outside, arrive.inside);
  return stops;
}

/** Walk a figure towards its destination, or settle it there. */
function moveFigure(figure, dt, time) {
  const target = destination(figure);
  const { person } = figure;
  const settle = () => {
    person.position.set(target.x, target.y || 0, target.z);
    person.rotation.y = target.face;
    figure.body.rotation.x = 0;
    setPose(figure, target.pose);
    figure.placed = true;
    figure.walking = false;
    figure.route = [];
  };
  if (!figure.placed || reducedMotion) return settle();
  if (figure.goal !== target) {
    // A new place to be: work out the way there once. On a phone the rooms stack in a
    // column with no lanes between them, so there a far-off place is simply appeared at.
    figure.goal = target;
    const home = person.parent;
    const from = toWorld(home, { x: person.position.x, z: person.position.z });
    const to = toWorld(home, target);
    figure.route = wayAcrossOffice(from, to).map((stop) => toLocal(home, stop));
    figure.trip = 0;
    let last = person.position;
    for (const stop of [...figure.route, target]) {
      figure.trip += Math.hypot(stop.x - last.x, stop.z - last.z);
      last = stop;
    }
  }
  // Called to work, or to a meeting: run, fast enough to be there in a few seconds.
  const running = figure.state === "working" || target === figure.visiting;
  const speed = running ? Math.max(RUN_SPEED, figure.trip / LONGEST_RUN_SECONDS) : WALK_SPEED * figure.pace;
  const next = figure.route[0] || target;
  const dx = next.x - person.position.x;
  const dz = next.z - person.position.z;
  const distance = Math.hypot(dx, dz);
  if (distance < 0.04) {
    if (figure.route.length) {
      figure.route.shift();
      return;
    }
    return settle();
  }
  const step = Math.min(distance, speed * dt);
  person.position.x += (dx / distance) * step;
  person.position.z += (dz / distance) * step;
  // Climb onto a raised place (the terrace) over the last couple of steps, and come down
  // from one as soon as the walk starts.
  const climbing = !figure.route.length && target.y ? target.y * Math.max(0, 1 - distance / 2.2) : 0;
  const stride = running ? Math.abs(Math.sin(time * 15 + figure.phase)) * 0.11
    : Math.abs(Math.sin(time * 9 + figure.phase)) * 0.06;
  person.position.y = climbing + stride;
  person.rotation.y = Math.atan2(-dx, -dz);
  figure.body.rotation.x = running ? -0.2 : 0; // a runner leans into it
  setPose(figure, "stand");
  figure.walking = true;
}

// ---------------------------------------------------------------- state from the server
let state = null;
let layoutKey = "";
let selected = null; // { kind: "agent" | "room", id }
let framed = false;
let tracked = null; // the agent the view is following, if any
let flight = null; // { target, position } while the camera glides to a room

function layoutSignature(data) {
  const captainTheme = localStorage.getItem(CAPTAIN_THEME_KEY) || "";
  return JSON.stringify([
    data.mode,
    captainTheme,
    data.clock?.month,
    data.campus?.open,
    data.campus?.buildings.map((building) => [building.company, building.floors.map((floor) => [floor.owner, floor.rooms])]),
    data.rooms.map((room) => [room.id, room.name, room.theme, room.paused, room.level,
      room.agents.map((agent) => [agent.id, agent.name, agent.role, agent.kind])]),
  ]);
}

function rebuild(data) {
  for (const child of [...office.children]) office.remove(child);
  rooms.clear();
  figures.clear();
  pickable.length = 0;
  officeMode = data.mode || "default";
  data.rooms.forEach(buildRoom);
  buildCommons(data);
  assignGymSpots();
  releaseBadger();
  buildSite(data);
  for (const figure of figures.values()) figure.online = null; // force labels to redraw
}

// The shared spaces: atrium, kitchen and terrace.
let commons = null;
let factory = null; // beyond the far end of the atrium: everything agents run
let meetingBubble = null; // floats over the desk where a meeting is being held

function buildCommons(data) {
  const count = data.rooms.length;
  const theme = officeMode === SO_MODE ? THEMES[SO_MODE] : THEMES["nordic-wood"];
  commons = campus.buildCommons(theme, wingLength(count), data.clock?.month);
  office.add(commons);
  // The factory stands just past the end of the atrium, its entrance facing back up it.
  factory = factoryFloor.build({ pickable, reducedMotion });
  const atriumEnd = -8 + Math.max(wingLength(count), 26) + 6;
  factory.position.set(0, 0, atriumEnd + factoryFloor.SIZE.depth / 2 + 0.6);
  office.add(factory);
  meetingBubble = makeLabel([{ text: " ", font: `700 30px ${MONO}`, color: "#ffffff" }], { scale: 1.2 });
  meetingBubble.visible = false;
  office.add(meetingBubble);

  // Each agent gets a place in the kitchen or on the terrace, expressed in its own room's
  // coordinates.
  // One agent to a place: when the kitchen and terrace are full, the rest have none.
  const { socialSpots } = commons.userData;
  let mingler = 0;
  office.updateMatrixWorld(true);
  for (const figure of figures.values()) {
    const local = (spot) => toLocal(figure.person.parent, toWorld(commons, spot));
    const spot = socialSpots[mingler++];
    figure.socialSpot = spot ? local(spot) : null;
  }
}

/** A Team Lead who is planning a brief stays at their desk, being online, and the Captain
 * comes over to stand beside it. A Captain who is running stays at their own desk. */
function holdMeeting(meeting) {
  const host = figures.get(meeting.find((agent) => agent.kind === "lead")?.id);
  for (const agent of state.rooms.flatMap((room) => room.agents)) {
    const figure = figures.get(agent.id);
    if (!figure) continue;
    figure.visiting = null;
    if (!host || agent.kind !== "captain" || !agent.meeting) continue;
    if (!figure.visits.has(host)) {
      figure.visits.set(host, toLocal(figure.person.parent, toWorld(host.person.parent, host.guest)));
    }
    figure.visiting = figure.visits.get(host);
  }
  meetingBubble.visible = Boolean(host);
  if (host) {
    const desk = toWorld(host.person.parent, host.home);
    meetingBubble.position.set(desk.x, 4.7, desk.z);
  }
}

// The office honey badger roams the atrium and corridors, noses into rooms, runs to a
// room that has just shipped something, and sleeps by the Captain's door at night.
let badger = null;
const BADGER_SPEED = 1.3;
const DOOR_X = 2.3; // where every room's doorway is, in the room's own coordinates
const LANE = 5.4; // either side of the atrium there is a lane clear of furniture
const CROSSING_Z = 8.6; // where the two lanes join, between the kitchen and the terrace
const laneFor = (x) => (x < 0 ? -LANE : LANE);

/** A room's doorway, as seen from the whole office: just outside it and just inside. */
function doorOf(roomId, deep = 0) {
  const { group } = rooms.get(roomId);
  const hall = ROOM.depth / 2 + ROOM.corridor / 2;
  return {
    outside: toWorld(group, { x: DOOR_X, z: hall }),
    inside: toWorld(group, { x: DOOR_X + 0.35, z: deep }),
    beside: toWorld(group, { x: DOOR_X - 1.4, z: hall }),
  };
}

function releaseBadger() {
  const made = props.honeyBadger();
  office.add(made);
  office.updateMatrixWorld(true);
  const start = doorOf(rooms.keys().next().value).outside;
  made.position.set(start.x, 0, start.z);
  badger = { mesh: made, route: [], pause: 0, speed: 1, asleep: false, ...made.userData };
}

/** The way to a point from wherever the badger is: to its lane, across if needed, along. */
function wayTo(point) {
  const here = badger.mesh.position;
  const from = laneFor(here.x);
  const to = laneFor(point.x);
  const cross = from === to ? [] : [{ x: from, z: CROSSING_Z }, { x: to, z: CROSSING_Z }];
  return [{ x: from, z: here.z }, ...cross, { x: to, z: point.z }, { x: point.x, z: point.z }];
}

/** Into a room through its door, a sniff, and back out. */
function routeToRoom(roomId, sniff) {
  const door = doorOf(roomId, 2.6 - Math.random() * 4.2);
  return [...wayTo(door.outside), { ...door.inside, sniff }, { x: door.outside.x, z: door.outside.z }];
}

function planBadger() {
  const ids = [...rooms.keys()];
  if (world.isNight() && rooms.has("captain")) {
    const bed = doorOf("captain").beside;
    return [...wayTo(bed).slice(0, -1), { x: bed.x, z: bed.z, sleep: true }];
  }
  if (Math.random() < 0.7) {
    return routeToRoom(ids[Math.floor(Math.random() * ids.length)], 2 + Math.random() * 3);
  }
  // A stroll down one of the lanes.
  const z = -6 + Math.random() * (wingLength(ids.length) + 4);
  const lane = { x: Math.random() < 0.5 ? -1 : 1, z };
  return [...wayTo({ x: laneFor(lane.x), z }).slice(0, -1), { x: laneFor(lane.x), z, sniff: 1 + Math.random() * 2 }];
}

/** Something was just signed off in this room: the badger hurries over to celebrate. */
function sendBadgerTo(roomId) {
  if (!badger || !rooms.has(roomId)) return;
  badger.pause = 0;
  badger.asleep = false;
  badger.speed = 2.6;
  badger.route = routeToRoom(roomId, 6);
}

function stepBadger(dt, now) {
  if (!badger || reducedMotion) return;
  const { mesh, legs, head, tail } = badger;
  mesh.scale.y = badger.asleep ? 0.72 : 1;
  if (badger.asleep) {
    // Curled up: only its side rises and falls. Morning, or a celebration, wakes it.
    mesh.scale.y = 0.72 + Math.sin(now * 1.4) * 0.03;
    head.rotation.z = -0.5;
    legs.forEach((leg) => (leg.rotation.z = 1.2));
    if (!world.isNight()) badger.asleep = false;
    return;
  }
  if (badger.pause > 0) {
    badger.pause -= dt;
    head.rotation.z = -0.35 + Math.sin(now * 9) * 0.06; // nose down, sniffing
    legs.forEach((leg) => (leg.rotation.z = 0));
    // A happy hop or two if it ran here for a celebration.
    mesh.position.y = badger.speed > 1 ? Math.abs(Math.sin(now * 7)) * 0.35 : 0;
    if (badger.pause <= 0) badger.speed = 1;
    return;
  }
  // Nightfall: drop whatever it was doing and head for bed.
  if (world.isNight() !== badger.wasNight) {
    badger.wasNight = world.isNight();
    badger.route = [];
    badger.pause = 0;
  }
  if (!badger.route.length) badger.route = planBadger();
  const goal = badger.route[0];
  const dx = goal.x - mesh.position.x;
  const dz = goal.z - mesh.position.z;
  const distance = Math.hypot(dx, dz);
  const step = BADGER_SPEED * badger.speed * dt;
  if (distance <= step) {
    mesh.position.x = goal.x;
    mesh.position.z = goal.z;
    badger.pause = goal.sniff || 0;
    badger.asleep = Boolean(goal.sleep);
    badger.route.shift();
    return;
  }
  mesh.position.x += (dx / distance) * step;
  mesh.position.z += (dz / distance) * step;
  // The model's nose points along +x; turn smoothly towards where it is heading.
  const wanted = Math.atan2(-dz, dx);
  const turn = Math.atan2(Math.sin(wanted - mesh.rotation.y), Math.cos(wanted - mesh.rotation.y));
  mesh.rotation.y += turn * Math.min(1, dt * 8);
  head.rotation.z = 0;
  const pace = 9 * badger.speed;
  mesh.position.y = Math.abs(Math.sin(now * pace)) * 0.03 * badger.speed;
  legs.forEach((leg, index) => (leg.rotation.z = Math.sin(now * pace + (index % 3 ? Math.PI : 0)) * 0.5));
  tail.rotation.y = Math.sin(now * 5) * 0.3;
}

/** Give every agent from another room a place in the Training Room, in its own room's
 * coordinates, so it can be sent there while it takes a drill. */
function assignGymSpots() {
  const gym = rooms.get(TRAINING_ROOM);
  if (!gym || !gym.trainSpots.length) return;
  let next = 0;
  office.updateMatrixWorld(true);
  for (const figure of figures.values()) {
    const home = figure.person.parent;
    if (home === gym.group) continue;
    const spot = gym.trainSpots[next % gym.trainSpots.length];
    // More visitors than places: later ones line up beside the equipment, never on top.
    const lap = Math.floor(next / gym.trainSpots.length) * 0.8;
    next += 1;
    figure.gymSpot = toLocal(home, toWorld(gym.group, { ...spot, x: spot.x - lap, z: spot.z + lap }));
  }
}

// ---------------------------------------------------------------- the campus
// Every company has a building, a storey to a person. The floor you are looking at is
// the office above, drawn in full; everything else is drawn around it by site.js. The
// land is what moves: going up a floor lowers it, going to another building slides it.
let site = null;
const landAt = new THREE.Vector3(); // where the land is heading
let landed = false; // false until the land has been put somewhere once

/** How much ground a floor with this many rooms covers, in the office's own coordinates. */
function footprint(count) {
  const half = WING_X + ROOM.depth / 2 + 1.5;
  const back = HEAD_Z - ROOM.depth / 2 - 1.5;
  const front = -8 + Math.max(wingLength(count), 26) + 6 + factoryFloor.SIZE.depth + 2.1;
  return { size: { w: half * 2, d: front - back }, centre: { z: (front + back) / 2 } };
}

function buildSite(data) {
  if (site) world.land.remove(site);
  site = null;
  if (!data.campus) return;
  const { buildings, open } = data.campus;
  const placed = buildings.map((building, index) => ({
    ...building,
    x: siteParts.slotOf(index),
    ...footprint(Math.max(...building.floors.map((floor) => floor.rooms))),
  }));
  site = siteParts.build({ buildings: placed, open, pickable });
  site.userData.buildings = placed;
  world.land.add(site);
  const here = placed.find((building) => building.company === open.company);
  landAt.set(-here.x, -(open.level - 1) * siteParts.STOREY, 0);
  if (!landed || reducedMotion) world.land.position.copy(landAt);
  landed = true;
  // No tree stands where a building, a walkway or the road is.
  const { left, right } = site.userData.span;
  for (const made of world.trees) {
    const { x, z } = made.position;
    made.visible = !(x > left - 8 && x < right + 8 && z > -40 && z < site.userData.roadZ + 22);
  }
}

/** Where to stand to see a whole building, or with no company the whole campus. */
function siteView(company) {
  const { buildings, span } = site.userData;
  const building = buildings.find((candidate) => candidate.company === company);
  const tall = (building ? building.floors.length : Math.max(...buildings.map((each) => each.floors.length))) * siteParts.STOREY;
  const narrow = Math.max(1, (innerHeight / innerWidth) * 1.3);
  if (!building) {
    const middle = (span.left + span.right) / 2 + landAt.x;
    const reach = Math.min(430, ((span.right - span.left) * 0.62 + tall) * narrow);
    const target = new THREE.Vector3(middle, landAt.y + tall * 0.3, 12);
    return { target, position: target.clone().add(new THREE.Vector3(reach * 0.1, reach * 0.5, reach * 0.86)) };
  }
  const reach = (Math.max(building.size.d * 1.05, tall * 1.5) + 34) * narrow;
  const target = new THREE.Vector3(building.x + landAt.x, landAt.y + tall * 0.45, building.centre.z);
  return { target, position: target.clone().add(new THREE.Vector3(-reach * 0.5, reach * 0.42, reach * 0.76)) };
}

function lookAt(view) {
  tracked = null;
  flight = reducedMotion ? null : view;
  if (reducedMotion) {
    controls.target.copy(view.target);
    camera.position.copy(view.position);
  }
}

function towerPanel(company) {
  const building = state.campus?.buildings.find((candidate) => candidate.company === company);
  if (!building) return "";
  const open = state.campus.open;
  const floors = building.floors.map((floor, index) => ({ ...floor, level: index + 1 })).reverse();
  const rows = floors.map((floor) => {
    const here = company === open.company && floor.level === open.level;
    const counts = [
      floor.working ? `<span class="working">${floor.working} working</span>` : "",
      floor.blocked ? `<span class="blocked">${floor.blocked} blocked</span>` : "",
    ].filter(Boolean).join(" ") || '<span class="none">quiet</span>';
    return `<button type="button" data-floor="${escapeHtml(floor.owner)}" aria-pressed="${here}">
      <b>${floor.level}</b><span class="who">${escapeHtml(floor.owner)}</span>
      <span class="counts">${counts}</span></button>`;
  }).join("");
  return `
    <h2>${escapeHtml(company)}</h2>
    <p class="role">${building.floors.length} ${building.floors.length === 1 ? "floor" : "floors"}. Point at a floor to
      pick it out; choose one to go there.</p>
    <div class="floors">${rows}</div>
    <div class="actions">
      <button type="button" data-site="${escapeHtml(company)}">Whole building</button>
      <button type="button" data-site="">Whole campus</button>
    </div>`;
}

function frameOffice() {
  const box3 = new THREE.Box3();
  for (const room of rooms.values()) {
    const at = room.group.position;
    const half = Math.max(ROOM.width, ROOM.depth + ROOM.corridor) / 2 + 1;
    box3.expandByPoint(new THREE.Vector3(at.x - half, 0, at.z - half));
    box3.expandByPoint(new THREE.Vector3(at.x + half, 0, at.z + half));
  }
  if (factory) {
    const { width, depth } = factoryFloor.SIZE;
    const at = factory.position;
    box3.expandByPoint(new THREE.Vector3(at.x - width / 2, 0, at.z - depth / 2));
    box3.expandByPoint(new THREE.Vector3(at.x + width / 2, 0, at.z + depth / 2));
  }
  const size = box3.getSize(new THREE.Vector3());
  const centre = box3.getCenter(new THREE.Vector3()).setY(1);
  // A tall window shows less to either side, so the camera backs off to keep both wings in.
  const narrow = Math.max(1, (innerHeight / innerWidth) * 1.3);
  const reach = (Math.max(size.x * 0.72, size.z * 1.15) + 8) * narrow;
  controls.target.copy(centre);
  camera.position.set(centre.x + reach * 0.16, reach * 0.74, centre.z + reach * 0.82);
  controls.update();
}

/** Bring the factory into view, looking in through its entrance. */
function factoryView() {
  const centre = factory.position.clone().add(new THREE.Vector3(0, 1.5, 0.5));
  // A tall window shows less to either side, so the camera stands further back.
  const back = Math.max(1, (innerHeight / innerWidth) * 1.05);
  const from = new THREE.Vector3(-3, 15, -21).multiplyScalar(back);
  return { target: centre, position: centre.clone().add(from) };
}

/** Bring the atrium, kitchen and terrace into view. */
function atriumView() {
  const centre = commons.position.clone().add(new THREE.Vector3(0, 1, 5));
  return { target: centre, position: centre.clone().add(new THREE.Vector3(4, 22, 30)) };
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];
const SKY_HOURS = { dawn: 6.6, noon: 12.5, sunset: 18.4, night: 23 };
const shownDone = new Map(); // room id -> tasks signed off, as last seen

/** Time of day and weather: the real ones unless a preset was picked from the menus. */
function applySky(data) {
  const sky = document.getElementById("sky").value;
  const weather = document.getElementById("weather").value;
  const hour = SKY_HOURS[sky] ?? data.clock?.hour ?? 12;
  world.set(hour, weather === "live" ? data.weather : { kind: weather });
}

// ---------------------------------------------------------------- floors
// Each person's rooms are a floor of their company's building. One floor is shown at a
// time, so the office stays the same size to look at however many people join.
const FLOOR_KEY = "workforce.floor";
const floorPick = document.getElementById("floor");

function signedInAs() {
  try {
    return JSON.parse(sessionStorage.getItem("office-who") || "null")?.person || "";
  } catch {
    return "";
  }
}

/** The state with only the chosen floor's rooms. Safe to apply to what it returned. */
function onFloor(data) {
  const every = data.everyRoom || data.rooms;
  const floors = [];
  for (const room of every) {
    if (!floors.some((floor) => floor.owner === room.owner)) {
      floors.push({ owner: room.owner, company: room.company });
    }
  }
  const owners = floors.map((floor) => floor.owner);
  let chosen = sessionStorage.getItem(FLOOR_KEY) || "";
  if (!owners.includes(chosen)) chosen = owners.includes(signedInAs()) ? signedInAs() : owners[0] || "";
  // Numbered within each company, in the order people arrived.
  const level = (floor) => floors.filter((other) => other.company === floor.company).indexOf(floor) + 1;
  const key = JSON.stringify(floors);
  if (floorPick.dataset.key !== key) {
    floorPick.dataset.key = key;
    floorPick.innerHTML = floors.map((floor) =>
      `<option value="${escapeHtml(floor.owner)}">${escapeHtml(floor.company)} · floor ${level(floor)} · ${escapeHtml(floor.owner)}</option>`).join("");
    document.getElementById("floor-pick").hidden = floors.length < 2;
  }
  if (document.activeElement !== floorPick) floorPick.value = chosen;
  const here = floors.find((floor) => floor.owner === chosen);
  // The campus: a building per company, in the order the companies arrived, the host's
  // first; and in each a storey per person, the first to arrive on the ground.
  const buildings = [];
  for (const floor of floors) {
    let building = buildings.find((candidate) => candidate.company === floor.company);
    if (!building) buildings.push((building = { company: floor.company, floors: [] }));
    const theirs = every.filter((room) => room.owner === floor.owner);
    const agents = theirs.flatMap((room) => room.agents);
    building.floors.push({
      owner: floor.owner,
      rooms: theirs.length,
      working: agents.filter((agent) => agent.state === "working").length,
      blocked: agents.filter((agent) => agent.state === "blocked").length,
    });
  }
  return {
    ...data,
    campus: here ? { buildings, open: { company: here.company, level: level(here) } } : null,
    everyRoom: every,
    rooms: every.filter((room) => room.owner === chosen),
    floor: here ? { ...here, level: level(here) } : null,
  };
}

function goToFloor(owner) {
  sessionStorage.setItem(FLOOR_KEY, owner);
  selected = null;
  tracked = null;
  framed = false; // a different set of rooms: lay them out and look at the whole of it
  if (state) render(state);
}
floorPick.addEventListener("change", () => goToFloor(floorPick.value));
// Whoever signs in is taken to their own floor.
addEventListener("office:who", (event) => event.detail?.person && goToFloor(event.detail.person));

function render(data) {
  data = onFloor(data);
  state = data;
  roleOf.clear();
  for (const room of data.rooms) for (const agent of room.agents) roleOf.set(agent.id, agent.role);
  const key = layoutSignature(data);
  if (key !== layoutKey) {
    layoutKey = key;
    rebuild(data);
  }
  if (!framed && data.rooms.length) {
    frameOffice();
    framed = true;
  }
  for (const room of data.rooms) {
    const built = rooms.get(room.id);
    built?.board.update(room.board);
    built?.extras.meter?.userData.set(data.summary.spent_month_usd, data.summary.monthly_cap_usd);
    built?.extras.whiteboard?.userData.set(data.latest_request);
    built?.extras.beacon?.userData.set(data.summary.waiting_on_owner > 0);
    built?.extras.alarm?.userData.set(Boolean(room.urgent));
    built?.extras.fame?.userData.set(data.fame || [], MONTHS[(data.clock?.month || 1) - 1]);
    // A room that has just had something signed off gets a visit from the badger.
    if (shownDone.has(room.id) && room.done > shownDone.get(room.id)) sendBadgerTo(room.id);
    shownDone.set(room.id, room.done);
    for (const agent of room.agents) {
      const figure = figures.get(agent.id);
      if (figure) applyAgent(figure, agent);
    }
  }
  applySky(data);
  if (site && data.campus) {
    const busy = data.campus.buildings.flatMap((building) => building.floors).filter((floor) => floor.working);
    site.userData.set(new Set(busy.map((floor) => floor.owner)));
  }
  if (factory && data.factory) factory.userData.set(data.factory);
  const meeting = data.rooms.flatMap((room) => room.agents).filter((agent) => agent.meeting);
  if (meetingBubble) {
    holdMeeting(meeting);
    const key = meeting.map((agent) => agent.id + agent.meeting).join("|");
    if (meeting.length && meetingBubble.userData.key !== key) {
      meetingBubble.userData.key = key;
      const names = meeting.map((agent) => agent.name).join(" + ");
      drawLabel(meetingBubble, [
        { text: `MEETING: ${names}`, font: `700 26px ${MONO}`, color: "#ffd166" },
        { text: meeting[0].meeting, font: `600 26px ${MONO}`, color: "#ffffff" },
      ]);
    }
  }
  renderSummary(data.summary, data.floor);
  renderRoomBar(data.rooms);
  renderModes(data);
  if (selected) renderPanel();
}

async function poll() {
  try {
    const response = await fetch("/office/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    render(data);
    dispatchEvent(new CustomEvent("office:state", { detail: data }));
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

/** The switch for the look of the whole office. */
function renderModes(data) {
  const select = document.getElementById("mode");
  const key = JSON.stringify(data.modes);
  if (select.dataset.key !== key) {
    select.dataset.key = key;
    select.innerHTML = (data.modes || []).map((mode) =>
      `<option value="${mode.key}">${escapeHtml(mode.label)}</option>`).join("");
  }
  if (document.activeElement !== select) select.value = data.mode;
}

document.getElementById("mode").addEventListener("change", async (event) => {
  await fetch("/office/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: event.target.value }),
  });
  event.target.blur();
  const response = await fetch("/office/state", { cache: "no-store" });
  if (response.ok) render(await response.json());
});

/** One button per room in the menu: the quick way to get from room to room. */
function renderRoomBar(list) {
  const bar = document.getElementById("rooms");
  const key = JSON.stringify(list.map((room) => [room.id, room.name]));
  if (bar.dataset.key === key) return;
  bar.dataset.key = key;
  bar.innerHTML = `
    <button type="button" data-room="campus">Whole campus</button>
    <button type="button" data-room="building">Whole building</button>
    <button type="button" data-room="all">Whole floor</button>
    <button type="button" data-room="atrium">Atrium</button>
    <button type="button" data-room="factory">Factory</button>` + list.map((room) =>
    `<button type="button" data-room="${room.id}">${escapeHtml(room.name)}</button>`).join("");
}

document.getElementById("camera").addEventListener("click", (event) => {
  if (event.target.closest("#drag-mode")) return setDragTurns(!dragTurns());
  const turn = event.target.closest("[data-turn]");
  if (!turn) return;
  flight = null;
  turnOwed += Number(turn.dataset.turn) * (Math.PI / 4);
});
setDragTurns(dragTurns());

document.getElementById("rooms").addEventListener("click", (event) => {
  const button = event.target.closest("[data-room]");
  if (!button || !state) return;
  if (button.dataset.room === "all") {
    flight = null;
    return frameOffice();
  }
  if (button.dataset.room === "campus" && site) return lookAt(siteView(""));
  if (button.dataset.room === "building" && site) {
    select("tower", state.campus.open.company);
    return lookAt(siteView(state.campus.open.company));
  }
  if (button.dataset.room === "atrium" || button.dataset.room === "factory") {
    const view = button.dataset.room === "atrium" ? atriumView() : factoryView();
    flight = reducedMotion ? null : view;
    if (reducedMotion) {
      controls.target.copy(view.target);
      camera.position.copy(view.position);
    }
    return;
  }
  const room = state.rooms.find((candidate) => String(candidate.id) === button.dataset.room);
  if (room) flyToRoom(room.id);
});

function renderSummary(summary, floor) {
  const where = floor
    ? `<li class="floor"><button type="button" data-tower="${escapeHtml(floor.company)}" title="Choose a floor">${escapeHtml(floor.company)} · floor ${floor.level} · ${escapeHtml(floor.owner)}</button></li>` : "";
  document.getElementById("summary").innerHTML = `${where}
    <li class="working"><b>${summary.working}</b> working</li>
    <li class="blocked"><b>${summary.blocked}</b> blocked</li>
    <li class="waiting"><b>${summary.waiting_on_owner}</b> waiting on you</li>
    <li>today <b>$${summary.spent_today_usd.toFixed(2)}</b></li>`;
}

document.getElementById("summary").addEventListener("click", (event) => {
  const tower = event.target.closest("[data-tower]");
  if (tower) select("tower", tower.dataset.tower);
});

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
    <p class="role">${escapeHtml(agent.named ? agent.role : "")}</p>
    <p>${status}${blocked}</p>
    <p class="actions">
      <button type="button" data-follow="${agent.id}">${tracked === agent.id ? "Stop following" : "Follow"}</button>
    </p>
    <h3>Model</h3>
    <p>${escapeHtml(agent.model)} <span class="none">${agent.model_own ? "chosen for this agent" : "from its role"}</span></p>
    <p class="actions"><button type="button" data-model="${agent.id}">Change model</button></p>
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
      <span class="none">${escapeHtml(agent.named ? agent.role : "")}</span>
      <span class="project">${escapeHtml(agent.project || "No project")}</span></li>`).join("");
  return `
    <h2>${escapeHtml(room.name)}</h2>
    <p class="role">${room.paused ? "Paused" : `${room.agents.length} in this room`}</p>
    <p><button type="button" class="action" data-look="1">Look at this room</button></p>
    ${room.id === TRAINING_ROOM || room.id === BURROW || officeMode === SO_MODE ? "" : `<h3>Theme</h3><div class="themes">${swatches}</div>`}
    <h3>Who is here</h3>${members
      ? `<ul class="members">${members}</ul>`
      : '<p class="none">No one is in this room yet.</p>'}`;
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
  const kind = room.id === TRAINING_ROOM ? "Incidents and retraining"
    : room.id === BURROW ? "The binder" : "Task board";
  return `<h2>${title}</h2><p class="role">${kind}</p>${columns}`;
}

const allRuns = () => [...state.factory.running, ...state.factory.queued, ...state.factory.recent];

function runPanel(job) {
  const { span } = factoryFloor;
  const guess = job.guessed ? " (best guess: nothing like it has run before)" : " (from earlier runs)";
  const stage = {
    queued: "Waiting on the belt",
    running: `Running for ${span(job.elapsed_seconds)}`,
    done: job.exit_code === 0 ? `Passed in ${span(job.elapsed_seconds)}` : `Failed (exit code ${job.exit_code}) after ${span(job.elapsed_seconds)}`,
    stopped: `Stopped after ${span(job.elapsed_seconds)}`,
    refused: "Refused: it cannot fit this machine",
    cancelled: "Cancelled",
  }[job.status];
  return `
    <h2>Run #${job.id}: ${escapeHtml(job.name)}</h2>
    <p class="role">${escapeHtml(job.kind)} &middot; ${escapeHtml(job.size)}${job.urgent ? " &middot; URGENT" : ""}</p>
    <h3>Right now</h3><p>${escapeHtml(stage)}</p>
    ${job.detail ? `<p class="none">${escapeHtml(job.detail)}</p>` : ""}
    <h3>For</h3>
    <p>${escapeHtml(job.agent || "nobody")}${job.task_id ? ` &middot; task #${job.task_id}` : ""}</p>
    <p class="none">${escapeHtml([job.team, job.project].filter(Boolean).join(" \u00b7 "))}</p>
    ${job.reason ? `<h3>Why</h3><p>${escapeHtml(job.reason)}</p>` : ""}
    <h3>Estimate</h3>
    <p>About ${span(job.estimate_seconds)}${guess}. Stopped at ${span(job.limit_seconds)}.</p>
    <h3>Resources</h3>
    <p>${job.cores} core${job.cores === 1 ? "" : "s"}, ${job.memory_gb} GB memory${
      job.peak_memory_gb ? ` (used ${job.peak_memory_gb} GB at most)` : ""}</p>`;
}

function factoryPanel(data) {
  const box_ = data.machine;
  const list = (title, jobs) => `<h3>${title} &middot; ${jobs.length}</h3>` + (jobs.length
    ? `<ul class="members">${jobs.map((job) => `
        <li><button type="button" data-run="${job.id}">#${job.id} ${escapeHtml(job.name)}</button>
          <span class="none">${escapeHtml(job.agent)} &middot; ${factoryFloor.span(job.estimate_seconds)}</span></li>`).join("")}</ul>`
    : '<p class="none">Nothing.</p>');
  return `
    <h2>Factory</h2>
    <p class="role">${data.overloaded ? "Overloaded" : `${Math.round(data.load * 100)}% of the allowance in use`}</p>
    <h3>This machine</h3>
    <p>${box_.cores} cores, ${box_.memory_gb} GB memory, ${escapeHtml(box_.gpu || "no GPU")}</p>
    <p class="none">Runs may use ${Math.round(box_.share * 100)}%: ${box_.allowed_cores} core${
      box_.allowed_cores === 1 ? "" : "s"} and
      ${box_.allowed_memory_gb} GB. In use: ${data.used.cores} cores, ${data.used.memory_gb} GB.</p>
    ${list("Running", data.running)}${list("Waiting", data.queued)}${list("Just finished", data.recent)}`;
}

function renderPanel() {
  const body = document.getElementById("panel-body");
  const scroll = document.getElementById("panel").scrollTop;
  if (selected.kind === "tower") {
    const made = towerPanel(selected.id);
    if (!made) return closePanel();
    body.innerHTML = made;
  } else if (selected.kind === "run") {
    const job = state.factory && allRuns().find((candidate) => candidate.id === selected.id);
    if (!job) return closePanel();
    body.innerHTML = runPanel(job);
  } else if (selected.kind === "factory") {
    if (!state.factory) return closePanel();
    body.innerHTML = factoryPanel(state.factory);
  } else if (selected.kind === "board") {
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
  if (kind !== "agent" || id !== tracked) tracked = null; // looking elsewhere ends a follow
  selected = { kind, id };
  document.getElementById("panel").scrollTop = 0;
  renderPanel();
  document.getElementById("hint").style.opacity = 0;
}

function closePanel() {
  tracked = null;
  selected = null;
  site?.userData.highlight(null);
  document.getElementById("panel").hidden = true;
}

document.getElementById("close").addEventListener("click", closePanel);
addEventListener("keydown", (event) => event.key === "Escape" && closePanel());

// Pointing at a floor in the list picks it out on the building.
for (const [on, off] of [["mouseover", "mouseout"], ["focusin", "focusout"]]) {
  document.getElementById("panel-body").addEventListener(on, (event) => {
    const floor = event.target.closest("[data-floor]");
    if (floor) site?.userData.highlight(floor.dataset.floor);
  });
  document.getElementById("panel-body").addEventListener(off, (event) => {
    if (event.target.closest("[data-floor]")) site?.userData.highlight(null);
  });
}

document.getElementById("panel-body").addEventListener("click", async (event) => {
  const floor = event.target.closest("[data-floor]");
  if (floor) {
    const company = selected?.id;
    goToFloor(floor.dataset.floor);
    return select("tower", company); // the list stays open, so the next floor is one click away
  }
  const whole = event.target.closest("[data-site]");
  if (whole) return lookAt(siteView(whole.dataset.site));
  const agentButton = event.target.closest("[data-agent]");
  if (agentButton) return select("agent", Number(agentButton.dataset.agent));
  const follow = event.target.closest("[data-follow]");
  if (follow) {
    const id = Number(follow.dataset.follow);
    return tracked === id ? ((tracked = null), renderPanel()) : track(id);
  }
  const model = event.target.closest("[data-model]");
  if (model) {
    const detail = { id: Number(model.dataset.model) };
    return dispatchEvent(new CustomEvent("office:model", { detail }));
  }
  const runButton = event.target.closest("[data-run]");
  if (runButton) return select("run", Number(runButton.dataset.run));
  if (event.target.closest("[data-look]") && selected) return flyToRoom(selected.id);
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
  const { agentId, roomId, boardRoomId, runId, factory: gauge, tower } = hit.object.userData;
  // The storey under your feet is not a building to open: only its walls are.
  const underfoot = tower !== undefined && tower === state?.campus?.open.company
    && hit.face && hit.face.normal.y > 0.5;
  if (underfoot) return;
  const picked =
    tower !== undefined ? ["tower", tower]
    : runId !== undefined ? ["run", runId]
    : gauge ? ["factory", 0]
    : agentId !== undefined ? ["agent", agentId]
    : roomId !== undefined ? ["room", roomId]
    : boardRoomId !== undefined ? ["board", boardRoomId]
    : null;
  if (!picked) return;
  // A right-click that did not turn the view asks what can be done with the thing under it.
  if (event.button === 2) {
    const detail = { kind: picked[0], id: picked[1], x: event.clientX, y: event.clientY };
    dispatchEvent(new CustomEvent("office:menu", { detail }));
  } else select(...picked);
});
addEventListener("office:select", (event) => select(event.detail.kind, event.detail.id));

// ---------------------------------------------------------------- animation
const timer = new THREE.Clock();
const scratch = new THREE.Vector3();
let time = 0;

function animate() {
  const dt = Math.min(timer.getDelta(), 0.1);
  time += dt;
  for (const room of rooms.values()) {
    room.board.tick(dt);
    room.extras.beacon?.userData.tick(time, reducedMotion);
    room.extras.alarm?.userData.tick(time, reducedMotion);
  }
  for (const figure of figures.values()) {
    moveFigure(figure, dt, time);
    const atDesk = !figure.walking && destination(figure) === figure.home;
    const typing = figure.state === "working" && atDesk && !reducedMotion;
    const t = time * 9 + figure.phase;
    figure.arms[0].position.y = 1.08 + (typing ? Math.sin(t) * 0.035 : 0);
    figure.arms[1].position.y = 1.08 + (typing ? Math.cos(t * 1.15) * 0.035 : 0);
    figure.head.rotation.y = typing ? Math.sin(time * 0.9 + figure.phase) * 0.18 : 0;
    if (typing) {
      for (const screen of figure.screens) {
        screen.material.emissiveIntensity = 1.0 + Math.sin(t * 0.6) * 0.18;
      }
    }
    // A slow breath, so nobody looks frozen.
    figure.torso.scale.y = reducedMotion ? 1 : 1 + Math.sin(time * 1.2 + figure.phase) * 0.012;
    if (figure.alert.visible && !reducedMotion) {
      figure.alert.position.y = 2.55 + Math.sin(time * 4 + figure.phase) * 0.08;
    }
    // Name tags fade as the camera comes close, so they never hide the wall board.
    const distance = camera.position.distanceTo(figure.label.getWorldPosition(scratch));
    figure.label.material.opacity = THREE.MathUtils.clamp((distance - 6) / 6, 0, 1);
  }
  world.tick(dt, time, reducedMotion);
  // The land glides to where it is going: down as you go up a floor, sideways to a neighbour.
  if (world.land.position.distanceToSquared(landAt) > 1e-4) {
    world.land.position.lerp(landAt, 1 - Math.exp(-dt * 3.2));
  }
  site?.userData.tick(time, world.isNight(), reducedMotion);
  commons?.userData.tick(time, world.isNight(), reducedMotion);
  factory?.userData.tick(dt, time);
  stepBadger(dt, time);
  stepFlight(dt);
  stepTracking(dt);
  stepKeys(dt);
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(animate);
}

/** Bring one room into view, from the front and above. */
/** Where the camera sits to look at one room. */
function roomView(roomId) {
  const { group } = rooms.get(roomId);
  const centre = group.getWorldPosition(new THREE.Vector3());
  const turned = (x, y, z) => new THREE.Vector3(x, y, z).applyAxisAngle(THREE.Object3D.DEFAULT_UP, group.rotation.y);
  return {
    target: centre.clone().add(turned(0.6, 1.2, -0.6)),
    position: centre.clone().add(turned(3.5, 12.5, 15)),
  };
}

function faceRoom(roomId) {
  const view = roomView(roomId);
  flight = null;
  controls.target.copy(view.target);
  camera.position.copy(view.position);
  controls.update();
}

/** Glide to a room instead of jumping, so it is clear where you ended up. */
function flyToRoom(roomId) {
  if (!rooms.has(roomId)) return;
  if (reducedMotion) return faceRoom(roomId);
  flight = roomView(roomId);
}

// Following one agent: the view stays on them as they walk, until you drag, look at
// something else, or close their panel.
const FOLLOW_DISTANCE = 16;

function track(agentId) {
  if (!figures.has(agentId)) return;
  flight = null;
  select("agent", agentId);
  tracked = agentId;
  renderPanel();
  if (reducedMotion) stepTracking(1000); // no glide: go straight there, once
}

function stepTracking(dt) {
  if (tracked === null) return;
  const figure = figures.get(tracked);
  if (!figure) return void (tracked = null);
  const ease = Math.min(1, 1 - Math.exp(-dt * 4.5));
  const offset = camera.position.clone().sub(controls.target);
  if (offset.length() > FOLLOW_DISTANCE) {
    offset.setLength(THREE.MathUtils.lerp(offset.length(), FOLLOW_DISTANCE, ease));
  }
  controls.target.lerp(figure.person.getWorldPosition(new THREE.Vector3()), ease);
  camera.position.copy(controls.target).add(offset);
  if (reducedMotion) tracked = null;
}
addEventListener("office:track", (event) => track(event.detail.id));

function stepFlight(dt) {
  if (!flight) return;
  const ease = 1 - Math.exp(-dt * 4.5);
  controls.target.lerp(flight.target, ease);
  camera.position.lerp(flight.position, ease);
  if (camera.position.distanceTo(flight.position) < 0.15) flight = null;
}

// Arrow keys or W A S D slide the view across the floor, relative to where you look.
const held = new Set();
const KEY_MOVES = {
  ArrowUp: [0, 1], KeyW: [0, 1], ArrowDown: [0, -1], KeyS: [0, -1],
  ArrowLeft: [-1, 0], KeyA: [-1, 0], ArrowRight: [1, 0], KeyD: [1, 0],
};
const KEY_TURNS = { KeyQ: 1, KeyE: -1 }; // Q and E turn the view
const TURN_SPEED = 1.6; // radians per second
let turnOwed = 0; // radians still to turn after a turn button was pressed

/** Swing the camera around the point it is looking at. */
function turnView(angle) {
  const offset = camera.position.clone().sub(controls.target);
  offset.applyAxisAngle(THREE.Object3D.DEFAULT_UP, angle);
  camera.position.copy(controls.target).add(offset);
}
addEventListener("keydown", (event) => {
  const known = KEY_MOVES[event.code] || KEY_TURNS[event.code];
  if (!known || event.target.closest("input, textarea, button")) return;
  held.add(event.code);
  flight = null;
  event.preventDefault();
});
addEventListener("keyup", (event) => held.delete(event.code));
addEventListener("blur", () => held.clear());

function stepKeys(dt) {
  const eased = reducedMotion ? turnOwed : turnOwed * (1 - Math.exp(-dt * 8));
  turnOwed -= eased;
  let turn = eased;
  let right = 0;
  let ahead = 0;
  for (const code of held) {
    turn += (KEY_TURNS[code] || 0) * TURN_SPEED * dt;
    right += KEY_MOVES[code]?.[0] || 0;
    ahead += KEY_MOVES[code]?.[1] || 0;
  }
  if (turn) turnView(turn);
  if (!right && !ahead) return;
  const forward = camera.getWorldDirection(scratch).setY(0).normalize();
  const speed = Math.max(8, camera.position.distanceTo(controls.target) * 0.5) * dt;
  const move = new THREE.Vector3(-forward.z, 0, forward.x).multiplyScalar(right * speed)
    .addScaledVector(forward, ahead * speed);
  camera.position.add(move);
  controls.target.add(move);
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
  faceRoom,
  flyToRoom,
  isFlying: () => flight !== null,
  track,
  tracking: () => tracked,
  badgerAt: () => badger && [badger.mesh.position.x, badger.mesh.position.z],
  badgerAsleep: () => Boolean(badger?.asleep),
  figureAt: (id) => {
    const person = figures.get(id)?.person;
    return person && person.getWorldPosition(new THREE.Vector3()).toArray();
  },
  sendBadgerTo,
  world: () => world.current(),
  roomAt: (id) => rooms.get(id)?.group.position.toArray(),
  deskOf: (id) => {
    const figure = figures.get(id);
    if (!figure) return null;
    const desk = toWorld(figure.person.parent, figure.home);
    return [desk.x, 0, desk.z];
  },
  meetingAt: () => (meetingBubble?.visible ? meetingBubble.position.toArray() : null),
  factory: () => factory?.userData,
  factoryAt: () => factory?.position.toArray(),
  showFactory: () => {
    const view = factoryView();
    flight = null;
    controls.target.copy(view.target);
    camera.position.copy(view.position);
    controls.update();
  },
  cameraPosition: () => camera.position.toArray(),
  gymSpots: () => [...figures.entries()].filter(([, f]) => f.gymSpot).map(([id, f]) => {
    const home = f.person.parent.position;
    return [id, +(home.x + f.gymSpot.x).toFixed(2), +(home.z + f.gymSpot.z).toFixed(2)];
  }),
  idleSpots: () => [...figures.entries()].filter(([, f]) => f.idleSpot).map(([id, f]) => {
    const home = f.person.parent.position;
    return [id, +(home.x + f.idleSpot.x).toFixed(2), +(home.z + f.idleSpot.z).toFixed(2)];
  }),
  cameraTarget: () => controls.target.toArray(),
  isWalking(agentId) {
    return Boolean(figures.get(agentId).walking);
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

for (const id of ["sky", "weather"]) {
  document.getElementById(id).addEventListener("change", () => state && applySky(state));
}
