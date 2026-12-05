// Furniture and decorations. Every builder returns a THREE.Group standing on the floor at
// its own origin with its front towards +z. Builders for things an idle agent can use also
// set `group.userData.spots`: where to stand or sit, in the prop's own coordinates.
// A spot's `face` is the angle the agent turns to (0 looks towards -z).
import * as THREE from "three";
import { blob, box, canvasPanel, cylinder, flat, glow, MONO, css, wrapLines } from "./kit.js";

const DARK = 0x1c1f2a;
const STEEL = 0x8b93a5;
const BOOK_COLOURS = [0xe76f51, 0x2a9d8f, 0xe9c46a, 0x457b9d, 0x9d4edd, 0xf4a261, 0x80b918];

function group(...parts) {
  const made = new THREE.Group();
  made.add(...parts);
  return made;
}

// ------------------------------------------------------------------ furniture
export function sofa(theme) {
  const fabric = flat(theme.rug);
  const made = group(
    box(2.6, 0.4, 0.95, fabric, 0, 0.3, 0),
    box(2.6, 0.75, 0.25, fabric, 0, 0.7, -0.4),
    box(0.25, 0.6, 0.95, fabric, -1.3, 0.5, 0),
    box(0.25, 0.6, 0.95, fabric, 1.3, 0.5, 0),
    box(0.9, 0.12, 0.6, flat(theme.accent), -0.6, 0.56, 0.05),
    box(0.9, 0.12, 0.6, flat(theme.accent), 0.6, 0.56, 0.05),
  );
  made.userData.spots = [
    { x: -0.6, z: 0.1, face: Math.PI, pose: "sit" },
    { x: 0.6, z: 0.1, face: Math.PI, pose: "sit" },
  ];
  return made;
}

export function coffeeTable(theme) {
  return group(
    box(1.2, 0.08, 0.7, flat(theme.desk), 0, 0.42, 0),
    box(0.08, 0.42, 0.08, flat(DARK), -0.5, 0.21, -0.25),
    box(0.08, 0.42, 0.08, flat(DARK), 0.5, 0.21, -0.25),
    box(0.08, 0.42, 0.08, flat(DARK), -0.5, 0.21, 0.25),
    box(0.08, 0.42, 0.08, flat(DARK), 0.5, 0.21, 0.25),
    box(0.3, 0.04, 0.4, flat(theme.accent), 0.2, 0.48, 0),
  );
}

export function bookshelf(theme) {
  const wood = flat(theme.desk);
  const made = group(box(1.9, 2.5, 0.08, wood, 0, 1.25, -0.2));
  for (const x of [-0.95, 0.95]) made.add(box(0.08, 2.5, 0.45, wood, x, 1.25, 0));
  for (let shelf = 0; shelf < 5; shelf += 1) {
    const y = 0.06 + shelf * 0.6;
    made.add(box(1.9, 0.07, 0.45, wood, 0, y, 0));
    if (shelf === 4) break;
    let x = -0.82;
    for (let book = 0; x < 0.75; book += 1) {
      const thick = 0.1 + ((shelf * 7 + book * 3) % 4) * 0.035;
      const tall = 0.36 + ((shelf * 5 + book * 2) % 3) * 0.06;
      const colour = (shelf + book) % 4 === 0 ? theme.accent : BOOK_COLOURS[(shelf * 3 + book) % 7];
      made.add(box(thick, tall, 0.3, flat(colour), x + thick / 2, y + 0.035 + tall / 2, 0));
      x += thick + 0.015;
    }
  }
  return made;
}

export function filingCabinets(theme) {
  const made = new THREE.Group();
  for (let index = 0; index < 3; index += 1) {
    const x = (index - 1) * 0.68;
    made.add(box(0.64, 1.35, 0.6, flat(theme.desk), x, 0.675, 0));
    for (let drawer = 0; drawer < 3; drawer += 1) {
      made.add(box(0.56, 0.38, 0.03, flat(theme.wall), x, 0.26 + drawer * 0.43, 0.3));
      made.add(box(0.2, 0.04, 0.04, glow(theme.accent, 0.5), x, 0.33 + drawer * 0.43, 0.33));
    }
  }
  made.add(box(0.5, 0.3, 0.4, flat(0xc9b28a), -0.68, 1.5, 0)); // a cardboard box on top
  return made;
}

