"""CloudFormation custom resources for infra/stack.yaml (one-click deployment).

Types (ResourceProperties["Kind"]):
  SigningMaterial   - fill the bridge secret: SAML RSA key + self-signed cert, state key, Feishu secret.
                      Keys are generated once and kept on updates.
  DistributionRoute - add an origin (Lambda Function URL + OAC) and a path behavior with the
                      Lambda@Edge body-hash function to an EXISTING CloudFront distribution;
                      removed again on delete. Other origins and behaviors are left untouched.
  QuickRoleMembership - map an IAM Identity Center group to an Amazon Quick role
                      (quicksight CreateRoleMembership / DeleteRoleMembership); skipped when the
                      account has no Quick subscription.
  IdentityCenter    - find (or create) the IdC instance, refuse setups that need manual work
                      (Quick not on IdC, Active Directory source); see idc.discover.
  IdentityStoreGroup - the IdC group for users the bridge creates (works in any IdC region).
  IdentitySource    - make the bridge the external IdP of IdC, replacing any previous one, and store
                      IdC's ACS URLs / issuer in the bridge secret; see idc.ensure_identity_source.
"""
import datetime as dt
import json
import logging
import secrets
import urllib.request

import boto3

log = logging.getLogger()
log.setLevel(logging.INFO)

CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # managed cache policy
ALL_VIEWER_EXCEPT_HOST = "b689b0a8-53d0-40ab-baf2-68738e2966ac"  # managed origin request policy


def _send(event, context, status, data=None, physical_id=None, reason=""):
    body = json.dumps({
        "Status": status, "Reason": (reason or "see CloudWatch Logs")[:900],
        "PhysicalResourceId": physical_id or event.get("PhysicalResourceId") or context.log_stream_name,
        "StackId": event["StackId"], "RequestId": event["RequestId"], "LogicalResourceId": event["LogicalResourceId"],
        "NoEcho": False, "Data": data or {},
    }).encode()
    req = urllib.request.Request(event["ResponseURL"], data=body, method="PUT",
                                 headers={"Content-Type": "", "Content-Length": str(len(body))})
    urllib.request.urlopen(req, timeout=30).read()


# ---------------------------------------------------------------------------------------------
def signing_material(event, props):
    sm = boto3.client("secretsmanager")
    arn = props["SecretArn"]
    try:
        cur = json.loads(sm.get_secret_value(SecretId=arn)["SecretString"])
    except (ValueError, sm.exceptions.ResourceNotFoundException):
        cur = {}
    if event["RequestType"] == "Delete":
        return arn, {}
    if not cur.get("saml_private_key_pem"):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, props.get("CommonName", "feishu-idc-bridge"))])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=int(props.get("ValidDays", 3 * 365))))
                .sign(key, hashes.SHA256()))
        cur["saml_private_key_pem"] = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()).decode()
        cur["saml_cert_pem"] = cert.public_bytes(serialization.Encoding.PEM).decode()
    cur.setdefault("state_key", secrets.token_urlsafe(32))
    if props.get("FeishuAppSecret"):
        cur["feishu_app_secret"] = props["FeishuAppSecret"]
    sm.put_secret_value(SecretId=arn, SecretString=json.dumps(cur))
    return arn, {}


