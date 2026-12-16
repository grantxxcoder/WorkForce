// The shared spaces between the rooms: the atrium with its round table, the kitchen,
// the roof terrace, the wall of fame, level trophies and seasonal decorations.
import * as THREE from "three";
import { blob, box, canvasPanel, css, cylinder, flat, glow } from "./kit.js";
import * as props from "./props.js";

const STONE = 0xc9c3b4;
const STONE_2 = 0xb7b0a0;
const WOOD = 0x9a6b42;
const DARK = 0x2a2e33;
const GOLD = 0xf2c14e;

const FIRST_STRETCH = 24; // where the furnished first part of the atrium ends
const BAY = 14; // the length of each further furnished stretch

const at = (object, x, y, z, turn = 0) => {
  object.position.set(x, y, z);
  object.rotation.y = turn;
  return object;
};

function lampPost(x, z) {
  const light = blob(0.28, glow(0xffe2a8, 0.2), 0, 3.3, 0);
  const made = new THREE.Group();
  made.add(cylinder(0.08, 0.12, 3.2, flat(DARK), 0, 1.6, 0, 8), light);
  made.position.set(x, 0, z);
  made.userData.light = light;
  return made;
}

function planter(x, z, kind) {
  const made = new THREE.Group();
  made.add(box(1.5, 0.6, 1.5, flat(STONE_2), 0, 0.3, 0));
  made.add(cylinder(0.12, 0.16, 1.5, flat(0x6e5a3c), 0, 1.3, 0, 6));
  made.add(blob(1.05, flat(kind % 2 ? 0x4f8a4c : 0x64a05a), 0, 2.6, 0));
  made.add(blob(0.7, flat(0x6fae62), 0.5, 3.2, 0.2));
  made.position.set(x, 0, z);
  return made;
}

function bench(x, z, turn) {
  const made = new THREE.Group();
  made.add(box(2.2, 0.12, 0.6, flat(WOOD), 0, 0.5, 0), box(2.2, 0.5, 0.1, flat(WOOD), 0, 0.85, -0.25));
  for (const side of [-0.9, 0.9]) made.add(box(0.12, 0.5, 0.5, flat(DARK), side, 0.25, 0));
  // Two can sit, looking out from the backrest.
  made.userData.spots = [-0.55, 0.55].map((seat) => ({ x: seat, z: 0.05, face: Math.PI, pose: "sit" }));
  return at(made, x, 0, z, turn);
}

/** A small table with a chess game on it and a stool either side. */
function chessTable(theme) {
  const made = new THREE.Group();
  made.add(cylinder(0.12, 0.3, 0.7, flat(DARK), 0, 0.35, 0, 8), box(0.9, 0.08, 0.9, flat(WOOD), 0, 0.74, 0));
  for (let square = 0; square < 16; square += 1) {
    const [column, row] = [square % 4, Math.floor(square / 4)];
    const light = (column + row) % 2 === 0;
    made.add(box(0.16, 0.02, 0.16, flat(light ? 0xf7f5ed : DARK), -0.24 + column * 0.16, 0.79, -0.24 + row * 0.16));
  }
  for (const [x, z, colour] of [[-0.24, -0.08, 0xf7f5ed], [0.08, 0.24, 0xf7f5ed], [0.24, -0.24, theme.accent], [-0.08, 0.08, theme.accent]]) {
    made.add(cylinder(0.03, 0.05, 0.16, flat(colour), x, 0.88, z, 6));
  }
  for (const side of [-1, 1]) {
    made.add(cylinder(0.24, 0.24, 0.08, flat(theme.accent), side * 0.95, 0.5, 0, 10), cylinder(0.05, 0.05, 0.46, flat(DARK), side * 0.95, 0.23, 0, 6));
  }
  made.userData.spots = [
    { x: -0.95, z: 0, face: -Math.PI / 2, pose: "sit" },
    { x: 0.95, z: 0, face: Math.PI / 2, pose: "sit" },
  ];
  return made;
}

