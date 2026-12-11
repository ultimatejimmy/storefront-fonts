"""
Storefront Fonts Catalog Management Studio - Local Server
Provides a local REST API & Web UI for managing the font catalog,
inspecting live @font-face specimens, uploading/removing fonts,
rebuilding packages/previews, and syncing to GitHub.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(BASE_DIR, ".."))
STUDIO_DIR = os.path.join(BASE_DIR, "studio")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")
SEED_FONTS_DIR = os.path.join(REPO_ROOT, "seed_fonts")
PACKAGES_DIR = os.path.join(REPO_ROOT, "packages")
PREVIEWS_DIR = os.path.join(REPO_ROOT, "previews")
MANIFEST_JSON = os.path.join(REPO_ROOT, "fonts_manifest.json")
BUILD_SCRIPT = os.path.join(BASE_DIR, "build_fonts.py")
VERIFY_SCRIPT = os.path.join(BASE_DIR, "verify_fonts_catalog.py")

os.makedirs(STUDIO_DIR, exist_ok=True)
os.makedirs(BACKUPS_DIR, exist_ok=True)
os.makedirs(SEED_FONTS_DIR, exist_ok=True)

RATINGS_API_URL = "https://storefront-vote.ultimatejimmy.workers.dev/ratings"
PORT = 8788

_ratings_cache = {"data": None, "timestamp": 0}

# Requests that change the catalog run one at a time; the UI polls _progress meanwhile.
_write_lock = threading.Lock()
_progress = {"message": "", "current": 0, "total": 0}


def set_progress(message="", current=0, total=0):
    _progress.update(message=message, current=current, total=total)


def load_manifest():
    if not os.path.exists(MANIFEST_JSON):
        return []
    with open(MANIFEST_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def save_manifest(data):
    create_backup()
    with open(MANIFEST_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def create_backup():
    if not os.path.exists(MANIFEST_JSON):
        return None
    ts = time.strftime("%Y%m%d_%H%M%S")
    dst = os.path.join(BACKUPS_DIR, f"fonts_manifest_{ts}.json")
    shutil.copy2(MANIFEST_JSON, dst)
    # Keep last 25 backups
    backups = sorted(
        [f for f in os.listdir(BACKUPS_DIR) if f.startswith("fonts_manifest_") and f.endswith(".json")],
        reverse=True,
    )
    for old in backups[25:]:
        try:
            os.remove(os.path.join(BACKUPS_DIR, old))
        except OSError:
            pass
    return dst


def fetch_live_ratings(force_refresh=False):
    now = time.time()
    if not force_refresh and _ratings_cache["data"] is not None and (now - _ratings_cache["timestamp"] < 300):
        return _ratings_cache["data"]
    try:
        req = urllib.request.Request(
            RATINGS_API_URL,
            headers={"User-Agent": "Mozilla/5.0 (FontStudio/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    _ratings_cache["data"] = data
                    _ratings_cache["timestamp"] = now
                    return data
    except Exception as e:
        print(f"Notice: Could not fetch live ratings: {e}")
        if _ratings_cache["data"] is not None:
            return _ratings_cache["data"]
    return {}


def safe_slug(name):
    return re.sub(r"\s+", "-", name.strip())


def unique_categories(*groups):
    """Merges category lists, dropping blanks and duplicates but keeping order."""
    return list(dict.fromkeys(str(c).strip() for g in groups for c in (g or []) if str(c).strip()))


def apply_bulk_update(manifest, body):
    """Applies one set of changes to every selected font. Returns (updated_count, error).
    Nothing is modified when an error is returned."""
    ids = {int(i) for i in body.get("ids") or []}
    targets = [f for f in manifest if int(f.get("id") or 0) in ids]
    if not targets:
        return 0, "No fonts selected"

    add = unique_categories(body.get("add_categories"))
    remove = set(unique_categories(body.get("remove_categories")))
    new_primary = (body.get("primary_category") or "").strip()
    fields = {k: str(body[k]).strip() for k in ("license", "author", "owner") if str(body.get(k) or "").strip()}
    if not (add or remove or new_primary or fields):
        return 0, "Nothing to change"
    if remove & set(add + [new_primary]):
        return 0, "The same category can't be both added and removed"

    changes = []
    for entry in targets:
        update = dict(fields)
        if add or remove or new_primary:
            primary = entry.get("category") or "Serif"
            cats = [c for c in unique_categories([primary], entry.get("categories"), add) if c not in remove]
            if new_primary:
                primary = new_primary
            elif primary not in cats:
                if not cats:
                    return 0, f"'{entry.get('name')}' would be left with no category"
                primary = cats[0]
            update["category"] = primary
            update["categories"] = unique_categories([primary], cats)
        changes.append((entry, update))

    for entry, update in changes:
        entry.update(update)
    return len(changes), None


def list_seed_files(seed_dir_name):
    folder = os.path.join(SEED_FONTS_DIR, seed_dir_name)
    font_files = []
    has_license = False
    if os.path.isdir(folder):
        for fname in sorted(os.listdir(folder)):
            fpath = os.path.join(folder, fname)
            if not os.path.isfile(fpath):
                continue
            low = fname.lower()
            if low.endswith((".ttf", ".otf")):
                font_files.append({
                    "name": fname,
                    "size_kb": round(os.path.getsize(fpath) / 1024, 1),
                    "url": "/seed_fonts/" + urllib.parse.quote(seed_dir_name) + "/" + urllib.parse.quote(fname),
                })
            elif any(k in low for k in ("ofl", "license", "copying")):
                has_license = True
    return font_files, has_license


def enrich_fonts(manifest, force_ratings=False):
    ratings = fetch_live_ratings(force_refresh=force_ratings)
    items = []
    total_downloads = 0
    low_performing = 0

    for entry in manifest:
        item = dict(entry)
        fid = str(entry.get("id", ""))
        r = ratings.get(fid) or {}
        dl = int(r.get("downloads") or 0) if isinstance(r, dict) else 0
        up = int(r.get("up") or 0) if isinstance(r, dict) else 0
        down = int(r.get("down") or 0) if isinstance(r, dict) else 0
        wilson = float(r.get("wilson") or 0) if isinstance(r, dict) else 0.0

        seed_dir = entry.get("seed_dir") or entry.get("name", "")
        files, has_license = list_seed_files(seed_dir)
        pkg_path = os.path.join(PACKAGES_DIR, f"{safe_slug(entry.get('name', ''))}.zip")
        pkg_kb = round(os.path.getsize(pkg_path) / 1024, 1) if os.path.isfile(pkg_path) else 0

        font_file = entry.get("font_file") or (files[0]["name"] if files else "")
        preview_url = ""
        if seed_dir and font_file:
            preview_url = "/seed_fonts/" + urllib.parse.quote(seed_dir) + "/" + urllib.parse.quote(font_file)

        item["downloads"] = dl
        item["likes"] = max(0, up - down)
        item["up"] = up
        item["down"] = down
        item["wilson"] = wilson
        item["files"] = files
        item["file_count"] = len(files)
        item["has_license"] = has_license
        item["package_kb"] = pkg_kb
        item["preview_url"] = preview_url

        total_downloads += dl
        if dl <= 5:
            low_performing += 1
        items.append(item)

    return items, {"totalDownloads": total_downloads, "lowPerformingCount": low_performing}


def run_script(script, on_line=None):
    """Runs a Python script, passing each output line to on_line as it arrives."""
    proc = subprocess.Popen(
        [sys.executable, "-u", script],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    lines = []
    for line in proc.stdout:
        lines.append(line)
        if on_line:
            on_line(line)
    return proc.wait(), "".join(lines)


def run_build_and_verify():
    total = len(load_manifest())
    done = 0

    def track(line):
        nonlocal done
        m = re.match(r"Processing: (.+) \(ID: ", line)
        if m:
            set_progress(f"Building {m.group(1)} ({done + 1} of {total})", done, total)
            done += 1
        elif line.startswith("Created previews/"):
            set_progress("Writing catalog files...", total, total)

    set_progress("Starting build...", 0, total)
    code, build_log = run_script(BUILD_SCRIPT, track)
    if code != 0:
        return False, f"build_fonts.py failed:\n{build_log}"

    set_progress("Verifying catalog...", total, total)
    code, verify_log = run_script(VERIFY_SCRIPT)
    if code != 0:
        return False, f"verify_fonts_catalog.py failed:\n{verify_log}"

    return True, (build_log + "\n" + verify_log).strip()


def run_git_sync(message=None):
    ok, log = run_build_and_verify()
    if not ok:
        return False, log

    commit_msg = (message or "").strip() or f"Update font catalog via Fonts Studio ({datetime.now().strftime('%Y-%m-%d %H:%M')})"
    cmds = [
        ["git", "add", "-A"],
        ["git", "commit", "-m", commit_msg],
        ["git", "push"],
    ]
    outputs = [log]
    set_progress("Committing and pushing to GitHub...")
    for cmd in cmds:
        res = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
        outputs.append(f"$ {' '.join(cmd)}\n{res.stdout}{res.stderr}".strip())
        if res.returncode != 0:
            if cmd[1] == "commit" and "nothing to commit" in (res.stdout + res.stderr).lower():
                continue
            return False, "\n\n".join(outputs)
    return True, "\n\n".join(outputs)


def pick_regular_font_file(filenames):
    fonts = [f for f in filenames if f.lower().endswith((".ttf", ".otf"))]
    if not fonts:
        return ""
    for f in fonts:
        if "regular" in f.lower():
            return f
    for f in fonts:
        low = f.lower()
        if "italic" not in low and "bold" not in low and "oblique" not in low:
            return f
    return sorted(fonts)[0]


def save_uploaded_files(target_dir, uploaded_files):
    """Save base64-encoded files ({name, content_b64}) or extract zip archives into target_dir."""
    os.makedirs(target_dir, exist_ok=True)
    saved = []
    for fobj in uploaded_files or []:
        fname = os.path.basename(fobj.get("name", ""))
        b64 = fobj.get("content_b64", "")
        if not fname or not b64:
            continue
        if "," in b64:
            b64 = b64.split(",", 1)[1]
        raw = base64.b64decode(b64)
        low = fname.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(BytesIO(raw)) as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    base = os.path.basename(member.filename)
                    blow = base.lower()
                    if blow.endswith((".ttf", ".otf")) or any(k in blow for k in ("ofl", "license", "copying")):
                        with open(os.path.join(target_dir, base), "wb") as out:
                            out.write(zf.read(member))
                        saved.append(base)
        elif low.endswith((".ttf", ".otf")) or any(k in low for k in ("ofl", "license", "copying", ".txt")):
            with open(os.path.join(target_dir, fname), "wb") as out:
                out.write(raw)
            saved.append(fname)
    return saved


import base64


class FontStudioHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/progress":
            self.send_json(200, dict(_progress))
            return

        if path == "/api/fonts":
            force = qs.get("force_ratings", ["0"])[0] == "1"
            manifest = load_manifest()
            items, stats = enrich_fonts(manifest, force_ratings=force)
            self.send_json(200, {"fonts": items, "stats": stats})
            return

        if path == "/api/backups":
            files = sorted(
                [f for f in os.listdir(BACKUPS_DIR) if f.startswith("fonts_manifest_") and f.endswith(".json")],
                reverse=True,
            )
            backups = []
            for f in files:
                fp = os.path.join(BACKUPS_DIR, f)
                backups.append({
                    "name": f,
                    "size_kb": round(os.path.getsize(fp) / 1024, 1),
                    "mtime": int(os.path.getmtime(fp)),
                })
            self.send_json(200, {"backups": backups})
            return

        if path.startswith("/seed_fonts/"):
            rel = urllib.parse.unquote(path[len("/seed_fonts/"):]).lstrip("/")
            full = os.path.normpath(os.path.join(SEED_FONTS_DIR, rel))
            if not full.startswith(os.path.normpath(SEED_FONTS_DIR)) or not os.path.isfile(full):
                self.send_error(404)
                return
            ext = os.path.splitext(full)[1].lower()
            ctype = "font/ttf" if ext == ".ttf" else ("font/otf" if ext == ".otf" else "application/octet-stream")
            with open(full, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        # Serve static studio UI
        if path == "/" or path == "":
            path = "/index.html"
        rel = path.lstrip("/")
        full = os.path.normpath(os.path.join(STUDIO_DIR, rel))
        if not full.startswith(os.path.normpath(STUDIO_DIR)) or not os.path.isfile(full):
            self.send_error(404)
            return
        ext = os.path.splitext(full)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
        }.get(ext, "application/octet-stream")
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def run_exclusive(self, handler):
        with _write_lock:
            set_progress("Saving...")
            try:
                handler()
            finally:
                set_progress()

    def do_POST(self):
        self.run_exclusive(self.handle_post)

    def do_PUT(self):
        self.run_exclusive(self.handle_put)

    def do_DELETE(self):
        self.run_exclusive(self.handle_delete)

    def handle_post(self):
        path = urllib.parse.urlparse(self.path).path

        if path == "/api/build":
            ok, log = run_build_and_verify()
            self.send_json(200 if ok else 500, {"ok": ok, "log": log})
            return

        if path == "/api/sync":
            body = self.read_json_body()
            ok, log = run_git_sync(body.get("message"))
            self.send_json(200 if ok else 500, {"ok": ok, "log": log})
            return

        if path == "/api/backups/restore":
            body = self.read_json_body()
            bname = os.path.basename(body.get("name", ""))
            src = os.path.join(BACKUPS_DIR, bname)
            if not os.path.isfile(src):
                self.send_json(404, {"error": "Backup not found"})
                return
            create_backup()
            shutil.copy2(src, MANIFEST_JSON)
            ok, log = run_build_and_verify()
            self.send_json(200 if ok else 500, {"ok": ok, "log": log})
            return

        if path == "/api/fonts/bulk":
            body = self.read_json_body()
            manifest = load_manifest()
            count, error = apply_bulk_update(manifest, body)
            if error:
                self.send_json(400, {"error": error})
                return
            save_manifest(manifest)
            ok, log = run_build_and_verify()
            self.send_json(200 if ok else 500, {"ok": ok, "updated": count, "log": log})
            return

        if path == "/api/fonts":
            body = self.read_json_body()
            name = (body.get("name") or "").strip()
            if not name:
                self.send_json(400, {"error": "Font name is required"})
                return

            manifest = load_manifest()
            if any(f.get("name", "").lower() == name.lower() for f in manifest):
                self.send_json(409, {"error": f"Font '{name}' already exists"})
                return

            seed_dir = (body.get("seed_dir") or name).strip()
            target_dir = os.path.join(SEED_FONTS_DIR, seed_dir)
            saved = save_uploaded_files(target_dir, body.get("files"))
            existing_files, _ = list_seed_files(seed_dir)
            if not existing_files:
                self.send_json(400, {"error": "Please upload at least one .ttf, .otf, or .zip font file"})
                return

            font_file = (body.get("font_file") or "").strip() or pick_regular_font_file([f["name"] for f in existing_files])
            next_id = max([int(f.get("id") or 900100) for f in manifest] + [900100]) + 1

            new_entry = {
                "id": next_id,
                "name": name,
                "font_family": (body.get("font_family") or name).strip(),
                "font_file": font_file,
                "author": (body.get("author") or "Open Source Community").strip(),
                "owner": (body.get("owner") or "community").strip(),
                "description": (body.get("description") or "").strip(),
                "category": (body.get("category") or "Serif").strip(),
                "categories": unique_categories([(body.get("category") or "Serif")], body.get("categories")),
                "license": (body.get("license") or "SIL Open Font License").strip(),
                "license_url": (body.get("license_url") or "https://openfontlicense.org").strip(),
                "source_url": (body.get("source_url") or "").strip(),
                "seed_dir": seed_dir,
            }
            manifest.append(new_entry)
            save_manifest(manifest)

            ok, log = run_build_and_verify()
            self.send_json(200 if ok else 500, {"ok": ok, "font": new_entry, "log": log, "saved": saved})
            return

        self.send_error(404)

    def handle_put(self):
        path = urllib.parse.urlparse(self.path).path
        m = re.match(r"^/api/fonts/(\d+)$", path)
        if not m:
            self.send_error(404)
            return

        fid = int(m.group(1))
        body = self.read_json_body()
        manifest = load_manifest()
        idx = next((i for i, f in enumerate(manifest) if int(f.get("id") or 0) == fid), None)
        if idx is None:
            self.send_json(404, {"error": "Font not found"})
            return

        entry = dict(manifest[idx])
        seed_dir = entry.get("seed_dir") or entry.get("name", "")
        target_dir = os.path.join(SEED_FONTS_DIR, seed_dir)
        if body.get("files"):
            save_uploaded_files(target_dir, body.get("files"))

        for field in ("name", "font_family", "font_file", "author", "owner", "description", "category", "license", "license_url", "source_url"):
            if field in body and body[field] is not None:
                entry[field] = str(body[field]).strip()

        if "category" in body or "categories" in body:
            entry["category"] = entry.get("category") or "Serif"
            extra = body["categories"] if "categories" in body else entry.get("categories")
            entry["categories"] = unique_categories([entry["category"]], extra)

        manifest[idx] = entry
        save_manifest(manifest)
        ok, log = run_build_and_verify()
        self.send_json(200 if ok else 500, {"ok": ok, "font": entry, "log": log})

    def handle_delete(self):
        path = urllib.parse.urlparse(self.path).path
        m = re.match(r"^/api/fonts/(\d+)$", path)
        if not m:
            self.send_error(404)
            return

        fid = int(m.group(1))
        manifest = load_manifest()
        idx = next((i for i, f in enumerate(manifest) if int(f.get("id") or 0) == fid), None)
        if idx is None:
            self.send_json(404, {"error": "Font not found"})
            return

        removed = manifest.pop(idx)
        save_manifest(manifest)

        seed_dir = removed.get("seed_dir") or removed.get("name", "")
        if seed_dir:
            shutil.rmtree(os.path.join(SEED_FONTS_DIR, seed_dir), ignore_errors=True)
        pkg_file = os.path.join(PACKAGES_DIR, f"{safe_slug(removed.get('name', ''))}.zip")
        if os.path.isfile(pkg_file):
            os.remove(pkg_file)
        prev_dir = os.path.join(PREVIEWS_DIR, removed.get("name", ""))
        if os.path.isdir(prev_dir):
            shutil.rmtree(prev_dir, ignore_errors=True)

        ok, log = run_build_and_verify()
        self.send_json(200 if ok else 500, {"ok": ok, "removed": removed, "log": log})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), FontStudioHandler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Storefront Fonts Studio running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Fonts Studio.")
        server.server_close()


if __name__ == "__main__":
    main()
