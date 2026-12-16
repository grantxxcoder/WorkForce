// A mock-up of the campus as districts: a district per company, a building per person,
// and the land between them. Nothing here is real data; it is for judging the look.
import * as THREE from "three";
import { OrbitControls } from "/office/static/vendor/OrbitControls.js";
import { MONO, box, canvasPanel, cylinder, flat, glow, makeLabel } from "./kit.js";

// ---------------------------------------------------------------- the made-up campus
const VEHICLE_COLOURS = { red: 0xd94f3d, blue: 0x3d7dd9, yellow: 0xf2c230, white: 0xf2f2ee, green: 0x3f9b5a };
const TEMPLATES = { studio: "Courtyard studio", containers: "Container yard", pavilion: "Glass pavilion" };
const DECOR = { garden: "Garden", tech: "Tech", cosy: "Cosy" };
const COMPANIES = [
  {
    name: "Smart Operator", brand: 0x5a6048, accent: 0xd97b43, at: [0, 0],
    people: [
      { name: "Grant", agents: 24, vehicle: ["car", "white"] },
      { name: "Kim", agents: 12, vehicle: ["golf", "green"] },
      { name: "Lena", agents: 6, template: "studio", decor: "garden", vehicle: ["golf", "yellow"] },
    ],
  },
  {
    name: "FNB", brand: 0x0097a7, accent: 0xf2a900, at: [-215, -150],
    people: [
      { name: "Sam", agents: 14, vehicle: ["car", "blue"] },
      { name: "Thabo", agents: 5, template: "containers", decor: "tech", vehicle: ["golf", "red"] },
    ],
    joining: "Zinhle",
  },
  {
    name: "Tracks for Africa", brand: 0xc8642a, accent: 0x2f6b3a, at: [215, -150],
    people: [{ name: "Pieter", agents: 4, template: "pavilion", decor: "cosy", vehicle: ["car", "red"] }],
  },
];
/** Under 10 agents is one floor, under 20 is two, and one more for every ten after that. */
const floorsFor = (agents) => Math.floor(agents / 10) + 1;
const floorJobs = (floors) =>
  floors === 1 ? ["Captain, teams and lobby"]
  : floors === 2 ? ["Lobby and dev teams", "Captain and dev teams"]
  : ["Lobby and dev teams", ...Array(floors - 2).fill("Dev teams"), "Executives"];

// ---------------------------------------------------------------- scene
const canvas = document.getElementById("scene");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x86c5f4);
scene.fog = new THREE.Fog(0x86c5f4, 500, 1500);
const camera = new THREE.PerspectiveCamera(45, 1, 0.5, 2500);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.maxPolarAngle = Math.PI / 2.12;
controls.minDistance = 20;
controls.maxDistance = 900;
controls.screenSpacePanning = false;
controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
controls.touches = { ONE: THREE.TOUCH.PAN, TWO: THREE.TOUCH.DOLLY_ROTATE };
scene.add(new THREE.HemisphereLight(0xffffff, 0x6b7a5a, 1.55));
const sun = new THREE.DirectionalLight(0xfff4dd, 1.5);
sun.position.set(120, 260, 160);
scene.add(sun);

function resize() {
  renderer.setSize(innerWidth, innerHeight, false);
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
}
addEventListener("resize", resize);
resize();

const pickable = [];
const spinning = []; // things that turn: wind turbines
const riding = []; // lift cars
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
const tint = (colour, towards, share) => new THREE.Color(colour).lerp(new THREE.Color(towards), share).getHex();
const css = (colour) => `#${colour.toString(16).padStart(6, "0")}`;

// ---------------------------------------------------------------- small parts
function tree(x, z, size = 1, pine = false) {
  const made = new THREE.Group();
  made.add(cylinder(0.22 * size, 0.3 * size, 1.6 * size, flat(0x6e5a3c), 0, 0.8 * size, 0, 6));
  if (pine) {
    [0, 1, 2].forEach((tier) => {
      const cone = new THREE.Mesh(new THREE.ConeGeometry((1.5 - tier * 0.4) * size, 1.7 * size, 7), flat(tier % 2 ? 0x3f7a4a : 0x356b41));
      cone.position.y = (2 + tier * 1.05) * size;
      made.add(cone);
    });
  } else {
    const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(1.5 * size, 0), flat(0x4f8a4c));
    crown.position.y = 2.7 * size;
    made.add(crown);
  }
  made.position.set(x, 0, z);
  return made;
}

function disc(radius, colour, y = 0.02, segments = 48) {
  const mesh = new THREE.Mesh(new THREE.CircleGeometry(radius, segments), flat(colour));
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.y = y;
  return mesh;
}

const put = (thing, x, z) => {
  thing.position.x = x;
  thing.position.z = z;
  return thing;
};

/** A flat strip from one point to another: a road, a path, a stretch of river. */
function strip(from, to, width, colour, y = 0.05) {
  const length = Math.hypot(to[0] - from[0], to[1] - from[1]);
  const made = box(width, 0.1, length, flat(colour), (from[0] + to[0]) / 2, y, (from[1] + to[1]) / 2);
  made.rotation.y = Math.atan2(to[0] - from[0], to[1] - from[1]);
  return made;
}

