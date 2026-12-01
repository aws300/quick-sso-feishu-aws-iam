"""Create (or print) the bridge secret: SAML signing key + self-signed cert, state key, Feishu secret.
Usage: python scripts/make_secret.py <secret-name> <region>   (reads FEISHU_APP_SECRET from env)
"""
import datetime as dt
import json
import os
import secrets
import sys

import boto3
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

name, region = sys.argv[1], sys.argv[2]
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "feishu-idc-bridge")])
now = dt.datetime.now(dt.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=3 * 365)).sign(key, hashes.SHA256()))
value = {
    "feishu_app_secret": os.environ.get("FEISHU_APP_SECRET", "REPLACE_ME"),
    "state_key": secrets.token_urlsafe(32),
    "saml_private_key_pem": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()).decode(),
    "saml_cert_pem": cert.public_bytes(serialization.Encoding.PEM).decode(),
}
arn = boto3.client("secretsmanager", region_name=region).create_secret(
    Name=name, SecretString=json.dumps(value), Description="feishu-idc-bridge signing material")["ARN"]
print(arn)