# ---------------------------------------------------------------------------------------------
def _behavior(props):
    return {
        "PathPattern": props["PathPattern"], "TargetOriginId": props["OriginId"],
        "ViewerProtocolPolicy": "redirect-to-https",
        "AllowedMethods": {"Quantity": 7, "Items": ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"],
                           "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
        "SmoothStreaming": False, "Compress": True, "FieldLevelEncryptionId": "",
        "LambdaFunctionAssociations": {"Quantity": 1, "Items": [{
            "LambdaFunctionARN": props["EdgeFunctionVersionArn"], "EventType": "origin-request", "IncludeBody": True}]},
        "FunctionAssociations": {"Quantity": 0},
        "CachePolicyId": CACHING_DISABLED, "OriginRequestPolicyId": ALL_VIEWER_EXCEPT_HOST,
        "TrustedSigners": {"Enabled": False, "Quantity": 0}, "TrustedKeyGroups": {"Enabled": False, "Quantity": 0},
        "GrpcConfig": {"Enabled": False},
    }


def _origin(props):
    return {
        "Id": props["OriginId"], "DomainName": props["OriginDomain"], "OriginPath": "",
        "CustomHeaders": {"Quantity": 0},
        "CustomOriginConfig": {"HTTPPort": 80, "HTTPSPort": 443, "OriginProtocolPolicy": "https-only",
                               "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]},
                               "OriginReadTimeout": 30, "OriginKeepaliveTimeout": 5},
        "ConnectionAttempts": 3, "ConnectionTimeout": 10, "OriginShield": {"Enabled": False},
        "OriginAccessControlId": props["OriginAccessControlId"],
    }


def _patch_distribution(dist_id, mutate):
    cf = boto3.client("cloudfront")
    got = cf.get_distribution_config(Id=dist_id)
    cfg = got["DistributionConfig"]
    mutate(cfg)
    cf.update_distribution(Id=dist_id, IfMatch=got["ETag"], DistributionConfig=cfg)


def _strip(cfg, origin_id, path):
    cfg["Origins"]["Items"] = [o for o in cfg["Origins"]["Items"] if o["Id"] != origin_id]
    cfg["Origins"]["Quantity"] = len(cfg["Origins"]["Items"])
    beh = [b for b in (cfg.get("CacheBehaviors") or {}).get("Items") or [] if b["PathPattern"] != path]
    cfg["CacheBehaviors"] = {"Quantity": len(beh), "Items": beh} if beh else {"Quantity": 0}


def distribution_route(event, props):
    dist_id = props["DistributionId"]
    physical = f"{dist_id}|{props['OriginId']}|{props['PathPattern']}"
    old = event.get("OldResourceProperties") or {}
    if event["RequestType"] == "Delete":
        did, oid, path = (event.get("PhysicalResourceId") or physical).split("|")
        try:
            _patch_distribution(did, lambda c: _strip(c, oid, path))
        except Exception as e:  # never block stack deletion on a distribution that is gone
            log.warning("route removal skipped: %s", e)
        return physical, {}

    def add(cfg):
        if old:
            _strip(cfg, old.get("OriginId", props["OriginId"]), old.get("PathPattern", props["PathPattern"]))
        _strip(cfg, props["OriginId"], props["PathPattern"])
        cfg["Origins"]["Items"].append(_origin(props))
        cfg["Origins"]["Quantity"] = len(cfg["Origins"]["Items"])
        beh = (cfg.get("CacheBehaviors") or {}).get("Items") or []
        beh.insert(0, _behavior(props))  # most specific first
        cfg["CacheBehaviors"] = {"Quantity": len(beh), "Items": beh}

    _patch_distribution(dist_id, add)
    if props.get("WaitDeployed") == "true":  # the identity source switch runs next; the route must serve
        boto3.client("cloudfront").get_waiter("distribution_deployed").wait(
            Id=dist_id, WaiterConfig={"Delay": 20, "MaxAttempts": 40})
    return physical, {}


# ---------------------------------------------------------------------------------------------
def quick_role_membership(event, props):
    if props.get("QuickStatus") == "NOT_SUBSCRIBED":
        return "none", {}
    qs = boto3.client("quicksight", region_name=props.get("Region") or None)
    args = dict(AwsAccountId=props["AccountId"], Namespace=props.get("Namespace", "default"))
    physical = f"{props['Role']}|{props['GroupName']}"
    if event["RequestType"] in ("Delete", "Update"):
        prev = (event.get("PhysicalResourceId") or "").split("|")
        if len(prev) == 2 and (event["RequestType"] == "Delete" or prev != physical.split("|")):
            try:
                qs.delete_role_membership(Role=prev[0], MemberName=prev[1], **args)
            except qs.exceptions.ResourceNotFoundException:
                pass
        if event["RequestType"] == "Delete":
            return physical, {}
    try:
        qs.create_role_membership(Role=props["Role"], MemberName=props["GroupName"], **args)
    except qs.exceptions.ResourceExistsException:
        pass
    return physical, {}


# ---------------------------------------------------------------------------------------------
def identity_center(event, props):
    if event["RequestType"] == "Delete":
        return event.get("PhysicalResourceId") or "idc", {}
    from . import idc

    d = idc.discover(props["Region"], props.get("QuickRegion") or props["Region"], props["AccountId"],
                     props.get("CreateIfMissing", "true") == "true")
    if props.get("IdentityStoreId") and props["IdentityStoreId"] != d["IdentityStoreId"]:
        raise RuntimeError(f"IdentityStoreId {props['IdentityStoreId']} does not match {d['IdentityStoreId']}")
    return d["InstanceArn"], d


def identity_store_group(event, props):
    ids = boto3.client("identitystore", region_name=props["Region"])
    store, name = props["IdentityStoreId"], props["GroupName"]
    prev = (event.get("PhysicalResourceId") or "").split("|")
    if event["RequestType"] == "Delete":
        if len(prev) == 3 and prev[0] == "created":
            try:
                ids.delete_group(IdentityStoreId=prev[1], GroupId=prev[2])
            except ids.exceptions.ResourceNotFoundException:
                pass
        return event.get("PhysicalResourceId"), {}
    if len(prev) == 3 and prev[1] == store:
        try:
            g = ids.describe_group(IdentityStoreId=store, GroupId=prev[2])
            if g["DisplayName"] == name:
                return event["PhysicalResourceId"], {"GroupId": prev[2]}
        except ids.exceptions.ResourceNotFoundException:
            pass
    try:
        gid = ids.get_group_id(IdentityStoreId=store, AlternateIdentifier={
            "UniqueAttribute": {"AttributePath": "displayName", "AttributeValue": name}})["GroupId"]
        return f"existing|{store}|{gid}", {"GroupId": gid}
    except ids.exceptions.ResourceNotFoundException:
        gid = ids.create_group(IdentityStoreId=store, DisplayName=name,
                               Description="Users created by the Feishu SAML bridge")["GroupId"]
        return f"created|{store}|{gid}", {"GroupId": gid}


def identity_source(event, props):
    if event["RequestType"] == "Delete":
        # Left in place on purpose: removing the IdP would lock everyone out of Quick and Kiro.
        log.warning("stack deleted: IdC still points at the bridge; change the identity source in the console")
        return event.get("PhysicalResourceId") or "idp", {}
    from cryptography import x509

    from feishu_idc_bridge import saml

    from . import idc

    sm = boto3.client("secretsmanager")
    sec = json.loads(sm.get_secret_value(SecretId=props["SecretArn"])["SecretString"])
    base = props["BaseUrl"].rstrip("/")
    entity = f"{base}/saml/metadata"
    cert = sec["saml_cert_pem"]
    xml = saml.metadata(entity, f"{base}/saml/sso", cert.encode()).decode()
    serial = str(x509.load_pem_x509_certificate(cert.encode()).serial_number)
    r = idc.ensure_identity_source(idc.Control(props["Region"]), props["IdentityStoreId"], entity, xml, cert, serial)
    log.info(json.dumps({"event": "identity_source", **{k: r[k] for k in ("idpId", "action", "removed")}}))
    if not r["acs"] or not r["issuer"]:
        raise RuntimeError("IdC returned no ACS URL / issuer")
    sec.update(idc_acs_urls=r["acs"], idc_issuer=r["issuer"])
    sm.put_secret_value(SecretId=props["SecretArn"], SecretString=json.dumps(sec))
    return r["idpId"], {"Action": r["action"], "AcsUrls": ",".join(r["acs"]), "Issuer": r["issuer"],
                        "Removed": ",".join(r["removed"]) or "none"}


KINDS = {"SigningMaterial": signing_material, "DistributionRoute": distribution_route,
         "QuickRoleMembership": quick_role_membership, "IdentityCenter": identity_center,
         "IdentityStoreGroup": identity_store_group, "IdentitySource": identity_source}


def handler(event, context):
    log.info(json.dumps({k: event.get(k) for k in ("RequestType", "LogicalResourceId", "PhysicalResourceId")}))
    props = event.get("ResourceProperties") or {}
    try:
        physical, data = KINDS[props["Kind"]](event, props)
        _send(event, context, "SUCCESS", data, physical)
    except Exception as e:
        log.exception("custom resource failed")
        _send(event, context, "FAILED", reason=f"{type(e).__name__}: {e}")
