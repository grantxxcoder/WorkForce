// How an agent looks, in the 3D office, on its tile and in the Studio alike. The look
// comes from the role, so everyone doing the same job looks the same wherever you see
// them. Each workspace may change any role's look in the Studio; what is not changed
// stays as worked out from the role's name.
export const SHIRTS = ["#ff6b6b", "#4dabf7", "#ffd43b", "#69db7c", "#da77f2", "#ff922b", "#38d9a9", "#f783ac", "#a9e34b", "#748ffc"];
export const HAIR_COLOURS = ["#2b2118", "#5a3a22", "#8a5a2b", "#c9a227", "#3a3f4b", "#7a2f2f"];
export const HAIR_STYLES = ["short", "parting", "bun", "long", "spiky"];
export const SKIN_TONES = ["#f6d7b8", "#f0c8a0", "#d9a77a", "#b07a4f", "#7d5236", "#4e3324"];
export const SKIN = SKIN_TONES[1];
export const HATS = ["none", "cap", "beanie", "headset"];
// These wear a cap in the office, so no hair shows and no other hat is put on.
export const HATTED = ["captain", "coach"];

let custom = {}; // role -> the parts of its look the workspace has changed

/** The workspace's changes to roles' looks, as the server gives them. */
export function setLooks(changed) {
  custom = changed && typeof changed === "object" ? changed : {};
}

/** Something that changes whenever the looks do, for knowing when to redraw. */
export const looksKey = () => JSON.stringify(custom);

function hashOf(text) {
  let hash = 7;
  for (const char of String(text)) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash;
}

/** The look worked out from the role's name alone, before any change. */
export function defaultLook(role) {
  const hash = hashOf(role || "");
  return {
    shirt: SHIRTS[hash % SHIRTS.length],
    hair: HAIR_COLOURS[(hash >>> 8) % HAIR_COLOURS.length],
    style: HAIR_STYLES[(hash >>> 4) % HAIR_STYLES.length],
    skin: SKIN,
    hat: "none",
    glasses: false,
  };
}

/** Everyone with this role: shirt, hair, skin, hat and glasses. Colours are "#rrggbb". */
export function lookOf(role) {
  return { ...defaultLook(role), ...(custom[role] || {}) };
}

/** A "#rrggbb" colour as the number three.js takes. */
export const asNumber = (colour) => parseInt(colour.slice(1), 16);