/** A tall round table to stand at with a cup. */
function standingTable(theme) {
  const made = new THREE.Group();
  made.add(
    cylinder(0.06, 0.06, 1.05, flat(DARK), 0, 0.53, 0, 8),
    cylinder(0.32, 0.32, 0.05, flat(DARK), 0, 0.03, 0, 12),
    cylinder(0.5, 0.5, 0.06, flat(WOOD), 0, 1.08, 0, 14),
    cylinder(0.07, 0.06, 0.14, flat(theme.accent), -0.15, 1.18, 0.1, 8),
    cylinder(0.07, 0.06, 0.14, flat(0xffffff), 0.18, 1.18, -0.08, 8),
  );
  made.userData.spots = [0, 1, 2].map((place) => {
    const angle = (place * Math.PI * 2) / 3;
    // Round the table, each facing its middle.
    return { x: Math.sin(angle) * 0.95, z: Math.cos(angle) * 0.95, face: angle, pose: "stand" };
  });
  return made;
}

/** Where to be at something placed in the atrium: its spots, moved and turned with it. */
function spotsAt(object) {
  const turn = object.rotation.y;
  const [cos, sin] = [Math.cos(turn), Math.sin(turn)];
  return (object.userData.spots || []).map((spot) => ({
    ...spot,
    x: object.position.x + spot.x * cos + spot.z * sin,
    z: object.position.z - spot.x * sin + spot.z * cos,
    face: spot.face + turn,
  }));
}

/** A round table in the middle of the atrium. */
function meetingTable(theme) {
  const made = new THREE.Group();
  made.add(
    cylinder(1.5, 1.5, 0.12, flat(WOOD), 0, 1.0, 0, 20),
    cylinder(0.2, 0.5, 1.0, flat(DARK), 0, 0.5, 0, 10),
    box(0.7, 0.03, 0.5, flat(0xf7f5ed), 0.3, 1.08, 0.2),
    cylinder(0.1, 0.08, 0.16, flat(theme.accent), -0.5, 1.14, -0.3, 8),
  );
  return made;
}

function kitchen(theme) {
  const made = new THREE.Group();
  // An island counter with stools, a fridge, and a pergola so it reads as a room.
  made.add(box(4.4, 1.0, 1.1, flat(0xefead9), 0, 0.5, 0), box(4.6, 0.1, 1.3, flat(DARK), 0, 1.05, 0));
  made.add(box(0.5, 0.45, 0.45, flat(DARK), -1.4, 1.33, 0), blob(0.1, glow(0x69db7c, 1), -1.25, 1.42, 0.24));
  [-0.3, 0.2, 0.7].forEach((x, cup) =>
    made.add(cylinder(0.09, 0.07, 0.16, flat(cup % 2 ? theme.accent : 0xffffff), x, 1.18, 0.2, 8)));
  made.add(blob(0.22, flat(0xd97b43), 1.5, 1.3, 0), blob(0.2, flat(0xc48b2b), 1.75, 1.28, 0.15));
  for (const x of [-1.5, -0.5, 0.5, 1.5]) {
    made.add(cylinder(0.26, 0.26, 0.08, flat(theme.accent), x, 0.72, 1.25, 10), cylinder(0.05, 0.05, 0.7, flat(DARK), x, 0.35, 1.25, 6));
  }
  made.add(box(1.0, 2.1, 0.9, flat(0xdfe3e6), -3.1, 1.05, -0.2), box(0.06, 0.8, 0.06, flat(DARK), -2.7, 1.3, 0.28));
  for (const [x, z] of [[-3.8, -1.2], [3.2, -1.2], [-3.8, 2.2], [3.2, 2.2]]) {
    made.add(box(0.16, 3.0, 0.16, flat(WOOD), x, 1.5, z));
  }
  for (let slat = 0; slat < 7; slat += 1) made.add(box(7.4, 0.08, 0.16, flat(WOOD), -0.3, 3.05, -1.2 + slat * 0.57));
  made.userData.spots = [-1.5, -0.5, 0.5, 1.5].map((x) => ({ x, z: 1.9, face: Math.PI, pose: "stand" }));
  return made;
}

