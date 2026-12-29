"""Open the banks' public pages and pull out their text.

Pages that load without their rates are opened again in headless Chrome, because many banks fill rates in with
JavaScript. Pages that refuse automated visitors are listed, never worked around.
"""
import collections
import concurrent.futures as cf
import hashlib
import html
import pathlib
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from urllib.parse import urlsplit

from catalog import current

AGENT = "Mozilla/5.0 (compatible; CardRateChecker/1.0)"
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME = MAC_CHROME if pathlib.Path(MAC_CHROME).exists() else shutil.which("google-chrome")
MAX_BYTES = 8_000_000

try:
    import certifi
    TLS = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    TLS = ssl.create_default_context()


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html,application/pdf,*/*",
                                                   "Accept-Language": "en-US"})
    with urllib.request.urlopen(request, timeout=20, context=TLS) as response:
        return response.read(MAX_BYTES), response.headers.get_content_type()


def robots(host):
    """The site's rules for automated visitors, or None when they cannot be read."""
    rules = urllib.robotparser.RobotFileParser()
    try:
        body, _ = get(f"https://{host}/robots.txt")
        rules.parse(body.decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            return None
        rules.allow_all = True
    except Exception:
        return None
    return rules


def to_text(body, kind):
    if kind == "application/pdf" or body[:5] == b"%PDF-":
        return subprocess.run(["pdftotext", "-layout", "-", "-"], input=body, capture_output=True, timeout=30).stdout.decode()
    page = body.decode("utf-8", "replace")
    page = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", page)
    page = html.unescape(re.sub(r"(?s)<[^>]+>", " ", page))
    return re.sub(r"\s+", " ", page).strip()


def refused(text):
    """A page that answered with a block or a security check instead of its content."""
    return len(text) < 2000 and re.search(r"access denied|security check|enable cookies|are you a (?:human|robot)|captcha",
                                          text, re.I) is not None


def rates(card, today):
    return {card["baseRate"], *(r["rate"] for r in current(card, today))} - {0}


def shows(text, rate):
    number = re.escape(f"{rate:g}")
    return re.search(rf"(?<![\d.,]){number}(?:\.0+)?\s*(?:%|percent|[x×](?!\w)|(?:[\w®™-]+\s+){{0,4}}(?:points?|miles?)\b)",
                     text, re.I) is not None


def missing(text, wanted):
    return sorted(rate for rate in wanted if not shows(text, rate))


def fetch_host(host, urls):
    rules, found = robots(host), {}
    for url in urls:
        if rules is None:
            found[url] = ("unreachable", "")
        elif not rules.can_fetch(AGENT, url):
            found[url] = ("not allowed", "")
        else:
            try:
                text = to_text(*get(url))
                found[url] = ("refused", "") if refused(text) else ("loaded", text)
            except urllib.error.HTTPError as error:
                found[url] = (f"HTTP {error.code}", "")
            except Exception as error:
                found[url] = (f"failed: {type(error).__name__}", "")
            time.sleep(1)
    return found


browser_refused = set()
host_locks = collections.defaultdict(threading.Lock)


def fetch_browser(url):
    # One page per site at a time, and no more once a site refuses.
    host = urlsplit(url).hostname
    with host_locks[host], tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        if host in browser_refused:
            return None
        process = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--mute-audio", f"--user-data-dir={profile}",
             "--virtual-time-budget=12000", "--timeout=20000", "--dump-dom", url],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            body, _ = process.communicate(timeout=35)
        except subprocess.TimeoutExpired:
            process.kill()
            body, _ = process.communicate()
        text = to_text(body, "text/html")
        if refused(text):
            browser_refused.add(host)
            return None
        return text


def fetch(wanted):
    """{url: rates we expect on it} to {url: (problem or None, text)}."""
    hosts = collections.defaultdict(list)
    for url in wanted:
        hosts[urlsplit(url).hostname].append(url)
    pages = {}
    with cf.ThreadPoolExecutor(12) as pool:
        for found in pool.map(lambda item: fetch_host(*item), hosts.items()):
            pages.update(found)
    again = [u for u, (status, text) in pages.items() if status == "loaded" and missing(text, wanted[u])
             and not urlsplit(u).path.endswith(".pdf")] if CHROME else []
    with cf.ThreadPoolExecutor(5) as pool:
        for url, text in zip(again, pool.map(fetch_browser, again)):
            if text and len(missing(text, wanted[url])) < len(missing(pages[url][1], wanted[url])):
                pages[url] = ("loaded", text)
    result = {}
    for url, (status, text) in pages.items():
        if status == "loaded" and wanted[url] and not wording(text):
            status = "page opened without any rates"
        result[url] = (None if status == "loaded" else status, text)
    return result


def wording(text):
    """The words around each rate, without interest rates such as 27.49% and discounts such as 10% off."""
    found = re.finditer(r"(?<![\d.,])(?!\d\d\.\d\d)\d{1,2}(?:\.\d+)?\s*(?:%|percent|[x×](?!\w)|points?\b|miles?\b)(?:[^\w.;]+\w+){0,6}", text, re.I)
    return sorted({re.sub(r"\W+", " ", m[0].lower()) + ("%" if "%" in m[0] else "") for m in found
                   if not re.search(r"\bAPR\b|%\s*(?:off|or more)\b", m[0], re.I)})


def fingerprint(text):
    """Changes only when wording around a rate changes. Holds no page text."""
    return hashlib.sha256("\n".join(wording(text)).encode()).hexdigest()[:24]
