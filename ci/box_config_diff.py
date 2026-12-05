#!/usr/bin/env python3
"""Compare the console box's config with the patched tree, with secrets masked.

Run on the box, as root (the configs are root-owned), from a checkout of
this repo's packaging branch after `ci/apply.sh`:

    sudo python3 ci/box_config_diff.py --box /helium --src build/src \\
        [--write-front-env /root/hcc-front.env]

It prints, for each file under /helium/docker-compose*.yml,
/helium/configuration and /helium/cli: same, differs (masked unified diff),
box-only (masked content) or tree-only. Then it lists secret-named values the box
still shares with the public template, and the values the deployed front was
built with (read from /helium/front/index.html; needs node or docker).

Masking: a value under a secret-like key, a URL password, a --pass argument,
or any long random-looking string becomes <<m:xxxxxx>>, an HMAC under a key
made for this run only. Equal values mask equally within one report, so an
unchanged line drops out of the diff, but a value can't be recovered or guessed
from the report. Credential files (the MQTT password file, certificates, the
Helium keypair) are listed by name only, never read.

The report is meant to be pasted back for review: it holds hostnames and
config, never a secret. Ceilings: it masks by pattern, so read it before you
paste it. It ignores file modes and ownership.

--write-front-env writes the deployed front's build values, MAP_KEY
included, to a 0600 file for ci/build-front.sh. Python 3.8+, stdlib only.
"""
import argparse
import difflib
import hashlib
import hmac
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

SECRET_KEY = re.compile(r"(?i)(pass(word|wd)?\b|passwd|password|secret|token|api[_.-]?key|apikey|private[_.-]?key$|"
                        r"privkey|jwt|credential|salt|cookie|dsn|(^|[_.-])key$|data_source_name)")
# Keys that name a setting about a secret, not the secret: paths, switches.
NOT_SECRET_KEY = re.compile(r"(?i)([_.-](path|file|enable|enabled|url)$|^force_|(^|[_.-])public[_.-]key$)")
# Values that can't be secrets, for the "still shares the template's value" list.
TRIVIAL = re.compile(r"(?i)^(|true|false|none|null|\d{1,6})$")
KV = re.compile(r"""^(\s*(?:-\s*)?["']?)([\w.\-]+)(["']?\s*[=:]\s*["']?)(.*?)(["']?\s*,?\s*)$""")
URL_PASS = re.compile(r"(\b[a-z][\w+.-]*://[^:/@\s\"']+:)([^@\s\"']+)(@)")
CLI_PASS = re.compile(r"(--pass(?:word)?[ =]|-P )(\S+)")
RANDOMISH = re.compile(r"(?<![\w/+=-])[A-Za-z0-9+/_\-]{20,}={0,2}(?![\w/+=-])")

# Under /helium, the only paths compared; everything else there is data.
SCOPES = ("configuration", "cli")
TOP_LEVEL = re.compile(r"docker-compose.*\.ya?ml(\.bak.*)?$")
# Credential files: listed, never opened.
WITHHELD = re.compile(r"(^|/)(password_file|passwd|keypair\.bin)$|\.(pem|key|crt|p12|bin)$|^configuration/(ssl|certbot)/")

FRONT_VARS = [  # publicRuntimeConfig key -> build variable (nuxt/console/nuxt.config.js)
    ("apiHost", "API_HOST"), ("chirpstackHost", "CHIRPSTACK_HOST"), ("defaultTenant", "DEFAULT_TENANT_ID"),
    ("consoleName", "CONSOLE_NAME"), ("termAndUse", "CONSOLE_TERMS"), ("maxDevices", "MAX_DEVICES"),
    ("disablePurchase", "DIS_DC_PURCHASE"), ("disableNewTenant", "DIS_NEW_TENANT"),
    ("disableStatTenant", "DIS_STAT_TENANT"), ("disableCaptcha", "DIS_CAPTCHA"), ("community", "DIS_FULL"),
    ("mapApiKey", "MAP_KEY"),
]
SECRET_FRONT_VARS = {"MAP_KEY"}

NUXT_JS = r"""
let s = ''; process.stdin.on('data', d => s += d).on('end', () => {
  const m = s.match(/<script>(window\.__NUXT__=[\s\S]*?)<\/script>/);
  if (!m) { console.error('no window.__NUXT__ in index.html'); process.exit(2); }
  const ctx = { window: {} };
  require('vm').runInNewContext(m[1], ctx, { timeout: 2000 });
  process.stdout.write(JSON.stringify(ctx.window.__NUXT__.config));
});
"""


