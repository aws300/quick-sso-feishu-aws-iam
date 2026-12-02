"""IAM Identity Center setup for the one-click stack: find the instance, check Amazon Quick and Kiro
are on it, and switch its identity source to the Feishu bridge (external SAML IdP).

The identity-source calls have no public SDK. They are the calls the IdC console makes (captured
2026-12-02 from the console and confirmed in CloudTrail, event source sso-directory.amazonaws.com):

  POST https://sso.<region>.amazonaws.com/control/   SigV4 service "sso", JSON 1.1
  X-Amz-Target: SWBService.<operation>

  ListDirectoryAssociations                {instanceArn}            -> directoryType UserPool | ActiveDirectory
  GetAWSSPConfigurationForDirectory        {directoryId}            -> ACS URLs and issuer of IdC
  ListExternalIdPConfigurationsForDirectory{directoryId}            -> current external IdPs
  CreateExternalIdPConfigurationForDirectory {directoryId, idpSAMLMetadata} -> idpId
  EnableExternalIdPConfigurationForDirectory {directoryId, idpId}
  DisableExternalIdPConfigurationForDirectory{directoryId, idpId}
  DeleteExternalIdPConfigurationForDirectory {directoryId, idpId}
  ListExternalIdPCertificates / ImportExternalIdPCertificate {x509CertificateInPEM} / DeleteExternalIdPCertificate

The console's "Change identity source" wizard disables and deletes an existing external IdP before it
creates and enables the new one; from the IdC directory it only creates and enables. Users, groups
and assignments are kept when switching between the IdC directory and external IdPs:
https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html
"""
import json
import logging
import time

import boto3

log = logging.getLogger()


class Control:
    def __init__(self, region: str, session=None, opener=None):
        self.region = region
        self._session = session
        self._open = opener  # tests inject a fake transport: opener(op, body) -> dict

    def __call__(self, op: str, body: dict) -> dict:
        if self._open:
            return self._open(op, body)
        import urllib.error
        import urllib.request

        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        url = f"https://sso.{self.region}.amazonaws.com/control/"
        req = AWSRequest(method="POST", url=url, data=json.dumps(body),
                         headers={"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": f"SWBService.{op}"})
        creds = (self._session or boto3.Session()).get_credentials().get_frozen_credentials()
        SigV4Auth(creds, "sso", self.region).add_auth(req)
        r = urllib.request.Request(url, data=req.body.encode() if isinstance(req.body, str) else req.body,
                                   headers=dict(req.headers), method="POST")
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"IdC {op} {e.code}: {e.read()[:400]!r}") from None


def portal_url(instance_arn: str, region: str) -> str:
    return f"https://{instance_arn.rsplit('/', 1)[-1]}.portal.{region}.app.aws"


# ---------------------------------------------------------------------------------------------
def discover(region: str, quick_region: str, account_id: str, create_if_missing: bool, sso_admin=None,
             quicksight=None, control: Control | None = None) -> dict:
    """Find the IdC instance (the one Quick uses if Quick exists), check its identity source type,
    Quick's sign-in method and the Kiro apps. Raises with an actionable message when something can
    only be fixed by hand."""
    sa = sso_admin or boto3.client("sso-admin", region_name=region)
    qs = quicksight or boto3.client("quicksight", region_name=quick_region)
    ctl = control or Control(region)

    quick = {"status": "NOT_SUBSCRIBED"}
    try:
        info = qs.describe_account_subscription(AwsAccountId=account_id)["AccountInfo"]
        quick = {"status": info.get("AccountSubscriptionStatus", ""), "auth": info.get("AuthenticationType", ""),
                 "instance": info.get("IAMIdentityCenterInstanceArn", ""), "name": info.get("AccountName", "")}
    except Exception as e:  # ResourceNotFoundException when there is no Quick account in this region
        if "NotFound" not in type(e).__name__ and "ResourceNotFound" not in str(e):
            raise
    if quick["status"] != "NOT_SUBSCRIBED" and quick.get("auth") != "IAM_IDENTITY_CENTER":
        raise RuntimeError(
            f"Amazon Quick account {quick.get('name')} signs in with {quick.get('auth')}, not IAM Identity Center. "
            "Quick cannot change its sign-in method after the account is created; the account would have to be "
            "deleted (all Quick content is lost) and recreated with IAM Identity Center. Not done automatically.")

    instances = sa.list_instances()["Instances"]
    if quick.get("instance"):
        inst = next((i for i in instances if i["InstanceArn"] == quick["instance"]), None)
        if not inst:
            raise RuntimeError(f"Quick uses IdC instance {quick['instance']}, which is not visible from this "
                               f"account/region ({region}); deploy where that instance lives.")
    elif instances:
        inst = instances[0]
    elif create_if_missing:
        arn = sa.create_instance(Name="feishu-sso")["InstanceArn"]
        for _ in range(30):
            inst = sa.describe_instance(InstanceArn=arn)
            if inst.get("Status") == "ACTIVE":
                break
            time.sleep(5)
        inst = {"InstanceArn": arn, "IdentityStoreId": inst["IdentityStoreId"]}
    else:
        raise RuntimeError("No IAM Identity Center instance in " + region)

    assoc = ctl("ListDirectoryAssociations", {"instanceArn": inst["InstanceArn"]}).get("directoryAssociations") or []
    dtype = assoc[0].get("directoryType", "") if assoc else ""
    if dtype == "ActiveDirectory":
        raise RuntimeError("IAM Identity Center uses Active Directory as identity source. Change it to the "
                           "Identity Center directory in the console first (that removes AD assignments).")

    apps = []
    try:
        for page in sa.get_paginator("list_applications").paginate(InstanceArn=inst["InstanceArn"]):
            apps += [a["Name"] for a in page["Applications"] if a.get("ApplicationProviderArn", "").endswith("/codewhisperer")]
    except Exception as e:
        log.warning("list_applications: %s", e)
    return {"InstanceArn": inst["InstanceArn"], "IdentityStoreId": inst["IdentityStoreId"],
            "PortalUrl": portal_url(inst["InstanceArn"], region), "QuickStatus": quick["status"],
            "KiroApps": ",".join(apps) or "none"}


