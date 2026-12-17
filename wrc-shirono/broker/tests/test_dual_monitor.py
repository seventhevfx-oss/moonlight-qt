"""Dual monitor: a workstation's second screen is a second Sunshine on a second IP."""

from __future__ import annotations

import copy
import time
from urllib.parse import urlparse

import httpx
import pytest

from shirono_broker.app import create_app
from shirono_broker.config import Settings
from shirono_broker.secrets_box import SecretBox
from shirono_broker.service import screen2_api_url
from shirono_broker.sunshine import SunshineClient

from .fake_sunshine import FakeSunshine
from .test_broker import ADMIN, ARTIST, add_workstation, assign, csrf_of, login

HOUR = 3600
SCREEN1 = "ws-07.wrc"
SCREEN2 = "10.0.20.207"


@pytest.fixture()
def env(tmp_path):
    hosts = {SCREEN1: FakeSunshine(), SCREEN2: FakeSunshine()}
    settings = Settings(
        database_path=str(tmp_path / "t.db"), secret_key="test-secret-key-0123456789", dev_login=True,
        secure_cookies=False, admin_emails=[ADMIN], allow_insecure_tls=True, daily_checkin=True, shift_hours=10,
    )

    def factory(ws):
        fake = hosts[urlparse(ws["api_url"]).hostname]
        pw = SecretBox(settings.secret_key).decrypt(ws["api_password_enc"])
        return SunshineClient(ws["api_url"], ws["api_username"], pw, transport=httpx.MockTransport(fake.handle))

    app = create_app(settings, client_factory=factory)
    # Manual screen-2 pairing tests: no background auto-pairing unless a test turns it on
    app.state.service.screen2_autopair_wait = 0
    return app, hosts


def pair(artist, ws_id, host, pin="4821", label="Home laptop"):
    host.start_pairing("asha", "10.0.5.20", pin)
    return artist.post(f"/pair/{ws_id}", data={"pin": pin, "device_label": label,
                                               "csrf": csrf_of(artist, f"/pair/{ws_id}")}, follow_redirects=False)


def set_screen2(admin, ws_id, address):
    return admin.post(f"/admin/workstations/{ws_id}/screen2",
                      data={"screen2_address": address, "csrf": csrf_of(admin, f"/admin/workstations/{ws_id}")},
                      follow_redirects=False)


def test_screen2_url_keeps_scheme_and_port():
    assert screen2_api_url("https://192.168.2.11:47990", "192.168.2.111") == "https://192.168.2.111:47990"
    assert screen2_api_url("https://ws-07.wrc:47990/", "10.0.20.207") == "https://10.0.20.207:47990/"


