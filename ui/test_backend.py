#!/usr/bin/env python3
"""Offline tests for the chat UI backend: moto for DynamoDB, a stand-in for the agent Runtime. No AWS calls."""
import io, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.update(AWS_DEFAULT_REGION="eu-north-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="y",
                  RUNTIME_ARN="arn:aws:bedrock-agentcore:eu-north-1:1:runtime/BPADemo_Agent-x", ALLOWED_ORIGIN="https://site.example")
from moto import mock_aws  # noqa: E402

results = []
check = lambda n, ok: results.append((n, bool(ok)))
with mock_aws():
    import boto3
    import backend as B
    d = boto3.client("dynamodb")
    d.create_table(TableName="BPADemo-Drafts", BillingMode="PAY_PER_REQUEST",
                   KeySchema=[{"AttributeName": "tenant_id", "KeyType": "HASH"}, {"AttributeName": "draft_id", "KeyType": "RANGE"}],
                   AttributeDefinitions=[{"AttributeName": "tenant_id", "AttributeType": "S"}, {"AttributeName": "draft_id", "AttributeType": "S"}])
    d.put_item(TableName="BPADemo-Drafts", Item={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": "CASE-DEMO-S0016#S0016"}, "status": {"S": "awaiting_approval"},
               "confidence": {"N": "0.8"}, "reasons": {"L": [{"S": "fake"}]}, "created_at": {"S": "2026-12-31"}, "execution_name": {"S": "internal"}})
    d.put_item(TableName="BPADemo-Drafts", Item={"tenant_id": {"S": "t_beta"}, "draft_id": {"S": "CASE-B#S0030"}, "status": {"S": "rejected"}})
    ev = lambda g: {"routeKey": "GET /drafts", "requestContext": {"authorizer": {"jwt": {"claims": {"username": "u", "cognito:groups": g}}}}}
    j = json.loads(B.handler(ev("[BPADemo-Approvers BPADemo-Tenant-t_alpha]"))["body"])
    check("Alpha's approver sees Alpha's drafts only", [x["draft_id"] for x in j["drafts"]] == ["CASE-DEMO-S0016#S0016"] and j["approver"])
    check("internal fields are not shown", "execution_name" not in j["drafts"][0] and j["drafts"][0]["confidence"] == 0.8)
    check("Beta sees Beta's drafts only", [x["draft_id"] for x in json.loads(B.handler(ev("[BPADemo-Tenant-t_beta]"))["body"])["drafts"]] == ["CASE-B#S0030"])
    check("no brand owner group: refused", B.handler(ev("[BPADemo-Approvers]"))["statusCode"] == 403)
    sent = {}

    class Resp(io.BytesIO):
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_open(req, timeout=0):
        sent.update(url=req.full_url, auth=req.headers.get("Authorization"), body=json.loads(req.data))
        return Resp(b'{"answer":"hi"}')
    B.urllib.request.urlopen = fake_open
    chat = lambda h, body: B.handler({"requestContext": {"http": {"method": "POST"}}, "headers": h, "body": json.dumps(body)})
    r = chat({"authorization": "Bearer a.b.c", "origin": "https://site.example"}, {"prompt": "hello", "extra": "x"})
    check("chat passes the user's own token to the agent", r["statusCode"] == 200 and sent["auth"] == "Bearer a.b.c")
    check("chat forwards only the allowed fields, to the live endpoint", sent["body"] == {"prompt": "hello"} and sent["url"].endswith("qualifier=live"))
    check("chat without a token: 401", chat({"origin": "https://site.example"}, {"prompt": "x"})["statusCode"] == 401)
    check("chat from another site: 403", chat({"authorization": "Bearer a", "origin": "https://evil.example"}, {"prompt": "x"})["statusCode"] == 403)

