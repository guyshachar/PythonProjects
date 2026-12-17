"""Login flows (app/auth.py) against the local dev Postgres (docker compose up -d db).

Covers WhatsApp pairing via the forwarded Meta webhook, the WhatsApp-code fallback, refresh,
revocation, admin-only protection of write endpoints, and optional fan sign-in on join.
"""
import hashlib
import hmac
import json
import os
import uuid

import pytest

os.environ.update({
    "CHEERAPP_ENV": "test",
    "CHEERAPP_JWT_SECRET": "test-secret-0123456789abcdef0123456789abcdef",
    "CHEERAPP_META_BOT_MOBILE": "972500000001",
    "CHEERAPP_META_APP_SECRET": "app-secret",
    "CHEERAPP_META_ACCESS_TOKEN": "token",
    "CHEERAPP_META_PHONE_NUMBER_ID": "123",
})

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app import auth  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.db_models import AccountORM  # noqa: E402
from app.main import app  # noqa: E402

ADMIN = "972599000001"
FAN = "972599000002"
# Fresh per run: the 30 s resend wait outlives a run, so fixed numbers would collide on a quick re-run.
RESEND_A = f"9725991{uuid.uuid4().int % 100000:05d}"
RESEND_B = f"9725992{uuid.uuid4().int % 100000:05d}"
sent_codes: dict[str, str] = {}


@pytest.fixture(scope="module")
def client():
    auth.reset_settings_for_tests()

    async def fake_send(mobile, code):
        sent_codes[mobile] = code
        return True

    auth._send_code = fake_send
    with TestClient(app) as c:
        yield c
        c.portal.call(_cleanup)


async def _cleanup():
    async with SessionLocal() as s:
        await s.execute(delete(AccountORM).where(AccountORM.mobile_no.in_([ADMIN, FAN, RESEND_A, RESEND_B])))
        await s.commit()


async def _make_admin(mobile):
    async with SessionLocal() as s:
        a = (await s.execute(select(AccountORM).where(AccountORM.mobile_no == mobile))).scalar_one()
        a.role = "admin"
        await s.commit()


def ids():
    return {"X-Client-Identifier": str(uuid.uuid4()), "X-Session-Identifier": str(uuid.uuid4())}


def webhook_body(text, sender):
    return json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"from": sender, "type": "text", "text": {"body": text}, "id": "wamid.x"}]}}]}]}).encode()


def signed(body):
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


def login_with_code(client, mobile):
    h = ids()
    assert client.post("/auth/otp/request", json={"mobileNo": mobile}, headers=h).status_code == 200
    r = client.post("/auth/otp/verify", json={"mobileNo": mobile, "code": sent_codes[mobile]}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_normalize_mobile():
    assert auth.normalize_mobile("050-123 4567") == "972501234567"
    assert auth.normalize_mobile("+972 50 123 4567") == "972501234567"
    assert auth.normalize_mobile("00972501234567") == "972501234567"
    assert auth.normalize_mobile("12") == ""


def test_whatsapp_pairing(client):
    h = ids()
    r = client.post("/auth/pairing/start", headers=h)
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("https://wa.me/972500000001?text=pair_client_cheerapp_")
    assert "%21%21testcheerapp%21%21" in url  # env marker for RefPortal's forwarder

    assert client.post("/auth/pairing/poll", headers=h).json() is None  # not yet

    text = f"pair_client_cheerapp_{h['X-Client-Identifier']}_{h['X-Session-Identifier']}!!testcheerapp!!"
    body = webhook_body(text, FAN)
    assert client.post("/meta/incomingWebhook", content=body, headers={"Content-Type": "application/json"}).status_code == 403
    assert client.post("/meta/incomingWebhook", content=body, headers=signed(body)).json() == {"status": "paired"}

    tokens = client.post("/auth/pairing/poll", headers=h).json()
    assert tokens["account"]["mobileNo"] == FAN and tokens["account"]["role"] == "fan"
    me = client.get("/auth/me", headers={"Authorization": "Bearer " + tokens["accessToken"]})
    assert me.json()["mobileNo"] == FAN
    # consumed: a second poll finds nothing
    assert client.post("/auth/pairing/poll", headers=h).status_code == 404


def test_other_apps_messages_ignored(client):
    body = webhook_body(f"pair_client_classx_{uuid.uuid4()}_{uuid.uuid4()}", FAN)
    assert client.post("/meta/incomingWebhook", content=body, headers=signed(body)).json()["status"] == "ignored"


def test_code_login_wrong_code_and_admin_guard(client):
    h = ids()
    client.post("/auth/otp/request", json={"mobileNo": "0599000001"}, headers=h)
    bad = client.post("/auth/otp/verify", json={"mobileNo": ADMIN, "code": "000000x"}, headers=h)
    assert bad.status_code == 400
    # cooldown
    assert client.post("/auth/otp/request", json={"mobileNo": ADMIN}, headers=h).status_code == 429
    ok = client.post("/auth/otp/verify", json={"mobileNo": ADMIN, "code": sent_codes[ADMIN]}, headers=h)
    assert ok.status_code == 200
    fan_token = ok.json()["accessToken"]

    # write endpoints: anonymous 401, fan 403, admin 200
    assert client.get("/events").status_code == 401
    assert client.get("/events", headers={"Authorization": "Bearer " + fan_token}).status_code == 403
    client.portal.call(_make_admin, ADMIN)
    assert client.get("/events", headers={"Authorization": "Bearer " + fan_token}).status_code == 200
    assert client.get("/clients", headers={"Authorization": "Bearer junk"}).status_code == 401
    # fan endpoints stay open
    assert client.get("/time").status_code == 200


def test_refresh_and_logout_revokes(client):
    t = login_with_code(client, FAN)
    auth_h = {"Authorization": "Bearer " + t["accessToken"]}
    r = client.post("/auth/refresh", json={"refreshToken": t["refreshToken"]})
    assert r.status_code == 200
    assert client.post("/auth/refresh", json={"refreshToken": t["accessToken"]}).status_code == 401
    assert client.post("/auth/logout", headers=auth_h).status_code == 204
    assert client.get("/auth/me", headers=auth_h).status_code == 401
    assert client.post("/auth/refresh", json={"refreshToken": t["refreshToken"]}).status_code == 401


def test_code_still_works_after_a_refused_resend(client):
    """The page/app may start a new login attempt for a resend the cooldown refuses; the code
    that was actually sent must still verify from the same device."""
    cid = str(uuid.uuid4())
    first = {"X-Client-Identifier": cid, "X-Session-Identifier": str(uuid.uuid4())}
    second = {"X-Client-Identifier": cid, "X-Session-Identifier": str(uuid.uuid4())}
    mobile = RESEND_A
    assert client.post("/auth/otp/request", json={"mobileNo": mobile}, headers=first).status_code == 200
    assert client.post("/auth/otp/request", json={"mobileNo": mobile}, headers=second).status_code == 429
    r = client.post("/auth/otp/verify", json={"mobileNo": mobile, "code": sent_codes[mobile], "platform": "web"}, headers=second)
    assert r.status_code == 200, r.text
    # another device can't use it
    client.post("/auth/otp/request", json={"mobileNo": RESEND_B}, headers=first)
    other = {"X-Client-Identifier": str(uuid.uuid4()), "X-Session-Identifier": str(uuid.uuid4())}
    r = client.post("/auth/otp/verify", json={"mobileNo": RESEND_B, "code": sent_codes[RESEND_B]}, headers=other)
    assert r.status_code == 400
