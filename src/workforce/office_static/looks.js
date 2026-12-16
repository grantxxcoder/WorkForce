// How an agent looks, in the 3D office and on its tile alike. The look comes from the
// role alone, so everyone doing the same job looks the same wherever you see them.
const SHIRTS = ["#ff6b6b", "#4dabf7", "#ffd43b", "#69db7c", "#da77f2", "#ff922b", "#38d9a9", "#f783ac", "#a9e34b", "#748ffc"];
const HAIR_COLOURS = ["#2b2118", "#5a3a22", "#8a5a2b", "#c9a227", "#3a3f4b", "#7a2f2f"];
export const HAIR_STYLES = ["short", "parting", "bun", "long", "spiky"];
export const SKIN = "#f0c8a0";
// These wear a cap in the office, so no hair shows.
export const HATTED = ["captain", "coach"];

function hashOf(text) {
  let hash = 7;
  for (const char of String(text)) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash;
}

/** The shirt, hair colour and hair style of everyone with this role. Colours are "#rrggbb". */
export function lookOf(role) {
  const hash = hashOf(role || "");
  return {
    shirt: SHIRTS[hash % SHIRTS.length],
    hair: HAIR_COLOURS[(hash >>> 8) % HAIR_COLOURS.length],
    style: HAIR_STYLES[(hash >>> 4) % HAIR_STYLES.length],
  };
}

/** A "#rrggbb" colour as the number three.js takes. */
export const asNumber = (colour) => parseInt(colour.slice(1), 16);