def test_pair_both_screens_then_shift_and_revoke_follow(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    assert set_screen2(admin, ws_id, SCREEN2).status_code == 303
    artist = login(app, ARTIST)

    # Screen 1 first, then screen 2 (the client asks for a second PIN in Dual mode)
    assert pair(artist, ws_id, hosts[SCREEN1]).status_code == 303
    assert pair(artist, ws_id, hosts[SCREEN2], pin="7712").status_code == 303
    row = app.state.db.one("SELECT * FROM pairings")
    assert row["screen2_uuid"] == hosts[SCREEN2].clients[0]["uuid"]
    assert hosts[SCREEN2].clients[0]["name"].endswith("(screen 2)")
    assert hosts[SCREEN1].clients[0]["enabled"] and hosts[SCREEN2].clients[0]["enabled"]
    assert app.state.db.query("SELECT COUNT(*) AS n FROM pairings")[0]["n"] == 1

    # Shift ends: both screens are switched off
    assert app.state.service.sync_access(now=time.time() + 11 * HOUR) == 0
    assert not hosts[SCREEN1].clients[0]["enabled"] and not hosts[SCREEN2].clients[0]["enabled"]

    # Removing the device unpairs it from both screens
    pid = row["id"]
    r = admin.post(f"/admin/pairings/{pid}/revoke", data={"csrf": csrf_of(admin, "/admin")}, follow_redirects=False)
    assert r.status_code == 303
    assert hosts[SCREEN1].clients == [] and hosts[SCREEN2].clients == []
    assert app.state.db.one("SELECT * FROM pairings") is None


def test_screen2_needs_screen1_first(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    set_screen2(admin, ws_id, SCREEN2)
    artist = login(app, ARTIST)
    r = pair(artist, ws_id, hosts[SCREEN2])
    assert r.status_code == 400
    assert "Pair the main screen first" in r.text
    assert hosts[SCREEN2].clients == []  # nothing was approved


def test_devices_copied_by_setup_script_are_linked(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    assert pair(artist, ws_id, hosts[SCREEN1]).status_code == 303

    # Setup-DualMonitor.ps1 copies screen 1's paired devices (same ids) to screen 2
    hosts[SCREEN2].clients = copy.deepcopy(hosts[SCREEN1].clients)
    hosts[SCREEN2].clients[0]["enabled"] = True
    app.state.service.end_shift(ARTIST, ADMIN)  # screen 1 off; screen 2 still on from the copy
    assert set_screen2(admin, ws_id, SCREEN2).status_code == 303
    row = app.state.db.one("SELECT * FROM pairings")
    assert row["screen2_uuid"] == row["client_uuid"]
    assert not hosts[SCREEN2].clients[0]["enabled"]  # brought in line with screen 1


def test_screen2_offline_is_retried(env):
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    set_screen2(admin, ws_id, SCREEN2)
    artist = login(app, ARTIST)
    pair(artist, ws_id, hosts[SCREEN1])
    pair(artist, ws_id, hosts[SCREEN2], pin="7712")

    hosts[SCREEN2].online = False
    assert app.state.service.sync_access(now=time.time() + 11 * HOUR) == 1
    assert app.state.db.one("SELECT * FROM pairings")["host_enabled"] == 1  # not marked done
    hosts[SCREEN2].online = True
    assert app.state.service.sync_access(now=time.time() + 11 * HOUR) == 0
    assert not hosts[SCREEN2].clients[0]["enabled"]


def test_bad_screen2_address_rejected(env):
    app, _ = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    set_screen2(admin, ws_id, "not an ip")
    assert app.state.db.one("SELECT screen2_address FROM workstations")["screen2_address"] == ""


def test_copied_device_can_still_pair_screen2_with_pin(env):
    """The client must pair screen 2 once (to learn its id) even if the device was copied."""
    app, hosts = env
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    artist = login(app, ARTIST)
    assert pair(artist, ws_id, hosts[SCREEN1]).status_code == 303

    hosts[SCREEN2].clients = copy.deepcopy(hosts[SCREEN1].clients)
    set_screen2(admin, ws_id, SCREEN2)
    copied_uuid = hosts[SCREEN2].clients[0]["uuid"]
    assert app.state.db.one("SELECT screen2_uuid FROM pairings")["screen2_uuid"] == copied_uuid

    r = pair(artist, ws_id, hosts[SCREEN2], pin="5150")
    assert r.status_code == 303, r.text
    uuids = [c["uuid"] for c in hosts[SCREEN2].clients]
    assert copied_uuid not in uuids and len(uuids) == 1
    assert app.state.db.one("SELECT screen2_uuid FROM pairings")["screen2_uuid"] == uuids[0]


def test_screen2_pairs_by_itself_with_the_same_pin(env):
    """The artist enters one PIN: the client reuses it for screen 2 and the broker approves it."""
    app, hosts = env
    service = app.state.service
    service.screen2_autopair_wait = 5
    service.screen2_autopair_poll = 0.05
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    set_screen2(admin, ws_id, SCREEN2)
    artist = login(app, ARTIST)

    r = pair(artist, ws_id, hosts[SCREEN1], pin="4821")
    assert r.status_code == 303
    # WRC SHIRONO asks screen 2 a moment later with the same PIN
    time.sleep(0.2)
    hosts[SCREEN2].start_pairing("asha", "10.0.5.20", "4821")
    service.last_autopair_thread.join(timeout=5)

    row = app.state.db.one("SELECT * FROM pairings")
    assert row["screen2_uuid"] == hosts[SCREEN2].clients[0]["uuid"]
    assert hosts[SCREEN2].clients[0]["name"].endswith("(screen 2)")
    actions = [a["action"] for a in app.state.db.query("SELECT action FROM audit ORDER BY id")]
    assert "paired_screen2_auto" in actions


def test_screen2_autopair_gives_up_quietly(env):
    app, hosts = env
    service = app.state.service
    service.screen2_autopair_wait = 0.3
    service.screen2_autopair_poll = 0.05
    admin = login(app, ADMIN)
    ws_id = add_workstation(admin)
    assign(admin, ARTIST, ws_id)
    set_screen2(admin, ws_id, SCREEN2)
    artist = login(app, ARTIST)
    assert pair(artist, ws_id, hosts[SCREEN1]).status_code == 303
    service.last_autopair_thread.join(timeout=5)
    assert app.state.db.one("SELECT screen2_uuid FROM pairings")["screen2_uuid"] == ""
    actions = [a["action"] for a in app.state.db.query("SELECT action FROM audit ORDER BY id")]
    assert "screen2_autopair_timeout" in actions
