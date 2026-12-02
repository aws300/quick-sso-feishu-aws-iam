"""Offline tests for the one-click stack's custom resources (src/deploy_custom/handler.py)."""
import copy
import json

import pytest

from deploy_custom import handler as cr


class FakeSM:
    class exceptions:
        class ResourceNotFoundException(Exception):
            pass

    def __init__(self):
        self.value = "{}"

    def get_secret_value(self, SecretId):
        return {"SecretString": self.value}

    def put_secret_value(self, SecretId, SecretString):
        self.value = SecretString


DIST = {"ETag": "E1", "DistributionConfig": {
    "Origins": {"Quantity": 1, "Items": [{"Id": "app", "DomainName": "nlb.internal"}]},
    "CacheBehaviors": {"Quantity": 1, "Items": [{"PathPattern": "/api/*", "TargetOriginId": "app"}]},
}}


class FakeCF:
    def __init__(self):
        self.cfg = copy.deepcopy(DIST)
        self.updates = 0

    def get_distribution_config(self, Id):
        return copy.deepcopy(self.cfg)

    def update_distribution(self, Id, IfMatch, DistributionConfig):
        assert IfMatch == "E1"
        self.cfg["DistributionConfig"] = DistributionConfig
        self.updates += 1


@pytest.fixture()
def fakes(monkeypatch):
    sm, cf = FakeSM(), FakeCF()
    monkeypatch.setattr(cr.boto3, "client", lambda name, **kw: {"secretsmanager": sm, "cloudfront": cf}[name])
    return sm, cf


def test_signing_material_generates_once_and_keeps_keys(fakes):
    sm, _ = fakes
    cr.signing_material({"RequestType": "Create"}, {"SecretArn": "a", "FeishuAppSecret": "s1"})
    first = json.loads(sm.value)
    assert first["saml_private_key_pem"].startswith("-----BEGIN PRIVATE KEY")
    assert first["saml_cert_pem"].startswith("-----BEGIN CERTIFICATE") and first["feishu_app_secret"] == "s1"
    cr.signing_material({"RequestType": "Update"}, {"SecretArn": "a", "FeishuAppSecret": "s2"})
    second = json.loads(sm.value)
    assert second["saml_private_key_pem"] == first["saml_private_key_pem"]  # not rotated on update
    assert second["state_key"] == first["state_key"] and second["feishu_app_secret"] == "s2"


PROPS = {"DistributionId": "E2", "OriginId": "sso-bridge", "OriginDomain": "x.lambda-url.us-east-1.on.aws",
         "OriginAccessControlId": "OAC1", "PathPattern": "/quick-sso/*",
         "EdgeFunctionVersionArn": "arn:aws:lambda:us-east-1:1:function:edge:3"}


def test_route_added_first_and_removed_cleanly(fakes):
    _, cf = fakes
    pid, _ = cr.distribution_route({"RequestType": "Create"}, PROPS)
    c = cf.cfg["DistributionConfig"]
    assert [o["Id"] for o in c["Origins"]["Items"]] == ["app", "sso-bridge"]
    beh = c["CacheBehaviors"]["Items"]
    assert beh[0]["PathPattern"] == "/quick-sso/*" and beh[1]["PathPattern"] == "/api/*"
    assoc = beh[0]["LambdaFunctionAssociations"]["Items"][0]
    assert assoc["EventType"] == "origin-request" and assoc["IncludeBody"] is True
    assert c["Origins"]["Items"][1]["OriginAccessControlId"] == "OAC1"
    # update is idempotent: still one bridge origin and one bridge behavior
    cr.distribution_route({"RequestType": "Update", "OldResourceProperties": PROPS}, PROPS)
    c = cf.cfg["DistributionConfig"]
    assert len(c["Origins"]["Items"]) == 2 and len(c["CacheBehaviors"]["Items"]) == 2
    cr.distribution_route({"RequestType": "Delete", "PhysicalResourceId": pid}, PROPS)
    assert cf.cfg["DistributionConfig"] == DIST["DistributionConfig"]  # back to the original


# ------------------------------------------------------------------ identity source (idc.py)
from deploy_custom import idc  # noqa: E402


class FakeIdc:
    """In-memory SWBService control plane (operation names as captured from the IdC console)."""

    def __init__(self, configs=None):
        self.configs = configs or []
        self.calls = []
        self.n = 0

    def __call__(self, op, body):
        self.calls.append(op)
        find = lambda: next(c for c in self.configs if c["idpId"] == body["idpId"])  # noqa: E731
        if op == "ListExternalIdPConfigurationsForDirectory":
            return {"associations": copy.deepcopy(self.configs)}
        if op == "CreateExternalIdPConfigurationForDirectory":
            self.n += 1
            ent = re.search(r'entityID="([^"]+)"', body["idpSAMLMetadata"]).group(1)
            self.configs.append({"idpId": f"new{self.n}", "isEnabled": False, "idpSAMLConfig": {"entityId": ent},
                                 "certs": [{"certificateId": "c0", "serialNumberString": "S1"}]})
            return {"idpId": f"new{self.n}"}
        if op == "EnableExternalIdPConfigurationForDirectory":
            find()["isEnabled"] = True
            return {}
        if op == "DisableExternalIdPConfigurationForDirectory":
            find()["isEnabled"] = False
            return {}
        if op == "DeleteExternalIdPConfigurationForDirectory":
            assert not find()["isEnabled"], "console disables before deleting"
            self.configs = [c for c in self.configs if c["idpId"] != body["idpId"]]
            return {}
        if op == "ListExternalIdPCertificates":
            return {"idPCertificates": copy.deepcopy(find()["certs"])}
        if op == "ImportExternalIdPCertificate":
            find()["certs"].append({"certificateId": "c9", "serialNumberString": "S2"})
            return {"certificateId": "c9"}
        if op == "DeleteExternalIdPCertificate":
            find()["certs"] = [c for c in find()["certs"] if c["certificateId"] != body["certificateId"]]
            return {}
        if op == "GetAWSSPConfigurationForDirectory":
            return {"awsSPSAMLConfig": {"issuer": "https://us-east-1.signin.aws.amazon.com/platform/saml/d-1",
                                        "acsURLList": ["https://us-east-1.signin.aws/platform/saml/acs/x"],
                                        "dualstackAcsURLList": ["https://us-east-1.sso.signin.aws/platform/saml/acs/x"]}}
        raise AssertionError(op)


