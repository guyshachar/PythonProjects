"""Login for CheerApp - the same mechanism as the other RefereeX apps (ClassX / RefPortal):

1. WhatsApp pairing (default). The app generates a clientIdentifier (per install) and a
   sessionIdentifier (per login), calls POST /auth/pairing/start and opens the returned wa.me
   link: a message "pair_client_cheerapp_<client>_<session>" pre-filled to the shared RefereeX
   bot. The bot's Meta webhook lands on RefPortal prod, which forwards pair_client_cheerapp_
   messages here (POST /meta/incomingWebhook, signature-checked). The sender's mobile number is
   the proof of identity. The app polls POST /auth/pairing/poll until tokens arrive.
2. Mobile number + code (fallback): POST /auth/otp/request sends a 6-digit code over WhatsApp
   (the shared login_otp_app template); POST /auth/otp/verify exchanges it for tokens.

Roles: "admin" accounts manage clients/events/plays (every write endpoint and the admin screen
requires one - see require_admin). Fans may sign in too (optional, any mobile number gets a
"fan" account) so a participant can be recognised across events; anonymous joining still works.

Tokens: HS256 JWTs (access 24h, refresh 30d) carrying the device's client/session identifiers.
Each request re-checks that the device's stored session still matches, so a new pairing on the
device, or logout, revokes older tokens immediately.

Configuration (env vars; secrets live only in the server's env file, never in the repo):
  CHEERAPP_JWT_SECRET            signing key (required outside dev)
  CHEERAPP_ENV                   prod | dev (default dev) - also the !!<env>cheerapp!! routing marker
  CHEERAPP_META_BOT_MOBILE       the shared WhatsApp bot number (digits) - for the wa.me link
  CHEERAPP_META_APP_SECRET       Meta app secret - verifies forwarded webhooks
  CHEERAPP_META_ACCESS_TOKEN     Meta Graph API token  } needed to send login codes
  CHEERAPP_META_PHONE_NUMBER_ID  bot's phone number id }
  CHEERAPP_META_API_VERSION      default v26.0
  CHEERAPP_META_OTP_TEMPLATE     default login_otp_app;  CHEERAPP_META_OTP_LANGUAGE default he
  CHEERAPP_BOOTSTRAP_ADMINS      comma-separated mobiles made admins at startup
  CHEERAPP_REVIEWER_DEMO_MOBILE / CHEERAPP_REVIEWER_SECRET / CHEERAPP_REVIEWER_ACCOUNT_MOBILE
                                 App Store reviewer sign-in (as in ClassX); empty = disabled
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, get_session
from app.db_models import AccountORM, AuthDeviceORM, LoginCodeORM, PairingAttemptORM

log = logging.getLogger("cheerapp.auth")

APP_NAME = "cheerapp"
PAIRING_PREFIX = f"pair_client_{APP_NAME}_"
ACCESS_TTL = 24 * 3600
REFRESH_TTL = 30 * 24 * 3600
PAIRING_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=5)
CODE_COOLDOWN = timedelta(seconds=30)
CODE_MAX_ATTEMPTS = 5
ROLES = ("admin", "fan")

_IDENT_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_ENV_MARKER_RE = re.compile(r"!![A-Za-z0-9_-]+!!")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class AuthSettings:
    env: str
    jwt_secret: str
    bot_mobile: str
    app_secret: str
    access_token: str
    phone_number_id: str
    api_version: str
    otp_template: str
    otp_language: str
    bootstrap_admins: tuple[str, ...]
    reviewer_demo_mobile: str
    reviewer_secret: str
    reviewer_account_mobile: str

    @staticmethod
    def load() -> "AuthSettings":
        env = _env("CHEERAPP_ENV", "dev")
        secret = _env("CHEERAPP_JWT_SECRET")
        if not secret:
            if env != "dev":
                raise RuntimeError("CHEERAPP_JWT_SECRET must be set outside dev")
            secret = "dev-only-not-secret"
        return AuthSettings(
            env=env,
            jwt_secret=secret,
            bot_mobile=re.sub(r"\D", "", _env("CHEERAPP_META_BOT_MOBILE")),
            app_secret=_env("CHEERAPP_META_APP_SECRET"),
            access_token=_env("CHEERAPP_META_ACCESS_TOKEN"),
            phone_number_id=_env("CHEERAPP_META_PHONE_NUMBER_ID"),
            api_version=_env("CHEERAPP_META_API_VERSION", "v26.0"),
            otp_template=_env("CHEERAPP_META_OTP_TEMPLATE", "login_otp_app"),
            otp_language=_env("CHEERAPP_META_OTP_LANGUAGE", "he"),
            bootstrap_admins=tuple(
                m for m in (normalize_mobile(x) for x in _env("CHEERAPP_BOOTSTRAP_ADMINS").split(",")) if m
            ),
            reviewer_demo_mobile=normalize_mobile(_env("CHEERAPP_REVIEWER_DEMO_MOBILE")),
            reviewer_secret=_env("CHEERAPP_REVIEWER_SECRET"),
            reviewer_account_mobile=normalize_mobile(_env("CHEERAPP_REVIEWER_ACCOUNT_MOBILE")),
        )


def normalize_mobile(raw: str | None) -> str:
    """Digits in international form without '+': '050-123 4567' / '+972501234567' -> '972501234567'.
    A leading 0 is taken as an Israeli local number (same convention as ClassX/RefPortal)."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = "972" + digits[1:]
    return digits if 9 <= len(digits) <= 15 else ""