export function standingLamp(theme) {
  return group(
    cylinder(0.22, 0.26, 0.06, flat(DARK), 0, 0.03, 0),
    cylinder(0.03, 0.03, 1.9, flat(STEEL), 0, 1.0, 0, 6),
    cylinder(0.2, 0.36, 0.42, glow(theme.accent, 1.1), 0, 2.05, 0, 8),
  );
}

export function coatRack(theme) {
  const made = group(
    cylinder(0.26, 0.3, 0.06, flat(DARK), 0, 0.03, 0),
    cylinder(0.04, 0.04, 1.9, flat(theme.desk), 0, 1.0, 0, 6),
  );
  for (let peg = 0; peg < 4; peg += 1) {
    const arm = box(0.34, 0.04, 0.04, flat(theme.desk), 0.16, 1.8, 0);
    const pivot = group(arm);
    pivot.rotation.y = (peg * Math.PI) / 2;
    made.add(pivot);
  }
  made.add(box(0.36, 0.7, 0.16, flat(theme.accent), 0.3, 1.42, 0)); // a jacket
  return made;
}

export function coffeeCounter(theme) {
  const made = group(
    box(2.6, 0.95, 0.7, flat(theme.desk), 0, 0.475, 0),
    box(2.7, 0.07, 0.8, flat(0xe9e4da), 0, 0.985, 0),
    box(0.55, 0.62, 0.45, flat(DARK), -0.6, 1.33, -0.05), // the machine
    box(0.4, 0.1, 0.06, glow(theme.accent, 1.2), -0.6, 1.5, 0.19),
    box(0.3, 0.05, 0.3, flat(STEEL), -0.6, 1.06, 0.12),
    cylinder(0.09, 0.07, 0.16, flat(0xffffff), -0.6, 1.16, 0.12),
  );
  for (let cup = 0; cup < 3; cup += 1) {
    made.add(cylinder(0.08, 0.06, 0.14, flat(cup === 1 ? theme.accent : 0xffffff), 0.3 + cup * 0.26, 1.09, 0));
  }
  made.userData.spots = [
    { x: -0.6, z: 1.05, face: 0, pose: "stand" },
    { x: 0.6, z: 1.05, face: 0, pose: "stand" },
  ];
  return made;
}

// ------------------------------------------------------------------ fun
export function arcade(theme) {
  const made = group(
    box(0.95, 1.9, 0.85, flat(theme.desk), 0, 0.95, 0),
    box(0.99, 0.32, 0.9, glow(theme.accent, 1.0), 0, 2.02, 0), // marquee
    box(0.95, 0.12, 0.5, flat(DARK), 0, 1.05, 0.55), // control panel
    cylinder(0.03, 0.03, 0.16, flat(STEEL), -0.2, 1.19, 0.55, 6),
    blob(0.06, glow(0xff3b3b, 0.8), -0.2, 1.29, 0.55),
    cylinder(0.05, 0.05, 0.04, glow(theme.accent, 0.9), 0.12, 1.13, 0.55),
    cylinder(0.05, 0.05, 0.04, glow(0xffd166, 0.9), 0.28, 1.13, 0.5),
  );
  const screen = box(0.75, 0.6, 0.04, glow(theme.screen, 1.0), 0, 1.5, 0.42);
  screen.rotation.x = -0.18;
  made.add(screen);
  made.userData.spots = [
    { x: 0, z: 1.25, face: 0, pose: "stand" },
    { x: 0.95, z: 1.45, face: 0.35, pose: "stand" },
  ];
  return made;
}

