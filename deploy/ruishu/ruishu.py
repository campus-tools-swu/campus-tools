"""SWU dormitory check-in v4 — Ruishu WAF adapter via headless Chromium.

Flow: portal login (CAS + TAC slider) → ehallxgdt 学工 app → business POSTs
issued from inside the page, which the Ruishu WAF hook signs for us.  Since
2026-12-28 the check-in lives on the 学工 platform
(``MobileJrqdController/getKqInfo.do`` and ``addKqInfo.do``); the retired
``of.swu.edu.cn`` gateway keeps answering with empty records, so the Rust
core's ``probe`` there says "今日无签到记录" no matter what happened.

A response is only trusted when it parses as JSON with ``code == "0"``, and a
submission is only reported as 签到成功 when a follow-up getKqInfo reads back
``QD_INFO.HAS_QD == "1"``.  Before that check existed, a mistyped controller
path (which answers with an HTML shell) still ended the run with 签到成功.

Writes a status record compatible with the existing notifier
(/var/lib/swu-checkin/status.json) and exits 0 on success.

Env: SWUDK_USERNAME / SWUDK_PASSWORD (or read from /etc/swu-checkin/credentials.env)
     SWUDK_STATUS_FILE (default /var/lib/swu-checkin/status.json)
     SWUDK_LOCK_FILE (default /var/lib/swu-checkin/checkin.lock)
     SWUDK_TRUSTED_HOSTS (comma-separated, default ywtb.swu.edu.cn,ehallxgdt.swu.edu.cn)
     SWUDK_TAC_BUDGET (seconds shared by every slider attempt, default 240)
     SWUDK_TAC_MAX_ATTEMPTS (captcha reloads per run, default 15)
     SWUDK_TAC_CHECK_WAIT (seconds to wait for the TAC check response, default 8)
     SWUDK_TAC_TM_MIN_SCORE (min matchTemplate score to trust the template, default 0.35)
"""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import random
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
PORTAL = "https://ywtb.swu.edu.cn/"
APP_URL = "https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/*default/index.do"
# 2026-12-28 起查寝打卡迁至学工平台（ehallxgdt）。旧的 of.swu.edu.cn 网关
# （cqtj/getTransitionByToday）已退役并恒返回空 records，不能再用它判断结果。
API_BASE = "https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/MobileJrqdController/"
# addKqInfo 拒绝同一天重复提交：code="#E101080000000"，msg 含「不可重复打卡」。
REPEAT_MARK = "重复打卡"


# Status codes (mirrors swu_checkin.status.CheckinStatus)
NO_TASK = 0
SUCCESS = 1
ALREADY_CHECKED_IN = 2
LOGIN_FAILED = 3
DATA_ERROR = 4
ON_LEAVE = 5
PROBE_PENDING = 6

# Upper bound for the whole do_tac loop so the v4 oneshot stays within the
# systemd TimeoutStartSec even when every slider attempt fails.  Budget is shared
# between attempts and drag steps; a slow TAC solve must still record its status.
TAC_BUDGET = float(os.environ.get("SWUDK_TAC_BUDGET", "240"))
# One submission per captcha picture (see do_tac), so attempts now mean
# "each picture is tried once"; 15 reloads stay well inside TimeoutStartSec.
TAC_MAX_ATTEMPTS = int(os.environ.get("SWUDK_TAC_MAX_ATTEMPTS", "15"))
# How long to wait for the /cas/check response after a drag.  The old 4 s window
# logged 10 of 15 attempts as an empty capture on 2027-01-01, which is
# indistinguishable from a rejected slide; the wait returns as soon as a body
# arrives, so widening it only costs time in runs that were failing anyway.
# Worst case per attempt is now ~4 s (picture) + ~1.2 s (drag) + 8 s (wait)
# ≈ 13 s, so 15 attempts stay inside TAC_BUDGET.
TAC_CHECK_WAIT = float(os.environ.get("SWUDK_TAC_CHECK_WAIT", "8"))
# openSliderImage_() sometimes hands back the *same* artwork; dragging it to the
# same pixel replays the same rejection (2027-01-01 logged D=106.2 three times and
# D=26.8 three times).  Stepping the target away from the identical distance turns
# those attempts into new information instead of duplicates.
REPEAT_STEPS = (5.0, -5.0, 10.0, -10.0, 15.0)
# TAC 官方校验器只接受 oriPercentage ± DEFAULT_TOLERANT(0.02) —— 按 250 px 行程算
# 就是 ±5 px。色域掩膜给出的是连通域质心，在学校那批图上常偏 5–15 px，量级刚好
# 卡在容错窗边缘，所以补一条模板匹配（社区与 ddddocr slide_match 的同一路线）作为
# 首选估计；阈值低到几乎不会否决它，真正的把关靠日志里两个估计的偏差。
TAC_TM_MIN_SCORE = float(os.environ.get("SWUDK_TAC_TM_MIN_SCORE", "0.35"))
# How far the two independent estimates may disagree (background pixels) before the
# picture counts as unreadable.  The shipped artwork renders at half scale, so 12
# background px is about the 2 % tolerance TAC itself allows.  A synthetic fixture
# proved the need: darkening the hole moved the template peak 100 px away (score
# 0.52 at the true spot, 0.735 somewhere else), so a single estimate must not be
# allowed to spend a submission on its own.
TAC_AGREE_PX = float(os.environ.get("SWUDK_TAC_AGREE_PX", "12"))

