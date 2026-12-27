import base64
import hashlib
import hmac
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase

from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.message_team.call_config import build_call_ice_servers
from apps.message_team.views import CallIceServersView


class BuildCallIceServersTests(TestCase):
    @override_settings(CALL_TURN_URLS=[], CALL_TURN_SHARED_SECRET="")
    def test_returns_stun_when_turn_is_not_configured(self):
        self.assertEqual(
            build_call_ice_servers(7),
            [{"urls": "stun:stun.l.google.com:19302"}],
        )

    @override_settings(
        CALL_TURN_URLS=["turn:relay.example.com:3478", "turns:relay.example.com:5349"],
        CALL_TURN_SHARED_SECRET="test-shared-secret",
        CALL_TURN_CREDENTIAL_TTL_SECONDS=3600,
    )
    def test_turn_credentials_are_time_limited_and_signed(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        servers = build_call_ice_servers(7, now=now)

        username = f"{int(now.timestamp()) + 3600}:7"
        expected_credential = base64.b64encode(
            hmac.new(
                b"test-shared-secret",
                username.encode(),
                hashlib.sha1,
            ).digest()
        ).decode("ascii")
        self.assertEqual(
            servers[1],
            {
                "urls": [
                    "turn:relay.example.com:3478",
                    "turns:relay.example.com:5349",
                ],
                "username": username,
                "credential": expected_credential,
            },
        )

    @override_settings(
        CALL_TURN_URLS=["turn:relay.example.com:3478"],
        CALL_TURN_SHARED_SECRET="",
    )
    def test_turn_urls_without_a_secret_fail_explicitly(self):
        with self.assertRaises(ImproperlyConfigured):
            build_call_ice_servers(7)

    @override_settings(CALL_TURN_URLS=[], CALL_TURN_SHARED_SECRET="")
    def test_ice_server_endpoint_requires_authentication(self):
        factory = APIRequestFactory()
        view = CallIceServersView.as_view()

        self.assertEqual(view(factory.get("/api/chat/call-ice-servers/")).status_code, 401)

        request = factory.get("/api/chat/call-ice-servers/")
        force_authenticate(
            request,
            user=SimpleNamespace(id=7, pk=7, is_authenticated=True, is_staff=False),
        )
        response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["data"]["ice_servers"],
            [{"urls": "stun:stun.l.google.com:19302"}],
        )