function terrace(theme) {
  const height = 1.0;
  const made = new THREE.Group();
  made.add(box(8.4, height, 6.0, flat(STONE_2), 0, height / 2, 0), box(8.4, 0.08, 6.0, flat(WOOD), 0, height + 0.04, 0));
  [0.25, 0.5, 0.75].forEach((step, index) =>
    made.add(box(2.4, step, 0.5, flat(STONE), 0, step / 2, -3.25 - (2 - index) * 0.5)));
  for (const x of [-4.1, 4.1]) made.add(box(0.08, 0.9, 6.0, flat(DARK), x, height + 0.45, 0));
  made.add(box(8.3, 0.9, 0.08, flat(DARK), 0, height + 0.45, 2.95));
  // A parasol, two loungers, a low table and planters.
  made.add(cylinder(0.05, 0.05, 2.6, flat(DARK), 2.3, height + 1.3, 0.6, 6));
  const shade = new THREE.Mesh(new THREE.ConeGeometry(2.0, 0.7, 8), flat(theme.accent));
  shade.position.set(2.3, height + 2.75, 0.6);
  made.add(shade);
  for (const x of [1.4, 3.2]) {
    made.add(box(0.8, 0.14, 1.9, flat(0xf7f5ed), x, height + 0.4, 0.8), box(0.8, 0.5, 0.14, flat(0xf7f5ed), x, height + 0.7, 1.75));
  }
  made.add(cylinder(0.5, 0.5, 0.08, flat(WOOD), 2.3, height + 0.5, -1.0, 12));
  for (const [x, z] of [[-3.5, 2.3], [-3.5, -2.2]]) {
    made.add(box(0.8, 0.6, 0.8, flat(STONE), x, height + 0.3, z), blob(0.6, flat(0x4f8a4c), x, height + 1.0, z));
  }
  made.add(box(2.6, 0.9, 0.7, flat(WOOD), -1.6, height + 0.45, 1.6)); // a standing bar
  made.userData.spots = [
    { x: -2.3, z: 0.9, face: 0, pose: "stand" },
    { x: -1.0, z: 0.9, face: 0, pose: "stand" },
    { x: 0.4, z: -1.2, face: -Math.PI / 2, pose: "stand" },
    { x: -2.6, z: -1.0, face: Math.PI / 2, pose: "stand" },
  ].map((spot) => ({ ...spot, y: height + 0.08 }));
  return made;
}

/** A decorated tree and strings of lights, for December. */
function winterDressing(length) {
  const made = new THREE.Group();
  const treeAt = new THREE.Group();
  treeAt.add(cylinder(0.25, 0.3, 0.8, flat(0x6e5a3c), 0, 0.4, 0, 8));
  [0, 1, 2, 3].forEach((tier) => {
    const cone = new THREE.Mesh(new THREE.ConeGeometry(1.9 - tier * 0.42, 1.5, 9), flat(tier % 2 ? 0x2f6b3c : 0x3a7d47));
    cone.position.y = 1.4 + tier * 0.95;
    treeAt.add(cone);
  });
  const baubles = [];
  for (let index = 0; index < 22; index += 1) {
    const tier = index % 4;
    const angle = index * 2.4;
    const reach = (1.6 - tier * 0.38) * 0.78;
    const bauble = blob(0.11, glow([0xff5a5f, GOLD, 0x4dabf7, 0xffffff][index % 4], 1.2), Math.cos(angle) * reach, 1.1 + tier * 0.95, Math.sin(angle) * reach);
    baubles.push(bauble);
    treeAt.add(bauble);
  }
  treeAt.add(blob(0.24, glow(GOLD, 1.6), 0, 5.15, 0));
  // At the far end of the atrium, clear of the lanes people and the badger walk.
  made.add(at(treeAt, 0, 0, 19.8));
  for (const [x, colour] of [[-1.3, 0xc0392b], [1.2, 0x2e86c1], [0.2, 0xf2c14e]]) {
    made.add(box(0.6, 0.5, 0.6, flat(colour), x, 0.25, 21.6), box(0.62, 0.52, 0.12, flat(0xffffff), x, 0.25, 21.6));
  }
  const count = Math.max(8, Math.round(length / 1.6));
  for (const x of [-9.2, 9.2]) {
    for (let index = 0; index < count; index += 1) {
      const z = -5 + (index / (count - 1)) * length;
      const dip = Math.sin((index / (count - 1)) * Math.PI * 6) * 0.18;
      const bulb = blob(0.12, glow([0xff5a5f, GOLD, 0x69db7c, 0x4dabf7][index % 4], 1.4), x, 3.4 + dip, z);
      baubles.push(bulb);
      made.add(bulb);
    }
  }
  made.userData.twinkle = (time) =>
    baubles.forEach((bauble, index) => (bauble.material.emissiveIntensity = 0.9 + Math.sin(time * 3 + index * 1.7) * 0.6));
  return made;
}

