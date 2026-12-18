document.querySelectorAll("[data-pay]").forEach((form) => {
  const label = form.querySelector("[data-pay-label]");
  form.querySelectorAll("input[name=amount]").forEach((radio) => {
    radio.addEventListener("change", () => { label.textContent = radio.dataset.label; });
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    label.textContent = "Procesando pago…";
    setTimeout(() => form.submit(), 1200);
  });
});
