# -*- coding: utf-8 -*-
"""多来源编排：BOSS / 猎聘 / 智联各自采集，一源失败不影响其他源。

每个来源沿用画像里的关键词、翻页数和关键词间隔。来源之间再停一档，
避免连打。登录墙、验证页、接口风控只记在该来源上。
"""
from __future__ import annotations

import time

import collect
import collect_liepin
import collect_sites
import collect_zhaopin
import job_identity

SOURCE_ORDER = ("boss", "liepin", "zhaopin")
SOURCE_LABELS = {
    "boss": "BOSS直聘",
    "liepin": "猎聘",
    "zhaopin": "智联招聘",
}


def empty_source_diag(name: str) -> dict:
    return {
        "source": name,
        "ok": False,
        "count": 0,
        "login": None,
        "verify": False,
        "blocked": [],
        "errors": [],
        "circuit": False,
        "keywords": [],
    }


def _collect_keyword_loop(
    name: str,
    search_fn,
    page,
    keywords: list[str],
    *,
    max_pages: int,
    delay: tuple[float, float],
    log,
) -> tuple[list[dict], dict]:
    diag = empty_source_diag(name)
    jobs: list[dict] = []
    started = time.time()
    for i, kw in enumerate(keywords):
        rows: list[dict] = []
        try:
            for pno in range(1, max(1, int(max_pages)) + 1):
                part = search_fn(page, kw, pno)
                rows.extend(part)
                if len(part) < 10:
                    break
                if pno < max_pages:
                    collect_sites.polite_sleep(delay)
        except collect_sites.SourceError as exc:
            diag["errors"].append(exc.message)
            if exc.kind == "login":
                diag["login"] = "required"
            elif exc.kind == "verify":
                diag["verify"] = True
            else:
                diag["blocked"].append({"keyword": kw, "msg": exc.message})
            log(f"[{name}] {exc.message}，停止该来源")
            diag["keywords"].append({"kw": kw, "n": 0, "stopped": exc.kind})
            break
        except Exception as exc:
            diag["errors"].append(f"{kw}: {type(exc).__name__}: {exc}")
            log(f"[{name}] {kw} 异常：{exc}")
            diag["keywords"].append({"kw": kw, "n": 0, "error": True})
            # 单关键词异常跳过，继续后面的词；连续失败由调用方看 errors。
            if i < len(keywords) - 1:
                collect_sites.polite_sleep(delay)
            continue
        jobs.extend(rows)
        diag["keywords"].append({"kw": kw, "n": len(rows)})
        log(f"[{name}] {kw}: {len(rows)} 条")
        if i < len(keywords) - 1:
            collect_sites.polite_sleep(delay)
    diag["count"] = len(jobs)
    diag["ok"] = (
        bool(jobs)
        and not diag["login"]
        and not diag["verify"]
        and not diag["blocked"]
    )
    diag["elapsed"] = round(time.time() - started, 1)
    return jobs, diag


def collect_boss(page, keywords, search_cfg, log) -> tuple[list[dict], dict]:
    """沿用现有 BOSS 预检和关键词循环。预检失败只停 BOSS，不抛到整轮。"""
    diag = empty_source_diag("boss")
    try:
        pre = collect.preflight(page, log=log)
    except Exception as exc:
        diag["errors"].append(f"预检异常：{type(exc).__name__}: {exc}")
        log(f"[boss] 预检异常：{exc}")
        return [], diag
    if not pre.get("ok"):
        pre_diag = dict(pre.get("diag") or {})
        diag.update({
            "login": pre_diag.get("login"),
            "verify": bool(pre_diag.get("verify")),
            "circuit": bool(pre_diag.get("circuit")),
            "blocked": list(pre_diag.get("blocked") or []),
            "errors": list(pre_diag.get("errors") or []),
            "preflight_ok": False,
            "preflight": True,
        })
        log("[boss] 预检未通过，跳过 BOSS 关键词，继续其他来源")
        return [], diag
    jobs, boss_diag = collect.collect_keywords(
        page,
        keywords,
        max_pages=int(search_cfg.get("max_pages", 1)),
        delay=tuple(search_cfg.get("keyword_delay_seconds", [3.5, 7.0])),
        block_retries=int(search_cfg.get("block_retries", 1)),
        reset_token_bounce=False,
        log=log,
    )
    diag.update(boss_diag)
    diag["source"] = "boss"
    diag["preflight_ok"] = True
    diag["preflight_count"] = pre.get("count", 0)
    diag["count"] = len(jobs)
    diag["ok"] = bool(jobs) and not diag.get("login") and not diag.get("verify")
    return jobs, diag