def secret_key(key):
    return bool(SECRET_KEY.search(key)) and not NOT_SECRET_KEY.search(key)


class Masker:
    def __init__(self, key=None):
        self.key = key or os.urandom(16)

    def token(self, value):
        return "<<m:" + hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()[:6] + ">>"

    def line(self, line):
        m = KV.match(line)
        # A URL value keeps its user and host; URL_PASS masks its password.
        if m and m.group(4) and secret_key(m.group(2)) and "://" not in m.group(4):
            line = m.group(1) + m.group(2) + m.group(3) + self.token(m.group(4)) + m.group(5)
        line = URL_PASS.sub(lambda x: x.group(1) + self.token(x.group(2)) + x.group(3), line)
        line = CLI_PASS.sub(lambda x: x.group(1) + self.token(x.group(2)), line)
        return RANDOMISH.sub(lambda x: self.token(x.group(0)) if _randomish(x.group(0)) else x.group(0), line)

    def text(self, text):
        return [self.line(l) for l in text.splitlines()]


def _randomish(s):
    return bool(re.search(r"\d", s) and re.search(r"[A-Za-z]", s)) and not re.fullmatch(r"[a-z]+(?:[-_][a-z0-9]+)*", s)


class Result:
    def __init__(self, path, status, lines=(), withheld=False, size=0):
        self.path, self.status, self.lines, self.withheld, self.size = path, status, list(lines), withheld, size


def files_under(root):
    out = set()
    if not root.is_dir():
        return out
    for p in root.iterdir():
        if p.is_file() and TOP_LEVEL.match(p.name):
            out.add(p.name)
    for scope in SCOPES:
        for p in (root / scope).rglob("*"):
            if p.is_file() and not p.is_symlink():
                out.add(p.relative_to(root).as_posix())
    return out


def _read(p):
    data = p.read_bytes()
    if b"\0" in data[:8192]:
        return None, data
    return data.decode("utf-8", errors="replace"), data


def compare(box, tree, masker):
    box, tree = pathlib.Path(box), pathlib.Path(tree)
    on_box, in_tree = files_under(box), files_under(tree)
    results = []
    for rel in sorted(on_box | in_tree):
        b, t = box / rel, tree / rel
        withheld = bool(WITHHELD.search(rel))
        if rel not in on_box:
            results.append(Result(rel, "tree-only"))
            continue
        size = b.stat().st_size
        if withheld:
            status = "box-only" if rel not in in_tree else (
                "same" if b.read_bytes() == t.read_bytes() else "differs")
            results.append(Result(rel, status, withheld=True, size=size))
            continue
        btext, bbytes = _read(b)
        if rel not in in_tree:
            lines = [] if btext is None or size > 20000 else masker.text(btext)
            results.append(Result(rel, "box-only", lines, withheld=btext is None, size=size))
            continue
        ttext, tbytes = _read(t)
        if bbytes == tbytes:
            results.append(Result(rel, "same", size=size))
        elif btext is None or ttext is None:
            results.append(Result(rel, "differs", ["(binary)"], size=size))
        else:
            diff = difflib.unified_diff(masker.text(ttext), masker.text(btext), "tree/" + rel, "box/" + rel,
                                        n=1, lineterm="")
            lines = list(diff)
            # Only masked values changed when equal-masking lines cancel out: still differs, say so.
            results.append(Result(rel, "differs", lines or ["(differs only in masked or whitespace detail)"],
                                  size=size))
    return results


def _pairs(text):
    out = set()
    for line in text.splitlines():
        m = KV.match(line)
        if m and secret_key(m.group(2)) and not TRIVIAL.match(m.group(4)):
            out.add((m.group(2), m.group(4)))
        for u in URL_PASS.finditer(line):
            out.add(((m.group(2) if m else "url"), u.group(2)))
    return out


def defaults_kept(box, tree):
    """(path, key) for secret-named values the box still shares with the template."""
    box, tree = pathlib.Path(box), pathlib.Path(tree)
    kept = set()
    for rel in sorted(files_under(box) & files_under(tree)):
        if WITHHELD.search(rel):
            continue
        b, _ = _read(box / rel)
        t, _ = _read(tree / rel)
        if b is None or t is None:
            continue
        kept |= {(rel, k) for k, _ in _pairs(b) & _pairs(t)}
    return sorted(kept)


def front_env(config):
    env = {}
    for key, var in FRONT_VARS:
        if key in config:
            v = config[key]
            v = json.dumps(v) if isinstance(v, bool) else str(v)
            env[var] = v[:-1] if var == "CHIRPSTACK_HOST" and v.endswith("/") else v
    return env


