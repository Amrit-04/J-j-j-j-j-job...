"""Local Root CA and SAN TLS certificate generation for the Dossier HTTPS feed."""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pydantic import BaseModel

from job_radar.config import get_certs_dir
from job_radar.security.windows_acl import restrict_to_current_user, verify_acl_restricted


class CertStatus(BaseModel):
    exists: bool
    ca_cert_path: str
    server_cert_path: str
    server_key_path: str
    subject: str | None = None
    san_dns: list[str] = []
    san_ips: list[str] = []
    not_after: str | None = None
    is_valid_now: bool = False
    keys_acl_ok: bool = False
    keys_acl_message: str | None = None


def _detect_local_ips() -> list[str]:
    ips = {"127.0.0.1"}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("169.254."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


def ensure_local_certificates(
    *,
    extra_hosts: list[str] | None = None,
    force_regenerate: bool = False,
    certs_dir: Path | None = None,
) -> CertStatus:
    """Ensure a local Root CA and SAN server certificate exist for Dossier HTTPS access."""
    cdir = certs_dir or get_certs_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    ca_cert_path = cdir / "job-radar-ca.crt"
    ca_key_path = cdir / "job-radar-ca.key"
    server_cert_path = cdir / "job-radar-server.crt"
    server_key_path = cdir / "job-radar-server.key"

    if (
        not force_regenerate
        and ca_cert_path.exists()
        and server_cert_path.exists()
        and server_key_path.exists()
    ):
        status = get_cert_status(certs_dir=cdir)
        if status.is_valid_now:
            return status

    now = dt.datetime.now(dt.UTC)

    # 1. Generate or load local CA
    if force_regenerate or not (ca_cert_path.exists() and ca_key_path.exists()):
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Job Radar Local"),
                x509.NameAttribute(NameOID.COMMON_NAME, "Job Radar Local Root CA"),
            ]
        )
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=1825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_path.write_bytes(
            ca_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        restrict_to_current_user(ca_key_path)
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    else:
        ok_ca, ca_reason = verify_acl_restricted(ca_key_path)
        if not ok_ca:
            raise PermissionError(f"Insecure CA private key ACL: {ca_reason}")
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())

    # 2. Generate Server Cert signed by local CA
    dns_names: list[str] = ["localhost", "host.docker.internal"]
    local_hostname = socket.gethostname().strip()
    if local_hostname and local_hostname.lower() not in {h.lower() for h in dns_names}:
        dns_names.append(local_hostname)

    ip_addrs: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for ip_str in _detect_local_ips():
        ip_addrs.append(ipaddress.ip_address(ip_str))

    for host in extra_hosts or []:
        h = host.strip()
        if not h:
            continue
        try:
            ip_obj = ipaddress.ip_address(h)
            if ip_obj not in ip_addrs:
                ip_addrs.append(ip_obj)
        except ValueError:
            if h.lower() not in {d.lower() for d in dns_names}:
                dns_names.append(h)

    san_entries: list[x509.GeneralName] = [x509.DNSName(d) for d in dns_names] + [
        x509.IPAddress(ip) for ip in ip_addrs
    ]

    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Job Radar Local"),
            x509.NameAttribute(NameOID.COMMON_NAME, dns_names[1]),
        ]
    )
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    server_key_path.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    restrict_to_current_user(server_key_path)
    server_cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    return get_cert_status(certs_dir=cdir)


def get_cert_status(certs_dir: Path | None = None) -> CertStatus:
    cdir = certs_dir or get_certs_dir()
    ca_cert_path = cdir / "job-radar-ca.crt"
    ca_key_path = cdir / "job-radar-ca.key"
    server_cert_path = cdir / "job-radar-server.crt"
    server_key_path = cdir / "job-radar-server.key"

    if not (ca_cert_path.exists() and server_cert_path.exists() and server_key_path.exists()):
        return CertStatus(
            exists=False,
            ca_cert_path=str(ca_cert_path),
            server_cert_path=str(server_cert_path),
            server_key_path=str(server_key_path),
        )

    cert = x509.load_pem_x509_certificate(server_cert_path.read_bytes())
    now = dt.datetime.now(dt.UTC)
    valid = cert.not_valid_before_utc <= now <= cert.not_valid_after_utc

    san_dns: list[str] = []
    san_ips: list[str] = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        san_dns = list(san.get_values_for_type(x509.DNSName))
        san_ips = [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        pass

    srv_ok, srv_msg = verify_acl_restricted(server_key_path)
    if ca_key_path.exists():
        ca_ok, ca_msg = verify_acl_restricted(ca_key_path)
    else:
        ca_ok, ca_msg = True, "CA key absent"
    acl_ok = srv_ok and ca_ok
    acl_msg = srv_msg if not srv_ok else ca_msg

    return CertStatus(
        exists=True,
        ca_cert_path=str(ca_cert_path),
        server_cert_path=str(server_cert_path),
        server_key_path=str(server_key_path),
        subject=cert.subject.rfc4514_string(),
        san_dns=san_dns,
        san_ips=san_ips,
        not_after=cert.not_valid_after_utc.isoformat(),
        is_valid_now=valid,
        keys_acl_ok=acl_ok,
        keys_acl_message=acl_msg,
    )