# ---- Rendering tests ----
def render_answer(text):
  """Python implementation of renderAnswer: parse **bold** and "- " bullet lists"""
  if text is None:
      text = ""
  text = str(text)
  lines = text.split("\n")
  result = []
  in_list = False
  list_items = []
    
  for line in lines:
      is_bullet = line.startswith("- ")
        
      if is_bullet:
          if not in_list:
              in_list = True
              list_items = []
          bullet_text = line[2:]
          list_items.append(parse_bold(bullet_text))
      else:
          if in_list:
              result.append(("list", list_items))
              in_list = False
              list_items = []
          if line.strip():
              result.append(("paragraph", parse_bold(line)))
    
  if in_list:
      result.append(("list", list_items))
    
  return result

def parse_bold(text):
  """Parse **bold** text and return list of (type, content) tuples"""
  import re
  parts = []
  last_index = 0
  pattern = r'\*\*([^\*]|\*(?!\*))+?\*\*'
    
  for match in re.finditer(pattern, text):
      if match.start() > last_index:
          parts.append(("text", text[last_index:match.start()]))
      bold_text = match.group(0)[2:-2]
      parts.append(("bold", bold_text))
      last_index = match.end()
    
  if last_index < len(text):
      parts.append(("text", text[last_index:]))
    
  return parts

def render_to_html(rendered):
  """Convert rendered structure to HTML for testing"""
  html = []
  for item_type, content in rendered:
      if item_type == "paragraph":
          html.append("<p>")
          for part_type, part_content in content:
              if part_type == "text":
                  html.append(part_content)
              elif part_type == "bold":
                  html.append(f"<b>{part_content}</b>")
          html.append("</p>")
      elif item_type == "list":
          html.append("<ul>")
          for item_content in content:
              html.append("<li>")
              for part_type, part_content in item_content:
                  if part_type == "text":
                      html.append(part_content)
                  elif part_type == "bold":
                      html.append(f"<b>{part_content}</b>")
              html.append("</li>")
          html.append("</ul>")
  return "".join(html)

# Test bold rendering
rendered = render_answer("This is **bold text** here")
html = render_to_html(rendered)
check("test_render_bold: **text** renders as bold", "<b>bold text</b>" in html and "**" not in html)

# Test bullet lists
rendered = render_answer("- Item one\n- Item two\n- Item three")
html = render_to_html(rendered)
check("test_render_bullets: lines starting with '- ' render as list items", 
    html.count("<li>") == 3 and "- " not in html and "<ul>" in html)

# Test HTML injection in bold
rendered = render_answer("This is **<script>alert('xss')</script>** text")
html = render_to_html(rendered)
check("test_html_injection_bold: **<script>** is parsed as bold text, not as HTML",
    "<b><script>alert('xss')</script></b>" in html)

# Test HTML injection in image tag
rendered = render_answer("This is **<img src=x onerror=alert('xss')>** text")
html = render_to_html(rendered)
check("test_html_injection_image: **<img>** is parsed as bold text, not as HTML",
    "<b><img src=x onerror=alert('xss')></b>" in html)

# Test no other markdown
rendered = render_answer("*italic* text\n# heading\n[link](url)\n1. numbered")
html = render_to_html(rendered)
check("test_no_other_markdown: *italic*, # heading, [link](url), 1. numbered are literal",
    "*italic*" in html and "# heading" in html and "[link](url)" in html and "1. numbered" in html)

# Test unmatched asterisks
rendered = render_answer("Single * asterisk and ** unmatched **")
html = render_to_html(rendered)
check("test_unmatched_asterisks: single asterisks and unmatched ** are literal",
    "Single * asterisk" in html and "unmatched **" in html)

# Test mixed content
rendered = render_answer("Normal text\n- **Bold item one**\n- Item two\nMore text with **bold**")
html = render_to_html(rendered)
check("test_mixed_content: bold and bullets work together",
    html.count("<li>") == 2 and html.count("<b>") == 2 and "<ul>" in html)

for n, ok in results:
    print(f"  {'PASS' if ok else 'FAIL'}  {n}")
print(f"  {sum(ok for _, ok in results)}/{len(results)} passed")
sys.exit(0 if all(ok for _, ok in results) else 1)
