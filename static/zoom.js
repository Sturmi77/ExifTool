// Vorschaubild zoomen (Mausrad, zur Mausposition) und verschieben (Ziehen).
function createZoom(box, img, resetButton, onZoomIn) {
  const MAX = 8;
  let scale = 1;
  let x = 0;
  let y = 0;
  let drag = null;

  function render() {
    // Bild nicht aus dem sichtbaren Bereich schieben.
    x = Math.min(0, Math.max(box.clientWidth * (1 - scale), x));
    y = Math.min(0, Math.max(box.clientHeight * (1 - scale), y));
    img.style.transform = scale === 1 ? "" : `translate(${x}px, ${y}px) scale(${scale})`;
    box.classList.toggle("zoomed", scale > 1);
    resetButton.textContent = `Zoom ${Math.round(scale * 100)} %`;
    resetButton.disabled = scale === 1;
  }

  function reset() {
    scale = 1;
    x = y = 0;
    render();
  }

  box.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = box.getBoundingClientRect();
    const px = event.clientX - rect.left - box.clientLeft;
    const py = event.clientY - rect.top - box.clientTop;
    const next = Math.min(MAX, Math.max(1, scale * Math.exp(-event.deltaY * 0.0015)));
    x = px - ((px - x) * next) / scale;
    y = py - ((py - y) * next) / scale;
    scale = next < 1.01 ? 1 : next;
    render();
    if (scale > 1) onZoomIn();
  }, { passive: false });

  box.addEventListener("pointerdown", (event) => {
    if (scale === 1 || event.button !== 0) return;
    drag = { x: event.clientX - x, y: event.clientY - y };
    box.setPointerCapture(event.pointerId);
  });
  box.addEventListener("pointermove", (event) => {
    if (!drag) return;
    x = event.clientX - drag.x;
    y = event.clientY - drag.y;
    render();
  });
  for (const type of ["pointerup", "pointercancel"]) {
    box.addEventListener(type, () => { drag = null; });
  }
  box.addEventListener("dblclick", reset);
  resetButton.addEventListener("click", reset);
  return { reset };
}
