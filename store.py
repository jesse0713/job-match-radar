# -*- coding: utf-8 -*-
"""去重库：记录已推送岗位，保证跨天跨次不重复推送。"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from pathlib import Path

import job_identity

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("JOB_DB_PATH", BASE / "jobs.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS pushed (
    job_id     TEXT PRIMARY KEY,
    source     TEXT,
    title      TEXT,
    company    TEXT,
    city       TEXT,
    salary     TEXT,
    url        TEXT,
    score      REAL,
    pushed_at  REAL,
    run_tag    TEXT
);
CREATE INDEX IF NOT EXISTS idx_company_title ON pushed(company, title);
CREATE INDEX IF NOT EXISTS idx_pushed_at ON pushed(pushed_at);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    # 旧库只有上面这些列。不改表结构，跨来源比对在读取后按公司/岗位名/城市做。
    return conn


def make_job_id(source: str, raw_id: str, company: str, title: str, city: str) -> str:
    if raw_id:
        return f"{source}:{raw_id}"
    digest = hashlib.md5(f"{source}|{company}|{title}|{city}".encode("utf-8")).hexdigest()[:16]
    return f"{source}:h:{digest}"


def _already_pushed(cur, job: dict, recent: list[tuple], within_days: int) -> bool:
    job_id = job.get("job_id")
    if job_id and cur.execute("SELECT 1 FROM pushed WHERE job_id=?", (job_id,)).fetchone():
        return True
    # 旧规则：30 天内同公司同岗位名，不论来源、不论城市写法。兼容只有 BOSS 的历史库。
    dup = cur.execute(
        "SELECT 1 FROM pushed WHERE company=? AND title=? AND pushed_at > ?",
        (job.get("company"), job.get("title"), time.time() - within_days * 86400),
    ).fetchone()
    if dup:
        return True
    probe = {
        "company": job.get("company") or "",
        "title": job.get("title") or "",
        "city": job.get("city") or "",
    }
    for _job_id, _source, title, company, city in recent:
        prev = {"company": company or "", "title": title or "", "city": city or ""}
        if job_identity.same_opening(probe, prev):
            return True
    return False


def filter_new(jobs: list[dict], within_days: int = 30) -> list[dict]:
    """去掉已推送过的岗位。

    同一岗位 ID，或 30 天内同公司同岗位名，或跨来源判定为同一岗位
    （公司归一 + 近乎相同标题 + 同一城市）都不再推。
    详情拉取也用它跳过已推送岗位，避免把有限的 JD 请求预算花在不会再发的岗位上。
    """
    conn = get_conn()
    cur = conn.cursor()
    cutoff = time.time() - within_days * 86400
    recent = cur.execute(
        "SELECT job_id, source, title, company, city FROM pushed WHERE pushed_at > ?",
        (cutoff,),
    ).fetchall()
    fresh = []
    seen_batch: list[dict] = []
    for j in jobs:
        if _already_pushed(cur, j, recent, within_days):
            continue
        if any(job_identity.same_opening(j, prev) for prev in seen_batch):
            continue
        fresh.append(j)
        seen_batch.append(j)
    conn.close()
    return fresh


def remember(jobs: list[dict], run_tag: str) -> None:
    conn = get_conn()
    now = time.time()
    conn.executemany(
        "INSERT OR REPLACE INTO pushed (job_id, source, title, company, city, salary, url, score, pushed_at, run_tag)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (
                j["job_id"], j.get("source"), j.get("title"), j.get("company"), j.get("city"),
                j.get("salary_text"), j.get("url"), j.get("score"), now, run_tag,
            )
            for j in jobs
        ],
    )
    conn.commit()
    conn.close()


def stats() -> dict:
    conn = get_conn()
    cur = conn.cursor()
    total = cur.execute("SELECT COUNT(*) FROM pushed").fetchone()[0]
    last = cur.execute("SELECT MAX(pushed_at) FROM pushed").fetchone()[0]
    conn.close()
    return {"total_pushed": total, "last_pushed_at": last}
