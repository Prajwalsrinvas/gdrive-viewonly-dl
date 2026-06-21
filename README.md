# gdrive-viewonly-dl

Download **view-only** Google Drive PDFs at the highest quality Google will serve — with **no browser, no cookies, no login**. A single Python file with [inline dependencies](https://peps.python.org/pep-0723/), so it runs straight from `uv` with nothing to install.

> Only download files you are authorised to access. See [Legitimate use](#legitimate-use).

## The problem

When a Drive file owner ticks **"Viewers cannot download, print, or copy"**, the file becomes *view-only*:

- **Download / "Download all as zip"** silently fail.
- `https://drive.google.com/uc?export=download&id=…` returns a *"Can't download file"* HTML page, not the PDF.

The reason: **Google never sends the original PDF bytes.** Instead the in-browser viewer renders each page **server-side as an image** and streams those images to the canvas. The source file stays on Google's servers.

## The approach

If the only thing Google will give us is per-page images, we fetch them at the **maximum resolution Google itself renders** (`meta.maxPageWidth`, typically **3200 px** wide ≈ 266 DPI) and stitch them into a PDF, **embedding the PNGs without recompression** so no quality is lost on our side.

> **Honest quality caveat.** This is **not** byte-identical to the original PDF — that's impossible for a download-disabled file, because Google never transmits it. What you get is the highest-fidelity render obtainable (lossless PNG at Google's native max; requests above `maxPageWidth` are rejected with HTTP 400). For slide decks and most documents it is visually indistinguishable from the source. Text is rasterised, so it is **not selectable/searchable** (no OCR).

## How it works

The whole flow is plain HTTP — reverse-engineered from the viewer's own requests.

```mermaid
flowchart TD
    A[Input: folder or file link / id] --> B{folder or file?}

    B -->|folder| C["GET /drive/folders/&lt;id&gt;<br/>parse data-target=doc / folder<br/>recurse subfolders"]
    C --> D[list of file ids + relative paths]
    B -->|file| D

    D --> E["GET /file/d/&lt;id&gt;/view<br/>→ filename from &lt;title&gt;<br/>→ viewer/upload URL (decode = &)"]
    E --> F["GET viewer/upload?ds=…<br/>→ ACFrOg… doc token"]
    F --> G["GET viewer/meta?id=&lt;token&gt;<br/>→ page count + maxPageWidth"]
    G --> H["For each page N (parallel):<br/>GET viewer/img?id=&lt;token&gt;&page=N&w=maxPageWidth<br/>→ lossless PNG"]
    H --> I["img2pdf: embed PNGs<br/>(no recompression) → PDF"]
    I --> J[Saved PDF, mirrors folder tree]
```

| Step | Request | Yields |
|------|---------|--------|
| Enumerate (folder) | `GET /drive/folders/<id>` | file ids (`data-target="doc"`), subfolder ids, recursed |
| View | `GET /file/d/<id>/view` | filename (`<title>`) + `viewer/upload` URL |
| Token | `GET <upload-url>` | `ACFrOg…` document token |
| Meta | `GET /viewer/meta?id=<token>` | page count + `maxPageWidth` |
| Render | `GET /viewer/img?id=<token>&page=N&w=<maxW>` | one lossless PNG per page |
| Assemble | `img2pdf.convert(...)` | PDF with PNGs embedded, no recompression |

Filenames come from each file's own `/view` page title, so files in a folder are named correctly regardless of listing order, and the Drive subfolder structure is mirrored under the output directory.

## Install / run

Requires [uv](https://docs.astral.sh/uv/). Dependencies are declared inline in the script (PEP 723) — uv installs them into an ephemeral environment automatically.

```bash
# folder (recurses into subfolders)
uv run gdrive_dl.py "https://drive.google.com/drive/folders/FOLDER_ID"

# single file
uv run gdrive_dl.py "https://drive.google.com/file/d/FILE_ID/view"

# choose an output directory
uv run gdrive_dl.py "<link>" -o ./downloads
```

A bare id works too (`uv run gdrive_dl.py FILE_ID`).

### Options

| Flag | Default | Meaning |
|------|---------|---------|
| `-o, --out DIR` | `.` | Output directory (subfolders mirrored beneath it) |
| `-w, --width PX` | native max | Render width; capped at `maxPageWidth`. Lower = smaller/faster, lower quality |
| `-j, --jobs N` | `6` | Parallel page downloads per file |

### Without uv

It's pure standard library plus `img2pdf`:

```bash
pip install img2pdf
python3 gdrive_dl.py "<link>"
```

## Limitations

- **Public ("Anyone with the link") files only.** Requests are cookieless — there is no login. Files shared privately *to a specific account* (that require you to be signed in) can't be reached. For those, a browser-session-based approach is needed; cookie support is a possible future addition.
- **Image-based output** — no selectable text / OCR.
- **Not byte-identical** to the original (see caveat above).
- **Folder pagination** — enumeration reads the first server-rendered batch of a folder; extremely large folders may list only the first page of items.
- Targets files Drive renders in its viewer (PDFs and similar). Google-native Docs/Sheets/Slides are out of scope.

## Legitimate use

This tool only retrieves what Google already serves to your browser when you open a file you can access. Use it for files you have permission to view — e.g. saving a personal copy of material you purchased or were shared. **Do not** use it to redistribute others' work or to bypass access controls you were not granted. You are responsible for complying with the file owner's rights and applicable terms.

## License

[MIT](LICENSE)
