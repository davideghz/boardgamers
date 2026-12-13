"""Web Push endpoints: the server POSTs to them, so only the browsers' push services are allowed."""
from urllib.parse import urlsplit

PUSH_SERVICE_HOSTS = ('fcm.googleapis.com', 'push.services.mozilla.com', 'push.apple.com', 'notify.windows.com')


def is_push_service_endpoint(endpoint):
    if not isinstance(endpoint, str) or not endpoint:
        return False
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname or ''
    if parts.scheme != 'https' or port is not None or parts.username or parts.password:
        return False
    return any(host == allowed or host.endswith('.' + allowed) for allowed in PUSH_SERVICE_HOSTS)
