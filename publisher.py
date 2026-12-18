import os, json, time, hashlib, re, html, difflib
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import requests
import feedparser
import xmlrpc.client
from xmlrpc.client import DateTime

STATE_FILE = "state.json"
SITE_DIR = "docs"
POSTS_FILE = os.path.join(SITE_DIR, "posts.json")
MAX_POSTS_PER_RUN = 5
MAX_AGE_HOURS = 72
AI_RATE_LIMITED = False
BLOGFA_ENDPOINT = os.environ.get("BLOGFA_ENDPOINT", "https://www.blogfa.com/api/metaweblog.ashx").strip()

QUERIES = [
    # استخدام و آزمون‌های استخدامی؛ هم خبر شروع، هم دفترچه، اصلاحیه، تمدید، کارت و نتایج
    '"آزمون استخدامی" OR "استخدام" OR "جذب نیرو" OR "فراخوان جذب" ایران',
    '"دفترچه آزمون" OR "اصلاحیه دفترچه" OR "تمدید مهلت ثبت نام" استخدام',
    '"کارت ورود به جلسه" OR "اعلام نتایج" آزمون استخدامی',
    'site:hrtc.ir استخدام OR آزمون OR ثبت نام OR اطلاعیه',
    'site:sanjesh.org استخدام OR آزمون OR ثبت نام OR اطلاعیه',
    'site:aro.gov.ir استخدام OR مجوز استخدام OR آزمون',
    'استخدام آموزش و پرورش آزمون فرهنگیان جذب معلم ثبت نام',
    'استخدام وزارت بهداشت دانشگاه علوم پزشکی بهورز پرستار آزمون',
    'استخدام بانک ها شرکت های دولتی شهرداری ها تامین اجتماعی',
    # دانشگاه، مدرسه، کنکور، پذیرش و آزمون‌های آموزشی
    '"ثبت نام دانشگاه" OR "پذیرش دانشجو" OR "انتخاب رشته" ایران',
    'کنکور سراسری کارشناسی ارشد دکتری پیام نور علمی کاربردی ثبت نام',
    'site:sanjesh.org کنکور دانشگاه پذیرش کارت نتایج',
    'site:azmoon.iau.ir ثبت نام دانشگاه آزاد آزمون',
    'ثبت نام مدارس سنجش دانش آموزان هدایت تحصیلی آزمون مدارس',
    'امتحانات نهایی سوابق تحصیلی ترمیم معدل ثبت نام',
    # سامانه‌ها و خدماتی که کاربران کافی‌نت معمولاً نیاز دارند
    'ثبت نام سامانه دولتی مهلت تمدید نام نویسی ایران',
    'یارانه کالابرگ دهک اعتراض ثبت نام سامانه',
    'وام ازدواج وام فرزندآوری ثبت نام سامانه',
    'سایپا ایران خودرو فروش فوری پیش فروش ثبت نام خودرو',
    'ثنا ابلاغ قضایی سامانه عدل ایران ثبت نام',
    'سامانه املاک اسکان خوداظهاری ثبت نام مهلت',
    'تامین اجتماعی بیمه بازنشستگی خدمات غیرحضوری ثبت نام',
    'مالیات اظهارنامه مالیاتی سامانه مودیان ثبت نام',
    'کارت سوخت حج عمره گذرنامه ثبت نام سامانه',
    'آزمون وکالت نظام مهندسی نظام پزشکی سردفتری ثبت نام',
    # خبرهای محلی و منطقه‌ای
    'خوی اخبار شهرستان خوی فرمانداری شهرداری آموزش و پرورش دانشگاه',
    'آذربایجان غربی استخدام ثبت نام دانشگاه اطلاعیه استانداری',
    'آذربایجان شرقی استخدام ثبت نام دانشگاه اطلاعیه استانداری',
    # فناوری کاربردی و خدمات دیجیتال
    'فناوری اینترنت هوش مصنوعی خدمات دولت الکترونیک ایران',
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

def normalize_title(value):
    value = clean(value).lower()
    value = re.sub(r"[\u0640-\u065f\u0670]", "", value)
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = re.sub(r"[\u0640-\u065f\u0670]", "", value)
    return re.sub(r"\s+", " ", value).strip()

def fetch_candidates(seen):
    now = datetime.now(timezone.utc)
    items = {}
    existing_posts = load_site_posts()
    existing_titles = [
        normalize_title(p.get("title", ""))
        for p in existing_posts
        if p.get("title")
    ]
    # Existing published headlines prevent repeats even when syndicated copies use different URLs.
    # Query every topic independently so a broad feed cannot hide specialized notices.
    for q in QUERIES:
        try:
            feed = feedparser.parse(rss_url(q))
        except Exception as exc:
            print(f"RSS query failed: {q[:55]}: {type(exc).__name__}")
            continue
        if getattr(feed, "bozo", False):
            print(f"RSS feed warning: {q[:55]}")
        for e in feed.entries:
            link = e.get("link", "").strip()
            title = clean(e.get("title", ""))
            summary = clean(e.get("summary", ""))
            if not link or not title:
                continue
            published = entry_time(e)
            age = now - published
            if age > timedelta(hours=MAX_AGE_HOURS) or age < timedelta(days=-1):
                continue
            if len(summary) < 25:
                continue
            normalized = normalize_title(title)
            # Similarity check blocks syndicated copies with different tracking URLs.
            if any(
                difflib.SequenceMatcher(None, normalized, old).ratio() >= 0.90
                for old in existing_titles
            ):
                continue
            key = hashlib.sha256(link.encode()).hexdigest()
            if key in seen or key in items:
                continue
            items[key] = {
                "key": key, "title": title, "normalized_title": normalized,
                "summary": summary[:2200], "link": link,
                "published": published.isoformat(),
                "source": clean(e.get("source", {}).get("title", "")) or "Google News RSS"
            }
    # Collapse near-identical headlines found across multiple feeds in this run.
    ordered = sorted(items.values(), key=lambda x: x["published"], reverse=True)
    unique = []
    for item in ordered:
        if any(
            difflib.SequenceMatcher(None, item["normalized_title"], old["normalized_title"]).ratio() >= 0.90
            for old in unique
        ):
            continue
        unique.append(item)
    print(f"RSS scan: checked {len(QUERIES)} topic queries; {len(unique)} unique recent candidates.")
    return unique[:100]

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
    instructions = """تو دبیر خبر رسانه محلی خوی.نت هستی. فقط بر اساس داده‌های منبع بنویس؛ هیچ تاریخ، مبلغ، مهلت، شرط ثبت‌نام، نام مقام یا جزئیات تازه‌ای اختراع نکن. اگر متن منبع برای تهیه خبر کافی نیست یا خبر تکراری/تبلیغاتی/نامرتبط است، فقط JSON با publish=false بده. خبر را فارسی روان، دقیق و کوتاه بنویس. برای خبرهای ثبت‌نام و استخدام، اگر مهلت یا شرایط در متن منبع نیامده، صریحاً بنویس «جزئیات و مهلت را در اطلاعیه رسمی بررسی کنید» و لینک منبع را بیاور. متن را کپی نکن؛ خلاصه و بازنویسی کن. HTML ساده مجاز است. خروجی فقط JSON با کلیدهای publish (boolean), title (string), body (string), category (string) باشد. body فقط شامل تیتر و خلاصه خبر به فارسی روان باشد؛ نام منبع و لینک را داخل متن تکرار نکن، چون سامانه آن‌ها را جداگانه نمایش می‌دهد. هیچ عنوان انگلیسی یا نام فایل را عیناً به‌عنوان تیتر فارسی منتشر نکن. هیچ ادعایی درباره تأیید مستقل خبر نکن."""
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
        # در حالت محدودیت هوش مصنوعی، عنوان انگلیسی یا نام فایل PDF را منتشر نکن.
        raw_title = clean(item["title"])
        if not re.search(r"[آ-ی]", raw_title) or re.search(r"(?i)\\.pdf\\b|registration_manual|manual", raw_title):
            print("Skipped non-Persian or filename-like headline during AI rate limit:", raw_title[:100])
            return None
        safe_summary = html.escape(item["summary"])
        body = (
            f"<p>{safe_summary}</p>"
            "<p>برای اطلاع از جزئیات و مهلت‌ها، اطلاعیه رسمی را بررسی کنید.</p>"
        )
        return {"title": raw_title[:180], "description": body, "categories": ["اخبار و اطلاعیه‌ها"]}

    r.raise_for_status()
    data = json.loads(r.json()["choices"][0]["message"]["content"])
    if not data.get("publish"):
        return None
    title = clean(data.get("title", ""))
    body = data.get("body", "").strip()
    if not title or len(body) < 100:
        return None
    # منبع و پیوند اصلی فقط در بخش جداگانه کارت خبر نمایش داده می‌شود.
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

class BlogfaSafeTransport(xmlrpc.client.SafeTransport):
    def send_headers(self, connection, headers):
        headers.append(("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"))
        headers.append(("Accept", "*/*"))
        super().send_headers(connection, headers)


def publish_to_blogfa(post):
    if not os.environ.get("BLOGFA_USERNAME", "").strip() or not os.environ.get("BLOGFA_PASSWORD", "").strip():
        raise RuntimeError("BLOGFA_USERNAME or BLOGFA_PASSWORD secret is missing.")
    username = os.environ["BLOGFA_USERNAME"].strip()
    password = os.environ["BLOGFA_PASSWORD"].strip()
    server = xmlrpc.client.ServerProxy(BLOGFA_ENDPOINT, transport=BlogfaSafeTransport(), allow_none=True, use_datetime=True)
    blogs = server.blogger.getUsersBlogs("", username, password)
    if not blogs:
        raise RuntimeError("Blogfa returned no blogs for this account.")
    blogid = blogs[0].get("blogid") or "khoynet"
    try:
        recent = server.metaWeblog.getRecentPosts(blogid, username, password, 50)
        wanted = normalize_title(post["title"])
        if any(normalize_title(p.get("title", "")) == wanted for p in recent):
            print("Blogfa duplicate check: title already exists; skipped.")
            return "already-published"
    except Exception as exc:
        print("Blogfa recent-post duplicate check unavailable:", type(exc).__name__)
    content = {
        "title": post["title"],
        "description": post["description"],
        "categories": post.get("categories") or ["اخبار"],
        "dateCreated": datetime.now(timezone.utc).replace(tzinfo=None),
    }
    post_id = server.metaWeblog.newPost(blogid, username, password, content, True)
    print(f"Published to Blogfa: {post['title']} (id: {post_id})")
    return str(post_id)


def load_site_posts():
    try:
        with open(POSTS_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []

def dual_date(value):
    """Return a readable Iranian Solar Hijri date and its Gregorian equivalent."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone(timedelta(hours=3, minutes=30)))
        gy, gm, gd = dt.year, dt.month, dt.day
        g_days = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
        gy2 = gy + 1 if gm > 2 else gy
        days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + g_days[gm - 1]
        jy = -1595 + 33 * (days // 12053)
        days %= 12053
        jy += 4 * (days // 1461)
        days %= 1461
        if days > 365:
            jy += (days - 1) // 365
            days = (days - 1) % 365
        if days < 186:
            jm, jd = 1 + days // 31, 1 + days % 31
        else:
            jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
        months = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
        fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
        jalali = f"{jd} {months[jm - 1]} {jy}".translate(fa)
        gregorian = dt.strftime("%Y/%m/%d").translate(fa)
        return f"{jalali} | {gregorian}"
    except Exception:
        return "تاریخ نامشخص"


def publish_to_site(post, item):
    """Publish a permanent, public article to the GitHub Pages site."""
    os.makedirs(SITE_DIR, exist_ok=True)
    posts = load_site_posts()
    slug = hashlib.sha256(item["link"].encode("utf-8")).hexdigest()[:16]
    if not any(p.get("slug") == slug for p in posts):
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
        date = html.escape(dual_date(p.get("published", "")))
        body = p.get("body", "")
        cards.append(
            f'<article class="post" data-category="{category}">'
            f'<div class="meta"><span>{category}</span><span>{date}</span></div>'
            f'<h2>{title}</h2><div class="body">{body}</div>'
            f'<p class="source">منبع: <a href="{html.escape(p.get("source_url", ""), quote=True)}" target="_blank" rel="noopener noreferrer">مشاهده خبر اصلی</a></p></article>'
        )
    content = "\n".join(cards) if cards else '<div class="empty"><strong>به خوی.نت خوش آمدید</strong><p>خبرهای تازه خوی، آذربایجان، استخدامی‌ها و فناوری به‌صورت خودکار در این صفحه منتشر می‌شوند.</p></div>'
    page = f'''<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>خوی.نت | رسانه خبری خوی، استخدامی‌ها و فناوری</title>
<meta name="description" content="آخرین اخبار شهرستان خوی و آذربایجان، اطلاعیه‌های استخدامی و ثبت‌نام، دانشگاه، فناوری و هوش مصنوعی؛ همراه با خدمات کافی‌نت خوی.نت.">
<meta name="robots" content="index,follow,max-image-preview:large">
<link rel="canonical" href="https://khoynet0461-alt.github.io/khoynet-news/">
<meta property="og:type" content="website">
<meta property="og:title" content="خوی.نت | رسانه خبری خوی">
<meta property="og:description" content="اخبار خوی، آذربایجان، استخدامی‌ها، ثبت‌نام‌ها و فناوری">
<meta property="og:url" content="https://khoynet0461-alt.github.io/khoynet-news/">
<meta name="theme-color" content="#102b35">
<style>
:root{{--ink:#f4ead2;--muted:#b7aa8c;--teal:#d6a944;--gold:#e5b94f;--paper:#090909;--line:#342b18;--panel:#15130f}}
*{{box-sizing:border-box}}
html{{scroll-behavior:smooth}}
body{{margin:0;background:var(--paper);color:var(--ink);font-family:Tahoma,Arial,sans-serif;line-height:1.9}}
a{{color:var(--teal);text-decoration:none}}
.topbar{{background:#050505;color:#d8bd7b;font-size:12px;padding:8px 16px;text-align:center;display:flex;justify-content:center;gap:16px;flex-wrap:wrap}} .today-date{{color:#f1d48b}}
header{{background:radial-gradient(ellipse at 75% 20%,#29200d 0%,#0a0907 42%,#050505 100%);color:#fff;padding:32px 18px 26px}}
.head-inner{{max-width:1120px;margin:auto;display:flex;align-items:center;justify-content:space-between;gap:22px;flex-wrap:wrap}}
.brand{{display:flex;align-items:center;gap:14px}}
.logo{{display:none}}
h1{{font-size:42px;margin:0;letter-spacing:-1px;color:#e5b94f;text-shadow:0 2px 18px #d7a84b33}}
.tagline{{margin:3px 0 0;color:#c7b27a;font-size:14px;letter-spacing:4px;direction:ltr;text-align:right}}
.head-note{{border-right:3px solid var(--gold);padding-right:13px;color:#d8c99f;font-size:13px}}
nav{{background:#11100d;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5;box-shadow:0 3px 12px #102b3508}}
.nav-inner{{max-width:1120px;margin:auto;padding:0 14px;display:flex;gap:7px;overflow:auto;white-space:nowrap}}
nav a{{padding:13px 12px;color:#d6c69c;font-size:13px}}
nav a:hover{{color:var(--teal)}}
.wrap{{max-width:1120px;margin:26px auto;padding:0 15px}}
.hero{{background:linear-gradient(120deg,#1b170e,#11100d);border:1px solid #59451d;border-radius:20px;padding:23px 25px;margin-bottom:22px;display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}}
.hero h2{{margin:0 0 5px;font-size:22px}}
.hero p{{margin:0;color:var(--muted);font-size:14px}}
.pill{{display:inline-block;background:#332711;color:#edc45e;border-radius:30px;padding:7px 13px;font-size:12px}}
.layout{{display:grid;grid-template-columns:minmax(0,1fr) 285px;gap:20px;align-items:start}}
.section-title{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 13px}}
.section-title h2{{font-size:20px;margin:0}}
.search{{width:100%;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:#15130f;color:#f4ead2;font:inherit;font-size:13px;margin-bottom:12px;outline-color:var(--teal)}}
.filters{{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:15px}}
.filter{{border:1px solid var(--line);background:#15130f;color:#d6c69c;border-radius:30px;padding:7px 12px;font:inherit;font-size:12px;cursor:pointer}}
.filter.active,.filter:hover{{background:#b88a2e;border-color:#b88a2e;color:#090909}}
.post{{background:#15130f;border:1px solid #3b301b;border-radius:16px;padding:20px 21px;margin-bottom:14px;box-shadow:0 5px 20px #102b3506}}
.post h2{{font-size:18px;line-height:1.8;margin:8px 0 10px;color:#f0d48c}}
.meta{{display:flex;gap:12px;align-items:center;flex-wrap:wrap;color:var(--muted);font-size:11px}} .meta span:nth-child(2){{color:#e7d7ad;font-weight:600}}
.meta span:first-child{{background:#342912;color:#e4b64c;padding:2px 9px;border-radius:20px}}
.body{{font-size:14px;overflow-wrap:anywhere}}
.body img{{max-width:100%;height:auto;border-radius:10px}}
.body a{{text-decoration:underline}}
.source{{border-top:1px solid #eef1ef;padding-top:10px;margin:14px 0 0;color:var(--muted);font-size:12px}}
.side-card{{background:#15130f;border:1px solid #3b301b;border-radius:16px;padding:18px;margin-bottom:14px}}
.side-card h3{{font-size:16px;margin:0 0 12px}}
.side-card p,.side-card li{{font-size:13px;color:#c1b797;margin:5px 0}}
.side-card ul{{padding-right:18px;margin:0}}
.contact-line{{display:block;padding:8px 0;border-bottom:1px solid #eef1ef;font-size:13px;direction:rtl}}
.contact-line:last-child{{border:0}}
.service-tags{{display:flex;flex-wrap:wrap;gap:6px}}
.service-tags span{{background:#302715;padding:5px 8px;border-radius:8px;font-size:11px;color:#e4c578}}
.empty{{background:#15130f;border:1px dashed #8a6a2c;border-radius:16px;padding:30px;text-align:center;color:var(--muted)}}
footer{{background:#050505;color:#cdbb8d;margin-top:35px;padding:25px 16px;text-align:center;font-size:12px}}
footer strong{{color:#e5b94f;font-size:20px}}
@media(max-width:760px){{.layout{{grid-template-columns:1fr}}.head-note{{display:none}}header{{padding:25px 16px}}h1{{font-size:27px}}.hero{{padding:18px}}.post{{padding:17px}}}}
</style>
</head>
<body>
<div class="topbar">خوی.نت | اخبار خوی، آذربایجان و خدمات اینترنتی <span class="today-date">امروز: {html.escape(dual_date(datetime.now(timezone.utc).isoformat()))}</span></div>
<header><div class="head-inner">
<div class="brand"><div><h1>خوی.نت</h1><p class="tagline">Khoy.net</p></div></div>
<div class="head-note">اخبار روز • فرصت‌های ثبت‌نام • استخدامی‌ها • فناوری</div>
</div></header>
<nav><div class="nav-inner">
<a href="#latest">آخرین خبرها</a><a href="#services">خدمات کافی‌نت</a><a href="#local">اخبار خوی و آذربایجان</a><a href="#contact">تماس با ما</a>
</div></nav>
<div class="wrap">
<section class="hero"><div><h2>خبرهای مهم خوی و آذربایجان، یک‌جا و به‌روز</h2><p>استخدامی‌ها، ثبت‌نام‌ها، اطلاعیه‌های رسمی و تازه‌های فناوری را دنبال کنید.</p></div><span class="pill">به‌روزرسانی خودکار هر ۳۰ دقیقه</span></section>
<div class="layout">
<section id="latest">
<div class="section-title"><h2>آخرین خبرها و اطلاعیه‌ها</h2><span class="pill">{len(posts)} مطلب</span></div>
<input id="searchNews" class="search" type="search" placeholder="جست‌وجو در عنوان و متن خبرها...">
<div class="filters">
<button class="filter active" data-filter="all">همه خبرها</button>
<button class="filter" data-filter="استخدام">استخدامی</button>
<button class="filter" data-filter="ثبت‌نام">ثبت‌نام</button>
<button class="filter" data-filter="خوی">خوی و منطقه</button>
<button class="filter" data-filter="فناوری">فناوری</button>
</div>
<div id="newsList">{content}</div>
</section>
<aside>
<section class="side-card" id="services"><h3>خدمات کافی‌نت خوی.نت</h3><p>خدمات اینترنتی و امور آنلاین</p><div class="service-tags"><span>ثبت‌نام اینترنتی</span><span>چاپ رنگی و سیاه‌وسفید</span><span>فتوکپی</span><span>اسکن</span><span>فکس</span><span>طراحی و چاپ</span><span>A4 / A3 / A5</span></div></section>
<section class="side-card" id="local"><h3>حوزه‌های خبری</h3><ul><li>اخبار شهرستان خوی</li><li>آذربایجان غربی و شرقی</li><li>استخدام و آزمون‌ها</li><li>ثبت‌نام دانشگاه و مدارس</li><li>فناوری، اینترنت و هوش مصنوعی</li><li>اطلاعیه‌های خدمات عمومی</li></ul></section>
<section class="side-card" id="contact"><h3>ارتباط با خوی.نت</h3>
<a class="contact-line" href="tel:09338264882">تلفن همراه: ۰۹۳۳۸۲۶۴۸۸۲</a>
<a class="contact-line" href="tel:04436463359">تلفن ثابت: ۰۴۴۳۶۴۶۳۳۵۹</a>
<p class="contact-line">نشانی: خوی، بلوار مطهری، روبه‌روی پمپ بنزین</p>
<a class="contact-line" href="https://instagram.com/khoy.net_cafenet" target="_blank" rel="noopener">اینستاگرام: @khoy.net_cafenet</a>
        <a class="contact-line" href="https://t.me/khoy00net" target="_blank" rel="noopener">تلگرام: @khoy00net</a>
<p>ساعت کاری: ۸ تا ۱۴ و ۱۶ تا ۲۱</p>
</section>
</aside>
</div>
</div>
<footer><strong>خوی.نت</strong><p>رسانه اطلاع‌رسانی خوی و خدمات اینترنتی</p><p>مطالب خبری با ذکر منبع منتشر می‌شوند؛ برای جزئیات ثبت‌نام و مهلت‌ها، اطلاعیه اصلی را بررسی کنید.</p></footer>
<script>
const buttons=[...document.querySelectorAll('.filter')],search=document.getElementById('searchNews'),cards=[...document.querySelectorAll('.post')];
let active='all';
function applyFilters(){{const q=(search.value||'').toLocaleLowerCase();cards.forEach(card=>{{const cat=(card.dataset.category||'').toLocaleLowerCase(),txt=card.innerText.toLocaleLowerCase();const catOk=active==='all'||cat.includes(active.toLocaleLowerCase())||(active==='خوی'&&/خوی|آذربایجان/.test(txt));card.hidden=!(catOk&&txt.includes(q));}});}}
buttons.forEach(b=>b.addEventListener('click',()=>{{active=b.dataset.filter;buttons.forEach(x=>x.classList.toggle('active',x===b));applyFilters();}}));
search.addEventListener('input',applyFilters);
</script>
</body></html>'''
    with open(os.path.join(SITE_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)
    with open(os.path.join(SITE_DIR, "robots.txt"), "w", encoding="utf-8") as f:
        f.write("User-agent: *\nAllow: /\nSitemap: https://khoynet0461-alt.github.io/khoynet-news/sitemap.xml\n")
    sitemap_urls = ['https://khoynet0461-alt.github.io/khoynet-news/']
    sitemap = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(f'<url><loc>{html.escape(u)}</loc></url>' for u in sitemap_urls) + '</urlset>'
    with open(os.path.join(SITE_DIR, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write(sitemap)
    return slug

def main():
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        raise RuntimeError("Missing OPENAI_API_KEY GitHub Secret.")
    validate_openai_key()
    state = load_state()
    seen = set(state.get("seen", []))
    pending = state.get("blogfa_pending", [])
    remaining_pending = []

    # Retry articles waiting for Blogfa independently of new collection.
    for queued in pending:
        try:
            publish_to_blogfa(queued["post"])
        except Exception as exc:
            print(f"Blogfa retry failed: {type(exc).__name__}: {exc}")
            remaining_pending.append(queued)
    state["blogfa_pending"] = remaining_pending

    candidates = fetch_candidates(seen)
    site_published = 0
    blogfa_published = 0
    for item in candidates:
        if site_published >= MAX_POSTS_PER_RUN:
            break
        try:
            post = ai_article(item)
            if not post:
                seen.add(item["key"])
                continue
            post_id = publish_to_site(post, item)
            print(f"Published to Khoynet site: {post['title']} (id: {post_id})")
            site_published += 1
            seen.add(item["key"])
            try:
                publish_to_blogfa(post)
                blogfa_published += 1
            except Exception as exc:
                print(f"Blogfa publish failed; queued for retry: {type(exc).__name__}: {exc}")
                state.setdefault("blogfa_pending", []).append({
                    "post": post,
                    "source_url": item["link"],
                    "queued_at": datetime.now(timezone.utc).isoformat()
                })
            time.sleep(2)
        except Exception as exc:
            print(f"Could not process {item['link']}: {type(exc).__name__}: {exc}")

    state["seen"] = list(seen)
    save_state(state)
    if not load_site_posts():
        publish_to_site(
            {"title": "خوی.نت", "description": "اخبار و اطلاعیه‌های تازه به‌زودی منتشر می‌شوند.", "categories": ["اطلاعیه"]},
            {"link": "https://khoynet.blogfa.com/", "source": "خوی.نت", "published": datetime.now(timezone.utc).isoformat()}
        )
    # Rebuild the homepage on every run, even when no new article was found. Existing restored articles are retained.
    current_posts = load_site_posts()
    if current_posts:
        latest = current_posts[0]
        publish_to_site(
            {"title": latest.get("title", "خوی.نت"), "description": latest.get("body", ""), "categories": [latest.get("category", "اخبار")]},
            {"link": latest.get("source_url", "https://khoynet.blogfa.com/"), "source": latest.get("source", "خوی.نت"), "published": latest.get("source_published", datetime.now(timezone.utc).isoformat())}
        )
    print(
        f"Run complete. Site posts: {site_published}; Blogfa posts: {blogfa_published}; "
        f"Blogfa pending retries: {len(state.get('blogfa_pending', []))}; "
        f"candidate items checked: {len(candidates)}."
    )

if __name__ == "__main__":
    main()
