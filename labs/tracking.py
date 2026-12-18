import re
import secrets

from django.conf import settings

from .models import DemoEvent

VISITOR_COOKIE = "itn_v"
INTERNAL_COOKIE = "itn_internal"
YEAR = 60 * 60 * 24 * 365
BOT_RE = re.compile(r"bot|crawl|spider|curl|wget|python|httpx|headless|playwright|preview|facebookexternalhit|"
                    r"slurp|whatsapp|telegram|slack|discord|lighthouse|monitor", re.I)
PROXY_RE = re.compile(r"GoogleImageProxy|YahooMailProxy|Outlook-iOS|ms-office|Microsoft Office", re.I)


def client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return forwarded.split(",")[0].strip() or request.META.get("REMOTE_ADDR") or None


def device(user_agent):
    if re.search(r"iPad|Tablet", user_agent):
        return "tablet"
    if re.search(r"Mobi|Android|iPhone", user_agent):
        return "mobile"
    return "desktop" if user_agent else ""


def is_internal(request):
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return True
    if request.COOKIES.get(INTERNAL_COOKIE) == "1":
        return True
    return client_ip(request) in settings.INTERNAL_IPS_TRACKING


def cookie_domain(request):
    if getattr(request, "path_based", False):
        return None
    host = request.get_host().split(":")[0]
    for suffix in settings.LAB_HOST_SUFFIXES:
        if host.endswith(suffix) and suffix.count(".") > 1:
            return suffix
    return None


def record(request, response, kind, source=""):
    user_agent = request.headers.get("User-Agent", "")[:300]
    visitor = request.COOKIES.get(VISITOR_COOKIE) or secrets.token_hex(8)
    DemoEvent.objects.create(
        lab=request.lab, kind=kind, path=request.get_full_path()[:300], source=source[:40], visitor=visitor,
        internal=is_internal(request), bot=bool(BOT_RE.search(user_agent) or PROXY_RE.search(user_agent)),
        ip=client_ip(request), user_agent=user_agent, device=device(user_agent),
        referer=request.headers.get("Referer", "")[:300],
    )
    domain = cookie_domain(request)
    if VISITOR_COOKIE not in request.COOKIES:
        response.set_cookie(VISITOR_COOKIE, visitor, max_age=YEAR, domain=domain, samesite="Lax",
                            secure=request.is_secure(), httponly=True)
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and request.COOKIES.get(INTERNAL_COOKIE) != "1":
        response.set_cookie(INTERNAL_COOKIE, "1", max_age=10 * YEAR, domain=domain, samesite="Lax",
                            secure=request.is_secure())


class TrackDemoVisitsMiddleware:
    """Logs page views on labs with track_visits, skipping assets, partial updates and the staff panel."""

    SKIP = ("/static/", "/media/", "/panel/", "/admin/", "/whatsapp/", "/track/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        lab = getattr(request, "lab", None)
        if (lab is not None and lab.track_visits and request.method == "GET" and response.status_code == 200
                and "text/html" in response.get("Content-Type", "")
                and not request.path.startswith(self.SKIP)
                and request.headers.get("HX-Request") != "true"
                and "prefetch" not in request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")):
            record(request, response, DemoEvent.Kind.VISIT, request.GET.get("src", ""))
        return response
