// Small building blocks shared by everything drawn in the office.
import * as THREE from "three";

export const MONO = 'ui-monospace, "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace';
export const css = (value) => `#${value.toString(16).padStart(6, "0")}`;

/** A flat-shaded material: the low-poly look. */
export const flat = (color, extra = {}) =>
  new THREE.MeshStandardMaterial({ color, flatShading: true, roughness: 0.85, ...extra });

/** A material that looks lit from within. */
export const glow = (color, intensity = 0.9) =>
  flat(color, { emissive: color, emissiveIntensity: intensity });

export function box(width, height, depth, material, x = 0, y = 0, z = 0) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(width, height, depth), material);
  mesh.position.set(x, y, z);
  return mesh;
}

export function cylinder(radiusTop, radiusBottom, height, material, x = 0, y = 0, z = 0, sides = 8) {
  const geometry = new THREE.CylinderGeometry(radiusTop, radiusBottom, height, sides);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.position.set(x, y, z);
  return mesh;
}

export function blob(radius, material, x = 0, y = 0, z = 0) {
  const mesh = new THREE.Mesh(new THREE.IcosahedronGeometry(radius, 0), material);
  mesh.position.set(x, y, z);
  return mesh;
}

/** A flat panel you can draw on with a 2D canvas, such as a sign or a whiteboard. */
export function canvasPanel(width, height, pixelsPerUnit = 200) {
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(width * pixelsPerUnit);
  canvas.height = Math.round(height * pixelsPerUnit);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry(width, height),
    new THREE.MeshBasicMaterial({ map: texture, transparent: true }),
  );
  return { mesh, canvas, ctx: canvas.getContext("2d"), texture };
}

/** A text label that always faces the camera. `lines` is [{text, font, color, glow}]. */
export function makeLabel(lines, { background = "rgba(10,12,20,0.82)", scale = 1 } = {}) {
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false }));
  sprite.renderOrder = 10;
  sprite.userData.scale = scale;
  drawLabel(sprite, lines, background);
  return sprite;
}

export function drawLabel(sprite, lines, background = "rgba(10,12,20,0.82)") {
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

/** Break text into lines no wider than `maxWidth` in the context's current font. */
export function wrapLines(ctx, text, maxWidth, maxLines) {
  const lines = [];
  let line = "";
  for (const word of text.split(/\s+/)) {
    const candidate = `${line} ${word}`.trim();
    if (line && ctx.measureText(candidate).width > maxWidth) {
      lines.push(line);
      line = word;
    } else {
      line = candidate;
    }
  }
  if (line) lines.push(line);
  if (lines.length > maxLines) {
    lines.length = maxLines;
    lines[maxLines - 1] = `${lines[maxLines - 1].replace(/.{3}$/, "")}...`;
  }
  return lines;
}
