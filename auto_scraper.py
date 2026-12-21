import os, re, json, html, hashlib, time, csv, io
from datetime import datetime, timezone
from urllib.parse import quote, urljoin, urlparse
from pathlib import Path
import requests, feedparser
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
OUT = ROOT / "auto_jobs"
PAGES = ROOT / "pages"
OUT.mkdir(exist_ok=True)
PAGES.mkdir(exist_ok=True)
JSON_FILE = ROOT / "jobs.json"
INDEX_FILE = OUT / "index.html"

SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "16iJ8tqS23yQ6bEaxcHDBYo6_HinuJjXh8xiyv2P-XY8")
SHEET_GID = os.getenv("GOOGLE_SHEET_GID", "0")
SHEET_CSV_URL = os.getenv(
    "GOOGLE_SHEET_CSV_URL",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={SHEET_GID}"
)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FAB5HOST-Vacancy-Monitor/3.0)"}

SEARCHES = [
    'site:gov.in recruitment notification 2026',
    'site:nic.in recruitment notification 2026',
    'site:gov.in admit card result answer key 2026',
    'site:nic.in admit card result answer key 2026',
]

BLOCKED_PUBLIC_DOMAINS = {
    "freejobalert.com",
    "sarkariresult.com",
    "sarkariresult.com.cm",
    "sarkariresults.info",
    "sarkariresult.app",
}

OFFICIAL_DOMAINS = {
    "ssc.gov.in", "upsc.gov.in", "nta.ac.in", "ibps.in", "rrbapply.gov.in",
    "indianrailways.gov.in", "joinindianarmy.nic.in", "joinindiannavy.gov.in",
    "agnipathvayu.cdac.in", "drdo.gov.in", "esic.gov.in", "epfindia.gov.in",
    "indiapost.gov.in", "sbi.co.in", "hssc.gov.in", "hpsc.gov.in"
}


def clean_text(value):
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()


def domain(url):
    try:
        return urlparse(url).netloc.lower().split(":")[0].removeprefix("www.")
    except Exception:
        return ""


def is_blocked(url):
    d = domain(url)
    return any(d == x or d.endswith("." + x) for x in BLOCKED_PUBLIC_DOMAINS)


def is_official(url):
    d = domain(url)
    return bool(
        d and not is_blocked(url)
        and (d in OFFICIAL_DOMAINS or d.endswith(".gov.in") or d.endswith(".nic.in"))
    )


def sanitize_external_url(url):
    """SarkariResult/FreeJobAlert jaise third-party links ko hata deta hai."""
    u = str(url or "").strip()
    if not u.startswith(("https://", "http://")):
        return ""
    if is_blocked(u):
        return ""
    return u


def slugify(title):
    slug = re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-")[:85]
    return slug or hashlib.md5(str(time.time()).encode()).hexdigest()[:12]


def stable_id(title, url=""):
    key = clean_text(title).lower() + "|" + str(url).strip().lower()
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def fetch(url, timeout=20):
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        r.raise_for_status()
        return r.text
    except Exception as e:
        print("Fetch error:", url, e)
        return ""


def normalize_header(value):
    return re.sub(r"[^a-z0-9]", "", clean_text(value).lower())


def find_col(headers, candidates):
    for candidate in candidates:
        target = normalize_header(candidate)
        for original, normalized in headers.items():
            if normalized == target:
                return original
    for candidate in candidates:
        target = normalize_header(candidate)
        for original, normalized in headers.items():
            if target and target in normalized:
                return original
    return None


