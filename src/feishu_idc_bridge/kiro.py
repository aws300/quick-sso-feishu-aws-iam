"""Subscribe an IAM Identity Center user to a Kiro plan (Kiro Pro by default).

Not a documented public API. This is the call the Kiro console makes when an admin subscribes a
user or group ("Users & Groups" > Add user), captured on 2026-12-02:

  POST https://management.<region>.kiro.dev/
  X-Amz-Target: KiroControlPlaneQDeveloperService.CreateAssignment   (SigV4 service "q")
  {"principalId": "<IdC user or group id>", "principalType": "USER" | "GROUP",
   "subscriptionType": "Q_DEVELOPER_STANDALONE_PRO"}

CloudTrail records it as q.amazonaws.com CreateAssignment, followed under the caller's identity by
user-subscriptions:CreateClaim and sso:CreateApplicationAssignment, so the caller needs those too.
A user subscribed this way showed KIRO_ENTERPRISE_PRO PENDING within seconds and ACTIVE after the
first kiro-cli sign-in. A *group* subscription with the user as a member produced no subscription
for that user within 10 minutes, which is why the bridge subscribes each new user directly.
"""
import json
import logging

log = logging.getLogger()

PLANS = {  # console plan -> subscriptionType seen in the console request
    "pro": "Q_DEVELOPER_STANDALONE_PRO",
}


class KiroSubscriber:
    def __init__(self, region: str, subscription_type: str, session=None, opener=None):
        self.region = region
        self.subscription_type = PLANS.get(subscription_type.lower(), subscription_type)
        self._session = session
        self._open = opener  # tests inject a fake transport

    def _send(self, target: str, body: dict) -> dict:
        import urllib.request

        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        url = f"https://management.{self.region}.kiro.dev/"
        req = AWSRequest(method="POST", url=url, data=json.dumps(body),
                         headers={"Content-Type": "application/x-amz-json-1.0", "X-Amz-Target": target})
        creds = (self._session or boto3.Session()).get_credentials().get_frozen_credentials()
        SigV4Auth(creds, "q", self.region).add_auth(req)
        if self._open:
            return self._open(url, dict(req.headers), req.body)
        r = urllib.request.Request(url, data=req.body.encode() if isinstance(req.body, str) else req.body,
                                   headers=dict(req.headers), method="POST")
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"kiro CreateAssignment {e.code}: {e.read()[:300]!r}") from None

    def subscribe_user(self, user_id: str) -> dict:
        return self._send("KiroControlPlaneQDeveloperService.CreateAssignment",
                          {"principalId": user_id, "principalType": "USER",
                           "subscriptionType": self.subscription_type})
