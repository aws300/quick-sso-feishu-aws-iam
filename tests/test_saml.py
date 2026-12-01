"""The signed response must pass an independent SAML SP implementation (python3-saml + libxmlsec1)."""
import base64

from conftest import ACS, BASE, SP_ISSUER, sp_request_data, sp_settings
from onelogin.saml2.response import OneLogin_Saml2_Response
from onelogin.saml2.settings import OneLogin_Saml2_Settings

from feishu_idc_bridge import saml

IDP = f"{BASE}/saml/metadata"


def _build(keypair, **kw):
    key, cert = keypair
    args = dict(idp_entity_id=IDP, sp_entity_id=SP_ISSUER, acs_url=ACS, name_id="zhang.san@example.com",
                attributes={"email": "zhang.san@example.com", "name": "张三"}, in_response_to="_req123",
                key_pem=key, cert_pem=cert)
    args.update(kw)
    return saml.build_response(**args)


def _validate(keypair, xml: bytes, request_id="_req123"):
    settings = OneLogin_Saml2_Settings(sp_settings(keypair[1], IDP), sp_validation_only=True)
    r = OneLogin_Saml2_Response(settings, base64.b64encode(xml).decode())
    ok = r.is_valid(sp_request_data(), request_id=request_id, raise_exceptions=False)
    return ok, r


def test_response_passes_sp_validation(keypair):
    ok, r = _validate(keypair, _build(keypair))
    assert ok, r.get_error()
    assert r.get_nameid() == "zhang.san@example.com"
    assert r.get_nameid_format().endswith("emailAddress")
    assert r.get_attributes()["name"] == ["张三"]
    assert r.get_session_index()


def test_idp_initiated_response_has_no_in_response_to(keypair):
    ok, r = _validate(keypair, _build(keypair, in_response_to=None), request_id=None)
    assert ok, r.get_error()


def test_tampered_nameid_is_rejected(keypair):
    xml = _build(keypair).replace(b"zhang.san@example.com</saml:NameID>", b"boss@example.com</saml:NameID>")
    ok, r = _validate(keypair, xml)
    assert not ok, "a modified NameID must break the signature"


def test_wrong_audience_is_rejected(keypair):
    ok, r = _validate(keypair, _build(keypair, sp_entity_id="https://evil.example/sp"))
    assert not ok and "audience" in r.get_error().lower()


def test_in_response_to_mismatch_is_rejected(keypair):
    ok, r = _validate(keypair, _build(keypair), request_id="_another")
    assert not ok


def test_metadata_parses(keypair):
    from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser
    md = saml.metadata(IDP, f"{BASE}/saml/sso", keypair[1])
    parsed = OneLogin_Saml2_IdPMetadataParser.parse(md)
    assert parsed["idp"]["entityId"] == IDP
    assert parsed["idp"]["singleSignOnService"]["url"] == f"{BASE}/saml/sso"
    assert parsed["idp"]["x509cert"]