export function pingPong(theme) {
  const made = group(
    box(2.7, 0.08, 1.5, flat(theme.accent), 0, 0.78, 0),
    box(2.7, 0.085, 0.04, flat(0xffffff), 0, 0.78, 0),
    box(0.03, 0.16, 1.56, flat(0xffffff), 0, 0.9, 0), // the net
    box(0.2, 0.03, 0.14, flat(0xd62828), -0.9, 0.84, 0.3),
    box(0.2, 0.03, 0.14, flat(0x1d3557), 0.8, 0.84, -0.3),
    blob(0.04, flat(0xffffff), 0.3, 0.86, 0.2),
  );
  for (const [x, z] of [[-1.15, -0.6], [1.15, -0.6], [-1.15, 0.6], [1.15, 0.6]]) {
    made.add(box(0.08, 0.76, 0.08, flat(DARK), x, 0.38, z));
  }
  made.userData.spots = [
    { x: -1.95, z: 0, face: -Math.PI / 2, pose: "stand" },
    { x: 1.95, z: 0, face: Math.PI / 2, pose: "stand" },
  ];
  return made;
}

export function vendingMachine(theme) {
  const made = group(
    box(1.15, 2.15, 0.8, flat(theme.desk), 0, 1.075, 0),
    box(0.72, 1.5, 0.04, glow(theme.screen, 0.55), -0.16, 1.25, 0.4),
    box(0.22, 0.5, 0.04, flat(DARK), 0.4, 1.5, 0.4),
    box(0.14, 0.08, 0.05, glow(theme.accent, 1.2), 0.4, 1.62, 0.42),
    box(0.8, 0.22, 0.05, flat(DARK), -0.12, 0.3, 0.4),
  );
  for (let row = 0; row < 4; row += 1) {
    for (let column = 0; column < 4; column += 1) {
      const colour = BOOK_COLOURS[(row * 2 + column) % 7];
      made.add(box(0.12, 0.2, 0.05, flat(colour), -0.41 + column * 0.17, 0.72 + row * 0.34, 0.43));
    }
  }
  made.userData.spots = [
    { x: -0.1, z: 1.2, face: 0, pose: "stand" },
    { x: 0.9, z: 1.4, face: 0.35, pose: "stand" },
  ];
  return made;
}

export function beanBags(theme) {
  const made = new THREE.Group();
  const places = [[-0.8, 0.2, theme.accent], [0.8, 0.1, theme.rug], [0, -0.9, theme.body]];
  for (const [x, z, colour] of places) {
    const bag = blob(0.62, flat(colour), x, 0.36, z);
    bag.scale.y = 0.62;
    made.add(bag);
  }
  made.userData.spots = [
    { x: -0.8, z: 0.3, face: Math.PI, pose: "sit" },
    { x: 0.8, z: 0.2, face: Math.PI, pose: "sit" },
  ];
  return made;
}

// ------------------------------------------------------------------ on and around desks
/** A desk lamp. `lamp.userData.setLit(true)` switches it on. */
// ------------------------------------------------------------------ the training room
/** A round weight plate standing on its edge, facing along x. */
function plate(radius, colour, x, y, z) {
  const made = cylinder(radius, radius, 0.07, flat(colour), x, y, z, 14);
  made.rotation.z = Math.PI / 2;
  return made;
}

export function weightBench(theme) {
  const bar = cylinder(0.035, 0.035, 2.5, flat(STEEL), 0, 1.22, -0.55, 8);
  bar.rotation.z = Math.PI / 2;
  const made = group(
    box(0.5, 0.12, 1.7, flat(theme.accent), 0, 0.5, 0.25), // the pad
    box(0.4, 0.44, 0.1, flat(DARK), 0, 0.22, -0.4),
    box(0.4, 0.44, 0.1, flat(DARK), 0, 0.22, 0.95),
    box(0.08, 1.3, 0.08, flat(STEEL), -0.62, 0.65, -0.55), // uprights
    box(0.08, 1.3, 0.08, flat(STEEL), 0.62, 0.65, -0.55),
    bar,
  );
  for (const side of [-1, 1]) {
    made.add(plate(0.3, 0x1c1f2a, side * 0.98, 1.22, -0.55), plate(0.24, theme.accent, side * 1.07, 1.22, -0.55));
  }
  made.userData.spots = [
    { x: 0, z: -1.2, face: Math.PI, pose: "stand" }, // spotting, behind the bar
    { x: 1.6, z: 0.3, face: Math.PI / 2, pose: "stand" },
  ];
  return made;
}

