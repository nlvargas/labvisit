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
