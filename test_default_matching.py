# -*- coding: utf-8 -*-
"""默认画像改到业务侧 / 行业专家后的匹配回归。不启动浏览器。"""
from __future__ import annotations

import unittest

import match_engine
import settings


def _use(profile: str | None):
    match_engine.CFG = settings.load_config(profile)


def _job(title: str, company: str = "华为云", **overrides) -> dict:
    job = {
        "title": title,
        "company": company,
        "salary_text": "60-90K·16薪",
        "city": "深圳",
        "scale_text": "10000人以上",
        "tags": ["银行", "财富管理", "金融"],
        "desc": "负责金融行业业务与数字化。",
    }
    job.update(overrides)
    return job


def _pushed(job: dict) -> bool:
    result = match_engine.score_job(dict(job))
    floor = match_engine.CFG["scoring"]["min_score_to_push"]
    return (not result["excluded"]) and result["score"] >= floor


class TestDefaultBusinessMatching(unittest.TestCase):
    def setUp(self):
        self._orig = match_engine.CFG
        _use(None)

    def tearDown(self):
        match_engine.CFG = self._orig

    def test_required_titles_are_excluded_or_kept(self):
        excluded = {
            "金融行业解决方案架构师（北京上海）": "架构",
            "AI售前解决方案专家（金融-深圳）": "售前",
            "金融科技-Agent增长产品经理": "增长",
            "金融行业AI评测专家【外企线上作业】": "评测",
        }
        for title, needle in excluded.items():
            result = match_engine.score_job(_job(title, company="腾讯"))
            self.assertTrue(result["excluded"], (title, result))
            self.assertIn(needle, result["excluded"], (title, result))
            self.assertFalse(_pushed(_job(title, company="腾讯")), title)

        kept = (
            "金融行业专家",
            "金融数字化转型咨询师",
            "财富科技业务专家",
        )
        for title in kept:
            result = match_engine.score_job(_job(title, company="阿里云"))
            self.assertIsNone(result["excluded"], (title, result))
            self.assertGreaterEqual(result["score"], 50, (title, result))
            self.assertTrue(_pushed(_job(title, company="阿里云")), title)

    def test_held_solution_does_not_admit_solution_architect_title(self):
        held = {item["id"] for item in match_engine.CFG["experience"]["held"]}
        self.assertIn("solution", held)
        self.assertIn("business_architect", held)
        self.assertNotIn("solution_architect", held)
        job = _job(
            "解决方案架构师",
            desc="任职要求：有解决方案经验，有业务架构经验。负责金融行业方案。",
        )
        result = match_engine.score_job(job)
        self.assertTrue(result["excluded"], result)
        self.assertFalse(_pushed(job))

    def test_named_wealth_fintech_pm_is_not_hard_excluded(self):
        job = _job("金融科技产品经理（保险方向）", company="北京万联易达科技集团")
        self.assertIsNone(match_engine.hard_exclude(job))
        growth = _job("金融科技-Agent增长产品经理", company="腾讯")
        self.assertIsNotNone(match_engine.hard_exclude(growth))

    def test_product_policy_flag_can_drop_named_finance_pm(self):
        job = _job("金融科技产品经理（保险方向）", company="北京万联易达科技集团")
        self.assertIsNone(match_engine.hard_exclude(job))
        match_engine.CFG["product_policy"]["keep_named_finance_pm"] = False
        self.assertIsNotNone(match_engine.hard_exclude(job))

    def test_hourly_pay_is_excluded(self):
        job = _job("AI金融产品经理", company="同花顺", salary_text="200-250元/天")
        reason = match_engine.hard_exclude(job) or ""
        self.assertIn("元/天", reason)

    def test_architecture_and_presales_no_longer_add_role_points(self):
        families = match_engine.CFG["role_families"]
        titles = [t for spec in families.values() for t in spec["titles"]]
        for banned in ("解决方案架构师", "售前", "方案架构", "技术顾问", "架构师"):
            self.assertNotIn(banned, titles)
        self.assertGreaterEqual(families["industry_expert"]["weight"], families["product"]["weight"])
        self.assertGreaterEqual(families["wealth_digital"]["weight"], families["product"]["weight"])
        self.assertLessEqual(families["product"]["weight"], 0.4)
        self.assertNotIn("金融售前", match_engine.CFG["keywords"]["core"] + match_engine.CFG["keywords"]["extra"])