export function dumbbellRack(theme) {
  const made = group(
    box(2.4, 0.08, 0.5, flat(STEEL), 0, 0.45, 0),
    box(2.4, 0.08, 0.5, flat(STEEL), 0, 0.95, 0),
  );
  for (const x of [-1.15, 1.15]) made.add(box(0.08, 1.05, 0.5, flat(DARK), x, 0.52, 0));
  for (let row = 0; row < 2; row += 1) {
    for (let index = 0; index < 5; index += 1) {
      const x = -0.92 + index * 0.46;
      const y = 0.6 + row * 0.5;
      const size = 0.09 + index * 0.012;
      const colour = (index + row) % 2 ? theme.accent : 0x1c1f2a;
      made.add(
        box(0.3, 0.05, 0.05, flat(STEEL), x, y, 0),
        box(0.08, size * 2, size * 2, flat(colour), x - 0.13, y, 0),
        box(0.08, size * 2, size * 2, flat(colour), x + 0.13, y, 0),
      );
    }
  }
  made.userData.spots = [{ x: 0, z: 1.0, face: 0, pose: "stand" }];
  return made;
}

export function punchBag(theme) {
  const made = group(
    cylinder(0.5, 0.6, 0.12, flat(DARK), 0, 0.06, 0, 10),
    box(0.1, 2.9, 0.1, flat(STEEL), 0, 1.45, -0.5),
    box(0.1, 0.1, 0.6, flat(STEEL), 0, 2.85, -0.22),
    box(0.03, 0.4, 0.03, flat(STEEL), 0, 2.62, 0),
    cylinder(0.3, 0.27, 1.35, flat(theme.accent), 0, 1.75, 0, 10),
    cylinder(0.31, 0.31, 0.12, flat(0xffffff), 0, 2.0, 0, 10),
  );
  made.userData.spots = [{ x: 0, z: 1.05, face: 0, pose: "stand" }];
  return made;
}

export function treadmill(theme) {
  const deck = box(0.8, 0.14, 1.9, flat(DARK), 0, 0.2, 0);
  const belt = box(0.62, 0.02, 1.6, flat(0x3a3f4b), 0, 0.28, 0.05);
  const screen = box(0.6, 0.36, 0.06, glow(theme.screen, 0.9), 0, 1.45, -0.88);
  screen.rotation.x = 0.3;
  const made = group(deck, belt, screen);
  for (const x of [-0.36, 0.36]) {
    made.add(box(0.06, 1.3, 0.06, flat(STEEL), x, 0.85, -0.85), box(0.06, 0.06, 0.7, flat(STEEL), x, 1.2, -0.52));
  }
  made.add(box(0.8, 0.05, 0.03, glow(theme.accent, 0.8), 0, 0.2, 0.96));
  made.userData.spots = [{ x: 0, z: 0.1, face: 0, pose: "stand" }];
  return made;
}

export function kettlebells(theme) {
  const made = group(box(2.2, 0.04, 1.3, flat(theme.rug), 0, 0.02, 0));
  [0.2, 0.26, 0.32].forEach((size, index) => {
    const x = -0.6 + index * 0.6;
    const handle = new THREE.Mesh(new THREE.TorusGeometry(size * 0.6, 0.035, 5, 10), flat(STEEL));
    handle.position.set(x, size * 1.75, 0);
    made.add(blob(size, flat(index === 1 ? theme.accent : DARK), x, size, 0), handle);
  });
  made.userData.spots = [
    { x: -0.5, z: 0.95, face: 0, pose: "stand" },
    { x: 0.6, z: -0.95, face: Math.PI, pose: "stand" },
  ];
  return made;
}