_settings: AuthSettings | None = None


def settings() -> AuthSettings:
    global _settings
    if _settings is None:
        _settings = AuthSettings.load()
    return _settings


def reset_settings_for_tests() -> None:
    global _settings
    _settings = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_account_id() -> str:
    return "acct_" + secrets.token_hex(8)


def _hash_code(mobile: str, code: str) -> str:
    return hmac.new(settings().jwt_secret.encode(), f"{mobile}:{code}".encode(), hashlib.sha256).hexdigest()


# --- Tokens -----------------------------------------------------------------------------------

def _token(account: AccountORM, client_id: str, session_id: str, kind: str, ttl: int) -> str:
    now = int(time.time())
    payload = {
        "sub": account.account_id,
        "role": account.role,
        "mobileNo": account.mobile_no,
        "name": account.name,
        "cid": client_id,
        "sid": session_id,
        "typ": kind,
        "iat": now,
        "exp": now + ttl,
        "iss": APP_NAME,
    }
    return jwt.encode(payload, settings().jwt_secret, algorithm="HS256")


class TokenResponse(BaseModel):
    accessToken: str
    refreshToken: str
    accessExpiresIn: int = ACCESS_TTL
    refreshExpiresIn: int = REFRESH_TTL
    account: "AccountOut"


class AccountOut(BaseModel):
    accountId: str
    mobileNo: str
    name: str | None
    role: str


TokenResponse.model_rebuild()


def _account_out(a: AccountORM) -> AccountOut:
    return AccountOut(accountId=a.account_id, mobileNo=a.mobile_no, name=a.name, role=a.role)


def _token_pair(account: AccountORM, client_id: str, session_id: str) -> TokenResponse:
    return TokenResponse(
        accessToken=_token(account, client_id, session_id, "access", ACCESS_TTL),
        refreshToken=_token(account, client_id, session_id, "refresh", REFRESH_TTL),
        account=_account_out(account),
    )


def _decode(token: str, kind: str) -> dict:
    try:
        payload = jwt.decode(token, settings().jwt_secret, algorithms=["HS256"], issuer=APP_NAME)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail={"code": "TOKEN_EXPIRED", "message": "Token expired"})
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail={"code": "TOKEN_INVALID", "message": "Invalid token"})
    if payload.get("typ") != kind:
        raise HTTPException(status_code=401, detail={"code": "TOKEN_INVALID", "message": f"Not an {kind} token"})
    return payload


# --- Current user dependencies -----------------------------------------------------------------

