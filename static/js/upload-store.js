// Keeps the order's file in IndexedDB between the upload page and step 2, so the patient doesn't wait for the
// upload to finish before moving on. Every call resolves to null/false when IndexedDB isn't usable.
window.uploadStore = (() => {
  const open = () => new Promise((resolve) => {
    try {
      const req = indexedDB.open("itinera-uploads", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("files");
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
  const run = async (mode, fn) => {
    const db = await open();
    if (!db) return null;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("files", mode);
        const req = fn(tx.objectStore("files"));
        tx.oncomplete = () => resolve(mode === "readonly" ? req.result ?? null : true);
        tx.onerror = tx.onabort = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
  };
  return {
    put: (key, file) => run("readwrite", (s) => s.put({ file, name: file.name, type: file.type }, key)),
    get: (key) => run("readonly", (s) => s.get(key)),
    remove: (key) => run("readwrite", (s) => s.delete(key)),
  };
})();