export function deskLamp(theme) {
  const shade = cylinder(0.07, 0.16, 0.16, flat(DARK), 0.12, 0.42, 0.06, 8);
  shade.rotation.z = -0.5;
  const bulb = blob(0.07, flat(0x33363f, { emissive: theme.accent, emissiveIntensity: 0 }), 0.15, 0.36, 0.06);
  const pool = cylinder(0.34, 0.34, 0.012, flat(theme.accent, {
    emissive: theme.accent, emissiveIntensity: 0.9, transparent: true, opacity: 0.3,
  }), 0.28, 0.008, 0.1, 16);
  pool.visible = false;
  const made = group(
    cylinder(0.11, 0.13, 0.03, flat(DARK), 0, 0.015, 0),
    cylinder(0.018, 0.018, 0.42, flat(STEEL), 0, 0.22, 0, 6),
    shade, bulb, pool,
  );
  made.userData.setLit = (lit) => {
    bulb.material.emissiveIntensity = lit ? 1.6 : 0;
    pool.visible = lit;
  };
  return made;
}

/** A second, angled monitor for a Team Lead. Returns the screen so it can light up too. */
export function secondMonitor(theme) {
  const screen = box(0.62, 0.38, 0.02, new THREE.MeshStandardMaterial({
    color: 0x050608, emissive: theme.screen, emissiveIntensity: 0,
  }), 0, 0.42, 0.04);
  const made = group(
    box(0.7, 0.46, 0.06, flat(0x15171f), 0, 0.42, 0),
    box(0.07, 0.2, 0.07, flat(0x15171f), 0, 0.1, 0),
    screen,
  );
  made.userData.screen = screen;
  return made;
}

const MAX_SHEETS = 8;

/** A stack of paper. `stack.userData.setCount(n)` shows n bundles. */
export function paperStack() {
  const made = new THREE.Group();
  const sheets = [];
  for (let index = 0; index < MAX_SHEETS; index += 1) {
    const sheet = box(0.34, 0.035, 0.44, flat(index % 3 === 2 ? 0xdfe6f5 : 0xf7f4ec), 0, 0.018 + index * 0.037, 0);
    sheet.rotation.y = ((index * 37) % 11 - 5) * 0.035;
    sheets.push(sheet);
    made.add(sheet);
  }
  made.userData.setCount = (count) =>
    sheets.forEach((sheet, index) => (sheet.visible = index < Math.min(count, MAX_SHEETS)));
  made.userData.setCount(0);
  return made;
}

/** Headphones sized for an agent's head, centred on the head's position. */
export function headphones(theme) {
  const band = new THREE.Mesh(new THREE.TorusGeometry(0.27, 0.035, 4, 10, Math.PI), flat(DARK));
  return group(
    band,
    box(0.09, 0.2, 0.17, glow(theme.accent, 0.7), -0.28, -0.04, 0),
    box(0.09, 0.2, 0.17, glow(theme.accent, 0.7), 0.28, -0.04, 0),
  );
}

// ------------------------------------------------------------------ walls and corridor
/** A neon sign: glowing text on a dark backing. */
export function neonSign(text, theme) {
  const width = Math.min(4.4, Math.max(2.4, text.length * 0.36 + 0.8));
  const panel = canvasPanel(width, 0.95);
  const { ctx, canvas } = panel;
  const colour = css(theme.accent);
  let size = 120;
  do {
    size -= 6;
    ctx.font = `800 ${size}px ${MONO}`;
  } while (ctx.measureText(text).width > canvas.width - 60 && size > 30);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const blur of [38, 18, 6]) {
    ctx.shadowColor = colour;
    ctx.shadowBlur = blur;
    ctx.fillStyle = colour;
    ctx.fillText(text, canvas.width / 2, canvas.height / 2);
  }
  ctx.shadowBlur = 0;
  ctx.fillStyle = "#ffffff";
  ctx.globalAlpha = 0.85;
  ctx.fillText(text, canvas.width / 2, canvas.height / 2);
  panel.texture.needsUpdate = true;
  panel.mesh.position.z = 0.05;
  return group(box(width + 0.2, 1.1, 0.06, flat(0x07080d)), panel.mesh);
}

