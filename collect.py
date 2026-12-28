# -*- coding: utf-8 -*-
"""BOSS 直聘采集器：只搜索、只读取岗位，不做任何投递 / 沟通动作。

取数顺序（越靠前越像真人，越不容易触发风控）：

1. 打开真实的搜索页，先让页面正常渲染、过掉登录态与环境校验。
2. 在页面上下文里 ``fetch`` 同源的 ``joblist.json``：带完整 cookie、referer，
   能拿到明文薪资、公司规模、``encryptBossId``，字段最全。
3. 接口被挡（如 37）时，读已经渲染出来的 DOM 卡片；BOSS 的薪资用私有区
   图标字体混淆，按 ``0xE031 + 数字`` 解码。
4. 监听页面自己发出的 ``joblist.json`` 响应，作为 SPA 版本的兜底。

**绝不把 /wapi/...joblist.json 当文档直接打开。** 这样请求没有 referer、没有页面
上下文，是 BOSS 风控最容易识别的机器人特征，轻则 ``code=35/37``，重则把账号登录态
踢掉——这正是之前「今天和昨天都提示登录失败」的主要诱因。

登录态 / 环境校验：
- 搜索页被重定向到 ``/web/user/``，或页面出现「扫码登录 / 验证码登录」= 登录失效；
  立即停止，不再打接口，也不再拿剩下的关键词硬试。
- ``code=37`` 大多数时候是 BOSS 每天刷新 ``__zp_stoken__`` 的环境校验页
  （``/web/passport/zp/security.html``），不是封禁。等页面自己的脚本写好新 cookie
  再继续。页停在「正在加载中…」（校验 JS 没启动）时，重新加载当前这个官方
  security 页，仍只使用页面下发的 seed/ts，不自己算 token。
- stoken 缺失 / 过期时 BOSS 还可能先送回首页并带 ``?_security_check=...``；
  脚本会轮询到首页写下新 cookie，再重新打开搜索页。每轮采集只回首页触发一次。
- 正式采集前先做一次和 ``login.py --check`` 同类的预检：官方页走完校验后，
  用探测词打一次搜索。仍是 code=37 就停，不把当天关键词再打一遍。
- 接口返回 ``code=7`` 同样按登录失效处理；``code=35/36`` 才是 IP / 账号级风控，
  退避后重试，连续 3 个关键词都被挡才熔断。预检阶段遇到 35/36/37 直接停。

参考资料：
- DrissionPage 的 listen 网络监听（https://github.com/g1879/DrissionPage）
- can4hou6joeng4/boss-agent-cli：先做登录态只读探测，失效即停、风控即止
- Yang-hua6/boss-：对 ``__zp_stoken__`` 的说明；本项目不自己算签名，
  直接复用真实页面，所以不需要逆向
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import chrome_lock

try:
    from DrissionPage import ChromiumPage, ChromiumOptions
except ModuleNotFoundError as exc:  # 手动跑和计划任务可能不是同一个 Python
    import sys

    raise SystemExit(
        "缺少 DrissionPage，当前解释器是：\n"
        f"  {sys.executable}\n\n"
        "在项目目录执行：\n"
        "  python -m pip install -r requirements.txt\n\n"
        "如果计划任务也报这个错，直接重装任务即可（会自动挑一个带依赖的解释器）：\n"
        r"  powershell -ExecutionPolicy Bypass -File .\install_task.ps1" "\n\n"
        "注意：不要往会被自动升级重建的运行时（例如某些桌面端自带的 Python）里装依赖。"
        "那类目录会在升级时按固定清单重建，pip 装进去的 DrissionPage 会被清掉。"
    ) from exc

BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("CHROME_DEBUG_PORT", "9333"))
PROFILE = str(Path(os.environ.get("CHROME_PROFILE_DIR", BASE / "chrome-profile")).resolve())
LOGIN_STATE_PATH = BASE / "logs" / "boss_login.json"
ChromeLockTimeout = chrome_lock.ChromeLockTimeout

# attach() 成功后的页面。中途重启 Chrome 会换成新对象，收尾时用它关闭。
_ACTIVE_PAGE = None
# 调用方没有自己持锁时，由 attach() 加锁，close_browser() 负责释放。
_IMPLICIT_LOCK = False

BOSS_CITY_ALL = "100010000"  # 全国
BOSS_HOME = "https://www.zhipin.com/"
BOSS_LOGIN_URL = "https://www.zhipin.com/web/user/?ka=header-login"
BOSS_SEARCH_URL = "https://www.zhipin.com/web/geek/jobs"
BOSS_API_PATH = "/wapi/zpgeek/search/joblist.json"
# 岗位正文。只在搜索已经成功、并且只对过了分数线的少量岗位用页面内 fetch 拉一次。
BOSS_DETAIL_PATH = "/wapi/zpgeek/job/detail.json"
PROBE_KEYWORD = "金融行业专家"

# 环境校验只等官方页面自己写 cookie。这些是等待预算，不是签名参数。
# security.html 停在「正在加载中」时，隔一会儿再刷新当前官方 URL，避免空转。
SECURITY_WAIT_S = 90.0
SECURITY_STUCK_S = 12.0
SECURITY_RELOADS = 3
HOME_TOKEN_WAIT_S = 45.0
TOKEN_POLL_S = 0.5

BOSS_CODES = {
    0: "正常",
    7: "未登录",
    13: "账号受限",
    35: "IP 异常",
    36: "账号异常",
    37: "环境异常（风控）",
}

_CHROME_CANDIDATES = [
    os.environ.get("CHROME_PATH", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


# ---------------------------------------------------------------- 浏览器
def find_chrome() -> str:
    """定位本机 Chrome；可用环境变量 CHROME_PATH 指定。"""
    for p in _CHROME_CANDIDATES:
        if p and Path(p).exists():
            return p
    for name in ("chrome", "google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("未找到 Chrome，请设置环境变量 CHROME_PATH 指向可执行文件")


def _debug_info() -> dict | None:
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _debug_alive() -> bool:
    return _debug_info() is not None


def _ws_ok(ws_url: str) -> bool:
    """调试端口能开，不代表 browser WebSocket 能握手。

    12:30 那次崩溃就是 `/json/version` 还是 200，但 WebSocket 返回 404：
    端口被残留 Chrome 占着，浏览器端点是旧的。这里先真握手一次再交给 DrissionPage。
    """
    if not ws_url:
        return False
    try:
        from websocket import create_connection

        ws = create_connection(ws_url, timeout=4, suppress_origin=True)
        ws.close()
        return True
    except Exception:
        return False


def _browser_ready() -> bool:
    info = _debug_info()
    if not info:
        return False
    if "Chrome" not in str(info.get("Browser", "")):
        return False
    return _ws_ok(str(info.get("webSocketDebuggerUrl") or ""))


def _profile_pids() -> list[int]:
    """占用本自动化配置目录的 chrome.exe 进程号。"""
    marker = Path(PROFILE).name or "chrome-profile"
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{marker}*' }} | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            timeout=25, capture_output=True, text=True,
        ).stdout
    except Exception:
        return []
    pids = []
    for line in (out or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def _close_profile_chrome(wait: int = 6) -> int:
    """优雅关闭占用配置目录的 Chrome，必要时才强杀。

    以前直接 Stop-Process -Force：Chrome 来不及把 cookie 落盘，下次启动容易变成
    「登录态莫名失效」。现在先 taskkill（发关闭消息），等它自己退出，再兜底强杀。
    """
    pids = _profile_pids()
    if not pids:
        return 0
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True,
                       timeout=15, check=False)
    for _ in range(wait * 2):
        time.sleep(0.5)
        if not _profile_pids():
            break
    for pid in _profile_pids():
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                       timeout=15, check=False)
    return len(pids)


def _background_window_position() -> str:
    """Background launch restore origin: on the primary work area, not off-screen."""
    try:
        import chrome_window

        rect = chrome_window.default_restore_rect(chrome_window.list_monitors())
        return f"{rect.left},{rect.top}"
    except Exception:
        return "80,40"


def _sync_radar_window(*, onscreen: bool, launched: bool) -> None:
    """Keep restore bounds on a visible monitor without focusing the window.

    launched+background: park minimized so the run does not pop in front.
    reuse: only rescue a window whose restore rect sits off every monitor.
    onscreen launch: leave it shown; login.bring_onscreen still raises it.
    """
    try:
        import chrome_window
    except Exception:
        return
    attempts = 8 if launched else 2
    for i in range(attempts):
        try:
            found = chrome_window.keep_chrome_reachable(
                park=bool(launched and not onscreen),
                show=bool(launched and onscreen),
                pids=_profile_pids() if os.name == "nt" else [],
                debug_info=_debug_info(),
            )
        except Exception:
            found = False
        if found:
            return
        if i + 1 < attempts:
            time.sleep(0.25)


def ensure_browser(timeout: int = 30, onscreen: bool = False) -> None:
    """定时任务里 Chrome 可能没开，自己拉起来（独立配置，不干扰日常浏览器）。

    onscreen=True 时窗口放在主屏可见位置（重新扫码登录时用）。
    定时跑批启动后把窗口最小化，还原位置留在可见屏幕上，避免抢焦点，
    同时保证点任务栏或 Alt-Tab 能把窗口打开。已经在跑的窗口如果还原
    位置落在所有屏幕之外，只改还原位置，不取消最小化、不抢焦点。

    必须在已经拿到跨进程锁之后调用。前一个画像若已 Browser.close，
    这里看到端口是空的，会自己再拉起一个 Chrome。
    """
    if _browser_ready():
        chrome_lock.log_event("reuse", port=PORT)
        _sync_radar_window(onscreen=onscreen, launched=False)
        return
    _close_profile_chrome()
    time.sleep(1.5)
    if _browser_ready():
        chrome_lock.log_event("reuse", port=PORT, after_close=True)
        _sync_radar_window(onscreen=onscreen, launched=False)
        return
    args = [
        f"--user-data-dir={PROFILE}",
        f"--remote-debugging-port={PORT}",
        "--no-first-run", "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
        "--window-size=1440,900",
        "--window-position=" + ("80,40" if onscreen else _background_window_position()),
        "--lang=zh-CN",
    ]
    if not onscreen:
        args.append("--start-minimized")
    args.append("about:blank")
    chrome_lock.log_event("launch", port=PORT, onscreen=bool(onscreen))
    subprocess.Popen([find_chrome(), *args], close_fds=True)
    for _ in range(timeout * 2):
        time.sleep(0.5)
        if _browser_ready():
            time.sleep(0.5)  # 给窗口和 cookie 恢复留一点时间
            _sync_radar_window(onscreen=onscreen, launched=True)
            return
    raise RuntimeError(
        f"自动化 Chrome 启动失败（端口 {PORT} 无响应或调试握手不可用）"
    )


def chrome_session(timeout: float | None = None) -> chrome_lock.ChromeLock:
    """共享 9333 端口的跨进程锁。嵌套调用拿到的是同一把。"""
    return chrome_lock.get_chrome_lock(port=PORT, timeout=timeout)


def active_page():
    """当前附着的页面；中途重启后这里是新的 Chrome，不是调用方手里的旧对象。"""
    return _ACTIVE_PAGE


def attach(retries: int = 2) -> ChromiumPage:
    """连接自动化 Chrome；握手失败时关掉重启再来一轮。

    单次 ChromiumPage 初始化遇到 404 手滑很常见（端口在、但浏览器端点还没就绪），
    直接抛异常会让整轮任务静默失败，所以这里必须重试。

    调用方（run_daily / login）应已持有 chrome_session()。没有持锁时这里会
    自己加锁，并在 close_browser() 里释放，避免漏锁。已经持锁时不会再向
    操作系统取第二次，否则文件锁会把自己卡死。
    """
    global _ACTIVE_PAGE, _IMPLICIT_LOCK
    lock = chrome_lock.get_chrome_lock(port=PORT)
    if not lock.held_by_current_thread():
        lock.acquire()
        _IMPLICIT_LOCK = True
    last: Exception | None = None
    try:
        for _ in range(max(1, retries)):
            try:
                ensure_browser()
                co = ChromiumOptions().set_local_port(PORT)
                page = ChromiumPage(co)
                page.set.load_mode.eager()
                page.set.timeouts(base=12, page_load=30, script=12)
                _ACTIVE_PAGE = page
                return page
            except Exception as exc:
                last = exc
                try:
                    _close_profile_chrome()
                except Exception:
                    pass
                time.sleep(2)
        raise RuntimeError(f"连接自动化 Chrome 失败（端口 {PORT}）：{last}")
    except BaseException:
        # 连接没建立成功，调用方不会走到 close_browser，隐式锁要在这里放开
        if _IMPLICIT_LOCK and _ACTIVE_PAGE is None:
            _IMPLICIT_LOCK = False
            try:
                lock.release()
            except Exception:
                pass
        raise


def close_browser(page: ChromiumPage | None = None) -> None:
    """收尾时正常关闭浏览器，让 cookie / 登录态落盘。

    Browser.close 是正常退出流程；关不掉才兜底强杀。定时任务默认每轮结束都关，
    下次运行重新拉起（约 5 秒），比一直挂着更不容易在睡眠 / 崩溃时丢 cookie。

    只释放 attach() 自己加的那把锁。run_daily 在外面持锁时，要等浏览器
    真正关完再释放，不能在这里提前放开，否则另一个画像会连上正要退出的 Chrome。
    """
    global _ACTIVE_PAGE, _IMPLICIT_LOCK
    try:
        if page is not None:
            try:
                page.quit(timeout=8, force=False)
            except Exception:
                pass
        for _ in range(30):
            time.sleep(0.4)
            if not _debug_alive():
                return
        _close_profile_chrome()
    finally:
        _ACTIVE_PAGE = None
        if _IMPLICIT_LOCK:
            _IMPLICIT_LOCK = False
            try:
                chrome_lock.get_chrome_lock(port=PORT).release()
            except Exception:
                pass


def _port_alive() -> bool | None:
    try:
        return _debug_alive()
    except Exception:
        return None


def restart_browser(page: ChromiumPage | None = None, log=None) -> ChromiumPage:
    """调试端口掉了，但本进程仍持有 Chrome 锁：清掉残留，再拉起一个新的。

    等锁的另一个画像要能在前任 close 之后自己启动 Chrome；这里同理，
    只是发生在同一轮采集的中途，锁不放开。
    """
    if log is None:
        log = _say
    try:
        log("[boss] 调试端口已断开，正在同一把锁下重启 Chrome")
    except Exception:
        pass
    chrome_lock.log_event("restart", port=PORT, message="debug port dropped; relaunching under the same lock")
    if page is not None:
        try:
            page.quit(timeout=3, force=False)
        except Exception:
            pass
    if not _browser_ready():
        try:
            _close_profile_chrome()
        except Exception:
            pass
        time.sleep(1.0)
    return attach(retries=2)


# ---------------------------------------------------------------- 页面判定
def classify_page(url: str, body: str, cards: int) -> str:
    """把「当前页面」归类：ok / login / security / verify / blank。

    - ``/web/passport/zp/security.html?code=37...`` 是 BOSS 刷新
      ``__zp_stoken__`` 的环境校验页，**不是封禁**。页面里的脚本会用 seed/ts
      算出新 token 再跳回原地址；这里必须等它跑完，而不是立刻判死。
    - 登录页最关键的特征是 URL 被重定向到 /web/user/（或 passport 域名），
      或者页面出现真正的登录表单（「BOSS直聘APP扫码登录」「验证码登录/注册」）。
    - 不要看页头那个「登录/注册」链接：页面还没渲染完时它也在，曾把正常的
      搜索页误判成掉登录（18:30 那封误报告警就是这么来的）。
    """
    u = (url or "").lower()
    b = body or ""
    if cards > 0:
        return "ok"
    if "/web/passport/zp/security" in u or "security.html" in u:
        return "security"
    if "/web/user" in u or "passport" in u:
        return "login"
    if "verify" in u or "安全验证" in b or "滑动验证" in b:
        return "verify"
    if "BOSS直聘APP扫码登录" in b or "扫码登录" in b or "验证码登录/注册" in b:
        return "login"
    if len(b.strip()) < 80:
        return "blank"
    return "ok"


def _page_state(tab) -> str:
    try:
        url = tab.url
    except Exception:
        url = ""
    try:
        cards = len(tab.eles("css:.job-card-box", timeout=0.4))
    except Exception:
        cards = 0
    try:
        body = tab.run_js("return document.body?document.body.innerText:''") or ""
    except Exception:
        body = ""
    return classify_page(url, body, cards)


def _wait_ready(tab, timeout: float = 10.0) -> str:
    """等页面稳定：要么出现岗位卡片，要么露出登录 / 校验页。"""
    end = time.time() + timeout
    state = "blank"
    while time.time() < end:
        state = _page_state(tab)
        if state in ("ok", "login", "verify", "security"):
            return state
        time.sleep(0.3)
    return state


def _page_body(tab) -> str:
    try:
        return tab.run_js("return document.body?document.body.innerText:''") or ""
    except Exception:
        return ""


def security_js_stuck(body: str) -> bool:
    """security / 首页校验停在「正在加载中」，说明官方脚本没跑起来。

    只认很短的加载壳。正常岗位页正文很长，即便碰巧出现这几个字也不算卡住。
    """
    text = (body or "").replace("\u2026", "").replace("...", "").strip()
    if not text:
        return True
    if "正在加载" not in text:
        return False
    compact = re.sub(r"\s+", "", text)
    return len(compact) <= 24


def token_is_fresh(before, after) -> bool:
    """官方页面是否写下了一个新的 ``__zp_stoken__``。

    ``before`` / ``after`` 是 ``(value, expires)`` 或 None。只比较浏览器里
    已经存在的 cookie，不计算、不改写。
    """
    if not after or not after[0]:
        return False
    if not before or not before[0]:
        return True
    if after[0] != before[0]:
        return True
    try:
        return float(after[1] or 0) > float(before[1] or 0) + 30
    except (TypeError, ValueError):
        return False


def _advance(sleep, now, step: float) -> bool:
    """睡一步。时钟没往前走就返回 False，避免测试或坏时钟空转。"""
    if step <= 0:
        return False
    moved = now()
    sleep(step)
    return now() > moved


def resolve_security_wait(
    sample,
    reload_page,
    *,
    timeout: float = SECURITY_WAIT_S,
    stuck_after: float = SECURITY_STUCK_S,
    max_reloads: int = SECURITY_RELOADS,
    poll: float = TOKEN_POLL_S,
    sleep=None,
    now=None,
    before=None,
) -> str:
    """等 BOSS 自己的 security.html 跳走，或等它写下新 cookie。

    ``sample()`` 返回 ``(state, body, token)``。``reload_page()`` 只刷新当前
    已经打开的官方 URL（带原来的 seed/ts/name），不新造校验地址。

    - 离开 security 页：返回新的页面状态（``ok`` / ``login`` / …）
    - cookie 已更新但页面还停着：返回 ``refreshed``，调用方再打开搜索页
    - 到点仍停在校验页：返回 ``security``
    """
    sleep = sleep or time.sleep
    now = now or time.time
    poll = float(poll) if poll and poll > 0 else TOKEN_POLL_S
    deadline = now() + max(0.0, float(timeout))
    reloads = 0
    stuck_since = None
    baseline = before
    baselined = before is not None

    while True:
        state, body, token = sample()
        if not baselined:
            baseline = token
            baselined = True
        if state != "security":
            return state or "blank"
        if token_is_fresh(baseline, token):
            grace_deadline = min(deadline, now() + 8.0)
            while now() < grace_deadline:
                state, body, token = sample()
                if state != "security":
                    return state or "ok"
                step = min(poll, max(0.0, grace_deadline - now()))
                if not _advance(sleep, now, step):
                    break
            return "refreshed"
        if now() >= deadline:
            return "security"
        if security_js_stuck(body or ""):
            if stuck_since is None:
                stuck_since = now()
            elif (now() - stuck_since) >= float(stuck_after) and reloads < int(max_reloads):
                reload_page()
                reloads += 1
                stuck_since = None
        else:
            stuck_since = None
        step = min(poll, max(0.0, deadline - now()))
        if not _advance(sleep, now, step):
            return "security"


def wait_for_fresh_stoken(
    sample,
    reload_page,
    *,
    before,
    timeout: float = HOME_TOKEN_WAIT_S,
    stuck_after: float = SECURITY_STUCK_S,
    max_reloads: int = SECURITY_RELOADS,
    poll: float = TOKEN_POLL_S,
    sleep=None,
    now=None,
) -> str:
    """在官方首页 / ``_security_check`` 上等到新 cookie，或确认进了校验页。

    返回 ``ok``（cookie 已更新）、``security`` / ``login`` / ``verify``（交给
    对应流程），或 ``timeout``。加载壳卡住时刷新当前官方页，次数有上限。
    """
    sleep = sleep or time.sleep
    now = now or time.time
    poll = float(poll) if poll and poll > 0 else TOKEN_POLL_S
    deadline = now() + max(0.0, float(timeout))
    reloads = 0
    stuck_since = None

    while True:
        state, body, token = sample()
        if state == "security":
            return "security"
        if state in ("login", "verify"):
            return state
        if token_is_fresh(before, token):
            return "ok"
        if now() >= deadline:
            return "timeout"
        if security_js_stuck(body or ""):
            if stuck_since is None:
                stuck_since = now()
            elif (now() - stuck_since) >= float(stuck_after) and reloads < int(max_reloads):
                reload_page()
                reloads += 1
                stuck_since = None
        else:
            stuck_since = None
        step = min(poll, max(0.0, deadline - now()))
        if not _advance(sleep, now, step):
            return "timeout"


def _sample_tab(tab):
    try:
        url = tab.url or ""
    except Exception:
        url = ""
    try:
        cards = len(tab.eles("css:.job-card-box", timeout=0.2))
    except Exception:
        cards = 0
    body = _page_body(tab)
    return classify_page(url, body, cards), body, _read_stoken(tab)


def _reload_current(tab, why: str) -> None:
    """刷新当前已经打开的官方页。不拼接新的 security URL，也不写 cookie。"""
    try:
        _say(f"[boss] {why}，重新加载当前官方页面")
    except Exception:
        pass
    try:
        tab.refresh()
    except Exception:
        pass


def _resolve_security(tab, timeout: float = SECURITY_WAIT_S, before=None, **wait_kw) -> str:
    """等 BOSS 的环境校验页自己生成 __zp_stoken__ 并跳走。

    停在「正在加载中…」（校验 JS 没跑起来）时，隔一段时间刷新当前官方
    security 页，最多几次。不提前判死，也不自己算 token。
    """
    return resolve_security_wait(
        lambda: _sample_tab(tab),
        lambda: _reload_current(tab, "环境校验页停在「正在加载中」"),
        timeout=timeout,
        before=before,
        **wait_kw,
    )


def _is_boss_home(url: str) -> bool:
    try:
        from urllib.parse import urlparse

        parts = urlparse(url or "")
    except Exception:
        return False
    if "zhipin.com" not in (parts.netloc or "").lower():
        return False
    return (parts.path or "/") in ("", "/")


def _wait_homepage_check(tab, before=None, timeout: float = HOME_TOKEN_WAIT_S, **wait_kw) -> str:
    """首页 ``_security_check``：等官方脚本写 cookie；若跳进 security.html 就接着等。"""
    if before is None:
        before = _read_stoken(tab)
    outcome = wait_for_fresh_stoken(
        lambda: _sample_tab(tab),
        lambda: _reload_current(tab, "首页环境校验停在「正在加载中」"),
        before=before,
        timeout=timeout,
        **wait_kw,
    )
    if outcome != "security":
        return outcome
    resolved = _resolve_security(tab, timeout=max(float(timeout), SECURITY_WAIT_S), before=before)
    if resolved == "security":
        return "security"
    if resolved in ("ok", "refreshed") or token_is_fresh(before, _read_stoken(tab)):
        return "ok"
    return resolved


def _open_and_settle(tab, url: str, page_timeout: float = 12.0,
                     security_timeout: float | None = None, tries: int = 3) -> str:
    """打开搜索页；处理环境校验、首页安全跳转，必要时重试。

    stoken 缺失 / 过期时，BOSS 有时不直接给 security.html，而是先把人送回
    首页并带上 ``?_security_check=...``。这里会轮询到新 cookie 出现（加载壳
    卡住就刷新当前官方页），再重新打开搜索页。
    """
    if security_timeout is None:
        security_timeout = SECURITY_WAIT_S
    state = "blank"
    for _ in range(max(1, tries)):
        before = _read_stoken(tab)
        tab.get(url)
        state = _wait_ready(tab, timeout=page_timeout)

        if state == "security":
            state = _resolve_security(tab, timeout=security_timeout, before=before)
            if state == "security":
                return "security"
            time.sleep(1.0)
            continue

        if state in ("login", "verify"):
            return state

        try:
            current = tab.url or ""
        except Exception:
            current = ""
        on_search = "/web/geek/job" in current
        if on_search and state == "ok" and _read_stoken(tab):
            return state
        if (not on_search) and ("_security_check" in current or _is_boss_home(current)):
            _wait_homepage_check(
                tab, before=before, timeout=min(60.0, float(security_timeout)),
            )
            continue
        if on_search and not _read_stoken(tab):
            # 搜索壳出来了，但环境 cookie 还没有：回官方首页走一次 _security_check。
            try:
                tab.get(BOSS_HOME)
            except Exception:
                return state
            _wait_homepage_check(
                tab, before=before, timeout=min(60.0, float(security_timeout)),
            )
            continue

        time.sleep(2.5)

    return state


_TOKEN_BOUNCED = False


def _read_stoken(tab):
    """读 zhipin 域上还没过期的 ``__zp_stoken__``，返回 ``(value, expires)``。

    读不到就返回 None。调用方只拿它做前后对比，不会写回浏览器。
    """
    now_ts = time.time()
    best = None
    try:
        cookies = tab.run_cdp("Network.getAllCookies").get("cookies", [])
    except Exception:
        return None
    for c in cookies:
        if c.get("name") != "__zp_stoken__" or "zhipin" not in str(c.get("domain", "")):
            continue
        value = str(c.get("value") or "")
        if not value:
            continue
        try:
            exp = float(c.get("expires") or 0)
        except (TypeError, ValueError):
            exp = 0.0
        # expires<=0 是会话 cookie，算存在；已经到期的丢掉。
        if exp > 0 and exp <= now_ts + 30:
            continue
        if best is None or exp > best[1]:
            best = (value, exp)
    return best


def _has_stoken(tab) -> bool:
    """确认存在一个还没过期的 __zp_stoken__。"""
    return _read_stoken(tab) is not None


def _bounce_for_token(tab, url: str) -> bool:
    """接口返回 37 且页面不是 security.html 时，用首页触发一次 token 刷新。

    首页会带 ``?_security_check=...`` 跑一遍官方 security JS。这里等到 cookie
    的值真的变了再回搜索页。每轮采集只做一次，失败也不连打。
    """
    global _TOKEN_BOUNCED
    if _TOKEN_BOUNCED:
        return False
    _TOKEN_BOUNCED = True
    before = _read_stoken(tab)
    try:
        tab.get(BOSS_HOME)
        outcome = _wait_homepage_check(tab, before=before, timeout=HOME_TOKEN_WAIT_S)
        tab.get(url)
        state = _wait_ready(tab, timeout=12)
        if state == "security":
            state = _resolve_security(tab, timeout=SECURITY_WAIT_S, before=before)
            if state != "security":
                tab.get(url)
                _wait_ready(tab, timeout=10)
        time.sleep(2.0)  # 给 cookie 落盘和页面初始化留一点时间
        return outcome in ("ok", "refreshed") or token_is_fresh(before, _read_stoken(tab))
    except Exception:
        return False


class BossError(Exception):
    """BOSS 采集异常基类。"""


class BossLoginRequired(BossError):
    """登录态失效：必须人工扫码，继续请求只会让风控更重。"""


class BossVerifyRequired(BossError):
    """卡在安全验证（滑块 / 验证码），需要人工在窗口里完成。"""


class BossBlocked(BossError):
    """接口风控（code=35/36/37），退避后可重试，不要硬打。"""

    def __init__(self, code: int | None, message: str = "", keyword: str = ""):
        self.code = code
        self.message = message or BOSS_CODES.get(code, "")
        self.keyword = keyword
        super().__init__(f"code={code} {self.message}".strip())


# ---------------------------------------------------------------- 取数
def _j(text: str) -> dict | None:
    """Chrome 会把 JSON 渲染成 <pre> 文本，这里剥掉外层再解析。"""
    import html as _html

    if not text:
        return None
    m = re.search(r"<pre[^>]*>(.*?)</pre>", text, re.S)
    raw = _html.unescape(m.group(1)) if m else text
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _loads(value) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return None
    if not value:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    raw = str(value).strip()
    if not raw or raw.startswith("<"):
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def search_url(keyword: str, page_no: int = 1) -> str:
    return (
        f"{BOSS_SEARCH_URL}?query={quote(keyword, safe='')}"
        f"&city={BOSS_CITY_ALL}&page={int(page_no)}"
    )


def api_url(keyword: str, page_no: int = 1) -> str:
    return (
        f"{BOSS_API_PATH}?scene=1&query={quote(keyword, safe='')}"
        f"&city={BOSS_CITY_ALL}&page={int(page_no)}&pageSize=30"
    )


def _plain_jd(value) -> str:
    """列表或详情里偶发的 HTML 片段收成纯文本。短占位（行业名）不当成 JD。"""
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) >= 12 else ""


def _jd_from_mapping(node: dict) -> str:
    chunks: list[str] = []
    for key in ("postDescription", "jobDesc", "description"):
        text = _plain_jd(node.get(key))
        if text and text not in chunks:
            chunks.append(text)
    return "\n".join(chunks)


def _boss_from_json(x: dict) -> dict:
    # jobLabels 是"经验/学历"，welfareList 是"五险一金"等福利——
    # 两者都不能进业务域匹配，否则会被"补充医疗保险"误判成保险行业。
    # 列表接口通常没有岗位正文；个别响应会带 postDescription / jobDesc，有就收下。
    skills = x.get("skills") or []
    industry = x.get("brandIndustry") or ""
    return {
        "source": "boss",
        "raw_id": str(x.get("encryptJobId") or x.get("jobId") or ""),
        # 原生 jobview 深链需要 jid + uid；H5 页面里对应 sjid/sbid
        "encrypt_boss_id": str(x.get("encryptBossId") or ""),
        "job_id_num": str(x.get("jobId") or x.get("id") or ""),
        "boss_id_num": str(x.get("bossId") or ""),
        "title": x.get("jobName", ""),
        "company": x.get("brandName", ""),
        "salary_text": x.get("salaryDesc", ""),
        "city": "".join(filter(None, [
            x.get("cityName", ""), x.get("areaDistrict", ""), x.get("businessDistrict", "")
        ])),
        "tags": skills,
        "desc": industry,
        "industry": industry,
        "jd": _jd_from_mapping(x),
        "security_id": str(x.get("securityId") or ""),
        "lid": str(x.get("lid") or ""),
        "url": (f"https://www.zhipin.com/job_detail/{x.get('encryptJobId')}.html"
                if x.get("encryptJobId") else ""),
        "publish_ts": None,
        "scale_text": x.get("brandScaleName", "") or "",
    }


def decode_salary(text: str) -> str:
    """把 BOSS 搜索结果里的图标字体薪资还原成数字。

    页面 DOM 里的薪资是私有区字符（\\ue031–\\ue03a），肉眼和 innerText 都读不出来；
    实测 \\ue031=0、\\ue032=1 … \\ue03a=9，编码是“0xE031 + 数字”。
    接口路径本来就有明文薪资，这个解码只用于接口被挡时的 DOM 兜底。
    """
    if not text:
        return ""
    out = []
    for ch in str(text):
        code = ord(ch)
        out.append(str(code - 0xE031) if 0xE031 <= code <= 0xE03A else ch)
    return "".join(out)


def job_from_card(card: dict) -> dict:
    """把 DOM 卡片（或等价结构）归一成岗位字段。

    纯函数，方便单测；不依赖浏览器。
    """
    href = (card.get("href") or "").strip()
    m = re.search(r"/job_detail/([A-Za-z0-9_-]+)\.html", href)
    raw_id = m.group(1) if m else ""
    comp_tags = [str(t).strip() for t in (card.get("comp_tags") or []) if str(t).strip()]
    tags = [str(t).strip() for t in (card.get("tags") or []) if str(t).strip()]
    industry = str(card.get("industry") or (comp_tags[0] if comp_tags else "")).strip()
    scale = str(card.get("scale") or " ".join(comp_tags[1:])).strip()
    return {
        "source": "boss",
        "raw_id": raw_id,
        "encrypt_boss_id": "",
        "job_id_num": "",
        "boss_id_num": "",
        "title": str(card.get("title") or "").strip(),
        "company": str(card.get("company") or "").strip(),
        "salary_text": decode_salary(card.get("salary") or "").strip(),
        "city": str(card.get("area") or "").strip(),
        "tags": tags,
        "desc": industry,
        "industry": industry,
        "jd": _plain_jd(str(card.get("jd") or "")),
        "security_id": str(card.get("security_id") or ""),
        "lid": str(card.get("lid") or ""),
        "url": href or (f"https://www.zhipin.com/job_detail/{raw_id}.html" if raw_id else ""),
        "publish_ts": None,
        "scale_text": scale,
    }


_DOM_JS = r"""
return [...document.querySelectorAll('.job-card-box')].map(function (card) {
  function txt(sel) {
    var e = card.querySelector(sel);
    return e ? (e.innerText || '').trim() : '';
  }
  var a = card.querySelector('a[href*="/job_detail/"]') || card.querySelector('a.job-name');
  var tags = [].map.call(card.querySelectorAll('.tag-list li'), function (e) {
    return (e.innerText || '').trim();
  });
  var ct = [].map.call(card.querySelectorAll('.company-tag-list li'), function (e) {
    return (e.innerText || '').trim();
  });
  return {
    title: txt('.job-name') || txt('.job-title'),
    salary: txt('.job-salary') || txt('.salary'),
    area: txt('.company-location') || txt('.job-area') || txt('.job-area-wrapper'),
    company: txt('.boss-name') || txt('.company-name') || txt('.company-info .name'),
    href: a ? a.href : '',
    tags: tags,
    comp_tags: ct
  };
});
"""


def _boss_from_dom(tab) -> list[dict]:
    try:
        raw = tab.run_js(_DOM_JS) or []
    except Exception:
        return []
    jobs = [job_from_card(x) for x in raw if isinstance(x, dict)]
    jobs = [j for j in jobs if j["title"]]
    if len(jobs) < 8:
        # 首屏卡片太少时轻微滚动一次，触发懒加载
        try:
            tab.scroll.to_bottom()
            time.sleep(1.2)
            raw = tab.run_js(_DOM_JS) or []
            more = [job_from_card(x) for x in raw if isinstance(x, dict)]
            more = [j for j in more if j["title"]]
            if len(more) > len(jobs):
                jobs = more
        except Exception:
            pass
    return jobs


def _handle_api(data: dict, keyword: str = "") -> list[dict]:
    code = data.get("code")
    msg = str(data.get("message") or "")
    if code == 0:
        zp = data.get("zpData") or {}
        lid = str(zp.get("lid") or "")
        lst = zp.get("jobList") or []
        jobs = []
        for item in lst:
            if not isinstance(item, dict):
                continue
            job = _boss_from_json(item)
            if lid and not job.get("lid"):
                job["lid"] = lid
            jobs.append(job)
        return jobs
    if code == 7:
        raise BossLoginRequired("接口返回未登录（code=7）")
    if code in (35, 36, 37) or "异常" in msg:
        raise BossBlocked(code, msg or BOSS_CODES.get(code, ""), keyword)
    if code == 13:
        raise BossBlocked(code, msg or BOSS_CODES.get(code, ""), keyword)
    return []


def tab_url(tab) -> str:
    try:
        url = getattr(tab, "url", "") or ""
    except Exception:
        return ""
    return url if isinstance(url, str) else ""


def is_boss_origin(url: str) -> bool:
    """当前文档是否在 BOSS（zhipin.com）源上。相对 /wapi 路径只在这里才同源。"""
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        return False
    return host == "zhipin.com" or host.endswith(".zhipin.com")


def _iter_page_tabs(page) -> list:
    tabs: list = []
    seen: set[int] = set()

    def add(tab) -> None:
        if tab is None:
            return
        ident = id(tab)
        if ident in seen:
            return
        seen.add(ident)
        tabs.append(tab)

    try:
        add(page.latest_tab)
    except Exception:
        pass
    getter = getattr(page, "get_tabs", None)
    if callable(getter):
        found = None
        try:
            found = getter(url="zhipin.com")
        except TypeError:
            try:
                found = getter()
            except Exception:
                found = None
        except Exception:
            found = None
        if isinstance(found, (list, tuple)):
            for tab in found:
                add(tab)
        elif found is None:
            try:
                found = getter()
            except Exception:
                found = None
            if isinstance(found, (list, tuple)):
                for tab in found:
                    add(tab)
    return tabs


def find_boss_tab(page):
    """优先用已经停在 BOSS 上的标签页；latest_tab 若已是 BOSS 就直接用。"""
    try:
        latest = page.latest_tab
    except Exception:
        latest = None
    if latest is not None and is_boss_origin(tab_url(latest)):
        return latest
    for tab in _iter_page_tabs(page):
        if is_boss_origin(tab_url(tab)):
            return tab
    return None


def prepare_boss_detail_tab(page, log=None):
    """保证详情 fetch 发生在 BOSS 页面上下文里。

    多来源采集结束后，latest_tab 常常停在猎聘或智联。详情接口走相对路径
    ``/wapi/zpgeek/job/detail.json``，若仍在其他站点的标签页里 fetch，浏览器
    会把请求发到该站，HTML 登录壳会被误判成 BOSS 掉登录。

    已有 BOSS 标签页就复用；否则只打开官方 BOSS 搜索页，并沿用搜索阶段
    对登录墙、环境校验页和安全验证的判定。不计算 token、不改 cookie、
    不处理验证码。
    """
    tab = find_boss_tab(page)
    if tab is not None:
        return tab
    try:
        tab = page.latest_tab
    except Exception as exc:
        raise BossError(f"无法取得浏览器标签页：{exc}") from exc
    if log is None:
        log = _say
    try:
        log("[boss] 详情请求前回到 BOSS 搜索页，避免在其他站点上下文里请求相对路径接口")
    except Exception:
        pass
    state = _open_and_settle(tab, search_url(PROBE_KEYWORD))
    if state == "login":
        time.sleep(1.2)
        state = _page_state(tab)
    if state == "login":
        raise BossLoginRequired(f"搜索页要求登录（{tab_url(tab)}）")
    if state == "security":
        raise BossVerifyRequired("BOSS 环境校验页（__zp_stoken__ 刷新）未完成")
    if state == "verify":
        raise BossVerifyRequired("页面卡在安全验证")
    if not is_boss_origin(tab_url(tab)):
        raise BossError("回到 BOSS 页面失败，详情请求未发出")
    return tab


def _fetch_in_page(tab, path: str) -> dict | None:
    """在页面上下文里 fetch 同源接口（带 cookie / referer），不打开新页面。"""
    expr = (
        "(async()=>{try{const r=await fetch(%s,{credentials:'include',"
        "headers:{'accept':'application/json, text/plain, */*'}});"
        "return JSON.stringify({s:r.status,t:(await r.text()).slice(0,400000)})}"
        "catch(e){return JSON.stringify({s:-1,t:String(e)})}})()"
    ) % json.dumps(path)
    try:
        out = tab.run_cdp(
            "Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True
        )
    except Exception:
        return None
    val = ((out or {}).get("result") or {}).get("value")
    if not val:
        return None
    try:
        payload = json.loads(val)
    except Exception:
        return None
    text = payload.get("t") or ""
    if text.lstrip().startswith("<"):
        # 返回 HTML：大概率被重定向到登录 / 验证页
        if "登录" in text[:3000] or "passport" in text[:3000]:
            raise BossLoginRequired("接口被重定向到登录页")
        return None
    return _loads(text)


def _wait_packet(tab, keyword: str, timeout: float = 12.0):
    """只认当前关键词的 joblist 响应，忽略推荐流等其它请求。"""
    deadline = time.time() + timeout
    while True:
        remain = deadline - time.time()
        if remain <= 0:
            return None
        try:
            got = tab.listen.wait(timeout=remain)
        except Exception:
            return None
        if not got:
            return None
        try:
            got_url = got.url or ""
        except Exception:
            got_url = ""
        if quote(keyword, safe="") in got_url or keyword in got_url:
            return got


def search(page: ChromiumPage, keyword: str, page_no: int = 1, timeout: float = 15.0) -> list[dict]:
    """搜索一个关键词。返回岗位列表；登录失效 / 风控会抛对应异常。"""
    tab = page.latest_tab
    try:
        tab.listen.start("joblist.json")
    except Exception:
        pass
    try:
        state = _open_and_settle(tab, search_url(keyword, page_no))
        if state == "login":
            # 再等一拍：搜索页首屏可能还没渲染完，页头短暂出现「登录/注册」
            time.sleep(1.2)
            state = _page_state(tab)
        if state == "login":
            raise BossLoginRequired(f"搜索页要求登录（{tab.url}）")
        if state == "security":
            raise BossVerifyRequired("BOSS 环境校验页（__zp_stoken__ 刷新）未完成")
        if state == "verify":
            raise BossVerifyRequired("页面卡在安全验证")

        # 1) 页面内同源 fetch：字段最全（明文薪资、规模、encryptBossId），
        #    又是在真实页面里发 XHR，不是把接口当文档打开。
        api_error: BossError | None = None
        data = None
        for attempt in range(2):
            try:
                data = _fetch_in_page(tab, api_url(keyword, page_no))
            except BossLoginRequired as e:
                api_error = e
                break
            if data:
                try:
                    jobs = _handle_api(data, keyword)
                    if jobs:
                        mark_login_ok()
                        return jobs
                except BossError as e:
                    api_error = e
            # 37 且不在 security.html：可能是 stoken 过期但页面没跳校验页。
            # 每轮只回首页触发一次 token 刷新，再试一次接口。
            if (isinstance(api_error, BossBlocked) and api_error.code == 37
                    and attempt == 0
                    and _bounce_for_token(tab, search_url(keyword, page_no))):
                continue
            break

        # 2) 服务端直出的 DOM 兜底：卡片已经在页面里；薪资是图标字体，解码后可用。
        jobs = _boss_from_dom(tab)
        if jobs:
            mark_login_ok()
            return jobs

        # 3) 万一页面是 SPA 版本、接口被挡但页面自己发过 joblist，再收一次监听包
        packet = _wait_packet(tab, keyword, timeout=min(timeout, 10))
        if packet:
            body = None
            try:
                body = packet.response.body
            except Exception:
                body = None
            packet_data = _loads(body)
            if packet_data:
                try:
                    jobs = _handle_api(packet_data, keyword)
                    mark_login_ok()
                    return jobs
                except BossError as e:
                    api_error = api_error or e

        if api_error:
            raise api_error
        return []
    finally:
        try:
            tab.listen.stop()
        except Exception:
            pass


# ---------------------------------------------------------------- 登录态
def mark_login_ok() -> None:
    """记录最近一次「搜索成功」，给告警邮件提供上下文（每进程只写一次）。"""
    global _LOGIN_MARKED
    if _LOGIN_MARKED:
        return
    _LOGIN_MARKED = True
    try:
        from datetime import datetime

        LOGIN_STATE_PATH.parent.mkdir(exist_ok=True)
        LOGIN_STATE_PATH.write_text(
            json.dumps({"ok_at": datetime.now().isoformat(timespec="seconds")},
                       ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


_LOGIN_MARKED = False


def last_login_ok() -> str:
    try:
        data = json.loads(LOGIN_STATE_PATH.read_text(encoding="utf-8"))
        return str(data.get("ok_at") or "")
    except Exception:
        return ""


def login_state(page: ChromiumPage, tab=None) -> dict:
    """只读体检：打开一次搜索页，判断当前是已登录、掉登录、还是卡验证。

    只访问一次搜索页，不碰 wapi 接口；掉登录时也不会继续打接口。
    """
    tab = tab or page.latest_tab
    try:
        state = _open_and_settle(tab, search_url(PROBE_KEYWORD), page_timeout=12,
                                 security_timeout=SECURITY_WAIT_S)
    except Exception as e:
        return {"state": "err", "detail": f"{type(e).__name__}: {e}", "url": "", "cards": 0}
    if state == "login":
        time.sleep(1.2)
        state = _page_state(tab)
    try:
        url = tab.url
    except Exception:
        url = ""
    try:
        cards = len(tab.eles("css:.job-card-box", timeout=0.4))
    except Exception:
        cards = 0
    return {"state": state, "url": url, "cards": cards}


def probe(page: ChromiumPage) -> dict:
    st = login_state(page)
    info: dict = {"state": st, "login_ok": st.get("state") == "ok", "count": 0, "sample": None}
    if info["login_ok"]:
        try:
            jobs = search(page, PROBE_KEYWORD)
            info["count"] = len(jobs)
            info["sample"] = jobs[0] if jobs else None
        except (BossLoginRequired, BossVerifyRequired, BossBlocked) as e:
            info["login_ok"] = False
            info["error"] = str(e)
    return info


def _preflight_result(
    *,
    ok: bool,
    count: int = 0,
    login=None,
    verify: bool = False,
    circuit: bool = False,
    blocked=None,
    errors=None,
    elapsed: float = 0.0,
    detail: str = "",
) -> dict:
    diag = {
        "boss": 0,
        "keywords": [],
        "blocked": list(blocked or []),
        "errors": list(errors or []),
        "login": login,
        "verify": verify,
        "circuit": circuit,
        "elapsed": elapsed,
        "chrome_restarts": 0,
        "chrome_lost": False,
        "preflight": True,
    }
    return {"ok": ok, "count": count, "detail": detail, "diag": diag}


def preflight(page: ChromiumPage, log=None) -> dict:
    """正式关键词之前的环境体检，和 ``login.py --check`` 同一条链路。

    打开真实搜索页，让 security.html 或首页 ``_security_check`` 把
    ``__zp_stoken__`` 写完，再探测一次搜索。code=37 / 校验页没完成就停，
    不把当天每个关键词再打一遍。探测词的结果不进入日报。
    """
    global _TOKEN_BOUNCED
    if log is None:
        log = _say
    _TOKEN_BOUNCED = False
    started = time.time()
    try:
        log("[boss] 预检：打开搜索页，等待官方环境校验，并探测一次搜索")
    except Exception:
        pass
    try:
        jobs = search(page, PROBE_KEYWORD)
    except BossLoginRequired as e:
        return _preflight_result(
            ok=False, login="required",
            errors=[f"登录态失效：{e}"],
            elapsed=round(time.time() - started, 1),
            detail=str(e),
        )
    except BossVerifyRequired as e:
        return _preflight_result(
            ok=False, verify=True,
            errors=[f"安全验证：{e}"],
            elapsed=round(time.time() - started, 1),
            detail=str(e),
        )
    except BossBlocked as e:
        return _preflight_result(
            ok=False, circuit=True,
            blocked=[{"keyword": PROBE_KEYWORD, "code": e.code, "msg": e.message}],
            errors=[f"预检：{PROBE_KEYWORD}: 风控 code={e.code}，已停止，避免连打关键词"],
            elapsed=round(time.time() - started, 1),
            detail=str(e),
        )
    except Exception as e:
        # 预检自己的页面抖动不该把整天取消；关键词循环仍会处理断线和风控。
        try:
            log(f"[boss] 预检异常（{type(e).__name__}），继续关键词")
        except Exception:
            pass
        return _preflight_result(
            ok=True,
            errors=[f"预检异常已忽略：{type(e).__name__}: {e}"],
            elapsed=round(time.time() - started, 1),
            detail=f"{type(e).__name__}: {e}",
        )
    try:
        log(f"[boss] 预检通过：{len(jobs)} 条")
    except Exception:
        pass
    return _preflight_result(
        ok=True, count=len(jobs), elapsed=round(time.time() - started, 1),
    )


# ---------------------------------------------------------------- 批量采集
def _say(msg: str) -> None:
    """计划任务用 pythonw 跑，sys.stdout 是 None，print 会抛异常——静默兜住。"""
    try:
        print(msg, flush=True)
    except Exception:
        pass


def collect_keywords(
    page: ChromiumPage,
    keywords: list[str],
    *,
    max_pages: int = 1,
    delay: tuple[float, float] = (3.5, 7.0),
    block_retries: int = 1,
    max_chrome_restarts: int = 2,
    log=_say,
    reset_token_bounce: bool = True,
) -> tuple[list[dict], dict]:
    """按关键词逐个采集，内置退避、熔断与诊断信息。

    - 登录失效 / 安全验证：立即停止（继续打只会更糟）。
    - 单个关键词风控：等 12–25 秒重试一次；仍被挡就跳过它。
    - 连续 3 个关键词都被挡：熔断整轮。code=37 的首页回跳每轮只做一次。
    - 调试端口中途断开（另一个进程把 Chrome 关了，或浏览器自己崩了）：
      在仍然持有跨进程锁的前提下重启 Chrome，然后继续剩下的关键词。

    ``reset_token_bounce=False`` 用于预检已经做过那一次首页回跳的正式采集，
    避免同一个进程里再紧挨着打第二次。
    """
    global _TOKEN_BOUNCED
    if reset_token_bounce:
        _TOKEN_BOUNCED = False
    jobs: list[dict] = []
    diag: dict = {
        "boss": 0, "keywords": [], "blocked": [], "errors": [],
        "login": None, "verify": False, "circuit": False, "elapsed": 0.0,
        "chrome_restarts": 0, "chrome_lost": False,
    }
    started = time.time()
    consecutive_blocks = 0
    chrome_restarts = 0
    restart_budget = max(0, int(max_chrome_restarts))

    for kw in keywords:
        rows: list[dict] = []
        attempt = 0
        while True:
            try:
                rows = []
                for pno in range(1, max(1, int(max_pages)) + 1):
                    part = search(page, kw, pno)
                    rows.extend(part)
                    if len(part) < 30:
                        break
                break
            except BossLoginRequired as e:
                diag["login"] = "required"
                diag["errors"].append(f"登录态失效：{e}")
                log("[boss] 登录态已失效，停止本轮采集")
                diag["boss"] = len(jobs)
                diag["elapsed"] = round(time.time() - started, 1)
                return jobs, diag
            except BossVerifyRequired as e:
                diag["verify"] = True
                diag["errors"].append(f"安全验证：{e}")
                log("[boss] 环境校验 / 安全验证未完成，停止本轮采集")
                diag["boss"] = len(jobs)
                diag["elapsed"] = round(time.time() - started, 1)
                return jobs, diag
            except BossBlocked as e:
                attempt += 1
                if attempt > block_retries:
                    diag["blocked"].append({"keyword": kw, "code": e.code, "msg": e.message})
                    diag["errors"].append(f"{kw}: 风控 code={e.code}")
                    diag["keywords"].append({"kw": kw, "n": 0, "blocked": True})
                    consecutive_blocks += 1
                    log(f"[boss] {kw} 仍被风控（code={e.code}），跳过")
                    if consecutive_blocks >= 3:
                        diag["circuit"] = True
                        log("[boss] 连续 3 个关键词被风控，熔断本轮")
                        diag["boss"] = len(jobs)
                        diag["elapsed"] = round(time.time() - started, 1)
                        return jobs, diag
                    time.sleep(random.uniform(10, 18))
                    break
                cool = random.uniform(12, 22) * attempt
                log(f"[boss] {kw} 风控 code={e.code}，{cool:.0f}s 后重试")
                time.sleep(cool)
            except Exception as e:
                port_alive = None
                if not isinstance(e, (ConnectionError, BrokenPipeError)):
                    port_alive = _port_alive()
                disconnected = chrome_lock.is_chrome_disconnect(e, port_alive=port_alive)
                if disconnected:
                    if chrome_restarts >= restart_budget:
                        diag["chrome_lost"] = True
                        diag["chrome_restarts"] = chrome_restarts
                        diag["errors"].append(f"{kw}: Chrome 断开且重启次数已用完：{type(e).__name__}: {e}")
                        log(f"[boss] {kw} Chrome 再次断开，停止剩余关键词")
                        diag["boss"] = len(jobs)
                        diag["elapsed"] = round(time.time() - started, 1)
                        return jobs, diag
                    chrome_restarts += 1
                    diag["chrome_restarts"] = chrome_restarts
                    log(
                        f"[boss] {kw} 采集时 Chrome 断开（{type(e).__name__}: {e}），"
                        "持锁重启后继续剩余关键词"
                    )
                    try:
                        page = restart_browser(page, log=log)
                    except Exception as restart_exc:
                        diag["chrome_lost"] = True
                        diag["errors"].append(
                            f"{kw}: Chrome 重启失败：{type(restart_exc).__name__}: {restart_exc}"
                        )
                        log(f"[boss] Chrome 重启失败，停止剩余关键词：{restart_exc}")
                        diag["boss"] = len(jobs)
                        diag["elapsed"] = round(time.time() - started, 1)
                        return jobs, diag
                    continue
                attempt += 1
                if attempt <= block_retries:
                    cool = random.uniform(3, 6)
                    log(f"[boss] {kw} 页面异常（{type(e).__name__}），{cool:.0f}s 后重试")
                    time.sleep(cool)
                    continue
                diag["errors"].append(f"{kw}: {type(e).__name__}: {e}")
                log(f"[boss] {kw} 异常：{e}")
                break

        if rows:
            consecutive_blocks = 0
        jobs.extend(rows)
        diag["keywords"].append({"kw": kw, "n": len(rows)})
        log(f"[boss] {kw}: {len(rows)} 条")
        if kw != keywords[-1]:
            time.sleep(random.uniform(*delay))

    diag["boss"] = len(jobs)
    diag["elapsed"] = round(time.time() - started, 1)
    return jobs, diag


# ---------------------------------------------------------------- 岗位正文（少量、可停）
def detail_api_path(security_id: str, lid: str = "") -> str:
    """详情接口走相对路径，交给 BOSS 页面里的 fetch，不新开文档。"""
    path = f"{BOSS_DETAIL_PATH}?securityId={quote(str(security_id), safe='')}"
    if lid:
        path += "&lid=" + quote(str(lid), safe="")
    return path


def description_from_detail(data: dict | None) -> str:
    """从详情 JSON 里取出岗位正文。非成功响应返回空串。"""
    if not isinstance(data, dict) or data.get("code") not in (0, None, "0"):
        return ""
    nodes = []
    zp = data.get("zpData")
    if isinstance(zp, dict):
        info = zp.get("jobInfo")
        if isinstance(info, dict):
            nodes.append(info)
        nodes.append(zp)
    nodes.append(data)
    chunks: list[str] = []
    for node in nodes:
        text = _jd_from_mapping(node)
        if text and text not in chunks:
            chunks.append(text)
    return "\n".join(chunks)


def classify_detail_response(data) -> tuple[str, str, int | None]:
    """返回 (status, text, code)。status 为 ok / empty / login / blocked。"""
    if not isinstance(data, dict):
        return "empty", "", None
    code = data.get("code")
    message = str(data.get("message") or "")
    if code == 0:
        return "ok", description_from_detail(data), 0
    if code == 7:
        return "login", "", 7
    if code in (13, 35, 36, 37) or "异常" in message:
        try:
            numeric = int(code) if code is not None else None
        except (TypeError, ValueError):
            numeric = None
        return "blocked", "", numeric
    return "empty", "", None


def detail_enrich_allowed(diag: dict | None) -> bool:
    """搜索阶段已经撞上风控 / 掉登录 / 校验页时，不再追加详情请求。"""
    diag = diag or {}
    if diag.get("demo") or diag.get("circuit") or diag.get("verify") or diag.get("login"):
        return False
    if diag.get("preflight_ok") is False:
        return False
    for item in diag.get("blocked") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("code")) in {"13", "35", "36", "37"}:
            return False
    return True


def enrich_job_descriptions(
    page,
    jobs: list[dict],
    *,
    cap: int,
    daily_count: int,
    delay: tuple[float, float],
    threshold: float,
    rescore,
    log=None,
    fetch=None,
    sleeper=None,
    uniform=None,
) -> dict:
    """给已经过了分数线的岗位补 JD 正文，然后立刻重打分。

    只对带 securityId、且列表里还没有正文的岗位发请求，最多 ``cap`` 次。
    两次请求之间停 ``delay`` 秒（与关键词间隔同一档）。
    code=7/13/35/36/37 或登录失效：立刻停止后续详情请求，不再重试。
    没拉到正文的岗位保持原样。详情预算大于 0 时，调用方先不推这些岗位。
    """
    stats = {
        "cap": int(cap),
        "fetched": 0,
        "filled": 0,
        "stopped": "",
        "stopped_code": None,
        "passed": 0,
    }
    if cap <= 0 or not jobs:
        return stats
    if fetch is None:
        if page is None:
            stats["stopped"] = "no-page"
            return stats

        prepared = {"tab": None}

        def fetch(path):
            if prepared["tab"] is None:
                prepared["tab"] = prepare_boss_detail_tab(page, log=log)
            tab = prepared["tab"]
            if not is_boss_origin(tab_url(tab)):
                raise BossError("BOSS 详情请求需要停留在 zhipin.com 页面")
            return _fetch_in_page(tab, path)

    sleeper = sleeper or time.sleep
    uniform = uniform or random.uniform
    low, high = float(delay[0]), float(delay[1])
    if log is None:
        log = _say

    for job in jobs:
        if stats["passed"] >= int(daily_count):
            break
        needs_fetch = (
            not stats["stopped"]
            and stats["fetched"] < int(cap)
            and job.get("security_id")
            and not str(job.get("jd") or "").strip()
        )
        if needs_fetch:
            if stats["fetched"] > 0:
                sleeper(uniform(low, high))
            path = detail_api_path(str(job.get("security_id") or ""), str(job.get("lid") or ""))
            data = None
            try:
                data = fetch(path)
            except BossLoginRequired:
                stats["stopped"] = "login"
            except BossVerifyRequired:
                stats["stopped"] = "verify"
            except BossBlocked as exc:
                stats["stopped"] = f"code={exc.code}"
                stats["stopped_code"] = exc.code
            except Exception as exc:
                stats["stopped"] = type(exc).__name__
            stats["fetched"] += 1
            if not stats["stopped"]:
                status, text, code = classify_detail_response(data)
                if status in ("login", "blocked"):
                    stats["stopped"] = "login" if status == "login" else f"code={code}"
                    stats["stopped_code"] = code
                    try:
                        log(f"[boss] 岗位详情触发 {stats['stopped']}，停止继续拉 JD")
                    except Exception:
                        pass
                elif text:
                    job["jd"] = text
                    job["jd_source"] = "detail"
                    stats["filled"] += 1
        result = rescore(job)
        if isinstance(result, dict):
            job.update(result)
        if not job.get("excluded") and float(job.get("score") or 0) >= float(threshold):
            stats["passed"] += 1
    return stats


if __name__ == "__main__":
    with chrome_session():
        p = attach()
        try:
            print(json.dumps(probe(p), ensure_ascii=False, indent=2))
        finally:
            close_browser(p)
