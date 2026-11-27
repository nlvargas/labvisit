const MAX_SIDE = 2000;
const SHRINK_ABOVE_BYTES = 1_500_000;

async function shrink(file) {
  if (!file.type.startsWith("image/")) return file;
  let bitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return file;
  }
  const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  if (scale === 1 && file.size <= SHRINK_ABOVE_BYTES) return file;
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  if (!blob || blob.size >= file.size) return file;
  const name = file.name.replace(/\.[^.]+$/, "") + ".jpg";
  return new File([blob], name, { type: "image/jpeg" });
}

const MAX_BYTES = 10 * 1024 * 1024;
const MAX_PAGES = 5;
const PAGE_WIDTH = 1600;

// Several photos of a multi-page order travel as one tall image, pages one under the other.
async function stitch(images) {
  const bitmaps = await Promise.all(images.map((f) => createImageBitmap(f, { imageOrientation: "from-image" })));
  const width = Math.min(PAGE_WIDTH, Math.max(...bitmaps.map((b) => b.width)));
  const heights = bitmaps.map((b) => Math.round((b.height * width) / b.width));
  const gap = 24;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = heights.reduce((a, h) => a + h, 0) + gap * (bitmaps.length - 1);
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  let y = 0;
  bitmaps.forEach((b, i) => { ctx.drawImage(b, 0, y, width, heights[i]); y += heights[i] + gap; });
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  if (!blob) throw new Error("No pudimos juntar las fotos. Prueba subiendo una sola.");
  return new File([blob], "orden-paginas.jpg", { type: "image/jpeg" });
}
const TYPES = /^(image\/(jpeg|png|heic|heif|webp)|application\/pdf)$/;

document.querySelectorAll("[data-dropzone]").forEach((zone) => {
  const form = zone.closest("form");
  const input = zone.querySelector("input[type=file]");
  const filename = zone.querySelector("[data-filename]");
  const preview = zone.querySelector("[data-preview]");
  const button = form.querySelector("[data-submit]");
  const error = form.querySelector("[data-error]");
  const buttonLabel = button.textContent;
  const csrf = () => form.querySelector("[name=csrfmiddlewaretoken]").value;
  let prepared = null;
  let waiting = false;

  const camera = document.querySelector("[data-camera]");
  const pagesBox = zone.querySelector("[data-pages]");
  const addPage = form.querySelector("[data-add-page]");
  let files = [];
  input.required = false; // JS checks it, so the camera button can fill the order too

  function showPreview() {
    if (preview.src) URL.revokeObjectURL(preview.src);
    preview.hidden = true;
    preview.removeAttribute("src");
    pagesBox.querySelectorAll("img").forEach((img) => URL.revokeObjectURL(img.src));
    pagesBox.innerHTML = "";
    pagesBox.hidden = files.length < 2;
    if (files.length === 1 && files[0].type.startsWith("image/")) {
      preview.onload = () => { preview.hidden = false; };
      preview.onerror = () => { preview.hidden = true; };
      preview.src = URL.createObjectURL(files[0]);
    } else if (files.length > 1) {
      files.forEach((file, i) => {
        const img = document.createElement("img");
        img.alt = `Página ${i + 1}`;
        img.src = URL.createObjectURL(file);
        pagesBox.appendChild(img);
      });
    }
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function render() {
    const images = files.length && files.every((f) => f.type.startsWith("image/"));
    zone.classList.toggle("has-file", files.length > 0);
    filename.textContent = files.length > 1 ? `${files.length} páginas` : files[0]?.name || "";
    if (addPage) addPage.hidden = !(images && files.length < MAX_PAGES);
    showPreview();
    prepared = files.length ? (files.length > 1 ? stitch(files) : shrink(files[0])) : null;
    prepared?.catch(() => {}); // a failure is reported when the patient submits
  }

  function reset(message) {
    files = [];
    render();
    button.textContent = buttonLabel;
    button.disabled = false;
    waiting = false;
    showError(message);
  }

  function add(list) {
    const chosen = [...list].filter(Boolean);
    if (!chosen.length) return;
    showError("");
    if (chosen.some((f) => f.type && !TYPES.test(f.type))) return showError("Sube una foto (JPG, PNG, HEIC) o un PDF.");
    const pdfs = chosen.filter((f) => f.type === "application/pdf");
    if (pdfs.length) {
      if (chosen.length > 1) return showError("Sube un solo PDF, o una foto de cada página.");
      files = pdfs;
    } else {
      if (files.some((f) => f.type === "application/pdf")) files = [];
      files = files.concat(chosen).slice(0, MAX_PAGES);
    }
    render();
  }

  async function post(url, body) {
    body.append("csrfmiddlewaretoken", csrf());
    const response = await fetch(url, { method: "POST", body, headers: { Accept: "application/json" } });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "No pudimos subir el archivo. Intenta de nuevo.");
    return data;
  }

  // Fast path: create the order, keep the file in the browser and let step 2 upload it while the patient types.
  async function createThenUpload(file) {
    if (!window.uploadStore || !form.dataset.startUpload) return null;
    const order = await post(form.dataset.startUpload, new FormData());
    const saved = await uploadStore.put(order.id, file);
    if (!saved) {
      // No room in the browser: upload to the order we just made, then move on.
      button.textContent = "Subiendo tu orden…";
      const body = new FormData();
      body.append("file", file);
      await post(order.upload, body);
    }
    return order.url;
  }

  async function uploadNow(file) {
    const body = new FormData();
    body.append("file", file);
    return (await post(form.action || window.location.href, body)).url;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!prepared) return showError("Elige la foto o el PDF de tu orden.");
    if (waiting) return;
    waiting = true;
    button.disabled = true;
    button.textContent = "Preparando tu orden…";
    try {
      const file = await prepared;
      if (file.size > MAX_BYTES) return reset("El archivo es muy grande. El máximo es 10 MB.");
      let url = null;
      try {
        url = await createThenUpload(file);
      } catch {
        url = null;
      }
      if (!url) {
        button.textContent = "Subiendo tu orden…";
        url = await uploadNow(file);
      }
      window.location.href = url;
    } catch (err) {
      reset(err.message);
    }
  });

  input.addEventListener("change", () => { add(input.files); input.value = ""; });
  camera?.addEventListener("change", () => { add(camera.files); camera.value = ""; });
  addPage?.addEventListener("click", () => input.click());
  ["dragenter", "dragover"].forEach((type) =>
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.add("is-dragging");
    })
  );
  ["dragleave", "drop"].forEach((type) =>
    zone.addEventListener(type, () => zone.classList.remove("is-dragging"))
  );
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    add(event.dataTransfer.files);
  });
  window.addEventListener("pageshow", () => {
    waiting = false;
    button.disabled = false;
    button.textContent = buttonLabel;
  });
});

["dragover", "drop"].forEach((type) =>
  window.addEventListener(type, (event) => {
    if (!event.target.closest?.("[data-dropzone]")) event.preventDefault();
  })
);
