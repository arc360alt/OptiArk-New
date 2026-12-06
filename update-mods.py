#!/usr/bin/env python3
"""
update-mods.py — update every Modrinth mod in a packwiz pack to its newest
version for the pack's Minecraft version, then resolve incompatibilities by
rolling mods back until every mod's fabric.mod.json `depends` / `breaks`
rules are satisfied.

Usage:
    ./update-mods.py <pack-folder> [options]

    ./update-mods.py nvidium --dry-run      # show what would change
    ./update-mods.py sodium                 # update in place
    ./update-mods.py nvidium --allow-beta   # also consider beta versions

Options:
    --dry-run             Resolve and print the plan, but don't write anything.
    --allow-beta          Consider beta versions (default: releases only, unless
                          a mod has no release at all for this MC version).
    --allow-alpha         Consider alpha and beta versions.
    --keep-loader         Don't bump the Fabric loader version in pack.toml.
    --disable-unresolved  Move mods with conflicts that can't be resolved to
                          mods-disabled/ (default: just report them).

How compatibility is resolved
-----------------------------
1. Anchors (see RULES below) are chosen first and never moved:
     * Iris   -> newest version for this MC version.
     * Sodium -> exactly the Sodium build Iris's newest version pins on
                 Modrinth (Iris pins one exact Sodium version per release).
                 If Iris isn't in the pack or pins nothing, the OLDEST Sodium
                 release for this MC version is used instead.
2. Every other mod starts at its newest version.
3. Each jar's fabric.mod.json is read (and nested jars, so Fabric API
   sub-modules are understood). Every `depends` / `breaks` rule between mods
   in the pack, plus Minecraft and Fabric loader requirements, is checked.
4. On a violation, the mod that declared the rule is rolled back to the newest
   older version that satisfies it (e.g. Sodium Extra is rolled back until it
   accepts the pinned Sodium). If that mod is an anchor, the other mod is
   rolled back instead. Mods only ever move backwards, so this always ends.
5. Anything still broken is reported (or disabled with --disable-unresolved).

Downloaded jars are cached in ~/.cache/optiark-updater/ and checked against
Modrinth's sha512.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

# ── Anchor rules (keyed by Modrinth project id) ──────────────────────────────
IRIS = "YL57xq9U"
SODIUM = "AANobbMI"

RULES = {
    # Iris: always the newest version.
    IRIS: {"choose": "newest"},
    # Sodium: exactly the version Iris pins; otherwise the oldest release.
    SODIUM: {"choose": ("pinned-by", IRIS), "fallback": "oldest-release"},
}

API = "https://api.modrinth.com/v2"
USER_AGENT = "OptiArk-Updater/2.0"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "optiark-updater"
CHANNEL_RANK = {"release": 0, "beta": 1, "alpha": 2}
# Dependency ids that are always satisfied and skipped.
IGNORED_IDS = {"java", "mixinextras"}  # mixinextras ships inside Fabric Loader

# ── Terminal colours ─────────────────────────────────────────────────────────
if sys.stdout.isatty():
    RED, GREEN, YELLOW, BLUE, BOLD, DIM, NC = (
        "\033[0;31m", "\033[0;32m", "\033[1;33m", "\033[0;34m", "\033[1m", "\033[2m", "\033[0m")
else:
    RED = GREEN = YELLOW = BLUE = BOLD = DIM = NC = ""


def info(m): print(f"{BLUE}[INFO]{NC}  {m}")
def ok(m): print(f"{GREEN}[OK]{NC}    {m}")
def warn(m): print(f"{YELLOW}[WARN]{NC}  {m}")
def fail(m): print(f"{RED}[FAIL]{NC}  {m}")
def section(m): print(f"\n{BOLD}═══ {m} ═══{NC}")


# ═════════════════════════════════════════════════════════════════════════════
# HTTP
# ═════════════════════════════════════════════════════════════════════════════
def http_get(url, retries=4):
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries - 1:
                wait = int(e.headers.get("X-Ratelimit-Reset", "5") or 5)
                warn(f"Rate limited by Modrinth, waiting {wait}s...")
                time.sleep(wait)
                continue
            if e.code == 404:
                return None
            raise
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def api_json(path, **params):
    q = urllib.parse.urlencode({k: json.dumps(v) for k, v in params.items()})
    data = http_get(f"{API}{path}" + (f"?{q}" if q else ""))
    return json.loads(data) if data else None


# ═════════════════════════════════════════════════════════════════════════════
# Fabric version predicates (subset of Fabric Loader's semantics)
# ═════════════════════════════════════════════════════════════════════════════
class Ver:
    """A Fabric-style version. Semantic when the core is dotted numbers
    (wildcards x/X/* allowed in predicates); otherwise compared as a string."""

    def __init__(self, s):
        self.raw = s
        s = s.split("+", 1)[0]                          # drop build metadata
        core, sep, pre = s.partition("-")
        parts = core.split(".")
        self.semantic = bool(core) and all(re.fullmatch(r"\d+|[xX*]", p) for p in parts)
        if self.semantic:
            self.parts = [None if p in ("x", "X", "*") else int(p) for p in parts]
            # None = no prerelease (sorts highest); "" prerelease = lowest
            self.pre = pre.split(".") if sep else None
        else:
            self.str = s

    @property
    def wildcard(self):
        return self.semantic and None in self.parts

    def key(self, n):
        p = [x or 0 for x in self.parts] + [0] * (n - len(self.parts))
        return p[:n] if len(p) >= n else p


def _cmp_pre(a, b):
    if a is None and b is None: return 0
    if a is None: return 1
    if b is None: return -1
    for x, y in zip(a, b):
        if x == y: continue
        xd, yd = x.isdigit(), y.isdigit()
        if xd and yd: return (int(x) > int(y)) - (int(x) < int(y))
        if xd: return -1
        if yd: return 1
        return (x > y) - (x < y)
    return (len(a) > len(b)) - (len(a) < len(b))


def vcmp(a, b):
    """Compare two Ver objects; None if not comparable."""
    if not (a.semantic and b.semantic):
        if not a.semantic and not b.semantic:
            return (a.str > b.str) - (a.str < b.str)
        return None
    n = max(len(a.parts), len(b.parts))
    ka, kb = a.key(n), b.key(n)
    if ka != kb:
        return (ka > kb) - (ka < kb)
    return _cmp_pre(a.pre, b.pre)


def _bump(v, idx):
    """Version with component idx incremented and the rest zeroed, lowest prerelease."""
    parts = [x or 0 for x in v.parts]
    while len(parts) <= idx:
        parts.append(0)
    parts = parts[:idx] + [parts[idx] + 1] + [0] * (len(parts) - idx - 1)
    return Ver(".".join(map(str, parts)) + "-")


def _term_matches(term, ver):
    term = term.strip()
    if term in ("", "*"):
        return True
    m = re.match(r"^(>=|<=|>|<|=|~|\^)?(.+)$", term)
    op, target = m.group(1) or "=", Ver(m.group(2).strip())

    if not target.semantic or not ver.semantic:
        # Non-semantic: only equality is meaningful
        return op in ("=", "~", "^") and ver.raw.split("+")[0] == target.raw.split("+")[0]

    if target.wildcard:
        # "26.3.x" -> >=26.3.0- <26.4.0-
        fixed = []
        for p in target.parts:
            if p is None: break
            fixed.append(p)
        lo = Ver(".".join(map(str, fixed or [0])) + "-")
        if not fixed:
            return True
        hi = _bump(lo, len(fixed) - 1)
        if op == "=":
            return vcmp(ver, lo) >= 0 and vcmp(ver, hi) < 0
        if op in (">=", ">"): return vcmp(ver, lo) >= 0
        if op in ("<", "<="): return vcmp(ver, hi) < 0
        return vcmp(ver, lo) >= 0 and vcmp(ver, hi) < 0

    c = vcmp(ver, target)
    if op == "=": return c == 0
    if op == ">=": return c >= 0
    if op == "<=": return c <= 0
    if op == ">": return c > 0
    if op == "<": return c < 0
    if op == "~": return c >= 0 and vcmp(ver, _bump(target, 1)) < 0
    if op == "^": return c >= 0 and vcmp(ver, _bump(target, 0)) < 0
    return False


def matches(pred, version_str):
    """Fabric predicate: list = OR, space-separated string = AND."""
    ver = Ver(version_str)
    preds = pred if isinstance(pred, list) else [pred]
    for p in preds:
        if all(_term_matches(t, ver) for t in str(p).split()):
            return True
    return False


def pred_str(pred):
    return " || ".join(pred) if isinstance(pred, list) else str(pred)


# ═════════════════════════════════════════════════════════════════════════════
# Jar metadata
# ═════════════════════════════════════════════════════════════════════════════
def read_jar_meta(jar_bytes):
    """Return {id, version, depends, breaks, provides: {id: version}}."""
    meta = {"id": None, "version": None, "depends": {}, "breaks": {}, "provides": {}}

    def walk(data, top):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            fmj = json.loads(z.read("fabric.mod.json").decode("utf-8", "replace"), strict=False)
        except Exception:
            return
        mid, ver = fmj.get("id"), str(fmj.get("version", "0"))
        if top:
            meta.update(id=mid, version=ver,
                        depends=fmj.get("depends") or {}, breaks=fmj.get("breaks") or {})
        if mid:
            meta["provides"].setdefault(mid, ver)
        for alias in fmj.get("provides") or []:
            meta["provides"].setdefault(alias, ver)
        for j in fmj.get("jars") or []:
            path = j.get("file") if isinstance(j, dict) else None
            if path:
                try:
                    walk(z.read(path), False)
                except KeyError:
                    pass

    walk(jar_bytes, True)
    return meta


_meta_cache = {}


def jar_meta_for(url, sha512=None, sha256=None):
    key = sha512 or sha256 or url
    if key in _meta_cache:
        return _meta_cache[key]
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (hashlib.sha1(key.encode()).hexdigest() + ".jar")
    data = path.read_bytes() if path.exists() else None
    if data is None:
        data = http_get(url)
        if data is None:
            raise RuntimeError(f"download failed: {url}")
        if sha512 and hashlib.sha512(data).hexdigest() != sha512:
            raise RuntimeError(f"sha512 mismatch for {url}")
        if sha256 and hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError(f"sha256 mismatch for {url}")
        path.write_bytes(data)
    meta = read_jar_meta(data)
    _meta_cache[key] = meta
    return meta


# ═════════════════════════════════════════════════════════════════════════════
# Pack model
# ═════════════════════════════════════════════════════════════════════════════
def toml_str(text, key, section=None):
    if section:
        m = re.search(r"^\[" + re.escape(section) + r"\]\s*\n(.*?)(?=^\[|\Z)", text, re.S | re.M)
        if not m:
            return None
        text = m.group(1)
    m = re.search(r'^' + re.escape(key) + r'\s*=\s*"([^"]*)"', text, re.M)
    return m.group(1) if m else None


class Mod:
    def __init__(self, path):
        self.path = path
        self.text = path.read_text()
        self.name = toml_str(self.text, "name") or path.stem
        self.project = toml_str(self.text, "mod-id", "update.modrinth")
        self.cur_version_id = toml_str(self.text, "version", "update.modrinth")
        self.url = toml_str(self.text, "url", "download")
        self.hash_format = toml_str(self.text, "hash-format", "download")
        self.hash = toml_str(self.text, "hash", "download")
        self.candidates = []    # Modrinth versions, newest first
        self.idx = None         # index into candidates (chosen version)
        self.anchor = False
        self.fixed_meta = None  # for non-Modrinth mods
        self.unresolved = []

    @property
    def modrinth(self):
        return self.project is not None

    @property
    def chosen(self):
        return self.candidates[self.idx] if self.idx is not None else None

    def meta(self):
        if not self.modrinth:
            return self.fixed_meta
        f = primary_file(self.chosen)
        return jar_meta_for(f["url"], sha512=f["hashes"].get("sha512"))

    def label(self):
        if not self.modrinth:
            return self.fixed_meta["version"] if self.fixed_meta else "?"
        return self.chosen["version_number"]


def primary_file(v):
    files = v.get("files") or []
    return next((f for f in files if f.get("primary")), files[0] if files else None)


def filter_channel(versions, max_rank):
    allowed = [v for v in versions if CHANNEL_RANK.get(v["version_type"], 3) <= max_rank]
    if allowed:
        return allowed
    # Nothing in the allowed channel: fall back to the most stable that exists.
    best = min((CHANNEL_RANK.get(v["version_type"], 3) for v in versions), default=None)
    return [v for v in versions if CHANNEL_RANK.get(v["version_type"], 3) == best]


# ═════════════════════════════════════════════════════════════════════════════
# Resolver
# ═════════════════════════════════════════════════════════════════════════════
def apply_anchors(mods_by_project, all_versions):
    for project, rule in RULES.items():
        mod = mods_by_project.get(project)
        if not mod or not mod.candidates:
            continue
        choose = rule["choose"]
        chosen = None
        if choose == "newest":
            chosen = 0
        elif isinstance(choose, tuple) and choose[0] == "pinned-by":
            pinner = mods_by_project.get(choose[1])
            if pinner and pinner.chosen:
                pin = next((d.get("version_id") for d in pinner.chosen.get("dependencies", [])
                            if d.get("project_id") == project and d.get("version_id")), None)
                if pin:
                    # Search all versions, not just the allowed channel: the pin wins.
                    v = next((v for v in all_versions[project] if v["id"] == pin), None)
                    if v is None:
                        v = api_json(f"/version/{pin}")
                    if v:
                        if v not in mod.candidates:
                            mod.candidates.append(v)
                            mod.candidates.sort(key=lambda x: x["date_published"], reverse=True)
                        chosen = mod.candidates.index(v)
                        info(f"{mod.name} pinned by {pinner.name} {pinner.label()} → {v['version_number']}")
        if chosen is None and rule.get("fallback") == "oldest-release":
            rels = [i for i, v in enumerate(mod.candidates) if v["version_type"] == "release"]
            if not rels:
                rels = [i for i, v in enumerate(all_versions[project]) if v["version_type"] == "release"]
                if rels:
                    v = all_versions[project][rels[-1]]
                    mod.candidates.append(v)
                    mod.candidates.sort(key=lambda x: x["date_published"], reverse=True)
                    rels = [mod.candidates.index(v)]
            if rels:
                chosen = rels[-1]
                info(f"{mod.name} → oldest release {mod.candidates[chosen]['version_number']} (no pin found)")
        if chosen is not None:
            mod.idx = chosen
            mod.anchor = True


def check(mods, env):
    """Return a list of violations: (declarer, kind, dep_id, pred, target_mod_or_None, found_ver)."""
    provided = dict(env)          # id -> (version, owning Mod or None)
    metas = {}
    for m in mods:
        meta = m.meta()
        if not meta:
            continue
        metas[m] = meta
        for pid, pver in meta["provides"].items():
            provided.setdefault(pid, (pver, m))

    out = []
    for m, meta in metas.items():
        for dep, pred in meta["depends"].items():
            if dep in IGNORED_IDS:
                continue
            if dep not in provided:
                out.append((m, "missing", dep, pred, None, None))
                continue
            ver, owner = provided[dep]
            if owner is m:
                continue
            if not matches(pred, ver):
                out.append((m, "depends", dep, pred, owner, ver))
        for dep, pred in meta["breaks"].items():
            if dep in provided:
                ver, owner = provided[dep]
                if owner is not m and matches(pred, ver):
                    out.append((m, "breaks", dep, pred, owner, ver))
    return out


def ok_after(mod, idx, test):
    """Would `test(meta)` pass if `mod` used candidate idx?"""
    saved = mod.idx
    mod.idx = idx
    try:
        return test(mod.meta())
    except Exception as e:
        warn(f"{mod.name} {mod.candidates[idx]['version_number']}: {e}")
        return False
    finally:
        mod.idx = saved


def roll_back_declarer(m, kind, dep, target_ver):
    """Newest older version of m whose rule on `dep` no longer fails."""
    for i in range(m.idx + 1, len(m.candidates)):
        def test(meta):
            if kind == "depends":
                p = meta["depends"].get(dep)
                return p is None or matches(p, target_ver)
            p = meta["breaks"].get(dep)
            return p is None or not matches(p, target_ver)
        if ok_after(m, i, test):
            return i
    return None


def roll_back_target(t, dep, kind, pred):
    """Newest older version of t that satisfies (depends) / escapes (breaks) pred."""
    for i in range(t.idx + 1, len(t.candidates)):
        def test(meta):
            v = meta["provides"].get(dep)
            if v is None:
                return kind == "breaks"
            return matches(pred, v) if kind == "depends" else not matches(pred, v)
        if ok_after(t, i, test):
            return i
    return None


def resolve(mods, env):
    modrinth = [m for m in mods if m.modrinth and m.candidates]
    for step in range(1000):
        violations = check(mods, env)
        fixable = [v for v in violations if v[1] != "missing"]
        if not fixable:
            return violations
        moved = False
        for (m, kind, dep, pred, owner, ver) in fixable:
            if m.modrinth and not m.anchor and m in modrinth:
                i = roll_back_declarer(m, kind, dep, ver)
                if i is not None:
                    info(f"{m.name}: {kind} {dep} {pred_str(pred)} (have {ver}) "
                         f"→ rolling back {m.label()} → {m.candidates[i]['version_number']}")
                    m.idx = i
                    moved = True
                    break
            if owner and owner.modrinth and not owner.anchor and owner in modrinth:
                i = roll_back_target(owner, dep, kind, pred)
                if i is not None:
                    info(f"{m.name} {kind} {dep} {pred_str(pred)} "
                         f"→ rolling back {owner.name} {owner.label()} → {owner.candidates[i]['version_number']}")
                    owner.idx = i
                    moved = True
                    break
        if not moved:
            return violations
    return check(mods, env)


# ═════════════════════════════════════════════════════════════════════════════
# Writing
# ═════════════════════════════════════════════════════════════════════════════
def write_mod(mod):
    v = mod.chosen
    f = primary_file(v)
    sha512 = f["hashes"].get("sha512")
    fmt, h = ("sha512", sha512) if sha512 else ("sha1", f["hashes"]["sha1"])
    t = mod.text

    def sub(key, val, section=None):
        nonlocal t
        if section:
            pat = re.compile(r"(^\[" + re.escape(section) + r"\]\s*\n(?:(?!^\[).*\n?)*?)^" +
                             re.escape(key) + r'\s*=\s*"[^"]*"', re.M)
            t = pat.sub(lambda m: m.group(1) + f'{key} = "{val}"', t, count=1)
        else:
            t = re.sub(r'^' + re.escape(key) + r'\s*=\s*"[^"]*"', lambda m: f'{key} = "{val}"',
                       t, count=1, flags=re.M)

    sub("filename", f["filename"])
    sub("url", f["url"], "download")
    sub("hash-format", fmt, "download")
    sub("hash", h, "download")
    sub("version", v["id"], "update.modrinth")
    mod.path.write_text(t)


def find_packwiz():
    p = shutil.which("packwiz")
    if p:
        return p
    for c in (Path.home() / "go/bin/packwiz", Path.home() / ".local/bin/packwiz"):
        if c.exists():
            return str(c)
    return None


# ═════════════════════════════════════════════════════════════════════════════
# Main
# ═════════════════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser(description="Update and reconcile mods in a packwiz pack.")
    ap.add_argument("pack")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-beta", action="store_true")
    ap.add_argument("--allow-alpha", action="store_true")
    ap.add_argument("--keep-loader", action="store_true")
    ap.add_argument("--disable-unresolved", action="store_true")
    args = ap.parse_args()

    pack = Path(args.pack)
    pack_toml = pack / "pack.toml"
    if not pack_toml.exists():
        sys.exit(f"ERROR: {pack_toml} not found")
    ptext = pack_toml.read_text()
    mc = toml_str(ptext, "minecraft", "versions")
    loader_name = next((l for l in ("fabric", "quilt", "neoforge", "forge")
                        if toml_str(ptext, l, "versions")), "fabric")
    loader_ver = toml_str(ptext, loader_name, "versions")
    max_rank = 2 if args.allow_alpha else 1 if args.allow_beta else 0

    section(f"PACK {pack.name}")
    info(f"Minecraft {mc}, {loader_name} loader {loader_ver}"
         f"{'  (dry run)' if args.dry_run else ''}")

    # Fabric loader
    if loader_name == "fabric" and not args.keep_loader:
        try:
            lv = json.loads(http_get(f"https://meta.fabricmc.net/v2/versions/loader/{mc}") or b"[]")
            stable = [x["loader"]["version"] for x in lv if x["loader"].get("stable")]
            newest = stable[0] if stable else (lv[0]["loader"]["version"] if lv else None)
            if newest and newest != loader_ver:
                info(f"Fabric loader {loader_ver} → {newest}")
                loader_ver_new = newest
            else:
                loader_ver_new = loader_ver
        except Exception as e:
            warn(f"Could not check Fabric loader: {e}")
            loader_ver_new = loader_ver
    else:
        loader_ver_new = loader_ver

    env = {"minecraft": (mc, None), "fabricloader": (loader_ver_new, None)}

    # Load mods
    section("FETCHING VERSIONS")
    mods = [Mod(p) for p in sorted((pack / "mods").glob("*.pw.toml"))]
    by_project = {m.project: m for m in mods if m.modrinth}
    all_versions = {}
    for m in mods:
        if not m.modrinth:
            try:
                m.fixed_meta = jar_meta_for(m.url, sha256=m.hash if m.hash_format == "sha256" else None,
                                            sha512=m.hash if m.hash_format == "sha512" else None)
                warn(f"{m.name}: not on Modrinth — kept at {m.fixed_meta['version']} (still checked)")
            except Exception as e:
                warn(f"{m.name}: not on Modrinth and jar unreadable ({e}) — skipped")
            continue
        vs = api_json(f"/project/{m.project}/version", game_versions=[mc], loaders=[loader_name]) or []
        vs.sort(key=lambda v: v["date_published"], reverse=True)
        all_versions[m.project] = vs
        m.candidates = filter_channel(vs, max_rank)
        # Never "update" to something older than what the pack already has
        # (e.g. it's on a beta and --allow-beta wasn't given): keep the
        # current version as the top candidate. Conflicts can still roll it back.
        cur = next((v for v in vs if v["id"] == m.cur_version_id), None)
        if cur and cur not in m.candidates and (
                not m.candidates or cur["date_published"] > m.candidates[0]["date_published"]):
            m.candidates = [cur] + m.candidates
        if not m.candidates:
            fail(f"{m.name}: no versions for {mc} / {loader_name}")
            continue
        m.idx = 0
        print(f"  {DIM}{m.name}: {len(m.candidates)} candidate(s), newest {m.candidates[0]['version_number']}{NC}")

    # Anchors: Iris newest, Sodium pinned by Iris
    section("ANCHORS")
    apply_anchors(by_project, all_versions)
    for p in RULES:
        if p in by_project and by_project[p].anchor:
            ok(f"{by_project[p].name} locked at {by_project[p].label()}")

    # Resolve
    section("RESOLVING COMPATIBILITY")
    problems = resolve(mods, env)
    if not [p for p in problems if p[1] != "missing"]:
        ok("No dependency conflicts")

    # Report
    section("PLAN")
    changed = []
    for m in mods:
        if not m.modrinth or m.idx is None:
            continue
        v = m.chosen
        tag = "" if v["version_type"] == "release" else f" {YELLOW}[{v['version_type']}]{NC}"
        anchor = f" {BLUE}(locked){NC}" if m.anchor else ""
        newest = m.candidates[0]["version_number"]
        held = f" {DIM}(newest: {newest}){NC}" if m.idx != 0 else ""
        if v["id"] != m.cur_version_id:
            changed.append(m)
            print(f"  {GREEN}↑{NC} {m.name}: {v['version_number']}{tag}{anchor}{held}")
        else:
            print(f"  {DIM}={NC} {m.name}: {v['version_number']}{tag}{anchor}{held}")

    unresolved = [p for p in problems if p[1] != "missing"]
    missing = [p for p in problems if p[1] == "missing"]
    if missing:
        print()
        for (m, _, dep, pred, _, _) in missing:
            warn(f"{m.name} requires '{dep}' {pred_str(pred)}, which nothing in the pack provides")
    if unresolved:
        print()
        for (m, kind, dep, pred, owner, ver) in unresolved:
            other = owner.name if owner else dep
            fail(f"{m.name} {kind} {dep} {pred_str(pred)} — {other} is {ver} (could not resolve)")

    if args.dry_run:
        print(f"\n{BOLD}Dry run — nothing written.{NC} {len(changed)} mod(s) would change.")
        return 1 if unresolved else 0

    # Write
    section("WRITING")
    for m in changed:
        write_mod(m)
        ok(f"{m.path.name} → {m.chosen['version_number']}")
    if loader_ver_new != loader_ver:
        ptext = re.sub(r'^(' + loader_name + r'\s*=\s*")[^"]*"', lambda x: x.group(1) + loader_ver_new + '"',
                       ptext, count=1, flags=re.M)
        pack_toml.write_text(ptext)
        ok(f"pack.toml {loader_name} → {loader_ver_new}")

    if unresolved and args.disable_unresolved:
        dis = pack / "mods-disabled"
        dis.mkdir(exist_ok=True)
        for m in {p[0] for p in unresolved if p[0].modrinth and not p[0].anchor}:
            shutil.move(str(m.path), dis / m.path.name)
            warn(f"Disabled {m.name} → mods-disabled/")

    packwiz = find_packwiz()
    if packwiz:
        r = subprocess.run([packwiz, "refresh"], cwd=pack)
        (ok if r.returncode == 0 else fail)("packwiz refresh" + ("" if r.returncode == 0 else " failed"))
    else:
        warn(f"packwiz not found — run 'packwiz refresh' in {pack}/")

    print(f"\n{BOLD}Done.{NC} {len(changed)} mod(s) updated"
          + (f", {RED}{len(unresolved)} unresolved conflict(s){NC}" if unresolved else "") + ".")
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())