# Trusted page origins for credential handoff and business calls (P1.1).
# The portal must be reached over HTTPS on a trusted host before any credential
# is handed to the page; anything else aborts without submitting.  uaaap.swu.edu.cn
# is the CAS login host the portal redirects to, mirroring the Rust core's
# TRUSTED_SWU_HOSTS (oauth_flow.rs).
DEFAULT_TRUSTED_HOSTS = ("ywtb.swu.edu.cn", "ehallxgdt.swu.edu.cn", "uaaap.swu.edu.cn")
TRUSTED_HOSTS = (
    tuple(h.strip().lower() for h in os.environ.get("SWUDK_TRUSTED_HOSTS", "").split(",") if h.strip())
    or DEFAULT_TRUSTED_HOSTS
)

CRED_PATH = "/etc/swu-checkin/credentials.env"
TZ = ZoneInfo("Asia/Shanghai")

CHECK: list = []  # captured /cas/check response bodies
REQS: list = []  # captured business requests


def log(msg: str) -> None:
    print(msg, flush=True)


def read_creds() -> tuple[str | None, str | None]:
    """Read credentials from env or the protected credentials file."""
    user = os.environ.get("SWUDK_USERNAME", "").strip()
    pw = os.environ.get("SWUDK_PASSWORD", "").strip()
    if user and pw:
        return user, pw
    try:
        out = subprocess.run(["sudo", "-n", "cat", CRED_PATH], capture_output=True, text=True, timeout=10)
        env: dict = {}
        for line in out.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
        return env.get("SWUDK_USERNAME"), env.get("SWUDK_PASSWORD")
    except Exception as e:
        log(f"creds err: {e}")
        return None, None


def on_resp(r) -> None:
    if "/cas/check" in r.url:
        try:
            CHECK.append(r.text())
        except Exception:
            CHECK.append("<err>")
    try:
        u = r.url
        if "ehallxgdt" in u and ("Controller" in u or ".do" in u):
            method = r.request.method
            post = r.request.post_data
            body = r.text()
            REQS.append(f"{method} {u} | post={post} | resp={body[:400]}")
    except Exception:
        pass


def tac_ok(body: str) -> bool:
    """True when the TAC check response carries a token."""
    return '"code":200' in body or '"token"' in body