function board(lines, { width = 10, height = 3, background = "#141a26", edge = "#7cc4ff" } = {}) {
  const panel = canvasPanel(width, height, 64);
  const { ctx, canvas: face } = panel;
  ctx.fillStyle = background;
  ctx.fillRect(0, 0, face.width, face.height);
  ctx.strokeStyle = edge;
  ctx.lineWidth = 8;
  ctx.strokeRect(4, 4, face.width - 8, face.height - 8);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  lines.forEach((line, index) => {
    let size = line.size;
    do {
      ctx.font = `${line.weight || 700} ${size}px ${line.mono ? MONO : "system-ui, sans-serif"}`;
      size -= 4;
    } while (ctx.measureText(line.text).width > face.width - 40 && size > 14);
    ctx.fillStyle = line.color || "#ffffff";
    ctx.fillText(line.text, face.width / 2, (face.height * (index + 1)) / (lines.length + 1));
  });
  panel.texture.needsUpdate = true;
  panel.mesh.material.side = THREE.DoubleSide;
  return panel.mesh;
}

function vehicle([kind, colour]) {
  const made = new THREE.Group();
  const paint = flat(VEHICLE_COLOURS[colour]), dark = flat(0x22262e);
  if (kind === "golf") {
    made.add(box(1.5, 0.5, 2.6, paint, 0, 0.6, 0), box(1.3, 0.5, 0.5, flat(0xe8e2d0), 0, 1.05, -0.3));
    for (const [x, z] of [[-0.65, -1.1], [0.65, -1.1], [-0.65, 1.1], [0.65, 1.1]]) made.add(box(0.08, 1.4, 0.08, dark, x, 1.5, z));
    made.add(box(1.6, 0.1, 2.7, flat(0xf2f2ee), 0, 2.2, 0));
  } else {
    made.add(box(1.9, 0.75, 4.2, paint, 0, 0.75, 0), box(1.7, 0.7, 2.1, flat(0x9fc4e0), 0, 1.45, -0.2), box(1.75, 0.08, 2.15, paint, 0, 1.84, -0.2));
  }
  const reach = kind === "golf" ? 0.85 : 1.4;
  for (const [x, z] of [[-0.8, -reach], [0.8, -reach], [-0.8, reach], [0.8, reach]]) {
    const wheel = cylinder(0.36, 0.36, 0.3, dark, x, 0.36, z, 10);
    wheel.rotation.z = Math.PI / 2;
    made.add(wheel);
  }
  return made;
}

const wallTextures = new Map();
function windowed(colour) {
  if (wallTextures.has(colour)) return wallTextures.get(colour);
  const face = document.createElement("canvas");
  face.width = 256;
  face.height = 160;
  const ctx = face.getContext("2d");
  ctx.fillStyle = css(colour);
  ctx.fillRect(0, 0, 256, 160);
  ctx.fillStyle = "rgba(0,0,0,0.14)";
  ctx.fillRect(0, 0, 256, 8);
  for (const x of [28, 144]) {
    ctx.fillStyle = "#9fd3ee";
    ctx.fillRect(x, 36, 84, 84);
    ctx.strokeStyle = "rgba(255,255,255,0.75)";
    ctx.lineWidth = 5;
    ctx.strokeRect(x, 36, 84, 84);
  }
  const texture = new THREE.CanvasTexture(face);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = THREE.RepeatWrapping;
  wallTextures.set(colour, texture);
  return texture;
}
function wall(colour, length) {
  const map = windowed(colour).clone();
  map.repeat.set(Math.max(1, Math.round(length / 7)), 1);
  map.needsUpdate = true;
  return new THREE.MeshStandardMaterial({ map, roughness: 0.9 });
}

// ---------------------------------------------------------------- a person's building
const STOREY = 5.2;
const TOWER = { w: 24, d: 18 };

/** Two floors or more: a block with a floor per ten agents, a lift and a staircase. */
function tower(person, company) {
  const made = new THREE.Group();
  const floors = floorsFor(person.agents);
  const jobs = floorJobs(floors);
  for (let level = 0; level < floors; level += 1) {
    // The top floor is the executives': the company's accent colour marks it out.
    const top = level === floors - 1 && floors > 2;
    const colour = top ? tint(company.accent, 0xffffff, 0.35) : tint(company.brand, 0xf1ede2, level % 2 ? 0.72 : 0.6);
    const long = wall(colour, TOWER.d), wide = wall(colour, TOWER.w), plain = flat(0x8b909c);
    const inset = top ? 2.4 : 0;
    const storey = new THREE.Mesh(
      new THREE.BoxGeometry(TOWER.w - inset, STOREY - 0.4, TOWER.d - inset),
      [long, long, plain, plain, wide, wide],
    );
    storey.position.y = level * STOREY + (STOREY - 0.4) / 2;
    storey.userData.info = person;
    pickable.push(storey);
    made.add(storey, box(TOWER.w + 0.8, 0.4, TOWER.d + 0.8, flat(0x5c6270), 0, (level + 1) * STOREY - 0.2, 0));
    const band = board(
      [{ text: `${level + 1}  ${jobs[level]}`, size: 44, color: "#ffffff" }],
      { width: 13, height: 1.5, background: "rgba(16,20,30,0.9)", edge: css(company.accent) },
    );
    band.position.set(0, level * STOREY + STOREY - 1.15, TOWER.d / 2 - inset / 2 + 0.06);
    made.add(band);
  }
  // The door, a canopy over it, and the roof terrace on top.
  made.add(box(3.4, 3, 0.3, flat(0x2b3a55), 0, 1.5, TOWER.d / 2 + 0.1), box(6, 0.25, 2.6, flat(company.accent), 0, 3.3, TOWER.d / 2 + 1.3));
  const roof = floors * STOREY;
  made.add(box(TOWER.w - 4, 0.5, 0.3, flat(company.accent), 0, roof + 0.25, TOWER.d / 2 - 1.8));
  made.add(tree(-7, -4, 0.7).translateY(roof), tree(7, 3, 0.6).translateY(roof), box(5, 1.4, 3, flat(0x6a7080), 5, roof + 0.7, -5));

  // The lift and the staircase, up the left wall.
  const steel = flat(0x5b6474), tread = flat(0xc9ced8);
  const cx = -TOWER.w / 2 - 2.4;
  for (const [x, z] of [[-1.5, -1.5], [1.5, -1.5], [-1.5, 1.5], [1.5, 1.5]]) made.add(box(0.24, roof + 1.2, 0.24, steel, cx + x, roof / 2 + 0.6, -3 + z));
  const glass = new THREE.Mesh(
    new THREE.BoxGeometry(3, roof + 1, 3),
    new THREE.MeshStandardMaterial({ color: 0xbfe3ff, transparent: true, opacity: 0.22, depthWrite: false }),
  );
  glass.position.set(cx, roof / 2 + 0.5, -3);
  const car = box(2.4, 2.6, 2.4, glow(0xffc857, 0.5), cx, 1.3, -3);
  riding.push({ car, top: floors, phase: person.name.length });
  made.add(glass, car, box(3.5, 0.35, 3.5, steel, cx, roof + 1.3, -3));
  const rise = STOREY / 2, run = 5, length = Math.hypot(run, rise), tilt = Math.atan2(rise, run);
  for (let level = 0; level < floors; level += 1) {
    const base = level * STOREY;
    const up = box(1.2, 0.22, length, tread, cx - 0.7, base + rise / 2, 1.2 + run / 2);
    up.rotation.x = -tilt;
    const back = box(1.2, 0.22, length, tread, cx + 0.7, base + rise * 1.5, 1.2 + run / 2);
    back.rotation.x = tilt;
    made.add(up, back, box(2.8, 0.22, 1.3, steel, cx, base + rise, 1.2 + run + 0.6), box(2.8, 0.22, 1.3, steel, cx, base + STOREY, 0.6));
  }
  for (const z of [0, 1.2 + run + 1.2]) for (const x of [-1.35, 1.35]) made.add(box(0.16, roof, 0.16, steel, cx + x, roof / 2, z));
  made.userData.height = roof;
  return made;
}