/** Everything in the open space between the wings. `length` is how far the wings run. */
export function buildCommons(theme, length, month) {
  const made = new THREE.Group();
  const width = 20;
  const start = -8;
  const reach = Math.max(length, 26) + 6; // long enough for the terrace and the tree
  made.add(box(width, 0.2, reach, flat(STONE), 0, -0.14, start + reach / 2));
  for (let line = 0; line < Math.floor(reach / 4); line += 1) {
    made.add(box(width, 0.02, 0.08, flat(STONE_2), 0, -0.03, start + 2 + line * 4));
  }
  const table = at(meetingTable(theme), 0, 0, -2.6);
  const cook = at(kitchen(theme), 0.2, 0, 4.6);
  const deck = at(terrace(theme), 0, 0, 13.4);
  made.add(table, cook, deck);
  const lamps = [];
  for (const z of [-5, 1.5, 8.5, 16]) {
    for (const x of [-8.6, 8.6]) {
      const post = lampPost(x, z);
      lamps.push(post.userData.light);
      made.add(post);
    }
  }
  made.add(planter(-7, 9.5, 0), planter(7, 9.5, 1), planter(7, -4.6, 0));
  // Places to hang out, all clear of the two lanes people walk (x = -5.4 and 5.4): along
  // the walls, between the round table and the kitchen, and round the far end.
  const side = Math.PI / 2;
  const hangouts = [
    bench(-7.6, 3.6, side),
    bench(7.6, 3.6, -side),
    at(chessTable(theme), 3.3, 0, 0.7),
    at(standingTable(theme), -3.3, 0, 0.7),
    at(props.beanBags(theme), -8.0, 0, -1.8, side),
    at(props.vendingMachine(theme), 9.0, 0, -1.8, -side),
    at(props.arcade(theme), 9.0, 0, 12.6, -side),
    at(props.pingPong(theme), -3.5, 0, 19.6, side),
    bench(3.4, 18.3, -side),
    bench(3.4, 21.3, -side),
    bench(-7.6, 14.6, side),
  ];
  // A longer office has a longer atrium. Past the first stretch it is furnished a bay at
  // a time, each with lamps, trees, something in the middle and something by each wall,
  // so no part of it stands empty however many rooms there are.
  const end = start + reach;
  for (let bay = 0; FIRST_STRETCH + bay * BAY + 10 <= end; bay += 1) {
    const z = FIRST_STRETCH + bay * BAY;
    for (const [x, along] of [[-8.6, 2], [8.6, 2], [-8.6, 9], [8.6, 9]]) {
      const post = lampPost(x, z + along);
      lamps.push(post.userData.light);
      made.add(post);
    }
    made.add(planter(bay % 2 ? 7 : -7, z + 5.5, bay));
    const middle = [
      () => [at(props.sofa(theme), 0, 0, z + 3.6), at(props.coffeeTable(theme), 0, 0, z + 5.0), at(props.sofa(theme), 0, 0, z + 6.4, Math.PI)],
      () => [at(standingTable(theme), -2.4, 0, z + 5), at(standingTable(theme), 2.4, 0, z + 5)],
      () => [at(props.pingPong(theme), 0, 0, z + 5)],
      () => [at(chessTable(theme), -2.4, 0, z + 5), at(chessTable(theme), 2.4, 0, z + 5)],
    ][bay % 4]();
    const byTheWall = [
      () => at(props.vendingMachine(theme), 9.0, 0, z + 9.5, -side),
      () => at(props.beanBags(theme), 8.0, 0, z + 9.5, -side),
      () => at(props.arcade(theme), 9.0, 0, z + 9.5, -side),
    ][bay % 3]();
    hangouts.push(...middle, byTheWall, bench(-7.6, z + 9.5, side), bench(bay % 2 ? -7.6 : 7.6, z + 5.5, bay % 2 ? side : -side));
  }
  made.add(...hangouts);
  const winter = month === 12 || month === 1 ? winterDressing(reach - 4) : null;
  if (winter) made.add(winter);

  // Shared out one place at a time, so a small office spreads over the whole atrium
  // before anywhere gets a second visitor.
  const places = [cook, deck, ...hangouts].map(spotsAt);
  const socialSpots = [];
  for (let turn = 0; places.some((spots) => spots.length > turn); turn += 1) {
    for (const spots of places) if (spots[turn]) socialSpots.push(spots[turn]);
  }
  made.userData = {
    socialSpots,
    tick(time, night, still) {
      for (const lamp of lamps) lamp.material.emissiveIntensity = night ? 2.2 : 0.15;
      if (winter && !still) winter.userData.twinkle(time);
    },
  };
  return made;
}

