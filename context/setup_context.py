#!/usr/bin/env python3
"""
Stage 13, Ireland side: a per-tenant copy of the demo data, a Glue catalog over it, and AWS Context on top.

  apply     S3 bucket + per-tenant Parquet copy, Glue database per tenant, Glue auto-discovery on (the previous
            mode is saved), ingestion role, one Connection and one Agent Context per tenant. Re-runnable.
  wait      until each Agent Context's graph has entities (Glue's discovery run takes 10-15 minutes)
  status    what exists
  teardown  deletes all of the above and restores Glue's auto-discovery mode

IDs are kept in Parameter Store in the home region (Stockholm), under /BPADemo/context/, for the Stockholm tool.
Usage: python3 context/setup_context.py apply|wait|status|teardown [--dry-run] [--region eu-west-1]
"""
import argparse
import json
import os
import sys
import tempfile
import time

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalog  # noqa: E402

PREFIX = os.environ.get("BPADEMO_PREFIX", "BPADemo")          # BPADemo, or BPADemo-stg in staging (lib/names.sh)
PREFIX_LC = os.environ.get("BPADEMO_PREFIX_LC", "bpademo")
P = os.environ.get("BPADEMO_PARAM_ROOT", "/BPADemo") + "/context"


def log(msg):
    print(msg, flush=True)


