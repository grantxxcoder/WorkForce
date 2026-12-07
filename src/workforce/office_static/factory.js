// The factory at the far end of the atrium: everything agents run, shown as crates.
// Waiting runs ride the belt, running ones sit in a machine, finished ones go to the
// shipping pallet or the reject bin. The foreman and two workers only act out what the
// scheduler has already decided; nothing here decides anything.
import * as THREE from "three";
import { MONO, blob, box, canvasPanel, css, cylinder, flat, glow, makeLabel, drawLabel } from "./kit.js";
import * as props from "./props.js";

export const SIZE = { width: 22, depth: 15 };
const CONCRETE = 0x8d9096;
const STEEL = 0x4a5160;
const DARK = 0x23262e;
const HAZARD = 0xf2c14e;
const GREEN = 0x3dff8f;
const AMBER = 0xffb020;
const RED = 0xff3b3b;
const TEAM_COLOURS = [0x4dabf7, 0xff922b, 0x69db7c, 0xda77f2, 0xffd43b, 0x38d9a9, 0xf783ac, 0x748ffc];
const BELT = { from: -9.5, to: 2.6, z: -3.6, y: 0.95 };
const WALK = 2.4; // units per second, for the foreman and the workers
const CARRY = 3.2; // how fast a crate travels to its next place
const PUFFS = 28;

export const teamColour = (teamId) => TEAM_COLOURS[(teamId ?? 0) % TEAM_COLOURS.length];

/** "4 min", "1.5 h": a span of time as people say it. */
export function span(seconds) {
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 90) return `${whole} s`;
  if (whole < 5400) return `${Math.round(whole / 60)} min`;
  return `${(whole / 3600).toFixed(1)} h`;
}

function person(shirt, hat) {
  const body = new THREE.Group();
  const clothes = flat(shirt);
  body.add(
    cylinder(0.26, 0.32, 0.75, clothes, 0, 1.44, 0, 6),
    blob(0.24, flat(0xf0c8a0), 0, 2.06, 0),
    box(0.17, 0.72, 0.2, flat(0x2a2d38), -0.14, 0.72, 0),
    box(0.17, 0.72, 0.2, flat(0x2a2d38), 0.14, 0.72, 0),
    cylinder(0.27, 0.3, 0.16, flat(hat), 0, 2.3, 0, 8), // a hard hat
    box(0.62, 0.04, 0.62, flat(hat), 0, 2.23, 0),
  );
  body.position.y = -0.36;
  const made = new THREE.Group();
  made.add(body);
  return made;
}

/** A machine with a bay for one crate, a piston that works while it runs, and a lamp. */
function machine(title, wide) {
  const made = new THREE.Group();
  const width = wide ? 3.6 : 2.8;
  made.add(
    box(width, 0.5, 2.6, flat(STEEL), 0, 0.25, 0),
    box(0.3, 3.2, 0.3, flat(DARK), -width / 2 + 0.15, 1.6, -1.1),
    box(0.3, 3.2, 0.3, flat(DARK), width / 2 - 0.15, 1.6, -1.1),
    box(width, 0.5, 1.0, flat(STEEL), 0, 3.3, -0.8),
    box(width - 0.2, 2.4, 0.2, flat(0x353b47), 0, 1.7, -1.25),
  );
  const piston = box(width - 1.2, 0.3, 0.9, flat(0xc9ccd3), 0, 2.9, -0.2);
  const rod = cylinder(0.12, 0.12, 0.9, flat(0xc9ccd3), 0, 3.2, -0.2, 8);
  const lamp = blob(0.2, glow(GREEN, 0.2), width / 2 - 0.3, 3.75, -0.8);
  const vent = cylinder(0.22, 0.28, 0.5, flat(DARK), -width / 2 + 0.5, 3.8, -0.8, 8);
  const sign = makeLabel([{ text: title, font: `700 30px ${MONO}`, color: "#ffffff" }], { scale: 0.9 });
  sign.position.set(0, 4.5, -0.8);
  made.add(piston, rod, lamp, vent, sign);
  made.userData = { piston, rod, lamp, bay: new THREE.Vector3(0, 0.5, 0.1), vent: new THREE.Vector3(-width / 2 + 0.5, 4.1, -0.8) };
  return made;
}

