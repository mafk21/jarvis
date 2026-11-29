"""urlopen that only speaks http(s).

urllib.request.urlopen also opens file:// and ftp:// URLs. When the URL comes
from config, a model or a web page, that would let it read local files.
"""
from __future__ import annotations

import urllib.request
from urllib.parse import urlsplit

ALLOWED_SCHEMES = ("http", "https")


def check_url(target) -> str:
    """Return the URL string if its scheme is http(s); raise ValueError otherwise."""
    url = target.full_url if isinstance(target, urllib.request.Request) else str(target)
    scheme = urlsplit(url).scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError(f"Blocked URL scheme {scheme or '(none)'!r}: only http and https are allowed")
    return url


def safe_urlopen(target, *args, **kwargs):
    """urllib.request.urlopen restricted to http(s) URLs."""
    check_url(target)
    return urllib.request.urlopen(target, *args, **kwargs)  # nosec B310 - scheme checked above
