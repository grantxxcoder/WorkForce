// The menu and the Actions sheet can be made wider: drag their right-hand edge, or
// double-click it to go back to the usual width. Each remembers its width.
const NARROWEST = 260;
const PANELS = ["side", "admin"];

function widest() {
  return Math.max(NARROWEST, innerWidth - 24);
}

function remembered(id) {
  try {
    return Number(localStorage.getItem(`workforce.width.${id}`)) || 0;
  } catch {
    return 0;
  }
}

function remember(id, width) {
  try {
    width ? localStorage.setItem(`workforce.width.${id}`, String(width)) : localStorage.removeItem(`workforce.width.${id}`);
  } catch {
    // This page only.
  }
}

for (const id of PANELS) {
  const panel = document.getElementById(id);
  if (!panel) continue;
  // The grip stands on the panel's right-hand edge, outside its scrolling contents.
  const grip = document.createElement("div");
  grip.className = "grip";
  grip.setAttribute("role", "separator");
  grip.setAttribute("aria-orientation", "vertical");
  grip.setAttribute("aria-label", "Drag to make this panel wider or narrower");
  grip.tabIndex = 0;
  document.body.append(grip);

  const apply = (width) => {
    panel.style.width = width ? `${Math.min(Math.max(width, NARROWEST), widest())}px` : "";
    place();
  };
  const place = () => {
    const shown = !panel.hidden && getComputedStyle(panel).display !== "none";
    grip.hidden = !shown;
    if (!shown) return;
    const box = panel.getBoundingClientRect();
    grip.style.left = `${box.right - 5}px`;
    grip.style.top = `${box.top}px`;
    grip.style.height = `${box.height}px`;
  };

  apply(remembered(id));
  new MutationObserver(place).observe(panel, { attributes: true, attributeFilter: ["hidden", "style"] });
  new ResizeObserver(place).observe(panel);
  addEventListener("resize", () => apply(remembered(id)));

  grip.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    const left = panel.getBoundingClientRect().left;
    const move = (moved) => apply(moved.clientX - left);
    const stop = () => {
      grip.removeEventListener("pointermove", move);
      remember(id, panel.getBoundingClientRect().width);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", stop, { once: true });
    grip.addEventListener("pointercancel", stop, { once: true });
  });
  grip.addEventListener("dblclick", () => {
    remember(id, 0);
    apply(0);
  });
  // From the keyboard: arrows make it narrower or wider.
  grip.addEventListener("keydown", (event) => {
    const step = event.key === "ArrowRight" ? 40 : event.key === "ArrowLeft" ? -40 : 0;
    if (!step) return;
    event.preventDefault();
    apply(panel.getBoundingClientRect().width + step);
    remember(id, panel.getBoundingClientRect().width);
  });
}
