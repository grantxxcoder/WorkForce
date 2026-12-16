// The campus outside the floor you are looking at: every company's building, storey on
// storey, with a lift and a staircase up its side, and the road and walkways between them.
// The floor being looked at is drawn by office.js; this draws everything around it.
import * as THREE from "three";
import { MONO, box, canvasPanel, cylinder, flat, glow, makeLabel } from "./kit.js";

export const STOREY = 7; // floor to floor
const PLATE = 0.35; // the slab between two storeys
const BAY = 8; // one stretch of wall with two windows
const GROUND = -0.3; // where the grass is, and the underside of the first storey
const SPACING = 96; // from one building's middle to the next
const WALLS = [0x8d97ab, 0xb7a48c, 0x7f9c96, 0xa7919f, 0x9aa37f, 0x8f8fb0, 0xb0907f];
const ROAD = { width: 9, pavement: 2.6, setback: 16 };
const CORE = { shaft: 3.4, gap: 0.5, run: 6, stair: 1.4 };

/** Where each company's building stands: the host's in the middle, the rest to either side. */
export function slotOf(index) {
  if (index === 0) return 0;
  const step = Math.ceil(index / 2);
  return (index % 2 ? 1 : -1) * step * SPACING;
}

const wallOf = (name) =>
  WALLS[[...name].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 9973, 7) % WALLS.length];

const textures = new Map();
/** One bay of wall with two windows, and the same bay with only the windows, for their light. */
function bay(colour) {
  if (textures.has(colour)) return textures.get(colour);
  const draw = (paint) => {
    const canvas = document.createElement("canvas");
    canvas.width = 256;
    canvas.height = 208;
    paint(canvas.getContext("2d"));
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.wrapS = THREE.RepeatWrapping;
    return texture;
  };
  const panes = (ctx, fill) => {
    ctx.fillStyle = fill;
    for (const x of [34, 146]) ctx.fillRect(x, 48, 76, 104);
  };
  const made = {
    wall: draw((ctx) => {
      ctx.fillStyle = `#${colour.toString(16).padStart(6, "0")}`;
      ctx.fillRect(0, 0, 256, 208);
      ctx.fillStyle = "rgba(0,0,0,0.12)";
      ctx.fillRect(0, 0, 256, 10);
      ctx.fillRect(0, 0, 3, 208);
      panes(ctx, "#2b3a55");
      ctx.strokeStyle = "rgba(255,255,255,0.55)";
      ctx.lineWidth = 4;
      for (const x of [34, 146]) ctx.strokeRect(x, 48, 76, 104);
    }),
    light: draw((ctx) => {
      ctx.fillStyle = "#000000";
      ctx.fillRect(0, 0, 256, 208);
      panes(ctx, "#ffd98a");
    }),
  };
  textures.set(colour, made);
  return made;
}

function side(colour, length) {
  const { wall, light } = bay(colour);
  const repeat = Math.max(1, Math.round(length / BAY));
  const cut = (texture) => {
    const copy = texture.clone();
    copy.repeat.set(repeat, 1);
    copy.needsUpdate = true;
    return copy;
  };
  return new THREE.MeshStandardMaterial({
    map: cut(wall), emissive: 0xffffff, emissiveMap: cut(light), emissiveIntensity: 0, roughness: 0.9,
  });
}

/** A closed storey: walls with windows that light up when someone on it is working. */
function closedStorey(size, colour) {
  const long = side(colour, size.d), wide = side(colour, size.w), top = flat(0x8b909c);
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(size.w, STOREY - PLATE, size.d),
    [long, long, top, top, wide, wide],
  );
  mesh.userData.windows = [long, wide];
  const made = new THREE.Group();
  mesh.position.y = (STOREY - PLATE) / 2;
  made.add(mesh, box(size.w + 0.8, PLATE, size.d + 0.8, flat(0x9a9fa9), 0, STOREY - PLATE / 2, 0));
  made.userData.body = mesh;
  return made;
}

/** A storey above the one being looked at: only its edges, so it hides nothing. */
function glassStorey(size) {
  const made = new THREE.Group();
  const edges = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(size.w, STOREY - PLATE, size.d)),
    new THREE.LineBasicMaterial({ color: 0xcfe9ff, transparent: true, opacity: 0.5 }),
  );
  edges.position.y = (STOREY - PLATE) / 2;
  made.add(edges);
  return made;
}