/** The three one-floor places someone can choose from. */
const oneFloor = {
  // Low rooms around a garden, with a gate at the front.
  studio(person, company) {
    const made = new THREE.Group();
    const wallColour = tint(company.brand, 0xf3ead6, 0.7), roof = flat(tint(company.accent, 0x8a4a2a, 0.3));
    const wing = (w, d, x, z) => {
      const room = new THREE.Mesh(new THREE.BoxGeometry(w, 3.6, d), [wall(wallColour, d), wall(wallColour, d), roof, roof, wall(wallColour, w), wall(wallColour, w)]);
      room.position.set(x, 1.8, z);
      room.userData.info = person;
      pickable.push(room);
      made.add(room, box(w + 0.8, 0.35, d + 0.8, roof, x, 3.75, z));
    };
    wing(24, 6, 0, -7);
    wing(6, 10, -9, 1);
    wing(6, 10, 9, 1);
    wing(8, 3, -8, 7.5);
    wing(8, 3, 8, 7.5);
    made.add(box(8, 0.3, 0.3, flat(company.accent), 0, 3.4, 8.2)); // the gate's beam
    made.add(put(disc(4.4, 0x7fb36a, 0.08), 0, 1), tree(0, 1, 1));
    made.userData.height = 4;
    return made;
  },
  // Shipping containers as rooms, with a deck and a canopy between them.
  containers(person, company) {
    const made = new THREE.Group();
    const paints = [company.brand, company.accent, 0xe8e2d0, tint(company.brand, 0x1c2430, 0.5), company.accent, 0xd94f3d];
    const can = (x, y, z, turn, index) => {
      const body = box(11, 2.8, 2.9, flat(paints[index % paints.length]), x, y + 1.4, z);
      body.rotation.y = turn;
      body.userData.info = person;
      pickable.push(body);
      const window = box(2.4, 1.3, 0.1, flat(0x9fd3ee), 0, 0.2, 1.46);
      body.add(window, box(1.2, 2.1, 0.1, flat(0x2b3a55), -3.4, -0.3, 1.46));
      made.add(body);
    };
    can(-5.6, 0, -6, 0, 0);
    can(5.9, 0, -6, 0, 1);
    can(-10, 0, 2, Math.PI / 2, 2);
    can(10, 0, 2, Math.PI / 2, 3);
    can(-2, 2.8, -6, 0, 4); // one on top, as a lookout: still a single working floor
    made.add(box(16, 0.25, 9, flat(0xb98d5a), 0, 0.13, 2.5)); // the deck
    for (const [x, z] of [[-6, -1], [6, -1], [-6, 6], [6, 6]]) made.add(box(0.2, 4, 0.2, flat(0x3a4050), x, 2, z));
    made.add(box(13, 0.15, 8, flat(tint(company.accent, 0xffffff, 0.2)), 0, 4.05, 2.5));
    made.add(box(3, 0.9, 1.6, flat(0x6e5a3c), -2, 0.7, 3), box(3, 0.9, 1.6, flat(0x6e5a3c), 3, 0.7, 1));
    made.userData.height = 6;
    return made;
  },
  // One glass hall under a wide roof, the desks in plain sight.
  pavilion(person, company) {
    const made = new THREE.Group();
    made.add(box(26, 0.5, 18, flat(0xd9d4c7), 0, 0.25, 0));
    const hall = new THREE.Mesh(
      new THREE.BoxGeometry(22, 4, 14),
      new THREE.MeshStandardMaterial({ color: 0xbfe3ff, transparent: true, opacity: 0.28, depthWrite: false, roughness: 0.2 }),
    );
    hall.position.y = 2.5;
    hall.userData.info = person;
    pickable.push(hall);
    made.add(hall, box(28, 0.5, 20, flat(tint(company.brand, 0xffffff, 0.15)), 0, 4.8, 0), box(28.4, 0.25, 20.4, flat(company.accent), 0, 5.15, 0));
    for (const x of [-11, -3.7, 3.7, 11]) for (const z of [-7, 7]) made.add(cylinder(0.25, 0.25, 4.2, flat(0x5b6474), x, 2.6, z, 8));
    for (const [x, z] of [[-6, -3], [0, -3], [6, -3], [-6, 3], [0, 3], [6, 3]]) {
      made.add(box(3, 0.15, 1.5, flat(0xb98d5a), x, 1.3, z), box(1, 0.6, 0.08, glow(0x9fd3ee, 0.6), x, 1.75, z - 0.3));
    }
    made.userData.height = 5.4;
    return made;
  },
};