@dataclass
class CurrentUser:
    account_id: str
    role: str
    mobile_no: str
    name: str | None
    client_identifier: str


async def _user_from_token(token: str, session: AsyncSession) -> CurrentUser:
    payload = _decode(token, "access")
    device = await session.get(AuthDeviceORM, payload.get("cid"))
    if not device or device.session_identifier != payload.get("sid") or device.account_id != payload.get("sub"):
        raise HTTPException(status_code=401, detail={"code": "SESSION_REVOKED", "message": "Signed out on this device"})
    account = await session.get(AccountORM, device.account_id)
    if not account:
        raise HTTPException(status_code=401, detail={"code": "SESSION_REVOKED", "message": "Account removed"})
    # Role comes from the database, not the token: demoting an admin takes effect immediately.
    return CurrentUser(account.account_id, account.role, account.mobile_no, account.name, device.client_identifier)


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


async def current_user(
    authorization: str | None = Header(default=None), session: AsyncSession = Depends(get_session)
) -> CurrentUser:
    token = _bearer(authorization)
    if not token:
        raise HTTPException(status_code=401, detail={"code": "AUTH_REQUIRED", "message": "Sign in required"})
    return await _user_from_token(token, session)


async def optional_user(
    authorization: str | None = Header(default=None), session: AsyncSession = Depends(get_session)
) -> CurrentUser | None:
    """For fan endpoints: a valid token links the request to the account; none (or a bad one) is
    simply anonymous - signing in is optional for fans."""
    token = _bearer(authorization)
    if not token:
        return None
    try:
        return await _user_from_token(token, session)
    except HTTPException:
        return None


async def require_admin(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail={"code": "ADMIN_REQUIRED", "message": "Admin access required"})
    return user


async def admin_from_token(token: str | None) -> CurrentUser | None:
    """For WebSockets (no headers from browsers): ?token=<access token>."""
    if not token:
        return None
    async with SessionLocal() as session:
        try:
            user = await _user_from_token(token, session)
        except HTTPException:
            return None
    return user if user.role == "admin" else None


# --- Accounts ---------------------------------------------------------------------------------

async def _account_for_mobile(session: AsyncSession, mobile: str, *, create_fan: bool) -> AccountORM | None:
    account = (await session.execute(select(AccountORM).where(AccountORM.mobile_no == mobile))).scalar_one_or_none()
    if account is None and create_fan:
        account = AccountORM(account_id=_new_account_id(), mobile_no=mobile, name=None, role="fan", created_at=_now())
        session.add(account)
        await session.flush()
    return account


async def bootstrap_admins() -> None:
    """Make CHEERAPP_BOOTSTRAP_ADMINS admins (creating accounts as needed). Idempotent."""
    mobiles = settings().bootstrap_admins
    if not mobiles:
        return
    for attempt in range(3):
        try:
            async with SessionLocal() as session:
                for mobile in mobiles:
                    account = await _account_for_mobile(session, mobile, create_fan=True)
                    if account.role != "admin":
                        account.role = "admin"
                await session.commit()
            break
        except IntegrityError:  # another API process created the same account at the same moment
            if attempt == 2:
                raise
    log.info("bootstrap admins ensured: %d", len(mobiles))


async def _complete_login(
    session: AsyncSession, account: AccountORM, client_id: str, session_id: str, platform: str | None
) -> TokenResponse:
    device = await session.get(AuthDeviceORM, client_id)
    if device is None:
        device = AuthDeviceORM(client_identifier=client_id, session_identifier=session_id,
                               account_id=account.account_id, platform=platform, paired_at=_now())
        session.add(device)
    else:
        device.session_identifier = session_id
        device.account_id = account.account_id
        device.platform = platform or device.platform
        device.paired_at = _now()
    account.last_login_at = _now()
    await session.commit()
    return _token_pair(account, client_id, session_id)


# --- Routes -----------------------------------------------------------------------------------

router = APIRouter(tags=["auth"])


