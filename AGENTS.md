# Agent notes

This is a Hugo site whose content comes from a Logseq graph via the
`logseq-to-markdown` tool. GitHub Actions builds and deploys on push to `main`.

## Publishing flow

Use `just` — the `justfile` in this repo is the single entry point.

```
just            # list targets
just import     # export Logseq graph + sync into content/pages and static/logseq-assets
just build      # local Hugo build (validation; production deploy runs in CI on push)
just preview    # local Hugo dev server
just publish    # import + build + commit content changes + push
```

`just publish` is the full flow. It only stages `content/pages`, `content/tags`
and `static/logseq-assets`, so unrelated working-tree changes are left alone.

## Custom CSS lives in `assets/css/extended/`

Not `static/css/`. PaperMod concatenates everything matching `css/extended/*.css`
into its stylesheet, then minifies and fingerprints the bundle, so the URL
changes whenever the CSS does.

Served from `static/`, the files had stable URLs and GitHub Pages' four-hour
`cache-control` — a CSS edit could take hours to reach a browser that had
already loaded the old copy, which looks exactly like a failed deploy. HTML has
a 10-minute TTL, so markup changes appear long before styling does.

Files are numbered to pin the cascade order (`10-citation`, `20-tufte`,
`30-tags`); `resources.Match` sorts by path. `layouts/partials/extend_head.html`
is intentionally empty apart from a note.

`inline_stylesheets()` in `zenodo_export.py` resolves `href` against `public/`,
so fingerprinted paths work unchanged.

## Block references become links when the target is public

A Logseq block reference (`((uuid))`, or `[label](((uuid)))`) is replaced in
place by the referenced block's text, and that text is wrapped in a
`{{< ref "/pages/…" >}}` link when the referenced block is part of the export.
This lives in `parse-block-refs` / `graph/get-ref-block` in the
`logseq-to-markdown` fork, not in this repo.

A block counts as exported when it carries `public:: true`, when an ancestor
does (a public block takes its whole subtree along), or when it sits on a
public page. `graph/exported-block?` walks `:block/parent` upwards to decide;
Logseq makes the page entity the parent of a top-level block, so one walk
covers all three cases. The link points at the *page* the block lives on —
for a public block inside a private journal that is the file the exporter made
for it (`/pages/Aug 6th, 2026`, see below). There are no per-block anchors.

Two consequences worth knowing:

- **A reference to a non-public block still leaves its text behind.** That is
  what Logseq shows the author in the editor, so the published sentence reads
  the way it was written — but the first line of a private block does end up
  on a public page. Nothing warns about this.
- The link is a normal `ref`, so `backlinks.html` picks it up and the target
  page gains a "Linked references" entry for free.

Previously the whole bullet was replaced by the referenced block's content:
`(cf. ((781cbff2…)))` inside a sentence published as just "Salami Attack", the
rest of the sentence gone. `re-find` located the first reference and then
`s/replace` was applied to the referenced content rather than to the block
being rendered.

## Each public journal block is its own page

Every outermost `public:: true` block in a journal is exported to its own file
(`parse-public-blocks-for-page` in the `logseq-to-markdown` fork). The first
keeps the bare date, `Nov 25th, 2026.md`, so adding a second entry below it does
not move its URL; later ones are `<date> <block title>.md`. Consequently
retitling a later entry, or putting a new public block *above* the first one,
does change URLs. `language_tags.py` relies on this naming to find the source
block. Public blocks on an ordinary, non-journal page still share one page.

## Dates: published from Logseq, modified from git

Every page carries two dates, and they come from different places:

- `date:` — when the page was published. The exporter takes it from a
  `date::` (or `created::`) page property, then a journal's own day, and only
  then from Logseq's created-at, which for a long-lived draft is far too early.
- `lastMod:` — when the page's published text last changed.
  `scripts/stamp_lastmod.py` overwrites whatever the exporter wrote, from this
  repo's git history. It runs from `sync-exports.sh` after the rsync.

`config.yml` maps them to `.Date` and `.Lastmod`. Listings sort by `.Lastmod`
(`listed_pages.html`), so an edit still bumps a page to the top of the front
page and the feed, and `post_meta.html` shows "DATE (modified DATE)".

**Why not Logseq's `updated-at`:** it lives only in Logseq's index, and a graph
re-index resets it for every page at once — six pages, a 2024 journal among
them, still claim to have been created on 2025-08-25 for that reason. Pinning
it with `lastMod::` properties freezes pages instead.

**Why not Hugo's `enableGitInfo`:** it uses the last commit that touched a file
at all, so a change in front matter or in exporter output bumps every page.
The script compares *bodies* — everything below the front matter — and takes
the earliest commit in which the page had its current body. It reads both
sides of every publish merge, because pages are published from more than one
machine and often reach `main` days after they were committed. Per-file
`git log --follow` proved unreliable on this history. Pages unchanged since
the pipeline arrived (2025-11-13, the first commit of `sync-exports.sh`) keep
the earliest date already known, committed or exported.

Known limits: a change in how the exporter renders a body counts as an edit of
every affected page, and a renamed page counts as new. `--check` reports
pages whose date would change without writing.

