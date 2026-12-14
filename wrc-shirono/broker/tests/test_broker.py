"""End-to-end tests: browser -> broker -> (fake) Sunshine hosts."""

from __future__ import annotations

import re
import time
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from shirono_broker.app import create_app
from shirono_broker.config import Settings
from shirono_broker.sunshine import SunshineClient, normalize_address

from .fake_sunshine import FakeSunshine

ADMIN = "it.admin@wrcstudios.com"
ARTIST = "asha@wrcstudios.com"
CERT_PLACEHOLDER = ""  # tests inject a transport, so TLS pinning is not exercised here


@pytest.fixture()
def env(tmp_path):
    hosts = {"ws-07.wrc": FakeSunshine(), "ws-08.wrc": FakeSunshine()}

    def factory(ws: dict) -> SunshineClient:
        from shirono_broker.secrets_box import SecretBox

        host = urlparse(ws["api_url"]).hostname
        fake = hosts[host]
        password = SecretBox(settings.secret_key).decrypt(ws["api_password_enc"])
        return SunshineClient(ws["api_url"], ws["api_username"], password,
                              transport=httpx.MockTransport(fake.handle))

    settings = Settings(
        database_path=str(tmp_path / "test.db"),
        secret_key="test-secret-key-0123456789",
        dev_login=True,
        secure_cookies=False,
        admin_emails=[ADMIN],
        allowed_domains=["wrcstudios.com"],
        allow_insecure_tls=True,
    )
    app = create_app(settings, client_factory=factory)
    return app, hosts


def csrf_of(client: TestClient, path: str = "/login") -> str:
    html = client.get(path).text
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(app, email: str) -> TestClient:
    client = TestClient(app, client=("10.0.5.20", 50000))
    r = client.post("/login/dev", data={"email": email, "csrf": csrf_of(client)}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return client


def add_workstation(admin: TestClient, name="WS-ANIM-07", host="ws-07.wrc", password="secret"):
    r = admin.post("/admin/workstations", data={
        "name": name, "api_url": f"https://{host}:47990", "stream_address": host,
        "api_username": "admin", "api_password": password, "cert_pem": CERT_PLACEHOLDER,
        "csrf": csrf_of(admin, "/admin"),
    }, follow_redirects=False)
    assert r.status_code == 303
    return admin.app.state.db.one("SELECT * FROM workstations WHERE name = ?", (name,))["id"]


def assign(admin: TestClient, email: str, ws_id: int):
    r = admin.post("/admin/assignments", data={"email": email, "workstation_id": ws_id,
                                               "csrf": csrf_of(admin, "/admin")}, follow_redirects=False)
    assert r.status_code == 303


def test_login_required_and_domain_restriction(env):
    app, _ = env
    anon = TestClient(app)
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")

    outsider = TestClient(app)
    r = outsider.post("/login/dev", data={"email": "someone@gmail.com", "csrf": csrf_of(outsider)})
    assert r.status_code == 403


def test_forms_reject_missing_csrf(env):
    app, _ = env
    admin = login(app, ADMIN)
    r = admin.post("/admin/assignments", data={"email": ARTIST, "workstation_id": 1})
    assert r.status_code == 400


def test_artists_cannot_open_admin(env):
    app, _ = env
    artist = login(app, ARTIST)
    assert artist.get("/admin").status_code == 403


def test_full_pairing_flow_and_revocation(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)

    artist = login(app, ARTIST)
    home = artist.get("/").text
    assert "WS-ANIM-07" in home and "ws-07.wrc" in home

    # The artist clicks the workstation in the client, which waits with PIN 4821.
    hosts["ws-07.wrc"].start_pairing("asha-laptop", "::ffff:10.0.5.20", "4821")
    r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "device_label": "Home laptop",
                                             "csrf": csrf_of(artist, f"/pair/{ws_id}")}, follow_redirects=False)
    assert r.status_code == 303, r.text

    fake = hosts["ws-07.wrc"]
    assert len(fake.clients) == 1
    assert fake.clients[0]["name"] == f"SHIRONO {ARTIST} - Home laptop"
    record = app.state.db.one("SELECT * FROM pairings")
    assert record["client_uuid"] == fake.clients[0]["uuid"]

    # Removing the assignment unpairs the device from the host.
    r = admin.post("/admin/assignments/remove", data={"email": ARTIST, "workstation_id": ws_id,
                                                      "csrf": csrf_of(admin, "/admin")}, follow_redirects=False)
    assert r.status_code == 303
    assert fake.clients == []
    assert app.state.db.one("SELECT COUNT(*) AS n FROM pairings")["n"] == 0
    actions = [r["action"] for r in app.state.db.query("SELECT action FROM audit")]
    assert {"paired", "unassigned", "revoked"} <= set(actions)

    # And the artist can no longer pair with it.
    assert artist.get(f"/pair/{ws_id}").status_code == 404


