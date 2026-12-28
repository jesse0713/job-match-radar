# -*- coding: utf-8 -*-
"""猎聘 / 智联采集、跨来源去重、来源隔离。全部用夹具，不访问外网。

运行：
    python -m unittest test_sources -v
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import collect_liepin
import collect_sites
import collect_zhaopin
import job_identity
import links
import mailer
import sources
import store

ROOT = Path(__file__).resolve().parent
FIX = ROOT / "fixtures"


def _read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class TestLiepinCollector(unittest.TestCase):
    def test_search_url_uses_zero_based_page(self):
        url = collect_liepin.search_url("金融解决方案", 1)
        self.assertIn("www.liepin.com/zhaopin/", url)
        self.assertIn("key=", url)
        self.assertIn("currentPage=0", url)
        self.assertIn("currentPage=1", collect_liepin.search_url("金融解决方案", 2))

    def test_parse_search_fixture(self):
        jobs = collect_liepin.parse_search_html(_read("liepin_search.html"))
        self.assertEqual(len(jobs), 2)
        first = jobs[0]
        self.assertEqual(first["source"], "liepin")
        self.assertEqual(first["raw_id"], "1987464517")
        self.assertEqual(first["title"], "金融行业解决方案总监")
        self.assertEqual(first["company"], "阿里云计算有限公司")
        self.assertIn("北京", first["city"])
        self.assertIn("60-90", first["salary_text"].lower())
        self.assertTrue(first["scale_text"])
        self.assertEqual(first["url"], "https://www.liepin.com/job/1987464517.shtml")
        self.assertEqual(jobs[1]["url"], "https://www.liepin.com/a/82659477.shtml")
        self.assertEqual(jobs[1]["company"], "马上消费金融股份有限公司")

    def test_parse_detail_fixture(self):
        text = collect_liepin.parse_detail_html(_read("liepin_detail.html"))
        self.assertIn("任职要求", text)
        self.assertIn("私人银行", text)

    def test_login_and_verify_pages(self):
        login_html = _read("liepin_login.html")
        self.assertEqual(
            collect_sites.classify_page("https://www.liepin.com/zhaopin/", login_html, 0),
            "login",
        )
        self.assertEqual(
            collect_sites.classify_page(
                "https://www.liepin.com/zhaopin/", "Security Verification captcha", 0
            ),
            "verify",
        )
        # 页头「登录/注册」且已经出卡片，不能判成掉登录
        self.assertEqual(
            collect_sites.classify_page(
                "https://www.liepin.com/zhaopin/?key=x",
                "登录/注册 金融行业解决方案总监 阿里云",
                2,
            ),
            "ok",
        )
        self.assertEqual(
            collect_sites.classify_page(
                "https://wow.liepin.com/t1012695/4410f519.html",
                "猎聘 " + ("页面壳 " * 40),
                0,
            ),
            "blocked",
        )


_WOW_SHELL = "https://wow.liepin.com/t1012695/4410f519.html"
_WOW_BODY = "猎聘 " + ("页面壳 " * 40)


class _LiepinTab:
    def __init__(
        self,
        *,
        landing: str | None = None,
        html: str = "",
        body: str = "",
        cards: int = 0,
        detail_text: str = "",
    ):
        self.url = ""
        self.html = html
        self.body = body
        self.cards = cards
        self.detail_text = detail_text
        self.landing = landing
        self.gets: list[str] = []

    def get(self, url):
        self.gets.append(url)
        self.url = self.landing or url

    def run_js(self, script):
        script = script or ""
        if "document.body" in script:
            return self.body
        if "job-intro-content" in script:
            return self.detail_text
        if "querySelectorAll" in script and script.strip().endswith(".length"):
            return self.cards
        if "jobCardPcContainer" in script:
            return []
        return ""


class _LiepinPage:
    def __init__(self, tab):
        self.latest_tab = tab


class TestLiepinRedirectBlock(unittest.TestCase):
    def test_search_redirect_is_recorded_instead_of_silent_zero(self):
        tab = _LiepinTab(landing=_WOW_SHELL, html="<html><body></body></html>", body=_WOW_BODY)
        page = _LiepinPage(tab)
        logs = []
        with mock.patch.object(collect_sites, "polite_sleep"), \
             mock.patch.object(collect_sites.time, "sleep"):
            jobs, diag = sources._collect_keyword_loop(
                "liepin",
                collect_liepin.search,
                page,
                ["金融行业专家", "财富科技"],
                max_pages=1,
                delay=(0, 0),
                log=logs.append,
            )
        self.assertEqual(jobs, [])
        self.assertEqual(tab.gets, [collect_liepin.search_url("金融行业专家", 1)])
        self.assertFalse(diag["ok"])
        self.assertEqual(diag["count"], 0)
        self.assertTrue(diag["errors"])
        self.assertTrue(diag["blocked"])
        self.assertIn("wow.liepin.com", diag["errors"][0])
        self.assertEqual(diag["keywords"][0]["stopped"], "blocked")
        self.assertTrue(any("wow.liepin.com" in msg for msg in logs))

    def test_detail_redirect_stops_further_liepin_fetches(self):
        tab = _LiepinTab(landing=_WOW_SHELL, html="<html></html>", body=_WOW_BODY)
        page = _LiepinPage(tab)
        jobs = [
            {
                "source": "liepin",
                "url": "https://www.liepin.com/job/1987464517.shtml",
                "jd": "",
                "title": "甲",
            },
            {
                "source": "liepin",
                "url": "https://www.liepin.com/job/1987464518.shtml",
                "jd": "",
                "title": "乙",
            },
        ]
        with mock.patch.object(collect_sites, "polite_sleep"), \
             mock.patch.object(collect_sites.time, "sleep"):
            stats = sources.enrich_details(
                page, jobs, cap=6, delay=(0, 0), log=lambda _msg: None,
            )
        self.assertEqual(tab.gets, ["https://www.liepin.com/job/1987464517.shtml"])
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(stats["filled"], 0)
        self.assertEqual(stats["by_source"]["liepin"]["stopped"], "blocked")
        self.assertEqual(stats["stopped"]["liepin"], "blocked")
        self.assertIn("wow.liepin.com", stats["by_source"]["liepin"]["reason"])
        self.assertEqual(jobs[0].get("jd") or "", "")
        self.assertEqual(jobs[1].get("jd") or "", "")

    def test_detail_leaving_original_job_url_is_blocked(self):
        tab = _LiepinTab(
            landing="https://www.liepin.com/",
            html="<html><body>猎聘首页</body></html>",
            body="猎聘首页 " + ("找工作 " * 30),
        )
        page = _LiepinPage(tab)
        with mock.patch.object(collect_sites.time, "sleep"):
            with self.assertRaises(collect_sites.SourceError) as raised:
                collect_liepin.fetch_detail(
                    page,
                    {"url": "https://www.liepin.com/job/1987464517.shtml"},
                )
        self.assertEqual(raised.exception.kind, "blocked")
        self.assertIn("离开原岗位地址", raised.exception.message)

    def test_normal_search_and_detail_pages_still_parse(self):
        search_html = _read("liepin_search.html")
        search_tab = _LiepinTab(
            html=search_html,
            body=collect_sites.plain_text(search_html) + (" 岗位列表" * 20),
            cards=2,
        )
        with mock.patch.object(collect_sites.time, "sleep"):
            jobs = collect_liepin.search(_LiepinPage(search_tab), "金融解决方案")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["url"], "https://www.liepin.com/job/1987464517.shtml")

        detail_html = _read("liepin_detail.html")
        detail_text = collect_liepin.parse_detail_html(detail_html)
        detail_tab = _LiepinTab(
            html=detail_html,
            body=detail_text,
            detail_text=detail_text,
        )
        with mock.patch.object(collect_sites.time, "sleep"):
            text = collect_liepin.fetch_detail(
                _LiepinPage(detail_tab),
                {"url": "https://www.liepin.com/job/1987464517.shtml"},
            )
        self.assertIn("任职要求", text)
        self.assertIn("私人银行", text)
        self.assertEqual(
            detail_tab.gets,
            ["https://www.liepin.com/job/1987464517.shtml"],
        )

    def test_search_block_skips_later_liepin_detail_requests(self):
        jobs = [{
            "source": "liepin",
            "url": "https://www.liepin.com/job/1987464517.shtml",
            "jd": "",
            "title": "甲",
        }]
        called = []

        def fetch(_page, job):
            called.append(job["url"])
            return "任职要求：有3年以上银行工作经验。负责金融行业方案。"

        stats = sources.enrich_details(
            object(),
            jobs,
            cap=6,
            delay=(0, 0),
            fetchers={"liepin": fetch},
            skip_sources={"liepin": "blocked"},
            log=lambda _msg: None,
        )
        self.assertEqual(called, [])
        self.assertEqual(stats["fetched"], 0)
        self.assertEqual(stats["stopped"]["liepin"], "blocked")


class TestZhaopinCollector(unittest.TestCase):
    def test_search_url(self):
        url = collect_zhaopin.search_url("法务总监", 2)
        self.assertIn("sou.zhaopin.com", url)
        self.assertIn("p=2", url)

    def test_parse_search_fixture_and_monthly_wan(self):
        jobs = collect_zhaopin.parse_search_html(_read("zhaopin_search.html"))
        self.assertEqual(len(jobs), 2)
        first = jobs[0]
        self.assertEqual(first["source"], "zhaopin")
        self.assertEqual(first["raw_id"], "CC123456789J0001")
        self.assertEqual(first["title"], "金融行业解决方案专家")
        self.assertEqual(first["company"], "中电金信")
        self.assertIn("北京", first["city"])
        self.assertEqual(first["salary_text"], "15-25K")
        self.assertIn("任职要求", first["jd"])
        self.assertEqual(first["url"], "https://www.zhaopin.com/jobdetail/CC123456789J0001.htm")
        self.assertEqual(jobs[1]["salary_text"], "40-60K")
        self.assertEqual(jobs[1]["url"], "https://www.zhaopin.com/jobdetail/CC987654321J0002.htm")

    def test_parse_detail_fixture(self):
        text = collect_zhaopin.parse_detail_html(_read("zhaopin_detail.html"))
        self.assertIn("解决方案", text)
        self.assertIn("任职要求", text)

    def test_edgeone_verify_page_is_not_bypassed(self):
        html = _read("zhaopin_verify.html")
        self.assertEqual(
            collect_sites.classify_page("https://sou.zhaopin.com/?kw=x", html, 0),
            "verify",
        )
        self.assertEqual(collect_zhaopin.parse_search_html(html), [])


class TestSalaryNormalize(unittest.TestCase):
    def test_monthly_wan_and_yuan(self):
        self.assertEqual(collect_sites.normalize_salary("1.5-2.5万"), "15-25K")
        self.assertEqual(collect_sites.normalize_salary("1.5万-2.5万"), "15-25K")
        self.assertEqual(collect_sites.normalize_salary("15000-25000元"), "15-25K")
        self.assertEqual(collect_sites.normalize_salary("60-90K·16薪"), "60-90K·16薪")
        # 年薪「万」留给原来的 parse_salary，不在这里改成月薪
        self.assertEqual(collect_sites.normalize_salary("30-50万/年"), "30-50万/年")


class TestCrossSourceDedupe(unittest.TestCase):
    def test_same_opening_across_platforms(self):
        boss = {"company": "阿里云计算有限公司", "title": "金融行业解决方案总监", "city": "北京·朝阳"}
        liepin = {"company": "阿里云", "title": "金融行业解决方案总监（急聘）", "city": "北京-朝阳区"}
        other_city = {"company": "阿里云", "title": "金融行业解决方案总监", "city": "上海"}
        self.assertTrue(job_identity.same_opening(boss, liepin))
        self.assertFalse(job_identity.same_opening(boss, other_city))

    def test_collapse_keeps_richer_row(self):
        jobs = [
            {"source": "liepin", "company": "阿里云", "title": "金融解决方案总监",
             "city": "北京", "salary_text": "", "jd": ""},
            {"source": "boss", "company": "阿里云计算有限公司", "title": "金融解决方案总监",
             "city": "北京·朝阳", "salary_text": "60-90K", "jd": "任职要求：有金融行业经验。" * 3,
             "url": "https://www.zhipin.com/job_detail/x.html"},
        ]
        kept = job_identity.collapse_duplicates(jobs)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["source"], "boss")

    def test_store_skips_job_already_pushed_from_another_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.db"
            with mock.patch.object(store, "DB_PATH", db):
                store.remember([{
                    "job_id": "boss:old1",
                    "source": "boss",
                    "title": "金融行业解决方案总监",
                    "company": "阿里云",
                    "city": "北京·朝阳",
                    "salary_text": "60-90K",
                    "url": "https://www.zhipin.com/job_detail/old1.html",
                    "score": 80,
                }], run_tag="yesterday")
                fresh = store.filter_new([
                    {
                        "job_id": "liepin:1987464517",
                        "source": "liepin",
                        "title": "金融行业解决方案总监",
                        "company": "阿里云计算有限公司",
                        "city": "北京-朝阳区",
                    },
                    {
                        "job_id": "zhaopin:CC1",
                        "source": "zhaopin",
                        "title": "财富管理产品专家",
                        "company": "蚂蚁集团",
                        "city": "杭州",
                    },
                ])
        self.assertEqual([j["job_id"] for j in fresh], ["zhaopin:CC1"])

    def test_legacy_company_title_rule_still_applies_without_city_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs-legal.db"
            with mock.patch.object(store, "DB_PATH", db):
                store.remember([{
                    "job_id": "boss:legal1",
                    "source": "boss",
                    "title": "法务总监",
                    "company": "招商银行",
                    "city": "",
                    "salary_text": "40-70K",
                    "url": "",
                    "score": 70,
                }], run_tag="old")
                fresh = store.filter_new([{
                    "job_id": "zhaopin:CC9",
                    "source": "zhaopin",
                    "title": "法务总监",
                    "company": "招商银行",
                    "city": "深圳",
                }])
        self.assertEqual(fresh, [])


class TestSourceIsolation(unittest.TestCase):
    def test_boss_verify_does_not_block_other_sources(self):
        def boss(page, keywords, search_cfg, log):
            diag = sources.empty_source_diag("boss")
            diag["verify"] = True
            diag["circuit"] = True
            diag["preflight_ok"] = False
            diag["errors"] = ["预检：风控 code=37"]
            diag["blocked"] = [{"keyword": "金融解决方案", "code": 37}]
            return [], diag

        def liepin(page, keywords, search_cfg, log):
            jobs = collect_liepin.parse_search_html(_read("liepin_search.html"))
            diag = sources.empty_source_diag("liepin")
            diag["count"] = len(jobs)
            diag["ok"] = True
            return jobs, diag

        def zhaopin(page, keywords, search_cfg, log):
            raise collect_sites.SourceError("zhaopin", "verify", "智联页面停在安全验证 / EdgeOne 校验，未尝试绕过")

        with mock.patch.object(collect_sites, "polite_sleep"):
            jobs, diag = sources.collect_all(
                object(),
                ["金融解决方案"],
                {"max_pages": 1, "keyword_delay_seconds": [0, 0]},
                log=lambda msg: None,
                collectors={"boss": boss, "liepin": liepin, "zhaopin": zhaopin},
            )
        self.assertTrue(any(j["source"] == "liepin" for j in jobs))
        self.assertFalse(any(j["source"] == "boss" for j in jobs))
        self.assertTrue(diag["verify"])
        self.assertTrue(diag["sources"]["zhaopin"]["verify"])
        self.assertGreater(diag["liepin"], 0)
        notes = sources.notes_for(diag)
        blob = " ".join(notes)
        self.assertIn("智联招聘停在验证页", blob)
        self.assertTrue(any("猎聘" in n for n in notes))

    def test_one_source_exception_does_not_drop_the_others(self):
        def boss(page, keywords, search_cfg, log):
            diag = sources.empty_source_diag("boss")
            diag["count"] = 1
            diag["ok"] = True
            return [{
                "source": "boss", "raw_id": "b1", "title": "金融售前",
                "company": "华为云", "salary_text": "50-70K", "city": "深圳",
            }], diag

        def liepin(page, keywords, search_cfg, log):
            raise RuntimeError("tab crashed")

        def zhaopin(page, keywords, search_cfg, log):
            jobs = collect_zhaopin.parse_search_html(_read("zhaopin_search.html"))
            diag = sources.empty_source_diag("zhaopin")
            diag["count"] = len(jobs)
            diag["ok"] = True
            return jobs, diag

        with mock.patch.object(collect_sites, "polite_sleep"):
            jobs, diag = sources.collect_all(
                object(), ["金融解决方案"], {"max_pages": 1},
                log=lambda msg: None,
                collectors={"boss": boss, "liepin": liepin, "zhaopin": zhaopin},
            )
        sources_found = {j["source"] for j in jobs}
        self.assertEqual(sources_found, {"boss", "zhaopin"})
        self.assertTrue(diag["sources"]["liepin"]["errors"])


class TestMailAndLinks(unittest.TestCase):
    def test_liepin_card_shows_source_and_job_page(self):
        job = {
            "source": "liepin",
            "raw_id": "1987464517",
            "title": "金融行业解决方案总监",
            "company": "阿里云",
            "salary_text": "60-90K",
            "city": "北京",
            "score": 80,
            "url": "https://www.liepin.com/job/1987464517.shtml",
        }
        links.apply(job)
        self.assertEqual(job["web_url"], "https://www.liepin.com/job/1987464517.shtml")
        html = mailer.render_html([job], {"candidate_profile": {}, "mail": {}}, "午间 12:30")
        self.assertIn("猎聘", html)
        self.assertIn("https://www.liepin.com/job/1987464517.shtml", html)
        self.assertIn("打开猎聘岗位页", html)
        self.assertNotIn(">打开 BOSS APP 看 JD<", html)

    def test_zhaopin_card_shows_source_and_job_page(self):
        job = {
            "source": "zhaopin",
            "title": "合规总监",
            "company": "招商银行",
            "score": 77,
            "url": "https://www.zhaopin.com/jobdetail/CC987654321J0002.htm",
        }
        links.apply(job)
        html = mailer.render_html([job], {"candidate_profile": {}, "mail": {}}, "午间 12:30")
        self.assertIn("智联招聘", html)
        self.assertIn("https://www.zhaopin.com/jobdetail/CC987654321J0002.htm", html)
        self.assertIn("打开智联岗位页", html)


class TestWatchdogPartialSuccess(unittest.TestCase):
    def test_digest_with_jobs_counts_even_if_boss_verify_failed(self):
        import watchdog

        row = {
            "mail": "SENT:user@example.com",
            "collected": 12,
            "diag": {"verify": True, "circuit": True, "login": None, "liepin": 12},
        }
        self.assertTrue(watchdog.row_is_success(row, honor_flag=False))

    def test_alert_with_zero_collected_is_still_failure(self):
        import watchdog

        row = {
            "mail": "SENT:user@example.com",
            "collected": 0,
            "diag": {"verify": True, "circuit": True},
        }
        self.assertFalse(watchdog.row_is_success(row, honor_flag=False))


if __name__ == "__main__":
    unittest.main()
