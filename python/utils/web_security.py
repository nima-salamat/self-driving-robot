"""Small request guards shared by unauthenticated local web tools.

These helpers protect loopback-bound Flask services against DNS-rebinding Host
aliases and cross-origin browser state changes. They are not authentication;
remote access still requires an explicitly configured trusted network or proxy.
"""
import ipaddress
from urllib.parse import urlsplit


def is_loopback_host(authority):
    """Return whether an HTTP Host authority names localhost or a loopback IP."""
    try:
        parsed = urlsplit("//" + str(authority))
        if parsed.username is not None or parsed.password is not None:
            return False
        # Force validation of any explicit port before trusting the hostname.
        _ = parsed.port
        if parsed.path or parsed.query or parsed.fragment:
            return False
        hostname = parsed.hostname
    except (TypeError, ValueError):
        return False

    if not hostname:
        return False
    if hostname.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def is_same_origin_request(request):
    """Validate Origin/Referer for a state-changing browser request.

    Non-browser API clients that omit both headers remain compatible unless
    Fetch Metadata explicitly identifies a cross-site or same-site request.
    """
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source:
        try:
            parsed = urlsplit(source)
        except ValueError:
            return False
        return (
            parsed.scheme == request.scheme
            and bool(parsed.netloc)
            and parsed.netloc.casefold() == request.host.casefold()
            and parsed.username is None
            and parsed.password is None
        )

    fetch_site = request.headers.get("Sec-Fetch-Site", "").strip().casefold()
    return fetch_site not in {"cross-site", "same-site"}
