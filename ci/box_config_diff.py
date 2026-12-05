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
built with (read from /helium/front/index.html as data, never run).

Masking: a value under a secret-like key (anywhere in a line), a URL
password, a --pass argument, or any long random-looking string becomes
<<m:xxxxxx>>, an HMAC under a key made for this run only. On the box side,
every piece of a line that the public tree never says is masked too, keys
included; only `image:` lines show as they are. Equal values mask equally
within one report, so an unchanged line drops out of the diff, but a value
can't be recovered or guessed from the report. Credential files (the MQTT
password file, certificates, the Helium keypair) are compared but never
printed; neither are binary files.

The report is meant to be pasted back for review: it holds the template's
own text and masked tokens, not secrets. Ceiling: a secret that equals a piece
of the public template and isn't under a secret-named key prints (public
text, but it shows the value in use). Read the report before you paste it.
It ignores file modes and ownership.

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
import subprocess
import sys

SECRET_KEY = re.compile(r"(?i)(pass(word|wd|phrase)?\b|passwd|password|passphrase|secret|token|api[_.-]?key|apikey|"
                        r"private[_.-]?key$|key[_.-]private$|privkey|jwt|credential|salt|cookie|dsn|(^|[_.-])key$|"
                        r"data_source_name)")
# Keys that name a setting about a secret, not the secret: paths, switches.
NOT_SECRET_KEY = re.compile(r"(?i)([_.-](path|file|enable|enabled|url)$|^force_|(^|[_.-])public[_.-]key$)")
# Values that can't be secrets, for the "still shares the template's value" list.
TRIVIAL = re.compile(r"(?i)^(|true|false|none|null|\d{1,6})$")
# A value runs to the end of the line, less a " # comment" or a trailing comma;
# a quoted value keeps its quotes outside the mask.
KV = re.compile(r"""^(\s*(?:-\s*|export\s+|-e\s+)?["']?)([\w.\-]+)(["']?\s*[=:]\s*)"""
                r"""("[^"]*"|'[^']*'|.*?)(\s+#.*|\s*,?\s*)$""")
URL_PASS = re.compile(r"(\b[a-z][\w+.-]*://[^:/@\s\"']*:)([^@\s\"']+)(@)")
CLI_PASS = re.compile(r"""(--pass(?:word)?[ =]|-P |["']--pass(?:word)?["']\s*,\s*["'])([^\s"']+)""")
# The same key test anywhere in a line: query strings, inline tables.
INLINE_KV = re.compile(r"""(?<![\w.-])([\w.-]+)(["']?\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s&;,"'}\])]+)""")
# Fail-closed layer, box side only: each whitespace-separated piece of a line
# (split around mask tokens) that never appears in the masked public tree is
# masked, keys included. Only image references stay readable as they are.
# Ceiling: a secret that equals a piece of the public template and isn't under
# a secret-named key shows (it's public text, but it would show the value used).
MASK_TOKEN = re.compile(r"(<<m:[0-9a-f]{6}>>)")
IMAGE_LINE = re.compile(r"^\s*image:\s*[\w./:@-]+\s*$")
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


def secret_key(key):
    return bool(SECRET_KEY.search(key)) and not NOT_SECRET_KEY.search(key)


