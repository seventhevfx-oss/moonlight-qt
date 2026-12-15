"""Creates a self-signed HTTPS certificate for the broker.

Usage (from the broker folder):
    Windows:  .venv\\Scripts\\python.exe -m shirono_broker.makecert shirono.wrcstudios.com 10.0.10.5
    Linux:    .venv/bin/python -m shirono_broker.makecert shirono.wrcstudios.com 10.0.10.5

Arguments are the names and IP addresses artists will use to open the broker.
Writes certs/shirono-cert.pem, certs/shirono-key.pem and certs/shirono-cert.cer.

A self-signed certificate encrypts the connection, but browsers warn about it until the
computer trusts it. Install certs/shirono-cert.cer as a trusted root on artists' computers
(Group Policy, Intune, or double-click > Install Certificate > Local Machine >
Trusted Root Certification Authorities). A certificate from WRC's internal certificate
authority, if there is one, avoids that step.
"""

from __future__ import annotations

import datetime
import ipaddress
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def main(names: list[str]) -> None:
    if not names:
        print(__doc__)
        sys.exit(1)

    dns_names, ips = [], []
    for item in names:
        try:
            ips.append(ipaddress.ip_address(item))
        except ValueError:
            dns_names.append(item)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, (dns_names or [str(ips[0])])[0]),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "WRC Studios"),
    ])
    now = datetime.datetime.now(datetime.timezone.utc)
    san = [x509.DNSName(n) for n in dns_names] + [x509.IPAddress(i) for i in ips]
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )

    out = Path("certs")
    out.mkdir(exist_ok=True)
    (out / "shirono-key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    (out / "shirono-cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (out / "shirono-cert.cer").write_bytes(cert.public_bytes(serialization.Encoding.DER))

    folder = out.resolve()
    print(f"Created certificate for: {', '.join(names)} (valid 825 days)")
    print("Add these two lines to .env:")
    print(f"SHIRONO_SSL_CERTFILE={folder / 'shirono-cert.pem'}")
    print(f"SHIRONO_SSL_KEYFILE={folder / 'shirono-key.pem'}")
    print(f"Give artists' computers this file to trust: {folder / 'shirono-cert.cer'}")
    print("Keep shirono-key.pem private.")


if __name__ == "__main__":
    main(sys.argv[1:])
