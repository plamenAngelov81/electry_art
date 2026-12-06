import ipaddress
import re
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


def validate_site_base_url(value, *, debug):
    """Validate a configured HTTP(S) origin, without network lookups."""
    def invalid():
        return ImproperlyConfigured("SITE_BASE_URL must be a valid HTTP(S) origin; production requires a public HTTPS hostname.")

    if not value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
        raise invalid()
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise invalid() from None
    if (parsed.scheme not in ("http", "https") or not host
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or "?" in value or "#" in value
            or parsed.netloc.endswith(":") or port == 0):
        raise invalid()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
        if len(host) > 253 or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in host.split(".")):
            raise invalid()
    if not debug:
        if (parsed.scheme != "https" or ip is not None or "." not in host
                or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid", ".example", ".lan", ".home", ".onion"))
                or not re.search(r"[a-z]", host.rsplit(".", 1)[-1])):
            raise invalid()
    return value.rstrip("/")
