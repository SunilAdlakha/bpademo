#!/usr/bin/env python3
"""
Stage 09 setup steps (boto3). Each prints KEY=value lines for the stage script, and is safe to run again.
  cdn     CloudFront in front of the private UI bucket (origin access control; only this distribution can read it)
  api     HTTP API BPADemo-ChatAPI: GET /drafts and POST /decision, each behind a Cognito JWT authorizer,
          CORS for the site only, throttled
  url     the chat function's URL (CORS for the site only); the agent Runtime checks every token
  client  the BPADemo app client: sign-in with the code flow and PKCE, callback and sign-out to the site
"""
import argparse, json, os, sys, time

import boto3

CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"   # AWS managed cache policy
SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"   # AWS managed response headers policy
COMMENT = os.environ.get("BPADEMO_PREFIX", "BPADemo")   # finds this environment's distribution (BPADemo or BPADemo-stg)


def say(*a):
    print(*a, file=sys.stderr)


def cdn(a):
    cf, s3 = boto3.client("cloudfront"), boto3.client("s3", region_name=a.region)
    dist = next((d for p in cf.get_paginator("list_distributions").paginate()
                 for d in (p["DistributionList"].get("Items") or []) if d.get("Comment") == COMMENT), None)
    if a.dry_run:
        say(f"  [dry-run] {'keep' if dist else 'create'} CloudFront distribution '{COMMENT}' for s3://{a.bucket} (origin access control, HTTPS only)")
        return
    if not dist:
        oac_name = f"{a.prefix}-UI-OAC"
        oac = next((o for o in cf.list_origin_access_controls()["OriginAccessControlList"].get("Items", []) if o["Name"] == oac_name), None)
        oac_id = oac["Id"] if oac else cf.create_origin_access_control(OriginAccessControlConfig={
            "Name": oac_name, "Description": "BPADemo UI bucket", "SigningProtocol": "sigv4", "SigningBehavior": "always",
            "OriginAccessControlOriginType": "s3"})["OriginAccessControl"]["Id"]
        origin = f"{a.bucket}.s3.{a.region}.amazonaws.com"
        cfg = {"CallerReference": f"bpademo-{int(time.time())}", "Comment": COMMENT, "Enabled": True, "DefaultRootObject": "index.html",
               "PriceClass": "PriceClass_100", "HttpVersion": "http2and3", "IsIPV6Enabled": True,
               "Origins": {"Quantity": 1, "Items": [{"Id": "ui", "DomainName": origin, "OriginAccessControlId": oac_id,
                                                      "S3OriginConfig": {"OriginAccessIdentity": ""}}]},
               "DefaultCacheBehavior": {"TargetOriginId": "ui", "ViewerProtocolPolicy": "redirect-to-https",
                                        "AllowedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]},
                                        "CachePolicyId": CACHING_DISABLED, "ResponseHeadersPolicyId": SECURITY_HEADERS, "Compress": True}}
        r = cf.create_distribution_with_tags(DistributionConfigWithTags={"DistributionConfig": cfg, "Tags": {"Items": [
            {"Key": "Project", "Value": a.tag_project}, {"Key": "Stage", "Value": a.stage}]}})
        dist = r["Distribution"]
        say(f"  OK      CloudFront distribution {dist['Id']} created (it takes a few minutes to reach every edge location)")
    else:
        say(f"  OK      CloudFront distribution {dist['Id']} exists")
    arn = dist["ARN"]
    s3.put_bucket_policy(Bucket=a.bucket, Policy=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Sid": "OnlyTheBPADemoDistribution", "Effect": "Allow", "Principal": {"Service": "cloudfront.amazonaws.com"},
         "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{a.bucket}/*", "Condition": {"StringEquals": {"AWS:SourceArn": arn}}},
        {"Sid": "HttpsOnly", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
         "Resource": [f"arn:aws:s3:::{a.bucket}", f"arn:aws:s3:::{a.bucket}/*"], "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}))
    say("  OK      bucket policy: only this distribution can read the site")
    print(f"CDN_ID={dist['Id']}\nCDN_DOMAIN={dist['DomainName']}\nCDN_ARN={arn}")


def api(a):
    g, lam = boto3.client("apigatewayv2", region_name=a.region), boto3.client("lambda", region_name=a.region)
    found = next((x for x in g.get_apis()["Items"] if x["Name"] == a.name), None)
    cors = {"AllowOrigins": [a.origin], "AllowMethods": ["GET", "POST", "OPTIONS"], "AllowHeaders": ["authorization", "content-type"], "MaxAge": 600}
    if a.dry_run:
        say(f"  [dry-run] {'update' if found else 'create'} HTTP API {a.name}: GET /drafts, POST /decision, Cognito JWT authorizer, CORS {a.origin}")
        return
    if found:
        api_id = found["ApiId"]; g.update_api(ApiId=api_id, CorsConfiguration=cors)
    else:
        api_id = g.create_api(Name=a.name, ProtocolType="HTTP", CorsConfiguration=cors, Description="BPADemo chat UI: drafts and decisions",
                              Tags={"Project": a.tag_project, "Stage": a.stage})["ApiId"]
    issuer = f"https://cognito-idp.{a.region}.amazonaws.com/{a.pool}"
    auths = {x["Name"]: x["AuthorizerId"] for x in g.get_authorizers(ApiId=api_id)["Items"]}
    jwt = {"Audience": [a.client_id], "Issuer": issuer}
    if "cognito" in auths:
        auth_id = auths["cognito"]; g.update_authorizer(ApiId=api_id, AuthorizerId=auth_id, JwtConfiguration=jwt)
    else:
        auth_id = g.create_authorizer(ApiId=api_id, Name="cognito", AuthorizerType="JWT", IdentitySource=["$request.header.Authorization"],
                                      JwtConfiguration=jwt)["AuthorizerId"]
    integ = {x["IntegrationUri"]: x["IntegrationId"] for x in g.get_integrations(ApiId=api_id)["Items"]}
    routes = {x["RouteKey"]: x["RouteId"] for x in g.get_routes(ApiId=api_id)["Items"]}
    for key, fn in (("GET /drafts", a.backend_arn), ("POST /decision", a.approve_arn)):
        iid = integ.get(fn) or g.create_integration(ApiId=api_id, IntegrationType="AWS_PROXY", IntegrationUri=fn,
                                                     PayloadFormatVersion="2.0", TimeoutInMillis=29000)["IntegrationId"]
        integ[fn] = iid
        if key in routes:
            g.update_route(ApiId=api_id, RouteId=routes[key], AuthorizationType="JWT", AuthorizerId=auth_id, Target=f"integrations/{iid}")
        else:
            g.create_route(ApiId=api_id, RouteKey=key, AuthorizationType="JWT", AuthorizerId=auth_id, Target=f"integrations/{iid}")
        sid = f"bpademo-api-{key.split()[1].strip('/')}"
        try:
            lam.add_permission(FunctionName=fn, StatementId=sid, Action="lambda:InvokeFunction", Principal="apigateway.amazonaws.com",
                               SourceArn=f"arn:aws:execute-api:{a.region}:{a.account}:{api_id}/*/{key.split()[0]}{key.split()[1]}")
        except lam.exceptions.ResourceConflictException:
            pass
    stages = [s["StageName"] for s in g.get_stages(ApiId=api_id)["Items"]]
    settings = {"ThrottlingBurstLimit": 20, "ThrottlingRateLimit": 10}
    if "$default" in stages:
        g.update_stage(ApiId=api_id, StageName="$default", AutoDeploy=True, DefaultRouteSettings=settings)
    else:
        g.create_stage(ApiId=api_id, StageName="$default", AutoDeploy=True, DefaultRouteSettings=settings,
                       Tags={"Project": a.tag_project, "Stage": a.stage})
    say(f"  OK      HTTP API {api_id}: GET /drafts, POST /decision (Cognito JWT authorizer, 10 requests a second, CORS for the site only)")
    print(f"API_ID={api_id}\nAPI_URL=https://{api_id}.execute-api.{a.region}.amazonaws.com")


def url(a):
    lam = boto3.client("lambda", region_name=a.region)
    cors = {"AllowOrigins": [a.origin], "AllowMethods": ["POST"], "AllowHeaders": ["authorization", "content-type"], "MaxAge": 600}
    if a.dry_run:
        say(f"  [dry-run] function URL for {a.function} (CORS {a.origin}); the agent Runtime checks every token")
        return
    try:
        u = lam.update_function_url_config(FunctionName=a.function, AuthType="NONE", Cors=cors)["FunctionUrl"]
    except lam.exceptions.ResourceNotFoundException:
        u = lam.create_function_url_config(FunctionName=a.function, AuthType="NONE", Cors=cors, InvokeMode="BUFFERED")["FunctionUrl"]
    for sid, kw in (("bpademo-url", {"Action": "lambda:InvokeFunctionUrl", "FunctionUrlAuthType": "NONE"}),
                    ("bpademo-url-invoke", {"Action": "lambda:InvokeFunction", "InvokedViaFunctionUrl": True})):
        try:
            lam.add_permission(FunctionName=a.function, StatementId=sid, Principal="*", **kw)
        except lam.exceptions.ResourceConflictException:
            pass
    say(f"  OK      chat URL ready (CORS for the site only; no token, no answer)")
    print(f"CHAT_URL={u.rstrip('/')}/chat")


def client(a):
    idp = boto3.client("cognito-idp", region_name=a.region)
    if a.dry_run:
        say(f"  [dry-run] app client: code flow with PKCE, scopes openid and aws.cognito.signin.user.admin, callback {a.origin}/")
        return
    c = idp.describe_user_pool_client(UserPoolId=a.pool, ClientId=a.client_id)["UserPoolClient"]
    keep = ("ClientName", "RefreshTokenValidity", "AccessTokenValidity", "IdTokenValidity", "TokenValidityUnits", "ReadAttributes",
            "WriteAttributes", "ExplicitAuthFlows", "PreventUserExistenceErrors", "EnableTokenRevocation", "AuthSessionValidity")
    kw = {k: c[k] for k in keep if k in c}
    kw.update(SupportedIdentityProviders=["COGNITO"], CallbackURLs=[f"{a.origin}/"], LogoutURLs=[f"{a.origin}/"],
              AllowedOAuthFlows=["code"], AllowedOAuthScopes=["openid", "aws.cognito.signin.user.admin"], AllowedOAuthFlowsUserPoolClient=True)
    idp.update_user_pool_client(UserPoolId=a.pool, ClientId=a.client_id, **kw)
    say(f"  OK      app client: sign-in with the code flow and PKCE, back to {a.origin}/ (token settings unchanged)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["cdn", "api", "url", "client"])
    for x in ("region", "account", "prefix", "tag-project", "stage", "bucket", "name", "origin", "pool", "client-id",
              "backend-arn", "approve-arn", "function"):
        ap.add_argument("--" + x, default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    {"cdn": cdn, "api": api, "url": url, "client": client}[a.step](a)


if __name__ == "__main__":
    main()
