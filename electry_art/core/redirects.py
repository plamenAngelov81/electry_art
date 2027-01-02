"""Safe return URLs for POST actions that use the HTTP Referer header."""

from django.utils.http import url_has_allowed_host_and_scheme


def safe_referer_url(request, fallback):
    """Return a same-host Referer or an application-controlled fallback."""
    referer = request.META.get("HTTP_REFERER") or ""
    if any(ord(char) < 32 or ord(char) == 127 for char in referer):
        return fallback
    referer = referer.strip()

    # Accept root-relative paths and explicit HTTP(S) URLs only.
    # Reject ambiguous relative paths, network-path URLs and backslashes.
    if "\\" in referer or not (
        (referer.startswith("/") and not referer.startswith("//"))
        or referer.lower().startswith(("http://", "https://"))
    ):
        return fallback

    if url_has_allowed_host_and_scheme(
        url=referer,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return referer

    return fallback
