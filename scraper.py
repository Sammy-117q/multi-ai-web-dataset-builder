import re
from urllib.parse import urlparse

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

NOISE_TAGS = [
    "script", "style", "noscript", "iframe", "svg", "canvas",
    "nav", "footer", "aside", "form", "button",
]


def _clean_text(raw):
    if not raw:
        return ""
    # Convert Markdown links [Anchor Text](https://...) -> Anchor Text
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)", r"\1", raw)
    # Remove bare URLs and residual Markdown symbols
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[#*_`>|]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _parse_html_document(url, html_content):
    soup = BeautifulSoup(html_content, "html.parser")

    page_title = ""
    if soup.title and soup.title.string:
        page_title = _clean_text(soup.title.string)
    if not page_title:
        h1 = soup.find("h1")
        page_title = _clean_text(h1.get_text(" ", strip=True)) if h1 else urlparse(url).netloc

    for tag in soup(NOISE_TAGS):
        tag.decompose()

    main_container = (
        soup.find("main")
        or soup.find("article")
        or soup.find(id=re.compile(r"(content|main|primary|program|school|faculty)", re.I))
        or soup.body
        or soup
    )

    headings = []
    for h in main_container.find_all(["h1", "h2", "h3", "h4"]):
        txt = _clean_text(h.get_text(" ", strip=True))
        if 3 <= len(txt) <= 180 and txt not in headings:
            headings.append(txt)

    list_items = []
    for li in main_container.find_all(["li", "dt", "td"]):
        txt = _clean_text(li.get_text(" ", strip=True))
        if 4 <= len(txt) <= 220 and txt not in list_items:
            list_items.append(txt)

    paragraphs = []
    for p in main_container.find_all("p"):
        txt = _clean_text(p.get_text(" ", strip=True))
        if len(txt) >= 25 and txt not in paragraphs:
            paragraphs.append(txt)

    combined_blocks = list(dict.fromkeys(headings + list_items + paragraphs))
    full_text = "\n".join(combined_blocks)
    if len(full_text) < 250:
        full_text = _clean_text(main_container.get_text("\n", strip=True))

    return {
        "status": "success",
        "url": url,
        "page_title": page_title or urlparse(url).netloc,
        "headings": headings[:60],
        "list_items": list_items[:120],
        "paragraphs": paragraphs[:40],
        "text": full_text[:12000],
    }


def _fetch_via_jina_reader(url):
    jina_url = f"https://r.jina.ai/{url}"
    resp = requests.get(
        jina_url,
        headers={"User-Agent": BROWSER_HEADERS["User-Agent"], "Accept": "text/plain"},
        timeout=25,
    )
    if resp.status_code != 200 or len(resp.text.strip()) < 200:
        return None

    lines = resp.text.splitlines()
    page_title = urlparse(url).netloc
    headings = []
    list_items = []
    paragraphs = []
    clean_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("Title:"):
            page_title = _clean_text(stripped.replace("Title:", "", 1))
            continue
        if stripped.startswith(("URL Source:", "Markdown Content:", "Published Time:")):
            continue
        if stripped.startswith(("![", "[![")):
            continue

        cleaned = _clean_text(stripped)
        if len(cleaned) < 3:
            continue

        if stripped.startswith("#"):
            if cleaned not in headings:
                headings.append(cleaned)
        elif stripped.startswith(("*", "-", "•")) or re.match(r"^\d+\.", stripped):
            if cleaned not in list_items:
                list_items.append(cleaned)
        elif len(cleaned) >= 30:
            if cleaned not in paragraphs:
                paragraphs.append(cleaned)

        clean_lines.append(cleaned)

    full_text = "\n".join(dict.fromkeys(clean_lines))
    if len(full_text) < 200:
        return None

    return {
        "status": "success",
        "url": url,
        "page_title": page_title or urlparse(url).netloc,
        "headings": headings[:60],
        "list_items": list_items[:120],
        "paragraphs": paragraphs[:40],
        "text": full_text[:12000],
    }


def scrape_url(url):
    # Tier 1: Direct browser-emulated HTML scrape (handles Kenyan .ac.ke SSL chains)
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=18, verify=False)
        if resp.status_code == 200 and len(resp.text) > 500:
            parsed = _parse_html_document(url, resp.text)
            if len(parsed["text"]) >= 350:
                return parsed
    except Exception:
        pass

    # Tier 2: Jina Reader fallback for JS-rendered portals (USIU, Daystar, SPAs)
    try:
        jina_parsed = _fetch_via_jina_reader(url)
        if jina_parsed:
            return jina_parsed
    except Exception:
        pass

    # Tier 3: Retry direct fetch with relaxed threshold if Jina was unavailable
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=18, verify=False)
        if resp.status_code == 200 and len(resp.text) > 150:
            return _parse_html_document(url, resp.text)
        return {"status": "error", "url": url, "message": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"status": "error", "url": url, "message": f"{exc.__class__.__name__}"}