# -*- coding: utf-8 -*-
"""经验门槛：硬性要求对不上就不推，优先只扣分。不启动浏览器。"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import collect
import experience
import mailer
import match_engine
import run_daily
import settings
import store


def _use(profile: str | None):
    match_engine.CFG = settings.load_config(profile)


def _vendor(**overrides) -> dict:
    job = {
        "title": "金融行业专家",
        "company": "华为云",
        "salary_text": "60-90K·16薪",
        "city": "深圳",
        "scale_text": "10000人以上",
        "tags": ["银行", "大模型", "财富管理"],
        "desc": "负责金融行业大模型方案。",
    }
    job.update(overrides)
    return job


def _legal_director(**overrides) -> dict:
    job = {
        "title": "法务总监",
        "company": "招商银行",
        "salary_text": "40-70K",
        "city": "深圳",
        "tags": ["法务", "银行"],
        "desc": "负责合同审查、诉讼与日常法务合规。",
    }
    job.update(overrides)
    return job


def _pushed(job: dict) -> bool:
    result = match_engine.score_job(dict(job))
    floor = match_engine.CFG["scoring"]["min_score_to_push"]
    return (not result["excluded"]) and result["score"] >= floor


class TestDefaultExperienceGate(unittest.TestCase):
    def setUp(self):
        self._orig = match_engine.CFG
        _use(None)

    def tearDown(self):
        match_engine.CFG = self._orig

    def test_profile_facts_are_conservative(self):
        held = {item["id"]: item.get("years") for item in match_engine.CFG["experience"]["held"]}
        self.assertEqual(match_engine.CFG["experience"]["years_total"], 18)
        self.assertEqual(held["bank"], 10)
        self.assertEqual(held["project_management"], 2)
        self.assertEqual(held["securities"], 3)
        self.assertEqual(held["securities_firm"], 3)
        self.assertEqual(held["product_manager"], 2)
        self.assertIsNone(held["solution"])
        self.assertIsNone(held["business_architect"])
        self.assertIsNone(held["mini_program"])
        self.assertIsNone(held["digital_product_delivery"])
        self.assertIsNone(held["llm"])
        self.assertIsNone(held["llm_delivery"])
        self.assertIsNone(held["vibe_coding"])
        self.assertIsNone(held["securities_it"])
        for missing in ("presales", "tob_saas", "saas", "bank_tech", "internet_product",
                        "compliance", "solution_architect", "model_training", "algorithm",
                        "llm_app_dev", "ai_dev", "ai_infra"):
            self.assertNotIn(missing, held)
        self.assertEqual(match_engine.CFG["search"]["experience_detail_cap"], 12)
        self.assertEqual(match_engine.CFG["search"]["min_salary_k"], 50)
        self.assertEqual(match_engine.CFG["scoring"]["min_score_to_push"], 50)

    def test_hard_role_requirements_block_otherwise_good_jobs(self):
        cases = {
            "需要5年以上产品经理经验": "产品经理",
            "必须具备售前经验": "售前",
            "有银行科技部门工作经验": "银行科技",
            "有ToB SaaS从业背景": "ToB SaaS",
        }
        for sentence, label in cases.items():
            job = _vendor(desc=f"任职要求：{sentence}。负责金融行业大模型方案。")
            result = match_engine.score_job(dict(job))
            self.assertTrue(str(result["excluded"] or "").startswith("经验不符"), (sentence, result))
            self.assertIn(label, result["excluded"])
            self.assertFalse(_pushed(job), sentence)
        dropped = match_engine.rank([
            _vendor(title=title, desc=f"任职要求：{sentence}。负责金融行业大模型方案。")
            for title, sentence in (
                ("金融解决方案甲", "需要5年以上产品经理经验"),
                ("金融解决方案乙", "必须具备售前经验"),
            )
        ])
        self.assertEqual(dropped, [])

    def test_met_bank_requirement_still_pushes(self):
        job = _vendor(desc="任职要求：需要3年以上银行工作经验。负责金融行业大模型方案。")
        result = match_engine.score_job(dict(job))
        self.assertIsNone(result["excluded"], result)
        self.assertGreaterEqual(result["score"], 50, result)
        self.assertIn("银行", result["experience_check"]["summary"])
        self.assertIn("匹配", result["experience_check"]["summary"])
        self.assertIn("金融行业专家", {item["title"] for item in match_engine.rank([dict(job)])})

    def test_years_met_and_unmet(self):
        unmet = _vendor(desc="任职要求：需要3年以上项目管理经验。负责金融行业大模型方案。")
        unmet_result = match_engine.score_job(dict(unmet))
        self.assertIn("项目管理", unmet_result["excluded"] or "")
        self.assertIn("简历约2年", unmet_result["excluded"] or "")
        self.assertFalse(_pushed(unmet))

        met = _vendor(desc="任职要求：需要2年以上项目管理经验。负责金融行业大模型方案。")
        met_result = match_engine.score_job(dict(met))
        self.assertIsNone(met_result["excluded"], met_result)
        self.assertGreaterEqual(met_result["score"], 50)
        self.assertTrue(_pushed(met))

        total_ok = _vendor(desc="任职要求：10年以上工作经验。负责金融行业大模型方案。")
        self.assertTrue(_pushed(total_ok))
        total_short = _vendor(desc="任职要求：25年以上工作经验。负责金融行业大模型方案。")
        self.assertFalse(_pushed(total_short))
        self.assertIn("工作年限", match_engine.score_job(dict(total_short))["excluded"] or "")

    def test_priority_only_is_a_small_penalty_not_an_exclusion(self):
        # 两边放进同样的领域词，分差才只来自经验加分项，而不是词表命中变了。
        filler = "负责金融行业大模型与 SaaS 方案。"
        base = match_engine.score_job(_vendor(desc=filler))
        soft = match_engine.score_job(_vendor(desc="有ToB SaaS从业背景优先。" + filler))
        self.assertIsNone(soft["excluded"], soft)
        self.assertEqual(round(base["score"] - soft["score"], 1), 3.0)
        self.assertGreaterEqual(soft["score"], 50)
        self.assertIn("优先未覆盖", soft["experience_check"]["summary"])
        self.assertTrue(_pushed(_vendor(desc="有ToB SaaS从业背景优先。" + filler)))

        # 已经具备的「优先」不扣分。
        owned = match_engine.score_job(_vendor(desc="有银行经验者优先。" + filler))
        self.assertIsNone(owned["excluded"])
        self.assertEqual(owned["score"], base["score"])

        stacked = match_engine.score_job(_vendor(desc=(
            "有ToB SaaS从业背景优先，有大模型项目落地经验更佳，有售前经验加分。" + filler
        )))
        self.assertIsNone(stacked["excluded"], stacked)
        self.assertEqual(round(base["score"] - stacked["score"], 1), 6.0)

    def test_title_and_tags_are_not_treated_as_requirements(self):
        job = _vendor(tags=["产品经理", "售前", "ToB SaaS", "银行"])
        result = match_engine.score_job(dict(job))
        self.assertIsNone(result["excluded"], result)
        self.assertGreaterEqual(result["score"], 50)

    def test_owner_confirmed_solution_product_and_miniprogram(self):
        filler = "负责金融行业大模型方案。"
        pushed = {
            "有解决方案经验": "解决方案",
            "有业务架构经验": "业务架构",
            "有产品经理经验": "产品经理",
            "有小程序开发经验": "小程序",
            "有微信小程序开发经验": "小程序",
            "有数字化产品落地经验": "数字化产品落地",
            "有大模型项目落地经验": "大模型",
            "有大模型应用落地经验": "大模型",
            "有大模型落地经验": "大模型",
            "有大模型经验": "大模型",
            "有AIGC项目落地经验": "大模型",
            "有AI项目落地经验": "大模型",
            "有AI辅助开发经验": "AI辅助开发",
            "有vibe coding经验": "AI辅助开发",
            "有1年以上软件开发经验": "软件开发",
        }
        for sentence, label in pushed.items():
            job = _vendor(desc=f"任职要求：{sentence}。{filler}")
            result = match_engine.score_job(dict(job))
            self.assertIsNone(result["excluded"], (sentence, result))
            self.assertGreaterEqual(result["score"], 50, (sentence, result))
            self.assertIn(label, result["experience_check"]["summary"])
            self.assertTrue(_pushed(job), sentence)

        blocked = {
            "需要3年以上产品经理经验": "产品经理",
            "需要5年以上大模型经验": "未写明年限",
            "有模型微调经验": "微调",
            "有模型训练经验": "模型训练",
            "有预训练经验": "预训练",
            "有算法经验": "算法",
            "需要有互联网产品经理经验": "互联网/ToB产品",
            "有ToB产品经验": "互联网/ToB产品",
            "有SaaS产品经验": "互联网/ToB产品",
            "必须具备售前经验": "售前",
            "有ToB SaaS从业背景": "ToB SaaS",
            "有大模型应用开发经验": "AI开发",
            "需要AI开发经验": "AI开发",
            "具备大模型开发经验": "AI开发",
            "需要AI应用开发经验": "AI开发",
            "需要人工智能研发经验": "AI开发",
            "有AI Infra经验": "AI Infra",
        }
        for sentence, label in blocked.items():
            job = _vendor(desc=f"任职要求：{sentence}。{filler}")
            result = match_engine.score_job(dict(job))
            self.assertTrue(str(result["excluded"] or "").startswith("经验不符"), (sentence, result))
            self.assertIn(label, result["excluded"], (sentence, result))
            self.assertFalse(_pushed(job), sentence)

        # 年限没写明的解决方案，不能靠「做过」去认「3年以上」。
        years_unknown = _vendor(desc="任职要求：需要3年以上解决方案经验。负责金融行业大模型方案。")
        unknown = match_engine.score_job(dict(years_unknown))
        self.assertIn("未写明年限", unknown["excluded"] or "")
        self.assertFalse(_pushed(years_unknown))

    def test_same_role_uses_the_title_and_duty_lines_do_not(self):
        same = _vendor(
            title="私人银行产品经理",
            desc="任职要求：3年以上同岗位经验。负责金融行业大模型方案。",
        )
        result = match_engine.score_job(dict(same))
        self.assertTrue(str(result["excluded"] or "").startswith("经验不符"), result)
        duty = _vendor(desc="负责售前方案和产品经理协作，推动大模型项目落地。")
        self.assertIsNone(match_engine.score_job(dict(duty))["excluded"])

    def test_drop_count_only_includes_jobs_that_cleared_the_score(self):
        good = _vendor(desc="任职要求：需要5年以上产品经理经验。负责金融行业大模型方案。")
        weak = {
            "title": "理财经理", "company": "某财富管理有限公司",
            "salary_text": "15-30K", "city": "北京", "desc": "需要5年以上产品经理经验",
        }
        jobs = [dict(good), dict(weak)]
        match_engine.rank(jobs)
        self.assertEqual(match_engine.count_experience_drops(jobs), 1)

    def test_card_shows_the_experience_line(self):
        job = _vendor(desc="任职要求：需要3年以上银行工作经验。负责金融行业大模型方案。")
        scored = match_engine.score_job(dict(job))
        job.update(scored)
        html = mailer.render_html([job], match_engine.CFG, "午间 12:30")
        self.assertIn("经验要求", html)
        self.assertIn("银行", html)
        self.assertIn("匹配", html)
        self.assertIn("描述已核对", html)

    def test_ai_dev_alias_beats_generic_software_dev(self):
        model = experience._Model(match_engine.CFG)
        for phrase in (
            "AI开发经验", "大模型开发经验", "人工智能开发经验", "AI研发经验",
            "大模型应用开发经验", "LLM开发经验", "AI应用开发经验",
        ):
            verdict, infos = experience._eval_piece(phrase, None, model)
            ids = [info.get("id") for info in infos]
            self.assertEqual(verdict, "miss", (phrase, verdict, infos))
            self.assertIn("ai_dev", ids, (phrase, infos))
            self.assertNotIn("software_dev", ids, (phrase, infos))
            self.assertNotIn("llm", ids, (phrase, infos))
        passed, infos = experience._eval_piece("开发经验", None, model)
        self.assertEqual(passed, "pass", infos)
        self.assertEqual(infos[0]["id"], "software_dev")
        passed, infos = experience._eval_piece("软件开发经验", None, model)
        self.assertEqual(passed, "pass", infos)
        self.assertEqual(infos[0]["id"], "software_dev")
        passed, infos = experience._eval_piece("大模型经验", None, model)
        self.assertEqual(passed, "pass", infos)
        self.assertEqual(infos[0]["id"], "llm")

    def test_ai_infra_title_is_rejected_and_plain_industry_expert_title_is_not(self):
        filler = "负责金融行业大模型方案。"
        titled = _vendor(
            title="AI Infra解决方案架构师（金融-大模型）",
            desc=f"任职要求：有大模型项目落地经验。{filler}",
        )
        result = match_engine.score_job(dict(titled))
        self.assertTrue(result["excluded"], result)
        self.assertFalse(_pushed(titled))

        infra_title = _vendor(
            title="金融AI Infra专家",
            desc=f"任职要求：有大模型项目落地经验。{filler}",
        )
        infra_result = match_engine.score_job(dict(infra_title))
        self.assertTrue(infra_result["excluded"], infra_result)
        self.assertFalse(_pushed(infra_title))

        bare = _vendor(
            title="金融AI Infra专家",
            desc=filler,
        )
        bare_result = match_engine.score_job(dict(bare))
        self.assertTrue(bare_result["excluded"], bare_result)
        self.assertFalse(_pushed(bare))

        for sentence in ("需要AI开发经验", "具备AI应用开发经验", "有AI Infra经验"):
            job = _vendor(desc=f"任职要求：{sentence}。{filler}")
            missed = match_engine.score_job(dict(job))
            self.assertTrue(str(missed["excluded"] or "").startswith("经验不符"), (sentence, missed))
            self.assertFalse(_pushed(job), sentence)

        still = _vendor(desc=f"任职要求：有大模型项目落地经验。{filler}")
        self.assertTrue(_pushed(still))
        assisted = _vendor(desc=f"任职要求：有AI辅助开发经验。{filler}")
        self.assertTrue(_pushed(assisted))
        self.assertIsNone(match_engine.score_job(dict(assisted))["excluded"])


class TestLegalExperienceGate(unittest.TestCase):
    def setUp(self):
        self._orig = match_engine.CFG
        _use("legal")

    def tearDown(self):
        match_engine.CFG = self._orig

    def test_profile_does_not_inherit_the_other_resume(self):
        held = {item["id"]: item.get("years") for item in match_engine.CFG["experience"]["held"]}
        self.assertEqual(match_engine.CFG["experience"]["years_total"], 16)
        self.assertEqual(held["lawyer"], 5)
        self.assertEqual(held["bank"], 7)
        self.assertEqual(held["pe_fund"], 2)
        self.assertEqual(held["securities"], 2)
        self.assertEqual(held["securities_investment"], 2)
        self.assertEqual(held["npl"], 3)
        self.assertEqual(held["family_office"], 1)
        self.assertEqual(held["family_trust"], 1)
        self.assertEqual(held["cross_border"], 1)
        self.assertEqual(held["high_net_worth"], 7)
        self.assertEqual(held["people_management"], 5)
        self.assertNotIn("securities_firm", held)
        self.assertNotIn("post_loan_legal", held)
        self.assertNotIn("inhouse_legal", held)
        self.assertNotIn("compliance", held)
        self.assertNotIn("product_manager", held)
        self.assertNotIn("project_management", held)
        self.assertNotIn("llm", held)
        self.assertNotIn("llm_delivery", held)
        self.assertNotIn("llm_app_dev", held)
        self.assertNotIn("ai_dev", held)
        self.assertNotIn("ai_infra", held)
        self.assertNotIn("vibe_coding", held)
        self.assertEqual(match_engine.CFG["search"]["min_salary_k"], 35)
        self.assertEqual(match_engine.CFG["scoring"]["min_score_to_push"], 60)
        self.assertEqual(match_engine.CFG["search"]["experience_detail_cap"], 12)

    def test_inhouse_legal_years_are_not_satisfied_by_law_firm_work(self):
        blocked = _legal_director(
            desc="负责合同审查与诉讼。任职要求：需要5年以上企业法务工作经验。",
        )
        result = match_engine.score_job(dict(blocked))
        self.assertTrue(str(result["excluded"] or "").startswith("经验不符"), result)
        self.assertIn("企业法务", result["excluded"])
        self.assertFalse(_pushed(blocked))
        counsel = _legal_director(
            desc="负责银行业务。任职要求：有企业法律顾问经验。",
        )
        self.assertFalse(_pushed(counsel))

    def test_litigation_and_bank_requirements_that_she_meets_still_push(self):
        job = _legal_director(
            desc="负责合同审查与日常法务。任职要求：有3年以上诉讼经验，有银行工作经验。",
        )
        result = match_engine.score_job(dict(job))
        self.assertIsNone(result["excluded"], result)
        self.assertGreaterEqual(result["score"], 60, result)
        summary = result["experience_check"]["summary"]
        self.assertIn("诉讼", summary)
        self.assertIn("银行", summary)
        self.assertTrue(_pushed(job))

    def test_compliance_years_are_not_assumed(self):
        job = _legal_director(desc="负责银行合规。任职要求：需要5年以上合规工作经验。")
        result = match_engine.score_job(dict(job))
        self.assertIn("合规", result["excluded"] or "")
        self.assertFalse(_pushed(job))

    def test_private_fund_years_and_priority(self):
        filler = "负责银行合同与诉讼，覆盖私募基金业务。"
        base = match_engine.score_job(_legal_director(desc=filler))
        soft = match_engine.score_job(_legal_director(desc=filler + "有私募经验者优先。"))
        self.assertIsNone(soft["excluded"], soft)
        self.assertEqual(soft["score"], base["score"])
        self.assertNotIn("优先未覆盖", soft["experience_check"]["summary"])
        self.assertIn("私募", soft["experience_check"]["summary"])
        self.assertGreaterEqual(soft["score"], 60)
        self.assertTrue(_pushed(_legal_director(desc=filler + "有私募经验者优先。")))

        two_years = _legal_director(
            desc=filler + "任职要求：需要2年以上私募基金工作经验。",
        )
        met = match_engine.score_job(dict(two_years))
        self.assertIsNone(met["excluded"], met)
        self.assertGreaterEqual(met["score"], 60, met)
        self.assertTrue(_pushed(two_years))

        three_years = _legal_director(
            desc=filler + "任职要求：需要3年以上私募经验。",
        )
        missed = match_engine.score_job(dict(three_years))
        self.assertIn("私募", missed["excluded"] or "")
        self.assertIn("简历约2年", missed["excluded"] or "")
        self.assertFalse(_pushed(three_years))

    def test_securities_industry_is_two_years_and_firm_employment_is_not(self):
        filler = "负责银行合同与诉讼。"
        for sentence in ("有证券行业经验", "有2年证券经验", "需要2年以上证券经验", "有证券投资经验"):
            job = _legal_director(desc=f"{filler}任职要求：{sentence}。")
            result = match_engine.score_job(dict(job))
            self.assertIsNone(result["excluded"], (sentence, result))
            self.assertGreaterEqual(result["score"], 60, (sentence, result))
            self.assertTrue(_pushed(job), sentence)
        too_long = _legal_director(desc=filler + "任职要求：需要3年以上证券经验。")
        missed = match_engine.score_job(dict(too_long))
        self.assertIn("证券", missed["excluded"] or "")
        self.assertIn("简历约2年", missed["excluded"] or "")
        self.assertFalse(_pushed(too_long))
        firm = _legal_director(desc=filler + "任职要求：有证券从业经验。")
        firm_result = match_engine.score_job(dict(firm))
        self.assertIn("证券从业", firm_result["excluded"] or "")
        self.assertFalse(_pushed(firm))
        # 家族办公室仍是 1 年，不把证券年限叠上去。
        trust = _legal_director(desc=filler + "任职要求：需要2年以上家族信托经验。")
        self.assertFalse(_pushed(trust))

    def test_post_loan_work_counts_and_inhouse_title_does_not(self):
        filler = "负责银行不良资产处置与贷后管理。"
        base = match_engine.score_job(_legal_director(desc=filler))
        soft = match_engine.score_job(_legal_director(
            desc=filler + "有不良资产处置或贷后经验者优先。",
        ))
        self.assertIsNone(soft["excluded"], soft)
        self.assertEqual(soft["score"], base["score"])
        self.assertNotIn("优先未覆盖", soft["experience_check"]["summary"])
        self.assertGreaterEqual(soft["score"], 60)

        two_years = _legal_director(desc=filler + "任职要求：需要2年以上贷后经验。")
        met = match_engine.score_job(dict(two_years))
        self.assertIsNone(met["excluded"], met)
        self.assertGreaterEqual(met["score"], 60, met)
        self.assertTrue(_pushed(two_years))

        for sentence in ("有贷后法务岗位经验", "有公司贷后法务经验", "需要贷后法务岗位经验"):
            job = _legal_director(desc=f"{filler}任职要求：{sentence}。")
            result = match_engine.score_job(dict(job))
            self.assertTrue(str(result["excluded"] or "").startswith("经验不符"), (sentence, result))
            self.assertIn("贷后法务", result["excluded"], (sentence, result))
            self.assertFalse(_pushed(job), sentence)

    def test_owner_securities_firm_employment_still_counts(self):
        _use(None)
        job = _vendor(desc="任职要求：有证券从业经验。负责金融行业大模型方案。")
        result = match_engine.score_job(dict(job))
        self.assertIsNone(result["excluded"], result)
        self.assertGreaterEqual(result["score"], 50, result)
        self.assertTrue(_pushed(job))

    def test_duty_text_alone_does_not_invent_a_requirement(self):
        job = _legal_director()
        result = match_engine.score_job(dict(job))
        self.assertIsNone(result["excluded"], result)
        self.assertGreaterEqual(result["score"], 60)
        self.assertFalse(result["experience_check"]["hard_misses"])


class TestDetailFetchBudget(unittest.TestCase):
    def test_list_payload_keeps_industry_separate_from_jd(self):
        job = collect._boss_from_json({
            "encryptJobId": "abc123",
            "jobName": "金融解决方案",
            "brandName": "阿里云",
            "brandIndustry": "互联网",
            "securityId": "sec1",
            "postDescription": "任职要求：需要5年以上产品经理经验",
        })
        self.assertEqual(job["desc"], "互联网")
        self.assertEqual(job["industry"], "互联网")
        self.assertIn("产品经理", job["jd"])
        self.assertEqual(job["security_id"], "sec1")
        jobs = collect._handle_api({
            "code": 0,
            "zpData": {
                "lid": "lid-1",
                "jobList": [{
                    "encryptJobId": "abc123",
                    "jobName": "金融解决方案",
                    "brandName": "阿里云",
                    "securityId": "sec1",
                }],
            },
        }, "金融解决方案")
        self.assertEqual(jobs[0]["lid"], "lid-1")
        self.assertEqual(jobs[0]["jd"], "")

    def test_detail_parser_and_risk_stop(self):
        text = collect.description_from_detail({
            "code": 0,
            "zpData": {"jobInfo": {"postDescription": "<p>需要5年以上产品经理经验<br>负责金融方案</p>"}},
        })
        self.assertIn("产品经理", text)
        self.assertNotIn("<p>", text)
        status, _body, code = collect.classify_detail_response(
            {"code": 37, "message": "您的环境存在异常"}
        )
        self.assertEqual((status, code), ("blocked", 37))
        self.assertEqual(collect.classify_detail_response({"code": 7})[0], "login")
        self.assertFalse(collect.detail_enrich_allowed({"blocked": [{"code": 37}]}))
        self.assertFalse(collect.detail_enrich_allowed({"circuit": True}))
        self.assertFalse(collect.detail_enrich_allowed({"verify": True}))
        self.assertTrue(collect.detail_enrich_allowed({"blocked": [], "preflight_ok": True}))

    def test_enrich_stops_on_code_37_without_another_request(self):
        calls = []
        sleeps = []

        def fetch(path):
            calls.append(path)
            return {"code": 37, "message": "您的环境存在异常"}

        jobs = [
            {"security_id": "aaa", "lid": "L", "jd": "", "title": "甲"},
            {"security_id": "bbb", "lid": "L", "jd": "", "title": "乙"},
        ]
        stats = collect.enrich_job_descriptions(
            None, jobs, cap=5, daily_count=10, delay=(3.5, 7.0), threshold=50,
            rescore=lambda job: {"excluded": None, "score": 80},
            fetch=fetch, sleeper=sleeps.append, uniform=lambda low, high: low,
            log=lambda _message: None,
        )
        self.assertEqual(calls, [collect.detail_api_path("aaa", "L")])
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(stats["stopped"], "code=37")
        self.assertEqual(sleeps, [])
        self.assertEqual(jobs[1].get("jd") or "", "")

    def test_enrich_caps_requests_and_waits_between_them(self):
        calls = []
        sleeps = []

        def fetch(path):
            calls.append(path)
            return {"code": 0, "zpData": {"jobInfo": {"postDescription": "需要3年以上银行工作经验，负责金融方案。"}}}

        jobs = [{"security_id": str(i), "jd": "", "title": str(i)} for i in range(3)]
        jobs.append({"security_id": "already", "jd": "列表里已经有一段超过十二个字的任职要求。", "title": "有了"})
        stats = collect.enrich_job_descriptions(
            None, jobs, cap=2, daily_count=10, delay=(3.5, 7.0), threshold=50,
            rescore=lambda job: {"excluded": None, "score": 80},
            fetch=fetch, sleeper=sleeps.append, uniform=lambda low, high: low,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [3.5])
        self.assertEqual(stats["filled"], 2)
        self.assertIn("银行", jobs[0]["jd"])
        self.assertEqual(jobs[2].get("jd") or "", "")
        self.assertTrue(jobs[3]["jd"].startswith("列表里"))

    def test_card_escapes_experience_text(self):
        html = mailer.render_html([{
            "title": "金融解决方案", "company": "阿里云", "score": 80,
            "experience_check": {"summary": "经验要求：<script>alert(1)</script>"},
        }], {"candidate_profile": {}, "mail": {}}, "午间 12:30")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)


def _boss_job(raw_id, company, title, security_id, **overrides) -> dict:
    job = {
        "source": "boss",
        "raw_id": raw_id,
        "job_id": f"boss:{raw_id}",
        "title": title,
        "company": company,
        "salary_text": "60-90K·16薪",
        "city": "深圳",
        "scale_text": "10000人以上",
        "tags": ["银行", "大模型", "财富管理"],
        "desc": "负责金融行业大模型方案。",
        "security_id": security_id,
        "lid": "L",
        "jd": "",
    }
    job.update(overrides)
    return job


_GOOD_JD = (
    "岗位职责：负责金融行业大模型方案，覆盖银行财富管理与私人银行。"
    "任职要求：有大模型项目落地经验，有1年以上软件开发经验。"
    "服务证券客户的数字化项目。"
)


class TestUnverifiedJobsStayUnpushed(unittest.TestCase):
    def setUp(self):
        self._match = match_engine.CFG
        self._daily = run_daily.CFG
        cfg = settings.load_config(None)
        match_engine.CFG = cfg
        run_daily.CFG = cfg

    def tearDown(self):
        match_engine.CFG = self._match
        run_daily.CFG = self._daily

    def _args(self, **overrides):
        values = dict(
            slot="12:30", dry_run=False, demo=False, keep_open=False,
            force=True, profile="", catch_up=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def _run(self, jobs, diag, fetch, db, tmp, send):
        class Lock:
            def acquire(self):
                return None

            def release(self):
                return None

        page = mock.Mock()
        page.latest_tab.url = "https://www.zhipin.com/web/geek/jobs?query=x"
        page.get_tabs.return_value = [page.latest_tab]

        with mock.patch.object(store, "DB_PATH", db), \
             mock.patch.object(collect.time, "sleep"), \
             mock.patch.object(collect, "_fetch_in_page", side_effect=fetch), \
             mock.patch.object(run_daily.collect, "chrome_session", return_value=Lock()), \
             mock.patch.object(run_daily.collect, "attach", return_value=page), \
             mock.patch.object(run_daily.collect, "close_browser"), \
             mock.patch.object(run_daily.collect, "active_page", return_value=None), \
             mock.patch.object(run_daily, "gather", return_value=(jobs, diag)), \
             mock.patch.object(run_daily.mailer, "send", side_effect=send), \
             mock.patch.object(run_daily.mailer, "send_alert", return_value="SENT:alert"), \
             mock.patch.dict(os.environ, {"JOB_LOG_DIR": tmp, "JOB_OUT_DIR": tmp}, clear=False):
            run_daily.run(self._args())

    def test_skips_pushed_jobs_and_holds_jobs_when_detail_stops(self):
        old = _boss_job("old", "百度", "金融数字化转型负责人", "sec-old")
        kept = _boss_job("kept", "华为云", "金融行业专家", "sec-ok")
        held = _boss_job("held", "阿里云", "财富科技业务专家", "sec-hold")
        preview = match_engine.score_job(dict(old))
        self.assertIsNone(preview["excluded"], preview)
        self.assertGreaterEqual(preview["score"], 50, preview)

        calls = []

        def fetch(_tab, path):
            calls.append(path)
            if "sec-ok" in path:
                return {"code": 0, "zpData": {"jobInfo": {"postDescription": _GOOD_JD}}}
            return {"code": 37, "message": "您的环境存在异常"}

        sent = {}

        def send(jobs, cfg, label, dry_run=False, notes=None):
            sent["jobs"] = list(jobs)
            sent["notes"] = list(notes or [])
            return "SENT:test@example.com"

        diag = {
            "boss": 3, "keywords": [], "blocked": [], "errors": [],
            "login": None, "verify": False, "circuit": False, "preflight_ok": True,
        }
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.db"
            with mock.patch.object(store, "DB_PATH", db):
                store.remember([old], run_tag="yesterday")
            self._run([old, kept, held], diag, fetch, db, tmp, send)
            rows = [
                json.loads(line)
                for line in (Path(tmp) / "daily.log").read_text(encoding="utf-8").splitlines()
                if '"mail"' in line
            ]
            with mock.patch.object(store, "DB_PATH", db):
                conn = store.get_conn()
                pushed_ids = {row[0] for row in conn.execute("SELECT job_id FROM pushed")}
                conn.close()

        self.assertTrue(calls)
        self.assertTrue(all("sec-old" not in path for path in calls), calls)
        self.assertIn("sec-ok", calls[0])
        self.assertEqual([job["job_id"] for job in sent["jobs"]], ["boss:kept"])
        self.assertTrue(any("没有拉到 JD" in note for note in sent["notes"]))
        html = mailer.render_html(
            sent["jobs"], match_engine.CFG, "午间 12:30", notes=sent["notes"],
        )
        footer = html.split("由岗位匹配系统自动生成", 1)[1]
        self.assertIn("没有拉到 JD", footer)
        self.assertNotIn("没有拉到 JD", html.split("由岗位匹配系统自动生成", 1)[0])
        self.assertIn("boss:old", pushed_ids)
        self.assertIn("boss:kept", pushed_ids)
        self.assertNotIn("boss:held", pushed_ids)
        self.assertEqual(rows[-1]["experience_unverified"], 1)

    def test_liepin_redirect_keeps_unverified_jobs_unpushed(self):
        job = {
            "source": "liepin",
            "raw_id": "1987464517",
            "job_id": "liepin:1987464517",
            "title": "金融行业专家",
            "company": "华为云",
            "salary_text": "60-90K·16薪",
            "city": "深圳",
            "scale_text": "10000人以上",
            "tags": ["银行", "大模型", "财富管理"],
            "desc": "负责金融行业大模型方案。",
            "jd": "",
            "url": "https://www.liepin.com/job/1987464517.shtml",
        }
        preview = match_engine.score_job(dict(job))
        self.assertIsNone(preview["excluded"], preview)
        self.assertGreaterEqual(preview["score"], 50, preview)

        def fetch_detail(_page, _job):
            raise run_daily.sources.collect_sites.SourceError(
                "liepin",
                "blocked",
                "猎聘岗位页被重定向到 wow.liepin.com，未尝试绕过",
            )

        sent = {}

        def send(jobs, cfg, label, dry_run=False, notes=None):
            sent["jobs"] = [item["job_id"] for item in jobs]
            sent["notes"] = list(notes or [])
            return "SENT:test@example.com"

        diag = {
            "boss": 0, "liepin": 1, "zhaopin": 0, "keywords": [], "blocked": [],
            "errors": [], "login": None, "verify": False, "circuit": False,
            "preflight_ok": True,
            "sources": {
                "boss": {"ok": True, "count": 0, "blocked": [], "errors": []},
                "liepin": {"ok": True, "count": 1, "blocked": [], "errors": []},
                "zhaopin": {"ok": False, "count": 0, "blocked": [], "errors": []},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.db"
            with mock.patch.object(run_daily.sources.collect_liepin, "fetch_detail", side_effect=fetch_detail), \
                 mock.patch.object(run_daily.sources.collect_sites, "polite_sleep"):
                self._run([job], diag, lambda *_args, **_kwargs: {"code": 0}, db, tmp, send)
            text = (Path(tmp) / "daily.log").read_text(encoding="utf-8")
            rows = [
                json.loads(line)
                for line in text.splitlines()
                if '"mail"' in line
            ]
            with mock.patch.object(store, "DB_PATH", db):
                conn = store.get_conn()
                pushed_ids = {row[0] for row in conn.execute("SELECT job_id FROM pushed")}
                conn.close()

        self.assertNotIn("liepin:1987464517", pushed_ids)
        self.assertEqual(sent.get("jobs") or [], [])
        self.assertEqual(rows[-1]["experience_unverified"], 1)
        other = (rows[-1].get("diag") or {}).get("experience_detail_other") or {}
        self.assertEqual((other.get("stopped") or {}).get("liepin"), "blocked")
        reason = ((other.get("by_source") or {}).get("liepin") or {}).get("reason") or ""
        self.assertIn("wow.liepin.com", reason)
        self.assertIn("wow.liepin.com", text)

    def test_cap_zero_still_pushes_jobs_without_a_detail_jd(self):
        job = _boss_job("list", "华为云", "金融行业专家", "sec-list")
        calls = []

        def fetch(_tab, path):
            calls.append(path)
            return {"code": 37, "message": "您的环境存在异常"}

        sent = {}

        def send(jobs, cfg, label, dry_run=False, notes=None):
            sent["jobs"] = [item["job_id"] for item in jobs]
            sent["notes"] = list(notes or [])
            return "SENT:test@example.com"

        diag = {
            "boss": 1, "keywords": [], "blocked": [], "errors": [],
            "login": None, "verify": False, "circuit": False, "preflight_ok": True,
        }
        search = run_daily.CFG["search"]
        previous = search["experience_detail_cap"]
        search["experience_detail_cap"] = 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "jobs.db"
                self._run([job], diag, fetch, db, tmp, send)
                text = (Path(tmp) / "daily.log").read_text(encoding="utf-8")
                with mock.patch.object(store, "DB_PATH", db):
                    conn = store.get_conn()
                    pushed_ids = {row[0] for row in conn.execute("SELECT job_id FROM pushed")}
                    conn.close()
        finally:
            search["experience_detail_cap"] = previous
        self.assertEqual(calls, [])
        self.assertEqual(sent["jobs"], ["boss:list"])
        self.assertFalse(any("没有拉到 JD" in note for note in sent["notes"]))
        self.assertIn("boss:list", pushed_ids)
        self.assertIn('"experience_unverified": 0', text)

    def test_demo_still_sends_fixtures_without_live_detail(self):
        sent = {}

        def send(jobs, cfg, label, dry_run=False, notes=None):
            sent["jobs"] = list(jobs)
            sent["notes"] = list(notes or [])
            return "SENT:dry"

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(run_daily.mailer, "send", side_effect=send), \
             mock.patch.dict(os.environ, {"JOB_LOG_DIR": tmp, "JOB_OUT_DIR": tmp}, clear=False):
            run_daily.run(self._args(demo=True, dry_run=True))
            text = (Path(tmp) / "daily.log").read_text(encoding="utf-8")
        self.assertTrue(sent["jobs"])
        self.assertTrue(any(job.get("jd_source") != "detail" for job in sent["jobs"]))
        self.assertFalse(any("没有拉到 JD" in note for note in sent["notes"]))
        self.assertIn('"experience_unverified": 0', text)


_ZHAOPIN_LOGIN_HTML = (
    "<!DOCTYPE html><html><head><title>智联招聘</title></head>"
    "<body>登录/注册 找工作 搜索职位</body></html>"
)
_LIEPIN_LOGIN_HTML = (
    "<!DOCTYPE html><html><head><title>猎聘</title></head>"
    "<body>登录/注册 扫码登录 找工作</body></html>"
)
_BOSS_LOGIN_HTML = (
    "<!DOCTYPE html><html><head><title>登录</title></head>"
    "<body>BOSS直聘APP扫码登录 验证码登录/注册 passport</body></html>"
)
_DETAIL_JD = "任职要求：有3年以上银行工作经验。负责金融行业大模型方案落地。"


class _OriginTab:
    """按当前文档源模拟页面内 fetch。相对路径只在 zhipin.com 上打到 BOSS。"""

    def __init__(self, url: str, *, html: str = "", login: bool = False, code: int = 0):
        self.url = url
        self.html = html
        self.login = login
        self.code = code
        self.gets: list[str] = []
        self.fetches: list[str] = []

    def get(self, url):
        self.gets.append(url)
        self.url = url

    def run_js(self, script):
        if self.login:
            return "BOSS直聘APP扫码登录"
        if collect.is_boss_origin(self.url):
            return "岗位列表" * 40
        return self.html or "登录/注册 找工作"

    def eles(self, selector, timeout=0.4):
        if collect.is_boss_origin(self.url) and "/web/geek/job" in (self.url or "") and not self.login:
            return [object()]
        return []

    def run_cdp(self, command, expression=None, awaitPromise=None, returnByValue=None, **kwargs):
        if command == "Network.getAllCookies":
            return {"cookies": []}
        path = ""
        if expression:
            self.fetches.append(expression)
        if not collect.is_boss_origin(self.url):
            text = self.html or _ZHAOPIN_LOGIN_HTML
        elif self.login:
            text = _BOSS_LOGIN_HTML
        elif self.code:
            text = json.dumps({"code": self.code, "message": "您的环境存在异常"})
        else:
            text = json.dumps({
                "code": 0,
                "zpData": {"jobInfo": {"postDescription": _DETAIL_JD}},
            })
        return {"result": {"value": json.dumps({"s": 200, "t": text})}}


class _OriginPage:
    def __init__(self, latest, extras=None):
        self.latest_tab = latest
        self._tabs = [latest, *(extras or [])]

    def get_tabs(self, title=None, url=None, tab_type="page", as_id=False):
        tabs = list(self._tabs)
        if url:
            tabs = [tab for tab in tabs if url in (tab.url or "")]
        return tabs


def _enrich_from_page(page, jobs=None):
    jobs = jobs or [{
        "security_id": "sec-1",
        "lid": "L",
        "jd": "",
        "title": "金融行业专家",
    }]
    stats = collect.enrich_job_descriptions(
        page,
        jobs,
        cap=5,
        daily_count=10,
        delay=(0, 0),
        threshold=50,
        rescore=lambda job: {"excluded": None, "score": 80},
        sleeper=lambda _seconds: None,
        uniform=lambda low, high: low,
        log=lambda _message: None,
    )
    return stats, jobs


class TestBossDetailTabOrigin(unittest.TestCase):
    def test_relative_fetch_on_zhaopin_tab_is_misread_as_boss_login(self):
        tab = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=%E9%87%91%E8%9E%8D",
            html=_ZHAOPIN_LOGIN_HTML,
        )
        with self.assertRaises(collect.BossLoginRequired) as raised:
            collect._fetch_in_page(tab, collect.detail_api_path("sec-1", "L"))
        self.assertIn("登录页", str(raised.exception))

    def test_enrich_fetches_jd_when_latest_tab_is_zhaopin(self):
        tab = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=%E9%87%91%E8%9E%8D",
            html=_ZHAOPIN_LOGIN_HTML,
        )
        page = _OriginPage(tab)

        def settle(target, url, **kwargs):
            target.get(url)
            return "ok"

        with mock.patch.object(collect, "_open_and_settle", side_effect=settle):
            stats, jobs = _enrich_from_page(page)
        self.assertEqual(stats["stopped"], "")
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(stats["filled"], 1)
        self.assertIn("银行", jobs[0]["jd"])
        self.assertTrue(collect.is_boss_origin(tab.url))
        self.assertTrue(tab.gets)
        self.assertIn("zhipin.com", tab.gets[0])

    def test_enrich_fetches_jd_when_latest_tab_is_liepin(self):
        tab = _OriginTab(
            "https://www.liepin.com/zhaopin/?key=%E6%B3%95%E5%8A%A1",
            html=_LIEPIN_LOGIN_HTML,
        )
        page = _OriginPage(tab)

        def settle(target, url, **kwargs):
            target.get(url)
            return "ok"

        with mock.patch.object(collect, "_open_and_settle", side_effect=settle):
            stats, jobs = _enrich_from_page(page)
        self.assertEqual(stats["filled"], 1)
        self.assertEqual(stats["stopped"], "")
        self.assertIn("银行", jobs[0]["jd"])
        self.assertTrue(collect.is_boss_origin(tab.url))

    def test_existing_boss_tab_is_reused_without_leaving_it(self):
        latest = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=x",
            html=_ZHAOPIN_LOGIN_HTML,
        )
        boss = _OriginTab("https://www.zhipin.com/web/geek/jobs?query=x")
        page = _OriginPage(latest, extras=[boss])
        with mock.patch.object(collect, "_open_and_settle") as settle:
            stats, jobs = _enrich_from_page(page)
        settle.assert_not_called()
        self.assertEqual(stats["filled"], 1)
        self.assertIn("银行", jobs[0]["jd"])
        self.assertEqual(latest.gets, [])
        self.assertTrue(boss.fetches)
        self.assertFalse(latest.fetches)

    def test_latest_boss_tab_does_not_navigate_again(self):
        tab = _OriginTab("https://www.zhipin.com/web/geek/jobs?query=x")
        page = _OriginPage(tab)
        with mock.patch.object(collect, "_open_and_settle") as settle:
            stats, jobs = _enrich_from_page(page)
        settle.assert_not_called()
        self.assertEqual(tab.gets, [])
        self.assertEqual(stats["filled"], 1)
        self.assertIn("银行", jobs[0]["jd"])

    def test_real_boss_login_html_still_stops_as_login(self):
        tab = _OriginTab(
            "https://www.zhipin.com/web/geek/jobs?query=x",
            login=True,
        )
        page = _OriginPage(tab)
        stats, jobs = _enrich_from_page(page)
        self.assertEqual(stats["stopped"], "login")
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(stats["filled"], 0)
        self.assertEqual(jobs[0].get("jd") or "", "")

    def test_real_boss_login_code_7_still_stops_as_login(self):
        tab = _OriginTab("https://www.zhipin.com/web/geek/jobs?query=x")

        def fetch(_tab, path):
            return {"code": 7, "message": "未登录"}

        jobs = [{"security_id": "sec-1", "lid": "L", "jd": "", "title": "金融行业专家"}]
        with mock.patch.object(collect, "_fetch_in_page", side_effect=fetch):
            stats = collect.enrich_job_descriptions(
                _OriginPage(tab),
                jobs,
                cap=5,
                daily_count=10,
                delay=(0, 0),
                threshold=50,
                rescore=lambda job: {"excluded": None, "score": 80},
                sleeper=lambda _seconds: None,
                uniform=lambda low, high: low,
                log=lambda _message: None,
            )
        self.assertEqual(stats["stopped"], "login")
        self.assertEqual(stats["filled"], 0)

    def test_restore_stops_on_boss_login_wall(self):
        tab = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=x",
            html=_ZHAOPIN_LOGIN_HTML,
        )

        def settle(target, url, **kwargs):
            target.get(url)
            target.url = "https://www.zhipin.com/web/user/?ka=header-login"
            target.login = True
            return "login"

        with mock.patch.object(collect.time, "sleep"), \
             mock.patch.object(collect, "_open_and_settle", side_effect=settle):
            stats, jobs = _enrich_from_page(_OriginPage(tab))
        self.assertEqual(stats["stopped"], "login")
        self.assertEqual(stats["filled"], 0)
        self.assertEqual(jobs[0].get("jd") or "", "")
        self.assertFalse(tab.fetches)

    def test_restore_stops_on_security_check_and_captcha(self):
        for state, url in (
            ("security", "https://www.zhipin.com/web/passport/zp/security.html?code=37"),
            ("verify", "https://www.zhipin.com/web/geek/jobs?query=x"),
        ):
            tab = _OriginTab(
                "https://www.liepin.com/zhaopin/?key=x",
                html=_LIEPIN_LOGIN_HTML,
            )

            def settle(target, dest, _state=state, _url=url, **kwargs):
                target.get(dest)
                target.url = _url
                return _state

            with mock.patch.object(collect, "_open_and_settle", side_effect=settle):
                stats, jobs = _enrich_from_page(_OriginPage(tab))
            self.assertEqual(stats["stopped"], "verify", state)
            self.assertEqual(stats["filled"], 0)
            self.assertEqual(jobs[0].get("jd") or "", "")
            self.assertFalse(tab.fetches)

    def test_detail_code_37_still_stops_without_retry(self):
        tab = _OriginTab("https://www.zhipin.com/web/geek/jobs?query=x", code=37)
        jobs = [
            {"security_id": "aaa", "lid": "L", "jd": "", "title": "甲"},
            {"security_id": "bbb", "lid": "L", "jd": "", "title": "乙"},
        ]
        stats, jobs = _enrich_from_page(_OriginPage(tab), jobs)
        self.assertEqual(stats["stopped"], "code=37")
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(jobs[1].get("jd") or "", "")

    def test_daily_enrichment_uses_boss_tab_after_zhaopin_collect(self):
        tab = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=x",
            html=_ZHAOPIN_LOGIN_HTML,
        )
        page = _OriginPage(tab)
        job = _boss_job("kept", "华为云", "金融行业专家", "sec-ok")
        diag = {
            "boss": 1, "keywords": [], "blocked": [], "errors": [],
            "login": None, "verify": False, "circuit": False, "preflight_ok": True,
        }

        def settle(target, url, **kwargs):
            target.get(url)
            return "ok"

        previous = match_engine.CFG
        match_engine.CFG = settings.load_config(None)
        run_daily.CFG = match_engine.CFG
        try:
            with mock.patch.object(collect, "_open_and_settle", side_effect=settle), \
                 mock.patch.object(run_daily.store, "filter_new", side_effect=lambda jobs: jobs):
                run_daily._enrich_descriptions(page, [job], diag)
        finally:
            match_engine.CFG = previous
            run_daily.CFG = previous
        detail = diag.get("experience_detail") or {}
        self.assertEqual(detail.get("stopped"), "")
        self.assertEqual(detail.get("filled"), 1)
        self.assertIn("银行", job.get("jd") or "")
        self.assertTrue(collect.is_boss_origin(tab.url))

    def test_legal_profile_enrichment_also_restores_the_boss_tab(self):
        tab = _OriginTab(
            "https://www.zhaopin.com/jobs/?jl=489&kw=x",
            html=_ZHAOPIN_LOGIN_HTML,
        )
        page = _OriginPage(tab)
        job = _boss_job(
            "legal", "招商银行", "法务总监", "sec-legal",
            salary_text="40-70K", city="深圳",
            tags=["法务", "银行"], desc="负责合同审查、诉讼与日常法务合规。",
        )
        diag = {
            "boss": 1, "keywords": [], "blocked": [], "errors": [],
            "login": None, "verify": False, "circuit": False, "preflight_ok": True,
        }

        def settle(target, url, **kwargs):
            target.get(url)
            return "ok"

        previous_match = match_engine.CFG
        previous_daily = run_daily.CFG
        match_engine.CFG = settings.load_config("legal")
        run_daily.CFG = match_engine.CFG
        try:
            preview = match_engine.score_job(dict(job))
            self.assertGreaterEqual(preview["score"], 60, preview)
            with mock.patch.object(collect, "_open_and_settle", side_effect=settle), \
                 mock.patch.object(run_daily.store, "filter_new", side_effect=lambda jobs: jobs):
                run_daily._enrich_descriptions(page, [job], diag)
        finally:
            match_engine.CFG = previous_match
            run_daily.CFG = previous_daily
        detail = diag.get("experience_detail") or {}
        self.assertEqual(detail.get("filled"), 1)
        self.assertEqual(detail.get("stopped"), "")
        self.assertIn("银行", job.get("jd") or "")
        self.assertTrue(collect.is_boss_origin(tab.url))


if __name__ == "__main__":
    unittest.main()
