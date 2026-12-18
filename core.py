#!/usr/bin/env python3
# ============================================================
# Group Files Pro - core engine (shared by GUI and CLI)
# ============================================================
# Based on the unified tool (scrape + download + stats), with:
# - SQLite state (resume / retry-failed / report) instead of txt logs
# - Legacy completed.txt / failed.txt migration
# - Filtering + title cleaning at scrape time
# - Login / checkpoint / missing-file detection, backoff, screenshots
# - SHA-256 duplicate-content detection
# - Organised output folders (extension / level) + CSV report
# - Auto-detected Brave / Chrome / Edge, config file, CLI + menu
#
# Interactive menu (same workflow as before):
#   python main.py
# CLI:
#   python main.py scrape
#   python main.py download --ext pdf,rar --limit 20
#   python main.py retry --limit 20
#   python main.py stats
#   python main.py report
# ============================================================

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import logging
import os
import random
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

try:
    from playwright.async_api import async_playwright
except ImportError:  # stats / report / tests still work without Playwright
    async_playwright = None

ALLOWED_EXTENSIONS = {".pdf", ".rar", ".xlsx", ".xls", ".docx", ".zip", ".pptx", ".doc"}
TRACKING_PARAMS = {"fbclid", "ref", "__tn__", "__cft__"}
EXT_RE = re.compile(
    r"(\.(?:pdf|rar|xlsx|xls|docx|doc|zip|pptx))\b", re.IGNORECASE
)

LEVEL_PATTERNS = [
    ("المستوى الأول", r"(المستوى\s*(الأول|الاول|1|١)|الفرقة\s*(الأولى|الاولى|الأولي)|أولى|اولى)"),
    ("المستوى الثاني", r"(المستوى\s*(الثاني|2|٢)|الفرقة\s*(الثانية|التانية)|ثانية|تانية)"),
    ("المستوى الثالث", r"(المستوى\s*(الثالث|3|٣)|الفرقة\s*(الثالثة|التالتة)|ثالثة|تالتة)"),
    ("المستوى الرابع", r"(المستوى\s*(الرابع|4|٤)|الفرقة\s*(الرابعة)|رابعة)"),
    ("المستوى الخامس", r"(المستوى\s*(الخامس|5|٥)|الفرقة\s*(الخامسة)|خامسة)"),
]


# ------------------------------------------------------------------ config
@dataclass
class Config:
    csv_file: Path = Path("file_links.csv")
    output: Path = Path("downloads")
    profile: Path = Path("brave_profile")
    db_file: Path = Path("state.db")
    browser_path: str | None = None  # None = auto-detect, "" = bundled Chromium
    headless: bool = False
    batch_size: int = 5
    batch_pause: float = 10.0
    page_wait_ms: int = 2500
    max_retries: int = 2
    scroll_delay_ms: int = 1200
    max_scrolls: int = 60
    no_new_links_limit: int = 3
    min_delay: float = 1.0   # random pause between files (seconds)
    max_delay: float = 3.0
    organize: bool = True

    @classmethod
    def load(cls, config_path: Path | None = None) -> "Config":
        cfg = cls()
        path = config_path or Path("config.json")
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, value in data.items():
                if not hasattr(cfg, key):
                    logging.warning("Unknown config key ignored: %s", key)
                    continue
                if key in {"csv_file", "output", "profile", "db_file"}:
                    value = Path(value)
                setattr(cfg, key, value)
        return cfg


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("downloader.log", encoding="utf-8"),
        ],
    )


log = logging.getLogger("fb-files")


# ----------------------------------------------------------------- helpers
def clean_url(url: str) -> str:
    """Strip Facebook tracking params, keep everything else intact."""
    url = (url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    keep = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k not in TRACKING_PARAMS and not k.startswith("__cft__")
    ]
    return urlunparse(parsed._replace(query=urlencode(keep), fragment=""))


def clean_title(title: str) -> str:
    """'file.pdf · إصدار ١' -> 'file.pdf'; normalises whitespace."""
    title = re.sub(r"\s+", " ", (title or "")).strip()
    match = EXT_RE.search(title)
    if match:
        title = title[: match.end(1)].strip()
    return title


