// Everything outside the office walls: sky, sun and moon, stars, ground, trees, clouds,
// rain, snow, fog and lightning. Driven by the local time and the real weather.
import * as THREE from "three";
import { blob, box, cylinder, flat } from "./kit.js";

const SKY = [
  // hour, sky colour, sun-light colour, sun strength, fill strength
  [0, 0x0b1026, 0x8fa4d8, 0.12, 0.62],
  [5, 0x1a2145, 0x8fa4d8, 0.14, 0.64],
  [6.5, 0xf2a172, 0xffb27a, 0.75, 0.95],
  [8.5, 0x9ed0f2, 0xfff1d6, 1.35, 1.35],
  [12.5, 0x86c5f4, 0xffffff, 1.6, 1.55],
  [16.5, 0x9ccdf0, 0xfff0d2, 1.35, 1.35],
  [18.5, 0xef8f5e, 0xff9a5c, 0.8, 0.95],
  [20, 0x2a2a5a, 0x9aa6e0, 0.2, 0.68],
  [24, 0x0b1026, 0x8fa4d8, 0.12, 0.62],
];
const OVERCAST = new THREE.Color(0x8d98a6);
const WEATHER = {
  clear: { cloud: 0.12, grey: 0, fog: 0 },
  cloudy: { cloud: 0.75, grey: 0.45, fog: 0 },
  rain: { cloud: 0.95, grey: 0.7, fog: 0.15, drops: "rain" },
  storm: { cloud: 1, grey: 0.85, fog: 0.2, drops: "rain", lightning: true },
  snow: { cloud: 0.9, grey: 0.55, fog: 0.2, drops: "snow" },
  fog: { cloud: 0.6, grey: 0.6, fog: 1 },
};
const DROPS = 900;
const AREA = 70; // rain and snow fall in a box this wide around where the camera looks

function skyAt(hour) {
  const next = SKY.findIndex(([at]) => at > hour);
  const [h0, sky0, sun0, s0, f0] = SKY[Math.max(0, next - 1)];
  const [h1, sky1, sun1, s1, f1] = SKY[next < 0 ? SKY.length - 1 : next];
  const mix = h1 === h0 ? 0 : (hour - h0) / (h1 - h0);
  return {
    sky: new THREE.Color(sky0).lerp(new THREE.Color(sky1), mix),
    sun: new THREE.Color(sun0).lerp(new THREE.Color(sun1), mix),
    strength: s0 + (s1 - s0) * mix,
    fill: f0 + (f1 - f0) * mix,
  };
}

function tree(x, z, size, kind) {
  const made = new THREE.Group();
  made.add(cylinder(0.22 * size, 0.3 * size, 1.6 * size, flat(0x6e5a3c), 0, 0.8 * size, 0, 6));
  if (kind % 2) {
    [0, 1, 2].forEach((tier) => {
      const cone = new THREE.Mesh(
        new THREE.ConeGeometry((1.5 - tier * 0.4) * size, 1.7 * size, 7),
        flat(tier % 2 ? 0x3f7a4a : 0x356b41),
      );
      cone.position.y = (2 + tier * 1.05) * size;
      made.add(cone);
    });
  } else {
    made.add(blob(1.5 * size, flat(0x4f8a4c), 0, 2.6 * size, 0));
    made.add(blob(1.05 * size, flat(0x64a05a), 0.8 * size, 3.3 * size, 0.3 * size));
  }
  made.position.set(x, 0, z);
  return made;
}

function cloud(seed) {
  const made = new THREE.Group();
  const material = new THREE.MeshLambertMaterial({ color: 0xffffff, transparent: true, opacity: 0.94 });
  for (let puff = 0; puff < 5; puff += 1) {
    const size = 2.2 + ((seed * (puff + 3)) % 7) * 0.35;
    const part = new THREE.Mesh(new THREE.IcosahedronGeometry(size, 0), material);
    part.position.set((puff - 2) * 2.6, ((seed + puff) % 3) * 0.5, ((seed * puff) % 5) - 2);
    part.scale.y = 0.6;
    made.add(part);
  }
  made.userData.material = material;
  return made;
}

