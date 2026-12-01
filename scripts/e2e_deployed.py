"""Drive a deployed bridge end to end: AuthnRequest -> (Feishu redirect simulated) -> callback -> SAML POST,
then validate the SAMLResponse with python3-saml. Usage: e2e_deployed.py <bridge-url> <acs> <sp-issuer>"""
import base64, re, sys, urllib.parse, urllib.request, zlib, http.cookiejar
from onelogin.saml2.response import OneLogin_Saml2_Response
from onelogin.saml2.settings import OneLogin_Saml2_Settings
from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser

base, acs, issuer = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
xml = (f'<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
       f'ID="_e2e-req" Version="2.0" IssueInstant="2026-12-01T00:00:00Z" AssertionConsumerServiceURL="{acs}"><saml:Issuer>{issuer}</saml:Issuer></samlp:AuthnRequest>').encode()
c = zlib.compressobj(9, zlib.DEFLATED, -15); req = base64.b64encode(c.compress(xml) + c.flush()).decode()
jar = http.cookiejar.CookieJar()
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
try:
    op.open(f"{base}/saml/sso?" + urllib.parse.urlencode({"SAMLRequest": req, "RelayState": "e2e-relay"}))
except urllib.error.HTTPError as e:
    assert e.code == 302, e.code
    loc = e.headers["Location"]
print("1. /saml/sso -> 302", loc.split("?")[0])
state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(loc).query))["state"]
# Feishu would now authenticate the user and redirect back with ?code=..&state=..
html = op.open(f"{base}/callback?" + urllib.parse.urlencode({"code": "good-code", "state": state})).read().decode()
b64 = re.search(r'name="SAMLResponse" value="([^"]+)"', html).group(1)
action = re.search(r'action="([^"]+)"', html).group(1)
relay = re.search(r'name="RelayState" value="([^"]*)"', html).group(1)
print("2. /callback -> auto-POST form to", action, "RelayState =", relay)
md = OneLogin_Saml2_IdPMetadataParser.parse(urllib.request.urlopen(f"{base}/saml/metadata").read())
u = urllib.parse.urlparse(acs)
settings = OneLogin_Saml2_Settings({"strict": True, "sp": {"entityId": issuer, "assertionConsumerService": {"url": acs}},
    "idp": md["idp"], "security": {"wantAssertionsSigned": True, "rejectDeprecatedAlgorithm": True}}, sp_validation_only=True)
r = OneLogin_Saml2_Response(settings, b64)
ok = r.is_valid({"https": "on", "http_host": u.netloc, "script_name": u.path, "get_data": {}, "post_data": {}}, request_id="_e2e-req", raise_exceptions=True)
print("3. SP validation (python3-saml/libxmlsec1, cert from /saml/metadata):", ok, "NameID =", r.get_nameid(), r.get_nameid_format())
print("PASS" if ok and action == acs and relay == "e2e-relay" else "FAIL")