def _identifiers(
    x_client_identifier: str | None = Header(default=None),
    x_session_identifier: str | None = Header(default=None),
) -> tuple[str, str]:
    if not (x_client_identifier and x_session_identifier
            and _IDENT_RE.match(x_client_identifier) and _IDENT_RE.match(x_session_identifier)):
        raise HTTPException(status_code=400, detail="X-Client-Identifier and X-Session-Identifier (UUIDs) are required")
    return x_client_identifier.lower(), x_session_identifier.lower()


class PairingStartResponse(BaseModel):
    url: str
    expiresIn: int = int(PAIRING_TTL.total_seconds())


@router.post("/auth/pairing/start", response_model=PairingStartResponse)
async def pairing_start(ids: tuple[str, str] = Depends(_identifiers), session: AsyncSession = Depends(get_session)):
    s = settings()
    if not s.bot_mobile:
        raise HTTPException(status_code=503, detail="WhatsApp sign-in isn't configured on this server")
    client_id, session_id = ids
    await session.merge(PairingAttemptORM(client_identifier=client_id, session_identifier=session_id,
                                          account_id=None, created_at=_now()))
    await session.commit()
    # Trailing marker tells RefPortal's webhook forwarder which CheerApp environment to send this to.
    text = f"{PAIRING_PREFIX}{client_id}_{session_id}!!{s.env}{APP_NAME}!!"
    return PairingStartResponse(url=f"https://wa.me/{s.bot_mobile}?text={urllib.parse.quote(text)}")


class PollRequest(BaseModel):
    platform: str | None = Field(default=None, max_length=20)


@router.post("/auth/pairing/poll", response_model=TokenResponse | None)
async def pairing_poll(
    body: PollRequest | None = None,
    ids: tuple[str, str] = Depends(_identifiers),
    session: AsyncSession = Depends(get_session),
):
    """null until the WhatsApp message arrives; then the token pair (once)."""
    client_id, session_id = ids
    attempt = await session.get(PairingAttemptORM, client_id)
    if not attempt or attempt.session_identifier != session_id:
        raise HTTPException(status_code=404, detail="No pairing in progress - start again")
    if _now() - attempt.created_at > PAIRING_TTL:
        await session.delete(attempt)
        await session.commit()
        raise HTTPException(status_code=410, detail="Pairing expired - start again")
    if not attempt.account_id:
        return None
    account = await session.get(AccountORM, attempt.account_id)
    await session.delete(attempt)
    return await _complete_login(session, account, client_id, session_id, body.platform if body else None)


@router.post("/meta/incomingWebhook")
async def meta_incoming_webhook(request: Request, x_hub_signature_256: str = Header(default="")):
    """WhatsApp messages forwarded by RefPortal prod (the shared bot's webhook owner). Only
    pair_client_cheerapp_ text messages are acted on. Integrity: Meta's X-Hub-Signature-256 over
    the exact body, which RefPortal forwards unchanged."""
    raw = await request.body()
    s = settings()
    if s.env != "dev":  # a dev server (local testing) accepts unsigned bodies
        expected = "sha256=" + hmac.new(s.app_secret.encode(), raw, hashlib.sha256).hexdigest() if s.app_secret else None
        if not expected or not hmac.compare_digest(expected, x_hub_signature_256 or ""):
            raise HTTPException(status_code=403, detail="Invalid webhook signature")
    try:
        message = (await request.json())["entry"][0]["changes"][0]["value"]["messages"][0]
    except (KeyError, IndexError, TypeError, ValueError):
        return {"status": "ignored"}
    if message.get("type") != "text":
        return {"status": "ignored"}
    text = _ENV_MARKER_RE.sub("", (message.get("text") or {}).get("body", "")).strip()
    if not text.lower().startswith(PAIRING_PREFIX):
        return {"status": "ignored"}
    parts = text[len(PAIRING_PREFIX):].split("_")
    if len(parts) < 2 or not _IDENT_RE.match(parts[0]) or not _IDENT_RE.match(parts[1]):
        return {"status": "ignored", "reason": "malformed pairing message"}
    client_id, session_id = parts[0].lower(), parts[1].lower()
    mobile = normalize_mobile(message.get("from"))
    # App Store reviewer: "<pairing text>_<secret>" signs in as the reviewer account (as in ClassX).
    if len(parts) >= 3 and s.reviewer_secret and parts[2] == s.reviewer_secret and s.reviewer_account_mobile:
        mobile = s.reviewer_account_mobile
    if not mobile:
        return {"status": "ignored", "reason": "no sender"}

    async with SessionLocal() as session:
        attempt = await session.get(PairingAttemptORM, client_id)
        if not attempt or attempt.session_identifier != session_id or _now() - attempt.created_at > PAIRING_TTL:
            return {"status": "ignored", "reason": "no matching pairing"}
        account = await _account_for_mobile(session, mobile, create_fan=True)
        attempt.account_id = account.account_id
        await session.commit()
    log.info("pairing completed for %s", client_id)
    return {"status": "paired"}