import re  # noqa: E402

ENT = "https://sso.example.com/quick-sso/saml/metadata"
MD = f'<md:EntityDescriptor entityID="{ENT}"/>'


def test_identity_source_from_idc_directory_creates_and_enables():
    f = FakeIdc()
    r = idc.ensure_identity_source(idc.Control("us-east-1", opener=f), "d-1", ENT, MD, "PEM", "S1")
    assert r["action"] == "created" and f.configs[0]["isEnabled"]
    assert r["acs"] == ["https://us-east-1.sso.signin.aws/platform/saml/acs/x",
                        "https://us-east-1.signin.aws/platform/saml/acs/x"]
    # second run changes nothing
    r2 = idc.ensure_identity_source(idc.Control("us-east-1", opener=f), "d-1", ENT, MD, "PEM", "S1")
    assert r2["action"] == "unchanged" and len(f.configs) == 1


def test_identity_source_replaces_other_external_idp():
    okta = {"idpId": "okta", "isEnabled": True, "idpSAMLConfig": {"entityId": "http://www.okta.com/x"}, "certs": []}
    f = FakeIdc([okta])
    r = idc.ensure_identity_source(idc.Control("us-east-1", opener=f), "d-1", ENT, MD, "PEM", "S1")
    assert r["action"] == "replaced" and r["removed"] == ["okta"]
    assert [c["idpSAMLConfig"]["entityId"] for c in f.configs] == [ENT]
    assert f.calls.index("DeleteExternalIdPConfigurationForDirectory") < f.calls.index(
        "CreateExternalIdPConfigurationForDirectory")


def test_identity_source_rotates_certificate_of_our_idp():
    f = FakeIdc()
    idc.ensure_identity_source(idc.Control("us-east-1", opener=f), "d-1", ENT, MD, "PEM", "S1")
    r = idc.ensure_identity_source(idc.Control("us-east-1", opener=f), "d-1", ENT, MD, "PEM2", "S2")
    assert r["action"] == "certificate_rotated"
    assert [c["serialNumberString"] for c in f.configs[0]["certs"]] == ["S2"]


class _QS:
    def __init__(self, info):
        self.info = info

    def describe_account_subscription(self, AwsAccountId):
        if self.info is None:
            raise type("ResourceNotFoundException", (Exception,), {})("no account")
        return {"AccountInfo": self.info}


class _SA:
    def list_instances(self):
        return {"Instances": [{"InstanceArn": "arn:aws:sso:::instance/ssoins-1", "IdentityStoreId": "d-1"}]}

    def get_paginator(self, name):
        apps = [{"Name": "KiroProfile-us-east-1", "ApplicationProviderArn": "arn:aws:sso::aws:applicationProvider/codewhisperer"},
                {"Name": "xbase", "ApplicationProviderArn": "arn:aws:sso::aws:applicationProvider/quicksight"}]
        return type("P", (), {"paginate": lambda self, **kw: [{"Applications": apps}]})()


def _ctl(dtype="UserPool"):
    return idc.Control("us-east-1", opener=lambda op, b: {"directoryAssociations": [{"directoryType": dtype}]})


def test_discover_finds_quick_instance_and_kiro():
    d = idc.discover("us-east-1", "us-east-1", "1", False, _SA(), _QS(
        {"AuthenticationType": "IAM_IDENTITY_CENTER", "IAMIdentityCenterInstanceArn": "arn:aws:sso:::instance/ssoins-1",
         "AccountSubscriptionStatus": "ACCOUNT_CREATED"}), _ctl())
    assert d["IdentityStoreId"] == "d-1" and d["KiroApps"] == "KiroProfile-us-east-1"
    assert d["PortalUrl"] == "https://ssoins-1.portal.us-east-1.app.aws"
    assert idc.discover("us-east-1", "us-east-1", "1", False, _SA(), _QS(None), _ctl())["QuickStatus"] == "NOT_SUBSCRIBED"


def test_discover_refuses_what_needs_manual_work():
    with pytest.raises(RuntimeError, match="cannot change its sign-in method"):
        idc.discover("us-east-1", "us-east-1", "1", False, _SA(), _QS(
            {"AuthenticationType": "IAM_AND_QUICKSIGHT", "AccountSubscriptionStatus": "ACCOUNT_CREATED"}), _ctl())
    with pytest.raises(RuntimeError, match="Active Directory"):
        idc.discover("us-east-1", "us-east-1", "1", False, _SA(), _QS(None), _ctl("ActiveDirectory"))