/** What someone chose to dress their place with. */
const decorate = {
  garden(made) {
    for (const [x, z] of [[-14, 9], [14, 9], [-15, -3], [15, -3]]) made.add(tree(x, z, 0.8));
    for (const x of [-6, -3, 3, 6]) made.add(box(1.6, 0.7, 1.6, flat(0x8a5a3a), x, 0.35, 11), box(1.3, 0.6, 1.3, flat(0x64a05a), x, 0.95, 11));
    made.add(put(disc(2.6, 0x6fb7d6, 0.1), 13, 13)); // a pond
  },
  tech(made) {
    made.add(cylinder(0.14, 0.2, 11, flat(0x5b6474), 14, 5.5, -9, 6), box(0.4, 0.4, 0.4, glow(0xff5468, 1.4), 14, 11.2, -9));
    const dish = new THREE.Mesh(new THREE.SphereGeometry(1.6, 12, 6, 0, Math.PI * 2, 0, Math.PI / 2.6), flat(0xe8e8ee));
    dish.position.set(-13, 3.2, -9);
    dish.rotation.set(Math.PI * 0.8, 0, 0.3);
    made.add(dish, cylinder(0.15, 0.15, 2.6, flat(0x5b6474), -13, 1.3, -9, 6));
    for (const z of [-9.6, 11]) made.add(box(26, 0.12, 0.12, glow(0x3dffd0, 1.2), 0, 0.25, z));
  },
  cosy(made) {
    for (const [x, z] of [[-13, 11], [0, 12.5], [13, 11]]) {
      made.add(cylinder(0.08, 0.1, 3.4, flat(0x3a4050), x, 1.7, z, 6));
      made.add(box(0.35, 0.35, 0.35, glow(0xffd98a, 1.3), x, 3.5, z));
    }
    for (const x of [-9, -4.5, 4.5, 9]) made.add(box(0.22, 0.22, 0.22, glow(0xffd98a, 1.3), x, 3.1, 11.6));
    made.add(cylinder(1.1, 1.3, 0.5, flat(0x5c5f66), 0, 0.25, 15, 8), box(0.6, 0.5, 0.6, glow(0xff8a3d, 1.5), 0, 0.7, 15));
    made.add(box(3, 0.4, 0.8, flat(0x8a5a3a), -3.2, 0.5, 15), box(3, 0.4, 0.8, flat(0x8a5a3a), 3.2, 0.5, 15));
  },
};

function building(person, company) {
  const floors = floorsFor(person.agents);
  const made = floors > 1 ? tower(person, company) : oneFloor[person.template](person, company);
  if (floors === 1) decorate[person.decor](made);
  const kind = floors > 1 ? `${floors} floors` : `${TEMPLATES[person.template]} · ${DECOR[person.decor]}`;
  const tag = makeLabel([
    { text: person.name, font: "700 46px system-ui, sans-serif", color: "#ffffff" },
    { text: `${person.agents} agents · ${kind}`, font: `600 24px ${MONO}`, color: "#9fd0ff" },
  ], { scale: 3.4 });
  tag.position.y = made.userData.height + 5.5;
  made.add(tag);
  const ride = vehicle(person.vehicle);
  ride.position.set(15.5, 0, 12);
  ride.rotation.y = Math.PI / 2.4;
  made.add(ride, box(4.4, 0.06, 6.2, flat(0xcfc9ba), 15.5, 0.04, 12));
  person.floors = floors;
  person.company = company.name;
  return made;
}

// ---------------------------------------------------------------- a district
/** The company's shared hall: reception at the front, the training room and the Burrow
 * behind it, and the factory with its chimney at the back. */
function hall(company) {
  const made = new THREE.Group();
  const body = tint(company.brand, 0xf1ede2, 0.5);
  const reception = new THREE.Mesh(new THREE.BoxGeometry(14, 4.4, 9), [wall(body, 9), wall(body, 9), flat(0x8b909c), flat(0x8b909c), wall(body, 14), wall(body, 14)]);
  reception.position.set(0, 2.2, 5);
  made.add(reception, box(15, 0.4, 10, flat(company.accent), 0, 4.6, 5));
  made.add(box(18, 5.6, 12, flat(tint(company.brand, 0x2a2e33, 0.45)), 0, 2.8, -6)); // the factory
  made.add(cylinder(0.9, 1.1, 11, flat(0x7a4a3a), 6, 5.5, -9, 10), cylinder(0.9, 1.1, 8, flat(0x7a4a3a), 3, 4, -9, 10));
  made.add(box(8, 3.6, 8, flat(0xe2c9a0), -13, 1.8, -5)); // the training room
  const burrow = new THREE.Mesh(new THREE.SphereGeometry(5, 12, 8, 0, Math.PI * 2, 0, Math.PI / 2), flat(0x6f8f5a));
  burrow.position.set(14, 0, -3);
  made.add(burrow, box(2, 2, 0.4, flat(0x3a2c20), 14, 1, 2)); // the Burrow, under a mound
  const sign = board([{ text: "RECEPTION", size: 60 }, { text: "training · the Burrow · factory", size: 30, color: "#9fb4d4", mono: true }], { width: 11, height: 2.4, edge: css(company.accent) });
  sign.position.set(0, 6.3, 9.6);
  made.add(sign, box(4.5, 1.1, 1.2, flat(0x6e5a3c), 0, 0.55, 10.6)); // the desk, out front
  for (const x of [-5, -3.6, -2.2]) made.add(box(0.1, 0.9, 1.6, flat(0x3a4050), x - 6, 0.45, 11)); // bike racks
  return made;
}

