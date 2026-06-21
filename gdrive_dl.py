#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["img2pdf>=0.5"]
# ///
"""
gdrive_dl.py — Download Google Drive *view-only* PDFs at native-max quality.

When a file owner disables download, Google never serves the original PDF
bytes. The viewer instead renders each page server-side as an image. This tool
fetches every page at Google's native maximum resolution (meta.maxPageWidth,
typically 3200px wide) as a lossless PNG, then embeds the PNGs into a PDF
*without recompression* (img2pdf). That is the highest fidelity obtainable for
a download-disabled file — byte-identical originals are impossible by design.

Fully browserless: plain HTTP, no cookies, no auth, no headless browser.

Usage (with uv — deps are declared inline above, nothing to install):
    uv run gdrive_dl.py <folder-or-file-link-or-id> [-o OUTDIR] [-w WIDTH] [-j N]

Examples:
    uv run gdrive_dl.py "https://drive.google.com/drive/folders/FOLDER_ID"
    uv run gdrive_dl.py "https://drive.google.com/file/d/FILE_ID/view" -o ./out

Only download files you have permission to access. See README.

License: MIT.
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
BASE = "https://drive.google.com"


# ----------------------------- HTTP helpers -----------------------------
def http_get(url, *, binary=False, retries=4, timeout=60):
    """GET with exponential-backoff retry. Returns bytes (binary) or str."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Referer": BASE + "/"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                ctype = r.headers.get("content-type", "")
                if binary:
                    if not ctype.startswith("image/"):
                        raise RuntimeError(
                            f"expected image, got {ctype} ({len(data)}B)")
                    return data
                return data.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries} tries: {url[:90]} :: {last}")


# ----------------------------- link parsing -----------------------------
def parse_target(s):
    """Return ('folder'|'file', id) from a Drive link or bare id."""
    s = s.strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", s)
    if m:
        return "folder", m.group(1)
    m = re.search(r"/file/d/([A-Za-z0-9_-]{10,})", s)
    if m:
        return "file", m.group(1)
    m = re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", s)
    if m:
        return "file", m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", s):
        return "file", s  # bare id — assume a file
    raise ValueError(f"Could not parse a Drive folder/file id from: {s!r}")


def _title(html):
    m = re.search(r"<title>(.*?)(?:\s*-\s*Google Drive)?</title>", html, re.S)
    return m.group(1).strip() if m and m.group(1).strip() else None


def fetch_folder(folder_id):
    """Return (title, [file_ids], [subfolder_ids]) for a public folder."""
    html = http_get(f"{BASE}/drive/folders/{folder_id}")

    def ordered(target):
        ids = re.findall(
            rf'data-id="([A-Za-z0-9_-]{{20,}})"[^>]*data-target="{target}"',
            html)
        seen, out = set(), []
        for i in ids:
            if i not in seen:
                seen.add(i)
                out.append(i)
        return out

    return _title(html) or folder_id, ordered("doc"), ordered("folder")


def walk_folder(folder_id, parent_rel="", is_root=True, visited=None):
    """Recursively list files as (relative_dir, file_id), mirroring the tree."""
    visited = visited if visited is not None else set()
    if folder_id in visited:
        return []
    visited.add(folder_id)
    title, files, subs = fetch_folder(folder_id)
    rel = parent_rel if is_root else os.path.join(parent_rel, safe_dir(title))
    out = [(rel, fid) for fid in files]
    for sub in subs:
        out += walk_folder(sub, rel, is_root=False, visited=visited)
    return out


# ----------------------------- per-file flow ----------------------------
def file_view(file_id):
    """Fetch /view; return (filename, upload_url)."""
    html = http_get(f"{BASE}/file/d/{file_id}/view")
    name = _title(html) or file_id
    i = html.find(f"{BASE}/viewer/upload?ds")
    if i < 0:
        raise RuntimeError(
            "viewer/upload URL not found — not a viewer-rendered doc, or "
            "access is restricted.")
    raw = html[i:html.find('"', i)]
    upload_url = raw.replace("\\u003d", "=").replace("\\u0026", "&")
    return name, upload_url


