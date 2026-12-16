import os
import re
import json
import html
import hashlib
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse
from pathlib import Path

import requests
import feedparser
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
OUT = ROOT / "auto_jobs"
PAGES = OUT / "pages"
OUT.mkdir(exist_ok=True)
PAGES.mkdir(exist_ok=True)

ROOT_JSON_FILE = ROOT / "jobs.json"
OUT_JSON_FILE = OUT / "jobs.json"
INDEX_FILE = OUT / "index.html"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}

DIRECT_FEEDS = [
    "https://www.freejobalert.com/feed/",
    "https://sarkariresult.com.cm/feed/",
    "https://news.google.com/rss/search?q=government+jobs+recruitment+notification+India+when:2d&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=SSC+UPSC+Railway+Bank+Police+admit+card+result+when:2d&hl=en-IN&gl=IN&ceid=IN:en",
]

OFFICIAL_DOMAINS = {
    "ssc.gov.in",
    "upsc.gov.in",
    "nta.ac.in",
    "ibps.in",
    "rrbapply.gov.in",
    "indianrailways.gov.in",
    "joinindianarmy.nic.in",
    "joinindiannavy.gov.in",
    "agnipathvayu.cdac.in",
    "drdo.gov.in",
    "esic.gov.in",
    "epfindia.gov.in",
    "indiapost.gov.in",
    "sbi.co.in",
    "hssc.gov.in",
    "hpsc.gov.in",
    "psc.gov.in",
}

BLOCKED_PUBLIC_DOMAINS = {
    "freejobalert.com",
    "sarkariresult.com",
    "sarkariresult.com.cm",
}


def clean_text(value):
    value = html.unescape(value or "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def domain(url):
    try:
        return urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def is_blocked(url):
    d = domain(url)
    return any(d == x or d.endswith("." + x) for x in BLOCKED_PUBLIC_DOMAINS)


def is_official(url):
    d = domain(url)
    if not d or is_blocked(url):
        return False
    if d in OFFICIAL_DOMAINS:
        return True
    if d.endswith(".gov.in") or d.endswith(".nic.in"):
        return True
    return False


def slugify(title):
    title = title.lower()
    title = re.sub(r"[^a-z0-9]+", "-", title)
    title = title.strip("-")[:80]
    if not title:
        title = hashlib.md5(str(time.time()).encode()).hexdigest()[:12]
    return title


def fetch(url, timeout=20):
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        r.raise_for_status()
        return r.text
    except Exception as e:
        print("Fetch error:", url, e)
        return ""


def sanitize_html_content(raw_html):
    if not raw_html:
        return "", [], ""

    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "nav", "footer", "header", "img"]):
        tag.decompose()

    official_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = clean_text(a.get_text(" ", strip=True))
        if href.startswith("http") and is_official(href):
            official_links.append({"text": text, "url": href})
            a["target"] = "_blank"
            a["rel"] = "noopener noreferrer"
        else:
            a.replace_with(text)

    paragraphs = []
    for el in soup.find_all(["p", "li", "tr"]):
        txt = clean_text(el.get_text(" ", strip=True))
        if len(txt) > 25:
            paragraphs.append(txt)
    paragraphs = list(dict.fromkeys(paragraphs))

    cleaned_html = str(soup)
    cleaned_html = re.sub(
        r"FreeJobAlert\.com|FreeJobAlert|SarkariResult\.com\.cm|Sarkari\s*Result",
        "FAB5HOST",
        cleaned_html,
        flags=re.IGNORECASE,
    )
    return cleaned_html, paragraphs[:60], official_links


def extract_from_entry(entry):
    title = clean_text(entry.get("title", ""))
    title = re.sub(r"\s*-\s*(FreeJobAlert|Sarkari\s*Result).*$", "", title, flags=re.IGNORECASE).strip()

    pub_date = entry.get("published") or entry.get("updated") or datetime.now(timezone.utc).isoformat()
    link = entry.get("link", "")

    # 1. Check RSS content/summary first (works reliably without JS redirects)
    rss_html = ""
    if entry.get("content"):
        rss_html = entry["content"][0].get("value", "")
    elif entry.get("summary"):
        rss_html = entry.get("summary", "")

    cleaned_html, paragraphs, official_links = sanitize_html_content(rss_html)

    # 2. If RSS summary is short and URL is directly fetchable (not Google News JS wrapper), fetch full page
    if len(" ".join(paragraphs)) < 150 and link and "news.google.com" not in link:
        page_html = fetch(link)
        if page_html:
            page_clean, page_paras, page_links = sanitize_html_content(page_html)
            if len(" ".join(page_paras)) > len(" ".join(paragraphs)):
                cleaned_html = page_clean
                paragraphs = page_paras
                official_links = page_links

    return title, pub_date, cleaned_html, paragraphs, official_links


def vacancy_like(title, text):
    content = (title + " " + text).lower()
    keywords = [
        "recruitment", "vacancy", "jobs", "job",
        "apply online", "notification", "admit card",
        "hall ticket", "result", "merit list", "answer key",
        "government", "bharti", "भर्ती", "rojgar",
        "application form", "exam", "cutoff", "syllabus"
    ]
    return any(k in content for k in keywords)


def find_official_apply(links):
    for item in links:
        if is_official(item["url"]):
            text = item["text"].lower()
            if any(k in text for k in ["apply", "online", "registration", "application", "official", "download", "result", "admit"]):
                return item["url"]
    return links[0]["url"] if links else ""


