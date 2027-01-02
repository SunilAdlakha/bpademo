#!/usr/bin/env python3
"""
Stage F04: nothing private in the repository. Runs in every pull request check (pipeline/check.sh) and by hand.
Scans every tracked file for:

  - AWS account IDs: any 12-digit number (not part of a longer run of letters or digits, such as a hash) other than
    AWS's documented placeholders, and the real account in BPADEMO_ACCOUNT (set in CodeBuild, never in the repo),
    also written with dashes (1234-5678-9012)
  - AWS access keys (AKIA..., ASIA...) and secret keys written after aws_secret_access_key
  - private keys, GitHub tokens, Slack tokens
  - email addresses, except placeholders and no-reply addresses

Usage: python3 pipeline/leak_check.py            (exit 1 and the file:line of each finding)
"""
import os
import re
import subprocess
import sys

PLACEHOLDER_ACCOUNTS = {"111122223333", "123456789012", "000000000000"}
ALLOWED_EMAIL = re.compile(r"(@example\.(com|org)|noreply@anthropic\.com|@users\.noreply\.github\.com|^you@)", re.I)
RULES = [
    ("AWS account ID", re.compile(r"(?<![0-9A-Za-z])(\d{12})(?![0-9A-Za-z])")),
    ("AWS access key", re.compile(r"(?<![A-Z0-9])((?:AKIA|ASIA)[A-Z0-9]{16})(?![A-Z0-9])")),
    ("AWS secret key", re.compile(r"aws_secret_access_key\s*[=:]\s*['\"]?([A-Za-z0-9/+]{40})", re.I)),
    ("private key", re.compile(r"(-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----)")),
    ("GitHub token", re.compile(r"((?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("Slack token", re.compile(r"(xox[abprs]-[A-Za-z0-9-]{10,})")),
    ("email address", re.compile(r"(?<![\w.+-])([\w.+-]+@[\w-]+\.[\w.-]*[A-Za-z])")),
]


def findings(files, real_account=""):
    real = {real_account, f"{real_account[:4]}-{real_account[4:8]}-{real_account[8:]}"} - {"", "--"} if real_account else set()
    out = []
    for path in files:
        try:
            text = open(path, encoding="utf-8").read()
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for name, rx in RULES:
                for m in rx.finditer(line):
                    v = m.group(1)
                    if name == "AWS account ID" and v in PLACEHOLDER_ACCOUNTS:
                        continue
                    if name == "email address" and ALLOWED_EMAIL.search(v):
                        continue
                    out.append((path, n, name, v))
            for r in real:
                if r in line:
                    out.append((path, n, "this AWS account's ID", r))
    return out


def mask(v):
    return v[:4] + "…" + v[-2:] if len(v) > 8 else "…"


def main():
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    found = findings(files, os.environ.get("BPADEMO_ACCOUNT", "").strip())
    for path, n, name, v in found:
        print(f"  FAIL  {path}:{n}: {name} ({mask(v)})")
    print(f"  leak check: {len(files)} files, {len(found)} finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