class CodeRequest(BaseModel):
    mobileNo: str = Field(min_length=6, max_length=20)


class CodeVerify(BaseModel):
    mobileNo: str = Field(min_length=6, max_length=20)
    code: str = Field(min_length=4, max_length=64)
    platform: str | None = Field(default=None, max_length=20)


async def _send_code(mobile: str, code: str) -> bool:
    s = settings()
    if not (s.access_token and s.phone_number_id):
        log.error("login code not sent: Meta access token / phone number id not configured")
        return False
    payload = {
        "messaging_product": "whatsapp",
        "to": mobile,
        "type": "template",
        "template": {
            "name": s.otp_template,
            "language": {"code": s.otp_language},
            # Authentication templates need the code in the body and the "Copy code" URL button.
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": code}, {"type": "text", "text": "CheerApp"}]},
                {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": code}]},
            ],
        },
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                f"https://graph.facebook.com/{s.api_version}/{s.phone_number_id}/messages",
                json=payload, headers={"Authorization": f"Bearer {s.access_token}"},
            )
        if r.status_code >= 300:
            log.error("login code send failed: HTTP %s %s", r.status_code, r.text[:300])
            return False
        return True
    except httpx.HTTPError as ex:
        log.error("login code send failed: %s", ex)
        return False


@router.post("/auth/otp/request")
async def otp_request(body: CodeRequest, ids: tuple[str, str] = Depends(_identifiers),
                      session: AsyncSession = Depends(get_session)):
    s = settings()
    mobile = normalize_mobile(body.mobileNo)
    if not mobile:
        raise HTTPException(status_code=400, detail="Enter a valid mobile number")
    if s.reviewer_demo_mobile and mobile == s.reviewer_demo_mobile:
        return {"success": True}
    existing = await session.get(LoginCodeORM, mobile)
    if existing and _now() - existing.created_at < CODE_COOLDOWN:
        raise HTTPException(status_code=429, detail="Please wait before requesting another code")
    code = f"{secrets.randbelow(1_000_000):06d}"
    client_id, session_id = ids
    await session.merge(LoginCodeORM(mobile_no=mobile, code_hash=_hash_code(mobile, code), client_identifier=client_id,
                                     session_identifier=session_id, attempts=0, created_at=_now(),
                                     expires_at=_now() + CODE_TTL))
    await session.commit()
    if not await _send_code(mobile, code):
        await session.execute(delete(LoginCodeORM).where(LoginCodeORM.mobile_no == mobile))
        await session.commit()
        raise HTTPException(status_code=502, detail="Couldn't send the code - try again or use WhatsApp sign-in")
    return {"success": True}


