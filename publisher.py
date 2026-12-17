import os, json, time, hashlib, re, html
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import requests
import feedparser
import xmlrpc.client
from xmlrpc.client import DateTime

BLOGFA_ENDPOINT = "https://www.blogfa.com/api/metaweblog.ashx"
STATE_FILE = "state.json"
MAX_POSTS_PER_RUN = 2
MAX_AGE_HOURS = 36

QUERIES = [
    '"ثبت نام" OR استخدام OR آزمون OR "مهلت ثبت نام" OR یارانه OR خودرو OR دانشگاه ایران',
    'خوی اخبار شهرستان خوی شهرداری فرمانداری آموزش و پرورش',
    'آذربایجان غربی خبر استخدام ثبت نام استانداری',
    'آذربایجان شرقی خبر استخدام ثبت نام',
    'فناوری اینترنت هوش مصنوعی ایران',
]

def rss_url(q):
    params = urlencode({"q": q, "hl": "fa", "gl": "IR", "ceid": "IR:fa"})
    return "https://news.google.com/rss/search?" + params

def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()

def entry_time(entry):
    try:
        return datetime.fromtimestamp(time.mktime(entry.published_parsed), timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"seen": []}

def save_state(state):
    state["seen"] = state.get("seen", [])[-1500:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def fetch_candidates(seen):
    now = datetime.now(timezone.utc)
    items = {}
    for q in QUERIES:
        feed = feedparser.parse(rss_url(q))
        for e in feed.entries:
            link = e.get("link", "").strip()
            title = clean(e.get("title", ""))
            summary = clean(e.get("summary", ""))
            if not link or not title:
                continue
            key = hashlib.sha256(link.encode()).hexdigest()
            if key in seen:
                continue
            published = entry_time(e)
            if now - published > timedelta(hours=MAX_AGE_HOURS):
                continue
            if len(summary) < 35:
                continue
            items[key] = {
                "key": key, "title": title, "summary": summary[:1800],
                "link": link, "published": published.isoformat(),
                "source": clean(e.get("source", {}).get("title", "")) or "Google News RSS"
            }
    return sorted(items.values(), key=lambda x: x["published"], reverse=True)

def validate_openai_key():
    # Remove accidental spaces/newlines when a key is pasted into GitHub Secrets.
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is empty. Check GitHub Actions Secrets.")
    response = requests.get(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30
    )
    if response.status_code == 401:
        try:
            detail = response.json().get("error", {}).get("message", "The API key was rejected.")
        except Exception:
            detail = "The API key was rejected."
        raise RuntimeError(
            "OpenAI rejected OPENAI_API_KEY (401). Replace the GitHub Secret with the FULL Secret key copied when it was created—not the Tracking ID and not the masked key shown on the details page. Details: " + detail
        )
    if not response.ok:
        raise RuntimeError(f"OpenAI key check failed ({response.status_code}): {response.text[:500]}")
    print("OpenAI API key check: OK")
    return api_key


def ai_article(item):
    api_key = os.environ["OPENAI_API_KEY"].strip()
    prompt = {
        "source_title": item["title"],
        "source_summary": item["summary"],
        "source_name": item["source"],
        "source_url": item["link"],
        "published_at": item["published"],
    }
    instructions = """تو دبیر خبر رسانه محلی خوی.نت هستی. فقط بر اساس داده‌های منبع بنویس؛ هیچ تاریخ، مبلغ، مهلت، شرط ثبت‌نام، نام مقام یا جزئیات تازه‌ای اختراع نکن. اگر متن منبع برای تهیه خبر کافی نیست یا خبر تکراری/تبلیغاتی/نامرتبط است، فقط JSON با publish=false بده. خبر را فارسی روان، دقیق و کوتاه بنویس. برای خبرهای ثبت‌نام و استخدام، اگر مهلت یا شرایط در متن منبع نیامده، صریحاً بنویس «جزئیات و مهلت را در اطلاعیه رسمی بررسی کنید» و لینک منبع را بیاور. متن را کپی نکن؛ خلاصه و بازنویسی کن. HTML ساده مجاز است. خروجی فقط JSON با کلیدهای publish (boolean), title (string), body (string), category (string) باشد. body باید خبر، زمان انتشار منبع، نام منبع و لینک مستقیم منبع را داشته باشد. هیچ ادعایی درباره تأیید مستقل خبر نکن."""
    r = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": "gpt-4.1-mini",
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}
            ]
        }, timeout=90
    )
    r.raise_for_status()
    data = json.loads(r.json()["choices"][0]["message"]["content"])
    if not data.get("publish"):
        return None
    title = clean(data.get("title", ""))
    body = data.get("body", "").strip()
    if not title or len(body) < 100:
        return None
    footer = (
        '<hr><p><strong>خوی.نت</strong> | رسانه اطلاع‌رسانی خوی</p>'
        '<p>این مطلب بر پایه اطلاعات منبع پیوندشده تهیه شده است. پیش از اقدام، اطلاعیه اصلی را بررسی کنید.</p>'
    )
    body += footer
    return {"title": title[:180], "description": body, "categories": [data.get("category", "اخبار") or "اخبار"]}

