"""Lambda@Edge (origin request): add x-amz-content-sha256 for requests with a body.

CloudFront OAC signs requests to a Lambda Function URL, but Lambda does not accept unsigned
payloads: "If you use PUT or POST methods with your Lambda function URL, your users must compute
the SHA256 of the body and include the payload hash value of the request body in the
x-amz-content-sha256 header" (CloudFront Developer Guide, restricting access to a Lambda function
URL origin). IAM Identity Center posts its AuthnRequest (HTTP-POST binding) and cannot add that
header, so this function adds it. Needs IncludeBody=true on the association.
"""
import base64
import hashlib

EMPTY = hashlib.sha256(b"").hexdigest()


def handler(event, context=None):
    cf = event["Records"][0]["cf"]
    req = cf["request"]
    # Public host for origins that build absolute URLs. Always overwritten, so a viewer cannot set it.
    dist = (cf.get("config") or {}).get("distributionDomainName")
    if dist:
        req["headers"]["x-forwarded-host"] = [{"key": "X-Forwarded-Host", "value": dist}]
    body = req.get("body") or {}
    data = body.get("data") or ""
    raw = base64.b64decode(data) if body.get("encoding") == "base64" else data.encode()
    if body.get("inputTruncated"):
        return {"status": "413", "statusDescription": "Payload Too Large", "body": "request body too large"}
    digest = hashlib.sha256(raw).hexdigest() if raw else EMPTY
    req["headers"]["x-amz-content-sha256"] = [{"key": "x-amz-content-sha256", "value": digest}]
    return req
