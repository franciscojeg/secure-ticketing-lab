"""Client helpers; uses only stack outputs from your AWS account."""
import json
import os
import urllib.request
import urllib.error


def stack_outputs(session, stack):
    outputs = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"][0]["Outputs"]
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}


def config(via="api"):
    """Read stack outputs. via="edge" sends traffic through CloudFront (phase 7)."""
    import boto3
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    session = boto3.Session(region_name=region)
    cfg = stack_outputs(session, os.environ.get("LAB_STACK", "secure-tickets-lab"))
    if via == "edge":
        cfg.update(stack_outputs(session, os.environ.get("LAB_EDGE_STACK", "secure-tickets-edge")))
        cfg["BaseUrl"] = cfg["EdgeUrl"]
    return session, cfg


def authenticate(session, cfg, username, password):
    return session.client("cognito-idp").initiate_auth(
        ClientId=cfg["ClientId"], AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": username, "PASSWORD": password}
    )["AuthenticationResult"]["IdToken"]


def request(url, token, method, body=None, proof=False):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = token
    if proof:
        headers["x-lab-waf-test"] = "block"
    req = urllib.request.Request(url, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            data = json.loads(raw)
        except ValueError:
            # WAF and CloudFront block pages are HTML, not JSON.
            data = {"message": "Non-JSON HTTP error"}
        return exc.code, data if isinstance(data, dict) else {"message": str(data)}


def api(cfg, token, method, path, body=None, proof=False):
    """Call the lab through the selected entry point (CloudFront or API Gateway)."""
    return request(cfg.get("BaseUrl", cfg["ApiUrl"]) + path, token, method, body, proof)


def direct(cfg, token, method, path, body=None):
    """Call the regional API Gateway URL directly, skipping CloudFront on purpose."""
    return request(cfg["ApiUrl"] + path, token, method, body)