def get_token(upload_url):
    resp = http_get(upload_url)
    m = re.search(r"ACFrOg[A-Za-z0-9_-]+", resp)
    if not m:
        raise RuntimeError(f"token not in upload response: {resp[:120]!r}")
    return m.group(0)


def get_meta(token):
    resp = http_get(f"{BASE}/viewer/meta?id={urllib.parse.quote(token)}"
                    f"&dsmi=texmex&skipbookmarks=false")
    j = json.loads(resp.lstrip(")]}'\n"))
    return int(j["pages"]), int(j.get("maxPageWidth", 3200))


def fetch_page(token, page, width):
    q = urllib.parse.urlencode({"id": token, "page": page, "w": width})
    return http_get(f"{BASE}/viewer/img?{q}", binary=True)


def safe_dir(name):
    return re.sub(r"[\\/:*?\"<>|]", "_", name).strip() or "folder"


def safe_name(name):
    name = re.sub(r"[\\/:*?\"<>|]", "_", name).strip() or "file"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def download_file(file_id, outdir, width=None, jobs=6):
    import img2pdf
    name, upload_url = file_view(file_id)
    token = get_token(upload_url)
    pages, max_w = get_meta(token)
    w = min(width, max_w) if width else max_w
    out_name = safe_name(name)
    os.makedirs(outdir, exist_ok=True)
    print(f"  {os.path.join(os.path.basename(outdir.rstrip(os.sep)), out_name)}"
          f": {pages} pages @ w={w} (native max {max_w})", flush=True)

    imgs = [None] * pages
    done = [0]

    def work(p):
        d = fetch_page(token, p, w)
        done[0] += 1
        print(f"    {done[0]}/{pages} pages", end="\r", flush=True)
        return p, d

    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        for p, d in ex.map(work, range(pages)):
            imgs[p] = d
    if any(x is None for x in imgs):
        raise RuntimeError("some pages failed to download")

    path = os.path.join(outdir, out_name)
    with open(path, "wb") as f:
        f.write(img2pdf.convert(imgs))
    mb = os.path.getsize(path) / 1024 / 1024
    print(f"\n    -> {path}  ({mb:.1f} MB)", flush=True)
    return out_name, pages


# --------------------------------- main ---------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="Download Google Drive view-only PDFs at native-max "
                    "quality (lossless raster). Browserless.")
    ap.add_argument("target", help="Drive folder/file link or bare id")
    ap.add_argument("-o", "--out", default=".", help="output directory")
    ap.add_argument("-w", "--width", type=int, default=None,
                    help="render width px (default: native max from meta)")
    ap.add_argument("-j", "--jobs", type=int, default=6,
                    help="parallel page downloads per file (default 6)")
    args = ap.parse_args()

    kind, gid = parse_target(args.target)
    os.makedirs(args.out, exist_ok=True)

    if kind == "folder":
        print(f"Folder {gid}: enumerating (recursing subfolders)...", flush=True)
        jobs = walk_folder(gid)
        if not jobs:
            sys.exit("No files found. Folder may be private, empty, or "
                     "paginated beyond the first server-rendered batch.")
        print(f"  {len(jobs)} file(s) found.", flush=True)
    else:
        jobs = [("", gid)]

    ok, failed = [], []
    for rel, fid in jobs:
        outdir = os.path.join(args.out, rel) if rel else args.out
        try:
            name, pages = download_file(fid, outdir, args.width, args.jobs)
            ok.append((os.path.join(rel, name) if rel else name, pages))
        except Exception as e:  # noqa: BLE001
            print(f"  FAILED {fid}: {e}", file=sys.stderr)
            failed.append((fid, str(e)))

    print("\n=== summary ===")
    for name, pages in ok:
        print(f"  OK   {name}  ({pages} pages)")
    for fid, err in failed:
        print(f"  FAIL {fid}  ({err})")
    print(f"\n{len(ok)} ok, {len(failed)} failed -> {os.path.abspath(args.out)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
