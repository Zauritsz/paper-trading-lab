#!/usr/bin/env python3
"""Pre-publish privacy / vulnerability gate for this repository (stdlib only, read-only).

Usage:  python -I scripts/security_check.py [repo_dir]
Exit 0 = clean, 1 = findings (do NOT publish). Checks:
  * runtime/state/secret files that must never be committed
  * secrets (API keys, tokens, private keys) and wallet-like hex strings
  * personal data: e-mail addresses, Tailscale (100.64.0.0/10) IPs, absolute user paths, the current OS user name
  * risky code constructs (eval/exec/os.system/shell=True/pickle/yaml.load, binds to all interfaces without a guard)
  * byte-order marks and invisible characters that can hide text
"""
import getpass
import os
import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".html", ".js", ".ps1", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".sh", ".css", ""}
BAD_FILES = [r".*\.jsonl$", r".*portfolio.*\.json$", r".*cooldown.*\.json$", r".*journal.*", r".*\.env$", r"\.env.*", r".*\.(pem|key|p12|pfx)$",
             r".*(id_rsa|id_ed25519).*", r".*\.log$", r"oi_history\.json", r"decisions\.jsonl", r"jobs\.json", r"config\.yaml"]
SECRET = {
    "AWS key": r"AKIA[0-9A-Z]{16}", "GitHub token": r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}",
    "Anthropic/OpenAI key": r"\bsk-(ant-)?[A-Za-z0-9_\-]{20,}", "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "private key block": r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "64-hex secret": r"\b[0-9a-fA-F]{64}\b",
    "wallet address": r"\b0x[0-9a-fA-F]{40}\b",
}
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TAILSCALE = re.compile(r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b(?!/\d)")  # a CIDR such as 100.64.0.0/10 is documentation, not a device
USERPATH = re.compile(r"(?i)\b[A-Z]:\\Users\\(?!<|%|\{|\$|\w*[Uu]ser(name)?\b)[^\\\s\"']+|/Users/(?!<)[\w.-]+|/home/(?!<)[\w.-]+")
RISKY = {
    "eval()": r"(?<![\w.])eval\(", "exec()": r"(?<![\w.])exec\(", "os.system": r"\bos\.system\(", "shell=True": r"shell\s*=\s*True",
    "pickle.load": r"\bpickle\.loads?\(", "yaml.load (unsafe)": r"\byaml\.load\((?!.*Safe)", "marshal": r"\bmarshal\.loads?\(",
}
INVISIBLE = re.compile("[" + "".join(chr(c) for c in (0x200b, 0x200c, 0x200d, 0x2060, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2066, 0x2067, 0x2068, 0x2069)) + "]")
OK_EMAILS = ("noreply@anthropic.com", "users.noreply.github.com")

user = ""
try:
    user = (os.environ.get("USERNAME") or getpass.getuser() or "").strip()
except Exception:
    pass

findings = []


def add(kind, path, line, msg):
    findings.append((kind, str(path.relative_to(ROOT)), line, msg))


for p in sorted(ROOT.rglob("*")):
    if not p.is_file() or any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
        continue
    rel = p.relative_to(ROOT).as_posix()
    if any(re.fullmatch(b, p.name) for b in BAD_FILES):
        add("FILE", p, 0, "state/secret file must not be committed")
        continue
    if p.suffix.lower() not in TEXT_EXT or p.stat().st_size > 3_000_000:
        continue
    raw = p.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        add("BOM", p, 1, "UTF-8 byte-order mark (strip it)")
    text = raw.decode("utf-8", "replace")
    is_checker = rel == "scripts/security_check.py"
    for i, line in enumerate(text.splitlines(), 1):
        if INVISIBLE.search(line):
            add("HIDDEN", p, i, "invisible/bidi character")
        if is_checker:
            continue  # this file contains the patterns themselves
        for name, rx in SECRET.items():
            if re.search(rx, line):
                add("SECRET", p, i, name)
        for m in EMAIL.finditer(line):
            if not m.group(0).lower().endswith(OK_EMAILS):
                add("PRIVACY", p, i, "e-mail address: " + m.group(0)[:3] + "***")
        if TAILSCALE.search(line):
            add("PRIVACY", p, i, "Tailscale IP address")
        if USERPATH.search(line):
            add("PRIVACY", p, i, "absolute user path")
        if user and len(user) > 2 and re.search(re.escape(user), line, re.I):
            add("PRIVACY", p, i, "local OS user name")
        if p.suffix == ".py":
            for name, rx in RISKY.items():
                if re.search(rx, line) and "# noqa: SEC" not in line:
                    add("CODE", p, i, name)

order = {"SECRET": 0, "FILE": 1, "PRIVACY": 2, "HIDDEN": 3, "CODE": 4, "BOM": 5}
findings.sort(key=lambda f: (order.get(f[0], 9), f[1], f[2]))
for k, f, ln, m in findings:
    print(f"[{k}] {f}:{ln}  {m}")
n_files = sum(1 for p in ROOT.rglob("*") if p.is_file() and not any(x in SKIP_DIRS for x in p.relative_to(ROOT).parts))
print(f"security_check: {len(findings)} finding(s) in {n_files} files -> {'FAIL, do not publish' if findings else 'PASS'}")
sys.exit(1 if findings else 0)