# ---------------------------------------------------------------------------------------------
def _sp_config(ctl: Control, directory_id: str) -> dict:
    sp = ctl("GetAWSSPConfigurationForDirectory", {"directoryId": directory_id}).get("awsSPSAMLConfig") or {}
    acs = list(dict.fromkeys((sp.get("dualstackAcsURLList") or []) + (sp.get("acsURLList") or [])
                             + [u for u in (sp.get("dualstackAcsURL"), sp.get("acsURL")) if u]))
    return {"acs": acs, "issuer": sp.get("issuer", "")}


def ensure_identity_source(ctl: Control, directory_id: str, entity_id: str, metadata_xml: str, cert_pem: str,
                           cert_serial: str) -> dict:
    """Make the bridge the (only) external IdP of the directory. Idempotent."""
    cur = ctl("ListExternalIdPConfigurationsForDirectory", {"directoryId": directory_id}).get("associations") or []
    ours = [a for a in cur if (a.get("idpSAMLConfig") or {}).get("entityId") == entity_id]
    action = "unchanged"
    if ours:
        idp = ours[0]["idpId"]
        certs = ctl("ListExternalIdPCertificates", {"directoryId": directory_id, "idpId": idp}).get("idPCertificates") or []
        if not any(c.get("serialNumberString") == cert_serial for c in certs):
            ctl("ImportExternalIdPCertificate", {"directoryId": directory_id, "idpId": idp, "x509CertificateInPEM": cert_pem})
            for c in certs:
                ctl("DeleteExternalIdPCertificate", {"directoryId": directory_id, "idpId": idp,
                                                     "certificateId": c["certificateId"]})
            action = "certificate_rotated"
        if not ours[0].get("isEnabled"):
            ctl("EnableExternalIdPConfigurationForDirectory", {"directoryId": directory_id, "idpId": idp})
            action = "enabled"
        others = [a for a in cur if a["idpId"] != idp]
    else:
        others = cur
    for a in others:  # previous external IdP (Okta, Entra ID, an older bridge ...): replaced, as the console does
        if a.get("isEnabled"):
            ctl("DisableExternalIdPConfigurationForDirectory", {"directoryId": directory_id, "idpId": a["idpId"]})
        ctl("DeleteExternalIdPConfigurationForDirectory", {"directoryId": directory_id, "idpId": a["idpId"]})
        log.info(json.dumps({"event": "external_idp_removed", "idp": a["idpId"],
                             "entity": (a.get("idpSAMLConfig") or {}).get("entityId")}))
    if not ours:
        idp = ctl("CreateExternalIdPConfigurationForDirectory",
                  {"directoryId": directory_id, "idpSAMLMetadata": metadata_xml})["idpId"]
        ctl("EnableExternalIdPConfigurationForDirectory", {"directoryId": directory_id, "idpId": idp})
        action = "replaced" if others else "created"
    sp = _sp_config(ctl, directory_id)
    return {"idpId": idp, "action": action, "removed": [a["idpId"] for a in others], **sp}