def import_google_sheet():
    print("Reading Google Sheets...")
    response = requests.get(SHEET_CSV_URL, headers=HEADERS, timeout=30)
    response.raise_for_status()
    if "text/html" in response.headers.get("Content-Type", "").lower() and "<html" in response.text[:500].lower():
        raise RuntimeError("Google Sheet CSV not public. Set sharing to Anyone with link - Viewer.")
    reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    if not reader.fieldnames:
        raise RuntimeError("Sheet header row missing")
    headers = {h: normalize_header(h) for h in reader.fieldnames if h}
    cols = {
        "title": find_col(headers, ["job title", "title", "vacancy title", "post name", "job name", "recruitment", "post"]),
        "apply": find_col(headers, ["apply link", "official link", "apply url", "application link", "notification link", "website", "url", "link"]),
        "source": find_col(headers, ["source", "department", "organization"]),
        "last_date": find_col(headers, ["last date", "application last date", "closing date", "deadline"]),
        "pdf": find_col(headers, ["pdf link", "notification pdf", "official pdf", "pdf url"]),
        "description": find_col(headers, ["description", "details", "job details", "content", "information", "notification details"]),
        "category": find_col(headers, ["category", "type", "section"]),
        "date": find_col(headers, ["publish date", "date", "updated", "start date"]),
        "col1": find_col(headers, ["column 1"]),
        "col2": find_col(headers, ["column 2"]),
        "start_date": find_col(headers, ["start date", "application start date"]),
        "total_posts": find_col(headers, ["total posts", "total vacancies", "vacancies"]),
        "qualification": find_col(headers, ["qualification", "eligibility", "educational qualification"]),
        "age_limit": find_col(headers, ["age limit", "age"]),
        "application_fee": find_col(headers, ["application fee", "fee"]),
        "selection_process": find_col(headers, ["selection process", "selection procedure"]),
        "salary": find_col(headers, ["salary", "pay scale"]),
        "exam_date": find_col(headers, ["exam date", "examination date"]),
        "official_website": find_col(headers, ["official website", "department website"]),
    }
    if not cols["title"]:
        raise RuntimeError("Job Title column not found")
    imported = []
    for row in reader:
        get = lambda key: clean_text(row.get(cols[key])) if cols[key] else ""
        title = get("title")
        if not title:
            continue

        raw_apply = get("apply")
        apply_url = sanitize_external_url(raw_apply)
        pdf_url = sanitize_external_url(get("pdf"))
        official_site = sanitize_external_url(get("official_website"))

        jid = stable_id(title, apply_url or raw_apply)
        slug = slugify(title) + "-" + jid[:6]
        date_value = get("date")

        job = {
            "id": jid,
            "slug": slug,
            "page_url": f"pages/{slug}.html",
            "title": title,
            "description": get("description"),
            "details": [get("description")] if get("description") else [],
            "content": "",
            "official_apply": apply_url,
            "pdf_link": pdf_url,
            "last_date": get("last_date"),
            "source": get("source") or "FAB5HOST",
            "category": get("category") or "Latest Jobs",
            "sheet_column_1": get("col1"),
            "sheet_column_2": get("col2"),
            "start_date": get("start_date"),
            "total_posts": get("total_posts"),
            "qualification": get("qualification"),
            "age_limit": get("age_limit"),
            "application_fee": get("application_fee"),
            "selection_process": get("selection_process"),
            "salary": get("salary"),
            "exam_date": get("exam_date"),
            "official_website": official_site,
            "pubDate": date_value or datetime.now(timezone.utc).isoformat(),
            "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "verification_status": "official_verified" if is_official(apply_url) else "sheet_source_pending_official_check",
        }
        imported.append(job)
    print("Google Sheets rows:", len(imported))
    return imported


def google_news_rss(query):
    url = "https://news.google.com/rss/search?q=" + quote(query) + "&hl=en-IN&gl=IN&ceid=IN:en"
    feed = feedparser.parse(url)
    return [{"title": clean_text(e.get("title")), "url": e.get("link", ""), "date": e.get("published", "")} for e in feed.entries[:15]]


def resolve_google_url(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        return r.url
    except Exception:
        return url


def extract_article(url):
    page = fetch(url)
    if not page:
        return "", [], []
    soup = BeautifulSoup(page, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "nav", "footer", "header"]):
        tag.decompose()
    title = clean_text(soup.title.get_text()) if soup.title else ""
    paragraphs = []
    for p in soup.find_all(["p", "li"]):
        value = clean_text(p.get_text(" ", strip=True))
        if len(value) > 35:
            paragraphs.append(value)
    paragraphs = list(dict.fromkeys(paragraphs))
    links = []
    for a in soup.find_all("a", href=True):
        link = urljoin(url, a["href"])
        label = clean_text(a.get_text(" ", strip=True))
        if link.startswith("http") and is_official(link):
            links.append({"text": label, "url": link})
    return title, paragraphs[:80], links