class Ctx:
    def __init__(self, a):
        self.a, self.r, self.dry = a, a.region, a.dry_run
        self.acct = boto3.client("sts").get_caller_identity()["Account"]
        self.bucket = a.bucket or f"{PREFIX_LC}-context-{self.acct}-{self.r}"
        self.s3 = boto3.client("s3", region_name=self.r)
        self.glue = boto3.client("glue", region_name=self.r)
        self.cx = boto3.client("context", region_name=self.r)
        self.iam = boto3.client("iam")
        self.ssm = boto3.client("ssm", region_name=a.home_region)
        self.tenants = a.tenants.split(",")
        self.tags = {"Project": PREFIX, "Stage": "13"}

    # Parameter Store (home region)
    def put(self, k, v):
        if self.dry:
            log(f"  [dry-run] parameter {P}/{k} = {v}"); return
        self.ssm.put_parameter(Name=f"{P}/{k}", Value=str(v), Type="String", Overwrite=True)

    def get(self, k):
        try:
            return self.ssm.get_parameter(Name=f"{P}/{k}")["Parameter"]["Value"]
        except ClientError:
            return ""

    def find(self, lister, name):
        tok = None
        while True:
            r = lister(**({"nextToken": tok} if tok else {}))
            for i in r.get("items", []):
                if i.get("name") == name:
                    return i
            tok = r.get("nextToken")
            if not tok:
                return None

    # 1. data copy
    def data(self):
        log(f"== 1. Per-tenant copy in s3://{self.bucket} (no answer key, no review text)")
        out = tempfile.mkdtemp()
        schemas = catalog.build(self.a.data, self.a.parquet, out, self.tenants)
        for t in self.tenants:
            log("  " + t + ": " + ", ".join(f"{k[:-5]} {v}" for k, v in schemas[t].items() if k.endswith("#rows")))
        if self.dry:
            log(f"  [dry-run] create bucket {self.bucket} in {self.r} (private, encrypted, tagged) and upload "
                f"{len(self.tenants) * len(catalog.TABLES)} Parquet files"); return schemas
        try:
            self.s3.head_bucket(Bucket=self.bucket); log("  OK      bucket exists")
        except ClientError:
            self.s3.create_bucket(Bucket=self.bucket, CreateBucketConfiguration={"LocationConstraint": self.r})
            log("  OK      bucket created")
        self.s3.put_public_access_block(Bucket=self.bucket, PublicAccessBlockConfiguration={
            "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
        self.s3.put_bucket_encryption(Bucket=self.bucket, ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})
        self.s3.put_bucket_tagging(Bucket=self.bucket, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.items()]})
        for t in self.tenants:
            for name in catalog.TABLES:
                self.s3.upload_file(os.path.join(out, t, name, "part-0.parquet"), self.bucket, f"{t}/{name}/part-0.parquet")
        log(f"  OK      {len(self.tenants) * len(catalog.TABLES)} files uploaded")
        self.put("bucket", self.bucket); self.put("region", self.r)
        return schemas

    # 2. Glue
    def glue_dbs(self, schemas):
        log("== 2. Glue databases, one per tenant, with business descriptions")
        for t in self.tenants:
            db = catalog.db_name(t)
            if self.dry:
                log(f"  [dry-run] database {db}: tables {', '.join(catalog.TABLES)}"); continue
            try:
                self.glue.create_database(DatabaseInput={"Name": db, "Description": f"{PREFIX} copy of {t}'s data for AWS Context"},
                                          Tags=self.tags)
            except self.glue.exceptions.AlreadyExistsException:
                pass
            for name in catalog.TABLES:
                ti = catalog.glue_table_input(name, schemas[t][name], self.bucket, t)
                try:
                    self.glue.create_table(DatabaseName=db, TableInput=ti)
                except self.glue.exceptions.AlreadyExistsException:
                    self.glue.update_table(DatabaseName=db, TableInput=ti)
            log(f"  OK      {db}: {len(catalog.TABLES)} tables")

    # 3. auto-discovery + ingestion role
    def discovery_and_role(self):
        log("== 3. Glue auto-discovery and the ingestion role")
        mode = self.glue.get_catalog_discovery().get("Mode")
        if mode != "OPTED_IN":
            if not self.get("glue_discovery_before"):
                self.put("glue_discovery_before", mode)
            if self.dry:
                log(f"  [dry-run] Glue auto-discovery in {self.r}: {mode} -> OPTED_IN (restored on teardown)")
            else:
                self.glue.put_catalog_discovery(Mode="OPTED_IN"); log(f"  OK      auto-discovery {mode} -> OPTED_IN")
        else:
            log("  OK      auto-discovery already OPTED_IN")
        cat = f"arn:aws:glue:{self.r}:{self.acct}:catalog"
        trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "glue.amazonaws.com"},
                 "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": self.acct},
                 "ArnLike": {"aws:SourceArn": [cat, cat + "/*"]}}}]}
        pol = {"Version": "2012-10-17", "Statement": [
            {"Sid": "IngestFromGlueDataCatalog", "Effect": "Allow", "Action": "context:IngestAgentContext", "Resource": "*",
             "Condition": {"ArnLike": {"context:SourceArn": [cat, cat + "/*", f"arn:aws:glue:{self.r}:{self.acct}:connection/*"]},
                           "StringEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}},
            {"Sid": "SendGlueMetadata", "Effect": "Allow", "Action": "glue:SendMetadata", "Resource": cat}]}
        role = self.a.role_name
        if self.dry:
            log(f"  [dry-run] role {role}: only glue.amazonaws.com from this account's {self.r} catalog may assume it; "
                "allowed: context:IngestAgentContext (this catalog), glue:SendMetadata"); return f"arn:aws:iam::{self.acct}:role/{role}"
        try:
            arn = self.iam.get_role(RoleName=role)["Role"]["Arn"]; new = False
        except self.iam.exceptions.NoSuchEntityException:
            arn = self.iam.create_role(RoleName=role, AssumeRolePolicyDocument=json.dumps(trust),
                                       Description="BPADemo stage 13: Glue sends catalog metadata to AWS Context",
                                       Tags=[{"Key": k, "Value": v} for k, v in self.tags.items()])["Role"]["Arn"]; new = True
        self.iam.update_assume_role_policy(RoleName=role, PolicyDocument=json.dumps(trust))
        self.iam.put_role_policy(RoleName=role, PolicyName=f"{PREFIX}-Context-Ingest", PolicyDocument=json.dumps(pol))
        log(f"  OK      role {role} {'created' if new else 'updated'}")
        if new:
            time.sleep(15)
        return arn

    # 4. Context
    def ontology(self):
        try:
            for o in self.cx.list_ontologies().get("items", []):
                if o.get("arn", "").endswith("::ontology/data") or o.get("id") == "data":
                    return o["arn"]
        except ClientError:
            pass
        return f"arn:aws:context:{self.r}::ontology/data"

    def contexts(self, role_arn):
        log("== 4. AWS Context: one Connection and one Agent Context per tenant")
        onto = self.ontology()
        log(f"  ontology {onto}")
        for t in self.tenants:
            db = catalog.db_name(t)
            path = [{"level": "glueService", "id": "GLUE"}, {"level": "glueDatabase", "id": db}]
            cname, aname = f"{PREFIX}-Context-{t.replace('_', '-')}", f"{PREFIX}-{t.replace('_', '-')}"   # AWS Context names: letters, digits, hyphens
            if self.dry:
                log(f"  [dry-run] connection {cname} (Glue catalog, database {db} only, caller's permissions); "
                    f"agent context {aname}"); continue
            conn = self.find(self.cx.list_connections, cname)
            if not conn:
                conn = self.cx.create_connection(
                    name=cname, dataSource={"type": "GLUE_DATA_CATALOG", "location": {"arn": f"arn:aws:glue:{self.r}:{self.acct}:catalog"}},
                    scope={"selectors": [{"path": path}]}, ingestionConfig={"roleArn": role_arn}, tags=self.tags)
                log(f"  OK      connection {cname} created ({conn['id']})")
            else:
                log(f"  OK      connection {cname} exists ({conn['id']})")
            ac = self.find(self.cx.list_agent_contexts, aname)
            if not ac:
                ac = self.cx.create_agent_context(
                    name=aname, description=f"BPADemo: {t}'s brands, products, MAP policies, authorisations, listings, sellers and prices",
                    connectionMappings=[{"connectionId": conn["id"], "ontologyMappings": [{"ontologyId": onto}],
                                         "pathSegments": path, "type": "GLUE_DATA_CATALOG"}], tags=self.tags)
                log(f"  OK      agent context {aname} created ({ac['id']})")
            for _ in range(60):
                st = self.cx.get_agent_context(agentContextId=ac["id"])
                if st["status"] in ("ACTIVE", "FAILED"):
                    break
                time.sleep(10)
            if st["status"] != "ACTIVE":
                sys.exit(f"STOPPED: agent context {aname} is {st['status']}")
            log(f"  OK      agent context {aname} ACTIVE")
            self.put(f"{t}/connection_id", conn["id"]); self.put(f"{t}/agent_context_id", st["id"])
            self.put(f"{t}/agent_context_arn", st["arn"])

    def wait(self, timeout_min=30):
        log("== 5. Waiting for Glue's discovery run to fill each graph (usually 10-15 minutes)")
        if self.dry:
            log("  [dry-run] poll SearchAgentContext until each tenant's graph has entities"); return
        start, left = time.time(), set(self.tenants)
        while left and time.time() - start < timeout_min * 60:
            for t in sorted(left):
                r = self.cx.search_agent_context(agentContextId=self.get(f"{t}/agent_context_id"), query="listings",
                                                 searchType="AUTO", maxResults=5)
                if r.get("items"):
                    log(f"  OK      {t}: graph has entities after {int(time.time() - start)} s "
                        f"(e.g. {(r['items'][0].get('summary') or '')[:70]})")
                    left.discard(t)
            if left:
                log(f"  ... {int(time.time() - start)} s, still empty: {', '.join(sorted(left))}")
                time.sleep(60)
        if left:
            sys.exit(f"STOPPED: no entities after {timeout_min} min for {', '.join(left)}: check Glue auto-discovery, "
                     "the ingestion role, and CloudTrail for AssumeRole by glue.amazonaws.com (AWSGlueDiscovery-*)")

    def status(self):
        for t in self.tenants:
            aid = self.get(f"{t}/agent_context_id")
            s = self.cx.get_agent_context(agentContextId=aid)["status"] if aid else "none"
            log(f"  {t}: agent context {aid or '-'} {s}")
        log(f"  Glue auto-discovery: {self.glue.get_catalog_discovery().get('Mode')}; saved before: {self.get('glue_discovery_before') or '-'}")

    def teardown(self):
        log("== Teardown of stage 13's Ireland side")
        for t in self.tenants:
            aid, cid = self.get(f"{t}/agent_context_id"), self.get(f"{t}/connection_id")
            if self.dry:
                log(f"  [dry-run] delete agent context {aid or '-'} and connection {cid or '-'}"); continue
            if aid:
                try:
                    self.cx.delete_agent_context(agentContextId=aid)
                    for _ in range(60):
                        if not any(i["id"] == aid for i in self.cx.list_agent_contexts().get("items", [])):
                            break
                        time.sleep(10)
                    log(f"  OK      agent context {aid} deleted")
                except self.cx.exceptions.ResourceNotFoundException:
                    pass
            if cid:
                try:
                    self.cx.delete_connection(connectionId=cid, deletionMode="DELETE"); log(f"  OK      connection {cid} deleted")
                except self.cx.exceptions.ResourceNotFoundException:
                    pass
            db = catalog.db_name(t)
            try:
                self.glue.delete_database(Name=db); log(f"  OK      Glue database {db} deleted")
            except self.glue.exceptions.EntityNotFoundException:
                pass
        if self.dry:
            log(f"  [dry-run] empty and delete bucket {self.bucket}; delete role {self.a.role_name}; "
                f"restore Glue auto-discovery to {self.get('glue_discovery_before') or 'its current mode'}"); return
        try:
            objs = self.s3.list_objects_v2(Bucket=self.bucket).get("Contents", [])
            if objs:
                self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": [{"Key": o["Key"]} for o in objs]})
            self.s3.delete_bucket(Bucket=self.bucket); log(f"  OK      bucket {self.bucket} deleted")
        except ClientError as e:
            if e.response["Error"]["Code"] != "NoSuchBucket":
                raise
        try:
            self.iam.delete_role_policy(RoleName=self.a.role_name, PolicyName=f"{PREFIX}-Context-Ingest")
            self.iam.delete_role(RoleName=self.a.role_name); log(f"  OK      role {self.a.role_name} deleted")
        except self.iam.exceptions.NoSuchEntityException:
            pass
        before = self.get("glue_discovery_before")
        if before:
            self.glue.put_catalog_discovery(Mode=before); log(f"  OK      Glue auto-discovery restored to {before}")
        names = [p["Name"] for p in self.ssm.get_parameters_by_path(Path=P, Recursive=True).get("Parameters", [])]
        for i in range(0, len(names), 10):
            self.ssm.delete_parameters(Names=names[i:i + 10])
        log(f"  OK      {len(names)} parameters under {P} deleted")


def default_tenants():
    """Tenants with context true in tenants/<id>/tenant.json (stage F02)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tenants"))
    import tenants as tenant_config
    return [t["tenant_id"] for t in tenant_config.load_all() if t.get("context")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["apply", "wait", "status", "teardown"])
    ap.add_argument("--region", default="eu-west-1")
    ap.add_argument("--home-region", default=os.environ.get("AWS_REGION", "eu-north-1"))
    ap.add_argument("--tenants", default=",".join(default_tenants()))
    ap.add_argument("--bucket", default="")
    ap.add_argument("--role-name", default=f"{PREFIX}-Context-Ingestion")
    ap.add_argument("--data", default="./data")
    ap.add_argument("--parquet", default="./parquet")
    ap.add_argument("--timeout-min", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    c = Ctx(a)
    if a.action == "apply":
        schemas = c.data(); c.glue_dbs(schemas); role = c.discovery_and_role(); c.contexts(role)
    elif a.action == "wait":
        c.wait(a.timeout_min)
    elif a.action == "status":
        c.status()
    else:
        c.teardown()


if __name__ == "__main__":
    main()