class Masker:
    def __init__(self, key=None, vocab=None):
        self.key = key or os.urandom(16)
        self.vocab = vocab  # pieces of the masked public tree; None = pattern rules only

    def token(self, value):
        return "<<m:" + hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()[:6] + ">>"

    def _value(self, v):
        q = v[0] if len(v) >= 2 and v[0] in "\"'" and v[-1] == v[0] and v.count(v[0]) == 2 else ""
        inner = v[1:-1] if q else v
        return q + self.token(inner) + q if inner and not inner.startswith("<<m:") else v

    def line(self, line, box=False):
        m = KV.match(line)
        # A URL value keeps its user and host; URL_PASS masks its password.
        if m and secret_key(m.group(2)) and "://" not in m.group(4):
            line = m.group(1) + m.group(2) + m.group(3) + self._value(m.group(4)) + m.group(5)
        line = INLINE_KV.sub(lambda x: x.group(1) + x.group(2) + self._value(x.group(3))
                             if secret_key(x.group(1)) and "://" not in x.group(3) else x.group(0), line)
        line = URL_PASS.sub(lambda x: x.group(1) + self.token(x.group(2)) + x.group(3), line)
        line = CLI_PASS.sub(lambda x: x.group(1) + self.token(x.group(2)), line)
        line = RANDOMISH.sub(lambda x: self.token(x.group(0)) if _randomish(x.group(0)) else x.group(0), line)
        if box and self.vocab is not None and not IMAGE_LINE.match(line):
            line = re.sub(r"\S+", lambda x: "".join(
                p if not p or MASK_TOKEN.fullmatch(p) or p in self.vocab else self.token(p)
                for p in MASK_TOKEN.split(x.group(0))), line)
        return line

    def learn(self, tree):
        """Every piece of the tree's text files, masked as the tree side is, is known."""
        self.vocab = set()
        for rel in files_under(pathlib.Path(tree)):
            text, _ = _read(pathlib.Path(tree) / rel)
            if text is not None:
                for line in self.text(text):
                    for run in line.split():
                        self.vocab.update(MASK_TOKEN.split(run))

    def text(self, text, box=False):
        return [self.line(l, box) for l in text.splitlines()]


def _randomish(s):
    return bool(re.search(r"\d", s) and re.search(r"[A-Za-z]", s)) and not re.fullmatch(r"[a-z]+(?:[-_][a-z0-9]+)*", s)


class Result:
    def __init__(self, path, status, lines=(), withheld=False, size=0, binary=False):
        self.path, self.status, self.lines, self.withheld, self.size = path, status, list(lines), withheld, size
        self.binary = binary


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
    masker.learn(tree)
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
            lines = [] if btext is None or size > 20000 else masker.text(btext, box=True)
            results.append(Result(rel, "box-only", lines, size=size, binary=btext is None))
            continue
        ttext, tbytes = _read(t)
        if bbytes == tbytes:
            results.append(Result(rel, "same", size=size))
        elif btext is None or ttext is None:
            results.append(Result(rel, "differs", size=size, binary=True))
        else:
            diff = difflib.unified_diff(masker.text(ttext), masker.text(btext, box=True), "tree/" + rel, "box/" + rel,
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
            v = "" if v is None else json.dumps(v) if isinstance(v, bool) else str(v)
            env[var] = v[:-1] if var == "CHIRPSTACK_HOST" and v.endswith("/") else v
    return env


def env_text(env, masker):
    return "\n".join(f"{k}={masker.token(v) if k in SECRET_FRONT_VARS and v else v}" for k, v in env.items())


def write_env(path, env):
    for k, v in env.items():  # one value per line: a newline would add a variable
        if re.search(r"[\r\n\0]", k + v):
            raise ValueError(f"{k}: value holds a line break or NUL; refusing to write it")
    path = pathlib.Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # an existing file keeps its old mode otherwise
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


class _Param:
    def __init__(self, name):
        self.name = name


class _Literals:
    """Reads Nuxt's window.__NUXT__ payload without running it.

    Nuxt writes `function(a,b,...){return{config:{...},...}}(v1,v2,...)`, where
    every value is a literal (string, number, !0/!1, null, void 0, object or
    array) or one of the parameters. Anything else (a call, an operator, a
    property access) is refused with ValueError: this is the box's own front,
    but the page is built from upstream code and the script runs as root.
    """
    TOKEN = re.compile(r"""\s*(?:(?P<str>"(?:[^"\\\n]|\\.)*")|(?P<num>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"""
                       r"""|(?P<bang>![01])\b|(?P<void>void 0)\b|(?P<id>[A-Za-z_$][\w$]*)|(?P<p>[{}\[\]:,()]))""")

    MAX_DEPTH = 64

    def __init__(self, text):
        self.text, self.pos, self.depth = text, 0, 0

    def peek(self, punct):
        return re.compile(r"\s*" + re.escape(punct)).match(self.text, self.pos) is not None

    def next(self):
        m = self.TOKEN.match(self.text, self.pos)
        if not m:
            raise ValueError(f"unexpected {self.text[self.pos:self.pos + 20]!r} at {self.pos}")
        self.pos = m.end()
        return m.lastgroup, m.group(m.lastgroup)

    def expect(self, punct):
        kind, tok = self.next()
        if (kind, tok) != ("p", punct):
            raise ValueError(f"expected {punct!r}, got {tok!r} at {self.pos}")

    def value(self, params):
        kind, tok = self.next()
        if tok in "{[" and kind == "p":
            self.depth += 1
            if self.depth > self.MAX_DEPTH:
                raise ValueError("payload nested too deep")
            try:
                return self._container(tok, params)
            finally:
                self.depth -= 1
        if kind in ("str", "num"):
            return json.loads(tok)
        if kind == "bang":
            return tok == "!0"
        if kind == "void":
            return None
        if kind == "id":
            if tok in ("null", "true", "false"):
                return json.loads(tok)
            if tok in params:
                return _Param(tok)
            raise ValueError(f"unknown name {tok!r}")
        raise ValueError(f"unexpected {tok!r}")

    def _container(self, tok, params):
        if tok == "{":
            out = {}
            kind, tok = self.next()
            while tok != "}":
                if kind not in ("id", "str"):
                    raise ValueError(f"bad key {tok!r}")
                key = json.loads(tok) if kind == "str" else tok
                self.expect(":")
                out[key] = self.value(params)
                kind, tok = self.next()
                if tok == ",":
                    kind, tok = self.next()
                elif tok != "}":
                    raise ValueError(f"expected ',' or '}}', got {tok!r}")
            return out
        if tok == "[":
            out = []
            while True:
                if self.peek("]"):
                    self.next()
                    return out
                out.append(self.value(params))
                _, tok = self.next()
                if tok == "]":
                    return out
                if tok != ",":
                    raise ValueError(f"expected ',' or ']', got {tok!r}")


def _resolve(v, args):  # depth is bounded by _Literals.MAX_DEPTH
    if isinstance(v, _Param):
        return args.get(v.name)
    if isinstance(v, dict):
        return {k: _resolve(x, args) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x, args) for x in v]
    return v


