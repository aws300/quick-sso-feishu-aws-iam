"""Live check of the JIT provisioning code against a real IAM Identity Center identity store.

Creates a throw-away group (not mapped to any Quick role, not assigned to any app) and a throw-away
user, runs Provisioner twice to prove idempotency, then deletes both.
Usage: python scripts/verify_idc_jit.py <identity-store-id> <region>
"""
import sys
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from feishu_idc_bridge.provision import Provisioner, split_name  # noqa: E402

store_id, region = sys.argv[1], sys.argv[2]
ids = boto3.client("identitystore", region_name=region)
tag = time.strftime("%Y%m%d%H%M%S")
group = f"quick-sso-bridge-selftest-{tag}"
email = f"quick-sso-bridge-selftest+{tag}@example.com"
gid = ids.create_group(IdentityStoreId=store_id, DisplayName=group, Description="temporary self-test, safe to delete")["GroupId"]
print("created temp group", group)
uid = None
try:
    p = Provisioner(store_id, client=ids)
    given, family = split_name("测试用户")
    uid, created = p.ensure_user(email=email, display_name="测试用户", given=given, family=family)
    print("ensure_user #1 ->", uid, "created =", created)
    uid2, created2 = p.ensure_user(email=email, display_name="测试用户", given=given, family=family)
    print("ensure_user #2 ->", uid2, "created =", created2)
    assert created and not created2 and uid == uid2
    print("ensure_membership #1 ->", p.ensure_membership(uid, group))
    print("ensure_membership #2 ->", p.ensure_membership(uid, group))
    u = ids.describe_user(IdentityStoreId=store_id, UserId=uid)
    print("describe_user:", {k: u.get(k) for k in ("UserName", "DisplayName", "Name", "Emails", "UserStatus")})
    print("is_member_in_groups:", ids.is_member_in_groups(IdentityStoreId=store_id, MemberId={"UserId": uid}, GroupIds=[gid])["Results"])
    print("PASS")
finally:
    if uid:
        for m in ids.list_group_memberships_for_member(IdentityStoreId=store_id, MemberId={"UserId": uid})["GroupMemberships"]:
            ids.delete_group_membership(IdentityStoreId=store_id, MembershipId=m["MembershipId"])
        ids.delete_user(IdentityStoreId=store_id, UserId=uid)
        print("deleted temp user")
    ids.delete_group(IdentityStoreId=store_id, GroupId=gid)
    print("deleted temp group")
