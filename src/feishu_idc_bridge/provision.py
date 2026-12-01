"""Just-in-time provisioning of Feishu users into the IAM Identity Center identity store.

IAM Identity Center only lets a SAML subject sign in if a user with that user name already exists
in its identity store, so the bridge creates the user (and the group membership that maps to an
Amazon Quick role) right before it issues the assertion.
"""
import logging

import boto3
from botocore.exceptions import ClientError

log = logging.getLogger(__name__)


class UserDisabled(Exception):
    pass


class Provisioner:
    def __init__(self, identity_store_id: str, region: str | None = None, client=None):
        self.store = identity_store_id
        self.ids = client or boto3.client("identitystore", region_name=region)
        self._group_ids: dict[str, str] = {}

    def find_user(self, user_name: str) -> str | None:
        try:
            r = self.ids.get_user_id(
                IdentityStoreId=self.store,
                AlternateIdentifier={
                    "UniqueAttribute": {"AttributePath": "userName", "AttributeValue": user_name}
                },
            )
            return r["UserId"]
        except ClientError as e:
            if e.response["Error"]["Code"] == "ResourceNotFoundException":
                return None
            raise

    def group_id(self, display_name: str) -> str:
        if display_name not in self._group_ids:
            r = self.ids.get_group_id(
                IdentityStoreId=self.store,
                AlternateIdentifier={
                    "UniqueAttribute": {"AttributePath": "displayName", "AttributeValue": display_name}
                },
            )
            self._group_ids[display_name] = r["GroupId"]
        return self._group_ids[display_name]

    def ensure_user(self, *, email: str, display_name: str, given: str, family: str) -> tuple[str, bool]:
        """Return (user_id, created)."""
        uid = self.find_user(email)
        if uid:
            user = self.ids.describe_user(IdentityStoreId=self.store, UserId=uid)
            if user.get("UserStatus") == "DISABLED":
                raise UserDisabled(email)
            return uid, False
        try:
            r = self.ids.create_user(
                IdentityStoreId=self.store,
                UserName=email,
                DisplayName=display_name,
                Name={"Formatted": display_name, "GivenName": given, "FamilyName": family},
                Emails=[{"Value": email, "Type": "work", "Primary": True}],
            )
            log.info("created identity-store user %s", r["UserId"])
            return r["UserId"], True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConflictException":  # created concurrently
                uid = self.find_user(email)
                if uid:
                    return uid, False
            raise

    def ensure_membership(self, user_id: str, group_name: str) -> bool:
        """Add the user to the group; return True when a membership was created."""
        gid = self.group_id(group_name)
        r = self.ids.is_member_in_groups(
            IdentityStoreId=self.store, MemberId={"UserId": user_id}, GroupIds=[gid]
        )
        if r["Results"] and r["Results"][0]["MembershipExists"]:
            return False
        try:
            self.ids.create_group_membership(
                IdentityStoreId=self.store, GroupId=gid, MemberId={"UserId": user_id}
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConflictException":
                return False
            raise


def split_name(name: str, en_name: str | None = None) -> tuple[str, str]:
    """(given, family) for the identity store, which wants both. CJK names: first char = family."""
    if en_name and " " in en_name.strip():
        given, _, family = en_name.strip().rpartition(" ")
        return given, family
    name = (name or en_name or "user").strip()
    if len(name) >= 2 and not name.isascii():
        return name[1:], name[0]
    return name, name
