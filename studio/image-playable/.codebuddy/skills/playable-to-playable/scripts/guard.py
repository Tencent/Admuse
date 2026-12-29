#!/usr/bin/env python3
"""Static regression guard for a derived single-file playable (V4 4.2.0).

The original playable is the baseline. Only what the derivation ADDED is
judged; anything inherited from the original is reported but never judged,
because inlined engine/vendor code would otherwise produce mass false alarms.

    guard --plan PLAN.json --out OUT.html [--save FILE]
          [--accept ID,ID --user-statement TEXT]

failed (hard, cannot be accepted):
  - new external resource reference (src/srcset/poster/link href/url()/@import)
  - new local file reference (a single-file playable must not load siblings)
  - new pictographic emoji (U+1F000..U+1FAFF)
  - artifact larger than 5 MiB
needs_human (text matching cannot prove intent):
  - more occurrences of network / storage / eval-like APIs than the original
  - new external <a>/<area> href
  - new U+2600..U+27BF symbols that some platforms render as emoji
warning only:
  - artifact larger than 2 MiB (Meta single-HTML limit; the delivery channel decides)

needs_human items can be cleared only with the user's own words
(--user-statement), recorded verbatim; the agent cannot self-accept.
The tool CANNOT verify that the statement really came from the user
(statement_source_verified=false, accepted_by="caller_attested"); this is a
behavioural rule for the main agent, not a machine-verifiable proof.
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import (binding, checked_plan, emit, fail, need, parse_args, read_text,
                  save_result)

USAGE = ("guard --plan PLAN.json --out OUT.html [--save FILE] "
         "[--accept ID,ID --user-statement TEXT]")

HARD_LIMIT_BYTES = 5 * 1024 * 1024
META_HTML_LIMIT_BYTES = 2 * 1024 * 1024
MAX_VALUE_LEN = 2048

# Any base64 data URI payload (fonts/scripts included) is collapsed before
# scanning: payload bytes can never be a reference and are expensive to scan.
# Boundary (documented in QA.md): payloads are NOT decoded, so an HTML/SVG
# data: URI that itself loads an external URL is not detected here.
DATA_PAYLOAD_RE = re.compile(r"(data:[A-Za-z0-9.+/-]*(?:;[A-Za-z0-9=.+_-]+)*;base64,)[A-Za-z0-9+/=]+", re.I)

# Both quoted and UNQUOTED HTML attribute values must be covered; a bare
# <script src=https://cdn/x.js> is valid HTML and used to bypass this gate.
_U = r"""(?:(["'])(.*?)\1|([^\s>"'<`]+))"""
RESOURCE_PATTERNS = (
    ("attr", re.compile(r"(?<![\w-])(?:src|poster|data-src|action)\s*=\s*" + _U, re.I | re.S)),
    ("object_data_property", re.compile(r"\.\s*data\s*=\s*" + _U, re.I | re.S)),
    ("srcset", re.compile(r"(?<![\w-])srcset\s*=\s*" + _U, re.I | re.S)),
    ("link_href", re.compile(r"<link\b[^>]*?\bhref\s*=\s*" + _U, re.I | re.S)),
    # CSS url() only. openStoreUrl(...) contains those letters and is a call,
    # not a resource load; a real url(...) is still flagged.
    ("css_url", re.compile(r"""(?<![\w$.-])url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"'\s]+))\s*\)""", re.I)),
    ("css_import", re.compile(r"""@import\s+(["'])(.*?)\1""", re.I)),
)
ANCHOR_RE = re.compile(r"<(?:a|area)\b[^>]*?\bhref\s*=\s*" + _U, re.I | re.S)

API_PATTERNS = {
    "fetch": re.compile(r"(?<![\w.$])fetch\s*\(|\.fetch\s*\("),
    "XMLHttpRequest": re.compile(r"\bXMLHttpRequest\b"),
    "WebSocket": re.compile(r"\bWebSocket\s*\("),
    "EventSource": re.compile(r"\bEventSource\s*\("),
    "sendBeacon": re.compile(r"\bsendBeacon\b"),
    "localStorage": re.compile(r"\blocalStorage\b"),
    "sessionStorage": re.compile(r"\bsessionStorage\b"),
    "indexedDB": re.compile(r"\bindexedDB\b"),
    "document.cookie": re.compile(r"\bdocument\.cookie\b"),
    "eval": re.compile(r"(?<![\w.$])eval\s*\("),
    "Function_constructor": re.compile(r"\bnew\s+Function\s*\("),
    "dynamic_import": re.compile(r"(?<![\w.$])import\s*\(\s*[\"'`]"),
}

EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF]")
SYMBOL_RE = re.compile("[\u2600-\u27BF]")
IGNORED_PREFIXES = ("data:", "blob:", "javascript:", "about:", "#", "mailto:", "tel:")


def strip_payloads(text):
    return DATA_PAYLOAD_RE.sub(r"\1", text)


def _dynamic(value):
    return any(t in value for t in ("${", "'", '"', "+", "{", "}", "<", ">", "\n", "\\"))


def _classify(value):
    v = value.strip()
    if not v or len(v) > MAX_VALUE_LEN or _dynamic(v):
        return None
    low = v.lower()
    if low.startswith(IGNORED_PREFIXES) or low.startswith("%23"):
        return None
    if low.startswith(("http://", "https://", "//", "ws://", "wss://")):
        return "external"
    if re.match(r"^[a-z][a-z0-9+.-]*:", low):
        return None  # other schemes (e.g. intent:, market:) are not resource loads
    return "local"


def _match_value(m):
    """Quoted patterns hold the value in an inner group, unquoted ones in the
    trailing group; css_url/css_import have no trailing group at all."""
    return next((g for g in reversed(m.groups()) if g is not None), "")


def resource_refs(text):
    refs = Counter()
    class ObjectData(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag != "object":
                return
            for name, value in attrs:
                if name == "data" and value and (kind := _classify(value)):
                    refs[(kind, value.strip())] += 1
    object_data = ObjectData(convert_charrefs=True)
    if re.search(r"<object\b", text, re.I):
        object_data.feed(text)
        object_data.close()
    for kind, pat in RESOURCE_PATTERNS:
        for m in pat.finditer(text):
            if kind == "css_url" and text[m.start():m.start() + 3] == "URL" and re.search(
                    r"\bnew\s+$", text[max(0, m.start() - 24):m.start()]) and m.group(3):
                continue  # JavaScript new URL(variable), not a CSS resource.
            raw = _match_value(m)
            values = ([p.strip().split()[0] for p in raw.split(",") if p.strip()]
                      if kind == "srcset" else [raw])
            for v in values:
                cls = _classify(v)
                if cls:
                    refs[(cls, v.strip())] += 1
    return refs


def anchor_refs(text):
    refs = Counter()
    for m in ANCHOR_RE.finditer(text):
        v = _match_value(m).strip()
        if _classify(v) == "external":
            refs[v] += 1
    return refs


def api_counts(text):
    return {name: len(pat.findall(text)) for name, pat in API_PATTERNS.items()}


def _added(src_counter, out_counter):
    return {k: (src_counter.get(k, 0), n) for k, n in out_counter.items()
            if n > src_counter.get(k, 0)}


def store_link_violations(text, cta_urls):
    class StoreLinks(HTMLParser):
        base_target = None

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.links = []
            self.template_depth = 0

        def handle_starttag(self, tag, attrs):
            if tag == "template":
                self.template_depth += 1
            if self.template_depth or tag not in ("base", "a", "area"):
                return
            # HTML retains the first spelling of a duplicate attribute.
            attrs = dict(reversed(attrs))
            if tag == "base" and "target" in attrs and self.base_target is None:
                target = attrs["target"] or ""
                self.base_target = "_blank" if any(c in target for c in "\t\n\r<") else target
            elif tag in ("a", "area") and attrs.get("href"):
                self.links.append((attrs["href"].strip(), attrs.get("target") or ""))

        def handle_endtag(self, tag):
            if tag == "template" and self.template_depth:
                self.template_depth -= 1

    parser = StoreLinks()
    parser.feed(text)
    parser.close()
    found = set()
    for url, target in parser.links:
        target = target or parser.base_target or "_self"
        if target.lower() == "_self":
            continue
        try:
            parts = urlsplit(url)
            store = parts.scheme in ("market", "itms-apps", "itms-appss", "intent") or (
                parts.scheme in ("http", "https", "") and parts.hostname in (
                    "apps.apple.com", "itunes.apple.com", "play.google.com", "market.android.com"))
        except ValueError:
            store = False
        if store or url in cta_urls:
            found.add((url, target))
    return [{"id": "cta:non_current_page:%d" % i, "reason": "store_link_not_same_page",
             "value": url, "browsing_target": target}
            for i, (url, target) in enumerate(sorted(found), 1)]


def scan(source_text, out_text, cta_urls=()):
    s, o = strip_payloads(source_text), strip_payloads(out_text)
    failed, needs_human, inherited = [], [], []
    failed.extend(store_link_violations(o, set(cta_urls)))
    for (cls, value), (before, after) in sorted(_added(resource_refs(s), resource_refs(o)).items()):
        failed.append({"id": "%s_resource:%s" % (cls, value),
                       "reason": "new_%s_resource_reference" % cls,
                       "value": value, "source_count": before, "out_count": after})
    for value, (before, after) in sorted(_added(anchor_refs(s), anchor_refs(o)).items()):
        needs_human.append({"id": "link:%s" % value, "reason": "new_external_link",
                            "value": value, "source_count": before, "out_count": after})
    src_api, out_api = api_counts(s), api_counts(o)
    for name in API_PATTERNS:
        if out_api[name] > src_api[name]:
            needs_human.append({"id": "api:%s" % name, "reason": "api_usage_increased",
                                "api": name, "source_count": src_api[name],
                                "out_count": out_api[name]})
        elif out_api[name]:
            inherited.append({"api": name, "count": out_api[name]})
    for ch, (before, after) in sorted(_added(Counter(EMOJI_RE.findall(s)),
                                             Counter(EMOJI_RE.findall(o))).items()):
        failed.append({"id": "emoji:U+%04X" % ord(ch), "reason": "new_emoji",
                       "codepoint": "U+%04X" % ord(ch), "source_count": before, "out_count": after})
    for ch, (before, after) in sorted(_added(Counter(SYMBOL_RE.findall(s)),
                                             Counter(SYMBOL_RE.findall(o))).items()):
        needs_human.append({"id": "symbol:U+%04X" % ord(ch), "reason": "new_symbol_may_render_as_emoji",
                            "codepoint": "U+%04X" % ord(ch), "source_count": before, "out_count": after})
    return failed, needs_human, inherited


def embedded_base64_bytes(text):
    return sum(len(m.group(0)) - len(m.group(1)) for m in DATA_PAYLOAD_RE.finditer(text))


def cmd_guard(opts, pos):
    plan_path, out = need(opts, "plan"), need(opts, "out")
    if not plan_path or not out:
        return fail("missing_args", usage=USAGE)
    if not os.path.isfile(out):
        return fail("artifact_not_found", path=os.path.abspath(out))
    plan_path = os.path.abspath(plan_path)
    plan = checked_plan(plan_path)
    source = plan["source_path"]
    source_text, out_text = read_text(source), read_text(out)
    res = guard_result(opts, source_text, out_text, os.path.getsize(source), os.path.getsize(out),
                       binding(plan, out), cta_urls=plan["frozen"]["cta"].get("urls") or ())
    if "error" in res:
        return emit(res, 2)
    save_result(need(opts, "save"), res, plan, plan_path, out)
    return emit(res, 0 if res["ok"] else 2)


def guard_result(opts, source_text, out_text, src_bytes, out_bytes, current, previous=None, cta_urls=()):
    failed, needs_human, inherited = scan(source_text, out_text, cta_urls)
    warnings = []
    if out_bytes > HARD_LIMIT_BYTES:
        failed.append({"id": "size:hard_limit", "reason": "artifact_over_5mib",
                       "bytes": out_bytes, "limit": HARD_LIMIT_BYTES})
    elif out_bytes > META_HTML_LIMIT_BYTES:
        warnings.append({"id": "size:meta_html_limit", "reason": "over_meta_single_html_2mib",
                         "bytes": out_bytes, "limit": META_HTML_LIMIT_BYTES,
                         "note": "delivery/channel decides; derivation does not fail on this"})

    accept_raw = need(opts, "accept")
    statement = need(opts, "user_statement")
    accepted = []
    if accept_raw:
        if not isinstance(statement, str) or len(statement.strip()) < 4:
            return {"ok": False, "error": "user_statement_required",
                    "note": "needs_human items can only be cleared with the user's own words"}
        ids = {x.strip() for x in str(accept_raw).split(",") if x.strip()}
        hard_ids = ids & {f["id"] for f in failed}
        if hard_ids:
            return {"ok": False, "error": "failed_items_cannot_be_accepted", "ids": sorted(hard_ids)}
        unknown = ids - {n["id"] for n in needs_human}
        if unknown:
            return {"ok": False, "error": "accept_id_not_found", "ids": sorted(unknown),
                    "available": [n["id"] for n in needs_human]}
        accepted = [dict(n, accepted_by="caller_attested") for n in needs_human if n["id"] in ids]
        needs_human = [n for n in needs_human if n["id"] not in ids]
    elif (isinstance(previous, dict) and previous.get("command") == "guard"
          and all(previous.get(k) == v for k, v in current.items())
          and isinstance(previous.get("user_statement"), str)
          and len(previous["user_statement"].strip()) >= 4
          and isinstance(previous.get("accepted_by_user"), list)):
        # Revalidate the finding itself, not just its ID. Never waive a hard failure.
        prior = previous["accepted_by_user"]
        accepted = [dict(n, accepted_by="caller_attested") for n in needs_human
                    if dict(n, accepted_by="caller_attested") in prior]
        if accepted:
            statement = previous["user_statement"]
            needs_human = [n for n in needs_human if dict(n, accepted_by="caller_attested") not in accepted]

    status = "failed" if failed else ("needs_human" if needs_human else "passed")
    return {"ok": status != "failed", "command": "guard", "status": status, **current,
           "requires_human_review": status == "needs_human",
           "failed": failed, "needs_human": needs_human,
           "accepted_by_user": accepted,
           "user_statement": statement if accepted else None,
           "statement_source_verified": False,
           "warnings": warnings, "inherited_api_usage": inherited,
           "size": {"out_bytes": out_bytes, "source_bytes": src_bytes,
                    "growth_bytes": out_bytes - src_bytes,
                    "growth_ratio": round(out_bytes / src_bytes, 4) if src_bytes else None,
                    "out_base64_bytes": embedded_base64_bytes(out_text),
                    "source_base64_bytes": embedded_base64_bytes(source_text),
                    "hard_limit": HARD_LIMIT_BYTES, "meta_html_limit": META_HTML_LIMIT_BYTES},
           "baseline": "plan source (original playable)",
           "note": "static text comparison against the original; it does not prove "
                   "runtime behaviour. Run browser qa for observed requests/errors/audio. "
                   "The tool only records --user-statement verbatim and CANNOT verify its "
                   "origin (statement_source_verified=false); audit against the dialogue log."}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        return emit({"ok": True, "usage": USAGE})
    opts, pos = parse_args(argv)
    try:
        return cmd_guard(opts, pos)
    except ValueError as e:
        if os.environ.get("P2P_DEBUG"):
            raise
        code = str(e).split(":", 1)[0]
        return fail(code if code.isidentifier() else "exception", detail=str(e))
    except Exception as e:  # keep the last line parseable JSON
        if os.environ.get("P2P_DEBUG"):
            raise
        return fail("exception", command="guard", type=type(e).__name__, detail=str(e))


if __name__ == "__main__":
    raise SystemExit(main())
