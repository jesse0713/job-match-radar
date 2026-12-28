# -*- coding: utf-8 -*-
"""智联招聘采集：打开官网搜索页，读已经渲染的岗位列表。不投递、不沟通。

搜索列表经常能直接看到岗位摘要；薪资有时要登录才显示。
如果页面停在 EdgeOne / 安全验证或登录墙，本模块立即停止智联这一源，
不解题、不重放挑战。需要时在专用 Chrome 里打开页面，由用户自己完成
官方验证或登录（python login.py --source zhaopin）。
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote

import collect_sites

SOURCE = "zhaopin"
SEARCH_URL = "https://sou.zhaopin.com/"
LOGIN_URL = "https://passport.zhaopin.com/login"
PROBE_KEYWORD = "金融行业专家"

_JOB_HREF = re.compile(
    r"https?://(?:www\.)?(?:zhaopin\.com/jobdetail/|jobs\.zhaopin\.com/)([A-Za-z0-9]+)\.htm",
    re.I,
)
_CARD_SPLIT = re.compile(
    r'(?=<div[^>]*class="[^"]*joblist-box__item[^"]*")',
    re.I,
)

ZHAOPIN_DOM_JS = r"""
function pick(card, sels) {
  for (var i = 0; i < sels.length; i++) {
    var e = card.querySelector(sels[i]);
    if (e && (e.innerText || '').trim()) return (e.innerText || '').trim();
  }
  return '';
}
var cards = document.querySelectorAll('.joblist-box__item, [class*="joblist-box__item"], .joblist-item');
return [...cards].map(function (card) {
  var a = card.querySelector('a[href*="jobdetail"], a[href*="jobs.zhaopin.com"], a[href*=".htm"]') || card.querySelector('a');
  var tags = [].map.call(card.querySelectorAll('.jobinfo__tag, [class*="jobinfo__tag"] div, .joblist-box__item-tag'), function (e) {
    return (e.innerText || '').trim();
  }).filter(Boolean);
  var desc = pick(card, ['.jobinfo__desc', '[class*="jobinfo__desc"]', '.job-desc', '[class*="detail-content"]']);
  return {
    title: pick(card, ['.jobinfo__name', '.iteminfo__line1__jobname__name', '[class*="jobinfo__name"]', 'a']),
    salary: pick(card, ['.jobinfo__salary', '.iteminfo__line2__jobdesc p', '[class*="salary"]']),
    city: pick(card, ['.jobinfo__other-info-item', '.iteminfo__line2__jobdesc__demand li', '[class*="jobinfo__other"]']),
    company: pick(card, ['.companyinfo__name', '.iteminfo__line1__compname span', '[class*="companyinfo__name"]', '[class*="compname"]']),
    scale: pick(card, ['.companyinfo__staff', '[class*="companyinfo__staff"]', '.iteminfo__line2__compdesc']),
    industry: pick(card, ['.companyinfo__industry', '[class*="industry"]']),
    href: a ? a.href : '',
    tags: tags,
    jd: desc
  };
});
"""

DETAIL_JS = r"""
var sels = ['.describtion__detail-content', '[class*="describtion__detail-content"]',
            '.job-detail', '[class*="job-desc"]'];