def collect_all(
    page,
    keywords: list[str],
    search_cfg: dict,
    *,
    log=None,
    collectors: dict | None = None,
) -> tuple[list[dict], dict]:
    """依次采集三个来源。collectors 可在测试里替换成假采集函数。"""
    if log is None:
        log = collect_sites._say
    delay = tuple(search_cfg.get("keyword_delay_seconds") or (3.5, 7.0))
    max_pages = int(search_cfg.get("max_pages") or 1)
    collectors = collectors or {}

    jobs: list[dict] = []
    sources_diag: dict = {}

    # BOSS
    if "boss" in collectors:
        try:
            part, sdiag = collectors["boss"](page, keywords, search_cfg, log)
        except Exception as exc:
            part, sdiag = [], empty_source_diag("boss")
            sdiag["errors"].append(f"{type(exc).__name__}: {exc}")
            log(f"[boss] 采集失败：{exc}")
    else:
        part, sdiag = collect_boss(page, keywords, search_cfg, log)
    jobs.extend(part)
    sources_diag["boss"] = sdiag

    collect_sites.polite_sleep(delay)

    for name, module in (("liepin", collect_liepin), ("zhaopin", collect_zhaopin)):
        fn = collectors.get(name)
        try:
            if fn:
                part, sdiag = fn(page, keywords, search_cfg, log)
            else:
                part, sdiag = _collect_keyword_loop(
                    name, module.search, page, keywords,
                    max_pages=max_pages, delay=delay, log=log,
                )
        except collect_sites.SourceError as exc:
            part, sdiag = [], empty_source_diag(name)
            sdiag["errors"].append(exc.message)
            sdiag["login"] = "required" if exc.kind == "login" else None
            sdiag["verify"] = exc.kind == "verify"
            if exc.kind not in ("login", "verify"):
                sdiag["blocked"].append({"keyword": "", "msg": exc.message})
            log(f"[{name}] {exc.message}，继续其他来源")
        except Exception as exc:
            part, sdiag = [], empty_source_diag(name)
            sdiag["errors"].append(f"{type(exc).__name__}: {exc}")
            log(f"[{name}] 采集失败：{exc}，继续其他来源")
        jobs.extend(part)
        sources_diag[name] = sdiag
        if name != "zhaopin":
            collect_sites.polite_sleep(delay)

    jobs = [j for j in jobs if j.get("title") and (j.get("company") or j.get("salary_text"))]
    jobs = job_identity.collapse_duplicates(jobs)

    boss = sources_diag.get("boss") or {}
    diag = {
        "boss": len([j for j in jobs if j.get("source") == "boss"]),
        "liepin": len([j for j in jobs if j.get("source") == "liepin"]),
        "zhaopin": len([j for j in jobs if j.get("source") == "zhaopin"]),
        "keywords": boss.get("keywords") or [],
        "blocked": list(boss.get("blocked") or []),
        "errors": [],
        "login": boss.get("login"),
        "verify": bool(boss.get("verify")),
        "circuit": bool(boss.get("circuit")),
        "preflight_ok": boss.get("preflight_ok"),
        "preflight_count": boss.get("preflight_count", 0),
        "chrome_restarts": boss.get("chrome_restarts", 0),
        "chrome_lost": boss.get("chrome_lost", False),
        "sources": sources_diag,
    }
    for name, sdiag in sources_diag.items():
        for err in sdiag.get("errors") or []:
            diag["errors"].append(f"{SOURCE_LABELS.get(name, name)}：{err}")
    return jobs, diag


