"""
Create HTTPS certificates for a private network.

    python make_certs.py
        Certificate for this computer: certs/server.crt and server.key

    python make_certs.py --name laptop2 --ip 192.168.0.103
        Certificate for a provider computer: certs/laptop2.crt and .key

The first run also creates a private certificate authority (certs/ca.crt).
Copy ca.crt to every computer. Keep ca.key on this one: whoever has it can
issue certificates that your computers trust. It is restricted to localhost,
.local names and private addresses, so it can never vouch for a real website.
"""

import argparse
import ipaddress
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from config.network import get_local_addresses

CERTS_DIR = Path(__file__).resolve().parent.parent / "certs"

ALLOWED_NETWORKS = [
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::1/128",
    )
]


def is_allowed(address):
    return any(
        address.version == network.version and address in network
        for network in ALLOWED_NETWORKS
    )


def name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def write_pair(file_name, certificate, key):
    (CERTS_DIR / f"{file_name}.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (CERTS_DIR / f"{file_name}.crt").write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
    )


def builder(subject, issuer, public_key, days):
    now = datetime.now(timezone.utc)

    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        # Tolerates clocks that are slightly behind.
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False
        )
    )


def key_usage(**enabled):
    usages = dict.fromkeys(
        (
            "digital_signature",
            "content_commitment",
            "key_encipherment",
            "data_encipherment",
            "key_agreement",
            "key_cert_sign",
            "crl_sign",
            "encipher_only",
            "decipher_only",
        ),
        False,
    )

    return x509.KeyUsage(**{**usages, **enabled})


def load_or_create_ca():
    certificate_file = CERTS_DIR / "ca.crt"
    key_file = CERTS_DIR / "ca.key"

    if certificate_file.exists() and key_file.exists():
        return (
            x509.load_pem_x509_certificate(certificate_file.read_bytes()),
            serialization.load_pem_private_key(key_file.read_bytes(), None),
        )

    if certificate_file.exists() or key_file.exists():
        sys.exit("Only one of certs/ca.crt and certs/ca.key exists.")

    key = ec.generate_private_key(ec.SECP256R1())
    subject = name("Shardize private network CA")

    certificate = (
        builder(subject, subject, key.public_key(), days=5 * 365)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(key_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[
                    x509.DNSName("localhost"),
                    x509.DNSName("local"),
                    *map(x509.IPAddress, ALLOWED_NETWORKS),
                ],
                excluded_subtrees=None,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    write_pair("ca", certificate, key)
    print(f"Created {certificate_file}")

    return certificate, key


def create_certificate(file_name, addresses):
    ca_certificate, ca_key = load_or_create_ca()
    key = ec.generate_private_key(ec.SECP256R1())

    certificate = (
        builder(name(file_name), ca_certificate.subject, key.public_key(), days=397)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), *map(x509.IPAddress, addresses)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(key_usage(digital_signature=True), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    write_pair(file_name, certificate, key)
    print(f"Created {CERTS_DIR / file_name}.crt for {', '.join(map(str, addresses))}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--name", default="server", help="file name to create")
    parser.add_argument(
        "--ip",
        action="append",
        type=ipaddress.ip_address,
        help="address of the computer (repeatable); default: this computer",
    )
    args = parser.parse_args()

    if args.name == "ca" or not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("--name may only have letters, digits, - and _, and not be 'ca'")

    if args.ip:
        addresses = args.ip
        refused = [str(ip) for ip in addresses if not is_allowed(ip)]

        if refused:
            parser.error(f"not a private network address: {', '.join(refused)}")
    else:
        local = map(ipaddress.ip_address, get_local_addresses())
        addresses = [ip for ip in local if is_allowed(ip)]

    loopback = ipaddress.ip_address("127.0.0.1")

    CERTS_DIR.mkdir(exist_ok=True)
    create_certificate(args.name, sorted({loopback, *addresses}))


if __name__ == "__main__":
    main()
