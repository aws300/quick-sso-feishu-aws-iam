import datetime as dt
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Shapes of the real IAM Identity Center SP values (us-east-1); the ids are made up.
ACS = "https://us-east-1.signin.aws.amazon.com/platform/saml/acs/11111111-2222-3333-4444-555555555555"
SP_ISSUER = "https://us-east-1.signin.aws.amazon.com/platform/saml/d-906671638d"
BASE = "https://bridge.example.lambda-url.us-east-1.on.aws"


@pytest.fixture(scope="session")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "feishu-idc-bridge")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=3650)).sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return key_pem, cert.public_bytes(serialization.Encoding.PEM)


def sp_settings(cert_pem: bytes, idp_entity_id: str) -> dict:
    """python3-saml (OneLogin, libxmlsec1) SP config that mimics IAM Identity Center's checks."""
    cert = "".join(l for l in cert_pem.decode().splitlines() if not l.startswith("-----"))
    return {
        "strict": True,
        "sp": {
            "entityId": SP_ISSUER,
            "assertionConsumerService": {"url": ACS, "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"},
            "NameIDFormat": "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress",
        },
        "idp": {
            "entityId": idp_entity_id,
            "singleSignOnService": {"url": f"{BASE}/saml/sso", "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"},
            "x509cert": cert,
        },
        "security": {"wantAssertionsSigned": True, "wantMessagesSigned": False,
                     "rejectDeprecatedAlgorithm": True},
    }


def sp_request_data() -> dict:
    from urllib.parse import urlparse
    u = urlparse(ACS)
    return {"https": "on", "http_host": u.netloc, "script_name": u.path,
            "get_data": {}, "post_data": {}}
