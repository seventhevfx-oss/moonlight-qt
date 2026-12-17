"""Business rules: pairing, revoking access and reconciling hosts. No web code here."""

from __future__ import annotations

import ipaddress
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from .db import Database
from .secrets_box import SecretBox
from .sunshine import PendingPairing, SunshineClient, SunshineError

PIN_RE = re.compile(r"^\d{4}$")
CLIENT_NAME_PREFIX = "SHIRONO"


class PairingError(Exception):
    """Pairing could not be completed; the message is shown to the artist."""


@dataclass
class ChooseDevice:
    """More than one device is waiting to pair; the artist must pick theirs."""

    pending: list[PendingPairing]


ClientFactory = Callable[[dict], SunshineClient]


def clean_label(label: str) -> str:
    label = re.sub(r"[^\w .\-()]", "", label or "").strip()
    return label[:40] or "Device"


def client_name_for(email: str, label: str) -> str:
    return f"{CLIENT_NAME_PREFIX} {email} - {label}"[:128]


def clean_screen2_address(address: str) -> str:
    """Validates the screen-2 IP ('' clears it)."""
    address = (address or "").strip()
    if not address:
        return ""
    try:
        return str(ipaddress.ip_address(address))
    except ValueError as exc:
        raise ValueError("Screen 2 address must be an IP address, e.g. 192.168.2.111.") from exc


