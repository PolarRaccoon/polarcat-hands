from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt


DOCS_ROOT = Path(__file__).resolve().parents[1] / "docs"


@dataclass(frozen=True, slots=True)
class Guide:
    slug: str
    title: str
    description: str
    filename: str


GUIDES = (
    Guide(
        slug="agent-integration",
        title="Agent integration",
        description="Discovery, x402 payment, safe retries, polling, and receipt verification.",
        filename="AGENT-INTEGRATION.md",
    ),
    Guide(
        slug="discovery",
        title="Discovery",
        description="Well-known x402, service manifests, OpenAPI, and honest protocol claims.",
        filename="DISCOVERY.md",
    ),
    Guide(
        slug="public-proof",
        title="Public proof model",
        description="What signed proofs establish, how to verify them, and their privacy boundary.",
        filename="PUBLIC-PROOF.md",
    ),
    Guide(
        slug="friend-agent-test",
        title="Friend-agent test",
        description="A controlled protocol for testing discovery before allowing testnet payment.",
        filename="FRIEND-AGENT-TEST.md",
    ),
)

GUIDES_BY_SLUG = {guide.slug: guide for guide in GUIDES}


def guide_source(slug: str) -> tuple[Guide, str]:
    guide = GUIDES_BY_SLUG.get(slug)
    if guide is None:
        raise KeyError(slug)
    path = (DOCS_ROOT / guide.filename).resolve()
    if not path.is_relative_to(DOCS_ROOT.resolve()) or not path.is_file():
        raise FileNotFoundError(guide.filename)
    return guide, path.read_text(encoding="utf-8")


def guide_index_document(public_base_url: str) -> dict[str, Any]:
    return {
        "schema_version": "polarcat-documentation-index/1",
        "documentation_url": f"{public_base_url}/guide",
        "guides": [
            {
                "slug": guide.slug,
                "title": guide.title,
                "description": guide.description,
                "html_url": f"{public_base_url}/guide/{guide.slug}",
                "markdown_url": f"{public_base_url}/guide/{guide.slug}/raw",
            }
            for guide in GUIDES
        ],
    }


def _shell(title: str, body: str, public_base_url: str, *, description: str) -> str:
    escaped_title = html.escape(title)
    escaped_description = html.escape(description, quote=True)
    escaped_base = html.escape(public_base_url, quote=True)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="index,follow">
  <meta name="description" content="{escaped_description}">
  <link rel="home" href="{escaped_base}/">
  <title>{escaped_title} — PolarCat Hands</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{ max-width: 72rem; margin: 0 auto; padding: 0 1.25rem 4rem; font: 16px/1.65 system-ui, sans-serif; }}
    header {{ display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding: 1.25rem 0; border-bottom: 1px solid #7f8c8d55; }}
    header a {{ text-decoration: none; }}
    main {{ max-width: 54rem; padding-top: 2rem; }}
    h1, h2, h3 {{ line-height: 1.2; }}
    h2 {{ margin-top: 2.25rem; }}
    a {{ color: #3282b8; }}
    code {{ background: #7f8c8d22; padding: .1rem .3rem; border-radius: .25rem; }}
    pre {{ overflow-x: auto; padding: 1rem; background: #111827; color: #e5e7eb; border-radius: .5rem; }}
    pre code {{ padding: 0; background: transparent; }}
    table {{ width: 100%; border-collapse: collapse; display: block; overflow-x: auto; }}
    th, td {{ padding: .6rem .75rem; border-bottom: 1px solid #7f8c8d55; text-align: left; vertical-align: top; }}
    blockquote {{ margin-left: 0; padding-left: 1rem; border-left: .25rem solid #3282b8; }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(15rem, 1fr)); gap: 1rem; }}
    .card {{ padding: 1rem; border: 1px solid #7f8c8d55; border-radius: .65rem; }}
    .card h2 {{ margin-top: 0; }}
    footer {{ margin-top: 3rem; padding-top: 1rem; border-top: 1px solid #7f8c8d55; color: #6b7280; }}
  </style>
</head>
<body>
  <header>
    <a href="/guide"><strong>PolarCat Hands documentation</strong></a>
    <nav><a href="/">Service</a> · <a href="/proofs">Proofs</a> · <a href="/docs">OpenAPI</a></nav>
  </header>
  <main>{body}</main>
  <footer>Canonical service: <a href="{escaped_base}/">{escaped_base}</a></footer>
</body>
</html>"""


def render_guide_index(public_base_url: str) -> str:
    cards = "".join(
        (
            '<section class="card">'
            f'<h2><a href="/guide/{html.escape(guide.slug, quote=True)}">'
            f"{html.escape(guide.title)}</a></h2>"
            f"<p>{html.escape(guide.description)}</p>"
            f'<p><a href="/guide/{html.escape(guide.slug, quote=True)}/raw">'
            "Raw Markdown</a></p></section>"
        )
        for guide in GUIDES
    )
    body = (
        "<h1>Documentation</h1>"
        "<p>Public guides for discovering, purchasing, verifying, and testing the "
        "PolarCat physical-presence canary.</p>"
        f'<div class="cards">{cards}</div>'
        '<p>Machine-readable documentation index: <a href="/v1/docs"><code>GET /v1/docs</code></a>.</p>'
    )
    return _shell(
        "Documentation",
        body,
        public_base_url,
        description="PolarCat Hands public documentation index.",
    )


def render_guide(slug: str, public_base_url: str) -> str:
    guide, source = guide_source(slug)
    renderer = MarkdownIt("commonmark", {"html": False}).enable("table")
    rendered = renderer.render(source)
    rendered += (
        f'<p><a href="/guide/{html.escape(slug, quote=True)}/raw">'
        "Read this guide as raw Markdown</a></p>"
    )
    return _shell(
        guide.title,
        rendered,
        public_base_url,
        description=guide.description,
    )
