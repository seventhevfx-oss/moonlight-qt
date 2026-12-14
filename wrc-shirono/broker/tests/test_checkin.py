"""Daily check-in: devices connect only during a shift started with SSO."""

from __future__ import annotations

import sqlite3
import time
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from shirono_broker.app import create_app
from shirono_broker.config import Settings
from shirono_broker.db import Database
from shirono_broker.secrets_box import SecretBox
from shirono_broker.sunshine import SunshineClient

from .fake_sunshine import FakeSunshine
from .test_broker import ADMIN, ARTIST, add_workstation, assign, csrf_of, login

HOUR = 3600


def make_env(tmp_path, daily_checkin=True):
    hosts = {"ws-07.wrc": FakeSunshine(), "ws-08.wrc": FakeSunshine()}
    settings = Settings(
        database_path=str(tmp_path / "t.db"), secret_key="test-secret-key-0123456789", dev_login=True,
        secure_cookies=False, admin_emails=[ADMIN], allow_insecure_tls=True,
        daily_checkin=daily_checkin, shift_hours=10,
    )

    def factory(ws):
        fake = hosts[urlparse(ws["api_url"]).hostname]
        pw = SecretBox(settings.secret_key).decrypt(ws["api_password_enc"])
        return SunshineClient(ws["api_url"], ws["api_username"], pw, transport=httpx.MockTransport(fake.handle))

    return create_app(settings, client_factory=factory), hosts


def paired_artist(app, hosts, ws_count=1):
    admin = login(app, ADMIN)
    ids = [add_workstation(admin)]
    if ws_count > 1:
        ids.append(add_workstation(admin, "WS-COMP-08", "ws-08.wrc"))
    for ws_id in ids:
        assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    for ws_id, host in zip(ids, ["ws-07.wrc", "ws-08.wrc"]):
        hosts[host].start_pairing("asha", "10.0.5.20", "4821")
        r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "device_label": "Home laptop",
                                                 "csrf": csrf_of(artist, f"/pair/{ws_id}")}, follow_redirects=False)
        assert r.status_code == 303, r.text
    return admin, artist, ids


def host_enabled(hosts, host="ws-07.wrc"):
    return hosts[host].clients[0]["enabled"]


@pytest.fixture()
def env(tmp_path):
    return make_env(tmp_path)


def test_pairing_starts_a_shift(env):
    app, hosts = env
    _, artist, _ = paired_artist(app, hosts)
    row = app.state.db.one("SELECT * FROM pairings")
    assert abs(row["access_until"] - (time.time() + 10 * HOUR)) < 60
    assert host_enabled(hosts)
    assert "You can connect until" in artist.get("/").text


def test_shift_expiry_turns_devices_off_on_every_host(env):
    app, hosts = env
    paired_artist(app, hosts, ws_count=2)
    service = app.state.service

    assert service.sync_access(now=time.time() + 9 * HOUR) == 0
    assert host_enabled(hosts, "ws-07.wrc") and host_enabled(hosts, "ws-08.wrc")

    assert service.sync_access(now=time.time() + 11 * HOUR) == 0
    assert not host_enabled(hosts, "ws-07.wrc") and not host_enabled(hosts, "ws-08.wrc")
    actions = [r["action"] for r in app.state.db.query("SELECT action FROM audit")]
    assert actions.count("access_off") == 2

    # Running again changes nothing and calls no host.
    calls_before = len(hosts["ws-07.wrc"].calls)
    assert service.sync_access(now=time.time() + 12 * HOUR) == 0
    assert len(hosts["ws-07.wrc"].calls) == calls_before


def test_artist_starts_and_ends_shift(env):
    app, hosts = env
    _, artist, _ = paired_artist(app, hosts)
    app.state.service.sync_access(now=time.time() + 11 * HOUR)  # yesterday's shift ended
    app.state.db.execute("UPDATE pairings SET access_until = 0")
    assert not host_enabled(hosts)
    assert "Start your shift to connect" in artist.get("/").text

    r = artist.post("/shift/start", data={"csrf": csrf_of(artist, "/")}, follow_redirects=False)
    assert r.status_code == 303
    assert host_enabled(hosts)
    assert "You can connect until" in artist.get("/").text

    r = artist.post("/shift/end", data={"csrf": csrf_of(artist, "/")}, follow_redirects=False)
    assert r.status_code == 303
    assert not host_enabled(hosts)
    actions = [r["action"] for r in app.state.db.query("SELECT action FROM audit")]
    assert "shift_started" in actions and "shift_ended" in actions


def test_shift_needs_csrf(env):
    app, hosts = env
    _, artist, _ = paired_artist(app, hosts)
    assert artist.post("/shift/end", data={}).status_code == 400
    assert host_enabled(hosts)


def test_admin_can_end_someones_shift(env):
    app, hosts = env
    admin, _, _ = paired_artist(app, hosts)
    assert "until" in admin.get("/admin").text
    r = admin.post(f"/admin/users/{ARTIST}/end-shift", data={"csrf": csrf_of(admin, "/admin")},
                   follow_redirects=False)
    assert r.status_code == 303
    assert not host_enabled(hosts)


