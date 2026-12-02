# TODO

- [x] Phase 1 (verified 2026-12-02, also kiro-cli + automatic Kiro Pro): Amazon Quick web sign-in with Feishu through IAM Identity Center, with automatic
      Quick user creation (SAML bridge behind the shared CloudFront, Lambda@Edge body hash, JIT).
- [ ] Phase 2: Amazon Quick Desktop sign-in (reuses the web SSO).
- [x] Final goal (delivered as `infra/stack.yaml` + `scripts/deploy.sh`, stack `quick-sso` live): a one-click deployment for Feishu sign-in to Amazon Quick
      **and Kiro**, modelled on `platform/deploy/CloudFormation/CloudNativeFormation.yaml`
      (single template, custom resources for the steps that have no CloudFormation type: Feishu
      app values, IdC external IdP metadata, CloudFront origin/behavior on an existing
      distribution, DNS record, Quick role membership).
- [ ] Cleanup: delete Lambda@Edge function `quick-sso-edge-BodyHashFunction-PbfTgasUU9MV` (us-east-1)
      and its role once CloudFront has removed its replicas (stack `quick-sso-edge` deleted with it retained).