def probe_blogfa_endpoint():
    """Test the documented HTTPS endpoint with neutral and browser-like headers."""
    payload = """<?xml version="1.0"?><methodCall><methodName>blogger.getUsersBlogs</methodName><params><param><value><string></string></value></param><param><value><string></string></value></param><param><value><string></string></value></param></params></methodCall>"""
    tests = [
        ("default", {}),
        ("browser", {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Referer": "https://www.blogfa.com/",
        }),
        ("livewriter", {
            "User-Agent": "Windows Live Writer",
            "Accept": "*/*",
        }),
    ]
    for label, extra_headers in tests:
        try:
            headers = {"Content-Type": "text/xml", "Connection": "close"}
            headers.update(extra_headers)
            response = requests.post(
                BLOGFA_ENDPOINT, data=payload.encode("utf-8"),
                headers=headers, allow_redirects=False, timeout=20
            )
            snippet = clean(response.text)[:220]
            location = response.headers.get("Location", "")
            from urllib.parse import urlsplit
            parsed = urlsplit(location)
            safe_location = (parsed.scheme + "://" + parsed.netloc + parsed.path) if parsed.scheme else parsed.path
            print(
                "Blogfa HTTPS probe:", label,
                "status=", response.status_code,
                "location=", safe_location or "(none)",
                "content_type=", response.headers.get("Content-Type", "(none)"),
                "body=", snippet or "(empty)"
            )
        except Exception as exc:
            print("Blogfa HTTPS probe failed:", label, type(exc).__name__)

class BlogfaSafeTransport(xmlrpc.client.SafeTransport):
    """Use HTTPS and a conventional browser user-agent for Blogfa's XML-RPC gateway."""
    def send_headers(self, connection, headers):
        headers.append(("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"))
        headers.append(("Accept", "*/*"))
        super().send_headers(connection, headers)

def validate_blogfa_login():
    """Check Blogfa credentials without creating or publishing any post."""
    username = os.environ["BLOGFA_USERNAME"].strip()
    password = os.environ["BLOGFA_PASSWORD"].strip()
    try:
        server = xmlrpc.client.ServerProxy(
            BLOGFA_ENDPOINT, transport=BlogfaSafeTransport(), allow_none=True, use_datetime=True
        )
        blogs = server.blogger.getUsersBlogs("", username, password)
    except xmlrpc.client.Fault as exc:
        raise RuntimeError(
            f"Blogfa login failed (XML-RPC {exc.faultCode}): {exc.faultString}"
        ) from exc
    except Exception as exc:
        raise RuntimeError(
            f"Could not connect to Blogfa XML-RPC endpoint: {type(exc).__name__}: {exc}"
        ) from exc

    if not blogs:
        raise RuntimeError(
            "Blogfa accepted the request but returned no blogs for this account. "
            "Check BLOGFA_USERNAME and the blog account."
        )

    blog_name = blogs[0].get("blogName") or blogs[0].get("url") or "Blogfa blog"
    print(f"Blogfa login check: OK; accessible blog: {blog_name}")
    print("Blogfa test is read-only: no post was created or published.")
    return blogs[0].get("blogid") or "khoynet"


def publish(post):
    username = os.environ["BLOGFA_USERNAME"]
    password = os.environ["BLOGFA_PASSWORD"]
    server = xmlrpc.client.ServerProxy(BLOGFA_ENDPOINT, transport=BlogfaSafeTransport(), allow_none=True, use_datetime=True)
    blogs = server.blogger.getUsersBlogs("", username, password)
    if not blogs:
        raise RuntimeError("Blogfa did not return a blog for this account.")
    blogid = blogs[0].get("blogid") or "khoynet"
    post["dateCreated"] = datetime.now(timezone.utc).replace(tzinfo=None)
    return server.metaWeblog.newPost(blogid, username, password, post, True)

def main():
    required = ["OPENAI_API_KEY", "BLOGFA_USERNAME", "BLOGFA_PASSWORD"]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise RuntimeError("Missing GitHub Actions secrets: " + ", ".join(missing))
    # Validate credentials before collecting or marking any news as seen.
    validate_openai_key()
    probe_blogfa_endpoint()
    validate_blogfa_login()
    state = load_state()
    seen = set(state.get("seen", []))
    candidates = fetch_candidates(seen)
    published = 0
    for item in candidates:
        if published >= MAX_POSTS_PER_RUN:
            break
        try:
            post = ai_article(item)
            if not post:
                seen.add(item["key"])
                continue
            post_id = publish(post)
            print(f"Published: {post['title']} (post id: {post_id})")
            seen.add(item["key"])
            published += 1
            time.sleep(2)
        except Exception as exc:
            print(f"Could not process {item['link']}: {exc}")
    state["seen"] = list(seen)
    save_state(state)
    print(f"Run complete. Published {published}; checked {len(candidates)} candidates.")

if __name__ == "__main__":
    main()
