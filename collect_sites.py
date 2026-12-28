# -*- coding: utf-8 -*-
"""猎聘 / 智联采集共用：页面判定、薪资归一、礼貌等待。

只打开各站自己的搜索页和岗位页，读已经渲染出来的内容。
遇到登录墙、验证页、反爬页，或猎聘被重定向到 wow.liepin.com，就停这一源，
不解题、不改 cookie、不绕过。
"""
from __future__ import annotations

import html as html_lib
import random
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlparse

VERIFY_MARKERS = (
    "security verification",
    "protected by tencent cloud edgeone",
    "t-captcha",
    "安全验证",
    "滑动验证",
    "请完成验证",
    "人机验证",
    "访问验证",
    "点击按钮进行验证",
)
LOGIN_URL_MARKERS = (
    "/login",
    "passport.",
    "/user/login",
    "passport.zhaopin",
)
LOGIN_BODY_MARKERS = (
    "扫码登录",
    "验证码登录",
    "请登录后查看",
    "登录后查看完整",
    "请先登录",
)


class SourceError(Exception):
    """单一来源采集失败。调用方应隔离，不影响其他来源。"""

    def __init__(self, source: str, kind: str, message: str):
        self.source = source
        self.kind = kind  # login / verify / blocked / error
        self.message = message
        super().__init__(f"{source}:{kind}: {message}")


def _say(msg: str) -> None:
    try:
        print(msg, flush=True)
    except Exception:
        pass


def polite_sleep(delay: tuple[float, float] = (3.5, 7.0), sleeper=None, uniform=None) -> None:
    sleeper = sleeper or time.sleep
    uniform = uniform or random.uniform
    low, high = float(delay[0]), float(delay[1])
    if high < low:
        low, high = high, low
    sleeper(uniform(low, high))


def plain_text(value: str) -> str:
    text = html_lib.unescape(value or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def normalize_salary(text: str) -> str:
    """把各站薪资收成打分器认识的 K 口径。

    智联常见「1.5-2.5万」「1.5万-2.5万」是月薪；「30-50万/年」仍留给原解析。
    「15000-25000元」也收成 15-25K。已经带 K 的保持原样。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    compact = raw.replace(" ", "").replace(",", "")
    if re.search(r"[kK]", compact):
        return raw
    m = re.search(r"(\d+(?:\.\d+)?)万[-~至到](\d+(?:\.\d+)?)万", compact)
    if not m:
        m = re.search(r"(\d+(?:\.\d+)?)[-~至到](\d+(?:\.\d+)?)万", compact)
    if m:
        low, high = float(m.group(1)), float(m.group(2))
        if high <= 15:
            return f"{_trim_num(low * 10)}-{_trim_num(high * 10)}K"
        return raw
    m = re.search(r"(\d{4,6})[-~至到](\d{4,6})元?", compact)
    if m:
        low, high = int(m.group(1)), int(m.group(2))
        if high >= 1000:
            return f"{_trim_num(low / 1000)}-{_trim_num(high / 1000)}K"
    return raw


def _trim_num(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def url_host(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower()
    except Exception:
        return ""


def is_liepin_wow_redirect(url: str) -> bool:
    """猎聘把搜索页 / 岗位页送到 wow.liepin.com 时，视为拦截页，不继续请求。"""
    host = url_host(url)
    return host == "wow.liepin.com" or host.endswith(".wow.liepin.com")


def classify_page(url: str, body: str, cards: int) -> str:
    """ok / login / verify / blocked / blank。有岗位卡片时不当成掉登录。"""
    if is_liepin_wow_redirect(url):
        return "blocked"
    if cards > 0:
        return "ok"
    blob = f"{url or ''}\n{body or ''}"
    low = blob.lower()
    if any(marker in low for marker in VERIFY_MARKERS):
        return "verify"
    url_low = (url or "").lower()
    if any(marker in url_low for marker in LOGIN_URL_MARKERS):
        return "login"
    if any(marker in (body or "") for marker in LOGIN_BODY_MARKERS):
        return "login"
    if len((body or "").strip()) < 80:
        return "blank"
    return "ok"


def page_snapshot(tab) -> tuple[str, str, str]:
    try:
        url = tab.url or ""
    except Exception:
        url = ""
    try:
        html = tab.html or ""
    except Exception:
        html = ""
    try:
        body = tab.run_js("return document.body?document.body.innerText:''") or ""
    except Exception:
        body = plain_text(html)[:4000]
    return url, html, body


def wait_for_outcome(tab, count_cards, timeout: float = 12.0, verify_wait: float = 12.0) -> str:
    """等搜索页给出结果。验证页只多等一会儿，看官方页会不会自己过去；不操作验证控件。"""
    deadline = time.time() + timeout
    state = "blank"
    while time.time() < deadline:
        url, html, body = page_snapshot(tab)
        cards = 0
        try:
            cards = int(count_cards(tab, html) or 0)
        except Exception:
            cards = 0
        state = classify_page(url, body or plain_text(html), cards)
        if state in ("ok", "login", "blocked"):
            return state
        if state == "verify":
            break
        time.sleep(0.4)
    if state != "verify":
        url, html, body = page_snapshot(tab)
        try:
            cards = int(count_cards(tab, html) or 0)
        except Exception:
            cards = 0
        return classify_page(url, body or plain_text(html), cards)

    # 官方验证页：再等一小段，不点击、不求解。到点仍停在验证页就交给调用方停这一源。
    extra_deadline = time.time() + max(0.0, verify_wait)
    while time.time() < extra_deadline:
        time.sleep(0.8)
        url, html, body = page_snapshot(tab)
        try:
            cards = int(count_cards(tab, html) or 0)
        except Exception:
            cards = 0
        state = classify_page(url, body or plain_text(html), cards)
        if state != "verify":
            return state
    return "verify"


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data):
        if data:
            self.parts.append(data)


def html_text(fragment: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(fragment or "")
    except Exception:
        return plain_text(fragment)
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()
