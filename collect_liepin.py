# -*- coding: utf-8 -*-
"""猎聘采集：打开官网搜索页，读已经渲染的岗位卡片。不投递、不沟通。

搜索页目前可以在未登录时列出岗位；如果以后改成必须登录，或出现验证页，
或被重定向到 wow.liepin.com，本模块会停掉猎聘这一源并报告原因，不会绕过。
登录请在项目专用 Chrome 配置里完成（python login.py --source liepin）。
"""
from __future__ import annotations

import re
from urllib.parse import quote

import collect_sites

SOURCE = "liepin"
SEARCH_URL = "https://www.liepin.com/zhaopin/"
LOGIN_URL = "https://www.liepin.com/login"
PROBE_KEYWORD = "金融行业专家"

_JOB_HREF = re.compile(
    r"https?://(?:www\.)?liepin\.com/(job|a)/(\d+)\.shtml",
    re.I,
)
_CARD_SPLIT = re.compile(
    r'(?=<div[^>]*class="[^"]*jobCardPcContainer[^"]*")',
    re.I,
)
_SALARY_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*[-~至]\s*\d+(?:\.\d+)?\s*[kK](?:·\d+薪)?|\d+(?:\.\d+)?\s*[kK]|薪资面议|面议)"
)

LIEPIN_DOM_JS = r"""
return [...document.querySelectorAll('[class*="jobCardPcContainer"]')].map(function (card) {
  function txt(sel) {
    var e = card.querySelector(sel);
    return e ? (e.innerText || '').trim() : '';
  }
  var a = card.querySelector('a[href*="/job/"], a[href*="/a/"]') || card.querySelector('a');
  var titleBox = card.querySelector('[class*="jobTitleBox"]');
  var title = '';
  var city = '';
  if (titleBox) {
    var bits = titleBox.querySelectorAll('.ellipsis-1, [class*="ellipsis"]');
    if (bits.length) title = (bits[0].innerText || '').trim();
    if (bits.length > 1) city = (bits[1].innerText || '').trim();
    if (!title) title = (titleBox.innerText || '').trim();
  }
  var company = txt('[class*="companyName"]');
  var info = card.querySelector('[class*="jobCompanyInfoBox"]');
  var spans = info ? [].map.call(info.querySelectorAll('span'), function (e) {
    return (e.innerText || '').trim();
  }).filter(Boolean) : [];
  return {
    title: title.replace(/^招聘/, '').trim(),
    salary: (card.innerText || ''),
    city: city.replace(/[【】\s]/g, ''),
    company: company,
    industry: spans[0] || '',
    scale: spans.slice(1).join(' '),
    href: a ? a.href : '',
    ext: card.getAttribute('data-tlg-ext') || ''
  };
});
"""

DETAIL_JS = r"""
var intro = document.querySelector('[data-selector="job-intro-content"]');
return intro ? (intro.innerText || '').trim() : '';
"""


def search_url(keyword: str, page_no: int = 1) -> str:
    page_index = max(0, int(page_no) - 1)
    return f"{SEARCH_URL}?key={quote(keyword, safe='')}&currentPage={page_index}"


def canonical_url(href: str) -> str:
    raw = (href or "").strip()
    m = _JOB_HREF.search(raw)
    if not m:
        return ""
    return f"https://www.liepin.com/{m.group(1)}/{m.group(2)}.shtml"


def raw_id_from_url(href: str) -> str:
    m = _JOB_HREF.search(href or "")
    return m.group(2) if m else ""


def _salary_from_text(text: str) -> str:
    m = _SALARY_RE.search(text or "")
    return collect_sites.normalize_salary(m.group(1) if m else "")


def job_from_card(card: dict) -> dict:
    href = canonical_url(card.get("href") or "")
    title = str(card.get("title") or "").strip()
    if title.startswith("招聘"):
        title = title[2:].strip()
    company = str(card.get("company") or "").strip()
    city = str(card.get("city") or "").replace("【", "").replace("】", "").strip()
    industry = str(card.get("industry") or "").strip()
    scale = str(card.get("scale") or "").strip()
    salary = str(card.get("salary") or "").strip()
    if salary and not _SALARY_RE.search(salary):
        salary = _salary_from_text(salary)
    else:
        salary = collect_sites.normalize_salary(_salary_from_text(salary) or salary)
    return {
        "source": SOURCE,
        "raw_id": raw_id_from_url(href) or str(card.get("raw_id") or ""),
        "title": title,
        "company": company,
        "salary_text": salary,
        "city": city,
        "tags": [t for t in (card.get("tags") or []) if t],
        "desc": industry,
        "industry": industry,
        "jd": collect_sites.plain_text(str(card.get("jd") or "")),
        "url": href,
        "publish_ts": None,
        "scale_text": scale,
    }


