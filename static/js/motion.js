// Small motion layer for the patient booking pages. Everything here is optional:
// without JS, or with reduced motion, the pages work and look the same minus the movement.
(() => {
  const ease = "cubic-bezier(.2, .8, .2, 1)";
  const replay = (el, cls) => { el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls); };

  // Exams found in the order appear one after another.
  const lines = document.querySelector("#lines .lines:not(.service-menu)");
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

  // Ticking a box answers at once: the line, the count and the totals change before the server replies,
  // and the server's version replaces them a moment later (same state, so nothing visibly jumps).
  const clp = (n) => "$" + Math.round(n).toLocaleString("es-CL").replace(/,/g, ".");
  document.addEventListener("click", (e) => {
    const button = e.target.closest("#lines .check");
    if (!button) return;
    const line = button.closest(".line");
    const on = !line.classList.contains("is-on");
    line.classList.toggle("is-on", on);
    line.classList.toggle("is-off", !on);
    line.classList.remove("is-ask");
    button.setAttribute("aria-pressed", String(on));
    const action = button.querySelector(".action");
    if (action) action.textContent = on ? "Quitar" : button.dataset.off || "Incluir";
    line.querySelector(".source")?.remove();
    const chosen = [...document.querySelectorAll("#lines .line.is-on")];
    const count = document.querySelector("#lines .lines-hint .count");
    const total = document.querySelectorAll("#lines .line.is-on, #lines .line.is-off, #lines .line.is-ask").length;
    if (count) count.textContent = `${chosen.length} de ${total} seleccionado${chosen.length === 1 ? "" : "s"}`;
    const price = document.getElementById("price");
    if (!price || !price.dataset.visit || chosen.some((l) => !l.dataset.price)) return;
    const exams = chosen.reduce((sum, l) => sum + Number(l.dataset.price), 0);
    const examsCell = price.querySelector("[data-exams-total]");
    const label = price.querySelector("[data-exams-label]");
    const totalCell = price.querySelector("tfoot tr:last-child .num");
    if (examsCell) examsCell.textContent = clp(exams);
    if (label) label.textContent = chosen.length === 1 ? `1 ${price.dataset.item}` : `${chosen.length} ${price.dataset.items}`;
    if (totalCell) {
      totalCell.textContent = clp(exams + Number(price.dataset.visit) - Number(price.dataset.discount || 0));
      replay(totalCell, "total-changed");
      lastTotal = totalCell.textContent;
    }
    updateDock();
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

  // Order photo opens full screen; a tap or Escape closes it, quicker than it opened.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("[data-lightbox]");
    if (!link) return;
    e.preventDefault();
    const box = document.createElement("div");
    box.className = "lightbox";
    box.innerHTML = `<img src="${link.querySelector("img")?.src || link.href}" alt="Tu orden médica">`;
    const close = () => {
      document.removeEventListener("keydown", onKey);
      box.classList.add("is-closing");
      setTimeout(() => box.remove(), 120);
      link.focus();
    };
    const onKey = (ev) => { if (ev.key === "Escape") close(); };
    box.addEventListener("click", close);
    document.addEventListener("keydown", onKey);
    document.body.appendChild(box);
  });

  window.labMotion = { ease, replay };
})();