## Tags are pages, not taxonomy terms

`taxonomies` is deliberately empty in `config.yml`. A tag behaves the way it does
in Logseq: it is a page, it may carry its own prose, and everything referencing
it is listed underneath as "Linked references".

A tag pill resolves in two steps (`layouts/partials/tag_index.html`):

1. a Logseq page whose title is the tag (`en`, `fi`, `id`, `meta`) — prose and all
2. otherwise a stub under `content/tags/`

`scripts/generate_tag_pages.py` owns `content/tags/` entirely: it writes a stub
for every tag with no Logseq page behind it and prunes the rest. It runs from
`sync-exports.sh` *after* the rsync, and never from `content/pages` — that
directory is mirrored with `rsync --delete` and would eat the stubs. Stubs are
committed, because CI just runs `hugo` on committed content.

Tag pages sit outside `mainSections`, so they stay off the front page, the
archive, the RSS feed and the search index without needing a `hidden` flag.
`--check` reports drift without writing.

Adding a public Logseq page named after an existing tag is enough to upgrade it:
the generator drops its stub on the next sync and pills follow.

### Language tags write to the graph, not to content/pages

```
just language-tags        # pages with no en/fi/id tag, then offer to fill them
just language-tags-check  # report only, non-zero exit if any lack one
```

`scripts/language_tags.py` reports from `content/pages` — that is what actually
got published — but writes to the Logseq graph, because `sync-exports.sh`
mirrors the export over `content/pages` with `rsync --delete`. A tag added on
the Hugo side would survive exactly until the next `just import`.

Pressing Enter at the prompt tags every listed page `en`, which is nearly always
the right answer; a subset can be picked by number, and `--lang fi` changes the
language. Pages that exist to back a tag (`en`, `fi`, `id`, `meta`) are left out
of the report — the same rule `generate_tag_pages.py` uses to decide a tag needs
no stub — along with `front_page`.

**Tags live wherever `public:: true` lives.** That is the one rule worth
remembering, and it is why the script looks for the public property block rather
than assuming a position in the file. Usually it is the pre-block at the top of
`pages/Foo.md`, but not always: `Running WordPress Locally with WP-CLI` keeps
`public::` and `tags::` on its first bullet, so a `tags::` added to the top of
that file would be a second list the exporter never reads. The same rule finds
the block in a journal, where a page is really one public bullet inside
`journals/2026_08_13.md` — Hugo names such a page after the date and titles it
from the block, which is how the two are matched back up. Spelling varies in the
graph (`Public::  true` occurs), so the property name is matched case-insensitively.

**The export reads Logseq's index, not the markdown.** `logseq-to-markdown`
loads `~/.logseq/graphs/*.transit`, a dump of Logseq's own database. Editing a
file on disk therefore does not reach Hugo until Logseq notices and rewrites
that index. The script compares mtimes and says so when the index is older than
the edits it just made; without that, `just import` would quietly export the old
tags and look as though the tagging had failed.

### Two bugs this replaced

**Pages silently missing from every listing.** Listings filtered on Hugo's
`Type`, but a Logseq page property named `type` lands in front matter and
overrides the section-derived value — `Co-crafting code (a research project)`
has `type: "project"` and vanished from the front page, the archive and every
backlink list. Filter on `Section`. `layouts/partials/listed_pages.html` is now
the single filter shared by the front page, the archive and the home RSS feed.

**Backlinks matching a bare filename.** `backlinks.html` appended the page's
base filename as a regex, so `id.md` matched any content containing "sidenotes",
"video", "consider" … Match the export's actual reference forms instead
(`ref "/pages/File"`, `#[Title](`, `\b`-anchored `#Title`), and regex-escape
every interpolated title — `Co-crafting code (a research project)` otherwise
becomes a pattern with capture groups.

## Configuration

The justfile reads two env vars with sensible defaults:

- `LOGSEQ_TO_MD_DIR` — path to the `logseq-to-markdown` checkout
  (default: `$HOME/git/logseq-to-markdown`)
- `LOGSEQ_GRAPH` — name of the Logseq graph to export
  (default: `hw-logseq`)

The export runs with `-o ./my-export -d -v -t`. The `./my-export` output
directory is not arbitrary: it is configured in Logseq to render only public
pages and blocks. Do not change it.

## Requirements

`just`, `hugo` (extended), `node`, plus a local clone of `logseq-to-markdown`
with its dependencies installed (`npm install` in that repo).

## PDF rendering via pandoc + tufte-handout

PDFs are generated by `render_pdf_from_markdown()` in `scripts/zenodo_export.py`
using `scripts/pandoc-template/sidenote.tex` and `note-filter.lua`.

### Known bugs fixed

**1. `-o -` (stdout) produced LaTeX, not a PDF.**
Pandoc infers output format from the filename extension. `-` has no extension so
pandoc emitted the intermediate LaTeX source. Fix: write to a temp `.pdf` file and
read it back.