function gate(company) {
  const made = new THREE.Group();
  const stone = flat(tint(company.brand, 0x2a2e33, 0.25));
  made.add(box(2, 9, 2, stone, -8, 4.5, 0), box(2, 9, 2, stone, 8, 4.5, 0), box(20, 2.6, 2.2, stone, 0, 9.6, 0));
  const name = board([{ text: company.name.toUpperCase(), size: 110 }], { width: 15, height: 2.2, background: css(company.brand), edge: css(company.accent) });
  name.position.set(0, 9.6, 1.16);
  const back = name.clone();
  back.position.z = -1.16;
  made.add(name, back);
  for (const x of [-12, 12]) {
    made.add(cylinder(0.12, 0.14, 12, flat(0xdadde4), x, 6, 0, 6), box(3.4, 2, 0.08, flat(company.accent), x + 1.8, 10.6, 0));
  }
  return made;
}

/** The company's name written across the ground, to read from high up. */
function lettering(company, radius) {
  const panel = canvasPanel(radius * 1.5, radius * 0.26, 10);
  const { ctx, canvas: face } = panel;
  ctx.font = `800 ${Math.floor(face.height * 0.8)}px system-ui, sans-serif`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillStyle = "rgba(255,255,255,0.85)";
  ctx.fillText(company.name.toUpperCase(), face.width / 2, face.height / 2, face.width - 10);
  panel.texture.needsUpdate = true;
  panel.mesh.rotation.x = -Math.PI / 2;
  return panel.mesh;
}

function district(company, facing) {
  const made = new THREE.Group();
  const plots = company.people.length + (company.joining ? 1 : 0);
  const radius = 50 + plots * 7;
  company.radius = radius;
  made.add(disc(radius, tint(company.brand, 0xcfd8b8, 0.72), 0.02, 64), disc(radius - 3, tint(company.brand, 0xe6e2d2, 0.8), 0.045, 64));
  const paving = tint(company.brand, 0xe9e4d6, 0.85);
  // The way in: gate, a drive to the square, the square with something in the middle.
  made.add(gate(company).translateZ(radius - 1));
  made.add(strip([0, radius], [0, 14], 7, 0x4a4e57, 0.08), disc(15, paving, 0.09));
  const centre = hallmark(company);
  made.add(centre);
  // The shared hall to the right of the drive, visitors' parking to the left.
  const shared = hall(company);
  shared.position.set(30, 0, radius - 40);
  shared.rotation.y = -Math.PI / 2;
  made.add(shared, strip([4, radius - 40], [18, radius - 40], 4, paving, 0.1));
  made.add(box(13, 0.08, 16, flat(0x4a4e57), -24, 0.1, radius - 34));
  for (const z of [-5, -1.6, 1.8, 5.2]) made.add(box(5.5, 0.02, 0.2, flat(0xf3f0e4), -24, 0.16, radius - 34 + z));
  const visit = board([{ text: "VISITORS", size: 52 }, { text: "golf carts and cars", size: 26, color: "#9fb4d4", mono: true }], { width: 6.5, height: 1.8 });
  visit.position.set(-24, 3.2, radius - 43);
  made.add(visit, box(0.2, 2.6, 0.2, flat(0x3a4050), -24, 1.3, radius - 43));
  // A building per person, in an arc behind the square, each facing it.
  const spread = Math.min(0.62, 1.5 / Math.max(plots - 1, 1) + 0.1);
  for (let index = 0; index < plots; index += 1) {
    const angle = (index - (plots - 1) / 2) * spread * (plots > 2 ? 1.25 : 1.5);
    const reach = radius - 30;
    const x = Math.sin(angle) * reach, z = -Math.cos(angle) * reach * 0.82;
    const person = company.people[index];
    const plot = person ? building(person, company) : site(company);
    plot.position.set(x, 0, z);
    plot.rotation.y = Math.atan2(-x, -z) * 0.55; // turned part of the way towards the square
    made.add(plot, strip([x * 0.3, z * 0.3], [x * 0.78, z * 0.78], 3.4, paving, 0.1));
  }
  // Trees around the edge, leaving the gate clear.
  for (let step = 0; step < 26; step += 1) {
    const angle = (step / 26) * Math.PI * 2;
    if (Math.abs(Math.sin(angle)) < 0.3 && Math.cos(angle) > 0) continue;
    made.add(tree(Math.sin(angle) * (radius - 5), Math.cos(angle) * (radius - 5), 0.9 + (step % 3) * 0.2, step % 2 === 0));
  }
  const title = makeLabel([
    { text: company.name, font: "800 60px system-ui, sans-serif", color: "#ffffff" },
    { text: `${company.people.length} ${company.people.length === 1 ? "person" : "people"} · ${company.people.reduce((sum, each) => sum + each.agents, 0)} agents`, font: `600 28px ${MONO}`, color: "#ffd98a" },
  ], { scale: 7 });
  title.position.set(0, 46, 0);
  made.add(title);
  made.position.set(company.at[0], 0, company.at[1]);
  made.rotation.y = facing;
  return made;
}

