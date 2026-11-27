// Small motion layer for the patient booking pages. Everything here is optional:
// without JS, or with reduced motion, the pages work and look the same minus the movement.
(() => {
  const ease = "cubic-bezier(.2, .8, .2, 1)";
  const replay = (el, cls) => { el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls); };

  // Exams found in the order appear one after another.
  const lines = document.querySelector("#lines .lines");
  if (lines) {
    lines.querySelectorAll(".line").forEach((line, i) => line.style.setProperty("--d", `${Math.min(i * 50, 400)}ms`));
    lines.classList.add("stagger");
  }

  // A line that wasn't there before the swap (exam just added) slides in on its own.
  let knownLines = null;
  document.addEventListener("htmx:beforeSwap", (e) => {
    if (e.detail.target.id === "lines") knownLines = new Set([...document.querySelectorAll("#lines .line[id]")].map((l) => l.id));
  });
  document.addEventListener("htmx:afterSwap", () => {
    if (!knownLines) return;
    document.querySelectorAll("#lines .line[id]").forEach((l) => { if (!knownLines.has(l.id)) l.classList.add("is-new"); });
    knownLines = null;
  });

  // The total settles into its new value instead of jumping.
  const totalCell = () => document.querySelector("#price tfoot tr:last-child .num");
  let lastTotal = totalCell()?.textContent;
  document.addEventListener("htmx:afterSettle", () => {
    const cell = totalCell();
    if (!cell) return;
    if (lastTotal !== undefined && cell.textContent !== lastTotal) replay(cell, "total-changed");
    lastTotal = cell.textContent;
    updateDock();
  });

  // Phone-only bar with the total and the next step while the price card is off screen.
  const dock = document.querySelector("[data-dock]");
  const priceCard = document.getElementById("price")?.closest("section");
  let priceBelow = false;
  function updateDock() {
    const price = document.getElementById("price");
    if (!dock || !price) return;
    const go = price.querySelector("a.btn.primary");
    const cell = totalCell();
    dock.querySelector("[data-dock-total]").textContent = cell ? cell.textContent : "";
    dock.classList.toggle("is-on", priceBelow && !!go);
  }
  if (dock && priceCard && "IntersectionObserver" in window) {
    dock.hidden = false;
    new IntersectionObserver(([entry]) => {
      priceBelow = !entry.isIntersecting && entry.boundingClientRect.top > 0;
      updateDock();
    }).observe(priceCard);
  }

  // Right after booking, the card arrives first and its contents settle in after it.
  const booking = document.querySelector("#booking[data-booked]");
  if (booking && location.hash === "#booking") {
    [...booking.children].forEach((child, i) => child.style.setProperty("--d", `${Math.min(i * 60, 480)}ms`));
    booking.classList.add("just-booked");
    history.replaceState(null, "", location.pathname + location.search);
  }

  window.labMotion = { ease, replay };
})();