@router.post("/auth/otp/verify", response_model=TokenResponse)
async def otp_verify(body: CodeVerify, ids: tuple[str, str] = Depends(_identifiers),
                     session: AsyncSession = Depends(get_session)):
    s = settings()
    mobile = normalize_mobile(body.mobileNo)
    code = body.code.strip()
    client_id, session_id = ids
    if s.reviewer_demo_mobile and mobile == s.reviewer_demo_mobile:
        if s.reviewer_secret and hmac.compare_digest(code, s.reviewer_secret) and s.reviewer_account_mobile:
            account = await _account_for_mobile(session, s.reviewer_account_mobile, create_fan=True)
            return await _complete_login(session, account, client_id, session_id, body.platform)
        raise HTTPException(status_code=400, detail="Incorrect code")
    pending = await session.get(LoginCodeORM, mobile)
    if not pending or pending.expires_at < _now():
        raise HTTPException(status_code=400, detail="Code expired - request a new one")
    if pending.attempts >= CODE_MAX_ATTEMPTS:
        await session.delete(pending)
        await session.commit()
        raise HTTPException(status_code=429, detail="Too many attempts - request a new code")
    # Bound to the device that asked for it (client identifier), not to one login attempt: an
    # app that starts a new attempt (e.g. a resend refused by the cooldown) must still be able to
    # use the code that was actually sent.
    if pending.client_identifier != client_id or not hmac.compare_digest(
        pending.code_hash, _hash_code(mobile, code)
    ):
        pending.attempts += 1
        await session.commit()
        raise HTTPException(status_code=400, detail="Incorrect code")
    await session.delete(pending)
    account = await _account_for_mobile(session, mobile, create_fan=True)
    return await _complete_login(session, account, client_id, session_id, body.platform)


class RefreshRequest(BaseModel):
    refreshToken: str


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh(body: RefreshRequest, session: AsyncSession = Depends(get_session)):
    payload = _decode(body.refreshToken, "refresh")
    device = await session.get(AuthDeviceORM, payload.get("cid"))
    if not device or device.session_identifier != payload.get("sid") or device.account_id != payload.get("sub"):
        raise HTTPException(status_code=401, detail={"code": "SESSION_REVOKED", "message": "Signed out on this device"})
    account = await session.get(AccountORM, device.account_id)
    if not account:
        raise HTTPException(status_code=401, detail={"code": "SESSION_REVOKED", "message": "Account removed"})
    return _token_pair(account, device.client_identifier, device.session_identifier)


@router.get("/auth/me", response_model=AccountOut)
async def me(user: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return _account_out(await session.get(AccountORM, user.account_id))


@router.post("/auth/logout", status_code=204)
async def logout(user: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    await session.execute(delete(AuthDeviceORM).where(AuthDeviceORM.client_identifier == user.client_identifier))
    await session.commit()


# --- Account management (admins) ---------------------------------------------------------------

class AccountIn(BaseModel):
    mobileNo: str = Field(min_length=6, max_length=20)
    name: str | None = Field(default=None, max_length=80)
    role: str = Field(pattern="^(admin|fan)$")


@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(role: str | None = None, _: CurrentUser = Depends(require_admin),
                        session: AsyncSession = Depends(get_session)):
    stmt = select(AccountORM).order_by(AccountORM.role, AccountORM.created_at)
    if role:
        stmt = stmt.where(AccountORM.role == role)
    return [_account_out(a) for a in (await session.execute(stmt)).scalars()]


@router.put("/accounts", response_model=AccountOut)
async def put_account(body: AccountIn, _: CurrentUser = Depends(require_admin),
                      session: AsyncSession = Depends(get_session)):
    """Create or update by mobile number (e.g. add an admin)."""
    mobile = normalize_mobile(body.mobileNo)
    if not mobile:
        raise HTTPException(status_code=400, detail="Enter a valid mobile number")
    account = await _account_for_mobile(session, mobile, create_fan=True)
    account.role = body.role
    if body.name is not None:
        account.name = body.name.strip() or None
    await session.commit()
    return _account_out(account)


@router.delete("/accounts/{account_id}", status_code=204)
async def delete_account(account_id: str, user: CurrentUser = Depends(require_admin),
                         session: AsyncSession = Depends(get_session)):
    if account_id == user.account_id:
        raise HTTPException(status_code=400, detail="You can't remove your own account")
    account = await session.get(AccountORM, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="account not found")
    await session.delete(account)
    await session.commit()