def test_offline_host_is_fixed_when_it_returns(env):
    app, hosts = env
    _, artist, _ = paired_artist(app, hosts)
    hosts["ws-07.wrc"].online = False
    artist.post("/shift/end", data={"csrf": csrf_of(artist, "/")})
    row = app.state.db.one("SELECT * FROM pairings")
    assert row["host_enabled"] == 1 and row["sync_error"]
    assert "workstation offline" in artist.get("/").text

    # Repeated failures are audited once, not every minute.
    app.state.service.sync_access()
    app.state.service.sync_access()
    failures = [r for r in app.state.db.query("SELECT action FROM audit") if r["action"] == "access_sync_failed"]
    assert len(failures) == 1

    hosts["ws-07.wrc"].online = True
    assert app.state.service.sync_access() == 0
    assert not host_enabled(hosts)
    assert app.state.db.one("SELECT sync_error FROM pairings")["sync_error"] == ""


def test_device_removed_on_host_is_reported(env):
    app, hosts = env
    paired_artist(app, hosts)
    hosts["ws-07.wrc"].clients.clear()
    assert app.state.service.sync_access(now=time.time() + 11 * HOUR) == 1
    assert "not found" in app.state.db.one("SELECT sync_error FROM pairings")["sync_error"]


def test_checkin_can_be_turned_off(tmp_path):
    app, hosts = make_env(tmp_path, daily_checkin=False)
    _, artist, _ = paired_artist(app, hosts)
    assert "Start your shift" not in artist.get("/").text
    assert artist.post("/shift/start", data={"csrf": csrf_of(artist, "/")}).status_code == 404
    assert app.state.service.sync_access(now=time.time() + 100 * HOUR) == 0
    assert host_enabled(hosts)


def test_build_01_database_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE pairings (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL,
            workstation_id INTEGER NOT NULL, client_uuid TEXT NOT NULL, client_name TEXT NOT NULL,
            device_label TEXT NOT NULL, created_at REAL NOT NULL, revoke_pending INTEGER NOT NULL DEFAULT 0);
        INSERT INTO pairings (email, workstation_id, client_uuid, client_name, device_label, created_at)
            VALUES ('a@wrcstudios.com', 1, 'U1', 'n', 'Laptop', 0);
    """)
    conn.commit()
    conn.close()
    db = Database(str(path))
    row = db.one("SELECT * FROM pairings")
    assert row["access_until"] == 0 and row["host_enabled"] == 1 and row["sync_error"] == ""


def test_background_loop_ends_expired_shifts(tmp_path):
    app, hosts = make_env(tmp_path)
    paired_artist(app, hosts)
    app.state.db.execute("UPDATE pairings SET access_until = ?", (time.time() - 1,))  # shift just ended
    app.state.settings.sync_interval = 0.05
    with TestClient(app):
        deadline = time.time() + 5
        while host_enabled(hosts) and time.time() < deadline:
            time.sleep(0.05)
    assert not host_enabled(hosts)


def age_signin(client: TestClient, app, minutes: float):
    """Makes the browser session look like it signed in `minutes` ago."""
    # Starlette signs the session cookie, so rewrite it through the app's own middleware.
    from itsdangerous import TimestampSigner
    import base64, json
    signer = TimestampSigner(app.state.settings.secret_key)
    cookie = next(c for c in client.cookies.jar if c.name == "shirono_session")
    data = json.loads(base64.b64decode(signer.unsign(cookie.value)))
    data["login_at"] -= minutes * 60
    value = signer.sign(base64.b64encode(json.dumps(data).encode())).decode()
    client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)
    client.cookies.set("shirono_session", value, domain=cookie.domain, path=cookie.path)


def test_starting_a_shift_needs_a_recent_signin(env):
    app, hosts = env
    _, artist, _ = paired_artist(app, hosts)
    artist.post("/shift/end", data={"csrf": csrf_of(artist, "/")})
    csrf = csrf_of(artist, "/")
    age_signin(artist, app, 120)

    r = artist.post("/shift/start", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?reauth=1"
    assert not host_enabled(hosts)

    # Signing in again lands the artist back on the page with the Start shift button.
    page = artist.get("/login?reauth=1").text
    assert "Sign in again to start your shift" in page
    r = artist.post("/login/dev", data={"email": ARTIST, "csrf": csrf_of(artist, "/login?reauth=1")},
                    follow_redirects=False)
    assert r.headers["location"] == "/?checkin=1"
    r = artist.post("/shift/start", data={"csrf": csrf_of(artist, "/")}, follow_redirects=False)
    assert r.status_code == 303 and host_enabled(hosts)


def test_pairing_on_an_old_signin_does_not_start_a_shift(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    csrf = csrf_of(artist, f"/pair/{ws_id}")
    age_signin(artist, app, 120)
    hosts["ws-07.wrc"].start_pairing("asha", "10.0.5.20", "4821")
    r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    assert not host_enabled(hosts)  # paired, but switched off until a shift is started
