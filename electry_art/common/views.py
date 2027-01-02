
from django.conf import settings
from django.http import HttpResponseRedirect
from django.views import View

from electry_art.core.redirects import safe_referer_url


class AcceptCookieNoticeView(View):
    @staticmethod
    def post(request, *args, **kwargs):
        redirect_to = safe_referer_url(request, "/")
        response = HttpResponseRedirect(redirect_to)

        response.set_cookie(
            key=getattr(settings, "COOKIE_NOTICE_NAME", "electryart_cookie_notice_accepted"),
            value="1",
            max_age=getattr(settings, "COOKIE_NOTICE_AGE", 60 * 60 * 24 * 365),
            secure=not settings.DEBUG,
            httponly=True,
            samesite="Lax",
        )
        return response