/** What stands in the middle of a district's square. */
function hallmark(company) {
  const made = new THREE.Group();
  if (company.name === "Smart Operator") {
    // The honey badger, on a plinth.
    made.add(cylinder(2.6, 3, 1.6, flat(0x8b909c), 0, 0.8, 0, 10));
    const body = new THREE.Mesh(new THREE.IcosahedronGeometry(1.5, 0), flat(0x2a2e33));
    body.scale.set(1, 0.8, 1.6);
    body.position.y = 2.6;
    made.add(body, box(1.5, 0.35, 3.2, flat(0xe8e8ee), 0, 3.5, 0), box(0.9, 0.8, 0.9, flat(0x2a2e33), 0, 2.7, 2.3));
  } else {
    made.add(cylinder(4, 4.4, 0.8, flat(0x9aa0aa), 0, 0.4, 0, 14), disc(3.5, 0x6fb7d6, 0.84), cylinder(0.3, 0.5, 2.4, flat(0x9aa0aa), 0, 1.6, 0, 8));
    made.add(box(0.5, 0.5, 0.5, glow(0xbfe3ff, 0.8), 0, 3, 0));
  }
  for (const [x, z] of [[-9, -6], [9, -6]]) made.add(box(3.2, 0.5, 0.9, flat(0x8a5a3a), x, 0.5, z));
  return made;
}

/** A plot where someone is still being set up in the lobby: a frame, a crane, a fence. */
function site(company) {
  const made = new THREE.Group();
  const steel = flat(0xf2a900), frame = flat(0x8b909c);
  made.add(box(22, 0.3, 16, flat(0xb9a98a), 0, 0.15, 0));
  for (const x of [-9, 0, 9]) for (const z of [-6, 6]) made.add(box(0.5, 9, 0.5, frame, x, 4.5, z));
  for (const y of [4.6, 9]) made.add(box(19, 0.4, 0.4, frame, 0, y, -6), box(19, 0.4, 0.4, frame, 0, y, 6), box(0.4, 0.4, 12.4, frame, -9, y, 0), box(0.4, 0.4, 12.4, frame, 9, y, 0));
  made.add(box(1.2, 26, 1.2, steel, 13, 13, -9), box(24, 0.9, 0.9, steel, 6, 26, -9), box(0.12, 9, 0.12, flat(0x22262e), -3, 21.5, -9), box(2.2, 1.4, 2.2, flat(0x8a5a3a), -3, 16.4, -9));
  const sign = board([{ text: `${company.joining} is joining`, size: 56 }, { text: "being set up in the lobby", size: 28, color: "#9fb4d4", mono: true }], { width: 9, height: 2.4, edge: "#f2a900" });
  sign.position.set(0, 2.6, 9.5);
  made.add(sign);
  const tag = makeLabel([{ text: "Under construction", font: `700 30px ${MONO}`, color: "#ffd98a" }], { scale: 3 });
  tag.position.y = 31;
  made.add(tag);
  return made;
}

// ---------------------------------------------------------------- between the districts
const land = new THREE.Group();
scene.add(land);
const grass = new THREE.Mesh(new THREE.CircleGeometry(1400, 64), new THREE.MeshStandardMaterial({ color: 0x5d9b55, roughness: 1 }));
grass.rotation.x = -Math.PI / 2;
grass.position.y = -0.05;
land.add(grass);

const hub = COMPANIES[0];
const made = COMPANIES.map((company) => {
  // A client's gate faces the hub; the hub's faces the front.
  const facing = company === hub ? 0 : Math.atan2(-company.at[0], -company.at[1]);
  const group = district(company, facing);
  land.add(group);
  // The name on the grass in front, always the right way up from where you start.
  const words = lettering(company, company.radius);
  words.position.set(company.at[0], 0.06, company.at[1] + company.radius + (company === hub ? 46 : 14));
  land.add(words);
  return group;
});

const RIVER = 128; // how far out from the hub the river runs
const TRAM = 104;
const WATER = 0x5aa9d6;

// Roads: only ever between a client and the hub. Clients have no road to each other.
for (const company of COMPANIES.slice(1)) {
  const far = Math.hypot(...company.at);
  const toward = [company.at[0] / far, company.at[1] / far];
  const from = [toward[0] * (hub.radius - 2), toward[1] * (hub.radius - 2)];
  const to = [toward[0] * (far - company.radius + 1), toward[1] * (far - company.radius + 1)];
  land.add(strip(from, to, 9, 0x3b3f48, 0.07), strip(from, to, 13.5, 0xbdb8aa, 0.04));
  const turn = Math.atan2(toward[0], toward[1]);
  for (let along = hub.radius + 4; along < far - company.radius - 2; along += 7) {
    const dash = box(0.3, 0.02, 3, flat(0xf3f0e4), toward[0] * along, 0.14, toward[1] * along);
    dash.rotation.y = turn;
    land.add(dash);
  }
  // A bridge where the road meets the river, and a bus stop a little further on.
  const bridge = new THREE.Group();
  bridge.add(box(15, 0.7, 20, flat(0x9aa0aa), 0, 0.55, 0));
  for (const x of [-7, 7]) bridge.add(box(0.4, 1.4, 20, flat(0xdadde4), x, 1.5, 0));
  bridge.position.set(toward[0] * RIVER, 0, toward[1] * RIVER);
  bridge.rotation.y = turn;
  land.add(bridge);
  const stop = new THREE.Group();
  stop.add(box(5, 0.2, 2, flat(0x3d7dd9), 0, 2.8, 0), box(0.15, 2.8, 0.15, flat(0x3a4050), -2.3, 1.4, 0), box(0.15, 2.8, 0.15, flat(0x3a4050), 2.3, 1.4, 0), box(4, 0.4, 0.8, flat(0x8a5a3a), 0, 0.5, 0));
  stop.position.set(toward[0] * (RIVER + 26) + toward[1] * 9.5, 0, toward[1] * (RIVER + 26) - toward[0] * 9.5);
  stop.rotation.y = turn + Math.PI / 2;
  land.add(stop);
  // Lamps along the road.
  for (let along = hub.radius + 10; along < far - company.radius; along += 22) {
    if (Math.abs(along - RIVER) < 14) continue;
    const x = toward[0] * along - toward[1] * 7.6, z = toward[1] * along + toward[0] * 7.6;
    land.add(cylinder(0.12, 0.16, 5, flat(0x3a4050), x, 2.5, z, 6), box(0.9, 0.25, 0.5, glow(0xfff1c4, 0.5), x, 5, z));
  }
}