function gaugeText(state) {
  const { machine: box_, used } = state;
  return [box_.allowed_cores, used.cores, box_.allowed_memory_gb, used.memory_gb, box_.share,
    state.queued.length, state.overloaded, box_.cores, box_.memory_gb, box_.gpu].join("|");
}

function drawGauge(panel, state) {
  const { ctx, canvas } = panel;
  const [w, h] = [canvas.width, canvas.height];
  const box_ = state.machine;
  ctx.fillStyle = "#11141d";
  ctx.fillRect(0, 0, w, h);
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.fillStyle = "#ffffff";
  ctx.font = `700 ${h * 0.13}px ${MONO}`;
  ctx.fillText("FACTORY", w * 0.04, h * 0.12);
  ctx.fillStyle = "#8f98ab";
  ctx.font = `400 ${h * 0.075}px ${MONO}`;
  const gpu = box_.gpu ? box_.gpu : "no GPU";
  ctx.fillText(`${box_.cores} cores · ${box_.memory_gb} GB · ${gpu} · using up to ${Math.round(box_.share * 100)}%`,
    w * 0.04, h * 0.27);
  const bar = (label, used, total, allowed, unit, y) => {
    const part = total ? Math.min(1, used / total) : 0;
    const share = allowed ? used / allowed : 0; // the colour follows the agents' allowed share
    const colour = share >= 0.99 ? css(RED) : share >= 0.7 ? css(AMBER) : css(GREEN);
    ctx.fillStyle = "#c9ccd3";
    ctx.font = `600 ${h * 0.09}px ${MONO}`;
    ctx.fillText(label, w * 0.04, y);
    ctx.fillStyle = "#232838";
    ctx.fillRect(w * 0.24, y - h * 0.055, w * 0.32, h * 0.11);
    ctx.fillStyle = colour;
    ctx.fillRect(w * 0.24, y - h * 0.055, w * 0.32 * part, h * 0.11);
    if (total && allowed) {
      const mark = w * 0.24 + w * 0.32 * Math.min(1, allowed / total);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(mark - 1, y - h * 0.07, 2, h * 0.14);
    }
    ctx.fillStyle = "#ffffff";
    const text = `${used} / ${total}${unit} (max ${allowed})`;
    const room = w * 0.96 - w * 0.58; // the label must end inside the gauge
    let size = h * 0.075;
    ctx.font = `600 ${size}px ${MONO}`;
    while (ctx.measureText(text).width > room && size > 8) {
      size -= 1;
      ctx.font = `600 ${size}px ${MONO}`;
    }
    ctx.fillText(text, w * 0.58, y);
  };
  bar("CORES", state.used.cores, box_.cores, box_.allowed_cores, "", h * 0.48);
  bar("MEMORY", state.used.memory_gb, box_.memory_gb, box_.allowed_memory_gb, " GB", h * 0.68);
  ctx.font = `700 ${h * 0.085}px ${MONO}`;
  ctx.fillStyle = state.overloaded ? css(RED) : "#8f98ab";
  const waiting = state.queued.length;
  ctx.fillText(state.overloaded
    ? `OVERLOADED · ${waiting} waiting, longest ${span(state.longest_wait_seconds)}`
    : `${state.running.length} running · ${waiting} waiting`, w * 0.04, h * 0.88);
  panel.texture.needsUpdate = true;
}