/** A doorway: two posts, a lintel and a door standing open. */
export function doorway(theme, width = 1.8) {
  const frame = flat(theme.desk);
  const door = box(width - 0.1, 2.3, 0.07, flat(theme.wall), (width - 0.1) / 2, 1.15, 0);
  const hinge = group(door, blob(0.06, flat(STEEL), width - 0.3, 1.1, 0.07));
  hinge.position.x = -width / 2;
  hinge.rotation.y = 1.25; // swung into the room
  return group(
    box(0.14, 2.5, 0.2, frame, -width / 2, 1.25, 0),
    box(0.14, 2.5, 0.2, frame, width / 2, 1.25, 0),
    box(width + 0.14, 0.14, 0.2, frame, 0, 2.5, 0),
    hinge,
  );
}

// ------------------------------------------------------------------ the Captain's extras
/** A wall gauge of this month's spend against the cap. `meter.userData.set(spent, cap)`. */
export function spendMeter() {
  const height = 2.6;
  const fill = box(0.34, 1, 0.08, glow(0x3dff8f, 0.8), 0, 0, 0.06);
  const caption = canvasPanel(1.5, 0.62);
  caption.mesh.position.set(0, -0.55, 0.06);
  const made = group(
    box(0.6, height + 0.3, 0.08, flat(0x07080d), 0, height / 2, 0),
    box(0.42, height, 0.05, flat(0x1b1f2b), 0, height / 2, 0.04),
    fill,
    caption.mesh,
  );
  for (let tick = 1; tick < 4; tick += 1) {
    made.add(box(0.5, 0.02, 0.09, flat(0x555c6e), 0, (tick * height) / 4, 0.06));
  }
  made.userData.set = (spent, cap) => {
    const share = cap > 0 ? Math.min(1, spent / cap) : 0;
    fill.scale.y = Math.max(0.01, share * height);
    fill.position.y = (share * height) / 2;
    const colour = share < 0.6 ? 0x3dff8f : share < 0.85 ? 0xffb020 : 0xff5468;
    fill.material.color.setHex(colour);
    fill.material.emissive.setHex(colour);
    const { ctx, canvas } = caption;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.textAlign = "center";
    ctx.fillStyle = "#ffffff";
    ctx.font = `700 46px ${MONO}`;
    ctx.fillText(`$${spent.toFixed(2)}`, canvas.width / 2, 50);
    ctx.fillStyle = "#aab3c5";
    ctx.font = `600 30px ${MONO}`;
    ctx.fillText(`of $${cap.toFixed(0)} this month`, canvas.width / 2, 98);
    caption.texture.needsUpdate = true;
  };
  made.userData.set(0, 100);
  return made;
}

/** A whiteboard showing the owner's latest request. `board.userData.set(request)`. */
export function whiteboard() {
  const panel = canvasPanel(3.6, 2.0, 180);
  panel.mesh.position.z = 0.05;
  const made = group(
    box(3.8, 2.2, 0.08, flat(0xb9bec9)),
    panel.mesh,
    box(3.8, 0.08, 0.16, flat(0x8b93a5), 0, -1.12, 0.08),
    box(0.3, 0.05, 0.06, flat(0xd62828), -1.2, -1.07, 0.1),
    box(0.3, 0.05, 0.06, flat(0x1d3557), -0.8, -1.07, 0.1),
  );
  let shown = null;
  made.userData.set = (request) => {
    const key = request ? `${request.id}:${request.status}` : "none";
    if (key === shown) return;
    shown = key;
    const { ctx, canvas } = panel;
    ctx.fillStyle = "#f6f7f9";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillStyle = "#c1121f";
    ctx.font = `800 36px ${MONO}`;
    ctx.fillText(request ? `LATEST REQUEST #${request.id}` : "NO REQUESTS YET", 34, 30);
    if (request) {
      ctx.fillStyle = "#1d2433";
      ctx.font = "600 31px system-ui, sans-serif";
      wrapLines(ctx, request.text, canvas.width - 68, 6).forEach((line, index) =>
        ctx.fillText(line, 34, 92 + index * 40));
      ctx.fillStyle = "#1d3557";
      ctx.font = `700 30px ${MONO}`;
      ctx.fillText(`[${request.status.toUpperCase()}]`, 34, canvas.height - 56);
    }
    panel.texture.needsUpdate = true;
  };
  made.userData.set(null);
  return made;
}