/** The lift shaft and the staircase beside it, the full height of a building. */
function core(storeys, pickable, company) {
  const made = new THREE.Group();
  const height = storeys * STOREY;
  const steel = flat(0x5b6474), tread = flat(0xc9ced8);
  const half = CORE.shaft / 2;
  for (const [x, z] of [[-half, -half], [half, -half], [-half, half], [half, half]]) {
    made.add(box(0.28, height + 1.4, 0.28, steel, x, height / 2 + 0.7 + GROUND, z));
  }
  const glass = new THREE.Mesh(
    new THREE.BoxGeometry(CORE.shaft, height + 1.2, CORE.shaft),
    new THREE.MeshStandardMaterial({ color: 0xbfe3ff, transparent: true, opacity: 0.2, depthWrite: false, roughness: 0.2 }),
  );
  glass.position.y = height / 2 + 0.6 + GROUND;
  glass.userData.tower = company;
  pickable.push(glass);
  made.add(glass, box(CORE.shaft + 0.6, 0.4, CORE.shaft + 0.6, steel, 0, height + 1.4 + GROUND, 0));
  const car = new THREE.Group();
  car.add(box(2.7, 2.9, 2.7, glow(0xffc857, 0.55), 0, 1.45, 0), box(2.9, 0.2, 2.9, steel, 0, 3, 0));
  car.userData.tower = company;
  made.add(car);
  made.userData.car = car;

  // The staircase: two flights to a storey, turning back on themselves at a landing.
  const rise = STOREY / 2;
  const length = Math.hypot(CORE.run, rise);
  const tilt = Math.atan2(rise, CORE.run);
  const near = half + 0.9, far = near + CORE.run;
  for (let storey = 0; storey < storeys; storey += 1) {
    const base = storey * STOREY + GROUND + PLATE;
    const up = box(CORE.stair, 0.25, length, tread, -CORE.stair / 2 - 0.1, base + rise / 2, (near + far) / 2);
    up.rotation.x = -tilt;
    const back = box(CORE.stair, 0.25, length, tread, CORE.stair / 2 + 0.1, base + rise * 1.5, (near + far) / 2);
    back.rotation.x = tilt;
    made.add(up, back);
    made.add(box(CORE.stair * 2 + 0.4, 0.25, 1.5, steel, 0, base + rise, far + 0.75));
    made.add(box(CORE.stair * 2 + 0.4, 0.25, 1.5, steel, 0, base + STOREY, near - 0.45));
    // Handrails, so it reads as a staircase from far off.
    for (const [x, turn, y] of [[-CORE.stair - 0.15, -tilt, rise / 2], [CORE.stair + 0.15, tilt, rise * 1.5]]) {
      const rail = box(0.08, 0.08, length, steel, x, base + y + 1, (near + far) / 2);
      rail.rotation.x = turn;
      made.add(rail);
    }
  }
  for (const z of [near - 1.1, far + 1.4]) {
    for (const x of [-CORE.stair - 0.3, CORE.stair + 0.3]) {
      made.add(box(0.18, height, 0.18, steel, x, height / 2 + GROUND, z));
    }
  }
  return made;
}

function sign(text, sub) {
  const made = new THREE.Group();
  const panel = canvasPanel(9, 2.6, 80);
  const { ctx, canvas } = panel;
  ctx.fillStyle = "#141a26";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "#7cc4ff";
  ctx.lineWidth = 8;
  ctx.strokeRect(4, 4, canvas.width - 8, canvas.height - 8);
  ctx.textAlign = "center";
  ctx.fillStyle = "#ffffff";
  let size = 84;
  do {
    ctx.font = `700 ${size}px system-ui, sans-serif`;
    size -= 6;
  } while (ctx.measureText(text).width > canvas.width - 60 && size > 30);
  ctx.fillText(text, canvas.width / 2, 100);
  ctx.fillStyle = "#9fb4d4";
  ctx.font = `600 40px ${MONO}`;
  ctx.fillText(sub, canvas.width / 2, 164);
  panel.texture.needsUpdate = true;
  panel.mesh.material.side = THREE.DoubleSide;
  panel.mesh.position.y = 3.1;
  const post = flat(0x3a4050);
  made.add(panel.mesh, box(0.3, 3, 0.3, post, -3.6, 1.2, 0), box(0.3, 3, 0.3, post, 3.6, 1.2, 0));
  return made;
}