function crateLines(job) {
  const title = { text: `#${job.id} ${job.name}`, font: `700 30px ${MONO}`, color: "#ffffff" };
  const who = { text: job.agent || job.team || "", font: "400 22px system-ui, sans-serif", color: "#aab3c5" };
  const need = `${job.cores} core${job.cores === 1 ? "" : "s"} · ${job.memory_gb} GB`;
  const guess = job.guessed ? " (guess)" : "";
  let status;
  if (job.status === "running") {
    const part = Math.min(1, job.elapsed_seconds / Math.max(1, job.estimate_seconds));
    const filled = Math.round(part * 10);
    const over = job.elapsed_seconds > job.estimate_seconds;
    const left = over
      ? `over by ${span(job.elapsed_seconds - job.estimate_seconds)}`
      : `${span(job.estimate_seconds - job.elapsed_seconds)} left`;
    status = { text: `${"█".repeat(filled)}${"░".repeat(10 - filled)} ${left}${guess}`,
      font: `700 24px ${MONO}`, color: over ? css(AMBER) : css(GREEN) };
  } else if (job.status === "queued") {
    status = { text: `${job.urgent ? "URGENT " : ""}about ${span(job.estimate_seconds)}${guess}`, font: `600 24px ${MONO}`,
      color: job.urgent ? css(RED) : "#ffd166" };
  } else if (job.status === "done") {
    const passed = job.exit_code === 0;
    status = { text: `${passed ? "PASSED" : "FAILED"} in ${span(job.elapsed_seconds)}`, font: `700 24px ${MONO}`,
      color: passed ? css(GREEN) : css(RED) };
  } else {
    status = { text: job.status.toUpperCase(), font: `700 24px ${MONO}`, color: css(RED) };
  }
  // On the belt the crates stand close together, so a waiting one says less.
  if (job.status === "queued") return [title, status];
  return [title, who, status, { text: need, font: `400 20px ${MONO}`, color: "#8f98ab" }];
}

/** How big a crate is: more cores and memory make a bigger box. */
const crateSide = (job) => Math.min(1.5, 0.6 + 0.16 * job.cores + 0.06 * job.memory_gb);