/** A warning beacon. `beacon.userData.set(active)`; call `tick(time)` every frame. */
export function beacon() {
  const dome = cylinder(0.2, 0.24, 0.3, flat(0x3a1418, { emissive: 0xff2030, emissiveIntensity: 0 }), 0, 0.27, 0, 10);
  const beam = box(1.5, 0.05, 0.16, flat(0xff2030, {
    emissive: 0xff2030, emissiveIntensity: 2, transparent: true, opacity: 0.5,
  }), 0, 0.27, 0);
  beam.visible = false;
  const made = group(cylinder(0.28, 0.3, 0.12, flat(DARK), 0, 0.06, 0, 10), dome, beam);
  let active = false;
  made.userData.set = (on) => {
    active = on;
    beam.visible = on;
    if (!on) dome.material.emissiveIntensity = 0;
  };
  made.userData.tick = (time, still) => {
    if (!active) return;
    dome.material.emissiveIntensity = still ? 1.6 : 1.2 + Math.sin(time * 9) * 0.8;
    if (!still) beam.rotation.y = time * 4.5;
  };
  return made;
}

// ------------------------------------------------------------------ the office honey badger
/** A low, long honey badger: black below, a pale mantle from crown to tail. */
export function honeyBadger() {
  const black = flat(0x16171c);
  const pale = flat(0xd9d6cc);
  const body = group(
    box(1.15, 0.3, 0.46, black, 0, 0.36, 0),
    box(1.2, 0.14, 0.5, pale, 0, 0.56, 0), // the mantle
  );
  const head = group(
    box(0.36, 0.26, 0.36, black, 0, 0, 0),
    box(0.38, 0.1, 0.38, pale, -0.02, 0.16, 0),
    box(0.16, 0.14, 0.2, black, 0.24, -0.04, 0), // snout
    blob(0.035, flat(0xffffff), 0.14, 0.04, 0.17),
    blob(0.035, flat(0xffffff), 0.14, 0.04, -0.17),
  );
  head.position.set(0.72, 0.42, 0);
  const tail = box(0.3, 0.12, 0.14, pale, -0.7, 0.5, 0);
  const legs = [[0.4, 0.17], [0.4, -0.17], [-0.4, 0.17], [-0.4, -0.17]].map(([x, z]) => {
    const leg = group(box(0.16, 0.26, 0.14, black, 0, -0.1, 0), box(0.2, 0.05, 0.16, pale, 0.04, -0.24, 0));
    leg.position.set(x, 0.28, z);
    return leg;
  });
  const made = group(body, head, tail, ...legs);
  made.userData = { legs, head, tail };
  return made;
}

/** A framed poster for a wall. `draw(ctx, width, height)` paints it. */
export function poster(width, height, draw) {
  const panel = canvasPanel(width, height, 160);
  draw(panel.ctx, panel.canvas.width, panel.canvas.height);
  panel.texture.needsUpdate = true;
  panel.mesh.position.z = 0.04;
  return group(box(width + 0.14, height + 0.14, 0.06, flat(0x0b0c10), 0, 0, 0), panel.mesh);
}

export function drawNamePoster(colours, lines) {
  return (ctx, w, h) => {
    ctx.fillStyle = colours.background;
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = colours.accent;
    ctx.fillRect(w * 0.1, h * 0.14, w * 0.22, h * 0.03);
    ctx.fillStyle = colours.text;
    ctx.textBaseline = "top";
    ctx.font = `600 ${Math.round(h * 0.13)}px Fraunces, Georgia, serif`;
    lines.forEach((line, index) => ctx.fillText(line, w * 0.1, h * (0.24 + index * 0.16)));
    ctx.fillStyle = colours.accent;
    ctx.fillRect(w * 0.1, h * 0.86, w * 0.8, h * 0.012);
  };
}