def find_hole(bg_src: str) -> tuple[float, float] | None:
    """Locate the slider hole in the TAC captcha background image.

    Two passes: the strict colour mask that suits the school's usual artwork,
    then a looser mask for the darker or noisier backgrounds where the strict
    pass finds nothing.  Relying on the strict pass alone missed the hole in
    58 % of the attempts recorded before 2026-12-31, and every miss burned a
    whole captcha reload.
    """
    import cv2
    import numpy as np

    try:
        img = cv2.imdecode(np.frombuffer(base64.b64decode(bg_src.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    if img is None:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    s, v = hsv[..., 1], hsv[..., 2]
    passes = (
        (((s < 45) & (v > 130) & (v < 208)), (45, 170, 45, 170, 2200)),
        (((s < 70) & (v > 100) & (v < 225)), (30, 200, 30, 200, 1200)),
    )
    for cond, (wmin, wmax, hmin, hmax, amin) in passes:
        mask = cond.astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, _labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
        best = None
        for i in range(1, n):
            x, y, w, h = stats[i][:4]
            area = int(stats[i][4])
            if wmin <= w <= wmax and hmin <= h <= hmax and area > amin:
                if best is None or area > best[2]:
                    best = (float(cents[i][0]), float(cents[i][1]), float(area))
        if best is not None:
            return best
    return None


def find_hole_template(bg_src: str, piece_src: str) -> tuple[float, float, float] | None:
    """Locate the hole by matching the slider piece against the background.

    Same route the community settled on (and what ``ddddocr.slide_match`` does):
    Canny both images, one ``matchTemplate(TM_CCOEFF_NORMED)``, read the peak of
    ``minMaxLoc``.  Edges are compared rather than colours, so the school's gradients
    and noise do not move the peak the way they move a colour mask.  The score is
    returned on purpose — ddddocr throws it away, and we need it: TAC only accepts
    ``oriPercentage ± 0.02``, so a weak peak should cost a picture reload, not a
    submission.  Returns the hole centre in background pixels plus the score.
    """
    import cv2
    import numpy as np

    def decode(src: str, keep_alpha: bool = False):
        # 只吃 data: URL：https 图标也会被 split(",") 切出一段垃圾再被宽容的 b64decode
        # 混过去，最后由 imdecode 抛异常——异常曾经把「选错了图」伪装成「图读不出来」，
        # 于是 tm=None 挂了 15 次也没人看得见原因（2027-01-02）。
        head, sep, rest = src.partition(",")
        if not sep or not head.startswith("data:"):
            return None
        try:
            raw = base64.b64decode(rest)
            flag = cv2.IMREAD_UNCHANGED if keep_alpha else cv2.IMREAD_COLOR
            return cv2.imdecode(np.frombuffer(raw, np.uint8), flag)
        except Exception:
            return None

    bg = decode(bg_src) if isinstance(bg_src, str) else None
    piece = decode(piece_src, keep_alpha=True) if isinstance(piece_src, str) else None
    if bg is None or piece is None:
        log("tm=None: 解码失败（背景或小图）")
        return None
    # tianai 的 templateImage 常见形态是「与背景同高的透明画布上摆一块拼图」，直接当
    # 模板会被下面那道「模板不得大于背景」的守卫拒掉；按 alpha 包围盒裁出拼图本体。
    if piece.ndim == 3 and piece.shape[2] == 4:
        alpha = piece[..., 3]
        ys, xs = np.where(alpha > 8)
        if xs.size > 8 and ys.size > 8:
            piece = piece[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1, :3]
        else:
            piece = piece[..., :3]
    if piece.ndim == 2:
        piece = cv2.cvtColor(piece, cv2.COLOR_GRAY2BGR)
    bg_edge = cv2.Canny(cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY), 100, 200)
    piece_edge = cv2.Canny(cv2.cvtColor(piece, cv2.COLOR_BGR2GRAY), 100, 200)
    ph, pw = piece_edge.shape[:2]
    if ph < 8 or pw < 8 or ph >= bg_edge.shape[0] or pw >= bg_edge.shape[1]:
        log(f"tm=None: 小图 {pw}x{ph} 对背景 {bg_edge.shape[1]}x{bg_edge.shape[0]} 不可用")
        return None
    res = cv2.matchTemplate(bg_edge, piece_edge, cv2.TM_CCOEFF_NORMED)
    _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(res)
    return (max_loc[0] + pw / 2.0, max_loc[1] + ph / 2.0, float(max_val))


JS_TAC_PIECE_SRC = """() => {
    // tianai 的 SDK 把滑块小图放在 #tianai-captcha-slider-move-img
    // （loadCaptchaForData: sliderImg.attr("src", data.data.templateImage)），
    // 两张都是 data: URL。只认 data: 是这次的关键：页面上任何 https 图标（校徽、
    // 头像）都会被 base64 解码成垃圾，而模板匹配需要它的真实像素。
    // 2027-01-02 实测：按「第一张比背景小的 img」挑，15/15 次 tm=None。
    const bg = document.getElementById('tianai-captcha-slider-bg-img');
    const isData = (el) => el && el.src && el.src.startsWith('data:');
    const move = document.getElementById('tianai-captcha-slider-move-img');
    if (isData(move)) return move.src;
    // 旧版构建没有那个 id：退回「比背景小的第一张 data: 图」，仍然不要背景本身
    // （背景自己当模板会在 x=0 得满分，比没有估计更糟）。
    const imgs = Array.from(document.querySelectorAll('img')).filter(
        (el) =>
            isData(el) &&
            el !== bg &&
            (!bg || !bg.naturalWidth || el.naturalWidth < bg.naturalWidth)
    );
    return imgs.length ? imgs[0].src : null;
}"""


JS_TAC_GEOMETRY = """() => {
    const bg = document.getElementById('tianai-captcha-slider-bg-img');
    const btn = document.getElementById('tianai-captcha-slider-move-btn');
    if (!bg || !btn) return null;
    const rect = (el) => {
        const r = el.getBoundingClientRect();
        return {x: r.x, y: r.y, w: r.width, h: r.height};
    };
    return {nw: bg.naturalWidth || 0, nh: bg.naturalHeight || 0, bg: rect(bg), btn: rect(btn)};
}"""


def slider_drag_distance(hole_x: float, natural_w: float, shown_w: float) -> float | None:
    """Map the hole's x in background pixels to the CSS pixels the mouse must travel.

    The captcha artwork ships 600 px wide and is displayed at half that, so the
    factor happens to be 0.5 — but it has to be measured, not assumed: the old
    code hardcoded it and then swept ±40 px on one picture, while tianai had
    already swapped that picture out after the first rejected slide.
    """
    if natural_w <= 0 or shown_w <= 0:
        return None
    scale = shown_w / natural_w
    if not 0.2 <= scale <= 2.0:
        return None
    return hole_x * scale


def drag_slider(pg, btn: dict, dest: float, rng) -> None:
    """Drag the slider *dest* CSS px with human-ish easing, jitter and a correction."""
    cx = btn["x"] + btn["w"] / 2.0
    cy = btn["y"] + btn["h"] / 2.0
    steps = rng.randint(18, 26)
    pg.mouse.move(0, 0)
    pg.mouse.move(cx, cy)
    pg.mouse.down()
    pg.wait_for_timeout(rng.randint(40, 90))
    for i in range(1, steps + 1):
        t = i / float(steps)
        ease = 1.0 - (1.0 - t) ** 3
        pg.mouse.move(cx + dest * ease, cy + rng.uniform(-1.5, 1.5))
        pg.wait_for_timeout(rng.randint(9, 24))
    pg.mouse.move(cx + dest + rng.uniform(3.0, 7.0), cy + rng.uniform(-1.0, 1.0))
    pg.wait_for_timeout(rng.randint(60, 120))
    pg.mouse.move(cx + dest, cy + rng.uniform(-0.8, 0.8))
    pg.wait_for_timeout(rng.randint(60, 140))
    pg.mouse.up()


def wait_tac_result(pg, timeout_s: float = 4.0) -> str:
    """Return the first non-empty TAC check body captured after the drag.

    The poll must yield through Playwright (`page.wait_for_timeout`): a plain
    `time.sleep` starves the sync event loop, `on_resp` never runs and every
    capture comes back empty — which then reads as a rejected slide.  The old
    code's single glance after 1.3 s left half of the captures empty too.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for body in CHECK:
            if body and body != "<err>":
                return body
        pg.wait_for_timeout(150)
    for body in CHECK:
        if body and body != "<err>":
            return body
    return ""


def do_tac(pg) -> bool:
    """Solve the TAC slider: one submission per captcha picture, then reload it."""
    started = time.monotonic()
    rng = random.Random()
    reloads = 0
    last_bg: str | None = None
    repeats = 0
    for attempt in range(1, TAC_MAX_ATTEMPTS + 1):
        if time.monotonic() - started >= TAC_BUDGET:
            log(f"do_tac budget {TAC_BUDGET:.0f}s exhausted after {attempt - 1} attempts")
            break
        pg.evaluate("() => { try { openSliderImage_(); } catch (e) {} }")
        geo = None
        for _ in range(12):  # up to ~4 s for the new picture to decode
            pg.wait_for_timeout(350)
            geo = pg.evaluate(JS_TAC_GEOMETRY)
            if geo and geo.get("nw"):
                break
        src = pg.evaluate(
            "() => { const b = document.getElementById('tianai-captcha-slider-bg-img'); return b ? b.src : null; }"
        )
        hole = find_hole(src) if src else None
        piece = pg.evaluate(JS_TAC_PIECE_SRC)
        if isinstance(piece, str):
            piece_kind = "data" if piece.startswith("data:") else f"url:{piece[:24]}"
        else:
            piece_kind = "none" if not piece else f"bad:{type(piece).__name__}"
        tm = find_hole_template(src, piece) if src and piece else None
        last_chance = attempt == TAC_MAX_ATTEMPTS
        if not geo or not (hole or tm):
            reloads += 1
            log(f"tac attempt={attempt} hole=None piece={piece_kind} reloads={reloads}")
            continue
        # 两个独立估计（色域掩膜 + 模板匹配）一致的读数才值得花一次提交：TAC 只接受
        # oriPercentage ± 0.02，任一路偏 10 px 就是一次白提交；不一致只损失一次换图。
        # 最后一次机会无条件拖，避免出现「整轮一次都没拖」的空转。
        est = "mask"
        delta = None
        # 分数不可信的模板读数**不该有否决权**：01:23 的实测里模板只有 0.07–0.16
        # （阈值 0.35），却把唯一还能用的掩膜连续 14 次挡在提交之外，一轮 15 张只拖了
        # 1 次。低分就当它不存在；门控只在模板可信时生效。
        if tm is not None and tm[2] < TAC_TM_MIN_SCORE:
            log(f"tac attempt={attempt} tm={tm[0]:.1f}/{tm[2]:.2f} 低于阈值 — 丢弃，不否决掩膜")
            tm = None
        if tm is not None and hole is not None:
            delta = abs(tm[0] - hole[0])
            if delta <= TAC_AGREE_PX and tm[2] >= TAC_TM_MIN_SCORE:
                est = "tm"
            elif not last_chance:
                log(
                    f"tac attempt={attempt} disagree={delta:.1f} "
                    f"tm={tm[0]:.1f}/{tm[2]:.2f} mask={hole[0]:.1f} — 换图，不提交"
                )
                reloads += 1
                continue
        elif tm is not None:
            est = "tm"
        if est == "tm":
            hole = (tm[0], tm[1])
        dest = slider_drag_distance(hole[0], float(geo.get("nw") or 0), float(geo["bg"]["w"]))
        if dest is None:
            dest = hole[0] * 0.5  # documented fallback: the artwork renders at half scale
            log(f"tac attempt={attempt} geometry unusable — falling back to half scale")
        # Identity of the picture, not its URL: TAC hands over a data: URL, so a
        # matching hash means openSliderImage_() gave back artwork we already tried.
        bg = hashlib.md5(src.encode("utf-8")).hexdigest()[:8] if src else None
        if bg is not None and bg == last_bg:
            repeats += 1
            step = REPEAT_STEPS[(repeats - 1) % len(REPEAT_STEPS)]
            dest = max(12.0, dest + step)
        else:
            repeats = 0
        last_bg = bg
        CHECK.clear()
        drag_slider(pg, geo["btn"], dest, rng)
        body = wait_tac_result(pg, timeout_s=TAC_CHECK_WAIT)
        tm_part = f"{tm[0]:.1f}/{tm[2]:.2f}" if tm else "None"
        delta_part = f" delta={delta:.1f}" if delta is not None else ""
        log(
            f"tac attempt={attempt} D={dest:.1f} est={est}{delta_part} tm={tm_part} "
            f"piece={piece_kind} bg={bg}{' repeat' if repeats else ''} check={body[:110]}"
        )
        if tac_ok(body):
            log(f"TAC SUCCESS D={dest:.1f}")
            return True
    return False


MAX_ATTEMPTS = 10


# contracts/checkin-status-v1.json 规定每个状态码在 status.json 里必须写它的**规范消息**。
# Rust 侧 parse_run_status 逐字比对（message == CheckinStatus::message()），一条对不上
# 就整份文件读不出来：2027-01-01 通知器因此报「没有读取到今天的任务结果」，而那天 21:51
# 其实已经签到成功 —— 我们写的是 `滑块校验失败` 而不是 `网络错误或数据异常`。
CANONICAL_MESSAGE: dict[int, str] = {
    NO_TASK: "今日无签到记录",
    SUCCESS: "签到成功",
    ALREADY_CHECKED_IN: "已签到",
    LOGIN_FAILED: "登录失败",
    DATA_ERROR: "网络错误或数据异常",
    ON_LEAVE: "请假期间无需签到",
    PROBE_PENDING: "检测到待签到任务（未提交）",
}


def status_row(row: dict) -> dict:
    """Rebuild one attempt with exactly the three contract keys and a canonical message.

    ``parse_run_status`` rejects the whole file unless every row carries exactly
    ``at`` / ``code`` / ``message`` and the message matches its code verbatim, so a
    helpful detail string is worse than no detail string: it blinds the notifier and
    the Rust reader for the rest of the day.  Details belong in the journal.
    """
    try:
        code = int(row.get("code"))
    except (TypeError, ValueError):
        code = DATA_ERROR
    return {
        "at": row.get("at") or datetime.now(TZ).isoformat(),
        "code": code,
        "message": CANONICAL_MESSAGE.get(code, str(row.get("message") or "")),
    }


def record_status(code: int, message: str) -> bool:
    """Append one attempt to the day's status record and return True on success.

    Mirrors swu_platform::storage::record_run_status: the record keeps the same
    date, appends the attempt, caps the list at MAX_ATTEMPTS (dropping the
    oldest), and marks ``successful`` when any attempt is a successful check-in.
    ``ProbePending`` is not a terminal status and is never persisted.
    """
    status_file = os.environ.get("SWUDK_STATUS_FILE", "/var/lib/swu-checkin/status.json")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    row = status_row({"at": datetime.now(TZ).isoformat(), "code": code, "message": message})
    payload: dict = {"date": today, "attempts": [row]}
    try:
        with open(status_file, encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and old.get("date") == today and isinstance(old.get("attempts"), list):
            # 旧行也重建一遍：文件里只要残留一条非规范消息，读取方就一直看不见今天的结果。
            carried = [status_row(r) for r in old["attempts"] if isinstance(r, dict)]
            payload["attempts"] = (carried + [row])[-MAX_ATTEMPTS:]
    except Exception:
        pass
    payload["successful"] = any(a.get("code") in (SUCCESS, ALREADY_CHECKED_IN, ON_LEAVE) for a in payload["attempts"])
    tmp = status_file + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.chmod(tmp, 0o640)
        os.replace(tmp, status_file)
        log(f"status recorded: [{row['at']}] code={code} {row['message']}")
        if message != row["message"]:
            log(f"status detail: {message}")
        return True
    except Exception as e:
        log(f"status write failed: {e}")
        return False


def finish(code: int, message: str, rc: int) -> int:
    """Record the terminal status and return the process exit code.

    Returns 1 when the status write fails so a missing or stale record is
    distinguishable from a successful run (P2.7).
    """
    if not record_status(code, message):
        log("finish: status write failed")
        return 1
    return rc


def day_is_recorded(payload: dict, today: str) -> bool:
    """True when *payload* is today's record and already holds a successful end state."""
    if not isinstance(payload, dict) or payload.get("date") != today:
        return False
    attempts = payload.get("attempts")
    if not isinstance(attempts, list):
        return False
    return any(isinstance(a, dict) and a.get("code") in (SUCCESS, ALREADY_CHECKED_IN, ON_LEAVE) for a in attempts)


def already_recorded_today() -> bool:
    """Slot guard: once the day is settled, later slots skip instead of re-logging in.

    Five evening slots would otherwise mean five headless logins per night after
    an early success.  Set `SWUDK_SKIP_IF_DONE=0` to keep probing the platform.
    """
    if os.environ.get("SWUDK_SKIP_IF_DONE", "1").strip() == "0":
        return False
    status_file = os.environ.get("SWUDK_STATUS_FILE", "/var/lib/swu-checkin/status.json")
    try:
        with open(status_file, encoding="utf-8") as f:
            return day_is_recorded(json.load(f), datetime.now(TZ).strftime("%Y-%m-%d"))
    except Exception:
        return False


def trusted_origin(url: str) -> bool:
    """True when *url* is HTTPS on a trusted host (P1.1)."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = parsed.hostname or ""
    return host in TRUSTED_HOSTS


def leave_records(page) -> tuple[int | None, int]:
    """Fetch the leave record set; returns (approved_count, malformed_count).

    Mirrors swu_core::api_models::LeaveRecords.  Unknown entries are counted as
    malformed so a partial parse never hides an active leave.
    """
    approved = 0
    malformed = 0
    try:
        out = page.evaluate(
            """async () => {
            const r = await fetch('/gateway/fighter-baida/api/xsqjxj/listSelfLeaveData?page=1&size=100',
                                  {credentials: 'include'});
            return {status: r.status, body: await r.text()};
        }"""
        )
        status = out.get("status")
        if status != 200:
            # The xgdt origin does not serve this retired gateway path (404):
            # leave state stays unknown, so protection is skipped rather than faked.
            log(f"leave endpoint status={status} — leave protection skipped")
            return approved, malformed
        data = json.loads(out.get("body"))
        rows = data.get("data") or []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                malformed += 1
                continue
            if row.get("lcztmc") == "已同意":
                approved += 1
    except Exception as e:
        log(f"leave fetch failed: {e}")
        malformed += 1
    return approved, malformed


# ── 学工平台业务接口（2026-12-28 迁移后） ──────────────────────────────────
JS_POST = """async (a) => new Promise((resolve) => {
    const x = new XMLHttpRequest();
    x.open('POST', a.u);
    x.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded;charset=UTF-8');
    x.timeout = 20000;
    x.onload = () => resolve({status: x.status, body: x.responseText});
    x.onerror = () => resolve({status: 0, body: ''});
    x.ontimeout = () => resolve({status: 0, body: ''});
    x.send(a.b);
})"""


def encode_form(payload: dict) -> str:
    """The platform takes one `data` field holding urlencoded JSON."""
    return "data=" + urllib.parse.quote(json.dumps(payload, ensure_ascii=False), safe="")


def parse_api_response(out: dict) -> dict:
    """Normalise a page-side POST result into {http, json_ok, code, msg, data, raw}.

    Anything that is not JSON — typically the Ruishu challenge page, or the HTML
    shell the app returns for a mistyped controller path — comes back with
    json_ok=False so the caller fails loudly instead of reporting a check-in
    that was never submitted.
    """
    raw = out.get("body") or ""
    resp = {"http": out.get("status"), "json_ok": False, "code": None, "msg": "", "data": None, "raw": raw}
    try:
        parsed = json.loads(raw)
    except Exception:
        return resp
    if not isinstance(parsed, dict):
        return resp
    resp["json_ok"] = True
    resp["code"] = parsed.get("code")
    resp["msg"] = str(parsed.get("msg") or "").strip()
    resp["data"] = parsed.get("data")
    return resp


def api_post(page, endpoint: str, payload: dict) -> dict:
    """POST `data=<json>` to the xgdt controller from inside the page (WAF-signed)."""
    out = page.evaluate(JS_POST, {"u": API_BASE + endpoint, "b": encode_form(payload)})
    return parse_api_response(out if isinstance(out, dict) else {})


def get_kq_info(page, tries: int = 3, settle_ms: int = 4000) -> dict:
    """Read today's check-in state, retrying while the app finishes settling.

    Straight after the CAS redirect chain — or after a Ruishu re-challenge — the
    first XHR can come back with status 0 because the page is not properly on the
    app origin yet.  A second try after a pause, and a third after re-entering the
    app, turn that transient into a retry instead of a nightly failure.
    """
    resp: dict = {}
    for attempt in range(1, tries + 1):
        if attempt > 1:
            page.wait_for_timeout(settle_ms)
            if attempt > 2:
                page.goto(APP_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(settle_ms)
        resp = api_post(page, "getKqInfo.do", {})
        if resp.get("json_ok"):
            return resp
        log(f"getKqInfo try={attempt} http={resp.get('http')} len={len(resp.get('raw') or '')} — retrying")
    return resp


def _section(resp: dict, key: str) -> dict:
    """Read one dict section of a parsed getKqInfo payload, tolerating JSON strings."""
    data = resp.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}
    sec = data.get(key)
    if isinstance(sec, str):
        try:
            sec = json.loads(sec)
        except Exception:
            return {}
    return sec if isinstance(sec, dict) else {}


def api_ok(resp: dict) -> bool:
    """True when the platform answered with its success code."""
    return bool(resp.get("json_ok")) and str(resp.get("code")) == "0"


def has_checked_in(resp: dict) -> bool:
    """True when QD_INFO.HAS_QD says today is already recorded."""
    return str(_section(resp, "QD_INFO").get("HAS_QD", "")) == "1"


def verify_submission(page, tries: int = 3, settle_ms: int = 3000) -> dict:
    """Re-read today's record after a submit, waiting for the platform to settle.

    `get_kq_info` stops as soon as the response parses, which is right for a
    status query and wrong here: the platform can answer `code == "0"` with
    `HAS_QD` still `"0"` for a moment after `addKqInfo` was accepted (write lag,
    or an intermediate state after a Ruishu re-challenge).  Polling on the
    *record* rather than on transport success keeps a lagging read-back from
    being recorded as a failed night and a wrong 23:35 notification.
    """
    resp: dict = {}
    for attempt in range(1, tries + 1):
        if attempt > 1:
            page.wait_for_timeout(settle_ms)
        resp = api_post(page, "getKqInfo.do", {})
        if has_checked_in(resp):
            return resp
        log(f"verify try={attempt} http={resp.get('http')} code={resp.get('code')!r} — 记录尚未可见")
    return resp


def in_window(resp: dict) -> bool:
    """True when CONFIG_INFO.IN_TIME marks the 21:00–23:30 window as open."""
    return str(_section(resp, "CONFIG_INFO").get("IN_TIME", "")) == "1"


def window_label(resp: dict) -> str:
    """Human-readable check-in window for status messages."""
    cfg = _section(resp, "CONFIG_INFO")
    return f"{cfg.get('DKKSSJ', '?')}-{cfg.get('DKJSSJ', '?')}"


def first_place(resp: dict) -> dict | None:
    """Build the addKqInfo payload from the first DD_LIST entry.

    The listing spells the address ``QDDD`` while the submit field is ``QDDZ``;
    the coordinates and the location code are what the platform validates
    against the 200 m radius it reports as ``YXFW``.
    """
    data = resp.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None
    rows = data.get("DD_LIST") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    place = {
        "DDDM": row.get("DDDM"),
        "QDDZ": row.get("QDDD") or row.get("QDDZ"),
        "JDZB": row.get("JDZB"),
        "WDZB": row.get("WDZB"),
    }
    if not all([place["DDDM"], place["JDZB"], place["WDZB"]]):
        return None
    return place


def is_repeat_rejection(resp: dict) -> bool:
    """True when addKqInfo refused because today is already signed.

    The platform answers ``code="#E101080000000"`` with
    " 未获取到应打卡任务，不可重复打卡！" — a business rejection, not a
    transport failure, and not a reason to mark the evening as broken.
    """
    return REPEAT_MARK in str(resp.get("msg") or "")


def main() -> int:
    started = time.monotonic()
    if already_recorded_today():
        log("today is already recorded — nothing to do")
        return 0
    user, pw = read_creds()
    if not user or not pw:
        log("no credentials")
        return finish(LOGIN_FAILED, "缺少凭据", LOGIN_FAILED)

    lock_fd = None
    try:
        import fcntl

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
            ctx.set_default_timeout(30_000)
            page = ctx.new_page()
            page.on("response", on_resp)

            # P1.1: the portal must be reached over HTTPS on a trusted host
            # before any credential is handed to the page.
            pg = page.goto(PORTAL, wait_until="domcontentloaded")
            if not trusted_origin(pg.url):
                log(f"untrusted origin {pg.url!r} — aborting before credential handoff")
                return finish(LOGIN_FAILED, "不可信来源", LOGIN_FAILED)

            # P2.6: single-writer lock on the shared status file.
            lock_path = os.environ.get("SWUDK_LOCK_FILE", "/var/lib/swu-checkin/checkin.lock")
            try:
                lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o640)
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                if e.errno == errno.EWOULDBLOCK:
                    # Another writer holds the lock: this is a skip, not an
                    # error, so the oneshot exits 0 and systemd does not mark
                    # the unit failed.
                    log("another writer holds the lock — skipping")
                    return 0
                raise

            # Fill the login form via evaluate (the CAS form lives inside the
            # portal page; page.fill cannot reach it reliably), then solve TAC
            # and submit #loginForm, exactly as the proven v3 flow does.
            filled = page.evaluate(
                """(args) => {
                const [user, pw] = args;
                let n = 0;
                document.querySelectorAll('input').forEach(el => {
                    const idl = (el.id || '').toLowerCase();
                    const nl = (el.name || '').toLowerCase();
                    if (idl.indexOf('username') >= 0 || nl.indexOf('username') >= 0
                            || idl.indexOf('loginid') >= 0 || nl.indexOf('loginid') >= 0) {
                        el.value = user; n++;
                    } else if (idl.indexOf('password') >= 0 || nl.indexOf('password') >= 0) {
                        el.value = pw; n++;
                    }
                });
                return n;
            }""",
                [user, pw],
            )
            log(f"filled={filled}")

            ok = do_tac(page)
            if not ok:
                log("TAC failed")
                return finish(DATA_ERROR, "滑块校验失败", DATA_ERROR)

            # The page submits #loginForm itself on TAC success; give it a moment
            # and make sure the browser leaves the CAS login page before going on.
            try:
                page.evaluate("() => { try { document.getElementById('loginForm').submit(); } catch (e) {} }")
            except Exception:
                pass
            page.wait_for_timeout(4000)

            # Go to the app; the CAS redirect chain finishes there.
            page.goto(APP_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(8000)
            if not trusted_origin(page.url):
                log(f"untrusted origin {page.url!r} after login — aborting")
                return finish(LOGIN_FAILED, "登录后来源不可信", LOGIN_FAILED)
            # Log origin and path only — never the query, which can carry a ticket
            # — so a later `http=0` business call can be told from a wrong-origin one.
            landed = urllib.parse.urlparse(page.url)
            log(f"app origin={landed.scheme}://{landed.netloc}{landed.path}")

            # P1.4: leave protection before submitting, in the app context where
            # the leave endpoint resolves.  Unknown leave state is a write
            # rejection; an active leave skips the submit.
            approved, malformed = leave_records(page)
            if malformed:
                log(f"leave records malformed={malformed} — refusing to write")
                return finish(DATA_ERROR, "请假记录解析异常", DATA_ERROR)
            if approved:
                log(f"active leave approved={approved} — skipping submit")
                return finish(ON_LEAVE, "请假中", ON_LEAVE)

            # Business calls: the controller wants POST with `data=<json>`.  Only a
            # JSON body carrying code "0" counts, and the submit is confirmed by
            # re-reading HAS_QD, so an HTML shell can no longer masquerade as
            # a successful check-in.
            info = get_kq_info(page)
            log(f"getKqInfo http={info['http']} len={len(info['raw'])} code={info['code']!r} msg={info['msg']!r}")
            if not api_ok(info):
                return finish(DATA_ERROR, f"查询签到状态失败({info['code']})", DATA_ERROR)
            if has_checked_in(info):
                log("HAS_QD=1 — today is already recorded")
                return finish(ALREADY_CHECKED_IN, "今日已打卡", 0)
            if not in_window(info):
                log(f"outside the check-in window {window_label(info)}")
                return finish(NO_TASK, f"不在打卡时段（{window_label(info)}）", 0)
            place = first_place(info)
            if place is None:
                return finish(DATA_ERROR, "没有可用的打卡地点", DATA_ERROR)

            res = api_post(page, "addKqInfo.do", place)
            log(f"addKqInfo http={res['http']} len={len(res['raw'])} code={res['code']!r} msg={res['msg']!r}")
            if is_repeat_rejection(res):
                log("platform reports today as already signed")
                return finish(ALREADY_CHECKED_IN, "今日已打卡", 0)
            verify = verify_submission(page)
            if api_ok(res) and has_checked_in(verify):
                log(f"elapsed={time.monotonic() - started:.1f}s status={SUCCESS}")
                return finish(SUCCESS, "签到成功", 0)
            if has_checked_in(verify):
                # 提交被拒但记录已存在（例如本人在手机上刚手动签过）。
                return finish(ALREADY_CHECKED_IN, "今日已打卡", 0)
            if api_ok(res):
                # 学校已受理但回查没等到记录：留作未定，让后续时点重新确认，
                # 不把平台延迟当成「今晚失败」。
                log("submit accepted but the read-back stayed unconfirmed — leaving the day unsettled")
                return finish(DATA_ERROR, "提交已受理，待平台确认", DATA_ERROR)
            return finish(DATA_ERROR, f"提交未被记录({res['code']})", DATA_ERROR)
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
