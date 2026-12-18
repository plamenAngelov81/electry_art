from django import template
from django.conf import settings

register = template.Library()


@register.simple_tag
def cookie_notice_accepted(request):
    cookie_name = getattr(
        settings, "COOKIE_NOTICE_NAME", "electryart_cookie_notice_accepted"
    )
    return request.COOKIES.get(cookie_name) == "1"
