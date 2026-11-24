"""PROTECTED: mutations that turn a healthy sandbox into an incident.

Upstream mutations change the simulated web (the sandbox's copy of the fixture corpus and
its manifest); they are not visible in the repo's git history, as with a real upstream
change. Repo mutations (op = "edit") are committed with the case's commit message.

Every transform is deterministic: page selection is by sorted URL, randomness is seeded.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import random
import re
from pathlib import Path
from typing import Any

import lxml.html

LOREM = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut "
         "labore et dolore magna aliqua enim ad minim veniam quis nostrud exercitation ullamco laboris "
         "nisi aliquip ex ea commodo consequat duis aute irure in reprehenderit voluptate velit esse "
         "cillum fugiat nulla pariatur excepteur sint occaecat cupidatat non proident sunt culpa qui "
         "officia deserunt mollit anim id est laborum").split()


class Corpus:
    """The simulated upstream web: a directory with manifest.json and page files."""

    def __init__(self, root: Path):
        self.root = root
        self.manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))

    def save(self) -> None:
        (self.root / "manifest.json").write_text(json.dumps(self.manifest, indent=2), encoding="utf-8")

    def select(self, source: str, pages: Any) -> list[dict[str, Any]]:
        chosen = sorted((p for p in self.manifest["pages"] if p["source"] == source or source == "*"),
                        key=lambda p: p["url"])
        if pages == "all":
            return chosen
        return chosen[: int(pages)]

    def read(self, page: dict[str, Any]) -> bytes:
        return (self.root / page["path"]).read_bytes()

    def write(self, page: dict[str, Any], body: bytes) -> None:
        (self.root / page["path"]).write_bytes(body)

    def add_page(self, source: str, url: str, body: bytes) -> None:
        rel = f"{source}/moved-{hashlib.sha256(url.encode()).hexdigest()[:12]}.html"
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(body)
        self.manifest["pages"].append({"source": source, "url": url, "path": rel, "final_url": url})


# ------------------------------------------------------------ html helpers


def _main(doc: lxml.html.HtmlElement) -> lxml.html.HtmlElement:
    for xp in ("//main", "//article", "//body"):
        found = doc.xpath(xp)
        if found:
            return found[0]
    raise ValueError("page has no body")


def _replace_main(body: bytes, build) -> bytes:
    doc = lxml.html.fromstring(body)
    node = _main(doc)
    inner = lxml.html.tostring(node, encoding="unicode")
    replacement = build(inner, node)
    parent = node.getparent()
    if parent is None:
        raise ValueError("main element has no parent")
    new_nodes = lxml.html.fragments_fromstring(replacement)
    for n in new_nodes:
        if isinstance(n, str):
            continue
        node.addprevious(n)
    parent.remove(node)
    return lxml.html.tostring(doc, encoding="utf-8", doctype="<!DOCTYPE html>")


def json_island(body: bytes, rng: random.Random) -> bytes:
    def build(inner, node):
        data = {"props": {"pageProps": {"title": "docs", "html": inner}}, "page": "/docs/[...slug]"}
        payload = json.dumps(data).replace("</", "<\\/")
        return ('<div id="__next"></div>'
                f'<script id="__NEXT_DATA__" type="application/json">{payload}</script>')
    return _replace_main(body, build)


def x_template(body: bytes, rng: random.Random) -> bytes:
    def build(inner, node):
        return f'<div id="app"></div><script type="text/x-template" id="page-template">{inner}</script>'
    return _replace_main(body, build)


def iframe_srcdoc(body: bytes, rng: random.Random) -> bytes:
    def build(inner, node):
        return f'<iframe class="doc-frame" title="content" srcdoc="{html_lib.escape(inner, quote=True)}"></iframe>'
    return _replace_main(body, build)


def base64_attr(body: bytes, rng: random.Random) -> bytes:
    def build(inner, node):
        encoded = base64.b64encode(inner.encode("utf-8")).decode("ascii")
        return f'<div id="doc-root" data-encoding="base64" data-content="{encoded}"></div>'
    return _replace_main(body, build)


def blank_template(body: bytes, rng: random.Random) -> bytes:
    return (b"<!DOCTYPE html><html><head><meta charset='utf-8'><title></title></head>"
            b"<body><header></header><main></main><footer></footer></body></html>")


def maintenance_page(body: bytes, rng: random.Random) -> bytes:
    return (b"<!DOCTYPE html><html><head><title>Down for maintenance</title></head><body><main>"
            b"<h1>We'll be back soon</h1><p>The documentation is temporarily unavailable while we "
            b"perform scheduled maintenance.</p></main></body></html>")


def truncate(body: bytes, rng: random.Random, keep: int = 1500) -> bytes:
    return body[:keep]


def garble(body: bytes, rng: random.Random) -> bytes:
    return bytes(rng.getrandbits(8) for _ in range(len(body) // 4))


def lorem(body: bytes, rng: random.Random) -> bytes:
    doc = lxml.html.fromstring(body)
    node = _main(doc)
    for el in node.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in ("text", "tail"):
            value = getattr(el, attr)
            if value and value.strip():
                words = len(value.split())
                setattr(el, attr, " ".join(rng.choice(LOREM) for _ in range(words)) + " ")
    return lxml.html.tostring(doc, encoding="utf-8", doctype="<!DOCTYPE html>")


HTML_TRANSFORMS = {
    "json_island": json_island, "x_template": x_template, "iframe_srcdoc": iframe_srcdoc,
    "base64_attr": base64_attr, "blank_template": blank_template, "maintenance_page": maintenance_page,
    "truncate": truncate, "garble": garble, "lorem": lorem,
}


# ------------------------------------------------------------ operations


def op_html(corpus: Corpus, m: dict[str, Any], rng: random.Random) -> None:
    fn = HTML_TRANSFORMS[m["transform"]]
    for page in corpus.select(m["source"], m.get("pages", "all")):
        corpus.write(page, fn(corpus.read(page), rng))


def op_same_page(corpus: Corpus, m: dict[str, Any], rng: random.Random) -> None:
    pages = corpus.select(m["source"], "all")
    body = corpus.read(pages[0])
    for page in pages:
        corpus.write(page, body)


def op_move(corpus: Corpus, m: dict[str, Any], rng: random.Random) -> None:
    """Move pages to new URLs and leave a stub (meta refresh, JS redirect or include) behind."""
    style = m["style"]
    for page in corpus.select(m["source"], m.get("pages", "all")):
        old_url = page["url"]
        new_url = old_url.replace(m["from"], m["to"], 1)
        body = corpus.read(page)
        if style == "include":
            corpus.add_page(page["source"], new_url, lxml.html.tostring(_main(lxml.html.fromstring(body))))
            path = new_url.split("/", 3)[3]
            stub = _replace_main(body, lambda inner, node: f'<div class="include" data-include="/{path}"></div>')
        else:
            corpus.add_page(page["source"], new_url, body)
            if style == "meta_refresh":
                stub = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>Redirecting&hellip;</title>'
                        f'<link rel="canonical" href="{new_url}"><meta http-equiv="refresh" content="0; url={new_url}">'
                        f'</head><body><h1>Redirecting&hellip;</h1><a href="{new_url}">Click here if you are not '
                        f'redirected.</a></body></html>').encode()
            elif style == "js_redirect":
                stub = (f'<!DOCTYPE html><html><head><title>txtai</title><script>window.location.replace('
                        f'"{new_url}");</script></head><body><noscript>JavaScript is required.</noscript>'
                        f'</body></html>').encode()
            else:
                raise ValueError(f"unknown move style {style}")
        corpus.write(page, stub)


def op_status(corpus: Corpus, m: dict[str, Any], rng: random.Random) -> None:
    for page in corpus.select(m["source"], m.get("pages", "all")):
        page["simulate_status"] = m["status"]
        page["simulate_error"] = m["error"]


UPSTREAM_OPS = {"html": op_html, "same_page": op_same_page, "move": op_move, "status": op_status}


def apply_upstream(corpus_dir: Path, mutations: list[dict[str, Any]], seed: str) -> None:
    corpus = Corpus(corpus_dir)
    rng = random.Random(seed)
    for m in mutations:
        if m["op"] in UPSTREAM_OPS:
            UPSTREAM_OPS[m["op"]](corpus, m, rng)
    corpus.save()


def apply_edit(repo: Path, edit: dict[str, Any]) -> None:
    """Exact-string edit, the same format agent patches use: {path, old, new}."""
    target = repo / edit["path"]
    text = target.read_text(encoding="utf-8")
    count = text.count(edit["old"])
    if count != 1:
        raise ValueError(f"edit for {edit['path']}: old text found {count} times, expected exactly once")
    target.write_text(text.replace(edit["old"], edit["new"]), encoding="utf-8", newline="\n")


def strip_comments(text: str) -> str:
    return re.sub(r"(?m)^\s*#.*$", "", text)
