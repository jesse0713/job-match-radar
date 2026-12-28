# -*- coding: utf-8 -*-
"""登录态体检 / 重新登录。默认处理 BOSS；猎聘、智联用同一套专用 Chrome 配置。

采集脚本报「0 条 / 登录态失效」时先跑这个：

    python login.py --check     # 只体检：不动窗口、不扫码、不打接口
    python login.py             # BOSS 需要时把窗口抬到眼前，等你扫码
    python login.py --source liepin
    python login.py --source zhaopin
    python login.py --source all
    python login.py --keep-open
    python login.py --timeout 600

判定逻辑：打开一次真实搜索页，看它是正常出岗位、被重定向到登录页，
还是卡在安全验证。掉登录或验证页时不会继续打接口，也不会绕过验证。

登录态存在 chrome-profile/（等同账号凭据，别外发、别提交）。
脚本不保存、不填写任何账号密码。

和日报共用 9333。扫码或体检期间会持有同一把跨进程锁。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import collect
import collect_liepin
import collect_sites
import collect_zhaopin

STATE_CN = {
    "ok": "已登录，搜索正常",
    "login": "需要登录",
    "security": "环境校验中（__zp_stoken__ 刷新）",
    "verify": "卡在安全验证",
    "blocked": "被重定向拦截",
    "blank": "页面白屏未渲染",
    "err": "页面异常",
    "error": "页面异常",
}


def bring_onscreen(page) -> None:
    """窗口挪回主屏并置前，避免用户找不到二维码。"""
    for action in (
        lambda: page.set.window.normal(),
        lambda: page.set.window.location(80, 40),
        lambda: page.set.window.size(1400, 920),
    ):
        try:
            action()
        except Exception:
            pass
    try:
        page.latest_tab.run_cdp("Page.bringToFront")
    except Exception:
        pass


def _shot(tab, name: str = "login_qr") -> str:
    """把当前窗口截图存到 outbox/，窗口被挡住时也能看到二维码。"""
    try:
        out = collect.BASE / "outbox"
        out.mkdir(exist_ok=True)
        path = tab.get_screenshot(path=str(out), name=name)
        return str(path or "")
    except Exception:
        return ""


def check_boss(page) -> tuple[int, dict]:
    st = collect.login_state(page)
    print(f"BOSS：{STATE_CN.get(st['state'], st['state'])}")
    print(f"  当前页面：{st.get('url', '')}")
    print(f"  岗位卡片：{st.get('cards', 0)} 张")
    last = collect.last_login_ok()
    if last:
        print(f"  上次搜索成功：{last}")

    ok = st["state"] == "ok"
    if ok:
        try:
            jobs = collect.search(page, collect.PROBE_KEYWORD)
            print(f"  接口校验：{len(jobs)} 条（关键词「{collect.PROBE_KEYWORD}」）")
        except collect.BossLoginRequired as e:
            ok = False
            print(f"  接口校验失败：登录态失效（{e}）")
        except collect.BossBlocked as e:
            print(f"  接口校验：能登录，但搜索被风控挡了（code={e.code} {e.message}）。")
            print("  这不是扫码问题；等 30–60 分钟或换网络出口再跑，脚本会自动退避。")
        except collect.BossVerifyRequired as e:
            ok = False
            print(f"  接口校验失败：环境校验 / 安全验证未完成（{e}）")

    print("\n" + json.dumps(st, ensure_ascii=False, indent=2))
    if st["state"] == "security":
        print("\nBOSS 正在刷新 __zp_stoken__（环境校验页）。等 1–2 分钟再跑 --check；"
              "这不是掉登录，不需要扫码。")
        return 3, st
    if st["state"] == "verify":
        print("\n当前卡在安全验证，请在已打开的窗口里完成滑块后再跑 --check。")
        return 3, st
    if not ok:
        print("\n处理：运行 python login.py 扫码；若显示「安全验证」，在弹出的窗口里拖一下滑块。")
        return 2, st
    return 0, st


def _print_site_probe(info: dict, login_hint: str) -> int:
    label = {"liepin": "猎聘", "zhaopin": "智联招聘"}.get(info.get("source"), info.get("source"))
    state = info.get("state")
    print(f"{label}：{STATE_CN.get(state, state)}")
    print(f"  当前页面：{info.get('url', '')}")
    print(f"  岗位：{info.get('count', 0)} 条")
    if info.get("detail"):
        print(f"  说明：{info['detail']}")
    if info.get("salary_hidden"):
        print("  列表未显示薪资：如需完整薪资，请在专用 Chrome 里登录该站后再跑。")
    if state == "ok":
        print(f"  {login_hint}")
        return 0
    if state == "verify":
        print("  页面停在官方验证页。请在窗口里自己完成验证，脚本不会绕过。")
        return 3
    if state == "blocked":
        print("  页面被重定向到拦截页。脚本不会绕过，也不会继续请求该来源。")
        return 3
    if state == "login":
        print(f"  需要登录。运行 python login.py --source {info.get('source')}，"
              "在专用 Chrome 里登录即可，不要把密码写进配置。")
        return 2
    return 1


def check_liepin(page) -> int:
    collect_sites.polite_sleep((1.0, 1.5))
    info = collect_liepin.probe(page)
    return _print_site_probe(
        info,
        "搜索页已能列出岗位。若之后改成必须登录，用同一专用 Chrome 登录即可。",
    )


def check_zhaopin(page) -> int:
    collect_sites.polite_sleep((1.0, 1.5))
    info = collect_zhaopin.probe(page)
    return _print_site_probe(
        info,
        "搜索页已能列出岗位。若薪资被隐藏或跳到登录页，在专用 Chrome 里登录智联。",
    )


def check(page, source: str = "all") -> int:
    codes = []
    if source in ("all", "boss", ""):
        code, _st = check_boss(page)
        codes.append(code)
    if source in ("all", "liepin"):
        codes.append(check_liepin(page))
    if source in ("all", "zhaopin"):
        codes.append(check_zhaopin(page))
    if any(c == 2 for c in codes):
        return 2
    if any(c == 3 for c in codes):
        return 3
    if any(c not in (0, None) for c in codes):
        return 1
    return 0


def relogin_boss(page, timeout: int, keep_open: bool) -> int:
    # 已经登录就别再弹二维码：先做一次只读体检
    st = collect.login_state(page)
    if st["state"] == "ok":
        print("BOSS 登录态正常，不需要扫码。")
        print(f"  当前页面：{st.get('url', '')}")
        try:
            jobs = collect.search(page, collect.PROBE_KEYWORD)
            print(f"  搜索校验：{len(jobs)} 条")
        except collect.BossBlocked as e:
            print(f"  搜索接口暂时风控（code={e.code} {e.message}），登录本身没问题；"
                  "脚本会自动退避，稍后再跑即可。")
            if not keep_open:
                collect.close_browser(page)
                print("窗口已正常关闭。")
            return 0
        except (collect.BossLoginRequired, collect.BossVerifyRequired) as e:
            print(f"  搜索校验未通过：{e}，继续走扫码流程。")
        else:
            collect.mark_login_ok()
            if not keep_open:
                collect.close_browser(page)
                print("窗口已正常关闭。")
            return 0

    if st["state"] == "security":
        print("\nBOSS 正在刷新 __zp_stoken__（环境校验页），先等 1–2 分钟再跑 python login.py；"
              "这不是掉登录。")
        if not keep_open:
            collect.close_browser(page)
        return 3
    if st["state"] == "verify":
        print("\n当前卡在安全验证，请在已打开的窗口里完成滑块后再跑 python login.py --check。")
        return 3

    tab = page.latest_tab
    tab.get(collect.BOSS_LOGIN_URL)
    time.sleep(2.5)

    print("\n请在弹出的 Chrome 窗口里用 BOSS APP 扫码登录。")
    print("  · 扫码后不用管这个窗口，检测到登录成功会自动保存并关闭。")
    print("  · 如果出现滑块 / 验证码，直接在窗口里完成即可。")
    shot = _shot(tab)
    if shot:
        print(f"  · 二维码截图：{shot}")

    deadline = time.time() + timeout
    last_beat = 0.0
    verified = False
    jobs: list[dict] = []

    while time.time() < deadline:
        time.sleep(3)
        try:
            url = tab.url or ""
        except Exception:
            continue

        # BOSS 每天会刷新 __zp_stoken__：搜索页会先跳到 security.html，
        # 脚本算出新 token 再跳回。先等它自己完成，不要当成掉登录。
        if "security.html" in url:
            if time.time() - last_beat > 20:
                print(f"[{time.strftime('%H:%M:%S')}] BOSS 环境校验中（会自动完成，不要关窗口）")
                last_beat = time.time()
            st = collect.login_state(page, tab=tab)
            if st["state"] == "ok":
                try:
                    jobs = collect.search(page, collect.PROBE_KEYWORD)
                    verified = True
                except collect.BossBlocked as e:
                    print(f"\n登录成功，但搜索接口仍返回风控（code={e.code} {e.message}）。")
                    print("可以等 30–60 分钟再跑；脚本会自动重试和退避。")
                    verified = True
                except (collect.BossLoginRequired, collect.BossVerifyRequired):
                    continue
                break
            continue

        if "verify" in url:
            if time.time() - last_beat > 20:
                print(f"[{time.strftime('%H:%M:%S')}] 卡在安全验证，请在窗口里拖动滑块")
                last_beat = time.time()
            continue

        if "/web/user" in url or "passport" in url:
            if time.time() - last_beat > 20:
                print(f"[{time.strftime('%H:%M:%S')}] 等待扫码…")
                last_beat = time.time()
            continue

        # URL 已经离开登录页，说明扫码 / 验证已完成，做一次真实搜索校验
        st = collect.login_state(page, tab=tab)
        if st["state"] == "ok":
            try:
                jobs = collect.search(page, collect.PROBE_KEYWORD)
                verified = True
            except (collect.BossLoginRequired, collect.BossVerifyRequired):
                # 登录其实还没完成，回到登录页继续等
                tab.get(collect.BOSS_LOGIN_URL)
                time.sleep(2)
                continue
            except collect.BossBlocked as e:
                print(f"\n登录成功，但搜索接口被风控挡了（code={e.code} {e.message}）。")
                print("这不是扫码问题；等 30–60 分钟或换网络再跑采集，脚本会自动退避。")
                verified = True
            break

        print(f"[{time.strftime('%H:%M:%S')}] 登录页已跳转，但搜索页仍要求登录，重新打开二维码")
        tab.get(collect.BOSS_LOGIN_URL)
        time.sleep(2)
        _shot(tab)

    if not verified:
        print(f"\n等了 {timeout} 秒仍未完成登录。窗口先留着，扫完可以再跑 python login.py --check 复查。")
        return 1

    collect.mark_login_ok()
    print(f"\n登录成功，搜索校验：{len(jobs)} 条。")
    if keep_open:
        print("窗口保持打开（--keep-open）。")
    else:
        collect.close_browser(page)
        print("登录态已保存到 chrome-profile，窗口已正常关闭。")
    return 0


def relogin_site(page, source: str, timeout: int, keep_open: bool) -> int:
    """打开该站登录页 / 搜索页，等用户自己登录或完成官方验证。不填密码、不解题。"""
    module = collect_liepin if source == "liepin" else collect_zhaopin
    label = "猎聘" if source == "liepin" else "智联招聘"
    info = module.probe(page)
    if info.get("state") == "ok":
        print(f"{label} 搜索正常，不需要重新登录。")
        print(f"  岗位：{info.get('count', 0)} 条")
        if not keep_open:
            collect.close_browser(page)
            print("窗口已正常关闭。")
        return 0

    tab = page.latest_tab
    start_url = module.LOGIN_URL if info.get("state") == "login" else module.search_url(module.PROBE_KEYWORD)
    tab.get(start_url)
    time.sleep(2.5)
    print(f"\n请在弹出的 Chrome 窗口里完成{label}的登录或官方验证。")
    print("  · 脚本只等待页面恢复出岗位，不会填写密码，也不会操作验证控件。")
    print("  · 登录态会留在 chrome-profile/，下次采集自动复用。")
    shot = _shot(tab, name=f"login_{source}")
    if shot:
        print(f"  · 窗口截图：{shot}")

    deadline = time.time() + timeout
    last_beat = 0.0
    while time.time() < deadline:
        time.sleep(3)
        info = module.probe(page)
        if info.get("state") == "ok":
            print(f"\n{label} 搜索校验：{info.get('count', 0)} 条。")
            if keep_open:
                print("窗口保持打开（--keep-open）。")
            else:
                collect.close_browser(page)
                print("登录态已保存到 chrome-profile，窗口已正常关闭。")
            return 0
        if time.time() - last_beat > 20:
            print(f"[{time.strftime('%H:%M:%S')}] 等待{label}恢复… 当前：{info.get('state')}")
            last_beat = time.time()

    print(f"\n等了 {timeout} 秒仍未看到{label}岗位列表。窗口先留着，完成后可再跑 python login.py --check。")
    return 1


def relogin(page, timeout: int, keep_open: bool, source: str) -> int:
    if source in ("", "boss"):
        return relogin_boss(page, timeout, keep_open)
    if source in ("liepin", "zhaopin"):
        return relogin_site(page, source, timeout, keep_open)
    # all：先 BOSS，再提示另外两站
    code = relogin_boss(page, timeout, keep_open=True)
    print("\n接下来检查猎聘和智联。需要时请在同一窗口里登录，脚本不会代填。")
    liepin_code = relogin_site(page, "liepin", timeout, keep_open=True)
    zhaopin_code = relogin_site(page, "zhaopin", timeout, keep_open=keep_open)
    return max(code, liepin_code, zhaopin_code)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只体检，不扫码、不关窗口")
    ap.add_argument("--keep-open", action="store_true", help="成功后不关窗口")
    ap.add_argument("--timeout", type=int, default=300, help="等登录的最长秒数")
    ap.add_argument("--source", default=None,
                    choices=["boss", "liepin", "zhaopin", "all"],
                    help="体检或登录哪一个来源；--check 默认检查全部，登录默认只处理 BOSS")
    args = ap.parse_args()
    source = args.source or ("all" if args.check else "boss")

    with collect.chrome_session():
        collect.ensure_browser(onscreen=not args.check)
        page = collect.attach()

        if not args.check:
            bring_onscreen(page)
            return relogin(page, args.timeout, args.keep_open, source)
        return check(page, source)


if __name__ == "__main__":
    sys.exit(main())
