// The About (i) button: opens and closes the small About panel.
const button = document.getElementById("about-btn");
const panel = document.getElementById("about");
const closeButton = document.getElementById("about-close");

function setOpen(open, returnFocus = true) {
  panel.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
  if (open) closeButton.focus();
  else if (returnFocus) button.focus();
}

button.addEventListener("click", () => setOpen(panel.hidden));
closeButton.addEventListener("click", () => setOpen(false));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !panel.hidden) setOpen(false);
});

document.addEventListener("pointerdown", (event) => {
  if (panel.hidden) return;
  if (panel.contains(event.target) || button.contains(event.target)) return;
  setOpen(false);
});