def vacancy_like(title, text):
    content = (title + " " + text).lower()
    return any(k in content for k in [
        "recruitment", "vacancy", "jobs", "job", "apply online",
        "notification", "admit card", "result", "bharti", "भर्ती",
        "rojgar", "application form", "answer key"
    ])


def find_official_apply(links):
    for item in links:
        if is_official(item["url"]) and any(k in item["text"].lower() for k in [
            "apply", "online", "registration", "application", "official website", "notification"
        ]):
            return item["url"]
    return ""


def merge_job(old, new):
    merged = dict(old)
    for key, value in new.items():
        if key in ("id", "slug"):
            continue
        if value not in (None, "", []):
            merged[key] = value
    merged["official_apply"] = sanitize_external_url(merged.get("official_apply"))
    merged["pdf_link"] = sanitize_external_url(merged.get("pdf_link"))
    merged["official_website"] = sanitize_external_url(merged.get("official_website"))
    slug = merged.get("slug") or new.get("slug")
    merged["slug"] = slug
    merged["page_url"] = f"pages/{slug}.html"
    return merged


def e(value):
    return html.escape(str(value or ""), quote=True)


def detail_page(job):
    title = e(job.get("title"))
    category = e(job.get("category") or "Government Update")
    desc = clean_text(job.get("description"))
    details = job.get("details") if isinstance(job.get("details"), list) else []
    paragraphs = []
    if desc:
        paragraphs.append("<p>" + e(desc) + "</p>")
    for line in details:
        if clean_text(line) and clean_text(line) != desc:
            paragraphs.append("<p>" + e(line) + "</p>")
    if not paragraphs:
        paragraphs.append(
            "<p>इस भर्ती की विस्तृत जानकारी आधिकारिक नोटिफिकेशन में उपलब्ध होने पर यहां अपडेट की जाएगी। "
            "आवेदन से पहले विभाग की आधिकारिक वेबसाइट पर जानकारी जरूर जांचें।</p>"
        )

    apply_url = sanitize_external_url(job.get("official_apply") or job.get("apply_link") or job.get("official_website"))
    pdf_url = sanitize_external_url(job.get("pdf_link") or job.get("pdf"))
    official_site = sanitize_external_url(job.get("official_website"))

    links = []
    if apply_url:
        links.append(f'<a class="action primary" href="{e(apply_url)}" target="_blank" rel="noopener noreferrer">Apply Online / Official Website</a>')
    if official_site and official_site != apply_url:
        links.append(f'<a class="action secondary" href="{e(official_site)}" target="_blank" rel="noopener noreferrer">Official Website</a>')
    if pdf_url:
        links.append(f'<a class="action secondary" href="{e(pdf_url)}" target="_blank" rel="noopener noreferrer">Download Official Notification PDF</a>')
    if not links:
        links.append('<span class="pending">Official apply/PDF link अभी उपलब्ध नहीं है।</span>')

    fields = [
        ("Department / Source", job.get("source")),
        ("Category", job.get("category")),
        ("Application Start Date", job.get("start_date")),
        ("Last Date to Apply", job.get("last_date")),
        ("Total Vacancies", job.get("total_posts") or job.get("vacancies")),
        ("Qualification", job.get("qualification") or job.get("eligibility")),
        ("Age Limit", job.get("age_limit")),
        ("Application Fee", job.get("application_fee") or job.get("fee")),
        ("Selection Process", job.get("selection_process")),
        ("Salary", job.get("salary")),
        ("Exam Date", job.get("exam_date")),
        ("Updated", job.get("updated")),
    ]
    rows = "".join(
        f'<tr><th>{e(k)}</th><td>{e(v) if v else "अभी उपलब्ध नहीं"}</td></tr>'
        for k, v in fields
    )
    status = job.get("verification_status", "")
    warning = (
        '<div class="notice"><b>महत्वपूर्ण:</b> आवेदन करने से पहले अंतिम तारीख, योग्यता, फीस और नियम '
        'आधिकारिक नोटिफिकेशन से जरूर मिलाएं। जो जानकारी उपलब्ध नहीं है, उसे अनुमान से नहीं भरा गया है।</div>'
    )
    if "unverified" in str(status).lower():
        warning = (
            '<div class="notice warn"><b>जांच जरूरी:</b> यह अपडेट अभी आधिकारिक रूप से सत्यापित नहीं है। '
            'इसे अंतिम भर्ती सूचना न मानें।</div>'
        )

    return f"""<!doctype html><html lang="hi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="description" content="{e(desc[:155] or job.get('title'))}"><meta name="robots" content="index,follow"><title>{title} | FAB5HOST</title><style>
:root{{--navy:#0B1F3A;--teal:#0D6E6E;--saffron:#D96B27;--bg:#F1F5F9;--text:#0F172A;--muted:#475569;--border:#E2E8F0}}*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.65 Inter,Arial,sans-serif}}header{{background:var(--navy);border-bottom:4px solid var(--saffron);color:white;padding:15px max(18px,calc((100% - 1100px)/2));display:flex;justify-content:space-between;gap:12px;align-items:center}}header a{{color:#fff;text-decoration:none;font-weight:800;font-size:22px}}header span{{font-size:12px;color:#CBD5E1}}main{{max-width:1000px;margin:24px auto;padding:0 16px}}.crumb{{font-size:13px;margin-bottom:14px}}.crumb a{{color:var(--teal);text-decoration:none}}.panel{{background:#fff;border:1px solid var(--border);border-radius:12px;padding:clamp(16px,3vw,28px);box-shadow:0 3px 12px #0f172a0a}}.tag{{display:inline-block;background:#EFF6FF;color:#1E40AF;padding:4px 10px;border-radius:5px;font-weight:700;font-size:12px}}h1{{font-size:clamp(23px,4vw,32px);line-height:1.3;color:var(--navy);margin:12px 0}}h2{{background:var(--navy);color:#fff;font-size:18px;padding:9px 13px;border-radius:6px;margin:25px 0 12px}}.actions{{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}}.action{{display:inline-block;padding:10px 15px;border-radius:6px;text-decoration:none;font-weight:700;color:white}}.primary{{background:var(--teal)}}.secondary{{background:var(--saffron)}}.pending{{color:#92400E;background:#FEF3C7;padding:10px;border-radius:6px}}table{{width:100%;border-collapse:collapse}}th,td{{border:1px solid var(--border);padding:11px;text-align:left;vertical-align:top}}th{{width:34%;background:#F8FAFC}}.notice{{background:#F0FDF4;border:1px solid #BBF7D0;color:#14532D;padding:13px;border-radius:7px;margin:18px 0}}.notice.warn{{background:#FFF7ED;border-color:#FED7AA;color:#9A3412}}.content p{{margin:10px 0}}footer{{text-align:center;color:var(--muted);font-size:12px;padding:25px}}@media(max-width:600px){{th,td{{padding:8px;font-size:13px}}th{{width:40%}}}}</style></head><body><header><a href="../index.html">FAB5HOST</a><span>Your Future, Our Updates</span></header><main><div class="crumb"><a href="../index.html">Home</a> / {category} / Details</div><article class="panel"><span class="tag">{category}</span><h1>{title}</h1><p>FAB5HOST पर भर्ती की जानकारी</p><div class="actions">{"".join(links)}</div>{warning}<h2>भर्ती की महत्वपूर्ण जानकारी</h2><table>{rows}</table><h2>विस्तृत जानकारी / Official Notice</h2><div class="content">{"".join(paragraphs)}</div><h2>आवेदन करने से पहले</h2><ul><li>आधिकारिक नोटिफिकेशन पूरा पढ़ें।</li><li>अपनी योग्यता और आयु सीमा जांचें।</li><li>आवेदन की अंतिम तारीख और फीस आधिकारिक वेबसाइट पर जांचें।</li><li>आवेदन और भुगतान की रसीद सुरक्षित रखें।</li></ul><div class="actions">{"".join(links)}</div><p><a href="../index.html">← FAB5HOST Homepage पर वापस जाएं</a></p></article></main><footer>© FAB5HOST · Your Future, Our Updates · जानकारी आधिकारिक स्रोत से जांचकर ही आवेदन करें।</footer></body></html>"""