def source_failed(sdiag: dict | None) -> bool:
    sdiag = sdiag or {}
    return bool(
        sdiag.get("login")
        or sdiag.get("verify")
        or sdiag.get("circuit")
        or sdiag.get("blocked")
        or (sdiag.get("errors") and not sdiag.get("count"))
    )


def notes_for(diag: dict) -> list[str]:
    notes: list[str] = []
    sources = diag.get("sources") if isinstance(diag.get("sources"), dict) else {}
    if not sources:
        return notes
    failed = []
    ok_names = []
    for name in SOURCE_ORDER:
        sdiag = sources.get(name) or {}
        label = SOURCE_LABELS.get(name, name)
        if sdiag.get("login"):
            failed.append(f"{label}需要登录")
        elif sdiag.get("verify"):
            failed.append(f"{label}停在验证页")
        elif sdiag.get("circuit") or sdiag.get("blocked"):
            reason = ""
            blocked = sdiag.get("blocked") or []
            if blocked and isinstance(blocked[0], dict):
                reason = str(blocked[0].get("msg") or "").strip()
            failed.append(
                f"{label}被风控拦住" + (f"（{reason}）" if reason else "")
            )
        elif sdiag.get("errors") and not sdiag.get("count"):
            reason = (sdiag.get("errors") or ["采集失败"])[0]
            failed.append(f"{label}失败（{reason}）")
        elif sdiag.get("count"):
            ok_names.append(label)
        elif sdiag:
            ok_names.append(f"{label}无新结果")
    if failed:
        notes.append("；".join(failed) + "。其他来源已继续采集，未做任何投递。")
    if ok_names and not failed:
        notes.append("已从 " + "、".join(SOURCE_LABELS[n] for n in SOURCE_ORDER) + " 筛选，未做任何投递或沟通动作。")
    elif ok_names:
        notes.append("本次用来源：" + "、".join(ok_names) + "。")
    return notes


def enrich_details(
    page,
    jobs: list[dict],
    *,
    cap: int,
    delay: tuple[float, float],
    log=None,
    fetchers: dict | None = None,
    sleeper=None,
    skip_sources: dict | None = None,
) -> dict:
    """给猎聘 / 智联里已经过线、还没有 JD 的岗位打开官网详情页。

    每个来源最多 ``cap`` 次。该来源一旦遇到登录、验证页或拦截重定向就停，不重试。
    """
    stats = {"fetched": 0, "filled": 0, "stopped": {}, "by_source": {}}
    if cap <= 0 or not jobs or page is None:
        return stats
    if log is None:
        log = collect_sites._say
    fetchers = fetchers or {
        "liepin": collect_liepin.fetch_detail,
        "zhaopin": collect_zhaopin.fetch_detail,
    }
    skip_sources = skip_sources or {}
    for source, fetch in fetchers.items():
        taken = 0
        filled = 0
        stopped = str(skip_sources.get(source) or "")
        reason = stopped
        if stopped:
            stats["by_source"][source] = {
                "fetched": 0, "filled": 0, "stopped": stopped, "reason": reason,
            }
            stats["stopped"][source] = stopped
            continue
        for job in jobs:
            if job.get("source") != source:
                continue
            if str(job.get("jd") or "").strip():
                continue
            if taken >= int(cap) or stopped:
                break
            if stats["fetched"] > 0 or taken > 0:
                collect_sites.polite_sleep(delay, sleeper=sleeper)
            stats["fetched"] += 1
            taken += 1
            try:
                text = fetch(page, job)
            except collect_sites.SourceError as exc:
                stopped = exc.kind
                reason = exc.message
                try:
                    log(f"[{source}] 详情页 {exc.message}，停止继续拉 JD")
                except Exception:
                    pass
                break
            except Exception as exc:
                stopped = type(exc).__name__
                reason = str(exc)
                break
            if text:
                job["jd"] = text
                job["jd_source"] = "detail"
                filled += 1
        row = {"fetched": taken, "filled": filled, "stopped": stopped}
        if reason:
            row["reason"] = reason
        stats["by_source"][source] = row
        if stopped:
            stats["stopped"][source] = stopped
        stats["filled"] += filled
    return stats
