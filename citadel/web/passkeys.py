"""WebAuthn (passkeys) helpers on top of py_webauthn."""
import json
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import Response
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from citadel import db
from citadel.security import new_token, token_hash
from citadel.web import deps

CHALLENGE_COOKIE = "citadel_wa"
CHALLENGE_TTL = 300


def rp(request: Request) -> tuple[str, str]:
    origin = deps.public_origin(request)
    return urlsplit(origin).hostname, origin


def _store(request: Request, challenge: bytes, purpose: str, user_id: int | None) -> str:
    token = new_token()
    c = deps.conn(request)
    c.execute("DELETE FROM webauthn_challenges WHERE expires_at < ?", (db.now(),))
    c.execute("INSERT INTO webauthn_challenges (token_hash, challenge, user_id, purpose, expires_at) VALUES (?, ?, ?, ?, ?)",
              (token_hash(token), challenge, user_id, purpose, db.now() + CHALLENGE_TTL))
    return token


def options_response(request: Request, options_json: str, token: str) -> Response:
    response = Response(content=options_json, media_type="application/json")
    response.set_cookie(CHALLENGE_COOKIE, token, httponly=True, samesite="strict", secure=deps.secure(request),
                        max_age=CHALLENGE_TTL, path="/")
    return response


def _take(request: Request, purpose: str, user_id: int | None):
    token = request.cookies.get(CHALLENGE_COOKIE)
    if not token:
        raise HTTPException(status_code=400, detail="No challenge")
    c = deps.conn(request)
    row = c.execute("SELECT * FROM webauthn_challenges WHERE token_hash = ?", (token_hash(token),)).fetchone()
    c.execute("DELETE FROM webauthn_challenges WHERE token_hash = ?", (token_hash(token),))
    if not row or row["purpose"] != purpose or row["expires_at"] < db.now() or row["user_id"] != user_id:
        raise HTTPException(status_code=400, detail="Challenge expired")
    return row["challenge"]


def registration_options(request: Request, user) -> Response:
    rp_id, _ = rp(request)
    existing = deps.conn(request).execute("SELECT credential_id FROM passkeys WHERE user_id = ?", (user["id"],)).fetchall()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=db.get_setting(deps.conn(request), "instance_name") or "LVS Citadel",
        user_name=user["username"],
        user_id=str(user["id"]).encode(),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=r["credential_id"]) for r in existing],
    )
    token = _store(request, options.challenge, "register", user["id"])
    return options_response(request, options_to_json(options), token)


def verify_registration(request: Request, user, credential: dict):
    rp_id, origin = rp(request)
    challenge = _take(request, "register", user["id"])
    return verify_registration_response(credential=credential, expected_challenge=challenge,
                                        expected_rp_id=rp_id, expected_origin=origin,
                                        require_user_verification=True)


def authentication_options(request: Request) -> Response:
    rp_id, _ = rp(request)
    options = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    token = _store(request, options.challenge, "login", None)
    return options_response(request, options_to_json(options), token)


def verify_authentication(request: Request, credential: dict):
    """Return the passkey row of a valid assertion (discoverable credential login)."""
    rp_id, origin = rp(request)
    challenge = _take(request, "login", None)
    parsed = parse_authentication_credential_json(json.dumps(credential))
    c = deps.conn(request)
    row = c.execute("SELECT * FROM passkeys WHERE credential_id = ?", (parsed.raw_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=400, detail="Unknown passkey")
    verified = verify_authentication_response(
        credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
        credential_public_key=row["public_key"], credential_current_sign_count=row["sign_count"],
        require_user_verification=True,
    )
    c.execute("UPDATE passkeys SET sign_count = ?, last_used = ? WHERE id = ?",
              (verified.new_sign_count, db.now(), row["id"]))
    return row