/** Portraits of this month's top performers, for the Captain's wall. */
export function wallOfFame(colourOf) {
  const panel = canvasPanel(3.0, 1.5, 150);
  const made = new THREE.Group();
  panel.mesh.position.z = 0.04;
  made.add(box(3.14, 1.64, 0.06, flat(0x0b0c10), 0, 0, 0), panel.mesh);
  let shown = "";
  made.userData.set = (fame, monthName) => {
    const key = JSON.stringify([fame, monthName]);
    if (key === shown) return;
    shown = key;
    const { ctx, canvas } = panel;
    const [w, h] = [canvas.width, canvas.height];
    ctx.fillStyle = "#f7f5ed";
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = "#2a2e23";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = `700 ${Math.round(h * 0.11)}px Georgia, serif`;
    ctx.fillText(`Wall of Fame · ${monthName}`, w / 2, h * 0.11);
    if (!fame.length) {
      ctx.font = `400 ${Math.round(h * 0.09)}px system-ui, sans-serif`;
      ctx.fillText("First sign-off of the month goes here", w / 2, h * 0.55);
    }
    fame.forEach((person, place) => {
      const x = (w / (fame.length + 1)) * (place + 1);
      const colour = css(colourOf(person.id));
      ctx.fillStyle = place === 0 ? "#f2c14e" : "#e4dec7";
      ctx.fillRect(x - w * 0.075, h * 0.22, w * 0.15, h * 0.46);
      ctx.fillStyle = colour;
      ctx.beginPath();
      ctx.arc(x, h * 0.38, h * 0.09, 0, Math.PI * 2);
      ctx.fill();
      ctx.beginPath();
      ctx.ellipse(x, h * 0.64, h * 0.14, h * 0.13, 0, Math.PI, 0);
      ctx.fill();
      ctx.fillStyle = "#2a2e23";
      ctx.font = `700 ${Math.round(h * 0.085)}px system-ui, sans-serif`;
      ctx.fillText(person.name, x, h * 0.78);
      ctx.font = `400 ${Math.round(h * 0.07)}px system-ui, sans-serif`;
      ctx.fillText(`${person.done} shipped`, x, h * 0.89);
    });
    panel.texture.needsUpdate = true;
  };
  return made;
}

/** What a room earns as its team ships more: level 1 is the bare room. */
export function levelUpgrades(level, theme, room) {
  const made = new THREE.Group();
  const { width, depth, wall } = room;
  if (level >= 2) {
    // Greenery by the door and on the back wall shelf.
    made.add(at(props.tallPlant(theme), -0.9, 0, depth / 2 - 0.8), at(props.potPlant(theme), -6.2, 0, 4.9));
  }
  if (level >= 3) {
    // Pendant lights over the desks.
    for (const x of [-5.2, -2.4, 0.4]) {
      made.add(box(0.03, 1.1, 0.03, flat(DARK), x, wall - 0.1, 0.2), blob(0.26, glow(0xffe2a8, 1.5), x, wall - 0.75, 0.2));
    }
  }
  if (level >= 4) {
    // Gold trim along the walls.
    made.add(box(width, 0.08, 0.34, glow(GOLD, 0.8), 0, wall + 0.16, -depth / 2), box(0.34, 0.08, depth, glow(GOLD, 0.8), -width / 2, wall + 0.16, 0));
  }
  if (level >= 5) {
    // A trophy on a plinth by the door.
    const cup = new THREE.Group();
    cup.add(
      box(0.7, 0.9, 0.7, flat(0xf7f5ed), 0, 0.45, 0),
      cylinder(0.12, 0.2, 0.2, flat(GOLD, { emissive: GOLD, emissiveIntensity: 0.35 }), 0, 1.0, 0, 10),
      cylinder(0.3, 0.14, 0.45, flat(GOLD, { emissive: GOLD, emissiveIntensity: 0.35 }), 0, 1.35, 0, 12),
    );
    made.add(at(cup, 3.6, 0, depth / 2 - 0.8));
  }
  // One star over the door for each level.
  for (let star = 0; star < level; star += 1) {
    made.add(blob(0.11, glow(GOLD, 1.3), 1.6 + star * 0.36, 1.25, depth / 2 + 0.02));
  }
  return made;
}