def parse_search_html(html: str) -> list[dict]:
    """从搜索页 HTML 抽出岗位。纯函数，给单测用。"""
    jobs = []
    seen = set()
    chunks = _CARD_SPLIT.split(html or "")
    for chunk in chunks:
        if "jobCardPcContainer" not in chunk:
            continue
        href_m = _JOB_HREF.search(chunk)
        href = href_m.group(0) if href_m else ""
        title = ""
        title_m = re.search(
            r'jobTitleBox[\s\S]{0,400}?<(?:div|span)[^>]*>([^<]{1,80})</(?:div|span)>',
            chunk,
            re.I,
        )
        if title_m:
            title = collect_sites.html_text(title_m.group(1))
        city = ""
        city_m = re.search(r"【\s*</span>\s*<span[^>]*>([^<]{1,40})</span>", chunk)
        if not city_m:
            city_m = re.search(r"【([^】]{1,40})】", collect_sites.html_text(chunk[:1200]))
        if city_m:
            city = city_m.group(1).strip()
        company = ""
        comp_m = re.search(
            r'companyName[^>]*>([^<]{1,80})</span>',
            chunk,
            re.I,
        )
        if comp_m:
            company = collect_sites.html_text(comp_m.group(1))
        info_spans = re.findall(
            r'jobCompanyInfoBox[\s\S]{0,800}',
            chunk,
            re.I,
        )
        industry, scale = "", ""
        if info_spans:
            labels = [
                collect_sites.html_text(x)
                for x in re.findall(r"<span[^>]*>([^<]{1,40})</span>", info_spans[0])
            ]
            labels = [x for x in labels if x and x != company]
            if labels:
                industry = labels[0]
                scale = " ".join(labels[1:])
        card = {
            "title": title,
            "company": company,
            "salary": _salary_from_text(collect_sites.html_text(chunk)),
            "city": city,
            "industry": industry,
            "scale": scale,
            "href": href,
        }
        job = job_from_card(card)
        if not job["title"]:
            continue
        key = job["raw_id"] or (job["company"], job["title"], job["city"])
        if key in seen:
            continue
        seen.add(key)
        jobs.append(job)
    return jobs


def count_cards(tab, html: str = "") -> int:
    try:
        n = tab.run_js(
            "return document.querySelectorAll('[class*=\"jobCardPcContainer\"]').length"
        )
        if n:
            return int(n)
    except Exception:
        pass
    return len(parse_search_html(html or ""))


def _jobs_from_tab(tab) -> list[dict]:
    try:
        raw = tab.run_js(LIEPIN_DOM_JS) or []
    except Exception:
        raw = []
    jobs = [job_from_card(x) for x in raw if isinstance(x, dict)]
    jobs = [j for j in jobs if j.get("title")]
    if jobs:
        return jobs
    try:
        html = tab.html or ""
    except Exception:
        html = ""
    return parse_search_html(html)


def _detail_left_job_url(requested_url: str, current_url: str) -> bool:
    """岗位页打开后如果已经不在原来的职位地址上，视为被重定向。"""
    current = (current_url or "").strip()
    if not current:
        return False
    requested_id = raw_id_from_url(requested_url)
    if not requested_id:
        return False
    return raw_id_from_url(current) != requested_id


def search(page, keyword: str, page_no: int = 1) -> list[dict]:
    tab = page.latest_tab
    tab.get(search_url(keyword, page_no))
    state = collect_sites.wait_for_outcome(tab, count_cards)
    url_now, _html, _body = collect_sites.page_snapshot(tab)
    if state == "blocked" or collect_sites.is_liepin_wow_redirect(url_now):
        raise collect_sites.SourceError(
            SOURCE, "blocked", "猎聘搜索页被重定向到 wow.liepin.com，未尝试绕过"
        )
    if state == "login":
        raise collect_sites.SourceError(SOURCE, "login", "猎聘搜索页要求登录")
    if state == "verify":
        raise collect_sites.SourceError(
            SOURCE, "verify", "猎聘页面停在安全验证 / 反爬校验，未尝试绕过"
        )
    jobs = _jobs_from_tab(tab)
    if not jobs and state == "blank":
        raise collect_sites.SourceError(SOURCE, "error", "猎聘搜索页没有渲染出内容")
    return jobs


def parse_detail_html(html: str) -> str:
    m = re.search(
        r'data-selector="job-intro-content"[^>]*>([\s\S]*?)</(?:dd|div|section)>',
        html or "",
        re.I,
    )
    if m:
        text = collect_sites.plain_text(m.group(1))
        if len(text) >= 12:
            return text
    return ""


def fetch_detail(page, job: dict) -> str:
    url = canonical_url(job.get("url") or "") or (job.get("url") or "")
    if not url:
        return ""
    tab = page.latest_tab
    tab.get(url)
    state = collect_sites.wait_for_outcome(
        tab, lambda _tab, html: 1 if parse_detail_html(html) else 0, timeout=10.0
    )
    url_now, html, body = collect_sites.page_snapshot(tab)
    state = collect_sites.classify_page(url_now, body, 1 if parse_detail_html(html) else 0)
    if state == "blocked" or collect_sites.is_liepin_wow_redirect(url_now):
        raise collect_sites.SourceError(
            SOURCE, "blocked", "猎聘岗位页被重定向到 wow.liepin.com，未尝试绕过"
        )
    if state == "login":
        raise collect_sites.SourceError(SOURCE, "login", "猎聘岗位页要求登录")
    if state == "verify":
        raise collect_sites.SourceError(
            SOURCE, "verify", "猎聘岗位页停在安全验证，未尝试绕过"
        )
    if _detail_left_job_url(url, url_now):
        raise collect_sites.SourceError(
            SOURCE, "blocked", "猎聘岗位页被重定向离开原岗位地址，未尝试绕过"
        )
    try:
        text = tab.run_js(DETAIL_JS) or ""
    except Exception:
        text = ""
    return collect_sites.plain_text(text) or parse_detail_html(html)


def probe(page) -> dict:
    tab = page.latest_tab
    try:
        jobs = search(page, PROBE_KEYWORD)
        return {
            "source": SOURCE,
            "state": "ok",
            "count": len(jobs),
            "login_needed": False,
            "url": getattr(tab, "url", ""),
        }
    except collect_sites.SourceError as exc:
        return {
            "source": SOURCE,
            "state": exc.kind,
            "count": 0,
            "login_needed": exc.kind == "login",
            "detail": exc.message,
            "url": getattr(tab, "url", ""),
        }
