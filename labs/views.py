import base64

from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404, HttpResponse
from django.views.decorators.cache import never_cache

from . import share
from .models import DemoEvent
from .tracking import INTERNAL_COOKIE, YEAR, cookie_domain, record

PIXEL = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


@never_cache
def email_pixel(request, tag):
    response = HttpResponse(PIXEL, content_type="image/gif")
    if getattr(request, "lab", None) is not None:
        record(request, response, DemoEvent.Kind.EMAIL_OPEN, tag)
    return response


@staff_member_required
def mark_internal(request):
    if getattr(request, "lab", None) is None:
        raise Http404
    response = HttpResponse("Listo: las visitas desde este navegador quedan marcadas como internas.",
                            content_type="text/plain; charset=utf-8")
    response.set_cookie(INTERNAL_COOKIE, "1", max_age=10 * YEAR, domain=cookie_domain(request), samesite="Lax",
                        secure=request.is_secure())
    return response


def share_image(request):
    if getattr(request, "lab", None) is None:
        raise Http404
    response = HttpResponse(share.render(request.lab), content_type="image/jpeg")
    response["Cache-Control"] = "public, max-age=86400"
    return response
