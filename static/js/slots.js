document.querySelectorAll("[data-slot-picker]").forEach((form) => {
  const tabs = form.querySelector(".day-tabs");
  const groups = form.querySelectorAll("[data-day]");
  const checked = form.querySelector("input[name=slot]:checked");
  if (checked) {
    const day = checked.closest("[data-day]").dataset.day;
    form.querySelector(`input[name=day][value="${day}"]`).checked = true;
  }
  const show = () => {
    const day = form.querySelector("input[name=day]:checked").value;
    groups.forEach((group) => {
      group.hidden = group.dataset.day !== day;
      if (group.hidden) return;
      // The hours of the chosen day come in one after another, capped so long days stay quick.
      group.querySelectorAll(".choice").forEach((c, i) => c.style.setProperty("--d", `${Math.min(i * 25, 250)}ms`));
      group.classList.remove("is-shown");
      void group.offsetWidth;
      group.classList.add("is-shown");
    });
  };
  tabs.hidden = false;
  form.classList.add("tabbed");
  tabs.addEventListener("change", show);
  show();

  // One tap is enough: the button says it's working and can't be pressed twice.
  form.addEventListener("submit", () => {
    const button = form.querySelector("[data-submit]");
    if (!button || !form.checkValidity()) return;
    setTimeout(() => {
      button.disabled = true;
      button.classList.add("is-busy");
      button.innerHTML = '<span class="busy-label"><span class="mini-spinner" aria-hidden="true"></span>Reservando…</span>';
    });
  });
});

// Chile shows "+56 9" in the selector, so the patient types only the last 8 digits.
document.querySelectorAll("[data-phone-country]").forEach((select) => {
  const input = select.parentElement.querySelector("[data-phone-number]");
  if (!input) return;
  const update = () => { input.placeholder = select.value === "56" ? "1234 5678" : "Número"; };
  select.addEventListener("change", () => { update(); input.focus(); });
  update();
});

// The side summary (and, on phones, a line under the hours) shows the total for the hour picked, so a
// discounted hour visibly lowers the price.
(() => {
  const summary = document.querySelector("[data-summary]");
  if (!summary) return;
  const clp = (n) => "$" + Math.round(n).toLocaleString("es-CL").replace(/,/g, ".");
  const exams = Number(summary.dataset.exams || 0);
  const visit = Number(summary.dataset.visit || 0);
  const row = summary.querySelector("[data-discount-row]");
  const discountCell = summary.querySelector("[data-discount]");
  const totalCell = summary.querySelector("[data-total]");
  document.querySelectorAll("[data-slot-picker]").forEach((form) => {
    const line = form.querySelector("[data-slot-total]");
    form.addEventListener("change", (e) => {
      if (e.target.name !== "slot") return;
      const discount = Math.min(Number(e.target.dataset.discount || 0), visit);
      const total = clp(exams + visit - discount);
      row.hidden = !discount;
      discountCell.textContent = "−" + clp(discount);
      if (totalCell.textContent !== total) {
        totalCell.textContent = total;
        window.labMotion?.replay(totalCell, "total-changed");
      }
      if (line) {
        line.hidden = false;
        line.innerHTML = `Total <strong>${total}</strong>` + (discount ? ` <span class="deal-note">con ${clp(discount)} de descuento</span>` : "");
      }
    });
  });
})();
