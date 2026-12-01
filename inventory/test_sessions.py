from datetime import timedelta
from unittest.mock import patch

from authlib.integrations.base_client.errors import OAuthError
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from requests import ConnectionError

from .models import OIDCGrant


@override_settings(
    AUTH_MODE="oidc", OIDC_ISSUER="https://login.example.com/application/o/stash/"
)
class HouseholdSessionTests(TestCase):
    def setUp(self):
        self.info = {
            "iss": settings.OIDC_ISSUER,
            "sub": "one",
            "groups": ["stash-owners"],
        }
        self.token = {
            "userinfo": self.info,
            "access_token": "test-access",
            "expires_in": 300,
            "refresh_token": "test-refresh",
        }
        self.login_provider = self.enterContext(patch("inventory.auth.oauth")).identity
        self.login_provider.authorize_access_token.return_value = self.token
        self.enterContext(
            patch(
                "inventory.oidc_session.provider",
                return_value={
                    "issuer": settings.OIDC_ISSUER,
                    "token_endpoint": "https://login.example.com/token",
                    "revocation_endpoint": "https://login.example.com/revoke",
                    "userinfo_endpoint": "https://login.example.com/userinfo",
                },
            )
        )
        self.connection = self.enterContext(
            patch("inventory.oidc_session.client")
        ).return_value.__enter__.return_value
        self.connection.refresh_token.return_value = {
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 300,
        }
        self.connection.revoke_token.return_value.status_code = 200
        self.userinfo = self.enterContext(patch("inventory.oidc_session.requests.get"))
        self.userinfo.return_value.json.return_value = {
            **self.info,
            "groups": ["stash-members"],
        }

    def login(self):
        session = self.client.session
        session["return_destinations"] = {"state-one": "/c/B001?from=tag"}
        session.save()
        response = self.client.get("/auth/callback?state=state-one")
        self.assertRedirects(
            response, "/c/B001?from=tag", fetch_redirect_response=False
        )
        return response

    def due(self):
        OIDCGrant.objects.update(check_at=timezone.now() - timedelta(seconds=1))

    def test_rotation_cookie_absolute_expiry_and_logout(self):
        with self.settings(
            SESSION_COOKIE_SECURE=True, SESSION_COOKIE_NAME="__Host-stash"
        ):
            response = self.login()
            cookie = response.cookies["__Host-stash"]
            self.assertGreater(cookie["max-age"], 13 * 86400)
            self.assertLessEqual(cookie["max-age"], 14 * 86400)
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual(
                (cookie["samesite"], cookie["path"], cookie["domain"]), ("Lax", "/", "")
            )
            saved_cookie = cookie.value
            row = OIDCGrant.objects.get()
            original_expiry = row.session.expire_date
            self.assertNotIn(b"test-refresh", bytes(row.token))
            self.assertNotIn("test-refresh", str(self.client.session.items()))
            restarted = Client()
            restarted.cookies["__Host-stash"] = saved_cookie
            self.assertTrue(restarted.get("/api/me").json()["owner"])
            self.connection.refresh_token.assert_not_called()
            self.due()
            self.assertFalse(restarted.get("/api/me").json()["owner"])
            self.connection.refresh_token.assert_called_once_with(
                "https://login.example.com/token",
                refresh_token="test-refresh",
                allow_redirects=False,
            )
            row.refresh_from_db()
            self.assertEqual(row.session.expire_date, original_expiry)
            self.assertEqual(restarted.get("/c/B001").status_code, 200)
            restarted.post("/auth/logout")
            self.connection.revoke_token.assert_called_once_with(
                "https://login.example.com/revoke",
                token="new-refresh",
                token_type_hint="refresh_token",
                allow_redirects=False,
            )
            self.assertFalse(OIDCGrant.objects.exists())
            self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_expired_session_and_no_refresh_grant(self):
        self.token.pop("refresh_token")
        self.login()
        self.assertFalse(OIDCGrant.objects.exists())
        self.assertLessEqual(self.client.session.get_expiry_age(), 300)
        Session.objects.update(expire_date=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_second_valid_login_replaces_prior_grant_and_failed_callback_keeps_session(
        self,
    ):
        self.login()
        old_session = self.client.session.session_key
        self.login_provider.authorize_access_token.side_effect = OAuthError(
            "invalid_request"
        )
        self.assertEqual(
            self.client.get("/auth/callback?state=missing").status_code, 403
        )
        self.assertEqual(self.client.get("/api/me").status_code, 200)
        self.assertTrue(OIDCGrant.objects.filter(session_id=old_session).exists())
        self.connection.revoke_token.assert_not_called()

        self.login_provider.authorize_access_token.side_effect = None
        self.token.pop("refresh_token")
        self.login()
        self.assertNotEqual(old_session, self.client.session.session_key)
        self.assertFalse(self.client.session.get("oidc_renewable"))
        self.assertFalse(OIDCGrant.objects.exists())
        self.assertLessEqual(self.client.session.get_expiry_age(), 300)
        self.assertEqual(
            self.connection.revoke_token.call_args.kwargs["token"], "test-refresh"
        )

    def test_revoked_grant_denies_deep_link_and_api(self):
        self.login()
        self.due()
        self.connection.refresh_token.side_effect = OAuthError("invalid_grant")
        self.assertRedirects(
            self.client.get("/c/B001"),
            "/auth/login?next=%2Fc%2FB001",
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.assertFalse(OIDCGrant.objects.exists())

    def test_changed_subject_or_removed_membership(self):
        for info in ({**self.info, "sub": "other"}, {**self.info, "groups": []}):
            self.client = Client()
            self.login()
            self.due()
            self.userinfo.return_value.json.return_value = info
            self.assertEqual(self.client.get("/api/me").status_code, 401)
            self.assertFalse(OIDCGrant.objects.exists())

    def test_concurrent_waiter_uses_role_after_renewal(self):
        self.login()
        self.due()
        OIDCGrant.objects.update(lease_until=timezone.now() + timedelta(seconds=45))

        def finish_other_request(_):
            User.objects.update(is_staff=False)
            OIDCGrant.objects.update(
                lease_until=None, check_at=timezone.now() + timedelta(minutes=5)
            )

        with patch(
            "inventory.oidc_session.time.sleep", side_effect=finish_other_request
        ):
            self.assertEqual(self.client.get("/api/export").status_code, 403)
        self.connection.refresh_token.assert_not_called()

    def test_provider_outage_after_rotation_preserves_grant_for_retry(self):
        self.login()
        self.due()
        self.userinfo.side_effect = ConnectionError()
        self.assertEqual(self.client.get("/api/me").status_code, 503)
        self.userinfo.side_effect = None
        self.assertEqual(self.client.get("/api/me").status_code, 200)
        self.assertEqual(
            self.connection.refresh_token.call_args.kwargs["refresh_token"],
            "new-refresh",
        )