for (var i = 0; i < sels.length; i++) {
  var e = document.querySelector(sels[i]);
  if (e && (e.innerText || '').trim().length >= 12) return (e.innerText || '').trim();
}
return '';
"""


def search_url(keyword: str, page_no: int = 1) -> str:
    return f"{SEARCH_URL}?kw={quote(keyword, safe='')}&p={max(1, int(page_no))}"


def canonical_url(href: str) -> str:
    raw = (href or "").strip()
    m = _JOB_HREF.search(raw)
    if not m:
        return ""
    return f"https://www.zhaopin.com/jobdetail/{m.group(1)}.htm"


def raw_id_from_url(href: str) -> str:
    m = _JOB_HREF.search(href or "")
    return m.group(1) if m else ""


def job_from_card(card: dict) -> dict:
    href = canonical_url(card.get("href") or "") or str(card.get("href") or "").strip()
    if href and not href.lower().startswith(("http://", "https://")):
        href = ""
    city = str(card.get("city") or "").strip()
    industry = str(card.get("industry") or "").strip()
    jd = collect_sites.plain_text(str(card.get("jd") or ""))
    return {
        "source": SOURCE,
        "raw_id": raw_id_from_url(href) or str(card.get("raw_id") or ""),
        "title": str(card.get("title") or "").strip(),
        "company": str(card.get("company") or "").strip(),
        "salary_text": collect_sites.normalize_salary(card.get("salary") or ""),
        "city": city,
        "tags": [str(t).strip() for t in (card.get("tags") or []) if str(t).strip()],
        "desc": industry or jd[:80],
        "industry": industry,
        "jd": jd,
        "url": href if href.startswith("http") else canonical_url(href),
        "publish_ts": None,
        "scale_text": str(card.get("scale") or "").strip(),
    }


def _from_initial_state(html: str) -> list[dict]:
    """搜索页若把列表写进页面自己的初始状态，直接读这份已渲染数据。"""
    m = re.search(r"__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;?\s*</script>", html or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []
    rows = []
    for key in ("positionList", "jobList"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, list):
            rows = value
            break
        if isinstance(value, dict):
            inner = value.get("list") or value.get("items") or value.get("data")
            if isinstance(inner, list):
                rows = inner
                break
    jobs = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        number = str(item.get("number") or item.get("positionNumber") or item.get("id") or "")
        href = str(item.get("positionURL") or item.get("positionUrl") or item.get("url") or "")
        if not href and number:
            href = f"https://www.zhaopin.com/jobdetail/{number}.htm"
        company = item.get("companyName") or ""
        if isinstance(item.get("company"), dict):
            company = company or item["company"].get("name") or ""
        city = item.get("workCity") or item.get("city") or ""
        if isinstance(city, dict):
            city = city.get("display") or city.get("name") or ""
        salary = item.get("salary60") or item.get("salary") or ""
        jd = item.get("jobSummary") or item.get("jobDesc") or item.get("jobDescPC") or ""
        jobs.append(job_from_card({
            "title": item.get("name") or item.get("jobName") or item.get("positionName") or "",
            "company": company,
            "salary": salary,
            "city": city,
            "href": href,
            "raw_id": number,
            "jd": jd,
            "scale": (item.get("companySize") or ""),
            "industry": (item.get("industryName") or ""),
        }))
    return [j for j in jobs if j.get("title")]


def parse_search_html(html: str) -> list[dict]:
    jobs = _from_initial_state(html)
    if jobs:
        return jobs
    out = []
    seen = set()
    for chunk in _CARD_SPLIT.split(html or ""):
        if "joblist-box__item" not in chunk and "jobinfo__name" not in chunk:
            continue
        href_m = _JOB_HREF.search(chunk)
        href = href_m.group(0) if href_m else ""

        def _cls(name: str) -> str:
            m = re.search(
                rf'class="[^"]*{re.escape(name)}[^"]*"[^>]*>([\s\S]*?)</(?:a|span|div|p)>',
                chunk,
                re.I,
            )
            return collect_sites.html_text(m.group(1)) if m else ""

        title = _cls("jobinfo__name") or _cls("iteminfo__line1__jobname__name")
        salary = _cls("jobinfo__salary")
        company = _cls("companyinfo__name") or _cls("iteminfo__line1__compname")
        city = _cls("jobinfo__other-info-item")
        if not city:
            demand = _cls("iteminfo__line2__jobdesc__demand")
            city = demand.split(" ")[0] if demand else ""
        jd = _cls("jobinfo__desc") or _cls("describtion__detail-content")
        scale = _cls("companyinfo__staff")
        industry = _cls("companyinfo__industry")
        job = job_from_card({
            "title": title,
            "company": company,
            "salary": salary,
            "city": city,
            "href": href,
            "jd": jd,
            "scale": scale,
            "industry": industry,
        })
        if not job["title"]:
            continue
        key = job["raw_id"] or (job["company"], job["title"], job["city"])
        if key in seen:
            continue
        seen.add(key)
        out.append(job)
    return out


def count_cards(tab, html: str = "") -> int:
    try:
        n = tab.run_js(
            "return document.querySelectorAll('.joblist-box__item, [class*=\"joblist-box__item\"]').length"
        )
        if n:
            return int(n)
    except Exception:
        pass
    return len(parse_search_html(html or ""))


def _jobs_from_tab(tab) -> list[dict]:
    try:
        raw = tab.run_js(ZHAOPIN_DOM_JS) or []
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


def search(page, keyword: str, page_no: int = 1) -> list[dict]:
    tab = page.latest_tab
    tab.get(search_url(keyword, page_no))
    state = collect_sites.wait_for_outcome(tab, count_cards)
    if state == "login":
        raise collect_sites.SourceError(SOURCE, "login", "智联搜索页要求登录")
    if state == "verify":
        raise collect_sites.SourceError(
            SOURCE, "verify",
            "智联页面停在安全验证 / EdgeOne 校验，未尝试绕过",
        )
    if state == "blocked":
        raise collect_sites.SourceError(
            SOURCE, "blocked", "智联搜索页被重定向拦截，未尝试绕过"
        )
    jobs = _jobs_from_tab(tab)
    if not jobs and state == "blank":
        raise collect_sites.SourceError(SOURCE, "error", "智联搜索页没有渲染出内容")
    return jobs


def parse_detail_html(html: str) -> str:
    for pattern in (
        r'class="[^"]*describtion__detail-content[^"]*"[^>]*>([\s\S]*?)</div>',
        r"职位描述</h2>([\s\S]{20,4000}?)</div>",
    ):
        m = re.search(pattern, html or "", re.I)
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
    collect_sites.wait_for_outcome(
        tab, lambda _tab, html: 1 if parse_detail_html(html) else 0, timeout=10.0
    )
    url_now, html, body = collect_sites.page_snapshot(tab)
    has_jd = 1 if parse_detail_html(html) else 0
    state = collect_sites.classify_page(url_now, body, has_jd)
    if state == "login":
        raise collect_sites.SourceError(SOURCE, "login", "智联岗位页要求登录")
    if state == "verify":
        raise collect_sites.SourceError(
            SOURCE, "verify", "智联岗位页停在安全验证，未尝试绕过"
        )
    if state == "blocked":
        raise collect_sites.SourceError(
            SOURCE, "blocked", "智联岗位页被重定向拦截，未尝试绕过"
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
        missing_salary = bool(jobs) and not any(j.get("salary_text") for j in jobs)
        return {
            "source": SOURCE,
            "state": "ok",
            "count": len(jobs),
            "login_needed": False,
            "salary_hidden": missing_salary,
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