def test_wrong_pin_is_refused(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    hosts["ws-07.wrc"].start_pairing("asha-laptop", "10.0.5.20", "4821")
    r = artist.post(f"/pair/{ws_id}", data={"pin": "1111", "csrf": csrf_of(artist, f"/pair/{ws_id}")})
    assert r.status_code == 400 and "Pairing failed" in r.text
    assert hosts["ws-07.wrc"].clients == []


def test_cannot_pair_unassigned_workstation(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    artist = login(app, ARTIST)
    hosts["ws-07.wrc"].start_pairing("asha-laptop", "10.0.5.20", "4821")
    r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "csrf": csrf_of(artist, "/")})
    assert r.status_code == 404
    assert hosts["ws-07.wrc"].clients == []


def test_several_waiting_devices_asks_artist_to_choose(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    fake = hosts["ws-07.wrc"]
    fake.start_pairing("other-pc", "10.0.9.1", "1234")
    mine = fake.start_pairing("asha-desktop", "10.0.9.2", "4821")  # artist's browser is on another IP

    r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "csrf": csrf_of(artist, f"/pair/{ws_id}")})
    assert r.status_code == 200 and "More than one device" in r.text

    r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "pairing_id": mine,
                                             "csrf": csrf_of(artist, f"/pair/{ws_id}")}, follow_redirects=False)
    assert r.status_code == 303
    assert len(fake.clients) == 1 and len(fake.pending) == 1


def test_disabling_user_unpairs_everywhere_and_ends_session(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws7 = add_workstation(admin)
    ws8 = add_workstation(admin, "WS-COMP-08", "ws-08.wrc")
    assign(admin, ARTIST, ws7)
    assign(admin, ARTIST, ws8)
    artist = login(app, ARTIST)
    for ws_id, host in ((ws7, "ws-07.wrc"), (ws8, "ws-08.wrc")):
        hosts[host].start_pairing("asha", "10.0.5.20", "4821")
        r = artist.post(f"/pair/{ws_id}", data={"pin": "4821", "csrf": csrf_of(artist, f"/pair/{ws_id}")},
                        follow_redirects=False)
        assert r.status_code == 303

    r = admin.post(f"/admin/users/{ARTIST}/disable", data={"csrf": csrf_of(admin, "/admin")}, follow_redirects=False)
    assert r.status_code == 303
    assert hosts["ws-07.wrc"].clients == [] and hosts["ws-08.wrc"].clients == []

    r = artist.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_offline_host_marks_revocation_pending_then_retries(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    fake = hosts["ws-07.wrc"]
    fake.start_pairing("asha", "10.0.5.20", "4821")
    artist.post(f"/pair/{ws_id}", data={"pin": "4821", "csrf": csrf_of(artist, f"/pair/{ws_id}")})

    fake.online = False
    admin.post("/admin/assignments/remove", data={"email": ARTIST, "workstation_id": ws_id,
                                                  "csrf": csrf_of(admin, "/admin")})
    row = app.state.db.one("SELECT * FROM pairings")
    assert row["revoke_pending"] == 1
    assert "still need to be unpaired" in admin.get("/admin").text

    fake.online = True
    admin.post("/admin/revocations/retry", data={"csrf": csrf_of(admin, "/admin")})
    assert app.state.db.one("SELECT COUNT(*) AS n FROM pairings")["n"] == 0
    assert fake.clients == []


def test_reconcile_finds_and_removes_unmanaged_devices(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    rogue = hosts["ws-07.wrc"].add_unmanaged_client("someone's tablet")
    page = admin.get(f"/admin/workstations/{ws_id}").text
    assert "not paired through SHIRONO" in page and "someone&#39;s tablet" in page

    r = admin.post(f"/admin/workstations/{ws_id}/unmanaged/{rogue}/unpair",
                   data={"csrf": csrf_of(admin, "/admin")}, follow_redirects=False)
    assert r.status_code == 303
    assert hosts["ws-07.wrc"].clients == []


def test_wrong_sunshine_password_is_reported(env):
    app, _ = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin, password="wrong")
    page = admin.get(f"/admin/workstations/{ws_id}").text
    assert "rejected the Sunshine admin username or password" in page


def test_passwords_are_encrypted_at_rest(env):
    app, _ = env
    admin = login(app, ADMIN)
    add_workstation(admin, password="super-secret-pw")
    raw = app.state.db.one("SELECT api_password_enc FROM workstations")["api_password_enc"]
    assert "super-secret-pw" not in raw


def test_session_expires(env):
    app, _ = env
    artist = login(app, ARTIST)
    assert artist.get("/", follow_redirects=False).status_code == 200
    app.state.settings.session_hours = 0
    time.sleep(0.01)
    assert artist.get("/", follow_redirects=False).status_code == 303


def test_normalize_address():
    assert normalize_address("::ffff:10.1.2.3") == "10.1.2.3"
    assert normalize_address("10.1.2.3") == "10.1.2.3"
    assert normalize_address("fe80::1") == "fe80::1"