function lamp(x, z) {
  const made = new THREE.Group();
  made.add(cylinder(0.12, 0.16, 5, flat(0x3a4050), 0, 2.5 + GROUND, 0, 6));
  const bulb = box(0.9, 0.25, 0.5, glow(0xfff1c4, 0.2), 0, 5 + GROUND, 0.2);
  made.add(bulb);
  made.position.set(x, 0, z);
  made.userData.bulb = bulb;
  return made;
}

function shrub(x, z, size) {
  const made = new THREE.Group();
  made.add(cylinder(0.18, 0.24, 1.2 * size, flat(0x6e5a3c), 0, 0.6 * size + GROUND, 0, 6));
  const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(1.1 * size, 0), flat(0x4f8a4c));
  crown.position.y = 1.9 * size + GROUND;
  made.add(crown);
  made.position.set(x, 0, z);
  return made;
}

/**
 * `buildings` is [{company, x, size: {w, d}, centre: {z}, floors: [{owner}]}], where `x`
 * is the middle of the building and the first floor in the list is the ground floor.
 * `open` is {company, level}: the floor being looked at, which is left for office.js.
 */
export function build({ buildings, open, pickable }) {
  const site = new THREE.Group();
  const storeys = new Map(); // owner -> {company, level, body, at}
  const cars = [];
  const lamps = [];
  const front = Math.max(...buildings.map((building) => building.centre.z + building.size.d / 2));
  const roadZ = front + ROAD.setback;
  const left = Math.min(...buildings.map((building) => building.x - building.size.w / 2)) - 46;
  const right = Math.max(...buildings.map((building) => building.x + building.size.w / 2)) + 46;

  for (const building of buildings) {
    const { company, size, floors } = building;
    const colour = wallOf(company);
    const group = new THREE.Group();
    group.position.set(building.x, 0, building.centre.z);
    const isOpen = company === open.company;
    floors.forEach((floor, index) => {
      const level = index + 1;
      const base = index * STOREY + GROUND;
      const entry = { company, level, body: null, at: new THREE.Vector3(building.x, base, building.centre.z) };
      storeys.set(floor.owner, entry);
      if (isOpen && level === open.level) return;
      const made = isOpen && level > open.level ? glassStorey(size) : closedStorey(size, colour);
      made.position.y = base;
      group.add(made);
      if (made.userData.body) {
        entry.body = made.userData.body;
        entry.body.userData.floorOwner = floor.owner;
        entry.body.userData.tower = company;
        pickable.push(entry.body);
      }
    });
    // A closed building has a roof; an open one is open to the sky above the glass.
    const top = floors.length * STOREY + GROUND;
    if (!isOpen) group.add(box(size.w - 3, 1.1, size.d - 3, flat(0x4a5060), 0, top + 0.55, 0));
    const title = makeLabel([
      { text: company, font: "700 54px system-ui, sans-serif", color: "#ffffff" },
      { text: `${floors.length} ${floors.length === 1 ? "floor" : "floors"}`, font: `600 30px ${MONO}`, color: "#9fd0ff" },
    ], { scale: 5.5 });
    title.position.set(0, top + (isOpen ? 5 : 6.5), isOpen ? -size.d / 2 : 0);
    title.userData.tower = company;
    group.add(title);

    // The lift and stairs stand against the building's left wall, towards the back.
    const tower = core(floors.length, pickable, company);
    tower.position.set(-size.w / 2 - CORE.gap - CORE.shaft / 2 - 0.4, 0, -size.d / 2 + 9);
    for (let index = 0; index < floors.length; index += 1) {
      tower.add(box(CORE.gap + 1.4, 0.25, 2.4, flat(0x5b6474), CORE.shaft / 2 + 0.5, index * STOREY + GROUND + PLATE - 0.1, 0));
    }
    group.add(tower);
    cars.push({ car: tower.userData.car, top: floors.length, stop: isOpen ? open.level : 0, phase: building.x * 0.37 });

    // A walkway from the road to the door, a paved square in front, and the name on a sign.
    const doorZ = size.d / 2;
    const reach = roadZ - ROAD.width / 2 - ROAD.pavement - (building.centre.z + doorZ);
    group.add(box(6, 0.12, reach, flat(0xd9d4c7), 0, GROUND + 0.06, doorZ + reach / 2));
    group.add(box(Math.min(size.w - 6, 30), 0.1, 7, flat(0xcfc9ba), 0, GROUND + 0.05, doorZ + 4.2));
    const board = sign(company, `${floors.length} ${floors.length === 1 ? "floor" : "floors"}`);
    board.position.set(7.5, GROUND, doorZ + reach - 2.2);
    group.add(board);
    for (const x of [-11, 11]) {
      group.add(shrub(x, doorZ + 5, 1.2), shrub(x * 1.25, doorZ + reach - 4, 0.9));
    }
    site.add(group);
  }

  // The road every building opens onto, with a pavement either side and lamps along it.
  const tarmac = flat(0x3b3f48), paving = flat(0xbdb8aa);
  const length = right - left;
  const middle = (left + right) / 2;
  site.add(box(length, 0.1, ROAD.width, tarmac, middle, GROUND + 0.05, roadZ));
  for (const edge of [-1, 1]) {
    const z = roadZ + edge * (ROAD.width / 2 + ROAD.pavement / 2);
    site.add(box(length, 0.16, ROAD.pavement, paving, middle, GROUND + 0.08, z));
  }
  for (let x = left + 4; x < right - 4; x += 7) {
    site.add(box(3, 0.02, 0.28, flat(0xf3f0e4), x, GROUND + 0.12, roadZ));
  }
  for (let x = left + 10; x < right; x += 24) {
    const made = lamp(x, roadZ + ROAD.width / 2 + ROAD.pavement + 0.4);
    made.rotation.y = Math.PI;
    lamps.push(made.userData.bulb);
    site.add(made, shrub(x + 12, roadZ + ROAD.width / 2 + ROAD.pavement + 5, 1.5));
  }
  // Paths between neighbours, behind the pavement, so nobody has to walk in the road.
  const ordered = [...buildings].sort((a, b) => a.x - b.x);
  for (let index = 1; index < ordered.length; index += 1) {
    const from = ordered[index - 1], to = ordered[index];
    const start = from.x + from.size.w / 2 + 1, end = to.x - to.size.w / 2 - 1;
    const z = Math.min(from.centre.z, to.centre.z);
    site.add(box(end - start, 0.1, 3, paving, (start + end) / 2, GROUND + 0.05, z));
    site.add(shrub((start + end) / 2, z - 5, 1.6), shrub((start + end) / 2 - 7, z + 6, 1.2));
  }

  const highlight = new THREE.Mesh(
    new THREE.BoxGeometry(1, 1, 1),
    new THREE.MeshBasicMaterial({ color: 0x7cc4ff, transparent: true, opacity: 0.28, depthWrite: false }),
  );
  const outline = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)),
    new THREE.LineBasicMaterial({ color: 0xbfe3ff }),
  );
  highlight.add(outline);
  highlight.visible = false;
  highlight.renderOrder = 5;
  site.add(highlight);

  site.userData = {
    storeys,
    roadZ,
    span: { left, right },
    /** Light the windows of every floor that has someone working. */
    set(busy) {
      for (const [owner, storey] of storeys) {
        for (const material of storey.body?.userData.windows || []) {
          material.emissiveIntensity = busy.has(owner) ? 0.95 : 0.06;
        }
      }
    },
    /** Pick out one floor of one building, or none. */
    highlight(owner) {
      const storey = storeys.get(owner);
      highlight.visible = Boolean(storey);
      if (!storey) return;
      const building = buildings.find((candidate) => candidate.company === storey.company);
      highlight.scale.set(building.size.w + 1.2, STOREY - PLATE + 0.3, building.size.d + 1.2);
      highlight.position.set(storey.at.x, storey.at.y + (STOREY - PLATE) / 2, storey.at.z);
    },
    tick(time, night, still) {
      for (const entry of cars) {
        // The open building's lift waits at the floor you are on; the others come and go.
        const ride = still ? 0 : (Math.sin(time * 0.22 + entry.phase) * 0.5 + 0.5) * (entry.top - 1);
        const storey = entry.stop ? entry.stop - 1 : ride;
        entry.car.position.y = storey * STOREY + GROUND + PLATE;
      }
      for (const bulb of lamps) bulb.material.emissiveIntensity = night ? 1.6 : 0.15;
    },
  };
  return site;
}
