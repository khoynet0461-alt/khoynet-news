import os, json, time, hashlib, re, html
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import requests
import feedparser
import xmlrpc.client
from xmlrpc.client import DateTime

STATE_FILE = "state.json"
SITE_DIR = "docs"
POSTS_FILE = os.path.join(SITE_DIR, "posts.json")
MAX_POSTS_PER_RUN = 2
MAX_AGE_HOURS = 36
AI_RATE_LIMITED = False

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
    global AI_RATE_LIMITED
    if r.status_code == 429 or AI_RATE_LIMITED:
        AI_RATE_LIMITED = True
        print("OpenAI returned 429; publishing an attributed RSS summary instead of dropping the news.")
        safe_title = html.escape(item["title"])
        safe_summary = html.escape(item["summary"])
        safe_source = html.escape(item["source"])
        safe_url = html.escape(item["link"], quote=True)
        body = (
            f"<p><strong>{safe_title}</strong></p>"
            f"<p>{safe_summary}</p>"
            f"<p>این مطلب خلاصه‌ای از منبع خبری است و جزئیات آن مستقلاً تأیید نشده است.</p>"
            f"<p>منبع: {safe_source} | <a href=\"{safe_url}\">مشاهده خبر اصلی</a></p>"
        )
        return {"title": item["title"][:180], "description": body, "categories": ["اخبار و اطلاعیه‌ها"]}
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
    """Probe documented Blogfa endpoint variants without credentials."""
    payload = """<?xml version="1.0"?><methodCall><methodName>blogger.getUsersBlogs</methodName><params><param><value><string></string></value></param><param><value><string></string></value></param><param><value><string></string></value></param></params></methodCall>"""
    headers = {
        "Content-Type": "text/xml",
        "User-Agent": "Windows Live Writer",
        "Accept": "*/*",
        "Connection": "close",
    }
    urls = (
        "http://www.blogfa.com/api/metaweblog.ashx",
        "https://www.blogfa.com/api/metaweblog.ashx",
        "http://blogfa.com/api/metaweblog.ashx",
        "https://blogfa.com/api/metaweblog.ashx",
        "https://www.blogfa.com/api/metaweblog.ashx/",
        "https://blogfa.com/api/metaweblog.ashx/",
    )
    for url in urls:
        try:
            response = requests.post(
                url, data=payload.encode("utf-8"), headers=headers,
                allow_redirects=False, timeout=15
            )
            from urllib.parse import urlsplit
            location = response.headers.get("Location", "")
            parsed = urlsplit(location)
            safe_location = (parsed.scheme + "://" + parsed.netloc + parsed.path) if parsed.scheme else parsed.path
            print(
                "Blogfa route probe:", url,
                "status=", response.status_code,
                "location=", safe_location or "(none)",
                "content_type=", response.headers.get("Content-Type", "(none)")
            )
        except Exception as exc:
            print("Blogfa route probe failed:", url, type(exc).__name__)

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

def load_site_posts():
    try:
        with open(POSTS_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []

def publish_to_site(post, item):
    """Publish a permanent, public article to the GitHub Pages site."""
    os.makedirs(SITE_DIR, exist_ok=True)
    posts = load_site_posts()
    slug = hashlib.sha256(item["link"].encode("utf-8")).hexdigest()[:16]
    if any(p.get("slug") == slug for p in posts):
        return slug
    posts.insert(0, {
        "slug": slug,
        "title": post["title"],
        "body": post["description"],
        "category": (post.get("categories") or ["اخبار"])[0],
        "source": item["source"],
        "source_url": item["link"],
        "published": datetime.now(timezone.utc).isoformat(),
        "source_published": item["published"],
    })
    posts = posts[:500]
    with open(POSTS_FILE, "w", encoding="utf-8") as f:
        json.dump(posts, f, ensure_ascii=False, indent=2)
    cards = []
    for p in posts:
        title = html.escape(p.get("title", "خبر"))
        category = html.escape(p.get("category", "اخبار"))
        date = html.escape((p.get("published", "")[:10]))
        body = p.get("body", "")
        cards.append(
            f'<article class="post"><div class="meta">{category} · {date}</div>'
            f'<h2>{title}</h2><div class="body">{body}</div>'
            f'<p class="source">منبع: <a href="{html.escape(p.get("source_url", ""), quote=True)}" target="_blank" rel="noopener">مشاهده خبر اصلی</a></p></article>'
        )
    content = "\\n".join(cards) if cards else '<p class="empty">هنوز خبری منتشر نشده است. خبرهای تازه به‌صورت خودکار در این صفحه قرار می‌گیرند.</p>'
    page = f'''<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>خوی.نت | اخبار، اطلاعیه‌ها و فناوری</title>
<meta name="description" content="آخرین اخبار خوی، آذربایجان، استخدامی‌ها، ثبت‌نام‌ها و فناوری در خوی.نت">
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f5f7;color:#20242a;font-family:Tahoma,Arial,sans-serif;line-height:2}}
header{{background:#111827;color:#fff;padding:32px 18px;text-align:center}}header h1{{margin:0;font-size:30px}}header p{{margin:5px 0 0;color:#d1d5db}}
main{{max-width:900px;margin:26px auto;padding:0 14px}}.post{{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:22px;margin:0 0 18px;box-shadow:0 3px 12px #00000008}}
.post h2{{font-size:21px;line-height:1.7;margin:6px 0 12px}}.meta,.source{{color:#6b7280;font-size:13px}}.body img{{max-width:100%;height:auto}}.body a{{color:#075985}}footer{{text-align:center;color:#6b7280;padding:25px}}.empty{{text-align:center;background:#fff;padding:30px;border-radius:12px}}
</style></head><body><header><h1>خوی.نت</h1><p>اخبار خوی، اطلاعیه‌ها، استخدامی‌ها و فناوری</p></header>
<main><h2>آخرین خبرها</h2>{content}</main><footer>خوی.نت | این مطالب با ذکر منبع بازنشر و خلاصه شده‌اند.</footer></body></html>'''
    with open(os.path.join(SITE_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)
    return slug

def main():
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        raise RuntimeError("Missing OPENAI_API_KEY GitHub Secret.")
    validate_openai_key()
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
            post_id = publish_to_site(post, item)
            print(f"Published to Khoynet public news site: {post['title']} (id: {post_id})")
            seen.add(item["key"])
            published += 1
            time.sleep(2)
        except Exception as exc:
            print(f"Could not process {item['link']}: {type(exc).__name__}: {exc}")
    state["seen"] = list(seen)
    save_state(state)
    # Keep an index available even on runs where no new articles are found.
    if not os.path.exists(os.path.join(SITE_DIR, "index.html")):
        publish_to_site(
            {"title": "خوی.نت", "description": "اخبار و اطلاعیه‌های تازه به‌زودی منتشر می‌شوند.", "categories": ["اطلاعیه"]},
            {"link": "https://khoynet.blogfa.com/", "source": "خوی.نت", "published": datetime.now(timezone.utc).isoformat()}
        )
    print(f"Run complete. Published {published} new articles to the public site; checked {len(candidates)} candidates.")

if __name__ == "__main__":
    main()
