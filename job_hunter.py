#!/usr/bin/env python3
"""
Job Hunter v3 — Global 24/7 Discovery · Direct Apply Links Only · Cloud-Ready
Zero external pip dependencies (Python 3.9+ standard library).

JOB SOURCES (all free, no login required):
  RemoteOK · Remotive · Arbeitnow · Himalayas · Jobicy · Working Nomads
  We Work Remotely (RSS) · The Muse API · Otta (startup jobs) · YC Jobs
  Firecrawl /v2/search (India + global queries) · Career pages from rules.json

POST SOURCES (Founder / Recruiter / TA only — no personal login ever):
  HN Who's Hiring (Algolia API) · Reddit public feeds · LinkedIn/X via
  Firecrawl search (site: operator — no session cookies)

DIRECT-LINK GUARANTEE:
  Every job stored has either a direct company ATS URL (Greenhouse/Lever/Ashby/
  Workable/etc.) or a company career-page URL.  Aggregator-only links are
  discarded (no remoteok.com/N, remotive.com/N stored as the apply URL).

CONTINUOUS LOOP:
  Scans every 30 min inside `--serve` mode.  When hosted on Fly.io / Railway /
  Render the loop runs 24/7 even when your laptop is off.
"""

import argparse
import email.utils
import hashlib
import html as htmllib
import json
import os
import re
import sqlite3
import sys
import ssl
import threading
import unicodedata
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:                                            # extra public job systems (SmartRecruiters, Workable, Oracle, Eightfold, ...)
    import extra_sources as xs
except Exception as _xs_exc:                    # never let an optional source module break a scan
    print(f"[!] extra_sources not loaded: {_xs_exc}")
    xs = None

# ─────────────────────────── SSL fix ────────────────────────────────────────
def _setup_ssl() -> None:
    """python.org builds on macOS ship WITHOUT CA certificates, so every HTTPS call
    fails with CERTIFICATE_VERIFY_FAILED. Point Python at a real CA bundle."""
    cands = [os.environ.get("SSL_CERT_FILE")]
    try:
        import certifi  # type: ignore
        cands.append(certifi.where())
    except Exception:
        pass
    cands += ["/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt",
              "/opt/homebrew/etc/ca-certificates/cert.pem"]
    for c in cands:
        if c and Path(c).exists():
            ctx = ssl.create_default_context(cafile=c)
            ssl._create_default_https_context = lambda ctx=ctx: ctx  # type: ignore
            return


_setup_ssl()


def _load_dotenv() -> None:
    """Tiny .env reader (keys such as APIFY_TOKEN / FIRECRAWL_API_KEY live in the git-ignored .env file)."""
    f = Path(__file__).resolve().parent / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# ─────────────────────────── config & env ───────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
DB_PATH   = Path(os.environ.get("DB_PATH",   str(BASE_DIR / "jobs.db")))
RULES_PATH = BASE_DIR / "rules.json"

FIRECRAWL_URL      = os.environ.get("FIRECRAWL_API_URL", "http://localhost:3002").rstrip("/")
FIRECRAWL_API_KEY  = os.environ.get("FIRECRAWL_API_KEY", "")   # set for cloud Firecrawl
# /v2/search is cloud-only: with a key, search goes to Firecrawl cloud while page scraping stays on the free local server
FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev" if FIRECRAWL_API_KEY else FIRECRAWL_URL
GEMINI_API_KEY  = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL    = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

# Cloud: set HOST=0.0.0.0 and PORT=8080 via env
SERVE_HOST = os.environ.get("HOST", "127.0.0.1")
SERVE_PORT = int(os.environ.get("PORT", "8080"))

SCAN_INTERVAL   = int(os.environ.get("SCAN_INTERVAL_MINUTES", "30")) * 60   # default 30 min
BOOT_SCAN_BELOW = int(os.environ.get("BOOT_SCAN_BELOW", "20"))              # scan on startup if < N jobs

# Known aggregator domains — apply URLs landing here are REJECTED (no value to user)
AGGREGATOR_HOSTS: frozenset[str] = frozenset({
    "remoteok.com", "remotive.com", "arbeitnow.com", "himalayas.app", "web3.career", "cryptocurrencyjobs.co", "cryptojobslist.com",
    "jobicy.com", "workingnomads.com", "weworkremotely.com", "4dayweek.io",
    "wellfound.com", "angel.co", "linkedin.com", "indeed.com",
    "glassdoor.com", "monster.com", "naukri.com", "simplyhired.com",
    "ziprecruiter.com", "dice.com", "themuse.com", "otta.com",
    "startup.jobs", "jobs.ycombinator.com", "workatastartup.com",
    "justhireme.ai", "cutshort.io", "instahyre.com", "backdoor.app", "foundit.in",
    "shine.com", "timesjobs.com", "jooble.org", "talent.com", "careerjet.com",
    "jobrapido.com", "whatjobs.com", "flexjobs.com", "remote.co", "builtin.com",
    "dailyremote.com", "jobgether.com", "nodesk.co", "remoteok.io", "levels.fyi",
    "hirist.tech", "hirist.com", "iimjobs.com", "apna.co", "internshala.com",
    "freshersworld.com", "jobsora.com", "learn4good.com", "jobtensor.com", "careerbuilder.com",
    "adzuna.in", "adzuna.com", "neuvoo.com", "snagajob.com", "lensa.com", "jobleads.com",
    "wellfound.com", "weworkremotely.com", "workingnomads.com", "remoteworker.co",
    "huntyourtribe.com", "urbanodx.com", "matcha.fm", "jsgurujobs.com", "torre.ai", "torre.co",
    "jobsinthewild.tal.club", "tal.club", "joblelo.online", "remotive.io", "arbeitnow.nl", "linkedin.com",
    "jobs.workable.com", "lnkd.in", "glassdoor.co.in", "glassdoor.com", "jobs.polymer.co", "arc.dev", "uplers.com", "remote100k.com",
    "turing.com", "bit.ly", "simplify.jobs", "justremote.co", "builtin.com", "remote.co", "dailyremote.com", "remoteleaf.com",
})

# Non-job hosts that show up as links on job pages — never an apply link
JUNK_LINK_HOSTS: frozenset[str] = frozenset({
    "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "google.com",
    "apple.com", "play.google.com", "github.com", "medium.com", "t.me", "wa.me",
    "cloudflare.com", "w3.org", "schema.org", "mailto", "tiktok.com", "reddit.com",
})

# Well-known ATS / company career domains — always direct apply
ATS_HOSTS: frozenset[str] = frozenset({
    "boards.greenhouse.io", "job-boards.greenhouse.io",
    "jobs.lever.co", "apply.lever.co",
    "jobs.ashbyhq.com",
    "apply.workable.com",
    "jobs.smartrecruiters.com", "careers.smartrecruiters.com",
    "app.bamboohr.com", "keka.com", "zohorecruit.in", "zohorecruit.com",
    "recruitee.com",
    "breezy.hr",
    "jobs.gem.com",
    "app.trinethire.com",
    "hire.withgoogle.com",
    "jobs.jobvite.com",
    "icims.com",
    "taleo.net",
    "myworkdayjobs.com",
    "greenhouse.io",
})

POSTER_ROLE_KEYWORDS = [
    "founder", "co-founder", "cofounder", "ceo", "cto", "cpo", "coo",
    "vp engineering", "vp of engineering", "head of engineering",
    "head of talent", "hiring manager", "recruiter", "talent acquisition",
    "talent partner", "hr", "people ops", "technical recruiter",
    "engineering manager",
]

# ─────────────────────────── DB helpers ─────────────────────────────────────

def load_rules() -> dict:
    with open(RULES_PATH, "r", encoding="utf-8") as f:
        rules = json.load(f)
    extra = [c.strip() for c in os.environ.get("EXCLUDE_COMPANIES", "").split(",") if c.strip()]   # keeps private choices out of a public repo
    if extra:
        rules["excluded_companies"] = sorted(set(rules.get("excluded_companies", [])) | set(extra))
    return rules


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=120)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            job_hash              TEXT UNIQUE NOT NULL,
            company               TEXT NOT NULL,
            title                 TEXT NOT NULL,
            direct_apply_url      TEXT NOT NULL,
            discovery_source      TEXT DEFAULT '',
            role_category         TEXT DEFAULT 'Full Stack',
            location              TEXT DEFAULT '',
            remote_eligible_india INTEGER DEFAULT 1,
            experience_req        TEXT DEFAULT '',
            salary                TEXT DEFAULT '',
            posted_date           TEXT DEFAULT '',
            match_score           INTEGER DEFAULT 0,
            match_reason          TEXT DEFAULT '',
            founder_name          TEXT DEFAULT '',
            founder_linkedin      TEXT DEFAULT '',
            founder_email         TEXT DEFAULT '',
            hiring_post_url       TEXT DEFAULT '',
            status                TEXT DEFAULT 'new',
            notes                 TEXT DEFAULT '',
            created_at            TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS posts (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            post_hash    TEXT UNIQUE NOT NULL,
            source       TEXT NOT NULL,
            poster_name  TEXT DEFAULT '',
            poster_role  TEXT DEFAULT '',
            poster_url   TEXT DEFAULT '',
            post_url     TEXT NOT NULL,
            post_text    TEXT DEFAULT '',
            skills_found TEXT DEFAULT '',
            location     TEXT DEFAULT '',
            posted_at    TEXT DEFAULT '',
            status       TEXT DEFAULT 'new',
            created_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS seen_jobs (
            url        TEXT PRIMARY KEY,
            first_seen TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS rejected_urls (
            url    TEXT PRIMARY KEY,
            reason TEXT DEFAULT '',
            at     TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ats_boards (
            kind     TEXT NOT NULL,
            token    TEXT NOT NULL,
            source   TEXT DEFAULT '',
            failures INTEGER DEFAULT 0,
            added_at TEXT NOT NULL,
            PRIMARY KEY (kind, token)
        );

        CREATE TABLE IF NOT EXISTS discovered_companies (
            key        TEXT PRIMARY KEY,
            name       TEXT NOT NULL,
            website    TEXT DEFAULT '',
            source     TEXT DEFAULT '',
            info       TEXT DEFAULT '{}',
            first_seen TEXT NOT NULL,
            checked_at TEXT DEFAULT '',
            board      TEXT DEFAULT '',
            status     TEXT DEFAULT 'new'
        );

        CREATE TABLE IF NOT EXISTS startups (
            key          TEXT PRIMARY KEY,
            name         TEXT NOT NULL,
            funded_on    TEXT DEFAULT '',
            data         TEXT DEFAULT '{}',
            score        INTEGER DEFAULT 0,
            status       TEXT DEFAULT 'new',
            enriched_at  TEXT DEFAULT '',
            created_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS li_companies (
            slug         TEXT PRIMARY KEY,
            name         TEXT DEFAULT '',
            last_checked TEXT DEFAULT '',
            posts_seen   INTEGER DEFAULT 0,
            hiring_found INTEGER DEFAULT 0,
            failures     INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS board_urls (
            url TEXT PRIMARY KEY, board TEXT, first_seen TEXT
        );
        CREATE TABLE IF NOT EXISTS sheet_resolved (     -- shared job sheets: company + title → company's own posting ('' = none)
            key TEXT PRIMARY KEY, url TEXT, loc TEXT, at TEXT
        );
        CREATE TABLE IF NOT EXISTS gn_seen (            -- Google News items already looked at (decoded once, never re-fetched)
            gid TEXT PRIMARY KEY, url TEXT, at TEXT
        );
        CREATE TABLE IF NOT EXISTS author_posts (       -- rule 8b: every hiring-style post seen per author → job feeds stand out
            akey TEXT NOT NULL, post_url TEXT NOT NULL, hiring INTEGER, at TEXT,
            PRIMARY KEY (akey, post_url)
        );
        CREATE TABLE IF NOT EXISTS li_people_pages (    -- LinkedIn company page id(s) per company → filtered people searches
            ckey TEXT PRIMARY KEY, ids TEXT, size TEXT, slug TEXT, at TEXT
        );
        CREATE TABLE IF NOT EXISTS outreach (           -- cold emails sent / drafted from the dashboard composer
            id INTEGER PRIMARY KEY AUTOINCREMENT, ref_type TEXT, ref_id TEXT, company TEXT, role TEXT, job_link TEXT,
            to_email TEXT, recipient_type TEXT, first_name TEXT, subject TEXT, mode TEXT, at TEXT
        );
        CREATE TABLE IF NOT EXISTS workday_boards (
            host     TEXT NOT NULL,
            tenant   TEXT NOT NULL,
            site     TEXT NOT NULL,
            source   TEXT DEFAULT '',
            failures INTEGER DEFAULT 0,
            PRIMARY KEY (host, tenant, site)
        );

        CREATE TABLE IF NOT EXISTS kv (
            k TEXT PRIMARY KEY,
            v TEXT
        );

        CREATE TABLE IF NOT EXISTS careers_pages (
            url          TEXT PRIMARY KEY,
            source       TEXT DEFAULT '',
            last_checked TEXT
        );

        CREATE TABLE IF NOT EXISTS company_contacts (
            company    TEXT PRIMARY KEY,
            data       TEXT NOT NULL,
            real       INTEGER DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS monid_contacts (
            company    TEXT PRIMARY KEY,
            data       TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS monid_emails (
            url        TEXT PRIMARY KEY,
            data       TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS scan_runs (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at         TEXT NOT NULL,
            finished_at        TEXT,
            jobs_added         INTEGER DEFAULT 0,
            duplicates_skipped INTEGER DEFAULT 0,
            posts_added        INTEGER DEFAULT 0,
            notes              TEXT DEFAULT ''
        );
    """)
    conn.commit()

    # ── Schema migrations: add columns that older DB files may be missing ──
    # Safe to run on every startup — each ALTER is ignored if column exists.
    _migrations = [
        "ALTER TABLE scan_runs ADD COLUMN posts_added INTEGER DEFAULT 0",
        "ALTER TABLE scan_runs ADD COLUMN urls_scanned INTEGER DEFAULT 0",
        "ALTER TABLE jobs      ADD COLUMN notes TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN remote_scope TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN pay_usd TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN prev_urls TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN jd_sig TEXT DEFAULT ''",
        "ALTER TABLE posts     ADD COLUMN location TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN contacts TEXT DEFAULT '[]'",
        "ALTER TABLE jobs      ADD COLUMN link_type TEXT DEFAULT 'direct'",
        "ALTER TABLE jobs      ADD COLUMN board_url TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN link_status TEXT DEFAULT 'active'",
        "ALTER TABLE jobs      ADD COLUMN locked INTEGER DEFAULT 0",
        "ALTER TABLE jobs      ADD COLUMN apply_email TEXT DEFAULT ''",
        "ALTER TABLE jobs      ADD COLUMN checked_at TEXT DEFAULT ''",
        "ALTER TABLE posts     ADD COLUMN dedup_key TEXT DEFAULT ''",
        "ALTER TABLE ats_boards ADD COLUMN last_polled TEXT DEFAULT ''",
        "ALTER TABLE workday_boards ADD COLUMN last_polled TEXT DEFAULT ''",
        "ALTER TABLE posts     ADD COLUMN norm_text TEXT DEFAULT ''",
        "ALTER TABLE posts     ADD COLUMN link_key TEXT DEFAULT ''",
        "ALTER TABLE posts     ADD COLUMN co_key TEXT DEFAULT ''",
    ]
    for sql in _migrations:
        try:
            conn.execute(sql)
            conn.commit()
        except sqlite3.OperationalError:
            pass   # column already exists — that's fine

    _purge_and_migrate(conn)
    conn.close()


def company_hosted_board_page(url: str) -> bool:
    """Board-domain pages that ARE the company's own posting: a role the company posted on Himalayas itself
    (kept when no other company link exists), and Workable-hosted pages of the company's Workable posting."""
    u = (url or "").lower()
    return bool(re.match(r"https?://jobs\.workable\.com/view/", u) or re.match(r"https?://(?:www\.)?himalayas\.app/companies/[^/]+/jobs/", u)
                or re.match(r"https?://(?:www\.)?wellfound\.com/jobs/\d+", u))


def _purge_and_migrate(conn: sqlite3.Connection) -> None:
    """Re-key old rows by exact apply URL, drop rows that break the rules, backfill seen_jobs."""
    rows = conn.execute("SELECT id, company, title, direct_apply_url, job_hash FROM jobs").fetchall()
    for r in rows:
        url = r["direct_apply_url"]
        if looks_like_listing(url):
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            continue
        if is_aggregator(url) and not company_hosted_board_page(url):   # board-only rows are re-vetted (direct link / e-mail) or removed
            conn.execute("UPDATE jobs SET link_type='board' WHERE id=? AND link_type!='email'", (r["id"],))
        nu = norm_url(url)
        h = make_hash(nu)
        if h != r["job_hash"]:
            try:
                conn.execute("UPDATE jobs SET job_hash=? WHERE id=?", (h, r["id"]))
            except sqlite3.IntegrityError:
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                continue
        conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (nu, now_utc()))
    seen_keys: set[str] = set()
    for r in conn.execute("SELECT id, post_text, status, dedup_key FROM posts ORDER BY id").fetchall():
        k = r["dedup_key"] or post_dedup_key(dict(r))
        if k and k in seen_keys and r["status"] == "new":
            conn.execute("DELETE FROM posts WHERE id=?", (r["id"],))
            continue
        seen_keys.add(k)
        conn.execute("UPDATE posts SET dedup_key=?, norm_text=? WHERE id=?", (k, " ".join(_post_words(r["post_text"])), r["id"]))
    for r in conn.execute("SELECT url FROM seen_jobs").fetchall():
        conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (norm_url(r["url"]), now_utc()))
    conn.commit()


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_hash(*parts: str) -> str:
    key = "|".join(p.strip().lower() for p in parts)
    return hashlib.sha256(key.encode()).hexdigest()[:24]


# ─────────────────────────── URL resolution ─────────────────────────────────

def _netloc(url: str) -> str:
    h = urllib.parse.urlparse((url or "").lower()).netloc.split("@")[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


_TRACKING_PARAMS = {"ref", "source", "src", "gh_src", "lever-source", "lever-origin", "lever-via", "utm_source", "utm_medium",
                    "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "trk", "trackingid", "referrer", "refid"}


def norm_url(url: str) -> str:
    """Canonical form of an apply URL, used for exact-URL dedup (rule 12)."""
    try:
        p = urllib.parse.urlparse((url or "").strip())
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
             if k.lower() not in _TRACKING_PARAMS]
        host = _netloc(url)
        path = p.path.rstrip("/") or "/"
        if host in ("jobs.lever.co", "jobs.ashbyhq.com", "boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"):
            path = re.sub(r"/(apply|application)$", "", path).lower() if host != "boards.greenhouse.io" else re.sub(r"/(apply|application)$", "", path)
            host = host.replace("job-boards.eu.", "boards.").replace("job-boards.", "boards.")
        return urllib.parse.urlunparse(("https", host, path, "", urllib.parse.urlencode(sorted(q)), ""))
    except Exception:
        return (url or "").strip()


_LISTING_PATH = re.compile(
    r"^/((categories|category|tags?|search|companies|company|roles?|locations?)(/[^/]+)?"
    r"|remote-jobs|jobs|careers|open-positions|openings|positions|vacancies)/?$", re.I)


def looks_like_listing(url: str) -> bool:
    """True for category / search / company-index pages (not one specific opening)."""
    p = urllib.parse.urlparse(url or "")
    path = p.path or "/"
    if path in ("", "/"):
        return True
    if "gh_jid" in p.query:
        return False                                          # company-hosted Greenhouse posting
    host = _netloc(url)
    segs = [x for x in path.split("/") if x]
    ab = ats_board_from_url(url)
    if ab:
        if ab[0] == "zoho":
            return len(segs) < 3                              # /jobs/Careers/<id>/<title> is the posting
        if ab[0] == "keka":
            return "jobdetails" not in segs
        return len(segs) < 2                                  # board root, not a posting
    if host == "apply.workable.com":
        return len(segs) < 3                                  # /slug/j/<id> is the posting
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com", "ats.rippling.com", "jobs.gem.com"):
        return len(segs) < 2 or (host == "ats.rippling.com" and len(segs) < 3)
    if host.endswith((".bamboohr.com", ".applytojob.com")) and len(segs) < 2:
        return True
    return bool(_LISTING_PATH.search(path)) or bool(re.search(r"/(?:jobs|careers|positions|openings|open-positions|join-us|join-the-team)/?$", path, re.I))


def looks_like_job_page(url: str) -> bool:
    if looks_like_listing(url) or is_aggregator(url):
        return False
    segs = [x for x in urllib.parse.urlparse(url).path.split("/") if x]
    return len(segs) >= 2 or "gh_jid" in url or "jobid" in url.lower()


def is_aggregator(url: str) -> bool:
    h = _netloc(url)
    return h in AGGREGATOR_HOSTS or any(h.endswith("." + a) for a in AGGREGATOR_HOSTS)


def is_ats(url: str) -> bool:
    h = _netloc(url)
    return h in ATS_HOSTS or any(h.endswith("." + a) for a in ATS_HOSTS)


def follow_redirect(url: str, timeout: int = 10) -> str:
    """Follow HTTP redirects and return the final URL."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.url
    except Exception:
        return url


def best_apply_url(
    platform_url: str,
    api_direct: str = "",
    page_links: list[str] | None = None,
) -> str | None:
    """
    Return the best direct apply URL, or None if we can only resolve to an aggregator.

    Priority:
      1. api_direct (explicit field like apply_url / applicationLink from API) if not aggregator
      2. platform_url itself if not aggregator
      3. Follow redirect on platform_url
      4. Follow redirect on api_direct
      5. Scan page_links for ATS / career-page URLs
    """
    page_links = page_links or []

    def _ok(u: str) -> bool:
        return bool(u) and not is_aggregator(u)

    # 1
    if _ok(api_direct):
        return api_direct
    # 2
    if _ok(platform_url):
        return platform_url
    # 3
    r3 = follow_redirect(platform_url)
    if _ok(r3):
        return r3
    # 4
    if api_direct:
        r4 = follow_redirect(api_direct)
        if _ok(r4):
            return r4
    # 5 — look for ATS or career links in the page (scrape the aggregator page ourselves
    #     with Firecrawl if the caller didn't already; capped per scan)
    if not page_links and platform_url and _take_scrape_budget():
        sc = fc_scrape(platform_url)
        page_links = [l for l in (sc.get("links") or []) if isinstance(l, str)] if isinstance(sc, dict) else []
    cleaned = [l for l in page_links if isinstance(l, str) and l.startswith("http")
               and not is_aggregator(l) and _netloc(l) not in JUNK_LINK_HOSTS
               and not any(_netloc(l).endswith("." + j) for j in JUNK_LINK_HOSTS)]
    for link in cleaned:                       # known ATS hosts first
        if is_ats(link) and not looks_like_listing(link):
            return link
    for link in cleaned:                       # then links that say "apply"
        if re.search(r"/apply\b|apply[-_]?now|/applications?/new", link.lower()) and not looks_like_listing(link):
            return link
    # 6 — give up (aggregator-only / locked page → job is dropped, never shown as a third-party link)
    return None


_SCRAPE_BUDGET = {"left": 80}
_SCRAPE_LOCK = threading.Lock()


def _take_scrape_budget() -> bool:
    with _SCRAPE_LOCK:
        if _SCRAPE_BUDGET["left"] <= 0:
            return False
        _SCRAPE_BUDGET["left"] -= 1
        return True


# ─────────────────────────── HTTP helpers ───────────────────────────────────

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobHunterBot/3.0; +personal-automation)"}

# ── Firecrawl availability cache ─────────────────────────────────────────────
_FC_OK: bool | None = None   # None = not yet tested

def _fc_available() -> bool:
    """Return True if Firecrawl server (local or cloud) is reachable."""
    global _FC_OK
    if _FC_OK is not None:
        return _FC_OK
    # Cloud Firecrawl: if API key is set, assume cloud URL is reachable
    if FIRECRAWL_API_KEY:
        _FC_OK = True
        print("[firecrawl] using cloud Firecrawl API")
        return True
    # Local Firecrawl: quick health check
    try:
        req = urllib.request.Request(
            f"{FIRECRAWL_URL}/health",
            headers={"User-Agent": "JobHunterBot/3.0"},
        )
        with urllib.request.urlopen(req, timeout=3):
            _FC_OK = True
            print("[firecrawl] local server is reachable")
            return True
    except Exception:
        _FC_OK = False
        print("[firecrawl] not reachable — Firecrawl-dependent sources will be skipped")
        return False


def _fc_headers() -> dict:
    """Return headers for Firecrawl requests (adds Bearer token for cloud)."""
    h = {"Content-Type": "application/json", "User-Agent": "JobHunterBot/3.0"}
    if FIRECRAWL_API_KEY:
        h["Authorization"] = f"Bearer {FIRECRAWL_API_KEY}"
    return h


def http_get(url: str, timeout: int = 20, quiet: bool = False) -> dict | list:
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        if not quiet:
            print(f"  [GET ✗] {url[:80]} → {e}")
        return {}


def http_get_text(url: str, timeout: int = 20, quiet: bool = False, limit: int = 1_500_000) -> str:
    hdr = {"User-Agent": BROWSER_UA, "Accept": "text/html,*/*", "Accept-Language": "en-US,en;q=0.9"} if quiet else _HEADERS
    req = urllib.request.Request(url, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _decoded(r.read(limit), r.headers.get("Content-Encoding", ""))
    except Exception as e:
        if not quiet:
            print(f"  [GET-text ✗] {url[:80]} → {e}")
        return ""


def _decoded(raw: bytes, enc: str = "") -> str:
    """Body bytes → text, unpacking a compressed reply (user, 2026-12-12: amazon.jobs answers gzip even when not asked;
    the packed bytes were read as 30 000 characters of 'JD'). Unknown packing → '' rather than garbage."""
    import gzip, zlib
    enc = (enc or "").lower()
    try:
        if raw[:2] == b"\x1f\x8b" or "gzip" in enc:
            raw = gzip.decompress(raw)
        elif "deflate" in enc:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS) if raw[:1] != b"x" else zlib.decompress(raw)
        elif "br" in enc:
            try:
                import brotli
                raw = brotli.decompress(raw)
            except ImportError:
                return ""
    except Exception:
        pass
    txt = raw.decode("utf-8", errors="replace")
    return "" if txt[:2000].count("\ufffd") > 50 else txt


def http_post(url: str, payload: dict, timeout: int = 45, extra_headers: dict | None = None) -> dict:
    data = json.dumps(payload).encode()
    headers = {**_HEADERS, "Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print(f"  [POST ✗] {url[:80]} → {e}")
        return {}


# ─────────────────────────── Firecrawl helpers ──────────────────────────────

def fc_scrape(url: str) -> dict:
    if not _fc_available():
        return {}
    r = http_post(f"{FIRECRAWL_URL}/v2/scrape",
                  {"url": url, "formats": ["markdown", "links"]},
                  timeout=60, extra_headers=_fc_headers())
    return r.get("data", r)


_SEARCH_OK: bool | None = None


def _raw_post(url: str, payload: dict, timeout: int = 60) -> dict:
    """POST that also returns the JSON body of HTTP errors (Firecrawl sends useful ones)."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=_fc_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": str(e)}


def fc_search_available() -> bool:
    """Firecrawl /v2/search is cloud-only. Without FIRECRAWL_API_KEY the local server refuses it."""
    global _SEARCH_OK
    if _SEARCH_OK is not None:
        return _SEARCH_OK
    if not _fc_available():
        _SEARCH_OK = False
        return False
    r = _raw_post(f"{FIRECRAWL_SEARCH_URL}/v2/search", {"query": "software engineer jobs", "limit": 1}, timeout=30)
    _SEARCH_OK = bool(r.get("success", True)) and r.get("code") != "CLOUD_ONLY" and "data" in r
    if not _SEARCH_OK:
        print("[firecrawl] search is unavailable (local Firecrawl is cloud-only for /v2/search). "
              "Set FIRECRAWL_API_KEY to enable search-based sources + real contact lookup.")
    return _SEARCH_OK


def fc_search(query: str, limit: int = 10) -> list[dict]:
    if not fc_search_available():
        return []
    r = _raw_post(f"{FIRECRAWL_SEARCH_URL}/v2/search",
                  {"query": query, "limit": limit,
                   "scrapeOptions": {"formats": ["markdown", "links"]}})
    data = r.get("data", []) or []
    if isinstance(data, dict):                       # v2 groups results by type
        data = data.get("web", []) or []
    return data


def fc_map(url: str, limit: int = 50) -> list[str]:
    if not _fc_available():
        return []
    r = http_post(f"{FIRECRAWL_URL}/v2/map", {"url": url, "limit": limit},
                  extra_headers=_fc_headers())
    links = r.get("links") or r.get("data", {}).get("links") or []
    return [u for u in links if isinstance(u, str)]


# ─────────────────────────── filter engine ──────────────────────────────────
#
#  Two stages:
#   1. passes_hard_filters()  – cheap TITLE/COMPANY pre-filter used by collectors.
#                               It never looks for a stack (titles lie) – it only drops
#                               obvious non-matches so we don't fetch thousands of pages.
#   2. analyze_jd()           – runs on the FULL job description text fetched from the
#                               direct apply page (or ATS API). All real decisions
#                               (experience, stack, location, salary, staffing) live here.

def days_ago(dt_str: str) -> int | None:
    if not dt_str:
        return None
    clean = str(dt_str).strip()[:19].rstrip("Z").replace("T", " ")
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            d = datetime.strptime(clean[:n], fmt)
            return (datetime.now(timezone.utc).replace(tzinfo=None) - d).days
        except ValueError:
            continue
    return None


@lru_cache(maxsize=2048)
def _term_re(term: str) -> "re.Pattern[str]":
    """Word-boundary-ish matcher that also works for terms like 'c#', '.net', 'node.js'."""
    return re.compile(r"(?<![a-z0-9+#])" + re.escape(term.lower()) + r"(?![a-z0-9+#])")


def _has(term: str, text: str) -> bool:
    return bool(_term_re(term).search(text))


def _hits(terms: list[str], text: str) -> list[str]:
    return [t for t in terms if _has(t, text)]


def _occurrences(terms: list[str], text: str) -> int:
    return sum(len(_term_re(t).findall(text)) for t in terms)


def stack_hits(text: str, rules: dict) -> list[str]:
    """Core JS-family terms found in text (used for posts + scoring). ANY one is enough."""
    return _hits(rules.get("stack", {}).get("core", []), text.lower())


_ROLE_WORDS = re.compile(
    r"\b(software|developer|programmer|full[\s-]?stack|front[\s-]?end|back[\s-]?end|mern|sde|swe|"
    r"react|node(?:\.?js)?|javascript|typescript|next\.?js|python|fastapi|web|product engineer|founding engineer|"
    r"application engineer|ui engineer|api engineer|platform engineer|"
    r"(?:software|product|founding|full[\s-]?stack) builder)\b", re.I)    # judged on the JD's stack

# AI / ML engineering roles are not yours (user, 2026-12-05: "I use AI … with tools like Claude, Codex, OpenAI … I'm not
# an AI engineer who does AI, ML"). A web role that calls an LLM API is fine; a role built on an AI stack is not.
_AI_TITLE = re.compile(
    r"\b(?:gen(?:erative)?[\s-]?ai|a\.?i\.?|llm|ml|ai\s*/\s*ml|ml\s*/\s*ai|agentic(?:[\s-]ai)?|ai[\s-]agents?|conversational ai|nlp)"
    r"(?![\s-]+(?:native|first|powered|assisted|enabled|augmented|driven))[\s-]+(?:[a-z.+]+[\s-]+){0,2}?(?:engineer|developer|specialist|scientist|architect|researcher)\b|"
    r"\b(?:engineer|developer)\b[^|,]{0,12}[\s(\-–,]+(?:gen(?:erative)?[\s-]?ai|ai\s*/\s*ml|llm|ml|agentic ai)\b(?![\s-]+(?:tools|assisted|native))|"
    r"prompt engineer|llm engineering|\bai agents?\b|machine learning|\bmlops\b|\brag\b|\blangchain\b|\blanggraph\b|"
    r"\bgen(?:erative)?[\s-]?ai\b|\bagentic\b|\bai\s*(?:&|and)\s*(?:backend|rpa|ml|data)\b|\bai engineering\b|[-–]\s*agents?\s*$", re.I)
# frameworks that make a JD an AI-engineering job on their own (the user named LangChain / LangGraph)
_AI_FRAMEWORK = re.compile(r"lang[\s-]?chain|lang[\s-]?graph|lang[\s-]?smith|lang[\s-]?fuse|llama[\s-]?index|crew[\s-]?ai|\bautogen\b|"
                           r"\bhaystack\b|\bdspy\b|semantic kernel|\bpydantic[\s-]?ai\b|openai agents sdk|\bmastra\b", re.I)
# ML-stack terms: two or more different ones = the job is building AI/ML, not using it
_AI_STACK = re.compile(r"pytorch|tensorflow|\bkeras\b|hugging[\s-]?face|scikit[\s-]?learn|\bsklearn\b|fine[\s-]?tun|\bmlops\b|"
                       r"\brag\b|retrieval[\s-]augmented|vector (?:db|database|store|search)s?|\bpinecone\b|\bweaviate\b|\bqdrant\b|"
                       r"\bmilvus\b|chroma ?db|\bfaiss\b|pgvector|\bembeddings?\b|model training|train(?:ing)? (?:ml |llm )?models|"
                       r"prompt engineering|\bvllm\b|\bollama\b", re.I)          # skills, not domain words a company blurb uses


_AGENT_ROLE = re.compile(r"\bagentic\b|\bai[\s-]agents?\b|\bagent (?:platform|framework|runtime|infrastructure)\b|orchestrat", re.I)
_WEB_ROLE_TITLE = re.compile(r"full[\s-]?stack|front[\s-]?end|back[\s-]?end|\bweb\b|react(?![\s-]?native)|\bnode|"
                             r"javascript|typescript|next\.?js|\bmern\b|\bui\b|fast[\s-]?api|\bapi\b", re.I)


def ai_engineering_reason(title: str, body: str) -> str:
    """Why a role is AI / ML engineering rather than web development ('' when it isn't)."""
    # Agent-building / orchestration roles are out even when titled "Backend" (user, 2026-12-10: Ericsson "Agentic Backend
    # Engineer - Orchestration" is "not even related to my domain"). Full-stack / frontend titles stay (rule below).
    m = _AGENT_ROLE.search(title or "")
    if m and not re.search(r"full[\s-]?stack|front[\s-]?end", title or "", re.I):
        return f"agentic / orchestration role (title: '{m.group(0).strip()}')"
    # Full-stack / frontend / backend roles that build AI features ARE yours (user, 2026-12-06: "FullStack AI engineer
    # is my domain"): only pure AI / ML engineer roles are out. The usual stack check still applies to them.
    if _WEB_ROLE_TITLE.search(title or ""):
        return ""
    m = _AI_TITLE.search(title or "")
    if m:
        return f"AI / ML engineering role (title: '{m.group(0).strip()}')"
    m = _AI_FRAMEWORK.search(body or "")
    if m:
        return f"AI-engineering stack in the JD ({m.group(0).strip()})"
    found = []
    for m in _AI_STACK.finditer(body or ""):
        k = re.sub(r"[\s-]+", " ", m.group(0).lower().strip())
        k = {"retrieval augmented": "rag", "embedding": "embeddings"}.get(k, k)
        if k not in found:
            found.append(k)
    if len(found) >= 2:
        return f"AI / ML-engineering JD ({', '.join(found[:3])})"
    return ""

# Titles that are clearly a different discipline. (Stack is NOT checked on titles.)
_NEGATIVE_TITLE = [
    # niche platforms / non-software roles that slipped through (2026-11-29 audit)
    "siebel", "pl/sql", "plsql", "avaloq", "uv developer", "universe developer", "nc programmer", "cnc",
    "test specialist", "tester", "software test", "spark developer", "pyspark", "big data", "integration developer",
    "data scientist", "data analyst", "devops", "sre", "site reliability",
    "machine learning", "ml engineer", "quality assurance", "test engineer",
    "security engineer", "sales", "solutions engineer", "support engineer", "customer",
    "embedded", "firmware", "hardware", "mechanical", "civil", "electrical", "network engineer",
    "designer", "recruiter", "marketing",
    "product manager", "project manager", "account", "business analyst", "technical writer",
    "dba", "database administrator", "mainframe", "servicenow", "qa", "project engineer",
    "quality", "growth", "gtm", "interviewer", "ecosystem", "infrastructure", "technical services",
    "wordpress", "hubspot", "seo", "automotive", "vehicle", "solar", "creative", "annotation",
    "trainer", "tutor", "teacher", "instructor", "faculty", "lecturer", "educator", "content", "writer", "reviewer", "freelance",          # contract roles are fine (user, 2026-11-29)
    "systems engineer", "forward deployed", "developer relations", "devrel", "field engineer",
    "integration engineer", "deployment engineer", "solutions", "technical account", "new grad",
    "graduate engineer", "data security", "support", "implementation", "consultant", "architect",
    "in test", "sdet", "test automation", "ci engineer", "android", "ios", "flutter", "solidity", "developer advocate",
    "customer success", "support engineer", "sales engineer", "solutions engineer",
    "power bi", "bi developer", "tableau", "etl", "data warehouse", "datawarehouse", "dwh", "qlik", "business intelligence",
    "informatica", "snowflake developer", "mainframe", "cobol", "oracle apps", "peoplesoft",
    "liferay", "aem", "adobe experience manager", "snaplogic", "vermilion", "axiom", "kdb", "qlik", "qliksense",
    "sharepoint", "power apps", "powerapps", "openwrt", "data engineer", "developer success", "uat", "oracle programmer",
    "snowflake", "sitecore", "dynamics 365", "pega", "appian", "outsystems", "mulesoft", "servicenow developer",
]
_SOFT_NEG = {"customer", "marketing", "growth", "content", "creative", "solutions", "implementation", "consultant", "support",
             "account", "quality", "ecosystem", "technical services", "freelance", "reviewer",
             "writer", "trainer", "tutor", "architect", "integration engineer", "deployment engineer", "field engineer"}


_OFF_DISCIPLINE = re.compile(r"\bdata\b|analytics|scien(?:ce|tist)|react[\s-]?native|\bmobile\b|"
                             r"\bsecurity\b|reliab|\bplatform engineer|release engineer|cloud ?ops|cloud operations|power platform|"
                             r"\btesting\b|\btest\b|\bqa\b|\bml\b|machine learning|\bdevops\b|\bsre\b|\bgeospatial\b|"
                             r"\bpigment\b|anaplan|financial planning|\bfp&a\b|\berp\b|netsuite|servicenow|\bsql server\b", re.I)
_ADMIN_TITLE = re.compile(r"administrator|\bsysadmin\b|\badmin\b|it support|helpdesk|help desk|\bit systems\b", re.I)
_WEB_TITLE = re.compile(r"full[\s-]?stack|front[\s-]?end|\bweb\b|react(?![\s-]?native)|\bnode|javascript|typescript|next\.?js|\bmern\b", re.I)


def title_relevant(title: str, combined: str = "", rules: dict | None = None) -> bool:
    return bool(_ROLE_WORDS.search(title or ""))


def is_staffing_company(company: str, rules: dict) -> str | None:
    c = (company or "").lower()
    for pat in rules.get("staffing_filter", {}).get("company_name_patterns", []):
        if pat.lower() in c:
            return pat
    for name in rules.get("staffing_filter", {}).get("company_names", []):      # well-known staffing firms by name
        if _has(name.lower(), c):
            return name
    return None


def employer_exclusion(company: str, url: str, rules: dict) -> str | None:
    labels = ((company or "").lower(), _netloc(url), company_identity(company, url))
    for key, names in (
        ("Excluded company", rules.get("excluded_companies", [])),
        ("IT services / consulting employer", rules.get("staffing_filter", {}).get("it_services_excluded", [])),
    ):
        for name in names:
            term = name.lower().strip()
            if term and any(_has(term, label) or _company_key(term) == label for label in labels):
                return f"{key}: {name}"
    if is_staffing_company(company, rules):
        return "Staffing/recruitment agency"
    return None


def is_staffing_text(text: str, rules: dict) -> str | None:
    t = (text or "").lower()
    for ph in rules.get("staffing_filter", {}).get("body_phrases", []):
        if _has(ph.lower(), t):
            return ph
    return None


# a location that offers an India-compatible option (APAC / Asia / India time zone / worldwide) is open to India even
# when other regions are listed beside it
_LOC_OPEN = re.compile(r"\beverywhere\b|\bapac\b|\bapj\b|asia[\s-]?pacific|\basia\b|\bindia\b|world[- ]?wide|\bglobal\b|anywhere(?! in (?!the world))|"
                       r"\binternational(?:ly)?\b|\bearth\b|\bist\b|(?:utc|gmt)\s*\+\s*(?:5(?::30|\.5)?|[6-9])\b|"
                       r"(?:utc|gmt)\s*[-−]\s*\d{1,2}\s*(?:to|-|–)\s*(?:utc|gmt)?\s*\+\s*(?:[6-9]|1[0-2])\b", re.I)
_AMBIG_TOKENS = {"hybrid", "first", "distributed", "async", "remotely", "100%", "based", "team", "job", "jobs", "position",
                 "role", "opportunity", "possible", "option", "optional", "friendly", "allowed", "ok", "available", "only", "in", "office", "on", "site", "onsite", "n", "a", "na", "tbd", "multiple",
                 "locations", "location", "various", "remote", "or", "and", "work", "from", "home", "wfh",
                 "any", "all", "not", "stated", "fully", "100"}

# A remote job with no India place in its location must PROVE it is open worldwide / to India (user rule, 2026-11-28:
# "if it's remote it should be worldwide remote, not restricted to a particular location").
_WORLD_OK = re.compile(
    r"\bworld[- ]?wide\b|anywhere in the world|(?:work|hire|hiring|apply|join us)\s+(?:\w+\s+){0,3}from\s+anywhere\b(?!\s+in\s+(?!the world))|"
    r"globally[- ]distributed|distributed (?:team )?(?:across|around) the (?:world|globe)|(?:across|around) the globe|"
    r"(?:from|in) every corner of the (?:world|globe)|"
    r"any (?:country|time ?zone|timezone)|all time ?zones|location[- ]independent|regardless of (?:your )?location|"
    r"wherever you (?:are|live)|\bindia\b|\bapac\b|asia[- ]pacific|\bist\b|indian standard time|"
    r"(?:global|international)(?:ly)?\s+(?:remote|hiring|candidates|applicants)|remote[- ](?:global|worldwide)", re.I)


def _vague_remote(loc: str) -> bool:
    words = set(re.sub(r"[^a-z0-9]+", " ", (loc or "").lower()).split())
    return not words or words <= _AMBIG_TOKENS


def location_ok(loc: str, rules: dict, jd: str | None = None) -> tuple[bool, str]:
    """Allow-list: India place / worldwide / APAC / plain 'remote' → ok.
    Hybrid / in-office / N/A with no city → ok only if the JD itself mentions India
    (jd=None means 'not read yet' and defers the decision).
    Anything else (Kuwait, Americas, Ontario, Remote-AZ ...) → rejected."""
    l = (loc or "").lower().strip()
    L = rules.get("locations", {})
    if not l:                                    # no location at all: the JD must place it in India or say worldwide
        if jd is None:
            return True, "ok"
        head = jd.lower()[:6000]
        if any(_has(p, head) for p in L.get("india_places", [])) or _WORLD_OK.search(head) or _JD_WORLD.search(jd[:15000]):
            return True, "ok"
        return False, "No location given and the JD never says India or worldwide"
    if _LOC_OPEN.search(l):                      # "Remote – EMEA/APAC", "Americas or APAC", "UTC+5:30", "International"
        return True, "ok"
    has_india = bool(re.search(r"\bindia\b", l)) or bool(re.search(r"(?:^|[,\s(/-])(?:in|ind)\s*\)?$", l)) or any(_has(p, l) for p in L.get("india_places", []))
    if has_india and re.fullmatch(r"[a-z .'-]+,\s*in", l) and not any(_has(p, l) for p in L.get("india_places", [])):
        return False, f"Location not India-eligible: {loc} (Indiana, US)"     # "Carmel, IN" is a US state code
    if any(_has(p, l) for p in L.get("non_india_places", [])) and not re.search(r"\bindia\b", l) and not re.search(r"worldwide|anywhere in the world", l):
        return False, f"Location not India-eligible: {loc}"
    if has_india:
        return True, "ok"
    # whole words: "ist" (India time) must not match "Istanbul", "asia" not "Caucasian", "earth" not "Hearthstone"
    if any(_has(p, l) if re.fullmatch(r"[a-z ]+", p) else p in l for p in L.get("global_ok_phrases", [])) \
            and not re.search(r"anywhere in (?!the world)", l):
        return True, "ok"
    words = set(re.sub(r"[^a-z0-9]+", " ", l).split())
    if words <= _AMBIG_TOKENS:
        if jd is None:
            return True, "ok"                    # decided once the full JD has been read
        head = jd.lower()[:6000]
        if any(_has(p, head) for p in L.get("india_places", [])) or _WORLD_OK.search(head) or _JD_WORLD.search(jd[:15000]) \
                or re.search(r"(?:from|in) every corner of the (?:world|globe)|anywhere in the world", jd[:80000], re.I):
            return True, "ok"
        if "remote" in words:
            return False, f"'{loc}' but the JD never says worldwide or India (country-restricted remote)"
        return False, f"Location '{loc}' unspecified and JD never mentions India"
    return False, f"Location not India-eligible: {loc}"


def target_job_location(location: str, rules: dict, confirmed_remote: str) -> bool:
    cities = rules.get("locations", {}).get("onsite_cities") or []
    return not cities or confirmed_remote in {"india", "apac", "worldwide"} or any(
        _has(city.lower(), (location or "").lower()) for city in cities)


_REGION = r"(?:us|usa|u\.s\.a?\.?|united states|canada|uk|united kingdom|europe|european union|eu|emea|americas|north america|latam|latin america)"
_GEO_RESTRICT = re.compile(
    r"(?:must|should|need to|required to)\s+(?:be\s+)?(?:located|based|reside|residing|live|living)\s+in\s+(?:the\s+)?" + _REGION + r"\b|"
    r"(?:based|located)\s+in\s+(?:the\s+)?" + _REGION + r"\b|"
    r"(?:remote|home[- ]?based)\s*(?:position\s*)?(?:available\s+)?(?:in|within|-|–)\s*(?:the\s+)?" + _REGION + r"\b|"
    r"\b(?:est|pst|cst|cet|edt|pdt)\s+(?:time\s*zone|hours)|" + r"\b(?:us|european|eu|uk|north american)\s+time\s*zones?\b|"
    r"(?:not\s+(?:open|available)\s+to\s+(?:candidates\s+)?(?:in|from)\s+india|excluding\s+india)|"
    r"(?:authori[sz]ed|eligible|authori[sz]ation)\s+to\s+work\s+in\s+(?:the\s+)?" + _REGION + r"\b|"
    r"\b(?:us|u\.s\.)\s+citizen(?:ship)?\b|security\s+clearance|"
    r"remote\s*\(\s*(?:the\s+)?" + _REGION + r"\b|anywhere\s+in\s+(?:the\s+)?" + _REGION + r"\b|" + _REGION + r"\s+only\b|only\s+(?:open\s+to\s+)?(?:candidates\s+)?(?:in|from)\s+(?:the\s+)?" + _REGION + r"\b|"
    r"\b(?:et|ct|pt|mt|eastern|central|pacific|mountain)(?:\s*/\s*(?:et|ct|pt|mt))*\s+time\s*zones?\b", re.I)


# ── Remote tab (user, 2026-12-02): ONLY remote roles a person living in India can take ─────────────────────────
#   worldwide / anywhere · APAC · India-remote. A remote segment naming another country / city never counts, a bare
#   "Remote" needs the JD itself to say worldwide / APAC / India, and any US/EU/time-zone/clearance restriction in the
#   JD (without India) rules it out.
_REM_WORD = re.compile(r"remote|anywhere|work from home|\bwfh\b|distributed|telecommut|world[- ]?wide|\bglobal\b", re.I)
_JD_WORLD = re.compile(
    r"remote[^.\n]{0,40}(?:world[- ]?wide|global(?:ly)?\b|anywhere)|(?:world[- ]?wide|global(?:ly)?|fully distributed)[^.\n]{0,25}remote|"
    r"anywhere in the world|(?:work|hire|hiring|apply|candidates?|join)[^.\n]{0,30}from anywhere\b(?!\s+in\s+(?!the world))|"
    r"from (?:almost|nearly|virtually) (?:any|every) (?:country|where)|countries around the world|globally (?:dispersed|distributed)|"
    r"(?:from|in) any (?:country|time ?zone|timezone)|all time ?zones|location[- ]independent|regardless of (?:your )?location|"
    r"wherever you (?:are|live)|(?:hire|hiring|open to|candidates)[^.\n]{0,30}(?:globally|worldwide|internationally|any country)|"
    r"open to (?:candidates |applicants )?(?:in |from )?(?:all|any) (?:locations?|countries|regions)|"
    r"(?:candidates|applicants|talent|engineers) (?:from|in|across) (?:any|all) (?:countries|locations|regions)|"
    r"team (?:members )?(?:spread |distributed )?(?:in|across|from) (?:over |more than )?\d{2,}\+? countries|"
    r"remote[- ]first[^.\n]{0,40}(?:global|worldwide|anywhere)|work from anywhere", re.I)
_JD_APAC = re.compile(r"remote[^.\n]{0,40}(?:\bapac\b|asia)|(?:\bapac\b|asia[- ]pacific)[^.\n]{0,30}(?:remote|time ?zones?|candidates|based|region)", re.I)
_JD_INDIA = re.compile(r"remote[^.\n]{0,40}\bindia\b|\bindia\b[^.\n]{0,30}remote|(?:based|located|reside|residing|living) in india|"
                       r"india[- ]based|\bist\b|indian standard time|anywhere in india|across india|pan[- ]india", re.I)
_REMOTE_RANK = {"": 0, "india": 1, "apac": 2, "worldwide": 3}


def _scope_token(lo: str) -> str:
    if re.search(r"world[- ]?wide|anywhere(?! in (?!the world))|\beverywhere\b|\bglobal\b|\binternational(?:ly)?\b|\bearth\b", lo):
        return "worldwide"
    if re.search(r"\bapac\b|\bapj\b|asia[\s-]?pacific|\basia\b", lo):
        return "apac"
    if re.search(r"\bindia\b|\bist\b|(?:utc|gmt)\s*\+\s*5(?::30|\.5)?\b", lo):
        return "india"
    if re.search(r"(?:utc|gmt)\s*[-−]\s*\d{1,2}\s*(?:to|-|–)\s*(?:utc|gmt)?\s*\+\s*(?:[6-9]|1[0-2])\b|(?:utc|gmt)\s*\+\s*[6-9]\b", lo):
        return "apac"                                      # a time-zone window that covers India
    return ""


# ── USD-paying roles (user, 2026-12-04): "worldwide" and "USD pay" are separate filters on the Remote tab ──
_USD_AMT = re.compile(r"(?:US\$|\$|\bUSD\s?)\s?(\d{1,3}(?:[,.]\d{3})*(?:\.\d+)?|\d+)\s?(k\b|K\b)?", re.I)
_USD_NOT_PAY = re.compile(r"billion|million|\b(?:bn|mn|m|b)\b|raised|funding|valuation|assets|revenue|\barr\b|backed|series|"
                          r"invest|customers|users|transactions|volume|market|grant|budget|credits?\b|stipend for|reimburs", re.I)
_USD_PAY_CTX = re.compile(r"salary|compensation|\bpay\b|paid|range|\bper\b|/\s?(?:hr|hour|h|year|yr|month|mo|annum)|annual|"
                          r"\bbase\b|\bote\b|month|hourly|rate|\bk\b|package|\bctc\b|earn", re.I)
_USD_WORDS = re.compile(r"paid in (?:usd|us dollars|dollars|usdc|usdt|crypto|stablecoins?)|salary in usd|usd salary|"
                        r"compensat\w+ in usd|payment in usd|\busdc\b|\busdt\b", re.I)
_IN_PLACE = re.compile(r"india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|gurugram|gurgaon|noida|chennai|kolkata|"
                       r"ahmedabad|kochi|jaipur|indore|coimbatore|chandigarh|trivandrum|thiruvananthapuram|\bin\b$", re.I)


_POST_WORLD = re.compile(r"remote\W{0,4}(?:\(\s*)?(?:world[- ]?wide|global(?:ly)?|anywhere|any (?:time ?zone|country|location))|"
                         r"work (?:from )?anywhere|anywhere in the world|fully remote\W{0,3}(?:world[- ]?wide|global)|"
                         r"no geographical restrictions|open to (?:candidates|applicants|people) (?:from )?(?:anywhere|worldwide|all countries)", re.I)
_POST_APAC = re.compile(r"remote\W{0,4}(?:\(\s*)?(?:apac|apj|asia)|(?:apac|asia)\W{0,3}remote", re.I)
_POST_INDIA = re.compile(r"remote\W{0,6}(?:\(\s*)?(?:india|in india|from india|ist\b)|india\W{0,3}(?:\(\s*)?remote|remote[^.\n]{0,40}\bindia\b", re.I)


def post_scope(text: str) -> str:
    """Remote scope of a hiring post (HN / Reddit / X / LinkedIn), from its own words: worldwide | apac | india | ''."""
    t = (text or "")[:4000]
    if _POST_WORLD.search(t) and not (_GEO_RESTRICT.search(t) and not re.search(r"\bindia\b", t, re.I)):
        return "worldwide"
    if _POST_APAC.search(t):
        return "apac"
    if _POST_INDIA.search(t):
        return "india"
    return ""


def usd_stated(salary: str, jd: str) -> bool:
    """True when the posting itself states pay in US dollars (not a funding round / revenue figure)."""
    if re.search(r"\$|usd", salary or "", re.I) and re.search(r"\d", salary or ""):
        return True
    text = jd or ""
    if _USD_WORDS.search(text):
        return True
    for m in _USD_AMT.finditer(text):
        before, after = text[max(0, m.start() - 60):m.start()], text[m.end():m.end() + 40]
        if _USD_NOT_PAY.search(after[:18]) or _USD_NOT_PAY.search(before[-45:]):
            continue
        if _USD_PAY_CTX.search(before + " " + after) or m.group(2):
            return True
    return False


def foreign_employer(url: str) -> bool:
    """The company's own job board lists mostly non-India roles → a foreign company (pays at its home-market level,
    usually in USD for contractors). Judged on its live ATS board; False when unknown."""
    ab = ats_board_from_url(url or "")
    if not ab:
        return False
    try:
        posts = _ats_postings(*ab) or []
    except Exception:
        return False
    locs = [loc for _t, _u, loc in posts if loc]
    if len(locs) < 3:
        return False
    india = sum(1 for loc in locs if _IN_PLACE.search(loc.strip()))
    return india / len(locs) < 0.4


def pay_usd(job: dict, jd: str) -> str:
    """'stated' = the posting names a USD salary · 'foreign' = foreign company (its board is mostly outside India) · ''."""
    if usd_stated(job.get("salary", ""), jd):
        return "stated"
    if foreign_employer(job.get("direct_apply_url", "")):
        return "foreign"
    return ""


_TZ_INDIA = re.compile(r"\b(?:utc|gmt)\s*\+\s*5(?::?30)?\b|\bist\b", re.I)


def remote_board_loc(loc: str) -> str:
    """Remote-only boards (Himalayas, Jobicy, RemoteOK, Remotive, Working Nomads) list just the allowed regions —
    "India", "APAC", "EMEA, APAC", "UTC+5:30". Every role there is remote, so say so; an empty location stays unknown."""
    l = (loc or "").strip()
    if not l:
        return ""
    l = _TZ_INDIA.sub("India", l)
    if not _REM_WORD.search(l):
        parts = [x.strip() for x in re.split(r"\s*[,/;|]\s*", l) if x.strip()]
        if len(parts) > 1 and any(re.fullmatch(r"india|in|ind", x, re.I) for x in parts):
            return "India / Remote"                           # a country list that names India: open to India
        l = " / ".join(parts) + " / Remote"
    return l


def remote_scope(loc: str, jd: str, rules: dict) -> str:
    """'worldwide' | 'apac' | 'india' when the role is remote AND open to someone in India, else ''."""
    l = loc or ""
    if not l or "not stated" in l.lower():
        return ""
    L = rules.get("locations", {})
    segs = [x.strip() for x in re.split(r"\s*(?:/|;|\||·)\s*", l) if x.strip()]

    def india(x: str) -> bool:
        lo = x.lower()
        return bool(re.search(r"\bindia\b|\(\s*in\s*\)", lo)) or any(_has(p, lo) for p in L.get("india_places", []))

    def foreign(x: str) -> bool:
        lo = x.lower()
        if india(x) or re.search(r"world[- ]?wide|anywhere in the world|global(?:ly)? remote|remote[\s,(-]*global", lo):
            return False
        return any(_has(p, lo) for p in L.get("non_india_places", [])) or bool(re.search(r"(?<![a-z])" + _REGION + r"(?![a-z])", lo)) \
            or bool(re.search(r"\(\s*[a-z]{2}\s*\)", lo))                 # "Remote (PL)" style country codes
    # an office / city listed as a work location makes it an office job with a remote option, not a remote role
    # (user, 2026-12-02: Autodesk "Bengaluru - Sunriver / Bengaluru / India - Remote" is NOT remote)
    for x in segs:
        if _REM_WORD.search(x):
            continue
        rest = re.sub(r"\b(?:india|ind|in|apac|apj|asia|asia[\s-]?pacific|emea|americas|world[- ]?wide|global|anywhere|"
                      r"international|earth|and|or|the|of)\b|[^a-z]+", " ", x.lower()).strip()
        if rest:                                            # a city, office or other named place
            return ""
    head = (jd or "")[:15000]                         # hiring-location policy often sits at the very end
    restricted = bool(_GEO_RESTRICT.search(head)) and not _JD_INDIA.search(head)
    best = ""
    for x in segs:
        lo = x.lower()
        rem = _REM_WORD.search(x) or _REM_WORD.search(l)
        pos = _scope_token(lo)                             # an India-compatible option named right here wins
        if rem and pos and not (pos == "worldwide" and restricted):
            if _REMOTE_RANK[pos] > _REMOTE_RANK[best]:
                best = pos
            continue
        if not _REM_WORD.search(x) or foreign(x):
            continue
        india_only = any(india(y) for y in segs) and not any(foreign(y) for y in segs)
        if india(x) or (india_only and not re.search(r"world[- ]?wide|anywhere|\bglobal\b|\bapac\b", lo + " " + l.lower())):
            sc = "india"                                   # "Pune / Remote": remote, tied to an Indian city
        elif restricted:
            sc = ""
        elif re.search(r"world[- ]?wide|anywhere|\bglobal\b|international", lo + " " + l.lower()):
            sc = "worldwide"
        elif re.search(r"\bapac\b|\basia\b", lo):
            sc = "apac"
        elif _JD_WORLD.search(head):                       # bare "Remote": the JD has to say where
            sc = "worldwide"
        elif _JD_APAC.search(head):
            sc = "apac"
        elif _JD_INDIA.search(head):
            sc = "india"
        else:
            sc = ""
        if _REMOTE_RANK[sc] > _REMOTE_RANK[best]:
            best = sc
    return best


# user, 2026-12-16: "I am looking for software engineer roles like full stack, front-end, back-end, and titles where my tech
# stack matches". So the title must SAY it is one — blocking bad words one at a time kept letting new kinds through
# (Algorithm Developer, ServiceNow Developer, RPA Developer, Shopify Developer…).
_TARGET_TITLE = re.compile(
    r"software|(?<![a-z])(?:sde|swe|sdet|mern|mean|ui|web)(?![a-z])|full[\s-]*stack|front[\s-]*end|back[\s-]*end|react|node|"
    r"javascript|typescript|next\.?js|python|fast\s?api|programmer|(?:application|app|api|product|founding)s?[\s-]+(?:developer|engineer|engr)|"
    r"^\W*(?:(?:junior|jr\.?|associate)\s+)?(?:developer|engineer)(?:\s+(?:i{1,2}|[12]))?\W*$", re.I)
_NON_PRODUCT_ROLE = re.compile(
    r"\b(?:infrastructure|practitioner|bpa|business process automation|spring[\s-]*(?:boot|board)|"
    r"model(?:l)?ing and simulation|adobe analytics|devops|site reliability|github actions?|jenkins|smart contracts?)\b", re.I)


def passes_hard_filters(title: str, company: str, url: str, body: str, rules: dict) -> tuple[bool, str]:
    t, u, b = (title or "").lower(), (url or "").lower(), (body or "").lower()

    if reason := employer_exclusion(company, url, rules):
        return False, reason
    for plat in rules.get("excluded_platforms", []):
        if plat.lower() in u:
            return False, f"Excluded platform: {plat}"
    if role := _NON_PRODUCT_ROLE.search(t):
        return False, f"Wrong discipline or stack in title: {role.group(0)}"
    for kw in rules.get("experience", {}).get("reject_title_keywords", []):
        if kw.strip().lower().rstrip(".") in ("senior", "sr"):
            continue                       # "Senior … (3+ years)" qualifies under rule 4: decided on the JD's years
        k = kw.strip().lower().rstrip(".")
        if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", t):
            return False, f"Reject title kw: {kw.strip()}"
    if re.search(r"(?<![a-z0-9])(?:5g|6g|ran|l[123]|embedded|firmware|baseband|modem|vlsi|asic|rtl|chip|silicon|validation)(?![a-z0-9])", t):
        return False, "Telecom / embedded / hardware role (not your target)"     # user, 2026-12-15: "5G RAN L2 … is not even my job"
    if re.search(r"(?<![a-z0-9])systems?[\s-]+(?:software|level)(?![a-z0-9])|(?<![a-z0-9])system engineer", t):
        return False, "System software role (not your target)"              # user, 2026-12-16: "I'm not a system engineer"
    if not _TARGET_TITLE.search(t):
        return False, "Title is not a software / full-stack / front-end / back-end role"   # user, 2026-12-16
    if re.search(r"service[\s-]?now|(?<![a-z0-9])(?:rpa|uipath|robotic process)(?![a-z0-9])|power[\s-]?(?:automate|platform)", t):
        return False, "Tool / low-code role (ServiceNow, RPA, Power Automate), not software development"   # user, 2026-12-16
    if re.search(r"(?<![a-z0-9])automation(?![a-z0-9])", t):      # user, 2026-12-15: no automation-engineer roles of any kind
        return False, "Automation role (not your target)"
    ty = re.search(r"\b(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*(?:\d{1,2}\s*)?(?:years?|yrs?)\b", t)   # "5+Years" / "4-6 yrs" in the title
    if ty and int(ty.group(1)) > rules.get("experience", {}).get("max_min_years", 3):
        return False, f"Title asks for {ty.group(1)}+ years"
    if re.search(r"\b(sde|swe|engineer|developer)\W*(?:3|4|5|iii|iv|v)\b(?!\s*(?:\+|-|–|to\b|years?|yrs?|openings?|positions?|days?|months?))", t):
        return False, "Senior level in title (3+/III+)"
    strong_dev = bool(re.search(r"software (?:engineer|developer)|full[\s-]?stack|front[\s-]?end|back[\s-]?end|\bsde\b|\bswe\b|"
                                r"react|node|javascript|typescript|next\.?js|web developer|mern", t))
    if re.search(r"\bangular\b", t) and not re.search(r"react|node|next\.?js|vue|javascript|typescript|full[\s-]?stack|mern", t):
        return False, "Angular role (not your stack)"
    # Only full-stack / frontend / backend / generic SDE roles (user, 2026-12-02: "not data engineer roles", no React Native)
    off = _OFF_DISCIPLINE.search(t)
    if off and not _WEB_TITLE.search(t):
        return False, f"Not a full-stack / frontend / backend / SDE role ('{off.group(0).strip()}')"
    if _ADMIN_TITLE.search(t):
        return False, "Admin / IT-support role, not development"
    ai = ai_engineering_reason(title, "")
    if ai:
        return False, ai
    if re.search(r"react[\s-]?native", t) and not re.search(r"full[\s-]?stack|front[\s-]?end|\bweb\b|\bnode", t):
        return False, "React Native / mobile role"
    if re.search(r"\banalyst\b", t) and not re.search(r"programmer analyst|developer|engineer|\bsde\b", t):
        return False, "Analyst role, not development"
    for bad in _NEGATIVE_TITLE:
        if bad.strip() in _SOFT_NEG and strong_dev:
            continue
        if _has(bad.strip(), t):
            return False, f"Wrong discipline in title: {bad.strip()}"
    _L = rules.get("locations", {})
    if any(_has(pl, t) for pl in _L.get("non_india_places", [])) and not re.search(r"india|worldwide|global|anywhere|apac", t):
        return False, "Non-India location in title"
    _S = rules.get("stack", {})
    _blk = _hits(_S.get("blocked", []), t)
    if _blk and not _hits(_S.get("core", []), t):
        return False, f"Framework outside your stack in title ('{_blk[0]}')"
    if "india" not in b:
        for phrase in rules.get("locations", {}).get("reject_region_phrases", []):
            if re.search(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", b):
                return False, f"Reject region: {phrase}"
    if not _ROLE_WORDS.search(t):
        return False, "Title not a software-dev role"
    return True, "ok"


# ── experience / salary parsing ─────────────────────────────────────────────
_YR = r"(?:years?|yrs?|yoe)['’]?"
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_BETWEEN_RE = re.compile(r"between\s+(\d{1,2})\s+(?:and|to|&)\s+(\d{1,2})\s*" + _YR, re.I)
_RANGE_RE = re.compile(r"(\d{1,2})(?:\.\d+)?\s*\+?\s*(?:-|–|—|to)\s*(\d{1,2})(?:\.\d+)?\s*\+?\s*" + _YR, re.I)
_MIN_RE = re.compile(r"(?:at\s*least|atleast|minimum(?:\s+of)?|min\.?|over|more\s+than)\s*(\d{1,2})(?:\.\d+)?\s*\+?\s*" + _YR, re.I)
_PLUS_RE = re.compile(r"(\d{1,2})(?:\.\d+)?\s*\+\s*" + _YR, re.I)
_PLAIN_RE = re.compile(
    r"(\d{1,2})(?:\.\d+)?\s*" + _YR +
    r"\s*(?:of\s+)?(?:[\w/().-]+\s+){0,4}?(?:experience|exp\b)", re.I)       # "4 years of relevant on-the-job experience"
# "3 years building responsive SPAs using React": years of DOING a skill count as experience too
_DOING_RE = re.compile(r"(\d{1,2})(?:\.\d+)?\s*\+?\s*" + _YR + r"\s+(?:of\s+)?(?:hands[- ]on\s+|professional\s+|production\s+)?"
                       r"(?:building|developing|working|writing|shipping|designing|delivering|creating|leading|using|programming|"
                       r"coding|architecting|maintaining|engineering|implementing)\b", re.I)
_PLAIN2_RE = re.compile(r"experience\s*(?:of|:|-|–)?\s*(\d{1,2})(?:\.\d+)?\s*" + _YR, re.I)
_EXP_CTX = re.compile(r"experience|exp\b|developer|engineer|professional|industry|work(?:ing)?|background|track record|expertise", re.I)


def parse_experience(text: str, _pos: list | None = None) -> list[tuple[int, int | None]]:
    """Return experience statements as (min_years, max_years_or_None). With _pos, also fills it with
    (start, statement) pairs followed by the normalised text they index into."""
    text = re.sub(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b(?=[\s-]*(?:\+|plus)?\s*(?:years?|yrs?))",
                  lambda m: str(_WORDNUM[m.group(1).lower()]), text, flags=re.I)
    spans: list[tuple[int, int]] = []
    out: list[tuple[int, int | None]] = []
    starts: list[int] = []

    def free(m: "re.Match[str]") -> bool:
        return all(m.end() <= a or m.start() >= b for a, b in spans)

    def ctx(m: "re.Match[str]") -> bool:
        s = max(0, m.start() - 70)
        return bool(_EXP_CTX.search(text[s:m.end() + 70]))

    for rx, kind in ((_BETWEEN_RE, "range"), (_RANGE_RE, "range"), (_MIN_RE, "min"), (_PLUS_RE, "plus"),
                     (_PLAIN_RE, "plain"), (_PLAIN2_RE, "plain"), (_DOING_RE, "plain")):
        for m in rx.finditer(text):
            if not free(m):
                continue
            if kind in ("range", "min", "plus") and not ctx(m):
                continue
            spans.append((m.start(), m.end()))
            if kind == "range":
                lo, hi = int(m.group(1)), int(m.group(2))
                if hi < lo or hi > 20:
                    continue
                out.append((lo, hi)); starts.append(m.start())
            else:
                if int(m.group(1)) > 15:          # "30+ years" is about the company, not the role
                    continue
                out.append((int(m.group(1)), None)); starts.append(m.start())
    if _pos is not None:
        _pos.extend(sorted(zip(starts, out), key=lambda x: x[0]))
        _pos.append(text)
    return [o for _, o in sorted(zip(starts, out), key=lambda x: x[0])]


# Years that are NOT a professional requirement (user, 2026-12-01): a 4-year degree, "programming experience" that a
# B.Tech already covers, a "preferred / nice to have" number, or the bar for a different (senior) level.
_EXP_ACADEMIC = re.compile(r"degree|bachelor|b\.?\s?tech|\bb\.?e\b|undergrad|university|college|academic|coursework|school|"
                           r"\bincluding (?:internships?|academic|projects)", re.I)
_EXP_HIGHER = re.compile(r"\bsenior|\bstaff\b|principal|\btech(?:nical)? lead|team lead|engineering manager|\barchitect", re.I)
_EXP_LEVEL = re.compile(r"(?:engineer|developer|sde|swe)\s*(?:[1-5]|i{1,3}|iv)\b|\btech(?:nical)? lead\b|engineering manager|"
                        r"\bl[1-7]\b|\blevel\s*\d|\(\s*\d{1,2}\s*(?:-|–|to)\s*\d{1,2}\s*years?\s*\)", re.I)
_SENT_END = re.compile(r"\n|;|•|\.\s+(?=[A-Z0-9(])|\.\s*$")
_EXP_GENERIC = re.compile(r"(?:programming|coding)\s+(?:experience|exp\b)", re.I)
_EXP_PRO = re.compile(r"professional|industry|commercial|on[- ]the[- ]job|production|\bwork experience|hands[- ]on", re.I)
_EXP_SOFT = re.compile(r"preferred|nice[- ]to[- ]have|good[- ]to[- ]have|bonus|\b(?:is|as|a) plus\b|ideally|advantage|desirable|"
                       r"for (?:a |the )?(?:senior|lead|staff|principal)|senior candidates", re.I)


def required_experience(text: str) -> list[tuple[int, int | None]]:
    """The experience statements the JD actually REQUIRES. Every one of them must be met, so the role's real
    minimum is the HIGHEST of their minimums: "4 years shipping web apps, 3 years React, 2 years Redux" → 4."""
    pos: list = []
    parse_experience(text or "", _pos=pos)
    if not pos:
        return []
    src = pos.pop()
    keep = []
    cuts = [0] + [m.end() for m in _SENT_END.finditer(src)] + [len(src)]
    levels = []
    for st, (lo, hi) in pos:
        a = max(c for c in cuts if c <= st)
        b = min(c for c in cuts if c > st)
        sent = src[a:b]                                   # judge each number by its own sentence / bullet only
        if _EXP_ACADEMIC.search(sent) or _EXP_SOFT.search(sent):
            continue
        if _EXP_GENERIC.search(sent) and not _EXP_PRO.search(sent):
            continue
        if _EXP_HIGHER.search(sent):                     # the bar for a senior / lead / manager level, not this role
            continue
        if _EXP_LEVEL.search(sent):
            levels.append((lo, hi))
            continue
        keep.append((lo, hi))
    # several levels in one posting ("SDE 1: 1–3 yrs … Tech Lead: 8+ yrs") or other openings listed on the page:
    # the candidate applies at the lowest level, so only that one counts
    if len(levels) >= 2:
        keep.append(min(levels, key=lambda x: x[0]))
    else:
        keep += levels
    return keep


def _fmt_exp(stmts: list[tuple[int, int | None]]) -> str:
    if not stmts:
        return "not stated"
    lo, hi = min(stmts, key=lambda s: s[0])
    return f"{lo}–{hi} yrs" if hi else f"{lo}+ yrs"


_CUR = r"(?:₹|rs\.?|inr)"
_NUM = r"(\d{1,3}(?:\.\d+)?)"
_LPA_PATTERNS = [
    (re.compile(_NUM + r"\s*(?:-|–|to)\s*" + _NUM + r"\s*(?:lpa|l\.p\.a)\b", re.I), 1),
    (re.compile(_NUM + r"\s*(?:lpa|l\.p\.a)\b", re.I), 1),
    (re.compile(_NUM + r"\s*(?:-|–|to)\s*" + _NUM + r"\s*(?:lakhs?|lacs?)\s*(?:per\s*annum|p\.?a\.?|annually|ctc|/\s*year)", re.I), 1),
    (re.compile(_NUM + r"\s*(?:lakhs?|lacs?)\s*(?:per\s*annum|p\.?a\.?|annually|ctc|/\s*year)", re.I), 1),
    (re.compile(r"ctc\s*(?:of|:|-)?\s*" + _CUR + r"?\s*" + _NUM + r"\s*(?:-|–|to)?\s*" + _CUR + r"?\s*(?:" + _NUM + r")?\s*(?:lakhs?|lacs?|l\b)", re.I), 1),
    (re.compile(_CUR + r"\s*" + _NUM + r"\s*(?:l|lakhs?|lacs?)?\s*(?:-|–|to)\s*" + _CUR + r"?\s*" + _NUM + r"\s*(?:l\b|lakhs?|lacs?)", re.I), 1),
    (re.compile(_CUR + r"\s*" + _NUM + r"\s*(?:l\b|lakhs?|lacs?)", re.I), 1),
    (re.compile(_NUM + r"\s*(?:-|–|to)\s*" + _NUM + r"\s*l\b(?=\s*(?:inr|per annum|pa\b|/))", re.I), 1),
    (re.compile(_NUM + r"\s*(?:lakhs?|lacs?)\s*(?:per|/|a)\s*month", re.I), 12),
]
_INR_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]{6,10})(?!\s*(?:/|per)\s*(?:month|mo|hour|hr))", re.I)


_PAY_WORD = re.compile(r"salary|\bctc\b|stipend|compensation|remuneration|\bpackage\b|\bpay\b|in[\s-]?hand|take[\s-]?home|"
                       r"earn(?:ing)?s?\b", re.I)
_MONTH_MARK = re.compile(r"per\s*month|/\s*(?:month|mo|m)\b|\bpm\b|p\.m\.|monthly|a month|per\s*mo\b|month\b", re.I)
_YEAR_MARK = re.compile(r"per\s*annum|p\.?\s?a\.?\b|annual|yearly|\byears?\b(?!\s*(?:of|in|\+|experience))|/\s*(?:yr|annum)|\blpa\b|lakhs?|lacs?|\bctc\b(?!.*month)", re.I)
_FOREIGN_CUR = re.compile(r"\$|\busd\b|€|\beur\b|£|\bgbp\b|\baed\b|\bsgd\b|\baud\b|\bcad\b", re.I)
_RUPEE_AMT = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k\b)?", re.I)
_K_AMT = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d+)?)\s*(?:k\b|(?=\s*(?:-|–|to)\s*\d{1,3}(?:\.\d+)?\s*k\b))", re.I)


def _deletememory_blocks(c: dict) -> bool:
    """Real run of remember_deleted_roles + insert_job on a throw-away database: store copy A, apply the marks in the
    case, then try to add copy B (another link, same role). True when B is refused."""
    import shutil, tempfile
    global DB_PATH, _DELETED_KEYS
    saved = (DB_PATH, _DELETED_KEYS)
    tmp = tempfile.mkdtemp()
    try:
        DB_PATH = Path(tmp) / "t.db"
        init_db()
        conn = get_db()

        def job(x):
            return {"company": x["company"], "title": x["title"], "direct_apply_url": x["url"], "jd_sig": jd_signature(x["jd"]),
                    "location": "Remote", "discovery_source": "selfcheck"}
        _DELETED_KEYS = set()
        insert_job(conn, job(c["a"]))
        marks = {}
        for step in c["marks"]:                                 # [key-kind, status, time] — the key is built from copy A
            ja = dict(job(c["a"]))
            ja["role_keys"] = role_keys(ja)
            keys = {"link": ["u" + c["a"]["url"]], "role": ja["role_keys"]}[step[0]]
            for k in keys:
                marks[k] = [step[1], step[2]]
        remember_deleted_roles(conn, marks)
        return not insert_job(conn, job(c["b"]))
    finally:
        DB_PATH, _DELETED_KEYS = saved
        shutil.rmtree(tmp, ignore_errors=True)


def self_check(rules: dict) -> list[str]:
    """Run every case in lessons.json (each one a mistake the user reported, or a guard against over-blocking) through
    the real filters. Returns the failures; the scan prints them so a regression is visible on the very next run."""
    p = Path(__file__).with_name("lessons.json")
    try:
        cases = json.loads(p.read_text()).get("cases", [])
    except Exception as exc:
        return [f"lessons.json unreadable: {exc}"]
    fails = []
    for c in cases:
        try:
            if c["kind"] == "job":
                ok, why, _ = analyze_jd(c["title"], c.get("company", ""), c["jd"], rules, location=c.get("location", ""))
                rejected = not ok
            elif c["kind"] == "title":
                why = ai_engineering_reason(c["title"], "")
                rejected = bool(why)
            elif c["kind"] == "jobtitle":
                ok, why = passes_hard_filters(c["title"], c.get("company", ""), "", "", rules)
                rejected = not ok
            elif c["kind"] == "himalayas":
                why, _pg = himalayas_page_problem(c["url"], c.get("title", ""), c.get("company", ""), c.get("location", ""), rules)
                rejected = bool(why)
            elif c["kind"] == "relister":
                rejected = c["company_slug"] in _himalayas_relisters()
                why = "Himalayas re-lister"
            elif c["kind"] == "redirect":
                rejected = _sent_up_to_list(c["url"], c["final"])
                why = "treated as closed"
            elif c["kind"] == "samerole":                    # a mark on one copy of a role must (or must not) cover the other
                ka, kb = [set(role_keys({"company": x["company"], "title": x["title"], "direct_apply_url": x["url"],
                                         "jd_sig": jd_signature(x["jd"])})) for x in (c["a"], c["b"])]
                rejected, why = bool(ka & kb), "treated as the same role"      # 'reject' here = linked as one role
                c = dict(c, expect="reject" if c["expect"] == "same" else "keep")
            elif c["kind"] == "pin":                         # a job-system country pin stays unless the POSTING says anywhere
                rejected, why = not pin_lifted(c["title"], c.get("location", ""), c["jd"]), "pinned to the job system's country"
            elif c["kind"] == "pageplace":                   # the page's own structured location decides, not the feed's label
                pp = page_place(c["html"])
                where = " / ".join(pp["places"]) if pp["places"] and not pp["remote"] else ""
                rejected, why = bool(where) and not location_ok(where, rules)[0], f"page location {where}"
            elif c["kind"] == "wdclosed":                    # Workday answers 403 (not 404) for a closed posting on some links
                global _api_get, http_post
                saved_fns = (_api_get, http_post)
                try:
                    _api_get = lambda url, timeout=20: (403, None)
                    http_post = lambda url, payload, timeout=45, extra_headers=None: c["list_answer"]
                    listed, why = job_still_listed(c["url"])
                finally:
                    _api_get, http_post = saved_fns
                rejected = listed is False
            elif c["kind"] == "deletememory":                # a Delete on one copy must keep every other copy of the role out
                rejected, why = _deletememory_blocks(c), "role already deleted"
            elif c["kind"] == "samecompany":
                rejected, why = company_identity(*c["a"]) == company_identity(*c["b"]), "same company"
                c = dict(c, expect="reject" if c["expect"] == "same" else "keep")
            elif c["kind"] == "sameposting":
                jobs = [{"company": row["company"], "title": row["title"], "direct_apply_url": row["url"]}
                        for row in (c["a"], c["b"])]
                rejected, why = len(collapse_duplicates(jobs)) == 1, "merged as the same posting"
                c = dict(c, expect="reject" if c["expect"] == "same" else "keep")
            elif c["kind"] == "startup_age":
                date = (datetime.now(timezone.utc) - timedelta(days=c["age_days"])).date().isoformat()
                rejected, why = not startup_opening_is_fresh(date), "outside the 60-day opening window"
            else:
                why = post_role_problem(c["text"]) or post_link_problem(c["text"])
                rejected = bool(why)
        except Exception as exc:
            fails.append(f"{c.get('what')}: crashed ({exc})")
            continue
        if rejected != (c["expect"] == "reject"):
            fails.append(f"{c.get('what')}: expected {c['expect']}, got {'reject (' + why + ')' if rejected else 'keep'}")
    return fails


def monthly_salary_lpa(text: str, india: bool = True) -> tuple[float | None, str]:
    """Highest MONTHLY INR pay in the text, annualised to LPA (user, 2026-12-11: 'Salary: ₹15,000 – ₹30,000 per month'
    and 'Up to ₹40,000/month' slipped past the 15 LPA floor because only yearly figures were read). Only pay lines
    count (a pay word, or ₹ with a per-month marker); lines in another currency are skipped; a bare '25 - 30K' with
    no currency counts only for India-located jobs."""
    best, snip = None, ""
    for seg in re.split(r"\n|·|\||;|•", text or ""):
        if not seg.strip() or _FOREIGN_CUR.search(seg):
            continue
        monthly = bool(_MONTH_MARK.search(seg))
        has_rupee = bool(re.search(r"₹|\brs\.?\s*\d|\binr\b", seg, re.I))
        if not (_PAY_WORD.search(seg) or (has_rupee and monthly)):
            continue
        if _YEAR_MARK.search(seg) and not monthly:
            continue                                         # yearly figure: parse_salary_lpa's patterns handle it
        vals = []
        for m in _RUPEE_AMT.finditer(seg):
            try:
                v = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            v = v * 1000 if m.group(2) else v
            if 1000 <= v < 300000:
                vals.append(v)
        if india or has_rupee:
            for m in _K_AMT.finditer(seg):
                v = float(m.group(1)) * 1000
                if 1000 <= v < 300000:
                    vals.append(v)
        if vals:
            lpa = round(max(vals) * 12 / 100000, 2)
            if best is None or lpa > best:
                best, snip = lpa, seg.strip()[:120]
    return best, snip


def parse_salary_lpa(text: str) -> tuple[float | None, str]:
    """Highest INR annual figure disclosed, in LPA (None if nothing disclosed). Needs INR/LPA/per-annum context —
    '10 lakh users' is not a salary."""
    best: float | None = None
    snippet = ""
    for rx, mult in _LPA_PATTERNS:
        for m in rx.finditer(text or ""):
            nums = [float(g) for g in m.groups() if g]
            if not nums:
                continue
            v = max(nums) * mult
            if best is None or v > best:
                best, snippet = v, m.group(0).strip()
    for m in _INR_RE.finditer(text or ""):
        try:
            v = int(m.group(1).replace(",", "")) / 100000
        except ValueError:
            continue
        if 1 <= v <= 500 and (best is None or v > best):
            best, snippet = v, m.group(0).strip()
    return best, snippet


_DEAD_PHRASES = [
    "no longer accepting applications", "position has been filled", "job is no longer available",
    "this job has expired", "posting has expired", "page not found", "job board you were viewing is no longer active",
    "this position is closed", "no longer open", "job not found", "we couldn't find that job",
    "this job has been closed", "applications are closed", "applications closed", "no longer available",
    "not currently hiring", "has been removed", "has been closed", "position is no longer", "role is no longer",
    "job posting is no longer", "this posting is closed", "this role has been filled", "job has been filled",
    "no longer accepting", "opening is closed", "vacancy is closed",
]
_SHORTENERS = {"lnkd.in", "bit.ly", "t.co", "tinyurl.com", "goo.gl", "ow.ly", "buff.ly", "rb.gy", "is.gd", "cutt.ly", "shorturl.at"}


def bad_apply_target(u: str, own: str = "") -> bool:
    """A link that is NOT a real company/ATS posting: shortener, job board, social/junk host, bare root."""
    if not u:
        return True
    h = _netloc(u)
    if h in _SHORTENERS or is_aggregator(u) or h in JUNK_LINK_HOSTS or any(h.endswith("." + j) for j in JUNK_LINK_HOSTS):
        return True
    if h.endswith("ycombinator.com") and not urllib.parse.urlparse(u).path.startswith("/companies/"):
        return True
    path = urllib.parse.urlparse(u).path.strip("/")
    return path == "" or looks_like_listing(u)



_TEACH = re.compile(r"\bteach(?:ing|er|ers|es)?\b|\blessons?\b|\bstudents?\b|\bchildren\b|\bkids\b|\btutor(?:ing|s)?\b|"
                    r"\binstructor\b|\bcurriculum\b|\bclassroom\b|\blearners?\b", re.I)
_MEDIA = re.compile(r"audio programming|signal processing|\bdsp\b|\bshaders?\b|\brendering\b|3d model|\b3d\b|computer graphics|"
                    r"graphics programming|video processing|\banimation\b|motion graphics|image processing|computer vision|"
                    r"media[- ]processing|media pipeline|game engine|unreal engine|\bunity3d\b|\bopengl\b|\bvulkan\b|directx", re.I)
_OPS_RESEARCH = re.compile(r"operations research|linear programming|\bmilp\b|mixed integer|combinatorial optimi[sz]ation|"
                           r"mathematical optimi[sz]ation|\bsolvers?\b|\bcplex\b|\bgurobi\b", re.I)
_LOW_LEVEL = re.compile(r"\bc\s*/\s*c\+\+|\bc\+\+|\bc programming|\bin c\b|\brust\b|embedded (?:c|systems?|software)|"
                        r"firmware|\bposix\b|low[- ]level programming|kernel", re.I)


def domain_mismatch_reason(title: str, jd: str, rules: dict) -> str | None:
    """The JD's actual WORK, not its keywords (user, 2026-12-11: a Kodland kids' Python-teaching gig, a Weekday 'Media
    Programmer (Audio, Video, Graphics & 3D)' and an IBS C / operations-research solver job all passed because the word
    'python' appeared somewhere). Your work is building web products in JS / TS / React / Node / Next / Python / FastAPI."""
    t, b = (title or "").lower(), (jd or "").lower()
    js_terms = [c for c in rules.get("stack", {}).get("core", []) if c not in ("python", "java", "fastapi")]
    js_occ = _occurrences(js_terms, t + "\n" + b)
    web_title = re.search(r"front[\s-]?end|full[\s-]?stack|\bweb\b|\bui\b|react|node|next|mern|typescript|javascript", t)
    teach = {m.group(0).lower().rstrip("s") for m in _TEACH.finditer(b)}
    if re.search(r"teacher|instructor|tutor|faculty|lecturer|educator|trainer\b(?! project)", t) or \
            (len(teach) >= 3 and re.search(r"\bteach(?:ing)?\b", b) and not web_title):
        return "Teaching role, not development"
    media = {m.group(0).lower() for m in _MEDIA.finditer(t + "\n" + b)}
    if re.search(r"\bmedia programmer|audio|video|graphics|\b3d\b|game|shader|animation|\bdsp\b|rendering", t) and not web_title and js_occ < 3:
        return f"Media / graphics programming role ({t.strip()[:60]})"
    if len(media) >= 4 and js_occ < 3:
        return f"Media / graphics programming role ({', '.join(sorted(media)[:3])})"
    ops = {m.group(0).lower() for m in _OPS_RESEARCH.finditer(t + "\n" + b)}
    if len(ops) >= 2 and js_occ < 3:
        return f"Operations-research / optimisation solver role ({', '.join(sorted(ops)[:3])})"
    # Python named only as a scripting side-skill ("shell/Perl/Python scripting") while the job is C / C++ / low-level
    py_all = len(re.findall(r"\bpython\b", b))
    py_script = len(re.findall(r"python[^.\n]{0,25}script|script[^.\n]{0,30}python", b))
    if not web_title and js_occ == 0 and py_all and py_all <= py_script and "fastapi" not in b:
        return "Python only as a scripting side-skill; the job is another stack" + (" (C / C++ / low-level)" if _LOW_LEVEL.search(b) else "")
    if not web_title and js_occ == 0 and len(set(m.group(0).lower() for m in _LOW_LEVEL.finditer(b))) >= 2 and py_all <= 1:
        return "Built on C / C++ / low-level programming, not your stack"
    return None


_CODE_LINE = re.compile(r'[{}\[\]]\s*"|"\s*:\s*["{\[\d tfn]|;\s*\w+\s*[:=]|\bfunction\s*\(|=>|\bvar\s+\w+\s*=|</?\w+[^>]*>|'
                        r'#[0-9a-f]{6}\b|\b(?:px|rem|em)\b\s*[;,"]|window\.|document\.')


def jd_prose(text: str) -> str:
    """The readable job text of a page: lines of words, without the page's code, styling and settings (user,
    2026-12-12: Microsoft's SwiftKey 'Software Engineer II' was judged on 30 000 characters of theme JSON that
    never contained the JD — 'javascript' in that code counted as the stack and 'no years found' as a pass)."""
    keep = []
    for ln in re.split(r"\n+", text or ""):
        s = ln.strip()
        if not s:
            continue
        if len(s) > 60:
            code = len(_CODE_LINE.findall(s))
            sym = sum(s.count(c) for c in '{}[]"=;<>\\')
            letters = sum(ch.isalpha() or ch == " " for ch in s)
            if code >= 3 or sym > len(s) * 0.08 or letters < len(s) * 0.6:
                continue
        keep.append(s)
    return "\n".join(keep)


def jd_text_problem(jd: str) -> str:
    """'' when the text is a real job description; otherwise why it isn't. A job is judged only on its actual JD:
    when the page yields only code / settings / navigation, the job is held (not shown) and read again next scan —
    never passed because nothing bad was found in text that wasn't the JD."""
    prose = jd_prose(jd)
    raw = len(jd or "")
    if len(prose) < 120 or (raw > 2000 and len(prose) < 800 and len(prose) < raw * 0.1):
        return "full JD unreadable: no job description on the page, only page code / settings (held, re-read next scan)"
    if not _JD_SHAPE.search(prose):
        return "full JD unreadable: the page text has no duties / requirements / experience section (held, re-read next scan)"
    return ""


def analyze_jd(title: str, company: str, jd: str, rules: dict,
               location: str = "", salary: str = "", url: str = "") -> tuple[bool, str, dict]:
    """Decide on the FULL job description. Returns (ok, reason, info)."""
    _bad = jd_text_problem(jd)
    if _bad:
        return False, _bad, {}
    jd = jd_prose(jd)                                    # judge the words of the JD, never the page's code
    # user, 2026-12-16 (Seventh Triangle: listed as "Associate Software Engineer", the posting itself is a React Native role)
    if re.search(r"react[\s-]?native\s+(?:developer|engineer)", jd, re.I) or len(re.findall(r"react[\s-]?native", jd, re.I)) >= 4:
        return False, "React Native role (the JD says so, whatever the title)", {}
    t, b = (title or "").lower(), (jd or "").lower()
    full = t + "\n" + b
    S = rules.get("stack", {})
    E = rules.get("experience", {})

    ok, reason = passes_hard_filters(title, company, url, b, rules)
    if not ok:
        return False, reason, {}

    p = is_staffing_text(b, rules)
    if p:
        return False, f"Staffing/agency post ('{p}')", {}

    # seniority hidden in the body ("We are seeking a highly skilled Senior Software Engineer…") — unless the JD
    # itself asks for 3 years or less (many "Software Engineer II / 3+ yrs" posts still say "senior" somewhere)
    _stated = parse_experience(jd or "")
    _low_min = any(1 <= s[0] <= E.get("max_min_years", 3) for s in _stated) and min(s[0] for s in _stated) <= E.get("max_min_years", 3)
    # worldwide-remote roles titled "Senior" with no years stated are shown, flagged (user, 2026-12-04)
    _world_senior = not _stated and remote_scope(location, jd or "", rules) == "worldwide"
    m = None if (_low_min or _world_senior) else re.search(r"(?:seeking|looking for|hiring|need)\s+(?:an?\s+)?(?:[\w,\- ]{0,40}?)\b(senior|sr\.?|staff|principal|lead)\s+"
                  r"(?:software|full|back|front|web|engineer|developer)", b[:1500])
    if m:
        return False, f"Senior role in JD body ('{m.group(1)}')", {}

    ok, reason = location_ok(location, rules, jd or "")
    if not ok:
        return False, reason, {}
    _loc_india = bool(re.search(r"india|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|gurgaon|gurugram|noida|delhi|kolkata|"
                                r"ahmedabad|kochi|jaipur|indore|coimbatore|mohali|chandigarh|trivandrum", (location or "").lower()))
    if not _loc_india and _GEO_RESTRICT.search(jd or "") and not re.search(r"india|worldwide|anywhere in the world|apac|asia", b[:6000]):
        return False, "JD restricts hiring to a non-India region", {}

    # ── stack: ANY core term is enough; wrong-stack dominated JDs are rejected ──
    # JavaScript ecosystem is the PRIMARY stack, but other stacks are NOT rejected — they are
    # included and simply scored lower (rejecting them left too few roles to apply to).
    core = _hits(S.get("core", []), full)
    core_title = _hits(S.get("core", []), t)
    core_occ = _occurrences(S.get("core", []), b)
    wrong = _hits(S.get("wrong_stack", []), full)
    wrong_occ = _occurrences(S.get("wrong_stack", []), b)
    if core_title or len(core) >= 2 or core_occ >= 3:
        tier = "js"
    elif core:
        tier = "mixed"
    else:
        tier = "other"
    if tier != "other" and not core_title and wrong_occ >= 3 and wrong_occ > 2 * core_occ:
        tier = "other"
    # Stack must be yours (user, 2026-12-01: "Java based backend roles … not even I'm looking for"; rules 9/10):
    #  · no React / Node / JavaScript / TypeScript / Next.js at all → not your role (LabVIEW, Zoho, Guidewire, MDM …)
    #  · Java-based: Java in the title without a JS term, or Java named while the JS stack is absent or incidental
    _js_terms = [c for c in S.get("core", []) if c not in ("python", "java", "fastapi")]
    js_occ = _occurrences(_js_terms, full)
    java_occ = len(re.findall(r"\bjava\b(?!\s*script)", full))
    js_title = bool(_hits(_js_terms, t))
    # "Java or Python on the back-end" with a React / TypeScript front-end: Java is one option, not the job
    java_optional = bool(re.search(r"java\b(?!\s*script)[^.\n]{0,60}\bor\b[^.\n]{0,40}\b(?:python|node|typescript|javascript)|"
                                   r"\b(?:python|node(?:\.js)?)\b[^.\n]{0,40}\bor\b[^.\n]{0,40}\bjava\b(?!\s*script)", full)) and js_occ >= 2
    if re.search(r"\bjava\b(?!\s*script)", t) and not js_title:
        return False, "Java role (title)", {}
    if java_occ and not js_title and not java_optional and (js_occ == 0 or (java_occ >= 2 and java_occ >= 2 * js_occ)):
        return False, "Java-based role (JS stack absent or incidental)", {}
    # the stack must be confirmed (rule 2). A frontend / full-stack / web title is a JS role by nature, so it stays
    # even when the page hides the stack (JS-rendered career sites such as Eightfold); unreadable pages never get here
    if not _hits(S.get("core", []), full) and not re.search(r"front[\s-]?end|full[\s-]?stack|\bweb\b|\bui\b|mern|mean stack|react|node", t):
        return False, "No JS / TS / Python stack in the JD", {}
    # Java rule (user, 2026-11-26): plain Java is fine, but NOT Java full-stack roles and NOT anything Spring-based.
    if re.search(r"java\s*(?:/|\+|&|and)?\s*(?:react\s*)?full[\s-]?stack|java\s*fullstack|full[\s-]?stack[\s\-–(:/,]*java\b|java\s*(?:/|\+|&|and)\s*react|react\s*(?:/|\+|&|and)\s*java", t):
        return False, "Java full-stack role (Spring-based — not your stack)", {}
    if re.search(r"\bgolang\b|\(\s*go\b|\bgo\s*(?:&|/|\+|,|and\b|developer|engineer|lang\b|backend)|\b(?:in|with)\s+go\b", t):
        return False, "Go role (not your stack)", {}
    if re.search(r"\bpython\s*[- ]*(?:→|to)\s*[- ]*go\b", b) and not js_title:
        return False, "Role migrates Python services to Go", {}
    if not java_optional and re.search(r"\bjava\b", full) and re.search(r"\bspring\b|springboot|hibernate|\bj2ee\b|\bjsp\b|\bstruts\b|\bjpa\b", full):
        return False, "Java + Spring / Hibernate in the JD", {}
    if re.search(r"\bjava\b", t) and re.search(r"micro-?services?", full):
        return False, "Java microservices role (Spring-based)", {}
    # Roles built on frameworks outside the candidate's reach (Spring Boot, .NET, Django, PHP …) are rejected;
    # plain Java / Python roles are fine.
    blocked = list(S.get("blocked", []))
    if not java_optional and re.search(r"\bjava\b", full) and re.search(r"\bspring\b", full):
        blocked.append("spring")
    b_title = _hits(blocked, t)
    b_occ = _occurrences(blocked, b)
    # your stack = JS / TS / React / Node / Next.js AND Python / FastAPI (user, 2026-12-05: "I added Python, FastAPI,
    # TypeScript, JS"); Java stays out, so it is the only core term that doesn't outweigh a blocked framework
    _your_core = [c for c in S.get("core", []) if c != "java"]
    core_occ = _occurrences(_your_core, b)
    if b_title and b_occ >= core_occ and not (core_title and b_occ < 2):
        return False, f"Framework outside your stack in title ('{b_title[0]}')", {}
    # one passing mention ("e.g., Java, C, C++") in a Python / plain-Java JD is not a stack mismatch
    _lone = b_occ == 1 and _occurrences(["python", "java", "fastapi"], b) >= 2 and not re.search(r"django|flask|spring|hibernate", b)
    if not core_title and not _lone and ((b_occ >= 2 and b_occ >= core_occ) or (b_occ >= 1 and core_occ == 0)):
        return False, f"JD built on a stack outside yours ({', '.join(_hits(blocked, b)[:2])})", {}
    ai = ai_engineering_reason(t, b)
    if ai:
        return False, ai, {}
    dm = domain_mismatch_reason(title, jd, rules)
    if dm:
        return False, dm, {}

    # ── experience: the JD's MINIMUM must be <= 3 ──
    stmts = parse_experience(jd or "")
    max_min = E.get("max_min_years", 3)
    real_min = [s for s in stmts if s[0] >= 1]
    req = required_experience(jd or "")
    # one posting for two levels ("React Developer / Senior React Developer · 3-6 yrs", senior band 5-7): the junior
    # band is your opening (user rule 4: include when 1/2/3 fits a stated range)
    _two_level = bool(re.search(r"(?:developer|engineer)\s*/\s*(?:senior|sr\.?)\s", t + "\n" + b[:800])) and \
        any(s[0] <= max_min for s in (req or stmts))
    if req and _two_level:
        req = [min(req, key=lambda s: s[0])]
    senior_flag = bool(re.search(r"\bsenior\b|\bsr\b\.?", t)) and not req and _world_senior
    if re.search(r"\bsenior\b|\bsr\b\.?", t) and not senior_flag and (not req or max(s[0] for s in req) > max_min):
        return False, ("Senior title and the JD states no years" if not req
                       else f"Senior title, requires {max(s[0] for s in req)}+ yrs"), {}
    if req and max(s[0] for s in req) > max_min:          # every requirement must be met: "4 yrs X + 2 yrs Y" needs 4
        return False, f"Requires {max(s[0] for s in req)}+ yrs of experience (> {max_min})", {}
    if stmts:
        lowest = min(s[0] for s in stmts)
        if lowest > max_min:
            return False, f"Min experience {lowest}+ yrs (> {max_min})", {}
        if stmts[0][0] > max_min and not _two_level:
            return False, f"Experience stated first is {stmts[0][0]}+ yrs (> {max_min})", {}
        if all((s[1] is not None and s[1] <= 1) or (s[0] == 0 and s[1] is None) for s in stmts):
            return False, "Entry-level (0–1 yrs)", {}

    head = t + "\n" + b[:3000]
    fresher = [ph for ph in E.get("fresher_phrases", []) if ph.lower() in head]
    if fresher and not real_min:
        return False, f"Fresher/entry-level post ('{fresher[0]}')", {}

    # ── salary: reject only when an INR figure is disclosed and below the floor ──
    lpa, snip = parse_salary_lpa((salary or "") + " \n" + (jd or ""))
    mlpa, msnip = monthly_salary_lpa((salary or "") + " \n" + (jd or ""), india=_loc_india)
    if mlpa is not None and (lpa is None or mlpa > lpa):
        lpa, snip = mlpa, msnip + f" (= {mlpa:g} LPA a year)"
    floor = rules.get("compensation", {}).get("india_min_lpa", 15)
    if lpa is not None and lpa < floor:
        return False, f"Salary {lpa:g} LPA < {floor} LPA", {}
    if not target_job_location(location, rules, remote_scope(location, jd, rules)):
        return False, "Outside the target cities and no India-eligible remote option", {}

    return True, "ok", {
        "exp": _fmt_exp([max(req, key=lambda s: s[0])] if req else stmts), "salary": snip, "core": core, "tier": tier, "wrong": wrong,
        "stmts": stmts, "lpa": lpa, "senior_flag": senior_flag,
    }


def _score(title: str, body: str, rules: dict, info: dict | None = None) -> int:
    s = 5
    t, b = (title or "").lower(), (body or "").lower()
    if re.search(r"full[\s-]?stack|mern", t):
        s += 2
    elif re.search(r"backend|back-end|frontend|front-end|react|node|next", t):
        s += 1
    core = (info or {}).get("core") or stack_hits(t + " " + b, rules)
    s += min(len(core) // 2, 2)
    if info and info.get("stmts") and any(lo <= 3 <= (hi or lo + 2) for lo, hi in info["stmts"]):
        s += 1
    tier = (info or {}).get("tier", "js")
    s += {"js": 1, "mixed": -1, "other": -3}.get(tier, 0)
    return max(3, min(s, 10))


def _guess_cat(title: str) -> str:
    t = title.lower()
    if re.search(r"full[\s-]?stack|mern", t):
        return "Full Stack"
    if any(k in t for k in ["frontend", "front-end", "front end", "react", "vue", "ui "]):
        return "Frontend"
    if any(k in t for k in ["backend", "back-end", "back end", "node", "api ", "server"]):
        return "Backend"
    return "Full Stack"


def _extract_skills(text: str, rules: dict) -> str:
    S = rules.get("stack", {})
    found = _hits(S.get("core", []) + S.get("secondary", []), text.lower())
    return ", ".join(found[:8])


_POSTER_KW_RE = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(k) for k in POSTER_ROLE_KEYWORDS) + r")(?![a-z0-9])", re.I)


def _is_valid_poster(text: str) -> bool:
    return bool(_POSTER_KW_RE.search(text or ""))


# ─────────────────────────── DB insert ──────────────────────────────────────

_REQ_RE = re.compile(r"[_/-](R-?\d{5,}|JR-?\d{4,}|REQ-?\d{4,})(?:[-_/?#]|$)|applytojob\.com/apply/([A-Za-z0-9]{8,})"
                     r"|oraclecloud\.com/hcmUI/CandidateExperience/[a-z]{2}/sites/[^/]+/(job/\d+)(?:[/?#]|$)", re.I)


def _req_id(url: str) -> str:
    m = _REQ_RE.search(url or "")
    return (m.group(1) or m.group(2) or m.group(3)) if m else ""


def insert_job(conn: sqlite3.Connection, job: dict) -> bool:
    """A job is 'already seen' only if its EXACT apply URL was shown before (persisted forever)."""
    nu = norm_url(job["direct_apply_url"])
    h = make_hash(nu)
    if conn.execute("SELECT 1 FROM seen_jobs WHERE url=?", (nu,)).fetchone():
        return False
    if conn.execute("SELECT id FROM jobs WHERE job_hash=?", (h,)).fetchone():
        return False
    pk = posting_key(nu)
    if pk.startswith("zoho:"):
        requisition = pk.split(":", 1)[1]
        mirrors = conn.execute("SELECT direct_apply_url FROM jobs WHERE direct_apply_url LIKE ?", (f"%/{requisition}%",))
        if any(posting_key(row[0]) == pk for row in mirrors):
            return False
    if _DELETED_KEYS and any(k in _DELETED_KEYS for k in _alias_keys(job)):
        # You deleted this role (or this very link). Remember the link too, so it is never judged again.
        conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (nu, now_utc()))
        conn.commit()
        return False
    rid = _req_id(job["direct_apply_url"])
    if rid:
        ck = _company_key(job["company"])
        for r in conn.execute("SELECT company, direct_apply_url FROM jobs WHERE direct_apply_url LIKE ?", (f"%{rid}%",)):
            if _company_key(r["company"]) == ck and _req_id(r["direct_apply_url"]).lower() == rid.lower():
                return False                   # same requisition already listed (another mirror of the company's site)
    conn.execute("""
        INSERT INTO jobs (
            job_hash,company,title,direct_apply_url,discovery_source,
            role_category,location,remote_eligible_india,experience_req,
            salary,posted_date,match_score,match_reason,
            founder_name,founder_linkedin,founder_email,hiring_post_url,
            status,notes,contacts,link_type,board_url,link_status,locked,apply_email,checked_at,created_at,remote_scope,pay_usd,jd_sig
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (h, job["company"], job["title"], job["direct_apply_url"],
         job.get("discovery_source", ""),
         job.get("role_category", "Full Stack"),
         job.get("location", "") or "Remote / not stated",
         1 if job.get("remote_eligible_india", True) else 0,
         job.get("experience_req", ""),
         job.get("salary", ""),
         job.get("posted_date", ""),
         int(job.get("match_score", 7)),
         job.get("match_reason", ""),
         job.get("founder_name", ""),
         job.get("founder_linkedin", ""),
         job.get("founder_email", ""),
         job.get("hiring_post_url", ""),
         "new", job.get("notes", ""), job.get("contacts", "[]"),
         job.get("link_type", "direct"), job.get("board_url", ""), job.get("link_status", "active"),
         int(job.get("locked", 0)), job.get("apply_email", ""), now_utc(), now_utc(), job.get("remote_scope", ""),
         job.get("pay_usd", ""), job.get("jd_sig", "")))
    conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (nu, now_utc()))
    conn.commit()
    return True


_ROLE_PHRASE = re.compile(r"\b((?:senior |junior |sr\.? |jr\.? )?(?:react(?:\.?js)?|node(?:\.?js)?|next\.?js|mern|mean|full[\s-]?stack|front[\s-]?end|"
                          r"back[\s-]?end|javascript|typescript|software|web|sde|founding|product|ui)\s*(?:-|/|\s)?\s*"
                          r"(?:developer|engineer|dev|sde|intern)s?)\b", re.I)
_MAIL_ANY = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)*\.[a-z]{2,}", re.I)


def _post_words(text: str) -> list[str]:
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = re.sub(r"https?://\S+|#\w+|@\w+|[^a-z0-9 ]+", " ", t)
    return t.split()[:160]


def post_dedup_key(post: dict) -> str:
    """Same opening shared by many people → one key: the apply e-mail + the role, else the post's core wording."""
    text = unicodedata.normalize("NFKC", post.get("post_text") or "").lower()
    role = _ROLE_PHRASE.search(text)
    role_k = re.sub(r"[^a-z]+", "", role.group(1)) if role else ""
    mails = [m.group(0) for m in _MAIL_ANY.finditer(text) if not any(b in m.group(0) for b in _BAD_MAIL)]
    if mails and role_k:                               # same address + same role = same opening; address alone isn't (one HR mail, many roles)
        return f"mail:{mails[0]}|{role_k}"
    words = _post_words(text)
    return "txt:" + hashlib.md5(" ".join(words[:60]).encode()).hexdigest() if words else ""


def _shingles(words: list[str], n: int = 5) -> set:
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


POSTS_PER_COMPANY = 2
POSTS_PER_AUTHOR = 2


def insert_post(conn: sqlite3.Connection, post: dict) -> bool:
    """Skip exact repeats (same URL), the same opening reposted by others (same apply e-mail + role),
    and near-copies (≥ 60% identical wording to a post from the last 45 days)."""
    h = make_hash(post.get("post_url", ""), post.get("post_text", "")[:80])
    if conn.execute("SELECT id FROM posts WHERE post_hash=?", (h,)).fetchone():
        return False
    key = post_dedup_key(post)
    if key and conn.execute("SELECT id FROM posts WHERE dedup_key=?", (key,)).fetchone():
        return False
    lkey = post_link_key(post.get("post_text", ""))
    if lkey and conn.execute("SELECT id FROM posts WHERE link_key=?", (lkey,)).fetchone():
        return False                                   # same apply link already shown (user, 2026-12-09)
    ckey = post_company_key(post.get("post_text", ""))
    if ckey and conn.execute("SELECT COUNT(*) FROM posts WHERE co_key=?", (ckey,)).fetchone()[0] >= POSTS_PER_COMPANY:
        return False                                   # at most 2 posts per company
    words = _post_words(post.get("post_text", ""))
    sh = _shingles(words)
    if len(sh) >= 8:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        for r in conn.execute("SELECT norm_text FROM posts WHERE created_at >= ? AND norm_text != ''", (cutoff,)):
            other = _shingles(r["norm_text"].split())
            if other and len(sh & other) / max(1, min(len(sh), len(other))) >= 0.6:
                return False
    conn.execute("""
        INSERT INTO posts (
            post_hash,source,poster_name,poster_role,poster_url,
            post_url,post_text,skills_found,location,posted_at,
            status,created_at,dedup_key,norm_text,link_key,co_key
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (h, post.get("source",""), post.get("poster_name",""),
         post.get("poster_role",""), post.get("poster_url",""),
         post.get("post_url",""), post.get("post_text","")[:2000],
         post.get("skills_found",""), post.get("location",""),
         post.get("posted_at",""), "new", now_utc(), key, " ".join(words), lkey, ckey))
    conn.commit()
    return True


# ═══════════════════════════════════════════════════════════════════════════
#  JOB COLLECTORS  (all enforce direct-link guarantee before returning)
# ═══════════════════════════════════════════════════════════════════════════

def _job(company, title, apply_url, source, rules, **extra) -> dict:
    """Build a normalised job dict."""
    return {
        "company": company or "Unknown",
        "title": title[:140],
        "direct_apply_url": apply_url,
        "discovery_source": source,
        "role_category": _guess_cat(title),
        "location": extra.get("location", ""),
        "remote_eligible_india": extra.get("remote_india", True),
        "experience_req": extra.get("exp", ""),
        "salary": extra.get("salary", ""),
        "posted_date": extra.get("date", ""),
        "match_score": _score(title, extra.get("body", ""), rules),
        "match_reason": extra.get("reason", source),
        "founder_name": extra.get("founder_name", ""),
        "founder_linkedin": extra.get("founder_linkedin", ""),
        "founder_email": extra.get("founder_email", ""),
        "hiring_post_url": extra.get("hiring_post_url", ""),
        "jd_api": extra.get("jd_api"),
        "jd_text": extra.get("jd_text", ""),
        "need_fetch": extra.get("need_fetch", False),
        "title_from_page": extra.get("title_from_page", False),
        "apply_hint": extra.get("apply_hint"),
        "board": extra.get("board", ""),
        "jd_wd": extra.get("jd_wd"),
    }


# ═══════════════════════════════════════════════════════════════════════════
#  REMOTE-JOB-BOARD CRAWLERS
#  Flow for every board:  listing/feed → job page → still active? → real apply link
#   • real company/ATS link found   → saved as a DIRECT link
#   • only the board page possible  → saved as a BOARD link (flagged, may need login)
#   • page is 404/closed            → dropped
# ═══════════════════════════════════════════════════════════════════════════

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

_MD_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^)\s]+)\)")
_A_RE = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_LOCK_PHRASES = ["unlock all jobs", "unlock this job", "upgrade to apply", "sign in to apply",
                 "log in to apply", "login to apply", "create an account to apply", "members only",
                 "premium members", "join to apply", "subscribe to apply", "register to apply",
                 "sign up to apply", "join remotive", "to view the apply"]
_CHALLENGE = ["just a moment", "attention required", "verify you are human",
              "enable javascript and cookies", "checking your browser"]


def md_links(md: str) -> list[tuple[str, str]]:
    return [(t.strip(), u) for t, u in _MD_LINK.findall(md or "")]


def _is_junk(u: str) -> bool:
    h = _netloc(u)
    return h in JUNK_LINK_HOSTS or any(h.endswith("." + j) for j in JUNK_LINK_HOSTS)


def md_apply_link(md: str, own_url: str) -> str | None:
    own = _netloc(own_url)
    for text, u in md_links(md):
        if re.search(r"\bapply\b", text, re.I) and _netloc(u) != own and not _is_junk(u) and not is_aggregator(u):
            return u
    return None


def html_apply_link(raw: str, base_url: str) -> str | None:
    own = _netloc(base_url)
    for href, inner in _A_RE.findall(raw or ""):
        if not re.search(r"\bapply\b", re.sub(r"<[^>]+>", " ", inner), re.I):
            continue
        u = urllib.parse.urljoin(base_url, htmllib.unescape(href))
        if u.startswith("http") and _netloc(u) != own and not _is_junk(u) and not is_aggregator(u):
            return u
    return None


def pick_apply_from_links(links: list[str], own_url: str = "") -> str | None:
    own = _netloc(own_url)
    clean = [l for l in links if isinstance(l, str) and l.startswith("http") and _netloc(l) != own
             and not is_aggregator(l) and not _is_junk(l)]
    for l in clean:
        if is_ats(l) and not looks_like_listing(l):
            return l
    for l in clean:
        if re.search(r"/apply\b|apply[-_]?now|/applications?/new", l.lower()) and not looks_like_listing(l):
            return l
    return None


def _sent_up_to_list(url: str, final: str) -> bool:
    """The job link now lands on a parent path of itself on the same site (careerspage.io/<co>/<job> → careerspage.io/<co>):
    the posting was taken down and the site shows the company's job list instead (user, 2026-12-11, Thinkgrid Labs)."""
    a, b = urllib.parse.urlparse(url or ""), urllib.parse.urlparse(final or "")
    if a.netloc.split(":")[0].removeprefix("www.") != b.netloc.split(":")[0].removeprefix("www."):
        return False
    rq, fn = a.path.strip("/").lower().split("/"), b.path.strip("/").lower().split("/")
    return bool(b.path.strip("/")) and len(fn) < len(rq) and rq[:len(fn)] == fn


def check_page(url: str, timeout: int = 20) -> tuple[str, bool, str, str, str | None]:
    """Open a job page ourselves → (status, locked, text, final_url, apply_link).
    status: 'active' | 'dead' (404/410/closed text) | 'unverified' (blocked / challenge / error)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,*/*",
                                                   "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            final = r.geturl()
            raw = r.read(1_800_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return ("dead" if e.code in (404, 410) else "unverified"), False, "", url, None
    except Exception:
        return "unverified", False, "", url, None
    text = _html_to_text(raw)
    low = text.lower()
    if len(text) < 1500 and any(c in low[:2500] for c in _CHALLENGE):
        return "unverified", False, text, final, None
    req_path, fin_path = urllib.parse.urlparse(url).path.strip("/"), urllib.parse.urlparse(final).path.strip("/")
    if req_path and (fin_path == "" or (looks_like_listing(final) and not looks_like_listing(url))):
        return "dead", False, text, final, None            # redirected to the careers root / listing → posting is gone
    if _sent_up_to_list(url, final):
        return "dead", False, text, final, None            # sent UP to the company's job list (careerspage.io/<co>/<job> → /<co>): closed
    if any(p in low[:4000] for p in _DEAD_PHRASES):
        return "dead", False, text, final, None
    locked = any(p in low for p in _LOCK_PHRASES)
    return "active", locked, text, final, html_apply_link(raw, final)


_LOC_RE = re.compile(r"(?:^|\n|\s)Location[\s:\-]*([A-Za-z][^\n]{1,140}?)"
                     r"(?=\s{2,}|Work type|Work Format|Job Type|Type\b|Posted|Salary|Level|Experience|\n|$)")


def extract_location(text: str) -> str:
    m = _LOC_RE.search((text or "")[:6000])
    loc = m.group(1).strip(" |-:") if m else ""
    return loc if 2 <= len(loc) <= 70 else ""


_CHROME = next((c for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                            "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser") if os.path.exists(c)), "")
_CHROME_SEM = threading.Semaphore(int(os.environ.get("CHROME_CONCURRENCY", "3")))


def chrome_render(url: str, budget_ms: int = 9000) -> str:
    """Render a JavaScript page in the machine's own headless Chrome (Firecrawl-local only does plain HTTP fetches)."""
    if not _CHROME:
        return ""
    import subprocess
    with _CHROME_SEM:
        try:
            r = subprocess.run([_CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars",
                                f"--virtual-time-budget={budget_ms}", "--dump-dom", url],
                               capture_output=True, timeout=45)
            return r.stdout.decode("utf-8", "replace")
        except Exception:
            return ""


try:                                   # optional: pip install playwright && playwright install chromium
    from playwright.sync_api import sync_playwright as _sync_playwright
except Exception:                      # not installed → the plain headless-Chrome subprocess is used instead
    _sync_playwright = None
_PW: dict = {"pw": None, "browser": None}
_PW_EXEC = ThreadPoolExecutor(1)      # Playwright's sync API is bound to the thread that started it


def _pw_task(url: str, wait_ms: int) -> str:
    try:
        if _PW["browser"] is None:
            _PW["pw"] = _sync_playwright().start()
            _PW["browser"] = _PW["pw"].chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = _PW["browser"].new_context(user_agent=BROWSER_UA, locale="en-IN", viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=wait_ms)
        except Exception:
            pass
        html = page.content()
        ctx.close()
        return html
    except Exception:
        return ""


def render_page(url: str, budget_ms: int = 9000) -> str:
    """Rendered HTML of a JavaScript page: Playwright when installed (waits for the network to settle, blocks images),
    otherwise the machine's headless Chrome."""
    if _sync_playwright is not None:
        try:
            html = _PW_EXEC.submit(_pw_task, url, budget_ms).result(timeout=70)
            if html:
                return html
        except Exception:
            pass
    return chrome_render(url, budget_ms)


def _fetch_page(url: str) -> tuple[str, list[str]]:
    """Firecrawl-local render (JS pages) with plain-HTTP fallback → (markdown/text, links)."""
    li = re.search(r"linkedin\.com/jobs/view/(?:[^/?#]*?-)?(\d{8,})", url or "")
    if li:                                  # the job page itself answers 429 to scripts; the public job endpoint doesn't
        h = http_get_text(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{li.group(1)}", timeout=25, quiet=True)
        txt = _html_to_text(h) if h else ""
        if len(txt) >= 400:
            return txt[:30000], re.findall(r'href="(https?://[^"]+)"', h)
    sc = fc_scrape(url)
    md = (sc.get("markdown") or "") if isinstance(sc, dict) else ""
    links = [l for l in (sc.get("links") or []) if isinstance(l, str)] if isinstance(sc, dict) else []
    if len(md) < 400:
        raw = http_get_text(url, timeout=25)
        txt = _html_to_text(raw) if raw else ""
        if len(txt) > len(md):
            md = txt
    if len(md) < 400:                                   # JS-rendered page (Ashby, Workday, SPA…) → real browser
        dom = render_page(url)
        txt = _html_to_text(dom) if dom else ""
        if len(txt) > len(md) and not any(c in txt.lower()[:300] for c in _CHALLENGE):
            md = txt
            links = links or re.findall(r'href="(https?://[^"]+)"', dom)
    return md[:30000], links


def _board_ok(title: str, company: str, loc: str, rules: dict) -> bool:
    if not title_relevant(title):
        return False
    ok, _ = passes_hard_filters(title, company, "", "", rules)
    return ok and location_ok(loc, rules)[0]


def _max_age(rules: dict, loc: str = "") -> int:
    """Remote roles stay open for months (hiring across time zones is slow), so a still-live remote posting is kept
    for remote_max_age_days; everything else keeps the normal limit."""
    F = rules.get("freshness", {})
    if loc and re.search(r"remote|anywhere|world[- ]?wide|\bglobal\b|\bapac\b|distributed", loc, re.I):
        return F.get("remote_max_age_days", 90)
    return F.get("max_age_days", 40)


def _fresh_enough(date_s: str, rules: dict, loc: str = "") -> bool:
    age = days_ago(date_s) if date_s else None
    return age is None or age <= _max_age(rules, loc)


def _multi_get(urls: list[str], workers: int = 8) -> list[str]:
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(lambda u: http_get_text(u, timeout=30), urls))


# ── 1. RemoteOK (API has the full JD) ────────────────────────────────────────
def collect_remoteok(rules: dict) -> list[dict]:
    print("[remoteok] fetching API (all + per-tag feeds)...")
    tags = ["", "react", "javascript", "typescript", "node", "full-stack", "frontend", "backend", "nextjs", "web",
            "engineer", "developer", "software", "api", "startup", "front-end", "back-end", "fullstack", "js", "mern"]
    feeds = _multi_get([f"https://remoteok.com/api{'?tag=' + g if g else ''}" for g in tags], 4)
    out, seen = [], set()
    for text in feeds:
        try:
            raw = json.loads(text) if text else []
        except ValueError:
            continue
        for it in raw if isinstance(raw, list) else []:
            if not isinstance(it, dict) or not it.get("position") or it.get("id") in seen:
                continue
            seen.add(it.get("id"))
            title, company, loc = it["position"], it.get("company", ""), remote_board_loc(it.get("location", "")) or "Remote"
            date_s = (it.get("date") or "")[:10]
            if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            sal = ""
            if it.get("salary_min"):
                sal = f"${int(it['salary_min']):,}–${int(it.get('salary_max') or it['salary_min']):,}"
            out.append(_job(company, title, it.get("url", ""), "remoteok", rules, location=loc, date=date_s,
                            salary=sal, jd_text=_html_to_text(it.get("description", "")),
                            reason="RemoteOK", board="RemoteOK", apply_hint=None))
    print(f"  → {len(out)} candidates from {len(seen)} listings")
    return out


# ── 2. Remotive ──────────────────────────────────────────────────────────────
def collect_remotive(rules: dict) -> list[dict]:
    # Remotive's terms allow ~4 calls a day and its feed lags 24 h: one call (the whole dev category) once a day
    if not _due("remotive_at", 22):
        return []
    _kv_set("remotive_at", now_utc())
    print("[remotive] fetching API...")
    out, seen = [], set()
    for q in ("category=software-dev&limit=300",):
        raw = http_get(f"https://remotive.com/api/remote-jobs?{q}", timeout=30)
        for it in raw.get("jobs", []) if isinstance(raw, dict) else []:
            url = it.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            title, company = it.get("title", ""), it.get("company_name", "")
            loc, date_s = remote_board_loc(it.get("candidate_required_location", "")) or "Worldwide", (it.get("publication_date") or "")[:10]
            if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            out.append(_job(company, title, url, "remotive", rules, location=loc, date=date_s,
                            salary=it.get("salary", ""), jd_text=_html_to_text(it.get("description", "")),
                            reason="Remotive", board="Remotive"))
    print(f"  → {len(out)} candidates")
    return out


# ── 3. Working Nomads (/job/go/<id> redirects to the real apply page) ────────
def collect_working_nomads(rules: dict) -> list[dict]:
    print("[workingnomads] fetching API...")
    raw = http_get("https://www.workingnomads.com/api/exposed_jobs/?category=development", timeout=30)
    out = []
    for it in raw if isinstance(raw, list) else []:
        title, company = it.get("title", ""), it.get("company_name", "")
        loc, date_s = remote_board_loc(it.get("location", "")) or "Worldwide", (it.get("pub_date") or "")[:10]
        if not it.get("url") or not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
            continue
        out.append(_job(company, title, it["url"], "workingnomads", rules, location=loc, date=date_s,
                        jd_text=_html_to_text(it.get("description", "")), reason="Working Nomads",
                        board="Working Nomads"))
    print(f"  → {len(out)} candidates")
    return out


# ── 4. Himalayas ─────────────────────────────────────────────────────────────
def collect_himalayas(rules: dict) -> list[dict]:
    print("[himalayas] searching (react / node / typescript / ...) ...")
    qs = ["react", "node.js", "typescript", "javascript", "full stack", "next.js", "frontend", "backend", "software engineer",
          "web developer", "mern", "nestjs"]
    urls = [f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&page={pg}" for q in qs for pg in (1, 2, 3, 4)]
    # remote roles India can take (user, 2026-12-02): ask Himalayas directly for worldwide-open and India-open jobs
    # (≈1,000 worldwide + ≈7,800 India-eligible listings; the plain keyword search mostly returns US-only roles)
    urls += [f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&{scope}&page={pg}"
             for scope in (("worldwide=true", "country=IN") if SCAN_MODE == "full" else ("worldwide=true",)) for q in qs + ["python", "fastapi", "tailwind", "product engineer"]
             for pg in ((1, 2, 3) if scope == "worldwide=true" else (1, 2, 3, 4, 5))]
    out, seen = [], set()
    def _hget(u):
        for attempt in range(3):
            t = http_get_text(u, timeout=30, quiet=True)
            if t:
                return t
            time.sleep(4 + attempt * 6)                  # 429 → back off and retry
        return ""
    urls = sorted(urls, key=lambda u: "worldwide=true" not in u)     # worldwide first, then India, then plain search
    with ThreadPoolExecutor(2) as ex:
        texts = list(ex.map(_hget, urls))
    for text in texts:
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            continue
        for it in data.get("jobs", []):
            url = it.get("guid") or it.get("applicationLink", "")
            if not url or url in seen:
                continue
            seen.add(url)
            title, company = it.get("title", ""), it.get("companyName", "")
            locs = it.get("locationRestrictions") or []
            loc = remote_board_loc(", ".join(locs)) if locs else "Worldwide"
            try:
                date_s = datetime.fromtimestamp(int(it.get("pubDate")), timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                date_s = ""
            if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            sal = ""
            if it.get("minSalary"):
                sal = f"{it.get('currency') or ''} {it['minSalary']}–{it.get('maxSalary')}".strip()
            out.append(_job(company, title, url.split("?")[0], "himalayas", rules, location=loc, date=date_s, salary=sal,
                            jd_text=_html_to_text(it.get("description", "")), reason="Himalayas",
                            board="Himalayas"))
    print(f"  → {len(out)} candidates from {len(seen)} listings")
    return out


# ── 5. Jobicy ────────────────────────────────────────────────────────────────
# ── Dover job board (user, 2026-12-07): ~500 seed–Series B startup roles; Dover is the company's own hiring system,
# so app.dover.com/apply/<company>/<job> is a direct company posting. Full JD from the public application-portal API.
def _dover_loc(it: dict) -> str:
    wt = (it.get("workplace_type") or "").upper()
    names = []
    for l in it.get("locations") or []:
        opt = l.get("location_option") or {}
        nm = opt.get("display_name") or l.get("name") or opt.get("country") or ""
        if nm and nm not in names:
            names.append(nm)
        if (l.get("location_type") or "").upper() == "REMOTE":
            wt = "REMOTE"
    loc = " / ".join(names)
    if wt == "REMOTE":
        loc = (loc + " / Remote") if loc else "Remote"
    return loc


def collect_dover(rules: dict) -> list[dict]:
    print("[dover] jobs.dover.com job board ...")
    items, seen = [], set()
    for off in range(0, 1200, 100):
        d = http_get(f"https://jobs.dover.com/api/v1/job-board/jobs/?limit=100&offset={off}&ordering=recent", timeout=25, quiet=True)
        res = (d or {}).get("results") if isinstance(d, dict) else None
        if not res:
            break
        for it in res:
            if it.get("id") not in seen:
                seen.add(it.get("id"))
                items.append(it)
        if not d.get("next"):
            break
        time.sleep(0.5)
    cands = []
    for it in items:
        cl = it.get("client") or {}
        title, company, loc = it.get("title", ""), cl.get("name", ""), _dover_loc(it)
        date_s = (it.get("date_posted") or "")[:10]
        if not cl.get("slug") or not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
            continue
        cands.append((it, cl, title, company, loc, date_s))

    def jd(c):
        dj = http_get(f"https://app.dover.com/api/v1/inbound/application-portal-job/{c[0]['id']}", timeout=20, quiet=True) or {}
        return c, _html_to_text((dj.get("user_provided_description") or "") if isinstance(dj, dict) else "")
    out = []
    with ThreadPoolExecutor(4) as ex:
        for (it, cl, title, company, loc, date_s), text in ex.map(jd, cands):
            comp = it.get("compensation") or {}
            sal = ""
            if comp.get("lower_bound") and comp.get("upper_bound"):
                sal = f"{comp.get('currency_code') or 'USD'} {int(comp['lower_bound']):,}–{int(comp['upper_bound']):,}"
                sal += " / yr" if (comp.get("salary_range_type") or "YEARLY") == "YEARLY" else ""
            out.append(_job(company, title, f"https://app.dover.com/apply/{cl['slug']}/{it['id']}", "dover", rules,
                            location=loc, date=date_s, salary=sal, jd_text=text, reason="Dover job board (company's own posting)"))
    print(f"  → {len(items)} listed → {len(out)} candidates")
    return out


# ── ILoveResume (user, 2026-12-07): crawls ~520 company job systems and lists roles posted in the last day, each linking
# to the company's own posting (Greenhouse / Ashby / Workday …). Its source list also feeds our board rotation.
_ILR_KINDS = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "gem", "rippling", "freshteam", "pinpoint"}


def _ilr_import_boards() -> int:
    if not _due("ilr_boards_at", 24 * 7):
        return 0
    _kv_set("ilr_boards_at", now_utc())
    d = http_get("https://iloveresume.tech/api/jobs/crawler/sources", timeout=25, quiet=True)
    src = ((d or {}).get("sources") or []) if isinstance(d, dict) else []
    conn = get_db()
    n = 0
    try:
        for x in src:
            kind, slug = x.get("ats_type", ""), (x.get("slug") or "").strip()
            if not slug:
                continue
            if kind in _ILR_KINDS:
                tok = slug if kind == "smartrecruiters" else slug.lower()
                n += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                                  (kind, tok, "iloveresume", now_utc())).rowcount
            elif kind == "workday" and slug.count("|") == 2:
                ten, wd, site = slug.split("|")
                n += conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)",
                                  (f"{ten}.{wd}.myworkdayjobs.com", ten, site, "iloveresume")).rowcount
            elif kind == "eightfold" and "|" in slug:
                host, dom = slug.split("|", 1)
                n += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                                  ("eightfold", f"https://{host.replace('https://', '')}|{dom}", "iloveresume", now_utc())).rowcount
        conn.commit()
    finally:
        conn.close()
    return n


def collect_iloveresume(rules: dict) -> list[dict]:
    print("[iloveresume] roles posted in the last day ...")
    try:
        added = _ilr_import_boards()
        if added:
            print(f"  + {added} company job boards from its source list")
    except Exception as exc:
        print(f"  [ilr boards ✗] {exc}")
    out, seen = [], set()
    for body in ({"job_categories": ["engineering"], "locations": ["India"]}, {"job_categories": ["engineering"], "location": "Remote"},
                 {"job_categories": ["engineering"]}):
        for page in range(1, 11):
            req = dict(body, query="", page=page, page_size=50)
            try:
                r = urllib.request.Request("https://iloveresume.tech/api/jobs/match", data=json.dumps(req).encode(), method="POST",
                                           headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (Macintosh) Chrome/131"})
                with urllib.request.urlopen(r, timeout=30) as resp:
                    d = json.loads(resp.read().decode())
            except Exception:
                break
            for m in d.get("matches") or []:
                url = m.get("job_link") or ""
                if not url or url in seen or is_aggregator(url):
                    continue
                seen.add(url)
                title, company, loc, date_s = m.get("title", ""), m.get("company_name", ""), m.get("location", "") or "", m.get("posted_date", "")
                lo = m.get("experience_years_min")
                if isinstance(lo, (int, float)) and lo > 3:                 # its own parse of the JD; we still read the JD ourselves
                    continue
                if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                    continue
                out.append(_job(company, title, url, "iloveresume", rules, location=loc, date=date_s,
                                reason="ILoveResume (company's own posting)", **_jd_hints(url)))
            if page >= int(d.get("total_pages") or 1):
                break
            time.sleep(0.4)
    print(f"  → {len(out)} candidates")
    return out


def collect_jobicy(rules: dict) -> list[dict]:
    print("[jobicy] fetching API (rate-limited → sequential)...")
    urls = [f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={t}{g}"
            for t in ("javascript", "typescript", "react", "node", "full-stack")
            for g in ("", "&geo=apac")]
    out, seen = [], set()
    for u in urls:
        text = http_get_text(u, timeout=25)
        time.sleep(1.5)
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            continue
        for it in data.get("jobs", []):
            url = it.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            title, company = it.get("jobTitle", ""), it.get("companyName", "")
            loc, date_s = remote_board_loc(it.get("jobGeo", "")) or "Worldwide", (it.get("pubDate") or "")[:10]
            if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            out.append(_job(company, title, url, "jobicy", rules, location=loc, date=date_s,
                            jd_text=_html_to_text(it.get("jobDescription", "")), reason="Jobicy",
                            board="Jobicy"))
    print(f"  → {len(out)} candidates")
    return out


# ── 6. Arbeitnow ─────────────────────────────────────────────────────────────
def collect_arbeitnow(rules: dict) -> list[dict]:
    print("[arbeitnow] fetching API pages...")
    out = []
    for text in _multi_get([f"https://www.arbeitnow.com/api/job-board-api?page={p}" for p in (1, 2, 3)], 3):
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            continue
        for it in data.get("data", []):
            title, company, url = it.get("title", ""), it.get("company_name", ""), it.get("url", "")
            loc = it.get("location", "") or ""
            if it.get("remote") and "remote" not in loc.lower():
                loc = (loc + " (remote)").strip()
            epoch = it.get("created_at", 0)
            date_s = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d") if epoch else ""
            if not url or not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            out.append(_job(company, title, url, "arbeitnow", rules, location=loc, date=date_s,
                            jd_text=_html_to_text(it.get("description", "")), reason="Arbeitnow",
                            board="Arbeitnow"))
    print(f"  → {len(out)} candidates")
    return out


# ── 7. We Work Remotely (RSS carries the full JD; the page itself is login/CF-locked) ──
def collect_weworkremotely(rules: dict) -> list[dict]:
    print("[weworkremotely] fetching RSS feeds...")
    feeds = ["remote-full-stack-programming-jobs", "remote-front-end-programming-jobs",
             "remote-back-end-programming-jobs", "remote-programming-jobs", "all-other-remote-jobs"]
    from email.utils import parsedate_to_datetime
    out, seen = [], set()
    for text in _multi_get([f"https://weworkremotely.com/categories/{f}.rss" for f in feeds]
                           + ["https://weworkremotely.com/remote-jobs.rss"], 6):
        if not text:
            continue
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            continue
        for item in root.findall(".//item"):
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not link or link in seen:
                continue
            seen.add(link)
            company, _, title = raw_title.partition(": ")
            if not title:
                company, title = "", raw_title
            loc = (item.findtext("region") or "").strip() or "Worldwide"
            try:
                date_s = parsedate_to_datetime(item.findtext("pubDate") or "").strftime("%Y-%m-%d")
            except Exception:
                date_s = ""
            if not _fresh_enough(date_s, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            out.append(_job(company or "Unknown", title.strip(), link, "weworkremotely", rules, location=loc,
                            date=date_s, jd_text=_html_to_text(item.findtext("description") or ""),
                            reason="We Work Remotely", board="We Work Remotely"))
    print(f"  → {len(out)} candidates")
    return out


# ── 7a0. Curated roles (research agents / the user): direct company links, judged like every other job ──
CURATED_PATH = BASE_DIR / "curated_roles.json"


def collect_curated(rules: dict) -> list[dict]:
    try:
        items = json.loads(CURATED_PATH.read_text(encoding="utf-8")) if CURATED_PATH.exists() else []
    except ValueError:
        items = []
    out = []
    # a newly curated URL gets one fresh judgment: older "try later" rejections (date check, company cap…) don't block it
    judged = set(json.loads(_kv_get("curated_judged") or "[]"))
    new_urls = [norm_url((it.get("apply_url") or "").strip()) for it in items if it.get("apply_url")]
    fresh = [u for u in new_urls if u not in judged]
    if fresh:
        conn = get_db()
        conn.executemany("DELETE FROM rejected_urls WHERE url=?", [(u,) for u in fresh])
        conn.commit()
        conn.close()
        _kv_set("curated_judged", json.dumps(sorted(judged | set(fresh))))
    for it in items:
        url = (it.get("apply_url") or "").strip()
        if not url or (is_aggregator(url) and not it.get("jd_text")):   # board pages only with the company's own JD attached
            continue
        if it.get("posted_date"):
            _POSTED_CACHE.setdefault(url, it["posted_date"][:10])
        src = "himalayas" if "himalayas.app" in url else "curated"     # pages behind Cloudflare: JD comes from their API
        out.append(_job(it.get("company", ""), it.get("title", ""), url, src, rules,
                        location=it.get("location_text", ""), salary=it.get("pay", ""), date=it.get("posted_date", ""),
                        posted_date=it.get("posted_date", ""), jd_text=it.get("jd_text", ""),
                        reason="curated (research)", **_jd_hints(url)))
    print(f"[curated] {len(out)} roles from curated_roles.json")
    return out


# ── 7a. Shared job sheets (user, 2026-12-04) ───────────────────────────────────────────────────────
# Public Google Sheets people share with openings. Only company + title are used: every role is matched to the company's
# OWN posting (ATS board / Workday / careers page) and then judged on its full JD like any other job.
# Iris' Bengaluru sheet links to irisjobs.live, an auto-apply app with no JD or company link → never shown as the link.
# (The micro1 / Mercor sheet the user also shared is all micro1 / Mercor listings: micro1 is an excluded platform and
#  Mercor pages are bot-protected, so it isn't read.)
# (sheet id, tab gid, kind, location the sheet's roles are in)
# Iris' Hyderabad sheet (user, 2026-12-07): ~650 roles across 93 companies; its CSV export carries "Apply →" text, not links.
SHARED_SHEETS = [("182mCYN2zibLJToZ3fDRYc-Ki0dFesZ0jD0EBHlsFzpk", "0", "iris", "Bengaluru, India"),
                 ("1GdRo_4SA-61HA4hZbnZm7-bzDj0NL2hD0wP_R5opZ4k", "1637830925", "iris", "Hyderabad, India")]
_SHEET_SKIP_LEVELS = {"internship", "director", "vp", "c-level", "principal", "lead"}
_SHEET_DOMAINS = {"software engineering", "data & ai", "cloud, devops & security", "other roles", "internships & freshers"}


def _sheet_rows_iris(text: str) -> list[dict]:
    import csv, io
    out = []
    for r in csv.reader(io.StringIO(text)):
        for off in (0, 7):                                   # the sheet has two side-by-side tables
            x = r[off:off + 6]
            if len(x) == 6 and (x[4].startswith("http") or x[4].startswith("Apply")) and x[0] and x[1] and x[0] != "Company":
                out.append({"company": x[0].strip(), "title": x[1].strip(), "domain": x[2].strip().lower(),
                            "level": x[3].strip().lower(), "added": x[5].strip()})
    seen, uniq = set(), []
    for o in out:
        k = (o["company"].lower(), o["title"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    return uniq


def collect_shared_sheets(rules: dict) -> list[dict]:
    out = []
    budget = int(os.environ.get("SHEET_RESOLVE_MAX", "150"))   # per run; the rest next run
    for sid, gid, kind, sheet_loc in SHARED_SHEETS:
        gate = "shared_sheets_at" if sid.startswith("182mCYN") else f"shared_sheets_at:{sid[:12]}"   # per sheet: a new one is read at once
        if not _due(gate, float(os.environ.get("SHEETS_EVERY_HOURS", "8"))):
            continue
        _kv_set(gate, now_utc())
        text = http_get_text(f"https://docs.google.com/spreadsheets/d/{sid}/export?format=csv&gid={gid}", 40, quiet=True)
        rows = _sheet_rows_iris(text or "") if kind == "iris" else []
        todo = [x for x in rows if x["level"] not in _SHEET_SKIP_LEVELS and x["domain"] in _SHEET_DOMAINS
                and _prefilter(x["title"], x["company"], "", sheet_loc, rules)]
        conn = get_db()
        known = {r["key"]: (r["url"], r["loc"]) for r in conn.execute(
            "SELECT key, url, loc FROM sheet_resolved WHERE url != '' OR at > ?",          # unmatched: look again after a week
            ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),))}
        conn.close()
        new = [x for x in todo if f"{x['company'].lower()}|{x['title'].lower()}" not in known][:budget]

        def res(x):
            c, t = x["company"], x["title"]
            try:
                r = resolve_direct(c, t, rules) or resolve_workday(c, t, rules) or resolve_bigco(c, t, rules) or \
                    resolve_via_site(c, t, rules)
            except Exception:
                r = None
            if r and _url_level_conflict(t, r[0]):
                r = None
            return x, r
        with ThreadPoolExecutor(8) as ex:
            got = list(ex.map(res, new))
        conn = get_db()
        conn.executemany("INSERT OR REPLACE INTO sheet_resolved (key, url, loc, at) VALUES (?,?,?,?)",
                         [(f"{x['company'].lower()}|{x['title'].lower()}", (r or ("", ""))[0], (r or ("", ""))[1] or "", now_utc())
                          for x, r in got])
        conn.commit()
        conn.close()
        for x, r in got:
            known[f"{x['company'].lower()}|{x['title'].lower()}"] = r or ("", "")
        n = 0
        for x in todo:
            url, loc = known.get(f"{x['company'].lower()}|{x['title'].lower()}", ("", ""))
            if not url or is_aggregator(url):
                continue
            n += 1
            out.append(_job(x["company"], x["title"], url, f"sheet:{kind}", rules, location=loc or sheet_loc,
                            reason=f"shared sheet ({kind}) → company posting", **_jd_hints(url)))
        print(f"[sheets] {kind} ({sheet_loc}): {len(rows)} roles → {len(todo)} pass title / level → {len(new)} looked up now → "
              f"{n} matched to the company's own posting")
    return out


# ── 7b. Crypto / web3 boards — the biggest pool of worldwide-remote, USD-paying JS roles (user, 2026-12-04) ──
# Board pages only point us at the role: verify_candidate still finds the company's own posting and judges its full JD.
# (web3.career's salary column is its own estimate, so it is never passed on as a stated salary.)
_W3_ROW = re.compile(r"<tr data-jobid=(\d+) onclick=\"tableTurboRowClick\(event, '([^']+)'\)\"(.*?)</tr>", re.S)


def collect_web3(rules: dict) -> list[dict]:
    print("[web3] web3.career + cryptocurrencyjobs.co ...")
    tags = ["remote+react-jobs", "remote+javascript-jobs", "remote+typescript-jobs", "remote+nodejs-jobs",
            "remote+front-end-jobs", "remote+full-stack-jobs", "remote+next-js-jobs", "remote+backend-jobs"]
    pages = (1, 2, 3) if SCAN_MODE == "full" else (1,)
    texts = _multi_get([f"https://web3.career/{t}" + (f"?page={n}" if n > 1 else "") for t in tags for n in pages], 3)
    out, seen = [], set()
    for html_page in texts:
        if not html_page:
            continue
        lds = []
        for blob in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html_page, re.S):
            try:
                d = json.loads(blob)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                lds.append(d)
        for jid, path, row in _W3_ROW.findall(html_page):
            url = "https://web3.career" + path
            if url in seen:
                continue
            seen.add(url)
            company = htmllib.unescape(re.sub(r"<[^>]+>", "", (re.search(r"<h3[^>]*>(.*?)</h3>", row, re.S) or [None, ""])[1])).strip()
            row_title = htmllib.unescape(re.sub(r"<[^>]+>", "", (re.search(r"<h2[^>]*>(.*?)</h2>", row, re.S) or [None, ""])[1])).strip()
            mine = [d for d in lds if "_used" not in d and (d.get("hiringOrganization") or {}).get("name", "").strip().lower() == company.lower()]
            # one company often has several rows: match the ld block by title, never hand one JD to every row
            ld = next((d for d in mine if htmllib.unescape(d.get("title") or "").strip().lower() == row_title.lower()), None) \
                or (mine[0] if len(mine) == 1 and not row_title else None)
            title = row_title or htmllib.unescape((ld or {}).get("title") or "").strip()
            if ld:
                ld["_used"] = jid
            locs = [htmllib.unescape(x).strip() for x in re.findall(r'href="/web3-jobs-[^"]+"[^>]*>([^<]+)</a>', row)]
            loc = ", ".join(locs) if locs else "Remote"
            if locs and "remote" not in loc.lower():
                loc = loc + " / Remote"                       # listed under a remote tag; the JD decides the real scope
            dt = (re.search(r'<time datetime="(\d{4}-\d{2}-\d{2})', row) or [None, ""])[1]
            if not title or not _fresh_enough(dt, rules, loc) or not _board_ok(title, company, loc, rules):
                continue
            out.append(_job(company or "Unknown", title, url, "web3", rules, location=loc, date=dt,
                            jd_text=_html_to_text((ld or {}).get("description", "")), reason="web3.career", board="web3.career"))
    feed = http_get_text("https://cryptocurrencyjobs.co/index.xml", timeout=30, quiet=True)
    from email.utils import parsedate_to_datetime
    try:
        root = ET.fromstring(feed) if feed else None
    except ET.ParseError:
        root = None
    for item in (root.findall(".//item") if root is not None else []):
        raw, link = (item.findtext("title") or "").strip(), (item.findtext("link") or "").strip()
        title, _, company = raw.rpartition(" at ")
        desc = item.findtext("description") or ""
        if not title or not link or link in seen or "/engineering/" not in link and "/developer" not in link and \
                not re.search(r"engineer|developer", title, re.I):
            continue
        seen.add(link)
        loc = "Worldwide" if re.search(r"no geographical restrictions|from anywhere", desc, re.I) else \
            ("Remote" if "remote" in desc.lower() else "")
        try:
            dt = parsedate_to_datetime(item.findtext("pubDate") or "").strftime("%Y-%m-%d")
        except Exception:
            dt = ""
        if not loc or not _fresh_enough(dt, rules, loc) or not _board_ok(title, company, loc, rules):
            continue
        out.append(_job(company, title, link, "web3", rules, location=loc, date=dt, need_fetch=True,
                        reason="Cryptocurrency Jobs", board="cryptocurrencyjobs.co"))
    print(f"  → {len(out)} candidates")
    return out


# ── 8. HuntYourTribe — India startup/SMB roles straight from career pages ────
_HYT_ITEM = re.compile(
    r'"@type":"ListItem","name":"([^"]+)","url":"(https://huntyourtribe\.com/jobs/[^"]+)",'
    r'"item":\{"@type":"WebPage","name":"([^"]*)","url":"[^"]*","about":"([^"]*)"')


def collect_huntyourtribe(rules: dict) -> list[dict]:
    pages = int(os.environ.get("HYT_PAGES", "40"))
    print(f"[huntyourtribe] crawling {pages} listing pages...")
    out, seen = [], set()
    for html in _multi_get([f"https://huntyourtribe.com/jobs?page={p}" for p in range(1, pages + 1)], 8):
        for title, url, full, loc in _HYT_ITEM.findall(html or ""):
            if url in seen:
                continue
            seen.add(url)
            title, loc = htmllib.unescape(title), htmllib.unescape(loc)
            company = htmllib.unescape(full.rsplit(" at ", 1)[-1]) if " at " in full else ""
            if not _board_ok(title, company, loc or "India", rules):
                continue
            out.append(_job(company or "Unknown", title, url, "huntyourtribe", rules, location=loc or "India",
                            need_fetch=True, reason="HuntYourTribe", board="HuntYourTribe"))
    print(f"  → {len(seen)} listed, {len(out)} candidates")
    return out


# ── 9. UrbanoDX / RoleFinder — role pages with "direct from company" links ───
def collect_urbanodx(rules: dict) -> list[dict]:
    roles = ["full-stack-developer", "frontend-developer", "backend-developer", "software-engineer",
             "react-developer", "node-js-developer", "javascript-developer"]
    pages = int(os.environ.get("URBANO_PAGES", "3"))
    print(f"[urbanodx] crawling {len(roles)} role pages × {pages}...")
    targets = [f"https://jobs.urbanodx.com/jobs/{r}" + (f"?page={p}" if p > 1 else "")
               for r in roles for p in range(1, pages + 1)] + ["https://jobs.urbanodx.com/jobs/remote"]
    out, seen = [], set()

    def crawl(u: str) -> list[tuple[str, str]]:
        sc = fc_scrape(u)
        return md_links((sc.get("markdown") or "") if isinstance(sc, dict) else "")

    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(crawl, targets))
    for links in results:
        for text, url in links:
            if "/job/" not in url or "urbanodx.com" not in url or url in seen:
                continue
            seen.add(url)
            if not _board_ok(text, "", "", rules):
                continue
            out.append(_job("", text[:140], url, "urbanodx", rules, need_fetch=True, title_from_page=True,
                            reason="RoleFinder (UrbanoDX)", board="RoleFinder"))
    print(f"  → {len(seen)} listed, {len(out)} candidates")
    return out


# ── 10. JSGuruJobs — JavaScript-only jobs ────────────────────────────────────
def collect_jsguru(rules: dict) -> list[dict]:
    pages = int(os.environ.get("JSGURU_PAGES", "8"))
    print(f"[jsgurujobs] crawling {pages} pages...")
    out, seen = [], set()

    def crawl(p: int) -> list[tuple[str, str]]:
        sc = fc_scrape(f"https://jsgurujobs.com/jobs/?page={p}")
        return md_links((sc.get("markdown") or "") if isinstance(sc, dict) else "")

    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(crawl, range(1, pages + 1)))
    for links in results:
        for text, url in links:
            if not re.fullmatch(r"https://jsgurujobs\.com/jobs/\d+", url) or url in seen:
                continue
            seen.add(url)
            if not _board_ok(text, "", "", rules):
                continue
            out.append(_job("", text[:140], url, "jsgurujobs", rules, need_fetch=True, title_from_page=True,
                            reason="JSGuruJobs", board="JSGuruJobs"))
    print(f"  → {len(seen)} listed, {len(out)} candidates")
    return out


# ── 11. Matcha — under-the-radar remote startup roles ────────────────────────
def collect_matcha(rules: dict) -> list[dict]:
    """Matcha only exposes a few job pages publicly (the rest are email-gated), so read each public page."""
    print("[matcha] crawling public job pages...")
    out, seen = [], set()
    for pg in ("jobs/ww", "jobs/software-engineer/ww", "jobs/in", "jobs/software-engineer/in"):
        sc = fc_scrape(f"https://matcha.fm/{pg}")
        if not isinstance(sc, dict):
            continue
        for u in sc.get("links") or []:
            if isinstance(u, str) and re.fullmatch(r"https://matcha\.fm/job/[0-9a-f-]{36}", u) and u not in seen:
                seen.add(u)
                out.append(_job("", "Software Engineer", u, "matcha", rules, need_fetch=True,
                                title_from_page=True, reason="Matcha", board="Matcha"))
    print(f"  → {len(out)} public job pages")
    return out


# ── 12. Company career pages (established-remote list + JobLeLo companies) ───
_ER_README = "https://raw.githubusercontent.com/yanirs/established-remote/master/README.md"
CAREERS_PER_SCAN = int(os.environ.get("CAREERS_PER_SCAN", "40"))


def _seed_careers_pages(conn: sqlite3.Connection) -> None:
    readme = http_get_text(_ER_README, timeout=30)
    urls = re.findall(r"\[Jobs\]\((https?://[^)\s]+)\)", readme)
    sc = fc_scrape("https://www.joblelo.online/companies")
    md = (sc.get("markdown") or "") if isinstance(sc, dict) else ""
    jl = [u for _, u in md_links(md) if re.fullmatch(r"https://www\.joblelo\.online/companies/[\w-]+", u)]
    for u in urls:
        conn.execute("INSERT OR IGNORE INTO careers_pages (url, source) VALUES (?,?)", (u, "established-remote"))
    for u in jl:
        conn.execute("INSERT OR IGNORE INTO careers_pages (url, source) VALUES (?,?)", (u, "joblelo"))
    conn.commit()


def collect_company_careers(rules: dict) -> list[dict]:
    """Rotate through company career pages: register their ATS boards (so ATS polling grows) and
    pick up dev-role links straight from the page."""
    conn = get_db()
    if not conn.execute("SELECT 1 FROM careers_pages LIMIT 1").fetchone():
        _seed_careers_pages(conn)
    rows = conn.execute("SELECT url, source FROM careers_pages ORDER BY COALESCE(last_checked,'') ASC LIMIT ?",
                        (CAREERS_PER_SCAN,)).fetchall()
    print(f"[careers] checking {len(rows)} company career pages...")
    out, registered = [], 0

    def work(row):
        url = row["url"]
        sc = fc_scrape(url)
        if not isinstance(sc, dict):
            return row, "", []
        md = sc.get("markdown") or ""
        links = [l for l in (sc.get("links") or []) if isinstance(l, str)]
        if len(md) < 300 and len(links) < 5:                 # JS-rendered careers page → real headless browser
            dom = render_page(url, 10000)
            if dom and not any(c in dom.lower()[:1500] for c in _CHALLENGE):
                anchors = [(re.sub(r"<[^>]+>|\s+", " ", a).strip(), urllib.parse.urljoin(url, h))
                           for h, a in re.findall(r'<a\b[^>]*?href="([^"#][^"]*)"[^>]*>(.*?)</a>', dom, re.S | re.I)]
                md = "\n".join(f"[{a[:80]}]({h})" for a, h in anchors if a and h.startswith("http"))
                links = [h for _, h in anchors if h.startswith("http")]
        if row["source"] == "joblelo":                  # company page → its official careers page
            careers = next((l for l in links if "joblelo" not in l and not _is_junk(l)
                            and "linkedin.com" not in l), "")
            return row, md, [careers] if careers else []
        return row, md, links

    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(work, rows))
    for row, md, links in results:
        conn.execute("UPDATE careers_pages SET last_checked=? WHERE url=?", (now_utc(), row["url"]))
        for l in links:
            if ats_board_from_url(l):
                register_board(conn, l, f"careers:{row['source']}")
                registered += 1
        for text, u in md_links(md):
            if is_aggregator(u) or _is_junk(u) or not looks_like_job_page(u):
                continue
            if re.search(r"\.(jpe?g|png|gif|svg|webp|pdf|css|js)(\?|$)", u.lower()) or len(text) > 90:
                continue
            if not (ats_board_from_url(u) or re.search(r"job|career|position|opening|vacanc|apply|gh_jid|/roles?/", u.lower())):
                continue
            if ats_board_from_url(u) is None and _netloc(u) != _netloc(row["url"]):
                continue
            if not _board_ok(text, "", "", rules):
                continue
            out.append(_job(company_from_url(u), text[:140], u, f"careers:{row['source']}", rules,
                            need_fetch=True, reason="Company careers page"))
    conn.commit()
    conn.close()
    print(f"  → {registered} ATS boards registered, {len(out)} candidate roles")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  HIRING-POST SOURCES  (founders / recruiters talking directly)
# ═══════════════════════════════════════════════════════════════════════════

_SHEET_ID = "1nou4l-qvShy0FZAaEgvc5-RQdHdDVIBGQPYBlIxDwfI"
_SHEET_GID = "47994240"


def collect_hiring_sheet(rules: dict) -> list[dict]:
    """TextBackdoor sheet: public HN hiring posts with the hiring email."""
    import csv
    import io
    print("[sheet] TextBackdoor remote hiring contacts...")
    text = http_get_text(f"https://docs.google.com/spreadsheets/d/{_SHEET_ID}/export?format=csv&gid={_SHEET_GID}", 40)
    out = []
    if not text:
        return out
    rows = list(csv.reader(io.StringIO(text)))
    hdr_i = next((i for i, r in enumerate(rows) if r and r[0].strip().lower() == "company"), None)
    if hdr_i is None:
        return out
    hdr = [h.strip().lower() for h in rows[hdr_i]]
    col = {n: next((i for i, h in enumerate(hdr) if n in h), None)
           for n in ("company", "email", "headline", "location", "keywords", "profile", "post date", "original", "pay")}
    max_days = rules.get("freshness", {}).get("max_age_days", 40) * 3
    for r in rows[hdr_i + 1:]:
        def g(k):
            i = col.get(k)
            return r[i].strip() if i is not None and i < len(r) else ""
        company, email, headline, loc = g("company"), g("email"), g("headline"), g("location")
        blob = f"{headline} {g('keywords')}"
        if not company or not re.search(r"engineer|developer|full[\s-]?stack|front[\s-]?end|back[\s-]?end|software|react|node|typescript|javascript", blob, re.I):
            continue
        if not location_ok(loc, rules)[0] or any(p in blob.lower() for p in rules.get("locations", {}).get("reject_region_phrases", [])):
            continue
        if re.search(r"\b(senior|sr\.?|staff|principal|lead|head of|director|manager|vp)\b", headline.lower().split("|")[1] if "|" in headline else headline.lower()):
            continue
        if is_staffing_text(blob, rules) or is_staffing_company(company, rules):
            continue
        age = days_ago(g("post date"))
        if age is not None and age > max_days:
            continue
        out.append({
            "source": "Hiring sheet (HN posts)", "poster_name": company,
            "poster_role": f"Hiring contact · {email}" if email else "Hiring post",
            "poster_url": g("profile") or g("original"), "post_url": g("original") or g("profile"),
            "post_text": f"{headline}\n\nEmail: {email}\nLocation: {loc}\nPay: {g('pay')}",
            "skills_found": _extract_skills(blob, rules), "location": loc, "posted_at": g("post date"),
        })
    print(f"  → {len(out)} relevant hiring contacts")
    return out


def _ago_to_date(s: str) -> str:
    m = re.search(r"(\d+)\s*(m|min|h|d|w|mo)\b", s or "")
    if not m:
        return ""
    n, u = int(m.group(1)), m.group(2)
    days = {"m": 0, "min": 0, "h": n / 24, "d": n, "w": n * 7, "mo": n * 30}[u]
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


def collect_tal_club(rules: dict) -> list[dict]:
    """jobsinthewild.tal.club — LinkedIn/X hiring posts straight from founders & in-house teams. The site is server-rendered,
    so plain HTTP is enough (no Firecrawl). Each <article class="post-frame"> holds the author, the post body, tags and the
    'message boss' link to the original post."""
    print("[tal.club] jobs-in-the-wild posts...")
    out, seen = [], set()
    strip = lambda h: htmllib.unescape(re.sub(r"<[^>]+>", " ", h or "")).strip()
    for qs in ("?sort=new&role_family=engineering", "?sort=new&role_family=engineering&page=2", "?sort=new&role_family=ai-ml",
               "?sort=new&remote_mode=remote", "?sort=new&seniority=junior", "?sort=new&seniority=mid", "?sort=new&seniority=mid&page=2"):
        h = http_get_text("https://jobsinthewild.tal.club/" + qs, 30, quiet=True)
        for art in h.split('<article class="post-frame')[1:]:
            m = re.search(r'class="btn-apply" href="([^"]+)"', art)
            if not m:
                continue
            post_url = htmllib.unescape(m.group(1))
            if post_url in seen or not post_url.startswith("http"):
                continue
            seen.add(post_url)
            g = lambda rx: (re.search(rx, art, re.S) or [None, ""])[1]
            name = re.sub(r"\s+", " ", strip(g(r'<div class="name">(.*?)</div>')))[:80]
            role = strip(g(r'<div class="headline">(.*?)</div>'))[:160]
            when = strip(g(r'<div class="when">(.*?)</div>'))
            title = strip(g(r'<span class="card-role">(.*?)</span>'))
            org = strip(g(r'<span class="card-co">(.*?)</span>'))
            body = htmllib.unescape(re.sub(r"<[^>]+>", "", g(r'<div class="body[^"]*">(.*?)</div>'))).strip()
            tags = [strip(t) for t in re.findall(r'<span class="tag[^"]*">(.*?)</span>', art)]
            fam = tags[0].lower() if tags else ""
            tl = " ".join(tags).lower()
            if fam and fam not in ("engineering", "ai-ml"):
                continue                                   # sales / marketing / ops posts etc.
            if re.search(r"\b(senior|staff|lead|head|principal|intern)\b", tl) and not re.search(r"\b(junior|mid)\b", tl):
                continue
            blob = f"{title} {body} {tl}".lower()
            if not re.search(r"software|developer|full[\s-]?stack|front[\s-]?end|back[\s-]?end|react|node|typescript|javascript|\bsde\b|founding engineer|\bswe\b|web", blob):
                continue
            if is_staffing_text(blob, rules) or any(p in blob for p in rules.get("locations", {}).get("reject_region_phrases", [])):
                continue
            src = "LinkedIn" if "linkedin.com" in post_url else "X/Twitter" if ("x.com" in post_url or "twitter.com" in post_url) else "tal.club"
            out.append({
                "source": src, "poster_name": name, "poster_role": role or "Founder / hiring team (tal.club)",
                "poster_url": post_url, "post_url": post_url, "post_text": body[:1800] or f"{title} @ {org}",
                "skills_found": _extract_skills(blob, rules), "location": ", ".join(t for t in tags[2:4] if t[:1].isupper()) or "",
                "posted_at": _ago_to_date(when), "_tr_org": org, "_headline": role or None,
            })
        time.sleep(0.6)
    print(f"  → {len(out)} hiring posts")
    return out


# ── 9. Firecrawl search — global + India queries ─────────────────────────────
# These use Firecrawl /v2/search which acts as a Bing/Google wrapper.
# If FIRECRAWL_URL is pointing at firecrawl-local (port 3002), cloud search
# may not be available — the calls fail silently and are skipped.

GLOBAL_JOB_QUERIES = [
    # India-specific
    '"Full Stack" "TypeScript" "Node.js" remote India hiring',
    '"Backend Engineer" "Node.js" OR "TypeScript" Hyderabad OR Bengaluru OR Pune hiring',
    '"Frontend Engineer" "React" "Next.js" remote India 2-4 years experience',
    '"Software Engineer" "TypeScript" "MongoDB" OR "PostgreSQL" India startup hiring',
    '"Full Stack Developer" "Node" "React" Hyderabad OR Bangalore salary LPA',
    # Global remote that includes India
    '"Full Stack Engineer" "TypeScript" "React" "Node" remote worldwide hiring',
    '"Backend Developer" "Node.js" "PostgreSQL" remote APAC OR worldwide 2-4 years',
    '"React Developer" "TypeScript" "REST API" remote worldwide "India eligible"',
    # Startup / YC / Wellfound style
    'site:wellfound.com "Full Stack" OR "Backend" "TypeScript" "Node.js" "2-4 years"',
    'site:ycombinator.com/companies "Full Stack Engineer" "TypeScript" remote',
    # ATS direct job boards
    'site:boards.greenhouse.io "Full Stack" "TypeScript" "Node.js" "2" OR "3" years',
    'site:jobs.lever.co "Full Stack" OR "Backend" "TypeScript" "React" "Node" remote',
    'site:jobs.ashbyhq.com "Full Stack" "Node.js" OR "TypeScript" remote worldwide',
]

def collect_firecrawl_global(rules: dict) -> list[dict]:
    print(f"[firecrawl-search] running {len(GLOBAL_JOB_QUERIES)} queries...")
    stack_kws = [k.lower() for k in rules.get("keywords", [])]
    out = []
    seen_urls: set[str] = set()
    for query in GLOBAL_JOB_QUERIES:
        for item in fc_search(query, limit=8):
            url      = item.get("url","")
            markdown = item.get("markdown","") or ""
            title    = item.get("title","Software Engineer")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            company = company_from_url(url)
            combined= (title + " " + markdown[:800]).lower()
            if not title_relevant(title, combined, rules):
                continue
            ok, _ = passes_hard_filters(title, company, url, combined, rules)
            if not ok:
                continue
            direct = best_apply_url(url, "", item.get("links",[]))
            if not direct:
                continue
            out.append(_job(company, title, direct, "firecrawl-search",
                            rules, body=combined,
                            reason="Firecrawl search — verify details on page"))
    print(f"  → {len(out)} candidates")
    return out


# ── 10. Career pages from rules.json ─────────────────────────────────────────
def collect_career_pages(rules: dict) -> list[dict]:
    source_urls = rules.get("sources", {}).get("career_urls", [])
    stack_kws   = [k.lower() for k in rules.get("keywords", [])]
    print(f"[career-pages] mapping {len(source_urls)} URLs...")
    out = []
    for base_url in source_urls:
        mapped = fc_map(base_url, limit=50)
        candidates = [l for l in mapped[:20]
                      if any(k in l.lower() for k in
                             ("job","career","role","position","engineer","developer"))]
        if not candidates:
            candidates = [base_url]
        for link in candidates:
            scraped  = fc_scrape(link)
            markdown = scraped.get("markdown","")
            if not markdown:
                continue
            title    = scraped.get("metadata",{}).get("title","Software Engineer")
            company  = company_from_url(link)
            combined = (title + " " + markdown[:1500]).lower()
            if not title_relevant(title, combined, rules):
                continue
            ok, _ = passes_hard_filters(title, company, link, combined, rules)
            if not ok:
                continue
            page_links = scraped.get("links",[])
            direct = best_apply_url(link, "", page_links)
            if not direct:
                continue
            if GEMINI_API_KEY:
                ai = _gemini_score(direct, markdown, rules)
                if not ai or not ai.get("is_match"):
                    continue
                out.append(_job(ai.get("company") or company,
                                ai.get("title") or title,
                                direct, f"career-page:{base_url[:35]}",
                                rules, body=combined,
                                location=ai.get("location",""),
                                exp=ai.get("experience_req",""),
                                salary=ai.get("salary",""),
                                date=ai.get("posted_date",""),
                                match_score=ai.get("match_score",7),
                                reason=ai.get("match_reason",""),
                                founder_name=ai.get("founder_name",""),
                                founder_linkedin=ai.get("founder_linkedin",""),
                                founder_email=ai.get("founder_email",""),
                                hiring_post_url=ai.get("hiring_post_url","")))
            else:
                out.append(_job(company, title[:120], direct,
                                f"career-page:{base_url[:35]}",
                                rules, body=combined,
                                reason="Career-page match — set GEMINI_API_KEY for AI scoring"))
    print(f"  → {len(out)} jobs")
    return out


def _gemini_score(url: str, markdown: str, rules: dict) -> dict | None:
    if not GEMINI_API_KEY:
        return None
    prompt = (
        "You are a strict job-matching verifier. Evaluate this job posting.\n"
        f"Candidate Rules JSON:\n{json.dumps(rules, indent=2)}\n\n"
        f"Job URL: {url}\nJob Page Markdown (truncated):\n{markdown[:12000]}\n\n"
        'Return ONLY valid JSON: {"is_match":true,"reject_reason":"","company":"","title":"",'
        '"role_category":"Full Stack","location":"","remote_eligible_india":true,'
        '"experience_req":"","salary":"","posted_date":"YYYY-MM-DD",'
        '"match_score":8,"match_reason":"1 sentence",'
        '"founder_name":"","founder_linkedin":"","founder_email":"","hiring_post_url":""}\n'
        "Reject if: min YOE >= 4, India ineligible, India salary < 15 LPA, "
        "post > 40 days old, or stack unrelated to JS/TS/React/Node/Next/SQL/MongoDB."
    )
    endpoint = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{GEMINI_MODEL}:generateContent?key={urllib.parse.quote(GEMINI_API_KEY)}")
    res = http_post(endpoint,
                    {"contents":[{"parts":[{"text":prompt}]}],
                     "generationConfig":{"responseMimeType":"application/json","temperature":0.1}},
                    timeout=45)
    try:
        return json.loads(res["candidates"][0]["content"]["parts"][0]["text"])
    except Exception:
        return None


# ═══════════════════════════════════════════════════════════════════════════
#  POST COLLECTORS  (Founders · Recruiters · TA only)
# ═══════════════════════════════════════════════════════════════════════════

# ── HN Who's Hiring (every top-level comment of the current monthly thread) ─────
def _hn_text(raw: str) -> str:
    t = re.sub(r"(?i)<a [^>]*href=\"([^\"]+)\"[^>]*>.*?</a>", lambda m: " " + htmllib.unescape(m.group(1)) + " ", raw or "")
    t = re.sub(r"(?i)<p>|<br\s*/?>", "\n", t)
    return htmllib.unescape(re.sub(r"<[^>]+>", " ", t)).strip()


def collect_hn_hiring(rules: dict) -> list[dict]:
    print("[hn-hiring] reading the monthly 'Who is hiring?' thread ...")
    max_days = rules.get("freshness", {}).get("max_age_days", 40)
    top = http_get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=6", timeout=20)
    threads = [h for h in (top.get("hits", []) if isinstance(top, dict) else [])
               if "who is hiring" in (h.get("title") or "").lower()][:1]
    out: list[dict] = []
    for th in threads:
        tid = th.get("objectID", "")
        for page in range(0, 6):
            data = http_get(f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{tid}"
                            f"&hitsPerPage=500&page={page}", timeout=30)
            hits = data.get("hits", []) if isinstance(data, dict) else []
            for c in hits:
                if str(c.get("parent_id")) != str(tid):          # top-level = one company's job post
                    continue
                text = _hn_text(c.get("comment_text", ""))
                created = c.get("created_at", "")
                age = days_ago(created)
                if not text or (age is not None and age > max_days):
                    continue
                first = text.split("\n")[0][:200]
                email = find_apply_email(text)
                body = (f"✉ Apply: {email}\n" if email else "") + text
                out.append({"source": "HN Who's Hiring", "poster_name": first.split("|")[0].strip()[:60] or c.get("author", ""),
                            "poster_role": "Company post (HN Who is hiring)",
                            "poster_url": f"https://news.ycombinator.com/user?id={c.get('author', '')}",
                            "post_url": f"https://news.ycombinator.com/item?id={c.get('objectID', '')}",
                            "post_text": body[:1800], "skills_found": _extract_skills(text, rules),
                            "location": "", "posted_at": created[:10] if created else ""})
            if len(hits) < 500:
                break
    print(f"  → {len(out)} HN company posts (before vetting)")
    return out


def collect_hn_jobs(rules: dict) -> list[dict]:
    """news.ycombinator.com/jobs — YC-backed startups, each pointing at its OWN careers page."""
    out: list[dict] = []
    max_days = rules.get("freshness", {}).get("max_age_days", 40)
    for q in ("engineer", "full stack", "react", "node", "typescript", "software"):
        d = http_get(f"https://hn.algolia.com/api/v1/search_by_date?tags=job&query={urllib.parse.quote(q)}&hitsPerPage=60", timeout=25)
        for h in (d.get("hits", []) if isinstance(d, dict) else []):
            url, title = h.get("url") or "", h.get("title") or ""
            if not url or is_aggregator(url) or not _fresh_enough((h.get("created_at") or "")[:10], rules):
                continue
            pth = urllib.parse.urlparse(url).path
            if not (is_ats(url) or re.search(r"/jobs?/[^/]+", pth) or re.search(r"\d{4,}|[0-9a-f]{8}-|/forms/", url) or pth.count("/") >= 3) \
                    or looks_like_listing(url):
                continue                                   # a careers ROOT page is not a specific posting
            m = re.match(r"(.+?)\s*(?:\(YC [^)]*\))?\s+(?:is hiring|are hiring|hiring)\s*(.*)", title, re.I)
            company = (m.group(1) if m else title.split(" is ")[0]).strip()
            role = (m.group(2) if m and m.group(2) else title)
            if not title_relevant(role) or not _board_ok(role, company, "", rules):
                continue
            out.append(_job(company, role, url, "hn_jobs", rules, need_fetch=True, title_from_page=False,
                            date=(h.get("created_at") or "")[:10], reason="HN Jobs (YC startup)"))
    seen: set[str] = set()
    out = [j for j in out if not (j["direct_apply_url"] in seen or seen.add(j["direct_apply_url"]))]
    print(f"[hn-jobs] {len(out)} candidates")
    return out


# ── Reddit via the free Arctic Shift archive (reddit.com itself blocks scripts) ─────
_REDDIT_SUBS = ["developersIndia", "IndianDevelopers", "techjobs", "DeveloperJobs", "developerjobs", "softwareengineerjobs", "devjobs",
                "WebDeveloperJobs", "hiring", "forhire", "remotejs", "RemoteJobs", "ProgrammingJobs", "StartUpIndia", "indianstartups",
                "IndiaJobSearch", "gurgaon", "reactjs", "node", "startups", "jobbit"]
_ARCTIC = "https://arctic-shift.photon-reddit.com/api/posts"


def _arctic(url: str) -> list[dict] | None:
    """arctic-shift sometimes answers with an error body instead of posts: retry, and return None (not []) when it never works."""
    for attempt in range(3):
        d = http_get(url, timeout=40, quiet=True)
        if isinstance(d, dict) and isinstance(d.get("data"), list):
            return d["data"]
        time.sleep(2 + attempt * 3)
    return None


def _reddit_to_post(p: dict, sub: str, rules: dict, max_days: int) -> dict | None:
    title, body = p.get("title", "") or "", p.get("selftext", "") or ""
    low = (title + " " + body).lower()
    tl = title.lower()
    if sub.lower() in ("forhire", "hiring", "slavelabour") and "hiring" not in tl:
        return None
    if re.search(r"\[for hire\]|\[for-hire\]|\[task\]|\bfor hire\b|\[(?:discussion|question|meta|advice|help|rant|news)\]", tl) \
            or "looking for work" in low or tl.rstrip().endswith("?"):
        return None
    if len(re.sub(r"\[[^\]]*\]\([^)]*\)|https?://\S+", "", body).strip()) < 80:
        return None                                    # title-only / link-only post: no role details, nothing to judge
    if not re.search(r"\bhiring\b|\[hiring\]|looking for (?:a|an|\d+)\b|\bneed (?:a|an)\b|seeking (?:a|an)\b|\bopening|\bvacanc|position\b|join (?:our|us)", tl):
        return None                                    # the title must announce an opening, not discuss the job market
    created = p.get("created_utc") or 0
    if created and (time.time() - float(created)) / 86400 > max_days:
        return None
    if not _HIRING_RE.search(low) or not (stack_hits(low, rules) or re.search(r"developer|engineer", low)):
        return None
    author = p.get("author", "")
    if not author or author in ("[deleted]", "AutoModerator"):
        return None
    return {"source": f"Reddit r/{p.get('subreddit') or sub}", "poster_name": author, "poster_role": "Poster (Reddit)",
            "poster_url": f"https://reddit.com/user/{author}",
            "post_url": "https://reddit.com" + (p.get("permalink") or f"/comments/{p.get('id', '')}"),
            "post_text": (title + "\n\n" + body)[:1800], "skills_found": _extract_skills(low, rules), "location": "",
            "posted_at": datetime.fromtimestamp(float(created), timezone.utc).strftime("%Y-%m-%d") if created else ""}


def collect_reddit_posts(rules: dict) -> list[dict]:
    """Hiring posts on Reddit via arctic-shift (Reddit itself blocks logged-out and datacenter access). Pages back up to
    REDDIT_PAGES × 100 posts per sub so a missed run doesn't lose posts on busy subs like r/developersIndia."""
    out: list[dict] = []
    seen: set[str] = set()
    max_days = POST_MAX_DAYS
    pages = int(os.environ.get("REDDIT_PAGES", "3" if SCAN_MODE == "full" else "1"))
    for sub in _REDDIT_SUBS:
        n0, before, failed = len(out), "", False
        for _pg in range(pages):
            items = _arctic(f"{_ARCTIC}/search?subreddit={sub}&limit=100&sort=desc" + (f"&before={before}" if before else ""))
            if items is None:
                failed = True
                break
            for p in items:
                post = _reddit_to_post(p, sub, rules, max_days)
                if post and post["post_url"] not in seen:
                    seen.add(post["post_url"])
                    out.append(post)
            if len(items) < 100:
                break
            oldest = min(float(p.get("created_utc") or 0) for p in items)
            if not oldest or (time.time() - oldest) / 86400 > max_days:
                break
            before = str(int(oldest))
            time.sleep(0.4)
        print(f"[reddit] r/{sub}: {len(out) - n0} candidate posts" + (" (arctic-shift unavailable)" if failed else ""))
        time.sleep(0.4)
    return out


def _rsc_objects(html: str, key: str) -> list[dict]:
    """Objects stored under "key": {...} in a Next.js app-router page (the self.__next_f.push payload)."""
    txt = "".join(json.loads('"' + m + '"') for m in re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html or ""))
    # long strings are sent as separate text rows ("35:T1a4,<text>") and referenced as "$35" inside the objects
    raw, texts = txt.encode("utf-8"), {}
    for m in re.finditer(rb"(?:^|\n|\})([0-9a-f]{1,6}):T([0-9a-f]{1,8}),", raw):
        start = m.end()
        texts["$" + m.group(1).decode()] = raw[start:start + int(m.group(2), 16)].decode("utf-8", "replace")
    dec, out = json.JSONDecoder(), []
    for m in re.finditer(r'"' + re.escape(key) + r'":\{', txt):
        try:
            o = dec.raw_decode(txt, m.end() - 1)[0]
        except ValueError:
            continue
        if isinstance(o, dict):
            o = {k: (texts.get(v, v) if isinstance(v, str) and re.fullmatch(r"\$[0-9a-f]{1,6}", v) else v) for k, v in o.items()}
        out.append(o)
    return out


# Aggregators of hiring posts (user, 2026-12-06: "gather all those job boards which are gathering hiring posts from
# LinkedIn, X, Reddit … so we keep finding unique posts"). Each item still goes through the normal post vetting.
_FEED_COMPANY_NAME = re.compile(r"\bjobs?\b|careers?\b|hiring|vacanc|openings|opportunit|remote ?(?:work|or)|talent ?(?:hub|pool)|"
                                r"community|freelanc|recruit|staffing|placement|consult", re.I)


def _aggregated_post(platform: str, author: str, headline: str, author_type: str, author_url: str, post_url: str, text: str,
                     date: str, location: str, company: str, rules: dict) -> dict | None:
    """Common shape for posts read from an aggregator. Company pages must be the hiring company itself."""
    if not (post_url and text):
        return None
    src = "X/Twitter" if platform.lower() in ("x", "twitter") or "twitter.com/" in post_url or "x.com/" in post_url else "LinkedIn"
    fol = re.search(r"([\d,]+)\s*followers", headline or "")
    followers = int(fol.group(1).replace(",", "")) if fol else 0
    if author_type == "company":
        if _FEED_COMPANY_NAME.search(author or ""):
            return None                                 # "OpenJobs", "Careers Page Official", "… Community": a job feed
        if company and _company_key(company) and _company_key(company) not in _company_key(author or "") \
                and _company_key(author or "") not in _company_key(company):
            return None                                 # a page sharing another company's opening
        role = "Company page"
    else:
        role = headline or ""
    return {"source": src, "poster_name": author or "", "poster_role": role, "poster_url": (author_url or "").split("?")[0],
            "post_url": post_url.split("?")[0], "post_text": unicodedata.normalize("NFKC", text)[:1800],
            "skills_found": _extract_skills(text, rules), "location": location or "", "posted_at": (date or "")[:10],
            "_headline": role or None, "_followers": followers}


def collect_jobboardpage(rules: dict) -> list[dict]:
    """jobboardpage.com — public feed of LinkedIn / X hiring posts with the original post link and the author's headline.
    India + remote engineering posts of the last 7 days, newest first; stops paging at posts already stored."""
    if SCAN_MODE != "posts" and not _due("jobboardpage_at", 6):
        return []
    conn = get_db()
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    conn.close()
    out, seen, pages = [], set(), 0
    for base in ({"location": "India", "role": "Engineering", "time": "7d"}, {"remote": "true", "role": "Engineering", "time": "7d"}):
        for pg in range(1, int(os.environ.get("JBP_PAGES", "25")) + 1):
            h = http_get_text("https://jobboardpage.com/?" + urllib.parse.urlencode({**base, "page": pg}), 30, quiet=True)
            pages += 1
            items = _rsc_objects(h, "post")
            if not items:
                break
            fresh = 0
            for it in items:
                u = (it.get("post_url") or "").split("?")[0]
                if not u or u in seen:
                    continue
                seen.add(u)
                if u in known:
                    continue
                fresh += 1
                p = _aggregated_post(it.get("source_platform", ""), it.get("author_name", ""), it.get("author_headline", ""),
                                     it.get("author_type", ""), it.get("author_url", ""), u, it.get("content", ""),
                                     it.get("posted_at", ""), it.get("location_raw") or it.get("location_country") or "",
                                     it.get("company_name") or "", rules)
                if p:
                    out.append(p)
            if not fresh and pg > 2:
                break                                   # newest first: a page of known posts means the rest is known too
            time.sleep(1.2)
    _kv_set("jobboardpage_at", now_utc())
    print(f"[jobboardpage] {pages} pages → {len(seen)} posts, {len(out)} new from people / hiring companies")
    return out


def _ago_date(txt: str) -> str:
    """'2h' / '3d' / '45m' / '1w' → ISO date."""
    m = re.match(r"\s*(\d+)\s*([mhdw])", txt or "")
    if not m:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    n, u = int(m.group(1)), m.group(2)
    delta = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n)}[u]
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%d")


def collect_hiringfeed(rules: dict) -> list[dict]:
    """hiringfeed.app — public feed of X hiring posts by the people hiring (original tweet link, role, company, stack, place)."""
    if SCAN_MODE != "posts" and not _due("hiringfeed_at", 6):
        return []
    conn = get_db()
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    conn.close()
    out, seen = [], set()
    views = [f"/?role=engineering&stack={st}&t=7d" for st in ("react", "node", "typescript", "javascript", "python")] + \
            ["/?role=engineering&level=junior&t=7d", "/?role=engineering&level=mid&t=7d", "/?role=engineering&loc=remote&t=7d"]
    for v in views:
        h = http_get_text("https://www.hiringfeed.app" + v, 30, quiet=True, limit=3_000_000)
        for pid, art in re.findall(r'<article[^>]*data-post="(\d+)"[^>]*>(.*?)</article>', h or "", re.S):
            st = re.search(r'href="(https://x\.com/([A-Za-z0-9_]+)/status/\d+)"', art)
            if not st or st.group(1) in seen:
                continue
            u = st.group(1)
            seen.add(u)
            if u in known:
                continue
            def _t(rx):
                m = re.search(rx, art, re.S)
                return htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
            title = _t(r'class="post-title[^"]*">(.*?)<span')
            company = _t(r'aria-describedby="company-\d+"[^>]*>(.*?)</span>')
            facts = [htmllib.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<li>(.*?)</li>", art, re.S)]
            body = _t(r'class="quote-text[^"]*">(.*?)</div>')
            author = _t(r'class="post-author[^"]*"[^>]*>(.*?)</a>') or st.group(2)
            text = f"{body}\n\nRole: {title}" + (f" · {company}" if company else "") + (f"\nDetails: {' · '.join(facts)}" if facts else "")
            p = _aggregated_post("x", author, "", "person", f"https://x.com/{st.group(2)}", u, text,
                                 _ago_date(_t(r'class="term-gutter[^"]*">(.*?)</div>')), facts[0] if facts else "", company, rules)
            if p:
                out.append(p)
        time.sleep(1.5)
    _kv_set("hiringfeed_at", now_utc())
    print(f"[hiringfeed] {len(views)} views → {len(seen)} X posts, {len(out)} new")
    return out


def _li_activity_date(url: str) -> str:
    """LinkedIn activity ids carry their creation time: id >> 22 = milliseconds since 1970."""
    m = re.search(r"activity[-:](\d{16,20})", url or "")
    if not m:
        return ""
    try:
        return datetime.fromtimestamp((int(m.group(1)) >> 22) / 1000, timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OverflowError, OSError):
        return ""


_LI_HIRING_SLUG = re.compile(r"hiring|wearehiring|nowhiring|job|opening|vacanc|career|recruit|developer|engineer|react|node|"
                             r"fullstack|full-stack|frontend|backend|javascript|typescript|nextjs|mern|python|sde", re.I)


def collect_li_related(rules: dict) -> list[dict]:
    """Every public LinkedIn post page lists "More Relevant Posts". Starting from fresh hiring posts we already accepted,
    follow those links (hiring-looking ones from the last 14 days) to reach posts no search returned."""
    if SCAN_MODE != "posts" and not _due("li_related_at", 3):
        return []
    conn = get_db()
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    seeds = [r[0] for r in conn.execute("SELECT post_url FROM posts WHERE source='LinkedIn' AND post_url LIKE '%linkedin.com/posts/%' "
                                        "ORDER BY created_at DESC LIMIT ?", (int(os.environ.get("LI_RELATED_SEEDS", "15")),))]
    conn.close()
    queue, seen_u, out = list(seeds), set(seeds), []
    fetched, cap = 0, int(os.environ.get("LI_RELATED_FETCH", "160"))
    while queue and fetched < cap:
        u = queue.pop(0)
        time.sleep(1.2)
        h = http_get_text(u, 25, quiet=True)
        fetched += 1
        if not h:
            continue
        for link in re.findall(r'href="(https://(?:[a-z]{2,3}\.)?linkedin\.com/posts/[^"?#]+)', h):
            link = re.sub(r"^https://[a-z]{2,3}\.linkedin", "https://www.linkedin", link)
            if link in seen_u or link in known:
                continue
            seen_u.add(link)
            d = _li_activity_date(link)
            if not _LI_HIRING_SLUG.search(link.rsplit("/", 1)[-1]) or (d and (days_ago(d) or 0) > 14):
                continue
            queue.append(link)
        if u not in seeds:                               # a new post: read it like any searched one (same page)
            p = _li_public_post(u, rules, h)
            if p:
                p["posted_at"] = p.get("posted_at") or _li_activity_date(u)
                out.append(p)
    _kv_set("li_related_at", now_utc())
    print(f"[linkedin-related] {len(seeds)} seed posts → {fetched} pages read → {len(out)} new readable posts")
    return out


def collect_onlyhiring(rules: dict) -> list[dict]:
    """onlyhiring (a free public feed of AI-checked Reddit [Hiring] posts, incl. subs we don't poll): it gives the post ids;
    the full text and author come from arctic-shift, so every post goes through the same Reddit vetting."""
    d = http_get("https://onlyhiring.hassanaziz0012.workers.dev/api/jobs", timeout=40, quiet=True)
    rows = d.get("jobs", []) if isinstance(d, dict) else []
    keep = []
    for r in rows:
        if str(r.get("expired")).lower() == "true" or not r.get("redditUrl"):
            continue
        if r.get("role") not in (None, "", "web_development", "software_engineering", "software_development", "full_stack", "frontend", "backend") \
                and not re.search(r"react|node|next|typescript|javascript|full[\s-]?stack|front[\s-]?end|back[\s-]?end", str(r.get("title", "")), re.I):
            continue
        if (days_ago(str(r.get("postedAt", ""))[:10]) or 0) > POST_MAX_DAYS:
            continue
        blob = " ".join(str(r.get(k, "")) for k in ("title", "summary", "skills")).lower()
        if not re.search(r"react|node|next\.?js|typescript|javascript|mern|full[\s-]?stack|front[\s-]?end", blob):
            continue
        m = re.search(r"/comments/([a-z0-9]+)", r["redditUrl"])
        if m:
            keep.append(m.group(1))
    out = []
    for i in range(0, len(keep), 50):
        items = _arctic(f"{_ARCTIC}/ids?ids={','.join(keep[i:i + 50])}") or []
        for p in items:
            post = _reddit_to_post(p, p.get("subreddit", ""), rules, POST_MAX_DAYS)
            if post:
                post["source"] = f"Reddit r/{p.get('subreddit', '')}"
                out.append(post)
        time.sleep(0.5)
    print(f"[onlyhiring] {len(rows)} listed → {len(keep)} JS-stack ids → {len(out)} candidate posts")
    return out


_REDDIT_FEED: dict[str, bool] = {}


def reddit_author_is_feed(author: str) -> bool:
    """Rule 8b for Reddit: an account whose recent posts are mostly job ads is a job feed / reposter, not a hirer."""
    if author in _REDDIT_FEED:
        return _REDDIT_FEED[author]
    items = _arctic(f"{_ARCTIC}/search?author={urllib.parse.quote(author)}&limit=25&sort=desc") or []
    ads = sum(1 for p in items if re.search(r"\bhiring\b|\[hiring\]|job opening|we(?:'re| are) looking for|vacanc", (p.get("title") or "").lower()))
    feed = len(items) >= 5 and ads / len(items) >= 0.6 and len({(p.get("title") or "")[:30] for p in items}) >= 4
    _REDDIT_FEED[author] = feed
    return feed


# ── LinkedIn Jobs (public guest endpoint, no login) ─────────────────────────────
_LI_KEYWORDS = ["react developer", "node.js developer", "full stack developer", "software engineer", "software developer",
                "typescript developer", "next.js developer", "javascript developer", "mern stack developer", "frontend developer react", "backend developer node",
                "software engineer react", "software development engineer", "founding engineer", "react js", "nodejs",
                "frontend engineer", "backend engineer javascript", "full stack engineer startup", "web developer react",
                "software engineer typescript", "sde 1", "sde 2", "software engineer 2", "product engineer", "react native web"]
_LI_CARD = re.compile(r'data-entity-urn="urn:li:jobPosting:(\d+)".*?base-search-card__title[^>]*>\s*(.*?)\s*</h3>.*?'
                      r'base-search-card__subtitle[^>]*>(.*?)</h4>.*?job-search-card__location[^>]*>\s*(.*?)\s*</span>'
                      r'(?:.*?datetime="([\d-]+)")?', re.S)


def collect_linkedin_jobs(rules: dict) -> list[dict]:
    """LinkedIn public job cards → company name + role; the board page is never shown — verify_candidate only
    keeps the role if the company's own ATS posting (or an apply e-mail in the JD) is found."""
    out: list[dict] = []
    seen_ids: set[str] = set()
    light = SCAN_MODE == "light"
    if light:                                             # every 30 min: only roles posted in the last 24 h, all of India
        combos = [(k, "Worldwide", "r86400&f_WT=2", (0,)) for k in _LI_KEYWORDS[:4]] + \
                 [(k, "India", "r86400", (0, 25)) for k in _LI_KEYWORDS[:10]]
    else:                                                 # full scan: worldwide remote + India-remote FIRST (they were cut by
        combos = [(k, "Worldwide", "r1209600&f_WT=2", (0, 25)) for k in _LI_KEYWORDS[:8]] + \
                 [(k, "India", "r1209600&f_WT=2", (0, 25, 50)) for k in _LI_KEYWORDS[:12]] + \
                 [(k, "India", "r1209600", (0, 25, 50, 75, 100, 125, 150, 175)) for k in _LI_KEYWORDS]   # the deadline when last)
    deadline = time.time() + int(os.environ.get("LINKEDIN_BUDGET_SECS", "110" if light else "480"))

    def fetch(kv):
        k, loc, tpr, starts = kv
        res = []
        if time.time() > deadline:
            return res
        for start in starts:
            h = ""
            for attempt in range(3):                              # LinkedIn answers 429 when hit too fast → back off
                h = http_get_text("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
                                  f"keywords={urllib.parse.quote(k)}&location={urllib.parse.quote(loc)}&f_TPR={tpr}&f_E=2%2C3%2C4&start={start}",
                                  timeout=25, quiet=True)
                if h:
                    break
                time.sleep(2 + attempt * 3)
            if not h or "base-search-card" not in h:
                break
            res.append(h)
            time.sleep(0.8)
        return res
    with ThreadPoolExecutor(2) as ex:
        pages = [p for r in ex.map(fetch, combos) for p in r]
    cards = []
    for html_page in pages:
        for blk in html_page.split("<li>")[1:]:
            m = _LI_CARD.search(blk)
            if not m:
                continue
            jid, title, comp, loc, date = m.groups()
            if jid in seen_ids:
                continue
            seen_ids.add(jid)
            slug_m = re.search(r'linkedin\.com/company/([^"?/]+)', comp)
            comp = re.sub(r"<[^>]+>", "", comp).strip()
            if slug_m:
                _li_register_company(slug_m.group(1), comp)
            title = htmllib.unescape(re.sub(r"<[^>]+>", "", title)).strip()
            loc = htmllib.unescape(loc).strip()
            if not _board_ok(title, comp, loc, rules) or not _fresh_enough(date or "", rules, loc):
                continue
            cards.append((jid, title, comp, loc, date or ""))
    def detail(c):
        jid, title, comp, loc, date = c
        h = ""
        for attempt in range(3):
            h = http_get_text(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}", timeout=25, quiet=True)
            if h:
                break
            time.sleep(2 + attempt * 3)
        time.sleep(0.5)
        m = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', h or "", re.S)
        jd = _html_to_text(m.group(1)) if m else ""
        if not date:                                        # "2 days ago" on the posting itself
            ago = re.search(r'posted-time-ago__text[^>]*>\s*(\d+)\s+(minute|hour|day|week|month)s?\s+ago', h or "")
            if ago:
                n, unit = int(ago.group(1)), ago.group(2)
                days = {"minute": 0, "hour": 0, "day": n, "week": 7 * n, "month": 30 * n}[unit]
                date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
                c = (jid, title, comp, loc, date)
        poster = None                                       # "Direct message the job poster" = the real recruiter / hiring manager
        pm = re.search(r'message-the-recruiter.*?href="(https://[a-z.]*linkedin\.com/in/[^"?]+)[^"]*".*?<span class="sr-only">\s*([^<]+?)\s*(?:<|$)',
                       h or "", re.S)
        if pm:
            poster = {"url": pm.group(1).replace("in.linkedin.com", "www.linkedin.com"), "name": htmllib.unescape(pm.group(2)).strip()}
        offsite = "offsite-apply" in (h or "")              # "Apply on company website" (vs Easy Apply inside LinkedIn)
        return c, jd, poster, offsite
    with ThreadPoolExecutor(3) as ex:
        for (jid, title, comp, loc, date), jd, poster, offsite in ex.map(detail, cards):
            if len(jd) < 200:
                continue
            j = _job(comp, title, f"https://www.linkedin.com/jobs/view/{jid}", "linkedin_jobs", rules,
                     location=loc, date=date, jd_text=jd, board="LinkedIn",
                     reason="LinkedIn Jobs · apply on company site" if offsite else "LinkedIn Jobs · Easy Apply")
            j["li_poster"] = poster
            j["li_offsite"] = offsite
            out.append(j)
    out.sort(key=lambda j: not j.get("li_offsite"))         # company-site roles first: they are the ones we can link
    print(f"[linkedin-jobs] {len(cards)} cards → {len(out)} with full JD")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  POST VETTING — only genuine hiring posts by the people doing the hiring
# ═══════════════════════════════════════════════════════════════════════════
_HIRING_RE = re.compile(r"\b(we(?:'re| are)\s+(?:hiring|looking|expanding)|is hiring|are hiring|(?<!\w)hiring\b(?!\s+(?:round|process|manager|season))|"
                        r"vacanc|join (?:us|our team|the team)|send (?:your )?(?:cv|resume|profile)|dm me|\bopenings?\b|\bopen roles?\b|\bopen positions?\b|"
                        r"recruiting|looking for (?:a|an|talented|experienced|passionate|skilled|strong|motivated)\b)", re.I)
_FEED_HEADLINE = re.compile(r"hiring solutions|client coordinator|consulting|helping people find|dream jobs?|job (?:alerts?|updates?|portal|board|feed|vacanc)|jobs? (?:and|&) (?:career|internship)|daily jobs?|"
                            r"placement|staffing|consultanc|manpower|recruitment (?:agency|services|firm)|opportunit(?:y|ies) (?:hub|for)|"
                            r"career guidance|freelance(?:r| platform)|hiring updates|off[- ]campus|referral (?:group|community)", re.I)
def _feed_or_agency(who: str, rules: dict) -> bool:
    """Reject job feeds, staffing accounts and authors at excluded employers."""
    w = (who or "").lower()
    if not w:
        return False
    if _FEED_HEADLINE.search(w):
        return True
    # a person's headline ("Senior Technical Recruiter at Acme"): only the EMPLOYER part can make them an agency —
    # "recruiter" is their job title, and in-house recruiters are exactly who we want (bug found 2026-12-06)
    emp = re.split(r"\s(?:at|@)\s|\s@|@", w, maxsplit=1)
    if len(emp) == 2:
        return bool(employer_exclusion(emp[1].split("|")[0].strip(), "", rules))
    if re.search(r"recruit|talent|\bhr\b|human resources|people", w) and not re.search(r"recruitment|staffing|placement|consult", w):
        return False                                    # a bare job title ("Technical Recruiter | Hiring for startups")
    return bool(employer_exclusion(w, "", rules))


_SEEKER_TEXT = re.compile(r"refer me|can anyone refer|my resume|available for hire|for hire\b|open to work|#opentowork|available immediately|looking for (?:my next|a new|new) (?:role|opportunit|position|job)|"
                          r"(?:actively )?(?:seeking|looking for) (?:a )?(?:new )?(?:role|opportunit|position|job)s? (?:as|in|for|where)|"
                          r"i(?:'m| am) (?:currently )?(?:looking|available|seeking)", re.I)
_FEED_TEXT = re.compile(r"\bclient\s*:|\bw-?2\b|\b1099\b|#?job ?alert|like,? (?:share|comment)|tag (?:someone|a friend)|"
                        r"follow (?:me|us|the page) for|join (?:my|our) (?:whatsapp|telegram|community|group)|walk[- ]?in|"
                        r"our client|client requirement|\bbench\b|\bc2c\b|corp[- ]to[- ]corp", re.I)
_POSTER_TITLE = re.compile(r"founder|co-?founder|\bceo\b|\bcto\b|\bcpo\b|\bcoo\b|chief|owner|president|"
                           r"head of|\bvp\b|director|recruit|talent|\bhr\b|human resources|people (?:ops|operations|partner|team|and culture)|"
                           r"hiring manager|engineering manager|tech lead|\bengineer\b|\bdeveloper\b|\bsde\b|\bswe\b|"
                           r"\bengineering\b|\blead(?:er|ing)?\b|\bhead\b|\bmanager\b|\bpartner\b|\bstaff\b|\barchitect\b", re.I)
_POST_NEG = ["designer", "ui/ux", "ux", "sales", "marketing", "devops", "data scientist", "ml engineer", "qa", "tester",
             "intern", "interns", "internship", "internships", "freelance", "freelancer", "robotics",
             "embedded", "firmware", "ai engineer", "machine learning", "data engineer", "cloud engineer", "forward deployed",
             "security engineer", "project manager", "product manager", "customer success", "solutions engineer", "support engineer",
             "video editor", "artist", "blender", "seo", "bde", "telecaller", "graphic", "content writer", "react native"]
_NOT_HIRING = re.compile(r"open[- ]sourced|applications in just|would you ignore|interviews i asked|i didn'?t start|winning a new website|"
                         r"thrilled to announce|excited to announce|congratulations|proud to share|we(?:'ve| have) launched|"
                         r"for client\b|on behalf of|help(?:ing)? (?:you|companies|startups) (?:hire|find)|turing\b", re.I)
_SENIOR_HEAD = re.compile(r"\b(senior|sr\.?|staff|principal|distinguished|architect|director|head of|vp|lead)\b", re.I)


_DEV_ROLE = re.compile(r"\b(?:react(?:\.?js)?|node(?:\.?js)?|next\.?js|mern|mean|javascript|typescript|full[\s-]?stack|front[\s-]?end|back[\s-]?end|"
                       r"software (?:engineer|developer)|web developer|sde[\s-]?\d?|founding engineer|ui developer|developers?|engineers?)\b", re.I)
_BAD_ROLE = re.compile(r"\b(?:manager|head of|team lead(?:er)?|tech lead|\blead\b|cto|vp|director|graduates?|b\.?tech|freshers?|trainee|apprentice|"
                       r"angular|laravel|php|wordpress|shopify|flutter|android|ios|\.net|golang|ruby|app developer|"
                       r"qa\b|tester|analyst|executive|specialist)\b", re.I)
_CONTACT_ROUTE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\bdm\b|direct message|message me|reach out|get in touch|contact (?:me|us)|"
                            r"send (?:your |an? )?(?:cv|resume|profile|portfolio|application)|share (?:your )?(?:cv|resume|profile)|"
                            r"drop (?:your )?(?:cv|resume)|whatsapp|ping me|(?:call|text)\s*[:\-]?\s*\+?\d[\d ]{8,}|\+?\d[\d -]{9,}\d|"
                            r"apply (?:here|now|at|via|through|on|link)\b[\s\S]{0,80}?https?://|https?://\S*(?:apply|careers?|jobs?|forms?)\S*|"
                            r"lnkd\.in/\S+|forms\.gle/\S+|(?:apply|application) link[\s\S]{0,20}(?:below|in (?:the )?comments?)|"
                            r"link (?:is )?in (?:the )?(?:first )?comments?|inbox me|\bdm(?:'?s)? (?:are )?open", re.I)
POST_MAX_DAYS = int(os.environ.get("POST_MAX_DAYS", "30"))
_ENTRY_TEXT = re.compile(r"\bfreshers?\b|\bfresh graduates?\b|\b0\s*(?:-|–|to)\s*(?:6\s*months?|1\s*(?:years?|yrs?)|2\s*(?:years?|yrs?))\b|"
                         r"\b0\s*(?:-|–|to)\s*[12]\b|6\s*months?\s*(?:-|–|to)\s*1\s*(?:years?|yrs?)|"
                         r"\b(?:0|zero)\s*(?:\+)?\s*(?:years?|yrs?)\b|\b(?:[1-9]|1[0-1])\s*months?\s*(?:of\s+)?(?:experience|exp)\b|"
                         r"entry[- ]level|batch of 20\d\d|20\d\d (?:batch|graduates?|pass[- ]?outs?)|\bcampus (?:hire|drive)\b", re.I)


def _exp_ranges(text: str):
    try:
        return [(a, b) for a, b in parse_experience(text)]
    except Exception:
        return []


_MONTHLY = re.compile(r"(?:per\s*month|/\s*month|\bpm\b|monthly|a month|p\.m\.|per\s*mo\b)", re.I)
_AMT = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k|lpa|lakhs?|l\b)?|\b([\d.]+)\s*(k|lpa|lakhs?)\b", re.I)


def post_salary_lpa(text: str):
    """Highest INR salary found in the post, in LPA. Monthly figures (₹15,000–20,000 per month, 50K, up to ₹35,000)
    are annualised; figures with no period and under ₹10 lakh are treated as monthly."""
    best = None
    for line in re.split(r"\n", text):
        if not re.search(r"salary|ctc|stipend|pay|package|compensation|₹|\brs\b|inr|\d\s*k\b|lpa|lakh", line, re.I):
            continue
        vals = []
        for m in _AMT.finditer(line):
            num = m.group(1) or m.group(3)
            unit = (m.group(2) or m.group(4) or "").lower()
            try:
                v = float((num or "").replace(",", ""))
            except ValueError:
                continue
            if unit in ("lpa", "l") or unit.startswith("lakh"):
                vals.append(v)
            elif unit == "k":
                vals.append(v * 1000 * 12 / 1e5 if (_MONTHLY.search(line) or v < 200) else v * 1000 / 1e5)
            elif v >= 1e6:
                vals.append(v / 1e5)
            elif v >= 1000:
                vals.append(v * 12 / 1e5)            # ₹35,000 → monthly
        # "15-20K" style range where the second number carries the K
        for m in re.finditer(r"(\d{1,3})\s*(?:-|–|to)\s*(\d{1,3})\s*k\b", line, re.I):
            vals.append(float(m.group(2)) * 1000 * 12 / 1e5)
        if vals:
            top = max(vals)
            best = top if best is None else max(best, top)
    return best


_BLOCK_WORDS = re.compile(r"\b(?:rust|golang|go lang|c\+\+|c#|\.net|asp\.net|laravel|codeigniter|angular(?:js)?|django|flask|flutter|kotlin|swift|ruby|rails|"
                          r"php|spring|hibernate|wordpress|shopify|salesforce|sap|scala|elixir|erlang|haskell|unity)\b", re.I)
_SOFT = re.compile(r"good to have|nice to have|plus\b|familiar|advantage|bonus|preferred|optional|or\b.*\b(?:node|react|next)|\b(?:node|react|next)", re.I)
_ONSITE = re.compile(r"face[- ]to[- ]face|walk[- ]in|local (?:candidates|applicants)|\bwfo\b|work from office|on-?site|in[- ]office|office[- ]based|"
                     r"(?:must|should) (?:be )?(?:based|located|reside)|only .{0,25}\bbased\b|local (?:candidates|applicants)", re.I)
_REMOTE_OK = re.compile(r"\bremote\b|work from home|\bwfh\b|hybrid|anywhere", re.I)
_NOT_INDIA = re.compile(r"\b(?:egypt|saudi|riyadh|jeddah|uae|dubai|abu dhabi|qatar|kuwait|bahrain|oman|nigeria|philippines|pakistan|bangladesh|"
                        r"sri lanka|poland|brazil|mexico|turkey|israel|germany|france|netherlands|singapore|malaysia|australia)\b|#egypt", re.I)
# Contract roles are welcome (user, 2026-11-29) — only trials, stipends, part-time, unpaid, commission and internships are gigs.
_GIG = re.compile(r"\btrial (?:period|task|basis|project)|\bpaid trial|stipend|part[- ]time|unpaid|\bfreelance|internship|\bintern\b|"
                  r"project[- ]based|commission[- ]based|\bon commission\b|commission only", re.I)
# The author is the one hiring ("we're hiring", "my team is hiring", "I'm looking for a React developer to join…",
# "DM me for a referral"). Used to keep these apart from job SEEKERS, whose posts also say "I'm looking…" / "I am a developer".
_HIRER_VOICE = re.compile(r"\bwe(?:'re| are)\s+(?:hiring|looking for|growing|expanding|building)|\bmy team (?:is|are) (?:hiring|growing|looking)|"
                          r"\bour team (?:is|are) (?:hiring|growing|looking)|\bi(?:'m| am) hiring|\blooking to hire\b|"
                          r"\b(?:i'm|i am|we're|we are) looking for (?:a|an|talented|experienced|skilled|strong|passionate|motivated|\d+)\b[^.\n]{0,50}"
                          r"\b(?:developers?|engineers?|sdes?)\b[^.\n]{0,40}\b(?:to join|for (?:my|our)|at\b|in (?:my|our))|"
                          r"\b(?:dm|message|ping) me for (?:a |the )?referral|\bhappy to refer\b|\bi can refer\b|\bwe have (?:an? )?openings?\b", re.I)
_HARD_SEEKER = re.compile(r"open to work|#opentowork|refer me\b|can anyone refer|hire me\b|my resume\b|available for hire|"
                          r"looking for (?:my next|a new|new) (?:role|opportunit|position|job)|laid off|seeking (?:a )?(?:new )?(?:job|role|opportunit)", re.I)
_FRESHER_WELCOME = re.compile(r"[,;(]?\s*(?:\(?\s*)?(?:even |also )?freshers?(?: with [^.,;)\n]{0,40})?\s+(?:are |can |may )?(?:also |too )?"
                              r"(?:welcome|apply|encouraged|considered)\w*\s*\)?", re.I)


def _soften_fresher_welcome(text: str) -> str:
    """'1-3 years, freshers with strong projects also welcome' is a genuine 1-3 yr role (CLAUDE.md rule 4): drop the welcome phrase
    so the entry-level checks don't fire, but only when the post states a real 1-3 yr minimum."""
    if not _FRESHER_WELCOME.search(text):
        return text
    mins = [lo for lo, _hi in _exp_ranges(text) if lo is not None]
    return _FRESHER_WELCOME.sub(" ", text) if mins and 1 <= min(mins) <= 3 else text


_ROLE_AFTER = re.compile(r"(?:hiring|looking for|seeking|role|position|opening|vacancy|title)\s*[:\-–|]?\s*(?:an?\s+|for\s+(?:an?\s+)?)?([^\n.,!?(|:;]{3,70})", re.I)


def _role_text(low: str) -> str:
    """The role being hired, not the company blurb: phrases after 'hiring / role: / position:' plus the first line."""
    first = low.strip().split("\n", 1)[0][:160]
    if first.count("|") >= 2:                          # HN / sheet / Reddit style "Company | Role | Location | …": the title line itself
        return " | ".join(first.split("|")[:3])
    roles = [m.group(1) for m in _ROLE_AFTER.finditer(low[:700])]
    return " | ".join(roles) if roles else first
_FIRST_PERSON_SEEKER = re.compile(r"\babout me\b|\bi had been\b|\bi was laid off\b|laid off|\bmy (?:experience|skills|resume|cv|portfolio|projects)\b|"
                                  r"\bi(?:'m| am) (?:really |highly |currently |also )*(?:looking|urgently|proficient|seeking|available|a )|"
                                  r"urgently looking for a job|\bany suggestions\b|exhausted|\bi have (?:built|worked|been)\b|\bhire me\b", re.I)
_STRONG_HIRING = re.compile(r"\bwe(?:'re| are)\s+(?:hiring|looking|expanding|seeking|building)|\b(?:is|are)\s+hiring|#hiring|\bhiring\s*[:|!\-–]|now hiring|hiring alert|"
                            r"\bopenings?\b|\bvacanc|join (?:us|our)|to join our|\bwe need\b|\bi(?:'m| am) hiring|\bhiring (?:a|an|for)\b|looking to hire|apply (?:now|here)|send (?:your |an? )?(?:cv|resume)", re.I)


def _post_full_text_checks(text: str, low: str, p: dict, rules: dict):
    """Reads the WHOLE post, not just the title. Returns a rejection reason or ''."""
    first = low[:200]
    hirer = bool(_HIRER_VOICE.search(low))
    if _HARD_SEEKER.search(low) or (not hirer and (re.match(r"\s*(?:looking for|seeking|need|want)\b[^\n]{0,60}(?:role|job|position|opportunit)", first)
                                                    or _FIRST_PERSON_SEEKER.search(low))):
        return "job-seeker post (the author is looking for a job)"
    structured = str(p.get("source", "")).startswith(("Hiring sheet", "HN"))
    if not structured and not hirer and not _STRONG_HIRING.search(low):
        return "no clear 'we are hiring' statement"
    lpa = post_salary_lpa(text)
    if lpa is not None and lpa < rules.get("compensation", {}).get("india_min_lpa", 15):
        return f"salary stated in the post is ~{lpa:.1f} LPA — below your floor"
    if _GIG.search(low):
        return "trial / contract / part-time / intern wording"
    if _NOT_INDIA.search(low) and not re.search(r"india|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|noida|gurugram|chennai", low):
        return "role is for another country"
    core_w = re.compile(r"node|react|next|typescript|javascript|mern", re.I)
    for line in re.split(r"\n|(?<=[.!?])\s+", text):
        if _BLOCK_WORDS.search(line) and not _SOFT.search(line) and not core_w.search(line):
            return f"requires another stack ({_BLOCK_WORDS.search(line).group(0).lower()})"
    if re.search(r"\b(?:us|canada|europe|uk|latam|emea)\b[^\n]{0,30}\b(?:us|canada|europe|uk|latam|emea)\b", low[:260]) and not re.search(r"india|asia|apac", low[:400]):
        return "regions listed do not include India"
    return ""


def _post_age_days(p: dict):
    d = (p.get("posted_at") or "")[:10]
    if d:
        a = days_ago(d)
        if a is not None:
            return a
    m = re.search(r"activity-(\d{16,19})|urn:li:activity:(\d{16,19})", str(p.get("post_url", "")))
    if m:
        ms = int(m.group(1) or m.group(2)) >> 22
        return max(0, int((time.time() * 1000 - ms) / 86_400_000))
    return None


_TEMPLATE_POST = re.compile(r"apply today or share this post|share this post with your network|click (?:on )?the link below to apply$", re.I)


_THIRD_PERSON_SHARE = re.compile(r"^\W*(?:[\w&.'\- ]{2,40}\s+)?(?:is|are)\s+(?:now\s+)?hiring\b|ready to take your career|"
                                 r"(?:latest|top|daily)\s+(?:job|hiring)\s+(?:openings|updates|alerts)|apply (?:fast|asap) before", re.I)
_COMMENT_BAIT = re.compile(r"comment\s*[\"'“]?\s*(?:interested|yes|me|cv|resume)", re.I)
_ENGAGEMENT_BAIT = re.compile(r"follow (?:me |us |the page |our page )?for (?:more|daily|regular)|"
                              r"drop (?:your )?(?:email|mail id|e-mail)|like (?:and|&) share|repost (?:to|for) (?:help|reach)", re.I)


# ── Where does a post's "apply here" link really go? (user, 2026-12-09: 7-8 posts from different accounts all used
#    one lnkd.in link that ended at jobnewspost.com/jobs, a job-search site promoting itself, not an opening.)
_PROMO_HOSTS = ("jobnewspost.com", "pulsjob.com", "bestkaam.com", "onlyfrontendjobs.com", "jobsfordevelopers.co.uk", "provio.in",
                "t.me", "telegram.me", "chat.whatsapp.com", "whatsapp.com", "wa.me", "youtube.com", "youtu.be")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.I)
_LINK_CACHE: dict[str, str] = {}


def resolve_post_link(u: str) -> str:
    """Follow lnkd.in / bit.ly / share.google / t.co … to the page a reader actually lands on (cached in kv)."""
    u = u.rstrip(".,;:!…")
    if _netloc(u) not in _SHORTENERS | {"share.google"}:
        return u
    if u in _LINK_CACHE:
        return _LINK_CACHE[u]
    hit = _plink_db(u)
    if hit:
        _LINK_CACHE[u] = hit
        return hit
    out, cur = u, u
    for _ in range(4):
        h = _netloc(cur)
        if h == "lnkd.in":                              # LinkedIn shows an interstitial page that names the target
            page = http_get_text(cur, timeout=12, quiet=True, limit=200_000)
            m = next((x for x in re.findall(r'href="(https?://[^"]+)"', page)
                      if not re.search(r"linkedin\.com|licdn\.com", x)), "")
            if not m:
                break
            cur = m.replace("&amp;", "&")
        elif h in _SHORTENERS | {"share.google"} or (h == "google.com" and "share.google" in cur):
            nxt = follow_redirect(cur, timeout=12)
            if not nxt or nxt == cur:
                break
            cur = nxt
        else:
            break
        out = cur
    _LINK_CACHE[u] = out
    if out != u:
        _plink_db(u, out)
    return out


def _plink_db(u: str, val: str | None = None) -> str:
    """Short-link cache in kv. Own connection with a short timeout: a caller may hold an open write transaction,
    so a locked database just means 'not cached' instead of waiting on ourselves."""
    try:
        c = sqlite3.connect(str(DB_PATH), timeout=2)
        try:
            if val is None:
                r = c.execute("SELECT v FROM kv WHERE k=?", ("plink:" + u,)).fetchone()
                return r[0] if r else ""
            c.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", ("plink:" + u, val))
            c.commit()
        finally:
            c.close()
    except Exception:
        pass
    return ""


def promo_link(u: str) -> bool:
    """A job-search site, job board search page, Telegram / WhatsApp group or video: someone promoting a channel, not an opening."""
    h = _netloc(u)
    if any(h == x or h.endswith("." + x) for x in _PROMO_HOSTS):
        return True
    if h in ("linkedin.com", "lnkd.in", "docs.google.com", "forms.gle", "forms.office.com", "forms.cloud.microsoft"):
        return False
    if is_aggregator(u):
        return True
    q = urllib.parse.urlparse(u)
    return bool(re.search(r"(?:^|&)(?:search|q|query|keywords?)=", q.query)) or q.path.rstrip("/").lower() in ("/search", "/job-search")


def post_links(text: str) -> list[str]:
    return [resolve_post_link(m.group(0)) for m in list(_URL_IN_TEXT.finditer(text or ""))[:5]]


def post_link_key(text: str) -> str:
    """The opening's own link (after short links are followed): two posts with the same one are the same opening."""
    for u in post_links(text):
        if _netloc(u) in ("linkedin.com", "lnkd.in") or promo_link(u):
            continue
        return norm_url(u)
    return ""


_FREE_MAIL = ("gmail", "yahoo", "outlook", "hotmail", "icloud", "rediffmail", "proton", "live", "aol", "zoho")


def post_company_key(text: str) -> str:
    """Best guess at the hiring company, for the 2-per-company cap ('Company: X', 'X is hiring', '… at X', e-mail domain)."""
    t = unicodedata.normalize("NFKC", text or "")
    for pat in (r"(?im)\bcompany(?:\s*name)?\s*[:\-–]\s*([^\n|,(]{2,50})",
                r"(?m)^\W*([A-Z][\w&.'\-]*(?: [A-Z][\w&.'\-]*){0,3})\s+(?:is|are)\s+(?:now\s+)?hiring\b",
                r"(?m)\b(?:hiring|join(?:ing)?|openings?)\b[^\n]{0,50}?\bat\s+([A-Z][\w&.'\-]+(?: [A-Z][\w&.'\-]+){0,2})"):
        m = re.search(pat, t)
        if m:
            k = _company_key(m.group(1))
            if len(k) >= 2 and k not in ("we", "our", "us", "the", "a"):
                return k
    for m in _MAIL_ANY.finditer(t.lower()):
        dom = m.group(0).split("@")[1].split(".")[0]
        if dom not in _FREE_MAIL:
            return _company_key(dom)
    return ""


_WEB_ROLE_HEAD = re.compile(r"full[\s-]?stack|front[\s-]?end|back[\s-]?end|web (?:developer|engineer|app)|react(?:\.?js)?\b(?!\s*native)|"
                            r"node[\s.]?js|next\.?js|mern|javascript|typescript|software (?:engineer|developer)|\bsde\b", re.I)
_MOBILE_ROLE = re.compile(r"\b(?:mobile (?:app(?:lication)? )?(?:developer|engineer|engineering|development)|android|ios|react[\s-]?native|"
                          r"flutter|kotlin|swift(?:ui)?|jetpack compose)\b", re.I)
_INFRA_ROLE = re.compile(r"\bgpus?\b|cloud (?:engineer|infrastructure|ops|architect)|infrastructure (?:engineer|ops)|devops|"
                         r"site reliability|\bsre\b|platform engineer|mlops|\bh100\b|kubernetes (?:admin|engineer)", re.I)
_PWD_ONLY = re.compile(r"\bpwd\b|persons? with disabilit|differently[- ]abled|divyang|(?:disability|disabled)[^\n.]{0,40}"
                       r"\b(?:only|exclusive|reserved|drive|hiring)\b|(?:only|exclusively|reserved) for[^\n.]{0,30}disab", re.I)
_JAVA_ROLE = re.compile(r"\bjava\b(?![\s-]*script)\s*(?:/\s*)?(?:full[\s-]?stack|developer|engineer|back[\s-]?end|spring|j2ee|\+|8\b|11\b|17\b|21\b)|"
                        r"#javafullstack\b|core java|\bjava\b(?![\s-]*script)[^\n]{0,15}\bspring", re.I)


_US_STATES = "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
_US_PLACE = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+)?,\s*(?:" + _US_STATES + r")\b")
_US_ONLY = re.compile(r"genuine visa|visa required|green ?card|\bgc\b|us citizens?|#?c2chiring|#usjobs|#uscitizenjobs|"
                      r"local [a-z]{2,15} candidates only|\bw2\b", re.I)
_ROUNDUP = re.compile(r"these \d+ (?:teams|companies|startups) (?:are|hiring)|teams hiring now|companies hiring now|"
                      r"and \d+ more\b|find yours(?: free)?|\d+ (?:job )?openings? (?:across|from) \d+ compan", re.I)


def post_role_problem(text: str) -> str:
    """Whole-post checks the role filters missed (user, 2026-12-09): disability-only, Java, mobile-only, cloud / GPU infra,
    US-only on-site roles, and round-up posts listing other companies' openings."""
    raw = unicodedata.normalize("NFKC", text or "")
    low = raw.replace("’", "'").lower()
    head = low[:450]
    india = re.search(r"\bindia\b|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|noida|gurugram|gurgaon|chennai|kolkata|ahmedabad|kochi|jaipur", low)
    if not india and (_US_PLACE.search(raw[:600]) or _US_ONLY.search(low)):
        return "US-only role (US city / visa / local candidates only)"
    if _ROUNDUP.search(low):
        return "round-up of other companies' openings (job-feed)"
    if _PWD_ONLY.search(low) and not re.search(r"regardless of[^.\n]{0,80}disabil|irrespective of[^.\n]{0,80}disabil", low):
        return "only for candidates with a disability (PwD)"
    if _JAVA_ROLE.search(low):
        return "Java role (Java full stack / Java developer)"
    if (_MOBILE_ROLE.search(head) or "mobile engineering" in low) and not _WEB_ROLE_HEAD.search(_MOBILE_ROLE.sub(" ", head)):
        return "mobile role (Android / iOS / React Native)"
    if _INFRA_ROLE.search(head) and not _WEB_ROLE_HEAD.search(head):
        return "cloud / GPU infrastructure role, not development"
    return ""


def post_link_problem(text: str) -> str:
    for u in post_links(text):
        if promo_link(u):
            return f"its link goes to a job-search / promo site ({_netloc(u)}), not an opening"
    return ""


def vet_post(p: dict, rules: dict) -> tuple[bool, str]:
    soft = _soften_fresher_welcome(p.get("post_text") or "")
    if soft != (p.get("post_text") or ""):
        p = {**p, "post_text": soft}
    low = unicodedata.normalize("NFKC", p.get("post_text") or "").replace("’", "'").lower()
    # "comment interested" alone is bait; a recruiter who also gives an e-mail / apply link is hiring (review, 2026-12-04)
    if _ENGAGEMENT_BAIT.search(low) or (_COMMENT_BAIT.search(low) and not _CONTACT_ROUTE.search(_COMMENT_BAIT.sub(" ", low))):
        return False, "engagement-bait post (comment / follow for more)"
    src, role = str(p.get("source", "")), (p.get("poster_role") or "")
    if src.startswith("Reddit"):
        body = (p.get("post_text") or "").split("\n\n", 1)[1] if "\n\n" in (p.get("post_text") or "") else ""
        if len(re.sub(r"\[[^\]]*\]\([^)]*\)|https?://\S+", "", body).strip()) < 80:
            return False, "title-only / link-only post (no role details)"
    if src in ("LinkedIn", "X/Twitter") and role != "Company page":
        own = re.search(r"\b(?:we|we're|our|us|my team|i'm hiring|i am hiring|i'm looking|i am looking|dm me|message me|ping me|refer)\b", low[:700])
        if _THIRD_PERSON_SHARE.search(low[:300]) and not re.search(r"\b(?:we|we're|our|my team)\b", low[:700]):
            # "UST is hiring …" from someone whose headline says they work at UST is the employer's own recruiter
            who = re.match(r"^\W*([\w&.'\- ]{2,40}?)\s+(?:is|are)\s+(?:now\s+)?hiring\b", low[:300])
            ck = _company_key(who.group(1)) if who else ""
            if not (ck and len(ck) >= 2 and ck in _company_key(role)):
                return False, "someone else's job shared in the third person (job-feed style)"
        # unknown author (user, 2026-12-06: "if it's a genuine hiring post, give them even if the author is unknown"):
        # no longer a reason on its own. Feeds are still caught by follower count, posting history, headline and
        # wording checks, and a post with no way to apply is still rejected further down.
        ap = p.get("_author_posts")
        if not role and not own and ap is not None and ap >= 600 and not _CONTACT_ROUTE.search(low):
            return False, "high-volume account with no way to apply (job-feed style)"
        if (p.get("_followers") or 0) >= 15000 and not re.search(r"\b(?:we|we're|our|my team)\b", low[:500]):
            return False, "large audience account sharing a job (job-feed style)"
    ok, why = _vet_post_base(p, rules)
    if not ok:
        return ok, why
    return _vet_post_strict(p, rules)


def _vet_post_strict(p: dict, rules: dict) -> tuple[bool, str]:
    """Final gate (user rule: ONLY real hiring posts by founders / recruiters / hiring managers — a named dev role
    at 1-3 yrs, a way to contact them, and nobody reposting other people's jobs)."""
    text = unicodedata.normalize("NFKC", p.get("post_text") or "").replace("’", "'")
    low = text.lower()
    head = low[:450]
    src = str(p.get("source", ""))
    role = p.get("poster_role") or ""
    age = _post_age_days(p)
    if age is not None and age > POST_MAX_DAYS:
        return False, f"older than {POST_MAX_DAYS} days ({age}d) — the role is usually filled"
    if _ENTRY_TEXT.search(re.sub(r"#\w+", " ", low)):          # "#freshersjobs" tags are reach, not the role
        return False, "entry-level wording (fresher / 0-1 yr / months of experience)"
    mx = _exp_ranges(text)
    if mx and all(hi is not None and hi <= 1 for lo, hi in mx):
        return False, "experience range tops out at 1 yr or less"
    why = _post_full_text_checks(text, low, p, rules)
    if why:
        return False, why
    _org_role = (p.get("_tr_org") or "") + " " + (p.get("poster_role") or "")
    if re.search(r"teamware|\bstaffing\b|\bconsultancy\b|manpower|talent solutions|hr solutions|recruitment", _org_role, re.I):
        return False, "staffing / recruitment agency"
    domains = [m.group(0).split("@")[1].split(".")[0] for m in _MAIL_ANY.finditer(low)]
    for who in (p.get("_tr_org"), p.get("poster_name"), p.get("poster_role"), *domains):
        if who and _feed_or_agency(who, rules):
            return False, "staffing / job-feed account"
    if _TEMPLATE_POST.search(low) or re.search(r"^\s*we're #hiring a new [^\n]{3,120}\.\s*apply", low):
        return False, "auto-generated company-page job card"
    if re.search(r"welcom(?:e|ing)\b.{0,40}\b(?:to the team|to \w+ as)|joined (?:us|our team) as|\bnew (?:joiner|hire)s?\b|work anniversary|birthday", head):
        return False, "welcome / celebration post"
    if not _DEV_ROLE.search(head):
        return False, "no developer role named"
    heading = re.split(r"\n\s*\n", text.strip(), 1)[0][:300].lower()
    heading = re.sub(r"hiring manager(?: here)?|talent acquisition manager|hr manager|engineering manager here", " ", heading)
    if re.search(r"\b(?:sde|swe|software (?:development )?engineer|engineer|developer)\s*[-–]?\s*(?:3|iii|4|iv|5)\b|\bl[4-6]\b|\bsde[\s-]?(?:3|iii)\b", heading):
        return False, "senior-level (level III+)"
    if _BAD_ROLE.search(heading):
        return False, "role not a match (manager / lead / other stack)"
    if re.search(r"part[- ]time|unpaid|volunteer|reverse engineering|deobfuscation|\bintern", head):
        return False, "part-time / intern / not a dev job"
    m = re.search(r"\b(manager|head of|team lead(?:er)?|angular|laravel|php|golang|graduates?|b\.?tech|freshers?)\b", heading)
    if m:
        return False, f"role not a match ({m.group(1)})"
    core = _hits(rules.get("stack", {}).get("core", []), low)
    structured = src.startswith(("Hiring sheet", "HN", "Reddit"))
    generic = re.search(r"full[\s-]?stack|front[\s-]?end|software (?:engineer|developer)|web developer|founding engineer", head)
    if not core and not (structured and generic):
        return False, "no JS/TS/React/Node/Next stack in the post"
    if re.search(r"angular|laravel|php|\.net|flutter|wordpress", head) and len(core) < 3:
        return False, "other stack in the post"
    if not structured and not _CONTACT_ROUTE.search(low):
        return False, "no way to contact / apply (no email, DM or link)"
    if role == "Company page" and not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+|\bdm\b|send (?:your )?(?:cv|resume)|reach out", low):
        return False, "company page post with no contact email / DM"
    if src in ("LinkedIn", "X/Twitter") and role and role != "Company page":
        dev_only = not re.search(r"founder|\bceo\b|\bcto\b|owner|director|\bhr\b|recruit|talent|people|hiring|head of|\bvp\b|manager|human resources", role.lower())
        if dev_only and not re.search(r"\b(?:we|our|my team|i am hiring|i'm hiring|referral|refer)\b", low[:500]):
            return False, "engineer reposting someone else's job"
        if re.search(r"helping people find|dream job|sharing tech tips|resources|job (?:seekers?|search)|career (?:coach|mentor)|linkedin (?:growth|creator)", role.lower()):
            return False, "job-feed / career-content author"
    if src.startswith("HN") and (re.match(r"\s*i'?m [^,\n]{2,40},", low) or "seeking work" in low or "wants to be hired" in low):
        return False, "job-seeker post"
    if src.startswith(("HN", "Hiring sheet")):
        if re.search(r"\b(?:us|usa|canada|europe|eu|eea|uk|latam|emea)\b", low[:220]) and not re.search(r"india|asia|apac|anywhere|global", low[:400]):
            return False, "remote limited to US / Europe"
        if not re.search(r"india|worldwide|anywhere|global|apac|asia|remote\s*\(?(?:global|any)", low[:500]) and \
                (re.search(r",\s*[A-Z]{2}\b", text[:300]) or re.search(r"hybrid|on-?site|in[- ]office", head)):
            return False, "on-site / hybrid outside India"
    if is_staffing_company(post_company_key(text), rules):
        return False, "staffing / recruitment agency"
    why = post_role_problem(text) or post_link_problem(text)
    if why:
        return False, why
    why = linked_jd_problem(text, rules)
    if why:
        return False, why
    return True, "ok"


_JD_SHAPE = re.compile(r"responsibilit|requirements?\b|qualifications?|what you.ll do|what we.re looking for|about the role|"
                       r"must have|you will|years? of experience|skills", re.I)


def _linked_jd(u: str) -> tuple[str, str, str]:
    """A link from a post → (status, title, full JD text). status: 'active' | 'dead' | 'unread'."""
    h = _netloc(u)
    if h in ("x.com", "twitter.com", "t.co", "lnkd.in", "forms.gle") or "forms" in h or promo_link(u):
        return "unread", "", ""
    if h == "linkedin.com" and not re.search(r"linkedin\.com/jobs/view/", u):
        return "unread", "", ""                          # a profile / company page / another post, not a JD
    if looks_like_listing(u) or re.search(r"/(?:careers?|jobs|openings|vacancies|join-us|work-with-us)/?$", urllib.parse.urlparse(u).path, re.I):
        return "unread", "", ""                          # a careers page listing many roles, not this post's JD
    m = re.match(r"https?://docs\.google\.com/document/d/([A-Za-z0-9_-]+)", u)
    if m:
        t = http_get_text(f"https://docs.google.com/document/d/{m.group(1)}/export?format=txt", timeout=20, quiet=True) or ""
        return ("active" if t else "unread"), (t.strip().split("\n")[0][:120] if t else ""), t
    jd = structured_jd(u)
    title = ""
    if len(jd) < 400:
        st, _l, text, _f, _a = check_page(u)
        if st == "dead":
            return "dead", "", ""
        jd = text or ""
        if len(jd) < 400 or "linkedin.com/jobs/view/" in u:
            md = _fetch_page(u)[0] or ""
            if len(md) > len(jd):
                jd = md
    else:
        ok_l, how = job_still_listed(u)
        if ok_l is False:
            return "dead", "", ""
    m = re.search(r"^#\s+(.+)$", jd, re.M)
    title = re.sub(r"\s+", " ", m.group(1)).strip()[:140] if m else ""
    return "active", title, jd


def linked_jd_problem(text: str, rules: dict) -> str:
    """User, 2026-12-11: 'if it's about posts then you will read the complete posts, right?' — and the JD a post
    links to. Every job link in the post is opened and its full JD gets the same rules as a job: closed, experience,
    stack, kind of work, location, salary, agency. An unreadable link leaves the post judged on its own text.
    Cached per link for 3 days (kv 'pjd:<url>')."""
    low = (text or "").lower()
    for u in post_links(text):
        key = "pjd:" + norm_url(u)
        try:
            c = sqlite3.connect(str(DB_PATH), timeout=2)
            r = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            c.close()
        except Exception:
            r = None
        if r:
            at, _, why = r[0].partition("|")
            if days_ago(at) is not None and days_ago(at) <= 3:
                if why:
                    return why
                continue
        why = ""
        try:
            st, title, jd = _linked_jd(u)
            if st == "dead":
                why = f"the job it links to is closed ({_netloc(u)})"
            elif st == "active" and len(jd) >= 400 and _JD_SHAPE.search(jd):
                jd = _strip_other_jobs(jd)
                role_line = next((ln.strip(" -•*🔹#") for ln in (text or "").split("\n") if _ROLE_WORDS.search(ln)), "")
                ttl = title or role_line[:120] or "Software Engineer"
                both = low + "\n" + jd.lower()
                loc = "India" if re.search(r"\bindia\b|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|gurgaon|gurugram|noida|delhi",
                                           both) else ""
                ok, reason, _ = analyze_jd(ttl, post_company_key(text), jd, rules, location=loc)
                if not ok and not reason.startswith("full JD unreadable"):
                    why = f"its linked JD: {reason}"
        except Exception:
            why = ""
        try:
            c = sqlite3.connect(str(DB_PATH), timeout=2)
            c.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", (key, now_utc()[:10] + "|" + why))
            c.commit()
            c.close()
        except Exception:
            pass
        if why:
            return why
    return ""


def _vet_post_base(p: dict, rules: dict) -> tuple[bool, str]:
    """Same rules as jobs, applied to a hiring post: stack, seniority, experience, location, genuine hirer."""
    text = unicodedata.normalize("NFKC", p.get("post_text") or "").replace("’", "'")
    text = re.sub(r"^✉ Apply:[^\n]*\n", "", text)
    low = text.lower()
    head = low[:320]
    S = rules.get("stack", {})
    structured = str(p.get("source", "")).startswith(("Hiring sheet", "HN"))     # "Company | Role | Remote | Email: …"
    if not structured and not _HIRING_RE.search(low):
        return False, "not a hiring post"
    if is_staffing_text(low, rules) or _FEED_TEXT.search(low):
        return False, "staffing / reshare / job-feed style post"
    hirer = bool(_HIRER_VOICE.search(low))
    if _HARD_SEEKER.search(low) or "open to relocate" in low:
        return False, "job-seeker post, not a hiring post"
    if not hirer and (_SEEKER_TEXT.search(low) or re.match(r"\s*(?:looking for|seeking)\b[^\n]{0,70}(?:opportunit|roles?\b|positions?\b)", low)
                      or re.search(r"\bi(?:'m| am) a (?:\w+ ){0,4}(?:developer|engineer|designer)\b", low[:300])):
        return False, "job-seeker post, not a hiring post"
    hdr = low[:300].split("\n")[0] if "\n" in low[:300] else low[:300]
    if re.search(r"remote\s*\(?\s*(?:us|usa|u\.s\.|canada|eu|eea|europe|uk|emea|north america)\b|\(us\b|us citizens?|\bus[- ]?only\b", hdr) \
            and not re.search(r"india|worldwide|anywhere|global|apac", hdr):
        return False, "US/EU-only remote"
    if re.search(r"\bonshore\b|\beast coast\b|\bwest coast\b|\b(?:est|pst|cst|et|pt) (?:hours|time ?zone)|us time ?zones?|green card|\bgc holders?\b", low) \
            and not re.search(r"india|worldwide|anywhere|apac", low[:600]):
        return False, "US-based role (onshore / US hours)"
    if _NOT_HIRING.search(low[:1200]):
        return False, "announcement / marketing / agency post, not a hiring post"
    if "[removed]" in low or "[deleted]" in low:
        return False, "post body removed"
    if re.search(r"\bu\.?s\.?[- ]based\b|\bus[- ]only\b|\bai training\b|\bproject-based\b", low):
        return False, "US-only / AI-training gig post"      # hourly-paid contracts are fine when open to India / worldwide
    if not (_HIRING_RE.search(low[:400]) or structured):
        return False, "not clearly a hiring announcement"
    role = (p.get("poster_role") or "")
    if _feed_or_agency(role, rules):
        return False, "poster looks like a job-feed / agency account"
    for excl in rules.get("excluded_companies", []):
        if _has(excl.lower(), low[:400]):
            return False, f"excluded company {excl}"
    core = _hits(S.get("core", []), low)
    blocked = list(S.get("blocked", []))
    if re.search(r"\bjava\b", low) and re.search(r"\bspring\b", low):
        blocked.append("spring")
    b_occ, c_occ = _occurrences(blocked, low), _occurrences([c for c in S.get("core", []) if c != "java"], low)
    if b_occ and b_occ >= max(c_occ, 1):
        return False, "stack outside yours (" + ", ".join(_hits(blocked, low)[:2]) + ")"
    ai = ai_engineering_reason(head, low)
    if ai:
        return False, ai
    generic = re.search(r"\b(software|full[\s-]?stack|front[\s-]?end|back[\s-]?end|web|application|product) (?:engineer|developer)|"
                        r"\bsde\b|\bsoftware development\b|\bfounding engineer|\bfull[\s-]?stack\b", head)
    if not core and not generic:
        return False, "not a matching software-dev role"
    role_txt = _role_text(low)
    for bad in _POST_NEG:
        if bad != "recruiter" and _has(bad, role_txt):
            if bad == "react native" and re.search(r"react native[^.\n;)]{0,25}(?:plus|nice|good to have|bonus|advantage)", low):
                continue
            return False, f"different discipline ({bad})"
    for ph in rules.get("experience", {}).get("fresher_phrases", []):
        if ph.lower() in re.sub(r"#\w+", " ", low[:1500]) and not re.search(r"\b[1-3]\s*(?:-|to|\+)\s*[3-6]?\s*(?:years|yrs)", low):
            return False, f"fresher / intern post ('{ph}')"
    lpa, _snip = parse_salary_lpa(text)
    if lpa is not None and lpa < rules.get("compensation", {}).get("india_min_lpa", 15):
        return False, f"salary {lpa:g} LPA below floor"
    stmts = parse_experience(text)
    if stmts and min(s[0] for s in stmts) > rules.get("experience", {}).get("max_min_years", 3):
        return False, f"min experience {min(s[0] for s in stmts)}+ yrs"
    _req = required_experience(text)
    if _req and max(x[0] for x in _req) > rules.get("experience", {}).get("max_min_years", 3):
        return False, f"requires {max(x[0] for x in _req)}+ yrs of experience"
    # "Senior" with a range that includes 3 yrs or less ("3-5 yrs", "2–5 years", "3+") is a real chance (user, 2026-12-06):
    # only a senior post whose minimum is above 3, or that states no years at all, is out
    _lows = [x[0] for x in stmts]
    if _SENIOR_HEAD.search(head) and not re.search(r"junior|\bsde[\s-]?(1|2|i|ii)\b", low) \
            and not (_lows and min(_lows) <= rules.get("experience", {}).get("max_min_years", 3)):
        return False, "senior-level post"
    if stmts and all((x[1] is not None and x[1] <= 1) for x in stmts):
        return False, "entry-level post"
    for phrase in rules.get("locations", {}).get("reject_region_phrases", []):
        if phrase.lower() in low:
            return False, f"region: {phrase}"
    L = rules.get("locations", {})
    india = "india" in low or any(_has(x, low) for x in L.get("india_places", []))
    worldwide = bool(re.search(r"worldwide|anywhere in the world|work from anywhere|global(?:ly)? remote|remote[- ]first|apac|asia", low))
    if not india and not worldwide and any(_has(x, low[:700]) for x in L.get("non_india_places", [])):
        return False, "non-India location"
    if not (india or worldwide or "remote" in low) and not p.get("location"):
        p["location"] = "not stated — ask the poster"          # unknown ≠ wrong: kept, flagged for the candidate
    return True, "ok"


def _kv_get(k: str) -> str:
    conn = get_db()
    try:
        r = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r["v"] if r else ""
    finally:
        conn.close()


def _kv_set(k: str, v: str) -> None:
    conn = get_db()
    try:
        conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", (k, v))
        conn.commit()
    finally:
        conn.close()


def _due(key: str, hours: float) -> bool:
    last = _kv_get(key)
    if not last:
        return True
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() > hours * 3600
    except Exception:
        return True


# ── Apify (optional, pay-per-result: needs APIFY_TOKEN) ─────────────────────
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "")
APIFY_POST_HOURS = float(os.environ.get("APIFY_POST_HOURS", "168"))      # weekly keeps the free $5/month enough      # min gap between paid post pulls
LI_QUERY_SET_A = [
    "we are hiring react developer", "we are hiring full stack developer node.js", "hiring node.js developer 2 years",
    "hiring typescript engineer", "hiring next.js developer", "hiring MERN stack developer", "hiring frontend developer react 1-3 years",
    "hiring backend developer node.js", "hiring software engineer india startup", "founding engineer hiring react node",
    "send your resume react developer", "DM me hiring full stack developer", "hiring SDE 1 SDE 2 javascript",
    "looking for full stack engineer react node startup", "referral open positions react node",
]
LI_QUERY_SET_B = [
    "hiring react developer bangalore", "hiring full stack developer hyderabad", "hiring react js developer pune",
    "hiring node.js developer chennai", "hiring frontend developer remote india", "hiring software engineer mumbai react",
    "hiring full stack developer gurgaon noida delhi", "hiring javascript developer immediate joiner", "hiring typescript react remote worldwide",
    "hiring next.js react developer work from home", "we're hiring MERN developer", "hiring web developer react node startup",
    "open position software engineer react node 2 years", "hiring sde react node india", "join our team full stack developer javascript",
]
LI_QUERY_SET_C = [
    "I'm hiring react developer", "my startup is hiring full stack developer", "we're looking for a React developer", "DM me node.js developer opening",
    "referral react typescript opening", "open roles react typescript", "hiring SDE-1 react node", "hiring software developer 1-3 years javascript",
    "hiring web developer next.js", "immediate joiners react node developer", "hiring full stack developer mern 1 year experience",
    "hiring react developer 2+ years remote", "we are growing our engineering team react node", "looking for frontend developer react typescript startup",
    "hiring backend engineer node typescript",
]
LI_POST_QUERIES = [LI_QUERY_SET_A, LI_QUERY_SET_B, LI_QUERY_SET_C][datetime.now().toordinal() % 3]
# the actor returns nothing when this filter is long, so it runs once per short group
LI_AUTHOR_GROUPS = ["founder OR CEO OR CTO", "recruiter OR talent OR HR"]
LI_MAX_POSTS = int(os.environ.get("LI_MAX_POSTS", "20"))                # per query → ~$0.002 each


def apify_run(actor: str, payload: dict, timeout: int = 420, max_usd: float = 1.5) -> list[dict]:
    if not APIFY_TOKEN:
        return []
    url = (f"https://api.apify.com/v2/acts/{actor.replace('/', '~')}/run-sync-get-dataset-items"
           f"?token={APIFY_TOKEN}&format=json&clean=1&maxTotalChargeUsd={max_usd}")
    d = http_post(url, payload, timeout=timeout)
    return d if isinstance(d, list) else []


def _li_item_to_post(it: dict, rules: dict) -> dict | None:
    a = it.get("author") or {}
    if str(a.get("type", "")).lower() == "company":          # company pages include the job-feed accounts; people only
        return None
    nf = lambda s: unicodedata.normalize("NFKC", s or "")          # LinkedIn fancy bold (𝗛𝗶𝗿𝗶𝗻𝗴) → plain letters
    name = nf(a.get("name")).strip()
    headline = nf(a.get("info") or a.get("headline") or a.get("position")).strip()
    text = nf(it.get("content") or it.get("text")).strip()
    url = it.get("linkedinUrl") or it.get("url") or ""
    if not text or not url:
        return None
    date = ((it.get("postedAt") or {}).get("date") or "")[:10] if isinstance(it.get("postedAt"), dict) else str(it.get("postedAt") or "")[:10]
    return {"source": "LinkedIn", "poster_name": name or "LinkedIn member",
            "poster_role": headline or "", "poster_url": (a.get("linkedinUrl") or url).split("?")[0], "post_url": url,
            "post_text": text[:1800], "skills_found": _extract_skills(text, rules),
            "location": "", "posted_at": date, "_headline": headline}


# ── LinkedIn posts via FREE search APIs (no Apify): find post URLs → read the PUBLIC post page (no login) ──
# serper.dev — 2,500 free searches per account, no card. Several accounts (user, 2026-12-06: "keep using one API key …
# when the credits ran out, switch to another"): SERPER_API_KEY first, then SERPER_API_KEY_2, _3 (or a comma list in
# SERPER_API_KEYS). serper_balance() picks the first key that still has SERPER_SCAN_FLOOR searches left.
_SERPER_KEYS = list(dict.fromkeys(k.strip() for k in [os.environ.get("SERPER_API_KEY", ""), os.environ.get("SERPER_API_KEY_2", ""),
                                                      os.environ.get("SERPER_API_KEY_3", "")]
                                  + os.environ.get("SERPER_API_KEYS", "").split(",") if k.strip()))
SERPER_API_KEY = _SERPER_KEYS[0] if _SERPER_KEYS else ""
TAVILY_API_KEY = os.environ.get("TAVILY_API_KEY", "")     # tavily.com — 1,000 free searches / month, no card
LI_SEARCH_PHRASES = [
    '"we are hiring" "react developer"', '"hiring" "full stack developer" "node.js"', '"hiring" "typescript" "react" engineer',
    '"hiring" "next.js developer"', '"hiring" "MERN stack"', '"hiring" "software engineer" "2-4 years" india', '"hiring" "frontend developer" "react" india',
    '"founding engineer" hiring react node', '"send your resume" "react" developer', '"DM me" hiring "full stack"', '"open position" "node.js developer" india',
    '"hiring" "javascript developer" bangalore OR hyderabad OR pune OR remote',
]


LI_EXTRA_PHRASES = [                                   # backend / Python / FastAPI are your stack too (2026-12-05)
    '"hiring" "backend developer" python OR fastapi', '"hiring" "python developer" fastapi', '"hiring" "backend engineer" node OR python',
    '"hiring" "full stack" "python" react', '"we are hiring" "SDE" india', '"hiring" "software engineer" "1-3 years"',
    '"hiring" "frontend engineer" "next.js"', '"immediate joiners" "full stack developer"', '"hiring" "react" "years of experience" founder',
    '"my team is hiring" "full stack"', '"we\'re hiring" "backend" node', '"hiring" "software developer" bangalore OR hyderabad OR remote',
]


def _search_post_urls(query: str) -> list[str]:
    out: list[str] = []
    try:
        if SERPER_API_KEY:
            req = urllib.request.Request("https://google.serper.dev/search", method="POST",
                                         data=json.dumps({"q": f"site:linkedin.com/posts {query}", "tbs": "qdr:w"}).encode(),
                                         headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                out = [x.get("link", "") for x in json.loads(r.read().decode()).get("organic", [])]
        elif TAVILY_API_KEY:
            req = urllib.request.Request("https://api.tavily.com/search", method="POST",
                                         data=json.dumps({"query": query.replace('"', ""), "include_domains": ["linkedin.com"], "max_results": 20,
                                                          "time_range": "month", "search_depth": "basic"}).encode(),
                                         headers={"Authorization": f"Bearer {TAVILY_API_KEY}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                out = [x.get("url", "") for x in json.loads(r.read().decode()).get("results", [])]
        else:                                           # keyless: Brave (past-month filter), then Bing, then DuckDuckGo
            q = urllib.parse.quote(f"site:linkedin.com/posts {query}")
            for url in (f"https://search.brave.com/search?q={q}&tf=pm&source=web",
                        f"https://www.bing.com/search?q={q}&count=50&filters=ex1%3a%22ez5%22",
                        f"https://html.duckduckgo.com/html/?q={q}&df=m"):
                h = http_get_text(url, 25, quiet=True) or ""
                found = [urllib.parse.unquote(m) for m in re.findall(r"uddg=([^&\"]+)", h)] + \
                        re.findall(r"https://(?:[a-z]{2,3}\.)?linkedin\.com/(?:posts|feed/update)/[^\"&<>\s\\]+", h)
                found = [u for u in found if "linkedin.com/posts/" in u or "linkedin.com/feed/update/" in u]
                if found:
                    out = found
                    break
                time.sleep(1)
    except Exception as exc:
        print(f"  [search ✗] {str(exc)[:80]}")
    return [u.split("?")[0] for u in out if "linkedin.com/posts/" in u or "linkedin.com/feed/update/" in u]


_PROFILE_HEAD: dict[str, str] = {}
_PROFILE_FAILS = [0]


def _li_headline(profile_url: str) -> str | None:
    """'Name - Founder @ X - Y | LinkedIn' from the public profile page → 'Founder @ X - Y' (None when unreadable)."""
    if not profile_url:
        return None
    if profile_url in _PROFILE_HEAD:
        return _PROFILE_HEAD[profile_url]
    if _PROFILE_FAILS[0] >= 6:                     # LinkedIn answers 999 (login wall) to this IP: stop wasting a request per post
        return None
    time.sleep(1.0)
    h = http_get_text(profile_url, 20, quiet=True)
    _PROFILE_FAILS[0] = 0 if h else _PROFILE_FAILS[0] + 1
    m = re.search(r'<meta property="og:title" content="([^"]+)"', h or "")
    head = None
    if m:
        t = htmllib.unescape(m.group(1)).replace(" | LinkedIn", "")
        head = t.split(" - ", 1)[1] if " - " in t else ""
    _PROFILE_HEAD[profile_url] = head
    return head


def _li_public_post(url: str, rules: dict, h: str | None = None) -> dict | None:
    if h is None:
        time.sleep(1.2)
        h = http_get_text(url, 25, quiet=True)
    if not h:
        return None
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', h, re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") in ("SocialMediaPosting", "DiscussionForumPosting", "Article"):
            body = unicodedata.normalize("NFKC", d.get("articleBody") or d.get("text") or "").strip()
            a = d.get("author") or {}
            if not body or not isinstance(a, dict):
                return None
            date = (d.get("datePublished") or "")[:10]
            if date and (days_ago(date) or 0) > rules.get("freshness", {}).get("max_age_days", 40):
                return None
            purl = (a.get("url") or "").split("?")[0]
            head = _li_headline(purl)
            stats = a.get("interactionStatistic") or []
            stats = stats if isinstance(stats, list) else [stats]
            followers = max([int(x.get("userInteractionCount") or 0) for x in stats if isinstance(x, dict)] or [0])
            # the public page has no headline, but its author card shows "5,896 followers · 82 Posts": a job feed posts thousands
            pc = re.search(r"public-post-author-card__posts[\s\S]{0,400}?([\d,]+)\s*Posts", h)
            author_posts = int(pc.group(1).replace(",", "")) if pc else None
            if not followers:
                fc = re.search(r"([\d,]+)\s*followers\s*</", h)
                followers = int(fc.group(1).replace(",", "")) if fc else 0
            return {"source": "LinkedIn", "poster_name": unicodedata.normalize("NFKC", a.get("name", "")), "poster_role": head or "",
                    "poster_url": purl or url, "post_url": url, "post_text": body[:1800], "skills_found": _extract_skills(body, rules),
                    "location": "", "posted_at": date, "_headline": head, "_followers": followers, "_author_posts": author_posts}
    return None


def collect_linkedin_search(rules: dict) -> list[dict]:
    """Free route to LinkedIn hiring posts: Serper / Tavily (free tiers) find URLs, the public page gives the full text."""
    if not (SERPER_API_KEY or TAVILY_API_KEY) and os.environ.get("DDG_FALLBACK", "1") != "1":
        return []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    forced = SCAN_MODE == "posts" and os.environ.get("LI_SEARCH_FORCE") == "1"   # re-search today only when asked
    if _kv_get("li_search_day") == today and not forced:   # the phrases only change daily: repeating them re-finds the same posts
        print("[linkedin-search] already searched today, skipped")
        return []
    if not forced and not serper_scan_ok("linkedin-search"):
        return []
    # founder / recruiter posts were found by only 6 searches a day (user, 2026-12-06: "many opportunities in my feed were
    # not on our posts page"): ~30 a day from the full phrase list, rotating daily (≈900 Serper searches a month)
    allp = list(dict.fromkeys(LI_SEARCH_PHRASES + GN_TERMS + LI_EXTRA_PHRASES))
    day = datetime.now().toordinal()
    n = min(int(os.environ.get("LI_SEARCH_QUERIES", "30")), len(allp))
    phrases = [allp[(day * n + i) % len(allp)] for i in range(n)]      # rotate through the list daily
    conn = get_db()
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    conn.close()
    urls: list[str] = []
    for q in phrases:
        for u in _search_post_urls(q):
            if u not in known and u not in urls:
                urls.append(u)
        time.sleep(0.5)
    _kv_set("li_search_day", today)
    print(f"[linkedin-search] {len(phrases)} searches → {len(urls)} new post URLs "
          f"({'Serper' if SERPER_API_KEY else 'Tavily' if TAVILY_API_KEY else 'keyless'})")
    out = []
    urls = [u for u in urls if (_post_age_days({"post_url": u}) or 0) <= POST_MAX_DAYS]
    for u in urls[: int(os.environ.get("LI_SEARCH_FETCH", "150"))]:
        p = _li_public_post(u, rules)
        if p:
            out.append(p)
    print(f"  → {len(out)} readable posts")
    return out


# ── LinkedIn hiring posts via Google News RSS (free, keyless, no login) ─────────────────────────────
# news.google.com indexes public LinkedIn posts; `site:linkedin.com/posts … when:1d` returns up to 100 of them per query with the
# real publish date. Each item link is a Google id → one GET + one batched POST turns it into the linkedin.com/posts URL, and
# the public post page then gives the full text and author (same reader as the Serper route).
GN_TERMS = [
    'hiring react', 'hiring ("next.js" OR nextjs)', 'hiring ("node.js" OR nodejs)', 'hiring typescript', 'hiring "javascript developer"',
    'hiring MERN', 'hiring "full stack developer"', 'hiring "frontend developer"', 'hiring "frontend engineer"', 'hiring "software engineer" react',
    '"we are hiring" "react"', '"we\'re hiring" developer node', '"looking for" "react developer"', '"immediate joiner" react',
    '"founding engineer" hiring', 'hiring "backend developer" node', '"my team is hiring" engineer', 'referral hiring react developer',
    'hiring "SDE" react OR node', 'hiring "react js" bangalore OR hyderabad OR pune OR chennai', 'hiring "full stack" remote india',
    'hiring "full stack engineer"', '"send your resume" react', '"DM me" hiring developer react',
    # added 2026-12-04 (research: +359 distinct posts a week over the terms above)
    'hiring "SDE 1" OR "SDE-1" OR "SDE I"', 'hiring "SDE 2" OR "SDE-2" OR "SDE II"', 'hiring "1-3 years" developer',
    'hiring "2-4 years" react OR node', 'hiring "web developer" react OR javascript', 'hiring "UI developer" react',
    '"drop your resume" developer', '"share your resume" react OR node', '"hiring" "react developer" remote',
    '"hiring" "node.js developer"', '"open position" "full stack"', '"we are looking for" "full stack developer"',
    '"join our team" react developer', '"referral" "software engineer" react OR node',
]
_GN_SITES = ("site:linkedin.com/posts", "site:linkedin.com")      # the bare domain adds ~20% more posts (research, 2026-12-04)
_GN_EDITIONS = (("en-IN", "IN", "IN:en"), ("en-US", "US", "US:en"))
_GN_429 = [False]


def _gn_rss(query: str, edition=("en-IN", "IN", "IN:en")) -> list[dict]:
    hl, gl, ceid = edition
    u = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl={hl}&gl={gl}&ceid={ceid}"
    x = http_get_text(u, 30, quiet=True)
    out = []
    for it in re.findall(r"<item>(.*?)</item>", x or "", re.S):
        t, g, d = (re.search(r"<title>(.*?)</title>", it, re.S), re.search(r"<guid[^>]*>(.*?)</guid>", it), re.search(r"<pubDate>(.*?)</pubDate>", it))
        if not (t and g):
            continue
        try:
            date = email.utils.parsedate_to_datetime(d.group(1)).strftime("%Y-%m-%d") if d else ""
        except (TypeError, ValueError):
            date = ""
        out.append({"title": re.sub(r"\s+-\s+LinkedIn(?: India)?$", "", htmllib.unescape(t.group(1))).strip(), "gid": g.group(1).strip(),
                    "date": date})
    return out


def _gn_title_ok(title: str, rules: dict) -> bool:
    """Cheap pre-filter on the ~250-char post start, so only likely matches are decoded and read."""
    t = unicodedata.normalize("NFKC", title).lower()
    if not _DEV_ROLE.search(t) or _HARD_SEEKER.search(t):
        return False
    if not (_HIRING_RE.search(t) or re.search(r"\bhiring\b|#hiring|opening|join", t)):
        return False
    if _NOT_INDIA.search(t) and not re.search(r"india|remote|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|noida|gurgaon|gurugram|chennai", t):
        return False
    core = re.search(r"react|node|next\.?js|typescript|javascript|mern|full[\s-]?stack|front[\s-]?end|back[\s-]?end|software|web|sde|founding", t)
    if not core or (_BLOCK_WORDS.search(t) and not re.search(r"react|node|next\.?js|typescript|javascript|mern", t)):
        return False
    mins = [lo for lo, _hi in _exp_ranges(title) if lo is not None]
    if mins and min(mins) > rules.get("experience", {}).get("max_min_years", 3):
        return False
    if re.search(r"\b(?:senior|sr\.?|lead|principal|staff|architect|director|head of|vp)\b", t) and not re.search(r"junior|\b[1-3]\s*(?:-|–|to|\+)", t):
        return False
    return True


def _gn_decode(gids: list[str]) -> dict[str, str]:
    """Google News item id → original URL (the page carries a signature + timestamp that the batchexecute RPC needs)."""
    out: dict[str, str] = {}
    gap = float(os.environ.get("GN_DECODE_GAP", "1.6"))
    pending: list[tuple[str, list]] = []

    def flush():
        if not pending:
            return
        body = "f.req=" + urllib.parse.quote(json.dumps([[req for _g, req in pending]]))
        req = urllib.request.Request("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body.encode(), method="POST",
                                     headers={"User-Agent": BROWSER_UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                txt = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _GN_429[0] = True
            txt = ""
        except Exception:
            txt = ""
        urls = [u.encode().decode("unicode_escape") for u in re.findall(r'\[\\"garturlres\\",\\"(.*?)\\"', txt)]
        if len(urls) == len(pending):
            for (g, _req), u in zip(pending, urls):
                out[g] = u
        pending.clear()

    for g in gids:
        if _GN_429[0]:
            break
        try:
            req = urllib.request.Request(f"https://news.google.com/rss/articles/{g}", headers={"User-Agent": BROWSER_UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                h = r.read(3_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _GN_429[0] = True
                print("  [google-news] rate-limited (429) — the rest waits for the next run")
            continue
        except Exception:
            continue
        sg, ts = re.search(r'data-n-a-sg="([^"]+)"', h), re.search(r'data-n-a-ts="([^"]+)"', h)
        if sg and ts:
            inner = json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None, None, 0, 1],
                                               "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0], g, int(ts.group(1)), sg.group(1)])
            pending.append((g, ["Fbv4je", inner, None, "generic"]))
        if len(pending) >= 10:
            flush()
        time.sleep(gap)
    flush()
    return out


def collect_linkedin_gnews(rules: dict) -> list[dict]:
    """LinkedIn hiring posts found through Google News RSS. Light scans: a rotating slice of the terms, last 24 h.
    Full scans: every term, both editions, last 3 days. Items already looked at are never fetched again (gn_seen)."""
    full = SCAN_MODE in ("full", "posts")
    n = len(GN_TERMS) if full else int(os.environ.get("GN_TERMS_LIGHT", "12"))
    turn = int(_kv_get("gn_turn") or 0)
    terms = GN_TERMS if full else [GN_TERMS[(turn * n + i) % len(GN_TERMS)] for i in range(n)]
    _kv_set("gn_turn", str(turn + 1))
    window = os.environ.get("GN_WINDOW", "7d" if SCAN_MODE == "posts" else "3d" if full else "1d")
    editions = _GN_EDITIONS if full else (_GN_EDITIONS[turn % 2],)
    conn = get_db()
    seen_g = {r[0] for r in conn.execute("SELECT gid FROM gn_seen")}
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    # good items not decoded yet wait here between runs (2026-12-06: the ~150 RSS calls used to come FIRST and use up
    # Google's patience, so 0 got decoded). Now the queue is decoded first, while this runner's IP is fresh.
    conn.execute("CREATE TABLE IF NOT EXISTS gn_queue (gid TEXT PRIMARY KEY, title TEXT, date TEXT)")
    conn.execute("DELETE FROM gn_queue WHERE date < ?", ((datetime.now(timezone.utc) - timedelta(days=POST_MAX_DAYS)).strftime("%Y-%m-%d"),))
    queued = [{"gid": g, "title": t, "date": d} for g, t, d in
              conn.execute("SELECT gid, title, date FROM gn_queue ORDER BY date DESC LIMIT 200") if g not in seen_g]
    conn.commit()
    conn.close()
    cap = int(os.environ.get("GN_DECODE_MAX", "60" if full else "40"))
    pre = _gn_decode([it["gid"] for it in queued[:cap]]) if queued else {}
    items: dict[str, dict] = {}
    raw = 0
    sites = _GN_SITES if full else (_GN_SITES[(turn // 2) % 2],)
    for ed in editions:
        for site, q in ((st, q) for st in sites for q in terms):
            got = _gn_rss(f"{site} {q} when:{window}", ed)
            raw += len(got)
            for it in got:
                if it["gid"] not in seen_g:
                    items.setdefault(it["gid"], it)
            time.sleep(1.0)
    fresh = [it for it in items.values() if (days_ago(it["date"]) or 0) <= POST_MAX_DAYS]
    good = [it for it in fresh if _gn_title_ok(it["title"], rules)]
    left = max(0, cap - len(pre))                      # Google answers 429 after ~65 decodes in a row
    newest = sorted(good, key=lambda it: it["date"], reverse=True)
    urls = dict(pre)
    if left and not _GN_429[0]:
        urls.update(_gn_decode([it["gid"] for it in newest[:left]]))
    todo = [it for it in queued if it["gid"] in pre] + [it for it in newest if it["gid"] in urls]
    stamp = now_utc()
    conn = get_db()
    done = {it["gid"] for it in items.values() if it not in good} | set(urls)      # title-rejected items are settled too
    conn.executemany("INSERT OR IGNORE INTO gn_seen (gid, url, at) VALUES (?,?,?)", [(g, urls.get(g, ""), stamp) for g in done])
    conn.executemany("INSERT OR IGNORE INTO gn_queue (gid, title, date) VALUES (?,?,?)",
                     [(it["gid"], it["title"], it["date"]) for it in newest if it["gid"] not in urls])
    conn.executemany("DELETE FROM gn_queue WHERE gid=?", [(g,) for g in urls])
    conn.commit()
    conn.close()
    out = []
    for it in todo:
        u = (urls.get(it["gid"]) or "").split("?")[0]
        if not re.search(r"linkedin\.com/(?:posts|feed/update)/", u) or u in known:
            continue
        p = _li_public_post(u, rules)
        if p:
            p["posted_at"] = p.get("posted_at") or it["date"]
            out.append(p)
    print(f"[google-news] queue {len(queued)} → {len(pre)} decoded first; {len(terms)} terms × {len(editions)} edition(s) × {len(sites)} site form(s), "
          f"when:{window} → {raw} items, {len(items)} new, {len(good)} pass the title check → {len(urls)} decoded in all → {len(out)} readable LinkedIn posts"
          + (" (stopped early: rate-limited)" if _GN_429[0] else ""))
    return out


# ── LinkedIn company pages (public, no login): ~10 recent posts per page in one request ─────────────
def _li_register_company(slug: str, name: str = "") -> None:
    if not slug or len(slug) > 80:
        return
    conn = get_db()
    try:
        conn.execute("INSERT OR IGNORE INTO li_companies (slug, name) VALUES (?,?)", (slug.lower(), name))
        conn.commit()
    finally:
        conn.close()


_LI_SIZE: dict = {}


def _li_company_page_posts(slug: str) -> tuple[list[dict] | None, int]:
    u = f"https://www.linkedin.com/company/{slug}/posts/"
    try:
        req = urllib.request.Request(u, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read(900_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return None, e.code
    except Exception:
        return None, 0
    out = []
    sm = re.search(r'numberOfEmployees"\s*:\s*\{[^}]*?"value"\s*:\s*(\d+)', body)
    rng = re.search(r'([\d,]+(?:-[\d,]+)?\+?) employees', body)
    if sm or rng:
        _LI_SIZE[slug] = {"count": int(sm.group(1)) if sm else 0, "range": ([x for x in re.findall(r'([\d,]+-[\d,]+\+?|[\d,]+\+) employees', body)] or [""])[0]}
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', body, re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        for node in (d.get("@graph") if isinstance(d, dict) else None) or []:
            if isinstance(node, dict) and node.get("@type") == "SocialMediaPosting":
                a = node.get("author") or {}
                out.append({"name": a.get("name", ""), "url": a.get("url", ""),
                            "post_url": (node.get("url") or node.get("mainEntityOfPage") or "").split("?")[0],
                            "text": unicodedata.normalize("NFKC", node.get("text", "") or ""),
                            "date": (node.get("datePublished") or "")[:10]})
    return out, 200


def collect_linkedin_companies(rules: dict) -> list[dict]:
    """Hiring posts that companies publish on their own LinkedIn page. The company list = every company seen hiring
    JavaScript people on LinkedIn Jobs; each full scan checks the least-recently-checked ones."""
    per_run = int(os.environ.get("LI_COMPANIES_PER_RUN", "300"))
    conn = get_db()
    rows = conn.execute("SELECT slug, name FROM li_companies WHERE failures < 4 ORDER BY last_checked ASC LIMIT ?", (per_run,)).fetchall()
    known = {r[0] for r in conn.execute("SELECT post_url FROM posts")}
    conn.close()
    out: list[dict] = []
    blocked = 0
    seen_posts = 0
    max_days = rules.get("freshness", {}).get("max_age_days", 40)
    for r in rows:
        posts, code = _li_company_page_posts(r["slug"])
        conn = get_db()
        if posts is None:
            blocked = blocked + 1 if code in (429, 999) else 0
            conn.execute("UPDATE li_companies SET failures=failures+?, last_checked=? WHERE slug=?",
                         (0 if code in (429, 999) else 1, now_utc(), r["slug"]))
            conn.commit(); conn.close()
            if blocked >= 3:
                print("[linkedin-companies] LinkedIn is rate-limiting this IP — stopping early")
                break
            time.sleep(2)
            continue
        blocked = 0
        found = 0
        for p in posts:
            seen_posts += 1
            if not p["text"] or p["post_url"] in known or (p["date"] and (days_ago(p["date"]) or 0) > max_days):
                continue
            if is_staffing_company(p["name"], rules):
                continue
            out.append({"source": "LinkedIn", "poster_name": p["name"] or r["name"], "poster_role": "Company page",
                        "poster_url": p["url"] or f"https://www.linkedin.com/company/{r['slug']}", "post_url": p["post_url"],
                        "post_text": p["text"][:1800], "skills_found": _extract_skills(p["text"], rules), "location": "",
                        "posted_at": p["date"], "_headline": None})
            found += 1
        conn.execute("UPDATE li_companies SET last_checked=?, posts_seen=posts_seen+?, hiring_found=hiring_found+? WHERE slug=?",
                     (now_utc(), len(posts), found, r["slug"]))
        conn.commit(); conn.close()
        time.sleep(1.0)
    print(f"[linkedin-companies] {len(rows)} company pages → {seen_posts} posts read, {len(out)} new candidates")
    return out


def _apify_budget_ok(min_usd: float = 0.8) -> bool:
    """Never burn the free monthly credit: skip the paid pull when less than `min_usd` is left."""
    try:
        d = http_get(f"https://api.apify.com/v2/users/me/limits?token={APIFY_TOKEN}", timeout=20, quiet=True)
        data = d.get("data", {}) if isinstance(d, dict) else {}
        left = float(data["limits"]["maxMonthlyUsageUsd"]) - float(data["current"]["monthlyUsageUsd"])
        print(f"[apify] ${left:.2f} of the monthly credit left")
        return left >= min_usd
    except Exception:
        return False


def collect_linkedin_apify(rules: dict) -> list[dict]:
    if not APIFY_TOKEN or not _due("apify_li_posts", APIFY_POST_HOURS) or not _apify_budget_ok():
        return []
    # each query is run per author group; spend is capped per run (see apify_run)
    per_q = max(10, int(LI_MAX_POSTS * 0.6))
    print(f"[linkedin] Apify post search: {len(LI_POST_QUERIES)} queries × {len(LI_AUTHOR_GROUPS)} author groups …")
    items: list[dict] = []
    seen: set[str] = set()
    for grp in LI_AUTHOR_GROUPS:
        got = apify_run("harvestapi/linkedin-post-search", {
            "searchQueries": LI_POST_QUERIES, "maxPosts": per_q, "postedLimit": "month", "sortBy": "date",
            "authorKeywords": grp, "profileScraperMode": "short"}, max_usd=0.6)
        for it in got:
            k = it.get("linkedinUrl") or it.get("id") or ""
            if k and k not in seen:
                seen.add(k)
                items.append(it)
        print(f"    group '{grp}': {len(got)} posts")
    if items:
        _kv_set("apify_li_posts", now_utc())
        if os.environ.get("APIFY_DUMP"):
            Path(os.environ["APIFY_DUMP"]).write_text(json.dumps(items), encoding="utf-8")
    out = [p for p in (_li_item_to_post(i, rules) for i in items) if p]
    print(f"  → {len(items)} unique raw posts, {len(out)} parsed (people only)")
    return out


# ── LinkedIn / X hiring posts via Firecrawl search ───────────────────────────
# Uses public search engine indexing — no login, no cookies, no session required.

LINKEDIN_POST_QUERIES = [
    # India-focused
    'site:linkedin.com/posts "hiring" "full stack" "node.js" OR "react" "typescript" Bangalore OR Hyderabad OR Pune OR "remote india"',
    'site:linkedin.com/posts "we are hiring" "software engineer" "typescript" OR "javascript" "2-4 years" india',
    'site:linkedin.com/posts "looking for" "full stack" OR "backend engineer" "node" OR "react" india founder OR recruiter',
    'site:linkedin.com/posts "open role" OR "open position" "engineer" "typescript" "react" OR "node" bangalore OR hyderabad',
    'site:linkedin.com/posts founder "hiring" "full stack" OR "backend" "typescript" india "immediate joiner" OR "2-4 years"',
    'site:linkedin.com/posts recruiter "actively hiring" "javascript" OR "typescript" "react" OR "node" "remote" india',
    # Global remote
    'site:linkedin.com/posts "hiring" "full stack engineer" "typescript" "node.js" "react" remote worldwide',
    'site:linkedin.com/posts "join our team" "backend engineer" "node.js" OR "typescript" remote worldwide india eligible',
    'site:linkedin.com/posts "we\'re hiring" "software engineer" "typescript" remote APAC OR worldwide',
    # X/Twitter
    'site:x.com "hiring" "full stack" OR "backend engineer" "node" OR "react" "typescript" india OR remote',
    'site:twitter.com "we are hiring" "full stack" OR "backend" "typescript" india OR remote founder OR cto',
    # Startup / founder posts
    '"founder" OR "cto" "hiring" "full stack engineer" "typescript" OR "javascript" "react" "node" india',
    '"talent acquisition" OR "recruiter" "looking for" "full stack" OR "backend" "node.js" "typescript" india remote',
]

def collect_linkedin_posts(rules: dict) -> list[dict]:
    print(f"[linkedin-posts] running {len(LINKEDIN_POST_QUERIES)} queries via Firecrawl search...")
    stack_kws = [k.lower() for k in rules.get("keywords", [])]
    out = []
    seen_urls: set[str] = set()
    for query in LINKEDIN_POST_QUERIES:
        for item in fc_search(query, limit=6):
            url      = item.get("url","")
            markdown = item.get("markdown","") or item.get("description","")
            title    = item.get("title","")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            combined = (title + " " + markdown).lower()
            if not stack_hits(combined, rules):
                continue
            if not _is_valid_poster(combined):
                continue
            source = ("LinkedIn" if "linkedin.com" in url
                      else "X/Twitter" if "x.com" in url or "twitter.com" in url
                      else "Web")
            out.append({
                "source":      source,
                "poster_name": title[:80],
                "poster_role": "",
                "poster_url":  url,
                "post_url":    url,
                "post_text":   markdown[:1500],
                "skills_found":_extract_skills(combined, rules),
                "location":    "",
                "posted_at":   "",
            })
    print(f"  → {len(out)} LinkedIn/X posts")
    return out



# ═══════════════════════════════════════════════════════════════════════════
#  ATS BOARD SOURCES  (Greenhouse · Lever · Ashby public job-board APIs)
#  Links from these are DIRECT apply links by construction, and the APIs
#  return the full JD. Boards are auto-discovered from every other source.
# ═══════════════════════════════════════════════════════════════════════════

_ATS_PATTERNS = {
    "greenhouse": re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/([a-z0-9_-]+)", re.I),
    "lever":      re.compile(r"jobs\.lever\.co/([a-z0-9_.-]+)", re.I),
    "ashby":      re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_.%-]+)", re.I),
    "keka":       re.compile(r"//([a-z0-9-]+)\.keka\.com/careers", re.I),
    "zoho":       re.compile(r"//([a-z0-9-]+\.zohorecruit\.(?:in|com|eu))", re.I),
}
_BAD_TOKENS = {"embed", "jobs", "api", "v1", "boards"}


def ats_board_from_url(url: str) -> tuple[str, str] | None:
    for kind, rx in _ATS_PATTERNS.items():
        m = rx.search(url or "")
        if m and m.group(1).lower() not in _BAD_TOKENS:
            tok = m.group(1).lower()
            if kind == "zoho":
                tok = tok.replace(".zohorecruit.", ".")            # "kissflow.zohorecruit.in" → "kissflow.in"
            return kind, tok
    return None


_GENERIC_SUB = {"careers", "jobs", "apply", "www", "job", "career", "hire", "hiring", "join", "work", "talent", "boards",
                "ats", "app", "recruit", "people", "team", "en", "in"}
_PATH_SLUG_HOSTS = ("apply.workable.com", "jobs.smartrecruiters.com", "careers.smartrecruiters.com", "ats.rippling.com",
                    "jobs.gem.com", "jobs.jobvite.com", "app.trinethire.com", "jobs.polymer.co")
_SUB_SLUG_DOMAINS = ("bamboohr.com", "applytojob.com", "breezy.hr", "recruitee.com", "teamtailor.com", "workable.com",
                     "myworkdayjobs.com", "keka.com", "freshteam.com", "zohorecruit.com", "pinpointhq.com")


def company_from_url(url: str) -> str:
    b = ats_board_from_url(url)
    if b:
        return b[1].split(".")[0].replace("-", " ").replace("_", " ").title()
    host = _netloc(url)
    if host in _PATH_SLUG_HOSTS:
        seg = next((x for x in urllib.parse.urlparse(url).path.split("/") if x), "")
        if seg:
            return seg.replace("-", " ").replace("_", " ").title()
    parts = host.split(".")
    if any(host.endswith("." + d) for d in _SUB_SLUG_DOMAINS) and len(parts) > 2:
        return parts[0].replace("-", " ").title()
    labels = [x for x in parts[:-1] if x not in _GENERIC_SUB]
    # registrable label (handles co.in / com.au style suffixes)
    if len(labels) >= 2 and labels[-1] in ("co", "com", "org", "net", "gov"):
        labels = labels[:-1]
    return (labels[-1] if labels else parts[0]).replace("-", " ").title()


def register_board(conn: sqlite3.Connection, url: str, source: str = "") -> None:
    b = ats_board_from_url(url)
    if not b:
        return
    try:
        conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                     (b[0], b[1], source, now_utc()))
        conn.commit()
    except sqlite3.Error:
        pass


_BOARD_SEEN: dict[str, str] = {}          # url → first time we saw it on its board ('' = it was there on the board's first poll)
_BOARD_KNOWN: set[str] = set()            # boards polled at least once since first-seen tracking began
_BOARD_SEEN_NEW: list[tuple[str, str, str]] = []
_BOARD_SEEN_LOADED = [False]
_FIRST_SEEN: dict[str, str] = {}          # norm url → YYYY-MM-DD, used by verify_candidate when the job system gives no date


def _load_board_seen() -> None:
    if _BOARD_SEEN_LOADED[0]:
        return
    conn = get_db()
    try:
        for r in conn.execute("SELECT url, board, first_seen FROM board_urls"):
            if r["url"].startswith("board:"):
                _BOARD_KNOWN.add(r["board"])
            else:
                _BOARD_SEEN[r["url"]] = r["first_seen"] or ""
    finally:
        conn.close()
    _BOARD_SEEN_LOADED[0] = True


def _first_seen(board: str, url: str) -> str:
    """Date a job first appeared on a board we were already watching — for job systems that publish no date.
    On a board's first poll every job is 'already there' (unknown age) and gets no date."""
    nu = norm_url(url)
    with _BOARD_RESULTS_LOCK:
        if nu not in _BOARD_SEEN:
            first = now_utc() if board in _BOARD_KNOWN else ""
            _BOARD_SEEN[nu] = first
            _BOARD_SEEN_NEW.append((nu, board, first))
        d = (_BOARD_SEEN[nu] or "")[:10]
    if d:
        _FIRST_SEEN[nu] = d
    return d


def _board_watched(board: str) -> None:
    with _BOARD_RESULTS_LOCK:
        if board not in _BOARD_KNOWN:
            _BOARD_KNOWN.add(board)
            _BOARD_SEEN_NEW.append(("board:" + board, board, now_utc()))


_BOARD_RESULTS: list[tuple[str, str, bool]] = []
_BOARD_RESULTS_LOCK = threading.Lock()


def _board_failed(kind: str, token: str, failed: bool) -> None:
    """Remembered in memory and written in one transaction by _flush_board_results (dozens of threads poll boards;
    one commit each locked the database)."""
    with _BOARD_RESULTS_LOCK:
        _BOARD_RESULTS.append((kind, token, failed))


def _flush_board_results() -> None:
    with _BOARD_RESULTS_LOCK:
        rows, _BOARD_RESULTS[:] = list(_BOARD_RESULTS), []
        seen, _BOARD_SEEN_NEW[:] = list(_BOARD_SEEN_NEW), []
    if not rows and not seen:
        return
    conn = get_db()
    try:
        conn.executemany("INSERT OR IGNORE INTO board_urls (url, board, first_seen) VALUES (?,?,?)", seen)
        conn.executemany("UPDATE ats_boards SET failures=failures+1 WHERE kind=? AND token=?", [(k, t) for k, t, f in rows if f])
        conn.executemany("UPDATE ats_boards SET failures=0 WHERE kind=? AND token=?", [(k, t) for k, t, f in rows if not f])
        conn.commit()
    finally:
        conn.close()


def _prefilter(title: str, company: str, url: str, loc: str, rules: dict) -> bool:
    if not title_relevant(title):
        return False
    ok, _ = passes_hard_filters(title, company, url, "", rules)
    if not ok:
        return False
    return location_ok(loc, rules)[0]


def _fetch_board(board: tuple[str, str], rules: dict) -> list[dict]:
    """One board's matching roles; a broken board never takes the whole rotation down."""
    try:
        out = _fetch_board_inner(board, rules)
        if board[0] in ("zoho",) or board[0] in _XS_KINDS:
            _board_watched(f"{board[0]}:{board[1]}")
        return out
    except Exception as exc:
        print(f"  [board ✗] {board[0]}:{board[1][:40]}: {exc}")
        _board_failed(board[0], board[1], True)
        return []


def _fetch_board_inner(board: tuple[str, str], rules: dict) -> list[dict]:
    kind, token = board
    out: list[dict] = []
    max_days = rules.get("freshness", {}).get("max_age_days", 40)
    company = token.split(".")[0].replace("-", " ").replace("_", " ").title()

    if kind == "greenhouse":
        raw = http_get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", timeout=25)
        jobs = raw.get("jobs") if isinstance(raw, dict) else None
        _board_failed(kind, token, jobs is None)
        for j in jobs or []:
            title, url = j.get("title", ""), j.get("absolute_url", "")
            loc = (j.get("location") or {}).get("name", "")
            if not url or not _prefilter(title, company, url, loc, rules):
                continue
            out.append(_job(company, title, url, "ats:greenhouse", rules, location=loc,
                            date=(j.get("updated_at") or "")[:10],
                            jd_api=f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{j.get('id')}",
                            reason=f"Greenhouse · {token}"))
    elif kind == "lever":
        raw = http_get(f"https://api.lever.co/v0/postings/{token}?mode=json", timeout=25)
        _board_failed(kind, token, not isinstance(raw, list))
        for j in raw if isinstance(raw, list) else []:
            title, url = j.get("text", ""), j.get("hostedUrl", "")
            cats = j.get("categories") or {}
            loc = cats.get("location", "") or " / ".join(cats.get("allLocations", []) or [])
            if (j.get("workplaceType") or "").lower() == "remote" and "remote" not in loc.lower():
                loc = (loc + " / Remote").strip(" /")            # Lever keeps "remote" in workplaceType, not the location
            if _vague_remote(loc) and j.get("country"):         # Lever: "Remote" + country "PL" = remote in Poland only
                loc = f"Remote ({j['country']})"
            if not url or not _prefilter(title, company, url, loc, rules):
                continue
            lists = " ".join(f"{x.get('text','')} {_html_to_text(x.get('content',''))}" for x in j.get("lists", []))
            jd = "\n".join([j.get("descriptionPlain", ""), lists, j.get("additionalPlain", "")])
            ms = j.get("createdAt") or 0
            date_s = datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d") if ms else ""
            out.append(_job(company, title, url, "ats:lever", rules, location=loc, date=date_s,
                            jd_text=jd, reason=f"Lever · {token}"))
    elif kind in ("keka", "zoho"):
        jobs = keka_jobs(token) if kind == "keka" else zoho_jobs(token)
        _board_failed(kind, token, jobs is None)
        for j in jobs or []:
            if not j["url"] or not _prefilter(j["title"], company, j["url"], j["location"], rules) or not _fresh_enough(j["date"], rules, j["location"]):
                continue
            if not j["date"]:              # many Zoho boards publish no date at all → date = first seen on a board we already watch
                j["date"] = _first_seen(f"{kind}:{token}", j["url"])
                if not j["date"]:
                    continue               # was already listed when we started watching: age unknown, skip
            _POSTED_CACHE[j["url"]] = j["date"]          # the job system's own publish date (Keka publishedOn / Zoho Date_Opened)
            out.append(_job(company.split(".")[0], j["title"], j["url"], f"ats:{kind}", rules, location=j["location"], date=j["date"],
                            jd_text=(j["jd"] + (f"\nExperience: {j['exp']}" if j["exp"] else "")), reason=f"{kind.title()} · {token}"))
    elif kind == "ashby":
        raw = http_get(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true", timeout=25)
        jobs = raw.get("jobs") if isinstance(raw, dict) else None
        _board_failed(kind, token, jobs is None)
        for j in jobs or []:
            if j.get("isListed") is False:
                continue
            title, url = j.get("title", ""), j.get("jobUrl") or j.get("applyUrl", "")
            loc = j.get("location", "") or ""
            if j.get("isRemote") and "remote" not in loc.lower():
                loc = (loc + " / Remote").strip(" /")
            if _vague_remote(loc) and _ashby_countries(j):      # Ashby: "Remote" + address/secondary countries = remote there
                loc = f"Remote ({', '.join(_ashby_countries(j))[:120]})"
            if not url or not _prefilter(title, company, url, loc, rules):
                continue
            comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
            out.append(_job(company, title, url, "ats:ashby", rules, location=loc,
                            date=(j.get("publishedAt") or "")[:10], salary=comp,
                            jd_text=j.get("descriptionPlain") or _html_to_text(j.get("descriptionHtml", "")),
                            reason=f"Ashby · {token}"))
    elif xs and kind in _XS_KINDS:
        try:
            opts = {"title_ok": title_relevant} if kind in ("rippling", "bamboohr") else {}
            rows = xs.FETCHERS[kind](token, **opts)
        except Exception as exc:
            print(f"  [{kind} ✗] {token}: {exc}")
            rows = []
        _board_failed(kind, token, not rows)            # no rows (dead board, or no India/remote opening): rests until the monthly retry
        out = _xs_jobs(kind, token, rows, rules)
    return out


_XS_KINDS = (tuple(xs.FAST_KINDS) + ("bamboohr",) + tuple(xs.ENTERPRISE_KINDS)) if xs else ()
_WD_API = re.compile(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/[^?#]+)", re.I)
_GH_URL = re.compile(r"https?://(?:job-boards|boards)(\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)")


def _jd_hints(url: str) -> dict:
    """API endpoints that return the full JD for a Workday / Greenhouse posting link (their pages need a browser)."""
    if (m := _WD_API.match(url or "")):
        return {"jd_wd": f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/wday/cxs/{m.group(1)}/{m.group(3)}{m.group(4)}"}
    if (m := re.match(r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([a-z0-9-]+)/([^/]+)(/job/[^?#]+)", url or "", re.I)):
        return {"jd_wd": f"https://{m.group(1)}.myworkdaysite.com/wday/cxs/{m.group(2)}/{m.group(3)}{m.group(4)}"}
    if (m := _GH_URL.match(url or "")):
        return {"jd_api": f"https://boards-api{m.group(1) or ''}.greenhouse.io/v1/boards/{m.group(2)}/jobs/{m.group(3)}"}
    return {}


def _xs_jobs(kind: str, token: str, rows: list[dict], rules: dict, source: str = "") -> list[dict]:
    """Rows from extra_sources → candidate jobs: title / location / freshness prefilter, the job system's own
    opening date, and the full JD (detail API) for the few rows that pass."""
    out = []
    for r in rows or []:
        url, title, loc = r.get("url") or "", r.get("title") or "", r.get("location") or ""
        company = r.get("company") or company_from_url(url)
        if not url or is_aggregator(url) or not _prefilter(title, company, url, loc, rules):
            continue
        posted = r.get("posted_date") or ""
        if not posted and not source:                          # per-company board without dates → first seen
            posted = _first_seen(f"{kind}:{token}", url)
        if posted and not _fresh_enough(posted, rules, loc):
            continue
        if posted:
            _POSTED_CACHE[url] = posted                    # the job system's own published date
        jd = r.get("description") or ""
        if len(jd) < 300:
            jd = xs.detail_jd(kind, r) or jd
        out.append(_job(company, title, url, source or f"ats:{kind}", rules, location=loc, date=posted,
                        jd_text=jd if len(jd) >= 300 else "", reason=f"{kind} · {token.split('|')[0]}", **_jd_hints(url)))
    return out


_POLLED_KINDS = ("greenhouse", "lever", "ashby", "keka", "zoho")


def _harvest_tokens(urls: list[str]) -> int:
    """Every company job link we see names its ATS board → add that board to the rotation (cheapest way to grow)."""
    if not xs:
        return 0
    n = 0
    conn = get_db()
    try:
        for kind, tok in xs.tokens_from_urls(urls):
            if kind == "workday":
                host, tenant, site = tok.split("|")
                n += conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)",
                                  (host.lower(), tenant.lower(), site, "harvest")).rowcount
            elif kind in _POLLED_KINDS or kind in _XS_KINDS:
                t = tok if kind in ("smartrecruiters", "oracle", "eightfold", "phenom", "successfactors", "zoho") else tok.lower()
                n += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                                  (kind, t, "harvest", now_utc())).rowcount
        conn.commit()
    finally:
        conn.close()
    return n


_DATASET_PAGES = ("https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data/ats-directory",)
_DATASET_CSV = "https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data/_r/-/ats-directory/lastroundai-ats-company-directory-2026-08.csv"
_OPEN_JOBS_JSON = "https://raw.githubusercontent.com/ConorsCode/open-jobs-data/main/companies.json"


_CC_HOSTS = {"jobs.ashbyhq.com": "ashby", "jobs.lever.co": "lever", "apply.workable.com": "workable",
             "job-boards.greenhouse.io": "greenhouse", "boards.greenhouse.io": "greenhouse"}
_CC_SLUG = re.compile(r"^https?://(?:www\.)?([a-z0-9.-]+)/([A-Za-z0-9][A-Za-z0-9_.-]{1,60})(?:[/?#]|$)")


def import_commoncrawl_boards(conn: sqlite3.Connection, crawls: int = 2, max_pages: int = 30, budget_s: int = 240) -> bool:
    """Company job boards found in Common Crawl's free public URL index (every Ashby / Lever / Workable / Greenhouse
    board the crawler saw). Small and lesser-known startups mostly show up here, not in the big directories.
    The index is slow (a full pass takes ~50 min), so each scan reads for at most budget_s and resumes next time.
    Returns True once a full pass is finished."""
    cur = json.loads(_kv_get("commoncrawl_cursor") or "{}")
    if not cur.get("apis"):
        info = http_get("https://index.commoncrawl.org/collinfo.json", timeout=40, quiet=True)
        if not isinstance(info, list) or not info:
            return False
        cur = {"apis": [c.get("cdx-api") for c in info[:crawls] if c.get("cdx-api")], "a": 0, "h": 0, "pg": 0, "pages": -1}
    hosts = list(_CC_HOSTS.items())
    t0, added, found = time.time(), 0, 0
    stamp = now_utc()
    while cur["a"] < len(cur["apis"]) and time.time() - t0 < budget_s:
        api = cur["apis"][cur["a"]]
        host, kind = hosts[cur["h"]]
        if cur["pages"] < 0:
            meta = http_get(f"{api}?url={host}/*&output=json&showNumPages=true", timeout=60, quiet=True)
            cur["pages"] = min(int((meta or {}).get("pages", 0) or 0), max_pages) if isinstance(meta, dict) else 0
        if cur["pg"] < cur["pages"]:
            txt = http_get_text(f"{api}?url={host}/*&output=json&fl=url&page={cur['pg']}", timeout=90, quiet=True) or ""
            if not txt:                                   # the index answers 503/504 under load: retry this page next scan
                break
            rows = set()
            for line in txt.splitlines():
                try:
                    u = json.loads(line).get("url", "")
                except ValueError:
                    continue
                m = _CC_SLUG.match(u)
                if m and m.group(1) == host:
                    t = m.group(2).lower()
                    if t not in _BAD_TOKENS and t not in ("api", "embed", "jobs", "j", "o", "v0", "v1", "static", "assets"):
                        rows.add((kind, t))
            found += len(rows)
            for k, t in rows:                             # joins the directory share of the rotation
                added += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                                      (k, t, "dataset", stamp)).rowcount
            conn.commit()
            cur["pg"] += 1
            continue
        cur["h"], cur["pg"], cur["pages"] = cur["h"] + 1, 0, -1   # next host / next crawl
        if cur["h"] >= len(hosts):
            cur["h"], cur["a"] = 0, cur["a"] + 1
    done = cur["a"] >= len(cur["apis"])
    _kv_set("commoncrawl_cursor", "{}" if done else json.dumps(cur))
    print(f"[commoncrawl] {found} board links read · {added} new boards · {'pass complete' if done else 'resumes next scan'}")
    return done


def import_board_datasets(conn: sqlite3.Connection) -> int:
    """Public directories of companies' Greenhouse / Lever / Ashby / Workday boards (LastRound AI ATS directory ~10k,
    open-jobs-data). Dead boards drop out by themselves after 3 failed polls."""
    import csv, io
    rows: list[tuple[str, str]] = []
    wd: list[tuple[str, str, str]] = []
    csv_url = _DATASET_CSV
    for pg in _DATASET_PAGES:                                   # newest monthly file if the page lists one
        h = http_get_text(pg, 30, quiet=True) or ""
        links = sorted(set(re.findall(r'https://datahub\.io/[^"\s]+ats-directory/[^"\s]+\.csv', h)))
        if links:
            csv_url = links[-1]
    try:
        req = urllib.request.Request(csv_url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=90) as r:
            for row in csv.DictReader(io.StringIO(r.read().decode("utf-8", "ignore"))):
                k, t = (row.get("ats_vendor") or "").strip().lower(), (row.get("board_slug") or "").strip().lower()
                if k in ("greenhouse", "lever", "ashby") and t and t not in _BAD_TOKENS:
                    rows.append((k, t))
    except Exception as exc:
        print(f"  [datasets ✗] lastround: {exc}")
    d = http_get(_OPEN_JOBS_JSON, timeout=40, quiet=True)
    for o in d if isinstance(d, list) else []:
        k = (o.get("platform") or "").lower()
        if k in ("greenhouse", "lever", "ashby") and o.get("slug"):
            rows.append((k, o["slug"].lower()))
        elif k == "workday" and isinstance(o.get("workday"), dict):
            w = o["workday"]
            if w.get("tenant") and w.get("site") and w.get("shard"):
                wd.append((f"{w['tenant']}.{w['shard']}.myworkdayjobs.com".lower(), w["tenant"].lower(), w["site"]))
    n = 0
    stamp = now_utc()
    for k, t in rows:
        n += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)", (k, t, "dataset", stamp)).rowcount
    for b in wd:
        n += conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)", (*b, "dataset")).rowcount
    conn.commit()
    print(f"[datasets] {len(rows)} ATS boards + {len(wd)} Workday sites listed → {n} new")
    return n if rows else -1                                   # -1 = download failed → retry next scan


_TOKEN_PACK = BASE_DIR / "data" / "board_tokens.json.gz"
_TOKEN_PACK_VERSION = "2026-12-05"
_BAD_WD_SITES = {"robots.txt", "en", "es", "fr", "de", "wday", "en-us", "login", "jobs"}


def import_token_pack(conn: sqlite3.Connection) -> int:
    """~98k company boards from public lists (Stapply ats-scrapers, MIT; latmay/ats-career-page-urls, CC BY 4.0),
    shipped in data/board_tokens.json.gz. Boards whose name says India go to the priority set."""
    import gzip
    pack = json.loads(gzip.open(_TOKEN_PACK, "rt").read())
    india = {(k, t) for k, t in pack.get("india", [])}
    stamp, n = now_utc(), 0
    for kind, toks in pack.get("kinds", {}).items():
        if kind not in _POLLED_KINDS and kind not in _XS_KINDS:
            continue
        n += conn.executemany("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                              [(kind, t, "india-hint" if (kind, t) in india else "dataset", stamp) for t in toks]).rowcount
    wd = [(h, t, s, "india-hint" if ("workday", f"{h}|{t}|{s}") in india else "dataset")
          for h, t, s in pack.get("workday", []) if s.lower() not in _BAD_WD_SITES]
    n += conn.executemany("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)", wd).rowcount
    conn.execute("DELETE FROM workday_boards WHERE lower(site) IN (%s)" % ",".join("?" * len(_BAD_WD_SITES)), tuple(_BAD_WD_SITES))
    conn.commit()
    print(f"[token-pack] {n} new company boards added")
    return n


def collect_ats_boards(rules: dict) -> list[dict]:
    """Polls company boards in rotation (least recently polled first) so the list can grow to thousands."""
    _load_board_seen()
    conn = get_db()
    if _kv_get("commoncrawl_cursor") not in (None, "", "{}") or _due("commoncrawl_at", 24 * 14):   # ~4 min a scan
        try:
            if import_commoncrawl_boards(conn):
                _kv_set("commoncrawl_at", now_utc())
        except Exception as exc:
            print(f"  [commoncrawl ✗] {exc}")
    if _due("board_datasets_at", 24 * 7):
        try:
            if import_board_datasets(conn) >= 0:
                _kv_set("board_datasets_at", now_utc())
        except Exception as exc:
            print(f"  [datasets ✗] {exc}")
    if _due("board_retry_at", 24 * 7):                  # boards that failed / had nothing get one more poll after a month
        month = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        conn.execute("UPDATE ats_boards SET failures=2 WHERE failures>=3 AND IFNULL(last_polled,'') < ?", (month,))
        conn.execute("UPDATE workday_boards SET failures=3 WHERE failures>=4 AND IFNULL(last_polled,'') < ?", (month,))
        conn.commit()                                   # before _kv_set opens its own connection (else it waits on this one)
        _kv_set("board_retry_at", now_utc())
    for kind, toks in rules.get("ats_boards", {}).items():
        if isinstance(toks, list):
            for t in toks:
                conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)", (kind, t.lower(), "seed", now_utc()))
    conn.commit()
    limit = int(os.environ.get("BOARDS_PER_RUN", "6000" if SCAN_MODE != "light" else "2500"))
    heavy = tuple(xs.ENTERPRISE_KINDS) if xs else ()
    skip = "kind NOT IN (%s)" % ",".join("?" * len(heavy)) if heavy else "1=1"
    total = conn.execute(f"SELECT COUNT(*) FROM ats_boards WHERE failures < 3 AND {skip}", heavy).fetchone()[0]
    # 60% of each scan: boards that already produced India/remote roles (seeded, discovered, or a dataset board that hit);
    # 40%: the big imported directories, so they're all tried without starving the proven boards
    proven = [(r["kind"], r["token"]) for r in conn.execute(
        f"SELECT kind, token FROM ats_boards WHERE failures < 3 AND source != 'dataset' AND {skip} ORDER BY IFNULL(last_polled,'') ASC LIMIT ?",
        (*heavy, int(limit * 0.6)))]
    boards = proven + [(r["kind"], r["token"]) for r in conn.execute(
        f"SELECT kind, token FROM ats_boards WHERE failures < 3 AND source = 'dataset' AND {skip} ORDER BY IFNULL(last_polled,'') ASC LIMIT ?",
        (*heavy, limit - len(proven)))]
    stamp = now_utc()
    conn.executemany("UPDATE ats_boards SET last_polled=? WHERE kind=? AND token=?", [(stamp, k, t) for k, t in boards])
    conn.commit()
    conn.close()
    print(f"[ats-boards] polling {len(boards)} of {total} company boards (rotation)...")
    with ThreadPoolExecutor(32) as ex:
        results = list(ex.map(lambda b: _fetch_board(b, rules), boards))
    _flush_board_results()
    out = [j for r in results for j in r]
    hits = [b for b, r in zip(boards, results) if r]
    if hits:                                             # a directory board that has matching roles joins the proven set
        conn = get_db()
        conn.executemany("UPDATE ats_boards SET source='dataset-hit' WHERE kind=? AND token=? AND source='dataset'", hits)
        conn.commit()
        conn.close()
    print(f"  → {len(out)} candidate roles (India/remote-eligible, title-filtered)")
    return out


def collect_enterprise_ats(rules: dict) -> list[dict]:
    """Big-company job systems that need several searches per company: Oracle Cloud HCM (JPMorgan, Oracle ...),
    Eightfold (Microsoft, Qualcomm, PayPal ...), Phenom (PwC ...), SAP SuccessFactors (Deloitte, HCLTech ...)."""
    if not xs:
        return []
    conn = get_db()
    for kind in xs.ENTERPRISE_KINDS:                     # verified seeds always in the rotation
        for t in xs.SEEDS.get(kind, []):
            conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)", (kind, t, "seed", now_utc()))
    lim = int(os.environ.get("ENTERPRISE_PER_RUN", "40" if SCAN_MODE == "light" else "150"))
    q = ",".join("?" * len(xs.ENTERPRISE_KINDS))
    boards = [(r["kind"], r["token"]) for r in conn.execute(
        f"SELECT kind, token FROM ats_boards WHERE failures < 3 AND kind IN ({q}) AND source != 'dataset' "
        f"ORDER BY IFNULL(last_polled,'') ASC LIMIT ?", (*xs.ENTERPRISE_KINDS, lim // 2))]
    boards += [(r["kind"], r["token"]) for r in conn.execute(
        f"SELECT kind, token FROM ats_boards WHERE failures < 3 AND kind IN ({q}) AND source = 'dataset' "
        f"ORDER BY IFNULL(last_polled,'') ASC LIMIT ?", (*xs.ENTERPRISE_KINDS, lim - len(boards)))]
    conn.executemany("UPDATE ats_boards SET last_polled=? WHERE kind=? AND token=?", [(now_utc(), k, t) for k, t in boards])
    conn.commit()
    conn.close()
    print(f"[enterprise-ats] polling {len(boards)} Oracle / Eightfold / Phenom / SuccessFactors sites ...")
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda b: _fetch_board(b, rules), boards))
    _flush_board_results()
    hits = [b for b, r in zip(boards, results) if r]
    if hits:
        conn = get_db()
        conn.executemany("UPDATE ats_boards SET source='dataset-hit' WHERE kind=? AND token=? AND source='dataset'", hits)
        conn.commit()
        conn.close()
    out = [j for r in results for j in r]
    print(f"  → {len(out)} candidate roles")
    return out


def collect_multi_company(rules: dict) -> list[dict]:
    """Searches that span many companies at once and link to each company's own posting: Remote Rocketship's
    India pages, Google Careers, and (full scans) VC-portfolio boards on Getro + Workable's job search.
    Every company link seen also adds that company's board to the rotation."""
    if not xs:
        return []
    tasks = [("remoterocketship", s) for s in xs.RR_SLUGS] + [("google", q) for q in xs.SEEDS.get("google", [])] \
        + [("remoterocketship_ww", s) for s in xs.RR_WORLD_SLUGS]
    if SCAN_MODE == "full":
        tasks += [("getro", t) for t in xs.SEEDS.get("getro", [])] + [("workable_search", q) for q in xs.SEEDS.get("workable_search", [])] \
            + [("getro_remote", t) for t in xs.SEEDS.get("getro", [])]
    src = {"remoterocketship": "remoterocketship", "remoterocketship_ww": "remoterocketship", "google": "bigco:google", "getro": "getro",
           "getro_remote": "getro", "workable_search": "ats:workable"}

    def run(t):
        try:
            return t, xs.FETCHERS[t[0]](t[1])
        except Exception as exc:
            print(f"  [{t[0]} ✗] {t[1]}: {exc}")
            return t, []
    out, seen_urls = [], []
    with ThreadPoolExecutor(6) as ex:
        for (kind, tok), rows in ex.map(run, tasks):
            seen_urls += [r.get("url", "") for r in rows]
            if kind in ("remoterocketship", "remoterocketship_ww", "getro", "getro_remote"):     # their dates are when *they* saw the job: use the company's own
                rows = [dict(r, posted_date="") for r in rows]
            out += _xs_jobs(kind, tok, rows, rules, source=src[kind])
    added = _harvest_tokens(seen_urls)
    print(f"[multi-company] {len(tasks)} searches → {len(out)} candidate roles · {added} new company boards found")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  WORKDAY  (huge companies; the public CXS JSON API returns the full JD without a browser)
# ═══════════════════════════════════════════════════════════════════════════
_WD_URL = re.compile(r"https?://([a-z0-9\-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)", re.I)
_WD_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
_WD_QUERIES = ["software engineer", "developer", "react", "node", "javascript", "full stack"]
_WD_NAMES = {"jiostar": "JioStar", "capitalone": "Capital One", "americanexpress": "American Express", "thomsonreuters": "Thomson Reuters",
             "redhat": "Red Hat", "paypal": "PayPal", "hp": "HP", "ge": "GE", "netapp": "NetApp", "blackrock": "BlackRock"}


_HOST_LAST: dict[str, float] = {}
_HOST_LOCK = threading.Lock()


def _host_gap(host: str, gap: float) -> None:
    """Block until at least `gap` seconds passed since the last request to this host (shared by all threads)."""
    while True:
        with _HOST_LOCK:
            now = time.time()
            wait = _HOST_LAST.get(host, 0) + gap - now
            if wait <= 0:
                _HOST_LAST[host] = now
                return
        time.sleep(min(wait, gap))


def workday_board_from_url(url: str) -> tuple[str, str, str] | None:
    m = _WD_URL.match(url or "")
    if not m or m.group(3).lower() in ("wday", "en-us"):
        return None
    return f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com".lower(), m.group(1).lower(), m.group(3)


def register_workday(conn: sqlite3.Connection, url: str, source: str = "") -> None:
    b = workday_board_from_url(url)
    if b:
        conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)", (*b, source))
        conn.commit()


def _fetch_workday(board: tuple[str, str, str], rules: dict) -> list[dict]:
    host, tenant, site = board
    company = _WD_NAMES.get(tenant, tenant.replace("-", " ").title())
    out: dict[str, dict] = {}
    deadline = time.time() + 75                                   # never let one slow / rate-limited tenant stall the scan
    throttled = 0
    pre = http_post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",       # one cheap call: any opening in India at all?
                    {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": "India"}, timeout=20, extra_headers=_WD_HEADERS)
    if isinstance(pre, dict) and pre.get("jobPostings") == [] and not re.search(r"remote", site, re.I):
        _wd_failed(board, False)
        return []
    for q in _WD_QUERIES:
        for offset in (0, 20):
            if time.time() > deadline or throttled >= 2:
                break
            d = http_post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                          {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q},
                          timeout=20, extra_headers=_WD_HEADERS)
            if not isinstance(d, dict) or d.get("jobPostings") is None:
                throttled += 1                                    # 429 / blocked: back off, try the next query once
                time.sleep(3)
                break
            posts = d["jobPostings"]
            for j in posts:
                path, title, loc = j.get("externalPath", ""), j.get("title", ""), j.get("locationsText", "")
                if not path or path in out:
                    continue
                multi = bool(re.match(r"\d+\s+locations", loc or "", re.I))
                if not _prefilter(title, company, f"https://{host}/{site}{path}", "" if multi else loc, rules):
                    continue
                out[path] = _job(company, title, f"https://{host}/{site}{path}", "ats:workday", rules, location="" if multi else loc,
                                 jd_wd=f"https://{host}/wday/cxs/{tenant}/{site}{path}", reason=f"Workday · {tenant}")
            if len(posts) < 20:
                break
            time.sleep(0.3)
    _wd_failed(board, throttled >= 2 and not out)
    return list(out.values())


_WD_RESULTS: list[tuple[tuple[str, str, str], bool]] = []


def _wd_failed(board: tuple[str, str, str], failed: bool) -> None:
    with _BOARD_RESULTS_LOCK:                                    # written in one go after polling (see _flush_board_results)
        _WD_RESULTS.append((board, failed))


def _flush_wd_results() -> None:
    with _BOARD_RESULTS_LOCK:
        rows, _WD_RESULTS[:] = list(_WD_RESULTS), []
    if not rows:
        return
    conn = get_db()
    try:
        conn.executemany("UPDATE workday_boards SET failures=failures+1 WHERE host=? AND tenant=? AND site=?", [b for b, f in rows if f])
        conn.executemany("UPDATE workday_boards SET failures=0 WHERE host=? AND tenant=? AND site=?", [b for b, f in rows if not f])
        conn.commit()
    finally:
        conn.close()


def collect_workday(rules: dict) -> list[dict]:
    conn = get_db()
    for b in rules.get("workday_boards", []):
        conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)",
                     (b["host"], b["tenant"], b["site"], "seed"))
    conn.commit()
    lim = int(os.environ.get("WORKDAY_PER_RUN", "400" if SCAN_MODE == "light" else "1500"))
    # half proven (seeded / harvested / India-named sites), half the big imported list — each least-recently-polled first
    boards = [(r["host"], r["tenant"], r["site"]) for r in conn.execute(
        "SELECT host, tenant, site FROM workday_boards WHERE failures < 4 AND IFNULL(source,'') != 'dataset' "
        "ORDER BY IFNULL(last_polled,'') ASC LIMIT ?", (lim // 2,))]
    boards += [(r["host"], r["tenant"], r["site"]) for r in conn.execute(
        "SELECT host, tenant, site FROM workday_boards WHERE failures < 4 AND IFNULL(source,'') = 'dataset' "
        "ORDER BY IFNULL(last_polled,'') ASC LIMIT ?", (lim - len(boards),))]
    stamp = now_utc()
    conn.executemany("UPDATE workday_boards SET last_polled=? WHERE host=? AND tenant=? AND site=?", [(stamp, *b) for b in boards])
    conn.commit()
    conn.close()
    print(f"[workday] polling {len(boards)} Workday career sites ...")
    with ThreadPoolExecutor(10) as ex:
        results = list(ex.map(lambda b: _fetch_workday(b, rules), boards))
    _flush_wd_results()
    out = [j for r in results for j in r]
    print(f"  → {len(out)} candidate roles")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  DIRECT-LINK RESOLUTION  (company/ATS page for a role found on a job board)
# ═══════════════════════════════════════════════════════════════════════════

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_BAD_MAIL = ("noreply", "no-reply", "donotreply", "do-not-reply", "privacy@", "legal@", "abuse@", "press@",
             "support@", "billing@", "sales@", "example.", "sentry", "unsubscribe", "webmaster@", "notifications@",
             "accessibility@", "dpo@", "security@", "compliance@", "applyassistance", "accommodation", "reasonableaccommodation",
             "disability", "talentacquisitionhelp", "candidatesupport", "recruitingsupport")
_MAIL_CTX = re.compile(r"apply|send|e-?mail|mail|resume|r[eé]sum[eé]|\bcv\b|reach|contact|submit|application|"
                       r"interested|share|drop|write to|forward|hiring|careers?|jobs?", re.I)


_STRONG_MAIL_CTX = re.compile(r"send|apply|resume|r[eé]sum[eé]|\bcv\b|submit|application|e-?mail (?:your|us|me|at|to)|"
                              r"drop (?:us|your)|forward|write to|interested candidates", re.I)
_BAD_DOMAINS = ("email.com", "domain.com", "yourcompany", "company.com", "mail.com", "example.")


def find_apply_email(text: str, own_host: str = "") -> str | None:
    """An address the JD tells candidates to send their application to (never the job board's own address)."""
    t = text or ""
    for m in _EMAIL_RE.finditer(t):
        e = m.group(0).lower().rstrip(".")
        dom = e.split("@", 1)[1]
        if e.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".woff", ".css", ".js")) or any(b in e for b in _BAD_MAIL):
            continue
        if any(b in dom for b in _BAD_DOMAINS) or e.split("@")[0] in ("you", "name", "yourname", "your.name", "user", "accessibility", "dpo", "privacy"):
            continue
        if any(dom == a or dom.endswith("." + a) for a in AGGREGATOR_HOSTS) or (own_host and (dom == own_host or dom.endswith("." + own_host))):
            continue
        if _STRONG_MAIL_CTX.search(t[max(0, m.start() - 140): m.end() + 40]):
            return e
    return None


def _posting_text(url: str) -> str:
    st, _lk, text, _f, _a = check_page(url)
    if len(text or "") >= 300:
        return text
    return _fetch_page(url)[0]


_SLUG_STOP = {"inc", "llc", "ltd", "limited", "pvt", "private", "corp", "corporation", "co", "company", "technologies",
              "technology", "labs", "lab", "software", "solutions", "systems", "the", "group", "global", "india",
              "hq", "ai", "io", "app", "apps"}


def _slug_candidates(company: str) -> list[str]:
    words = [w for w in re.sub(r"[^a-z0-9 ]+", " ", (company or "").lower().replace("&", " and ")).split() if w]
    core = [w for w in words if w not in _SLUG_STOP] or words
    out: list[str] = []
    for c in ("".join(words), "".join(core), "-".join(core), core[0] if core else "", "".join(core[:2])):
        if c and len(c) > 2 and c not in out:
            out.append(c)
    return out[:4]


# ── Keka & Zoho Recruit (very common with Indian startups) — public job lists with the full JD ─────────
_KEKA_GUID: dict[str, str | None] = {}


def keka_jobs(sub: str) -> list[dict] | None:
    """[{title, url, location, jd, exp, date}] from <sub>.keka.com, or None when it isn't a Keka customer."""
    if sub not in _KEKA_GUID:
        h = http_get_text(f"https://{sub}.keka.com/careers/", 15, quiet=True)
        m = re.search(r"/ats/documents/([0-9a-f-]{36})/careerportal", h or "")
        _KEKA_GUID[sub] = m.group(1) if m else None
    guid = _KEKA_GUID[sub]
    if not guid:
        return None
    d = http_get(f"https://{sub}.keka.com/careers/api/embedjobs/default/active/{guid}", timeout=20, quiet=True)
    if not isinstance(d, list):
        return None
    out = []
    for j in d:
        locs = j.get("jobLocations") or []
        loc = " / ".join(", ".join(x for x in (l.get("city"), l.get("state"), l.get("countryCode")) if x) for l in locs if isinstance(l, dict))
        out.append({"title": j.get("title", ""), "url": f"https://{sub}.keka.com/careers/jobdetails/{j.get('id')}",
                    "location": loc, "jd": _html_to_text(j.get("description") or ""), "exp": j.get("experience") or "",
                    "date": (j.get("publishedOn") or "")[:10]})
    return out


def zoho_jobs(token: str) -> list[dict] | None:
    """token = "<sub>.in" / "<sub>.com" (or a bare name: both domains are tried)."""
    hosts = [f"{token.rsplit('.', 1)[0]}.zohorecruit.{token.rsplit('.', 1)[1]}"] if "." in token else \
            [f"{token}.zohorecruit.in", f"{token}.zohorecruit.com"]
    for host in hosts:
        d = http_get(f"https://{host}/recruit/v2/public/Job_Openings?pagename=Careers&source=CareerSite", timeout=20, quiet=True)
        if isinstance(d, dict) and d.get("code") == "success":
            out = []
            for j in d.get("data") or []:
                if str(j.get("Publish", "True")) == "False":
                    continue
                loc = ", ".join(x for x in (j.get("City"), j.get("State"), j.get("Country")) if x)
                if str(j.get("Remote_Job", "")).lower() == "true":
                    loc = (loc + " / Remote").strip(" /")
                try:
                    date = datetime.strptime(j.get("Date_Opened") or "", "%m/%d/%Y").strftime("%Y-%m-%d")
                except (ValueError, TypeError):
                    date = ""
                out.append({"title": j.get("Posting_Title") or j.get("Job_Opening_Name", ""), "url": j.get("$url", ""),
                            "location": loc, "jd": _html_to_text(j.get("Job_Description") or ""),
                            "exp": str(j.get("Work_Experience") or "").replace("None", ""), "date": date})
            return out
    return None


_ZOHO_PAGE = re.compile(r"/jobs/Careers/\d{10,}", re.I)      # Zoho Recruit career site (zohorecruit.* or a custom domain)


def _zoho_page_job(url: str) -> dict | None:
    """A Zoho Recruit job page renders through JavaScript: its readable text is script code, and the real posting
    sits in `jobs = JSON.parse('…')`. → {jd, date, location} for the job id in the URL, or None."""
    page = http_get_text(url, 25, quiet=True, limit=6_000_000) or ""   # the job JSON sits near the end of a ~1.7 MB page
    m = re.search(r"jobs = JSON\.parse\('(.*?)'\);", page, re.S)
    if not m:
        return None
    def _unjs(s: str) -> str:
        return re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)",
                      lambda e: chr(int(e.group(1)[1:], 16)) if e.group(1)[0] in "xu" and len(e.group(1)) > 1 else e.group(1), s)
    try:
        jobs = json.loads(_unjs(m.group(1)))
    except ValueError:
        return None
    jid = _ZOHO_PAGE.search(url).group(0).rsplit("/", 1)[1]
    j = next((x for x in jobs if str(x.get("id")) == jid), jobs[0] if len(jobs) == 1 else None)
    if not j:
        return None
    raw = (j.get("Date_Opened") or "").strip()
    date = ""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            date = datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
            break
        except ValueError:
            continue
    loc = ", ".join(x for x in (j.get("City"), j.get("State"), j.get("Country")) if x)
    if str(j.get("Remote_Job", "")).lower() == "true":
        loc = (loc + " / Remote").strip(" /")
    jd = _html_to_text(j.get("Job_Description") or "")
    head = " · ".join(f"{k.replace('_', ' ')}: {j[k]}" for k in ("Posting_Title", "Job_Type", "Work_Experience", "Salary")
                      if j.get(k))
    return {"jd": (head + "\n\n" + jd).strip(), "date": date, "location": loc}


_ATS_LIST_CACHE: dict[tuple[str, str], tuple[float, list | None]] = {}


_ATS_DATES: dict = {}


def _remember_dates(kind: str, items) -> None:
    for j in items or []:
        try:
            if kind == "greenhouse":
                u, d = j.get("absolute_url", ""), (j.get("first_published") or j.get("updated_at") or "")[:10]
            elif kind == "lever":
                u, ms = j.get("hostedUrl", ""), j.get("createdAt")
                d = datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d") if ms else ""
            elif kind == "ashby":
                u, d = j.get("jobUrl") or j.get("applyUrl", ""), (j.get("publishedAt") or "")[:10]
            elif kind == "recruitee":
                u, d = j.get("careers_url", ""), (j.get("published_at") or j.get("created_at") or "")[:10]
            elif kind == "workable":
                u, d = j.get("url") or j.get("shortlink", ""), (j.get("published_on") or j.get("created_at") or "")[:10]
            else:
                continue
            if u and d:
                _ATS_DATES[u] = d
        except Exception:
            continue


def _ats_postings(kind: str, slug: str) -> list[tuple[str, str, str]] | None:
    """[(title, url, location)] for a public ATS board, or None when the board doesn't exist (cached 1h / 10min)."""
    key = (kind, slug)
    hit = _ATS_LIST_CACHE.get(key)
    if hit and time.time() - hit[0] < (3600 if hit[1] else 600):
        return hit[1]
    res: list[tuple[str, str, str]] | None = None
    try:
        if kind == "greenhouse":
            d = http_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=15, quiet=True)
            if isinstance(d, dict) and "jobs" in d:
                _remember_dates("greenhouse", d["jobs"])
                res = [(j.get("title", ""), j.get("absolute_url", ""), (j.get("location") or {}).get("name", "")) for j in d["jobs"]]
        elif kind == "lever":
            d = http_get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=15, quiet=True)
            if isinstance(d, list):
                _remember_dates("lever", d)
                res = [(j.get("text", ""), j.get("hostedUrl", ""), (j.get("categories") or {}).get("location", "") or "") for j in d]
        elif kind == "ashby":
            d = http_get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=15, quiet=True)
            if isinstance(d, dict) and "jobs" in d:
                _remember_dates("ashby", d["jobs"])
                res = [(j.get("title", ""), j.get("jobUrl") or j.get("applyUrl", ""),
                        (j.get("location", "") or "") + (" / Remote" if j.get("isRemote") else "")) for j in d["jobs"]]
        elif kind == "recruitee":
            d = http_get(f"https://{slug}.recruitee.com/api/offers/", timeout=15, quiet=True)
            if isinstance(d, dict) and "offers" in d:
                _remember_dates("recruitee", d["offers"])
                res = [(j.get("title", ""), j.get("careers_url", ""), j.get("location", "") or "") for j in d["offers"]]
        elif kind == "smartrecruiters":
            d = http_get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100", timeout=15, quiet=True)
            if isinstance(d, dict) and d.get("totalFound", 0) > 0:
                res = [(j.get("name", ""), f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}",
                        (j.get("location") or {}).get("city", "") + " " + (j.get("location") or {}).get("country", "")) for j in d.get("content", [])]
        elif kind == "bamboohr":
            d = http_get(f"https://{slug}.bamboohr.com/careers/list", timeout=15, quiet=True)
            if isinstance(d, dict) and isinstance(d.get("result"), list):
                res = [(j.get("jobOpeningName", ""), f"https://{slug}.bamboohr.com/careers/{j.get('id')}",
                        ((j.get("location") or {}).get("city") or "") + " " + ((j.get("location") or {}).get("state") or "")) for j in d["result"]]
        elif kind == "breezy":
            d = http_get(f"https://{slug}.breezy.hr/json", timeout=15, quiet=True)
            if isinstance(d, list) and d:
                res = [(j.get("name", ""), j.get("url", ""), ((j.get("location") or {}).get("name") or "")) for j in d]
        elif kind == "keka":
            kj = keka_jobs(slug)
            res = [(j["title"], j["url"], j["location"]) for j in kj] if kj is not None else None
        elif kind == "zoho":
            zj = zoho_jobs(slug)
            res = [(j["title"], j["url"], j["location"]) for j in zj] if zj is not None else None
        elif kind == "workable":
            d = http_get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", timeout=15, quiet=True)
            if isinstance(d, dict) and "jobs" in d:
                _remember_dates("workable", d["jobs"])
                res = [(j.get("title", ""), j.get("url") or j.get("shortlink", ""), j.get("city", "") + " " + j.get("country", "")) for j in d["jobs"]]
    except Exception:
        res = None
    _ATS_LIST_CACHE[key] = (time.time(), res)
    return res


# ── Is the job still on the company's careers listing? ───────────────────────────────────────────────────────
# User, 2026-12-10 (NielsenIQ): a job page that still opens is not proof the role is open — companies leave filled
# roles' pages up. When the company's job system can tell us, the role must still be listed there; when it can't,
# the job stays.
def _api_get(url: str, timeout: int = 20) -> tuple[int, object]:
    """(HTTP status, parsed JSON or None). Status 0 = network error / timeout: never read as 'closed'."""
    req = urllib.request.Request(url.split("#")[0], headers={**_HEADERS, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            try:
                return r.status, json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                return r.status, None
    except urllib.error.HTTPError as e:
        if e.code == 429 and timeout > 0 and not url.endswith("#retried2"):
            time.sleep(4 if "#retried" not in url else 10)  # Workday rate-limits bursts: wait and retry twice
            return _api_get(url + ("#retried2" if "#retried" in url else "#retried"), timeout)
        return e.code, None
    except Exception:
        return 0, None


def _himalayas_listed(url: str) -> bool | None:
    """Himalayas answers 403 to scripts on job pages; its public search API lists only live jobs. Search the company's
    jobs by the posting's own title words and look for this exact posting."""
    m = re.search(r"himalayas\.app/companies/([^/]+)/jobs/([^/?#]+)", url or "")
    if not m:
        return None
    co, slug = m.group(1), m.group(2)
    words = re.sub(r"-\d{6,}$", "", slug).replace("-", " ")
    seen_any = False
    for page in range(1, 11):
        st, d = _api_get(f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(words)}&company={co}&page={page}")
        if st != 200 or not isinstance(d, dict):
            return None
        jobs = d.get("jobs") or []
        if (d.get("totalCount") or 0) > 200:
            return None                                       # too broad to be sure
        for j in jobs:
            seen_any = True
            if (j.get("guid") or "").split("?")[0].rstrip("/").endswith(f"/jobs/{slug}"):
                return True
        if len(jobs) < 20:
            break
    return False if seen_any or (d.get("totalCount") == 0) else None


def _in_listing(rows, key: str, tail: bool = False) -> bool | None:
    """Is `key` (a job id) in one of the listing's URLs? tail=True: the URL must end with it ('/o/role' ≠ '/o/role-11')."""
    if rows is None:
        return None                                    # listing unreadable: can't tell
    key = (key or "").lower()
    return any(key and ((u or "").lower().split("?")[0].rstrip("/").endswith(key) if tail else key in (u or "").lower())
               for _t, u, _l in rows)


def job_still_listed(url: str) -> tuple[bool | None, str]:
    """(True, how) = the company's job system lists it as open · (False, how) = closed / no longer on its careers
    listing · (None, '') = this job system can't be checked (the job is kept)."""
    u = url or ""
    try:
        if (m := re.search(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d{6,})", u, re.I)):
            st, d = _api_get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}")
            if st in (404, 410):
                return False, "SmartRecruiters: posting removed"
            if st == 200 and isinstance(d, dict):
                return (d.get("active") is not False), "SmartRecruiters: posting " + ("active" if d.get("active") is not False else "inactive (closed)")
        elif (m := _GH_URL.match(u)):
            st, _d = _api_get(f"https://boards-api{m.group(1) or ''}.greenhouse.io/v1/boards/{m.group(2)}/jobs/{m.group(3)}")
            if st in (404, 410):
                return False, "Greenhouse: job removed from the board"
            if st == 200:
                return True, "Greenhouse: on the board"
        elif (m := re.search(r"https?://jobs(\.eu)?\.lever\.co/([^/]+)/([0-9a-f-]{36})", u)):
            st, _d = _api_get(f"https://api{m.group(1) or ''}.lever.co/v0/postings/{m.group(2)}/{m.group(3)}")
            if st in (404, 410):
                return False, "Lever: posting removed"
            if st == 200:
                return True, "Lever: posting live"
        elif (m := re.search(r"https?://jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", u)):
            r = _in_listing(_ats_postings("ashby", m.group(1)), m.group(2))
            if r is not None:
                return r, "Ashby: " + ("on the job board" if r else "not on the job board any more")
        elif (m := _WD_API.match(u)):
            st, d = _api_get(f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/wday/cxs/{m.group(1)}/{m.group(3)}{m.group(4)}")
            if st in (404, 410):
                return False, "Workday: job removed"
            info = d.get("jobPostingInfo") if st == 200 and isinstance(d, dict) else None
            if isinstance(info, dict):
                if info.get("canApply") is False:
                    return False, "Workday: applications closed"
                return True, "Workday: job open"
            # 403 (closed posting on some links) / 429 (the runner is rate-limited): ask the site's own job list
            if st not in (0, 200) and (rm := re.search(r"_([A-Za-z]{0,4}-?\d{3,})(?:-\d+)?$", m.group(4))):
                rid = rm.group(1)                     # also "R-00288551" (RBS, 2026-12-16: expired but kept listed)
                base = f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/wday/cxs/{m.group(1)}/{m.group(3)}/jobs"
                for attempt in range(4):
                    _host_gap(_netloc(base), 1.1)
                    lst = http_post(base, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": rid}, timeout=20,
                                    extra_headers=_WD_HEADERS)
                    if isinstance(lst, dict) and lst.get("jobPostings") is not None and "total" in lst:
                        hit = any(rid.lower() in (x.get("externalPath") or "").lower() for x in lst["jobPostings"])
                        return hit, "Workday: " + ("on the job list" if hit else "not on the job list any more")
                    time.sleep(3 + attempt * 4)
        elif (m := re.search(r"https?://([a-z0-9-]+\.eightfold\.ai)/careers/job/([A-Za-z0-9_-]+)", u, re.I)):
            st, d = _api_get(f"https://{m.group(1)}/api/apply/v2/jobs/{m.group(2)}")
            if st in (404, 410):
                return False, "Eightfold: job removed"
            if st == 200 and isinstance(d, dict) and d.get("id"):
                return True, "Eightfold: job open"
        elif (m := re.search(r"https?://([^/]+)/hcmUI/CandidateExperience/[a-z-]+/sites/([^/]+)/job/([A-Za-z0-9_-]+)", u, re.I)):
            st, d = _api_get(f"https://{m.group(1)}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?onlyData=true"
                             f"&finder=ById;Id=%22{m.group(3)}%22,siteNumber={m.group(2)}")
            if st == 200 and isinstance(d, dict) and isinstance(d.get("items"), list):
                return bool(d["items"]), "Oracle: " + ("requisition open" if d["items"] else "requisition no longer posted")
        elif (m := re.search(r"//([a-z0-9-]+)\.keka\.com/careers/jobdetails/(\d+)", u, re.I)):
            kj = keka_jobs(m.group(1))
            r = None if kj is None else any(j["url"].rstrip("/").endswith("/" + m.group(2)) for j in kj)
            if r is not None:
                return r, "Keka: " + ("on the careers page" if r else "not on the careers page any more")
        elif (m := re.search(r"//([a-z0-9-]+)\.zohorecruit\.(in|com|eu)/jobs/Careers/(\d{10,})", u, re.I)):
            r = _in_listing(_ats_postings("zoho", f"{m.group(1)}.{m.group(2)}"), m.group(3))
            if r is not None:
                return r, "Zoho Recruit: " + ("on the careers page" if r else "not on the careers page any more")
        elif (m := re.search(r"//([a-z0-9-]+)\.recruitee\.com/o/([^/?#]+)", u, re.I)):
            r = _in_listing(_ats_postings("recruitee", m.group(1)), "/o/" + m.group(2), tail=True)
            if r is not None:
                return r, "Recruitee: " + ("on the careers page" if r else "not on the careers page any more")
        elif (m := re.search(r"//([a-z0-9-]+)\.bamboohr\.com/careers/(\d+)", u, re.I)):
            r = _in_listing(_ats_postings("bamboohr", m.group(1)), f"/careers/{m.group(2)}", tail=True)
            if r is not None:
                return r, "BambooHR: " + ("on the careers page" if r else "not on the careers page any more")
        elif (m := re.search(r"//([a-z0-9-]+)\.breezy\.hr/p/([0-9a-f]{8,})", u, re.I)):
            r = _in_listing(_ats_postings("breezy", m.group(1)), m.group(2))
            if r is not None:
                return r, "Breezy: " + ("on the careers page" if r else "not on the careers page any more")
        elif "himalayas.app/companies/" in u:
            r = _himalayas_listed(u)
            if r is not None:
                return r, "Himalayas: " + ("job live" if r else "job no longer listed")
        elif (m := re.search(r"apply\.workable\.com/([^/]+)/j/([A-Z0-9]+)", u, re.I)):
            r = _in_listing(_ats_postings("workable", m.group(1)), m.group(2))
            if r is not None:
                return r, "Workable: " + ("on the careers page" if r else "not on the careers page any more")
    except Exception:
        pass
    return None, ""


_LEVEL_TOKENS =re.compile(r"\b(senior|sr|staff|principal|lead|junior|jr|intern|manager|head|architect|associate|ii|iii|iv|2|3|4|5)\b")


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


_HIM_DATES: dict | None = None


def _himalayas_real_dates() -> dict:
    """data/himalayas_dates.json: Himalayas job URL → the datePosted its own page shows (read in a real browser, since the
    pages block scripts). Refreshed on request; a date here overrides Himalayas' API re-listing date."""
    global _HIM_DATES
    if _HIM_DATES is None:
        try:
            _HIM_DATES = json.loads(Path(__file__).with_name("data").joinpath("himalayas_dates.json").read_text())
        except Exception:
            _HIM_DATES = {}
    return _HIM_DATES


_HIM_PAGES: dict | None = None


def _himalayas_pages() -> dict:
    """data/himalayas_pages.json: Himalayas job URL → what its own page says, read in a real browser (the pages block
    scripts): {"date", "jd" (the complete job description), "loc" (who may apply), "read"}. HARD RULE (user,
    2026-12-11): a Himalayas job is shown only after its page has been read this way and its full JD passed every rule."""
    global _HIM_PAGES
    if _HIM_PAGES is None:
        try:
            _HIM_PAGES = json.loads(Path(__file__).with_name("data").joinpath("himalayas_pages.json").read_text())
        except Exception:
            _HIM_PAGES = {}
    return _HIM_PAGES


def himalayas_page_problem(url: str, title: str, company: str, location: str, rules: dict) -> tuple[str, dict | None]:
    """The Himalayas hard rule → ('' and the page record) when the job may be shown, else (reason, None)."""
    u = (url or "").split("?")[0]
    pg = _himalayas_pages().get(u)
    if not pg or not pg.get("date") or len(pg.get("jd") or "") < 300:
        co = re.search(r"himalayas\.app/companies/([^/]+)/", u)
        if co and co.group(1) in _himalayas_relisters():
            return f"Himalayas re-lister: {co.group(1)} re-posts years-old jobs as new (page not read)", None
        return "Himalayas job page not read yet: held until its date and full JD are read on the page", None
    if (days_ago(pg["date"]) or 0) > _max_age(rules, location or ""):
        return f"stale posting (Himalayas page says posted {pg['date']})", None
    loc = pg.get("loc") or location or ""
    ok, why, _ = analyze_jd(title, company, pg["jd"], rules, loc, "", u)
    if not ok:
        return f"Himalayas page JD: {why}", None
    return "", pg


def _himalayas_relisters() -> set[str]:
    """Companies whose Himalayas jobs were found, on their own pages, to be more than a year older than the date
    Himalayas' feed gave them: their unverified jobs are old re-posts (EnthuZiastic: 2023 jobs shown as Nov 2026)."""
    out = set()
    dates = dict(_himalayas_real_dates())
    dates.update({u: p.get("date") for u, p in _himalayas_pages().items() if p.get("date")})
    for u, d in dates.items():
        m = re.search(r"/companies/([^/]+)/", u)
        if m and (days_ago(d) or 0) > 365:
            out.add(m.group(1))
    return out


def resolve_direct(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Company's own posting on a public ATS board → (url, ATS location). The full title must match, seniority tokens must
    be identical, and an India-eligible posting is preferred when the company lists the same role in several places."""
    import difflib
    want = _norm_title(title)
    if not want:
        return None
    want_lv = set(_LEVEL_TOKENS.findall(want))
    kinds_all = ("greenhouse", "lever", "ashby", "workable", "recruitee", "smartrecruiters", "bamboohr", "breezy", "keka", "zoho")
    slugs = [(s, kinds_all) for s in _slug_candidates(company)]
    # global companies often keep India roles on a separate regional board (DoorDash: doordashusa vs doordashindia)
    base = (_slug_candidates(company) or [""])[0]
    if base:
        slugs += [(base + "india", ("greenhouse", "lever", "ashby")), (base + "-india", ("lever", "ashby"))]
    fallback = None                                          # a matching posting outside India: used only if no India one exists
    for slug, kinds in slugs:
        for kind in kinds:
            posts = _ats_postings(kind, slug)
            if not posts:
                continue
            cands = []
            for t, u, loc in posts:
                if not u:
                    continue
                nt = _norm_title(t)
                if set(_LEVEL_TOKENS.findall(nt)) != want_lv:
                    continue
                r = difflib.SequenceMatcher(None, want, nt).ratio()
                if r >= 0.95:
                    cands.append((r, u, loc))
            if cands:
                ok_loc = [c for c in cands if not rules or location_ok(c[2], rules)[0]]
                if ok_loc:
                    pick = max(ok_loc, key=lambda c: c[0])
                    return pick[1], pick[2]
                if fallback is None:
                    pick = max(cands, key=lambda c: c[0])
                    fallback = (pick[1], pick[2])
    return fallback


_SITE_RES_CACHE: dict[tuple[str, str], tuple[str, str] | None] = {}


def resolve_via_site(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Fallback for companies on no supported ATS: open their own website's careers page, find the exact job link
    (or an ATS board linked from it) → (url, location)."""
    import difflib
    key = (_company_key(company), _norm_title(title))
    if key in _SITE_RES_CACHE:
        return _SITE_RES_CACHE[key]
    result = None
    try:
        found = _find_company_site(company)
        if found:
            base, home = found
            want = _norm_title(title)
            want_lv = set(_LEVEL_TOKENS.findall(want))
            pages = [(base, home)]
            for pth in ("/careers", "/jobs", "/join-us", "/company/careers", "/about/careers", "/careers/open-positions"):
                h = http_get_text(base.rstrip("/") + pth, timeout=6, quiet=True)
                if h and len(h) > 600:
                    pages.append((base.rstrip("/") + pth, h))
            if _CHROME or _sync_playwright:               # careers pages are often JS-rendered → also try the real browser
                for pth in ("/careers", "/jobs"):
                    dom = render_page(base.rstrip("/") + pth, 8000)
                    if dom and len(dom) > 1500 and not any(ch in dom.lower()[:1500] for ch in _CHALLENGE):
                        pages.append((base.rstrip("/") + pth, dom))
            for page_url, h in pages:
                for href, anchor in re.findall(r'<a\b[^>]*?href="([^"#][^"]*)"[^>]*>(.*?)</a>', h, re.S | re.I):
                    u = urllib.parse.urljoin(page_url, htmllib.unescape(href))
                    txt = _norm_title(re.sub(r"<[^>]+>", " ", htmllib.unescape(anchor)))
                    head = txt[:len(want) + 3].strip()              # card text = title + teaser; compare the title part only
                    if head and set(_LEVEL_TOKENS.findall(head)) == want_lv and (
                            head.startswith(want) or difflib.SequenceMatcher(None, want, head[:len(want)]).ratio() >= 0.95) \
                            and u.startswith("http") and not bad_apply_target(u):
                        result = (u, "")
                        break
                    ab = ats_board_from_url(u)
                    if ab and not result and ab[0] in ("greenhouse", "lever", "ashby"):
                        posts = _ats_postings(ab[0], ab[1]) or []
                        for tt, uu, loc in posts:
                            nt = _norm_title(tt)
                            if uu and set(_LEVEL_TOKENS.findall(nt)) == want_lv and difflib.SequenceMatcher(None, want, nt).ratio() >= 0.95:
                                result = (uu, loc)
                                break
                    if result:
                        break
                if result:
                    break
    except Exception:
        result = None
    _SITE_RES_CACHE[key] = result
    return result


_URL_LEVELS = {"senior", "sr", "staff", "principal", "lead", "architect", "manager", "director", "head", "intern", "internship",
               "trainee", "vp", "advisor"}


def _url_level_conflict(title: str, url: str) -> bool:
    """The company link names a seniority the role's title doesn't ('Tech-Lead-…' for 'Software Development Engineer')."""
    path = set(re.split(r"[^a-z]+", urllib.parse.urlparse(url or "").path.lower()))
    have = set(re.split(r"[^a-z]+", (title or "").lower()))
    return bool((path & _URL_LEVELS) - have)


def _same_title(want: str, got: str, ratio: float = 0.9) -> bool:
    """Same role: identical seniority tokens and ≥90% similar normalised title."""
    import difflib
    a, b = _norm_title(want), _norm_title(got)
    if not a or not b or set(_LEVEL_TOKENS.findall(a)) != set(_LEVEL_TOKENS.findall(b)):
        return False
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= ratio


def resolve_workday(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Big companies (Accenture, Citi, PayPal …) post LinkedIn roles from Workday: search their Workday site for the title."""
    cands = set(_slug_candidates(company))
    if not cands:
        return None
    conn = get_db()
    try:
        boards = [(r["host"], r["tenant"], r["site"]) for r in conn.execute("SELECT host, tenant, site FROM workday_boards WHERE failures < 4")
                  if r["tenant"].lower() in cands or any(len(c) >= 5 and r["tenant"].lower().startswith(c) for c in cands)]
    finally:
        conn.close()
    for host, tenant, site in boards[:3]:
        d = http_post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                      {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": title[:80]}, timeout=20, extra_headers=_WD_HEADERS)
        hits = [(j.get("title", ""), j.get("externalPath", ""), j.get("locationsText", "")) for j in (d or {}).get("jobPostings") or []] \
            if isinstance(d, dict) else []
        ok = [(t, pth, loc) for t, pth, loc in hits if pth and _same_title(title, t)]
        if ok:
            good = [o for o in ok if not rules or location_ok(o[2], rules)[0]]
            t, pth, loc = (good or ok)[0]
            return f"https://{host}/{site}{pth}", ("" if re.match(r"\d+\s+locations", loc or "", re.I) else loc)
    return None


_BIGCO_CACHE: dict[tuple[str, str], tuple[str, str] | None] = {}


def _india_pick(title: str, rows, rules: dict | None) -> tuple[str, str] | None:
    """rows = [(title, url, location)] → the same role, an India-eligible posting first."""
    hits = [(u, loc) for t, u, loc in rows if u and _same_title(title, t)]
    ok = [h for h in hits if not rules or location_ok(h[1], rules)[0]]
    return (ok or hits or [None])[0]


def resolve_apple(title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """jobs.apple.com India search: the page embeds its results (title, positionId, locations, date)."""
    h = http_get_text("https://jobs.apple.com/en-in/search?" + urllib.parse.urlencode(
        {"location": "india-INDC", "search": title[:100], "sort": "relevance"}), timeout=25, quiet=True)
    m = re.search(r'__staticRouterHydrationData = JSON\.parse\(("(?:[^"\\]|\\.)*")\);', h or "")
    if not m:
        return None
    try:
        data = json.loads(json.loads(m.group(1)))
        res = (((data.get("loaderData") or {}).get("search")) or {}).get("searchResults") or []
    except (ValueError, AttributeError):
        return None
    rows = []
    for j in res:
        url = f"https://jobs.apple.com/en-in/details/{j.get('positionId')}/{j.get('transformedPostingTitle', '')}"
        rows.append((j.get("postingTitle", ""), url, ", ".join(l.get("name", "") for l in j.get("locations") or []) + ", India"))
        if j.get("postDateInGMT"):
            _POSTED_CACHE[url] = str(j["postDateInGMT"])[:10]
    return _india_pick(title, rows, rules)


def resolve_google(title: str, rules: dict | None = None) -> tuple[str, str] | None:
    if not xs:
        return None
    recs = xs.fetch_google(title[:100], levels=("EARLY", "MID", "ADVANCED"), pages=1)
    for r in recs:
        if r.get("posted_date"):
            _POSTED_CACHE[r["url"]] = r["posted_date"]
    return _india_pick(title, [(r.get("title", ""), r.get("url", ""), r.get("location", "")) for r in recs], rules)


def resolve_enterprise(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Companies on Eightfold / Phenom / SuccessFactors / Oracle HCM (Microsoft, Qualcomm, PayPal, Deloitte, HCLTech,
    JPMorgan …) whose career site is already in ats_boards: search that site for the exact title."""
    if not xs:
        return None
    key = _company_key(company)
    if len(key) < 3:
        return None
    conn = get_db()
    try:
        boards = [(r["kind"], r["token"]) for r in conn.execute(
            "SELECT kind, token FROM ats_boards WHERE kind IN ('eightfold','phenom','successfactors','oracle') "
            "ORDER BY (source = 'seed') DESC, failures ASC")]                 # a busy site (429) still answers one search
    finally:
        conn.close()
    names = {k: v for k, v in getattr(xs, "ORACLE_NAMES", {}).items()}

    def owner(kind: str, tok: str) -> str:
        if kind == "oracle":
            label = tok.split(".")[0]
            return _company_key(names.get(label, ""))
        host = urllib.parse.urlparse(tok.split("|")[0] if "://" in tok else "https://" + tok.split("|")[0]).netloc.lower()
        dom = tok.split("|")[1] if kind == "eightfold" and "|" in tok else host
        parts = [p for p in re.split(r"[.\-]", dom) if p not in ("www", "jobs", "careers", "apply", "com", "in", "co", "eightfold",
                                                                    "ai", "southasiacareers", "ta", "net", "org")]
        return parts[0] if parts else ""
    mine = [(k, t) for k, t in boards if owner(k, t) and (owner(k, t) == key or (len(owner(k, t)) >= 4 and key.startswith(owner(k, t))))]
    for kind, tok in mine[:3]:
        try:
            if kind == "eightfold":                       # one search, backing off on 429 (Microsoft rate-limits bursts)
                base, dom = tok.split("|")
                recs, pos = [], None
                for wait in (0, 4, 10):
                    time.sleep(wait)
                    code, txt = xs._req(f"{base}/api/pcsx/search?domain={dom}&query={urllib.parse.quote(title[:100])}"
                                        f"&location=India&start=0", headers={"Accept": "application/json"})
                    if code == 200:
                        try:
                            pos = ((json.loads(txt).get("data")) or {}).get("positions") or []
                        except ValueError:
                            pos = []
                        break
                for q in pos or []:
                    recs.append({"title": q.get("name", ""), "url": f"{base}{q.get('positionUrl', '')}" if q.get("positionUrl") else "",
                                 "location": " / ".join(q.get("locations") or []),
                                 "posted_date": xs._d(q.get("postedTs") or q.get("creationTs"))})
            elif kind == "oracle":
                recs = xs.fetch_oracle(tok, queries=[title[:100]])
            elif kind == "phenom":
                recs = xs.fetch_phenom(tok, queries=(title[:100],))
            else:
                recs = xs.fetch_successfactors(tok, title_ok=lambda t, _w=title: _same_title(_w, t or ""))
        except Exception:
            continue
        for r in recs:
            if r.get("posted_date"):
                _POSTED_CACHE[r["url"]] = r["posted_date"]
        hit = _india_pick(title, [(r.get("title", ""), r.get("url", ""), r.get("location", "")) for r in recs], rules)
        if hit:
            return hit
    return None


def resolve_bigco(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Big companies with their own career sites instead of an ATS board: Apple, Google, Amazon, and the
    Eightfold / Phenom / SuccessFactors / Oracle sites we know (LinkedIn's company-site link is hidden when logged out)."""
    key = _company_key(company)
    ck = (key, _norm_title(title))
    if ck in _BIGCO_CACHE:
        return _BIGCO_CACHE[ck]
    try:
        if key == "apple":
            r = resolve_apple(title, rules)
        elif key in ("google", "googlecloud", "youtube", "deepmind", "googledeepmind"):
            r = resolve_google(title, rules)
        elif key.startswith("amazon") or key in ("aws", "amazonwebservices", "amazondevelopmentcentre"):
            r = _resolve_amazon(title)
        else:
            r = resolve_enterprise(company, title, rules)
    except Exception:
        r = None
    _BIGCO_CACHE[ck] = r
    return r


def _resolve_amazon(title: str) -> tuple[str, str] | None:
    d = http_get("https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
        {"base_query": title[:100], "loc_query": "India", "result_limit": 20}), timeout=20, quiet=True)
    for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
        if j.get("job_path") and _same_title(title, j.get("title", "")):
            url = "https://www.amazon.jobs" + j["job_path"]
            try:
                _POSTED_CACHE[url] = datetime.strptime(re.sub(r"\s+", " ", j.get("posted_date", "")).strip(), "%B %d, %Y").strftime("%Y-%m-%d")
            except ValueError:
                pass
            return url, j.get("location", "")
    return None


SERPER_RESOLVE_PER_DAY = int(os.environ.get("SERPER_RESOLVE_PER_DAY", "40"))
# Serper's free searches are a one-time grant. Scheduled scans stop using them below this many, so the dashboard's
# on-demand "Find recruiters" (find_recruiters, never gated) keeps working.
SERPER_SCAN_FLOOR = int(os.environ.get("SERPER_SCAN_FLOOR", "100"))
_SERPER_BALANCE: list = []          # [balance or None], read once per process (= once per scan)
_SERPER_GATE_NOTED: set = set()


def serper_balance() -> int | None:
    """Serper credits left on the key this run uses (free /account calls, cached for the rest of this run). None = unknown.
    With several keys, the first that still has SERPER_SCAN_FLOOR searches becomes SERPER_API_KEY for the whole run;
    when every key is under the floor, the one with the most searches left is used."""
    global SERPER_API_KEY
    if not SERPER_API_KEY:
        return None
    if not _SERPER_BALANCE:
        best = None                                     # (index, key, balance)
        for i, key in enumerate(_SERPER_KEYS):
            try:
                req = urllib.request.Request("https://google.serper.dev/account", headers={"X-API-KEY": key})
                with urllib.request.urlopen(req, timeout=15) as r:
                    bal = int(json.loads(r.read().decode()).get("balance"))
            except Exception:
                continue                                # unreadable / revoked key: try the next one
            if best is None or bal > best[2]:
                best = (i, key, bal)
            if bal >= SERPER_SCAN_FLOOR:
                best = (i, key, bal)
                break
        if best:
            SERPER_API_KEY = best[1]
            if len(_SERPER_KEYS) > 1:                   # index and count only: the logs of this public repo are public
                print(f"[serper] using key {best[0] + 1} of {len(_SERPER_KEYS)} ({best[2]} searches left)")
        _SERPER_BALANCE.append(best[2] if best else None)
    return _SERPER_BALANCE[0]


def serper_scan_ok(what: str = "") -> bool:
    """May a SCAN spend a Serper search now? No when the balance is under SERPER_SCAN_FLOOR, or when this is a full
    scan started less than 2 h after the previous full scan ended (GitHub's backup timer firing late)."""
    if not SERPER_API_KEY:
        return True                                      # Tavily / keyless paths are not metered here
    why = ""
    if SCAN_MODE == "full" and not _due("last_full_scan", 2):
        why = "a full scan already ran less than 2 h ago"
    else:
        bal = serper_balance()
        if bal is not None and bal < SERPER_SCAN_FLOOR:
            why = f"only {bal} Serper searches left (floor {SERPER_SCAN_FLOOR}, kept for Find recruiters)"
    if why:
        if why not in _SERPER_GATE_NOTED:
            _SERPER_GATE_NOTED.add(why)
            print(f"[serper] scan searches skipped: {why}")
        return False
    return True
_JOB_SITE_NOISE = ("linkedin.", "indeed.", "glassdoor.", "naukri.", "foundit.", "monster", "shine.com", "timesjobs.", "iimjobs.",
                   "hirist.", "instahyre.", "cutshort.", "wellfound.", "angel.co", "ziprecruiter.", "simplyhired.", "jooble.",
                   "talent.com", "startup.jobs", "sorce.jobs", "jobspri.", "huntyourtribe.", "builtin.", "ambitionbox.", "apna.co",
                   "workindia.", "freshersworld.", "jobsora.", "careerjet.", "adzuna.", "jobrapido.", "whatjobs.", "jobleads.",
                   "trabajo.", "learn4good.", "teal", "remoterocketship.", "himalayas.", "remoteok.", "weworkremotely.",
                   "dice.com", "levels.fyi", "6figr.", "facebook.com", "x.com", "twitter.com", "youtube.", "medium.com",
                   "saarthilms.", "jobaaj.", "jobsearch", "jobkart", "jobstreet", "jobs.ac", "jobicy.", "wayup.", "otta.", "welcometothejungle.", "jobgether.", "remotive.")
_CAREER_HOST = re.compile(r"myworkdayjobs\.com|myworkdaysite\.com|greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|workable\.com|"
                          r"icims\.com|successfactors\.|jobs\.sap\.com|oraclecloud\.com|taleo\.net|jobvite\.com|darwinbox\.|keka\.com|"
                          r"zohorecruit\.|freshteam\.com|recruitee\.com|bamboohr\.com|teamtailor\.com|breezy\.hr|rippling\.com|"
                          r"eightfold\.ai|phenompeople\.com|avature\.net|amazon\.jobs", re.I)


def resolve_by_search(company: str, title: str, rules: dict | None = None) -> tuple[str, str] | None:
    """Last resort for a LinkedIn role: one Google search (Serper) for the exact title + company, keep only the
    company's own careers / ATS page whose text really shows this role. Capped per day; cached for 30 days."""
    if not SERPER_API_KEY:
        return None
    ck = f"res:{_company_key(company)}:{_norm_title(title)}"[:200]
    try:
        cached = _kv_get(ck)
    except Exception:
        cached = ""
    if cached:
        try:
            c = json.loads(cached)
            if (days_ago(c.get("at", "")) or 0) < 30:
                return (c["url"], c.get("loc", "")) if c.get("url") else None
        except ValueError:
            pass
    if not serper_scan_ok("resolve"):
        return None
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _RESOLVE_LOCK:
        used = int(_kv_get(f"serper_resolve:{day}") or 0)
        if used >= SERPER_RESOLVE_PER_DAY:
            return None
        _kv_set(f"serper_resolve:{day}", str(used + 1))
    links: list[str] = []
    try:
        req = urllib.request.Request("https://google.serper.dev/search", method="POST",
                                     data=json.dumps({"q": f'"{title}" "{company}" careers apply'}).encode(),
                                     headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            links = [x.get("link", "") for x in json.loads(r.read().decode()).get("organic", [])]
    except Exception as exc:
        print(f"  [resolve-search ✗] {str(exc)[:80]}")
    keys = [k for k in _slug_candidates(company) if len(k) >= 3]
    found = None
    for u in links[:10]:
        h = _netloc(u)
        if not u.startswith("http") or is_aggregator(u) or any(n in h for n in _JOB_SITE_NOISE) or bad_apply_target(u):
            continue
        flat = re.sub(r"[^a-z0-9]+", "", u.lower())
        own = any(k.replace("-", "") in re.sub(r"[^a-z0-9]+", "", h) for k in keys)
        if not _CAREER_HOST.search(u) and not (own and re.search(r"career|jobs?\b|join|hiring|opening|position|vacanc", u, re.I)):
            continue                                              # a known ATS, or the company's OWN site's careers page
        txt = _posting_text(u)
        if not txt or len(txt) < 300:
            continue
        low = re.sub(r"[^a-z0-9]+", "", txt.lower())
        if not any(k.replace("-", "") in flat or k.replace("-", "") in low for k in keys):
            continue                                              # page must belong to this company
        if _norm_title(title).replace(" ", "") not in re.sub(r"[^a-z0-9]+", "", _norm_title(txt[:4000])) and \
                not _same_title(title, txt.split("\n", 1)[0][:120]):
            continue                                              # and show this exact role
        found = (u, "")
        break
    try:
        _kv_set(ck, json.dumps({"url": found[0] if found else "", "at": now_utc()}))
    except Exception:
        pass
    return found


_RESOLVE_LOCK = threading.Lock()


# ═══════════════════════════════════════════════════════════════════════════
#  FULL-JD VERIFICATION
# ═══════════════════════════════════════════════════════════════════════════

def _html_to_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", h or "")
    h = re.sub(r"(?i)</(p|li|div|h[1-6]|tr|ul|ol)>|<br\s*/?>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = htmllib.unescape(h)
    h = re.sub(r"[ \t\r\f\v]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n", h).strip()


_POSTED_CACHE: dict = {}
_ZOHO_DATES: dict = {}


def posting_date(url: str, hint: str = "", source: str = "") -> str:
    """When the job was FIRST published (YYYY-MM-DD), from the job system itself — never 'last updated' (Greenhouse /
    Lever refresh that and make old roles look new). '' when it can't be verified."""
    if _ZOHO_PAGE.search(url or ""):
        # Zoho Recruit pages carry the real Date_Opened. It wins over a board's crawl date or a date stored earlier
        # (user, 2026-12-10: a Fireblaze role opened 2025-01-28 was shown as 2026-12-03, the job site's date).
        if url not in _ZOHO_DATES:
            try:
                zj = _zoho_page_job(url)
            except Exception:
                zj = None
            _ZOHO_DATES[url] = (zj or {}).get("date", "")
        if _ZOHO_DATES[url]:
            _POSTED_CACHE[url] = _ZOHO_DATES[url]
            return _ZOHO_DATES[url]
    if url in _POSTED_CACHE:
        return _POSTED_CACHE[url]
    d = ""
    try:
        m = re.search(r"https?://(?:job-boards|boards)(\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)", url)
        gj = re.search(r"[?&]gh_jid=(\d+)", url)
        if m or (gj and source.startswith("ats:greenhouse:")):
            eu, tok, jid = (m.group(1) or "", m.group(2), m.group(3)) if m else ("", source.split(":")[2], gj.group(1))
            j = http_get(f"https://boards-api{eu}.greenhouse.io/v1/boards/{tok}/jobs/{jid}", timeout=15, quiet=True)
            if isinstance(j, dict):
                d = (j.get("first_published") or "")[:10]
        elif (m := re.search(r"https?://jobs(\.eu)?\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)):
            j = http_get(f"https://api{m.group(1) or ''}.lever.co/v0/postings/{m.group(2)}/{m.group(3)}", timeout=15, quiet=True)
            if isinstance(j, dict) and j.get("createdAt"):
                d = datetime.fromtimestamp(j["createdAt"] / 1000, timezone.utc).strftime("%Y-%m-%d")
        elif (m := re.search(r"https?://jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", url)):
            _ats_postings("ashby", m.group(1))
            d = next((v for k, v in _ATS_DATES.items() if m.group(2) in k), "")
        elif (m := re.search(r"https?://jobs\.smartrecruiters\.com/([^/]+)/(\d+)", url)):
            j = http_get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}", timeout=15, quiet=True)
            if isinstance(j, dict):
                d = (j.get("releasedDate") or "")[:10]
        elif (m := re.search(r"https?://apply\.workable\.com/([^/]+)/j/([A-Z0-9]+)", url)):
            req = urllib.request.Request(f"https://apply.workable.com/api/v2/accounts/{m.group(1)}/jobs/{m.group(2)}",
                                         headers={"User-Agent": BROWSER_UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                d = (json.loads(r.read()).get("published") or "")[:10]
        elif (m := re.search(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+?)(?:[?#]|$)", url, re.I)) or \
                (m2 := re.search(r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([^/]+)/([^/]+)(/job/.+?)(?:[?#]|$)", url, re.I)):
            if m:
                api = f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/wday/cxs/{m.group(1)}/{m.group(3)}{m.group(4)}"
            else:
                api = f"https://{m2.group(1)}.myworkdaysite.com/wday/cxs/{m2.group(2)}/{m2.group(3)}{m2.group(4)}"
            j = None
            for attempt in range(3):
                j = http_get(api, timeout=20, quiet=True)
                if isinstance(j, dict):
                    break
                time.sleep(3 + attempt * 4)
            if isinstance(j, dict):
                d = ((j.get("jobPostingInfo") or {}).get("startDate") or "")[:10]
        elif "linkedin.com/jobs/view" in url:
            d = (hint or "")[:10]
        else:                                                    # company careers page / other ATS: JSON-LD datePosted
            h = http_get_text(url, 20, quiet=True) or ""
            mm = re.search(r'"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2})', h)
            if mm:
                d = mm.group(1)
            else:
                hx = re.sub(r"<!--.*?-->", "", h)
                ago = re.search(r"posted\s*:?\s*(\d+)\s*(minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w|months?|mo)\s+ago", hx, re.I)
                if ago:
                    n, u = int(ago.group(1)), ago.group(2).lower()
                    days = 0 if u[0] in "mh" and not u.startswith("mo") else 7 * n if u[0] == "w" else 30 * n if u.startswith("mo") else n
                    d = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
                elif re.search(r"posted\s+(?:today|yesterday|just now|\d+\s+hours?\s+ago)", hx, re.I):
                    d = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        d = ""
    _POSTED_CACHE[url] = d
    return d


_OTHER_JOBS = re.compile(r"^\s*(?:similar jobs|people also viewed|show more jobs like this|similar searches|more jobs like this|"
                         r"jobs you may be interested in|other (?:open )?(?:jobs|positions|openings)|related jobs|recommended jobs)\s*$|"
                         r"^\s*referrals increase your chances",
                         re.I | re.M)


_LOGIN_WALL = re.compile(r"welcome to your professional community|log in or sign up \| linkedin|sign in to view|join now to see|"
                         r"authwall|please (?:log|sign) in to (?:continue|view)", re.I)


def _strip_other_jobs(text: str) -> str:
    """Career / LinkedIn pages list OTHER openings under the JD ("Similar jobs", "People also viewed"); their titles,
    stacks and year ranges must not count as this role's requirements."""
    m = _OTHER_JOBS.search(text or "")
    return text[:m.start()] if m and m.start() > 400 else (text or "")


def structured_jd(url: str) -> str:
    """Full JD text from the job system's own data feed (user, 2026-12-11: 'read the complete JD'). Recruitee and
    Workable pages are script code with the JD buried 30 000+ characters in, past where a page read stops."""
    u = url or ""
    try:
        m = re.match(r"https?://([a-z0-9-]+)\.recruitee\.com/o/([^/?#]+)", u)
        if m:
            st, d = _api_get(f"https://{m.group(1)}.recruitee.com/api/offers/{m.group(2)}", 20)
            o = (d or {}).get("offer") if isinstance(d, dict) else None
            if o:
                return _html_to_text(htmllib.unescape((o.get("description") or "") + "\n" + (o.get("requirements") or "")))
        m = re.match(r"https?://apply\.workable\.com/([^/]+)/j/([A-Za-z0-9]+)", u)
        if m:
            t = http_get_text(f"https://apply.workable.com/{m.group(1)}/jobs/view/{m.group(2)}.md", timeout=20, quiet=True)
            return t or ""
        m = re.match(r"https?://(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)", u)
        if m:
            st, d = _api_get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}", 20)
            if isinstance(d, dict) and d.get("content"):
                return _html_to_text(htmllib.unescape(d["content"]))
        m = re.match(r"https?://(([a-z0-9-]+)\.eightfold\.ai|[a-z0-9.-]+\.[a-z]{2,})/careers/job/(\d{9,})", u)
        if m:                                # Eightfold (Microsoft, HSBC, Ericsson …): the page is theme JSON, the JD is in its API
            dom = f"{m.group(2)}.com" if m.group(2) else ".".join(m.group(1).split(".")[-2:])
            st, d = _api_get(f"https://{m.group(1)}/api/apply/v2/jobs/{m.group(3)}?domain={dom}", 20)
            if isinstance(d, dict) and d.get("job_description"):
                return _html_to_text(htmllib.unescape(d["job_description"]))
        m = re.match(r"https?://jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", u)
        if m:
            st, d = _api_get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}", 20)
            if isinstance(d, dict):
                parts = [d.get("descriptionPlain") or ""] + [l.get("text", "") + "\n" + _html_to_text(l.get("content", ""))
                                                             for l in d.get("lists") or []] + [d.get("additionalPlain") or ""]
                return "\n".join(parts)
        if re.search(r"/(?:[a-z]{2}/[a-z]{2}|global/[a-z]{2})/job/[^/?#]+", u):
            # Phenom career sites (Cisco, Zimmer Biomet, Blue Yonder, Danaher …): the page is script; the job sits in phApp.ddo
            h = http_get_text(u, timeout=25, quiet=True) or ""
            m = re.search(r"phApp\.ddo\s*=\s*(\{.*?\});\s*phApp", h, re.S)
            if m:
                job = ((json.loads(m.group(1)).get("jobDetail") or {}).get("data") or {}).get("job") or {}
                if job.get("description"):
                    return _html_to_text(htmllib.unescape(job["description"]))
    except Exception:
        return ""
    return ""


def ats_locations(url: str) -> str:
    """Countries the job system itself lists for a posting (user, 2026-12-11: Kodland's 'Remote job' only accepts the
    Philippines or Malaysia in its application form). Recruitee for now; '' when unknown."""
    m = re.match(r"https?://([a-z0-9-]+)\.recruitee\.com/o/([^/?#]+)", url or "")
    if not m:
        return ""
    st, d = _api_get(f"https://{m.group(1)}.recruitee.com/api/offers/{m.group(2)}", 20)
    o = (d or {}).get("offer") if isinstance(d, dict) else None
    if not o:
        return ""
    places = []
    for l in o.get("locations") or []:
        p = ", ".join(x for x in [l.get("city") if l.get("city") not in (None, "-", "") else "", l.get("country") or ""] if x)
        if p and p not in places:
            places.append(p)
    if not places:
        return ""
    return ("Remote — " if o.get("remote") else "") + " / ".join(places)


# A posting's OWN statement that anyone may apply from anywhere. Company boilerplate does not count (user, 2026-12-15, Tether:
# "relied upon by hundreds of millions worldwide" and "a remote, globally distributed team" describe the company, not the
# job — the job system's country pin was lifted by them, so a role pinned to Portugal / Netherlands showed as worldwide).
_PIN_LIFT = re.compile(
    r"anywhere in the world|work(?:ing)? from anywhere|remote\s*[-–—:(]\s*(?:world[- ]?wide|global(?:ly)?|anywhere)|"
    r"(?:world[- ]?wide|global(?:ly)?)\s+remote|regardless of (?:your )?location|location[- ]independent|wherever you (?:are|live)|"
    r"(?:hire|hiring|open to|candidates?|applicants?)[^.\n]{0,30}(?:from )?(?:anywhere|any country|all countries|worldwide|globally)|"
    r"(?:from|in) any (?:country|time ?zone|timezone)|all time ?zones|\bindia\b", re.I)
_TITLE_WORLD = re.compile(r"world[- ]?wide|anywhere|\bglobal(?:ly)?\b|\bindia\b", re.I)


def pin_lifted(title: str, location: str, jd: str) -> bool:
    """True when the posting itself (title, location field, or a hiring statement in the JD) says candidates from anywhere
    / India may apply, so a hub city or country the job system lists is only where the team sits."""
    return bool(_TITLE_WORLD.search(f"{title or ''} {location or ''}") or _PIN_LIFT.search((jd or "")[:15000]))


_LDJSON = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S)


def page_place(html: str) -> dict:
    """Where the posting page itself says the job is (schema.org JobPosting): {'places': ['City, Region, Country'], 'remote':
    bool, 'only': ['Country', …]}. Empty when the page has no structured location."""
    out = {"places": [], "remote": False, "only": []}
    for blk in _LDJSON.findall(html or ""):
        try:
            data = json.loads(blk.strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            n = stack.pop()
            if isinstance(n, list):
                stack.extend(n)
                continue
            if not isinstance(n, dict):
                continue
            if "@graph" in n:
                stack.extend(n["@graph"] if isinstance(n["@graph"], list) else [n["@graph"]])
            t = n.get("@type")
            if not (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)):
                continue
            if str(n.get("jobLocationType", "")).upper() == "TELECOMMUTE":
                out["remote"] = True
            locs = n.get("jobLocation")
            for l in locs if isinstance(locs, list) else [locs]:
                a = (l or {}).get("address") if isinstance(l, dict) else None
                if isinstance(a, dict):
                    c = a.get("addressCountry")
                    c = c.get("name") if isinstance(c, dict) else c
                    pl = ", ".join(str(x) for x in (a.get("addressLocality"), a.get("addressRegion"), c) if x)
                    if pl and pl not in out["places"]:
                        out["places"].append(pl)
            req = n.get("applicantLocationRequirements")
            for r_ in req if isinstance(req, list) else [req]:
                nm = r_.get("name") if isinstance(r_, dict) else None
                if nm and nm not in out["only"]:
                    out["only"].append(str(nm))
    return out


def verify_candidate(job: dict, rules: dict, *, require_source_date: bool = False) -> tuple[dict | None, str]:
    """Open the job, make sure it is still active, read the FULL JD, find the best apply link,
    then apply every rule. Returns (job, 'ok') or (None, reason)."""
    url = job["direct_apply_url"]
    if not url or looks_like_listing(url):
        return None, "listing page, not a single job"
    src = job.get("discovery_source", "")
    slug = urllib.parse.urlparse(url).path.lower()
    m = re.search(r"(?<![a-z0-9])(staff|principal|lead|architect|head-of|director|intern|internship|trainee)(?![a-z0-9])", slug)
    if m:
        return None, f"Seniority in URL ('{m.group(1)}')"

    # ── 1. full JD ─────────────────────────────────────────────────────────
    jd = job.get("jd_text") or ""
    md, links = "", []
    for k, v in _jd_hints(url).items():                     # any Workday / Greenhouse link: read the job system's JD feed
        job.setdefault(k, v) if job.get(k) else job.__setitem__(k, v)
    if len(jd) < 300 and job.get("jd_wd"):
        d = {}
        for attempt in range(4):                                   # polite: one request per second per tenant, back off on 429
            _host_gap(_netloc(job["jd_wd"]), 1.1)
            d = http_get(job["jd_wd"], timeout=25, quiet=True)
            if isinstance(d, dict) and d.get("jobPostingInfo"):
                break
            time.sleep(3 + attempt * 4)
        info_wd = d.get("jobPostingInfo", {}) if isinstance(d, dict) else {}
        if not info_wd:
            return None, "full JD unreadable (Workday rate limit — retried next scan)"
        if info_wd.get("jobDescription"):
            jd = _html_to_text(htmllib.unescape(info_wd["jobDescription"]))
            extra_loc = " ; ".join(x for x in [info_wd.get("location", "")] + list(info_wd.get("additionalLocations") or []) if x)
            if extra_loc and not job.get("location"):
                job["location"] = extra_loc[:140]
            if info_wd.get("jobReqId"):
                jd += f"\nJob ID: {info_wd['jobReqId']}"
            if info_wd.get("externalUrl"):
                job["direct_apply_url"] = info_wd["externalUrl"]
                url = job["direct_apply_url"]
    if len(jd) < 300 and job.get("jd_api"):
        d = http_get(job["jd_api"], timeout=25)
        txt = d.get("content", "") if isinstance(d, dict) else ""
        if isinstance(d, dict) and d.get("first_published"):
            _POSTED_CACHE.setdefault(url, d["first_published"][:10])
        if txt:
            jd = _html_to_text(htmllib.unescape(txt))
    if len(jd) < 300 and _ZOHO_PAGE.search(url):
        zj = _zoho_page_job(url)                             # page text is only script code; the job sits in embedded JSON
        if zj:
            jd = zj["jd"]
            if zj["date"]:
                _POSTED_CACHE[url] = zj["date"]              # the job system's own "date opened" beats any board's crawl date
            if zj["location"]:
                job["location"] = zj["location"]
    if len(jd) < 300:
        sj = structured_jd(url)                              # the job system's own JD text, not the page's script code
        if len(sj) >= 300:
            jd = sj
    if len(jd) < 300 or job.get("need_fetch"):
        md, links = _fetch_page(url)
        if len(jd) < 300:
            jd = md
    jd = _strip_other_jobs(jd)
    if _LOGIN_WALL.search(jd[:1500]) and not re.search(r"responsibilit|requirements?\b|qualifications?|about the role|job description|"
                                                        r"what you.ll do|must have", jd, re.I):
        return None, "full JD unreadable (login wall — retried next scan)"

    # ── 2. still active? + best apply link ─────────────────────────────────
    link_type, status, locked, board_url = "direct", "active", False, ""
    if is_aggregator(url):                                   # a job-board page
        st, locked, text, final, html_apply = check_page(url)
        if st == "dead":
            return None, "posting closed / not found (board page)"
        status = st
        if len(jd) < 300 and text:
            jd = text
        direct = job.get("apply_hint") if job.get("apply_hint") and not is_aggregator(job["apply_hint"]) else None
        direct = direct or md_apply_link(md, url) or html_apply
        if not direct and final and not is_aggregator(final) and _netloc(final) != _netloc(url):
            direct = final                                    # e.g. Working Nomads /job/go/<id> redirect
        if not direct and links:
            direct = pick_apply_from_links(links, url)
        if direct and _url_level_conflict(job.get("title", ""), direct):
            direct = None                                     # link points at a different (senior / intern) role
        if direct and not bad_apply_target(direct):
            st2, _l2, text2, _f2, _a2 = check_page(direct)
            if st2 == "dead":
                return None, "posting closed (company page)"
            if st2 == "active":                      # an unreachable / unverifiable hint is NOT trusted
                board_url, url, link_type, locked, status = job["direct_apply_url"], direct, "direct", False, "active"
                # judge the COMPANY's own posting, not the board's copy (user, 2026-12-11: "read the complete JD from
                # the lowest level"): the structured job text when its job system offers one, else the rendered page
                own = _posting_text(direct) or ""
                if len(own) < 300:
                    own = (_fetch_page(direct)[0] or "") if len(text2 or "") < 600 else text2
                own = _strip_other_jobs(own)
                if len(own) >= 300:
                    jd = own + "\n\n" + jd if len(jd) > len(own) * 3 else own
            else:
                link_type = "board"
        else:
            link_type = "board"          # resolved (ATS lookup / apply e-mail) after the JD passes the filters
    elif not src.startswith("ats:"):                         # ATS API lists only open jobs
        st, _l, text, _f, _a = check_page(url)
        if st == "dead":
            return None, "posting closed / not found"
        status = st
        if len(jd) < 300 and text:
            jd = text
    if len(jd) < 300:
        return None, "full JD unreadable"

    # ── 3. details the listing didn't give us ──────────────────────────────
    if job.get("title_from_page") and md:
        m = re.search(r"^#\s+(.+)$", md, re.M)
        if m:
            job["title"] = re.sub(r"\s+", " ", m.group(1)).strip()[:140]
        if not job.get("company") or job["company"] == "Unknown":
            c = re.search(r"^#\s+.+\n\s*\n?\[?([^\]\n(]{2,60})\]?", md, re.M)
            if c:
                job["company"] = c.group(1).strip()
    if not job.get("company"):
        job["company"] = company_from_url(url)
    if not job.get("location"):
        job["location"] = extract_location(jd)
    if not job.get("location") and not src.startswith("ats:") and \
            not re.search(r"\bindia\b|\bworldwide\b|anywhere in the world|work from anywhere|global(?:ly)? remote|\bapac\b|\basia\b", jd[:8000].lower()):
        return None, "no location stated and JD never mentions India / worldwide"

    ats_where = ats_locations(url)                           # the job system's own location list beats "Remote job"
    # …unless the posting itself says worldwide / anywhere / India (Tether lists an office city on "100% Remote,
    # Worldwide" roles): then the job system's city is where the team sits, not where you must live
    if ats_where and not pin_lifted(job.get("title") or "", job.get("location") or "", jd):
        job["location"] = ats_where
    elif not ats_where and not src.startswith("ats:") and not is_ats(url) and not _netloc(url).endswith("himalayas.app"):
        # the page's own structured location beats the board / feed label (user, 2026-12-15: City of Gold Coast,
        # "Remote · Worldwide" on the feed, "Gold Coast, Queensland, Australia" on the page)
        try:
            pp = page_place(http_get_text(url, timeout=20) or "")
        except Exception:
            pp = {"places": [], "remote": False, "only": []}
        where = ""
        if pp["places"] and not pp["remote"]:
            where = " / ".join(pp["places"])
        elif pp["remote"] and pp["only"] and not any(re.search(r"india|world|anywhere|global", x, re.I) for x in pp["only"]):
            where = "Remote — only " + ", ".join(pp["only"])
        if where and not pin_lifted(job.get("title") or "", "", jd):
            job["location"] = where

    # ── 4. every rule, on the full JD ──────────────────────────────────────
    ok, reason, info = analyze_jd(job["title"], job["company"], jd, rules,
                                  job.get("location", ""), job.get("salary", ""), job["direct_apply_url"])
    if not ok:
        return None, reason
    apply_email = ""
    if link_type == "board":
        # third-party board page: only keep the role if we can reach the company's own posting, or the JD says "email us"
        res = resolve_direct(job["company"], job["title"], rules) or resolve_workday(job["company"], job["title"], rules) or \
            resolve_bigco(job["company"], job["title"], rules) or resolve_via_site(job["company"], job["title"], rules)
        if not res and "linkedin.com/jobs" in job["direct_apply_url"] and job.get("li_offsite", True):
            res = resolve_by_search(job["company"], job["title"], rules)    # paid search only for "apply on company site" roles
        if res and _url_level_conflict(job["title"], res[0]):
            res = None
        if res:
            direct2, ats_loc = res
            ptxt = _posting_text(direct2)
            key = (_slug_candidates(job["company"]) or [""])[-1]
            if ptxt and key and key not in re.sub(r"[^a-z0-9]+", "", (ptxt + direct2).lower()):
                res = None                                   # ATS board belongs to a different company
            elif ptxt and len(ptxt) >= 300:                  # re-run every rule on the COMPANY's posting (its real location/JD)
                ok2, why2, info2 = analyze_jd(job["title"], job["company"], ptxt, rules, ats_loc, job.get("salary", ""), direct2)
                if not ok2:
                    return None, f"company posting: {why2}"
                info, jd = info2, ptxt
            elif not location_ok(ats_loc, rules)[0]:
                return None, f"company posting location not India-eligible ({ats_loc})"
        if res:
            board_url, url, link_type, locked, status = job["direct_apply_url"], res[0], "direct", False, "active"
            job["location"] = res[1] or job.get("location", "")
        else:
            em = find_apply_email(jd, own_host=_netloc(job["direct_apply_url"]))
            if em and rules.get("links", {}).get("allow_email_apply", True):
                board_url, link_type, locked, apply_email = job["direct_apply_url"], "email", False, em
            elif _netloc(job["direct_apply_url"]) == "jobs.workable.com" and "/view/" in job["direct_apply_url"]:
                link_type, status = "direct", "active"       # Workable-hosted page of the company's own Workable posting
            elif _netloc(job["direct_apply_url"]).endswith("wellfound.com") and re.search(r"/jobs/\d+", job["direct_apply_url"]):
                link_type, status = "direct", "active"       # startups post on Wellfound as their own hiring page
                job["match_reason_extra"] = " · apply on Wellfound (the company posted it there directly; no careers page found)"
            elif _netloc(job["direct_apply_url"]).endswith("himalayas.app") and remote_scope(job.get("location", ""), jd, rules):
                link_type, status = "direct", "active"       # posted by the company on Himalayas: apply there
                job["match_reason_extra"] = " · apply on Himalayas (the company posted it there directly)"
                why_h, pg = himalayas_page_problem(job["direct_apply_url"], job["title"], job["company"], job.get("location", ""), rules)
                if why_h:
                    return None, why_h
                _POSTED_CACHE[job["direct_apply_url"]] = pg["date"]   # the page's own datePosted, read in a real browser
                if pg.get("loc"):
                    job["location"] = pg["loc"]
            else:
                return None, "board-only: no company link and no apply e-mail"
    job.update(direct_apply_url=url, link_type=link_type, board_url=board_url, apply_email=apply_email,
               link_status=status, locked=1 if locked else 0, experience_req=info["exp"])
    if not job.get("salary") and info["salary"]:
        job["salary"] = info["salary"]
    job["match_score"] = _score(job["title"], jd, rules, info)
    job["jd_sig"] = jd_signature(jd)
    stack = ("JS stack: " + ", ".join(info["core"][:4])) if info["tier"] != "other" else \
            ("other stack: " + (", ".join(info["wrong"][:3]) or "not JS"))
    job["match_reason"] = (f"JD read ({len(jd):,} chars) · {stack} · exp: {info['exp']}"
                           + (f" · via {job['board']}" if job.get("board") else "") + job.pop("match_reason_extra", "")
                           + (" · ⚠ Senior title, no years stated — worldwide role, check the fit" if info.get("senior_flag") else ""))
    opened = posting_date(url, job.get("posted_date", "") or job.get("date", ""), src)
    if not opened and job.get("jd_api") and "greenhouse.io" in job["jd_api"]:   # company-domain Greenhouse page (?gh_jid=)
        gj = http_get(job["jd_api"], timeout=15, quiet=True)
        opened = ((gj.get("first_published") or "") if isinstance(gj, dict) else "")[:10]
    if not opened and board_url:                                 # company page has no date → the board's own listing date
        opened = (job.get("posted_date", "") or job.get("date", ""))[:10] if src == "linkedin_jobs" else \
            posting_date(board_url, job.get("posted_date", ""), src)
    if not opened and not require_source_date and _FIRST_SEEN.get(job.get("_nu") or norm_url(url)):
        opened = _FIRST_SEEN[job.get("_nu") or norm_url(url)]
    max_days = _max_age(rules, job.get("location", ""))
    if not opened:
        return None, "opening date could not be verified"
    age = days_ago(opened)
    if age is not None and age > max_days:
        return None, f"opened {opened} ({age} days ago) — older than {max_days} days"
    listed, how = job_still_listed(url)           # page opens ≠ role open: the company's own listing decides (2026-12-10)
    if listed is False:
        return None, f"closed: {how}"
    job["posted_date"] = opened
    job["_sig"] = hashlib.md5(re.sub(r"\W+", "", jd.lower())[:800].encode()).hexdigest()
    job["remote_scope"] = remote_scope(job.get("location", ""), jd, rules)
    job["pay_usd"] = pay_usd(job, jd) if job["remote_scope"] else ""
    return job, "ok"


def collapse_same_day(jobs: list[dict]) -> list[dict]:
    """Identical company+title+JD posted once per city / cross-posted → one listing, combined locations.
    Direct links win over board links."""
    groups: dict[tuple, dict] = {}
    for j in sorted(jobs, key=lambda x: x.get("link_type") != "direct"):
        key = (re.sub(r"\W+", "", j["company"].lower()), re.sub(r"\W+", "", j["title"].lower()), j.get("_sig", ""))
        if key not in groups:
            groups[key] = j
            j["_alt"] = []
        else:
            g = groups[key]
            loc = j.get("location", "")
            if loc and loc.lower() not in g.get("location", "").lower():
                g["location"] = (g.get("location", "") + "; " + loc).strip("; ")
            g["_alt"].append(j["direct_apply_url"])
    return list(groups.values())


# ═══════════════════════════════════════════════════════════════════════════
#  CONTACTS  (Founder · Co-founder · Recruiter · HR · Referral engineer)
#  Real profile discovery needs Firecrawl SEARCH (cloud-only). Without it we
#  generate one-click LinkedIn people-search links instead — never invented profiles.
# ═══════════════════════════════════════════════════════════════════════════

_CONTACT_ROLES = [
    ("Founder",     'founder OR CEO',
     "Founders reply most to concise, specific notes"),
    ("Co-founder",  'co-founder OR CTO',
     "Technical co-founders often handle engineering hiring directly"),
    ("Recruiter",   'recruiter OR "talent acquisition"',
     "In-house recruiters usually answer within a few days while the role is open (unverified)"),
    ("HR",          '"HR" OR "people operations" OR "human resources"',
     "HR replies are slower and less likely than recruiters (unverified)"),
    ("Referral",    'software engineer OR developer',
     "Pick an active engineer with ~500–2000 connections — check this yourself, not auto-verified"),
]


# ── real LinkedIn profiles scraped from the company's OWN website (about / team / contact pages) ──
_LI_PROFILE = re.compile(r'<a\b[^>]*?href=["\'](https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[^"\'?#\s]+)[^"\']*["\'][^>]*>(.*?)</a>', re.I | re.S)
_LI_COMPANY = re.compile(r'href=["\'](https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/[^"\'?#\s/]+)', re.I)
_SITE_CACHE: dict[str, dict] = {}
_ROLE_PATTERNS = [
    ("Co-founder", re.compile(r"co-?founder|\bcto\b|chief technology", re.I)),
    ("Founder", re.compile(r"\bfounder\b|\bceo\b|chief executive|owner|managing director", re.I)),
    ("Recruiter", re.compile(r"recruit|talent|sourcer", re.I)),
    ("HR", re.compile(r"\bhr\b|human resources|people (?:ops|operations|partner|team)|head of people", re.I)),
    ("Referral", re.compile(r"engineer|developer|\bsde\b|tech lead|architect", re.I)),
]


def _find_company_site(company: str) -> tuple[str, str] | None:
    first = (_slug_candidates(company) or [""])[-1] if _slug_candidates(company) else ""
    words = [w for w in re.sub(r"[^a-z0-9 ]+", " ", company.lower()).split() if w not in _SLUG_STOP]
    key = (words[0] if words else first)
    for slug in _slug_candidates(company)[:2]:
        for tld in (".com", ".io", ".ai", ".co"):
            url = f"https://{slug}{tld}"
            h = http_get_text(url, timeout=5, quiet=True)
            tm = re.search(r"<title[^>]*>(.*?)</title>", h or "", re.I | re.S)
            title = re.sub(r"[^a-z0-9 ]+", " ", (tm.group(1) if tm else "").lower())
            if h and len(h) > 800 and key and key in title.split():
                return url, h
    return None


def site_profiles(company: str) -> dict:
    """{'profiles': [{role, name, url}], 'company_page': url} from the company's own site. Never invented."""
    k = company.strip().lower()
    if k in _SITE_CACHE:
        return _SITE_CACHE[k]
    res = {"profiles": [], "company_page": ""}
    try:
        found = _find_company_site(company)
        if found:
            base, home = found
            pages = [home]
            for path in ("/about", "/team", "/company"):
                h = http_get_text(base.rstrip("/") + path, timeout=5, quiet=True)
                if h:
                    pages.append(h)
            seen: set[str] = set()
            for h in pages:
                m = _LI_COMPANY.search(h)
                if m and not res["company_page"]:
                    res["company_page"] = m.group(1)
                for m in _LI_PROFILE.finditer(h):
                    url = m.group(1).rstrip("/")
                    if url.lower() in seen:
                        continue
                    seen.add(url.lower())
                    ctx = re.sub(r"<[^>]+>", " ", h[max(0, m.start() - 160): m.end() + 160])
                    ctx = re.sub(r"\s+", " ", ctx)
                    name = re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
                    if not re.fullmatch(r"[A-Z][a-zA-Z.'\-]+(?: [A-Z][a-zA-Z.'\-]+){1,3}", name):
                        name = re.sub(r"\s*[0-9a-f]{6,}$", "", url.rsplit("/", 1)[-1].replace("-", " ")).strip().title()
                    role = next((r for r, pat in _ROLE_PATTERNS if pat.search(ctx)), "Team")
                    res["profiles"].append({"role": role, "name": name[:50], "url": url})
    except Exception as exc:
        print(f"  [site-profiles ✗] {company}: {exc}")
    _SITE_CACHE[k] = res
    return res


def build_contacts(conn: sqlite3.Connection, company: str, use_search: bool = True) -> list[dict]:
    key = company.strip().lower()
    row = conn.execute("SELECT data, real, updated_at FROM company_contacts WHERE company=?", (key,)).fetchone()
    if row and (row["real"] or not (use_search and fc_search_available())):
        if row["real"] or (row["updated_at"] and (days_ago(row["updated_at"]) or 0) < 7):
            return json.loads(row["data"])
    contacts: list[dict] = []
    real = False
    searching = use_search and fc_search_available()
    sp = site_profiles(company)
    for role, kw, note in _CONTACT_ROLES:
        found = 0
        for p in [p for p in sp["profiles"] if p["role"] == role][:2]:
            contacts.append({"role": role, "name": p["name"], "url": p["url"], "note": note + " — from the company's own website",
                             "kind": "profile"})
            found += 1
            real = True
        if searching:
            for r in fc_search(f'site:linkedin.com/in "{company}" {kw}', limit=3):
                u = r.get("url", "")
                if "linkedin.com/in/" not in u:
                    continue
                name = (r.get("title") or "").split(" - ")[0].split(" | ")[0].strip()[:60]
                contacts.append({"role": role, "name": name, "url": u.split("?")[0],
                                 "note": note, "kind": "profile"})
                found += 1
                real = True
                if found >= 2:
                    break
        if not found:
            q = urllib.parse.quote(f"{company} {kw.replace(' OR ', ' ').replace(chr(34), '')}")
            contacts.append({"role": role, "name": "", "kind": "search", "note": note,
                             "url": f"https://www.linkedin.com/search/results/people/?keywords={q}"})
    if sp["company_page"]:
        contacts.append({"role": "Company page", "name": "", "url": sp["company_page"], "kind": "profile",
                         "note": "Open → People tab to see employees"})
    conn.execute("INSERT OR REPLACE INTO company_contacts (company, data, real, updated_at) VALUES (?,?,?,?)",
                 (key, json.dumps(contacts), 1 if real else 0, now_utc()))
    conn.commit()
    return contacts


# ── who to contact: LinkedIn company IDs (filtered people-search links) + on-demand "Find recruiters" ──────────
#  The job card's LinkedIn links open a people search already filtered to the company (its LinkedIn ID, read from the
#  public company page — no login) and to India (geoUrn 102713980). Big companies can have several pages
#  (NTT DATA: 18535 and 19126858) → every page whose name matches is included. Size decides the "Founders" link.
def fix_oracle_jobs(limit: int = 60) -> dict:
    """Oracle Cloud career sites were stored under their server code ("Hdpc", "Fa-Ewdg-Saasfaprod1"). Give them the
    employer's real name, drop jobs from a company's TEST pod, and keep one row when the same requisition was listed
    on two career sites of the same company (CX_1 and "Honeywell", say)."""
    import extra_sources as xs
    conn = get_db()
    rows = conn.execute("SELECT id, company, direct_apply_url, status FROM jobs WHERE direct_apply_url LIKE '%oraclecloud.com/hcmUI/%' "
                        "ORDER BY id").fetchall()
    renamed = removed = merged = 0
    pat = re.compile(r"https://([^/]+)/hcmUI/CandidateExperience/[a-z]{2}/sites/([^/]+)/job/(\d+)", re.I)
    keep: dict[tuple, int] = {}
    for r in rows:
        m = pat.match(r["direct_apply_url"] or "")
        if not m:
            continue
        host, site, req = m.group(1).lower(), m.group(2), m.group(3)
        if xs.ORACLE_TEST_HOST.match(host.split(".")[0]):
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],)); removed += 1
            continue
        company = r["company"]
        if company == xs.oracle_auto_name(host) and renamed < limit:
            name = xs.oracle_site_name(host, site)
            if name and name != company:
                conn.execute("UPDATE jobs SET company=? WHERE id=?", (name, r["id"])); company = name; renamed += 1
        k = (host, req)
        if k in keep:                           # same requisition, another site of the same company
            conn.execute("DELETE FROM jobs WHERE id=? AND status NOT IN ('applied','saved')", (r["id"],)); merged += 1
        else:
            keep[k] = r["id"]
    conn.commit(); conn.close()
    if renamed or removed or merged:
        print(f"[oracle] {renamed} renamed to the employer's name, {removed} test-site jobs removed, {merged} duplicates merged")
    return {"renamed": renamed, "removed": removed, "merged": merged}


# Career-site codes that read badly on the dashboard (Workday / Keka / Zoho tenant slugs) → the company's real name.
_DISPLAY_NAMES = {"q2ebanking": "Q2", "hpinc": "HP", "hp": "HP", "hpe": "HPE", "bristolmyerssquibb": "Bristol Myers Squibb",
                  "fulcrumdigital": "Fulcrum Digital", "rojointegrations": "Roj Integrations", "ncr": "NCR", "dbs": "DBS",
                  "irsl": "IRSL", "mmc": "Marsh McLennan", "eabw": "Mouser", "edbz": "Texas Instruments", "hdpc": "Goldman Sachs",
                  "hcbt": "Kotak Mahindra Bank", "hczw": "CSC", "ejta": "Fortive", "iaaviz": "Icertis", "hdga": "Lucy Group",
                  "ebfr": "Oceaneering", "ebwi": "Liquidity Services", "goldmansachs.com": "Goldman Sachs", "kotak.com": "Kotak Mahindra Bank",
                  "fa-ewdg-saasfaprod1": "Cyncly", "fa-ertb-saasfaprod1": "Photon", "fa-euxc-saasfaprod1": "Citco",
                  "fa-etvl-saasfaprod1": "Zensar", "fa-eumz-saasfaprod1": "Quess", "beyondkey": "Beyond Key", "pwc": "PwC"}


def display_name(company: str) -> str:
    return _DISPLAY_NAMES.get((company or "").strip().lower(), company)


def collapse_duplicates(jobs: list[dict]) -> list[dict]:
    """Rule 12: one card per opening. The same company + title showing up twice (the same requisition on two of the
    company's career sites, or the same role posted once per city) becomes ONE listing with the cities combined and the
    other apply links kept under `also`. Display only: nothing is deleted, so a later run never loses a job."""
    rank = {"direct": 0, "email": 1}
    order = sorted(jobs, key=lambda j: (j.get("status") not in ("applied", "saved"),
                                         rank.get(j.get("link_type") or "direct", 2), -(j.get("match_score") or 0), j.get("id") or 0))
    groups: dict[tuple, dict] = {}
    postings: dict[str, dict] = {}
    out: list[dict] = []
    for j in order:
        j = {**j, "company": display_name(j.get("company") or "")}
        k = (company_identity(j.get("company") or "", j.get("direct_apply_url") or ""), role_title_key(j.get("title") or ""))
        pk = posting_key(j.get("direct_apply_url") or "")
        g = postings.get(pk) or groups.get(k)
        if g is None:
            g = j
            g["also"] = []
            out.append(g)
        if pk:
            postings[pk] = g
        if all(k):
            groups[k] = g
        if g is j:
            continue
        g["also"].append({"url": j.get("direct_apply_url") or "", "location": j.get("location") or "",
                          "id": j.get("id"), "role_keys": role_keys(j)})
        previous = json.loads(g.get("prev_urls") or "[]") + json.loads(j.get("prev_urls") or "[]")
        if j.get("board_url"):
            previous.append(j["board_url"])
        g["prev_urls"] = json.dumps(list(dict.fromkeys(previous)))
        def city(x: str) -> str:
            c = re.sub(r"^(?:in|ind|india)\s+", "", x.split(",")[0].strip().lower())
            return {"bengaluru": "bangalore", "gurugram": "gurgaon", "bombay": "mumbai", "pune city": "pune"}.get(c, c)
        locs = [x.strip() for x in re.split(r"\s*(?:;|/|\|)\s*", g.get("location") or "") if x.strip()]
        for x in re.split(r"\s*(?:;|/|\|)\s*", j.get("location") or ""):
            x = x.strip()
            if x and city(x) not in {city(l) for l in locs}:
                locs.append(x)
        g["location"] = " / ".join(locs)
    keep = {id(x) for x in out}
    return [x for x in sorted(out, key=lambda j: (-(j.get("match_score") or 0), -(j.get("id") or 0))) if id(x) in keep]


LI_INDIA_GEO = "102713980"
LI_LOOKUPS_PER_SCAN = int(os.environ.get("LI_LOOKUPS_PER_SCAN", "40"))


def _li_company_page(slug: str) -> dict | None:
    h = http_get_text(f"https://www.linkedin.com/company/{urllib.parse.quote(slug)}", timeout=20, quiet=True)
    if not h:
        return None
    t = re.search(r'<meta property="og:title" content="([^"]+)"', h)
    ids = re.findall(r"urn:li:(?:organization|company|fsd_company):(\d+)", h)
    if not t or not ids:
        return None
    name = htmllib.unescape(t.group(1)).rsplit(" | LinkedIn", 1)[0].strip()
    size = re.search(r"Company size.{0,300}?<dd[^>]*>\s*([^<]+?)\s*<", h, re.S)
    return {"slug": slug, "id": max(set(ids), key=ids.count), "name": name, "size": (size.group(1).strip() if size else "")}


def _li_same_company(a: str, b: str) -> bool:
    ka, kb = _company_key(a), _company_key(b)
    if not ka or not kb:
        return False
    return ka == kb or (min(len(ka), len(kb)) >= 5 and (ka.startswith(kb) or kb.startswith(ka)))


def li_company_lookup(company: str) -> dict:
    """{ids: [...], size, slug} for the company's LinkedIn page(s); ids empty when none matches the name."""
    slugs: list[str] = []
    for c in _slug_candidates(company) + [re.sub(r"[^a-z0-9]+", "-", (company or "").lower()).strip("-")]:
        if c and c not in slugs:
            slugs.append(c)
    found: list[dict] = []
    for s in slugs[:5]:
        pg = _li_company_page(s)
        time.sleep(1.2)                                   # polite: LinkedIn answers 429 to bursts
        if pg and _li_same_company(pg["name"], company) and pg["id"] not in [f["id"] for f in found]:
            found.append(pg)
    return {"ids": [f["id"] for f in found][:3], "size": next((f["size"] for f in found if f["size"]), ""),
            "slug": found[0]["slug"] if found else ""}


def enrich_li_companies(limit: int = LI_LOOKUPS_PER_SCAN) -> int:
    """Look up the LinkedIn page of companies with open jobs (new / saved), a few per scan; retried after 30 days."""
    conn = get_db()
    have = {r["ckey"]: r for r in conn.execute("SELECT ckey, ids, at FROM li_people_pages")}
    todo, seen = [], set()
    for r in conn.execute("SELECT DISTINCT company FROM jobs WHERE status IN ('new','saved') AND link_type!='board'"):
        k = _company_key(r["company"])
        if not k or k in seen:
            continue
        seen.add(k)
        h = have.get(k)
        if h and (h["ids"] not in ("", "[]") or (days_ago(h["at"]) or 0) < 30):
            continue
        todo.append((k, r["company"]))
    conn.close()
    done = 0
    for k, name in todo[:limit]:
        try:
            info = li_company_lookup(name)
        except Exception:
            continue
        c = get_db()
        c.execute("INSERT OR REPLACE INTO li_people_pages (ckey, ids, size, slug, at) VALUES (?,?,?,?,?)",
                  (k, json.dumps(info["ids"]), info["size"], info["slug"], now_utc()))
        c.commit(); c.close()
        done += 1
    print(f"[linkedin pages] looked up {done} companies ({len(todo) - done} left for later scans)")
    return done


def attach_li(conn: sqlite3.Connection, jobs: list[dict]) -> list[dict]:
    m = {r["ckey"]: r for r in conn.execute("SELECT ckey, ids, size, slug FROM li_people_pages")}
    for j in jobs:
        r = m.get(_company_key(j.get("company", "")))
        j["li_ids"] = json.loads(r["ids"]) if r and r["ids"] else []
        j["li_size"] = r["size"] if r else ""
        j["li_slug"] = r["slug"] if r else ""
    return jobs


_TA_WORDS = re.compile(r"recruit|talent|acquisition|\bhr\b|human resources|people partner|people operations|hiring|staffing", re.I)
_TA_RANK = [(re.compile(r"technical recruiter|tech recruiter|it recruiter|engineering recruiter", re.I), 0),
            (re.compile(r"\bhead\b|director|\bvp\b|vice president|chief|global", re.I), 4),     # leaders: last resort
            (re.compile(r"talent acquisition (?:specialist|partner|executive|associate|consultant|lead)|recruiter", re.I), 1),
            (re.compile(r"talent acquisition", re.I), 2),
            (re.compile(r"\bhr\b|human resources|people", re.I), 3)]


def _job_city(location: str, rules: dict) -> tuple[bool, str]:
    """(is_india, first Indian city/state named in the location)."""
    l = (location or "").lower()
    places = rules.get("locations", {}).get("india_places", [])
    hits = sorted(((m.start(), p) for p in places for m in [re.search(r"(?<![a-z])" + re.escape(p) + r"(?![a-z])", l)] if m),
                  key=lambda x: x[0])
    city = next((p for _, p in hits if p not in ("india", "across india", "all india", "pan india")), "")
    return bool(hits) or bool(re.search(r"\bindia\b|\(in\)", l)), city.title()


def find_recruiters(p: dict) -> dict:
    """One Serper (Google) search for the company's recruiters / TA team in the job's city. Spends 1 search credit."""
    company = (p.get("company") or "").strip()
    if not company:
        return {"ok": False, "error": "no company name"}
    if not SERPER_API_KEY:
        return {"ok": False, "error": "SERPER_API_KEY is not set here (it is a GitHub secret: use the dashboard on GitHub Pages)"}
    india, city = _job_city(p.get("location", ""), load_rules())
    name_q = re.sub(r",?\s*\b(inc|llc|ltd|limited|pvt|private|corp|corporation|co)\b\.?", "", company, flags=re.I).strip(" ,.")
    q = (f'site:{"in." if india else ""}linkedin.com/in ("talent acquisition" OR recruiter OR "technical recruiter") '
         f'"{name_q}"' + (f" {city}" if city else ""))
    try:
        req = urllib.request.Request("https://google.serper.dev/search", method="POST",
                                     data=json.dumps({"q": q, "gl": "in" if india else "us", "num": 10}).encode(),
                                     headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "error": f"search failed: {str(e)[:120]}"}
    ckey = re.sub(r"[^a-z0-9]", "", _company_key(company))
    people, seen = [], set()
    for x in res.get("organic", []):
        title, snip, link = x.get("title", ""), x.get("snippet", ""), x.get("link", "")
        name, _, headline = title.partition(" - ")
        name = name.strip()
        headline = re.sub(r"\s*\|\s*LinkedIn.*$", "", headline).strip(" .|")
        blob = f"{title} {snip}"
        if not name or name.lower() in seen or len(name) > 60:
            continue
        if ckey and ckey not in re.sub(r"[^a-z0-9]", "", blob.lower()):
            continue                                         # someone at another company
        if not _TA_WORDS.search(blob):
            continue
        if re.search(r"\b(?:ex|former|formerly|previously)\b[\s-]*(?:@|at\s+)?" + re.escape(name_q.split()[0]), blob, re.I):
            continue                                         # used to work there
        rank = next((rk for rx, rk in _TA_RANK if rx.search(headline or blob)), 5)
        seen.add(name.lower())
        people.append({"name": name, "title": headline[:110], "url": link, "rank": rank,
                       "search_url": "https://www.linkedin.com/search/results/people/?" +
                                     urllib.parse.urlencode({"keywords": f"{name} {name_q}"})})
    people.sort(key=lambda d: d["rank"])
    credits = None
    try:
        with urllib.request.urlopen(urllib.request.Request("https://google.serper.dev/account",
                                                           headers={"X-API-KEY": SERPER_API_KEY}), timeout=15) as r:
            credits = json.loads(r.read().decode()).get("balance")
    except Exception:
        pass
    return {"ok": True, "people": people[:8], "city": city, "india": india, "query": q, "credits_left": credits}



# ═══════════════════════════════════════════════════════════════════════════
#  MONID  (on-demand founder / recruiter lookup + work email — only when a button is pressed)
#  Free tier: 30 calls a day per endpoint. A company costs 2-3 calls, an email 1, and results are
#  cached, so nothing is ever looked up twice. Key lives in the git-ignored .env as MONID_API_KEY.
# ═══════════════════════════════════════════════════════════════════════════
MONID_API_KEY = os.environ.get("MONID_API_KEY", "")
MONID_CACHE_DAYS = 30


def _monid_run(endpoint: str, body: dict, timeout: int = 120) -> tuple[int, object, str]:
    """POST /v1/run on the free `sft` provider → (http status of the provider, output, error message)."""
    req = urllib.request.Request("https://api.monid.ai/v1/run", method="POST",
                                 data=json.dumps({"provider": "sft", "endpoint": endpoint, "input": {"body": body}}).encode(),
                                 headers={"Authorization": f"Bearer {MONID_API_KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("message", "")
        except Exception:
            msg = ""
        return e.code, None, msg or f"Monid answered {e.code}"
    except Exception as e:
        return 0, None, f"Monid unreachable: {str(e)[:100]}"
    pr = d.get("providerResponse") or {}
    code = pr.get("httpStatus") or (200 if d.get("status") == "COMPLETED" else 0)
    err = ((pr.get("error") or {}).get("error") or {}).get("message", "") if code >= 400 else ""
    if d.get("status") == "BLOCKED":
        return 0, None, d.get("reason") or "blocked by a Monid control"
    return code, d.get("output"), err


def _monid_people(company: str, title: str, location: str = "", limit: int = 4) -> tuple[list[dict], str]:
    body = {"company": company[:120], "title": title, "limit": limit}
    if location:
        body["location"] = location
    code, out, err = _monid_run("/free/linkedin/search", body, timeout=60)
    if code == 404:
        return [], ""
    if code != 200:
        return [], err or f"error {code}"
    return [x for x in (out or {}).get("people", []) if x.get("linkedinUrl")], ""


def find_contacts_monid(p: dict) -> dict:
    """Founders + recruiters of one company (2-4 free Monid calls), cached 30 days per company."""
    company = (p.get("company") or "").strip()
    if not company:
        return {"ok": False, "error": "no company name"}
    if not MONID_API_KEY:
        return {"ok": False, "error": "MONID_API_KEY is not set (add it to .env)"}
    name_q = re.sub(r",?\s*\b(inc|llc|ltd|limited|pvt|private|corp|corporation|co)\b\.?", "", company, flags=re.I).strip(" ,.")
    key = _company_key(company)
    conn = get_db()
    row = conn.execute("SELECT data, updated_at FROM monid_contacts WHERE company=?", (key,)).fetchone()
    if row and not p.get("refresh") and (days_ago(row["updated_at"]) or 0) < MONID_CACHE_DAYS:
        d = json.loads(row["data"]); d["cached"] = True
        return d
    india = bool(_job_city(p.get("location", ""), load_rules())[0])
    people, errs, seen = [], [], set()

    _is_founder = re.compile(r"\b(co-?founder|founder|ceo|cto|chief|owner|managing director|president)\b", re.I)
    _not_founder = re.compile(r"office|engineer|developer|intern|assistant|associate|analyst|manager|executive", re.I)

    def add(role: str, found: list[dict]):
        for x in found:
            tl = x.get("title") or x.get("headline", "")
            if role == "Founder" and (not _is_founder.search(tl) or _not_founder.search(tl)):
                continue
            u = x["linkedinUrl"].split("?")[0]
            if u in seen:
                continue
            seen.add(u)
            people.append({"role": role, "name": x.get("name", ""), "title": x.get("title") or x.get("headline", ""),
                           "url": u, "location": x.get("location", "")})

    for role, titles in (("Founder", ["Founder", "CEO"]), ("Recruiter", ["Recruiter", "Talent Acquisition", "HR"])):
        got = False
        for t in titles:
            found, err = _monid_people(name_q, t, limit=3)
            if err:
                errs.append(err)
                break
            if found:
                add(role, found[:3])
                got = True
                break
        if not got and role == "Recruiter" and not errs:
            pass
    res = {"ok": bool(people) or not errs, "people": people, "india": india, "error": "; ".join(dict.fromkeys(errs))}
    if people or not errs:
        conn.execute("INSERT OR REPLACE INTO monid_contacts (company, data, updated_at) VALUES (?,?,?)",
                     (key, json.dumps(res), now_utc()))
        conn.commit()
    return res


def find_email_monid(p: dict) -> dict:
    """One free Monid call: the work email behind a LinkedIn profile URL (cached forever, misses too)."""
    url = (p.get("url") or "").split("?")[0].strip()
    if "linkedin.com/in/" not in url:
        return {"ok": False, "error": "need a LinkedIn profile URL"}
    if not MONID_API_KEY:
        return {"ok": False, "error": "MONID_API_KEY is not set (add it to .env)"}
    conn = get_db()
    row = conn.execute("SELECT data FROM monid_emails WHERE url=?", (url,)).fetchone()
    if row:
        d = json.loads(row["data"]); d["cached"] = True
        return d
    code, out, err = _monid_run("/free/people/enrich", {"url": url}, timeout=150)
    if code == 404:
        res = {"ok": True, "email": "", "note": "no work email found"}
    elif code == 200 and isinstance(out, dict):
        em = out.get("email") or (out.get("emails") or [""])[0] if isinstance(out.get("emails"), list) else out.get("email")
        em = em if isinstance(em, str) else ""
        res = {"ok": True, "email": em or "", "verified": bool(out.get("verified")),
               "note": "" if em else "no work email found"}
    else:
        return {"ok": False, "error": err or f"error {code}"}
    conn.execute("INSERT OR REPLACE INTO monid_emails (url, data, updated_at) VALUES (?,?,?)", (url, json.dumps(res), now_utc()))
    conn.commit()
    return res

# ═══════════════════════════════════════════════════════════════════════════
#  RE-VETTING STORED RESULTS  (still live? still passes every rule? direct link found?)
# ═══════════════════════════════════════════════════════════════════════════

_COMPANY_ALIASES = {"aws": "amazon", "amazonwebservices": "amazon", "amazonwebservicesaws": "amazon", "amazonlab126": "amazon",
                    "lab126": "amazon", "amazondevelopmentcentre": "amazon", "amazondevelopmentcenter": "amazon",
                    "shurutech": "shuru", "tetheroperations": "tether"}


def _company_key(name: str) -> str:
    words = [w for w in re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split() if w not in _SLUG_STOP]
    k = "".join(words) or re.sub(r"\W+", "", (name or "").lower())
    k = re.sub(r"(?<=.{3})(?:careers?|jobs|hiring)$", "", k)            # "Bjakcareer" (board token) = "Bjak"
    return _COMPANY_ALIASES.get(k, "amazon" if k.startswith("amazon") else k)


MAX_ROLES_PER_COMPANY = int(os.environ.get("MAX_ROLES_PER_COMPANY", "2"))


def enforce_company_cap(conn: sqlite3.Connection, cap: int = MAX_ROLES_PER_COMPANY) -> int:
    """At most `cap` roles per company (best match score first; saved/applied rows are never removed)."""
    rows = conn.execute("SELECT id, company, status, match_score, direct_apply_url FROM jobs").fetchall()
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(company_identity(r["company"], r["direct_apply_url"] or ""), []).append(r)
    removed = 0
    for rs in groups.values():
        if len(rs) <= cap:
            continue
        rs.sort(key=lambda r: (r["status"] in ("saved", "applied"), r["match_score"], r["id"]), reverse=True)
        for r in rs[cap:]:
            if r["status"] in ("saved", "applied"):
                continue
            u = conn.execute("SELECT direct_apply_url FROM jobs WHERE id=?", (r["id"],)).fetchone()
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            if u and u[0]:                     # not 'seen' — it can come back when one of this company's slots frees up
                nu = norm_url(u[0])
                conn.execute("DELETE FROM seen_jobs WHERE url=?", (nu,))
                conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)",
                             (nu, f"company cap ({cap} shown)", now_utc()))
            removed += 1
    conn.commit()
    return removed


AUTHOR_FEED_POSTS = int(os.environ.get("AUTHOR_FEED_POSTS", "4"))


def _author_key(post: dict) -> str:
    """One id per human: LinkedIn profile slug (from the profile or post URL), Reddit / X handle."""
    src = str(post.get("source", ""))
    for u in (post.get("poster_url") or "", post.get("post_url") or ""):
        m = re.search(r"linkedin\.com/in/([^/?#]+)", u) or re.search(r"linkedin\.com/posts/([^/?#_]+)_", u)
        if m:
            return "li:" + urllib.parse.unquote(m.group(1)).lower()
        m = re.search(r"(?:x|twitter)\.com/([A-Za-z0-9_]{2,15})/status", u)
        if m:
            return "x:" + m.group(1).lower()
    if src.startswith("Reddit") and post.get("poster_name"):
        return "reddit:" + post["poster_name"].lower()
    return ""


def ingest_posts(conn: sqlite3.Connection, rules: dict, fns, per_source: dict | None = None) -> tuple[int, dict]:
    """Collect hiring posts, vet each one (genuine hirer, stack, experience, location) and store the survivors."""
    per_source = per_source if per_source is not None else {}
    posts_added = 0
    post_rejects: dict[str, int] = {}
    for fn in fns:
        try:
            found = fn(rules)
            per_source[fn.__name__.replace("collect_", "")] = len(found)
            for post in found:
                ok_post, why = vet_post(post, rules)
                head = post.get("_headline")
                if head is None and post.get("source") in ("LinkedIn", "X/Twitter") and post.get("poster_role") and post["poster_role"] != "Company page":
                    head = post["poster_role"]
                if ok_post and head and re.search(r"open to (?:new )?(?:opportunit|work|roles)|looking for (?:new |my next )?(?:opportunit|role|job)|seeking (?:new )?(?:opportunit|role)", head.lower()):
                    ok_post, why = False, "author is a job-seeker"
                if ok_post and head is not None and not _POSTER_TITLE.search(head) and not post.get("_user_saw"):
                    ok_post, why = False, "author is not a founder / recruiter / engineer"
                if ok_post and head is not None and _feed_or_agency(head, rules):
                    ok_post, why = False, "job-feed / agency author"
                akey = post.get("poster_name", "") or post.get("poster_url", "")
                if ok_post and akey and conn.execute("SELECT COUNT(*) FROM posts WHERE poster_name=? AND source=?",
                                                     (akey, post.get("source", ""))).fetchone()[0] >= POSTS_PER_AUTHOR:
                    ok_post, why = False, "author already has 2 posts"
                # rule 8b — hiring, not sharing: judge the author by their posting history, not one post
                hk = _author_key(post)
                if hk and post.get("post_url") and _HIRING_RE.search((post.get("post_text") or "").lower()):
                    conn.execute("INSERT OR IGNORE INTO author_posts (akey, post_url, hiring, at) VALUES (?,?,1,?)",
                                 (hk, post["post_url"], now_utc()))
                    conn.commit()
                if ok_post and hk:
                    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
                    n_hiring = conn.execute("SELECT COUNT(*) FROM author_posts WHERE akey=? AND hiring=1 AND at>=?", (hk, since)).fetchone()[0]
                    if n_hiring >= AUTHOR_FEED_POSTS:
                        ok_post, why = False, f"job-feed account ({n_hiring} different hiring posts in 30 days)"
                if ok_post and str(post.get("source", "")).startswith("Reddit") and reddit_author_is_feed(post.get("poster_name", "")):
                    ok_post, why = False, "job-feed account (most of the author's recent posts are job ads)"
                if not ok_post:
                    post_rejects[why[:40]] = post_rejects.get(why[:40], 0) + 1
                    continue
                try:
                    if insert_post(conn, post):
                        posts_added += 1
                except Exception as exc:
                    print(f"  [post insert ✗] {post.get('post_url', '')[:70]} → {exc}")
        except Exception as exc:
            print(f"  [!] {fn.__name__} failed: {exc}")
    print(f"[post rejects] {sorted(post_rejects.items(), key=lambda x: -x[1])[:8]}")
    return posts_added, post_rejects


def _ashby_countries(j: dict) -> list[str]:
    out: list[str] = []
    for a in [j.get("address")] + [x.get("address") for x in (j.get("secondaryLocations") or []) if isinstance(x, dict)]:
        c = ((a or {}).get("postalAddress") or {}).get("addressCountry") or ""
        if c and c not in out:
            out.append(c)
    return out


_ASHBY_BOARD: dict[str, list] = {}


def _ats_remote_scope(url: str) -> str:
    """Countries a 'Remote' posting is actually limited to, read from the job system's own data
    (BambooHR atsLocation, Lever country, Ashby address + secondary locations). '' when none is given."""
    u = urllib.parse.urlparse(url or "")
    host, segs = u.netloc.lower(), [x for x in u.path.split("/") if x]
    try:
        if host.endswith(".bamboohr.com") and len(segs) >= 2 and segs[0] == "careers":
            d = http_get(f"https://{host}/careers/{segs[1]}/detail", timeout=15, quiet=True)
            a = ((((d or {}).get("result") or {}).get("jobOpening") or {}).get("atsLocation") or {}) if isinstance(d, dict) else {}
            return ", ".join(x for x in (a.get("city"), a.get("state"), a.get("country")) if x)
        if host == "jobs.lever.co" and len(segs) >= 2:
            d = http_get(f"https://api.lever.co/v0/postings/{segs[0]}/{segs[1]}", timeout=15, quiet=True)
            return (d.get("country") or "") if isinstance(d, dict) else ""
        if host == "jobs.ashbyhq.com" and len(segs) >= 2:
            if segs[0] not in _ASHBY_BOARD:
                d = http_get(f"https://api.ashbyhq.com/posting-api/job-board/{segs[0]}", timeout=20, quiet=True)
                _ASHBY_BOARD[segs[0]] = (d.get("jobs") or []) if isinstance(d, dict) else []
            j = next((x for x in _ASHBY_BOARD[segs[0]] if segs[1] in (x.get("jobUrl") or "") or x.get("id") == segs[1]), None)
            return ", ".join(_ashby_countries(j)) if j else ""
    except Exception:
        return ""
    return ""


def _zoho_age_check(rules: dict) -> None:
    """Once a day, re-read every stored Zoho Recruit job's own Date Opened and drop the stale ones (a job site's
    newer date may have been stored for it)."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _kv_get("zoho_age_check") == today:
        return
    conn = get_db()
    rows = conn.execute("SELECT id, direct_apply_url, location, posted_date FROM jobs WHERE status NOT IN ('applied','saved') "
                        "AND direct_apply_url LIKE '%/jobs/Careers/%'").fetchall()
    conn.close()
    found = [(r, posting_date(r["direct_apply_url"])) for r in rows]
    conn = get_db()
    gone = fixed = 0
    for r, own in found:
        if not own:
            continue
        if (days_ago(own) or 0) > _max_age(rules, r["location"] or ""):
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            gone += 1
        elif own != (r["posted_date"] or "")[:10]:
            conn.execute("UPDATE jobs SET posted_date=? WHERE id=?", (own, r["id"]))
            fixed += 1
    conn.commit()
    conn.close()
    _kv_set("zoho_age_check", today)
    print(f"[zoho dates] {len(rows)} checked: {gone} removed as stale, {fixed} dates corrected")


def revet_existing_jobs(rules: dict, limit: int | None = None, stale_hours: float = 24) -> dict:
    conn = get_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=stale_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = conn.execute("SELECT * FROM jobs WHERE status!='applied' AND (checked_at IS NULL OR checked_at='' OR checked_at < ?) "
                        "ORDER BY checked_at LIMIT ?", (cutoff, limit or 100000)).fetchall()
    conn.execute("DELETE FROM jobs WHERE link_type='board' AND status!='applied' AND IFNULL(apply_email,'')=''")
    conn.commit()
    conn.close()
    if not rows:
        return {"checked": 0, "removed": 0, "updated": 0}

    def work(r):
        okh, whyh = passes_hard_filters(r["title"], r["company"], r["direct_apply_url"], "", rules)
        if not okh:
            return r, None, whyh
        if r["posted_date"] and (days_ago(r["posted_date"]) or 0) > _max_age(rules, r["location"] or ""):
            return r, None, f"stale posting (opened {r['posted_date']})"
        loc = r["location"] if r["location"] and r["location"] != "Remote / not stated" else ""
        if _vague_remote(loc) and "remote" in (loc or r["location"] or "").lower():
            scope = _ats_remote_scope(r["direct_apply_url"])     # "Remote" that the job system limits to some country
            if scope:
                loc = f"Remote ({scope})"
        if r["link_type"] == "email" and not (r["board_url"] or "").startswith("http"):
            return r, None, "apply-by-email with no source link (user, 2026-12-10: the post / job page link is mandatory)"
        own = posting_date(r["direct_apply_url"]) if _ZOHO_PAGE.search(r["direct_apply_url"] or "") else ""
        if own and (days_ago(own) or 0) > _max_age(rules, r["location"] or ""):
            return r, None, f"stale posting (the company's own page says opened {own})"
        if r["posted_date"]:                       # verified when it was stored (job systems whose page has no date)
            _POSTED_CACHE.setdefault(r["direct_apply_url"], r["posted_date"][:10])
        j = _job(r["company"], r["title"], r["direct_apply_url"], "revet", rules, location=loc, need_fetch=True,
                 salary=r["salary"], date=r["posted_date"])
        try:
            return r, *verify_candidate(j, rules)
        except Exception as exc:
            return r, None, f"full JD unreadable ({exc})"

    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(work, rows))
    conn = get_db()
    removed = updated = 0
    reasons: dict[str, int] = {}
    stamp = now_utc()
    for r, job, reason in results:
        if job is None:
            if ("unreadable" in reason or "unverified" in reason) and "no job description" not in reason \
                    and "no duties" not in reason:
                conn.execute("UPDATE jobs SET checked_at=? WHERE id=?", (stamp, r["id"]))   # network hiccup: keep, retry
                continue
            reasons[re.sub(r"\d+", "N", reason)[:50]] = reasons.get(re.sub(r"\d+", "N", reason)[:50], 0) + 1
            if r["status"] == "saved":
                conn.execute("UPDATE jobs SET notes=?, checked_at=? WHERE id=?",
                             (f"⚠ no longer passes filters: {reason}", stamp, r["id"]))
            else:
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)",
                             (norm_url(r["direct_apply_url"]), reason[:200], stamp))
                removed += 1
            continue
        new_url = job["direct_apply_url"]
        h = make_hash(norm_url(new_url))
        prev = [u for u in json.loads(r["prev_urls"] or "[]") if u] if "prev_urls" in r.keys() else []
        if new_url != r["direct_apply_url"] and r["direct_apply_url"] not in prev:
            prev.append(r["direct_apply_url"])           # your Applied / Deleted mark was made on this link: keep it attached
            conn.execute("UPDATE jobs SET prev_urls=? WHERE id=?", (json.dumps(prev[-10:]), r["id"]))
        try:
            conn.execute("""UPDATE jobs SET direct_apply_url=?, job_hash=?, link_type=?, board_url=?, apply_email=?,
                            link_status=?, locked=?, experience_req=?, match_score=?, match_reason=?, location=?,
                            salary=?, checked_at=?, remote_scope=?, pay_usd=?, jd_sig=? WHERE id=?""",
                         (new_url, h, job["link_type"], job.get("board_url", ""), job.get("apply_email", ""),
                          job["link_status"], job["locked"], job["experience_req"], job["match_score"],
                          job["match_reason"], job.get("location") or r["location"], job.get("salary", ""), stamp,
                          job.get("remote_scope", ""), job.get("pay_usd", ""), job.get("jd_sig", ""), r["id"]))
            conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (norm_url(new_url), stamp))
            updated += 1
        except sqlite3.IntegrityError:                    # same posting already stored under its direct URL
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            removed += 1
    conn.execute("DELETE FROM jobs WHERE link_type='board' AND status!='applied' AND IFNULL(apply_email,'')=''")
    conn.commit()
    conn.close()
    print(f"[re-vet] checked {len(rows)} · removed {removed} · updated {updated} · why: {reasons}")
    return {"checked": len(rows), "removed": removed, "updated": updated, "why": reasons}


def apply_himalayas_dates(rules: dict) -> int:
    """Stored Himalayas jobs: the real datePosted (data/himalayas_dates.json) replaces the API's re-listing date; jobs
    older than the age limit are removed (a saved one gets a note). Cheap: runs every scan."""
    conn = get_db()
    gone = fixed = 0
    for r in conn.execute("SELECT id, company, title, direct_apply_url, location, posted_date, status FROM jobs "
                          "WHERE direct_apply_url LIKE 'https://himalayas.app/%' AND status!='applied'").fetchall():
        why, pg = himalayas_page_problem(r["direct_apply_url"], r["title"], r["company"], r["location"] or "", rules)
        d = pg["date"] if pg else ""
        if why:
            if r["status"] == "saved":
                conn.execute("UPDATE jobs SET notes=? WHERE id=?", (f"⚠ {why}", r["id"]))
            else:
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)",
                             (norm_url(r["direct_apply_url"]), why[:200], now_utc()))
                gone += 1
        elif d != (r["posted_date"] or "")[:10]:
            conn.execute("UPDATE jobs SET posted_date=?, match_reason=REPLACE(match_reason, ' · ⚠ posting date unverified: Himalayas re-lists old jobs, check the date on the page before applying', '') WHERE id=?", (d, r["id"]))
            fixed += 1
        if pg and pg.get("loc") and pg["loc"] != (r["location"] or ""):
            conn.execute("UPDATE jobs SET location=? WHERE id=?", (pg["loc"], r["id"]))
    conn.commit()
    conn.close()
    if gone or fixed:
        print(f"[himalayas pages] {gone} removed (old, page not read, or its full JD fails a rule), {fixed} dates corrected")
    return gone


_LISTED_LOGIC = "2026-12-16-workday-list"   # bump whenever job_still_listed / the page check changes


def prune_unlisted_jobs(rules: dict, every_hours: float = 6) -> int:
    """User, 2026-12-10: a role whose page still opens but is gone from the company's careers listing is closed.
    Every stored job is re-checked against its job system's listing every few hours (the full re-check is daily);
    closed ones are deleted (a saved one gets a warning note instead). Jobs on systems that can't be checked stay."""
    conn = get_db()
    if (conn.execute("SELECT v FROM kv WHERE k='listed_logic'").fetchone() or [""])[0] != _LISTED_LOGIC:
        conn.execute("DELETE FROM kv WHERE k LIKE 'listed:%'")      # the check itself changed: re-check every job now
        conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('listed_logic', ?)", (_LISTED_LOGIC,))
        conn.commit()
    last = {r["k"][7:]: r["v"] for r in conn.execute("SELECT k, v FROM kv WHERE k LIKE 'listed:%'")}
    rows = [dict(r) for r in conn.execute("SELECT id, company, title, direct_apply_url, status FROM jobs WHERE status!='applied'")]
    conn.close()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=every_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    due = [r for r in rows if last.get(str(r["id"]), "") < cutoff]
    if not due:
        return 0

    def work(r):
        listed, how = job_still_listed(r["direct_apply_url"])
        if listed is None:                          # no job-system lookup: open the page itself (closed notice, 404,
            st = check_page(r["direct_apply_url"])[0]   # or sent back to the company's job list = closed)
            if st == "dead":
                return r, False, "the job page says closed, is gone, or sends you back to the company's job list"
            if st == "active":
                return r, True, "page open"
        return r, listed, how

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(work, due))
    conn = get_db()
    stamp, gone, open_, unknown = now_utc(), 0, 0, 0
    for r, listed, how in results:
        if listed is None:                  # could not tell (blocked / rate-limited): ask again next scan, not in 6 hours
            unknown += 1
            continue
        conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", (f"listed:{r['id']}", stamp))
        if listed:
            open_ += 1
            continue
        reason = f"closed: {how}"
        if r["status"] == "saved":
            conn.execute("UPDATE jobs SET notes=? WHERE id=?", (f"⚠ {reason}", r["id"]))
        else:
            conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)",
                         (norm_url(r["direct_apply_url"]), reason[:200], stamp))
            print(f"  [closed] {r['company']} — {r['title'][:60]} ({how})")
            gone += 1
    conn.execute("DELETE FROM kv WHERE k LIKE 'listed:%' AND CAST(substr(k, 8) AS INTEGER) NOT IN (SELECT id FROM jobs)")
    conn.commit()
    conn.close()
    print(f"[careers listing] {len(due)} checked: {gone} closed and removed · {open_} still listed · {unknown} can't be checked")
    return gone


def purge_posts_once(conn: sqlite3.Connection, tag: str = "posts_purge_2026_11_24") -> None:
    """User asked to wipe every stored post once so only posts passing the full-text rules come back."""
    if conn.execute("SELECT 1 FROM kv WHERE k=?", (tag,)).fetchone():
        return
    n = conn.execute("DELETE FROM posts").rowcount
    conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?,?)", (tag, now_utc()))
    conn.commit()
    print(f"[purge] removed all {n} stored posts (one-time clean slate)")


def revet_existing_posts(rules: dict) -> int:
    conn = get_db()
    rows = conn.execute("SELECT * FROM posts WHERE status='new'").fetchall()
    gone = 0
    for r in rows:
        ok, _ = vet_post(dict(r), rules)
        head = r["poster_role"] or ""
        if ok and r["source"] in ("LinkedIn", "X/Twitter") and head and head != "Company page":
            if (not _POSTER_TITLE.search(head)) or _feed_or_agency(head, rules) \
                    or re.search(r"executive search|consultanc|staffing|recruitment (?:firm|agency)|open to (?:new )?opportunit", head.lower()):
                ok = False
        if not ok:
            conn.execute("DELETE FROM posts WHERE id=?", (r["id"],))
            conn.commit()
            gone += 1
    conn.commit()
    gone += enforce_post_caps(conn)
    conn.close()
    print(f"[re-vet] posts removed: {gone} of {len(rows)}")
    return gone


def enforce_post_caps(conn: sqlite3.Connection) -> int:
    """User, 2026-12-09: one post per apply link; a link shared by 3+ accounts is a promo ring (all go);
    at most 2 posts per account and 2 per company. Saved / applied posts are never removed."""
    rows = [dict(r) for r in conn.execute("SELECT id, poster_name, poster_url, post_url, source, post_text, status FROM posts ORDER BY id DESC")]
    for r in rows:                                     # keys first (may follow short links), writes after
        r["lk"], r["ck"], r["ak"] = post_link_key(r["post_text"]), post_company_key(r["post_text"]), \
            (_author_key(r) or (r["source"] + ":" + (r["poster_name"] or "").lower()))
    for r in rows:
        conn.execute("UPDATE posts SET link_key=?, co_key=? WHERE id=?", (r["lk"], r["ck"], r["id"]))
    ring = {}
    for r in rows:
        if r["lk"]:
            ring.setdefault(r["lk"], set()).add(r["ak"])
    drop, seen_l, n_a, n_c = set(), set(), {}, {}
    for r in rows:                                     # newest first: the freshest copies are the ones kept
        why = ""
        if r["lk"] and len(ring[r["lk"]]) >= 3:
            why = "same link posted by 3+ accounts"
        elif r["lk"] and r["lk"] in seen_l:
            why = "same apply link"
        elif n_a.get(r["ak"], 0) >= POSTS_PER_AUTHOR:
            why = "account cap"
        elif r["ck"] and n_c.get(r["ck"], 0) >= POSTS_PER_COMPANY:
            why = "company cap"
        if why and r["status"] == "new":
            drop.add(r["id"])
            continue
        if r["lk"]:
            seen_l.add(r["lk"])
        n_a[r["ak"]] = n_a.get(r["ak"], 0) + 1
        if r["ck"]:
            n_c[r["ck"]] = n_c.get(r["ck"], 0) + 1
    for i in drop:
        conn.execute("DELETE FROM posts WHERE id=?", (i,))
    conn.commit()
    if drop:
        print(f"[post caps] removed {len(drop)} (repeat links, promo rings, >2 per account / company)")
    return len(drop)



# ═══════════════════════════════════════════════════════════════════════════
#  STATIC, PASSWORD-ENCRYPTED DASHBOARD  (deploy the output folder to Vercel / Cloudflare Pages / any static host)
#  index.html is public but contains no data; data.enc.json is AES-GCM encrypted with DASH_PASSWORD and is decrypted
#  in the browser. Applied / Saved marks are kept in the browser's localStorage.
# ═══════════════════════════════════════════════════════════════════════════
_STATIC_SHIM = r"""<style>#scanAllBtn,#syncBtn,button[onclick="toggleScan()"]{display:none!important}
#jhLock{position:fixed;inset:0;background:#0b0f19;z-index:99999;display:flex;align-items:center;justify-content:center;font-family:system-ui}
#jhLock form{background:#111827;border:1px solid #374151;border-radius:14px;padding:28px;width:min(360px,90vw);text-align:center;color:#e5e7eb}
#jhLock input{width:100%;padding:11px;margin:14px 0 8px;border-radius:8px;border:1px solid #4b5563;background:#0b0f19;color:#fff;box-sizing:border-box}
#jhLock button{width:100%;padding:11px;border:0;border-radius:8px;background:#6d28d9;color:#fff;font-weight:600;cursor:pointer}
#jhLock .err{color:#f87171;font-size:13px;min-height:18px}</style>
<div id="jhLock"><form id="jhForm"><div style="font-size:30px">🎯</div><h3 style="margin:6px 0 0">Job Hunter</h3>
<input id="jhPw" type="password" placeholder="Password" autocomplete="current-password" autofocus><div class="err" id="jhErr"></div>
<button>Unlock</button></form></div>
<script>
(function(){
  const LS=localStorage, origFetch=window.fetch.bind(window); let DATA=null;
  const b64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
  async function decrypt(pw){
    const enc=await (await origFetch('data.enc.json?'+Date.now())).json();
    const km=await crypto.subtle.importKey('raw',new TextEncoder().encode(pw),'PBKDF2',false,['deriveKey']);
    const key=await crypto.subtle.deriveKey({name:'PBKDF2',salt:b64(enc.salt),iterations:enc.iter,hash:'SHA-256'},km,{name:'AES-GCM',length:256},false,['decrypt']);
    const pt=await crypto.subtle.decrypt({name:'AES-GCM',iv:b64(enc.iv)},key,b64(enc.ct));
    return JSON.parse(new TextDecoder().decode(pt));
  }
  const ready=new Promise(resolve=>{
    const lock=document.getElementById('jhLock'), form=document.getElementById('jhForm'), err=document.getElementById('jhErr');
    async function attempt(pw){
      try{ DATA=await decrypt(pw); LS.setItem('jh_pw',pw); lock.style.display='none'; resolve(); return true; }
      catch(e){ LS.removeItem('jh_pw'); err.textContent='Wrong password (or data not published yet)'; return false; }
    }
    form.addEventListener('submit',ev=>{ ev.preventDefault(); attempt(document.getElementById('jhPw').value); });
    const saved=LS.getItem('jh_pw'); if(saved) attempt(saved);
  });
  const marks=()=>JSON.parse(LS.getItem('jh_marks')||'{}');
  const json=o=>new Response(JSON.stringify(o),{headers:{'Content-Type':'application/json'}});
  window.__jhNote=()=>DATA?('cloud data from '+new Date(DATA.meta.generated_at).toLocaleString()+' · refreshes about every 30 min'):'';
  window.fetch=async function(url,opts){
    const u=String(url);
    if(!u.startsWith('/api/')) return origFetch(url,opts);
    await ready; const m=marks();
    if(u==='/api/jobs'){ const del=new Set(JSON.parse(LS.getItem('jh_deleted_urls')||'[]')), ts=JSON.parse(LS.getItem('jh_mark_ts')||'{}');
      // a mark saved under ANY link this job has had (or its posting id) counts; the newest one wins
      const st=j=>{ let best=null,bt=-1;
        for(const k of ['j'+j.job_hash,'u'+j.direct_apply_url,'k'+(j.job_key||''),...(j.alias_keys||[])]){ let s;
          if(k[0]==='u'){ const x=k.slice(1); if(del.has(x)) s='deleted'; else if(ts[k]) s='new'; else continue; }
          else { s=m[k]; if(!s) continue; }
          const t=ts[k]||1; if(t>bt){ bt=t; best=s; } }
        return best||j.synced_status||'new'; };
      return json(DATA.jobs.map(j=>({...j,status:st(j)}))); }
    if(u==='/api/posts') return json(DATA.posts.map(p=>({...p,status:m['p'+p.post_hash]||'new'})));
    if(u==='/api/startups') return json((DATA.startups||[]).map(s=>({...s,status:m['s'+s.key]||'new'})));
    if(u==='/api/meta') return json(DATA.meta.discovery||{});
    if(u==='/api/status'){ const b=JSON.parse(opts.body);
      const ts=JSON.parse(LS.getItem('jh_mark_ts')||'{}'), now=Date.now();      // when each mark changed: the newest wins when devices sync
      const done=()=>{ LS.setItem('jh_mark_ts',JSON.stringify(ts)); if(window.__jhSyncSoon) window.__jhSyncSoon(); return json({ok:true}); };
      if(b.type==='startup'){ m['s'+b.id]=b.status; ts['s'+b.id]=now; LS.setItem('jh_marks',JSON.stringify(m)); return done(); }
      const row=(b.type==='post'?DATA.posts:DATA.jobs).find(r=>r.id===b.id);
      if(row){ const k=(b.type==='post'?'p'+row.post_hash:'j'+row.job_hash); m[k]=b.status; ts[k]=now;
        if(b.type!=='post' && row.job_key){ m['k'+row.job_key]=b.status; ts['k'+row.job_key]=now; }
        if(b.type!=='post') for(const rk of (row.role_keys||[])){ m[rk]=b.status; ts[rk]=now; }
        LS.setItem('jh_marks',JSON.stringify(m));
        if(b.type!=='post'){ const d=new Set(JSON.parse(LS.getItem('jh_deleted_urls')||'[]'));
          if(b.status==='deleted') d.add(row.direct_apply_url); else d.delete(row.direct_apply_url);
          ts['u'+row.direct_apply_url]=now; LS.setItem('jh_deleted_urls',JSON.stringify([...d])); } } return done(); }
    if(u==='/api/stats') return json({total_jobs:DATA.jobs.length,last_scan:{finished_at:DATA.meta.generated_at},scan:{running:false}});
    if(u==='/api/scan-status') return json({running:false,stage:''});
    return json({ok:true,started:false});
  };
})();
</script>
"""
_STATIC_SHIM_OPEN = r"""<style>#scanAllBtn,#syncBtn,button[onclick="toggleScan()"]{display:none!important}
#jhLock{position:fixed;inset:0;background:#0b0f19;z-index:99999;display:flex;align-items:center;justify-content:center;font-family:system-ui}
#jhLock form{background:#111827;border:1px solid #374151;border-radius:14px;padding:28px;width:min(360px,90vw);text-align:center;color:#e5e7eb}
#jhLock input{width:100%;padding:11px;margin:14px 0 8px;border-radius:8px;border:1px solid #4b5563;background:#0b0f19;color:#fff;box-sizing:border-box}
#jhLock button{width:100%;padding:11px;border:0;border-radius:8px;background:#6d28d9;color:#fff;font-weight:600;cursor:pointer}
#jhLock .err{color:#f87171;font-size:13px;min-height:18px}</style>
<button>Unlock</button></form></div>
<script>
(function(){
  const LS=localStorage, origFetch=window.fetch.bind(window); let DATA=null;
  const ready=origFetch('data.json?'+Date.now()).then(r=>r.json()).then(d=>{DATA=d;});
  const marks=()=>JSON.parse(LS.getItem('jh_marks')||'{}');
  const json=o=>new Response(JSON.stringify(o),{headers:{'Content-Type':'application/json'}});
  window.__jhNote=()=>DATA?('cloud data from '+new Date(DATA.meta.generated_at).toLocaleString()+' · refreshes about every 30 min'):'';
  window.fetch=async function(url,opts){
    const u=String(url);
    if(!u.startsWith('/api/')) return origFetch(url,opts);
    await ready; const m=marks();
    if(u==='/api/jobs'){ const del=new Set(JSON.parse(LS.getItem('jh_deleted_urls')||'[]')), ts=JSON.parse(LS.getItem('jh_mark_ts')||'{}');
      // a mark saved under ANY link this job has had (or its posting id) counts; the newest one wins
      const st=j=>{ let best=null,bt=-1;
        for(const k of ['j'+j.job_hash,'u'+j.direct_apply_url,'k'+(j.job_key||''),...(j.alias_keys||[])]){ let s;
          if(k[0]==='u'){ const x=k.slice(1); if(del.has(x)) s='deleted'; else if(ts[k]) s='new'; else continue; }
          else { s=m[k]; if(!s) continue; }
          const t=ts[k]||1; if(t>bt){ bt=t; best=s; } }
        return best||j.synced_status||'new'; };
      return json(DATA.jobs.map(j=>({...j,status:st(j)}))); }
    if(u==='/api/posts') return json(DATA.posts.map(p=>({...p,status:m['p'+p.post_hash]||'new'})));
    if(u==='/api/startups') return json((DATA.startups||[]).map(s=>({...s,status:m['s'+s.key]||'new'})));
    if(u==='/api/meta') return json(DATA.meta.discovery||{});
    if(u==='/api/status'){ const b=JSON.parse(opts.body);
      const ts=JSON.parse(LS.getItem('jh_mark_ts')||'{}'), now=Date.now();      // when each mark changed: the newest wins when devices sync
      const done=()=>{ LS.setItem('jh_mark_ts',JSON.stringify(ts)); if(window.__jhSyncSoon) window.__jhSyncSoon(); return json({ok:true}); };
      if(b.type==='startup'){ m['s'+b.id]=b.status; ts['s'+b.id]=now; LS.setItem('jh_marks',JSON.stringify(m)); return done(); }
      const row=(b.type==='post'?DATA.posts:DATA.jobs).find(r=>r.id===b.id);
      if(row){ const k=(b.type==='post'?'p'+row.post_hash:'j'+row.job_hash); m[k]=b.status; ts[k]=now;
        if(b.type!=='post' && row.job_key){ m['k'+row.job_key]=b.status; ts['k'+row.job_key]=now; }
        if(b.type!=='post') for(const rk of (row.role_keys||[])){ m[rk]=b.status; ts[rk]=now; }
        LS.setItem('jh_marks',JSON.stringify(m));
        if(b.type!=='post'){ const d=new Set(JSON.parse(LS.getItem('jh_deleted_urls')||'[]'));
          if(b.status==='deleted') d.add(row.direct_apply_url); else d.delete(row.direct_apply_url);
          ts['u'+row.direct_apply_url]=now; LS.setItem('jh_deleted_urls',JSON.stringify([...d])); } } return done(); }
    if(u==='/api/stats') return json({total_jobs:DATA.jobs.length,last_scan:{finished_at:DATA.meta.generated_at},scan:{running:false}});
    if(u==='/api/scan-status') return json({running:false,stage:''});
    return json({ok:true,started:false});
  };
})();
</script>
"""


def _encrypt_payload(obj: object, password: str) -> dict:
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv, iters = os.urandom(16), os.urandom(12), 250_000
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters, 32)
    ct = AESGCM(key).encrypt(iv, json.dumps(obj, ensure_ascii=False).encode("utf-8"), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "iter": iters, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def startups_for_dashboard(conn, with_status: bool = False) -> list:
    """Visible startups, newest-added first, with only the roles that pass your filters. `added` = first time we saw it."""
    rules = load_rules()
    out = []
    seen = set()
    for r in conn.execute("SELECT key, name, funded_on, data, score, status, created_at FROM startups "
                          "ORDER BY (status IN ('saved', 'contacted')) DESC, funded_on DESC, created_at DESC, score DESC LIMIT 8000"):
        d = json.loads(r["data"])
        funded_on = corrected_funding_date(d, r["funded_on"])
        if not startup_visible(d, funded_on, rules):
            continue
        roles = dict(d.get("roles") or {})
        roles["dev"] = startup_dev_roles(d, rules)
        company = _company_key(r["name"])
        openings = {posting_key(role["url"]) for role in roles["dev"]}
        identities = {("company", company)} | {("opening", key) for key in openings}
        if seen.intersection(identities):
            continue
        seen.update(identities)
        funding_match = funded_startup_fits(d)
        seed_round = d.get("seed_round") or {}
        if is_seed_round(d.get("round", "")) and funded_on >= seed_round.get("funded_on", ""):
            seed_round = {field: d.get(field, "") for field in ("amount", "round", "article")}
            seed_round["funded_on"] = funded_on
        d.update({"roles": roles, "key": r["key"], "score": r["score"], "added": r["created_at"],
                  "funded_on": funded_on, "funded_recent": funding_match and recent_funding(d, funded_on),
                  "seed_round": seed_round if funding_match else {},
                  "region_priority": startup_region_priority(d), "focus_team": 0 < startup_team_size(d) <= 35})
        product = startup_product_evidence(d)
        if product:
            d["description"] = product["description"]
            d["product_source"] = product["source"]
        if roles["dev"]:
            d["tech"] = True
        if with_status:
            d["status"] = r["status"]
        out.append(d)
    out.sort(key=lambda startup: (startup["added"], startup["score"]), reverse=True)
    return out


def jobs_for_dashboard(conn) -> list[dict]:
    """Apply current rules to stored recommendations before building local or published cards."""
    rules = load_rules()
    floor = rules["compensation"]["india_min_lpa"]
    jobs = []
    for row in conn.execute("SELECT * FROM jobs WHERE link_type!='board' ORDER BY match_score DESC, id DESC"):
        job = dict(row)
        if job["status"] == "new":
            title, company, url = job["title"], job["company"], job["direct_apply_url"]
            if not passes_hard_filters(title, company, url, "", rules)[0]:
                continue
            if not _fresh_enough(job["posted_date"], rules, job["location"]):
                continue
            if not target_job_location(job["location"], rules, job.get("remote_scope", "")):
                continue
            annual, _ = parse_salary_lpa(job["salary"])
            monthly, _ = monthly_salary_lpa(job["salary"], india=remote_scope(job["location"], "", rules) != "worldwide")
            disclosed = [value for value in (annual, monthly) if value is not None]
            if disclosed and max(disclosed) < floor:
                continue
            estimate = re.search(r"Typical SDE pay at .*?: ~(\d+(?:\.\d+)?) LPA", job["notes"] or "")
            if not disclosed and estimate and float(estimate[1]) < SALARY_FLOOR_EST:
                continue
        jobs.append(job)
    return collapse_duplicates(attach_li(conn, jobs))


_POSTING_ID = [
    (r"smartrecruiters\.com/([^/]+)/(\d{6,})", "sr"),
    (r"greenhouse\.io/([^/?&]+)/jobs/(\d+)", "gh"),
    (r"[?&]gh_jid=(\d+)", "gh"),
    (r"lever\.co/([^/]+)/([0-9a-f-]{36})", "lv"),
    (r"ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", "ab"),
    (r"([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com/.*_(R?[A-Z]*-?\d[\w-]*?)(?:/apply)?/?(?:[?#]|$)", "wd"),
    (r"([a-z0-9-]+\.(?:fa\.)?[a-z0-9.-]*oraclecloud\.com)/.*?/job/([A-Za-z0-9_-]+)", "or"),
    (r"apply\.workable\.com/([^/]+)/j/([A-Za-z0-9]+)", "wk"),
    (r"([a-z0-9-]+)\.recruitee\.com/o/([^/?#]+)", "rc"),
    (r"himalayas\.app/companies/([^/]+)/jobs/([^/?#]+)", "hm"),
    (r"([a-z0-9-]+)\.keka\.com/careers/jobdetails/(\d+)", "kk"),
    (r"/jobs/careers/(\d{10,})(?=[/?#]|$)", "zoho"),
    (r"linkedin\.com/jobs/view/(?:[^/?#]*?-)?(\d{8,})", "li"),
    (r"([a-z0-9-]+)\.eightfold\.ai/careers/job/(\d+)", "ef"),
    (r"apply\.careers\.(microsoft)\.com/careers/job/(\d+)", "ef"),
]


def posting_key(url: str) -> str:
    """One posting = one key, whatever form its link takes (user, 2026-12-11: marked jobs came back. NielsenIQ's
    job sat at /NielsenIQ/744000162730608-software-engineer AND /nielseniq/744000162730608; a mark on one form missed
    the other). The job system's own posting id, lower-cased; any other link → its normalised URL."""
    u = url or ""
    for pat, tag in _POSTING_ID:
        m = re.search(pat, u, re.I)
        if m:
            return tag + ":" + ":".join(g.lower() for g in m.groups())
    return norm_url(u).lower().rstrip("/")


_TENANT_TAGS = {"sr", "gh", "lv", "ab", "wd", "wk", "rc", "hm", "kk", "ef"}


def company_identity(company: str, url: str = "") -> str:
    """Who is hiring, independent of how a board spelled the name (user, 2026-12-12: 'Tether' and 'Tether Operations
    Limited' were two companies to us, so the same role showed twice and the cap of 2 roles per company never applied;
    'Swiftkey' was Microsoft's own careers site). The job system's tenant when the link has one, else the name without
    corporate suffixes and bracketed team names."""
    pk = posting_key(url or "")
    tag, _, rest = pk.partition(":")
    if tag in _TENANT_TAGS and ":" in rest:
        return _company_key(rest.split(":")[0].replace("-", " "))
    name = re.sub(r"\([^)]*\)", " ", company or "")
    name = re.sub(r"\b(?:operations|holdings?|international|enterprises?|ventures)\b", " ", name, flags=re.I)
    return _company_key(name)


def role_title_key(title: str) -> str:
    """The role's name without where / how it is worked: 'Fullstack Engineer - AgenticOps (100% Remote)' and
    'Fullstack Engineer - AgenticOps' are one role."""
    t = re.sub(r"[(\[][^)\]]*[)\]]", " ", (title or "").lower())
    t = re.sub(r"\b(?:100\s*%|fully|full[- ]time|remote|worldwide|anywhere|global|hybrid|on[- ]?site|wfh|work from home|"
               r"india|apac|emea|contract)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def jd_signature(jd: str, bands: int = 10, rows: int = 5) -> str:
    """A fingerprint of the JD's wording (min-hash bands over 5-word runs), stored per job. Two postings share a band
    when their JDs are near-identical (a re-post, a copy under another link), and almost never otherwise."""
    words = re.findall(r"[a-z0-9+#]+", jd_prose(jd or "").lower())
    sh = {" ".join(words[i:i + 5]) for i in range(max(0, len(words) - 4))}
    if len(sh) < 20:
        return ""
    import hashlib
    hs = [[int.from_bytes(hashlib.blake2b(x.encode(), digest_size=8, salt=str(s).encode()).digest(), "big") for x in sh]
          for s in range(bands * rows)]
    mins = [min(h) for h in hs]
    return ",".join(hashlib.md5(",".join(map(str, mins[b * rows:(b + 1) * rows])).encode()).hexdigest()[:10] for b in range(bands))


def role_keys(j: dict) -> list[str]:
    """Mark keys for the ROLE (user, 2026-12-12: 'Tether… I deleted it before too. Still it came' — the same job came
    back under a new link). Same hiring company + same role name + near-identical JD = the same role, so a Delete or
    Applied mark on any copy covers every copy, now and in later scans."""
    sig = j.get("jd_sig") or ""
    co, tk = company_identity(j.get("company") or "", j.get("direct_apply_url") or ""), role_title_key(j.get("title") or "")
    if not (sig and co and tk):
        return []
    return ["r" + make_hash(f"{co}|{tk}|{i}:{b}") for i, b in enumerate(sig.split(","))]


def _alias_keys(j: dict) -> list[str]:
    """Every key a mark on this job could have been saved under: each link it has ever had (current, earlier, the
    board link, the other links of a merged card), as the browser's link key, id key and posting key."""
    urls = [j.get("direct_apply_url") or "", j.get("board_url") or ""] + [a.get("url") or "" for a in j.get("also") or []]
    try:
        urls += json.loads(j.get("prev_urls") or "[]")
    except Exception:
        pass
    keys: list[str] = []
    for u in urls:
        if not u:
            continue
        for k in ("u" + u, "j" + make_hash(norm_url(u)), "k" + posting_key(u)):
            if k not in keys:
                keys.append(k)
    for k in list(j.get("role_keys") or role_keys(j)) + [k for a in j.get("also") or [] for k in a.get("role_keys") or []]:
        if k not in keys:
            keys.append(k)
    return keys


def synced_marks() -> dict:
    """Your Applied / Saved / Deleted marks from every device (sync/state.json on the compose branch, encrypted with
    COMPOSE_KEY). {} when the key / token isn't available."""
    import base64
    key, repo, tok = _inbox_env()
    if not (key and repo and tok):
        return {}
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/{SYNC_PATH}?ref=compose",
                                     headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw+json",
                                              "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
        return dict(_sync_open(_decrypt_payload(json.loads(raw), key)).get("m") or {})
    except Exception as exc:
        print(f"[marks] synced marks unreadable: {type(exc).__name__}")
        return {}


def apply_marks(jobs: list[dict], marks: dict) -> int:
    """Attach the newest mark found under any of a job's keys (`synced_status`), so a job you marked stays marked on
    every device and after its link changes. Returns how many jobs carry a mark."""
    n = 0
    marks = dict(marks or {})
    try:                                  # role marks remembered from earlier scans (the marked copy may be gone now)
        for k, v in json.loads(_kv_get("role_marks") or "{}").items():
            if k not in marks or (marks[k][1] if len(marks[k]) > 1 else 1) < v[1]:
                marks[k] = v
    except Exception:
        pass
    for j in jobs:
        j["job_key"] = posting_key(j.get("direct_apply_url") or "")
        j["role_keys"] = role_keys(j)
        j["alias_keys"] = _alias_keys(j)
        best, bt = None, -1
        for k in j["alias_keys"]:
            v = marks.get(k)
            if not v:
                continue
            s, t = v[0], v[1] if len(v) > 1 else 1
            if k[0] == "u":
                s = "deleted" if s == "deleted" else "new"
            if t > bt:
                best, bt = s, t
        if best:
            j["synced_status"] = best
            j["_mark_ts"] = bt
            n += best != "new"
    # a mark on any copy of a role covers every copy: remember it per role, and apply it to the copies in this list
    remembered = {}
    try:
        remembered = json.loads(_kv_get("role_marks") or "{}")
    except Exception:
        pass
    for j in jobs:
        if j.get("synced_status") in ("deleted", "applied"):
            for k in j["role_keys"]:
                if k not in remembered or remembered[k][1] < j["_mark_ts"]:
                    remembered[k] = [j["synced_status"], j["_mark_ts"]]
    for j in jobs:
        hit = max((remembered[k] for k in j["role_keys"] if k in remembered), key=lambda v: v[1], default=None)
        if hit and hit[1] > j.get("_mark_ts", -1):
            n += not j.get("synced_status") or j["synced_status"] == "new"
            j["synced_status"], j["_mark_ts"] = hit[0], hit[1]
    for j in jobs:
        j.pop("_mark_ts", None)
    try:
        _kv_set("role_marks", json.dumps(remembered))
    except Exception:
        pass
    return n


_DELETED_KEYS: set = set()     # every mark key (link / posting id / role) you deleted — loaded at the start of each scan
_ROLE_KEY = re.compile(r"^r[0-9a-f]{24}$")


def remember_deleted_roles(conn: sqlite3.Connection, marks: dict | None = None) -> dict:
    """Make your Delete / Applied marks part of the DATABASE, not just of the page (user, 2026-12-15: the two Tether roles
    'keep coming back after I delete them').

    Root cause, found in the live data: Tether keeps ~20 copies of one role open at the same time (11 Frontend Desktop
    Engineer, one per country; 9 Fullstack Engineer - AgenticOps) — each with its own link and an identical JD. A Delete
    covered only the one copy on screen, so the scan showed the next copy. The role-level memory that was meant to stop
    this was written when the dashboard was BUILT — after the database had already been published — so it was lost
    every run. This runs at the start of the scan instead (before the database is published):
      · a mark on any copy of a role is remembered for the whole role (kv `role_marks`, published with the database);
      · stored copies of a deleted role are removed, and no scan can add another copy (insert_job checks the keys);
      · an older mark that only knows its link is widened to its role while the row still exists;
      · a newer Restore (any non-deleted mark) lifts the memory again.
    Returns {'roles': n, 'removed': n, 'keys': n}."""
    global _DELETED_KEYS
    merged: dict = {}
    try:
        merged.update(json.loads(_kv_get("role_marks") or "{}"))
    except Exception:
        pass
    for k, v in dict(marks if marks is not None else synced_marks()).items():
        t = v[1] if len(v) > 1 else 1
        if k not in merged or merged[k][1] < t:
            merged[k] = [v[0], t]
    rows = [dict(r) for r in conn.execute("SELECT * FROM jobs")]
    hit: list = []                                         # (row, newest mark) for rows a mark reaches by any key
    for j in rows:
        j["role_keys"] = role_keys(j)
        best, bt = None, -1
        for k in _alias_keys(j):
            v = merged.get(k)
            if not v:
                continue
            s, t = v[0], v[1] if len(v) > 1 else 1
            if k[0] == "u":
                s = "deleted" if s == "deleted" else "new"
            if t > bt:
                best, bt = s, t
        if best:
            hit.append((j, best, bt))
    for j, best, bt in hit:                                # widen link-only marks to the whole role (or lift them on Restore)
        for rk in j["role_keys"]:
            if best in ("deleted", "applied"):
                if rk not in merged or merged[rk][1] < bt:
                    merged[rk] = [best, bt]
            elif rk in merged and merged[rk][1] < bt:
                merged[rk] = ["new", bt]
    removed = 0
    for j, best, bt in hit:
        if best == "deleted" and j.get("status") not in ("saved", "applied"):
            conn.execute("DELETE FROM jobs WHERE id=?", (j["id"],))
            conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (norm_url(j["direct_apply_url"]), now_utc()))
            removed += 1
    # a copy that no mark names yet but whose role a mark covers (the role key matched, the link did not)
    for j in rows:
        if any(h[0]["id"] == j["id"] for h in hit):
            continue
        v = max((merged[k] for k in j["role_keys"] if k in merged), key=lambda x: x[1], default=None)
        if v and v[0] == "deleted" and j.get("status") not in ("saved", "applied"):
            conn.execute("DELETE FROM jobs WHERE id=?", (j["id"],))
            conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (norm_url(j["direct_apply_url"]), now_utc()))
            removed += 1
    conn.commit()
    roles = {k: v for k, v in merged.items() if _ROLE_KEY.match(k) and v[0] in ("deleted", "applied")}
    _kv_set("role_marks", json.dumps(roles))
    _DELETED_KEYS = {k for k, v in merged.items() if v[0] == "deleted" and (k[0] in "ujkr")}
    return {"roles": len({k for k, v in roles.items() if v[0] == "deleted"}), "removed": removed, "keys": len(_DELETED_KEYS)}


def export_static(outdir: str) -> bool:
    """Write index.html + data.enc.json (+ vercel.json / robots.txt) to `outdir`."""
    password = os.environ.get("DASH_PASSWORD", "")      # empty → open (unencrypted) dashboard
    conn = get_db()
    jobs = jobs_for_dashboard(conn)
    posts = [dict(r) for r in conn.execute("SELECT * FROM posts ORDER BY id DESC")]
    for p in posts:                                   # hiring posts open to India-based remote people → also on the Remote tab
        p["remote_scope"] = post_scope(f"{p.get('location', '')}\n{p.get('post_text', '')}")
        p["pay_usd"] = "stated" if usd_stated("", p.get("post_text", "")) else ""
    startups = startups_for_dashboard(conn)
    last = conn.execute("SELECT finished_at FROM scan_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    meta = {"generated_at": now_utc(), "last_scan": (last["finished_at"] if last else ""), "jobs": len(jobs), "posts": len(posts),
            "discovery": discovery_meta()}
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    marked = apply_marks(jobs, synced_marks())
    if marked:
        print(f"[marks] {marked} jobs carry your synced Applied / Saved / Deleted mark")
    payload = {"jobs": jobs, "posts": posts, "startups": startups, "meta": meta}
    html = DASHBOARD_HTML.replace("<script>\n", (_STATIC_SHIM if password else _STATIC_SHIM_OPEN) + "<script>\n", 1)
    (out / "index.html").write_text(html, encoding="utf-8")
    if password:
        (out / "data.enc.json").write_text(json.dumps(_encrypt_payload(payload, password)), encoding="utf-8")
    else:
        (out / "data.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (out / "vercel.json").write_text(json.dumps({"headers": [{"source": "/(.*)", "headers": [
        {"key": "X-Robots-Tag", "value": "noindex, nofollow"}, {"key": "Cache-Control", "value": "no-cache"}]}]}), encoding="utf-8")
    print(f"[export] {len(jobs)} jobs + {len(posts)} posts ({'encrypted' if password else 'open'}) → {out}")
    return True


# ═══════════════════════════════════════════════════════════════════════════
#  MAIN SCAN ORCHESTRATOR
# ═══════════════════════════════════════════════════════════════════════════

_SCAN_LOCK = threading.Lock()
SCAN_STATE: dict = {"running": False, "stage": "", "started": None, "summary": None}
MAX_VERIFY_PER_SCAN = int(os.environ.get("MAX_VERIFY_PER_SCAN", "400"))
REMOTE_VERIFY_EXTRA = int(os.environ.get("REMOTE_VERIFY_EXTRA", "250"))   # remote candidates are scarce: never left waiting
SCAN_MODE = os.environ.get("SCAN_MODE", "full").lower()      # "light" = job APIs only (fast); "full" = + LinkedIn, careers pages, Apify
REJECT_RECHECK_DAYS = 3
_TEMP_REJECT = re.compile(r"unreadable|rate limit|could not be verified|board-only|no company link|timed? ?out|company cap|"
                          r"company pays|company posting|not found \(board|unreachable|held until", re.I)


def _recheck_after(reason: str) -> float:
    """Days before a rejected URL is read again: temporary reasons soon, rule decisions (experience, stack,
    location, seniority …) after a month — they don't change; a rules change clears the table anyway."""
    if "unreadable" in reason:
        return 0.5
    return REJECT_RECHECK_DAYS if _TEMP_REJECT.search(reason) else 30


def _stage(msg: str) -> None:
    SCAN_STATE["stage"] = msg
    print(f"[stage] {msg}")


def _collect_manual(urls: list[str], rules: dict) -> list[dict]:
    out: list[dict] = []
    for base_url in urls:
        links = [base_url]
        if not looks_like_job_page(base_url) and not is_aggregator(base_url):
            links = [l for l in fc_map(base_url, limit=80) if looks_like_job_page(l)][:40] or [base_url]
        elif is_aggregator(base_url) and looks_like_listing(base_url):
            sc = fc_scrape(base_url)
            links = [u for _, u in md_links((sc.get("markdown") or "") if isinstance(sc, dict) else "")
                     if not looks_like_listing(u) and _netloc(u) == _netloc(base_url)][:60] or [base_url]
        for link in links:
            out.append(_job(company_from_url(link), "Software Engineer", link, f"manual:{base_url[:35]}",
                            rules, need_fetch=True, title_from_page=True, reason="Manual scan"))
    return out


def run_full_scan(custom_urls: list[str] | None = None) -> dict:
    if not _SCAN_LOCK.acquire(blocking=False):
        conn = get_db()
        total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        conn.close()
        print("[scan] already running — skipped")
        return {"jobs_added": 0, "duplicates_skipped": 0, "posts_added": 0,
                "total_jobs_in_db": total, "busy": True}
    SCAN_STATE.update(running=True, started=now_utc(), summary=None, stage="starting")
    try:
        summary = _run_full_scan(custom_urls)
        SCAN_STATE["summary"] = summary
        return summary
    except Exception as exc:
        SCAN_STATE["summary"] = {"error": str(exc)}
        raise
    finally:
        SCAN_STATE.update(running=False, stage="")
        _SCAN_LOCK.release()


def start_scan_async(custom_urls: list[str] | None = None) -> bool:
    if SCAN_STATE["running"]:
        return False
    threading.Thread(target=lambda: run_full_scan(custom_urls), daemon=True).start()
    time.sleep(0.3)
    return True


def _interleave(jobs: list[dict]) -> list[dict]:
    """Round-robin across sources so one huge board can't starve the others under the per-scan cap."""
    buckets: dict[str, list[dict]] = {}
    for j in jobs:
        buckets.setdefault(j.get("discovery_source", "").split(":")[0], []).append(j)
    out: list[dict] = []
    lists = list(buckets.values())
    for i in range(max((len(b) for b in lists), default=0)):
        for b in lists:
            if i < len(b):
                out.append(b[i])
    return out


def _run_full_scan(custom_urls: list[str] | None) -> dict:
    _SCRAPE_BUDGET["left"] = int(os.environ.get("SCRAPE_BUDGET", "80"))
    rules = load_rules()
    conn = get_db()
    try:                                                   # your Deletes become part of the database BEFORE it is published
        mem = remember_deleted_roles(conn)
        print(f"[marks] deleted-role memory: {mem['keys']} keys · {mem['removed']} stored copies removed")
    except Exception as exc:
        print(f"[marks] deleted-role memory failed: {type(exc).__name__}: {exc}")
    if _kv_get("pay_fix") != "v1":                     # undo pay judgements made on too-generic company names
        for tok in ("imc", "safe", "plane", "agency", "diagrid", "truveta", "xometry", "broccoli", "tether", "tru"):
            conn.execute("DELETE FROM kv WHERE k=?", ("sal:" + tok,))
            conn.execute("DELETE FROM seen_jobs WHERE url LIKE ?", (f"%/{tok}/%",))
            conn.execute("DELETE FROM seen_jobs WHERE url LIKE ?", (f"%/{tok}-%",))
        conn.commit()
        _kv_set("pay_fix", "v1")
    if _kv_get("rules_version") != "2026-11-25-py-java":    # stack / experience rules changed → re-judge URLs rejected under the old rules
        conn.execute("DELETE FROM rejected_urls")
        conn.commit()
        _kv_set("rules_version", "2026-11-25-py-java")
    if _kv_get("li_resolve_retry") != "v1":                 # new LinkedIn → career-page resolver: retry the 'no company link' rejects
        conn.execute("DELETE FROM rejected_urls WHERE reason LIKE 'board-only%' OR (url LIKE '%linkedin.com/jobs%' AND reason LIKE 'opening date%')")
        conn.commit()
        _kv_set("li_resolve_retry", "v1")
    if _kv_get("reject_fix3") != "2026-12-04-himalayas":   # company-posted Himalayas roles are now kept: read them again
        conn.execute("DELETE FROM rejected_urls WHERE url LIKE '%himalayas.app%' AND "
                     "(reason LIKE 'board-only%' OR reason LIKE 'opening date could not%')")
        conn.commit()
        _kv_set("reject_fix3", "2026-12-04-himalayas")
    if _kv_get("manual_reject") != "v1":                   # checked by hand (2026-12-05): salary on the listing, scam risk
        for pat, why in (("%wellfound.com/jobs/4943180%", "Salary ₹8–11L < 15 LPA (stated on the listing)"),
                         ("%allowfi.com/careers%", "Excluded company: AllowFi (paid 'review' on live swap app — wallet-drain risk)")):
            for (u,) in conn.execute("SELECT direct_apply_url FROM jobs WHERE direct_apply_url LIKE ?", (pat,)).fetchall():
                conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)", (norm_url(u), why, now_utc()))
            conn.execute("DELETE FROM jobs WHERE direct_apply_url LIKE ? AND status NOT IN ('applied','saved')", (pat,))
        conn.commit()
        _kv_set("manual_reject", "v1")
    if _kv_get("board_purge_fix") != "v2":                 # company-hosted board pages were wiped at start-up (bug, 2026-12-04)
        conn.execute("DELETE FROM seen_jobs WHERE (url LIKE 'https://jobs.workable.com/view/%' OR url LIKE 'https://himalayas.app/companies/%') "
                     "AND first_seen >= '2026-12-04' AND url NOT IN (SELECT direct_apply_url FROM jobs WHERE direct_apply_url IS NOT NULL)")
        conn.commit()
        _kv_set("board_purge_fix", "v2")
        _kv_set("curated_judged", "[]")
    if _kv_get("reject_fix4") != "2026-12-04-senior-world":  # worldwide Senior roles with no stated years are now shown
        conn.execute("DELETE FROM rejected_urls WHERE reason LIKE 'Senior title and the JD states no years%' "
                     "OR reason LIKE 'Senior role in JD body%' OR reason LIKE 'board-only%' OR reason LIKE 'location%'")
        conn.commit()
        _kv_set("reject_fix4", "2026-12-04-senior-world")
    if _kv_get("loc_fix_ist") != "2026-12-08":           # "ist" (India time) matched Istanbul / District: drop those rows once
        bad = [r["id"] for r in conn.execute("SELECT id, location FROM jobs") if not location_ok(r["location"] or "", rules)[0]]
        if bad:
            conn.executemany("DELETE FROM jobs WHERE id=?", [(i,) for i in bad])
            print(f"[fix] removed {len(bad)} stored jobs outside India (location rule fix)")
        conn.commit()
        _kv_set("loc_fix_ist", "2026-12-08")
    if _kv_get("reject_fix6") != "2026-12-06-fullstack-ai":   # full-stack / backend AI roles are yours after all
        conn.execute("DELETE FROM rejected_urls WHERE reason LIKE 'AI / ML%' OR reason LIKE 'AI-engineering stack%'")
        conn.commit()
        _kv_set("reject_fix6", "2026-12-06-fullstack-ai")
    if _kv_get("reject_fix5") != "2026-12-05-python":     # Python / FastAPI now count as your stack; Zoho pages now readable
        conn.execute("DELETE FROM rejected_urls WHERE reason LIKE 'No JS / TS stack%' OR reason LIKE 'JD built on a stack outside yours%' "
                     "OR reason LIKE 'stack outside yours%' OR reason LIKE 'Framework outside your stack%' "
                     "OR reason LIKE 'opening date could not%' OR url LIKE '%/jobs/Careers/%'")
        conn.commit()
        _kv_set("reject_fix5", "2026-12-05-python")
    if _kv_get("reject_fix2") != "2026-12-02-remote":     # remote / title / senior / Java rules fixed today: judge again
        conn.execute("DELETE FROM rejected_urls")
        conn.commit()
        _kv_set("reject_fix2", "2026-12-02-remote")
    if _kv_get("reject_fix") != "2026-11-27":            # rules fixed today: give these rejections a fresh read
        conn.execute("DELETE FROM rejected_urls WHERE reason LIKE 'Senior role in JD body%' OR reason LIKE 'JD restricts hiring%' "
                     "OR reason LIKE 'JD built on a stack outside yours%' OR reason LIKE 'opening date could not%' "
                     "OR reason LIKE 'board-only%' OR reason LIKE 'company pays%'")
        conn.commit()
        _kv_set("reject_fix", "2026-11-27")
    if _kv_get("token_pack") != _TOKEN_PACK_VERSION and _TOKEN_PACK.exists():   # ~98k public company boards (data/)
        try:
            import_token_pack(conn)
            _kv_set("token_pack", _TOKEN_PACK_VERSION)
        except Exception as exc:
            print(f"  [token-pack ✗] {exc}")
    cur = conn.execute("INSERT INTO scan_runs (started_at) VALUES (?)", (now_utc(),))
    run_id = cur.lastrowid
    conn.commit()
    per_source: dict[str, int] = {}
    _lesson_fails = self_check(rules)               # every mistake the user reported is re-tested before each scan
    _kv_set("self_check", json.dumps({"at": now_utc(), "failures": _lesson_fails}))
    print(f"[self-check] lessons.json: {'all pass' if not _lesson_fails else str(len(_lesson_fails)) + ' FAILING'}")
    for f in _lesson_fails:
        print(f"  [self-check ✗] {f}")

    # 1. gather candidates ------------------------------------------------------
    if custom_urls:
        _stage("manual URL scan")
        candidates = _collect_manual(custom_urls, rules)
    else:
        collectors = [
            collect_ats_boards,          # Greenhouse / Lever / Ashby (direct, full JD in API)
            collect_workday,             # Workday career sites (public JSON API, full JD)
            collect_huntyourtribe, collect_urbanodx, collect_jsguru,
            collect_remoteok, collect_remotive, collect_himalayas, collect_jobicy, collect_weworkremotely, collect_web3,
            collect_shared_sheets,       # shared Google Sheets of openings → company's own posting
            collect_dover,               # jobs.dover.com: seed–Series B startups, Dover is their own hiring system
            collect_iloveresume,         # iloveresume.tech: last-day roles from ~520 company job systems (direct links)
            collect_curated,             # curated_roles.json: roles found by research (direct links)
            collect_linkedin_jobs,       # LinkedIn search → the company's own careers page (light: last 24 h only)
            collect_enterprise_ats,      # Oracle HCM / Eightfold / Phenom / SuccessFactors (big companies)
            collect_multi_company,       # Remote Rocketship India, Google Careers (+ Getro VC boards, Workable search on full scans)
        ]
        if SCAN_MODE == "full":
            collectors += [
                collect_company_careers,     # grows the ATS board list + finds roles on career pages (browser)
                collect_matcha, collect_hn_jobs, collect_working_nomads, collect_arbeitnow,
                collect_firecrawl_global, collect_career_pages,
            ]

        def run_collector(fn):
            try:
                return fn.__name__, fn(rules)
            except Exception as exc:
                print(f"  [!] {fn.__name__} failed: {exc}")
                return fn.__name__, []

        _stage(f"collecting from {len(collectors)} sources")
        candidates = []
        with ThreadPoolExecutor(5) as ex:
            for name, found in ex.map(run_collector, collectors):
                per_source[name.replace("collect_", "")] = len(found)
                candidates.extend(found)

    # 2. drop what we've already seen / recently rejected -----------------------
    fresh: list[dict] = []
    seen_now: set[str] = set()
    skipped_seen = 0
    for j in candidates:
        nu = norm_url(j["direct_apply_url"])
        if nu in seen_now:
            continue
        seen_now.add(nu)
        if conn.execute("SELECT 1 FROM seen_jobs WHERE url=?", (nu,)).fetchone():
            skipped_seen += 1
            continue
        rj = conn.execute("SELECT at, reason FROM rejected_urls WHERE url=?", (nu,)).fetchone()
        if rj and (days_ago(rj["at"]) or 0) < _recheck_after(rj["reason"] or ""):
            continue
        j["_nu"] = nu
        j["_recheck"] = bool(rj)
        fresh.append(j)
    try:
        for j in candidates:
            if not str(j.get("discovery_source", "")).startswith("ats:") and j.get("company") and len(j["company"]) > 2:
                _disc_add(conn, j["company"], "", "jobboards", {})
        conn.commit()
    except Exception as exc:
        print(f"  [!] job-board companies not recorded: {exc}")
    # free pre-screen: rows that already carry their full JD (Lever / Ashby / Workable / Himalayas …) are judged now,
    # so the per-scan JD-reading budget isn't spent on "Senior, 5+ years" or wrong-stack roles
    screened, pre_rej, pre_why = [], [], {}
    for j in fresh:
        jd0 = j.get("jd_text") or ""
        if len(jd0) >= 800:
            ok0, why0, _ = analyze_jd(j["title"], j.get("company", ""), jd0, rules, j.get("location", ""), j.get("salary", ""),
                                      j["direct_apply_url"])
            if not ok0:
                pre_why[why0] = pre_why.get(why0, 0) + 1
                pre_rej.append((j["_nu"], why0[:200], now_utc()))
                continue
        screened.append(j)
    if pre_rej:
        conn.executemany("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)", pre_rej)
        conn.commit()
        print(f"[verify] pre-screened out {len(pre_rej)} roles from their JD text (no page read needed)")
    fresh = screened
    # remote roles India can take are scarce: read them first (user, 2026-12-02)
    _remote_first = lambda j: bool(_LOC_OPEN.search(j.get("location", "") or "") or
                                   re.search(r"remote|anywhere", j.get("location", "") or "", re.I) or
                                   str(j.get("discovery_source", "")).split(":")[0] in ("himalayas", "weworkremotely", "remoteok", "remotive",
                                                                                         "jobicy", "workingnomads", "hn_jobs"))
    remote_q = _interleave([j for j in fresh if _remote_first(j)])[:REMOTE_VERIFY_EXTRA]     # read on top of the budget
    rest_q = (_interleave([j for j in fresh if not j["_recheck"] and not _remote_first(j)])
              + _interleave([j for j in fresh if j["_recheck"] and not _remote_first(j)]))
    if len(rest_q) > MAX_VERIFY_PER_SCAN:
        print(f"[verify] capping {len(rest_q)} → {MAX_VERIFY_PER_SCAN} this scan (rest next scan) + {len(remote_q)} remote roles read in full")
        rest_q = rest_q[:MAX_VERIFY_PER_SCAN]
    fresh = remote_q + rest_q

    # 3. open every job, check it's active, read the FULL JD, apply every rule ---
    _stage(f"opening {len(fresh)} job pages & reading full JDs")
    accepted: list[dict] = []
    rejects: dict[str, int] = dict(pre_why)
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda j: (j, *verify_candidate(j, rules)), fresh))
    for j, ok_job, reason in results:
        if ok_job:
            accepted.append(ok_job)
        else:
            key = re.sub(r"\d+", "N", reason)[:60]
            rejects[key] = rejects.get(key, 0) + 1
            conn.execute("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)",
                         (j["_nu"], reason[:200], now_utc()))
    conn.commit()
    for j in accepted:
        register_board(conn, j["direct_apply_url"], j.get("discovery_source", ""))
        register_workday(conn, j["direct_apply_url"], j.get("discovery_source", ""))
    accepted = collapse_same_day(accepted)

    # 4. save ------------------------------------------------------------------
    _stage(f"saving {len(accepted)} jobs")
    jobs_added = 0
    dupes = skipped_seen
    contact_searches = 0
    by_type = {"direct": 0, "board": 0, "email": 0}
    # warm the company-website contact cache in parallel (time-boxed) so saving isn't one slow lookup per company
    _stage(f"looking up contacts for {len({_company_key(j['company']) for j in accepted})} companies")
    _t0 = time.time()
    with ThreadPoolExecutor(10) as ex:
        futs = [ex.submit(site_profiles, c) for c in {j["company"] for j in accepted}
                if not conn.execute("SELECT 1 FROM company_contacts WHERE company=?", (c.strip().lower(),)).fetchone()]
        for f in futs:
            try:
                f.result(timeout=max(1, 150 - (time.time() - _t0)))
            except Exception:
                pass
    _stage(f"saving {len(accepted)} jobs")
    if SERPER_API_KEY or TAVILY_API_KEY:
        conn.commit()                                  # pay lookups write to kv on their own connection
        keep, pay_rejected = [], []
        for job in accepted:
            india = not re.search(r"remote|worldwide|anywhere", job.get("location", "") or "", re.I) or "india" in (job.get("location", "") or "").lower()
            if india and not job.get("salary"):
                est = company_sde_salary(job["company"])
                if est is not None and est < SALARY_FLOOR_EST:
                    why = f"company pays ~{int(est)} LPA (below {int(SALARY_FLOOR_EST)})"
                    rejects[why] = rejects.get(why, 0) + 1
                    pay_rejected.append((norm_url(job["direct_apply_url"]), why, now_utc()))   # remembered below
                    continue
                if est is not None:
                    job["notes"] = (job.get("notes", "") + f" Typical SDE pay at {job['company']}: ~{est} LPA (from search results).").strip()
            keep.append(job)
        accepted = keep
        conn.executemany("INSERT OR REPLACE INTO rejected_urls (url, reason, at) VALUES (?,?,?)", pay_rejected)  # not re-read every scan
        conn.commit()
    for job in accepted:
        try:
            company_contacts = build_contacts(conn, job["company"], use_search=contact_searches < 12)
            if fc_search_available():
                contact_searches += 1
            if job.get("li_poster"):
                lp = job["li_poster"]
                company_contacts = [{"role": "Job poster (recruiter)", "name": lp["name"], "url": lp["url"], "kind": "profile",
                                     "note": "The person who posted this exact role on LinkedIn — message them first"}] + \
                                   [c for c in company_contacts if c.get("url") != lp["url"]]
            job["contacts"] = json.dumps(company_contacts)
            alts = [u for u in job.get("_alt", []) if not is_aggregator(u)]
            if alts:
                job["notes"] = "Same role also posted at: " + " | ".join(alts[:8])
            if insert_job(conn, job):
                jobs_added += 1
                by_type[job.get("link_type", "direct")] += 1
            else:
                dupes += 1
        except Exception as exc:
            print(f"  [insert ✗] {job.get('title')} → {exc}")

    capped = enforce_company_cap(conn)
    if capped:
        print(f"[cap] removed {capped} extra roles (max {MAX_ROLES_PER_COMPANY} per company)")
        jobs_added = max(0, jobs_added - capped)

    # 5. posts (founders / recruiters / TA — never staffing feeds) --------------
    _stage("collecting hiring posts")
    post_fns = (collect_techreferrals, collect_tal_club, collect_hiring_sheet, collect_hn_hiring, collect_reddit_posts, collect_onlyhiring,
                collect_linkedin_gnews)
    if fc_search_available():                          # Firecrawl search only exists with a cloud key; without one it always returned 0
        post_fns += (collect_linkedin_posts,)
    post_fns = (collect_inbox,) + post_fns + (collect_linkedin_search, collect_jobboardpage, collect_hiringfeed, collect_li_related)
    if SCAN_MODE == "full":
        post_fns += (collect_linkedin_companies,)       # no Apify (user rule, 2026-12)
    purge_posts_once(conn)
    if _due("startups_revalidated_at", 20) or _kv_get("startups_rule") != "2026-12-07-unrelated":   # daily; and once for a new rule
        try:
            revalidate_startups(rules)
            _kv_set("startups_revalidated_at", now_utc())
            _kv_set("startups_rule", "2026-12-07-unrelated")
        except Exception as exc:
            print(f"  [!] startup re-validation failed: {exc}")
    posts_added, post_rejects = ingest_posts(conn, rules, post_fns, per_source)

    if not custom_urls and (SCAN_MODE == "discovery" or (SCAN_MODE == "full" and _due("discovery_run", 23))):
        _stage("discovery: finding new companies")
        try:
            per_source["discovery"] = run_discovery(rules).get("boards_added", 0)
        except Exception as exc:
            print(f"  [!] discovery failed: {exc}")

    if SCAN_MODE == "full" and not custom_urls:
        _stage("funded startups")
        try:
            per_source["funded_startups"] = collect_funded_startups(rules)
        except Exception as exc:
            print(f"  [!] funded startups failed: {exc}")

    # 6. keep stored jobs honest: re-open the stalest ones (closed? filter changed? direct link now resolvable?)
    _stage("re-checking stored jobs")
    try:
        if _kv_get("jobs_rejudged") != "v-2026-12-26-product-roles":
            revet_existing_jobs(rules, limit=100000, stale_hours=0)     # every stored job, once, with the new rules
            _kv_set("jobs_rejudged", "v-2026-12-26-product-roles")
        else:
            revet_existing_jobs(rules, limit=60 if SCAN_MODE == "full" else 30, stale_hours=24)
        conn.commit()
        revet_existing_posts(rules)                     # posts are re-judged with the current rules on every run
        try:
            fix_oracle_jobs()                           # real employer names, no test pods, one row per requisition
        except Exception as exc:
            print(f"  [!] Oracle job cleanup failed: {exc}")
        try:
            enrich_li_companies()                       # LinkedIn company ids → filtered recruiter / manager searches on job cards
        except Exception as exc:
            print(f"  [!] LinkedIn company lookup failed: {exc}")
        conn = get_db()
        cut = 0
        for r in conn.execute("SELECT id, experience_req, title FROM jobs WHERE status NOT IN ('applied','saved')").fetchall():
            if re.search(r"java\s*(?:/|\+|&|and)?\s*(?:react\s*)?full[\s-]?stack|java\s*fullstack|full[\s-]?stack[\s\-–(:/,]*java\b", (r["title"] or "").lower()) or \
                    re.search(r"\bgolang\b|\(\s*go\b|\bgo\s*(?:&|/|\+|,|and\b|developer|engineer|lang\b|backend)", (r["title"] or "").lower()):
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))      # Java full-stack / Go titles — never your stack
                cut += 1
                continue
            if ai_engineering_reason(r["title"] or "", ""):
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))      # AI-engineering / agentic-orchestration titles
                cut += 1
                continue
            mm = re.match(r"\s*(\d+)", r["experience_req"] or "")
            if mm and int(mm.group(1)) > rules.get("experience", {}).get("max_min_years", 3):
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                cut += 1
        for r in conn.execute("SELECT id, apply_email FROM jobs WHERE IFNULL(apply_email,'')!='' AND status NOT IN ('applied','saved')").fetchall():
            if any(bm in r["apply_email"].lower() for bm in _BAD_MAIL):
                conn.execute("DELETE FROM jobs WHERE id=?", (r["id"],))         # accessibility / help-desk address, not an apply e-mail
                cut += 1
        conn.commit()
        conn.close()
        print(f"[prune] removed {cut} stored jobs whose minimum experience is above your limit (or wrong stack / help-desk e-mail)")
        _zoho_age_check(rules)
        try:
            apply_himalayas_dates(rules)            # real posting dates read from Himalayas job pages
        except Exception as exc:
            print(f"  [!] Himalayas date check failed: {exc}")
        try:
            prune_unlisted_jobs(rules)              # still on the company's careers listing? (every 6 h per job)
        except Exception as exc:
            print(f"  [!] careers-listing check failed: {exc}")
        c3 = get_db()
        undated = c3.execute("SELECT id, direct_apply_url, discovery_source, notes FROM jobs WHERE status NOT IN ('applied','saved') "
                             "AND IFNULL(posted_date,'')='' LIMIT 200").fetchall()
        c3.close()
        tries = json.loads(_kv_get("date_tries") or "{}")
        found = [(r, posting_date(r["direct_apply_url"], "", r["discovery_source"] or "")) for r in undated]
        c3 = get_db()
        dated = dropped = 0
        maxd = rules.get("freshness", {}).get("max_age_days", 40)
        for r, d in found:
            k = str(r["id"])
            if d:
                if (days_ago(d) or 0) > maxd:
                    c3.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                    dropped += 1
                else:
                    c3.execute("UPDATE jobs SET posted_date=? WHERE id=?", (d, r["id"]))
                    dated += 1
                tries.pop(k, None)
            else:
                tries[k] = tries.get(k, 0) + 1
                if tries[k] >= 3:                         # three scans in a row with no verifiable date → drop
                    c3.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                    dropped += 1
                    tries.pop(k, None)
        c3.commit()
        c3.close()
        _kv_set("date_tries", json.dumps(tries))
        print(f"[dates] undated {len(undated)} · dated {dated} · removed {dropped} (old or unverifiable 3×)")
        if SERPER_API_KEY or TAVILY_API_KEY:                  # stored India jobs with no stated pay: check the company
            c2 = get_db()
            rows = c2.execute("SELECT id, company, location, notes FROM jobs WHERE status NOT IN ('applied','saved') "
                              "AND IFNULL(salary,'')='' AND IFNULL(notes,'') NOT LIKE '%Typical SDE pay%' AND IFNULL(notes,'') NOT LIKE '%pay: unknown%' LIMIT 300").fetchall()
            c2.close()
            decisions = []                                    # look everything up first (lookups write to kv) …
            for r in rows:
                loc = (r["location"] or "").lower()
                if re.search(r"remote|worldwide|anywhere", loc) and "india" not in loc:
                    continue
                decisions.append((r, company_sde_salary(r["company"])))
            c2 = get_db()                                     # … then write in one transaction
            low_pay = 0
            for r, est in decisions:
                if est is not None and est < SALARY_FLOOR_EST:
                    c2.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
                    low_pay += 1
                elif est is not None:
                    c2.execute("UPDATE jobs SET notes=? WHERE id=?", (((r["notes"] or "") + f" Typical SDE pay at {r['company']}: ~{est} LPA.").strip(), r["id"]))
                else:
                    c2.execute("UPDATE jobs SET notes=? WHERE id=?", (((r["notes"] or "") + " Company pay: unknown.").strip(), r["id"]))
            c2.commit()
            c2.close()
            print(f"[pay] checked {len(decisions)} · removed {low_pay} stored jobs at companies paying under {SALARY_FLOOR_EST:g} LPA")
        conn = get_db()
        conn.execute("DELETE FROM jobs WHERE link_type='board' AND status!='applied' AND IFNULL(apply_email,'')=''")
        conn.commit()
    except Exception as exc:
        print(f"  [!] re-vet failed: {exc}")
    if not custom_urls:
        try:
            _stage("verifying startup openings")
            recheck_startup_openings(rules)
        except Exception as exc:
            print(f"  [!] startup opening check failed: {exc}")

    total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    top = sorted(rejects.items(), key=lambda x: -x[1])[:8]
    conn.execute(
        "UPDATE scan_runs SET finished_at=?,jobs_added=?,duplicates_skipped=?,posts_added=?,notes=? WHERE id=?",
        (now_utc(), jobs_added, dupes, posts_added,
         json.dumps({"candidates": len(candidates), "verified": len(fresh), "sources": per_source,
                     "rejects": dict(top)})[:3000], run_id))
    conn.commit()
    conn.close()
    print(f"[source counts] {per_source}")
    print(f"[reject breakdown] {top}")
    summary = {"jobs_added": jobs_added, "direct_links": by_type["direct"], "email_apply": by_type["email"],
               "duplicates_skipped": dupes, "posts_added": posts_added, "total_jobs_in_db": total,
               "candidates": len(candidates), "jd_read": len(fresh), "sources": per_source,
               "rejected": dict(top), "post_rejects": post_rejects}
    print(f"[scan complete] {summary}")
    if SCAN_MODE == "full" and not custom_urls:
        _kv_set("last_full_scan", now_utc())          # a full scan starting < 2 h later skips its Serper searches
    return summary


# ─────────────────────────── background discovery loop ──────────────────────

# ═══════════════════════════════════════════════════════════════════════════
#  FUNDED STARTUPS  (Inc42 weekly "Funding Galore" tables → Inc42 profile → company website / ATS / LinkedIn page)
#  For every Indian startup funded in the last ~6 months: round, amount, investors, founders, website, careers page,
#  open developer roles (direct ATS links), recent LinkedIn hiring posts, and e-mails published on its own site.
# ═══════════════════════════════════════════════════════════════════════════
_INC42_FEED = "https://inc42.com/tag/funding-galore/feed/"
STARTUP_OPENING_DAYS = 60
STARTUP_FUNDING_DAYS = 60
STARTUP_ENRICH_PER_RUN = int(os.environ.get("STARTUP_ENRICH_PER_RUN", "120"))
_TECH_SECTORS = re.compile(r"ai|saas|enterprise|fintech|software|developer|deeptech|edtech|healthtech|ecommerce|logistics|"
                           r"proptech|insurtech|mobility|gaming|media|martech|hrtech|legaltech|cyber|cloud|data|b2b", re.I)
_GOOD_MAIL_LOCAL = re.compile(r"^(careers?|jobs?|hr|talent|people|hiring|recruit\w*|join\w*|work|founders?|ceo|cto|hello|contact|info|team|hi)$", re.I)


def _txt(x: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", x or ""))).strip()


def _skey(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def funding_table_date(value: str) -> str:
    value = value.strip(" *")
    for fmt in ("%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


@lru_cache(maxsize=1)
def funding_date_corrections() -> dict:
    """Source-backed repairs to dates that older scans replaced with a weekly report's date."""
    path = BASE_DIR / "data" / "startup_funding_date_corrections.json"
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    return {(row["name"], row["article"], row["stored"]): row["source_date"] for row in rows}


def corrected_funding_date(startup: dict, funded_on: str) -> str:
    key = (startup.get("name"), startup.get("article"), funded_on)
    return funding_date_corrections().get(key, funded_on)


def recent_funding(d: dict, funded_on: str, max_days: int = 183) -> bool:
    age = days_ago(funded_on)
    return bool(d.get("article") and age is not None and 0 <= age <= max_days)


def is_seed_round(label: str) -> bool:
    return bool(re.fullmatch(r"(?:pre[ -]?|late[ -])?seed(?:\+|[ -](?:round|extension|bridge|funding))?\**",
                             (label or "").strip(), re.I))


def startup_region_priority(startup: dict) -> int:
    """Target cities, India, then explicitly known overseas locations."""
    where = f"{startup.get('hq', '')} {startup.get('country', '')}"
    if re.search(r"\b(?:bengaluru|bangalore|hyderabad|secunderabad|pune)\b", where, re.I):
        return 0
    if startup.get("source") == "Inc42 Funding Galore" or re.search(r"\bindia\b", where, re.I):
        return 1
    return 2 if startup.get("country") else 3


def startup_team_size(startup: dict) -> int:
    size = startup.get("size") or {}
    bracket = re.fullmatch(r"(\d[\d,]*)\s*[-–]\s*(\d[\d,]*)\s*(?:people|employees)?", size.get("range") or "", re.I)
    if bracket:
        return int(bracket[2].replace(",", ""))
    value = size.get("count")
    return value if isinstance(value, int) and value > 0 else 0


def startup_opening_is_fresh(posted: str) -> bool:
    age = days_ago(posted)
    return age is not None and 0 <= age <= STARTUP_OPENING_DAYS


def _inc42_funding_rows(max_days: int = 183, *, rescan: bool = False) -> list[dict]:
    """Every startup row from the weekly Funding Galore tables of the last `max_days`."""
    seen_articles = set(json.loads(_kv_get("inc42_articles") or "[]"))
    rows: list[dict] = []
    new_articles: list[str] = []
    checked = set()
    for page in (1, 2):
        x = http_get_text(_INC42_FEED + (f"?paged={page}" if page > 1 else ""), 25, quiet=True)
        for link, pub in re.findall(r"<item>.*?<link>(.*?)</link>.*?<pubDate>(.*?)</pubDate>", x or "", re.S):
            link = link.strip()
            try:
                d = email.utils.parsedate_to_datetime(pub.strip()).date()
            except (TypeError, ValueError):
                continue
            age = days_ago(d.isoformat())
            if age is None or age > max_days or link in checked or (link in seen_articles and not rescan):
                continue
            checked.add(link)
            art = http_get_text(link, 30, quiet=True)
            if not art or "<table" not in art:
                continue
            table = art[art.find("<table"): art.find("</table>") + 8]
            parsed_report = False
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
                c = [_txt(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
                if len(c) < 7 or not c[1] or c[1].lower() == "name":
                    continue
                fd = funding_table_date(c[0])
                if not fd:
                    continue
                parsed_report = True
                age = days_ago(fd)
                if age is None or not 0 <= age <= max_days:
                    continue
                dash = lambda v: "" if v in ("–", "-", "") else v
                rows.append({"name": c[1], "funded_on": fd, "sector": c[2], "subsector": c[3], "model": c[4], "country": "India",
                             "amount": c[5].replace("*", "").strip(), "round": dash(c[6]), "investors": dash(c[7] if len(c) > 7 else ""),
                             "lead": dash(c[8] if len(c) > 8 else ""), "article": link, "source": "Inc42 Funding Galore"})
            if parsed_report:
                new_articles.append(link)
            time.sleep(0.6)
    if new_articles:
        _kv_set("inc42_articles", json.dumps(sorted(seen_articles | set(new_articles))))
    print(f"[startups] {len(new_articles)} weekly funding reports read → {len(rows)} funding entries")
    return rows


def _inc42_profile(name: str) -> dict:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    url = f"https://inc42.com/company/{slug}/"
    h = http_get_text(url, 25, quiet=True)
    if not h or "Funding, Revenue" not in h:
        return {}
    vals = dict(re.findall(r'"label":"([^"]+)","value":"([^"]{1,400})"', h))
    web = [w.replace("\\/", "/") for w in re.findall(r'"(?:website|websiteUrl|companyWebsite|url)":"(https?:[^"]+)"', h) if "inc42" not in w]
    li = [x for x in re.findall(r'linkedin\.com/company/([^"/\\?]+)', h) if x.lower() != "inc42"]
    desc = re.search(r'"description":"(Founded in[^"]{0,500})"', h)
    return {"inc42": url, "founders": [f.strip() for f in vals.get("Founders", "").split(",") if f.strip()],
            "hq": vals.get("Headquarters", ""), "founded": vals.get("Founding Year", ""),
            "website": web[0] if web else "", "linkedin": f"https://www.linkedin.com/company/{li[0]}" if li else "",
            "li_slug": li[0] if li else "", "description": desc.group(1).replace("\\u0026", "&") if desc else ""}


def _site_contacts(website: str, founders: list[str]) -> dict:
    """E-mails, careers page and LinkedIn profiles published on the startup's own website (nothing guessed)."""
    base = website if website.startswith("http") else "https://" + website
    base = base.rstrip("/")
    dom = _netloc(base)
    stem = dom.split(".")[0] if dom else ""
    pages: dict[str, str] = {}
    for path in ("", "/careers", "/jobs", "/contact", "/contact-us", "/about", "/about-us", "/team"):
        h = http_get_text(base + path, 10, quiet=True)
        if h and len(h) > 500:
            pages[base + path] = h
    emails: dict[str, str] = {}
    careers, profiles = "", []
    fnames = [f.lower().split() for f in founders]
    for page_url, h in pages.items():
        for e in _EMAIL_RE.findall(h):
            e = e.lower().rstrip(".")
            local, _, edom = e.partition("@")
            if (stem and stem in edom) and not any(b in e for b in _BAD_MAIL) and not e.endswith((".png", ".jpg", ".svg", ".webp")):
                emails.setdefault(e, "hiring" if re.match(r"careers?|jobs?|hr|talent|people|hiring|recruit|join", local) else
                                     "founder" if re.match(r"founders?|ceo|cto", local) else
                                     "general" if _GOOD_MAIL_LOCAL.match(local) else "person")
        for href, txt in re.findall(r'<a\b[^>]*?href="([^"#]+)"[^>]*>(.*?)</a>', h, re.S | re.I):
            u = urllib.parse.urljoin(page_url, htmllib.unescape(href))
            t = _txt(txt)
            if not careers and (ats_board_from_url(u) or workday_board_from_url(u) or
                                re.search(r"careers?|jobs|join us|we.?re hiring|open (?:roles|positions)", t + " " + u, re.I)) \
                    and u.startswith("http") and not is_aggregator(u):
                careers = u
        for m in _LI_PROFILE.finditer(h):
            url = m.group(1).rstrip("/")
            slugtxt = url.rsplit("/", 1)[-1].replace("-", " ").lower()
            anchor = _txt(m.group(2)).lower()
            who = next((" ".join(f).title() for f in fnames if f and (f[0] in slugtxt or f[0] in anchor) and (f[-1] in slugtxt or f[-1] in anchor)), "")
            if url not in [p["url"] for p in profiles]:
                profiles.append({"name": who or anchor.title()[:40] or slugtxt.title(), "url": url, "role": "Founder" if who else "Team"})
    return {"emails": [{"email": e, "type": t} for e, t in emails.items()][:8], "careers": careers, "profiles": profiles[:8]}


# Startup-tab roles are judged on the title alone (no JD is read), so stacks the JD check would catch later are named here.
_STARTUP_ROLE_BAD = re.compile(        # never a fit, whatever else the title says
    r"\b(?:embedded|firmware|hardware|robotics|vlsi|fpga|cad|model[- ]based|nc programmer|trainer|curriculum|tests?|testing|"
    r"qa|sdet|automation|quality|rpa|support|sales|designer|analyst|senior|sr|staff|lead|new grad|intern(?:ship)?|trainee|fresher)\b", re.I)
_STARTUP_STACK_BAD = re.compile(       # another stack named in the title — fine only if your stack is named too ("MERN & Blockchain")
    r"\b(?:php|laravel|dot ?net|\.net|c#|java|spring|salesforce|sap|abap|flutter|android|ios|swift|kotlin|golang|go|ruby|rails|"
    r"django|wordpress|magento|drupal|frappe|erpnext|unity|unreal|c\+\+|adobe|servicenow|pega|mulesoft|boomi|mainframe|cobol|"
    r"oracle|power ?bi|power ?apps|tableau|sharepoint|dynamics|blockchain|solidity|web3|elasticsearch|kibana|uipath|"
    r"netsuite|edi|zoho|databricks|snowflake|odoo)\b", re.I)
_STARTUP_STACK_OK = re.compile(r"react|node|javascript|\bjs\b|typescript|next\.?js|mern|full[\s-]?stack|front[\s-]?end", re.I)


def startup_role_ok(title: str, company: str, url: str, loc: str, rules: dict) -> bool:
    """A startup's opening counts only if it would pass the Jobs-tab filters on its title and location:
    a dev role in your stack, at most mid-level, in India / India-remote / worldwide or APAC remote."""
    if not title or not url or _STARTUP_ROLE_BAD.search(title):
        return False
    if any(posting_key(url) == posting_key(other) for other in rules.get("startup_filters", {}).get("excluded_postings", [])):
        return False
    if _STARTUP_STACK_BAD.search(title) and not _STARTUP_STACK_OK.search(title):
        return False
    m = re.search(r"\b(\d{1,2})\s*\+?\s*(?:-\s*\d+\s*)?(?:yrs?|years?)\b", title, re.I)   # "EDI Developer - 5+yrs"
    if m and int(m.group(1)) > 3:
        return False
    if not re.search(r"engineer|developer|sde|programmer|full[\s-]?stack|front[\s-]?end|back[\s-]?end|software", title, re.I):
        return False
    return _prefilter(title, company, url, loc or "", rules)


def startup_dev_roles(d: dict, rules: dict) -> list:
    """Only recommend roles recently verified on the employer's board and against the full JD."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    roles = {}
    for role in (d.get("roles") or {}).get("dev") or []:
        if role.get("verified_at", "") < cutoff:
            continue
        if not startup_role_ok(role["title"], d.get("name", ""), role["url"], role.get("location", ""), rules):
            continue
        posted = role.get("verified_posted", "")
        where = role.get("verified_location") or role.get("location", "")
        if not startup_opening_is_fresh(posted):
            continue
        if not target_job_location(where, rules, role.get("verified_scope", "")):
            continue
        roles.setdefault(posting_key(role["url"]), {**role, "location": where, "posted": posted})
    return list(roles.values())


def carry_startup_role_checks(old: dict, new: dict) -> dict:
    """Keep check results when the same posting appears unchanged in a refreshed ATS listing."""
    previous = {(r.get("url"), r.get("title"), r.get("location")): r for r in (old.get("dev") or [])}
    for role in new.get("dev") or []:
        latest = previous.get((role.get("url"), role.get("title"), role.get("location")), {})
        role.update({k: latest[k] for k in ("attempted_at", "verified_at", "verified_posted", "verified_location",
                                           "verified_scope", "verified_experience") if k in latest})
    return new


def recheck_startup_openings(rules: dict, limit: int = 32) -> int:
    """Read a bounded batch of public ATS job descriptions, oldest checks first."""
    conn = get_db()
    rows = conn.execute("SELECT key, data FROM startups").fetchall()
    conn.close()
    startups = {row["key"]: json.loads(row["data"]) for row in rows}
    opening_rules = {**rules, "freshness": {**rules.get("freshness", {}), "max_age_days": STARTUP_OPENING_DAYS,
                                            "remote_max_age_days": STARTUP_OPENING_DAYS}}
    pending = []
    due = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat()
    for key, startup in startups.items():
        name, website = startup.get("name", ""), startup.get("website", "")
        group = startup.get("roles") or {}
        board = group.get("board", "")
        if startup_employer_excluded(startup, rules) or startup_unrelated(startup) or not board_belongs(name, website, board):
            continue
        for role in group.get("dev") or []:
            if role.get("attempted_at", "") >= due:
                continue
            if startup_role_ok(role["title"], name, role["url"], role.get("location", ""), rules):
                pending.append((key, board, role))
    pending.sort(key=lambda item: item[2].get("attempted_at", ""))
    pending = pending[:limit]

    def read_board(board):
        kind, _, tenant = board.partition(":")
        if kind in ("keka", "zoho"):
            rows = keka_jobs(tenant) if kind == "keka" else zoho_jobs(tenant)
        elif kind == "ashby":
            data = http_get(f"https://api.ashbyhq.com/posting-api/job-board/{tenant}", timeout=15, quiet=True)
            rows = [{"title": row.get("title", ""), "url": row.get("jobUrl") or row.get("applyUrl", ""),
                     "location": (row.get("location") or "") + (" / Remote" if row.get("isRemote") else ""),
                     "date": (row.get("publishedAt") or "")[:10],
                     "jd": row.get("descriptionPlain") or _html_to_text(row.get("descriptionHtml") or "")}
                    for row in data["jobs"] if row.get("isListed", True)] if isinstance(data, dict) and isinstance(data.get("jobs"), list) else None
        else:
            listing = _ats_postings(kind, tenant)
            rows = ([{"title": title, "url": url, "location": loc, "date": _ATS_DATES.get(url, "")}
                     for title, url, loc in listing] if listing is not None else None)
        return board, None if rows is None else {posting_key(row["url"]): row for row in rows if row.get("url")}

    def work(item):
        key, board, role = item
        kind = board.split(":", 1)[0]
        url = role["url"]
        checked = now_utc()
        result = {"attempted_at": checked}
        active = boards[board]
        if active is None:
            return key, role, result
        identity = posting_key(url)
        current = active.get(identity)
        result.update(verified_at="", verified_posted="", verified_location="", verified_scope="")
        if not current:
            return key, role, result
        title, location = current["title"], current["location"]
        name = startups[key]["name"]
        if not startup_role_ok(title, name, url, location, rules):
            return key, role, result
        posted = current["date"]
        if posted and kind in ("ashby", "keka", "zoho"):
            _POSTED_CACHE[url] = posted
        candidate = _job(name, title, url, f"ats:{board}", rules, location=location, date=posted, jd_text=current.get("jd", ""))
        try:
            job, _ = verify_candidate(candidate, opening_rules, require_source_date=True)
        except Exception:
            return key, role, result
        if job and job["link_type"] == "direct":
            # Reject missing and ambiguous remote locations, even on ATS listings.
            where = job.get("location", "")
            if job.get("remote_scope") or (where and "remote" not in where.lower() and not _vague_remote(where)):
                dates = [date for date in (job["posted_date"], role.get("posted"), role.get("verified_posted")) if days_ago(date) is not None]
                original = min(dates, default="")
                if startup_opening_is_fresh(original):
                    result.update(verified_at=checked, verified_posted=original, verified_location=where,
                                  verified_scope=job.get("remote_scope", ""), verified_experience=job.get("experience_req", ""))
        return key, role, result

    with ThreadPoolExecutor(8) as pool:
        boards = dict(pool.map(read_board, dict.fromkeys(board for _, board, _ in pending)))
        results = list(pool.map(work, pending))
    changed = set()
    for key, role, result in results:
        role.update(result)
        startups[key]["openings_checked_at"] = result["attempted_at"]
        changed.add(key)
    conn = get_db()
    conn.executemany("UPDATE startups SET data=? WHERE key=?", [(json.dumps(startups[key]), key) for key in changed])
    conn.commit()
    conn.close()
    verified = sum(bool(result.get("verified_at")) for _, _, result in results)
    print(f"[startups] checked {len(results)} openings against the job description · {verified} passed")
    return verified


def _startup_roles(name: str, website: str, careers: str, rules: dict) -> dict:
    """Open roles straight from the startup's own ATS board (direct links), developer roles first."""
    stems = _slug_candidates(name)
    dom = _netloc(website) if website else ""
    if dom:
        stems.append(dom.split(".")[0])
    boards = []
    ab = ats_board_from_url(careers or "")
    if ab:
        boards.append(ab)
    for st in dict.fromkeys(stems):
        for kind in ("greenhouse", "lever", "ashby", "workable", "recruitee", "smartrecruiters", "bamboohr", "breezy", "keka", "zoho"):
            boards.append((kind, st))
    for kind, token in boards:
        if not board_belongs(name, website, f"{kind}:{token}"):
            continue
        posts = _ats_postings(kind, token)
        if not posts:
            continue
        dev = [{"title": t, "url": u, "location": loc, "posted": _ATS_DATES.get(u, "")} for t, u, loc in posts
               if startup_role_ok(t, name, u, loc, rules)
               and (not _ATS_DATES.get(u) or startup_opening_is_fresh(_ATS_DATES[u]))]
        conn = get_db()
        try:
            if kind in ("greenhouse", "lever", "ashby", "keka", "zoho"):
                conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)", (kind, token, "funded-startup", now_utc()))
                conn.commit()
        finally:
            conn.close()
        return {"board": f"{kind}:{token}", "total": len(posts), "dev": dev[:8]}
    return {"board": "", "total": 0, "dev": []}


def _startup_score(d: dict) -> int:
    sc = 0
    age = days_ago(d.get("funded_on", "")) or 999
    sc += 3 if age <= 30 else 2 if age <= 90 else 1 if age <= 183 else 0
    sc += 3 if d.get("roles", {}).get("dev") else (1 if d.get("roles", {}).get("total") else 0)
    sc += 2 if d.get("hiring_posts") else 0
    sc += 1 if d.get("emails") else 0
    d["tech"] = bool(_TECH_SECTORS.search(f"{d.get('sector', '')} {d.get('subsector', '')} {d.get('description', '')[:200]}")
                     or re.search(r"\btech\b", f"{d.get('sector', '')} {d.get('subsector', '')}", re.I)
                     or d.get("roles", {}).get("dev"))
    sc += 2 if d["tech"] else 0
    sc += 1 if re.search(r"seed|series a|series b|pre-series", d.get("round", ""), re.I) else 0
    n = startup_team_size(d)
    d["small"] = bool(n and n <= 50)
    d["tiny"] = bool(n and n < 30)
    sc += 2 if d["tiny"] else 1 if d["small"] else 0
    return min(sc, 10)


def _enrich_startup(d: dict, rules: dict) -> dict:
    if d.get("source") == "Inc42 Funding Galore":
        prof = _inc42_profile(d["name"])
        d.update({k: v for k, v in prof.items() if v})
    if not d.get("website"):
        found = _find_company_site(d["name"])
        if found:
            d["website"] = found[0]
    if d.get("website"):
        d.update(_site_contacts(d["website"], d.get("founders", [])))
    fresh_roles = _startup_roles(d["name"], d.get("website", ""), d.get("careers", ""), rules)
    d["roles"] = carry_startup_role_checks(d.get("roles") or {}, fresh_roles)
    d["hiring_posts"] = []
    if d.get("li_slug"):
        _li_register_company(d["li_slug"], d["name"])
        posts, _code = _li_company_page_posts(d["li_slug"])
        if d["li_slug"] in _LI_SIZE and not (d.get("size") or {}).get("source"):
            d["size"] = _LI_SIZE[d["li_slug"]]
        for p in posts or []:
            if _HIRING_RE.search(p["text"][:600]) and re.search(r"engineer|developer|sde|full[\s-]?stack|front[\s-]?end|back[\s-]?end", p["text"], re.I):
                d["hiring_posts"].append({"url": p["post_url"], "date": p["date"], "text": p["text"][:280]})
        d["hiring_posts"] = d["hiring_posts"][:3]
    # founders without a published profile → an honest one-click LinkedIn search (never a guessed URL)
    have = {p["name"].lower() for p in d.get("profiles", []) if p.get("role") == "Founder"}
    d["founder_links"] = [{"name": f, "url": next((p["url"] for p in d.get("profiles", []) if p["name"].lower() == f.lower()), ""),
                           "search": "https://www.linkedin.com/search/results/people/?keywords=" + urllib.parse.quote(f"{f} {d['name']}")}
                          for f in d.get("founders", [])]
    d["recruiter_search"] = ("https://www.linkedin.com/search/results/people/?keywords=" +
                             urllib.parse.quote(f"{d['name']} recruiter OR talent acquisition OR HR"))
    d["score"] = _startup_score(d)
    return d


def collect_funded_startups(rules: dict, *, refresh_recent: bool = False) -> int:
    history_days = STARTUP_FUNDING_DAYS if refresh_recent else 183
    rows = _inc42_funding_rows(history_days, rescan=refresh_recent)
    path = BASE_DIR / "data" / "startup_recent_rounds.json"
    sourced = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    rows += [row for row in sourced if recent_funding(row, row["funded_on"])]
    conn = get_db()
    if _kv_get("startups_enrich_version") != "2":          # Keka / Zoho Recruit added → re-check every startup once
        conn.execute("UPDATE startups SET enriched_at=''")
        conn.commit()
        _kv_set("startups_enrich_version", "2")
    for r in rows:
        k = _skey(r["name"])
        if not k:
            continue
        old = conn.execute("SELECT funded_on, data FROM startups WHERE key=?", (k,)).fetchone()
        if old is None:
            conn.execute("INSERT INTO startups (key, name, funded_on, data, created_at) VALUES (?,?,?,?,?)",
                         (k, r["name"], r["funded_on"], json.dumps(r), now_utc()))
            continue
        d = json.loads(old["data"])
        previous = corrected_funding_date(d, old["funded_on"])
        seed_round = d.get("seed_round") or {}
        for entry, date in ((d, previous), (r, r["funded_on"])):
            trusted = entry.get("source") != "Inc42 Funding Galore"
            if is_seed_round(entry.get("round", "")) and (date > seed_round.get("funded_on", "")
                    or (date == seed_round.get("funded_on", "") and trusted)):
                seed_round = {field: entry.get(field, "") for field in ("amount", "round", "article")}
                seed_round["funded_on"] = date
        if r["funded_on"] > previous or (r["funded_on"] == previous and r.get("source") != "Inc42 Funding Galore"):
            d.update(r)
        elif r.get("source") != "Inc42 Funding Galore":
            for field in ("hq", "country", "website", "size", "careers"):
                if r.get(field):
                    d[field] = r[field]
        if seed_round:
            d["seed_round"] = seed_round
        funded_on = d.get("funded_on") or old["funded_on"]
        updated = json.dumps(d)
        if updated != old["data"]:
            conn.execute("UPDATE startups SET data=?, funded_on=?, enriched_at=CASE WHEN funded_on!=? THEN '' ELSE enriched_at END WHERE key=?",
                         (updated, funded_on, funded_on, k))
    conn.commit()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    todo = conn.execute("SELECT key, data FROM startups WHERE (enriched_at='' OR enriched_at < ?) AND funded_on >= ? ORDER BY funded_on DESC",
                        (cutoff, (datetime.now(timezone.utc) - timedelta(days=history_days)).date().isoformat())).fetchall()
    conn.close()

    def work(row):
        try:
            return row["key"], _enrich_startup(json.loads(row["data"]), rules)
        except Exception as exc:
            print(f"  [startup ✗] {row['key']}: {exc}")
            return row["key"], None

    candidates = [r for r in todo if not startup_unrelated(json.loads(r["data"]))]
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(work, candidates[:STARTUP_ENRICH_PER_RUN]))
    conn = get_db()
    for k, d in results:
        if d:
            conn.execute("UPDATE startups SET data=?, score=?, enriched_at=? WHERE key=?", (json.dumps(d), d["score"], now_utc(), k))
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM startups WHERE funded_on >= ?", ((datetime.now() - timedelta(days=183)).strftime("%Y-%m-%d"),)).fetchone()[0]
    conn.close()
    print(f"[startups] enriched {sum(1 for _, d in results if d)} · {total} funded startups (last 6 months) in the list")
    return total


# ═══════════════════════════════════════════════════════════════════════════
#  TECHREFERRALS.IN  — hiring posts by real employees / recruiters / founders (LinkedIn + X), with the poster's
#  profile and/or e-mail. Public pages (robots.txt allows them; /api/ and /go/ are never touched).
# ═══════════════════════════════════════════════════════════════════════════
TR_BASE = "https://techreferrals.in"
_TR_TITLE_OUT = re.compile(r"\b(?:senior|sr\.?|staff|principal|lead|architect|manager|head|director|vp|intern(?:ship)?|trainee|fresher|"
                           r"data scientist|devops|sre|qa|test|ios|android|flutter|\.net|golang|php|salesforce|sap|mainframe|"
                           r"security|network|embedded|hardware|designer|analyst|support|sales|marketing|recruiter)\b", re.I)
_TR_FOUNDERS = ("harshit-jain", "akshita-kejriwal")


def _tr_get(path: str) -> str:
    time.sleep(0.5)
    return http_get_text(TR_BASE + path, 25, quiet=True) or ""


def _tr_list(category: str, pages: int, seen: set) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for pg in range(1, pages + 1):
        h = _tr_get(f"/?category={urllib.parse.quote_plus(category)}&page={pg}")
        found = re.findall(r'"url":"https://techreferrals\.in/p/([0-9a-f-]{36})","name":"([^"]+)"', h)
        if not found:
            break
        fresh = [(i, n) for i, n in found if i not in seen]
        out.extend(fresh)
    return out


def _tr_post(pid: str, name: str, rules: dict) -> dict | None:
    h = _tr_get(f"/p/{pid}")
    if not h:
        return None
    node = None
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', h, re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        for n in (d.get("@graph") if isinstance(d, dict) and "@graph" in d else [d]):
            if isinstance(n, dict) and n.get("@type") in ("JobPosting", "SocialMediaPosting"):
                node = n
    if not node:
        return None
    page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S)))
    seg = page[page.find("Posted by"):] if "Posted by" in page else ""
    seg = seg.split("Open original post")[0].split("Check it’s real")[0]
    glance = re.search(r"At a glance (.*?)(?:Posted \d|Total Experience|Looking for|Check it|How to reach out)", page)
    reach = re.search(r"How to reach out:\s*(.{10,400}?)(?:\s{2,}|Open original post|Contributed by| [A-Z][\w.+#]+(?: [A-Z][\w.+#]+){0,2} [A-Z][\w.+#]+ [A-Z][\w.+#]+ )", page)
    desc = _html_to_text(htmllib.unescape(node.get("description", "") or ""))
    org = ((node.get("hiringOrganization") or node.get("about") or {}) or {}).get("name", "")
    headline = node.get("headline") or node.get("title") or name
    au = node.get("author") or {}
    poster_name = htmllib.unescape(au.get("name") or "").strip()
    prof = (au.get("url") or "").strip()
    if not prof:
        links = re.findall(r'href="(https://www\.linkedin\.com/in/[^"]+)"', h)
        prof = next((u for u in links if not any(f in u for f in _TR_FOUNDERS)), "")
    if not poster_name:
        wm = re.search(r"Who posted this opening\s+\S\s+(.+?)\s+Posted by", page)
        poster_name = wm.group(1).strip() if wm else ""
    if not poster_name:
        pm = re.search(r"Posted by (?:an? )?(.{3,60}?) (?:Verified|at |Human|Talent|Recruit|HR|Founder|Co-?founder|CEO|CTO|Engineering|Senior|Software)", page)
        poster_name = pm.group(1).strip() if pm else ""
    role = ""
    if "Who posted this opening" in page and not au.get("name"):
        rm = re.search(r"Posted by (an? [^.]{3,50}?) (?:Verified|Hiring contact|Email|$)", page[page.find("Who posted this opening"):])
        role = (rm.group(1) if rm else "employee")
    elif poster_name and poster_name in seg:
        role = seg.split(poster_name, 1)[1].strip()[:70]
        role = re.split(r"\s{1,}(?:%s|is hiring|are hiring|At a glance)" % re.escape(org or "@@"), role)[0].strip()
    skills = node.get("keywords") or ""
    emails = [e for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", (reach.group(1) if reach else "") + " " + desc + " " + seg)
              if not e.lower().endswith(("techreferrals.in", ".png", ".webp"))]
    orig = node.get("isBasedOn") or next(iter(re.findall(r'href="(https://www\.linkedin\.com/feed/update/[^"]+)"', h)), "")
    parts = [f"{headline}.", desc]
    if glance:
        parts.append("At a glance: " + glance.group(1).replace("Experience ", "Experience: ").replace("Pay ", "Pay: ").replace("Where ", "Location: ").strip())
    if poster_name:
        parts.append(f"Posted by {poster_name}" + (f", {role}" if role else "") + ".")
    reach_txt = (reach.group(1).strip() if reach else "")
    if reach_txt:
        parts.append("How to reach out: " + reach_txt)
    if emails and not any(e in reach_txt for e in emails):
        parts.append(f"Email: {emails[0]}")
    if prof:
        parts.append(f"Reach out to {poster_name or 'the poster'} on LinkedIn: {prof}")
    if skills:
        parts.append("Skills: " + skills)
    text = "\n".join(x for x in parts if x)
    mloc = re.search(r"Location: ([^\n]+?)(?: Looking for|$)", text)
    role = htmllib.unescape(role)
    return {"source": "TechReferrals", "poster_name": poster_name or org, "poster_role": role or "Employee",
            "poster_url": prof, "post_url": orig or f"{TR_BASE}/p/{pid}", "post_text": text[:3500],
            "skills_found": _extract_skills(text, rules), "location": (mloc.group(1) if mloc else "")[:60],
            "posted_at": (node.get("datePublished") or node.get("datePosted") or "")[:10],
            "_headline": None, "_tr_org": org, "_tr_id": pid}


def collect_techreferrals(rules: dict) -> list[dict]:
    if _kv_get("tr_version") != "3":                 # filters changed → look at every TechReferrals post again
        _kv_set("tr_seen", "[]")
        _kv_set("tr_version", "3")
    try:
        seen = set(json.loads(_kv_get("tr_seen") or "[]"))
    except ValueError:
        seen = set()
    pages = int(os.environ.get("TR_PAGES", "40")) if not seen else int(os.environ.get("TR_PAGES_DAILY", "6"))
    cands = []
    for cat in ("Software Engineering",):
        cands.extend(_tr_list(cat, pages, seen))
    keep = [(i, n) for i, n in cands if not _TR_TITLE_OUT.search(n.split(" at ")[0])]
    print(f"[techreferrals] {len(cands)} new posts listed → {len(keep)} after the title filter")
    cap = int(os.environ.get("TR_DETAIL_CAP", "400"))
    out: list[dict] = []
    with ThreadPoolExecutor(2) as ex:
        for p in ex.map(lambda x: _tr_post(x[0], x[1], rules), keep[:cap]):
            if p:
                out.append(p)
    done = {i for i, _ in keep[:cap]}
    seen.update(i for i, _ in cands if i in done or (i, _) not in keep)
    _kv_set("tr_seen", json.dumps(sorted(seen)[-6000:]))
    print(f"[techreferrals] {len(out)} readable posts")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  DISCOVERY ENGINE  (once a day: find NEW companies, detect their job board, add it to the polling list)
#  Sources: YC directory (companies hiring India/remote), remote-company list (remoteintech), funding news,
#  every company seen on LinkedIn Jobs, and weekly a Common Crawl sweep of ATS hostnames.
# ═══════════════════════════════════════════════════════════════════════════
DISCOVERY_PER_DAY = int(os.environ.get("DISCOVERY_COMPANIES_PER_DAY", "3000"))


def _disc_add(conn: sqlite3.Connection, name: str, website: str, source: str, info: dict | None = None) -> bool:
    key = _skey(name) or _netloc(website).replace(".", "")
    if not key:
        return False
    cur = conn.execute("INSERT OR IGNORE INTO discovered_companies (key, name, website, source, info, first_seen) VALUES (?,?,?,?,?,?)",
                       (key, name.strip()[:120], (website or "").strip()[:300], source, json.dumps(info or {}), now_utc()))
    return cur.rowcount > 0


def _discover_yc() -> list[tuple[str, str, dict]]:
    """Every Y Combinator company that is hiring (any country), queried batch by batch."""
    h = http_get_text("https://www.ycombinator.com/companies", 25, quiet=True)
    m = re.search(r"window\.AlgoliaOpts\s*=\s*(\{.*?\});", h or "")
    if not m:
        return []
    o = json.loads(m.group(1))
    out = []
    seen_slugs: set = set()
    batches = [f"{season} {year}" for year in range(2026, 2004, -1) for season in ("Winter", "Spring", "Summer", "Fall")]
    for batch in batches + [None]:
        flt = f'isHiring:true AND batch:"{batch}"' if batch else "isHiring:true"
        for page in range(0, 10):
            body = json.dumps({"requests": [{"indexName": "YCCompany_production",
                                             "params": f"hitsPerPage=100&page={page}&filters={urllib.parse.quote(flt)}"}]}).encode()
            try:
                req = urllib.request.Request(f"https://{o['app'].lower()}-dsn.algolia.net/1/indexes/*/queries", data=body, method="POST",
                                             headers={"x-algolia-application-id": o["app"], "x-algolia-api-key": o["key"],
                                                      "Content-Type": "application/json", "User-Agent": BROWSER_UA})
                with urllib.request.urlopen(req, timeout=25) as r:
                    res = json.loads(r.read())["results"][0]
            except Exception:
                break
            for hit in res.get("hits", []):
                sl = hit.get("slug", "")
                if sl in seen_slugs:
                    continue
                seen_slugs.add(sl)
                out.append((hit.get("name", ""), hit.get("website", ""),
                            {"yc": hit.get("batch", ""), "locations": hit.get("all_locations", ""), "team": hit.get("team_size", ""),
                             "about": hit.get("one_liner", ""), "yc_url": f"https://www.ycombinator.com/companies/{sl}"}))
            if page >= res.get("nbPages", 1) - 1:
                break
    return out


def _discover_hn() -> list[tuple[str, str, dict]]:
    """Companies from the last 3 monthly 'Who is hiring?' threads — real, currently hiring startups."""
    top = http_get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=12", timeout=20)
    threads = [h for h in (top.get("hits", []) if isinstance(top, dict) else []) if "who is hiring" in (h.get("title") or "").lower()][:3]
    out, seen = [], set()
    for th in threads:
        tid = th.get("objectID", "")
        for page in range(0, 8):
            data = http_get(f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{tid}&hitsPerPage=500&page={page}", timeout=30)
            hits = data.get("hits", []) if isinstance(data, dict) else []
            for c in hits:
                if str(c.get("parent_id")) != str(tid):
                    continue
                raw = c.get("comment_text", "") or ""
                text = _hn_text(raw)
                first = text.split("\n")[0]
                name = re.split(r"\s*[|(\u2013\u2014]\s*", first)[0].strip(" .:-")[:60]
                if not name or len(name) < 2 or name.lower() in seen or len(name.split()) > 5 or \
                        re.search(r"seeking|freelance|early[- ]stage|stealth|hiring|startup\b|remote$|full[- ]?time|\bwanted\b", name, re.I):
                    continue
                seen.add(name.lower())
                url = next((u for u in re.findall(r'href="(https?://[^"]+)"', raw) if "ycombinator" not in u and "linkedin" not in u), "")
                out.append((name, url, {"about": first[:160], "hn": True}))
            if len(hits) < 500:
                break
    return out


def _discover_lists() -> list[tuple[str, str, dict]]:
    """Curated public company lists on GitHub (README tables / bullet lists)."""
    out = []
    for url in ("https://raw.githubusercontent.com/poteto/hiring-without-whiteboards/master/README.md",
                "https://raw.githubusercontent.com/yanirs/established-remote/master/README.md",
                "https://raw.githubusercontent.com/lukasz-madon/awesome-remote-job/master/README.md"):
        md = http_get_text(url, 30, quiet=True) or ""
        for name, link in re.findall(r"\[([^\]]{2,50})\]\((https?://[^)\s]+)\)", md):
            pu = urllib.parse.urlparse(link)
            if any(x in link for x in ("github.com", "twitter.com", "linkedin.com", "medium.com", "youtube.com", "wikipedia", "ycombinator.com",
                                       "archive.org", "reddit.com", "notion.", "docs.google")) or \
                    len([p for p in pu.path.split("/") if p]) > 2 or re.search(r"\d{4}|how[- ]|hire|interview|blog|guide", name + pu.path, re.I):
                continue
            out.append((name.strip(), link, {"list": url.split("/")[4]}))
    return out


def _discover_layoffsandhires() -> list[tuple[str, str, dict]]:
    """Company names with open jobs on their own career sites (layoffsandhires.com sitemap — public, allowed by robots.txt)."""
    x = http_get_text("https://layoffsandhires.com/sitemaps/sitemap/companies-0.xml", 30, quiet=True) or ""
    out = []
    for slug in re.findall(r"/jobs/at/([a-z0-9-]+)</loc>", x):
        out.append((slug.replace("-", " ").title(), "", {"lh_slug": slug}))
    return out


def _discover_remoteintech() -> list[tuple[str, str, dict]]:
    import io
    import tarfile
    try:
        req = urllib.request.Request("https://codeload.github.com/remoteintech/remote-jobs/tar.gz/refs/heads/main", headers={"User-Agent": "job-hunter"})
        with urllib.request.urlopen(req, timeout=90) as r:
            tf = tarfile.open(fileobj=io.BytesIO(r.read()), mode="r:gz")
    except Exception:
        return []
    out = []
    for m in tf.getmembers():
        if "/src/companies/" not in m.name or not m.name.endswith(".md"):
            continue
        fm = tf.extractfile(m).read().decode("utf-8", "replace").split("---")
        meta = fm[1] if len(fm) > 2 else ""
        g = lambda k: (re.search(rf"^{k}:\s*\"?([^\"\n]+)\"?\s*$", meta, re.M) or [None, ""])[1].strip()
        region = g("region").lower()
        if region and not re.search(r"worldwide|global|asia|india|apac|anywhere", region):
            continue                                                       # Europe-only / US-only companies are skipped
        out.append((g("title"), g("website"), {"careers": g("careers_url"), "region": region}))
    return out


def _discover_news() -> list[tuple[str, str, dict]]:
    out = []
    for feed in ("https://economictimes.indiatimes.com/tech/funding/rssfeeds/78570540.cms", "https://yourstory.com/feed"):
        x = http_get_text(feed, 25, quiet=True)
        for t in re.findall(r"<item>.*?<title>(.*?)</title>", x or "", re.S):
            t = htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", t)).strip()
            m = re.search(r"^(?:[\w\-]+\s+(?:startup|platform|firm|company|player|unicorn)\s+)?([A-Z][\w.&'\-]*(?:\s+[A-Z][\w.&'\-]*){0,3})\s+"
                          r"(?:raises|secures|bags|nets|closes|gets)\b", t)
            if m and len(m.group(1)) > 2:
                out.append((m.group(1), "", {"news": t[:140]}))
    return out


_CC_DOMAINS = {"keka": "keka.com", "zoho": "zohorecruit.in", "ashby": "jobs.ashbyhq.com", "lever": "jobs.lever.co",
               "greenhouse": "boards.greenhouse.io", "workday": "myworkdayjobs.com"}


def _discover_commoncrawl() -> list[str]:
    """Weekly best effort: every ATS / Workday URL Common Crawl saw → board URLs (its free index is often overloaded)."""
    try:
        coll = json.loads(http_get_text("https://index.commoncrawl.org/collinfo.json", 30, quiet=True) or "[]")[0]["id"]
    except Exception:
        return []
    urls: list[str] = []
    for kind, dom in _CC_DOMAINS.items():
        for attempt in range(2):
            t = http_get_text(f"https://index.commoncrawl.org/{coll}-index?url={urllib.parse.quote(dom)}&matchType=domain"
                              f"&output=json&fl=url&limit=5000", 120, quiet=True)
            if t and t.lstrip().startswith("{"):
                urls += [json.loads(l)["url"] for l in t.splitlines() if l.startswith("{")]
                break
            time.sleep(20)
    return urls


_VC_BOARD = re.compile(r"vc$|-vc\b|ventures?|capital|partners|portfolio|talent|network|accelerator|collective|fund\b|labs-jobs|combinator", re.I)


def board_belongs(name: str, website: str, board: str) -> bool:
    """True when the ATS token is the company's own (e.g. 'acme' for Acme Inc / acme.io) — not a VC portfolio board."""
    kind, _, tok = (board or "").partition(":")
    if kind == "workday":
        return True
    t = re.sub(r"[^a-z0-9]", "", tok.lower())
    if not t or _VC_BOARD.search(tok):
        return False
    stems = {re.sub(r"[^a-z0-9]", "", x.lower()) for x in _slug_candidates(name)}
    if website:
        dom = _netloc(website if website.startswith("http") else "https://" + website).split(".")
        stems.add(re.sub(r"[^a-z0-9]", "", dom[0] if dom[0] not in ("www", "app") else (dom[1] if len(dom) > 1 else "")))
    stems = {x for x in stems if len(x) >= 3}
    return any(t == x or t.startswith(x) or x.startswith(t) and len(t) >= 4 for x in stems)


def detect_board(name: str, website: str, careers: str = "") -> str:
    """'kind:token' / 'workday:host|tenant|site' for the company's job board, or '' — careers link first, then name slugs."""
    for u in [careers] if careers else []:
        ab, wb = ats_board_from_url(u), workday_board_from_url(u)
        if ab and board_belongs(name, website, f"{ab[0]}:{ab[1]}"):
            return f"{ab[0]}:{ab[1]}"
        if wb:
            return "workday:" + "|".join(wb)
    if website:
        base = (website if website.startswith("http") else "https://" + website).rstrip("/")
        for path in ("/careers", "/jobs", ""):
            h = http_get_text(base + path, 10, quiet=True)
            for href in re.findall(r'href="([^"#]+)"', h or ""):
                u = urllib.parse.urljoin(base + path, htmllib.unescape(href))
                ab, wb = ats_board_from_url(u), workday_board_from_url(u)
                if ab and board_belongs(name, website, f"{ab[0]}:{ab[1]}"):
                    return f"{ab[0]}:{ab[1]}"
                if wb:
                    return "workday:" + "|".join(wb)
    stems = list(dict.fromkeys(_slug_candidates(name)[:2] + ([_netloc(website).split(".")[0]] if website else [])))
    for st in stems:
        for kind in ("greenhouse", "lever", "ashby", "keka", "zoho", "workable", "recruitee", "smartrecruiters"):
            if _ats_postings(kind, st):                                     # board exists AND has open roles
                return f"{kind}:{st}"
    return ""


def _register_detected(conn: sqlite3.Connection, board: str, source: str) -> None:
    kind, _, tok = board.partition(":")
    if kind == "workday":
        host, tenant, site = tok.split("|")
        conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)", (host, tenant, site, source))
    elif kind in ("greenhouse", "lever", "ashby", "keka", "zoho"):
        conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)", (kind, tok, source, now_utc()))
    # workable / recruitee / smartrecruiters are used for link resolution only (no bulk poller yet)


_SIMPLE_ATS = ("greenhouse", "lever", "ashby", "workable", "recruitee", "smartrecruiters", "bamboohr", "breezy", "keka", "zoho")


def _startup_from_board(name: str, website: str, source: str, info: dict, board: str, rules: dict) -> dict | None:
    """A startup row for the Startups tab: only when its own job board lists a developer role that fits you.
    Location: India / remote / worldwide / unstated roles stay; roles locked to another country are dropped."""
    if not board_belongs(name, website, board):
        return None
    kind, _, token = board.partition(":")
    posts = _ats_postings(kind, token)
    if not posts:
        return None
    sen = re.compile(r"\b(?:senior|sr\.?|staff|principal|lead|architect|manager|head|director|vp|intern(?:ship)?|trainee|iii|iv|sde[\s-]?3|data scientist|"
                     r"devops|sre|qa|ios|android|designer|analyst|support|sales|marketing|recruiter)\b", re.I)
    dev = []
    for t, u, loc in posts:
        if not (u and title_relevant(t)) or sen.search(t):
            continue
        posted = _ATS_DATES.get(u, "")
        if posted and not startup_opening_is_fresh(posted):
            continue
        if not startup_role_ok(t, name, u, loc, rules):       # your stack + India / open-to-India remote only
            continue
        dev.append({"title": t, "url": u, "location": loc, "remote_or_india": True, "posted": _ATS_DATES.get(u, "")})
    if not dev:
        return None
    dev.sort(key=lambda r: not r["remote_or_india"])
    team = info.get("team")
    try:
        team = int(team) if team not in (None, "") else 0
    except (TypeError, ValueError):
        team = 0
    d = {"name": name, "website": website, "source": source, "description": info.get("about", ""), "round": info.get("yc", ""),
         "hq": info.get("locations", ""), "funded_on": "", "tech": True, "yc_url": info.get("yc_url", ""),
         "size": {"count": team, "range": ""} if team else {}, "roles": {"board": board, "total": len(posts), "dev": dev[:8]},
         "emails": [], "profiles": [], "founders": [], "founder_links": [], "hiring_posts": []}
    d["recruiter_search"] = "https://www.linkedin.com/search/results/people/?keywords=" + urllib.parse.quote(f"{name} recruiter OR talent acquisition OR HR")
    d["any_remote"] = any(r["remote_or_india"] for r in dev)
    d["score"] = _startup_score(d) + (1 if d["any_remote"] else 0)
    d["score"] = min(d["score"], 10)
    return d


# typical SDE pay at the company, LPA. The estimate is the median of *all-levels* ranges from search snippets, which runs
# ~3 LPA below what a 2–3 yr engineer actually earns there — so 7 on this scale ≈ the user's "about 10 LPA" rule.
SALARY_FLOOR_EST = float(os.environ.get("SALARY_FLOOR_EST", "7"))


def company_sde_salary(company: str) -> float | None:
    """Typical software-engineer pay at `company` in India (LPA), from Google result snippets (Serper / Tavily — no
    site is scraped). Cached 90–120 days (spread per company so old lookups don't all expire on one day).
    None = unknown (no key, or nothing found)."""
    if not company or not (SERPER_API_KEY or TAVILY_API_KEY):
        return None
    words = re.findall(r"[a-z0-9]+", company.lower())
    if len(words) == 1 and len(words[0]) < 7:          # 'IMC', 'Safe', 'Plane' … too generic to search reliably
        return None
    ck = "sal:" + _skey(company)
    cached = _kv_get(ck)
    if cached:
        try:
            v, at = json.loads(cached)
            if (days_ago(at) or 0) < 90 + int(hashlib.md5(ck.encode()).hexdigest(), 16) % 31:
                return v
        except ValueError:
            pass
    if SERPER_API_KEY and not serper_scan_ok("pay"):
        return None
    q = f'{company} software engineer salary India'
    snippets = ""
    try:
        if SERPER_API_KEY:
            req = urllib.request.Request("https://google.serper.dev/search", method="POST",
                                         data=json.dumps({"q": q, "gl": "in"}).encode(),
                                         headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as r:
                res = json.loads(r.read().decode())
            snippets = [(x.get("title", "") + " | " + x.get("snippet", "")) for x in res.get("organic", [])]
        else:
            req = urllib.request.Request("https://api.tavily.com/search", method="POST",
                                         data=json.dumps({"query": q, "max_results": 8, "search_depth": "basic"}).encode(),
                                         headers={"Authorization": f"Bearer {TAVILY_API_KEY}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read().decode())
            snippets = [(x.get("title", "") + " | " + x.get("content", "")) for x in res.get("results", [])]
    except Exception as exc:
        print(f"  [salary ✗] {company}: {str(exc)[:60]}")
        return None
    first = re.sub(r"[^a-z0-9]", "", " ".join(w for w in company.split() if not re.fullmatch(r"(?i)inc\.?|ltd\.?|llc|pvt\.?|private|limited|technologies|solutions|software|labs?|ai|tech", w)) .lower()) \
        or re.sub(r"[^a-z0-9]", "", company.lower())
    vals = []
    for res_txt in snippets:
        if first not in re.sub(r"[^a-z0-9 ]", "", res_txt.lower()).replace(" ", ""):
            continue
        if not re.search(r"salar", res_txt, re.I) or re.search(r"\bjobs? (?:in|vacanc)|hiring|years of experience|\d+\s*(?:-|to)\s*\d+\s*yrs", res_txt, re.I):
            continue                                   # salary pages only — not job listings (those are senior-skewed)
        for seg in re.split(r";|\s\|\s|\n|\.\s+(?=[A-Z])", res_txt):
            if re.search(r"senior|sr\.|lead|manager|architect|principal|staff|director|head", seg, re.I):
                continue
            for a_, b_ in re.findall(r"₹?\s*(\d{1,2}(?:\.\d{1,2})?)\s*(?:L\b|LPA|lakhs?|L/yr)?\s*(?:-|–|to)\s*₹?\s*(\d{1,2}(?:\.\d{1,2})?)\s*(?:L\b|LPA|lakhs?|L/yr)", seg, re.I):
                lo, hi = float(a_), float(b_)
                if 1 <= lo <= hi <= 80:
                    vals.append((lo + hi) / 2)
    v = round(sorted(vals)[len(vals) // 2], 1) if vals else None
    _kv_set(ck, json.dumps([v, now_utc()]))
    return v


_NON_SOFTWARE = re.compile(
    r"^advance[d]? hardware|^clean tech$|\b(?:d2c|house of brands|manufacturing|foodtech|bakery|"
    r"cloud kitchen|pharmaceutical|healthcare devices|offline education|in.clinic healthcare|marketing agency)\b", re.I)
_SOFTWARE_STARTUP = re.compile(
    r"\b(?:saas|application layer|ai governance|marketplace|digital learning platform|online learning|"
    r"developer tools|fintech|property listing|social networking platform|telemedicine|job portals)\b", re.I)
_SOFTWARE_PRODUCT = re.compile(
    r"\b(?:saas|software (?:product|platform|company)|(?:builds?|develops?|offers?|operates?) (?:an? |its own )?"
    r"(?:[\w-]+ ){0,3}(?:software|app|digital platform|marketplace))\b", re.I)


def startup_unrelated(d: dict) -> bool:
    """Flag physical products, retail brands and other out-of-scope funding categories."""
    return any(_NON_SOFTWARE.search(d.get(field) or "") for field in ("sector", "subsector"))


@lru_cache(maxsize=1)
def startup_product_sources() -> dict:
    """Product evidence for companies whose funding-feed category is too broad."""
    path = BASE_DIR / "data" / "startup_product_evidence.json"
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    return {(_skey(row["name"]), _netloc(row["website"])): row for row in rows}


def startup_product_evidence(d: dict) -> dict:
    identity = (_skey(d.get("name", "")), _netloc(d.get("website", "")))
    return startup_product_sources().get(identity, {})


def funded_startup_fits(d: dict) -> bool:
    return bool(startup_product_evidence(d)
                or any(_SOFTWARE_STARTUP.search(d.get(field) or "") for field in ("sector", "subsector"))
                or _SOFTWARE_PRODUCT.search(d.get("description") or ""))


def startup_employer_excluded(d: dict, rules: dict) -> bool:
    name = d.get("name", "")
    return bool(employer_exclusion(name, d.get("website", ""), rules) or any(
        _has(company.lower(), name.lower()) for company in rules.get("startup_filters", {}).get("exclude_companies", [])))


def startup_visible(d: dict, funded_on: str, rules: dict | None = None) -> bool:
    """Require recent reported funding in a relevant domain, or a recently verified matching opening."""
    rules = rules or load_rules()
    if d.get("source") == "layoffsandhires":
        return False
    if startup_employer_excluded(d, rules):
        return False
    if d.get("pay_est") is not None and d["pay_est"] < SALARY_FLOOR_EST:
        return False
    if startup_unrelated(d):
        return False
    if recent_funding(d, funded_on) and funded_startup_fits(d):
        return True
    return bool(startup_dev_roles(d, rules))


def revalidate_startups(rules: dict, *, existing_boards_only: bool = False) -> dict:
    """Refresh candidates on employer boards while retaining startup records for later scans."""
    conn = get_db()
    rows = conn.execute("SELECT key, name, funded_on, data FROM startups").fetchall()
    conn.close()

    def work(r):
        d = json.loads(r["data"])
        if d.get("source") == "layoffsandhires" or startup_unrelated(d) or startup_employer_excluded(d, rules):
            return r["key"], None
        old_roles = d.get("roles") or {}
        board = (d.get("roles") or {}).get("board", "")
        if r["funded_on"] and not existing_boards_only:
            if board or d.get("website"):
                fresh_roles = _startup_roles(d["name"], d.get("website", ""), d.get("careers", ""), rules)
                if fresh_roles["board"]:
                    d["roles"] = carry_startup_role_checks(old_roles, fresh_roles)
        elif board:
            info = {"team": (d.get("size") or {}).get("count", ""), "about": d.get("description", ""), "yc": d.get("round", ""),
                    "locations": d.get("hq", ""), "yc_url": d.get("yc_url", "")}
            fresh = _startup_from_board(d["name"], d.get("website", ""), d.get("source", ""), info, board, rules)
            if not fresh:
                return r["key"], None
            fresh["roles"] = carry_startup_role_checks(old_roles, fresh["roles"])
            for k in ("emails", "profiles", "founders", "founder_links", "company_linkedin", "careers"):
                if d.get(k):
                    fresh[k] = d[k]
            if r["funded_on"]:
                d["roles"] = fresh["roles"]
            else:
                d = fresh
        elif existing_boards_only:
            return r["key"], None
        if not existing_boards_only and startup_region_priority(d) <= 1:
            d["pay_est"] = company_sde_salary(d["name"])
        d["score"] = _startup_score(d)
        return r["key"], d

    with ThreadPoolExecutor(10) as ex:
        res = list(ex.map(work, rows))
    conn = get_db()
    refreshed = 0
    for k, d in res:
        if d is not None:
            conn.execute("UPDATE startups SET data=?, score=? WHERE key=?", (json.dumps(d), d["score"], k))
            refreshed += 1
    conn.commit()
    conn.close()
    print(f"[startups] refreshed {refreshed} startup records")
    return {"refreshed": refreshed}


def _enrich_discovered(d: dict) -> dict:
    """Founders (+ LinkedIn) from the YC page, hiring e-mails / team profiles from the company site."""
    if d.get("yc_url"):
        h = http_get_text(d["yc_url"], 25, quiet=True) or ""
        m = re.search(r'data-page="([^"]+)"', h)
        if m:
            try:
                c = json.loads(htmllib.unescape(m.group(1)))["props"]["company"]
                d["founder_links"] = [{"name": f.get("full_name", ""), "url": f.get("linkedin_url") or "", "role": f.get("title", ""),
                                       "search": "https://www.linkedin.com/search/results/people/?keywords=" + urllib.parse.quote(f"{f.get('full_name', '')} {d['name']}")}
                                      for f in (c.get("founders") or []) if f.get("full_name")]
                d["founders"] = [f["name"] for f in d["founder_links"]]
                d["description"] = d.get("description") or c.get("one_liner", "")
                if c.get("team_size") and not d.get("size"):
                    d["size"] = {"count": int(c["team_size"]), "range": ""}
                d["company_linkedin"] = c.get("linkedin_url", "")
            except Exception:
                pass
    if d.get("website"):
        d.update(_site_contacts(d["website"], d.get("founders", [])))
    d["score"] = _startup_score(d)
    return d


def enrich_discovered_startups(limit: int = 150) -> int:
    conn = get_db()
    rows = conn.execute("SELECT key, data FROM startups WHERE enriched_at='' AND funded_on='' ORDER BY score DESC LIMIT ?", (limit,)).fetchall()
    conn.close()

    def work(r):
        try:
            return r["key"], _enrich_discovered(json.loads(r["data"]))
        except Exception as exc:
            print(f"  [enrich ✗] {r['key']}: {exc}")
            return r["key"], None

    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(work, rows))
    conn = get_db()
    for k, d in res:
        if d:
            conn.execute("UPDATE startups SET data=?, score=?, enriched_at=? WHERE key=?", (json.dumps(d), d["score"], now_utc(), k))
        else:
            conn.execute("UPDATE startups SET enriched_at=? WHERE key=?", (now_utc(), k))
    conn.commit()
    conn.close()
    return len(res)


def run_discovery(rules: dict) -> dict:
    t0 = time.time()
    conn = get_db()
    before_boards = conn.execute("SELECT COUNT(*) FROM ats_boards").fetchone()[0] + conn.execute("SELECT COUNT(*) FROM workday_boards").fetchone()[0]
    added: dict[str, int] = {}
    for src, fn in (("yc", _discover_yc), ("remoteintech", _discover_remoteintech), ("news", _discover_news),
                    ("hn", _discover_hn), ("lists", _discover_lists), ("layoffsandhires", _discover_layoffsandhires)):
        try:
            rows = fn()
        except Exception as exc:
            print(f"  [discovery ✗] {src}: {exc}")
            rows = []
        added[src] = sum(_disc_add(conn, n, w, src, i) for n, w, i in rows if n)
    li = conn.execute("SELECT slug, name FROM li_companies").fetchall()
    added["linkedin"] = sum(_disc_add(conn, r["name"] or r["slug"], "", "linkedin", {"li_slug": r["slug"]}) for r in li if (r["name"] or r["slug"]))
    conn.commit()
    if _due("discovery_commoncrawl", 24 * 7):
        urls = _discover_commoncrawl()
        n = 0
        for u in urls:
            ab, wb = ats_board_from_url(u), workday_board_from_url(u)
            if ab and ab[0] in ("greenhouse", "lever", "ashby", "keka", "zoho"):
                n += conn.execute("INSERT OR IGNORE INTO ats_boards (kind, token, source, added_at) VALUES (?,?,?,?)",
                                  (ab[0], ab[1], "discovery:commoncrawl", now_utc())).rowcount
            elif wb:
                n += conn.execute("INSERT OR IGNORE INTO workday_boards (host, tenant, site, source) VALUES (?,?,?,?)",
                                  (*wb, "discovery:commoncrawl")).rowcount
        conn.commit()
        added["commoncrawl_boards"] = n
        if urls:
            _kv_set("discovery_commoncrawl", now_utc())
    todo = conn.execute("""SELECT key, name, website, source, info FROM discovered_companies WHERE status='new'
                           ORDER BY CASE source WHEN 'yc' THEN 0 WHEN 'remoteintech' THEN 1 WHEN 'hn' THEN 2 WHEN 'news' THEN 3 WHEN 'jobboards' THEN 4 WHEN 'lists' THEN 5 WHEN 'linkedin' THEN 6 ELSE 7 END, first_seen
                           LIMIT ?""", (DISCOVERY_PER_DAY,)).fetchall()
    conn.close()

    def work(r):
        try:
            info = json.loads(r["info"] or "{}")
            board = detect_board(r["name"], r["website"], info.get("careers", ""))
            su = None
            if board and r["source"] in ("yc", "remoteintech", "news", "linkedin", "hn", "lists", "jobboards") and board.split(":")[0] in _SIMPLE_ATS:
                su = _startup_from_board(r["name"], r["website"], r["source"], info, board, rules)
            return r["key"], r["source"], board, su
        except Exception:
            return r["key"], r["source"], "", None

    with ThreadPoolExecutor(14) as ex:
        results = list(ex.map(work, todo))
    conn = get_db()
    found = 0
    new_startups = 0
    for key, src, board, su in results:
        if su:
            sk = _skey(su["name"])
            if sk and not conn.execute("SELECT 1 FROM startups WHERE key=?", (sk,)).fetchone():
                conn.execute("INSERT INTO startups (key, name, funded_on, data, score, enriched_at, created_at) VALUES (?,?,?,?,?,?,?)",
                             (sk, su["name"], "", json.dumps(su), su.get("score", 0), "", now_utc()))
                new_startups += 1
            elif sk:
                old = json.loads(conn.execute("SELECT data FROM startups WHERE key=?", (sk,)).fetchone()["data"])
                old["roles"] = carry_startup_role_checks(old.get("roles") or {}, su["roles"])
                conn.execute("UPDATE startups SET data=?, score=? WHERE key=?", (json.dumps(old), _startup_score(old), sk))
        if board:
            _register_detected(conn, board, f"discovery:{src}")
            found += 1
        conn.execute("UPDATE discovered_companies SET status=?, board=?, checked_at=? WHERE key=?",
                     ("board" if board else "none", board, now_utc(), key))
    conn.commit()
    after_boards = conn.execute("SELECT COUNT(*) FROM ats_boards").fetchone()[0] + conn.execute("SELECT COUNT(*) FROM workday_boards").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM discovered_companies WHERE status='new'").fetchone()[0]
    conn.close()
    summary = {"date": now_utc()[:10], "new_companies": added, "checked": len(todo), "boards_found": found,
               "boards_added": after_boards - before_boards, "boards_total": after_boards, "pending": pending,
               "startups_added": new_startups,
               "minutes": round((time.time() - t0) / 60, 1)}
    hist = json.loads(_kv_get("discovery_history") or "[]")[-29:] + [summary]
    _kv_set("discovery_history", json.dumps(hist))
    _kv_set("discovery_run", now_utc())
    try:
        summary["startups_enriched"] = enrich_discovered_startups(int(os.environ.get("STARTUP_ENRICH_DISCOVERED", "200")))
    except Exception as exc:
        print(f"  [!] startup enrichment failed: {exc}")
    print(f"[discovery] {summary}")
    return summary


def discovery_meta() -> dict:
    conn = get_db()
    try:
        boards = conn.execute("SELECT COUNT(*) FROM ats_boards").fetchone()[0]
        wd = conn.execute("SELECT COUNT(*) FROM workday_boards").fetchone()[0]
        week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        # "+N this week" = companies found by discovery; one-time bulk imports (dataset / seed lists) would show as 100k+
        new7 = conn.execute("SELECT COUNT(*) FROM ats_boards WHERE added_at >= ? AND source NOT IN ('dataset', 'seed')",
                            (week,)).fetchone()[0]
        disc = conn.execute("SELECT COUNT(*) FROM discovered_companies").fetchone()[0]
        li = conn.execute("SELECT COUNT(*) FROM li_companies").fetchone()[0]
    finally:
        conn.close()
    hist = json.loads(_kv_get("discovery_history") or "[]")
    return {"boards": boards + wd, "new_7d": new7, "workday": wd, "companies_seen": disc, "li_companies": li,
            "last_discovery": _kv_get("discovery_run"), "last": hist[-1] if hist else {}}


# ═══════════════════════════════════════════════════════════════════════════
#  CLOUD → LOCAL SYNC  (GitHub Actions publishes its jobs.db to the `data` branch; we merge it in)
# ═══════════════════════════════════════════════════════════════════════════
_SYNC_TABLES = {"jobs": "job_hash", "posts": "post_hash", "startups": "key", "seen_jobs": "url", "rejected_urls": "url",
                "company_contacts": "company", "ats_boards": None, "careers_pages": "url", "workday_boards": None}


def sync_from_cloud() -> dict:
    """Merge the GitHub-runner database into the local one. Your Applied / Saved / Rejected marks are never touched;
    jobs the cloud later rejected (closed, filter change) are removed from your 'new' list."""
    import gzip
    import io
    import shutil
    import subprocess
    import tempfile
    try:
        remotes = subprocess.run(["git", "remote"], cwd=str(BASE_DIR), capture_output=True, text=True).stdout.split()
        remote = os.environ.get("SYNC_REMOTE") or ("live" if "live" in remotes else "origin")
        ref = f"refs/remotes/{remote}/data"
        r = subprocess.run(["git", "fetch", "--quiet", remote, f"+refs/heads/data:{ref}"], cwd=str(BASE_DIR),
                           capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or "git fetch failed").strip()[:200]}
        blob = subprocess.run(["git", "show", f"{ref}:jobs.db.gz"], cwd=str(BASE_DIR), capture_output=True, timeout=60)
        compressed = blob.returncode == 0
        if not compressed:
            blob = subprocess.run(["git", "show", f"{ref}:jobs.db"], cwd=str(BASE_DIR), capture_output=True, timeout=60)
        if blob.returncode != 0 or len(blob.stdout) < 1000:
            return {"ok": False, "error": "no cloud database on the data branch yet"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    try:
        with tmp:
            if compressed:
                with gzip.GzipFile(fileobj=io.BytesIO(blob.stdout)) as snapshot:
                    shutil.copyfileobj(snapshot, tmp)
            else:
                tmp.write(blob.stdout)
    except (OSError, EOFError) as exc:
        os.unlink(tmp.name)
        return {"ok": False, "error": f"could not restore cloud database: {exc}"[:200]}
    conn = get_db()
    added_jobs = added_posts = removed = 0
    try:
        conn.execute("ATTACH DATABASE ? AS cloud", (tmp.name,))
        cloud_tables = {r[0] for r in conn.execute("SELECT name FROM cloud.sqlite_master WHERE type='table'")}
        before_jobs = conn.execute("SELECT COUNT(*) FROM main.jobs").fetchone()[0]
        before_posts = conn.execute("SELECT COUNT(*) FROM main.posts").fetchone()[0]
        for table in _SYNC_TABLES:
            if table not in cloud_tables:
                continue
            lc = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]
            cc = {r[1] for r in conn.execute(f"PRAGMA cloud.table_info({table})")}
            cols = [c for c in lc if c in cc and c != "id"]
            if not cols:
                continue
            cl = ",".join(cols)
            if table == "startups" and {"key", "name", "funded_on", "data", "score", "enriched_at"} <= set(cols):
                conn.execute(f"""INSERT INTO main.startups ({cl}) SELECT {cl} FROM cloud.startups WHERE 1
                    ON CONFLICT(key) DO UPDATE SET name=excluded.name, funded_on=excluded.funded_on,
                        data=excluded.data, score=excluded.score, enriched_at=excluded.enriched_at
                    WHERE excluded.funded_on > startups.funded_on OR (
                        excluded.funded_on = startups.funded_on AND
                        max(excluded.enriched_at, coalesce(json_extract(excluded.data, '$.openings_checked_at'), '')) >
                        max(startups.enriched_at, coalesce(json_extract(startups.data, '$.openings_checked_at'), '')))""")
                continue
            conn.execute(f"INSERT OR IGNORE INTO main.{table} ({cl}) SELECT {cl} FROM cloud.{table}")
        # cloud removed these (closed / now fail a filter) → drop them from the local 'new' list
        if "rejected_urls" in cloud_tables:
            for row in conn.execute("SELECT j.id, j.direct_apply_url FROM main.jobs j WHERE j.status='new'").fetchall():
                if conn.execute("SELECT 1 FROM cloud.rejected_urls WHERE url=?", (norm_url(row["direct_apply_url"]),)).fetchone() \
                        and not conn.execute("SELECT 1 FROM cloud.jobs WHERE job_hash=?", (make_hash(norm_url(row["direct_apply_url"])),)).fetchone():
                    conn.execute("DELETE FROM main.jobs WHERE id=?", (row["id"],))
                    removed += 1
        # same opening shared by several people → keep the oldest copy
        conn.execute("""DELETE FROM main.posts WHERE status='new' AND IFNULL(dedup_key,'')!='' AND id NOT IN
                        (SELECT MIN(id) FROM main.posts WHERE IFNULL(dedup_key,'')!='' GROUP BY dedup_key)""")
        conn.commit()
        added_jobs = conn.execute("SELECT COUNT(*) FROM main.jobs").fetchone()[0] - before_jobs + removed
        added_posts = conn.execute("SELECT COUNT(*) FROM main.posts").fetchone()[0] - before_posts
        conn.execute("DETACH DATABASE cloud")
    except Exception as exc:
        return {"ok": False, "error": f"merge failed: {exc}"}
    finally:
        conn.close()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
    return {"ok": True, "new_jobs": max(0, added_jobs), "new_posts": max(0, added_posts), "removed": removed}


def _sync_loop() -> None:
    """While the dashboard is open, quietly merge in whatever the GitHub runner found (every 10 minutes)."""
    if not (BASE_DIR / ".git").exists() or os.environ.get("AUTO_SYNC", "1") == "0":
        return
    time.sleep(6)
    while True:
        res = sync_from_cloud()
        print(f"[sync] {res}")
        time.sleep(600)


def _last_scan_age_secs() -> float:
    conn = get_db()
    try:
        r = conn.execute("SELECT finished_at FROM scan_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    if not r or not r["finished_at"]:
        return float("inf")
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(r["finished_at"])).total_seconds()
    except Exception:
        return float("inf")


def notify(title: str, message: str) -> None:
    """macOS desktop notification (no-op elsewhere)."""
    try:
        import platform
        import subprocess
        if platform.system() == "Darwin":
            subprocess.run(["osascript", "-e", f'display notification "{message}" with title "{title}" sound name "Glass"'],
                           timeout=10, capture_output=True)
    except Exception:
        pass


def _background_loop() -> None:
    """24/7 runner: scan now if the last scan is stale (e.g. after a reboot / the Mac waking up), then keep scanning
    every SCAN_INTERVAL measured from each scan's start. A crashed scan never stops the loop."""
    time.sleep(4)  # let the HTTP server bind first
    if SCAN_INTERVAL <= 0:
        print("[loop] local scanning is off (SCAN_INTERVAL_MINUTES=0) — the GitHub runner does the 24/7 scanning")
        return
    while True:
        age = _last_scan_age_secs()
        if age >= SCAN_INTERVAL - 30:
            print(f"[loop] last scan {('never' if age == float('inf') else f'{int(age // 60)} min ago')} → scanning now")
            t0 = time.time()
            try:
                s = run_full_scan()
                if not s.get("busy") and (s.get("jobs_added") or s.get("posts_added")):
                    notify("Job Hunter", f"{s.get('jobs_added', 0)} new jobs · {s.get('posts_added', 0)} new posts")
            except Exception as exc:
                print(f"[loop] scan crashed: {exc}")
            wait = max(300, SCAN_INTERVAL - (time.time() - t0))
        else:
            wait = max(60, SCAN_INTERVAL - age)
        print(f"[loop] next scan in {int(wait // 60)} min")
        time.sleep(wait)


# ═══════════════════════════════════════════════════════════════════════════
#  DASHBOARD HTML  (Jobs tab + Posts tab)
# ═══════════════════════════════════════════════════════════════════════════

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>Job Hunter 🎯</title>
<style>
:root{--bg:#07090f;--card:#0f1520;--card2:#111827;--border:#1e2d42;--text:#e2eaf5;
      --muted:#7a8fa8;--accent:#3b82f6;--green:#22c55e;--amber:#f59e0b;--red:#ef4444;
      --purple:#a78bfa;}
*{box-sizing:border-box;margin:0;padding:0;}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
     background:var(--bg);color:var(--text);min-height:100vh;}
.wrap{max-width:1380px;margin:0 auto;padding:24px 18px 80px;}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;
       gap:14px;margin-bottom:16px;}
h1{font-size:22px;letter-spacing:-.03em;}
.sub{color:var(--muted);font-size:12px;margin-top:3px;}
/* tabs */
.tabs{display:flex;border-bottom:2px solid var(--border);margin-bottom:18px;gap:0;}
.tab{padding:9px 20px;font-size:13px;font-weight:600;cursor:pointer;background:0;
     border:0;color:var(--muted);border-bottom:3px solid transparent;margin-bottom:-2px;transition:.15s;}
.tab.active{color:var(--accent);border-bottom-color:var(--accent);}
/* stats */
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:16px;}
.stat{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:12px 14px;}
.stat .num{font-size:22px;font-weight:700;}
.stat .lbl{font-size:11px;color:var(--muted);margin-top:2px;}
/* controls */
.controls{display:flex;flex-wrap:wrap;gap:9px;margin-bottom:14px;align-items:center;}
input,select,textarea{background:var(--card);color:var(--text);border:1px solid var(--border);
                      border-radius:7px;padding:8px 11px;font-size:13px;outline:none;}
input[type=text]{flex:1;min-width:200px;}
select:focus,input:focus{border-color:var(--accent);}
button{background:var(--accent);color:#fff;border:0;border-radius:7px;padding:8px 13px;
       font-size:13px;font-weight:600;cursor:pointer;transition:.15s;}
button:hover{opacity:.85;}
button.sec{background:var(--card2);color:var(--text);border:1px solid var(--border);}
button.ok{background:#15803d;} button.warn{background:#92400e;} button.bad{background:#991b1b;}
button.purple{background:#6d28d9;}
/* grid & job card */
.grid{display:grid;gap:11px;}
.job{background:var(--card);border:1px solid var(--border);border-radius:11px;
     padding:15px 17px;display:grid;gap:9px;transition:.15s;}
.job:hover{border-color:#2d4a6e;}
.jt{display:flex;flex-wrap:wrap;justify-content:space-between;gap:9px;align-items:flex-start;}
.job-title{font-size:16px;font-weight:700;line-height:1.3;}
.company{color:var(--accent);font-weight:600;font-size:13px;margin-top:2px;}
.founder-row{font-size:12px;color:#93c5fd;margin-top:3px;display:flex;flex-wrap:wrap;gap:6px;}
.badges{display:flex;flex-wrap:wrap;gap:5px;align-items:center;}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;background:#1a2740;
       color:var(--muted);border:1px solid var(--border);}
.badge.score{color:#86efac;border-color:#166534;background:#052e16;}
.badge.sn{color:#93c5fd;border-color:#1d4ed8;background:#0c1f4a;}
.badge.sa{color:#86efac;border-color:#15803d;background:#052e16;}
.badge.ss{color:#fcd34d;border-color:#92400e;background:#2d1a04;}
.badge.sr{color:#fca5a5;border-color:#991b1b;background:#2d0808;}
.meta{font-size:12px;color:var(--muted);display:flex;flex-wrap:wrap;gap:12px;}
.reason{font-size:13px;line-height:1.5;color:#c8d8ea;}
.actions{display:flex;flex-wrap:wrap;gap:7px;align-items:center;}
a.apply-btn{background:var(--accent);color:#fff;text-decoration:none;padding:7px 13px;
            border-radius:7px;font-size:13px;font-weight:600;}
a.apply-btn:hover{opacity:.85;}
/* post card */
.post{background:var(--card2);border:1px solid var(--border);border-radius:11px;
      padding:14px 17px;display:grid;gap:7px;transition:.15s;}
.post:hover{border-color:#2d4a6e;}
.post-src{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--amber);font-weight:700;}
.post-name{font-size:15px;font-weight:700;}
.post-role{font-size:11px;color:var(--muted);}
.post-skills{font-size:11px;color:#86efac;}
.post-body{font-size:12px;line-height:1.6;color:#a8bdd4;
           max-height:160px;overflow:hidden;white-space:pre-wrap;position:relative;}
.post-body.exp{max-height:none;}
.pactions{display:flex;gap:7px;flex-wrap:wrap;align-items:center;}
a.view-btn{background:var(--card);color:var(--text);text-decoration:none;padding:6px 11px;
           border-radius:7px;font-size:12px;font-weight:600;border:1px solid var(--border);}
/* scan box */
.scan-box{background:var(--card);border:1px solid var(--border);border-radius:11px;
          padding:14px;margin-bottom:16px;display:none;}
.scan-box.open{display:block;}
.scan-box textarea{width:100%;min-height:68px;margin:9px 0;resize:vertical;}
/* header btns */
.hbtns{display:flex;gap:7px;flex-wrap:wrap;}
#scanAllBtn{background:#6d28d9;}
/* loader */
.loader{text-align:center;padding:40px;color:var(--muted);font-size:14px;}
/* source tag colours */
.src-remoteok{background:#0d2a1f;color:#34d399;border-color:#065f46;}
.src-remotive{background:#0d1f2a;color:#60a5fa;border-color:#1d4ed8;}
.src-arbeitnow{background:#1f1420;color:#c084fc;border-color:#7e22ce;}
.src-himalayas{background:#201a08;color:#fbbf24;border-color:#92400e;}
.src-jobicy{background:#08141f;color:#38bdf8;border-color:#075985;}
.src-wwr{background:#0f1f10;color:#4ade80;border-color:#166534;}
.src-muse{background:#1f0d13;color:#f9a8d4;border-color:#9d174d;}
.src-firecrawl{background:#0d1520;color:#a5b4fc;border-color:#4338ca;}
.src-career{background:#111820;color:#94a3b8;border-color:#334155;}
.src-ats{background:#0b1f1a;color:#5eead4;border-color:#0f766e;}
.contacts{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-top:5px;}
.contacts .clabel{font-size:11px;color:var(--muted);}
a.chip{font-size:11px;padding:2px 8px;border-radius:999px;text-decoration:none;
       background:#10203a;color:#93c5fd;border:1px solid #1d4ed8;}
a.chip.search{background:#161b26;color:#94a3b8;border-color:#334155;}
.notes{font-size:11px;color:var(--muted);word-break:break-all;}
.badge.direct{color:#86efac;border-color:#15803d;background:#052e16;}
.badge.board{color:#fcd34d;border-color:#92400e;background:#2d1a04;}
.badge.lock{color:#fca5a5;border-color:#991b1b;background:#2d0808;}
a.apply-btn.board{background:#92400e;}
#scanBanner{display:none;background:#1e1b4b;border:1px solid #4338ca;color:#c7d2fe;border-radius:9px;
            padding:9px 13px;font-size:13px;margin-bottom:12px;}
/* cold reach-out composer (Gmail-style) */
#cmp{position:fixed;inset:0;background:rgba(3,6,12,.62);z-index:9000;display:none;align-items:center;justify-content:center;padding:18px;}
#cmp.open{display:flex;}
#syncM{position:fixed;inset:0;background:rgba(3,6,12,.62);z-index:9100;display:none;align-items:center;justify-content:center;padding:18px;}
#syncM.open{display:flex;} #syncM .cmp-cloud button{color:#fff;border:0;padding:8px 16px;cursor:pointer;}
.sub.sync a{color:#93c5fd;cursor:pointer;text-decoration:underline;} .sub.sync.warn{color:#fbbf24;}
.cmp-win{background:#fff;color:#202124;width:min(860px,100%);max-height:96vh;border-radius:12px;display:flex;flex-direction:column;overflow-y:auto;
         box-shadow:0 12px 48px rgba(0,0,0,.55);font-family:"Google Sans",Roboto,-apple-system,Arial,sans-serif;}
.cmp-head{background:#f2f6fc;padding:11px 16px;display:flex;justify-content:space-between;align-items:center;font-size:14px;font-weight:600;}
.cmp-head button{background:0;color:#444;font-size:18px;padding:0 6px;}
.cmp-ctx{background:#f8fafd;border-bottom:1px solid #e3e8ef;padding:10px 16px;display:grid;gap:8px;
         grid-template-columns:1fr 1fr;}
.cmp-ctx label{font-size:11px;color:#5f6368;display:grid;gap:3px;}
.cmp-ctx input,.cmp-ctx select{background:#fff;color:#202124;border:1px solid #dadce0;border-radius:6px;padding:7px 9px;font-size:13px;}
.cmp-ctx .full{grid-column:1/-1;}
.cmp-ctx .gen{grid-column:1/-1;display:flex;gap:10px;align-items:center;}
.cmp-ctx .gen button{background:#0b57d0;border-radius:18px;padding:8px 18px;white-space:nowrap;flex:none;}
.cmp-ctx .gen{flex-wrap:wrap;}
.cmp-ctx .gen button:disabled{opacity:.55;cursor:wait;}
.cmp-row{display:flex;align-items:center;border-bottom:1px solid #f1f3f4;padding:0 16px;min-height:38px;font-size:14px;}
.cmp-row span.k{color:#5f6368;width:62px;flex:none;font-size:13px;}
.cmp-row input{flex:1;border:0;background:transparent;color:#202124;padding:9px 0;font-size:14px;outline:none;min-width:0;}
.cmp-row .v{color:#202124;font-size:14px;}
#cmpBody{flex:1 0 auto;min-height:220px;overflow:auto;padding:14px 16px;font-size:14px;line-height:1.55;outline:none;color:#202124;}
#cmpBody p{margin:0 0 11px;} #cmpBody ul{margin:0 0 11px 22px;} #cmpBody a{color:#0b57d0;}
.cmp-att{padding:0 16px 8px;display:flex;gap:8px;align-items:center;font-size:13px;}
.cmp-att label{background:#f1f3f4;border-radius:6px;padding:5px 10px;display:flex;gap:6px;align-items:center;cursor:pointer;}
.cmp-flags{margin:0 16px 8px;background:#fef7e0;border:1px solid #f9e3a0;color:#5c4400;border-radius:8px;padding:8px 11px;font-size:12px;display:none;}
.cmp-flags.show{display:block;} .cmp-flags ul{margin:4px 0 0 18px;} .cmp-flags a{color:#5c4400;}
.cmp-warn{margin:0 16px 8px;background:#fce8e6;color:#a50e0e;border-radius:8px;padding:7px 11px;font-size:12px;display:none;}
.cmp-warn.show{display:block;}
.cmp-foot{padding:10px 16px 14px;display:flex;gap:9px;align-items:center;flex-wrap:wrap;border-top:1px solid #f1f3f4;}
.cmp-foot .send{background:#0b57d0;border-radius:18px;padding:9px 22px;}
.cmp-foot .lite{background:#fff;color:#0b57d0;border:1px solid #dadce0;border-radius:18px;}
.cmp-foot button:disabled{opacity:.5;cursor:not-allowed;}
#cmpStatus{font-size:12px;color:#5f6368;flex:1;min-width:160px;}
.cmp-note{padding:8px 16px;background:#e8f0fe;color:#174ea6;font-size:12px;display:none;} .cmp-note.show{display:block;}
.cmp-note a{color:#174ea6;font-weight:600;cursor:pointer;}
button.chip-btn{font-size:11px;padding:2px 9px;border-radius:999px;background:#2a1a4a;color:#d8b4fe;border:1px solid #6d28d9;font-weight:600;}
.recs:empty{display:none;} .recs{display:grid;gap:5px;margin-top:4px;padding:8px 10px;background:#0b1220;border:1px solid var(--border);border-radius:8px;}
.rec-row{font-size:12px;display:flex;flex-wrap:wrap;gap:7px;align-items:center;color:#a8bdd4;}
.rec-row a b{color:#93c5fd;}
.cmp-ctx .gen select{padding:7px 8px;}
.cmp-cloud{display:none;padding:10px 16px;background:#f8fafd;border-bottom:1px solid #e3e8ef;font-size:12px;color:#3c4043;gap:7px;}
.cmp-cloud.show{display:grid;} .cmp-cloud input{background:#fff;color:#202124;border:1px solid #dadce0;border-radius:6px;padding:7px 9px;font-size:13px;}
.cmp-cloud button{background:#0b57d0;border-radius:18px;justify-self:start;}
.cmp-cloud label{display:grid;gap:3px;font-size:11px;color:#5f6368;} .cmp-cloud code{background:#e8eaed;padding:1px 5px;border-radius:4px;}
@media (max-width:640px){ .cmp-ctx{grid-template-columns:1fr;} }
.capbox{margin:8px 0 12px;padding:10px 12px;border:1px dashed var(--border,#999);border-radius:8px;line-height:1.6}
.capbox .bm{display:inline-block;padding:2px 10px;border-radius:6px;background:#0a66c2;color:#fff!important;font-weight:600;text-decoration:none;cursor:grab}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1>🎯 Job Hunter</h1>
    <div class="sub sync" id="syncState" style="display:none"></div>
    <div class="sub" id="lastScan">GitHub scans in the cloud: light every 4 h, full twice a day · only direct company links or apply-by-email are shown</div>
  </div>
  <div class="hbtns">
    <button class="purple" onclick="openCompose('manual','')" title="Blank email: fill everything yourself; no job, post or startup is marked">✉ New email</button>
    <button class="sec" onclick="toggleScan()">+ Manual Scan</button>
    <button id="scanAllBtn" onclick="triggerAutoScan()">🔍 Scan Now</button>
    <button class="sec" onclick="syncCloud()" id="syncBtn">☁️ Sync Cloud</button>
    <button class="sec" onclick="refresh()">↻ Refresh</button>
  </div>
</header>

<div id="scanBanner"></div>
<div id="scanBox" class="scan-box">
  <strong>Scan specific career pages / job URLs (via firecrawl-local)</strong>
  <textarea id="customUrls" placeholder="One URL per line. Leave empty → full auto-scan of all sources."></textarea>
  <div style="display:flex;gap:9px;align-items:center;">
    <button onclick="triggerScan()">Start Scan</button>
    <span id="scanStatus" style="font-size:12px;color:var(--muted);"></span>
  </div>
</div>

<div class="tabs">
  <button class="tab active" id="tabJobs" onclick="switchTab('jobs')">💼 Jobs</button>
  <button class="tab" id="tabRemote" onclick="switchTab('remote')">🌍 Remote</button>
  <button class="tab" id="tabPosts" onclick="switchTab('posts')">📢 Posts (Founders & Recruiters)</button>
  <button class="tab" id="tabStartups" onclick="switchTab('startups')">Startups</button>
</div>

<!-- ─── JOBS PANEL ────────────────────────────────────────────── -->
<div id="panelJobs">
  <div class="stats" id="jobStats"></div>
  <div class="controls">
    <input type="text" id="q" placeholder="Search role, company, stack, location…" oninput="renderJobs()"/>
    <select id="stFilter" onchange="renderJobs()">
      <option value="all">All Statuses</option>
      <option value="new" selected>New (newest added first)</option>
      <option value="saved">Saved</option>
      <option value="applied">Applied</option>
      <option value="rejected">Rejected</option>
      <option value="deleted">Deleted</option>
    </select>
    <select id="catFilter" onchange="renderJobs()">
      <option value="all">All Roles</option>
      <option value="Full Stack">Full Stack</option>
      <option value="Backend">Backend</option>
      <option value="Frontend">Frontend</option>
    </select>
    <select id="srcFilter" onchange="renderJobs()">
      <option value="all">All Sources</option>
      <option value="remoteok">RemoteOK</option>
      <option value="remotive">Remotive</option>
      <option value="arbeitnow">Arbeitnow</option>
      <option value="himalayas">Himalayas</option>
      <option value="jobicy">Jobicy</option>
      <option value="workingnomads">WorkingNomads</option>
      <option value="weworkremotely">WeWorkRemotely</option>
      <option value="huntyourtribe">HuntYourTribe</option>
      <option value="urbanodx">RoleFinder (UrbanoDX)</option>
      <option value="jsgurujobs">JSGuruJobs</option>
      <option value="matcha">Matcha</option>
      <option value="ats">ATS boards (Greenhouse/Lever/Ashby)</option>
      <option value="firecrawl">Firecrawl</option>
      <option value="career">Career Pages</option>
      <option value="manual">Manual Scan</option>
    </select>
    <select id="linkFilter" onchange="renderJobs()">
      <option value="all">All Links</option>
      <option value="direct">Direct company links</option>
      <option value="email">Apply by email</option>
    </select>
    <select id="scoreFilter" onchange="renderJobs()">
      <option value="0">Any Score</option>
      <option value="7">Score ≥ 7</option>
      <option value="8">Score ≥ 8</option>
    </select>
  </div>
  <div class="grid" id="jobs"><div class="loader">Loading jobs…</div></div>
</div>

<!-- ─── POSTS PANEL ───────────────────────────────────────────── -->
<!-- ─── REMOTE PANEL: only remote roles someone living in India can take ─── -->
<div id="panelRemote" style="display:none">
  <div class="stats" id="remoteStats"></div>
  <div class="sub" style="margin:0 0 10px;font-size:12px;color:var(--muted)">Only remote roles open to you from India: worldwide / anywhere, APAC, or India-remote.
    Remote limited to the US, UK, EU, LATAM or any other country or city is never shown here.</div>
  <div class="controls">
    <input type="text" id="rq" placeholder="Search role, company, stack…" oninput="renderRemote()"/>
    <select id="rScope" onchange="renderRemote()">
      <option value="all">Worldwide + APAC + India remote</option>
      <option value="worldwide">🌍 Worldwide only</option>
      <option value="apac">🌏 APAC</option>
      <option value="india">🇮🇳 India remote</option>
    </select>
    <select id="rPay" onchange="renderRemote()">
      <option value="all">Any pay</option>
      <option value="usd">💵 USD-paying (stated, or a foreign company)</option>
      <option value="stated">💵 USD pay stated in the posting</option>
    </select>
    <select id="rKind" onchange="renderRemote()">
      <option value="all">Job postings + hiring posts</option>
      <option value="jobs">Job postings only</option>
      <option value="posts">Hiring posts only (founders, HN, X, Reddit)</option>
    </select>
    <select id="rSt" onchange="renderRemote()">
      <option value="all">All Statuses</option>
      <option value="new" selected>New (newest added first)</option>
      <option value="saved">Saved</option>
      <option value="applied">Applied</option>
      <option value="rejected">Rejected</option>
      <option value="deleted">Deleted</option>
    </select>
  </div>
  <div id="remoteJobs"></div>
  <div id="remotePosts"></div>
</div>

<div id="panelPosts" style="display:none">
  <div class="stats" id="postStats"></div>
  <div class="controls">
    <input type="text" id="pq" placeholder="Search poster, skill, keyword…" oninput="renderPosts()"/>
    <select id="pSrcFilter" onchange="renderPosts()">
      <option value="all">All Sources</option>
      <option value="HN">HN Who's Hiring</option>
      <option value="Reddit">Reddit</option>
      <option value="LinkedIn">LinkedIn</option>
      <option value="X/">X/Twitter</option>
    </select>
    <select id="pStFilter" onchange="renderPosts()">
      <option value="all">All Statuses</option>
      <option value="new" selected>New (newest added first)</option>
      <option value="saved">Saved</option>
      <option value="contacted">Contacted</option>
      <option value="deleted">Deleted</option>
    </select>
  </div>
  <div class="sub capbox" id="capBox" style="display:none">📥 <b>Save hiring posts from your own LinkedIn / X feed:</b>
    drag <a id="jhBm" class="bm" href="#" onclick="alert('Drag this button to your bookmarks bar, then click it while you scroll LinkedIn or X.');return false">💼 Save hiring posts</a>
    to your bookmarks bar. While scrolling LinkedIn (your feed, or a posts search like <i>hiring react developer</i> → Posts → Past week) or X,
    click it: the hiring posts on your screen are sent here, checked with the same filters, and show up within about 30 minutes.
    <span id="capNote"></span></div>
  <div class="grid" id="posts"><div class="loader">Loading posts…</div></div>
</div>

<!-- ─── FUNDED STARTUPS PANEL ─────────────────────────────────── -->
<div id="panelStartups" style="display:none">
  <div class="stats" id="stStats"></div>
  <div class="controls">
    <input type="text" id="sq" placeholder="Search startup, sector, investor, city…" oninput="renderStartups()"/>
    <select id="sTeam" aria-label="Team size" onchange="renderStartups()">
      <option value="all" selected>Any team size</option>
      <option value="focus">Teams of about 30 or fewer</option>
      <option value="tiny">👥 Tiny: under 30 people</option>
      <option value="small">👥 Small: 50 people or fewer</option>
    </select>
    <select id="sKind" aria-label="Startup category" onchange="renderStartups()">
      <option value="all" selected>All eligible startups</option>
      <option value="seed60">Seed or pre-seed · last 60 days</option>
      <option value="funded60">Funding reported · last 60 days</option>
      <option value="active">Verified openings · posted within 60 days</option>
      <option value="both60">Funded and hiring · last 60 days</option>
      <option value="funded">💰 Funding reported in last 6 months</option>
    </select>
    <select id="sRegion" aria-label="Startup region" onchange="renderStartups()">
      <option value="all" selected>Worldwide</option>
      <option value="cities">Bengaluru, Hyderabad or Pune</option>
      <option value="india">India</option>
      <option value="overseas">Outside India</option>
    </select>
    <select id="sStFilter" aria-label="Startup status" onchange="renderStartups()">
      <option value="all" selected>All visible statuses</option>
      <option value="new">New</option>
      <option value="saved">Saved</option>
      <option value="contacted">Contacted</option>
      <option value="rejected">Hidden</option>
    </select>
  </div>
  <div class="sub" id="stOpeningSummary"></div>
  <div class="grid" id="startups"><div class="loader">Loading startups…</div></div>
</div>
</div>

<!-- ─── SYNC ACROSS DEVICES (GitHub Pages copy) ─────────────── -->
<div id="syncM" onclick="if(event.target===this) closeSync()">
 <div class="cmp-win" style="width:min(600px,100%)">
  <div class="cmp-head"><span>🔄 Sync across your devices</span><button onclick="closeSync()" title="Close">✕</button></div>
  <div class="cmp-cloud show">
    <span>Applied, saved, rejected, deleted and hidden items, your sent-email log and "Find recruiters" results are saved in your
      repo, <b>encrypted with your compose key</b>, so your laptop and phone show the same list (a change reaches the other device in about a minute).
      It uses the same GitHub token and compose key as the cold-email composer: a browser set up for the composer is already set up for sync.</span>
    <b>1. This device</b> <span id="syHave"></span>
    <span>GitHub token: <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">create a fine-grained token</a>.
      Repository access: only <b id="syRepo">job-hunter</b>. Repository permissions: <b>Actions: Read and write</b>, <b>Contents: Read-only</b>.</span>
    <label>GitHub token <input id="syGhTok" type="password" placeholder="github_pat_…" autocomplete="off"/></label>
    <label>Compose key (the same on every device) <input id="syKey" type="password" placeholder="printed by setup_cloud_composer.sh" autocomplete="off"/></label>
    <button onclick="saveSync()">Save and sync</button>
    <b>2. Your phone or another computer</b>
    <span>Copy a setup link, send it to yourself (WhatsApp "Message yourself", Notes, AirDrop) and open it there once.
      The link carries your GitHub token and compose key: send it to nobody else, and delete the message after opening it.</span>
    <button onclick="copySetupLink()">Copy setup link</button>
    <label>…or paste a setup link here <input id="syPaste" placeholder="https://…/#setup=…" autocomplete="off"/></label>
    <button onclick="pasteSetup()">Use this link</button>
    <span id="syMsg" style="font-weight:600"></span>
  </div>
 </div>
</div>

<!-- ─── COLD REACH-OUT COMPOSER ──────────────────────────────── -->
<div id="cmp" onclick="if(event.target===this) closeCompose()">
 <div class="cmp-win">
  <div class="cmp-head"><span>✉ Cold reach-out</span><button onclick="closeCompose()" title="Close">✕</button></div>
  <div class="cmp-note" id="cmpNote"></div>
  <div class="cmp-cloud" id="cmpCloud">
    <b>Cloud composer setup (once per browser)</b>
    <span>1. On your Mac, run <code>./setup_cloud_composer.sh</code> once. It prints your compose key.</span>
    <span>2. Create a GitHub token: <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">github.com → fine-grained token</a>,
      repository access: only <b id="cmpRepoName">job-hunter</b>; permissions: <b>Actions: Read and write</b>, <b>Contents: Read-only</b>.</span>
    <label>GitHub token <input id="cmpGhTok" type="password" placeholder="github_pat_…" autocomplete="off"/></label>
    <label>Compose key <input id="cmpKey" type="password" placeholder="printed by setup_cloud_composer.sh" autocomplete="off"/></label>
    <span>Both stay in this browser only (localStorage). Generate and Send then run on GitHub Actions with your Claude plan and Gmail.</span>
    <button onclick="saveCloudSetup()">Save</button>
  </div>
  <div class="cmp-ctx">
    <label>Company<input id="cmpCompany"/></label>
    <label>Role<input id="cmpRole"/></label>
    <label class="full">Job link<input id="cmpLink" placeholder="https://…"/></label>
    <label>Who you're writing to
      <select id="cmpType">
        <option value="founder">Founder / co-founder</option>
        <option value="recruiter">Recruiter / HR</option>
        <option value="referral">Employee (asking for a referral)</option>
      </select></label>
    <label>Their first name<input id="cmpName" placeholder="e.g. Priya"/></label>
    <div class="gen"><button id="cmpGen" onclick="generateEmail()">✨ Generate</button>
      <select id="cmpModel" title="Model that writes the email" onchange="localStorage.setItem('jh_cmp_model',this.value)">
        <option value="sonnet">Sonnet</option><option value="opus">Opus</option><option value="haiku">Haiku</option></select>
      <select id="cmpEffort" title="Effort level" onchange="localStorage.setItem('jh_cmp_effort',this.value)">
        <option value="low">low effort</option><option value="medium">medium effort</option><option value="high">high effort</option>
        <option value="xhigh">xhigh effort</option><option value="max">max effort</option></select>
      <span id="cmpGenStatus" style="font-size:12px;color:#5f6368">Uses your ColdEmail rules; researches the company first (1–2 min).</span></div>
  </div>
  <div class="cmp-row"><span class="k">From</span><span class="v" id="cmpFrom">—</span></div>
  <div class="cmp-row"><span class="k">To</span><input id="cmpTo" placeholder="name@company.com" oninput="checkRepeat()"/></div>
  <div class="cmp-row"><span class="k">Subject</span><input id="cmpSubject"/></div>
  <div class="cmp-warn" id="cmpWarn"></div>
  <div id="cmpBody" contenteditable="true"></div>
  <div class="cmp-flags" id="cmpFlags"></div>
  <div class="cmp-att"><label><input type="checkbox" id="cmpAttach" checked/> 📎 <span id="cmpResume">resume</span></label></div>
  <div class="cmp-foot">
    <button class="send" id="cmpSend" onclick="sendEmail('send')">Send</button>
    <button class="lite" id="cmpDraft" onclick="sendEmail('draft')" title="Puts it in your Gmail Drafts; you press Send in Gmail">Save as Gmail draft</button>
    <button class="lite" onclick="openInGmail()" title="Opens Gmail's own compose window (plain text, no attachment)">Open in Gmail ↗</button>
    <button class="lite" onclick="copyEmail()">Copy</button>
    <span id="cmpStatus"></span>
  </div>
 </div>
</div>

<script>
let allJobs=[], allPosts=[], allStartups=[], META={}, tab='jobs';

const SRC_CLASS = {
  remoteok:'src-remoteok', remotive:'src-remotive', arbeitnow:'src-arbeitnow',
  himalayas:'src-himalayas', jobicy:'src-jobicy', weworkremotely:'src-wwr', ats:'src-ats',
  themuse:'src-muse', firecrawl:'src-firecrawl',
};

function renderContacts(s){
  let arr=[]; try{ arr=JSON.parse(s||'[]'); }catch(e){}
  if(!arr.length) return '';
  return `<div class="contacts"><span class="clabel">👥 Contacts:</span>`+arr.map(c=>{
    const lbl = c.kind==='profile' ? `${esc(c.role)}: ${esc(c.name||'profile')}` : `${esc(c.role)} (search)`;
    return `<a class="chip ${c.kind==='search'?'search':''}" href="${esc(c.url)}" target="_blank" rel="noopener" title="${esc(c.note)}">${lbl} ↗</a>`;
  }).join('')+`</div>`;
}

function srcClass(src){
  for(const [k,v] of Object.entries(SRC_CLASS)) if(src.includes(k)) return v;
  if(src.includes('career')) return 'src-career';
  return '';
}

function switchTab(t){
  tab=t;
  try{ localStorage.setItem('jh_tab',t); if(location.hash!=='#'+t) history.replaceState(null,'','#'+t); }catch(e){}
  ['jobs','remote','posts','startups'].forEach(x=>{
    document.getElementById('panel'+x[0].toUpperCase()+x.slice(1)).style.display = x===t?'':'none';
    document.getElementById('tab'+x[0].toUpperCase()+x.slice(1)).className='tab'+(x===t?' active':'');
  });
}

function toggleScan(){ document.getElementById('scanBox').classList.toggle('open'); }

async function syncCloud(){
  const btn=document.getElementById('syncBtn');
  btn.textContent='⏳ Syncing…'; btn.disabled=true;
  try{
    const r=await fetch('/api/sync',{method:'POST'});
    const d=await r.json();
    btn.textContent = d.ok ? ('✅ '+(d.output||'Synced')) : ('⚠️ '+(d.error||'Sync failed'));
    setTimeout(()=>{ btn.textContent='☁️ Sync Cloud'; btn.disabled=false; },5000);
  }catch(e){
    btn.textContent='☁️ Sync Cloud'; btn.disabled=false;
  }
  await refresh();
}

async function loadStartups(){
  try{ const r=await fetch('/api/startups'); allStartups=await r.json(); }catch(e){ allStartups=[]; }
  renderStartups();
}
function daysSince(d){ return d ? Math.floor((Date.now()-new Date(d).getTime())/86400000) : 999; }
// "New" lists newest-added first (created_at for jobs/posts, added for startups); ties keep the score order
function addedAt(x){ return x.added||x.created_at||''; }
function byNewest(a,b){ const x=addedAt(a), y=addedAt(b); return x<y?1:x>y?-1:0; }
function addedBadge(d){ if(!d) return ''; const h=Math.max(0,Math.floor((Date.now()-new Date(d).getTime())/3600000)), n=Math.floor(h/24);
  return `<span class="badge" title="first found ${esc(String(d).slice(0,16).replace('T',' '))} UTC">🆕 ${h<1?'added just now':h<24?'added '+h+'h ago':n===1?'added yesterday':'added '+n+'d ago'}</span>`; }
function renderStartups(){
  const q=(document.getElementById('sq').value||'').trim().toLowerCase(), teamSize=document.getElementById('sTeam').value,
        kind=document.getElementById('sKind').value, region=document.getElementById('sRegion').value,
        st=document.getElementById('sStFilter').value;
  const now=Date.now();
  const inWindow=(date,max)=>{const age=Math.floor((now-Date.parse(date))/86400000); return age>=0 && age<=max;};
  const isFunded=s=>s.funded_recent && inWindow(s.funded_on,183);
  const isFunded60=s=>isFunded(s) && inWindow(s.funded_on,60);
  const isSeed60=s=>s.seed_round?.article && inWindow(s.seed_round.funded_on,60);
  const openings=s=>(s.roles?.dev||[]).filter(r=>{
    const elapsed=now-Date.parse(r.verified_at);
    return inWindow(r.posted,60) && elapsed>=0 && elapsed<48*3600000;
  });
  const isActive=s=>openings(s).length>0;
  const matchesRegion=s=>region==='all'||(region==='cities'&&s.region_priority===0)||
        (region==='india'&&s.region_priority<=1)||(region==='overseas'&&s.region_priority===2);
  const f=allStartups.filter(s=>{
    if(s.status==='rejected' && st!=='rejected') return false;
    if(teamSize==='focus' && !s.focus_team) return false;
    if(teamSize==='tiny' && !s.tiny) return false;
    if(teamSize==='small' && !s.small) return false;
    if(!matchesRegion(s)) return false;
    if(kind==='seed60' && !isSeed60(s)) return false;
    if(kind==='funded60' && !isFunded60(s)) return false;
    if(kind==='funded' && !isFunded(s)) return false;
    if(kind==='active' && !isActive(s)) return false;
    if(kind==='both60' && !(isFunded60(s) && isActive(s))) return false;
    if(kind==='all' && !isSeed60(s) && !isFunded(s) && !isActive(s)) return false;
    if(st!=='all' && (s.status||'new')!==st) return false;
    if(q){ const hay=[s.name,s.sector,s.subsector,s.investors,s.lead,s.hq,s.country,s.description,(s.founders||[]).join(' ')].join(' ').toLowerCase(); if(!hay.includes(q)) return false; }
    return true;
  });
  const newest=s=>kind==='seed60'?s.seed_round?.funded_on:kind==='active'?openings(s).map(r=>r.posted).sort().at(-1):s.funded_on;
  f.sort((a,b)=>Number(!!b.focus_team)-Number(!!a.focus_team)||
    (a.region_priority??3)-(b.region_priority??3)||String(newest(b)||'').localeCompare(String(newest(a)||''))||byNewest(a,b));
  const counts=[0,0,0,0];
  let hiring=0;
  for(const startup of f){
    counts[isSeed60(startup)?0:isFunded60(startup)?1:isFunded(startup)?2:3]++;
    if(isActive(startup)) hiring++;
  }
  const stats=[['Matching startups', f.length], ['Seed or pre-seed · 60 days', counts[0]],
    ['Other funding · 60 days', counts[1]], ['Funding · 61–183 days', counts[2]], ['Hiring only', counts[3]]];
  document.getElementById('stStats').innerHTML=stats.map(([label,value])=>
    `<div class="stat"><div class="num">${value}</div><div class="lbl">${label}</div></div>`).join('');
  document.getElementById('stOpeningSummary').textContent=f.length?
    `${hiring} of ${f.length} matching startups have a verified opening posted in the last 60 days.`:'';
  const el=document.getElementById('startups');
  if(!f.length){ el.innerHTML='<div class="post"><div class="sub">No startups match these filters.</div></div>'; return; }
  const link=(u,t)=>u?`<a class="view-btn" href="${esc(u)}" target="_blank" rel="noopener">${t} ↗</a>`:'';
  const stPage=pageSlice('startups',f,[q,teamSize,kind,region,st].join('|'));
  el.innerHTML=pagerHtml('startups',f.length,'renderStartups')+stPage.map(s=>{
    const dev=openings(s), round=kind==='seed60'?s.seed_round:s;
    const founders=(s.founder_links||[]).map(x=> x.url ? `<a href="${esc(x.url)}" target="_blank">${esc(x.name)} (LinkedIn)</a>` : `${esc(x.name)} <a href="${esc(x.search)}" target="_blank" style="opacity:.7">(search)</a>`).join(' · ');
    const team=(s.profiles||[]).filter(p=>p.role!=='Founder').slice(0,4).map(p=>`<a href="${esc(p.url)}" target="_blank">${esc(p.name||'profile')}</a>`).join(' · ');
    const emails=(s.emails||[]).map(e=>`<a href="mailto:${esc(e.email)}">${esc(e.email)}</a> <span class="badge" style="font-size:10px">${esc(e.type)}</span>`).join(' ');
    return `<div class="job">
  <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
    <div><div class="post-name">${esc(s.name)}</div>
      <div class="sub">${esc([s.sector,s.subsector,s.model].filter(Boolean).join(' · '))}${s.hq||s.country?' · 📍 '+esc(s.hq||s.country):''}${s.founded?' · since '+esc(s.founded):''}</div></div>
    <div class="badges"><span class="badge score">⭐ ${s.score||0}/10</span>
      ${round.funded_on?`<span class="badge direct">💰 ${esc(round.amount||'undisclosed')} ${esc(round.round||'')}</span><span class="badge">📅 ${esc(round.funded_on)}</span>`
                   :`<span class="badge direct">${s.source==='yc'?'🟧 YC '+esc(s.round||''):esc(s.source||'startup')}</span>`}${s.size&&(s.size.count||s.size.range)?`<span class="badge" title="${esc(s.size.label||'Public profile estimate')}">👥 ${esc(s.size.range||s.size.count)}${s.size.source?' <a href="'+esc(s.size.source)+'" target="_blank" rel="noopener">source</a>':''}</span>`:''}${addedBadge(s.added)}${statusBadge(s.status||'new')}${outreachBadge('startup',s.key)}</div>
  </div>
  ${s.description?`<div class="reason">${esc(s.description.slice(0,260))}</div>`:''}
  <div class="meta">${s.investors?`<span>🏦 ${esc(s.investors)}</span>`:''}</div>
  <div class="meta" style="flex-direction:column;align-items:flex-start;gap:4px">
    ${founders?`<span>👤 Founders: ${founders}</span>`:''}
    ${team?`<span>🧑‍💻 Team on their site: ${team}</span>`:''}
    ${emails?`<span>✉ ${emails}</span>`:''}
    <span>🔎 <a href="${esc(s.recruiter_search||'')}" target="_blank">Find their recruiter / HR on LinkedIn</a></span>
  </div>
  ${dev.length?`<div class="notes">🟢 Verified openings (${dev.length}): ${dev.map(r=>`<a href="${esc(r.url)}" target="_blank">${esc(r.title)}</a>${r.location?' ('+esc(r.location)+')':''} <span style="opacity:.7">· posted ${esc(r.posted)} · checked ${esc(r.verified_at.slice(0,10))}</span>`).join(' · ')}</div>`
             : '<div class="notes">No verified matching opening.</div>'}
  ${(s.hiring_posts||[]).map(p=>`<div class="notes">📢 Hiring post ${esc(p.date||'')}: ${esc(p.text.slice(0,160))}… <a href="${esc(p.url)}" target="_blank">View ↗</a></div>`).join('')}
  <div class="actions">
    ${link(s.careers,'Careers page')}${link(s.website,'Website')}${link(s.product_source,'Product')}${link(s.linkedin,'LinkedIn')}${link(s.inc42,'Profile')}${link(round.article,'Funding news')}
    ${reachBtn('startup',s.key)}
    <button class="ok"   onclick="setStartupStatus('${esc(s.key)}','contacted')">✉ Contacted</button>
    <button class="warn" onclick="setStartupStatus('${esc(s.key)}','saved')">★ Save</button>
    <button class="bad"  onclick="setStartupStatus('${esc(s.key)}','rejected')">✗ Hide</button>
  </div>
</div>`;}).join('')+pagerHtml('startups',f.length,'renderStartups');
}
async function setStartupStatus(key,s){
  await fetch('/api/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:key,status:s,type:'startup'})});
  await loadStartups();
}

async function loadMeta(){ try{ META=await (await fetch('/api/meta')).json(); }catch(e){ META={}; } }

async function refresh(){
  await loadMeta(); await loadOutreach();
  await Promise.all([loadJobs(), loadPosts(), loadStartups()]);
  document.getElementById('lastScan').textContent =
    'Last refreshed: '+new Date().toLocaleTimeString()+' · '+(window.__jhNote ? window.__jhNote() : 'auto-syncs with the cloud every 10 min');
  if(IS_STATIC) syncNow();
}

async function loadJobs(){
  const r=await fetch('/api/jobs'); allJobs=await r.json();
  renderJobStats(); renderJobs(); renderRemote();
}
async function loadPosts(){
  const r=await fetch('/api/posts'); allPosts=await r.json();
  renderPostStats(); renderPosts(); renderRemote();
}

function renderJobStats(){
  const live=allJobs.filter(j=>j.status!=='deleted');          // deleted jobs are gone from the dashboard, so they don't count
  const c={total:live.length,new:0,saved:0,applied:0,rejected:0};
  live.forEach(j=>{ if(c[j.status]!==undefined) c[j.status]++; });
  const nDirect=live.filter(j=>(j.link_type||'direct')==='direct').length;
  const nEmail=live.filter(j=>j.link_type==='email').length;
  document.getElementById('jobStats').innerHTML=`
    <div class="stat"><div class="num">${nDirect}</div><div class="lbl">Direct links</div></div>
    <div class="stat"><div class="num">${nEmail}</div><div class="lbl">Apply by email</div></div>
    <div class="stat" title="Company job boards polled for new roles; grows every day through discovery"><div class="num">${META.boards||'–'}</div><div class="lbl">Companies tracked${META.new_7d?` (+${META.new_7d} this week)`:''}</div></div>
    <div class="stat"><div class="num">${c.total}</div><div class="lbl">Total Jobs</div></div>
    <div class="stat"><div class="num">${c.new}</div><div class="lbl">New</div></div>
    <div class="stat"><div class="num">${c.saved}</div><div class="lbl">Saved</div></div>
    <div class="stat"><div class="num">${c.applied}</div><div class="lbl">Applied</div></div>
    <div class="stat"><div class="num">${c.rejected}</div><div class="lbl">Rejected</div></div>`;
}
function renderPostStats(){
  const live=allPosts.filter(p=>p.status!=='deleted');
  const c={total:live.length,new:0,saved:0,contacted:0};
  live.forEach(p=>{ if(c[p.status]!==undefined) c[p.status]++; });
  document.getElementById('postStats').innerHTML=`
    <div class="stat"><div class="num">${c.total}</div><div class="lbl">Total Posts</div></div>
    <div class="stat"><div class="num">${c.new}</div><div class="lbl">New</div></div>
    <div class="stat"><div class="num">${c.saved}</div><div class="lbl">Saved</div></div>
    <div class="stat"><div class="num">${c.contacted}</div><div class="lbl">Contacted</div></div>`;
}

function esc(s){ return String(s||'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }
const PAGE_SIZE=20, PG={jobs:1,remote:1,posts:1,startups:1}, PSIG={};
function pageSlice(key,arr,sig){
  if(PSIG[key]!==sig){ PSIG[key]=sig; PG[key]=1; }
  const pages=Math.max(1,Math.ceil(arr.length/PAGE_SIZE)); if(PG[key]>pages) PG[key]=pages;
  return arr.slice((PG[key]-1)*PAGE_SIZE, PG[key]*PAGE_SIZE);
}
function pagerHtml(key,total,fn){
  const pages=Math.max(1,Math.ceil(total/PAGE_SIZE)); if(pages<=1) return '';
  const p=PG[key];
  return `<div style="display:flex;gap:10px;align-items:center;justify-content:center;margin:12px 0">
    <button class="sec" ${p<=1?'disabled':''} onclick="goPage('${key}',-1,'${fn}')">← Prev</button>
    <span style="font-size:13px">Page ${p} of ${pages} · ${total} results</span>
    <button class="sec" ${p>=pages?'disabled':''} onclick="goPage('${key}',1,'${fn}')">Next →</button></div>`;
}
function goPage(key,d,fn){ PG[key]+=d; window[fn](); window.scrollTo({top:0,behavior:'smooth'}); }
function statusBadge(s){ return `<span class="badge s${s[0]}">${esc(s.toUpperCase())}</span>`; }

function renderJobs(){
  const q   = document.getElementById('q').value.toLowerCase();
  const st  = document.getElementById('stFilter').value;
  const cat = document.getElementById('catFilter').value;
  const src = document.getElementById('srcFilter').value;
  const minScore = parseInt(document.getElementById('scoreFilter').value)||0;
  const lk  = document.getElementById('linkFilter').value;

  const f = allJobs.filter(j=>{
    if(j.status==='deleted' && st!=='deleted') return false;
    if(st!=='all' && j.status!==st) return false;
    if(cat!=='all' && j.role_category!==cat) return false;
    if(src!=='all' && !j.discovery_source.toLowerCase().includes(src)) return false;
    if(minScore && j.match_score < minScore) return false;
    if(lk!=='all' && (j.link_type||'direct')!==lk) return false;
    if(q){
      const hay=`${j.company} ${j.title} ${j.location} ${j.match_reason} ${j.discovery_source} ${j.salary}`.toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });

  if(st==='new') f.sort(byNewest);
  const el=document.getElementById('jobs');
  if(!f.length){ el.innerHTML='<div class="job"><div class="sub">No jobs match current filter.</div></div>'; return; }

  const jobsPage=pageSlice('jobs',f,[q,st,cat,src,minScore,lk].join('|'));
  el.innerHTML=pagerHtml('jobs',f.length,'renderJobs')+jobsPage.map(jobCard).join('')+pagerHtml('jobs',f.length,'renderJobs');
}

const SCOPE_LBL={worldwide:'🌍 Remote · worldwide',apac:'🌏 Remote · APAC',india:'🇮🇳 Remote · India'};
function jobCard(j){ return `
<div class="job">
  <div class="jt">
    <div>
      <div class="job-title">${esc(j.title)}</div>
      <div class="company">${esc(j.company)}</div>
      ${(j.founder_name||j.founder_linkedin||j.founder_email)?`
      <div class="founder-row">
        👤 ${esc(j.founder_name||'Hiring Contact')}
        ${j.founder_linkedin?`· <a href="${esc(j.founder_linkedin)}" target="_blank" style="color:#93c5fd">LinkedIn ↗</a>`:''}
        ${j.founder_email?`· <a href="mailto:${esc(j.founder_email)}" style="color:#93c5fd">${esc(j.founder_email)}</a>`:''}
        ${j.hiring_post_url?`· <a href="${esc(j.hiring_post_url)}" target="_blank" style="color:#93c5fd">Post ↗</a>`:''}
      </div>`:''}
    </div>
    <div class="badges">
      <span class="badge score">⭐ ${j.match_score}/10</span>
      <span class="badge ${j.link_type==='email'?'board':'direct'}">${j.link_type==='email'?'✉ apply by email':'✅ direct link'}</span>
      ${j.locked?'<span class="badge lock">🔒 may need login</span>':''}
      <span class="badge">${esc(j.role_category)}</span>
      ${SCOPE_LBL[j.remote_scope]?`<span class="badge direct">${SCOPE_LBL[j.remote_scope]}</span>`:''}${j.pay_usd==='stated'?'<span class="badge direct" title="the posting names a USD salary">💵 USD pay</span>':j.pay_usd==='foreign'?'<span class="badge" title="most roles on this company\'s own job board are outside India: a foreign company">🌐 Foreign company</span>':''}
      ${addedBadge(j.created_at)}${statusBadge(j.status)}${outreachBadge('job',j.id)}
      <span class="badge ${srcClass(j.discovery_source)}" style="font-size:10px">${esc(j.discovery_source.split(':')[0])}</span>
    </div>
  </div>
  <div class="meta">
    <span>📍 ${esc(j.location||'Remote')}</span>
    <span>🧑‍💻 ${esc(j.experience_req||'not stated')}</span>
    ${j.salary?`<span>💰 ${esc(j.salary)}</span>`:''}
    ${j.posted_date?`<span>📅 ${esc(j.posted_date)}</span>`:''}
  </div>
  <div class="reason">${esc(j.match_reason)}</div>
  ${(j.also||[]).length?`<div class="meta"><span>🔁 Also listed: ${j.also.map((a,i)=>`<a href="${esc(a.url)}" target="_blank" rel="noopener">link ${i+2}</a>${a.location?' ('+esc(a.location.slice(0,40))+')':''}`).join(' · ')}</span></div>`:''}
  ${jobPeople(j)}
  ${j.notes?`<div class="notes">${esc(j.notes)}</div>`:''}
  <div class="actions">
    ${j.link_type==='email'
      ? `<a class="apply-btn" href="mailto:${esc(j.apply_email)}?subject=${encodeURIComponent('Application: '+j.title)}">✉ Email ${esc(j.apply_email)}</a>`
        +(j.board_url?`<a class="view-btn" href="${esc(j.board_url)}" target="_blank" rel="noopener" title="Where this job was found: open it to check the posting is real">🔗 Source: ${esc(srcLabel(j.board_url))} ↗</a>`:'<span class="badge">⚠ no source link</span>')
      : `<a class="apply-btn" href="${esc(j.direct_apply_url)}" target="_blank" rel="noopener">Direct Apply ↗</a>${j.apply_email?`<a class="view-btn" href="mailto:${esc(j.apply_email)}">✉ ${esc(j.apply_email)}</a>`:''}`}
    ${j.link_status==='unverified'?'<span class="badge">couldn\'t verify page is live</span>':''}
    ${reachBtn('job',j.id)}
    <button class="ok"   onclick="setJobStatus(${j.id},'applied')">✓ Applied</button>
    <button class="warn" onclick="setJobStatus(${j.id},'saved')">★ Save</button>
    <button class="bad"  onclick="setJobStatus(${j.id},'rejected')">✗ Reject</button>
    <button class="sec"  onclick="setJobStatus(${j.id},'deleted')" title="Remove from the dashboard">🗑 Delete</button>
  </div>
</div>`; }

function srcLabel(u){ try{ const h=new URL(u).hostname.replace(/^www\./,'');
  if(h.endsWith('linkedin.com')) return /\/jobs\/view\//.test(u)?'LinkedIn job post':'LinkedIn post';
  return h; }catch(e){ return 'job page'; } }

function remoteLive(){ return allJobs.filter(j=>SCOPE_LBL[j.remote_scope]); }
const payOk=(x,pay)=>pay==='all' || (pay==='stated' ? x.pay_usd==='stated' : !!x.pay_usd);
function renderRemote(){
  const all=remoteLive(), live=all.filter(j=>j.status!=='deleted');
  const rposts=(allPosts||[]).filter(p=>SCOPE_LBL[p.remote_scope]), livePosts=rposts.filter(p=>p.status!=='deleted');
  const both=[...live,...livePosts], by=k=>both.filter(j=>j.remote_scope===k).length;
  document.getElementById('remoteStats').innerHTML=`
    <div class="stat"><div class="num">${live.length}</div><div class="lbl">Remote job postings</div></div>
    <div class="stat"><div class="num">${livePosts.length}</div><div class="lbl">📢 Remote hiring posts</div></div>
    <div class="stat"><div class="num">${by('worldwide')}</div><div class="lbl">🌍 Worldwide</div></div>
    <div class="stat"><div class="num">${by('apac')}</div><div class="lbl">🌏 APAC</div></div>
    <div class="stat"><div class="num">${by('india')}</div><div class="lbl">🇮🇳 India remote</div></div>
    <div class="stat"><div class="num">${both.filter(x=>x.pay_usd).length}</div><div class="lbl">💵 USD-paying</div></div>`;
  const q=document.getElementById('rq').value.toLowerCase(), sc=document.getElementById('rScope').value, st=document.getElementById('rSt').value,
        pay=document.getElementById('rPay').value, kind=document.getElementById('rKind').value;
  const f=kind==='posts'?[]:all.filter(j=>{
    if(j.status==='deleted' && st!=='deleted') return false;
    if(st!=='all' && j.status!==st) return false;
    if(sc!=='all' && j.remote_scope!==sc) return false;
    if(!payOk(j,pay)) return false;
    if(q && !`${j.company} ${j.title} ${j.location} ${j.match_reason}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const pf=kind==='jobs'?[]:rposts.filter(p=>{
    if(p.status==='deleted' && st!=='deleted') return false;
    if(st!=='all' && st!=='applied' && st!=='rejected' && p.status!==st) return false;
    if(sc!=='all' && p.remote_scope!==sc) return false;
    if(!payOk(p,pay)) return false;
    if(q && !`${p.poster_name} ${p.poster_role} ${p.post_text}`.toLowerCase().includes(q)) return false;
    return true;
  });
  if(st==='new'){ f.sort(byNewest); pf.sort(byNewest); }
  const el=document.getElementById('remoteJobs'), pel=document.getElementById('remotePosts');
  if(!f.length) el.innerHTML=kind==='posts'?'':'<div class="job"><div class="sub">No remote job postings match this filter yet.</div></div>';
  else{ const page=pageSlice('remote',f,[q,sc,st,pay,kind].join('|'));
    el.innerHTML=pagerHtml('remote',f.length,'renderRemote')+page.map(jobCard).join('')+pagerHtml('remote',f.length,'renderRemote'); }
  pel.innerHTML=pf.length?`<h3 style="margin:18px 0 8px;font-size:15px">📢 Remote hiring posts: founders and recruiters hiring directly (${pf.length})</h3>`+pf.slice(0,60).map(postCard).join('')
               :(kind==='posts'?'<div class="post"><div class="sub">No remote hiring posts match this filter yet.</div></div>':'');
}

function renderPosts(){
  const q   = document.getElementById('pq').value.toLowerCase();
  const src = document.getElementById('pSrcFilter').value;
  const st  = document.getElementById('pStFilter').value;

  const f = allPosts.filter(p=>{
    if(p.status==='deleted' && st!=='deleted') return false;
    if(st!=='all' && p.status!==st) return false;
    if(src!=='all' && !p.source.includes(src)) return false;
    if(q){
      const hay=`${p.poster_name} ${p.poster_role} ${p.post_text} ${p.skills_found}`.toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });

  if(st==='new') f.sort(byNewest);
  const el=document.getElementById('posts');
  if(!f.length){ el.innerHTML='<div class="post"><div class="sub">No posts match current filter.</div></div>'; return; }

  const postsPage=pageSlice('posts',f,[q,src,st].join('|'));
  el.innerHTML=pagerHtml('posts',f.length,'renderPosts')+postsPage.map(postCard).join('')+pagerHtml('posts',f.length,'renderPosts');
}
function postCard(p){ return `
<div class="post">
  <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
    <div class="post-src">${esc(p.source)}${p.posted_at?' · '+esc(p.posted_at):''}</div>
    <div class="badges">${SCOPE_LBL[p.remote_scope]?`<span class="badge direct">${SCOPE_LBL[p.remote_scope]}</span>`:''}${p.pay_usd?'<span class="badge direct">💵 USD pay</span>':''}${addedBadge(p.created_at)}${statusBadge(p.status)}${outreachBadge('post',p.id)}</div>
  </div>
  <div class="post-name">${esc(p.poster_name||'Anonymous')}</div>
  <div class="post-role">${esc(p.poster_role)}</div>
  ${p.skills_found?`<div class="post-skills">🛠 ${esc(p.skills_found)}</div>`:''}
  ${p.location?`<div style="font-size:11px;color:var(--muted)">📍 ${esc(p.location)}</div>`:''}
  <div class="post-body" id="pb${p.id}">${esc(p.post_text)}</div>
  <div class="pactions">
    <a class="view-btn" href="${esc(p.post_url)}" target="_blank" rel="noopener">View Post ↗</a>
    ${p.poster_url&&p.poster_url!==p.post_url?`<a class="view-btn" href="${esc(p.poster_url)}" target="_blank">Profile ↗</a>`:''}
    ${reachBtn('post',p.id)}
    <button class="ok"   onclick="setPStatus(${p.id},'contacted')" style="font-size:12px">✉ Contacted</button>
    <button class="warn" onclick="setPStatus(${p.id},'saved')"     style="font-size:12px">★ Save</button>
    <button class="sec"  onclick="document.getElementById('pb${p.id}').classList.toggle('exp')" style="font-size:12px">▼ More</button>
    <button class="sec"  onclick="setPStatus(${p.id},'deleted')" style="font-size:12px">🗑 Delete</button>
  </div>
</div>`; }

/* ─── cold reach-out composer ─── */
let CMP_CFG=null, OUTREACH=[], CMP={};
const IS_STATIC = typeof window.__jhNote === 'function';          // the GitHub Pages copy (no server behind it)
async function loadOutreach(){
  if(IS_STATIC){ try{ OUTREACH=JSON.parse(localStorage.getItem('jh_outreach')||'[]'); }catch(e){ OUTREACH=[]; } return; }
  try{ const d=await (await fetch('/api/outreach')).json(); OUTREACH=Array.isArray(d)?d:[]; }catch(e){ OUTREACH=[]; } }
/* cloud composer: encrypted request → GitHub Actions → encrypted result on the `compose` branch */
function ghRepo(){ const saved=localStorage.getItem('jh_gh_repo'); if(saved) return saved;
  const owner=location.hostname.split('.')[0], name=location.pathname.split('/').filter(Boolean)[0]||'job-hunter';
  return owner+'/'+name; }
function cloudReady(){ return IS_STATIC && !!localStorage.getItem('jh_gh_token') && !!localStorage.getItem('jh_compose_key'); }
function saveCloudSetup(){
  const t=document.getElementById('cmpGhTok').value.trim(), k=document.getElementById('cmpKey').value.trim();
  if(t) localStorage.setItem('jh_gh_token',t); if(k) localStorage.setItem('jh_compose_key',k);
  document.getElementById('cmpCloud').className='cmp-cloud'; syncNow(); importFromHash();
  openCompose(CMP.type,CMP.id,true);
}
function toggleCloudSetup(){ const c=document.getElementById('cmpCloud'); c.className=c.className.includes('show')?'cmp-cloud':'cmp-cloud show';
  document.getElementById('cmpRepoName').textContent=ghRepo(); }
const _b64=u=>{ let s=''; for(let i=0;i<u.length;i+=0x8000) s+=String.fromCharCode.apply(null,u.subarray(i,i+0x8000)); return btoa(s); }, _unb64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
async function _ckKey(pass,salt,iter){ const base=await crypto.subtle.importKey('raw',new TextEncoder().encode(pass),'PBKDF2',false,['deriveKey']);
  return crypto.subtle.deriveKey({name:'PBKDF2',salt,iterations:iter,hash:'SHA-256'},base,{name:'AES-GCM',length:256},false,['encrypt','decrypt']); }
async function ckEnc(obj,pass){ const salt=crypto.getRandomValues(new Uint8Array(16)), iv=crypto.getRandomValues(new Uint8Array(12)), iter=100000;
  const k=await _ckKey(pass,salt,iter); const ct=new Uint8Array(await crypto.subtle.encrypt({name:'AES-GCM',iv},k,new TextEncoder().encode(JSON.stringify(obj))));
  return JSON.stringify({v:1,iter,salt:_b64(salt),iv:_b64(iv),ct:_b64(ct)}); }
async function ckDec(b,pass){ const k=await _ckKey(pass,_unb64(b.salt),b.iter||250000);
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({name:'AES-GCM',iv:_unb64(b.iv)},k,_unb64(b.ct)))); }
async function cloudCall(action,payload,onTick){
  const tok=localStorage.getItem('jh_gh_token'), key=localStorage.getItem('jh_compose_key'), repo=ghRepo();
  const req=(Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,10)).toLowerCase();
  const enc=await ckEnc({...payload,action,req},key);
  const H={'Authorization':'Bearer '+tok,'X-GitHub-Api-Version':'2022-11-28'};
  const r=await fetch(`https://api.github.com/repos/${repo}/actions/workflows/compose.yml/dispatches`,
    {method:'POST',headers:{...H,'Accept':'application/vnd.github+json','Content-Type':'application/json'},body:JSON.stringify({ref:'main',inputs:{req,payload:enc}})});
  if(r.status!==204) throw new Error(`GitHub didn't start the run (${r.status}): ${(await r.text()).slice(0,160)}`);
  const t0=Date.now();
  while(Date.now()-t0<12*60*1000){
    await new Promise(res=>setTimeout(res,5000)); if(onTick) onTick(Math.round((Date.now()-t0)/1000));
    const q=await fetch(`https://api.github.com/repos/${repo}/contents/results/${req}.json?ref=compose&_=${Date.now()}`,
      {headers:{...H,'Accept':'application/vnd.github.raw+json'},cache:'no-store'});
    if(q.status===200){ const blob=JSON.parse(await q.text()); return blob.ct ? await ckDec(blob,key) : blob; }
    if(q.status===401||q.status===403) throw new Error('GitHub token rejected ('+q.status+'): check its permissions');
  }
  throw new Error('no result after 12 minutes: look at the "Cold email composer" runs in the repo\'s Actions tab');
}
/* ─── cross-device sync (GitHub Pages copy) ───
   Applied / saved / rejected / deleted / hidden marks, the sent-email log and "Find recruiters" results live in ONE file,
   sync/state.json on the repo's `compose` branch, encrypted with your compose key. Browsers read it with the same GitHub
   token the composer uses; changes are written by the "Dashboard sync" workflow (the token never needs write access).
   Each mark carries the time it changed; when two devices disagree, the newer change wins. */
const GH_API=()=>localStorage.getItem('jh_gh_api')||'https://api.github.com';      // jh_gh_api: only for local tests
let SYNC={busy:false,again:false,at:0,err:'',timer:null,pending:0,sent:'',sentAt:0,check:null};
window.__jhSyncSoon=()=>{ if(!IS_STATIC) return; clearTimeout(SYNC.timer); SYNC.timer=setTimeout(syncNow,2500); };       // a burst of clicks → one batch
const _lsj=(k,d)=>{ try{ const v=JSON.parse(localStorage.getItem(k)); return v==null?d:v; }catch(e){ return d; } };
function syncLocal(){
  const marks=_lsj('jh_marks',{}), ts=_lsj('jh_mark_ts',{}), del=new Set(_lsj('jh_deleted_urls',[])), m={};
  for(const k in marks) m[k]=[marks[k], ts[k]||1];                        // marks from before sync existed count as oldest
  for(const k in ts) if(k[0]==='u') m[k]=[del.has(k.slice(1))?'deleted':'kept', ts[k]];
  for(const u of del) if(!m['u'+u]) m['u'+u]=['deleted',1];
  return {v:1, m, o:_lsj('jh_outreach',[]), r:_lsj('jh_recruiters',{}), e:_lsj('jh_cmp_drafts',{})};
}
function syncWriteLocal(st){
  const marks={}, ts={}, del=[];
  for(const k in st.m){ const [s,t]=st.m[k]; ts[k]=t; if(k[0]==='u'){ if(s==='deleted') del.push(k.slice(1)); } else marks[k]=s; }
  localStorage.setItem('jh_marks',JSON.stringify(marks)); localStorage.setItem('jh_mark_ts',JSON.stringify(ts));
  localStorage.setItem('jh_deleted_urls',JSON.stringify(del)); localStorage.setItem('jh_outreach',JSON.stringify(st.o));
  localStorage.setItem('jh_recruiters',JSON.stringify(st.r)); localStorage.setItem('jh_cmp_drafts',JSON.stringify(st.e||{}));
}
const _oid=e=>[e.ref_type,e.ref_id,e.to_email,e.mode,e.at].join('|');
function syncMerge(a,b){
  const m={...(a.m||{})}; for(const k in (b.m||{})) if(!m[k] || b.m[k][1]>m[k][1]) m[k]=b.m[k];
  const seen=new Set(), o=[]; for(const e of [...(a.o||[]),...(b.o||[])]){ const id=_oid(e); if(!seen.has(id)){ seen.add(id); o.push(e); } }
  o.sort((x,y)=>String(y.at||'').localeCompare(String(x.at||'')));
  const r={}, cut=Date.now()-REC_TTL;
  for(const src of [a.r||{},b.r||{}]) for(const k in src){ const v=src[k]; if(v && (v.t||0)>cut && (!r[k] || v.t>r[k].t)) r[k]=v; }
  const e={}, ecut=Date.now()-DRAFT_TTL;      // email drafts: the newest edit of each card wins; a cleared one stays cleared (gone)
  for(const src of [a.e||{},b.e||{}]) for(const k in src){ const v=src[k]; if(v && (v.t||0)>ecut && (!e[k] || v.t>e[k].t)) e[k]=v; }
  return {v:1, m, o:o.slice(0,2000), r, e};
}
function syncSig(st){ return JSON.stringify([Object.keys(st.m).sort().map(k=>[k,st.m[k]]), st.o.map(_oid), Object.keys(st.r).sort().map(k=>[k,st.r[k].t]), Object.keys(st.e||{}).sort().map(k=>[k,st.e[k].t])]); }
async function _gz(s){ if(!window.CompressionStream) return null;
  return _b64(new Uint8Array(await new Response(new Blob([s]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer())); }
async function _gunz(b){ return await new Response(new Blob([_unb64(b)]).stream().pipeThrough(new DecompressionStream('gzip'))).text(); }
function gh(path,opt={}){
  return fetch(GH_API()+path,{...opt,cache:'no-store',headers:{'Authorization':'Bearer '+localStorage.getItem('jh_gh_token'),
    'Accept':opt.accept||'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28',...(opt.body?{'Content-Type':'application/json'}:{})}}); }
function ghErr(r,what){
  if(r.status===401) return new Error('GitHub rejected the token (401). Paste a new one in Sync setup');
  if(r.status===403) return new Error(`GitHub refused to ${what} (403): the token needs Actions: Read and write and Contents: Read-only`);
  return new Error(`GitHub answered ${r.status} when trying to ${what}`); }
const SYNC_PATH='sync/state.json';                     // on the `compose` branch, written only by the "Dashboard sync" workflow
async function syncRead(){                             // → the shared state, or null before the first save
  const r=await gh(`/repos/${ghRepo()}/contents/${SYNC_PATH}?ref=compose&_=${Date.now()}`,{accept:'application/vnd.github.raw+json'});
  if(r.status===404) return null;
  if(r.status!==200) throw ghErr(r,'read the synced data');
  let obj; try{ obj=await ckDec(JSON.parse(await r.text()), localStorage.getItem('jh_compose_key')); }
  catch(e){ throw new Error("can't unlock the synced data: this browser's compose key is different from your other device's"); }
  return obj.z ? JSON.parse(await _gunz(obj.z)) : obj;
}
function syncDelta(remote,st){                         // what this browser has that the shared copy doesn't (yet)
  const d={v:1,m:{},o:[],r:{},e:{}}, rm=remote.m||{}, rr=remote.r||{}, re_=remote.e||{};
  for(const k in st.m) if(!rm[k] || st.m[k][1]>rm[k][1]) d.m[k]=st.m[k];
  const ids=new Set((remote.o||[]).map(_oid)), full=(remote.o||[]).length>=2000, oldest=full?String(remote.o[remote.o.length-1].at||''):'';
  for(const e of st.o) if(!ids.has(_oid(e)) && !(full && String(e.at||'')<=oldest)) d.o.push(e);
  for(const k in st.r) if(!rr[k] || st.r[k].t>rr[k].t) d.r[k]=st.r[k];
  for(const k in (st.e||{})) if(!re_[k] || st.e[k].t>re_[k].t) d.e[k]=st.e[k];
  return d;
}
const syncCount=d=>Object.keys(d.m).length+d.o.length+Object.keys(d.r).length+Object.keys(d.e||{}).length;
async function syncEncode(d){ let z=null; try{ z=await _gz(JSON.stringify(d)); }catch(e){}
  return await ckEnc(z?{z}:d, localStorage.getItem('jh_compose_key')); }
function syncSplit(d){
  const items=[...Object.keys(d.m).map(k=>['m',k]),...d.o.map((e,i)=>['o',i]),...Object.keys(d.r).map(k=>['r',k]),...Object.keys(d.e||{}).map(k=>['e',k])], h=Math.ceil(items.length/2);
  const mk=part=>{ const x={v:1,m:{},o:[],r:{},e:{}}; for(const [t,k] of part){ if(t==='m') x.m[k]=d.m[k]; else if(t==='o') x.o.push(d.o[k]); else if(t==='e') x.e[k]=d.e[k]; else x.r[k]=d.r[k]; } return x; };
  return [mk(items.slice(0,h)), mk(items.slice(h))];
}
async function syncPush(d){                            // one encrypted batch → the "Dashboard sync" workflow merges it in
  const enc=await syncEncode(d);
  if(enc.length>60000 && syncCount(d)>1){ for(const part of syncSplit(d)) await syncPush(part); return; }
  const req=(Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,10)).toLowerCase();
  const r=await gh(`/repos/${ghRepo()}/actions/workflows/sync.yml/dispatches`,{method:'POST',body:JSON.stringify({ref:'main',inputs:{req,payload:enc}})});
  if(r.status!==204) throw ghErr(r,'start the sync run');
}
async function syncNow(){
  if(!IS_STATIC) return;
  if(!cloudReady()){ syncBadge(); return; }
  if(SYNC.busy){ SYNC.again=true; return; }
  SYNC.busy=true; syncBadge();
  try{
    const remote=(await syncRead()) || {v:1,m:{},o:[],r:{},e:{}};
    const local=syncLocal(), merged=syncMerge(remote,local), sig=syncSig(merged);   // no await from here to the local write,
    const changedHere=sig!==syncSig(local); if(changedHere) syncWriteLocal(merged);  // so a click can't be lost in between
    if(changedHere) await syncRedraw();
    const delta=syncDelta(remote,merged); SYNC.pending=syncCount(delta);
    if(SYNC.pending){                                  // send it; resend if the shared copy still lacks it 2 minutes later
      const dsig=syncSig(syncMerge(delta,{}));
      if(dsig!==SYNC.sent || Date.now()-SYNC.sentAt>120000){ await syncPush(delta); SYNC.sent=dsig; SYNC.sentAt=Date.now(); }
      clearTimeout(SYNC.check); SYNC.check=setTimeout(syncNow,45000);
    }
    SYNC.at=Date.now(); SYNC.err='';
  }catch(e){ SYNC.err=String(e && e.message || e); }
  SYNC.busy=false; syncBadge();
  if(SYNC.again){ SYNC.again=false; syncNow(); }
}
async function syncRedraw(){ await loadOutreach(); await Promise.all([loadJobs(), loadPosts(), loadStartups()]); }
function syncBadge(){
  const el=document.getElementById('syncState'); if(!el) return;
  if(!IS_STATIC){ el.style.display='none'; return; }
  el.style.display='';
  const link='<a onclick="openSync()">Sync setup</a>';
  el.innerHTML = !cloudReady() ? `📱 Your marks are saved in this browser only. <a onclick="openSync()">Sync across your devices</a>`
    : SYNC.busy ? '🔄 Syncing…'
    : SYNC.err ? `⚠️ Not synced: ${esc(SYNC.err)} · ${link}`
    : SYNC.pending ? `⏳ Saving ${SYNC.pending} change${SYNC.pending>1?'s':''} for your other devices (about a minute) · ${link}`
    : SYNC.at ? `✅ Synced across your devices · ${new Date(SYNC.at).toLocaleTimeString()} · ${link}` : `🔄 Sync starting… · ${link}`;
  el.className='sub sync'+(SYNC.err||!cloudReady()?' warn':'');
}
function openSync(){
  document.getElementById('syRepo').textContent=ghRepo(); document.getElementById('syMsg').textContent='';
  document.getElementById('syGhTok').value=''; document.getElementById('syKey').value='';
  document.getElementById('syHave').textContent = cloudReady() ? 'This browser is set up. Paste new values only to replace them.' : 'This browser is not set up yet.';
  document.getElementById('syncM').classList.add('open');
}
function closeSync(){ document.getElementById('syncM').classList.remove('open'); }
function saveSync(){
  const t=document.getElementById('syGhTok').value.trim(), k=document.getElementById('syKey').value.trim();
  if(t) localStorage.setItem('jh_gh_token',t); if(k) localStorage.setItem('jh_compose_key',k);
  if(!cloudReady()){ document.getElementById('syMsg').textContent='Both the GitHub token and the compose key are needed.'; return; }
  closeSync(); syncNow(); importFromHash();
}
function setupLink(){ return location.origin+location.pathname+'#setup='+encodeURIComponent(btoa(JSON.stringify({t:localStorage.getItem('jh_gh_token'),k:localStorage.getItem('jh_compose_key')}))); }
async function copySetupLink(){
  const msg=document.getElementById('syMsg');
  if(!cloudReady()){ msg.textContent='Set this browser up first (token + compose key above).'; return; }
  const u=setupLink();
  try{ await navigator.clipboard.writeText(u); msg.textContent='✅ Copied. Send it to yourself and open it on your other device.'; }
  catch(e){ const i=document.getElementById('syPaste'); i.value=u; i.select(); msg.textContent='Copy the link from the box below.'; }
}
function useSetup(s){                             // s: a setup link or just its #setup=… part
  const m=String(s||'').match(/#setup=([^&\s]+)/); if(!m) return false;
  try{ const o=JSON.parse(atob(decodeURIComponent(m[1]))); if(!o.t||!o.k) return false;
       localStorage.setItem('jh_gh_token',o.t); localStorage.setItem('jh_compose_key',o.k); return true; }catch(e){ return false; }
}
function pasteSetup(){
  if(!useSetup(document.getElementById('syPaste').value)){ document.getElementById('syMsg').textContent="That isn't a setup link."; return; }
  document.getElementById('syPaste').value=''; closeSync(); syncNow();
}
if((location.hash||'').startsWith('#setup=')){                  // opened from a setup link: store it, then drop it from the address bar
  const ok=useSetup(location.hash); history.replaceState(null,'',location.pathname+location.search);
  if(ok) setTimeout(()=>alert('✅ This device is set up. Your marks will now sync with your other devices.'),300);
}
document.addEventListener('visibilitychange',()=>{ if(document.visibilityState==='visible') syncNow(); });
function outreachFor(type,id){ return OUTREACH.find(o=>o.ref_type===type && String(o.ref_id)===String(id)); }
function outreachBadge(type,id){ const o=outreachFor(type,id); if(!o) return '';
  return `<span class="badge sa" title="${esc(o.subject)} → ${esc(o.to_email)}">✉ ${o.mode==='sent'?'emailed':'draft'} ${esc((o.at||'').slice(5,10))}</span>`; }
function reachBtn(type,id){ return `<button class="purple" onclick="openCompose('${type}','${esc(String(id))}')" title="Write and send a cold email for this">✉ Cold reach-out</button>`; }
const EMAIL_RE=/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
function firstEmail(t){ const m=(t||'').match(EMAIL_RE)||[]; return m.find(e=>!/(example|domain|email)\.com$|\.(png|jpg|gif)$/i.test(e))||''; }
function guessType(role){ const r=(role||'').toLowerCase();
  if(/founder|\bceo\b|\bcto\b|owner|director/.test(r)) return 'founder';
  if(/recruit|talent|\bhr\b|human resources|people|hiring|acquisition/.test(r)) return 'recruiter';
  return 'recruiter'; }
function firstName(n){ n=(n||'').trim(); if(!n||/anonymous|^u\/|^@/i.test(n)) return ''; return n.split(/\s+/)[0].replace(/[^A-Za-zÀ-ɏ'-]/g,''); }

const ROLE_RE=/(?:(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|founding|associate|ai|full[\s-]?time)\s+)*(?:(?:full[\s-]?stack|front[\s-]?end|back[\s-]?end|mern(?:\s*stack)?|mean(?:\s*stack)?|react(?:\.?js)?(?:\s*native)?|node(?:\.?js)?|next\.?js|python|java(?:script)?|typescript|software|web|ui|ai|sde)(?:\s*[\/&+,-]\s*[a-z.]+)?\s+)+(?:developers?|engineers?|dev|sde|architect|programmer)(?:\s*[-–]?\s*\d)?|founding engineer|software engineer\s*[-–]\s*[a-z.\s,]+?(?=\s*[\n|(]|$)/i;
const FREE=/^(gmail|yahoo|outlook|hotmail|icloud|proton|rediffmail|live|aol)$/i;
const tc=s=>s.replace(/\b([a-z])([a-z]*)/gi,(m,a,b)=>/^(js|ui|ai|sde|mern|mean|api|aws)$/i.test(m)?m.toUpperCase():a.toUpperCase()+b.toLowerCase()).replace(/\bNode\.Js\b/,'Node.js').replace(/\bReact\.Js\b/,'React.js').replace(/\bNext\.Js\b/,'Next.js').replace(/\bJavascript\b/,'JavaScript').replace(/\bTypescript\b/,'TypeScript');
function postFacts(p){
  const text=(p.post_text||'').replace(/\r/g,''), head=text.slice(0,900), lines=text.split('\n').map(s=>s.trim()).filter(Boolean);
  let role='';
  let m=head.match(/(?:position|role|job title|designation|vacancy|opening)\s*[:\-–]\s*([^\n|(]{4,60})/i);
  if(m && ROLE_RE.test(m[1])) role=m[1].trim();
  if(!role){ const h=head.search(/hiring|looking for|open role|opening|we need|seeking|vacanc/i); m=(h>=0?head.slice(h):head).match(ROLE_RE) || head.match(ROLE_RE); if(m) role=m[0]; }
  role=role.split('\n')[0].replace(/[\s.:,\-–|*]+$/,'').replace(/^[\s*]+/,'').replace(/^(?:a|an|the)\s+/i,'').trim(); role=role?tc(role):'';
  let co=''; const bad=/^(we|our|the|a|an|this|that|team|you|your|company|hiring|urgent|opening|immediate|job|role|position)$/i;
  m=text.match(/(?:company(?:\s*name)?|organi[sz]ation|employer|client)\s*[:\-–]\s*([^\n|,(]{2,50})/i); if(m) co=m[1].trim();
  if(!co){ m=head.match(/hiring[ \t]+at[ \t]+([A-Z][\w&.'’-]*(?:[ \t]+[A-Z&][\w&.'’-]*){0,5})[ \t]*[|,.\n!]/i)||(lines[0]||'').match(/(?:engineers?|developers?|dev|sde)s?(?:[ \t]*\([^)]*\))?[ \t]+at[ \t]+([A-Z][\w&.'’-]*(?:[ \t]+[A-Z&][\w&.'’-]*){0,4})[ \t]*[.,|!]?$/i); if(m) co=m[1].trim(); }
  if(!co){ m=head.match(/([A-Z][\w&.'’-]*(?:[ \t]+[A-Z&][\w&.'’-]*){0,4}?(?:[ \t]+(?:Pvt\.?|Private|Limited|Ltd\.?|Inc\.?|LLC|LLP|Technologies|Technology|Tech|Solutions|Labs|Systems|Analytics|Software|Softech|Infotech|Digital|Group|Corp\.?)){0,3})[ \t]*,?[ \t]+(?:is|are)\s+(?:currently\s+|now\s+|actively\s+)?(?:hiring|looking|seeking|expanding|recruiting)/); if(m && !bad.test(m[1].split(' ')[0])) co=m[1].trim(); }
  if(!co && role){ const seg=lines.slice(0,3).join(' | ').split(/\s*[|•·]\s*/).map(s=>s.replace(/^[^A-Za-z0-9]+/,'').trim()).filter(Boolean);
    const i=seg.findIndex(s=>ROLE_RE.test(s)); if(i>=0 && seg[i+1] && /^[A-Z][\w&.'’ -]{1,40}$/.test(seg[i+1]) && !/hiring|remote|india|bangalore|bengaluru|hyderabad|pune|delhi|gurgaon|noida|mumbai|chennai|experience|location|years|yrs|full|part|work|apply/i.test(seg[i+1])) co=seg[i+1]; }
  if(!co){ m=head.match(/\bAt\s+([A-Z][\w&.'’-]*(?:[ \t]+[A-Z][\w&.'’-]*){0,3})[ \t]*[,.\n]/) || (p.poster_role||'').match(/(?:\bat\b|@)\s+([A-Za-z0-9][\w&.'’ -]{1,40})$/i); if(m) co=m[1].trim(); }
  if(!co){ const em=(p.dedup_key||'').match(/^mail:[^@|]+@([^|]+)\|/) ; const dom=em?em[1]:(((text.match(EMAIL_RE)||[]).find(e=>!/(example|domain|email)\.com$/i.test(e))||'').split('@')[1]||'');
    const lab=dom.split('.').filter(x=>!/^(com|in|co|org|net|io|ai|tech|app|dev)$/.test(x)).pop()||''; if(lab && !FREE.test(lab)) co=lab.charAt(0).toUpperCase()+lab.slice(1); }
  if(!co && /company page|^@|hiring$/i.test(p.poster_role||'')) co=p.poster_name||'';
  if(!co && p.co_key) co=p.co_key.charAt(0).toUpperCase()+p.co_key.slice(1);
  co=co.split('\n')[0].replace(/[\s.,|–-]+$/,'').slice(0,60);
  return {company:co, role};
}

/* a generated email is kept per card, so closing the window (back, outside click, Esc) never loses it (user, 2026-12-17) */
const DRAFT_TTL=14*864e5;
const draftKey=(t,i)=>t+'|'+i;
function draftsAll(){ try{ return JSON.parse(localStorage.getItem('jh_cmp_drafts')||'{}'); }catch(e){ return {}; } }
function draftSave(key,patch){ const all=draftsAll(); all[key]={...(all[key]||{}),...patch,t:Date.now()};
  const keep=Object.keys(all).filter(k=>Date.now()-all[k].t<DRAFT_TTL).sort((a,b)=>all[b].t-all[a].t).slice(0,60), out={}; keep.forEach(k=>out[k]=all[k]);
  try{ localStorage.setItem('jh_cmp_drafts',JSON.stringify(out)); }catch(e){}
  if(window.__jhSyncSoon) window.__jhSyncSoon(); }       // so the same email is there on your phone and every other browser
function draftGet(key){ const d=draftsAll()[key]; return d&&!d.gone&&Date.now()-d.t<DRAFT_TTL?d:null; }
function draftClear(key){ const all=draftsAll(); all[key]={gone:true,t:Date.now()}; try{ localStorage.setItem('jh_cmp_drafts',JSON.stringify(all)); }catch(e){} if(window.__jhSyncSoon) window.__jhSyncSoon(); }
function saveCurrentDraft(){
  if(!CMP||!CMP.type||CMP.type==='manual'||CMP.id===undefined) return;
  const g=x=>document.getElementById(x), body=g('cmpBody').innerHTML, has=g('cmpSubject').value.trim()||g('cmpBody').innerText.trim();
  if(!has) return;
  draftSave(draftKey(CMP.type,CMP.id),{company:g('cmpCompany').value,role:g('cmpRole').value,link:g('cmpLink').value,type:g('cmpType').value,
    name:g('cmpName').value,to:g('cmpTo').value,subject:g('cmpSubject').value,body:body,flags:g('cmpFlags').innerHTML,
    flagsOn:g('cmpFlags').className.includes('show')}); }
let _dTimer=null; const saveDraftSoon=()=>{ clearTimeout(_dTimer); _dTimer=setTimeout(saveCurrentDraft,400); };
document.addEventListener('input',e=>{ if(e.target&&/^cmp(Company|Role|Link|Name|To|Subject|Body)$/.test(e.target.id||'')) saveDraftSoon(); });
document.addEventListener('change',e=>{ if(e.target&&e.target.id==='cmpType') saveDraftSoon(); });

async function openCompose(type,id,keep){
  if(!CMP_CFG){ try{ CMP_CFG=IS_STATIC?{}:await (await fetch('/api/compose/config')).json(); }catch(e){ CMP_CFG={}; } }
  const local=!!CMP_CFG.local, cloud=cloudReady();
  if(keep){ applyComposeState(local,cloud); return; }
  let d={company:'',role:'',link:'',type:'recruiter',name:'',to:'',context:''};
  if(type==='manual'){ /* blank composer from the header: nothing is filled in and nothing gets marked after sending */ }
  else if(type==='job'){ const j=allJobs.find(x=>String(x.id)===String(id)); if(!j) return;
    d={company:j.company,role:j.title,link:j.direct_apply_url,type:j.founder_email&&!j.apply_email?'founder':'recruiter',
       name:j.founder_email&&!j.apply_email?firstName(j.founder_name):'', to:j.apply_email||j.founder_email||'',
       context:[`${j.title} at ${j.company}`, j.location&&('Location: '+j.location), j.experience_req&&('Experience: '+j.experience_req), j.salary&&('Salary: '+j.salary), j.match_reason].filter(Boolean).join('\n')};
  } else if(type==='post'){ const p=allPosts.find(x=>String(x.id)===String(id)); if(!p) return;
    const isCo=/company page|^@|hiring$/i.test(p.poster_role||'') || /^[a-z0-9.-]+$/.test(p.poster_name||'');   // a company account, not a person
    const pf=postFacts(p);             // the company and role the post itself names (user, 2026-12-17: they were left empty)
    d={company:pf.company||(isCo?(p.poster_name||''):''),role:pf.role,link:p.post_url,type:guessType(p.poster_role),name:isCo?'':firstName(p.poster_name),to:firstEmail(p.post_text),
       context:`Hiring post by ${p.poster_name||'someone'}${p.poster_role?' ('+p.poster_role+')':''} on ${p.source}:\n${p.post_text}`};
  } else { const s=allStartups.find(x=>String(x.key)===String(id)); if(!s) return;
    const dev=(s.roles&&s.roles.dev)||[], f=(s.founder_links||[])[0];
    d={company:s.name,role:dev[0]?dev[0].title:'Software Engineer (React / Node.js)',link:dev[0]?dev[0].url:(s.careers||s.website||''),
       type:'founder',name:f?firstName(f.name):'',to:((s.emails||[])[0]||{}).email||'',
       context:[`${s.name}: ${s.description||''}`, s.sector&&('Sector: '+s.sector), s.funded_on&&(`Funding: ${s.amount||''} ${s.round||''} on ${s.funded_on}`), s.investors&&('Investors: '+s.investors), dev.length&&('Open developer roles: '+dev.map(r=>r.title).join(', '))].filter(Boolean).join('\n')};
  }
  CMP={type,id,context:d.context};
  const g=x=>document.getElementById(x);
  g('cmpCompany').value=d.company||''; g('cmpRole').value=d.role||''; g('cmpLink').value=d.link||'';
  g('cmpType').value=d.type; g('cmpName').value=d.name||''; g('cmpTo').value=d.to||'';
  g('cmpSubject').value=''; g('cmpBody').innerHTML=''; g('cmpFlags').className='cmp-flags'; g('cmpStatus').textContent='';
  g('cmpModel').value=localStorage.getItem('jh_cmp_model')||CMP_CFG.model||'sonnet';
  g('cmpEffort').value=localStorage.getItem('jh_cmp_effort')||CMP_CFG.effort||'medium';
  applyComposeState(local,cloud);
  const sv=type==='manual'?null:draftGet(draftKey(type,id));
  if(sv){                              // the email you already generated / edited for this card comes back as it was
    g('cmpCompany').value=sv.company||d.company||''; g('cmpRole').value=sv.role||d.role||''; g('cmpLink').value=sv.link||d.link||'';
    if(sv.type) g('cmpType').value=sv.type; g('cmpName').value=sv.name||d.name||''; g('cmpTo').value=sv.to||d.to||'';
    g('cmpSubject').value=sv.subject||''; g('cmpBody').innerHTML=sv.body||'';
    g('cmpFlags').innerHTML=sv.flags||''; g('cmpFlags').className=sv.flagsOn?'cmp-flags show':'cmp-flags';
    g('cmpGen').textContent='✨ Generate again'; g('cmpGenStatus').textContent='Restored the email you already wrote for this. Edit it, or generate again.';
  } else { g('cmpGen').textContent='✨ Generate'; g('cmpGenStatus').textContent='Uses your ColdEmail rules; researches the company first (1–2 min).'; }
  checkRepeat();
  g('cmp').classList.add('open');
  (d.to?g('cmpName'):g('cmpTo')).focus();
}
function applyComposeState(local,cloud){
  const g=x=>document.getElementById(x), note=g('cmpNote');
  g('cmpFrom').textContent = CMP_CFG.from ? `${CMP_CFG.from_name||''} <${CMP_CFG.from}>` : (local?'set GMAIL_ADDRESS in .env':'your Gmail (from the GMAIL_ADDRESS repo secret)');
  g('cmpResume').textContent = CMP_CFG.resume || 'your resume (from the ColdEmail kit)';
  if(IS_STATIC && !cloud){ note.innerHTML='To write and send from this page, connect the cloud composer once. <a onclick="toggleCloudSetup()">Set it up</a>. Until then, use "Open in Gmail" or "Copy".'; note.className='cmp-note show'; }
  else if(IS_STATIC){ note.innerHTML='Runs on GitHub Actions with your Claude plan and Gmail (about 2–3 min). <a onclick="toggleCloudSetup()">Cloud settings</a>'; note.className='cmp-note show'; }
  else if(!CMP_CFG.can_send){ note.textContent='To send from here, add GMAIL_ADDRESS and GMAIL_APP_PASSWORD (a Gmail App Password) to .env and restart the dashboard. Until then use "Open in Gmail" or "Copy".'; note.className='cmp-note show'; }
  else if(!CMP_CFG.can_generate){ note.textContent='Generate needs the Claude Code CLI and ~/ClaudeProjects/ColdEmail/CLAUDE.md on this Mac.'; note.className='cmp-note show'; }
  else note.className='cmp-note';
  g('cmpGen').disabled=!((local&&CMP_CFG.can_generate)||cloud);
  g('cmpSend').disabled=g('cmpDraft').disabled=!((local&&CMP_CFG.can_send)||cloud);
  g('cmpAttach').disabled=!(CMP_CFG.resume||cloud);
}
function closeCompose(){ saveCurrentDraft(); document.getElementById('cmp').classList.remove('open'); }
document.addEventListener('keydown',e=>{ if(e.key==='Escape' && document.getElementById('cmp').classList.contains('open')) closeCompose(); });
function checkRepeat(){
  const to=document.getElementById('cmpTo').value.trim().toLowerCase(), w=document.getElementById('cmpWarn');
  const prev=to && OUTREACH.find(o=>o.mode==='sent' && (o.to_email||'').toLowerCase()===to);
  const same=CMP.type==='manual'?null:outreachFor(CMP.type,CMP.id);
  if(prev){ w.textContent=`You already emailed ${prev.to_email} on ${prev.at.slice(0,10)} ("${prev.subject}").`; w.className='cmp-warn show'; }
  else if(same){ w.textContent=`You already ${same.mode==='sent'?'emailed':'drafted an email to'} ${same.to_email} for this on ${same.at.slice(0,10)}.`; w.className='cmp-warn show'; }
  else w.className='cmp-warn';
}
async function generateEmail(){
  const g=x=>document.getElementById(x), btn=g('cmpGen'), st=g('cmpGenStatus');
  const gkey=CMP.type&&CMP.type!=='manual'?draftKey(CMP.type,CMP.id):null, sameCard=()=>!gkey||(CMP.type&&draftKey(CMP.type,CMP.id)===gkey);
  btn.disabled=true; const t0=Date.now(); btn.textContent='✨ Writing…';
  const tick=IS_STATIC?null:setInterval(()=>{ st.textContent=`Researching the company and writing… ${Math.round((Date.now()-t0)/1000)} s`; },1000);
  if(IS_STATIC) st.textContent='Starting a GitHub Actions run…';
  try{
    const body={company:g('cmpCompany').value, role:g('cmpRole').value, job_link:g('cmpLink').value, recipient_type:g('cmpType').value,
      first_name:g('cmpName').value, to:g('cmpTo').value, context:(CMP.context||'').slice(0,4000), model:g('cmpModel').value, effort:g('cmpEffort').value};
    const d = IS_STATIC
      ? await cloudCall('generate', body, s=>{ st.textContent=`Running on GitHub Actions… ${s} s (usually 2–3 min)`; })
      : await (await fetch('/api/compose/generate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
    if(!d.ok){ st.textContent='⚠️ '+(d.error||'failed'); return; }
    let flagsHtml='';
    if((d.flags||[]).length || (d.sources||[]).length){
      flagsHtml=((d.flags||[]).length?'<b>Before you send</b><ul>'+d.flags.map(f=>`<li>${esc(f)}</li>`).join('')+'</ul>':'')+
        ((d.sources||[]).length?'<div style="margin-top:4px">Sources: '+d.sources.map((u,i)=>`<a href="${esc(u)}" target="_blank" rel="noopener">${i+1}</a>`).join(' · ')+'</div>':'');
    }
    if(gkey) draftSave(gkey,{company:body.company||d.company||'',role:body.role||d.role||'',link:body.job_link,type:body.recipient_type,name:body.first_name,
      to:body.to,subject:d.subject||'',body:d.body_html||'',flags:flagsHtml,flagsOn:!!flagsHtml});     // kept even if the window was closed meanwhile
    if(sameCard()){
      g('cmpSubject').value=d.subject||''; g('cmpBody').innerHTML=d.body_html||'';
      if(!g('cmpCompany').value && d.company) g('cmpCompany').value=d.company;
      if(!g('cmpRole').value && d.role) g('cmpRole').value=d.role;
      const fl=g('cmpFlags'); fl.innerHTML=flagsHtml; fl.className=flagsHtml?'cmp-flags show':'cmp-flags';
      saveCurrentDraft();
    }
    st.textContent=`Done in ${Math.round((Date.now()-t0)/1000)} s with ${d.model||''} ${d.effort?'('+d.effort+')':''}. Edit anything before sending.`;
  }catch(e){ st.textContent='⚠️ '+e; }
  finally{ if(tick) clearInterval(tick); btn.disabled=false; btn.textContent='✨ Generate again'; }
}
async function sendEmail(mode,confirmRepeat){
  const g=x=>document.getElementById(x), st=g('cmpStatus');
  const payload={mode, to:g('cmpTo').value.trim(), subject:g('cmpSubject').value.trim(), body_html:g('cmpBody').innerHTML,
    attach_resume:g('cmpAttach').checked, company:g('cmpCompany').value, role:g('cmpRole').value, job_link:g('cmpLink').value,
    recipient_type:g('cmpType').value, first_name:g('cmpName').value, ref:{type:CMP.type,id:CMP.id}, confirm_repeat:!!confirmRepeat};
  if(/\[First name\]/i.test(g('cmpBody').innerText) && !confirm('The email still says "[First name]". Send anyway?')) return;
  if(IS_STATIC && mode==='send' && !confirmRepeat){
    const prev=OUTREACH.find(o=>o.mode==='sent' && (o.to_email||'').toLowerCase()===payload.to.toLowerCase());
    if(prev && !confirm(`You already emailed ${prev.to_email} on ${prev.at.slice(0,10)}. Send again?`)) return;
  }
  g('cmpSend').disabled=g('cmpDraft').disabled=true; st.textContent=mode==='send'?'Sending…':'Saving to Gmail Drafts…';
  try{
    const d = IS_STATIC
      ? await cloudCall(mode, payload, s=>{ st.textContent=`${mode==='send'?'Sending':'Saving the draft'} via GitHub Actions… ${s} s`; })
      : await (await fetch('/api/compose/send',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).json();
    if(IS_STATIC && d.ok){
      const log=JSON.parse(localStorage.getItem('jh_outreach')||'[]');
      log.unshift({ref_type:CMP.type,ref_id:String(CMP.id),to_email:payload.to,subject:payload.subject,mode:d.mode,at:new Date().toISOString()});
      localStorage.setItem('jh_outreach',JSON.stringify(log.slice(0,2000))); window.__jhSyncSoon();
      if(d.mode==='sent' && (CMP.type==='post'||CMP.type==='startup'))
        await fetch('/api/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:CMP.type==='post'?Number(CMP.id):CMP.id,status:'contacted',type:CMP.type})});
    }
    if(d.repeat){ g('cmpSend').disabled=g('cmpDraft').disabled=false;
      if(confirm(d.error+'. Send again?')) return sendEmail(mode,true); st.textContent='Not sent.'; return; }
    if(!d.ok){ st.textContent='⚠️ '+(d.error||'failed'); g('cmpSend').disabled=g('cmpDraft').disabled=false; return; }
    if(CMP.type&&CMP.type!=='manual') draftClear(draftKey(CMP.type,CMP.id));
    st.textContent = d.mode==='sent' ? `✅ Sent to ${payload.to}` : '✅ Saved in your Gmail Drafts';
    await loadOutreach();
    if(CMP.type==='post') await loadPosts(); else if(CMP.type==='startup') await loadStartups(); else renderJobs();
    setTimeout(closeCompose,1400);
  }catch(e){ st.textContent='⚠️ '+e; g('cmpSend').disabled=g('cmpDraft').disabled=false; }
}
function openInGmail(){
  const g=x=>document.getElementById(x);
  const u='https://mail.google.com/mail/?view=cm&fs=1&to='+encodeURIComponent(g('cmpTo').value.trim())+
          '&su='+encodeURIComponent(g('cmpSubject').value)+'&body='+encodeURIComponent(g('cmpBody').innerText);
  window.open(u,'_blank','noopener');
}
function copyEmail(){
  const body=document.getElementById('cmpBody').cloneNode(true);
  body.querySelectorAll('*').forEach(n=>{ n.removeAttribute('style'); n.removeAttribute('class'); });
  const html=body.innerHTML, text=document.getElementById('cmpBody').innerText;
  const h=e=>{ e.clipboardData.setData('text/html',html); e.clipboardData.setData('text/plain',text); e.preventDefault(); };
  document.addEventListener('copy',h); const ok=document.execCommand('copy'); document.removeEventListener('copy',h);
  if(!ok && navigator.clipboard && window.ClipboardItem)
    navigator.clipboard.write([new ClipboardItem({'text/html':new Blob([html],{type:'text/html'}),'text/plain':new Blob([text],{type:'text/plain'})})]);
  document.getElementById('cmpStatus').textContent='Copied the body (links kept). Subject: '+document.getElementById('cmpSubject').value;
}

/* ─── who to contact: filtered LinkedIn people searches + on-demand "Find recruiters" ─── */
const LI_INDIA='102713980';
function liPeople(ids,kw,india){ const p=new URLSearchParams();
  if(ids&&ids.length) p.set('currentCompany',JSON.stringify(ids)); if(india) p.set('geoUrn',JSON.stringify([LI_INDIA]));
  p.set('keywords',kw); p.set('origin','FACETED_SEARCH'); return 'https://www.linkedin.com/search/results/people/?'+p.toString(); }
function isIndiaLoc(l){ return /india|\(in\)|,\s*in\b|bengal|bangalore|hyderabad|mumbai|pune|chennai|delhi|gurgaon|gurugram|noida|kolkata|ahmedabad|kochi|jaipur|indore|chandigarh|coimbatore|mohali|trivandrum|karnataka|telangana|maharashtra|tamil|kerala|goa/i.test(l||''); }
function smallCo(size){ const m=(size||'').match(/^(\d[\d,]*)/); return m ? (+m[1].replace(/,/g,''))<=200 : null; }   // "51-200 employees" → small; unknown → null
function jobPeople(j){
  const ids=j.li_ids||[], india=isIndiaLoc(j.location), co=j.company||'', pre=ids.length?'':`"${co}" `, where=india?' (India)':'';
  const chips=[[`Recruiters at ${co}${where}`, liPeople(ids, pre+'recruiter OR "talent acquisition"', india)],
               [`Engineering managers${where}`, liPeople(ids, pre+'"engineering manager" OR "head of engineering" OR "tech lead"', india)]];
  const small=smallCo(j.li_size);
  if(small!==false) chips.push([small?'Founders':'Founders (if a startup)', liPeople(ids, pre+'founder OR co-founder OR CEO OR CTO', false)]);
  let prof=[]; try{ prof=JSON.parse(j.contacts||'[]').filter(c=>c.kind==='profile'); }catch(e){}
  return `<div class="contacts"><span class="clabel" title="${ids.length?'Filtered to the company\'s LinkedIn page'+(j.li_size?' ('+esc(j.li_size)+')':''):'Company page not matched yet: searching by name'}">👥 LinkedIn${ids.length?'':' (by name)'}:</span>`+
    chips.map(([l,u])=>`<a class="chip" href="${esc(u)}" target="_blank" rel="noopener">${esc(l)} ↗</a>`).join('')+
    prof.map(c=>`<a class="chip" href="${esc(c.url)}" target="_blank" rel="noopener" title="${esc(c.note)}">${c.role==='Company page'?'Company page':esc(c.role)+': '+esc(c.name||'profile')} ↗</a>`).join('')+
    `<button class="chip-btn" onclick="findRecruiters(${j.id})" title="One Google search (1 Serper credit) for this company's recruiters">🔎 Find recruiters</button>`+
    `<button class="chip-btn" onclick="findMonid(${j.id})" title="Monid (free tier, 30 a day): founders + recruiters with LinkedIn, then work email on request. Press only for jobs you care about.">🎯 Founder + recruiter (Monid)</button></div>`+
    `<div class="recs" id="rec${j.id}">${savedRecruiters(j)}</div><div class="recs" id="mon${j.id}">${savedMonid(j)}</div>`;
}
const REC_TTL=30*864e5;
const recKey=j=>(j.company||'').toLowerCase().replace(/[^a-z0-9]/g,'')+'|'+(j.location||'').toLowerCase().slice(0,40);
function savedRecruiters(j){ try{ const c=JSON.parse(localStorage.getItem('jh_recruiters')||'{}')[recKey(j)];
  return c && Date.now()-c.t<REC_TTL ? recruitersHtml(c.d,j,true) : ''; }catch(e){ return ''; } }
async function findRecruiters(id){
  const j=allJobs.find(x=>x.id===id); if(!j) return; const box=document.getElementById('rec'+id);
  const ck=recKey(j);
  let cache={}; try{ cache=JSON.parse(localStorage.getItem('jh_recruiters')||'{}'); }catch(e){}
  if(cache[ck] && Date.now()-cache[ck].t<REC_TTL) return showRecruiters(box,cache[ck].d,j,true);
  if(IS_STATIC && !cloudReady()){ box.innerHTML='<div class="notes">Connect the cloud composer first: ✉ Cold reach-out → Set it up.</div>'; return; }
  box.innerHTML='<div class="notes">🔎 Searching…</div>';
  try{
    const body={company:j.company, location:j.location||''};
    const d = IS_STATIC
      ? await cloudCall('recruiters', body, s=>{ box.innerHTML=`<div class="notes">🔎 Searching via GitHub Actions… ${s} s</div>`; })
      : await (await fetch('/api/recruiters',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
    if(!d.ok){ box.innerHTML=`<div class="notes">⚠️ ${esc(d.error||'failed')}</div>`; return; }
    cache[ck]={t:Date.now(),d}; localStorage.setItem('jh_recruiters',JSON.stringify(cache)); window.__jhSyncSoon();
    showRecruiters(box,d,j,false);
  }catch(e){ box.innerHTML=`<div class="notes">⚠️ ${esc(String(e.message||e))}</div>`; }
}

const monKey=j=>'m|'+(j.company||'').toLowerCase().replace(/[^a-z0-9]/g,'');
function savedMonid(j){ try{ const c=JSON.parse(localStorage.getItem('jh_monid')||'{}')[monKey(j)];
  return c && Date.now()-c.t<REC_TTL ? monidHtml(c.d,j) : ''; }catch(e){ return ''; } }
async function findMonid(id){
  const j=allJobs.find(x=>x.id===id); if(!j) return; const box=document.getElementById('mon'+id);
  if(IS_STATIC){ box.innerHTML='<div class="notes">Monid works on the local dashboard only (the key stays on your Mac). Run ./start.command.</div>'; return; }
  box.innerHTML='<div class="notes">🎯 Asking Monid… (up to ~20 s)</div>';
  try{
    const d=await (await fetch('/api/monid-contacts',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({company:j.company,location:j.location||''})})).json();
    if(!d.ok){ box.innerHTML=`<div class="notes">⚠️ ${esc(d.error||'failed')}</div>`; return; }
    let cache={}; try{ cache=JSON.parse(localStorage.getItem('jh_monid')||'{}'); }catch(e){}
    cache[monKey(j)]={t:Date.now(),d}; localStorage.setItem('jh_monid',JSON.stringify(cache)); window.__jhSyncSoon&&window.__jhSyncSoon();
    box.innerHTML=monidHtml(d,j);
  }catch(e){ box.innerHTML=`<div class="notes">⚠️ ${esc(String(e.message||e))}</div>`; }
}
function monidHtml(d,j){
  const head=`<div class="notes">🎯 Contacts at ${esc(j.company)} (Monid)${d.cached?' · saved result':''}${d.error?' · ⚠️ '+esc(d.error):''}</div>`;
  if(!(d.people||[]).length) return head+'<div class="notes">Monid found nobody for this company (common for very small startups). Use the LinkedIn links above.</div>';
  return head+d.people.map((p,i)=>`<div class="rec-row"><b>${esc(p.role)}</b> <a href="${esc(p.url)}" target="_blank" rel="noopener"><b>${esc(p.name)}</b></a>
    <span>${esc(p.title)}${p.location?' · '+esc(p.location):''}</span>
    <button class="chip-btn" data-url="${esc(p.url)}" data-job="${j.id}" data-name="${esc(firstName(p.name))}" onclick="monidEmail(this)">📧 Find email</button>
    <button class="chip-btn" data-job="${j.id}" data-name="${esc(firstName(p.name))}" onclick="writeTo(this)">✉ Write</button><span class="memail"></span></div>`).join('');
}
async function monidEmail(btn){
  const out=btn.parentElement.querySelector('.memail'); out.textContent=' looking… (up to ~1 min)'; btn.disabled=true;
  try{
    const d=await (await fetch('/api/monid-email',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:btn.dataset.url})})).json();
    if(!d.ok){ out.textContent=' ⚠️ '+(d.error||'failed'); btn.disabled=false; return; }
    out.innerHTML=d.email?` <a href="mailto:${esc(d.email)}"><b>${esc(d.email)}</b></a> ${d.verified?'✓ verified':'(unverified)'}`:' no work email found';
  }catch(e){ out.textContent=' ⚠️ '+e.message; btn.disabled=false; }
}
function showRecruiters(box,d,j,cached){ box.innerHTML=recruitersHtml(d,j,cached); }
function recruitersHtml(d,j,cached){
  const head=`<div class="notes">Recruiters / talent acquisition at ${esc(j.company)}${d.city?' · '+esc(d.city):''}${cached?' · saved result':''}${d.credits_left!=null?` · ${d.credits_left} searches left`:''}</div>`;
  if(!(d.people||[]).length) return head+`<div class="notes">Google found nobody matching. Use the LinkedIn links above.</div>`;
  return head+d.people.map(p=>`<div class="rec-row"><a href="${esc(p.url)}" target="_blank" rel="noopener" title="Opens their LinkedIn profile"><b>${esc(p.name)}</b></a>
    <span>${esc(p.title)}</span>
    <a class="chip search" href="${esc(p.search_url)}" target="_blank" rel="noopener" title="If the profile link doesn't open, search their name on LinkedIn">search ↗</a>
    <button class="chip-btn" data-job="${j.id}" data-name="${esc(firstName(p.name))}" onclick="writeTo(this)">✉ Write</button></div>`).join('');
}
async function writeTo(btn){
  await openCompose('job', btn.dataset.job);
  document.getElementById('cmpName').value=btn.dataset.name||''; document.getElementById('cmpType').value='recruiter';
}

async function setJobStatus(id,s){
  await fetch('/api/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,status:s,type:'job'})});
  await loadJobs();
}
async function setPStatus(id,s){
  await fetch('/api/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,status:s,type:'post'})});
  await loadPosts();
}

async function pollScan(){
  const banner=document.getElementById('scanBanner');
  try{
    const r=await fetch('/api/scan-status'); const d=await r.json();
    if(d.running){
      banner.style.display='block';
      banner.textContent='⏳ Scan running — '+(d.stage||'working')+' … results appear here automatically.';
      await loadJobs(); await loadPosts();
      return true;
    }
    banner.style.display='none';
  }catch(e){}
  return false;
}
let scanTimer=null;
function watchScan(){
  if(scanTimer) return;
  scanTimer=setInterval(async()=>{
    const running=await pollScan();
    if(!running){
      clearInterval(scanTimer); scanTimer=null;
      document.getElementById('scanAllBtn').textContent='🔍 Scan Now';
      document.getElementById('scanAllBtn').disabled=false;
      const r=await fetch('/api/scan-status'); const d=await r.json();
      await refresh();
      if(d.summary && !d.summary.error){
        const m=d.summary;
        alert(`✅ Scan complete!\n• ${m.jobs_added} new jobs (${m.direct_links||0} direct, ${m.board_links||0} board links)\n• ${m.posts_added} new posts\n• ${m.duplicates_skipped} already seen\n• Total in DB: ${m.total_jobs_in_db}`);
      }
    }
  },3000);
}
async function triggerScan(){
  const st=document.getElementById('scanStatus');
  const raw=document.getElementById('customUrls').value.trim();
  const urls=raw?raw.split('\n').map(s=>s.trim()).filter(Boolean):null;
  const r=await fetch('/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({urls})});
  const d=await r.json();
  st.textContent=d.started?'⏳ Scan started…':'A scan is already running';
  watchScan();
}
async function triggerAutoScan(){
  const btn=document.getElementById('scanAllBtn');
  btn.textContent='⏳ Scanning…'; btn.disabled=true;
  await fetch('/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({urls:null})});
  watchScan();
}


/* ── Save hiring posts from your own screen (bookmarklet) ──────────────────────────────────────────────────────────
   The bookmark runs on LinkedIn / X in YOUR browser: it reads the hiring posts already on screen (no scrolling, no
   requests of its own) and opens this dashboard with them packed in the #fragment, which browsers never send to any
   server. The dashboard encrypts them with your compose key and hands them to the "Dashboard sync" workflow, which
   queues them for the next scan; the scan checks each one like any other post. */
async function bmMain(DASH){
  const host=location.hostname, onLI=/(^|\.)linkedin\.com$/.test(host), onX=/(^|\.)(x|twitter)\.com$/.test(host);
  if(!onLI && !onX){ alert('Open LinkedIn (your feed or a posts search) or X first, then click this bookmark.'); return; }
  const HIRE=/hiring|we'?re looking|we are looking|looking for (?:a|an)\b|join (?:our|my) team|open (?:role|position)|opening|vacanc|send (?:your |me )?(?:cv|resume)|share (?:your )?(?:cv|resume)|drop (?:your )?(?:cv|resume)|apply|referral|immediate joiner|notice period/i;
  const T=el=>el?(el.innerText||'').trim():'', first=(el,sels)=>{ for(const q of sels){ const x=el.querySelector(q); if(x&&T(x)) return x; } return null; };
  const posts=[], seen=new Set();
  if(onLI){
    for(const b of document.querySelectorAll('button')){ const t=(b.innerText||b.getAttribute('aria-label')||'').trim().toLowerCase();
      if(b.offsetParent && t.length<30 && /(^|…|\s)(see )?more$|see more/.test(t)) { try{ b.click(); }catch(e){} } }
    await new Promise(r=>setTimeout(r,700));
    const URN=/urn:li:(?:activity|share|ugcPost):\d{15,22}/g, best=new Map();
    for(const el of document.querySelectorAll('[data-urn],[data-id],.feed-shared-update-v2,[role="article"],[data-view-name="feed-full-update"]')){
      const own=((el.getAttribute('data-urn')||'')+' '+(el.getAttribute('data-id')||'')).match(URN);
      let urn=own?own[0]:null;
      if(!urn){ const all=new Set((el.outerHTML.slice(0,400000).match(URN)||[])); if(!all.size||all.size>3) continue; urn=[...all][0]; }
      const len=T(el).length; if(len<40) continue;
      const cur=best.get(urn); if(!cur || len>cur.len) best.set(urn,{el,len});
    }
    for(const [urn,{el}] of best){
      if(/\bPromoted\b/.test(T(el).slice(0,300))) continue;
      const txtEl=first(el,['.update-components-text','.feed-shared-update-v2__description','.feed-shared-inline-show-more-text','[data-view-name="feed-commentary"]','[data-test-id="main-feed-activity-card__commentary"]']);
      const text=T(txtEl)||T(el); if(!HIRE.test(text)) continue;
      const actor=el.querySelector('a[href*="/in/"],a[href*="/company/"]');
      let name=T(first(el,['.update-components-actor__title span[aria-hidden="true"]','.update-components-actor__name span[aria-hidden="true"]','.update-components-actor__title','.update-components-actor__name']))||(actor?(T(actor)||actor.getAttribute('aria-label')||''):'');
      let head=T(first(el,['.update-components-actor__description span[aria-hidden="true"]','.update-components-actor__description']));
      if(!head && name){ const L=T(el).split('\n').map(s=>s.trim()).filter(Boolean), i=L.indexOf(name.split('\n')[0]);
        if(i>=0) head=(L.slice(i+1).find(x=>x!==name && !/^•|^\d+\s*(?:[smhdw]|mo|yr)\b|^Follow$|^Promoted$|^View/.test(x))||''); }
      const u='https://www.linkedin.com/feed/update/'+urn+'/'; if(seen.has(u)) continue; seen.add(u);
      posts.push({u, n:name.split('\n')[0].replace(/^View\s+|’s\s+profile.*$/g,'').slice(0,120), h:head.split('\n')[0].slice(0,200),
                  a:actor?actor.href.split('?')[0]:'', t:text.slice(0,3500), s:'LinkedIn', o:'you'});
    }
  } else {
    for(const art of document.querySelectorAll('article[data-testid="tweet"], article')){
      const link=[...art.querySelectorAll('a[href*="/status/"]')].map(a=>a.href.split('?')[0]).find(h=>/\/status\/\d+$/.test(h)); if(!link) continue;
      const text=T(art.querySelector('[data-testid="tweetText"]'))||T(art); if(!HIRE.test(text) || seen.has(link)) continue; seen.add(link);
      const un=T(art.querySelector('[data-testid="User-Name"]')).split('\n'), handle=(link.match(/(?:x|twitter)\.com\/([^/]+)\/status/)||[])[1]||'';
      posts.push({u:link.replace('twitter.com','x.com'), n:un[0]||handle, h:'', a:handle?'https://x.com/'+handle:'', t:text.slice(0,3500), s:'X/Twitter', o:'you'});
    }
  }
  const note=msg=>{ const d=document.createElement('div'); d.textContent=msg;
    d.style.cssText='position:fixed;z-index:2147483647;right:20px;bottom:20px;max-width:360px;background:#111;color:#fff;padding:12px 16px;border-radius:10px;font:14px system-ui;box-shadow:0 4px 20px rgba(0,0,0,.4)';
    document.body.appendChild(d); setTimeout(()=>d.remove(),6000); };
  if(!posts.length){ note('No hiring posts on screen yet. Scroll a bit (or search posts for "hiring react developer") and click again.'); return; }
  const gz=new Uint8Array(await new Response(new Blob([JSON.stringify({v:1,posts})]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer());
  let bin=''; for(let i=0;i<gz.length;i+=0x8000) bin+=String.fromCharCode.apply(null,gz.subarray(i,i+0x8000));
  const url=DASH+'#import='+btoa(bin).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
  const w=window.open(url,'jh_dashboard');
  if(w) note('✓ '+posts.length+' hiring post'+(posts.length>1?'s':'')+' sent to your job dashboard tab.');
  else if(confirm('Your browser blocked the dashboard tab. Open it here instead? ('+posts.length+' hiring posts)')) location.href=url;
}
function bmInit(){
  const box=document.getElementById('capBox'), a=document.getElementById('jhBm'); if(!box||!a) return;
  if(!IS_STATIC){ box.style.display='none'; return; }
  box.style.display='';
  a.href='javascript:'+encodeURIComponent('('+bmMain.toString()+')('+JSON.stringify(location.origin+location.pathname)+')');
}
function capNote(msg){ const n=document.getElementById('capNote'); if(n) n.innerHTML='<br>'+msg; }
async function inboxPush(posts){                       // encrypted, split so each workflow input stays under GitHub's size limit
  const enc=await syncEncode({v:1,posts});
  if(enc.length>60000 && posts.length>1){ const h=Math.ceil(posts.length/2); return (await inboxPush(posts.slice(0,h)))+(await inboxPush(posts.slice(h))); }
  const req=('in-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,8)).toLowerCase();
  const r=await gh(`/repos/${ghRepo()}/actions/workflows/sync.yml/dispatches`,{method:'POST',body:JSON.stringify({ref:'main',inputs:{req,payload:enc}})});
  if(r.status!==204) throw ghErr(r,'send the saved posts');
  return posts.length;
}
async function importFromHash(){
  const h=location.hash||'';
  if(h.startsWith('#import=')){ try{ sessionStorage.setItem('jh_import',h.slice(8)); }catch(e){}
    history.replaceState(null,'',location.pathname+location.search); }
  let b=''; try{ b=sessionStorage.getItem('jh_import')||''; }catch(e){}
  if(!b || !IS_STATIC) return;
  switchTab('posts');
  if(!cloudReady()){ capNote('⚠️ Posts are waiting to be saved: set up <a onclick="openSync()">Sync</a> in this browser first (the same GitHub token + compose key as your other device), then reload.'); return; }
  try{
    const bin=atob(b.replace(/-/g,'+').replace(/_/g,'/'));
    const txt=await new Response(new Blob([Uint8Array.from(bin,c=>c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
    const posts=(JSON.parse(txt).posts||[]).filter(p=>p && p.u && p.t);
    capNote(`⏳ Sending ${posts.length} saved post${posts.length===1?'':'s'}…`);
    const n=await inboxPush(posts);
    sessionStorage.removeItem('jh_import');
    capNote(`✅ ${n} hiring post${n===1?'':'s'} saved. The next scan (within about 30 minutes) checks them with your filters and adds the ones that fit to this tab.`);
  }catch(e){ capNote('⚠️ Could not save the posts: '+esc(String(e && e.message || e))+' — click the bookmark again on LinkedIn to retry.'); }
}
{ let t0=''; try{ t0=(location.hash||'').slice(1)||localStorage.getItem('jh_tab')||''; }catch(e){}
  if(t0.startsWith('import=')) t0='posts';
  if(['jobs','remote','posts','startups'].includes(t0)) switchTab(t0); }      // a refresh stays on the tab you were on
refresh();
bmInit(); importFromHash();
pollScan().then(r=>{ if(r) watchScan(); });
setInterval(()=>{ if(!scanTimer) refresh(); }, 60000);   // auto-refresh so new jobs show up without a reload
</script>
</body>
</html>
"""


# ─────────────────────────── cold reach-out composer ────────────────────────
#  "Cold reach-out" on a job / post / startup card opens a Gmail-style composer in the dashboard.
#  Generate → the Claude Code CLI on this Mac (`claude -p`) writes the email with the rules in your ColdEmail project
#  (~/ClaudeProjects/ColdEmail/CLAUDE.md + Chetan_CV.pdf), researching the company the way that project does.
#  Send / Save draft → your Gmail over SMTP / IMAP with a Gmail App Password (GMAIL_ADDRESS + GMAIL_APP_PASSWORD in .env).
#  Every email is logged in the `outreach` table so the same address is never emailed twice by accident.
#  Works only in the dashboard on your Mac (start.command); the public GitHub Pages copy can't hold a password.

COLD_EMAIL_DIR     = Path(os.path.expanduser(os.environ.get("COLD_EMAIL_DIR", "~/ClaudeProjects/ColdEmail")))
RESUME_PATH        = Path(os.path.expanduser(os.environ.get("RESUME_PATH", str(COLD_EMAIL_DIR / "Chetan_CV.pdf"))))
GMAIL_ADDRESS      = os.environ.get("GMAIL_ADDRESS", "").strip()
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
GMAIL_FROM_NAME    = os.environ.get("GMAIL_FROM_NAME", "Chetan Sai")
COLD_EMAIL_MODEL   = os.environ.get("COLD_EMAIL_MODEL", "sonnet")    # default model for writing emails (user choice 2026-11-28)
COLD_EMAIL_EFFORT  = os.environ.get("COLD_EMAIL_EFFORT", "medium")
COMPOSE_MODELS     = ("sonnet", "opus", "haiku")
COMPOSE_EFFORTS    = ("low", "medium", "high", "xhigh", "max")
_RECIPIENT_TYPES   = {"founder": "Founder / co-founder", "recruiter": "Recruiter / HR / talent acquisition",
                      "referral": "Employee, for a referral"}


def _claude_bin() -> str | None:
    import shutil
    return shutil.which("claude") or next((p for p in (os.path.expanduser("~/.local/bin/claude"), "/opt/homebrew/bin/claude",
                                                       "/usr/local/bin/claude") if os.path.exists(p)), None)


def compose_config() -> dict:
    return {"local": True, "from": GMAIL_ADDRESS, "from_name": GMAIL_FROM_NAME,
            "can_send": bool(GMAIL_ADDRESS and GMAIL_APP_PASSWORD),
            "can_generate": bool(_claude_bin() and (COLD_EMAIL_DIR / "CLAUDE.md").exists()),
            "resume": RESUME_PATH.name if RESUME_PATH.exists() else "",
            "rules": str(COLD_EMAIL_DIR / "CLAUDE.md"), "models": list(COMPOSE_MODELS), "efforts": list(COMPOSE_EFFORTS),
            "model": COLD_EMAIL_MODEL, "effort": COLD_EMAIL_EFFORT}


_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def email_text_to_html(text: str) -> str:
    """Plain email text from the writer → simple Gmail-friendly HTML: paragraphs, '- ' bullets, [word](url) links."""
    import html as _h
    def inline(s: str) -> str:
        def plain(t: str) -> str:           # bare URLs (e.g. the "Job link:" line) become links too
            return re.sub(r"https?://[^\s<]+[^\s<.,;:)]", lambda u: f'<a href="{u.group(0)}">{u.group(0)}</a>', _h.escape(t))
        out, last = [], 0
        for m in _MD_LINK.finditer(s):
            out.append(plain(s[last:m.start()]))
            out.append(f'<a href="{_h.escape(m.group(2), quote=True)}">{_h.escape(m.group(1))}</a>')
            last = m.end()
        out.append(plain(s[last:]))
        return "".join(out)
    blocks, cur = [], []
    for line in text.replace("\r", "").split("\n"):
        if line.strip():
            cur.append(line.rstrip())
        elif cur:
            blocks.append(cur); cur = []
    if cur:
        blocks.append(cur)
    html_parts = []
    for b in blocks:
        bullets = [l for l in b if re.match(r"\s*[-•*]\s+", l)]
        if bullets and len(bullets) == len(b):
            html_parts.append("<ul>" + "".join(f"<li>{inline(re.sub(r'^\s*[-•*]\s+', '', l))}</li>" for l in b) + "</ul>")
        elif bullets:                         # a lead-in line followed by bullets
            head = [l for l in b if l not in bullets]
            html_parts.append("<p>" + "<br>".join(inline(l) for l in head) + "</p>")
            html_parts.append("<ul>" + "".join(f"<li>{inline(re.sub(r'^\s*[-•*]\s+', '', l))}</li>" for l in bullets) + "</ul>")
        else:
            html_parts.append("<p>" + "<br>".join(inline(l) for l in b) + "</p>")
    return "".join(html_parts)


def email_html_to_text(html: str) -> str:
    import html as _h
    s = re.sub(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", html, flags=re.S | re.I)
    s = re.sub(r"<li[^>]*>", "- ", s, flags=re.I)
    s = re.sub(r"</(p|ul|h\d)>", "\n\n", s, flags=re.I)
    s = re.sub(r"</(div|li)>|<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = _h.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _clean_email_html(html: str) -> str:
    """The composer is contenteditable: keep text, links and lists, drop scripts, styles and event handlers."""
    html = re.sub(r"<(script|style|iframe|object)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    html = re.sub(r"\s(on\w+|style|class|id)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", html, flags=re.I)
    html = re.sub(r'href\s*=\s*"\s*javascript:[^"]*"', 'href="#"', html, flags=re.I)
    return html


def generate_cold_email(p: dict) -> dict:
    """Run `claude -p` inside the ColdEmail project folder so its CLAUDE.md rules (and the CV) apply as they do there."""
    import subprocess
    cfg = compose_config()
    if not cfg["can_generate"]:
        return {"ok": False, "error": "Claude Code CLI or ~/ClaudeProjects/ColdEmail/CLAUDE.md not found on this Mac"}
    rtype = p.get("recipient_type") if p.get("recipient_type") in _RECIPIENT_TYPES else "recruiter"
    first = (p.get("first_name") or "").strip()
    ctx = (p.get("context") or "").strip()[:4000]
    prompt = f"""Write one cold email following this project's CLAUDE.md rules exactly (recipient-type tone and closing ask,
hard rules, style rules learned from feedback, under ~150 words, the links line, "Regards," / "Chetan Sai").
The first line after the greeting is ALWAYS, for every recipient type: "I saw the <role> opening at <Company> and went
through what you're building. <one concrete, true clause about what the company does> is work I'd genuinely like to be
part of." Never open with "I'm applying for", and never write "the work you do" / "what you do": the work is the company's.

Company: {p.get('company') or '(work it out from the job link / context)'}
Role: {p.get('role') or '(work it out from the job link / context)'}
Job link: {p.get('job_link') or '(none)'}
Recipient type: {_RECIPIENT_TYPES[rtype]}
Recipient first name: {first or ('(none: this is a shared inbox, so greet "Hi <Company> team")' if re.match(r"(hello|hi|careers?|jobs?|hr|hiring|talent|recruit\w*|people|team|info|contact)@", (p.get("to") or "").lower()) else '(unknown: greet with "Hi [First name]" so I can fill it in)')}
Recipient email: {p.get('to') or '(not given)'}
{('Context we already have (job post / hiring post text):' + chr(10) + ctx) if ctx else ''}

Research the company as the project says (its site, product, recent news; read the job link if it helps).
You are running headless inside the job dashboard, so ignore the "one-click copy" widget instructions and do not
create any files. Reply with ONLY one JSON object, no code fence, no commentary:
{{"subject": "...", "body": "plain-text email body; bullets start with '- '; the links line uses markdown [LinkedIn](url) | [GitHub](url) | [Portfolio](url)",
  "company": "...", "role": "...", "flags": ["2-4 short 'before you send' flags"], "sources": ["urls you used"]}}"""
    model = p.get("model") if p.get("model") in COMPOSE_MODELS else COLD_EMAIL_MODEL
    effort = p.get("effort") if p.get("effort") in COMPOSE_EFFORTS else COLD_EMAIL_EFFORT
    cmd = [_claude_bin(), "-p", prompt, "--output-format", "json", "--no-session-persistence",
           "--allowedTools", "WebSearch", "WebFetch", "Read"]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    try:
        r = subprocess.run(cmd, cwd=str(COLD_EMAIL_DIR), capture_output=True, text=True, timeout=300,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "the writer took over 5 minutes, try again"}
    try:
        out = json.loads(r.stdout)
        text = out.get("result", "") if isinstance(out, dict) else ""
        if isinstance(out, dict) and out.get("is_error"):
            return {"ok": False, "error": (text or "Claude Code returned an error")[:300]}
    except Exception:
        return {"ok": False, "error": (r.stderr or r.stdout or "no output from claude")[-300:]}
    m = re.search(r"\{.*\}", text, re.S)
    try:
        em = json.loads(m.group(0)) if m else None
    except Exception:
        em = None
    if not em or not em.get("body"):
        return {"ok": False, "error": "the writer didn't return an email", "raw": text[-1500:]}
    body = str(em["body"]).strip()
    return {"ok": True, "subject": str(em.get("subject", "")).strip(), "body_text": body,
            "body_html": email_text_to_html(body), "company": em.get("company", ""), "role": em.get("role", ""),
            "flags": [str(f) for f in (em.get("flags") or [])][:6], "sources": [str(s) for s in (em.get("sources") or [])][:8],
            "model": model, "effort": effort, "cost_usd": out.get("total_cost_usd") if isinstance(out, dict) else None}


def _build_message(to: str, subject: str, html: str, attach: bool):
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr((GMAIL_FROM_NAME, GMAIL_ADDRESS))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=GMAIL_ADDRESS.split("@")[-1] or "localhost")
    msg.set_content(email_html_to_text(html))
    msg.add_alternative(f'<div dir="ltr" style="font-family:Arial,sans-serif;font-size:14px">{html}</div>', subtype="html")
    if attach and RESUME_PATH.exists():
        msg.add_attachment(RESUME_PATH.read_bytes(), maintype="application", subtype="pdf", filename=RESUME_PATH.name)
    return msg


def _gmail_drafts_box(imap) -> str:
    typ, boxes = imap.list()
    for b in boxes or []:
        line = b.decode(errors="replace") if isinstance(b, bytes) else str(b)
        if "\\Drafts" in line:
            name = line.rsplit(' "/" ', 1)[-1].strip()
            return name if name.startswith('"') else f'"{name}"'
    return '"[Gmail]/Drafts"'


_EMAIL_OK = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[a-z]{2,}$", re.I)


def send_cold_email(p: dict) -> dict:
    """mode 'send' → SMTP (Gmail keeps a copy in Sent); mode 'draft' → IMAP APPEND into Gmail Drafts."""
    import smtplib
    import imaplib
    import time as _t
    if not (GMAIL_ADDRESS and GMAIL_APP_PASSWORD):
        return {"ok": False, "error": "set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env, then restart the dashboard"}
    to, subject = (p.get("to") or "").strip(), (p.get("subject") or "").strip()
    html = _clean_email_html(p.get("body_html") or "")
    mode = "draft" if p.get("mode") == "draft" else "send"
    if not _EMAIL_OK.match(to):
        return {"ok": False, "error": "the To address doesn't look like one email address"}
    if not subject or len(email_html_to_text(html)) < 20:
        return {"ok": False, "error": "subject or body is empty"}
    conn = get_db()
    prev = conn.execute("SELECT at, mode FROM outreach WHERE lower(to_email)=lower(?) AND mode='sent' ORDER BY id DESC LIMIT 1",
                        (to,)).fetchone()
    if prev and mode == "send" and not p.get("confirm_repeat"):
        conn.close()
        return {"ok": False, "repeat": True, "error": f"you already emailed {to} on {prev['at'][:10]}"}
    msg = _build_message(to, subject, html, bool(p.get("attach_resume", True)))
    try:
        if mode == "send":
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=40) as s:
                s.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
                s.send_message(msg)
        else:
            im = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=40)
            try:
                im.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
                typ, resp = im.append(_gmail_drafts_box(im), "(\\Draft)", imaplib.Time2Internaldate(_t.time()), msg.as_bytes())
                if typ != "OK":
                    raise RuntimeError(f"Gmail refused the draft: {resp}")
            finally:
                try: im.logout()
                except Exception: pass
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected):
        conn.close()
        return {"ok": False, "error": "Gmail rejected the login: the App Password must be created while signed in to "
                                      f"{GMAIL_ADDRESS} (run ./setup_cloud_composer.sh --gmail)"}
    except Exception as e:
        conn.close()
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    ref = p.get("ref") or {}
    conn.execute("INSERT INTO outreach (ref_type, ref_id, company, role, job_link, to_email, recipient_type, first_name, "
                 "subject, mode, at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (str(ref.get("type", "")), str(ref.get("id", "")), p.get("company", ""), p.get("role", ""),
                  p.get("job_link", ""), to, p.get("recipient_type", ""), p.get("first_name", ""), subject,
                  "sent" if mode == "send" else "draft", now_utc()))
    if mode == "send":                     # posts and startups have a "contacted" status; jobs keep theirs (you may still apply)
        if ref.get("type") == "post" and str(ref.get("id", "")).isdigit():
            conn.execute("UPDATE posts SET status='contacted' WHERE id=?", (int(ref["id"]),))
        elif ref.get("type") == "startup":
            conn.execute("UPDATE startups SET status='contacted' WHERE key=?", (str(ref.get("id")),))
    conn.commit(); conn.close()
    return {"ok": True, "mode": "sent" if mode == "send" else "draft"}


# ── the same composer from the GitHub Pages dashboard ───────────────────────
#  The public page can't hold secrets, so it starts the "compose" GitHub Actions workflow with an ENCRYPTED request
#  (key = COMPOSE_KEY: a repo secret + typed once into the dashboard). The runner unpacks the encrypted ColdEmail kit
#  (compose/kit.enc: your CLAUDE.md rules + resume), runs the same generate / send code, and writes the encrypted
#  result to the `compose` branch, where the page picks it up. Nothing readable ever lands in the public repo.
COMPOSE_KIT = BASE_DIR / "compose" / "kit.enc"
_REQ_OK = re.compile(r"^[a-z0-9-]{8,40}$")


def _decrypt_payload(blob: dict, password: str) -> object:
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = lambda x: base64.b64decode(x)
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), d(blob["salt"]), int(blob.get("iter", 250_000)), 32)
    return json.loads(AESGCM(key).decrypt(d(blob["iv"]), d(blob["ct"]), None).decode("utf-8"))


def pack_compose_kit() -> bool:
    """Encrypt ~/ClaudeProjects/ColdEmail/CLAUDE.md + the resume into compose/kit.enc for the cloud composer."""
    key = os.environ.get("COMPOSE_KEY", "")
    rules_f = COLD_EMAIL_DIR / "CLAUDE.md"
    if not key or not rules_f.exists() or not RESUME_PATH.exists():
        print(f"need COMPOSE_KEY in .env, {rules_f} and {RESUME_PATH}")
        return False
    import base64
    kit = {"rules": rules_f.read_text(), "resume_name": RESUME_PATH.name,
           "resume_b64": base64.b64encode(RESUME_PATH.read_bytes()).decode(), "packed": now_utc()}
    COMPOSE_KIT.parent.mkdir(exist_ok=True)
    COMPOSE_KIT.write_text(json.dumps(_encrypt_payload(kit, key)))
    print(f"packed {rules_f.name} + {RESUME_PATH.name} → {COMPOSE_KIT} (encrypted)")
    return True


SYNC_PATH = "sync/state.json"           # on the `compose` branch; encrypted with COMPOSE_KEY


def _sync_open(obj: dict) -> dict:
    """Decrypted sync blob → state. The browser gzips it ({"z": base64}) when it can."""
    import base64, gzip as _gz
    if isinstance(obj, dict) and "z" in obj:
        obj = json.loads(_gz.decompress(base64.b64decode(obj["z"])).decode("utf-8"))
    return obj if isinstance(obj, dict) else {}


def sync_merge(a: dict, b: dict) -> dict:
    """Same rules as the dashboard's syncMerge: per mark the newer change wins; emailed log = union (newest 2000);
    saved recruiter results: newer wins, older than 30 days dropped."""
    m = dict(a.get("m") or {})
    for k, v in (b.get("m") or {}).items():
        if k not in m or (v[1] or 0) > (m[k][1] or 0):
            m[k] = v
    seen, o = set(), []
    for e in list(a.get("o") or []) + list(b.get("o") or []):
        oid = "|".join(str(e.get(x, "")) for x in ("ref_type", "ref_id", "to_email", "mode", "at"))
        if oid not in seen:
            seen.add(oid); o.append(e)
    o.sort(key=lambda e: str(e.get("at") or ""), reverse=True)
    cut = (time.time() - 30 * 86400) * 1000
    r = {}
    for src in (a.get("r") or {}, b.get("r") or {}):
        for k, v in src.items():
            if v and (v.get("t") or 0) > cut and (k not in r or v["t"] > r[k]["t"]):
                r[k] = v
    e, ecut = {}, (time.time() - 14 * 86400) * 1000          # cold-email drafts: newest edit of each card wins (a cleared one stays cleared)
    for src in (a.get("e") or {}, b.get("e") or {}):
        for k, v in src.items():
            if v and (v.get("t") or 0) > ecut and (k not in e or v["t"] > e[k]["t"]):
                e[k] = v
    return {"v": 1, "m": m, "o": o[:2000], "r": r, "e": e}


INBOX_PATH = "inbox/posts.json"         # on the `compose` branch; hiring posts you saved (bookmarklet) or the Mac found


def _compose_rw(path: str, mutate, key: str, repo: str, gh_token: str, message: str) -> list | None:
    """Read an encrypted list file on the `compose` branch, apply mutate(list) → list, write it back (retries on a race).
    Returns the list as it was read (before mutate), or None when it could not be read / written."""
    import base64, gzip as _gz
    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    H = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    for attempt in range(6):
        sha, cur = None, []
        try:
            with urllib.request.urlopen(urllib.request.Request(api + "?ref=compose", headers=H), timeout=30) as r:
                f = json.loads(r.read().decode())
            sha = f["sha"]
            raw = base64.b64decode(f["content"]) if f.get("content") else b""
            if not raw and f.get("download_url"):
                with urllib.request.urlopen(f["download_url"], timeout=30) as r2:
                    raw = r2.read()
            got = _sync_open(_decrypt_payload(json.loads(raw.decode()), key)) if raw.strip() else {}
            cur = list(got.get("items") or [])
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"[inbox] read failed: {e.code}"); time.sleep(3); continue
        except Exception as e:
            print(f"[inbox] stored file unreadable ({type(e).__name__}); starting fresh")
        new = mutate(list(cur))
        if new == cur and sha:
            return cur                                   # nothing to change
        blob = _encrypt_payload({"z": base64.b64encode(_gz.compress(json.dumps({"items": new}).encode())).decode()}, key)
        body = {"message": message, "branch": "compose", "content": base64.b64encode(json.dumps(blob).encode()).decode()}
        if sha:
            body["sha"] = sha
        try:
            req = urllib.request.Request(api, data=json.dumps(body).encode(), method="PUT", headers={**H, "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=30).close()
            return cur
        except urllib.error.HTTPError as e:
            print(f"[inbox] write race ({e.code}), retrying"); time.sleep(2 + attempt * 2)
    return None


def _inbox_env() -> tuple[str, str, str]:
    return os.environ.get("COMPOSE_KEY", ""), os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GH_TOKEN", "")


def collect_inbox(rules: dict) -> list[dict]:
    """Hiring posts waiting in the inbox — saved from your own LinkedIn / X screen with the dashboard's bookmarklet, or
    found by the Mac's Google News job. Each still goes through the normal vetting. Empties what it read."""
    key, repo, tok = _inbox_env()
    if not (key and repo and tok):
        return []
    taken: list = []

    def take(items):
        taken.extend(items)
        return []
    if _compose_rw(INBOX_PATH, take, key, repo, tok, "inbox: read by scan") is None:
        return []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out, seen = [], set()
    for it in taken:
        u = (it.get("u") or "").split("?")[0]
        text = (it.get("t") or "").strip()
        if not u or not text or u in seen:
            continue
        seen.add(u)
        au = (it.get("a") or "").split("?")[0]
        src = it.get("s") or ("X/Twitter" if re.search(r"//(?:www\.)?(?:x|twitter)\.com/", u) else "LinkedIn")
        role = "Company page" if "/company/" in au else (it.get("h") or "").strip()
        out.append({"source": src, "poster_name": (it.get("n") or "").strip(), "poster_role": role, "poster_url": au,
                    "post_url": u, "post_text": unicodedata.normalize("NFKC", text)[:1800], "skills_found": _extract_skills(text, rules),
                    "location": "", "posted_at": (it.get("d") or _li_activity_date(u) or today)[:10],
                    "_headline": role or None, "_followers": int(it.get("f") or 0), "_user_saw": it.get("o") == "you"})
    print(f"[inbox] {len(taken)} saved posts read ({sum(1 for p in out if p['_user_saw'])} from your screen, "
          f"{sum(1 for p in out if not p['_user_saw'])} from the Mac)")
    return out


def inbox_submit(items: list[dict]) -> int:
    """(Mac) send posts to the cloud inbox through the 'Dashboard sync' workflow, encrypted with COMPOSE_KEY."""
    import base64, gzip as _gz, subprocess
    key = os.environ.get("COMPOSE_KEY", "")
    if not key or not items:
        return 0
    repo = os.environ.get("JH_REPO", "")
    if not repo:
        try:
            remote = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "remote", "get-url", "origin"],
                                    capture_output=True, text=True, timeout=20).stdout.strip()
            repo = re.search(r"github\.com[:/]([^/]+/[^/.\s]+)", remote).group(1)
        except Exception:
            print("[inbox] could not read the GitHub repo (set JH_REPO)"); return 0
    sent = 0

    def push(chunk):
        nonlocal sent
        blob = json.dumps(_encrypt_payload({"z": base64.b64encode(_gz.compress(json.dumps({"v": 1, "posts": chunk}).encode())).decode()}, key))
        if len(blob) > 60000 and len(chunk) > 1:
            h = len(chunk) // 2
            push(chunk[:h]); push(chunk[h:]); return
        req = (datetime.now().strftime("%y%m%d%H%M%S") + "-" + os.urandom(3).hex())
        r = subprocess.run(["gh", "api", "-X", "POST", f"repos/{repo}/actions/workflows/sync.yml/dispatches", "-f", "ref=main",
                            "-f", f"inputs[req]=mac-{req}", "-f", f"inputs[payload]={blob}"], capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            sent += len(chunk)
        else:
            print(f"[inbox] dispatch failed: {(r.stderr or r.stdout)[:160]}")
    push(items)
    return sent


def sync_store_run() -> int:
    """GitHub Actions entry point (sync.yml): merge one encrypted batch of dashboard changes into sync/state.json.
    Uses the workflow's own token, so the browser's GitHub token never needs write access. Retries on a race."""
    import base64
    key, payload = os.environ.get("COMPOSE_KEY", ""), os.environ.get("SYNC_PAYLOAD", "")
    repo, gh_token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GH_TOKEN", "")
    try:
        delta = _sync_open(_decrypt_payload(json.loads(payload), key))
    except Exception:
        print("could not decrypt the batch (different compose key?)"); return 1
    if isinstance(delta, dict) and isinstance(delta.get("posts"), list):      # saved hiring posts → the scan's inbox
        add = [x for x in delta["posts"] if isinstance(x, dict) and x.get("u")]

        def append(items):
            have = {i.get("u") for i in items}
            return (items + [x for x in add if x.get("u") not in have])[-3000:]
        ok = _compose_rw(INBOX_PATH, append, key, repo, gh_token, "inbox: saved posts") is not None
        print(f"inbox: {len(add)} posts queued" if ok else "inbox: write failed")
        return 0 if ok else 1
    api = f"https://api.github.com/repos/{repo}/contents/{SYNC_PATH}"
    H = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    for attempt in range(6):
        sha, cur = None, {}
        try:
            with urllib.request.urlopen(urllib.request.Request(api + "?ref=compose", headers=H), timeout=30) as r:
                f = json.loads(r.read().decode())
            sha = f["sha"]
            raw = base64.b64decode(f["content"]) if f.get("content") else b""
            if not raw and f.get("download_url"):
                with urllib.request.urlopen(f["download_url"], timeout=30) as r2:
                    raw = r2.read()
            cur = _sync_open(_decrypt_payload(json.loads(raw.decode()), key))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"read failed: {e.code}"); time.sleep(3); continue
        except Exception as e:
            print(f"stored state unreadable ({type(e).__name__}); starting fresh")
        merged = sync_merge(cur, delta)
        import gzip as _gz
        blob = _encrypt_payload({"z": base64.b64encode(_gz.compress(json.dumps(merged).encode())).decode()}, key)
        body = {"message": "sync", "branch": "compose",
                "content": base64.b64encode(json.dumps(blob).encode()).decode()}
        if sha:
            body["sha"] = sha
        try:
            req = urllib.request.Request(api, data=json.dumps(body).encode(), method="PUT", headers={**H, "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=30).close()
            print(f"stored: {len(merged['m'])} marks, {len(merged['o'])} emails, {len(merged['r'])} recruiter results, {len(merged.get('e') or {})} email drafts")
            return 0
        except urllib.error.HTTPError as e:
            print(f"write race ({e.code}), retrying"); time.sleep(2 + attempt * 2)
    return 1


def compose_run(out_path: str) -> None:
    """GitHub Actions entry point: decrypt the request, run generate / send, write the encrypted result."""
    import base64
    import tempfile
    key, req = os.environ.get("COMPOSE_KEY", ""), os.environ.get("COMPOSE_REQ", "")
    def done(res: dict) -> None:
        body = json.dumps(_encrypt_payload(res, key)) if key else json.dumps({"ok": False, "error": res.get("error", "")})
        Path(out_path).write_text(body)
    if not key:
        return done({"ok": False, "error": "the COMPOSE_KEY repo secret is missing: run setup_cloud_composer.sh on your Mac"})
    if not _REQ_OK.match(req):
        return done({"ok": False, "error": "bad request id"})
    try:
        p = _decrypt_payload(json.loads(os.environ.get("COMPOSE_PAYLOAD", "{}")), key)
    except Exception:
        return done({"ok": False, "error": "couldn't decrypt the request: the compose key in the dashboard doesn't match the repo secret"})
    if not isinstance(p, dict) or p.get("req") != req:
        return done({"ok": False, "error": "request id mismatch"})
    try:
        kit = _decrypt_payload(json.loads(COMPOSE_KIT.read_text()), key)
    except Exception:
        return done({"ok": False, "error": "compose/kit.enc is missing or was packed with another key: run setup_cloud_composer.sh --kit"})
    tmp = Path(tempfile.mkdtemp(prefix="coldemail-"))
    (tmp / "CLAUDE.md").write_text(kit["rules"])
    (tmp / kit.get("resume_name", "resume.pdf")).write_bytes(base64.b64decode(kit["resume_b64"]))
    g = globals()
    g["COLD_EMAIL_DIR"], g["RESUME_PATH"] = tmp, tmp / kit.get("resume_name", "resume.pdf")
    g["DB_PATH"] = tmp / "compose.db"                 # throwaway: the outreach log lives in your browser, not the public repo
    init_db()
    action = p.get("action")
    if action == "check":                              # setup test: log in to Gmail and ask Claude one word, send nothing
        res = {"ok": True, "gmail": "", "claude": ""}
        try:
            import smtplib
            import base64
            sm = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30); sm.ehlo()
            code, msg = sm.docmd("AUTH", "PLAIN " + base64.b64encode(f"\0{GMAIL_ADDRESS}\0{GMAIL_APP_PASSWORD}".encode()).decode())
            res["gmail"] = "ok" if code == 235 else f"{code} {msg.decode(errors='replace')[:90]}"
        except Exception as e:
            res["gmail"] = f"{type(e).__name__}: {str(e)[:160]}"
        import subprocess
        tok = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
        shape = "sk-ant-oat token" if re.fullmatch(r"sk-ant-oat\d\d-[A-Za-z0-9_-]{20,}", tok) else \
                f"not a valid token shape ({len(tok)} chars, starts '{tok[:7]}', non-ASCII: {any(ord(c) > 127 for c in tok)})"
        try:
            r = subprocess.run([_claude_bin() or "claude", "-p", "Reply with the word ok", "--model", "haiku",
                                "--no-session-persistence", "--output-format", "json"], capture_output=True, text=True, timeout=120,
                               stdin=subprocess.DEVNULL)
            o = json.loads(r.stdout or "{}")
            res["claude"] = "ok" if not o.get("is_error") and o.get("result") else f"{(o.get('result') or r.stderr or '')[:160]}"
        except Exception as e:
            res["claude"] = f"{type(e).__name__}: {str(e)[:160]}"
        res["claude_token"] = shape
        res["gmail_address"] = re.sub(r"^(.).*(.)@", r"\1***\2@", GMAIL_ADDRESS)
        res["gmail_password_len"] = len(GMAIL_APP_PASSWORD)
    elif action == "recruiters":
        res = find_recruiters(p)
    elif action == "generate":
        res = generate_cold_email(p)
    elif action in ("send", "draft"):
        res = send_cold_email({**p, "mode": action, "confirm_repeat": True})   # repeat check runs in the browser
    else:
        res = {"ok": False, "error": f"unknown action {action!r}"}
    res["kit_packed"] = kit.get("packed", "")
    done(res)


def outreach_log() -> list[dict]:
    conn = get_db()
    rows = conn.execute("SELECT ref_type, ref_id, to_email, subject, mode, at FROM outreach ORDER BY id DESC LIMIT 2000").fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ─────────────────────────── HTTP server ────────────────────────────────────

DASH_PASSWORD = os.environ.get("DASH_PASSWORD", "")


class DashboardHandler(BaseHTTPRequestHandler):
    def _authorized(self) -> bool:
        """When DASH_PASSWORD is set (cloud deploy), every request needs HTTP Basic auth (any user name)."""
        if not DASH_PASSWORD or self.path.split("?")[0] == "/healthz":
            return True
        import base64
        import hmac
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                pw = base64.b64decode(hdr[6:]).decode("utf-8", "replace").split(":", 1)[-1]
                if hmac.compare_digest(pw, DASH_PASSWORD):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Job Hunter"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _json(self, data: object, code: int = 200) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/healthz":
            self._json({"ok": True})
            return
        if not self._authorized():
            return

        if path == "/api/jobs":
            conn = get_db()
            out = jobs_for_dashboard(conn)
            conn.close()
            self._json(out)
            return

        if path == "/api/meta":
            self._json(discovery_meta())
            return

        if path == "/api/startups":
            conn = get_db()
            rows = startups_for_dashboard(conn, with_status=True)
            conn.close()
            self._json(rows)
            return

        if path == "/api/posts":
            conn = get_db()
            rows = conn.execute(
                "SELECT * FROM posts ORDER BY id DESC"
            ).fetchall()
            conn.close()
            self._json([{**dict(r), "remote_scope": post_scope(f"{r['location'] or ''}\n{r['post_text'] or ''}"),
                         "pay_usd": "stated" if usd_stated("", r["post_text"] or "") else ""} for r in rows])
            return

        if path == "/api/stats":
            conn = get_db()
            total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            last  = conn.execute("SELECT finished_at FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
            conn.close()
            self._json({"total_jobs": total, "last_scan": dict(last) if last else {},
                        "scan": {k: SCAN_STATE[k] for k in ("running", "stage", "started")}})
            return

        if path == "/api/scan-status":
            self._json(dict(SCAN_STATE))
            return

        if path == "/api/compose/config":
            self._json(compose_config())
            return

        if path == "/api/outreach":
            self._json(outreach_log())
            return

        # Serve dashboard for all other GET paths
        body = DASHBOARD_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if not self._authorized():
            return
        origin = self.headers.get("Origin", "")
        if origin and not re.match(r"https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", origin) and SERVE_HOST in ("127.0.0.1", "localhost"):
            self._json({"error": "forbidden origin"}, 403)
            return
        length  = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length).decode() or "{}")

        if self.path == "/api/status":
            if payload.get("status") not in ("new", "saved", "applied", "rejected", "contacted", "deleted"):
                self._json({"error": "bad status"}, 400)
                return
            conn = get_db()
            rec_type = payload.get("type","job")
            if rec_type == "startup":
                conn.execute("UPDATE startups SET status=? WHERE key=?", (payload["status"], str(payload["id"])))
            elif rec_type == "post":
                conn.execute("UPDATE posts SET status=? WHERE id=?",
                             (payload["status"], int(payload["id"])))
            else:
                if payload["status"] == "deleted":
                    r = conn.execute("SELECT direct_apply_url FROM jobs WHERE id=?", (int(payload["id"]),)).fetchone()
                    if r:
                        conn.execute("INSERT OR IGNORE INTO seen_jobs (url, first_seen) VALUES (?,?)", (norm_url(r["direct_apply_url"]), now_utc()))
                conn.execute("UPDATE jobs SET status=? WHERE id=?",
                             (payload["status"], int(payload["id"])))
            conn.commit(); conn.close()
            self._json({"ok": True})
            return

        if self.path == "/api/sync":
            res = sync_from_cloud()
            if res.get("ok"):
                self._json({"ok": True, "output": f"+{res['new_jobs']} jobs, +{res['new_posts']} posts, {res['removed']} closed/removed"})
            else:
                self._json({"ok": False, "error": res.get("error", "sync failed")})
            return

        if self.path == "/api/compose/generate":
            self._json(generate_cold_email(payload))
            return

        if self.path == "/api/recruiters":
            self._json(find_recruiters(payload))
            return

        if self.path == "/api/monid-contacts":
            self._json(find_contacts_monid(payload))
            return

        if self.path == "/api/monid-email":
            self._json(find_email_monid(payload))
            return

        if self.path == "/api/compose/send":
            self._json(send_cold_email(payload))
            return

        if self.path == "/api/scan":
            started = start_scan_async(payload.get("urls"))
            self._json({"started": started, "running": SCAN_STATE["running"]})
            return

        self._json({"error": "Not found"}, 404)

    def log_message(self, *_) -> None:
        return   # silence access logs


# ─────────────────────────── entry point ────────────────────────────────────

def POSTS_ONLY_FNS() -> tuple:
    """Collectors for the posts-only run: aggregators of hiring posts first, then the LinkedIn searches."""
    return (collect_inbox, collect_jobboardpage, collect_hiringfeed, collect_linkedin_search, collect_linkedin_gnews, collect_li_related)


def main() -> None:
    parser = argparse.ArgumentParser(description="Job Hunter v3")
    parser.add_argument("--init-db",    action="store_true")
    parser.add_argument("--scan",       action="store_true", help="Run one-off scan and exit")
    parser.add_argument("--mode",       choices=["light", "full", "discovery", "posts"], help="With --scan: light = job APIs only, full = everything")
    parser.add_argument("--serve",      action="store_true", help="Start dashboard + discovery loop")
    parser.add_argument("--export-static", metavar="DIR", help="Write the encrypted static dashboard (for Vercel) to DIR and exit")
    parser.add_argument("--discover",   action="store_true", help="Run the daily discovery step now and exit")
    parser.add_argument("--startups",   action="store_true", help="Refresh recent funding and verify startup openings")
    parser.add_argument("--posts",      action="store_true", help="Pull + vet hiring posts only (LinkedIn via Apify) and exit")
    parser.add_argument("--gnews-local", action="store_true", help="(Mac) Google News LinkedIn posts → the cloud post inbox")
    parser.add_argument("--compose-run", metavar="OUT", help="(GitHub Actions) run one encrypted composer request, write the result to OUT")
    parser.add_argument("--sync-store", action="store_true", help="(GitHub Actions) merge one encrypted batch of dashboard marks")
    parser.add_argument("--pack-compose-kit", action="store_true", help="Encrypt the ColdEmail rules + resume into compose/kit.enc")
    parser.add_argument("--port",       type=int, default=SERVE_PORT)
    parser.add_argument("--host",       default=SERVE_HOST,
                        help="Bind host (use 0.0.0.0 for cloud/public access)")
    args = parser.parse_args()
    if len(_SERPER_KEYS) > 1:
        serper_balance()                                # choose the Serper account with credits before anything searches

    if args.gnews_local:                               # (Mac, every 30 min via launchd) Google News → the cloud inbox
        globals()["SCAN_MODE"] = "posts"
        init_db()
        rules = load_rules()
        found = collect_linkedin_gnews(rules)
        keep = [p for p in found if vet_post(p, rules)[0]]
        items = [{"u": p["post_url"], "n": p.get("poster_name", ""), "h": p.get("poster_role", ""), "a": p.get("poster_url", ""),
                  "t": p.get("post_text", ""), "d": p.get("posted_at", ""), "s": p.get("source", "LinkedIn"),
                  "f": p.get("_followers") or 0, "o": "mac"} for p in keep]
        print(f"[gnews-local] {len(found)} readable posts → {len(keep)} pass the filters → sent {inbox_submit(items)} to the cloud inbox")
        return
    if args.compose_run:
        compose_run(args.compose_run)
        return
    if args.sync_store:
        sys.exit(sync_store_run())
    if args.pack_compose_kit:
        sys.exit(0 if pack_compose_kit() else 1)

    init_db()

    if args.export_static:
        sys.exit(0 if export_static(args.export_static) else 1)

    if args.discover:
        rules = load_rules()
        run_discovery(rules)
        recheck_startup_openings(rules)
        return

    if args.startups:
        rules = load_rules()
        collect_funded_startups(rules, refresh_recent=True)
        revalidate_startups(rules, existing_boards_only=True)
        recheck_startup_openings(rules, limit=2000)
        _kv_set("startups_revalidated_at", now_utc())
        return

    if args.posts:
        conn = get_db()
        added, rej = ingest_posts(conn, load_rules(), (collect_linkedin_gnews,))
        print(f"posts added: {added}")
        return

    if args.mode:
        globals()["SCAN_MODE"] = args.mode
    if args.scan and args.mode == "posts":             # posts only: founder / recruiter LinkedIn posts, right now
        conn = get_db()
        per: dict = {}
        added, rej = ingest_posts(conn, load_rules(), POSTS_ONLY_FNS(), per)
        conn.commit()
        conn.close()
        print(f"[posts-only] found {per} → posts added: {added}")
        print("[post rejects]", sorted(rej.items(), key=lambda x: -x[1])[:15])
        return
    if args.scan:
        summary = run_full_scan()
        print("Scan complete:", json.dumps(summary, indent=2))
        return

    if args.serve or (not args.init_db):
        t = threading.Thread(target=_background_loop, daemon=True)
        t.start()
        threading.Thread(target=_sync_loop, daemon=True).start()
        host = args.host
        port = args.port
        server = ThreadingHTTPServer((host, port), DashboardHandler)
        url = f"http://{'127.0.0.1' if host=='0.0.0.0' else host}:{port}"
        print(f"✅  Job Hunter v3 Dashboard → {url}")
        print(f"📡  Background discovery loop: every {SCAN_INTERVAL//60} min")
        print(f"🗄   Database: {DB_PATH}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n👋  Shutting down.")


if __name__ == "__main__":
    main()
