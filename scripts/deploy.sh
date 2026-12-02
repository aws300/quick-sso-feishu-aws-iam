#!/usr/bin/env bash
# One-command deployment of infra/stack.yaml (Feishu sign-in for Amazon Quick and Kiro).
#
#   FEISHU_APP_ID=cli_xxx FEISHU_APP_SECRET=... IDENTITY_STORE_ID=d-xxxxxxxxxx \
#   IDC_ACS_URLS="https://us-east-1.sso.signin.aws/platform/saml/acs/...,https://us-east-1.signin.aws/platform/saml/acs/..." \
#   IDC_ISSUER_URL=https://us-east-1.signin.aws.amazon.com/platform/saml/d-xxxxxxxxxx \
#   [EXISTING_DISTRIBUTION_ID=E... PUBLIC_HOST=sso.example.com] [STACK=feishu-sso] scripts/deploy.sh
#
# Optional: PATH_PREFIX (/quick-sso), QUICK_GROUP (quick-feishu-users), QUICK_ROLE (READER_PRO|NONE),
# KIRO_SUBSCRIPTION (pro|""), ALLOWED_TENANT_KEYS, ALLOWED_EMAIL_DOMAINS, APP_START_URL,
# IDENTITY_STORE_REGION (us-east-1), ARTIFACT_BUCKET (default: created as <account>-<stack>-artifacts).
# The stack must live in us-east-1 (Lambda@Edge). Artifacts stay in your own private bucket.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${FEISHU_APP_ID:?}" "${FEISHU_APP_SECRET:?}" "${IDENTITY_STORE_ID:?}" "${IDC_ACS_URLS:?}" "${IDC_ISSUER_URL:?}"
STACK=${STACK:-feishu-sso}
REGION=us-east-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=${ARTIFACT_BUCKET:-$ACCOUNT-$STACK-artifacts}

if ! aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  aws s3api create-bucket --bucket "$BUCKET" --region $REGION >/dev/null
  aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
fi

scripts/build.sh
cp -r src/deploy_custom build/lambda/
aws cloudformation package --region $REGION --template-file infra/stack.yaml --s3-bucket "$BUCKET" \
  --s3-prefix "$STACK" --output-template-file build/stack.packaged.yaml >/dev/null

params=(
  "FeishuAppId=$FEISHU_APP_ID" "FeishuAppSecret=$FEISHU_APP_SECRET"
  "IdentityStoreId=$IDENTITY_STORE_ID" "IdentityStoreRegion=${IDENTITY_STORE_REGION:-us-east-1}"
  "IdcAcsUrls=$IDC_ACS_URLS" "IdcIssuerUrl=$IDC_ISSUER_URL"
  "QuickGroupName=${QUICK_GROUP:-quick-feishu-users}" "QuickRole=${QUICK_ROLE:-READER_PRO}"
  "QuickRegion=${QUICK_REGION:-${IDENTITY_STORE_REGION:-us-east-1}}"
  "KiroSubscription=${KIRO_SUBSCRIPTION-pro}" "PathPrefix=${PATH_PREFIX:-/quick-sso}"
  "ExistingDistributionId=${EXISTING_DISTRIBUTION_ID:-}" "PublicHost=${PUBLIC_HOST:-}"
  "AllowedTenantKeys=${ALLOWED_TENANT_KEYS:-}" "AllowedEmailDomains=${ALLOWED_EMAIL_DOMAINS:-}"
  "AppStartUrl=${APP_START_URL:-}"
)
aws cloudformation deploy --region $REGION --stack-name "$STACK" --template-file build/stack.packaged.yaml \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameter-overrides "${params[@]}"
aws cloudformation describe-stacks --region $REGION --stack-name "$STACK" \
  --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output text
