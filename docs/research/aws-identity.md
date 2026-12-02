# Research: Feishu -> Lambda SAML bridge -> IAM Identity Center -> Amazon Quick

Retrieved 2026-12-01. Every claim is listed as: claim / URL / verbatim quote. Local copies of all
pages were downloaded to a temporary folder that has since been deleted; every claim below carries its source URL. "NOT FOUND IN DOCS" means I searched
the official pages listed and found no statement.

---

## 0. Live account facts (read-only AWS CLI, us-east-1, account 131166810173)

- `sso-admin list-instances`: instance `arn:aws:sso:::instance/ssoins-72235433cec9e751`,
  identity store `d-906671638d`, **OwnerAccountId 131166810173**, primary Region us-east-1, no extra Regions.
- `organizations describe-organization`: organization `o-4o90yevt55`, **management account 772966539074**.
  So the IdC instance is owned by a member account, which means it is an **account instance**, not an
  organization instance. This matters for section 3: the docs say the change-identity-source
  procedure needs an organization instance.
- `quicksight describe-account-subscription`: Edition ENTERPRISE, AuthenticationType IAM_IDENTITY_CENTER, ACCOUNT_CREATED.
- `quicksight list-role-memberships`: ADMIN -> `pro`; ADMIN_PRO -> `pro`; the other roles are empty. IdC groups: `pro`, `admin`.
- `sso-admin list-applications`: `xbase` (quicksight provider), and three Kiro (codewhisperer
  provider) apps: `KiroCreditPool-KCA4XP9PAVHW`, `KiroProfile-us-east-1` and
  `Kiro Sign-In - KiroProfile-us-east-1`. **Kiro shares this instance.**

---

## 1. IAM Identity Center external IdP (SAML 2.0)

### 1.1 Sign-in protocol is SAML 2.0 (SCIM is for provisioning). No OIDC external IdP for sign-in
- Claim: External IdPs connect through SAML 2.0 for sign-in and SCIM for provisioning.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html
  Quote: "you can connect your existing workforce identities from external identity providers (IdPs) through the Security Assertion Markup Language (SAML) 2.0 and System for Cross-Domain Identity Management (SCIM) protocols."
- Claim: The external-IdP identity source authenticates through SAML 2.0.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/confirm-identity-source.html
  Quote: "For external identity providers (IdPs) such as Okta or Microsoft Entra ID, you can use IAM Identity Center to authenticate identities from the IdPs through the Security Assertion Markup Language (SAML) 2.0 standard."
