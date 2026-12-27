import base64
import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone


def build_call_ice_servers(user_id, now=None):
    ice_servers = [{"urls": "stun:stun.l.google.com:19302"}]
    turn_urls = [url.strip() for url in settings.CALL_TURN_URLS if url.strip()]
    if not turn_urls:
        return ice_servers

    shared_secret = settings.CALL_TURN_SHARED_SECRET
    if not shared_secret:
        raise ImproperlyConfigured(
            "CALL_TURN_SHARED_SECRET is required when CALL_TURN_URLS is set."
        )

    ttl = max(60, settings.CALL_TURN_CREDENTIAL_TTL_SECONDS)
    expires_at = int(((now or timezone.now()) + timedelta(seconds=ttl)).timestamp())
    username = f"{expires_at}:{user_id}"
    credential = base64.b64encode(
        hmac.new(
            shared_secret.encode("utf-8"),
            username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")
    ice_servers.append(
        {"urls": turn_urls, "username": username, "credential": credential}
    )
    return ice_servers
