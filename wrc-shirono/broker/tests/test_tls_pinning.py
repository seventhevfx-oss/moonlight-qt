"""Checks certificate pinning against a real HTTPS server with a self-signed certificate."""

from __future__ import annotations

import datetime
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from shirono_broker.sunshine import SunshineClient, SunshineError


def self_signed(common_name: str = "Sunshine Gamestream Host") -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                              serialization.NoEncryption()))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = json.dumps({"named_certs": [], "status": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def https_server(tmp_path):
    cert_pem, key_pem = self_signed()
    (tmp_path / "c.pem").write_bytes(cert_pem)
    (tmp_path / "k.pem").write_bytes(key_pem)
    server = HTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"https://127.0.0.1:{server.server_address[1]}", cert_pem.decode()
    server.shutdown()


def test_pinned_certificate_is_accepted(https_server):
    url, cert = https_server
    with SunshineClient(url, "admin", "pw", cert_pem=cert) as client:
        assert client.list_clients() == []


def test_different_certificate_is_rejected(https_server):
    url, _ = https_server
    other_cert, _ = self_signed()
    with SunshineClient(url, "admin", "pw", cert_pem=other_cert.decode()) as client:
        with pytest.raises(SunshineError):
            client.list_clients()


def test_missing_certificate_is_refused_unless_insecure_allowed(https_server):
    url, _ = https_server
    with pytest.raises(SunshineError):
        SunshineClient(url, "admin", "pw", cert_pem="")
    with SunshineClient(url, "admin", "pw", cert_pem="", allow_insecure=True) as client:
        assert client.list_clients() == []