**2. Blank line inside `\hypersetup{}`.**
When `author` is absent from the YAML header, the `$if(author)$...$endif$` block
expands to an empty line *inside* `\hypersetup{...}`. LaTeX keyval parsing can't
cross paragraph breaks. Fix: append `%` to each conditional line in the template so
the empty expansion becomes a LaTeX comment that eats the newline.

### Sidenote overflow: current status and known limitation

tufte-handout renders sidenotes via `\marginpar`. When more sidenotes are placed
than can fit in the margin, `\marginpar` squeezes them onto the current page and
clips any that overflow the bottom. **Overflow notes are silently dropped — they do
not defer to the next page.** `\clearpage` does not help; `\marginpar` overflow is
not a standard float queue.

Approaches tested and their outcomes:

| Approach | Outcome |
|---|---|
| `\usepackage{marginfix}` alone | "Too many unprocessed floats" — conflicts with tufte's internals |
| `\usepackage{morefloats}` + `\clearpage` | Still 1 page, overflow still dropped |
| `\usepackage{morefloats}` + `\usepackage{marginfix}` + `\clearpage` | No crash, still 1 page, overflow still dropped |
| Custom `\marginnote` with counter | Notes placed at anchor position; crowd/clip the same spot, overflow still lost |
| Dynamic text/margin ratio (current approach) | Best result so far — maximises notes visible on page 1 |

### Dynamic column width (implemented)

`_compute_layout_widths(post)` in `zenodo_export.py` estimates the ratio of main
text to footnote content (with a URL-density penalty) and computes `textwidth_mm` /
`marginwidth_mm` to balance the two columns. These are passed as pandoc YAML
variables and used in `\geometry{}` in the template.

Empirical results for "The three maxims of synthesised ethnography" (16 long citations):

| textwidth | citations visible |
|---|---|
| 130 mm (default) | 7 / 16 |
| 110 mm | 10 / 16 |
| 100 mm | 12 / 16 |
| 90 mm | 13 / 16 |
| 85 mm | 13 / 16 |
| 80 mm | ❌ crashes (`\MakeTextLowercase` error on long headings) |

**Minimum safe textwidth is 90 mm.** Narrower columns cause long section headings to
wrap in a way that triggers `\MakeTextLowercase has an extra }` during `\clearpage`.

The algorithm is clamped: `max(90, min(140, computed))`. For typical documents with
short or few footnotes, the default 130 mm is used. For note-heavy documents the
algorithm widens the margin automatically.

### Unresolved: the 3 missing citations

For very note-heavy documents the 3 remaining overflow citations still get dropped.
Ideas not yet tried:
- Replace the last N overflow notes with a "Notes" endnotes section via `endnotes` package
- Two-pass: first compile to find overflow log entries, second compile moves overflow to footnotes/endnotes
- Switch overflow notes to `paracol` or other two-column layout where flow is natural
- Just use `\footnote` (bottom-of-page) for all notes in the PDF — loses Tufte aesthetic but shows all content

## Tufte sidenotes: duplicated implementation

The site renders Tufte-style sidenotes (numbered, from Hugo footnotes) and
margin notes (from inline `[note: ...]` syntax) two different ways:

- **Live site:** `static/js/tufte.js` runs in the browser and rewrites the
  DOM at page load.
- **Zenodo export (HTML + PDF):** `scripts/tufte_transform.py` performs the
  same rewrite server-side, because WeasyPrint doesn't run JavaScript and
  Zenodo's HTML preview can't fetch `/js/tufte.js`.

If you change the note conventions (the `[note: ...]` syntax, the markup
emitted for sidenotes/margin notes, class names, counter behaviour, etc.)
you must update **both** files or the live site and the Zenodo artifacts
will drift apart.

A third, smaller consumer: `layouts/partials/clean_summary.html` strips
`[note: ...]` and footnote references (`<sup id="fnref…">`) out of `.Summary`
for previews — front-page cards, backlink excerpts, RSS and the search index's
`summary` — where no script turns them into margin notes. It has to follow the
same syntax.

The long-term fix is to move the transform into a Hugo render hook so
there is a single source of truth — that would let us delete `tufte.js`
and `tufte_transform.py` together. Until then, treat them as a pair.

### Template fixes (2026-11-25)

Three LaTeX failures, all fixed in `sidenote.tex` / `note-filter.lua`:

- **`\subsubsection` undefined by tufte-handout.** Body headings start at `##`
  (the title lives in front matter), so pandoc mapped `##`→`\subsection` and
  `###`→`\subsubsection`, which tufte-handout makes an error. `note-filter.lua`
  now promotes headings so the shallowest becomes `\section`, and the template
  defines a fallback `\subsubsection` for anything deeper.
- **`Argument of \MakeTextLowercase has an extra }` at `\clearpage`.** Not
  content-related: the running head (page 2 onwards) uses `\smallcaps`, which
  tufte wraps in soul's `\so`; current LaTeX kernels implement case changing in
  expl3, which `\so` cannot scan. The template redefines `\smallcaps`/`\allcaps`
  without letterspacing `\AtBeginDocument`. This is likely also what the
  "80 mm crashes" row in the column-width table was.
- **Undefined `\tightlist`.** pandoc emits it for compact lists and expects the
  template to define it; the custom template didn't.
