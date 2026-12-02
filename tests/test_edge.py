import base64
import hashlib

from edge_body_hash.handler import handler


def _event(data, encoding="base64", truncated=False):
    return {"Records": [{"cf": {"request": {"method": "POST", "uri": "/quick-sso/saml/sso", "headers": {},
                                            "body": {"data": data, "encoding": encoding,
                                                     "inputTruncated": truncated}}}}]}


def test_hash_of_decoded_body():
    body = b"SAMLRequest=abc%2B&RelayState=x"
    out = handler(_event(base64.b64encode(body).decode()))
    assert out["headers"]["x-amz-content-sha256"][0]["value"] == hashlib.sha256(body).hexdigest()


def test_empty_body_gets_empty_hash():
    out = handler(_event(""))
    assert out["headers"]["x-amz-content-sha256"][0]["value"] == hashlib.sha256(b"").hexdigest()


def test_truncated_body_rejected():
    assert handler(_event("eA==", truncated=True))["status"] == "413"


def test_forwarded_host_is_overwritten_from_distribution():
    ev = _event("")
    ev["Records"][0]["cf"]["config"] = {"distributionDomainName": "d111.cloudfront.net"}
    ev["Records"][0]["cf"]["request"]["headers"]["x-forwarded-host"] = [{"key": "X-Forwarded-Host", "value": "evil"}]
    out = handler(ev)
    assert out["headers"]["x-forwarded-host"][0]["value"] == "d111.cloudfront.net"