def title_extension(title: str) -> str:
    match = EXT_RE.search(title or "")
    return match.group(1).lower() if match else Path(title or "").suffix.lower()


def clean_filename(name: str) -> str:
    name = clean_title(name)
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    return name.strip(" .") or "download.pdf"


def detect_level(title: str) -> str:
    for label, pattern in LEVEL_PATTERNS:
        if re.search(pattern, title or ""):
            return label
    return "غير مصنف"


CATEGORY_PATTERNS = [
    ("قوائم وأكواد", r"(قائم|كشف|أكواد|اكواد|أرقام الجلوس|ارقام الجلوس|لجان)"),
    ("جداول وامتحانات", r"(جدول|مواعيد|امتحان|ميد ?ترم|فاينل|تخلفات)"),
    ("نتائج", r"(نتيج|نتائج|تقديرات)"),
    ("محاضرات وملخصات", r"(محاضر|ملخص|مذكر|شرح|مراجعة|بنك أسئلة|اسئلة)"),
    ("لوائح وقرارات", r"(لائح|لائحة|قرار|تعليمات|شروط)"),
    ("كتب ومراجع", r"(كتاب|مرجع|دليل)"),
]


def detect_category(title: str) -> str:
    """Local smart classification from the file title (no external AI)."""
    for label, pattern in CATEGORY_PATTERNS:
        if re.search(pattern, title or ""):
            return label
    return "عام"


def unique_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    filename = clean_filename(filename)
    path = directory / filename
    if not path.suffix:
        path = path.with_suffix(".pdf")
    counter = 1
    while path.exists():
        path = directory / f"{path.stem}_{counter}{path.suffix}"
        counter += 1
    return path


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def filter_posts(rows, ext_filter=None):
    """Permalink + supported extension + de-duplicated, titles cleaned."""
    posts, seen = [], set()
    for row in rows:
        title = clean_title(row.get("Title") or "")
        url = clean_url(row.get("URL") or "")
        if "/permalink/" not in url or "/user/" in url or "/members/" in url:
            continue
        ext = title_extension(title)
        if ext not in ALLOWED_EXTENSIONS:
            continue
        if ext_filter and ext not in ext_filter:
            continue
        if url in seen:
            continue
        seen.add(url)
        posts.append({"Title": title, "URL": url, "Ext": ext})
    return posts


def parse_ext_filter(text: str | None):
    if not text or text.strip().lower() in {"all", "الكل"}:
        return None
    exts = set()
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        exts.add(part.lower() if part.startswith(".") else f".{part.lower()}")
    unknown = exts - ALLOWED_EXTENSIONS
    if unknown:
        raise SystemExit(f"Unsupported extension(s): {', '.join(sorted(unknown))}")
    return exts


def find_browser(configured: str | None) -> str | None:
    """Configured path > Brave/Chrome/Edge on this OS > bundled Chromium."""
    if configured == "":
        return None
    if configured:
        if Path(configured).exists():
            return configured
        log.warning("Configured browser not found: %s (auto-detecting)", configured)
    candidates = [
        # Windows
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        # macOS
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        # Linux
        "/usr/bin/brave-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge",
    ]
    # Per-user Windows installs
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates += [
            str(Path(local) / "BraveSoftware/Brave-Browser/Application/brave.exe"),
            str(Path(local) / "Google/Chrome/Application/chrome.exe"),
        ]
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    log.warning("No Brave/Chrome/Edge found; using Playwright's bundled Chromium.")
    return None