def make_page(job):
    slug = job.get("slug") or slugify(job.get("title")) + "-" + stable_id(job.get("title"), job.get("official_apply"))[:6]
    job["slug"] = slug
    job["page_url"] = f"pages/{slug}.html"
    (PAGES / (slug + ".html")).write_text(detail_page(job), encoding="utf-8")


def create_index(jobs):
    cards = []
    for job in jobs:
        slug = e(job.get("slug"))
        title = e(job.get("title"))
        cards.append(f'<article><h3><a href="../pages/{slug}.html">{title}</a></h3><p>{e(job.get("updated"))}</p></article>')
    (OUT / "index.html").write_text(
        '<!doctype html><html lang="hi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>FAB5HOST Updates</title><h1>FAB5HOST Updates</h1>' + ''.join(cards) + '</html>',
        encoding="utf-8"
    )


def main():
    existing = []
    if JSON_FILE.exists():
        try:
            existing = json.loads(JSON_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            raise SystemExit(f"STOP: jobs.json unreadable; refusing to overwrite old records: {exc}")
        if not isinstance(existing, list):
            raise SystemExit("STOP: jobs.json is not a list; refusing to overwrite existing data")

    legacy = OUT / "jobs.json"
    if not existing and legacy.exists():
        try:
            old = json.loads(legacy.read_text(encoding="utf-8"))
            if isinstance(old, list):
                existing = old
        except Exception as exc:
            print("Legacy data not imported:", exc)

    for j in existing:
        if isinstance(j, dict):
            j["official_apply"] = sanitize_external_url(j.get("official_apply"))
            j["pdf_link"] = sanitize_external_url(j.get("pdf_link"))
            j["official_website"] = sanitize_external_url(j.get("official_website"))

    by_id = {j.get("id"): i for i, j in enumerate(existing) if isinstance(j, dict) and j.get("id")}
    by_title_link = {
        (clean_text(j.get("title")).lower(), clean_text(j.get("official_apply") or j.get("apply_link")).lower()): i
        for i, j in enumerate(existing) if isinstance(j, dict)
    }

    added = updated = 0
    try:
        sheet_jobs = import_google_sheet()
    except Exception as exc:
        print("Google Sheets import warning:", exc)
        sheet_jobs = []

    for job in sheet_jobs:
        key = (job["title"].lower(), clean_text(job.get("official_apply")).lower())
        idx = by_id.get(job["id"], by_title_link.get(key))
        if idx is not None:
            existing[idx] = merge_job(existing[idx], job)
            updated += 1
        else:
            existing.insert(0, job)
            added += 1
            by_id = {j.get("id"): i for i, j in enumerate(existing) if isinstance(j, dict) and j.get("id")}
            by_title_link = {
                (clean_text(j.get("title")).lower(), clean_text(j.get("official_apply") or j.get("apply_link")).lower()): i
                for i, j in enumerate(existing) if isinstance(j, dict)
            }

    leads = []
    for query in SEARCHES:
        print("Searching RSS:", query)
        for item in google_news_rss(query):
            url = resolve_google_url(item["url"])
            if not url or is_blocked(url):
                continue
            article_title, paragraphs, links = extract_article(url)
            title = item["title"] or article_title
            if not vacancy_like(title, " ".join(paragraphs)):
                continue
            official = find_official_apply(links)
            if not official:
                leads.append({"title": title, "source_url": url, "source": "News RSS - unverified", "verification_status": "unverified"})
                continue
            jid = stable_id(title, official)
            if jid in by_id:
                continue
            slug = slugify(title) + "-" + jid[:6]
            job = {
                "id": jid,
                "slug": slug,
                "page_url": f"pages/{slug}.html",
                "title": title,
                "details": paragraphs,
                "description": " ".join(paragraphs[:5]),
                "official_apply": official,
                "source": "Official source discovered via RSS",
                "category": "Latest Jobs",
                "verification_status": "official_domain_link_found",
                "pubDate": item.get("date") or datetime.now(timezone.utc).isoformat(),
                "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            }
            existing.insert(0, job)
            added += 1
            by_id[jid] = 0
            time.sleep(0.4)

    for job in existing:
        if isinstance(job, dict) and job.get("title"):
            make_page(job)

    JSON_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    legacy.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "unverified_leads.json").write_text(json.dumps(leads, ensure_ascii=False, indent=2), encoding="utf-8")
    create_index(existing)
    print("Google Sheet new:", added, "| refreshed:", updated, "| unverified RSS leads:", len(leads), "| total retained:", len(existing))


if __name__ == "__main__":
    main()
