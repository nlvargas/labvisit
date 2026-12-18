// itinera.compile.cl: pages of the static site go to Cloudflare Pages as before; any other path is a
// business (itinera.compile.cl/<slug>/...) or an app asset (/static/...) and goes to the booking app, which
// reads the business from the first part of the path.
const SITE = new Set([
  "", "index", "index.html", "email", "img", "favicon.svg", "favicon.ico", "robots.txt", "sitemap.xml",
  "404", "404.html",
]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (SITE.has(url.pathname.split("/")[1])) {
      return fetch(request);
    }
    const app = new URL(env.APP_ORIGIN || "https://app.lab.compile.cl");
    const headers = new Headers(request.headers);
    headers.delete("host");
    headers.set("X-Forwarded-For", request.headers.get("CF-Connecting-IP") || "");
    const response = await fetch(new URL(url.pathname + url.search, app), {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
      redirect: "manual",
    });
    const location = response.headers.get("Location");
    if (location && location.startsWith(app.origin)) {
      const moved = new Response(response.body, response);
      moved.headers.set("Location", url.origin + location.slice(app.origin.length));
      return moved;
    }
    return response;
  },
};