# ------------------------------------------------------------------- state
class State:
    """SQLite-backed item state: the single source of truth for v3."""

    def __init__(self, db_file: Path):
        self.conn = sqlite3.connect(db_file)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                url TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                ext TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                size INTEGER,
                sha256 TEXT,
                local_path TEXT,
                error TEXT,
                updated_at TEXT
            )
            """
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        self.conn.commit()

    def close(self):
        self.conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def upsert_many(self, posts) -> None:
        self.conn.executemany(
            """
            INSERT INTO items (url, title, ext, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET title=excluded.title, ext=excluded.ext
            """,
            [(p["URL"], p["Title"], p["Ext"], self._now()) for p in posts],
        )
        self.conn.commit()

    def migrate_legacy(self, done_file=Path("completed.txt"),
                       failed_file=Path("failed.txt")) -> None:
        """One-time import of the old txt logs, if they are still around."""
        already = self.conn.execute(
            "SELECT value FROM meta WHERE key='legacy_migrated'"
        ).fetchone()
        if already:
            return
        if done_file.exists():
            urls = [clean_url(u) for u in
                    done_file.read_text(encoding="utf-8").splitlines() if u.strip()]
            self.conn.executemany(
                "UPDATE items SET status='completed', updated_at=? WHERE url=?",
                [(self._now(), u) for u in urls],
            )
            log.info("Migrated %d completed URL(s) from %s", len(urls), done_file)
        if failed_file.exists():
            urls = [clean_url(line) for line in
                    failed_file.read_text(encoding="utf-8").splitlines()
                    if line.startswith("http")]
            self.conn.executemany(
                """UPDATE items SET status='failed', updated_at=?
                   WHERE url=? AND status != 'completed'""",
                [(self._now(), u) for u in urls],
            )
            log.info("Migrated %d failed URL(s) from %s", len(urls), failed_file)
        self.conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('legacy_migrated', ?)",
            (self._now(),),
        )
        self.conn.commit()

    def select(self, statuses, ext_filter=None, limit=None):
        query = f"SELECT * FROM items WHERE status IN ({','.join('?' * len(statuses))})"
        params = list(statuses)
        if ext_filter:
            query += f" AND ext IN ({','.join('?' * len(ext_filter))})"
            params += sorted(ext_filter)
        query += " ORDER BY title"
        if limit:
            query += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self.conn.execute(query, params)]

    def mark(self, url, status, **fields) -> None:
        fields["status"] = status
        fields["updated_at"] = self._now()
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(
            f"UPDATE items SET {assignments} WHERE url=?",
            [*fields.values(), url],
        )
        self.conn.commit()

    def bump_attempt(self, url) -> None:
        self.conn.execute(
            "UPDATE items SET attempts=attempts+1, updated_at=? WHERE url=?",
            (self._now(), url),
        )
        self.conn.commit()

    def find_by_hash(self, digest: str, exclude_url: str):
        row = self.conn.execute(
            """SELECT * FROM items WHERE sha256=? AND status='completed'
               AND url != ? AND local_path IS NOT NULL LIMIT 1""",
            (digest, exclude_url),
        ).fetchone()
        if row and Path(row["local_path"]).exists():
            return dict(row)
        return None

    def all_items(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM items ORDER BY title")]

    def counts(self) -> dict:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM items GROUP BY status"
        ).fetchall()
        result = {"pending": 0, "completed": 0, "failed": 0}
        result.update({r["status"]: r["n"] for r in rows})
        result["total"] = sum(result.values())
        return result

    def export_report(self, report_file: Path = Path("report.csv")) -> Path:
        rows = self.conn.execute(
            "SELECT * FROM items ORDER BY status, title"
        ).fetchall()
        with open(report_file, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Title", "URL", "Ext", "Status", "Attempts",
                             "SizeBytes", "SHA256", "LocalPath", "Error", "UpdatedAt"])
            for r in rows:
                writer.writerow([r["title"], r["url"], r["ext"], r["status"],
                                 r["attempts"], r["size"], r["sha256"],
                                 r["local_path"], r["error"], r["updated_at"]])
        return report_file


def load_csv_into_state(cfg: Config, state: State) -> int:
    if not cfg.csv_file.exists():
        log.error("%s not found. Run scrape first, or copy your CSV next to main.py.",
                  cfg.csv_file)
        return 0
    with open(cfg.csv_file, encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    posts = filter_posts(rows)
    state.upsert_many(posts)
    state.migrate_legacy()
    log.info("CSV: %d rows -> %d eligible file(s)", len(rows), len(posts))
    return len(posts)


# ------------------------------------------------------------------ scrape
async def scrape_links(browser, cfg: Config, state: State, wait_for_user=None) -> None:
    log.info("=== بدء جمع الروابط ===")
    page = browser.pages[0] if browser.pages else await browser.new_page()
    await page.goto("https://www.facebook.com/")
    log.info("سجّل دخولك في فيسبوك، وافتح الجروب ثم تبويب Files.")
    if wait_for_user is not None:
        await wait_for_user()
    else:
        input("بعد فتح صفحة الملفات اضغط Enter هنا...")

    collected: dict[str, dict] = {}
    no_new = 0
    for i in range(cfg.max_scrolls):
        links = await page.locator("a[href]").evaluate_all(
            """els => els.map(a => ({
                title: (a.innerText || a.getAttribute('aria-label') || '').trim(),
                url: a.href
            }))"""
        )
        # Filter at the source: only real file permalinks enter the CSV.
        fresh = filter_posts(
            [{"Title": item["title"], "URL": item["url"]} for item in links]
        )
        new_found = 0
        for post in fresh:
            if post["URL"] not in collected:
                collected[post["URL"]] = post
                new_found += 1
        log.info("Scroll %d: total=%d new=%d", i + 1, len(collected), new_found)
        if new_found == 0:
            no_new += 1
            if no_new >= cfg.no_new_links_limit:
                log.info("وصلنا لنهاية الصفحة ✅")
                break
        else:
            no_new = 0
        await page.mouse.wheel(0, 1800)
        await page.wait_for_timeout(cfg.scroll_delay_ms)

    with open(cfg.csv_file, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Title", "URL"])
        for post in collected.values():
            writer.writerow([post["Title"], post["URL"]])
    state.upsert_many(list(collected.values()))
    log.info("✅ تم جمع %d رابط ملف في %s", len(collected), cfg.csv_file)


# ---------------------------------------------------------------- download
class DownloadProblem(Exception):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


async def check_page_state(page) -> None:
    url = page.url.lower()
    if "/login" in url or "checkpoint" in url:
        raise DownloadProblem(
            "Facebook is asking for login/checkpoint. "
            "Log in manually in the browser profile, then run retry.",
            retryable=False,
        )
    try:
        text = (await page.locator("body").inner_text(timeout=3000)).lower()
    except Exception:
        return
    if "this content isn't available" in text or "المحتوى غير متاح" in text:
        raise DownloadProblem("Post/file is no longer available.", retryable=False)


def target_directory(cfg: Config, item) -> Path:
    if not cfg.organize:
        return cfg.output
    return (cfg.output / item["ext"].lstrip(".")
            / detect_level(item["title"]) / detect_category(item["title"]))


async def download_one(browser, cfg: Config, state: State, item) -> bool:
    url, title = item["url"], item["title"]
    for attempt in range(1, cfg.max_retries + 1):
        page = None
        state.bump_attempt(url)
        try:
            page = await browser.new_page()
            log.info("📄 %s [%d/%d]", title, attempt, cfg.max_retries)
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(cfg.page_wait_ms)
            await check_page_state(page)

            link = page.locator('a[href*="/download/"]').first
            try:
                await link.wait_for(state="visible", timeout=20_000)
            except Exception as exc:
                raise DownloadProblem(
                    "Download link not found (post layout changed, "
                    "file removed, or login required)."
                ) from exc

            async with page.expect_download(timeout=120_000) as event:
                await link.click()
            download = await event.value
            failure = await download.failure()
            if failure:
                raise DownloadProblem(f"Download failed: {failure}")

            filename = download.suggested_filename or title
            target = unique_path(target_directory(cfg, item), filename)
            await download.save_as(target)
            if not target.exists() or target.stat().st_size == 0:
                target.unlink(missing_ok=True)
                raise DownloadProblem("Downloaded file is empty.")

            digest = sha256_of(target)
            duplicate = state.find_by_hash(digest, exclude_url=url)
            if duplicate:
                target.unlink(missing_ok=True)
                state.mark(url, "completed", size=duplicate["size"], sha256=digest,
                           local_path=duplicate["local_path"],
                           error="duplicate content of an earlier file")
                log.info("♻️ Duplicate content, kept existing: %s",
                         duplicate["local_path"])
                return True

            state.mark(url, "completed", size=target.stat().st_size,
                       sha256=digest, local_path=str(target), error=None)
            log.info("✅ %s (%s bytes)", target, f"{target.stat().st_size:,}")
            return True

        except DownloadProblem as problem:
            log.warning("⚠️ %s", problem)
            if not problem.retryable or attempt == cfg.max_retries:
                await save_screenshot(page, title)
                state.mark(url, "failed", error=str(problem))
                return False
        except Exception as exc:  # network, timeout, browser hiccup...
            log.warning("⚠️ ERROR: %s", str(exc)[:200])
            if attempt == cfg.max_retries:
                await save_screenshot(page, title)
                state.mark(url, "failed", error=str(exc)[:500])
                return False
        finally:
            if page:
                try:
                    await page.close()
                except Exception:
                    pass
        # Exponential backoff with jitter between retries.
        await asyncio.sleep(min(30, 2 ** attempt) + random.uniform(0, 1))
    return False


async def save_screenshot(page, title: str) -> None:
    if page is None:
        return
    try:
        folder = Path("screenshots")
        folder.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^\w]+", "_", clean_filename(title))[:60]
        await page.screenshot(path=str(folder / f"{stamp}_{slug}.png"))
    except Exception:
        pass


async def run_downloads(browser, cfg: Config, state: State,
                        ext_filter=None, limit=None, retry_failed=False,
                        items=None, progress=None, should_stop=None) -> None:
    load_csv_into_state(cfg, state)
    if items is not None:
        queue = items[:limit] if limit else items
    else:
        statuses = ["failed"] if retry_failed else ["pending"]
        queue = state.select(statuses, ext_filter=ext_filter, limit=limit)
    counts = state.counts()
    log.info("📊 total=%d completed=%d failed=%d pending=%d | this run=%d",
             counts["total"], counts["completed"], counts["failed"],
             counts["pending"], len(queue))
    if not queue:
        log.info("✅ لا يوجد شيء لتحميله في هذه الحالة.")
        return

    ok = fail = batch = 0
    for index, item in enumerate(queue, 1):
        if should_stop is not None and should_stop():
            log.info("⏹️ تم الإيقاف. الحالة محفوظة وتقدر تكمل بعدين.")
            break
        log.info("[%d/%d] %.0f%%", index, len(queue), index / len(queue) * 100)
        success = await download_one(browser, cfg, state, item)
        if success:
            ok += 1
        else:
            fail += 1
        if progress is not None:
            progress(index, len(queue), item, success)
        batch += 1
        if index < len(queue):
            if batch >= cfg.batch_size:
                log.info("⏸️ استراحة %.0fs (نجاح=%d فشل=%d)", cfg.batch_pause, ok, fail)
                await asyncio.sleep(cfg.batch_pause)
                batch = 0
            else:
                await asyncio.sleep(random.uniform(cfg.min_delay, cfg.max_delay))
    log.info("📈 النتيجة: نجاح=%d | فشل=%d", ok, fail)
    log.info("Report: %s", state.export_report())


# -------------------------------------------------------------------- main
async def with_browser(cfg: Config, coro_factory) -> None:
    if async_playwright is None:
        raise SystemExit(
            "Playwright is not installed. Run:\n"
            "  pip install -r requirements.txt\n"
            "  playwright install chromium"
        )
    cfg.output.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(cfg.profile),
            executable_path=find_browser(cfg.browser_path),
            headless=cfg.headless,
            accept_downloads=True,
        )
        try:
            await coro_factory(browser)
        finally:
            await browser.close()


def print_stats(cfg: Config, state: State) -> None:
    load_csv_into_state(cfg, state)
    counts = state.counts()
    print(f"\n📄 إجمالي مؤهل: {counts['total']}")
    print(f"✅ مكتمل: {counts['completed']}")
    print(f"❌ فاشل: {counts['failed']}")
    print(f"⏳ متبقي: {counts['pending']}")


def ask_ext_filter():
    print("\nاختر نوع الملفات:")
    print("  1) PDF فقط")
    print("  2) RAR فقط")
    print("  3) PDF + RAR")
    print("  4) الكل")
    choice = input("اختيارك [4]: ").strip() or "4"
    return {"1": {".pdf"}, "2": {".rar"}, "3": {".pdf", ".rar"}}.get(choice)


async def interactive_menu(cfg: Config, state: State) -> None:
    print("=" * 50)
    print("  Facebook Files Downloader v3")
    print("=" * 50)
    print("  1) تسجيل الدخول + سحب الروابط")
    print("  2) تحميل الملفات")
    print("  3) إعادة محاولة الفاشل")
    print("  4) عرض الإحصائيات")
    print("  5) تصدير تقرير CSV")
    print("  0) خروج")
    choice = input("\nاختيارك: ").strip()

    if choice == "0":
        return
    if choice == "4":
        print_stats(cfg, state)
    elif choice == "5":
        load_csv_into_state(cfg, state)
        print(f"✅ {state.export_report()}")
    elif choice == "1":
        await with_browser(cfg, lambda b: scrape_links(b, cfg, state))
    elif choice in {"2", "3"}:
        ext_filter = ask_ext_filter() if choice == "2" else None
        await with_browser(
            cfg,
            lambda b: run_downloads(b, cfg, state, ext_filter=ext_filter,
                                    retry_failed=(choice == "3")),
        )
    else:
        print("اختيار غير صحيح")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Facebook Group Files Downloader v3 (no command = menu)")
    parser.add_argument("command", nargs="?",
                        choices=["scrape", "download", "retry", "stats", "report"])
    parser.add_argument("--ext", help="e.g. pdf  or  pdf,rar  (default: all)")
    parser.add_argument("--limit", type=int, help="max files this run")
    parser.add_argument("--csv", type=Path, help="links CSV (default file_links.csv)")
    parser.add_argument("--output", type=Path, help="downloads folder")
    parser.add_argument("--db", type=Path, help="state DB (default state.db)")
    parser.add_argument("--config", type=Path, help="config.json path")
    parser.add_argument("--browser", help="browser executable path ('' = bundled Chromium)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--no-organize", action="store_true",
                        help="put everything directly in the output folder")
    return parser


async def amain() -> None:
    setup_logging()
    args = build_parser().parse_args()
    cfg = Config.load(args.config)
    if args.csv:
        cfg.csv_file = args.csv
    if args.output:
        cfg.output = args.output
    if args.db:
        cfg.db_file = args.db
    if args.browser is not None:
        cfg.browser_path = args.browser
    if args.headless:
        cfg.headless = True
    if args.no_organize:
        cfg.organize = False

    state = State(cfg.db_file)
    try:
        if args.command is None:
            await interactive_menu(cfg, state)
        elif args.command == "scrape":
            await with_browser(cfg, lambda b: scrape_links(b, cfg, state))
        elif args.command in {"download", "retry"}:
            ext_filter = parse_ext_filter(args.ext)
            await with_browser(
                cfg,
                lambda b: run_downloads(
                    b, cfg, state, ext_filter=ext_filter, limit=args.limit,
                    retry_failed=(args.command == "retry")),
            )
        elif args.command == "stats":
            print_stats(cfg, state)
        elif args.command == "report":
            load_csv_into_state(cfg, state)
            print(f"✅ {state.export_report()}")
    except KeyboardInterrupt:
        log.info("⏹️ تم الإيقاف يدوياً. الحالة محفوظة، شغّل تاني وهيكمل من مكانه.")
    finally:
        state.close()


if __name__ == "__main__":
    asyncio.run(amain())
