// Show the isapre list only when Isapre is selected.
const coverageField = document.querySelector("[data-coverage]");
const isapreField = document.querySelector("[data-isapre-field]");
if (coverageField && isapreField) {
  const isapreIds = coverageField.dataset.isapreIds.split(",");
  const select = isapreField.querySelector("select");
  const toggleIsapre = () => {
    const checked = coverageField.querySelector("input:checked");
    const show = Boolean(checked && isapreIds.includes(checked.value));
    isapreField.hidden = !show;
    select.required = show;
  };
  coverageField.addEventListener("change", toggleIsapre);
  toggleIsapre();
}

const form = document.querySelector("[data-details-form]");

if (form) {
  const button = form.querySelector("[data-continue]");
  const hint = form.querySelector("[data-continue-hint]");

  const update = () => {
    const reading = document.querySelector("[data-reading-state]")?.dataset.readingState !== "done";
    const isapreSelect = form.querySelector("select[name=isapre]");
    const needsIsapre = isapreSelect && !isapreSelect.closest("[data-isapre-field]").hidden;
    // Centers with a single coverage, or without home visits, don't show those fields.
    const asksCoverage = Boolean(form.querySelector("input[name=coverage]"));
    const coverage = !asksCoverage || (form.querySelector("input[name=coverage]:checked") && (!needsIsapre || isapreSelect.value));
    const addressInput = form.querySelector("input[name=address]");
    const address = !addressInput || addressInput.value.trim();
    const outOfRange = form.querySelector("[data-out-of-range]");
    const phoneInput = form.querySelector("input[name=contact_phone]");
    const phone = !phoneInput || phoneInput.value.replace(/\D/g, "").length >= 8;
    const nameInput = form.querySelector("input[name=patient_name]");
    const name = !nameInput || nameInput.value.trim().length >= 3;
    const ready = !reading && coverage && address && name && phone && !outOfRange;
    button.disabled = !ready;
    const missing = [!coverage && form.dataset.coverageName, !address && "la dirección"].filter(Boolean);
    if (missing.length) hint.textContent = `Completa ${missing.join(" y ")} para continuar.`;
    else if (!name) hint.textContent = `Completa «${nameInput.labels[0].textContent.trim()}» para continuar.`;
    else if (!phone) hint.textContent = "Déjanos tu teléfono para continuar.";
    else if (outOfRange) hint.textContent = "Elige una dirección dentro de la zona de cobertura.";
    else if (reading) hint.textContent = "Estamos terminando de leer tu orden…";
    hint.hidden = ready;
  };

  form.addEventListener("input", update);
  form.addEventListener("change", update);
  document.body.addEventListener("htmx:afterSettle", update);
  document.addEventListener("address:changed", update);
  update();

  // Cycling status messages while the order is read.
  let i = 0;
  setInterval(() => {
    const text = document.querySelector("[data-cycling]");
    if (!text) return;
    const messages = text.dataset.messages.split("|");
    if (i < messages.length - 1) text.textContent = messages[++i];
  }, 2500);
}

// Chile shows "+56 9" in the selector, so the patient types only the last 8 digits.
document.querySelectorAll("[data-phone-country]").forEach((select) => {
  const input = select.parentElement.querySelector("[data-phone-number]");
  if (!input) return;
  const update = () => { input.placeholder = select.value === "56" ? "1234 5678" : "Número"; };
  select.addEventListener("change", () => { update(); input.focus(); });
  update();
});
