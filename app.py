"""Smart DRL — Facebook Crawler Worker (FastAPI + Playwright — Render 512MB Optimized)."""
from __future__ import annotations

import base64
import binascii
import gc
import json
import os
import random
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, HttpUrl
from playwright.async_api import async_playwright, Browser, BrowserContext, Page, TimeoutError as PWTimeout

APP_DIR = Path(__file__).resolve().parent
STATE_FILE = APP_DIR / "fb_state.json"
API_SECRET_KEY = os.getenv("API_SECRET_KEY", "").strip()
FB_SESSION_BASE64 = os.getenv("FB_SESSION_BASE64", "").strip()
HEADLESS = os.getenv("HEADLESS", "true").lower() != "false"
MAX_POSTS_LIMIT = int(os.getenv("MAX_POSTS_LIMIT", "15"))
USER_AGENT = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)

SEE_MORE_LABELS = (
    "Xem thêm", "Xem thêm nội dung", "Xem thêm bình luận", "Xem thêm tin",
    "See more", "See More", "Weitere anzeigen", "Voir plus", "Más información",
)
LOGIN_WALL_HINTS = (
    "log in to facebook", "đăng nhập facebook", "bạn phải đăng nhập",
    "you must log in", "log into facebook", "hãy đăng nhập",
)

LOW_MEM_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--single-process",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-translate",
    "--disable-default-apps",
    "--mute-audio",
    "--no-first-run",
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=192",
    "--disable-blink-features=AutomationControlled",
    "--lang=vi-VN",
]


class ScrapeRequest(BaseModel):
    url: HttpUrl
    max_posts: int = Field(default=8, ge=1, le=50)
    scrolls: Optional[int] = Field(default=None, ge=1, le=6)


class PostItem(BaseModel):
    post_url: str
    content: str
    scraped_at: str


class ScrapeResponse(BaseModel):
    ok: bool = True
    source_url: str
    count: int
    posts: list[PostItem]
    duration_ms: int
    warnings: list[str] = []


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_post_url(raw: str) -> str:
    try:
        p = urlparse(raw)
    except ValueError:
        return raw
    keep: list[tuple[str, str]] = [
        (k, v) for k, v in parse_qsl(p.query, keep_blank_values=False)
        if k in {"story_fbid", "id", "fbid", "v"}
    ]
    if not re.search(r"/(posts|permalink|videos|photos)/", p.path) and "story_fbid" not in dict(keep):
        return raw
    path = p.path.rstrip("/") + "/" if not p.path.endswith("/") else p.path
    return urlunparse((p.scheme or "https", "www.facebook.com", path, "", urlencode(keep), ""))


