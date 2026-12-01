"""Bound household sessions. Only the server uses the provider refresh grant."""

import base64
import hashlib
import hmac
import logging
import time
from datetime import timedelta

import requests
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.requests_client import OAuth2Session
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth import logout
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone

from .auth import oauth, resolve_identity
from .models import Identity, OIDCGrant

logger = logging.getLogger(__name__)


def cipher():
    key = hmac.digest(
        settings.SECRET_KEY.encode(), b"stash-oidc-grant-v1", hashlib.sha256
    )
    return Fernet(base64.urlsafe_b64encode(key))


def next_check(token):
    # Check at the access token's expiry, at least every five minutes of use.
    seconds = min(300, max(1, int(token.get("expires_in", 300))))
    return timezone.now() + timedelta(seconds=seconds)


def begin_session(request, token):
    grant = token.get("refresh_token")
    if not grant:
        # Providers without offline access retain a bounded sign-in.
        request.session.set_expiry(next_check(token))
        return
    request.session.set_expiry(
        timezone.now() + timedelta(days=settings.HOUSEHOLD_SESSION_DAYS)
    )
    request.session["oidc_renewable"] = True
    request.session.save()
    OIDCGrant.objects.update_or_create(
        session_id=request.session.session_key,
        defaults={
            "token": cipher().encrypt(grant.encode()),
            "check_at": next_check(token),
            "lease_until": None,
        },
    )


def provider():
    metadata = oauth.identity.load_server_metadata()
    if metadata.get("issuer") != settings.OIDC_ISSUER:
        raise PermissionError("Invalid issuer")
    return metadata


def client():
    return OAuth2Session(
        settings.OIDC_CLIENT_ID, settings.OIDC_CLIENT_SECRET, default_timeout=5
    )


def revoke(raw):
    # Local logout always takes effect, including during a provider outage.
    try:
        with client() as connection:
            response = connection.revoke_token(
                provider()["revocation_endpoint"],
                token=raw,
                token_type_hint="refresh_token",
                allow_redirects=False,
            )
            if response.status_code != 200:
                logger.warning("Identity provider did not confirm grant revocation")
    except Exception:
        logger.warning("Identity provider revocation unavailable")


def revoke_session(request, keep_grant=None):
    if request.session.pop("oidc_renewable", False):
        with transaction.atomic():
            row = OIDCGrant.objects.filter(
                session_id=request.session.session_key
            ).first()
            if row:
                row.delete()
        if row:
            try:
                previous = cipher().decrypt(bytes(row.token)).decode()
                if previous != keep_grant:
                    revoke(previous)
            except InvalidToken:
                logger.warning("Local session grant could not be read for revocation")


def renew(request):
    rows = OIDCGrant.objects.filter(session_id=request.session.session_key)
    wait_until = time.monotonic() + 8
    while True:
        now = timezone.now()
        row = rows.first()
        if not row:
            raise PermissionError("Session ended")
        if row.check_at > now:
            return
        lease = now + timedelta(seconds=45)
        if (
            rows.filter(check_at__lte=now)
            .filter(Q(lease_until=None) | Q(lease_until__lt=now))
            .update(lease_until=lease)
        ):
            break
        if time.monotonic() >= wait_until:
            raise TimeoutError
        time.sleep(0.1)

    claimed = rows.filter(lease_until=lease)
    try:
        # Read the token after claiming. Another request may have rotated it.
        row = claimed.get()
        if not request.user.is_authenticated:
            raise PermissionError("Session ended")
        metadata = provider()
        raw = cipher().decrypt(bytes(row.token)).decode()
        with client() as connection:
            token = connection.refresh_token(
                metadata["token_endpoint"], refresh_token=raw, allow_redirects=False
            )
        replacement = token.get("refresh_token")
        if replacement and not claimed.update(
            token=cipher().encrypt(replacement.encode())
        ):
            revoke(replacement)
            raise PermissionError("Session ended")
        resp = requests.get(
            metadata["userinfo_endpoint"],
            headers={"Authorization": "Bearer " + token["access_token"]},
            timeout=5,
            allow_redirects=False,
        )
        if resp.status_code in (401, 403):
            raise PermissionError("Grant denied")
        resp.raise_for_status()
        info = resp.json()
        identity = Identity.objects.get(user=request.user)
        if (
            info.get("sub") != identity.subject
            or info.get("iss", metadata["issuer"]) != identity.issuer
        ):
            raise PermissionError("Identity changed")
        with transaction.atomic():
            if not claimed.update(check_at=next_check(token), lease_until=None):
                raise PermissionError("Session ended")
            request.user = resolve_identity({**info, "iss": metadata["issuer"]})
    finally:
        claimed.update(lease_until=None)


class RenewSession:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            settings.AUTH_MODE == "oidc"
            and not request.path.startswith(
                ("/auth/logout", "/auth/signed-out", "/static/")
            )
            and request.session.get("oidc_renewable")
        ):
            # Keep Django's user lazy while waiting for a renewal. Its role and
            # active flag must be loaded after the other request's group check.
            try:
                renew(request)
            except (
                PermissionError,
                InvalidToken,
                OIDCGrant.DoesNotExist,
                Identity.DoesNotExist,
            ):
                revoke_session(request)
                logout(request)
            except OAuthError as exc:
                if exc.error != "invalid_grant":
                    return self.unavailable()
                logout(request)
            except (requests.RequestException, TimeoutError, ValueError, KeyError):
                return self.unavailable()
        return self.get_response(request)

    @staticmethod
    def unavailable():
        return JsonResponse(
            {"error": "Sign-in service is busy or offline. Retry in a moment."},
            status=503,
            headers={"Retry-After": "5"},
        )
