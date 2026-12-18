document.querySelectorAll("[data-pay]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    form.querySelector("[data-pay-label]").textContent = "Procesando pago…";
    setTimeout(() => form.submit(), 1200);
  });
});