def nuxt_config(html):
    """The publicRuntimeConfig in a generated index.html, read as data.

    Accepts the shapes Nuxt 2 writes: `function(params){return{...}}(args)`,
    the same wrapped in parentheses, or a plain object literal.
    """
    m = re.search(r"<script>window\.__NUXT__=(\(?)", html)
    if not m:
        raise ValueError("no window.__NUXT__ payload")
    r = _Literals(html)
    r.pos = m.end()
    fn = re.compile(r"function\(([\w$,]*)\)\{return\s*").match(html, r.pos)
    if fn:
        params = [p for p in fn.group(1).split(",") if p]
        r.pos = fn.end()
        body = r.value(set(params))
        for punct in "}(":
            r.expect(punct)
        values = []
        while not r.peek(")"):
            values.append(r.value(set()))
            if not r.peek(")"):
                r.expect(",")
        r.expect(")")
        config = _resolve(body, dict(zip(params, values)))
    else:
        config = r.value(set())
    if m.group(1):
        r.expect(")")
    if not re.compile(r"\s*;?\s*</script>").match(html, r.pos):
        raise ValueError("trailing code after the payload")
    if not isinstance(config, dict) or not isinstance(config.get("config"), dict):
        raise ValueError("payload has no config object")
    return config["config"]


def deployed_front_config(index_html):
    return nuxt_config(pathlib.Path(index_html).read_text())


def _git(src, *args):
    try:
        return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "?"


def report(box, src, masker, front, front_note=None):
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
            note = (" (credential file: compared, never printed)" if r.withheld else " (binary: not printed)"
                    if r.binary else f" ({r.size} bytes)" if r.size else "")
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
        print(f"\n## Front build values\n\nnot read: {front_note or f'no {box}/front/index.html'}")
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
    front, note = None, None
    if index.is_file():
        try:
            front = deployed_front_config(index)
        except ValueError as e:  # an unexpected payload shape: still give the config diff
            note = f"{index}: {e}"
    if a.write_front_env and front is None:
        sys.exit(f"--write-front-env: front build values not read ({note or f'no {index}'}); nothing written")
    if front is not None and a.write_front_env:
        write_env(a.write_front_env, front_env(front))
        print(f"(wrote {a.write_front_env}, mode 0600)", file=sys.stderr)
    report(a.box, a.src, masker, front, note)


if __name__ == "__main__":
    main()
