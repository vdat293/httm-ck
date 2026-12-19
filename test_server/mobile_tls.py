"""TLS credentials for a private station. No device trust settings are changed."""
import os
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from test_server.mobile_auth import PRIVATE


def store_key(path, key):
    with path.open("xb") as f:
        os.chmod(path, 0o600)
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))


def make_cert(label, key, lifetime, issuer=None, signing_key=None, names=None):
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
    root = issuer is None
    builder = (x509.CertificateBuilder().subject_name(subject)
               .issuer_name(subject if root else issuer.subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - timedelta(minutes=10)).not_valid_after(now + timedelta(days=lifetime))
               .add_extension(x509.BasicConstraints(ca=root, path_length=0 if root else None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.KeyUsage(True, False, False, False, False, root, root, False, False), critical=True))
    if not root:
        builder = (builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()), critical=False))
    return builder.sign(signing_key or key, hashes.SHA256())


def certificate(addresses, directory=PRIVATE):
    configured = (os.getenv("HTTM_TLS_CERT"), os.getenv("HTTM_TLS_KEY"))
    if any(configured):
        if not all(configured) or not all(Path(path).is_file() for path in configured):
            raise ValueError("Kiểm tra cả HTTM_TLS_CERT và HTTM_TLS_KEY")
        return configured
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    ca_key, ca_file = directory/"ca.key", directory/"station-ca.cer"
    if not ca_key.exists() and not ca_file.exists():
        authority = ec.generate_private_key(ec.SECP256R1())
        ca = make_cert("HTTM local station CA", authority, 3650)
        store_key(ca_key, authority)
        ca_file.write_bytes(ca.public_bytes(serialization.Encoding.DER))
    else:
        authority = serialization.load_pem_private_key(ca_key.read_bytes(), password=None)
        ca = x509.load_der_x509_certificate(ca_file.read_bytes())
        if ca.public_key() != authority.public_key():
            raise ValueError("Sai khóa CA")
    print("CA public:", ca_file)
    print("SHA-256:", ca.fingerprint(hashes.SHA256()).hex(":"))
    key_file, cert_file = directory/"station.key", directory/"station.pem"
    if not key_file.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        store_key(key_file, key)
    else:
        key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    names = [x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]
    names.extend(x509.IPAddress(ip_address(host)) for host in addresses)
    cert = make_cert("HTTM station", key, 90, ca, authority, names)
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_file), str(key_file)
