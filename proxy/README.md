# itinera.compile.cl/<negocio>

Un Worker de Cloudflare en `itinera.compile.cl/*` deja el sitio estático (inicio, `/email`, `/img`) en
Cloudflare Pages y manda todo lo demás a la app en `app.lab.compile.cl`. La app toma el negocio de la primera
parte de la ruta (`/lavadoadomicilio/...`) y arma todos los links con ese prefijo.

## Puesta en marcha

1. Deploy de la app como siempre (`./deploy.sh`).
2. El Worker ya está publicado como `itinera-proxy` en Cloudflare, con la ruta `itinera.compile.cl/*` en modo
   "fail open" (si el Worker falla, el sitio sigue cargando). Para cambiarlo: `cd proxy && npx wrangler deploy`,
   o editar el código en el panel de Cloudflare.
3. Revisa que `https://itinera.compile.cl/` siga mostrando el sitio y que `https://itinera.compile.cl/demo/`
   abra la demo y deje reservar.
4. En `production.env.json`:
   - agrega `https://itinera.compile.cl` a `CSRF_TRUSTED_ORIGINS`;
   - `LAB_URL_TEMPLATE`: `https://itinera.compile.cl/{slug}` (links de WhatsApp y correos);
   - `LAB_PATH_BASE`: `https://itinera.compile.cl` (las páginas de `<slug>.lab.compile.cl` redirigen al
     formato nuevo; el webhook de WhatsApp, `/track/` y `/static/` siguen funcionando donde estaban).
5. `./deploy.sh` de nuevo para subir esos valores.

Si una ruta del sitio estático nueva no carga, agrégala a `SITE` en `worker.js`. Los nombres de negocio que
chocan con el sitio o con la app están en `RESERVED_SLUGS` (`labs/models.py`).