def env_text(env, masker):
    return "\n".join(f"{k}={masker.token(v) if k in SECRET_FRONT_VARS and v else v}" for k, v in env.items())


def write_env(path, env):
    path = pathlib.Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in env.items()))
    os.chmod(path, 0o600)


def read_env(path):
    env = {}
    for line in pathlib.Path(path).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v
    return env


def front_mismatches(config, env, masker):
    """'VAR=built (wanted)' for each env value the built front doesn't carry."""
    built = front_env(config)
    show = lambda k, v: masker.token(v) if k in SECRET_FRONT_VARS and v else v  # noqa: E731
    return [f"{k}={show(k, built.get(k, '<absent>'))} (wanted {show(k, v)})"
            for k, v in env.items() if built.get(k) != v]


def deployed_front_config(index_html):
    """The publicRuntimeConfig the deployed front was built with."""
    html = pathlib.Path(index_html).read_text()
    if shutil.which("node"):
        cmd = ["node", "-e", NUXT_JS]
    else:
        cmd = ["docker", "run", "--rm", "-i", "--network", "none", "node:22-alpine", "node", "-e", NUXT_JS]
    out = subprocess.run(cmd, input=html, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def _git(src, *args):
    try:
        return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "?"


def report(box, src, masker, front):
    box, src = pathlib.Path(box), pathlib.Path(src)
    results = compare(box, src / "chirpstack", masker)
    count = lambda s: sum(r.status == s for r in results)  # noqa: E731
    print(f"# Box config vs patched tree\n\nbox {box}; tree {src}/chirpstack at {_git(src, 'log', '-1', '--format=%h %s')}")
    print(f"{count('same')} same, {count('differs')} differ, {count('box-only')} box-only, "
          f"{count('tree-only')} tree-only. Masked values look like {masker.token('example')}.\n")
    for status, title in (("differs", "Differs"), ("box-only", "Box only"), ("tree-only", "Tree only")):
        group = [r for r in results if r.status == status]
        if not group:
            continue
        print(f"## {title}\n")
        for r in group:
            note = " (credential file: not read)" if r.withheld else (f" ({r.size} bytes)" if r.size else "")
            print(f"### {r.path}{note}")
            if r.lines:
                print("```\n" + "\n".join(r.lines) + "\n```")
            print()
    withheld_same = [r.path for r in results if r.withheld and r.status == "same"]
    if withheld_same:
        print("## Credential files identical to the template\n\n" + "\n".join(f"- {p}" for p in withheld_same) + "\n")
    kept = defaults_kept(box, src / "chirpstack")
    print("## Secret-named values the box still shares with the public template\n")
    print("\n".join(f"- {p}: {k}" for p, k in kept) or "(none)")
    if front is None:
        print(f"\n## Front build values\n\nnot read: no {box}/front/index.html")
    else:
        print("\n## Front build values (from the deployed index.html)\n\n```\n" + env_text(front_env(front), masker)
              + "\n```")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--box", default="/helium")
    ap.add_argument("--src", default=str(pathlib.Path(__file__).resolve().parent.parent / "build" / "src"))
    ap.add_argument("--write-front-env", metavar="PATH")
    ap.add_argument("--front-only", metavar="INDEX_HTML",
                    help="only print the front build values found in this index.html")
    ap.add_argument("--expect", metavar="ENV_FILE",
                    help="with --front-only: fail unless the front carries every value in this env file")
    a = ap.parse_args()
    masker = Masker()
    if a.front_only:
        config = deployed_front_config(a.front_only)
        if a.expect:
            bad = front_mismatches(config, read_env(a.expect), masker)
            if bad:
                sys.exit("built front doesn't carry its env values:\n  " + "\n  ".join(bad))
            print(f"front carries every value in {a.expect}")
        else:
            print(env_text(front_env(config), masker))
        return
    if not (pathlib.Path(a.src) / "chirpstack").is_dir():
        sys.exit(f"no {a.src}/chirpstack: run ci/apply.sh first")
    index = pathlib.Path(a.box) / "front" / "index.html"
    front = deployed_front_config(index) if index.is_file() else None
    if front is not None and a.write_front_env:
        write_env(a.write_front_env, front_env(front))
        print(f"(wrote {a.write_front_env}, mode 0600)", file=sys.stderr)
    report(a.box, a.src, masker, front)


if __name__ == "__main__":
    main()
