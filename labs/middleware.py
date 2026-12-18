from django.conf import settings
from django.http import HttpResponsePermanentRedirect
from django.http.request import split_domain_port, validate_host
from django.urls import get_script_prefix, set_script_prefix

from .models import Lab

# Paths that stay on the old address instead of moving to the path-based one: assets, the tracking pixel
# in emails already sent, the WhatsApp webhook and the admin.
NOT_MOVED = ("/static/", "/media/", "/track/", "/whatsapp/", "/admin/")


def lab_slug_from_host(host, suffixes):
    host = host.split(":")[0].lower().removeprefix("www.")
    for suffix in suffixes:
        if host.endswith(suffix) and len(host) > len(suffix):
            return host[: -len(suffix)]
    return None


class LabMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    """Finds the lab from the subdomain (hvi.lab.compile.cl) or, behind the itinera.compile.cl proxy, from the
    first part of the path (itinera.compile.cl/hvi/...). In the second case the rest of the app sees the path
    without the slug, and every reversed URL gets it back as a prefix."""

    def __call__(self, request):
        host_slug = lab_slug_from_host(request.get_host(), settings.LAB_HOST_SUFFIXES)
        request.path_based = host_slug is not None and host_slug == settings.LAB_PATH_HOST_SLUG
        if request.path_based:
            return self._by_path(request)
        slug = host_slug or settings.DEFAULT_LAB_SLUG
        request.lab = Lab.objects.filter(slug=slug, is_active=True).first() if slug else None
        if (request.lab and host_slug and settings.LAB_PATH_BASE and request.method in ("GET", "HEAD")
                and not request.path.startswith(NOT_MOVED)):
            return HttpResponsePermanentRedirect(f"{settings.LAB_PATH_BASE}/{request.lab.slug}{request.get_full_path()}")
        return self.get_response(request)

    def _by_path(self, request):
        first, _, rest = request.path_info.lstrip("/").partition("/")
        request.lab = Lab.objects.filter(slug=first, is_active=True).first() if first else None
        if request.lab is None:
            return self.get_response(request)
        previous = get_script_prefix()
        request.path_info = "/" + rest
        request.META["SCRIPT_NAME"] = f"/{request.lab.slug}"
        set_script_prefix(f"/{request.lab.slug}/")
        try:
            return self.get_response(request)
        finally:
            set_script_prefix(previous)


class StripWwwMiddleware:
    """Sends www.<host> to <host> so each lab has a single address."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host = request.META.get("HTTP_HOST", "")
        if host.lower().startswith("www."):
            bare = host[4:]
            domain, _ = split_domain_port(bare)
            if domain and validate_host(domain, settings.ALLOWED_HOSTS):
                return HttpResponsePermanentRedirect(f"{request.scheme}://{bare}{request.get_full_path()}")
        return self.get_response(request)
