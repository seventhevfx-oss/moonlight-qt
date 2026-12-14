"""In-memory stand-in for Sunshine's web API, following src/confighttp.cpp."""

from __future__ import annotations

import base64
import json
import uuid as uuidlib

import httpx


class FakeSunshine:
    def __init__(self, username: str = "admin", password: str = "secret") -> None:
        self.username = username
        self.password = password
        self.clients: list[dict] = []
        self.pending: list[dict] = []  # {"id", "name", "address", "pin"}
        self.online = True
        self.calls: list[tuple[str, str]] = []

    # Simulates a client clicking "pair": it shows `pin` to the artist.
    def start_pairing(self, device_name: str, address: str, pin: str) -> str:
        pairing_id = uuidlib.uuid4().hex
        self.pending.append({"id": pairing_id, "name": device_name, "address": address, "pin": pin})
        return pairing_id

    def add_unmanaged_client(self, name: str) -> str:
        client_uuid = str(uuidlib.uuid4()).upper()
        self.clients.append({"name": name, "uuid": client_uuid, "enabled": True})
        return client_uuid

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not self.online:
            raise httpx.ConnectError("host offline", request=request)
        self.calls.append((request.method, request.url.path))

        auth = request.headers.get("authorization", "")
        expected = "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        if auth != expected:
            return httpx.Response(401)
        if request.method == "POST" and request.headers.get("content-type") != "application/json":
            return httpx.Response(400, json={"error": "content type"})

        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}

        if path == "/api/clients/list" and method == "GET":
            return httpx.Response(200, json={"named_certs": self.clients, "status": True})
        if path == "/api/pin" and method == "GET":
            return httpx.Response(200, json={"pairings": [
                {"id": p["id"], "name": p["name"], "address": p["address"]} for p in self.pending
            ]})
        if path == "/api/pin" and method == "POST":
            match = next((p for p in self.pending if p["id"] == body.get("pairing_id")), None)
            if match is None or match["pin"] != body.get("pin"):
                return httpx.Response(200, json={"status": False})
            self.pending.remove(match)
            self.clients.append({"name": body["name"], "uuid": str(uuidlib.uuid4()).upper(), "enabled": True})
            return httpx.Response(200, json={"status": True})
        if path == "/api/clients/unpair" and method == "POST":
            before = len(self.clients)
            self.clients = [c for c in self.clients if c["uuid"] != body.get("uuid")]
            return httpx.Response(200, json={"status": len(self.clients) < before})
        if path == "/api/clients/update" and method == "POST":
            for c in self.clients:
                if c["uuid"] == body.get("uuid"):
                    c["enabled"] = bool(body.get("enabled"))
                    return httpx.Response(200, json={"status": True})
            return httpx.Response(200, json={"status": False})
        return httpx.Response(404)