def _load_session_state() -> Optional[dict[str, Any]]:
    if FB_SESSION_BASE64 and not STATE_FILE.exists():
        try:
            raw = base64.b64decode(FB_SESSION_BASE64, validate=False)
            data = json.loads(raw.decode("utf-8"))
            if "cookies" not in data:
                raise ValueError("Thiếu khoá 'cookies' — hãy tạo lại bằng save_session.py")
            STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
            os.chmod(STATE_FILE, 0o600)
        except (binascii.Error, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise RuntimeError(f"FB_SESSION_BASE64 không hợp lệ: {exc}") from exc
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.session_state = _load_session_state()
    yield


app = FastAPI(
    title="Smart DRL — Facebook Crawler Worker",
    version="1.1.0",
    description="Thu thập bài viết công khai từ Fanpage/Group Facebook bằng Playwright (tối ưu 512MB RAM).",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


def require_auth(authorization: Optional[str]) -> None:
    if not API_SECRET_KEY:
        raise HTTPException(status_code=503, detail="Worker chưa cấu hình API_SECRET_KEY.")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Thiếu header Authorization: Bearer <key>.")
    token = authorization.removeprefix("Bearer ").strip()
    if not token or token != API_SECRET_KEY:
        raise HTTPException(status_code=401, detail="API key không hợp lệ.")


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "smart-drl-fb-crawler",
        "version": "1.1.0",
        "status": "ok",
        "endpoints": ["GET /health", "POST /scrape"],
    }


@app.get("/health")
def health() -> dict[str, Any]:
    state = getattr(app.state, "session_state", None)
    cookies = state.get("cookies", []) if isinstance(state, dict) else []
    return {
        "status": "ok",
        "browser": "on-demand",
        "session_loaded": bool(cookies),
        "session_cookies": len(cookies),
        "auth_configured": bool(API_SECRET_KEY),
        "time": _now(),
    }


async def _new_context(browser: Browser) -> BrowserContext:
    state = getattr(app.state, "session_state", None)
    kwargs: dict[str, Any] = {
        "user_agent": USER_AGENT,
        "viewport": {"width": 1280, "height": 800},
        "locale": "vi-VN",
        "timezone_id": "Asia/Ho_Chi_Minh",
    }
    if state and state.get("cookies"):
        kwargs["storage_state"] = state
    ctx = await browser.new_context(**kwargs)
    ctx.set_default_timeout(20_000)

    # Chặn toàn bộ ảnh, CSS, font, media để tiết kiệm >70% RAM trên Render Free
    await ctx.route(
        "**/*",
        lambda route: route.abort()
        if route.request.resource_type in {"image", "stylesheet", "font", "media", "other"}
        else route.continue_(),
    )

    await ctx.add_init_script(
        "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        "window.chrome={runtime:{}};"
    )
    return ctx


async def _dismiss_dialogs(page: Page) -> None:
    for label in ("Cho phép tất cả cookie", "Allow all cookies", "Chỉ cho phép cookie thiết yếu",
                  "Only allow essential cookies", "Đóng", "Close", "Not now", "Để sau"):
        try:
            btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(label)}$", re.I)).first
            if await btn.count():
                await btn.click(timeout=1200)
                await page.wait_for_timeout(300)
        except Exception:
            continue


async def _is_login_wall(page: Page) -> bool:
    try:
        if await page.locator('input[name="email"]').count() and await page.locator('input[name="pass"]').count():
            return True
    except Exception:
        pass
    try:
        body = (await page.locator("body").inner_text(timeout=4000)).lower()
    except Exception:
        return False
    return any(hint in body for hint in LOGIN_WALL_HINTS) and not re.search(r"/posts/|/permalink/", page.url)


async def _expand_see_more(page: Page, limit: int = 15) -> int:
    clicked = 0
    patterns = "|".join(re.escape(x) for x in SEE_MORE_LABELS)
    selectors = [
        f'div[role="article"] div[role="button"]:has-text("{SEE_MORE_LABELS[0]}")',
        f'div[role="article"] div[role="button"]:has-text("{SEE_MORE_LABELS[4]}")',
    ]
    for selector in selectors:
        try:
            nodes = page.locator(selector)
            total = min(await nodes.count(), limit)
        except Exception:
            continue
        for i in range(total):
            try:
                node = nodes.nth(i)
                if await node.is_visible():
                    await node.click(timeout=1000)
                    clicked += 1
                    await page.wait_for_timeout(random.randint(100, 220))
            except Exception:
                continue
    try:
        fallback = page.get_by_text(re.compile(rf"^({patterns})$", re.I))
        total = min(await fallback.count(), limit)
        for i in range(total):
            try:
                node = fallback.nth(i)
                if await node.is_visible():
                    await node.click(timeout=1000)
                    clicked += 1
                    await page.wait_for_timeout(random.randint(80, 180))
            except Exception:
                continue
    except Exception:
        pass
    return clicked


async def _extract_post_url(article) -> str:
    hrefs = await article.eval_on_selector_all(
        'a[href*="/posts/"], a[href*="/permalink/"], a[href*="story_fbid="], a[href*="/videos/"]',
        "els => els.map(e => e.getAttribute('href')).filter(Boolean)",
    )
    for href in hrefs:
        if any(token in href for token in ("/posts/", "/permalink/", "story_fbid=", "/videos/")):
            absolute = href if href.startswith("http") else f"https://www.facebook.com{href}"
            return normalize_post_url(absolute)
    return ""