def screen2_api_url(api_url: str, screen2_address: str) -> str:
    """Screen 1's Sunshine URL with the host replaced by screen 2's IP (same port)."""
    parts = urlsplit(api_url)
    host = f"[{screen2_address}]" if ":" in screen2_address else screen2_address
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class BrokerService:
    def __init__(
        self,
        db: Database,
        box: SecretBox,
        client_factory: ClientFactory,
        pairing_timeout: float = 30.0,
        daily_checkin: bool = True,
        shift_hours: float = 10.0,
    ):
        self.db = db
        self.box = box
        self._factory = client_factory
        self.pairing_timeout = pairing_timeout
        # Dual monitor: after screen 1 pairs, how long to wait for the client to ask
        # screen 2 (it reuses the same PIN), and how often to look
        self.screen2_autopair_wait = 90.0
        self.screen2_autopair_poll = 1.5
        self.last_autopair_thread: threading.Thread | None = None
        self.daily_checkin = daily_checkin
        self.shift_hours = shift_hours

    def client_for(self, workstation) -> SunshineClient:
        return self._factory(dict(workstation))

    # ---- dual monitor: screen 2 is a second Sunshine on the same workstation ----------

    @staticmethod
    def has_screen2(workstation) -> bool:
        return bool(workstation and workstation["screen2_address"])

    def screen2_client_for(self, workstation) -> SunshineClient:
        """Client for the workstation's screen-2 Sunshine (same login and certificate)."""
        ws = dict(workstation)
        ws["api_url"] = screen2_api_url(ws["api_url"], ws["screen2_address"])
        ws["stream_address"] = ws["screen2_address"]
        return self._factory(ws)

    def set_screen2(self, ws_id: int, address: str, actor: str, ip: str = "") -> int:
        """Sets or clears a workstation's screen-2 address.

        Devices paired before screen 2 was set up are already on it (the setup script
        copies screen 1's paired devices), so they are linked here by their id.
        Returns how many devices were linked.
        """
        ws = self.workstation(ws_id)
        if ws is None:
            raise ValueError("Unknown workstation.")
        address = clean_screen2_address(address)
        self.db.execute("UPDATE workstations SET screen2_address = ? WHERE id = ?", (address, ws_id))
        if not address:
            self.db.execute("UPDATE pairings SET screen2_uuid = '' WHERE workstation_id = ?", (ws_id,))
            self.db.audit(actor, "screen2_removed", ws["name"], "", ip)
            return 0
        self.db.audit(actor, "screen2_set", ws["name"], address, ip)
        ws = self.workstation(ws_id)
        linked = 0
        with self.screen2_client_for(ws) as client2:
            on_screen2 = {c.uuid for c in client2.list_clients()}
            for row in self.db.query(
                "SELECT * FROM pairings WHERE workstation_id = ? AND revoke_pending = 0", (ws_id,)
            ):
                if row["client_uuid"] in on_screen2:
                    client2.set_enabled(row["client_uuid"], bool(row["host_enabled"]))
                    self.db.execute("UPDATE pairings SET screen2_uuid = ? WHERE id = ?",
                                    (row["client_uuid"], row["id"]))
                    linked += 1
        if linked:
            self.db.audit(actor, "screen2_linked", ws["name"], f"{linked} device(s)", ip)
        return linked

    # ---- lookups -------------------------------------------------------------

    def workstation(self, ws_id: int):
        return self.db.one("SELECT * FROM workstations WHERE id = ?", (ws_id,))

    def is_assigned(self, email: str, ws_id: int) -> bool:
        return self.db.one(
            "SELECT 1 FROM assignments WHERE email = ? AND workstation_id = ?", (email, ws_id)
        ) is not None

    # ---- pairing -------------------------------------------------------------

    def pair(
        self,
        email: str,
        ws_id: int,
        pin: str,
        device_label: str,
        client_ip: str,
        pairing_id: str | None = None,
        fresh_signin: bool = True,
    ) -> int | ChooseDevice:
        """Approves the artist's waiting pairing request on their assigned workstation.

        Returns the new pairing's id, or ChooseDevice when the artist must pick a request.
        """
        ws = self.workstation(ws_id)
        if ws is None or not self.is_assigned(email, ws_id):
            raise PairingError("This workstation is not assigned to you.")
        pin = (pin or "").strip()
        if not PIN_RE.match(pin):
            raise PairingError("Enter the 4-digit PIN that the client shows.")
        label = clean_label(device_label)

        # Dual monitor: if screen 1 has no waiting request, the artist may be pairing screen 2
        if self.has_screen2(ws):
            with self.client_for(ws) as client:
                try:
                    waiting_on_1 = client.pending_pairings()
                except SunshineError as exc:
                    raise PairingError(str(exc)) from exc
            if pairing_id:
                waiting_on_1 = [p for p in waiting_on_1 if p.id == pairing_id]
            if not waiting_on_1:
                return self._pair_screen2(email, ws, pin, label, client_ip, pairing_id)

        with self.client_for(ws) as client:
            try:
                pending = client.pending_pairings()
            except SunshineError as exc:
                raise PairingError(str(exc)) from exc
            if not pending:
                raise PairingError(
                    "No device is waiting to pair. In the client, add the workstation and click it to "
                    "start pairing, then enter the PIN here within a minute or two."
                )

            if pairing_id:
                chosen = next((p for p in pending if p.id == pairing_id), None)
                if chosen is None:
                    raise PairingError("That pairing request has expired. Start pairing again in the client.")
            else:
                same_ip = [p for p in pending if p.address == client_ip]
                if len(same_ip) == 1:
                    chosen = same_ip[0]
                elif len(pending) == 1:
                    chosen = pending[0]
                else:
                    return ChooseDevice(pending=pending)

            name = client_name_for(email, label)
            try:
                before = {c.uuid for c in client.list_clients()}
                approved = client.submit_pin(chosen.id, pin, name, timeout=self.pairing_timeout)
            except SunshineError as exc:
                raise PairingError(str(exc)) from exc

            if not approved:
                self.db.audit(email, "pair_failed", ws["name"], f"device={label}", client_ip)
                raise PairingError("Pairing failed. Check the PIN and try again; the PIN changes each attempt.")

            try:
                after = client.list_clients()
            except SunshineError as exc:
                raise PairingError(f"Paired, but the device list could not be read: {exc}") from exc

        new = [c for c in after if c.uuid not in before and c.name == name]
        if len(new) != 1:
            new = [c for c in after if c.uuid not in before]
        if len(new) != 1:
            self.db.audit(email, "pair_unidentified", ws["name"], f"device={label}", client_ip)
            raise PairingError(
                "The device paired, but the broker could not identify it. Ask an administrator to check "
                "this workstation's device list."
            )

        # A new device joins the artist's running shift. If they signed in moments ago
        # (SSO + MFA), pairing also starts a shift.
        now = time.time()
        access_until = 0.0
        if self.daily_checkin:
            access_until = self.shift_end(email)
            if fresh_signin:
                access_until = max(access_until, now + self.shift_hours * 3600)
        pairing_row = self.db.execute(
            """INSERT INTO pairings (email, workstation_id, client_uuid, client_name, device_label, created_at,
                                     access_until, host_enabled)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
            (email, ws_id, new[0].uuid, name, label, now, access_until),
        )
        self.db.audit(email, "paired", ws["name"], f"device={label} uuid={new[0].uuid}", client_ip)
        if self.daily_checkin and access_until <= now:
            self.sync_access(now=now, email=email)  # no shift running: switch the new device off now
        if self.has_screen2(ws):
            # Dual monitor: the client now asks screen 2 with the same PIN; approve it for the artist
            self.start_screen2_autopair(pairing_row, pin, client_ip)
        return pairing_row

    def _pair_screen2(self, email: str, ws, pin: str, label: str, client_ip: str,
                      pairing_id: str | None) -> int | ChooseDevice:
        """Approves a waiting request on the workstation's screen 2 and links it to the
        artist's device that is already paired with screen 1.

        A device can already be linked (the setup script copied it to screen 2) and still
        need this PIN: the client has to pair once to learn screen 2's own id. Then the
        new pairing replaces the copied one."""
        candidates = self.db.query(
            """SELECT * FROM pairings WHERE email = ? AND workstation_id = ? AND revoke_pending = 0
               AND screen2_uuid = '' ORDER BY created_at DESC""",
            (email, ws["id"]),
        )
        if not candidates:
            candidates = self.db.query(
                """SELECT * FROM pairings WHERE email = ? AND workstation_id = ? AND revoke_pending = 0
                   ORDER BY created_at DESC""",
                (email, ws["id"]),
            )
        try:
            with self.screen2_client_for(ws) as client2:
                pending = client2.pending_pairings()
                if not pending:
                    raise PairingError(
                        "No device is waiting to pair. In the client, click the workstation to start pairing, "
                        "then enter the PIN here within a minute or two."
                    )
                if not candidates:
                    raise PairingError(
                        "This is the workstation's second screen. Pair the main screen first, then the second one."
                    )
                same_label = [r for r in candidates if r["device_label"] == label]
                record = same_label[0] if same_label else candidates[0]

                if pairing_id:
                    chosen = next((p for p in pending if p.id == pairing_id), None)
                    if chosen is None:
                        raise PairingError("That pairing request has expired. Start pairing again in the client.")
                else:
                    same_ip = [p for p in pending if p.address == client_ip]
                    if len(same_ip) == 1:
                        chosen = same_ip[0]
                    elif len(pending) == 1:
                        chosen = pending[0]
                    else:
                        return ChooseDevice(pending=pending)

                self._approve_screen2(client2, ws, record, chosen, pin, email, client_ip, "paired_screen2")
        except SunshineError as exc:
            raise PairingError(f"Second screen: {exc}") from exc
        return record["id"]

    def _approve_screen2(self, client2, ws, record, chosen, pin: str, email: str, client_ip: str,
                         action: str) -> str:
        """Submits the PIN for a waiting request on screen 2 and links the new entry to the
        artist's device record. Returns the new screen-2 id."""
        name = (record["client_name"] + " (screen 2)")[:128]
        before = {c.uuid for c in client2.list_clients()}
        if not client2.submit_pin(chosen.id, pin, name, timeout=self.pairing_timeout):
            self.db.audit(email, "pair_failed", ws["name"], f"screen 2 device={record['device_label']}", client_ip)
            raise PairingError("Pairing failed. Check the PIN and try again; the PIN changes each attempt.")
        after = client2.list_clients()
        new = [c for c in after if c.uuid not in before and c.name == name] or \
              [c for c in after if c.uuid not in before]
        if len(new) != 1:
            self.db.audit(email, "pair_unidentified", ws["name"], "screen 2", client_ip)
            raise PairingError(
                "The second screen paired, but the broker could not identify it. Ask an administrator "
                "to check this workstation."
            )
        # Screen 2 follows the same shift as the device's screen 1
        client2.set_enabled(new[0].uuid, self.access_allowed(record))
        # Re-pairing a copied/linked device: remove the old entry on screen 2
        old_uuid = record["screen2_uuid"]
        if old_uuid and old_uuid != new[0].uuid:
            try:
                client2.unpair(old_uuid)
            except SunshineError:
                pass
        self.db.execute("UPDATE pairings SET screen2_uuid = ? WHERE id = ?", (new[0].uuid, record["id"]))
        self.db.audit(email, action, ws["name"], f"device={record['device_label']} uuid={new[0].uuid}", client_ip)
        return new[0].uuid

    def start_screen2_autopair(self, pairing_id: int, pin: str, client_ip: str) -> None:
        """Dual monitor: after screen 1 pairs, WRC SHIRONO asks screen 2 with the same PIN.
        This approves that request in the background, so the artist enters the PIN once."""
        thread = threading.Thread(target=self._screen2_autopair, args=(pairing_id, pin, client_ip),
                                  name="screen2-autopair", daemon=True)
        self.last_autopair_thread = thread
        thread.start()

    def _screen2_autopair(self, pairing_id: int, pin: str, client_ip: str) -> None:
        record = self.db.one("SELECT * FROM pairings WHERE id = ?", (pairing_id,))
        ws = self.workstation(record["workstation_id"]) if record else None
        if record is None or not self.has_screen2(ws):
            return
        deadline = time.monotonic() + self.screen2_autopair_wait
        while time.monotonic() < deadline:
            try:
                with self.screen2_client_for(ws) as client2:
                    pending = client2.pending_pairings()
                    # Only the request from the same PC; with one request, that one (the PIN
                    # must still match, so another device cannot slip in)
                    same_ip = [p for p in pending if p.address == client_ip]
                    chosen = same_ip[0] if len(same_ip) == 1 else (pending[0] if len(pending) == 1 else None)
                    if chosen is not None:
                        record = self.db.one("SELECT * FROM pairings WHERE id = ?", (pairing_id,))
                        if record is None:
                            return
                        self._approve_screen2(client2, ws, record, chosen, pin, record["email"], client_ip,
                                              "paired_screen2_auto")
                        return
            except PairingError:
                return
            except SunshineError:
                pass  # screen 2 not reachable yet: keep trying until the deadline
            time.sleep(self.screen2_autopair_poll)
        self.db.audit(record["email"], "screen2_autopair_timeout", ws["name"],
                      f"device={record['device_label']}", client_ip)

    # ---- daily check-in --------------------------------------------------------

    def access_allowed(self, pairing, now: float | None = None) -> bool:
        if not self.daily_checkin:
            return True
        return pairing["access_until"] > (now if now is not None else time.time())

    def shift_end(self, email: str) -> float:
        """When the artist's current shift ends (0 if no shift is running)."""
        row = self.db.one(
            "SELECT MAX(access_until) AS until FROM pairings WHERE email = ? AND revoke_pending = 0", (email,)
        )
        until = (row["until"] or 0) if row else 0
        return until if until > time.time() else 0

    def start_shift(self, email: str, actor: str, ip: str = "", now: float | None = None) -> tuple[float, int]:
        """Turns on all of the artist's devices until the end of the shift.

        Returns (shift end time, number of devices that could not be turned on yet).
        """
        now = now if now is not None else time.time()
        until = now + self.shift_hours * 3600
        self.db.execute(
            "UPDATE pairings SET access_until = ? WHERE email = ? AND revoke_pending = 0", (until, email)
        )
        self.db.audit(actor, "shift_started", email,
                      "until " + time.strftime("%Y-%m-%d %H:%M", time.localtime(until)), ip)
        return until, self.sync_access(now=now, email=email)

    def end_shift(self, email: str, actor: str, ip: str = "", now: float | None = None) -> int:
        """Turns off all of the artist's devices now. Live streams from them are ended."""
        self.db.execute("UPDATE pairings SET access_until = 0 WHERE email = ?", (email,))
        self.db.audit(actor, "shift_ended", email, "", ip)
        return self.sync_access(now=now, email=email)

    def sync_access(self, now: float | None = None, email: str | None = None) -> int:
        """Makes each host's enabled/disabled state match the shift rules.

        Runs every minute in the background, so shifts end on time and devices on hosts
        that were offline are fixed once the host comes back. Returns the number of
        devices that could not be updated.
        """
        now = now if now is not None else time.time()
        sql = "SELECT * FROM pairings WHERE revoke_pending = 0"
        params: tuple = ()
        if email:
            sql += " AND email = ?"
            params = (email,)
        by_ws: dict[int, list] = {}
        for row in self.db.query(sql, params):
            if int(self.access_allowed(row, now)) != row["host_enabled"]:
                by_ws.setdefault(row["workstation_id"], []).append(row)

        failures = 0
        for ws_id, rows in by_ws.items():
            ws = self.workstation(ws_id)
            done: set[int] = set()
            try:
                with self.client_for(ws) as client:
                    for row in rows:
                        want = self.access_allowed(row, now)
                        ok = client.set_enabled(row["client_uuid"], want)
                        if ok and row["screen2_uuid"] and self.has_screen2(ws):
                            # Dual monitor: screen 2 follows. If it cannot be reached, the change
                            # is retried next minute (setting screen 1 again does no harm).
                            with self.screen2_client_for(ws) as client2:
                                client2.set_enabled(row["screen2_uuid"], want)
                        done.add(row["id"])
                        if ok:
                            self.db.execute(
                                "UPDATE pairings SET host_enabled = ?, sync_error = '' WHERE id = ?",
                                (int(want), row["id"]),
                            )
                            self.db.audit("shirono", "access_on" if want else "access_off", ws["name"],
                                          f"{row['email']} {row['device_label']}")
                        else:
                            failures += 1
                            self.db.execute(
                                "UPDATE pairings SET sync_error = ? WHERE id = ?",
                                ("Device not found on the workstation", row["id"]),
                            )
            except SunshineError as exc:
                for row in rows:
                    if row["id"] in done:
                        continue
                    failures += 1
                    if not row["sync_error"]:  # audit the first failure only, not every minute
                        self.db.audit("shirono", "access_sync_failed", ws["name"],
                                      f"{row['email']} {row['device_label']}: {exc}")
                    self.db.execute("UPDATE pairings SET sync_error = ? WHERE id = ?", (str(exc)[:300], row["id"]))
        return failures

    # ---- revoking ------------------------------------------------------------

    def revoke_pairing(self, pairing_id: int, actor: str, reason: str, ip: str = "") -> bool:
        """Unpairs one device from its host. If the host is offline, marks it for retry."""
        row = self.db.one(
            """SELECT p.*, w.name AS ws_name FROM pairings p JOIN workstations w ON w.id = p.workstation_id
               WHERE p.id = ?""",
            (pairing_id,),
        )
        if row is None:
            return True
        ws = self.workstation(row["workstation_id"])
        errors = []
        try:
            with self.client_for(ws) as client:
                client.unpair(row["client_uuid"])
        except SunshineError as exc:
            errors.append(str(exc))
        if row["screen2_uuid"] and self.has_screen2(ws):
            try:
                with self.screen2_client_for(ws) as client2:
                    client2.unpair(row["screen2_uuid"])
            except SunshineError as exc:
                errors.append(f"screen 2: {exc}")
        if errors:
            self.db.execute("UPDATE pairings SET revoke_pending = 1 WHERE id = ?", (pairing_id,))
            self.db.audit(actor, "revoke_failed", row["ws_name"],
                          f"{row['email']} {row['device_label']}: {'; '.join(errors)}", ip)
            return False
        self.db.execute("DELETE FROM pairings WHERE id = ?", (pairing_id,))
        self.db.audit(actor, "revoked", row["ws_name"], f"{row['email']} {row['device_label']} ({reason})", ip)
        return True

    def revoke_user_on_workstation(self, email: str, ws_id: int, actor: str, reason: str, ip: str = "") -> int:
        rows = self.db.query("SELECT id FROM pairings WHERE email = ? AND workstation_id = ?", (email, ws_id))
        return sum(0 if self.revoke_pairing(r["id"], actor, reason, ip) else 1 for r in rows)

    def revoke_user_everywhere(self, email: str, actor: str, reason: str, ip: str = "") -> int:
        rows = self.db.query("SELECT id FROM pairings WHERE email = ?", (email,))
        return sum(0 if self.revoke_pairing(r["id"], actor, reason, ip) else 1 for r in rows)

    def retry_pending_revocations(self, actor: str, ip: str = "") -> int:
        rows = self.db.query("SELECT id FROM pairings WHERE revoke_pending = 1")
        return sum(0 if self.revoke_pairing(r["id"], actor, "retry", ip) else 1 for r in rows)

    # ---- assignments and users ------------------------------------------------

    def assign(self, email: str, ws_id: int, actor: str, ip: str = "") -> None:
        email = email.strip().lower()
        ws = self.workstation(ws_id)
        if ws is None:
            raise ValueError("Unknown workstation.")
        self.db.ensure_user(email)
        self.db.execute(
            "INSERT OR IGNORE INTO assignments (email, workstation_id, assigned_by, created_at) VALUES (?, ?, ?, ?)",
            (email, ws_id, actor, time.time()),
        )
        self.db.audit(actor, "assigned", ws["name"], email, ip)

    def unassign(self, email: str, ws_id: int, actor: str, ip: str = "") -> int:
        ws = self.workstation(ws_id)
        self.db.execute("DELETE FROM assignments WHERE email = ? AND workstation_id = ?", (email, ws_id))
        self.db.audit(actor, "unassigned", ws["name"] if ws else str(ws_id), email, ip)
        return self.revoke_user_on_workstation(email, ws_id, actor, "unassigned", ip)

    def set_user_disabled(self, email: str, disabled: bool, actor: str, ip: str = "") -> int:
        self.db.execute("UPDATE users SET disabled = ? WHERE email = ?", (int(disabled), email))
        self.db.audit(actor, "user_disabled" if disabled else "user_enabled", email, "", ip)
        return self.revoke_user_everywhere(email, actor, "user disabled", ip) if disabled else 0

    def delete_workstation(self, ws_id: int, actor: str, ip: str = "") -> int:
        ws = self.workstation(ws_id)
        if ws is None:
            return 0
        rows = self.db.query("SELECT id FROM pairings WHERE workstation_id = ?", (ws_id,))
        failed = sum(0 if self.revoke_pairing(r["id"], actor, "workstation removed", ip) else 1 for r in rows)
        if failed:
            return failed
        self.db.execute("DELETE FROM workstations WHERE id = ?", (ws_id,))
        self.db.audit(actor, "workstation_removed", ws["name"], "", ip)
        return 0

    # ---- reconciling -----------------------------------------------------------

    def reconcile(self, ws_id: int) -> dict:
        """Compares the host's paired devices with the broker's records."""
        ws = self.workstation(ws_id)
        with self.client_for(ws) as client:
            clients = client.list_clients()
        known = {r["client_uuid"]: r for r in self.db.query("SELECT * FROM pairings WHERE workstation_id = ?", (ws_id,))}
        managed, unmanaged = [], []
        for c in clients:
            (managed if c.uuid in known else unmanaged).append({"client": c, "record": known.get(c.uuid)})
        on_host = {c.uuid for c in clients}
        missing = [r for uuid, r in known.items() if uuid not in on_host]
        return {"managed": managed, "unmanaged": unmanaged, "missing": missing}

    def forget_missing(self, pairing_id: int, actor: str, ip: str = "") -> None:
        """Deletes a broker record whose device is already gone from the host."""
        row = self.db.one("SELECT * FROM pairings WHERE id = ?", (pairing_id,))
        if row is None:
            return
        self.db.execute("DELETE FROM pairings WHERE id = ?", (pairing_id,))
        self.db.audit(actor, "record_forgotten", str(row["workstation_id"]), f"{row['email']} {row['device_label']}", ip)

    def unpair_unmanaged(self, ws_id: int, client_uuid: str, actor: str, ip: str = "") -> None:
        ws = self.workstation(ws_id)
        if self.db.one("SELECT 1 FROM pairings WHERE workstation_id = ? AND client_uuid = ?", (ws_id, client_uuid)):
            raise ValueError("That device is managed; revoke it from its owner's pairing instead.")
        with self.client_for(ws) as client:
            client.unpair(client_uuid)
        self.db.audit(actor, "unmanaged_unpaired", ws["name"], client_uuid, ip)
