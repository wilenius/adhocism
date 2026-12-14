#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "requests>=2.31",
#   "python-frontmatter>=1.0",
#   "PyYAML>=6.0",
# ]
# ///
"""Upload Hugo pages tagged 'DOI' to Zenodo.

Run via uv (deps are declared inline above):
    export ZENODO_SANDBOX_TOKEN=...    # or ZENODO_TOKEN for production
    uv run scripts/zenodo_export.py --sandbox --dry-run

Live run:
    uv run scripts/zenodo_export.py --sandbox

State (concept DOI, version DOI, content hash) is written to:
    data/zenodo-sandbox.yml   (--sandbox, gitignored)
    data/zenodo.yml           (production, committed)

Pages are identified by tag 'DOI' in their frontmatter. The script:
  - creates and publishes a new Zenodo deposition for tagged pages with no
    state entry yet,
  - skips pages whose body hash matches the last published version,
  - with --update, cuts a new Zenodo version for pages whose body changed,
    or for any page named with --force (renderer fixes leave the body alone),
  - resumes any draft left `pending` by a run that died between reserving
    the DOI and publishing (the state is saved first so the build can embed
    the DOI).

The uploaded artifact is the page's rendered HTML from public/pages/<slug>/.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import frontmatter
import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tufte_transform import transform_tufte_notes  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
PAGES_DIR = REPO_ROOT / "content" / "pages"
PUBLIC_DIR = REPO_ROOT / "public"
DATA_DIR = REPO_ROOT / "data"
PANDOC_TEMPLATE_DIR = REPO_ROOT / "scripts" / "pandoc-template"

DOI_TAG = "DOI"
CREATORS = [{"name": "Wilenius, Heikki", "orcid": "0000-0003-4601-2392"}]
LICENSE = "cc-by-4.0"
UPLOAD_TYPE = "publication"
PUBLICATION_TYPE = "other"
ACCESS_RIGHT = "open"

API_PROD = "https://zenodo.org/api"
API_SANDBOX = "https://sandbox.zenodo.org/api"

# DOI prefixes used by Zenodo for minted records. Sandbox uses 10.5072,
# production uses 10.5281. Both forms are `<prefix>/zenodo.<recid>`.
DOI_PREFIX_PROD = "10.5281"
DOI_PREFIX_SANDBOX = "10.5072"


def api_base(sandbox: bool) -> str:
    return API_SANDBOX if sandbox else API_PROD


def doi_from_recid(recid: int | str, sandbox: bool) -> str:
    prefix = DOI_PREFIX_SANDBOX if sandbox else DOI_PREFIX_PROD
    return f"{prefix}/zenodo.{recid}"


def state_path(sandbox: bool) -> Path:
    return DATA_DIR / ("zenodo-sandbox.yml" if sandbox else "zenodo.yml")


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"pages": {}}
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("pages", {})
    return data


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        yaml.safe_dump(state, f, sort_keys=True, allow_unicode=True)


def slugify(name: str) -> str:
    """Approximate Hugo's default slugification for the public/ output path.

    Hugo keeps underscores; only whitespace becomes a hyphen.
    """
    s = name.lower()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"\s+", "-", s).strip("-")
    return s


def hash_payload(post: frontmatter.Post, body: str) -> str:
    """Hash everything that should trigger a new Zenodo version: body + key metadata.

    Title/abstract/keyword changes are citable too, not just body changes.
    """
    abstract = post.get("abstract")
    payload = {
        "title": str(post.get("title") or ""),
        "abstract": str(abstract).strip() if abstract else "",
        "tags": sorted(t for t in (post.get("tags") or []) if t != DOI_TAG),
        "body": body.strip(),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(
    r'''(?P<name>\w+)\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<bare>[^\s>]+))''',
    re.IGNORECASE,
)


def _link_attrs(tag: str) -> dict[str, str]:
    return {
        m.group("name").lower(): m.group("dq") or m.group("sq") or m.group("bare") or ""
        for m in _ATTR_RE.finditer(tag)
    }


def inline_stylesheets(html: str, public_dir: Path) -> str:
    """Replace <link rel=stylesheet href=...> with inline <style> blocks.

    Quick-and-dirty: only handles same-origin paths under public/. External
    URLs and missing files are left untouched.
    """
    def repl(m: re.Match[str]) -> str:
        attrs = _link_attrs(m.group(0))
        rel = attrs.get("rel", "")
        if "stylesheet" not in rel.lower():
            return m.group(0)
        href = attrs.get("href", "").split("?")[0]
        if not href or href.startswith(("http://", "https://", "//")):
            return m.group(0)
        css_path = public_dir / href.lstrip("/")
        if not css_path.exists():
            return m.group(0)
        return f"<style>\n{css_path.read_text(encoding='utf-8')}\n</style>"
    return _LINK_TAG_RE.sub(repl, html)


def safe_filename(title: str, ext: str = "html") -> str:
    """Title as a filename, stripping only characters that break HTTP/filesystems."""
    cleaned = re.sub(r'[/\\:*?"<>|\x00-\x1f]+', "-", title).strip().strip(".")
    return f"{cleaned or 'page'}.{ext}"


def excerpt_from_body(body: str) -> str:
    """First non-empty chunk of the body, with leading markdown header markers stripped."""
    for chunk in re.split(r"\n\s*\n", body.strip()):
        chunk = chunk.strip()
        if not chunk:
            continue
        return re.sub(r"^#+\s*", "", chunk)
    return ""


def to_iso_date(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dt.date, dt.datetime)):
        return value.date().isoformat() if isinstance(value, dt.datetime) else value.isoformat()
    return str(value)


def find_tagged_pages() -> list[tuple[Path, frontmatter.Post]]:
    out = []
    for md in sorted(PAGES_DIR.glob("*.md")):
        post = frontmatter.load(md)
        tags = post.get("tags") or []
        if not isinstance(tags, list):
            continue
        if DOI_TAG not in tags:
            continue
        out.append((md, post))
    return out


def build_metadata(post: frontmatter.Post, body: str, fallback_title: str) -> dict:
    title = post.get("title") or fallback_title
    tags = [t for t in (post.get("tags") or []) if t != DOI_TAG]
    pub_date = to_iso_date(post.get("lastMod") or post.get("date")) or dt.date.today().isoformat()
    abstract = post.get("abstract")
    description = (str(abstract).strip() if abstract else "") or excerpt_from_body(body) or title
    return {
        "title": title,
        "upload_type": UPLOAD_TYPE,
        "publication_type": PUBLICATION_TYPE,
        "publication_date": pub_date,
        "description": description,
        "creators": CREATORS,
        "keywords": tags,
        "license": LICENSE,
        "access_right": ACCESS_RIGHT,
    }


def hugo_build() -> None:
    print("Running `hugo --gc --minify`...")
    subprocess.run(["hugo", "--gc", "--minify"], cwd=REPO_ROOT, check=True)


def html_path_for(page_md: Path) -> Path:
    return PUBLIC_DIR / "pages" / slugify(page_md.stem) / "index.html"


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def zen(method: str, url: str, token: str, **kw) -> dict:
    headers = kw.pop("headers", {})
    headers.update(auth_headers(token))
    r = requests.request(method, url, headers=headers, **kw)
    if not r.ok:
        sys.exit(f"Zenodo {method} {url} -> {r.status_code}: {r.text}")
    if r.status_code == 204 or not r.content:
        return {}
    return r.json()


def create_deposition(base: str, token: str, metadata: dict) -> dict:
    return zen("POST", f"{base}/deposit/depositions", token, json={"metadata": metadata})


def upload_bytes(bucket_url: str, data: bytes, filename: str, token: str) -> None:
    r = requests.put(f"{bucket_url}/{filename}", data=data, headers=auth_headers(token))
    if not r.ok:
        sys.exit(f"Upload failed for {filename}: {r.status_code} {r.text}")


def publish_deposition(base: str, token: str, dep_id: int) -> dict:
    return zen("POST", f"{base}/deposit/depositions/{dep_id}/actions/publish", token)


def new_version(base: str, token: str, dep_id: int) -> dict:
    """Cut a new draft version. Returns the new draft deposition."""
    resp = zen("POST", f"{base}/deposit/depositions/{dep_id}/actions/newversion", token)
    latest_draft_url = resp["links"]["latest_draft"]
    return zen("GET", latest_draft_url, token)


def replace_files(base: str, token: str, dep_id: int) -> None:
    files = zen("GET", f"{base}/deposit/depositions/{dep_id}/files", token)
    for f in files:
        zen("DELETE", f"{base}/deposit/depositions/{dep_id}/files/{f['id']}", token)


def update_metadata(base: str, token: str, dep_id: int, metadata: dict) -> dict:
    return zen("PUT", f"{base}/deposit/depositions/{dep_id}", token,
               json={"metadata": metadata})


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Upload Hugo pages tagged 'DOI' to Zenodo.")
    ap.add_argument("--sandbox", action="store_true",
                    help="Use sandbox.zenodo.org and ZENODO_SANDBOX_TOKEN.")
    ap.add_argument("--update", action="store_true",
                    help="Publish a new version for pages whose body hash changed.")
    ap.add_argument("--force", metavar="STEM", action="append", default=[],
                    help="With --update, cut a new version of this page even if "
                         "its body is unchanged, e.g. to re-render the PDF after a "
                         "renderer fix. Repeatable.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Report planned actions without calling Zenodo or building Hugo.")
    ap.add_argument("--preview-pdf", metavar="STEM",
                    help="Render the PDF for one page (markdown filename stem, e.g. "
                         "'The three maxims of synthesised ethnography') to "
                         "/tmp/<slug>.pdf and exit. No Zenodo calls. Uses pandoc "
                         "with Tufte-style sidenote template.")
    ap.add_argument("--preview-html", metavar="STEM",
                    help="Write the upload-ready HTML for one page (transform "
                         "applied, stylesheets inlined) to /tmp/<slug>.html and "
                         "exit. No Zenodo calls. Useful for sanity-checking the "
                         "exact bytes that will be uploaded.")
    return ap.parse_args()


def _compute_layout_widths(post: frontmatter.Post) -> tuple[int, int]:
    """Return (textwidth_mm, marginwidth_mm) so sidenotes and main text fill the same pages.

    Strategy: the optimal ratio of column widths equals the ratio of their rendered
    content lengths. We estimate rendered length from character count, applying a URL
    penalty (URLs are unbreakable so they cost extra lines in a narrow margin).
    Widths are clamped so the text column stays readable and the margin stays usable.
    """
    import re

    content = post.content
    fn_pattern = re.compile(
        r"^\s{0,3}\[\^[^\]]+\]:(.*?)(?=^\s{0,3}\[\^|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    fn_text = "".join(fn_pattern.findall(content))
    fn_chars = len(fn_text.strip())
    main_chars = len(fn_pattern.sub("", content).strip())

    if fn_chars == 0 or main_chars == 0:
        return 130, 35

    url_count = len(re.findall(r"https?://", fn_text))
    fn_effective = fn_chars * (1.0 + 0.05 * url_count)

    # textwidth / marginwidth = main_chars / fn_effective
    ratio = main_chars / fn_effective
    available = 165  # A4 210mm - left 20mm - right 20mm - sep 5mm
    textwidth = int(available * ratio / (ratio + 1))
    # 90mm lower bound: narrower columns cause section-heading lowercasing errors.
    textwidth = max(90, min(140, textwidth))
    marginwidth = available - textwidth
    return textwidth, marginwidth


SITE_URL = "https://adhocism.net"
HUGO_REF = re.compile(r'\{\{<\s*ref\s+"(/pages/[^"]+)"\s*>\}\}')


def resolve_hugo_refs(markdown: str) -> str:
    """Replace Hugo `{{< ref "/pages/X" >}}` shortcodes with absolute site URLs.

    pandoc sees the raw markdown, where the shortcode is literal text — and,
    containing spaces, it is not even parsed as a link target.
    """
    def slug(m: re.Match) -> str:
        path = m.group(1).lower().replace(" ", "-")
        return SITE_URL + re.sub(r"[^a-z0-9/_\-]", "", path) + "/"
    return HUGO_REF.sub(slug, markdown)


def render_pdf_from_markdown(md_path: Path, post: frontmatter.Post) -> bytes:
    """Render markdown to PDF using pandoc with Tufte-style sidenote template.

    Uses the sidenote.tex template which converts footnotes to margin sidenotes.
    """
    template_path = PANDOC_TEMPLATE_DIR / "sidenote.tex"
    filter_path = PANDOC_TEMPLATE_DIR / "note-filter.lua"

    if not template_path.exists():
        sys.exit(f"Pandoc template not found: {template_path}")

    # Build YAML header for pandoc from frontmatter
    title = post.get("title", md_path.stem)
    abstract = post.get("abstract", "")
    date = to_iso_date(post.get("lastMod") or post.get("date")) or dt.date.today().isoformat()
    authors = post.get("authors") or ["Heikki Wilenius"]
    textwidth_mm, marginwidth_mm = _compute_layout_widths(post)

    yaml_header = f"---\ntitle: {json.dumps(title)}\n"
    yaml_header += f"author: {json.dumps(', '.join(authors))}\n"
    if abstract:
        yaml_header += f"abstract: {json.dumps(str(abstract).strip())}\n"
    yaml_header += f"date: {date}\n"
    yaml_header += f"textwidth_mm: {textwidth_mm}\n"
    yaml_header += f"marginwidth_mm: {marginwidth_mm}\n"
    yaml_header += "---\n\n"

    # Combine header + body
    full_markdown = yaml_header + resolve_hugo_refs(post.content)

    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as tmp:
        tmp.write(full_markdown)
        tmp_path = tmp.name

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as pdf_tmp:
        pdf_tmp_path = pdf_tmp.name

    try:
        cmd = [
            "pandoc",
            tmp_path,
            "--template=" + str(template_path),
        ]
        if filter_path.exists():
            cmd.append("--lua-filter=" + str(filter_path))
        cmd.extend([
            "--pdf-engine=xelatex",
            "-o", pdf_tmp_path,
        ])

        result = subprocess.run(cmd, capture_output=True)
        if result.returncode != 0:
            sys.exit(f"Pandoc failed: {result.stderr.decode('utf-8')}")

        return Path(pdf_tmp_path).read_bytes()
    finally:
        Path(tmp_path).unlink(missing_ok=True)
        Path(pdf_tmp_path).unlink(missing_ok=True)


def render_uploaded_artifacts(md_path: Path, post: frontmatter.Post) -> tuple[bytes, bytes]:
    """Return (html_bytes, pdf_bytes) for upload to a single Zenodo deposition.

    HTML: Hugo-rendered page with tufte transform applied and styles inlined.
    PDF: Pandoc-rendered from markdown using Tufte-style sidenote template.
    """
    # HTML artifact (from Hugo build)
    html_path = html_path_for(md_path)
    if not html_path.exists():
        sys.exit(f"Rendered HTML not found: {html_path}. Did Hugo build correctly?")
    html_str = transform_tufte_notes(html_path.read_text(encoding="utf-8"))
    html_str = inline_stylesheets(html_str, PUBLIC_DIR)
    html_bytes = html_str.encode("utf-8")

    # PDF artifact (from markdown via pandoc)
    pdf_bytes = render_pdf_from_markdown(md_path, post)

    return html_bytes, pdf_bytes


def preview_pdf(stem: str) -> None:
    md = PAGES_DIR / f"{stem}.md"
    if not md.exists():
        sys.exit(f"No markdown file at {md}")
    post = frontmatter.load(md)
    pdf_bytes = render_pdf_from_markdown(md, post)
    out = Path("/tmp") / f"{slugify(stem)}.pdf"
    out.write_bytes(pdf_bytes)
    print(f"Wrote {out} ({len(pdf_bytes):,} bytes)")


def preview_html(stem: str) -> None:
    md = PAGES_DIR / f"{stem}.md"
    if not md.exists():
        sys.exit(f"No markdown file at {md}")
    post = frontmatter.load(md)
    html_bytes, _ = render_uploaded_artifacts(md, post)
    out = Path("/tmp") / f"{slugify(stem)}.html"
    out.write_bytes(html_bytes)
    print(f"Wrote {out} ({len(html_bytes):,} bytes)")


def main() -> None:
    args = parse_args()
    if args.preview_pdf:
        preview_pdf(args.preview_pdf)
        return
    if args.preview_html:
        preview_html(args.preview_html)
        return
    base = api_base(args.sandbox)
    token_env = "ZENODO_SANDBOX_TOKEN" if args.sandbox else "ZENODO_TOKEN"
    token: str = os.environ.get(token_env, "")
    if not args.dry_run and not token:
        sys.exit(f"{token_env} is not set in the environment.")

    sp = state_path(args.sandbox)
    state = load_state(sp)
    pages_state = state["pages"]

    tagged = find_tagged_pages()
    if not tagged:
        print(f"No pages tagged with '{DOI_TAG}'. Nothing to do.")
        return

    unknown = set(args.force) - {md.stem for md, _ in tagged}
    if unknown:
        sys.exit(f"--force: no page tagged '{DOI_TAG}' named {', '.join(sorted(unknown))}")

    plan = []
    for md, post in tagged:
        body = post.content
        h = hash_payload(post, body)
        existing = pages_state.get(md.stem)
        if existing is None:
            plan.append(("create", md, post, body, h))
        elif existing.get("pending"):
            # A previous run reserved a draft but died before publishing it.
            plan.append(("resume", md, post, body, h))
        elif existing.get("content_hash") == h and md.stem not in args.force:
            plan.append(("skip", md, post, body, h))
        elif args.update:
            plan.append(("new_version", md, post, body, h))
        else:
            plan.append(("changed", md, post, body, h))

    def finish(md, post, meta, version_recid, bucket):
        """Build, upload and publish a reserved draft, then clear its pending flag.

        The DOI and hash are saved before this runs so the build can embed the
        DOI; `pending` stays set until the publish succeeds, so a crash here is
        resumed by the next run instead of being mistaken for "unchanged".
        """
        hugo_build()
        replace_files(base, token, version_recid)
        update_metadata(base, token, version_recid, meta)
        html_bytes, pdf_bytes = render_uploaded_artifacts(md, post)
        upload_bytes(bucket, html_bytes, safe_filename(meta["title"]), token)
        upload_bytes(bucket, pdf_bytes, safe_filename(meta["title"], ext="pdf"), token)
        published = publish_deposition(base, token, version_recid)
        entry = pages_state[md.stem]
        actual_doi = published.get("doi") or entry["latest_doi"]
        if actual_doi != entry["latest_doi"]:
            print(f"          WARN: minted DOI {actual_doi} differs from reserved {entry['latest_doi']}")
            entry["latest_doi"] = actual_doi
        entry["published_at"] = published.get("submitted") or published.get("created")
        entry.pop("pending", None)
        save_state(sp, state)
        print(f"          Published: {actual_doi}")

    for action, md, post, body, h in plan:
        label = f"  {md.name}"
        if action == "skip":
            print(f"[skip]    {label} (unchanged)")
            continue
        if action == "changed":
            print(f"[changed] {label} — body changed, re-run with --update to publish a new version")
            continue
        if args.dry_run:
            print(f"[dry-run] {action:<11} {label}")
            continue

        meta = build_metadata(post, body, fallback_title=md.stem)

        if action == "create":
            print(f"[create]  {label}")
            dep = create_deposition(base, token, meta)
            concept_recid = dep.get("conceptrecid")
            version_recid = dep["id"]
            # Don't trust dep["metadata"]["prereserve_doi"]["doi"] — Zenodo's sandbox
            # API returns the PRODUCTION prefix (10.5281) there even on sandbox, while
            # the actually-minted DOI uses the sandbox prefix (10.5072). The recid is
            # correct, so construct the DOI ourselves.
            concept_doi = doi_from_recid(concept_recid, args.sandbox) if concept_recid else None
            version_doi = doi_from_recid(version_recid, args.sandbox)
            pages_state[md.stem] = {
                "title": meta["title"],
                "concept_recid": str(concept_recid) if concept_recid else None,
                "concept_doi": concept_doi,
                "latest_recid": version_recid,
                "latest_doi": version_doi,
                "content_hash": h,
                "pending": True,
            }
            save_state(sp, state)
            print(f"          Reserved: {version_doi} (concept: {concept_doi}); rebuilding to embed.")
            finish(md, post, meta, version_recid, dep["links"]["bucket"])
        elif action == "new_version":
            print(f"[update]  {label}")
            prev = pages_state[md.stem]
            draft = new_version(base, token, prev["latest_recid"])
            version_recid = draft["id"]
            # See note in the create branch: don't trust prereserve_doi.doi on sandbox.
            version_doi = doi_from_recid(version_recid, args.sandbox)
            pages_state[md.stem]["title"] = meta["title"]
            pages_state[md.stem]["latest_recid"] = version_recid
            pages_state[md.stem]["latest_doi"] = version_doi
            pages_state[md.stem]["content_hash"] = h
            pages_state[md.stem]["pending"] = True
            save_state(sp, state)
            print(f"          Reserved: {version_doi} (concept: {prev.get('concept_doi')}); rebuilding to embed.")
            finish(md, post, meta, version_recid, draft["links"]["bucket"])
        elif action == "resume":
            prev = pages_state[md.stem]
            version_recid = prev["latest_recid"]
            print(f"[resume]  {label} — finishing reserved draft {prev['latest_doi']}")
            draft = zen("GET", f"{base}/deposit/depositions/{version_recid}", token)
            if draft.get("submitted"):
                print("          Already published on Zenodo; recording it.")
                prev.pop("pending", None)
                prev["published_at"] = draft.get("submitted_at") or draft.get("created")
                save_state(sp, state)
                continue
            prev["title"] = meta["title"]
            prev["content_hash"] = h
            save_state(sp, state)
            finish(md, post, meta, version_recid, draft["links"]["bucket"])

    print(f"\nState in {sp.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
