"""Client for the Sunshine host's web API (pairing, client list, unpair, enable/disable).

The broker talks to each workstation's Sunshine web UI port (47990 by default) with the
host's admin credentials. Sunshine uses a self-signed certificate, so the broker pins that
exact certificate instead of trusting public CAs. Sunshine only accepts web API calls from
the addresses allowed by its `origin_web_ui_allowed` setting (LAN by default), so the
broker must run inside the studio network.
"""

from __future__ import annotations

import ipaddress
import ssl
from dataclasses import dataclass
from typing import Any

import httpx

# Sunshine's own limit (nvhttp.h: MAX_PAIRING_CLIENT_NAME_SIZE).
MAX_CLIENT_NAME = 128


class SunshineError(Exception):
    """A Sunshine host refused a request or could not be reached."""


@dataclass
class PendingPairing:
    id: str
    name: str
    address: str


@dataclass
class PairedClient:
    uuid: str
    name: str
    enabled: bool


def normalize_address(address: str) -> str:
    """Turns '::ffff:10.0.0.5' into '10.0.0.5' so IPv4 clients compare equal."""
    try:
        ip = ipaddress.ip_address(address.strip().strip("[]"))
    except ValueError:
        return address.strip()
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ip)


def make_ssl_context(cert_pem: str, allow_insecure: bool) -> ssl.SSLContext | bool:
    if cert_pem.strip():
        ctx = ssl.create_default_context(cadata=cert_pem)
        # Sunshine's certificate names "Sunshine Gamestream Host", not the IP address, so the
        # hostname check is replaced by pinning: only this exact certificate is trusted.
        ctx.check_hostname = False
        return ctx
    if allow_insecure:
        return False
    raise SunshineError("No pinned certificate for this workstation. Paste the host's Sunshine certificate.")


class SunshineClient:
    def __init__(
        self,
        api_url: str,
        username: str,
        password: str,
        cert_pem: str = "",
        allow_insecure: bool = False,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        verify = True if transport is not None else make_ssl_context(cert_pem, allow_insecure)
        self._client = httpx.Client(
            base_url=api_url.rstrip("/"),
            auth=(username, password),
            verify=verify,
            timeout=timeout,
            transport=transport,
            # Sunshine skips its CSRF check for requests with no Origin/Referer (non-browser clients).
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SunshineClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _request(self, method: str, path: str, json: Any = None, timeout: float | None = None) -> dict[str, Any]:
        try:
            kwargs: dict[str, Any] = {}
            if json is not None:
                kwargs["json"] = json
            if timeout is not None:
                kwargs["timeout"] = timeout
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise SunshineError(f"Could not reach the workstation: {exc}") from exc

        if response.status_code == 401:
            raise SunshineError("The workstation rejected the Sunshine admin username or password.")
        if response.status_code == 403:
            raise SunshineError(
                "The workstation refused the broker's address. Check Sunshine's 'origin_web_ui_allowed' setting."
            )
        if response.status_code >= 400:
            raise SunshineError(f"Sunshine returned HTTP {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise SunshineError("Sunshine returned a response that is not JSON.") from exc

    # ---- API calls ---------------------------------------------------------

    def list_clients(self) -> list[PairedClient]:
        data = self._request("GET", "/api/clients/list")
        return [
            PairedClient(uuid=c.get("uuid", ""), name=c.get("name", ""), enabled=bool(c.get("enabled", True)))
            for c in data.get("named_certs", [])
        ]

    def pending_pairings(self) -> list[PendingPairing]:
        data = self._request("GET", "/api/pin")
        return [
            PendingPairing(id=p.get("id", ""), name=p.get("name", ""), address=normalize_address(p.get("address", "")))
            for p in data.get("pairings", [])
        ]

    def submit_pin(self, pairing_id: str, pin: str, client_name: str, timeout: float = 30.0) -> bool:
        """Approves a waiting pairing request. Blocks until the client finishes the handshake."""
        data = self._request(
            "POST",
            "/api/pin",
            json={"pairing_id": pairing_id, "pin": pin, "name": client_name[:MAX_CLIENT_NAME]},
            timeout=timeout,
        )
        return bool(data.get("status"))

    def unpair(self, client_uuid: str) -> bool:
        return bool(self._request("POST", "/api/clients/unpair", json={"uuid": client_uuid}).get("status"))

    def set_enabled(self, client_uuid: str, enabled: bool) -> bool:
        """Disabling also ends any live stream from that client."""
        data = self._request("POST", "/api/clients/update", json={"uuid": client_uuid, "enabled": enabled})
        return bool(data.get("status"))