export function createWorld(scene, camera, controls) {
  camera.far = 700;
  camera.updateProjectionMatrix();
  scene.background = new THREE.Color(0x86c5f4);
  scene.fog = new THREE.Fog(0x86c5f4, 120, 420);

  const fill = new THREE.HemisphereLight(0xffffff, 0x6b7a5a, 1.5);
  const sun = new THREE.DirectionalLight(0xffffff, 1.5);
  const indoor = new THREE.DirectionalLight(0xfff2dd, 0.25); // rooms stay readable at night
  indoor.position.set(4, 30, 10);
  scene.add(fill, sun, indoor);

  const grass = new THREE.Mesh(
    new THREE.CircleGeometry(380, 48),
    new THREE.MeshStandardMaterial({ color: 0x5d9b55, roughness: 1 }),
  );
  grass.rotation.x = -Math.PI / 2;
  grass.position.y = -0.3;
  // Everything that stands on the ground is in one group: looking at an upper floor
  // lowers the land, so the floor you are on is always where the camera expects it.
  const land = new THREE.Group();
  land.add(grass);
  scene.add(land);
  const trees = [];

  // A ring of trees and a few hills, far enough out never to block the rooms.
  const scenery = new THREE.Group();
  for (let index = 0; index < 46; index += 1) {
    const angle = (index / 46) * Math.PI * 2 + (index % 3) * 0.05;
    const reach = 78 + ((index * 37) % 60);
    const made = tree(Math.cos(angle) * reach + 8, Math.sin(angle) * reach + 10, 1 + (index % 4) * 0.35, index);
    trees.push(made);
    scenery.add(made);
  }
  for (let index = 0; index < 7; index += 1) {
    const angle = (index / 7) * Math.PI * 2 + 0.4;
    const hill = blob(34 + (index % 3) * 12, flat(index % 2 ? 0x548f4f : 0x4a8548), 0, 0, 0);
    hill.scale.y = 0.28;
    hill.position.set(Math.cos(angle) * 210, -3, Math.sin(angle) * 210);
    scenery.add(hill);
  }
  land.add(scenery);

  const disc = (colour, radius) =>
    new THREE.Mesh(new THREE.SphereGeometry(radius, 16, 12), new THREE.MeshBasicMaterial({ color: colour, fog: false }));
  const sunDisc = disc(0xffe9a8, 9);
  const moonDisc = disc(0xe8ecff, 6);
  scene.add(sunDisc, moonDisc);

  const starPoints = new Float32Array(500 * 3);
  for (let star = 0; star < 500; star += 1) {
    const around = Math.random() * Math.PI * 2;
    const up = Math.random() * 1.35 + 0.12;
    starPoints.set([Math.cos(around) * Math.cos(up) * 420, Math.sin(up) * 420, Math.sin(around) * Math.cos(up) * 420], star * 3);
  }
  const starGeometry = new THREE.BufferGeometry();
  starGeometry.setAttribute("position", new THREE.BufferAttribute(starPoints, 3));
  const stars = new THREE.Points(
    starGeometry,
    new THREE.PointsMaterial({ color: 0xffffff, size: 1.6, sizeAttenuation: false, transparent: true, opacity: 0, fog: false }),
  );
  scene.add(stars);

  const clouds = Array.from({ length: 16 }, (_, index) => {
    const made = cloud(index + 3);
    made.position.set(((index * 53) % 300) - 150, 30 + (index % 5) * 3, ((index * 97) % 240) - 110);
    made.scale.setScalar(1.2 + (index % 4) * 0.4);
    scene.add(made);
    return made;
  });

  const dropPoints = new Float32Array(DROPS * 3);
  for (let drop = 0; drop < DROPS; drop += 1) {
    dropPoints.set([(Math.random() - 0.5) * AREA, Math.random() * 40, (Math.random() - 0.5) * AREA], drop * 3);
  }
  const dropGeometry = new THREE.BufferGeometry();
  dropGeometry.setAttribute("position", new THREE.BufferAttribute(dropPoints, 3));
  const dropMaterial = new THREE.PointsMaterial({ color: 0xcfe4ff, size: 0.16, transparent: true, opacity: 0.75 });
  const drops = new THREE.Points(dropGeometry, dropMaterial);
  drops.frustumCulled = false;
  drops.visible = false;
  scene.add(drops);

  const now = { hour: 12, kind: "clear", cloud: 0.12, flash: 0, snowiness: 0 };

  function set(hour, weather) {
    now.hour = ((hour % 24) + 24) % 24;
    now.kind = WEATHER[weather?.kind] ? weather.kind : "clear";
    const preset = WEATHER[now.kind];
    now.cloud = Math.max(preset.cloud, weather?.cloud ?? 0);
    const { sky, sun: sunColour, strength, fill: fillStrength } = skyAt(now.hour);
    const dimmed = sky.clone().lerp(OVERCAST.clone().multiplyScalar(0.25 + strength * 0.5), preset.grey);
    scene.background.copy(dimmed);
    scene.fog.color.copy(dimmed);
    scene.fog.near = preset.fog ? 30 - preset.fog * 12 : 120;
    scene.fog.far = preset.fog ? 420 - preset.fog * 300 : 420;
    sun.color.copy(sunColour);
    sun.intensity = strength * (1 - preset.grey * 0.6);
    fill.intensity = fillStrength * (1 - preset.grey * 0.25);
    fill.color.copy(new THREE.Color(0xffffff).lerp(sunColour, 0.35));
    // The sun rises in the east at 6, peaks at noon, sets at 18; the moon is opposite.
    const arc = ((now.hour - 6) / 12) * Math.PI;
    const place = (object, angle, radius) =>
      object.position.set(Math.cos(angle) * radius + 8, Math.sin(angle) * radius, -radius * 0.45 + 10);
    place(sunDisc, arc, 330);
    place(moonDisc, arc + Math.PI, 330);
    sun.position.copy(sunDisc.position.y > 0 ? sunDisc.position : moonDisc.position).normalize().multiplyScalar(60);
    sunDisc.visible = preset.grey < 0.6;
    const night = strength < 0.3;
    stars.material.opacity = night ? 0.9 * (1 - preset.grey) : 0;
    const shown = Math.round(clouds.length * now.cloud);
    clouds.forEach((made, index) => {
      made.visible = index < shown;
      const shade = (1 - preset.grey * 0.55) * (night ? 0.35 : 1);
      made.userData.material.color.setScalar(shade);
    });
    drops.visible = Boolean(preset.drops);
    dropMaterial.size = preset.drops === "snow" ? 0.34 : 0.16;
    dropMaterial.color.set(preset.drops === "snow" ? 0xffffff : 0xcfe4ff);
    now.snowiness = preset.drops === "snow" ? 1 : 0;
    grass.material.color.set(0x5d9b55).lerp(new THREE.Color(0xeef3f6), now.snowiness * 0.8);
  }

  function tick(dt, time, still) {
    if (still) return;
    for (const made of clouds) {
      made.position.x += dt * 1.1;
      if (made.position.x > 170) made.position.x = -170;
    }
    const preset = WEATHER[now.kind];
    if (preset.drops) {
      const speed = preset.drops === "snow" ? 4 : 34;
      const positions = dropGeometry.attributes.position;
      for (let drop = 0; drop < DROPS; drop += 1) {
        let y = positions.getY(drop) - speed * dt;
        if (y < 0) y += 40;
        positions.setY(drop, y);
        if (preset.drops === "snow") {
          positions.setX(drop, positions.getX(drop) + Math.sin(time * 1.3 + drop) * dt * 0.8);
        }
      }
      positions.needsUpdate = true;
      drops.position.set(controls.target.x, 0, controls.target.z);
    }
    if (preset.lightning) {
      if (now.flash <= 0 && Math.random() < dt / 7) now.flash = 0.22;
      now.flash = Math.max(0, now.flash - dt);
      indoor.intensity = 0.25 + (now.flash > 0 ? 2.4 * Math.random() : 0);
    } else {
      indoor.intensity = 0.25;
    }
  }

  const isNight = () => now.hour >= 20 || now.hour < 6;
  return { set, tick, isNight, land, trees, current: () => ({ ...now }) };
}
