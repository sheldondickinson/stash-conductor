# Authentication

## Standalone

Django provides Argon2id password hashing, server-side sessions, CSRF protection and password validation. The interactive `account` command bootstraps the first owner and provides administrator-controlled recovery. Owners may enrol members through the UI. There is no email requirement, public signup, default account, password in CLI arguments or automatically sent invitation. Local login has a per-username attempt limit; also apply a proxy-wide rate limit on internet-facing installations.

## Authentik

Reuse your existing Authentik. Create two non-superuser, app-specific groups, `stash-owners` and `stash-members`, and assign existing users. Bind only those groups to the Stash application with an any-match policy. Membership in the owner group grants Stash administration, not Authentik administration.

Create a confidential OAuth2/OIDC provider:

- Enable authorization code and refresh token for this client. Keep the existing authentication and consent flow.
- Exact redirect URI: `https://stash.example.com/auth/callback` (strict match).
- Per-provider issuer, user UUID subject mode and asymmetric signing key.
- Map `openid profile email groups offline_access`. Return current group names in the ID token and UserInfo. Keep access tokens short (five minutes works). Allow refresh grants to survive the desired 14-day absence.
- Use the issuer returned by discovery, commonly `https://auth.example.com/application/o/stash/`, not the service root.

Set `AUTH_MODE`, `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_OWNER_GROUP`, `OIDC_MEMBER_GROUP` and `ORIGIN` in a protected environment file. Recreate the app. Keep secrets out of frontend bundles and source control. Configure the reverse proxy to send HTTPS scheme and the canonical Host; the backend must only accept the trusted proxy.

Authlib performs code exchange, S256 PKCE, state/nonce and signed ID-token validation. The exact issuer is required. Stash rejects identities outside the two configured groups and binds users only by issuer + subject. An existing local account with a matching email/name is not linked. OIDC mode has no local sign-in route or break-glass account. Recover the identity service or use host administration to restore the installation.

The same household database serves all permitted members. Each user's selected tub, drafts and installation handoff are separate. Secure, HttpOnly, host-only, SameSite=Lax cookies hold opaque Django session IDs. Signed-in local sessions and renewable OIDC sessions expire 14 days after login. Activity does not extend that deadline. Each browser or Home Screen installation can have its own session. Existing sessions retain their previous expiry.

The backend encrypts each refresh grant with a key derived from the deployment secret. It stores it against that single database session. On the next request at access-token expiry (at most five minutes), Stash exchanges the grant and checks the issuer, subject, current group membership and local account status. It stores a rotated refresh token before fetching UserInfo. Concurrent requests share a renewal. A provider outage returns a retryable error and prevents access until the check succeeds. A revoked grant or removed membership ends the session. If the provider issues no refresh grant, the shorter sign-in expires at the next check.

Sign out posts to Stash with CSRF protection, ends the server session, requests revocation of this installation’s refresh grant, and opens a signed-out page. The provider’s own SSO session can remain active. End it separately on shared devices. Run Django’s `clearsessions` regularly to remove expired sessions and their linked grants. Backups containing sessions need the same protection as the database. See [Authentik’s OAuth2 provider guide](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/).

API credentials are explicitly issued by owners, expire in 30 days, and can be revoked. They are separate from IdP group revocation: revoke these credentials when removing access, or disable the corresponding Stash user through trusted administration. Pairings only select containers; they cannot read inventory or move stock.

Never treat account provisioning or administrator impersonation tests as proof that a person has signed in on their own device.