async def _extract_content(article) -> str:
    js = """
    (el) => {
      const pick = (sel) => Array.from(el.querySelectorAll(sel))
        .map(n => (n.innerText || '').trim()).filter(Boolean).sort((a,b) => b.length - a.length)[0] || '';
      const direct = pick('[data-ad-comet-preview="message"]') || pick('[data-ad-preview="message"]');
      if (direct) return direct;
      const blocks = Array.from(el.querySelectorAll('div[dir="auto"], span[dir="auto"]'))
        .filter(n => !n.closest('a[href*="/posts/"], a[href*="/permalink/"]'))
        .map(n => (n.innerText || '').trim())
        .filter(t => t.length > 12);
      if (blocks.length) return blocks.sort((a,b) => b.length - a.length)[0];
      return (el.innerText || '').trim();
    }
    """
    try:
        text = await article.evaluate(js)
    except Exception:
        text = ""
    noise = re.compile(
        r"^(thích|like|bình luận|comment|chia sẻ|share|trả lời|reply|xem thêm|see more|"
        r"phản hồi|theo dõi|follow|tất cả cảm xúc|all reactions|\d+\s*(thích|bình luận|chia sẻ))$",
        re.I,
    )
    lines = [ln.strip() for ln in str(text or "").splitlines()]
    cleaned = [ln for ln in lines if ln and not noise.match(ln)]
    return "\n".join(cleaned)[:8000].strip()


async def scrape_page(url: str, max_posts: int, scrolls: int) -> tuple[list[PostItem], list[str]]:
    warnings: list[str] = []
    scraped_at = _now()
    results: dict[str, PostItem] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=HEADLESS, args=LOW_MEM_ARGS)
        ctx = await _new_context(browser)
        page = await ctx.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(random.randint(1500, 2500))
            await _dismiss_dialogs(page)

            if await _is_login_wall(page):
                raise HTTPException(
                    status_code=401,
                    detail="Session Facebook không hợp lệ hoặc đã hết hạn. Hãy tạo lại FB_SESSION_BASE64.",
                )

            for _ in range(scrolls):
                await _expand_see_more(page, limit=15)
                await page.mouse.wheel(0, random.randint(1400, 2200))
                await page.wait_for_timeout(random.randint(1200, 2200))

            cookies = await ctx.cookies("https://www.facebook.com")
            if not cookies:
                warnings.append("Không thấy cookie Facebook — nội dung có thể bị giới hạn.")
            if any(c.get("name") == "c_user" and not c.get("value") for c in cookies):
                warnings.append("Cookie c_user rỗng — session có thể đã bị thu hồi.")

            articles = page.locator('div[role="article"]')
            count = await articles.count()
            if count == 0:
                warnings.append(
                    "Không tìm thấy bài viết nào (div[role=article]). Trang có thể chặn khách, "
                    "yêu cầu đăng nhập, hoặc URL không phải trang có bài đăng."
                )
            for i in range(count):
                if len(results) >= max_posts:
                    break
                article = articles.nth(i)
                try:
                    post_url = await _extract_post_url(article)
                    if not post_url:
                        continue
                    content = await _extract_content(article)
                    if len(content) < 20:
                        continue
                    results.setdefault(post_url, PostItem(post_url=post_url, content=content, scraped_at=scraped_at))
                except Exception:
                    continue
        except PWTimeout:
            raise HTTPException(status_code=504, detail="Hết thời gian tải trang Facebook.")
        finally:
            await ctx.close()
            await browser.close()
            gc.collect()

    return list(results.values())[:max_posts], warnings


@app.post("/scrape", response_model=ScrapeResponse)
async def scrape(req: ScrapeRequest, authorization: Optional[str] = Header(default=None)) -> ScrapeResponse:
    require_auth(authorization)
    started = datetime.now(timezone.utc)
    scrolls = req.scrolls or 2
    posts, warnings = await scrape_page(str(req.url), min(req.max_posts, MAX_POSTS_LIMIT), scrolls)
    elapsed = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    return ScrapeResponse(
        ok=True, source_url=str(req.url), count=len(posts), posts=posts,
        duration_ms=elapsed, warnings=warnings,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