// The river: an arc behind the hub, from the lake on the left out to the far right.
const bank = [];
for (let degrees = 168; degrees <= 372; degrees += 6) {
  const angle = (degrees * Math.PI) / 180;
  bank.push([Math.cos(angle) * RIVER, Math.sin(angle) * RIVER]);
}
bank.push([200, 70], [320, 150], [520, 240]);
for (let index = 1; index < bank.length; index += 1) land.add(strip(bank[index - 1], bank[index], 13, WATER, 0.03));
const lake = disc(34, WATER, 0.035);
lake.scale.set(1.25, 1, 1);
put(lake, -150, 48);
land.add(lake, put(disc(5, 0x64a05a, 0.06), -158, 52), tree(-158, 52, 0.9));
for (const [x, z] of [[-128, 70], [-170, 82], [-185, 40], [-120, 22]]) land.add(tree(x, z, 1.2, true));

// The tram: a loop around the hub's district, with a stop by each road.
const rail = new THREE.Mesh(new THREE.RingGeometry(TRAM - 0.9, TRAM + 0.9, 96), flat(0x6a6f7a));
rail.rotation.x = -Math.PI / 2;
rail.position.y = 0.16;
land.add(rail);
const tram = new THREE.Group();
tram.add(box(2.6, 2.6, 9, flat(0xd94f3d), 0, 1.9, 0), box(2.7, 0.9, 8.4, flat(0xbfe3ff), 0, 2.4, 0), box(2.7, 0.3, 9.2, flat(0xf2f2ee), 0, 3.35, 0));
land.add(tram);

// A park with a sports field, front right.
land.add(put(disc(46, 0x4f8f4a, 0.03), 165, 92));
const pitch = box(40, 0.08, 24, flat(0x3f9b5a), 165, 0.08, 96);
land.add(pitch, box(40, 0.02, 0.3, flat(0xffffff), 165, 0.14, 96), box(0.3, 0.02, 24, flat(0xffffff), 165, 0.14, 96));
for (const x of [145.2, 184.8]) land.add(box(0.2, 2.4, 7, flat(0xffffff), x, 1.2, 96));
for (const [x, z] of [[130, 70], [142, 62], [190, 66], [202, 80], [128, 112], [200, 118], [165, 126]]) land.add(tree(x, z, 1.3, (x + z) % 2 === 0));
for (const x of [150, 180]) land.add(box(3.2, 0.5, 0.9, flat(0x8a5a3a), x, 0.5, 80));

// Solar panels and wind turbines, front left: what the factories run on.
for (let row = 0; row < 4; row += 1) {
  for (let column = 0; column < 6; column += 1) {
    const panel = box(5, 0.15, 3, flat(0x27408a), -262 + column * 6.4, 1.5, 110 + row * 6);
    panel.rotation.x = -0.5;
    land.add(panel, box(0.2, 1.4, 0.2, flat(0x5b6474), -262 + column * 6.4, 0.7, 110 + row * 6));
  }
}
for (const [x, z] of [[-290, 60], [-320, 104], [-298, 150]]) {
  land.add(cylinder(0.5, 0.9, 30, flat(0xf2f2ee), x, 15, z, 8));
  const rotor = new THREE.Group();
  for (let blade = 0; blade < 3; blade += 1) {
    const arm = box(0.9, 13, 0.3, flat(0xf2f2ee), 0, 6.5, 0);
    const holder = new THREE.Group();
    holder.add(arm);
    holder.rotation.z = (blade * Math.PI * 2) / 3;
    rotor.add(holder);
  }
  rotor.position.set(x, 30, z + 1);
  spinning.push(rotor);
  land.add(rotor);
}

// By the hub's gate: the billboard with the day's numbers, food trucks, a water tower.
const totals = COMPANIES.flatMap((company) => company.people);
const billboard = board([
  { text: "TODAY  $0.00", size: 96 },
  { text: `${COMPANIES.length} companies · ${totals.length} people · ${totals.reduce((sum, each) => sum + each.agents, 0)} agents`, size: 40, color: "#9fb4d4", mono: true },
], { width: 20, height: 6 });
billboard.position.set(-34, 9, hub.radius + 14);
billboard.rotation.y = 0.25;
land.add(billboard, box(0.6, 6.4, 0.6, flat(0x3a4050), -41, 3.2, hub.radius + 15.6), box(0.6, 6.4, 0.6, flat(0x3a4050), -27, 3.2, hub.radius + 12.2));
[[0xd94f3d, 20], [0x3f9b5a, 29]].forEach(([colour, x]) => {
  land.add(box(5.5, 2.6, 2.4, flat(colour), x, 1.8, hub.radius + 12), box(5.9, 0.15, 3.4, flat(0xf2f2ee), x, 3.3, hub.radius + 12.6), box(1.6, 0.9, 0.1, flat(0x22262e), x, 2, hub.radius + 13.22));
});
land.add(cylinder(4, 4, 5, flat(0xdadde4), -150, 20, -70, 12), cylinder(4.3, 4.3, 0.6, flat(0x3d7dd9), -150, 22.9, -70, 12));
for (const [x, z] of [[-3, -3], [3, -3], [-3, 3], [3, 3]]) land.add(box(0.4, 17.5, 0.4, flat(0x5b6474), -150 + x, 8.75, -70 + z));