def make_page(job):
    title = html.escape(job["title"])
    details = job.get("details", [])
    paragraphs = "".join("<p>" + html.escape(p) + "</p>" for p in details[:45])

    apply_button = ""
    if job.get("official_apply"):
        apply_button = f"""
        <a class="apply"
           href="{html.escape(job['official_apply'], quote=True)}"
           target="_blank"
           rel="noopener noreferrer">
           Official Website / Link
        </a>
        """

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} | FAB5HOST</title>
<meta name="description" content="{html.escape(title)} government vacancy information and notification details.">
<style>
body{{font-family:Arial,sans-serif;background:#f4f7fb;margin:0;color:#182238}}
header{{background:#101c3b;color:white;padding:22px}}
main{{max-width:900px;margin:20px auto;padding:20px;background:white;border-radius:12px}}
h1{{line-height:1.4}}
p{{line-height:1.8}}
.apply{{display:inline-block;background:#087b42;color:white;padding:14px 20px;border-radius:8px;text-decoration:none;font-weight:bold;margin:15px 0}}
.notice{{padding:12px;background:#fff3cd;border-radius:8px}}
footer{{padding:20px;text-align:center}}
</style>
</head>
<body>
<header>
<a href="../../index.html" style="color:white;text-decoration:none;font-weight:bold;">FAB5HOST</a>
</header>
<main>
<h1>{title}</h1>
<p>Information updated: {html.escape(job["updated"])}</p>
<div class="notice">
Please verify dates, eligibility and documents from the official notification before applying.
</div>
{apply_button}
<h2>Recruitment Details</h2>
{paragraphs}
{apply_button}
</main>
<footer>FAB5HOST — Government Job Updates</footer>
</body>
</html>
"""
    (PAGES / f"{job['slug']}.html").write_text(page, encoding="utf-8")


def create_index(jobs):
    cards = []
    for job in jobs[:100]:
        cards.append(f"""
        <article>
        <h3>
        <a href="pages/{html.escape(job['slug'])}.html">
        {html.escape(job['title'])}
        </a>
        </h3>
        <p>{html.escape(job.get('updated', ''))}</p>
        </article>
        """)

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Latest Government Jobs | FAB5HOST</title>
<style>
body{{font-family:Arial;background:#f3f6fb;padding:15px}}
article{{background:white;padding:16px;margin:12px 0;border-radius:10px}}
a{{color:#075bb5;text-decoration:none}}
</style>
</head>
<body>
<h1>Latest Government Jobs</h1>
{''.join(cards)}
</body>
</html>"""
    INDEX_FILE.write_text(page, encoding="utf-8")


def load_existing():
    for path in (ROOT_JSON_FILE, OUT_JSON_FILE):
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    return data
            except Exception:
                pass
    return []


def main():
    existing = load_existing()
    known_ids = {j.get("id") for j in existing if isinstance(j, dict) and j.get("id")}
    known_titles = {j.get("title", "").lower().strip() for j in existing if isinstance(j, dict)}

    added = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    for feed_url in DIRECT_FEEDS:
        print("Fetching feed:", feed_url)
        raw_xml = fetch(feed_url)
        if not raw_xml:
            continue

        feed = feedparser.parse(raw_xml)
        print(f"Found {len(feed.entries)} entries")

        for entry in feed.entries[:25]:
            title, pub_date, cleaned_html, paragraphs, links = extract_from_entry(entry)
            if not title or len(title) < 10:
                continue

            combined = " ".join(paragraphs)
            if not vacancy_like(title, combined):
                continue

            job_id = hashlib.sha256(title.lower().encode()).hexdigest()[:16]
            if job_id in known_ids or title.lower().strip() in known_titles:
                continue

            official = find_official_apply(links)
            slug = slugify(title)

            if not cleaned_html or len(cleaned_html.strip()) < 40:
                cleaned_html = f"<p><strong>{html.escape(title)}</strong></p>" + "".join(
                    f"<p>{html.escape(p)}</p>" for p in paragraphs
                )

            if official and official not in cleaned_html:
                cleaned_html += (
                    f'<p style="margin-top:15px;">'
                    f'<a href="{html.escape(official)}" target="_blank" rel="noopener noreferrer">'
                    f'Official Website / Notification Link</a></p>'
                )

            job = {
                "id": job_id,
                "slug": slug,
                "title": title,
                "pubDate": pub_date or now_iso,
                "updated": now_str,
                "description": paragraphs[0] if paragraphs else title,
                "content": cleaned_html,
                "details": paragraphs,
                "official_apply": official,
            }

            existing.insert(0, job)
            known_ids.add(job_id)
            known_titles.add(title.lower().strip())

            make_page(job)
            added += 1
            print("Added:", title)
            time.sleep(0.5)

    # Keep latest 250 posts so JSON stays fast
    existing = existing[:250]

    json_payload = json.dumps(existing, ensure_ascii=False, indent=2)
    ROOT_JSON_FILE.write_text(json_payload, encoding="utf-8")
    OUT_JSON_FILE.write_text(json_payload, encoding="utf-8")

    create_index(existing)

    print("New jobs added:", added)
    print("Total saved jobs:", len(existing))


if __name__ == "__main__":
    main()
