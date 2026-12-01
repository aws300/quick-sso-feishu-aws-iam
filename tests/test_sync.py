"""Feishu contact events -> identity store, with real AES-256-CBC encryption and X-Lark-Signature."""
import base64
import hashlib
import json
import os

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from test_flow import FakeIdentityStore

from feishu_idc_bridge.provision import Provisioner
from feishu_idc_sync import handler as sync

KEY, VTOKEN = "test-encrypt-key", "test-verification-token"


class Store(FakeIdentityStore):
    def list_group_memberships_for_member(self, IdentityStoreId, MemberId):
        return {"GroupMemberships": [{"MembershipId": f"{u}|{g}"} for (u, g) in self.members if u == MemberId["UserId"]]}

    def delete_group_membership(self, IdentityStoreId, MembershipId):
        self.members.discard(tuple(MembershipId.split("|")))

    def delete_user(self, IdentityStoreId, UserId):
        self.users.pop(UserId)


def encrypt(obj) -> str:  # what Feishu does, per the event-subscription doc
    key = hashlib.sha256(KEY.encode()).digest()
    iv = os.urandom(16)
    p = padding.PKCS7(128).padder()
    data = p.update(json.dumps(obj).encode()) + p.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.b64encode(iv + enc.update(data) + enc.finalize()).decode()


def post(payload, cfg, prov, sign=True, tamper=False):
    body = json.dumps({"encrypt": encrypt(payload)})
    ts, nonce = "1796100000", "n0nce"
    sig = hashlib.sha256((ts + nonce + KEY).encode() + body.encode()).hexdigest()
    headers = {"X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce,
               "X-Lark-Signature": ("0" * 64 if tamper else sig)} if sign else {}
    return sync.handler({"headers": headers, "body": body, "requestContext": {"http": {"method": "POST"}}}, cfg=cfg, prov=prov)


def setup():
    cfg = sync.Settings(env={"IDENTITY_STORE_ID": "d-x", "DEFAULT_GROUPS": "quick-readers",
                             "SYNC_DEPARTMENT_IDS": "od-quick"},
                        secrets={"feishu_encrypt_key": KEY, "feishu_verification_token": VTOKEN})
    store = Store()
    return cfg, store, Provisioner("d-x", client=store)


def event(et, **user):
    return {"schema": "2.0", "header": {"event_id": "e1", "event_type": et, "token": VTOKEN}, "event": {"object": user}}


def test_url_verification_challenge():
    cfg, _, prov = setup()
    r = post({"challenge": "abc", "token": VTOKEN, "type": "url_verification"}, cfg, prov, sign=False)
    assert r["statusCode"] == 200 and json.loads(r["body"]) == {"challenge": "abc"}


def test_created_in_scope_then_resigned():
    cfg, store, prov = setup()
    u = dict(open_id="ou_1", name="李四", enterprise_email="Li.Si@Example.com", department_ids=["od-quick"],
             status={"is_activated": True})
    r = post(event("contact.user.created_v3", **u), cfg, prov)
    assert json.loads(r["body"])["result"].startswith("created:")
    (uid, rec), = store.users.items()
    assert rec["UserName"] == "li.si@example.com" and store.members == {(uid, "g-readers")}
    r = post(event("contact.user.updated_v3", **dict(u, status={"is_resigned": True})), cfg, prov)
    assert json.loads(r["body"])["result"].startswith("offboard:") and not store.members
    assert uid in store.users  # kept (DELETE_ON_REMOVE=false), only access removed


def test_out_of_scope_department_is_skipped():
    cfg, store, prov = setup()
    r = post(event("contact.user.created_v3", name="王五", email="w@example.com", department_ids=["od-other"]), cfg, prov)
    assert json.loads(r["body"])["result"] == "skipped:out-of-scope" and not store.users


def test_bad_signature_and_bad_token_rejected():
    cfg, store, prov = setup()
    u = event("contact.user.created_v3", name="x", email="x@example.com", department_ids=["od-quick"])
    assert post(u, cfg, prov, tamper=True)["statusCode"] == 403
    u["header"]["token"] = "forged"
    assert post(u, cfg, prov)["statusCode"] == 403 and not store.users
