"""Pin the other job's exact TLS leaf, independent of intermediary DNS.

After the handshake compare the roles and channels inside TLS too. Otherwise
an intermediary could connect two sessions belonging to the same job pair.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import os
from pathlib import Path
import re
import socket
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from . import switch


def endpoint(value: str) -> tuple[str, int]:
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9.-]{0,252}):([1-9][0-9]{0,4})", value)
    if not match or not 1024 <= int(match[2]) <= 65535:
        raise ValueError("invalid lab address")
    return match[1], int(match[2])


def subject(key: str, role: str) -> x509.Name:
    if not re.fullmatch("[a-f0-9]{64}", key) or role not in ("A", "B"):
        raise ValueError("invalid lab identity")
    return x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, key),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, role),
        ]
    )


def new_identity(folder: Path, key: str, role: str) -> None:
    """Only identity.pem (a public leaf) may be shared through the run."""
    name = subject(key, role)
    signer = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .serial_number(x509.random_serial_number())
        .public_key(signer.public_key())
        .not_valid_before(now - timedelta(minutes=2))
        .not_valid_after(now + timedelta(hours=3))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(signer, hashes.SHA256())
    )
    with os.fdopen(
        os.open(folder / "key.pem", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as file:
        file.write(
            signer.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    with (folder / "identity.pem").open("xb") as file:
        file.write(cert.public_bytes(serialization.Encoding.PEM))


def context(folder: Path, key: str, role: str) -> tuple[ssl.SSLContext, bytes]:
    mine, peer = folder / "identity.pem", folder / "peer.pem"
    own = x509.load_pem_x509_certificate(mine.read_bytes())
    raw = peer.read_bytes()
    cert = x509.load_pem_x509_certificate(raw)
    if (
        own.subject != subject(key, role)
        or cert.subject != subject(key, "B" if role == "A" else "A")
        or cert.public_bytes(serialization.Encoding.PEM) != raw
        or cert.public_key() == own.public_key()
    ):
        raise ValueError("wrong job, role or public key")
    ctx = ssl.SSLContext(
        ssl.PROTOCOL_TLS_SERVER if role == "A" else ssl.PROTOCOL_TLS_CLIENT
    )
    ctx.check_hostname = False
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(mine, folder / "key.pem")
    ctx.load_verify_locations(cadata=raw.decode("ascii"))
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx, cert.public_bytes(serialization.Encoding.DER)


def dial(addr, key: str, role: str, trust, timeout: float = 90) -> ssl.SSLSocket:
    header = switch.PREFIX + (role + key).encode("ascii")
    switch.route(header)
    ctx, expected = trust
    with socket.create_connection(addr, timeout=timeout) as raw:
        raw.sendall(header)
        channel = ctx.wrap_socket(raw, server_side=role == "A")
    try:
        if channel.getpeercert(binary_form=True) != expected:
            raise ValueError("unexpected peer certificate")
        channel.sendall(header)
        wanted = switch.PREFIX + (("B" if role == "A" else "A") + key).encode("ascii")
        got = b""
        while len(got) < len(wanted):
            data = channel.recv(len(wanted) - len(got))
            if not data:
                raise ConnectionError("peer went away")
            got += data
        if got != wanted:
            raise ValueError("wrong lab session")
        return channel
    except BaseException:
        channel.close()
        raise


def slot(session: str, lane: str) -> str:
    return hashlib.sha256(f"{session}/{lane}".encode()).hexdigest()
