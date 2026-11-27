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

  function showPreview(file) {
    if (preview.src) URL.revokeObjectURL(preview.src);
    preview.hidden = true;
    preview.removeAttribute("src");
    if (!file || !file.type.startsWith("image/")) return;
    preview.onload = () => { preview.hidden = false; };
    preview.onerror = () => { preview.hidden = true; };
    preview.src = URL.createObjectURL(file);
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function reset(message) {
    prepared = null;
    zone.classList.remove("has-file");
    filename.textContent = "";
    showPreview(null);
    button.textContent = buttonLabel;
    button.disabled = false;
    waiting = false;
    showError(message);
  }

  function start(file) {
    if (!file) return;
    showError("");
    if (file.type && !TYPES.test(file.type)) return reset("Sube una foto (JPG, PNG, HEIC) o un PDF.");
    filename.textContent = file.name;
    showPreview(file);
    zone.classList.add("has-file");
    prepared = shrink(file);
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
    if (!prepared) return;
    event.preventDefault();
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

  input.addEventListener("change", () => start(input.files[0]));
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
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    start(file);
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