class TestLegalProfileMatchingUnchanged(unittest.TestCase):
    """法务画像匹配结果钉死：默认画像改规则后，这些分数和排除结论不能变。"""

    SNAPSHOT = {
        "on_point": (78.8, None),
        "hardware": (51.2, None),
        "huawei": (53.3, None),
        "used_car": (36.8, None),
        "generic": (14.8, None),
        "fund": (80.8, None),
        "aml": (78.0, None),
        "fintech_aml": (90.8, None),
        "bank_gc": (66.0, None),
        "architect": (80.0, None),
        "presales": (76.0, None),
        "hourly": (27.8, None),
    }

    JOBS = {
        "on_point": {
            "title": "法务总监（消费金融）", "company": "马上消费金融股份有限公司",
            "salary_text": "35-55K", "city": "北京·朝阳", "tags": ["不良资产", "合规"],
        },
        "hardware": {
            "title": "集团法务总监", "company": "某硬件科技有限公司",
            "salary_text": "40-60K", "city": "深圳", "tags": ["法务", "合规", "合同"],
            "desc": "负责集团合同审查、诉讼仲裁与争议解决，管理外聘法律顾问，建设合规与内控体系，对接监管要求，并负责数据合规与个人信息保护。",
            "industry": "计算机硬件",
        },
        "huawei": {
            "title": "集团法务总监", "company": "华为",
            "salary_text": "50-80K", "city": "深圳", "tags": ["法务", "合规", "合同"],
            "desc": "负责集团合同审查、诉讼仲裁与争议解决，管理外聘法律顾问，建设合规与内控体系，对接监管要求，并负责数据合规与个人信息保护。",
            "industry": "计算机硬件",
        },
        "used_car": {
            "title": "二手车法务BP", "company": "懂车帝",
            "salary_text": "30-50K", "city": "北京", "tags": ["法务", "汽车金融", "合规"],
            "desc": "负责二手车业务合同、诉讼与日常法务，支持汽车金融和消费金融合作。",
            "industry": "互联网",
        },
        "generic": {
            "title": "法务岗", "company": "某科技有限公司",
            "salary_text": "30-50K", "city": "北京", "tags": ["法务", "合同", "合规"],
            "desc": "负责合同审查、法律事务与争议解决",
        },
        "fund": {
            "title": "私募合规总监", "company": "某某私募基金管理有限公司",
            "salary_text": "40-70K", "city": "上海", "tags": ["私募", "合规"],
            "desc": "负责私募基金合规管理、投资者适当性与监管报送",
        },
        "aml": {
            "title": "反洗钱与制裁合规总监", "company": "招商银行",
            "salary_text": "40-70K", "city": "深圳", "tags": ["反洗钱", "制裁"],
            "desc": "负责反洗钱、制裁合规与投资者适当性",
        },
        "fintech_aml": {
            "title": "反洗钱合规负责人", "company": "度小满",
            "salary_text": "40-65K", "city": "北京", "tags": ["反洗钱", "支付"],
            "desc": "金融科技反洗钱与制裁名单筛查",
        },
        "bank_gc": {
            "title": "法务总监", "company": "招商银行",
            "salary_text": "40-70K", "city": "深圳", "tags": ["法务"],
            "desc": "负责合同审查、诉讼与日常法务合规",
        },
        "architect": {
            "title": "金融解决方案架构师", "company": "华为云",
            "salary_text": "60-90K", "city": "深圳", "tags": ["银行", "大模型"],
            "desc": "金融行业大模型",
        },
        "presales": {
            "title": "金融售前解决方案专家", "company": "华为云",
            "salary_text": "60-90K", "city": "深圳",
        },
        "hourly": {
            "title": "法务顾问", "company": "某消费金融公司",
            "salary_text": "200-250元/天", "city": "北京",
        },
    }

    def setUp(self):
        self._orig = match_engine.CFG
        _use("legal")

    def tearDown(self):
        match_engine.CFG = self._orig

    def test_legal_role_families_do_not_pick_up_new_default_families(self):
        families = set(match_engine.CFG["role_families"])
        self.assertIn("legal_head", families)
        self.assertIn("solution", families)
        self.assertNotIn("industry_expert", families)
        self.assertNotIn("wealth_digital", families)
        self.assertEqual(match_engine.CFG["role_families"]["product"]["weight"], 0.6)
        self.assertEqual(match_engine.CFG["keywords"]["core"][0], "法务总监")
        self.assertEqual(match_engine.CFG["search"]["min_salary_k"], 35)
        self.assertEqual(match_engine.CFG["scoring"]["min_score_to_push"], 60)

    def test_legal_scores_and_exclusions_match_pre_change_snapshot(self):
        for name, job in self.JOBS.items():
            result = match_engine.score_job(dict(job))
            score, excluded = self.SNAPSHOT[name]
            self.assertEqual(result["excluded"], excluded, (name, result))
            self.assertEqual(result["score"], score, (name, result))
            self.assertIsNone(match_engine.hard_exclude(dict(job)), name)


if __name__ == "__main__":
    unittest.main()
