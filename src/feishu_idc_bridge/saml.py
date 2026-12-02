"""Minimal SAML 2.0 IdP pieces: parse an AuthnRequest, build and sign a Response, emit metadata.

Only what IAM Identity Center needs as an external IdP: HTTP-Redirect / HTTP-POST binding for the
AuthnRequest, HTTP-POST binding for the Response, signed assertion (RSA-SHA256, exclusive C14N).
"""
import base64
import binascii
import datetime as dt
import html
import uuid
import zlib

from lxml import etree
from signxml import XMLSigner, methods

NS = {
    "samlp": "urn:oasis:names:tc:SAML:2.0:protocol",
    "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "md": "urn:oasis:names:tc:SAML:2.0:metadata",
}
NAMEID_EMAIL = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _ts(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _q(prefix: str, tag: str) -> str:
    return f"{{{NS[prefix]}}}{tag}"


def parse_authn_request(saml_request_b64: str, binding: str) -> dict:
    """Decode an AuthnRequest. HTTP-Redirect is base64(deflate(xml)); HTTP-POST is base64(xml)."""
    try:
        raw = base64.b64decode(saml_request_b64)
        if binding == "redirect":
            raw = zlib.decompress(raw, -15)
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        root = etree.fromstring(raw, parser)
    except (zlib.error, etree.XMLSyntaxError, binascii.Error) as e:
        raise ValueError(f"malformed SAMLRequest: {e}") from None
    if root.tag != _q("samlp", "AuthnRequest"):
        raise ValueError("not an AuthnRequest")
    issuer = root.findtext("saml:Issuer", namespaces=NS)
    return {
        "id": root.get("ID"),
        "acs_url": root.get("AssertionConsumerServiceURL"),
        "issuer": issuer,
    }


def build_response(
    *,
    idp_entity_id: str,
    sp_entity_id: str,
    acs_url: str,
    name_id: str,
    attributes: dict[str, str],
    in_response_to: str | None,
    key_pem: bytes,
    cert_pem: bytes,
    lifetime_seconds: int = 300,
    session_hours: int = 8,
) -> bytes:
    """Return the serialized, signed samlp:Response (assertion signed)."""
    now = _now()
    not_after = now + dt.timedelta(seconds=lifetime_seconds)
    resp_id = "_" + uuid.uuid4().hex
    assertion_id = "_" + uuid.uuid4().hex

    resp = etree.Element(_q("samlp", "Response"), nsmap={"samlp": NS["samlp"], "saml": NS["saml"]})
    resp.set("ID", resp_id)
    resp.set("Version", "2.0")
    resp.set("IssueInstant", _ts(now))
    resp.set("Destination", acs_url)
    if in_response_to:
        resp.set("InResponseTo", in_response_to)
    etree.SubElement(resp, _q("saml", "Issuer")).text = idp_entity_id
    status = etree.SubElement(resp, _q("samlp", "Status"))
    etree.SubElement(status, _q("samlp", "StatusCode")).set(
        "Value", "urn:oasis:names:tc:SAML:2.0:status:Success"
    )

    a = etree.SubElement(resp, _q("saml", "Assertion"))
    a.set("ID", assertion_id)
    a.set("Version", "2.0")
    a.set("IssueInstant", _ts(now))
    etree.SubElement(a, _q("saml", "Issuer")).text = idp_entity_id
    # signxml puts the enveloped signature where this placeholder is (schema: right after Issuer).
    etree.SubElement(a, _q("ds", "Signature"), nsmap={"ds": NS["ds"]}).set("Id", "placeholder")

    subj = etree.SubElement(a, _q("saml", "Subject"))
    nid = etree.SubElement(subj, _q("saml", "NameID"))
    nid.set("Format", NAMEID_EMAIL)
    nid.text = name_id
    sc = etree.SubElement(subj, _q("saml", "SubjectConfirmation"))
    sc.set("Method", "urn:oasis:names:tc:SAML:2.0:cm:bearer")
    scd = etree.SubElement(sc, _q("saml", "SubjectConfirmationData"))
    scd.set("NotOnOrAfter", _ts(not_after))
    scd.set("Recipient", acs_url)
    if in_response_to:
        scd.set("InResponseTo", in_response_to)

    cond = etree.SubElement(a, _q("saml", "Conditions"))
    cond.set("NotBefore", _ts(now - dt.timedelta(seconds=60)))
    cond.set("NotOnOrAfter", _ts(not_after))
    ar = etree.SubElement(cond, _q("saml", "AudienceRestriction"))
    etree.SubElement(ar, _q("saml", "Audience")).text = sp_entity_id

    authn = etree.SubElement(a, _q("saml", "AuthnStatement"))
    authn.set("AuthnInstant", _ts(now))
    authn.set("SessionIndex", assertion_id)
    authn.set("SessionNotOnOrAfter", _ts(now + dt.timedelta(hours=session_hours)))
    ctx = etree.SubElement(authn, _q("saml", "AuthnContext"))
    etree.SubElement(ctx, _q("saml", "AuthnContextClassRef")).text = (
        "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport"
    )

    if attributes:
        st = etree.SubElement(a, _q("saml", "AttributeStatement"))
        for name, value in attributes.items():
            attr = etree.SubElement(st, _q("saml", "Attribute"))
            attr.set("Name", name)
            attr.set("NameFormat", "urn:oasis:names:tc:SAML:2.0:attrname-format:unspecified")
            etree.SubElement(attr, _q("saml", "AttributeValue")).text = value

    signer = XMLSigner(
        method=methods.enveloped,
        signature_algorithm="rsa-sha256",
        digest_algorithm="sha256",
        c14n_algorithm=EXC_C14N,
    )
    signed_assertion = signer.sign(a, key=key_pem, cert=cert_pem, reference_uri=assertion_id)
    resp.replace(a, signed_assertion)
    return etree.tostring(resp, xml_declaration=False, encoding="utf-8")


def post_form(acs_url: str, saml_response: bytes, relay_state: str | None) -> str:
    """HTML page that auto-POSTs the response to the SP (HTTP-POST binding)."""
    b64 = base64.b64encode(saml_response).decode()
    relay = (
        f'<input type="hidden" name="RelayState" value="{html.escape(relay_state)}"/>'
        if relay_state
        else ""
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>Signing in…</title></head>"
        "<body onload='document.forms[0].submit()'>"
        f'<form method="post" action="{html.escape(acs_url)}">'
        f'<input type="hidden" name="SAMLResponse" value="{b64}"/>{relay}'
        "<noscript><button type='submit'>Continue</button></noscript></form></body></html>"
    )


def metadata(idp_entity_id: str, sso_url: str, cert_pem: bytes, bindings=("redirect", "post")) -> bytes:
    cert_b64 = b"".join(
        line for line in cert_pem.strip().splitlines() if not line.startswith(b"-----")
    ).decode()
    md = etree.Element(_q("md", "EntityDescriptor"), nsmap={"md": NS["md"], "ds": NS["ds"]})
    md.set("entityID", idp_entity_id)
    idp = etree.SubElement(md, _q("md", "IDPSSODescriptor"))
    idp.set("WantAuthnRequestsSigned", "false")
    idp.set("protocolSupportEnumeration", NS["samlp"])
    kd = etree.SubElement(idp, _q("md", "KeyDescriptor"))
    kd.set("use", "signing")
    ki = etree.SubElement(kd, _q("ds", "KeyInfo"))
    x5 = etree.SubElement(ki, _q("ds", "X509Data"))
    etree.SubElement(x5, _q("ds", "X509Certificate")).text = cert_b64
    etree.SubElement(idp, _q("md", "NameIDFormat")).text = NAMEID_EMAIL
    names = {"redirect": "HTTP-Redirect", "post": "HTTP-POST"}
    for binding in (names[b] for b in bindings):
        sso = etree.SubElement(idp, _q("md", "SingleSignOnService"))
        sso.set("Binding", f"urn:oasis:names:tc:SAML:2.0:bindings:{binding}")
        sso.set("Location", sso_url)
    return etree.tostring(md, xml_declaration=True, encoding="utf-8", pretty_print=True)
