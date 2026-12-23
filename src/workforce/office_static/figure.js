// An agent's body, from its role's look and what its kind of job wears. Shared by the
// office and the Studio's preview, so what you choose is exactly what you see.
import * as THREE from "three";
import { blob, box, cylinder, flat } from "./kit.js";
import { HATTED, asNumber } from "./looks.js";

/** Hair in one of the styles, in one colour. */
export function hairFor(style, colour) {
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

function ring(radius, thickness, material, x, y, z) {
  const made = new THREE.Mesh(new THREE.TorusGeometry(radius, thickness, 4, 10), material);
  made.position.set(x, y, z);
  return made;
}

/** A hat chosen in the Studio. The cap and beanie hide the hair; a headset does not. */
function hatFor(kind, look) {
  const dark = flat(0x1c2333);
  if (kind === "cap") {
    return [cylinder(0.27, 0.27, 0.14, flat(asNumber(look.shirt)), 0, 1.86, 0), box(0.4, 0.04, 0.22, dark, 0, 1.8, -0.26)];
  }
  if (kind === "beanie") {
    const top = blob(0.28, flat(asNumber(look.shirt)), 0, 1.8, 0.02);
    top.scale.set(1, 0.75, 1);
    return [top, cylinder(0.27, 0.27, 0.08, dark, 0, 1.72, 0.02, 10), blob(0.06, flat(0xffffff), 0, 2.02, 0.02)];
  }
  if (kind === "headset") {
    const band = new THREE.Mesh(new THREE.TorusGeometry(0.27, 0.03, 4, 10, Math.PI), dark);
    band.position.y = 1.66;
    const mic = box(0.03, 0.03, 0.22, dark, -0.2, 1.52, -0.14);
    mic.rotation.y = 0.5;
    return [band, blob(0.08, dark, -0.27, 1.64, 0), blob(0.08, dark, 0.27, 1.64, 0), mic];
  }
  return [];
}

/**
 * The upper body: torso, head, arms, hair, and whatever this kind of agent wears.
 * Returns the group and the parts the office animates (arms) and clicks on.
 */
export function buildBody(look, kind) {
  const clothes = flat(asNumber(look.shirt));
  const torso = cylinder(0.26, 0.32, 0.75, clothes, 0, 1.0, 0, 6);
  const head = blob(0.24, flat(asNumber(look.skin)), 0, 1.62, 0);
  const arms = [box(0.12, 0.12, 0.6, clothes, -0.33, 1.08, -0.32), box(0.12, 0.12, 0.6, clothes, 0.33, 1.08, -0.32)];
  const body = new THREE.Group();
  body.add(torso, head, ...arms);
  const ownCap = HATTED.includes(kind);
  // What the job wears comes first; a hat chosen in the Studio only where there is none.
  const hat = ownCap ? "none" : look.hat || "none";
  if (!ownCap && hat !== "cap" && hat !== "beanie") body.add(...hairFor(look.style, look.hair));
  const worn = hatFor(hat, look);
  if (worn.length) body.add(...worn); // three.js warns about adding nothing
  if (look.glasses && kind !== "archivist") {
    const rim = flat(0x1c2333);
    body.add(ring(0.07, 0.015, rim, -0.09, 1.66, -0.23), ring(0.07, 0.015, rim, 0.09, 1.66, -0.23));
  }
  if (kind === "architect") {
    // A pencil behind the ear.
    const pencil = box(0.04, 0.04, 0.34, flat(0xffd43b), 0.25, 1.72, -0.02);
    pencil.rotation.x = -0.5;
    body.add(pencil);
  }
  if (kind === "captain") {
    body.add(cylinder(0.27, 0.27, 0.14, flat(0xffffff), 0, 1.86, 0), box(0.4, 0.04, 0.22, flat(0x1c2333), 0, 1.8, -0.26));
  } else if (kind === "coach") {
    body.add(
      cylinder(0.26, 0.26, 0.12, flat(0xff4d3d), 0, 1.84, 0),
      box(0.36, 0.04, 0.2, flat(0xff4d3d), 0, 1.8, -0.26),
      blob(0.06, flat(0xffd166), 0, 1.28, -0.3), // the whistle
    );
  } else if (kind === "archivist") {
    const rim = flat(0x2a2e23);
    body.add(
      ring(0.07, 0.015, rim, -0.09, 1.66, -0.23), ring(0.07, 0.015, rim, 0.09, 1.66, -0.23), // reading glasses
      box(0.42, 0.03, 0.2, flat(0x5a6048), 0, 1.84, -0.18), // a green visor
    );
  } else if (kind === "lead") {
    const band = new THREE.Mesh(new THREE.TorusGeometry(0.25, 0.04, 4, 8), flat(0xffd166));
    band.rotation.x = Math.PI / 2;
    band.position.y = 1.72;
    body.add(band);
  }
  return { body, torso, head, arms };
}

/** Legs, for standing and walking. */
export function buildLegs() {
  const legs = new THREE.Group();
  legs.add(box(0.17, 0.72, 0.2, flat(0x2a2d38), -0.14, 0.36, 0), box(0.17, 0.72, 0.2, flat(0x2a2d38), 0.14, 0.36, 0));
  return legs;
}
