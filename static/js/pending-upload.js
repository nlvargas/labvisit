// Step 2 (or 3) of an order created before its file: send the file saved by the upload page.
(async () => {
  const el = document.querySelector("[data-pending-upload]");
  if (!el || !window.uploadStore) return;
  const key = el.dataset.order;
  const saved = await uploadStore.get(key);
  if (!saved || !saved.file) return; // another device or tab; the server gives up after a few minutes
  const token = JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"];
  const file = saved.file instanceof File ? saved.file : new File([saved.file], saved.name, { type: saved.type });
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const body = new FormData();
      body.append("file", file);
      const response = await fetch(el.dataset.url, { method: "POST", body, headers: { "X-CSRFToken": token, Accept: "application/json" } });
      if (response.ok || response.status === 409) {
        await uploadStore.remove(key);
        return;
      }
      if (response.status === 400) {
        await uploadStore.remove(key);
        location.reload(); // the page now asks to add the exams by hand
        return;
      }
    } catch {
      // network hiccup: try again
    }
    await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)));
  }
})();
