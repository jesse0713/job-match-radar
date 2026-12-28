# -*- coding: utf-8 -*-
"""每日编排：BOSS / 猎聘 / 智联采集 → 简历匹配打分 → 去重 → 发邮件。

只做筛选，不做投递：脚本只读搜索列表和岗位字段，不会点「立即沟通」「投递简历」。

用法：
    python run_daily.py --slot 12:30            # 正常跑（会真发邮件）
    python run_daily.py --slot 12:30 --dry-run  # 不发信，写 .eml 预览
    python run_daily.py --demo --dry-run        # 用假数据验证链路
    python run_daily.py --slot 12:30 --keep-open  # 跑完不关自动化浏览器（排障用）
    python run_daily.py --slot 19:00 --catch-up   # 仅在今天环境 token 失败后补跑一次
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _cli_value(flag: str) -> str:
    """在 import 依赖之前先读 --profile。

    match_engine / store 都是在 import 阶段读配置和数据库路径的，
    所以画像必须在那之前确定。
    """
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg == flag and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith(flag + "="):
            return arg.split("=", 1)[1]
    return ""


import settings  # noqa: E402  （只依赖标准库，可以安全地先导入）

PROFILE = (_cli_value("--profile") or os.environ.get("JOB_PROFILE", "")).strip()
settings.apply_profile_env(PROFILE)

if __name__ == "__main__":
    # 赶在 import collect（会加载 DrissionPage）之前写「正在跑」标记。
    # 开机补跑时看门狗和日报同一秒启动；看门狗要能看见这个进程，
    # 而不是在依赖还没导入完时就按昨天的 last_ok 发告警。
    try:
        import run_state as _run_state

        _run_state.mark_run_started(
            _cli_value("--slot") or "pending",
            PROFILE or "default",
            phase="starting",
        )
    except Exception:
        pass

# 依赖缺失必须被自己捕获：collect 在 import 阶段就 raise SystemExit，
# 而计划任务用 pythonw 启动（没有控制台），异常只会变成 Task Scheduler 里的
# 退出码 1 —— 没有日志、没有告警邮件，看起来就像任务根本没跑。
# 2026-11-07..09 的「连续三天零邮件」就是这么来的。
_BOOT_ERROR: BaseException | None = None
try:
    import collect
    import experience
    import links
    import match_engine
    import mailer
    import sources
    import store

    CFG = match_engine.CFG
except BaseException as _exc:  # SystemExit 不是 Exception，必须抓 BaseException
    _BOOT_ERROR = _exc
    CFG = {}


def keywords_for_today() -> list[str]:
    kws = list(CFG["keywords"]["core"])
    extra = CFG["keywords"]["extra"]
    if extra:
        kws.append(extra[datetime.now().timetuple().tm_yday % len(extra)])
    return kws


def normalize(raw: dict) -> dict:
    job = dict(raw)
    job["job_id"] = store.make_job_id(
        job.get("source", ""), job.get("raw_id", ""), job.get("company", ""),
        job.get("title", ""), job.get("city", ""),
    )
    # 邮件里用官方 H5 页 + 手机网页 + APP 深链，不用桌面站链接
    links.apply(job, CFG.get("mail", {}).get("smartlink_base", ""))
    return job


def gather(page, slot: str = "12:30") -> tuple[list[dict], dict]:
    """从 BOSS、猎聘、智联采集。一源失败只停该源，其他来源继续。

    BOSS 仍先做预检：token 仍是 code=37 或校验页没完成就跳过 BOSS 关键词，
    不把当天 BOSS 关键词再打一遍。猎聘和智联不受这次预检影响。
    """
    search_cfg = CFG.get("search", {})
    jobs, diag = sources.collect_all(
        page,
        keywords_for_today(),
        search_cfg,
        log=lambda msg: log({"event": "collect", "slot": slot, "message": msg}),
    )
    uniq = [normalize(j) for j in jobs]
    diag["boss"] = len([j for j in uniq if j.get("source") == "boss"])
    diag["liepin"] = len([j for j in uniq if j.get("source") == "liepin"])
    diag["zhaopin"] = len([j for j in uniq if j.get("source") == "zhaopin"])
    return uniq, diag


DEMO_JOBS = [
    {"source": "boss", "raw_id": "bd152cb9de9131791HB43d6_EFtQ", "title": "金融行业专家",
     "company": "阿里云", "salary_text": "60-90K·16薪", "city": "北京·朝阳",
     "tags": ["银行", "保险", "大模型"], "desc": "金融行业业务与数字化",
     "scale_text": "10000人以上",
     "url": "https://www.zhipin.com/job_detail/bd152cb9de9131791HB43d6_EFtQ.html"},
    {"source": "boss", "raw_id": "a1b2c3d4e5f6g7h8i9j0k1", "title": "财富管理产品专家",
     "company": "蚂蚁集团", "salary_text": "50-80K·15薪", "city": "杭州",
     "tags": ["财富管理", "智能投顾", "AI"], "desc": "财富管理产品设计",
     "scale_text": "10000人以上",
     "url": "https://www.zhipin.com/job_detail/a1b2c3d4e5f6g7h8i9j0k1.html"},
    {"source": "boss", "raw_id": "z9y8x7w6v5u4t3s2r1q0p9", "title": "银行数字化转型咨询总监",
     "company": "埃森哲", "salary_text": "45-65K·14薪", "city": "上海",
     "tags": ["银行", "数字化转型", "咨询"], "desc": "银行数字化咨询",
     "scale_text": "10000人以上",
     "url": "https://www.zhipin.com/job_detail/z9y8x7w6v5u4t3s2r1q0p9.html"},
    {"source": "boss", "raw_id": "d4d4d4d4d4d4d4d4d4d4d4", "title": "理财经理",
     "company": "某财富管理有限公司", "salary_text": "15-30K", "city": "北京",
     "tags": [], "desc": "", "url": "https://www.zhipin.com/job_detail/d4d4d4d4d4d4d4d4d4d4d4.html"},
    {"source": "boss", "raw_id": "d5d5d5d5d5d5d5d5d5d5d5", "title": "保险代理人",
     "company": "中国人寿财产保险股份有限公司", "salary_text": "10-20K", "city": "北京",
     "tags": [], "desc": "", "url": "https://www.zhipin.com/job_detail/d5d5d5d5d5d5d5d5d5d5d5.html"},
]

# 法务合规画像的 demo 数据：用来单独验证该画像的打分链路
# （1 条对口、1 条城市不符、1 条律所、1 条层级过低、1 条薪资不达标）
DEMO_JOBS_LEGAL = [
    {"source": "boss", "raw_id": "lw0001aaaaaaaaaaaaaaaa", "title": "法务总监（消费金融）",
     "company": "马上消费金融股份有限公司", "salary_text": "35-55K·15薪", "city": "北京·朝阳",
     "tags": ["合规", "不良资产", "诉讼"], "desc": "消费金融",
     "scale_text": "1000-9999人",
     "url": "https://www.zhipin.com/job_detail/lw0001aaaaaaaaaaaaaaaa.html"},
    {"source": "boss", "raw_id": "lw0002aaaaaaaaaaaaaaaa", "title": "合规负责人",
     "company": "某支付科技有限公司", "salary_text": "30-45K·14薪", "city": "上海·浦东新区",
     "tags": ["反洗钱", "支付", "合规"], "desc": "第三方支付",
     "scale_text": "500-999人",
     "url": "https://www.zhipin.com/job_detail/lw0002aaaaaaaaaaaaaaaa.html"},
    {"source": "boss", "raw_id": "lw0003aaaaaaaaaaaaaaaa", "title": "法务经理",
     "company": "某某银行股份有限公司", "salary_text": "25-35K·13薪", "city": "广州",
     "tags": ["银行", "合规"], "desc": "银行",
     "url": "https://www.zhipin.com/job_detail/lw0003aaaaaaaaaaaaaaaa.html"},
    {"source": "boss", "raw_id": "lw0004aaaaaaaaaaaaaaaa", "title": "授薪律师（金融诉讼）",
     "company": "北京市某某律师事务所", "salary_text": "15-25K", "city": "北京",
     "tags": [], "desc": "", "url": "https://www.zhipin.com/job_detail/lw0004aaaaaaaaaaaaaaaa.html"},
    {"source": "boss", "raw_id": "lw0005aaaaaaaaaaaaaaaa", "title": "法务专员",
     "company": "某金融科技有限公司", "salary_text": "8-12K", "city": "北京",
     "tags": [], "desc": "", "url": "https://www.zhipin.com/job_detail/lw0005aaaaaaaaaaaaaaaa.html"},
]


def _log_dir() -> Path:
    return Path(os.environ.get("JOB_LOG_DIR", BASE / "logs"))


def log(payload: dict) -> None:
    d = _log_dir()
    d.mkdir(parents=True, exist_ok=True)
    with (d / "daily.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                            "profile": PROFILE or "default", **payload},
                           ensure_ascii=False) + "\n")


def _token_followup(diag: dict, catch_up: bool) -> str:
    """午间 token 失败时告诉收件人：晚间会再试一次，这次告警不是最后结果。"""
    if catch_up:
        return " 这已经是当天的晚间补跑，不会再自动重试。仍不行就运行 python login.py。"
    blocked = diag.get("blocked") or []
    codes = {str(b.get("code")) for b in blocked if isinstance(b, dict)}
    if diag.get("verify") or diag.get("circuit") or "37" in codes:
        return (
            " 若这是午间任务，晚间补跑会在至少一小时后再试一次，"
            "不会立刻连打。这封是告警，不算当天采集成功。"
        )
    return ""


def _source_failure_bits(diag: dict) -> list[str]:
    bits = []
    labels = getattr(sources, "SOURCE_LABELS", {
        "boss": "BOSS直聘", "liepin": "猎聘", "zhaopin": "智联招聘",
    })
    for name, sdiag in (diag.get("sources") or {}).items():
        if not isinstance(sdiag, dict):
            continue
        label = labels.get(name, name)
        if sdiag.get("login"):
            bits.append(f"{label}需要登录")
        elif sdiag.get("verify"):
            bits.append(f"{label}停在验证页")
        elif sdiag.get("circuit") or sdiag.get("blocked"):
            bits.append(f"{label}被风控拦住")
        elif sdiag.get("errors") and not sdiag.get("count"):
            bits.append(f"{label}失败：{(sdiag.get('errors') or ['未知原因'])[0]}")
    return bits


def _alert_message(diag: dict, *, catch_up: bool = False) -> str:
    last = collect.last_login_ok()
    suffix = f"（上次搜索成功：{last}）" if last else ""
    follow = _token_followup(diag, catch_up)
    extra = _source_failure_bits(diag)
    extra_s = (" 其他来源：" + "；".join(extra) + "。") if extra else ""

    if diag.get("login"):
        return (
            "BOSS 登录态已失效：搜索页被重定向到登录页，BOSS 本轮已立即停止，没有继续请求接口。"
            "请在电脑上运行 python login.py 扫码，完成后下一次运行会自动恢复" + suffix + "。"
            + extra_s
        )
    if diag.get("verify"):
        return (
            "BOSS 环境校验页（security.html，用于刷新 __zp_stoken__）没有自动完成，"
            "BOSS 本轮已停止。脚本只刷新了官方校验页并等待 cookie，没有自己计算 token。"
            "仍不行再运行 python login.py 打开窗口看一眼。这不是账号密码或扫码问题。"
            + follow + extra_s
        )
    if diag.get("circuit") or diag.get("blocked"):
        codes = sorted({str(b.get("code")) for b in diag.get("blocked") or []})
        code_s = "/".join(codes) or "35/37"
        return (
            f"BOSS 搜索接口触发风控（code={code_s}，环境/IP 异常），BOSS 本轮已按设计停住，"
            "没有继续硬打。这不是登录失效，不用扫码。"
            + follow + extra_s
        )
    if extra:
        return (
            "本次没有采集到岗位。" + extra_s
            + " 可以运行 python login.py --check 查看各来源状态。"
            "若某站停在验证页，请在专用 Chrome 窗口里自己完成官方验证，脚本不会绕过。"
        )
    return (
        "本次没有采集到岗位：可能是当天关键词无结果，或页面结构变化。"
        "可以先运行 python login.py --check 做一次体检。"
    )


def _notes(diag: dict, fresh: list[dict]) -> list[str]:
    notes: list[str] = []
    notes.extend(sources.notes_for(diag))
    if diag.get("login"):
        notes.append(
            "采集过程中 BOSS 登录态失效，BOSS 结果不完整。请运行 python login.py 扫码后重跑。"
        )
    if diag.get("verify"):
        notes.append(
            "BOSS 环境校验页（security.html）未自动完成，BOSS 结果不完整。"
            "先手动打开 BOSS 搜索页等它跳回，或运行 python login.py 看一眼。"
        )
    if diag.get("circuit"):
        notes.append(
            "本轮有多个关键词被 BOSS 风控跳过，BOSS 结果可能不完整；脚本已自动熔断，未做任何投递。"
        )
    elif diag.get("blocked"):
        notes.append(
            f"本轮有 {len(diag['blocked'])} 个关键词被 BOSS 风控跳过（code="
            + "/".join(sorted({str(b.get('code')) for b in diag['blocked']}))
            + "），BOSS 结果可能不完整。"
        )
    if diag.get("chrome_restarts"):
        notes.append(
            f"采集中途 Chrome 调试端口断开过 {diag['chrome_restarts']} 次，"
            "脚本已在持锁状态下重启并继续剩余关键词。若仍有关键词为 0，结果可能不完整。"
        )
    if diag.get("chrome_lost"):
        notes.append("Chrome 重启后仍不可用，本次关键词没有跑完。")
    if not notes and fresh:
        notes.append("已从 BOSS 直聘、猎聘、智联招聘筛选，未做任何投递或沟通动作。")
    return notes


def _drop_already_pushed(jobs: list[dict]) -> list[dict]:
    """详情预算只花在还没推送过的岗位上。没有 job_id 的夹具仍保留。"""
    identifiable = [job for job in jobs if job.get("job_id")]
    if not identifiable:
        return list(jobs)
    keep = {job["job_id"] for job in store.filter_new(identifiable)}
    return [job for job in jobs if not job.get("job_id") or job["job_id"] in keep]


def _jd_not_fetched(job: dict) -> bool:
    """详情预算开着、但这条岗位没有拉到 JD 正文。"""
    if str(job.get("jd_source") or "") == "detail":
        return False
    check = job.get("experience_check")
    coverage = ""
    if isinstance(check, dict):
        coverage = str(check.get("coverage") or "")
    if not coverage:
        coverage = experience.coverage_of(job)
    return coverage in {"list", "none"}


def _enrich_descriptions(page, jobs: list[dict], diag: dict) -> None:
    """搜索成功之后，只给过了分数线、且还没推送过的岗位补 JD 正文。

    列表接口的 desc 是行业名，不是任职要求。详情请求和关键词共用同一档停顿，
    并且在 code=35/36/37、掉登录、校验页未完成时直接停，不重试。
    搜索阶段已经出现过这些码，就完全不再打详情。
    """
    search_cfg = CFG.get("search") or {}
    cap = int(search_cfg.get("experience_detail_cap") or 0)
    delay = tuple(search_cfg.get("keyword_delay_seconds") or (3.5, 7.0))
    if cap <= 0 or not jobs or page is None:
        diag["experience_detail"] = {
            "cap": cap,
            "fetched": 0,
            "filled": 0,
            "stopped": "" if cap > 0 else "collect_stopped",
            "passed": 0,
        }
        return
    threshold = float(CFG["scoring"]["min_score_to_push"])
    qualifying = []
    for job in jobs:
        result = match_engine.score_job(job)
        job.update(result)
        if not result.get("excluded") and float(result.get("score") or 0) >= threshold:
            qualifying.append(job)
    qualifying = _drop_already_pushed(qualifying)
    qualifying.sort(key=lambda item: -float(item.get("score") or 0))
    boss_jobs = [job for job in qualifying if (job.get("source") or "boss") == "boss"]
    if collect.detail_enrich_allowed(diag):
        diag["experience_detail"] = collect.enrich_job_descriptions(
            page,
            boss_jobs,
            cap=cap,
            daily_count=int(search_cfg.get("daily_count") or 10),
            delay=delay,
            threshold=threshold,
            rescore=match_engine.score_job,
            log=log,
        )
    else:
        diag["experience_detail"] = {
            "cap": cap,
            "fetched": 0,
            "filled": 0,
            "stopped": "collect_stopped",
            "passed": 0,
        }
    other_jobs = [job for job in qualifying if job.get("source") in ("liepin", "zhaopin")]
    skip_sources = {}
    liepin_diag = (diag.get("sources") or {}).get("liepin") or {}
    if liepin_diag.get("blocked"):
        skip_sources["liepin"] = "blocked"
    diag["experience_detail_other"] = sources.enrich_details(
        page,
        other_jobs,
        cap=cap,
        delay=delay,
        log=lambda msg: log({"event": "enrich", "message": msg}),
        skip_sources=skip_sources,
    )


def _phase(phase: str, **extra) -> None:
    """更新看门狗读的运行标记。标记写失败不能影响采集。"""
    try:
        import run_state

        run_state.update_run(phase=phase, **extra)
    except Exception:
        pass


def run(args) -> None:
    page = None
    lock = None
    locked = False
    # 时段标签按小时判断，避免改时间后（如 12:30）被误标成"晚间"
    hour = int(args.slot.split(":")[0])
    label = "午间" if hour < 15 else "晚间"
    run_label = f"{label} {args.slot}"

    # 只在工作日跑：计划任务本身已经是周一到周五，但 Windows 的
    # StartWhenAvailable 会把「周五没跑成」的那次补到周六开机时执行，
    # 所以代码里再挡一道（--force 可手动绕过）。
    search_cfg = CFG.get("search", {}) if CFG else {}
    if (not args.demo and not args.force
            and search_cfg.get("weekdays_only", True)
            and datetime.now().weekday() >= 5):
        log({"slot": args.slot, "collected": 0, "scored_pass": 0, "fresh": 0,
             "mail": "SKIP:weekend", "diag": {"reason": "周末不推送"}, "ok": False})
        return

    catch_up = bool(getattr(args, "catch_up", False))
    if catch_up and not args.demo:
        # 晚间任务每天都会被拉起。只有午间确实因环境 token 失败，才再采一次。
        # 成功、SKIP:no-new、掉登录、刚失败不到一小时、今天已经补跑过：直接退出。
        import watchdog

        entries = watchdog._read_entries(_log_dir() / "daily.log")
        marker = None
        try:
            import run_state

            marker = run_state.read_run_marker()
        except Exception:
            marker = None
        should, reason = watchdog.catchup_decision(
            entries, now=datetime.now(), marker=marker, own_pid=os.getpid(),
        )
        if not should:
            log({
                "slot": args.slot, "collected": 0, "scored_pass": 0, "fresh": 0,
                "mail": "SKIP:catchup-not-needed", "reason": reason, "ok": False,
                "diag": {"reason": reason},
            })
            try:
                print(f"SKIP catch-up: {reason}")
            except Exception:
                pass
            return
        log({"event": "catchup", "slot": args.slot, "reason": reason})

    log({"event": "start", "slot": args.slot, "catchup": catch_up})
    _phase("starting", slot=args.slot)

    try:
        if args.demo:
            demo = DEMO_JOBS_LEGAL if PROFILE == "legal" else DEMO_JOBS
            raw_jobs = [normalize(j) for j in demo]
            diag = {"boss": 0, "liepin": 0, "zhaopin": 0, "keywords": [], "blocked": [],
                    "errors": [], "login": None, "verify": False, "circuit": False, "demo": True}
        else:
            # 两份画像共用 9333。先等到另一份放开，再附着；前任若已关闭 Chrome，
            # attach → ensure_browser 会在这把锁下面自己再拉起一个。
            lock = collect.chrome_session()
            _phase("waiting-chrome", slot=args.slot)
            try:
                lock.acquire()
            except collect.ChromeLockTimeout as e:
                log({"fatal_stage": "chrome_lock", "slot": args.slot, "error": str(e)})
                try:
                    mailer.send_alert(
                        "另一个画像正在占用共享 Chrome（端口 9333），本轮等待跨进程锁超时："
                        + str(e)
                        + "。本进程没有启动或关闭浏览器。请查看 logs/chrome_lock.log。"
                        "若这是开机补跑、两份日报挤在同一秒，多半是计划任务的最长运行时间太短，"
                        "把先跑的那份杀掉了；在项目目录重新执行 install_task.ps1。",
                        CFG, run_label, dry_run=args.dry_run,
                    )
                except Exception as mail_exc:
                    log({"fatal_mail": str(mail_exc), "slot": args.slot})
                raise
            locked = True
            _phase("collecting", slot=args.slot)
            try:
                page = collect.attach()
            except Exception as e:
                # 启动阶段失败也必须告警：12:30 那次就是静默崩在这里，用户没收到任何邮件
                log({"fatal_stage": "attach", "slot": args.slot, "error": str(e)})
                try:
                    mailer.send_alert(
                        "本轮任务在启动阶段失败：无法连接自动化 Chrome（"
                        + str(e) + "）。脚本已拿到 9333 的跨进程锁并自动重试，仍失败。"
                        "通常是调试端点未就绪。请运行 python login.py --check 体检；"
                        "仍不行就关掉所有自动化 Chrome 窗口后重跑。",
                        CFG, run_label, dry_run=args.dry_run,
                    )
                except Exception as mail_exc:
                    log({"fatal_mail": str(mail_exc), "slot": args.slot})
                raise
            raw_jobs, diag = gather(page, args.slot)
            # 采集中途若重启过 Chrome，收尾要关的是新页面，不是一开始那个已断开的对象
            latest = collect.active_page()
            if latest is not None:
                page = latest

        _phase("mailing", slot=args.slot)
        if not args.demo:
            _enrich_descriptions(page, raw_jobs, diag)
        scored = match_engine.rank(raw_jobs)
        experience_dropped = match_engine.count_experience_drops(raw_jobs)
        limit = CFG["search"]["daily_count"]
        cap = int(search_cfg.get("experience_detail_cap") or 0)
        experience_unverified = 0
        # demo 只用假数据验证链路，不应被生产去重库挡掉，也不做详情校验。
        if args.demo or cap <= 0:
            fresh = scored[:limit] if args.demo else store.filter_new(scored)[:limit]
        else:
            verified = []
            for job in store.filter_new(scored):
                if _jd_not_fetched(job):
                    experience_unverified += 1
                    continue
                verified.append(job)
            fresh = verified[:limit]

        # 一条都没采到时，发告警邮件而不是空列表；
        # 采集正常、但当天没有新岗位时默认不发信（只记 SKIP），避免空邮件刷屏。
        skip_empty = bool(search_cfg.get("skip_when_no_new", True))
        if not raw_jobs and not args.demo:
            result = mailer.send_alert(
                _alert_message(diag, catch_up=catch_up), CFG, run_label,
                dry_run=args.dry_run,
            )
        elif skip_empty and not fresh:
            result = "SKIP:no-new"
        else:
            notes = _notes(diag, fresh)
            if experience_dropped:
                notes.append(
                    f"另有 {experience_dropped} 条分数已过线的岗位，因硬性经验要求与简历不符，没有写入这封。"
                )
            detail = diag.get("experience_detail") or {}
            stopped = str(detail.get("stopped") or "")
            if experience_unverified:
                notes.append(
                    f"另有 {experience_unverified} 条分数已过线的新岗位，因为没有拉到 JD 正文，"
                    "这次没有放进邮件，也没有记成已推送，下次运行会再试。"
                )
            elif cap <= 0 and stopped and stopped not in {"collect_stopped", "no-page"}:
                notes.append(
                    "部分岗位没有继续拉 JD 正文（详情接口返回风控或登录校验，已停止，没有重试）。"
                    "这些岗位只按列表字段核对了经验。"
                )
            result = mailer.send(fresh, CFG, run_label, dry_run=args.dry_run, notes=notes)

        if not args.dry_run and result.startswith("SENT") and fresh:
            store.remember(fresh, run_tag=f"{datetime.now():%Y-%m-%d} {args.slot}")

        import watchdog

        payload = {
            "slot": args.slot, "collected": len(raw_jobs), "scored_pass": len(scored),
            "fresh": len(fresh), "experience_dropped": experience_dropped,
            "experience_unverified": experience_unverified,
            "mail": result, "diag": diag,
            "top": [{"t": j["title"], "c": j["company"], "s": j["score"]} for j in fresh[:10]],
        }
        # 补跑标记只写在真正发出去的那一轮上。dry-run 不占用当天唯一的补跑机会。
        if catch_up and not args.dry_run:
            payload["catchup"] = True
        payload["ok"] = watchdog.row_is_success(payload, honor_flag=False)
        log(payload)
        try:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        except Exception:
            pass  # pythonw 下 sys.stdout 为 None，忽略即可
    finally:
        # 先关浏览器，再放锁。顺序反了的话，另一个画像会连上正要退出的 Chrome。
        # 关浏览器若抛错，锁也必须放开，否则另一份画像会一直等到超时。
        try:
            if page is not None and not args.keep_open:
                collect.close_browser(page)
            elif page is not None and args.keep_open:
                log({"event": "keep-open", "slot": args.slot,
                     "note": "浏览器保留；跨进程锁释放后另一个画像可以接着用 9333"})
        finally:
            if locked and lock is not None:
                lock.release()


def _report_boot_failure(exc: BaseException, slot: str, dry_run: bool = False) -> None:
    """启动阶段依赖缺失：写日志 + 发告警，别再静默失败。"""
    log({"fatal_stage": "import", "slot": slot, "error": str(exc), "python": sys.executable})
    text = (
        "本轮在启动阶段就失败了：采集依赖没有导入成功，所以没有采集、也没有发信。\n\n"
        f"解释器：{sys.executable}\n"
        f"错误：{exc}\n\n"
        "最常见原因：DSH 桌面端升级时重建了它自己的 Python 运行时，把之前 pip 装进去的 "
        "DrissionPage 覆盖掉了，而计划任务恰好指向那个解释器。这种失败在 pythonw 下完全静默"
        "（没有控制台、没有日志），只能靠这封邮件发现。\n\n"
        "修复：在项目目录运行\n"
        "  powershell -ExecutionPolicy Bypass -File .\\install_task.ps1\n"
        "它会把任务重指到一个真的能 import DrissionPage 的解释器；"
        "然后 python login.py --check 看登录态，再 python run_daily.py --slot 12:30 手动补跑。"
    )
    try:
        try:
            cfg = CFG or settings.load_config()
        except BaseException:
            # 连画像配置都读不出来（比如 --profile 名字写错），退回基础配置发告警，
            # 至少让「任务挂了」这件事从邮箱里看得见。
            cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))
        import mailer as _mailer

        _mailer.send_alert(text, cfg, f"{slot} 启动失败", dry_run=dry_run)
    except Exception as mail_exc:
        log({"fatal_mail": str(mail_exc), "slot": slot})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", default="11:30")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--keep-open", action="store_true",
                    help="跑完不关闭自动化浏览器（排障用）")
    ap.add_argument("--force", action="store_true",
                    help="周末也强制跑一次（默认周末直接跳过）")
    ap.add_argument("--catch-up", action="store_true",
                    help="晚间补跑：仅当今天的采集因 BOSS 环境 token / 熔断 / 校验页失败时才再采一次")
    ap.add_argument("--profile", default=PROFILE,
                    help="求职画像名（profiles/<name>/config.json），不传则用基础 config.json")
    args = ap.parse_args()

    if _BOOT_ERROR is not None:
        _report_boot_failure(_BOOT_ERROR, args.slot, args.dry_run)
        raise SystemExit(2)

    try:
        run(args)
    except Exception as e:
        import traceback

        log({"fatal": str(e), "trace": traceback.format_exc()[-1500:], "slot": args.slot})
        raise


if __name__ == "__main__":
    try:
        main()
    finally:
        try:
            import run_state as _run_state

            _run_state.clear_run_marker()
        except Exception:
            pass