export function build({ pickable, reducedMotion }) {
  const made = new THREE.Group();
  const { width, depth } = SIZE;
  const front = -depth / 2;

  // The shell: a concrete floor, a tall back wall, low side walls, a marked entrance.
  made.add(box(width, 0.24, depth, flat(CONCRETE), 0, -0.12, 0));
  // The back wall stands between the usual camera and the floor, so it is a ghost: you
  // see the crates through it, and the gauge still hangs on it.
  made.add(box(width, 6.2, 0.3, flat(0x5a606e, { transparent: true, opacity: 0.18, depthWrite: false }),
    0, 3.1, depth / 2));
  for (const side of [-1, 1]) {
    made.add(box(0.3, 2.2, depth, flat(0x5a606e, { transparent: true, opacity: 0.35, depthWrite: false }),
      side * width / 2, 1.1, 0));
  }
  for (let stripe = 0; stripe < 11; stripe += 1) {
    made.add(box(1.0, 0.02, 0.5, flat(stripe % 2 ? DARK : HAZARD), -width / 2 + 1 + stripe * 2, 0.01, front + 0.4));
  }
  for (const side of [-1, 1]) {
    const stack = cylinder(0.5, 0.65, 8.5, flat(0x6b3f33), side * (width / 2 - 1.2), 4.25, depth / 2 - 1.0, 10);
    made.add(stack, cylinder(0.58, 0.58, 0.3, flat(DARK), side * (width / 2 - 1.2), 8.5, depth / 2 - 1.0, 10));
  }

  // The wall gauge: what the machine has, and how much of it is in use.
  const gauge = canvasPanel(7.6, 2.9, 110);
  gauge.mesh.position.set(-5.4, 4.2, depth / 2 - 0.32);
  gauge.mesh.rotation.y = Math.PI;
  gauge.mesh.userData.factory = true;
  made.add(box(7.9, 3.2, 0.1, flat(0x05060a), -5.4, 4.2, depth / 2 - 0.16), gauge.mesh);
  pickable.push(gauge.mesh);
  const alarm = props.beacon();
  alarm.position.set(0, 6.2, depth / 2 - 0.3);
  made.add(alarm);

  // The belt the queue rides on, from the intake on the left to the machines.
  const beltLength = BELT.to - BELT.from;
  made.add(box(beltLength, 0.14, 1.5, flat(DARK), (BELT.from + BELT.to) / 2, BELT.y - 0.1, BELT.z));
  for (let leg = 0; leg <= 6; leg += 1) {
    made.add(box(0.14, BELT.y - 0.15, 1.3, flat(STEEL), BELT.from + 0.3 + leg * ((beltLength - 0.6) / 6), (BELT.y - 0.15) / 2, BELT.z));
  }
  const slats = [];
  for (let slat = 0; slat < 24; slat += 1) {
    const mesh = box(0.12, 0.03, 1.4, flat(0x3a4050), 0, BELT.y - 0.02, BELT.z);
    slats.push(mesh);
    made.add(mesh);
  }
  made.add(box(1.6, 2.2, 2.0, flat(STEEL), BELT.from - 0.7, 1.1, BELT.z)); // the intake hatch
  const intake = makeLabel([{ text: "QUEUE", font: `700 30px ${MONO}`, color: "#ffffff" }], { scale: 0.9 });
  intake.position.set(BELT.from - 0.7, 3.0, BELT.z);
  made.add(intake);

  // Three machines against the back: one for quick runs, two for experiments.
  const machines = [machine("EXPRESS", false), machine("PRESS 1", true), machine("PRESS 2", true)];
  [[8.6, 0.4], [4.6, 4.4], [0.2, 4.4]].forEach(([x, z], index) => {
    machines[index].position.set(x, 0, z);
    machines[index].rotation.y = Math.PI; // bays open towards the entrance
    made.add(machines[index]);
  });
  const bayOf = (index) => {
    const at = machines[index];
    const bay = at.userData.bay.clone().applyAxisAngle(THREE.Object3D.DEFAULT_UP, at.rotation.y);
    return bay.add(at.position);
  };

  // Where finished work goes: a pallet for what ran, a bin for what did not.
  made.add(box(3.2, 0.2, 2.4, flat(0x9a6b42), -4.6, 0.1, 2.6));
  const shipped = makeLabel([{ text: "DONE", font: `700 30px ${MONO}`, color: css(GREEN) }], { scale: 0.9 });
  shipped.position.set(-4.6, 3.0, 2.6);
  made.add(box(2.6, 1.0, 2.0, flat(0x7a2a2a), -8.8, 0.5, 2.6), box(2.3, 0.1, 1.7, flat(DARK), -8.8, 1.0, 2.6));
  const rejected = makeLabel([{ text: "REJECTS", font: `700 30px ${MONO}`, color: css(RED) }], { scale: 0.9 });
  rejected.position.set(-8.8, 3.0, 2.6);
  made.add(shipped, rejected);

  // The foreman has a stand by the belt; two workers carry what he points at.
  made.add(box(0.9, 1.1, 0.6, flat(0x9a6b42), 3.4, 0.55, -1.2), box(0.7, 0.04, 0.5, flat(0xf7f5ed), 3.4, 1.12, -1.2));
  const staff = [
    { figure: person(0xf2c14e, 0xffffff), rest: new THREE.Vector3(3.4, 0, -0.4), name: "FOREMAN" },
    { figure: person(0x4dabf7, HAZARD), rest: new THREE.Vector3(-1.5, 0, -1.9), name: "" },
    { figure: person(0x69db7c, HAZARD), rest: new THREE.Vector3(-6.5, 0, -1.9), name: "" },
  ];
  for (const one of staff) {
    one.figure.position.copy(one.rest);
    one.goal = one.rest.clone();
    made.add(one.figure);
    if (one.name) {
      const tag = makeLabel([{ text: one.name, font: `700 26px ${MONO}`, color: css(HAZARD) }], { scale: 0.8 });
      tag.position.y = 2.75;
      one.figure.add(tag);
    }
  }

  // Steam: a small pool of puffs, reused.
  const puffs = [];
  for (let puff = 0; puff < PUFFS; puff += 1) {
    const mesh = blob(0.5, new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0, depthWrite: false }));
    mesh.visible = false;
    puffs.push({ mesh, life: 0 });
    made.add(mesh);
  }
  const chimneys = [-1, 1].map((side) => new THREE.Vector3(side * (width / 2 - 1.2), 8.8, depth / 2 - 1.0));

  const crates = new Map(); // run id -> { group, label, target, text, job }
  let state = null;
  let drawn = "";
  let steamOwed = 0;

  function crateFor(job) {
    let crate = crates.get(job.id);
    if (crate) return crate;
    const side = crateSide(job);
    const group = new THREE.Group();
    const colour = teamColour(job.team_id);
    const body = box(side, side, side, flat(colour), 0, side / 2, 0);
    group.add(body, box(side + 0.04, 0.08, side + 0.04, flat(DARK), 0, side * 0.72, 0),
      box(0.08, side + 0.02, side + 0.04, flat(DARK), 0, side / 2, 0));
    const label = makeLabel(crateLines(job), { scale: 0.75 });
    label.position.y = side + 1.25;
    group.add(label);
    body.userData.runId = job.id;
    label.userData.runId = job.id;
    pickable.push(body, label);
    // New work arrives through the intake hatch.
    group.position.set(BELT.from - 0.7, BELT.y, BELT.z);
    made.add(group);
    crate = { group, label, body, side, target: group.position.clone(), text: "" };
    crates.set(job.id, crate);
    return crate;
  }

  function place(job, target, lift = 0) {
    const crate = crateFor(job);
    crate.job = job;
    crate.target.copy(target);
    crate.label.position.y = crate.side + 1.25 + lift;
    const text = JSON.stringify(crateLines(job).map((line) => line.text));
    if (text !== crate.text) {
      crate.text = text;
      drawLabel(crate.label, crateLines(job));
    }
  }

  function set(next) {
    state = next;
    const key = gaugeText(next);
    if (key !== drawn) {
      drawn = key;
      drawGauge(gauge, next);
    }
    alarm.userData.set(next.overloaded);
    const seen = new Set();
    // Waiting: along the belt, the next to start nearest the machines.
    next.queued.forEach((job, place_) => {
      const x = Math.max(BELT.from + 0.6, BELT.to - 0.8 - place_ * 2.1);
      // Neighbours' labels sit at two heights so they do not cover each other.
      place(job, new THREE.Vector3(x, BELT.y, BELT.z), place_ % 2 ? 1.0 : 0);
      seen.add(job.id);
    });
    // Running: quick ones in the express machine, the rest in the presses.
    const bays = [0, 0, 0];
    for (const job of next.running) {
      const quick = job.size === "quick";
      const index = quick ? 0 : bays[1] <= bays[2] ? 1 : 2;
      const at = bayOf(index).add(new THREE.Vector3(0, bays[index] * 1.1, 0));
      bays[index] += 1;
      place(job, at);
      crates.get(job.id).machine = index;
      seen.add(job.id);
    }
    // Just finished: stacked on the pallet, or tipped in the bin.
    let done = 0;
    let bad = 0;
    for (const job of next.recent) {
      const good = job.status === "done" && job.exit_code === 0;
      const slot = good ? done++ : bad++;
      const base = good ? new THREE.Vector3(-5.6, 0.2, 2.2) : new THREE.Vector3(-9.4, 1.05, 2.3);
      place(job, base.add(new THREE.Vector3((slot % 3) * 1.0, Math.floor(slot / 3) * 0.9, (slot % 2) * 0.5)));
      seen.add(job.id);
    }
    for (const [id, crate] of crates) {
      if (seen.has(id)) continue;
      made.remove(crate.group);
      for (const mesh of [crate.body, crate.label]) {
        const at = pickable.indexOf(mesh);
        if (at >= 0) pickable.splice(at, 1);
      }
      crates.delete(id);
    }
    made.userData.working = machines.map((_, index) => bays[index] > 0);
  }

  function walk(one, dt, time) {
    const to = one.goal.clone().sub(one.figure.position).setY(0);
    const distance = to.length();
    if (distance < 0.05) {
      one.figure.position.y = 0;
      return;
    }
    const step = Math.min(distance, WALK * dt);
    one.figure.position.addScaledVector(to.normalize(), step);
    one.figure.position.y = Math.abs(Math.sin(time * 9)) * 0.06;
    one.figure.rotation.y = Math.atan2(to.x, to.z);
  }

  function tick(dt, time) {
    if (!state) return;
    const load = state.load;
    const colour = state.overloaded ? RED : load >= 0.7 ? AMBER : GREEN;
    // Crates travel; whoever is free walks beside one that is on the move.
    const moving = [];
    for (const crate of crates.values()) {
      const to = crate.target.clone().sub(crate.group.position);
      const distance = to.length();
      if (distance < 0.02 || reducedMotion) {
        crate.group.position.copy(crate.target);
        continue;
      }
      crate.group.position.addScaledVector(to.normalize(), Math.min(distance, CARRY * dt));
      if (crate.job.status !== "queued") moving.push(crate);
    }
    const [foreman, ...workers] = staff;
    workers.forEach((worker, index) => {
      const carrying = moving[index];
      worker.goal = carrying
        ? carrying.group.position.clone().setY(0).add(new THREE.Vector3(0, 0, -1.0))
        : worker.rest.clone();
    });
    // The foreman stands by whichever machine most recently took a run, else at his stand.
    const latest = state.running[state.running.length - 1];
    const busy = latest && crates.get(latest.id);
    foreman.goal = busy
      ? bayOf(busy.machine ?? 0).setY(0).add(new THREE.Vector3(-2.3, 0, -1.6))
      : foreman.rest.clone();
    if (!reducedMotion) for (const one of staff) walk(one, dt, time);

    // The belt creeps while anything waits; machines work while they hold a run.
    const creeping = state.queued.length > 0 && !reducedMotion ? time * 0.8 : 0;
    const beltLength_ = BELT.to - BELT.from;
    slats.forEach((slat, index) => {
      slat.position.x = BELT.from + ((index / slats.length) * beltLength_ + creeping) % beltLength_;
    });
    machines.forEach((one, index) => {
      const working = made.userData.working?.[index];
      const { piston, rod, lamp } = one.userData;
      const stroke = working && !reducedMotion ? Math.abs(Math.sin(time * (3 + load * 5) + index)) * 0.7 : 0;
      piston.position.y = 2.9 - stroke;
      rod.position.y = 3.2 - stroke / 2;
      lamp.material.color.setHex(working ? colour : 0x3a4050);
      lamp.material.emissive.setHex(working ? colour : 0x000000);
      lamp.material.emissiveIntensity = working ? 1.4 + Math.sin(time * 6) * 0.5 : 0;
    });
    alarm.userData.tick(time, reducedMotion);

    // Steam: a wisp when the machine is nearly full, clouds when it is overworked.
    const rate = reducedMotion ? 0 : state.overloaded ? 9 : load >= 0.7 ? 1.5 + (load - 0.7) * 8 : 0;
    steamOwed += rate * dt;
    const sources = [...chimneys];
    machines.forEach((one, index) => {
      if (made.userData.working?.[index] && state.overloaded) {
        const vent = one.userData.vent.clone().applyAxisAngle(THREE.Object3D.DEFAULT_UP, one.rotation.y);
        sources.push(vent.add(one.position));
      }
    });
    for (const puff of puffs) {
      if (puff.life <= 0 && steamOwed >= 1) {
        steamOwed -= 1;
        const from = sources[Math.floor(Math.random() * sources.length)];
        puff.mesh.position.copy(from);
        puff.drift = new THREE.Vector3((Math.random() - 0.5) * 0.6, 1.4 + Math.random() * 0.8, (Math.random() - 0.5) * 0.6);
        puff.life = 1;
        puff.mesh.visible = true;
      }
      if (puff.life <= 0) continue;
      puff.life -= dt / 2.6;
      puff.mesh.position.addScaledVector(puff.drift, dt);
      puff.mesh.scale.setScalar(0.6 + (1 - puff.life) * 2.0);
      puff.mesh.material.opacity = Math.max(0, puff.life) * (state.overloaded ? 0.75 : 0.45);
      if (puff.life <= 0) puff.mesh.visible = false;
    }
    steamOwed = Math.min(steamOwed, 3);
  }

  made.userData = {
    set,
    tick,
    working: [false, false, false],
    crateAt: (id) => crates.get(id)?.group.getWorldPosition(new THREE.Vector3()).toArray() ?? null,
    steaming: () => puffs.filter((puff) => puff.life > 0).length,
    foremanAt: () => staff[0].figure.getWorldPosition(new THREE.Vector3()).toArray(),
  };
  return made;
}