- Claim: The docs name no OIDC external IdP for sign-in. OIDC appears only as a **trusted token
  issuer**, which is used for trusted identity propagation (token exchange) and is not a
  user-sign-in identity source.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/using-apps-with-trusted-token-issuer.html
  Quote: "Trusted token issuers enable you to use trusted identity propagation with applications that authenticate outside of AWS." / "The token must be signed and in JSON Web Token (JWT) format using the RS256 algorithm."
  (Note: an explicit sentence such as "OIDC is not supported as an identity source" is NOT FOUND IN DOCS. The
  conclusion comes from the docs listing only SAML 2.0. A non-AWS blog states it outright:
  https://kane.mx/posts/2025/external-identity-source-aws-sso/ "AWS IAM Identity Center only accepts **SAML 2.0** for external identity providers.")

### 1.2 NameID format and value
- Claim: The NameID format must be emailAddress, the value must be RFC 2822 addr-spec, and it must exactly match the IdC **Username**.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html
  Quote: "IAM Identity Center requires a SAML nameID format of email address (that is, `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress`)." / "The value of the nameID field in assertions must be an RFC 2822 ... addr-spec compliant (“name@domain.com”) string" / "The SAML assertion's Subject NameID value must exactly match the **Username** of a user provisioned in IAM Identity Center. Sign-in fails if IAM Identity Center cannot match the NameID to a **Username**, even when the external IdP authenticates the user successfully."
- Claim: The match is on username, not on email.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "The nameID value must exactly match the user name of an existing user in IAM Identity Center (it doesn’t matter if the email address in IAM Identity Center matches or not – the inbound match is based on username)"
- Claim: The `persistent` NameID format is not accepted. The docs require emailAddress only.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "Ensure the NameID format in your identity provider's metadata file is the following: `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress`"

### 1.3 Other assertion and response constraints
- Claim: Only one assertion is allowed per response, and assertions must not be encrypted.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "The IAM Identity Center implementation of SAML 2.0 federation supports only 1 assertion in the SAML response between the identity provider and IAM Identity Center. It does not support encrypted SAML assertions."
- Claim: An encryption key is not supported, and IdC does not sign its AuthnRequests.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html
  Quote: "An encryption key is not supported." / "IAM Identity Center does not support signing SAML authentication requests that it sends to external IdPs."
- Claim: Limits on attributes apply when Attributes for access control is on (at most 50, single-valued, no duplicate names, SAML name format).
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "The number of attributes mapped in the SAML request must be 50 or less." / "The SAML request must not contain multi-valued attributes." / "The Name format must be a SAML specified format, not generic format."
- Claim: Size limits are 50,000 characters for an assertion and 2,500 characters for the IdP certificate.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html
  Quote: "SAML assertion limit | 50,000 characters | No" / "File size limit of the IdP certificate uploaded to IAM Identity Center | 2,500 (UTF-8) characters | No"
- Claim: IdC does not create users just in time from SAML. The user must already exist.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "IAM Identity Center does not perform “just in time” creation of users or groups for new users or groups via SAML federation. This means that the user must be pre-created in IAM Identity Center, either manually or via automatic provisioning, in order to sign in to IAM Identity Center."
- Claim: A mismatched ACS URL also causes "An unexpected error has occurred". Debug with the CloudTrail event `ExternalIdPDirectoryLogin`.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "This error can also occur when the Assertion Consumer Service (ACS) endpoint configured in your identity provider does not match the ACS URL provided by your IAM Identity Center instance." / "filtering on the event name **ExternalIdPDirectoryLogin**."
- Claim: The time on the signing side must be correct (clock skew), and the certificate must match.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html
  Quote: "Verify that the IdP certificate uploaded to IAM Identity Center is the same as what was provided by your IdP."
- **Signature algorithm (RSA-SHA256 vs SHA-1), signing the Response vs the Assertion,
  required Audience, Recipient, Destination and InResponseTo values, and allowed clock skew:
  NOT FOUND IN DOCS** (IdC user guide). The only algorithm list I found is for *IAM* SAML providers
  (https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_create_saml.html), which is a
  different service. Decide by testing; signing both Response and Assertion with RSA-SHA256 is the safe default.

### 1.4 SP-initiated and IdP-initiated
- Claim: SP-initiated flows start from the AWS access portal URL.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/require-user-reauthentication.html
  Quote: "This applies only to service provider (SP)-initiated sign-ins, where users sign in to AWS through your AWS access portal URL."
- Claim: IdP-initiated sign-ins exist and are handled (no AuthnRequest is sent). The docs imply support but do not say "supported" explicitly.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/require-user-reauthentication.html
  Quote: "If your users start from your IdP's own portal or application dashboard, that's an IdP-initiated sign-in. IAM Identity Center doesn't send a SAML request for those sign-ins, so this setting has no effect on them."
  Also https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html : "IdP-initiated sign-ins don't include `ForceAuthn`, because IAM Identity Center doesn't create the request."
- Claim: `ForceAuthn="true"` can be requested in SP-initiated flows.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html
  Quote: "IAM Identity Center sends `ForceAuthn="true"` in the SAML `AuthnRequest` to ask your IdP to re-authenticate the user. Your IdP must honor `ForceAuthn` for users to be prompted."
- RelayState handling for IdP-initiated deep links into a specific application (for example Quick): NOT FOUND IN DOCS.

### 1.5 ACS URL, issuer URL, metadata
- Claim: ACS URL patterns.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/multi-region-workforce-access.html
  Quote: "IPv4 only | Yes | Yes | **Pattern:** `https://[Region].signin.aws/platform/saml/acs/[Tenant ID]`" / "Alternative IPv4 only* ... `https://[Region].signin.aws.amazon.com/platform/saml/acs/[Tenant ID]`" / "Dual-stack ... `https://[Region].sso.signin.aws/platform/saml/acs/[Tenant ID]`"
- Claim: Get the ACS URL and the IdC issuer URL from the console's Service provider metadata, or download the metadata file.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/how-to-connect-idp.html
  Quote: "Under **Service provider metadata**, choose **Download metadata file** ... The SAML metadata file you download contains both IPv4-only and dual-stack assertion consumer service (ACS) URLs." / "An alternative approach is to not use the metadata file but to copy and paste the ACS URLs into the external IdP."
  And https://docs.aws.amazon.com/singlesignon/latest/userguide/gs-gwp.html : "Copy the **IAM Identity Assertion Consumer Service (ACS) URL** and **IAM Identity Center issuer URL**." / "Paste the **IAM Identity Center issuer URL** into the **Entity ID** field."
- Exact form of the IdC issuer (SP entity ID) URL: NOT FOUND IN DOCS as a pattern. Read it from the console or metadata.
- Claim: IdP metadata must contain entityID, an X.509 certificate and the SingleSignOnService URL, and must be at most 75,000 characters.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html
  Quote: "The metadata file cannot be over 75000 characters." / "The metadata must contain an entityId, X509 certificate, and SingleSignOnService as part of the sign-in URL."
- Claim: You upload IdP metadata, which carries the trust certificate. Instead of metadata you can enter the sign-in URL, issuer URL and certificate by hand.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/how-to-connect-idp.html
  Quote: "Under **Identity provider metadata**, choose **Choose file**, and locate the metadata file that you downloaded from your external identity provider. Then upload the file. This metadata file contains the necessary public x509 certificate used to trust messages that are sent from the IdP."
  And https://docs.aws.amazon.com/singlesignon/latest/userguide/gs-gwp.html : "Copy and paste the **Google SSO URL** into the **IdP Sign-in URL** field, **Google Issuer URL** into the **IdP issuer URL** field, and upload the **Google Certificate** as the **IdP certificate**."
- Claim: IdP metadata can be edited later (sign-in URL and issuer URL).
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/how-to-change-idp-metadata.html
  Quote: "You can make the changes to the IdP sign-in URL and or IdP issuer URL for your external IdP on this page."
- Claim: With multiple Regions the IdP must support multiple ACS URLs. (This instance has a single Region.)
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html
  Quote: "The IdP has to support multiple assertion consumer service (ACS) URLs if you plan to replicate IAM Identity Center to additional Regions"

### 1.6 IdP certificate rotation
- Claim: You import several certificates, all of them are trusted at the same time, and you delete the old one afterwards. At least one must remain.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/rotatesamlcert.html
  Quote: "All imported certificates are automatically active." / "At this point, IAM Identity Center will trust all incoming SAML messages signed from both of the certificates that you have imported." / "There must always be at least one valid certificate listed, and it cannot be removed." / "Make sure that the certificate file is downloaded in PEM encoded format."
- Claim: The console shows expiry indicators.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/samlcertexpirationindicators.html
  Quote: "**Yellow** – Indicates that a certificate expires in 90 days or less."
- An API or CLI to import an IdP certificate or set IdP metadata: NOT FOUND IN DOCS. Only console procedures are documented.

---

## 2. Identity Store API with an external IdP

### 2.1 Mutating APIs still work when SCIM is enabled
- Claim: When SCIM is enabled, the mutating Identity Store APIs remain callable by the management account and the delegated admin. Drift is the risk.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html
  Quote: "When you configure SCIM provisioning from an external IdP, the Identity Store APIs that allow for mutating users and group membership remain accessible. Principals in the management account and the delegated administrator account can call them." / "using mutating Identity Store APIs on a SCIM-provisioned directory can cause the directory in IAM Identity Center to drift from your external IdP."
- Claim: Once SCIM is enabled, the *console* cannot add or edit users.
  URL: same
  Quote: "After setting up automatic provisioning with SCIM for your IdP, you can no longer add or edit users in the IAM Identity Center console."
- Claim: An SCP can block mutations (`identitystore:Create*`, `Update*`, `Delete*`). This is a risk if the org applies it.
  URL: same. Quote: "If you want to prevent API-based mutations, attach a service control policy (SCP) to the delegated administrator account."
- Note (account instance): the quote above names "management account and the delegated administrator account". For an **account
  instance**, callers are principals of the owning account. A doc statement about this specific case: NOT FOUND IN DOCS.

### 2.2 External IdP without SCIM (manual provisioning)
- Claim: Without SCIM, users and groups are provisioned manually, with a username identical to the IdP's and a unique email.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html (section "Manual provisioning")
  Quote: "Some IdPs do not have System for Cross-domain Identity Management (SCIM) support or have an incompatible SCIM implementation. In those cases, you can manually provision users through the IAM Identity Center console. When you add users to IAM Identity Center, ensure that you set the user name to be identical to the user name that you have in your IdP. At a minimum, you must have a unique email address and user name." / "You must also manage all groups manually in IAM Identity Center."
- Claim: The CreateUser API is an alternative to console creation.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/addusers.html
  Quote: "Alternatively, you can call the AWS API operation CreateUser to add users."
- Claim: AWS's own tutorial uses `identitystore create-group` with an external IdP (Google Workspace) whose SCIM lacks groups.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/gs-gwp.html
  Quote: "After provisioning users, you can create groups using AWS CLI Identity Store create-group command"
- A sentence that explicitly says "CreateUser via API is supported with an external IdP and no SCIM": NOT FOUND IN DOCS.
  The CreateUser API reference lists no identity-source restriction. The manual-provisioning page says "console".

### 2.3 Users must exist before sign-in. Matching is NameID == UserName
- Claim: All users must be provisioned before assignment or sign-in.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html
  Quote: "When using an external IdP, you must provision all applicable users and groups into IAM Identity Center before you can make any assignments to AWS accounts or applications."
- Claim: The NameID must equal UserName (see 1.2). The SCIM page says the same.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html
  Quote: "For SCIM-provisioned users, make sure the attribute your IdP sends as the SAML `Subject` `NameID` is the same attribute you map to **Username** in your SCIM configuration. If they differ, sign-in fails."
- Claim: UserName and email must be non-null and unique, but UserName need not be the email. (For SAML it must be an email-format string; see 1.2.)
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/users-groups-provisioning.html
  Quote: "IAM Identity Center requires each user have a unique username. The username is the user’s primary identifier. The username does not have to match the user’s email address. IAM Identity Center requires that all usernames and email addresses for your users are non-NULL and unique."

### 2.4 CreateUser fields
- URL: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_CreateUser.html
- UserName: "A unique string used to identify the user. The length limit is 128 characters. ... `Administrator` and `AWSAdministrators` are reserved names" (API marks it "Required: No"; IdC requires it per 2.3).
- DisplayName: "When used in IAM Identity Center, this parameter is required."
- Name: "An object containing the name of the user. When used in IAM Identity Center, this parameter is required."
  (For SCIM, https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html : "every user must have a **First name**, **Last name**, **Username** and **Display name** value specified." Provide GivenName and FamilyName to be safe.)
- Emails: "Array Members: Fixed number of 1 item." (one email only)
- Errors: "ConflictException ... Performing the requested operation would violate an existing uniqueness claim in the identity store." Use this to make JIT creation idempotent.

### 2.5 Lookup, update, delete, membership
- GetUserId: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_GetUserId.html
  Quote: "For the unique attribute, the only valid paths are `userName` and `emails.value`."
- ListUsers filter is deprecated: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_ListUsers.html
  Quote: "Filtering for a `User` by the `UserName` attribute is deprecated. Instead, use the `GetUserId` API action."
- CreateGroupMembership: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_CreateGroupMembership.html
  Quote: "Creates a relationship between a member and a group. The following identifiers must be specified: `GroupId`, `IdentityStoreId`, and `MemberId`."
- UpdateUser: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_UpdateUser.html
  Quote: "A list of `AttributeOperation` objects to apply to the requested user. ... Array Members: Minimum number of 1 item. Maximum number of 100 items."
- DeleteUser: https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_DeleteUser.html
  Quote: "Deletes a user within an identity store given `UserId`."
- Claim: Deleting or disabling a user does not end active sessions.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html
  Quote: "If users are deleted or disabled in the IAM Identity Center console using Identity Store APIs, users with active sessions can continue to access integrated applications and accounts." / "You cannot revoke user sessions from the IAM Identity Center console after you've deleted the user."
- Claim: EventBridge events exist for identity store changes (useful for audit).
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/users-groups-provisioning.html
  Quote: "you can receive events in Amazon EventBridge when users, groups, group memberships, or the identity store itself are created, updated, or deleted"

### 2.6 Quotas and throttling
- URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html
  Quote: "Identity Store APIs have a throttle limit of 20 transactions per second (TPS) per API. This limit applies per Identity Store instance. You can open a support case to request a limit increase."
  Quote: "SCIM APIs have per-API throttle limits of 25 transactions per second (TPS) for write APIs and 40 TPS for read APIs."
  Quote: "Number of users supported in IAM Identity Center | 1,000,000" / "Number of groups supported in IAM Identity Center | 100,000"
  Quote: "Total number of groups that can be assigned to a permission set per AWS account, or to an application | 100 | No"

### 2.7 IAM actions (Service Authorization Reference)
- URL: https://docs.aws.amazon.com/service-authorization/latest/reference/list_awsidentitystore.html
  - "CreateUser | Grants permission to create a user in the specified IdentityStore" (resource Identitystore*; condition keys `identitystore:ReservedUserId`, `identitystore:UserExternalIdIssuers`)
  - "CreateGroupMembership | Grants permission to create a member to a group in the specified IdentityStore" (resources Group*, Identitystore*, User*)
  - "GetUserId | Grants permission to retrieve ID information about a user in the specified IdentityStore" (Identitystore*, User*)
  - "GetGroupId", "IsMemberInGroups", "ListGroupMembershipsForMember", "DescribeUser", "UpdateUser", "DeleteUser", "DeleteGroupMembership" are also listed.
  Minimum Lambda policy: `identitystore:GetUserId`, `identitystore:CreateUser`, `identitystore:GetGroupId`,
  `identitystore:IsMemberInGroups` (or `ListGroupMembershipsForMember`), `identitystore:CreateGroupMembership`, plus
  `UpdateUser`, `DeleteGroupMembership` and `DeleteUser` for sync and deprovisioning. Scope them to `arn:aws:identitystore::131166810173:identitystore/d-906671638d`
  and `arn:aws:identitystore:::user/*`, `arn:aws:identitystore:::group/*`, `arn:aws:identitystore:::membership/*`.
- Claim: Member accounts get read-only identitystore access to an organization instance.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-accounts.html
  Quote: "users who have access to a member account can use API actions that require **Read** permissions."

---

## 3. Changing the identity source from Identity Center directory to an external IdP

- Claim: **The procedure requires an Organization instance.** The live instance looks like an
  account instance (see section 0). **Possible blocker. Check in the console whether "Actions > Change
  identity source" is offered on this instance.**
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html
  Quote: "To complete this procedure, you'll need an Organization instance of IAM Identity Center."
  (The same sentence is on https://docs.aws.amazon.com/singlesignon/latest/userguide/how-to-change-idp-metadata.html)
  Counter-hint (not conclusive): https://docs.aws.amazon.com/prescriptive-guidance/latest/quick-suite-access-approach/iam-identity-center-integration.html
  Quote: "you can use an account instance that uses an identity source that supports both internal and external users."
  The capability table at https://docs.aws.amazon.com/singlesignon/latest/userguide/identity-center-instances.html
  has no row for "external IdP identity source". Explicit support or non-support for account instances: NOT FOUND IN DOCS.
- **Observed 2026-12-02 (live, account instance ssoins-72235433cec9e751):** the console offers
  "Change identity source > External identity provider" on this account instance and the switch
  succeeded. The wizard rejects IdP metadata without an HTTP-POST SingleSignOnService ("No loginURL
  with POST binding found in metadata"). It shows two ACS URLs (`<region>.sso.signin.aws` dual-stack
  and `<region>.signin.aws` IPv4-only); real AuthnRequests used the IPv4-only one.
- Claim: Switching between the Identity Center directory and an external IdP keeps users, groups, memberships and assignments.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html
  Quote: "When you change between the Identity Center directory and an external IdP, or between two external IdPs, IAM Identity Center preserves your users, groups, memberships, and assignments."
- Claim: Those assignments keep working only if the NameID matches the username.
  URL: same
  Quote: "Assignments and memberships work with correct assertions – your user assignments, group assignments, and group memberships continue to work as long as the new IdP sends the correct assertions (for example, SAML nameIDs). These assertions must match the user names and groups in IAM Identity Center."
  -> Correction (main agent, 2026-12-01): `pro` / `admin` are IdC *group* names, not usernames. The three users have e-mail user names (Quick lists them by e-mail). General rule still holds: any non-email user name cannot sign in through an external IdP (1.2) and must be renamed first.
- Claim: Sessions persist until the session duration expires. Rollback is possible.
  URL: same
  Quote: "Once you change your identity source to an external identity provider, active user sessions persist for the remainder of the maximum session duration configured in the console." / "Rollback – you can revert your identity source back to using IAM Identity Center at any time."
  On rollback: "For users who were in the external IdP and weren't in IAM Identity Center, an administrator must force a password reset."
- Claim: MFA moves to the IdP.
  URL: same. Quote: "If you change to an external IdP, your external IdP handles MFA."
  And https://docs.aws.amazon.com/singlesignon/latest/userguide/confirm-identity-source.html : "MFA in IAM Identity Center isn't supported for use by external identity providers."
- Claim: **All** IdC authentication goes to the external IdP, which affects Kiro and other apps on the same instance.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html
  Quote: "Regardless of how you provision users, IAM Identity Center redirects the AWS Management Console, command line interface, and application authentication to your external IdP."
  -> The three Kiro apps on this instance would also sign in through the Lambda bridge. Kiro-specific doc on this effect: NOT FOUND IN DOCS.
- Claim: The warning on the change page (it applies mainly to AD and permission sets).
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html
  Quote: "Depending on your current deployment, this change removes any user and group assignments that you configured in IAM Identity Center." / "Changing your identity source from Active Directory to the Identity Center directory or an external identity provider (IdP) retains your users, groups, memberships, and assignments."
- Claim: No outbound sync to the IdP.
  URL: https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html
  Quote: "No outbound synchronization – IAM Identity Center doesn't support outbound synchronization"
- Claim (Quick side): Quick's identity method is fixed at creation. Changing the *IdC* identity source does not change it.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/setting-up-sso.html
  Quote: "Identity methods can't be changed after your account is created." / irreversible: "Editing IAM Identity Center application attributes, for example the **requires assignment** attribute."

---

## 4. Amazon Quick with IAM Identity Center

- Claim: Quick users are added by mapping IdC groups to Quick roles. All members can sign in.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html
  Quote: "With IAM Identity Center, add users to AWS Quick by associating their IAM Identity Center group to an Admin, Admin Pro, Author, Author Pro, Reader, or Reader Pro role in Quick. All users in the selected groups are authorized to sign in to Quick."
- Claim: Groups are synced automatically, and access follows group membership.
  URL: https://docs.aws.amazon.com/prescriptive-guidance/latest/quick-suite-access-approach/iam-identity-center-integration.html
  Quote: "IAM Identity Center user groups are automatically synchronized with Quick." / "Quick access is provisioned based on the mapped IAM Identity Center group memberships."
- Claim: Changes take up to 5 minutes to propagate. This matters for JIT: a user added to the group right before the SAML post may not get access immediately.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html
  Quote: "When you make changes to users or groups in Quick, it can take up to five minutes for the change to take effect. Examples of such changes are the following: Deleting a user ... Adding or removing group members"
- Claim: With several groups, the broadest role wins.
  URL: same. Quote: "If a user is in multiple groups that are mapped to different AWS Quick role types, the user is able to access AWS Quick with the role that offers the broadest level of access."
- Claim: Console path to map groups.
  URL: same. Quote: "Choose **Manage Users**." / "Choose **Manage role groups**."
- Claim: API calls map groups to roles. Six role values.
  URL: https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateRoleMembership.html
  Quote: "Use `CreateRoleMembership` to add an existing Quick Sight group to an existing role." / "Valid Values: `ADMIN | AUTHOR | READER | ADMIN_PRO | AUTHOR_PRO | READER_PRO`" / MemberName: "The name of the group that you want to add to the role."
  URL: https://docs.aws.amazon.com/quicksight/latest/APIReference/API_ListRoleMemberships.html  Quote: "Lists all groups that are associated with a role."
  (Also DeleteRoleMembership: https://docs.aws.amazon.com/quicksight/latest/APIReference/API_DeleteRoleMembership.html)
- Claim: Role-group management needs IAM permissions, not only the Quick admin role.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/identity.html
  Quote: "| **Manage users > Role groups** | Yes |"
- RegisterUser with IdC: the API lists `IAM_IDENTITY_CENTER` as a valid IdentityType:
  URL: https://docs.aws.amazon.com/quicksight/latest/APIReference/API_RegisterUser.html  Quote: "Valid Values: `IAM | QUICKSIGHT | IAM_IDENTITY_CENTER`"
  An official statement that RegisterUser is supported or unsupported for IdC-authenticated accounts: **NOT FOUND IN DOCS**.
  (Unofficial: https://community.amazonquicksight.com/t/cannot-register-using-registeruser-and-specifying-iam-identity-center-for-identitytype/46634
  — a user got "Invalid resource identifiers provided" and the thread has no confirmed answer.) The documented IdC path is group-to-role mapping.
- Claim: **Billing starts when Quick detects the user through group sync, not at first sign-in.**
  URL: https://docs.aws.amazon.com/quick/latest/userguide/understanding-quick-user-billing.html
  Quote: "Billing for a Quick user begins when you provision the user in your account, not when the user first signs in." / "For users you map from a group in IAM Identity Center or Active Directory, billing begins when AWS Quick detects the user through group synchronization." / "When you remove a user partway through a billing period, you still pay for the full billing period in which the removal occurs." / "For a user who never signs in, you pay each billing period the user remains in your account"
  -> With JIT, users are added to the Quick group only at their first Feishu sign-in. A bulk contact sync that puts everyone in the mapped group would bill everyone.
- Claim: Subscriptions map to roles.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/user-types.html
  Quote: "**AWS Quick Professional** (or AWS Quick Sight Reader Pro role)" / "**AWS Quick Enterprise** (or AWS Quick Sight Author Pro role)" / "To manage AWS Quick users, billing and services, you need the Admin Pro role, which is the same as AWS Quick Enterprise user subscription." / "**AWS Quick Essentials** (or AWS Quick Sight Reader role) ... Starting on October 30th, 2026, Essentials users also have access to AWS Quick AI features." / "**AWS Quick Sight Author**"
  Also https://docs.aws.amazon.com/quicksight/latest/APIReference/API_RegisterUser.html : "Admin Pro users are billed at Author Pro pricing."
- Claim: IdC auth requires Enterprise edition and an admin group, and cannot be changed.
  URL: https://docs.aws.amazon.com/quick/latest/userguide/setting-up-sso.html
  Quote: "You must use AWS Quick Enterprise edition for IAM Identity Center authentication." / "You cannot change the authentication method after the Quick account is created."
- Claim: Irreversible actions.
  URL: same. Quote: "Disabling or deleting the AWS Quick application in the IAM Identity Center console." / "Deleting the IAM Identity Center instance that is configured to your AWS Quick account."
- Deprovisioning:
  - URL: https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html
    Quote: "IAM Identity Center or Active Directory users that are removed from a group that grants them access to Quick lose access to Quick. These users appear in the **Inactive users** list in Quick and remain there until an administrator removes them." / "If a user is deleted from IAM Identity Center or Active Directory or is removed from a group that's associated with a role in Quick, the user no longer exists in Quick. You do not need to delete the user in the Quick application. The deleted user will appear in the **Inactive users** list in Quick until the first day of the following month."
  - URL: https://docs.aws.amazon.com/quick/latest/userguide/user-lifecycle-data-handling.html
    Quote: "Removal from a directory group (IAM Identity Center or Active Directory) | The user can no longer sign in. | No asset cleanup runs automatically." / "Deactivating a user revokes the user's access but leaves the user's assets associated with them. ... Reactivating the user restores their access to those assets." / "AWS Quick also denies requests from the user's existing sessions after the change takes effect, which can take up to five minutes."
- Claim: Namespaces are not supported with IdC.
  URL: https://docs.aws.amazon.com/prescriptive-guidance/latest/quick-suite-access-approach/iam-identity-center-integration.html
  Quote: "the use of the namespaces feature in Quick is not supported if you use IAM Identity Center integration."

---

## 5. Samples and blogs found (web search, 2026-12-01)

Official AWS (aws.amazon.com/cn/blogs, aws-samples):
1. https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/ — "Amazon Quick 飞书SSO对接指南" (Amazon Quick Feishu SSO integration guide, 2026-07-01).
   Feishu is configured as a **SAML external IdP of IAM Identity Center** (a Feishu custom SAML app or Anycross), and Quick Web uses native IdC. Feishu has no SCIM,
   so a Lambda periodically pulls Feishu contacts and writes them to the **IdC SCIM endpoint**. Quick Desktop goes through Keycloak (OIDC).
   Quote: "身份来源：IAM Identity Center 将飞书配置为外部 IdP（SAML），用户实际通过飞书账号完成身份验证" (identity source: IAM Identity Center configures Feishu as an external IdP (SAML), and users authenticate with their Feishu accounts).
   **This is the closest official precedent to the target. Feishu itself can be the SAML IdP, so a self-built Lambda SAML IdP may be unnecessary.**
2. https://github.com/hhhsummer6967/feishu-idp-sync-to-aws — (personal repo linked from blog 1) Lambda Feishu-to-IdC user and group sync through the SCIM API
   (`scim_client.py`, SCIM endpoint plus bearer token). Includes a doc mapping Quick roles to IdC groups.
3. https://github.com/aws-samples/sample-for-amazon-quick-sso-with-feishu and blog
   https://aws.amazon.com/cn/blogs/china/authorization-login-standard-oidc-amazon-quick-idp-open-source/ (2026-07-21) — this is the
   "Cognito + serverless" Feishu SSO. A Lambda and API Gateway **Feishu OIDC adapter** signs id_tokens with KMS, with Cognito as the hub. Quick Web
   signs in through **IAM federation** (AssumeRole with an Email session tag, then getSigninToken), not IdC. It requires a Quick account with IAM-federation auth, so it **does not fit an
   IdC-authenticated Quick account**. README: "Amazon Quick Enterprise 账户，采用 IAM federation 认证" (an Amazon Quick Enterprise account using IAM federation authentication).
4. https://aws.amazon.com/cn/blogs/china/idp-implement-amazon-quick-sso-integration-saml-2-0-oidc/ (2026-08-14) — a self-built IdP for Quick
   (SAML 2.0 for Web and OIDC with PKCE for Desktop), but under **IAM Federation** (`IAM_AND_QUICKSIGHT`). Gives the exact AWS-federation SAML assertion
   (Role and RoleSessionName attributes, audience `https://signin.aws.amazon.com/saml`). This is a different target than IdC.
5. https://aws.amazon.com/cn/blogs/china/amazon-quick-desktop-enterprise-sso/ (2026-07-27) — Keycloak OIDC for Quick Desktop. Mode B (IdC) uses a Trusted Token Issuer
   and IdC users "需要手动添加" (must be added manually).
6. https://aws.amazon.com/cn/blogs/china/using-open-source-identity-keycloak-implement-amazon-quick-sso/ (2026-08-21) — Keycloak serves Quick Web (IAM SAML federation)
   and Desktop (OIDC), and coexists with an existing IdC used for Kiro without changing the IdC identity source.
7. https://aws.amazon.com/cn/blogs/china/amazon-quick-build-mcp-service-design-practice/ (2026-06-03) — "让Amazon Quick 操作飞书：构建远程MCP 服务的设计实践" (letting Amazon Quick operate Feishu: design practice for a remote MCP service).
   A remote MCP service on Bedrock AgentCore for Quick, with meta-tool orchestration and OAuth PKCE.
8. https://github.com/aws-samples/sample-lark-mcp-on-agentcore — a hosted remote MCP server built **on lark-cli** (450+ tools over 2500+ Feishu APIs)
   on AgentCore, per-user Feishu identity, for Quick Desktop, Kiro and others.
9. https://github.com/aws-samples/sample-lark-cli-mcp-wrapper-on-agentcore-runtime-and-identity — wraps lark-cli as an MCP server on AgentCore Runtime.
   Per-user Feishu tokens come from the AgentCore Identity Token Vault (OAuth 3LO). This is the "AgentCore 自建 MCP 基于 lark-cli" item (self-built MCP on AgentCore based on lark-cli).
10. https://aws.amazon.com/cn/blogs/china/quick-amazon-quick-lark/ (2026-07-08) — zero-code: the Quick remote MCP connector pointed at Feishu/Lark's official remote MCP server.

Lambda-based custom SAML IdP for IdC:
- An official AWS sample or blog of a **Lambda acting as a SAML IdP for IAM Identity Center**: **NOT FOUND**.
- Closest non-AWS pattern: https://kane.mx/posts/2025/external-identity-source-aws-sso/ (personal blog, 2025-12-31). Cognito OIDC is bridged to SAML
  by Cloudflare Access acting as the IdC external IdP, and a Cognito **Pre-Token Lambda just-in-time creates users in the Identity Store** before the SAML
  assertion. This is the same JIT idea as the target, with a SaaS SAML bridge instead of a Lambda.
- https://blog.purple-technology.com/how-to-build-serverless-app-with-saml-auth-via-aws-iam-identity-center/ — the opposite direction (IdC is the IdP for a Lambda app). Not applicable.