/** An original, simple side-on honey badger with its name underneath. */
export function drawBadgerPoster(colours) {
  return (ctx, w, h) => {
    ctx.fillStyle = colours.background;
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = colours.soft || colours.accent;
    ctx.beginPath();
    ctx.arc(w * 0.5, h * 0.4, w * 0.36, 0, Math.PI * 2);
    ctx.fill();
    const oval = (x, y, rx, ry, colour) => {
      ctx.fillStyle = colour;
      ctx.beginPath();
      ctx.ellipse(w * x, h * y, w * rx, h * ry, 0, 0, Math.PI * 2);
      ctx.fill();
    };
    oval(0.48, 0.44, 0.3, 0.1, "#15161b"); // body
    oval(0.47, 0.39, 0.3, 0.055, "#e2dfd5"); // mantle
    oval(0.78, 0.42, 0.1, 0.07, "#15161b"); // head
    oval(0.77, 0.38, 0.09, 0.03, "#e2dfd5");
    oval(0.87, 0.44, 0.045, 0.03, "#15161b"); // snout
    oval(0.16, 0.4, 0.07, 0.025, "#e2dfd5"); // tail
    ctx.fillStyle = "#15161b";
    for (const x of [0.28, 0.38, 0.6, 0.7]) ctx.fillRect(w * x, h * 0.48, w * 0.06, h * 0.09);
    oval(0.81, 0.405, 0.012, 0.009, "#ffffff"); // eye
    ctx.fillStyle = colours.text;
    ctx.textAlign = "center";
    ctx.font = `600 ${Math.round(h * 0.085)}px Fraunces, Georgia, serif`;
    ctx.fillText("Honey Badger", w / 2, h * 0.8);
    ctx.font = `600 ${Math.round(h * 0.045)}px system-ui, sans-serif`;
    ctx.fillText("doesn't give up", w / 2, h * 0.88);
  };
}

// ------------------------------------------------------------------ touches of character
export function potPlant(theme) {
  return group(
    cylinder(0.3, 0.22, 0.5, flat(theme.accent), 0, 0.25, 0, 10),
    blob(0.5, flat(0x4f7a45), 0, 0.95, 0),
    blob(0.32, flat(0x6b8e4e), 0.25, 1.3, 0.1),
  );
}

export function tallPlant(theme) {
  const made = group(
    box(0.5, 0.5, 0.5, flat(theme.desk), 0, 0.25, 0),
    cylinder(0.06, 0.08, 1.5, flat(0x6e5a3c), 0, 1.25, 0, 6),
  );
  for (let leaf = 0; leaf < 5; leaf += 1) {
    const angle = (leaf / 5) * Math.PI * 2;
    const frond = box(0.9, 0.04, 0.26, flat(leaf % 2 ? 0x4f7a45 : 0x6b8e4e), 0.4, 0, 0);
    const arm = group(frond);
    arm.position.set(0, 2.0, 0);
    arm.rotation.set(0, angle, -0.45);
    made.add(arm);
  }
  return made;
}

/** A framed print of rings in the room's colours. */
export function ringArt(theme) {
  return poster(1.5, 1.5, (ctx, w, h) => {
    ctx.fillStyle = css(0xf7f5ed);
    ctx.fillRect(0, 0, w, h);
    [0.42, 0.33, 0.24, 0.15, 0.06].forEach((radius, ring) => {
      ctx.fillStyle = css(ring % 2 ? 0xf7f5ed : ring === 2 ? theme.accent : 0x5a6048);
      ctx.beginPath();
      ctx.arc(w / 2, h / 2, w * radius, 0, Math.PI * 2);
      ctx.fill();
    });
  });
}

/** Three small frames in a row, each one earthy colour. */
export function swatchArt(theme) {
  const made = new THREE.Group();
  [theme.accent, 0xa7b08a, 0xb86b3f].forEach((colour, index) => {
    made.add(
      box(0.74, 0.94, 0.05, flat(0x2a2e23), (index - 1) * 0.95, 0, 0),
      box(0.6, 0.8, 0.03, flat(colour), (index - 1) * 0.95, 0, 0.03),
    );
  });
  return made;
}