// Woods and hills further out.
for (let index = 0; index < 90; index += 1) {
  const angle = index * 2.399;
  const reach = 330 + ((index * 53) % 260);
  const x = Math.cos(angle) * reach, z = Math.sin(angle) * reach - 40;
  if (COMPANIES.some((company) => Math.hypot(x - company.at[0], z - company.at[1]) < company.radius + 12)) continue;
  land.add(tree(x, z, 1.4 + (index % 4) * 0.4, index % 2 === 0));
}
for (let index = 0; index < 7; index += 1) {
  const angle = (index / 7) * Math.PI * 2 + 0.4;
  const hill = new THREE.Mesh(new THREE.IcosahedronGeometry(70 + (index % 3) * 24, 0), flat(index % 2 ? 0x548f4f : 0x4a8548));
  hill.scale.y = 0.26;
  hill.position.set(Math.cos(angle) * 720, -6, Math.sin(angle) * 720);
  land.add(hill);
}

// ---------------------------------------------------------------- looking around
let flight = null;
const view = (x, z, reach) => ({
  target: new THREE.Vector3(x, 4, z),
  position: new THREE.Vector3(x + reach * 0.12, reach * 0.62, z + reach * 0.86),
});
const VIEWS = {
  "Whole campus": view(0, -50, 470),
  ...Object.fromEntries(COMPANIES.map((company) => [company.name, view(company.at[0], company.at[1], company.radius * 1.75)])),
};
const go = document.getElementById("go");
go.innerHTML = Object.keys(VIEWS).filter((name) => VIEWS[name]).map((name) => `<button type="button" data-view="${name}">${name}</button>`).join("");
go.addEventListener("click", (event) => {
  const button = event.target.closest("[data-view]");
  if (button) flight = VIEWS[button.dataset.view];
});
controls.addEventListener("start", () => (flight = null));
const first = VIEWS["Whole campus"];
controls.target.copy(first.target);
camera.position.copy(first.position);
// `?view=FNB` opens on one district, for taking pictures.
const asked = new URLSearchParams(location.search).get("view");
if (asked && VIEWS[asked]) {
  controls.target.copy(VIEWS[asked].target);
  camera.position.copy(VIEWS[asked].position);
}
// `?at=x,z,reach` looks at any spot, from any distance.
const spot = (new URLSearchParams(location.search).get("at") || "").split(",").map(Number);
if (spot.length === 3 && spot.every(Number.isFinite)) {
  const here = view(...spot);
  controls.target.copy(here.target);
  camera.position.copy(here.position);
}

const raycaster = new THREE.Raycaster();
let pressed = null;
canvas.addEventListener("pointerdown", (event) => (pressed = [event.clientX, event.clientY]));
canvas.addEventListener("pointerup", (event) => {
  if (!pressed || Math.hypot(event.clientX - pressed[0], event.clientY - pressed[1]) > 6) return;
  raycaster.setFromCamera(new THREE.Vector2((event.clientX / innerWidth) * 2 - 1, -(event.clientY / innerHeight) * 2 + 1), camera);
  const hit = raycaster.intersectObjects(pickable, false)[0];
  if (hit) show(hit.object.userData.info);
});
function show(person) {
  const jobs = floorJobs(person.floors);
  const single = person.floors === 1;
  document.getElementById("info-body").innerHTML = `
    <h2>${person.name}</h2>
    <p class="sub">${person.company} · ${person.agents} agents · ${person.floors} ${single ? "floor" : "floors"}</p>
    <ol>${jobs.map((job, index) => `<li><b>${index + 1}</b>${job}</li>`).join("")}</ol>
    ${single ? `<p>Look: ${TEMPLATES[person.template]}, with the ${DECOR[person.decor].toLowerCase()} decoration. Chosen in the lobby.</p>` : ""}
    <p>Vehicle: a ${person.vehicle[1]} ${person.vehicle[0] === "golf" ? "golf cart" : "car"}.</p>
    <p>The training room, the Burrow, the factory and reception are shared, in the district's hall by the gate.</p>`;
  document.getElementById("info").hidden = false;
}
document.getElementById("close").addEventListener("click", () => (document.getElementById("info").hidden = true));

const timer = new THREE.Clock();
let time = 0;
function animate() {
  const dt = Math.min(timer.getDelta(), 0.1);
  if (!reducedMotion) time += dt;
  for (const rotor of spinning) rotor.rotation.z = time * 1.4;
  for (const { car, top, phase } of riding) car.position.y = 1.3 + (Math.sin(time * 0.3 + phase) * 0.5 + 0.5) * (top - 1) * STOREY;
  const around = time * 0.09;
  tram.position.set(Math.cos(around) * TRAM, 0, Math.sin(around) * TRAM);
  tram.rotation.y = -around;
  if (flight) {
    const ease = 1 - Math.exp(-dt * 4);
    controls.target.lerp(flight.target, ease);
    camera.position.lerp(flight.position, ease);
    if (camera.position.distanceTo(flight.position) < 0.3) flight = null;
  }
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(animate);
}
void made;
animate();
