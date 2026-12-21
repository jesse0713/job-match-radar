# -*- coding: utf-8 -*-
"""跨来源岗位身份：同一公司、近乎相同的岗位名、同一城市视为同一条。

已推送记录仍按 job_id 识别；另外保留「同公司 + 同岗位名」的旧规则，
这样 jobs.db / jobs-legal.db 里只有 BOSS 记录时，猎聘 / 智联上的同一岗位
也不会再推一次。城市会先归一（北京·朝阳 / 北京-朝阳区 → 北京）。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_COMPANY_SUFFIXES = (
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "集团公司",
)
_TITLE_NOISE = re.compile(
    r"(急聘|急招|猎头职位|猎头|代招|校招|社招)"
)
_CITY_SPLIT = re.compile(r"[·\-—/／,，\s]+")


def normalize_company(name: str) -> str:
    text = re.sub(r"\s+", "", str(name or ""))
    text = text.replace("（", "(").replace("）", ")")
    for suffix in _COMPANY_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix) + 1:
            text = text[: -len(suffix)]
            break
    return text.lower()


def normalize_city(city: str) -> str:
    text = str(city or "").strip()
    text = text.replace("【", "").replace("】", "").replace("[", "").replace("]", "")
    if not text:
        return ""
    head = _CITY_SPLIT.split(text, maxsplit=1)[0]
    if head.endswith("市") and len(head) > 2:
        head = head[:-1]
    return head


def normalize_title(title: str) -> str:
    text = str(title or "").strip().lower()
    text = _TITLE_NOISE.sub("", text)
    text = re.sub(r"[（）()【】\[\]<>《》]", "", text)
    text = re.sub(r"[\s\-_/|·•,，。.!！?？:：;；]+", "", text)
    return text


def titles_near(left: str, right: str) -> bool:
    a, b = normalize_title(left), normalize_title(right)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 6 and shorter in longer:
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.92


def cities_compatible(left: str, right: str) -> bool:
    a, b = normalize_city(left), normalize_city(right)
    if not a or not b:
        return True
    return a == b


def companies_near(left: str, right: str) -> bool:
    a, b = normalize_company(left), normalize_company(right)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    # 「阿里云」和「阿里云计算有限公司」视为同一家；过短的词不做包含匹配。
    return len(shorter) >= 3 and longer.startswith(shorter)


def same_opening(left: dict, right: dict) -> bool:
    """同一公司、近乎相同岗位名、同一城市（缺城市时不靠城市否决）。"""
    if not companies_near(left.get("company") or "", right.get("company") or ""):
        return False
    if not titles_near(left.get("title") or "", right.get("title") or ""):
        return False
    return cities_compatible(left.get("city") or "", right.get("city") or "")


def _richness(job: dict) -> tuple:
    source_rank = {"boss": 3, "liepin": 2, "zhaopin": 1}.get(str(job.get("source") or ""), 0)
    return (
        1 if str(job.get("jd") or "").strip() else 0,
        1 if str(job.get("salary_text") or "").strip() else 0,
        1 if str(job.get("url") or "").strip() else 0,
        source_rank,
    )


def collapse_duplicates(jobs: list[dict]) -> list[dict]:
    """同一轮里跨来源去重，保留字段更全的一条。"""
    kept: list[dict] = []
    for job in jobs:
        match_at = next((i for i, prev in enumerate(kept) if same_opening(prev, job)), None)
        if match_at is None:
            kept.append(job)
            continue
        if _richness(job) > _richness(kept[match_at]):
            kept[match_at] = job
    return kept
