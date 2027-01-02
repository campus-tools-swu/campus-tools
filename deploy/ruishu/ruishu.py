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
     SWUDK_TAC_BUDGET (seconds shared by every slider attempt, default 300)
     SWUDK_TAC_MAX_ATTEMPTS (captcha reloads per run, default 25)
     SWUDK_TAC_CHECK_WAIT (seconds to wait for the TAC check response, default 8)
     SWUDK_TAC_TM_MIN_SCORE (仅日志参考：模板分数低于它说明路线失效, default 0.35)
     SWUDK_TAC_EDGE_MIN_RING_CHROMA (洞外一圈彩度低于此值则不可判, default 4)
     SWUDK_TAC_EDGE_Y_SLACK (洞顶 y 相对 alpha 的容差行数, default 3)
     SWUDK_TAC_DRAG_MODE (js = 在元素上派发事件, mouse = Playwright 真鼠标, default js)
     SWUDK_TAC_OFFSET_LADDER (逗号分隔的 CSS px 偏移, 按尝试轮换, 用于量系统偏差, default 空)
     SWUDK_TAC_DEST_MULTIPLIERS (逗号分隔的位移乘数, 按尝试轮换, 用于量比例错, default 1.0)
     SWUDK_TAC_SAMPLE_DIR (设置后把每次尝试的真图落盘, 用于离线复盘)
     SWUDK_TAC_DUMP_JS (非空则把登录页里涉及 TAC 校验的脚本片段打日志)
     SWUDK_TAC_HTTP_TRY (非空则滑块拖败后改用纯 JSON 的 check 接口：自己取图、自己估、
       同一道题连提 SWUDK_TAC_HTTP_OFFSETS 个候选位移，最多 TAC_HTTP_ROUNDS 道题)
     SWUDK_TAC_HTTP_OFFSETS (逗号分隔的背景像素偏移, 默认 0,-60,60,-30,30)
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
TAC_BUDGET = float(os.environ.get("SWUDK_TAC_BUDGET", "300"))
# One submission per captcha picture (see do_tac), so attempts now mean
# "each picture is tried once"; 15 reloads stay well inside TimeoutStartSec.
TAC_MAX_ATTEMPTS = int(os.environ.get("SWUDK_TAC_MAX_ATTEMPTS", "25"))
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
# 模板匹配（社区与 ddddocr slide_match 的同一路线）从 2027-01-02 起**只写日志**：学校这批
# 图上它的分数只有 0.07–0.16（洞是半透明灰罩、小图是原图内容，边缘根本不同源），却一度拿过
# 否决权，把真正可用的彩度估计连挡 14 次。留着函数是因为它是廉价的漂移报警器——`tm=` 一旦
# 跳到 0.6+，说明学校改了渲染方式，那时值得重看整套判据。
TAC_TM_MIN_SCORE = float(os.environ.get("SWUDK_TAC_TM_MIN_SCORE", "0.35"))
# 洞落在天空/水面上时「彩度压制度」没有意义（洞内外彩度都≈0），用这道下限把它判为不可读
TAC_EDGE_MIN_RING_CHROMA = float(os.environ.get("SWUDK_TAC_EDGE_MIN_RING_CHROMA", "4"))
# alpha 顶边即洞的顶边，只允许几行渲染误差；放开就等于把二维搜索放回搜索空间
TAC_EDGE_Y_SLACK = int(os.environ.get("SWUDK_TAC_EDGE_Y_SLACK", "3"))
# 提交时在算出的位移上再叠一个常数偏移（CSS px），逗号分隔的阶梯按次轮换：连拒时哪一档
# 开始通过，就把「估计器有没有系统偏差、偏多少」直接量出来（服务端容错 ±12 px，阶梯步长
# 取 20 px 略大于容错窗才分得开）。空 = 不偏移。
# 估计器开关：wash = 按灰罩轮廓 + 抹平度（见 find_hole_wash）；edge = 老的「彩度压制」。
# 2027-01-02 线上 A/B：wash 34 次提交过 3 次（9 %），edge 同口径 1/54（1.9 %），随机地板 3.3 %；
# 单轮全失败的概率从 0.75 降到 0.24（按 15 次/轮算），所以默认翻到 wash，edge 留作回退。
TAC_ESTIMATOR: str = os.environ.get("SWUDK_TAC_ESTIMATOR", "wash").strip() or "wash"
TAC_OFFSET_LADDER: tuple = tuple(
    float(x) for x in os.environ.get("SWUDK_TAC_OFFSET_LADDER", "").replace(" ", "").split(",") if x
)
# 位移乘数，按提交轮换。加法阶梯测不到「比例错」：若服务端/SDK 的宽度基准与我们差 2 倍，
# 只有 k=2 那几次的百分比才对得上。默认 (1.0,) = 不缩放。
TAC_DEST_MULTIPLIERS: tuple = tuple(
    float(x) for x in os.environ.get("SWUDK_TAC_DEST_MULTIPLIERS", "1.0").replace(" ", "").split(",") if x
)
# 拖拽通路：js = 在元素上直接派发事件（默认）；mouse = Playwright 真鼠标（留着 A/B）
TAC_DRAG_MODE = os.environ.get("SWUDK_TAC_DRAG_MODE", "js").strip().lower()
# 形状补边宽度：必须大于 ring 的膨胀半径（7x7 → 3），否则贴边的形态学会失真
_EDGE_PAD = 6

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
REQ: list = []  # 拖之后真的发出的 check **请求**（响应可能没回来）——用来区分「SDK 没提交」
WASH_CANDS: list = []  # 新估计器的头两名候选 [x, 分]：真洞 / 混淆罩，只用于日志
REQ_HEADERS: list = []  # 学校自己那次 check 的头，逐头对照用（x-referer 就是这么发现的）
LAST_POST: list = []  # 最近一次 check 请求体的原文（只留一条），配合 sdk 快照存样本用
REQ_BODIES: list = []  # 学校自己那次 check 的**完整请求体**：原样重放一次，好分清 500 是 body 不对还是通道不对
TRAFFIC: list = []  # 拖拽窗口内页面发出的**所有**请求，用于回答「没提交时 SDK 在干什么」
FETCH: list = []  # 最近一次取图响应的 (id, 图片 md5)，用来验证「我们估的图」和「提交时的 id」同不同源
SEEN_URLS: set = set()  # 出现过的 check 端点，只用于一次性确认学校的 URL 形状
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


def on_req(r) -> None:
    """记录请求本身：`cap=0` 但 `req>0` 说明请求发了却没等到响应（多半被换图打断）。"""
    url = r.url
    if "captcha" in url.lower() or "slider" in url.lower() or "tac" in url.lower():
        path = url.split("?", 1)[0].rsplit("/", 3)
        TRAFFIC.append(f"{r.method} {'/'.join(path[-2:])}")
    if "check" in url.lower():
        REQ.append(r.method)
        path = url.split("?", 1)[0]
        if path not in SEEN_URLS:
            SEEN_URLS.add(path)
            log(f"tac check endpoint: {path}")
        # 请求体是这件事里唯一的「服务端看到什么」证据：判定式是
        # (lastTrack.x - firstTrack.x) / bgImageWidth，而 bgImageWidth 是 SDK 在图片 load
        # 回调里用 jQuery 的 bgImg.width() 取的——面板当时藏着就可能是 0 或自然宽 600，
        # 那时我们按 300 折算的位移会被整体判歪，光看 4001 分不出这两种。
        # 学校那次 check 为什么拿得到 JSON、我们同一 URL 却拿 500 + 一整页登录 HTML？差异只在
        # 请求头：这里有学校自己加的 `x-referer`，还有瑞数那个**名字随机**的头（如
        # `zuy2fawz: aEndj2qAqWxd_...`）。所以学校和我们各打一条，逐头对照。
        if len(REQ_HEADERS) < 4:
            try:
                hdr = {k.lower(): str(v)[:52] for k, v in dict(r.headers).items()}
            except Exception:
                hdr = {}
            skip = {
                "cookie",
                "user-agent",
                "accept",
                "accept-encoding",
                "accept-language",
                "connection",
                "host",
                "content-length",
                "sec-ch-ua",
                "sec-ch-ua-mobile",
                "sec-ch-ua-platform",
            }
            REQ_HEADERS.append({k: v for k, v in hdr.items() if k not in skip})
            log(f"tac submit headers[{len(REQ_HEADERS)}]: {REQ_HEADERS[-1]}")
        post = r.post_data or ""
        LAST_POST[:] = [post]
        if post and len(REQ_BODIES) < 8:
            REQ_BODIES.append(post)
        log(f"tac submit: {post[:96]}")


def _re_first(pattern: str, text: str) -> str:
    import re

    found = re.search(pattern, text)
    return found.group(1) if found else ""


def on_resp(r) -> None:
    if "/cas/check" not in r.url:
        # 取图响应是 id ↔ 图的唯一对应记录：SDK 提交时带的是它自己那份 currentCaptchaId，
        # 而失败后学校页面会自己再取一张。若我们估的图不是最新那张，提交的其实是别的题。
        try:
            body = r.text() if ("verCode" in r.url or "captcha" in r.url.lower()) else ""
        except Exception:
            body = ""
        if "backgroundImage" in body:
            # 不整段 JSON 解析：瑞数会在响应前面加东西，解析直接失败（踩过）。正则抠两个字段就够
            ident = _re_first(r'"id":"(SLIDER2_[0-9a-zA-Z]+)"', body)
            img = _re_first(r'"backgroundImage":"(data:[^"]+)"', body)
            FETCH.append((ident or "?", hashlib.md5(img.encode("utf-8")).hexdigest()[:8] if img else "?"))
            log(f"tac fetch: id={FETCH[-1][0][:20]} img={FETCH[-1][1]} imglen={len(img)}")
        return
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


def save_tac_sample(attempt: int, bg_src: object, piece_src: object, geo: object) -> None:
    """把真图落到 SWUDK_TAC_SAMPLE_DIR，识别层的每一步都该能用真图复盘。

    2027-01-02 的教训：掩膜/模板改了三版，全靠日志里的一个数在猜，谁也没见过学校
    那张图。开这个开关后，一次登录就能拿到整套样本（背景 + 小图 + 实测缩放比）。
    """
    import base64 as _b64
    import pathlib

    directory = os.environ.get("SWUDK_TAC_SAMPLE_DIR", "").strip()
    if not directory or not isinstance(bg_src, str) or not isinstance(piece_src, str):
        return
    try:
        root = pathlib.Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        for name, src in (("bg", bg_src), ("piece", piece_src)):
            head, sep, rest = src.partition(",")
            if not sep or not head.startswith("data:"):
                continue
            ext = "png" if "png" in head else ("jpg" if "jpeg" in head else "bin")
            (root / f"{attempt:02d}-{name}.{ext}").write_bytes(_b64.b64decode(rest))
        (root / f"{attempt:02d}-geo.txt").write_text(
            f"natural={geo.get('nw') if isinstance(geo, dict) else None} "
            f"shown={geo.get('bg', {}).get('w') if isinstance(geo, dict) else None}\n",
            encoding="utf-8",
        )
    except Exception as error:  # 采样绝不影响主流程
        log(f"tac sample save failed: {error}")


def _decode_data_image(src: object, keep_alpha: bool = False):
    """把 `data:` URL 解成 numpy 图；其它输入（https 图标、None、字典）一律 None。

    只认 `data:` 是 2027-01-02 的教训：https 图标被 `split(",")` 切出一段垃圾后，宽容的
    `b64decode` 仍能混过去，最后由 `imdecode` 抛异常——「选错了图」就伪装成「图读不出来」，
    日志里只剩一个 `None`，15 次都看不出原因。
    """
    import cv2
    import numpy as np

    if not isinstance(src, str):
        return None
    head, sep, rest = src.partition(",")
    if not sep or not head.startswith("data:"):
        return None
    try:
        raw = base64.b64decode(rest)
        flag = cv2.IMREAD_UNCHANGED if keep_alpha else cv2.IMREAD_COLOR
        return cv2.imdecode(np.frombuffer(raw, np.uint8), flag)
    except Exception:
        return None


def find_hole_edge(bg_src: str, piece_src: str) -> tuple[float, float, float] | None:
    """定位洞的**左边缘**——服务端比的就是这个数，不是洞的中心。

    官方 `SimpleImageCaptchaValidator` 的判定式（2027-01-02 从 dromara/tianai-captcha 源码
    确认）：

        oriPercentage  = randomX / backgroundImageWidth        # randomX = 洞的左边缘
        calcPercentage = (lastTrack.x - firstTrack.x) / bgImageWidth
        |calc - ori| <= tolerant,  DEFAULT_TOLERANT = 0.02

    容错是**背景宽度的 2%**：本例背景 600 px ⇒ **±12 背景像素**。而旧实现交的是色域掩膜
    连通域的**质心**，比左边缘多算约半个拼图（≈30 px = 容错窗的 2.5 倍）——历史 2.7 %
    通过率（6/225）的主因大概一直是坐标基准，而不是识别精度。

    判据：**洞是半透明灰罩画在照片上**，它把底下的照片向灰色拉，于是洞内的彩度显著低于
    洞外一圈（洞外一圈正是这张照片在附近的自然彩度）：

        压制度 = (彩度环 − 彩度内) / (彩度环 + 1)

    三个设计点都有实测依据（15 张真图，样本来自 `SWUDK_TAC_SAMPLE_DIR`）：
    - **比值**而非绝对差：绝对差会偏向高彩度区域（花丛），比值才刻画「被抹成灰色」；
      实测比值 11/13 命中 ±15 px，差值形式只有 9/13；
    - **除以 (彩度环 + 1)** 并给洞外彩度设下限：天空/水面里这个判据本就没有意义，
      让它自动退场而不是乱指；
    - **y 由小图的 alpha 包围盒锁死**：小图是 110×360 的全高画布，alpha 的 y 就是洞的 y，
      二维搜索降成一维，省掉「别的行也有灰块」这一整类误判。

    出货判据在 13 张有人工真值的图上 **±12 px 命中 9 张、中位误差 8 px**；同一套形态学下
    换成绝对差是 8/13，再叠加「亮度阶差 + 结构压制」反而崩到 1/13（天空、水面里的低彩度
    区域被亮度差主导）。同批真图上，旧色域掩膜质心只有 1/15 命中（且基准不同），Canny 模板匹配分数仅
    0.07–0.16（洞是灰罩、小图是原图内容，边缘不同源，ddddocr 那条路线在这里不成立）。
    返回 `(左边缘 x, 顶边 y, 峰值)`，单位都是**背景自然像素**。
    """
    import cv2
    import numpy as np

    bg = _decode_data_image(bg_src)
    piece = _decode_data_image(piece_src, keep_alpha=True)
    if bg is None or piece is None:
        log("edge=None: 解码失败（背景或小图）")
        return None
    if piece.ndim != 3 or piece.shape[2] < 4:
        log("edge=None: 小图没有 alpha 通道，不知道洞的形状")
        return None
    alpha = piece[..., 3]
    ys, xs = np.where(alpha > 8)
    if ys.size == 0:
        log("edge=None: 小图全透明")
        return None
    y0, y1, x1 = int(ys.min()), int(ys.max()), int(xs.max())
    shape = (alpha[y0 : y1 + 1, 0 : x1 + 1] > 40).astype(np.uint8)
    # 形态学不能贴着包围盒做：OpenCV 的边界值让「贴边的实心形状」既不膨胀也不腐蚀，
    # 硬边夹具上 ring 直接归零（真图只是靠 alpha 的抗锯齿边侥幸躲过）。补一圈透明边框，
    # 下面再把 pad 对 matchTemplate 偏移的影响显式减回来。
    shape = cv2.copyMakeBorder(shape, _EDGE_PAD, _EDGE_PAD, _EDGE_PAD, _EDGE_PAD, cv2.BORDER_CONSTANT)
    # 内核 3×3 / 外环 3×3 是实测选出来的平台：环越贴边，「照片在附近的自然彩度」这个
    # 局部基线越准（放大到 7×7 命中从 9/13 掉到 8/13）。
    inner = cv2.erode(shape, np.ones((3, 3), np.uint8))
    ring = cv2.dilate(shape, np.ones((3, 3), np.uint8)) - inner
    if int(inner.sum()) < 30 or int(ring.sum()) < 30:
        log(f"edge=None: 形状不可用 内={int(inner.sum())} 环={int(ring.sum())}")
        return None
    if bg.shape[0] <= y1 or bg.shape[1] <= x1 + 1:
        log(f"edge=None: 形状 {x1 + 1}x{y1 - y0 + 1} 对背景 {bg.shape[1]}x{bg.shape[0]} 不可用")
        return None

    bgr = bg.astype(np.float32)
    chroma = bgr.max(axis=2) - bgr.min(axis=2)

    def mean_map(mask: object) -> object:
        m = mask.astype(np.float32)
        # TM_CCORR 与掩膜逐点相乘后求和 = 掩膜内的像素和；除以掩膜面积即均值
        return cv2.matchTemplate(chroma, m, cv2.TM_CCORR) / float(m.sum())

    ci = mean_map(inner)
    cr = mean_map(ring)
    score = np.where(cr > TAC_EDGE_MIN_RING_CHROMA, (cr - ci) / (cr + 1.0), 0.0)
    # pad 之后模板的第 0 行/列比形状多出 _EDGE_PAD，所以洞顶在 y0 时模板顶行是 y0-PAD
    top = y0 - _EDGE_PAD
    lo, hi = max(0, top - TAC_EDGE_Y_SLACK), min(score.shape[0], top + TAC_EDGE_Y_SLACK + 1)
    band = score[lo:hi, :]
    if band.size == 0:
        log(f"edge=None: 洞顶 y={y0} 落在背景之外")
        return None
    peak = float(band.max())
    if peak <= 0.0:
        log("edge=None: 全图没有可判的彩度差（洞落在天空/水面上）")
        return None
    idx = int(np.argmax(band))
    return float(idx % score.shape[1] + _EDGE_PAD), float(lo + idx // score.shape[1] + _EDGE_PAD), peak


def find_hole_wash(bg_src: str, piece_src: str) -> tuple[float, float, float] | None:
    """按「背景上被画了一块带描边的灰罩」这条生成侧的物理事实定位洞的左边缘。

    官方 `StandardSliderImageCaptchaGenerator.doGenerateCaptchaImage` 做的事是确定的：

        cutImage = cut(bg, maskTemplate, randomX, randomY)        # 小图内容 = 洞里原来的照片
        overlay(bg, fixedTemplate, randomX, randomY)              # 背景上的洞 = 灰罩（带描边）
        if obfuscate: overlay(bg, obfuscate, obfuscateX, randomY)  # **同一个 y** 再画一块假罩
        matrixTemplate = 透明画布(activeTemplate宽, 背景高)，cutImage 摆在 (0, randomY)

    三条推论直接决定算法：

    1. 洞不是「彩度低的区域」，而是**形状轮廓把背景切断了一次**——罩的描边在背景上留下一圈强
       梯度，罩内则被抹成一片灰（局部方差塌下去）。所以两路信号都算：轮廓带上的梯度均值，加上
       「罩内减罩外一圈」的抹平-变灰度。
    2. y **不用搜**：小图画布与背景同高、摆在 (0, randomY)，alpha 包围盒的顶边就是 randomY。
    3. `randomX ∈ [模板宽+5, 背景宽-模板宽-10]`——搜索范围照抄，免得估出一个拖得到的范围外位置。

    假罩（obfuscate）与真罩同 y，但尺寸被 `createObfuscate` 改过 ±20 px，在这个形状下得分天然
    低一截；万一两个都高，头两名一起进日志（`候选=[[真,分],[假,分]]`），线上能看出是不是选错了。
    容错是官方 `DEFAULT_TOLERANT = 0.02`，而 `calc = 位移 / 客户端上报的 300`
    ⇒ 换算成 CSS 只有 ±6 px：估偏 10 px 就是错，没有「大致对」这回事。
    """
    import cv2
    import numpy as np

    bg = _decode_data_image(bg_src)
    piece = _decode_data_image(piece_src, keep_alpha=True)
    if bg is None or piece is None:
        log("wash=None: 解码失败（背景或小图）")
        return None
    if piece.ndim != 3 or piece.shape[2] < 4:
        log("wash=None: 小图没有 alpha 通道")
        return None
    alpha = piece[..., 3]
    ys, xs = np.where(alpha > 8)
    if ys.size == 0:
        log("wash=None: 小图全透明")
        return None
    y0, y1, x1 = int(ys.min()), int(ys.max()), int(xs.max())
    shape = (alpha[y0 : y1 + 1, 0 : x1 + 1] > 128).astype(np.uint8)
    hh, ww = shape.shape
    if hh < 20 or ww < 20 or y1 >= bg.shape[0] or ww >= bg.shape[1]:
        log(f"wash=None: 形状 {ww}x{hh} 摆不进背景 {bg.shape[1]}x{bg.shape[0]}")
        return None
    g = cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.sqrt(gx * gx + gy * gy)
    chroma = (bg.astype(np.float32).max(2) - bg.astype(np.float32).min(2)) / 255.0
    box = cv2.boxFilter(g, -1, (9, 9))
    sq = cv2.boxFilter(g * g, -1, (9, 9))
    flat = np.clip(1.0 - np.sqrt(np.maximum(sq - box * box, 0)) / 40.0, 0.0, 1.0)
    wash = (1.0 - chroma) * flat
    inside = shape.astype(np.float32)
    band = (
        (cv2.dilate(shape, np.ones((5, 5), np.uint8)) > 0) & (cv2.erode(shape, np.ones((3, 3), np.uint8)) == 0)
    ).astype(np.float32)
    ring = ((cv2.dilate(shape, np.ones((17, 17), np.uint8)) > 0) & (shape == 0)).astype(np.float32)
    nb, ni, nr = float(band.sum()), float(inside.sum()), float(ring.sum())
    # 服务端取值区间 randomX ∈ [模板宽+5, 生成宽-模板宽-10]（alpha 包围盒宽 ≈ 模板宽）
    lo, hi = ww + 5, bg.shape[1] - ww - 10
    if hi <= lo:
        lo, hi = 0, max(bg.shape[1] - ww, 1)
    edges: list = []
    washes: list = []
    for x in range(lo, hi + 1):
        win_m = mag[y0 : y0 + hh, x : x + ww]
        win_w = wash[y0 : y0 + hh, x : x + ww]
        edges.append(float((win_m * band).sum() / max(nb, 1.0)))
        ins = float((win_w * inside).sum() / max(ni, 1.0))
        rr = float((win_w * ring).sum() / max(nr, 1.0))
        washes.append(ins - rr)
    e = np.asarray(edges)
    ws = np.asarray(washes)

    def z(a):  # 两路量纲差着两个数量级（梯度 vs 0-1），各自标准化后再相加
        sd = float(a.std())
        return (a - float(a.mean())) / (sd if sd > 1e-6 else 1.0)

    total = z(e) + z(ws)
    order = np.argsort(total)[::-1]
    best = int(order[0])
    alt = next((int(i) for i in order[1:] if abs(int(i) - best) > 40), None)
    WASH_CANDS[:] = [
        [lo + best, round(float(total[best]), 2)],
        [lo + alt if alt is not None else -1, round(float(total[alt]), 2) if alt is not None else 0.0],
    ]
    return float(lo + best), float(y0), float(total[best])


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

    bg = _decode_data_image(bg_src)
    piece = _decode_data_image(piece_src, keep_alpha=True)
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


_JS_PICK = """
    // drawnAt：中心点上「命中的确实是它自己（或其子元素）」才算真的看得见。
    const drawnAt = (el) => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return null;
        const t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return (t && (t === el || el.contains(t))) ? el : null;
    };
    // 学校登录页上有**多份同 id** 的 captcha（密码/短信两个面板各一套），getElementById 只
    // 会拿到第一份，而它常常是隐藏那份——rect 有值但那个点上根本没渲染，于是 mousedown
    // 被浮层接走，SDK 的 down() 从未执行。2027-01-02 实测：9 次拖拽里 6 次连 /cas/check
    // 请求都没发出，按下点报的是 slidemodal1 / tianai-captcha-bg-img。
    // liveRoot：SDK 构造函数里 `window.currentCaptcha = this`（destroyWindow 才置空），是这
    // 个混淆包唯一露在外面的入口。学校每点一次滑块就新建一份实例，而旧那份的 DOM 还留在页面上
    // ——每试一次多一份。从 liveRoot 往下找，才能保证拖到的是「会被提交的那一份」。
    const liveRoot = (() => {
        const c = window.currentCaptcha;
        if (!c) return null;
        for (const key of ['el', 'boxEl']) {
            const w = c[key];
            if (!w) continue;
            const d = w.dom || (typeof w.get === 'function' ? w.get(0) : null) || (w.length ? w[0] : null);
            if (d && d.querySelector) return d;
        }
        return null;
    })();
    window.__liveRoot = liveRoot;
    const pick = (sel) => {
        const all = Array.from(document.querySelectorAll(sel));
        const live = liveRoot ? Array.from(liveRoot.querySelectorAll(sel)) : [];
        return live.find((el) => drawnAt(el)) || all.find((el) => drawnAt(el)) || all[0] || null;
    };
"""

# 注意：JS 用字符串拼接而不是 f-string —— JS 里的 {} 太多，双写 braces 早晚出事。
JS_TAC_PIECE_SRC = (
    "() => {"
    + _JS_PICK
    + """
    // 小图是 #tianai-captcha-slider-move-img（SDK: sliderImg.attr("src", data.data
    // .templateImage)），与背景一样都是 data: URL。只认 data: ：页面上任何 https 图标
    // （校徽、头像）都会被 base64 解成垃圾，而模板匹配需要它真实的像素。
    const bg = pick('#tianai-captcha-slider-bg-img');
    const isData = (el) => el && el.src && el.src.startsWith('data:');
    const move = pick('#tianai-captcha-slider-move-img');
    if (isData(move)) return move.src;
    const imgs = Array.from(document.querySelectorAll('img')).filter(
        (el) => isData(el) && el !== bg && (!bg || !bg.naturalWidth || el.naturalWidth < bg.naturalWidth)
    );
    return imgs.length ? imgs[0].src : null;
}"""
)

JS_TAC_BG_SRC = (
    "() => {"
    + _JS_PICK
    + """
    const bg = pick('#tianai-captcha-slider-bg-img');
    return bg ? bg.src : null;
}"""
)

JS_TAC_GEOMETRY = (
    "() => {"
    + _JS_PICK
    + """
    const bg = pick('#tianai-captcha-slider-bg-img');
    const btn = pick('#tianai-captcha-slider-move-btn');
    if (!bg || !btn) return null;
    const rect = (el) => {
        const r = el.getBoundingClientRect();
        return {x: r.x, y: r.y, w: r.width, h: r.height};
    };
    // stack：按钮中心点上真正接住事件的那一叠元素，出问题时它是唯一的现场证据。
    const r2 = btn.getBoundingClientRect();
    const stack = document.elementsFromPoint(r2.x + r2.width / 2, r2.y + r2.height / 2)
        .slice(0, 3).map((e) => e.id || e.className || e.tagName).join('<');
    // off = bg.offsetWidth，正是 SDK 的 initConfig(bgImg.width()) 取的那个数（jQuery 走
    // offsetWidth）；rect 宽在下面。两者不等 = 有 CSS transform，那么「按 rect 折算位移、
    // 按 SDK 的宽度上报」会整体缩放错位，5 连拒就是这么来的。
    return {
        nw: bg.naturalWidth || 0,
        nh: bg.naturalHeight || 0,
        off: bg.offsetWidth,
        cw: bg.clientWidth,
        complete: !!bg.complete,
        stack: stack,
        // hit：按钮（或它的子元素）是不是真在自己中心那个点上接事件。false = 面板还没露出来
        // （登录页的 carousel 在切面板），这时拖，SDK 记了轨迹却不提交——线上 cap=0/0 的那些
        // attempt 报的栈顶都是 tianai-captcha-bg-img / slidemodal1。
        hit: (() => {
            const t = document.elementFromPoint(r2.x + r2.width / 2, r2.y + r2.height / 2);
            return !!(t && (t === btn || btn.contains(t)));
        })(),
        nbtn: document.querySelectorAll('#tianai-captcha-slider-move-btn').length,
        bg: rect(bg),
        btn: rect(btn),
    };
}"""
)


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


# 拖拽改成**直接在元素上派发事件**：03:21 的探针里 nbtn=1（页面只有一份按钮），但按下点
# 的 elementsFromPoint 常常报 slidemodal1 —— 那份 captcha 所在的面板当时不在前台（登录页
# 的 carousel 有多个面板），rect 也会在轮播动画里挪走，于是真鼠标被别的面板接走，SDK 的
# down() 从不执行。派发不过命中测试：坐标由我们自己给，位移就是我们要上报的量。
JS_DRAG_DISPATCH = (
    "async (dest) => {"
    + _JS_PICK
    + """
    const btn = pick('#tianai-captcha-slider-move-btn');
    if (!btn) return 'nobtn';
    window.__dragLive = !!(window.__liveRoot && window.__liveRoot.contains(btn));
    // rect 必须在派发这一刻重取，不能用几秒前探针里那份
    const r = btn.getBoundingClientRect();
    const y = r.y + r.height / 2;
    const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
    const fire = (type, target, x) => target.dispatchEvent(new MouseEvent(type, {
        bubbles: true, cancelable: true, view: window, button: 0,
        buttons: type === 'mouseup' ? 0 : 1,
        clientX: x, clientY: y, pageX: x + window.scrollX, pageY: y + window.scrollY,
    }));
    const startX = r.x + r.width / 2;
    window.__preCap = window.currentCaptcha || null;
    window.__preSnap = (window.currentCaptcha || {}).currentCaptchaData || null;
    fire('mousedown', btn, startX);
    await sleep(40 + Math.random() * 50);
    const steps = 18 + Math.floor(Math.random() * 9);
    for (let i = 1; i <= steps; i++) {
        const t = i / steps;
        fire('mousemove', window, startX + dest * (1 - Math.pow(1 - t, 3)));
        await sleep(9 + Math.random() * 18);
    }
    fire('mousemove', window, startX + dest + 3 + Math.random() * 4);  // 过冲
    await sleep(60 + Math.random() * 60);
    fire('mousemove', window, startX + dest);                          // 回补
    await sleep(30 + Math.random() * 60);
    fire('mouseup', window, startX + dest);
    // 提交前把 SDK 自己那份数据扣下来：判定式的分母 bgImageWidth、它记下的首尾轨迹 x，全在
    // 这里面，而请求体被编码成自定义字符串后从外面看不见。
    window.__snap = (window.currentCaptcha || {}).currentCaptchaData || null;
    return steps + ' steps';
}"""
)


# window.currentCaptcha 是 SDK 构造函数里挂上的「最后一次 initTAC 的实例」（tac.min.js 里
# `window.currentCaptcha = this`，destroyWindow() 才清）。它是混淆包唯一露在外面的入口，
# 判定式 `(lastTrack.x - firstTrack.x) / bgImageWidth` 里那个分母就只有这里能读到。
JS_SNAP_REPORT = """() => {
    const tid = (d) => String((d && d.currentCaptchaId) || '-').slice(8, 20);
    const c = window.currentCaptcha;
    const nd = (c && c.currentCaptchaData) || null;
    // 三个时刻对齐着看：preId = 按下之前那道题、id = mouseup 那一刻那份数据、
    // nowId = 汇报时当前实例的数据；same = 当前实例还是不是拖之前那个。
    // 线上 4 成的 cap=0/0（一个请求都没抓到）就在这儿定性：
    //   same=false 或 nowId 变了 ⇒ 中途 SDK 换过题（说明其实提交过、失败回调 reload 了新题，
    //   是我们抓响应/等待的环节漏了）；
    //   same=true 且 nowId == id ⇒ 数据被原地清空或压根没提交（回调那一段的问题）。
    const out = {preId: tid(window.__preSnap), nowId: tid(nd), same: !!c && c === window.__preCap};
    // xrn/xrt：这一页到此刻真正发出去过多少次 /cas/check、最后一次耗时多少毫秒——浏览器自己的
    // Resource Timing，和我们的抓包无关。白拖那一轮它 +1 ⇒ 请求确实发了、是我们漏抓；不涨 ⇒
    // SDK 压根没发。
    try {
        const en = performance.getEntriesByType('resource')
            .filter((e) => e.name.indexOf('/cas/check') >= 0);
        out.xrn = en.length;
        out.xrt = en.length ? Math.round(en[en.length - 1].responseEnd - en[en.length - 1].startTime) : 0;
    } catch (e) { out.xrn = -1; }
    const d = window.__snap;
    if (!d) return out;
    const t = d.trackList || [];
    // top/left 是小图被 SDK 摆在哪个位置（payload 里也带这两个数）。有了它，洞的 y 带就不必
    // 再靠「小图 alpha 顶边 == 洞顶边」这个假设推——那是线上估偏的最可疑来源。
    out.w = d.bgImageWidth; out.h = d.bgImageHeight; out.end = d.end; out.n = t.length;
    out.live = window.__dragLive; out.top = Math.round(d.top || 0);
    out.left = Math.round(d.left || 0); out.id = tid(d);
    out.fx = t.length ? Math.round(t[0].x) : null;
    out.lx = t.length ? Math.round(t[t.length - 1].x) : null;
    out.mx = Math.round(d.moveX || 0);
    return out;
}"""


# up() 的第一句是 destroyEvent（把 window 上的 move/up 监听摘掉），随后 doUp() 里读一个已经
# 不存在的元素的 offsetWidth 就抛了——监听已摘、endCallback 没跑，于是「轨迹记了 20 多个点、
# 一个请求都没发」。endCallback 是 SDK 打包并 POST 的那个回调（`data` 的编码也在它里面），
# 我们自己调它补交一次即可，不必重来一遍拖拽。
JS_FORCE_SUBMIT = """() => {
    const tid = (d) => String((d && d.currentCaptchaId) || '-').slice(8, 20);
    // 补交必须用「我们刚拖的那个实例」（__preCap），不能用 window.currentCaptcha：2027-01-02
    // 的三时刻快照显示，cap=0/0 的那些尝试里当前实例早已是另一道题（same=false、nowId 全新、
    // n=0），拿它补交永远只会得到 no-track。
    const c = window.__preCap || window.currentCaptcha;
    if (!c) return 'no-captcha';
    const d = c.currentCaptchaData;
    if (!d) {
        // endCallback 收尾时会把自己那份数据置空——「旧实例的数据没了」正是「回调已经跑完」的
        // 指纹（那种情况下 POST 也发出去了，重发只会得 4000 已失效），所以只报结论不重发。
        return window.__snap ? ('consumed n=' + ((window.__snap.trackList || []).length)
                                                    + ' id=' + tid(window.__snap))
                             : 'no-data';
    }
    if (!(d.trackList || []).length) {
        return 'no-track n=' + d.trackList.length + ' id=' + tid(d);
    }
    if (typeof c.endCallback !== 'function') return 'no-endCallback';
    if (!d.stopTime) d.stopTime = new Date();
    try { c.endCallback(d, c); return 'forced'; } catch (e) { return 'throw:' + e.message; }
}"""


def drag_slider_dispatch(pg, dest: float) -> None:
    """在页面里直接派发 mousedown/mousemove/mouseup（见 JS_DRAG_DISPATCH 的说明）。"""
    pg.evaluate(JS_DRAG_DISPATCH, dest)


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


JS_DUMP_LOGIN_JS = """async () => {
    const out = [];
    const grab = async (name, text) => {
        for (const key of ['cas/check', 'validCaptcha', 'bgImageWidth']) {
            const at = text.indexOf(key);
            if (at < 0) continue;
            out.push({name: name, at: at, key: key, len: text.length,
                      chunk: text.slice(Math.max(0, at - 420), at + 700)});
            if (out.length >= 8) return;
        }
    };
    for (const el of Array.from(document.scripts)) {
        if (out.length >= 8) break;
        const nm = (el.src ? el.src.split('/').pop() : 'inline').slice(0, 34);
        if (el.src) {
            try { await grab(nm, await (await fetch(el.src)).text()); }
            catch (e) { out.push({name: nm, at: -1, key: 'fetch-err', len: 0, chunk: String(e)}); }
        } else {
            await grab(nm, el.textContent || '');
        }
    }
    const src = typeof window.initTAC === 'function' ? String(window.initTAC) : '';
    out.push({name: 'initTAC()', at: 0, key: 'full', len: src.length, chunk: src});
    for (const key of ['validCaptcha(', 'bgImageWidth', 'trackList', 'JSON.stringify']) {
        const at = src.indexOf(key);
        if (at >= 0) {
            out.push({name: 'initTAC()~' + key, at: at, key: key, len: src.length,
                      chunk: src.slice(Math.max(0, at - 300), at + 620)});
        }
    }
    out.push({name: 'scripts', at: 0, key: 'list', len: 0,
              chunk: Array.from(document.scripts).map((x) => (x.src ? x.src.split('/').pop() : 'inline') + ':' + (x.src ? 'src' : (x.textContent || '').length)).join(' ')});
    return out;
}"""


def dump_login_js(pg) -> None:
    """把登录页里提到 cas/check / validCaptcha / bgImageWidth 的脚本片段打日志（默认关）。

    学校把 SDK 的 currentCaptchaData 编码成一串自定义字符再 POST，判定要用的 bgImageWidth
    和轨迹都在那串里；读他们自己的 validCaptcha 才知道位移与宽度有没有被改写。#162 排查
    「离线 9/13、线上 0/5」时靠它定位。
    """
    if not os.environ.get("SWUDK_TAC_DUMP_JS", "").strip():
        return
    try:
        found = pg.evaluate(JS_DUMP_LOGIN_JS)
    except Exception as error:
        log(f"tac jsdump failed: {error}")
        return
    for item in found or []:
        chunk = " ".join(str(item.get("chunk", "")).split())
        log(f"tac jsdump [{item.get('name')} key={item.get('key')} len={item.get('len')} @{item.get('at')}] {chunk}")


# 用 XMLHttpRequest 而不是 fetch：SDK 自己就是裸 XHR（tac.common 里的 http()），而瑞数只给
# XHR 补它那些动态头/参数；fetch 绕在补丁外面，check 会被当成普通页面请求、回一整页登录 HTML。
# 换成 XHR 之后拿到了真实状态码 500——不是判否，是请求本身不被认，剩下的差异只在请求头里
# （见 http_headers）。头做成参数 a.h，不改 JS 也能换着发。
# 返回值一律是 "<状态码> <正文>"：分得开「服务器判否」和「被 WAF/重定向拦下」。
JS_POST_JSON = """async (a) => new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', a.u, true);
    for (const k in (a.h || {})) {
        try { xhr.setRequestHeader(k, a.h[k]); } catch (e) {}
    }
    xhr.onreadystatechange = () => {
        if (xhr.readyState === XMLHttpRequest.DONE) {
            resolve(xhr.status + ' ' + String(xhr.responseText || '').slice(0, a.max));
        }
    };
    xhr.onerror = () => resolve('ERR');
    xhr.send(a.b || null);
})"""


def http_headers(ct: str, href: str = "") -> dict:
    """我们自己发 check 时的请求头——照着学校那次抄（05:16 逐头对照量出来的）。

    差在一个 **`x-referer`**：学校每个 check 都带 `x-referer: <登录页 origin+path>`，我们没有，
    服务端就把这请求当非法、回 500 + 一整页登录 HTML（不是判否，判否长这样：`4001 基础校验失败`）。
    另外学校的 `content-type` 带 `;charset=UTF-8`，而 jQuery 会自作主张加 `x-requested-with`
    （SDK 是裸 XHR，没这个头），所以我们不用 jQuery，直接开 XHR。瑞数那个名字随机的头不用管：
    请求是在页面里发的，它给 XMLHttpRequest 打的补丁会自己补上。
    """
    hdr = {"Content-Type": ct, "x-referer": href or "https://uaaap.swu.edu.cn/cas/login"}
    return hdr


TAC_HTTP_ROUNDS = 3  # 纯 JSON 实验最多换几道题（每道题提一整个偏移阶梯）
HTTP_JSON_CT = "application/json;charset=UTF-8"  # 学校 check 用的就是它（charset 也得带上）
HTTP_FORM_CT = "application/x-www-form-urlencoded; charset=UTF-8"


def http_offsets() -> list:
    """纯 JSON 实验里对同一道题依次尝试的位移偏移（背景像素）。

    默认第一个就是估计值本身：它要是不通过，后面的偏移就会告诉我们服务端的基准差在哪。
    """
    raw = os.environ.get("SWUDK_TAC_HTTP_OFFSETS", "0,-60,60,-30,30")
    return [float(x) for x in raw.replace(" ", "").split(",") if x]


def tac_http_solve(pg) -> bool:
    """绕开 SDK：自己取图、自己估、自己用 JSON 提交（SWUDK_TAC_HTTP_TRY=1 时的实验）。

    线上 0/20 次 4001，而加法阶梯 ±80 背景像素、乘数 0.5/2 都试过——问题不在「位置没蒙对」
    的精度里。学校前端把轨迹编码成一串自定义字符（`{"id":…,"data":"qbiW…"}`），而 tianai 的
    check 接口本来就收 `{id, data: ImageCaptchaTrack 的 JSON}`，判定只有
    `(lastTrack.x - firstTrack.x) / bgImageWidth` 一个式子。自己发 JSON 就把 DOM、事件、
    编码三件事全排除在外，也顺便给「浏览器拖不动就纯 HTTP 打卡」探路。
    """
    try:
        href = pg.evaluate("() => window.location.origin + window.location.pathname")
    except Exception:
        href = ""
    # 先原样重放学校自己那次成功的请求体（id 已被它用过，正常应该回 4001/JSON）。拿到 JSON
    # 就说明通道没问题、500 是我们那个 `data` 的格式造成的——学校的 `data` 不是 JSON，而是
    # `qbiNvWu…` 这种自定义编码（疑似 lz-string），我们的 JSON 串它多半解不动。
    if REQ_BODIES:
        replay = pg.evaluate(
            JS_POST_JSON,
            {"u": "check", "b": REQ_BODIES[-1], "max": 160, "h": http_headers(HTTP_JSON_CT, href)},
        )
        log(f"tac http replay: {' '.join(str(replay).split())[:170]}")
    for round_no in range(1, TAC_HTTP_ROUNDS + 1):
        try:
            body = pg.evaluate(
                JS_POST_JSON,
                {"u": "verCode", "b": "", "max": 400000, "h": http_headers(HTTP_FORM_CT, href)},
            )
        except Exception as error:
            log(f"tac http r{round_no} 取图失败: {error}")
            return False
        cid = _re_first(r'"id":"(SLIDER2_[0-9a-zA-Z]+)"', body)
        bg = _re_first(r'"backgroundImage":"(data:[^"]+)"', body)
        piece = _re_first(r'"templateImage":"(data:[^"]+)"', body)
        if not cid or not bg:
            log(f"tac http r{round_no}: 响应里没有图 ({len(body)} 字节) {body[:90]!r}")
            continue
        edge = find_hole_edge(bg, piece)
        img = _decode_data_image(bg)
        width = int(img.shape[1]) if img is not None else 0
        if edge is None or width <= 0:
            log(f"tac http r{round_no}: edge={edge} width={width}")
            continue
        now = int(time.time() * 1000)
        # 同一道题连提几个候选位移。之所以要这么问：04:22 探针的 05/09 两组图，离线复核 x
        # 误差是 0 px，服务端照样回 4001——拒绝与精度无关，是我们对它「拿什么当基准」的理解
        # 差了一个固定量。自己发 JSON 就能拿同一道题把它扫出来。
        for off in http_offsets():
            dest = round(edge[0] + off, 1)  # bgImageWidth 报自然宽 ⇒ 百分比 = dest/width
            track = {
                "bgImageWidth": width,
                "bgImageHeight": int(img.shape[0]),
                "templateImageWidth": 55,
                "templateImageHeight": 60,
                "startTime": now,
                "stopTime": now + 900,
                "trackList": [
                    {"x": 0, "y": 10, "type": "down", "t": 0},
                    {"x": dest, "y": 10, "type": "move", "t": 800},
                    {"x": dest, "y": 11, "type": "up", "t": 900},
                ],
            }
            # check 收的是 JSON（学校自己发的就是 `{"id":…,"data":"…"}`）；表单编码会被 Spring
            # 绑不上参数、直接甩回登录页 HTML——踩过一次，日志里只剩一段 `<!DOCTYPE html>`。
            form = json.dumps({"id": cid, "data": json.dumps(track)})
            try:
                res = pg.evaluate(
                    JS_POST_JSON, {"u": "check", "b": form, "max": 200, "h": http_headers(HTTP_JSON_CT, href)}
                )
            except Exception as error:
                log(f"tac http r{round_no} check 失败: {error}")
                return False
            passed = '"code":200' in str(res)
            if passed:
                # 学校页面本来也是这么收尾的：validSuccess 里 `submitCode(res.data.token)`，
                # 那个全局函数把密码用 CryptoJS 加密后再提 #loginForm。既然 check 是我们自己
                # 发的，这一步也得我们替它调，否则表单还压在页面上没走。
                token = _re_first(r'"token":"(SLIDER2_[0-9a-zA-Z]+)"', str(res))
                sent = pg.evaluate(
                    "([t]) => (typeof window.submitCode === 'function'"
                    " ? (window.submitCode(t), 'submitted') : 'no-submitCode')",
                    [token or ""],
                )
                log(f"tac http PASS off={off:+.0f} dest={dest} token={bool(token)} submit={sent}")
            else:
                log(
                    f"tac http r{round_no} off={off:+.0f} dest={dest} w={width} resp={' '.join(str(res).split())[:150]}"
                )
            if passed:
                return True
    return False


def save_tac_submit(attempt: int, snap: object, dest: float) -> None:
    """把「SDK 记下的轨迹」和「学校实际发出去的请求体」成对落盘（SWUDK_TAC_SAMPLE_DIR）。

    学校把 `data` 编码成了 `qbiNvWu…` 这种自定义串（我们按官方 JSON 发会被判 500），要把它
    啃下来，就得有成对的样本：同一行的 `currentCaptchaData`（w / end / 首尾 x）与那份串。
    """
    import json as _json
    import pathlib

    directory = os.environ.get("SWUDK_TAC_SAMPLE_DIR", "").strip()
    if not directory:
        return
    try:
        root = pathlib.Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        payload = {"dest": dest, "snap": snap, "post": LAST_POST[0] if LAST_POST else None}
        (root / f"{attempt:02d}-submit.json").write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:  # 采样绝不影响主流程
        pass


def wait_leave_login(page, rounds: int = 24, step_ms: int = 500) -> bool:
    """等 CAS 登录页自己跳走（滑块成功后由页面的 submitCode 触发）。"""
    for _ in range(rounds):
        if "/cas/login" not in page.url:
            return True
        page.wait_for_timeout(step_ms)
    return "/cas/login" not in page.url


def do_tac(pg) -> bool:
    """Solve the TAC slider: one submission per captcha picture, then reload it."""
    started = time.monotonic()
    rng = random.Random()
    reloads = 0
    last_bg: str | None = None
    repeats = 0
    ladder = 0
    for attempt in range(1, TAC_MAX_ATTEMPTS + 1):
        if time.monotonic() - started >= TAC_BUDGET:
            log(f"do_tac budget {TAC_BUDGET:.0f}s exhausted after {attempt - 1} attempts")
            break
        # 学校的 openSliderImage_() 每次都新建一份 TAC 实例、旧的 DOM 却不删；先让当前实例
        # 自己 destroyWindow（它顺手把 window.currentCaptcha 置空），页面才不会越试越脏。
        pg.evaluate(
            "() => { try { const c = window.currentCaptcha;"
            " if (c && typeof c.destroyWindow === 'function') c.destroyWindow(); } catch (e) {}"
            " try { openSliderImage_(); } catch (e) {} }"
        )
        geo = None
        for _ in range(12):  # up to ~4 s for the new picture to load
            pg.wait_for_timeout(350)
            geo = pg.evaluate(JS_TAC_GEOMETRY)
            if geo and geo.get("nw") and geo.get("complete"):
                break
        if geo and geo.get("complete"):
            # 再给 SDK 的 load 回调一拍：currentCaptchaData 是在那个回调里建起来的
            pg.wait_for_timeout(250)
            # 面板没露出来就别拖（拖了也是白拖：SDK 记轨迹、不提交），等 carousel 切完
            for _ in range(3):
                if geo.get("hit") is not False:
                    break
                pg.wait_for_timeout(350)
                geo = pg.evaluate(JS_TAC_GEOMETRY) or geo
        src = pg.evaluate(JS_TAC_BG_SRC)
        hole = find_hole(src) if src else None
        piece = pg.evaluate(JS_TAC_PIECE_SRC)
        save_tac_sample(attempt, src, piece, geo)
        if isinstance(piece, str):
            piece_kind = "data" if piece.startswith("data:") else f"url:{piece[:24]}"
        else:
            piece_kind = "none" if not piece else f"bad:{type(piece).__name__}"
        tm = find_hole_template(src, piece) if src and piece else None
        edge = (
            (find_hole_wash(src, piece) if TAC_ESTIMATOR == "wash" else find_hole_edge(src, piece))
            if src and piece
            else None
        )
        if not geo or edge is None:
            reloads += 1
            log(f"tac attempt={attempt} edge=None piece={piece_kind} reloads={reloads}")
            continue
        # 提交只认「彩度压制度」给出的洞**左边缘**：15 张真图实测 ±12 px（服务端的真容错
        # 窗）命中 11/13，而色域掩膜质心只有 1/15、Canny 模板分数只有 0.07–0.16。掩膜和
        # 模板从此不参与决策（此前它们拿过否决权，把唯一可用的估计连挡 14 次，见 #161），
        # 只留在日志里做漂移对照：delta 是新旧两路之差，突然变大说明学校换了渲染方式。
        est = TAC_ESTIMATOR if TAC_ESTIMATOR == "wash" else "edge"
        est_part = f" 候选{WASH_CANDS}" if est == "wash" else ""
        delta = abs(edge[0] - hole[0]) if hole is not None else None
        hole = (edge[0], edge[1])
        dest = slider_drag_distance(hole[0], float(geo.get("nw") or 0), float(geo["bg"]["w"]))
        if dest is None:
            dest = hole[0] * 0.5  # documented fallback: the artwork renders at half scale
            log(f"tac attempt={attempt} geometry unusable — falling back to half scale")
        # Identity of the picture, not its URL: TAC hands over a data: URL, so a
        # matching hash means openSliderImage_() gave back artwork we already tried.
        bg = hashlib.md5(src.encode("utf-8")).hexdigest()[:8] if src else None
        # 我们估的这张图 vs 最新一次取图响应里的图：不一致就是「估的是一道题、提交的另一道题」
        src_part = "同源" if FETCH and FETCH[-1][1] == bg else f"错位{FETCH[-1][1] if FETCH else '?'}"
        if bg is not None and bg == last_bg:
            repeats += 1
            step = REPEAT_STEPS[(repeats - 1) % len(REPEAT_STEPS)]
            dest = max(12.0, dest + step)
        else:
            repeats = 0
        last_bg = bg
        CHECK.clear()
        REQ.clear()
        TRAFFIC.clear()
        off = TAC_OFFSET_LADDER[ladder % len(TAC_OFFSET_LADDER)] if TAC_OFFSET_LADDER else 0.0
        k = TAC_DEST_MULTIPLIERS[ladder % len(TAC_DEST_MULTIPLIERS)]
        ladder += 1
        dest = max(4.0, dest * k + off)
        if TAC_DRAG_MODE == "mouse":
            drag_slider(pg, geo["btn"], dest, rng)
        else:
            drag_slider_dispatch(pg, dest)
        body = wait_tac_result(pg, timeout_s=TAC_CHECK_WAIT)
        forced = ""
        if not body:
            forced = str(pg.evaluate(JS_FORCE_SUBMIT) or "")
            if forced == "forced":
                # 补交的这一次不用等满：真要发出去，1 秒内就有响应
                body = wait_tac_result(pg, timeout_s=min(4.0, TAC_CHECK_WAIT))
        # SDK 自己看到的分母与位移：w 不等于我们折算用的 rect 宽，就说明它按另一套基准判
        try:
            snap = pg.evaluate(JS_SNAP_REPORT)
        except Exception:
            snap = None
        save_tac_submit(attempt, snap, dest)
        # tips 是 SDK 自己给用户的结论：区分「页面本地就拒了（没发请求）」和「服务器判否」
        tips = pg.evaluate(
            "() => { const t = document.getElementById('tianai-captcha-tips');"
            " return t ? t.textContent.trim().slice(0, 24) : ''; }"
        )
        tm_part = f"{tm[0]:.1f}/{tm[2]:.2f}" if tm else "None"
        delta_part = f" delta={delta:.1f}" if delta is not None else ""
        # cap= 抓到的 /cas/check 响应条数：body 为空时分得清「学校根本没判」和「判了没抓到」
        # 快照现在总有值（否则说明 evaluate 本身挂了）。提交了就只带 id/mx 省日志，
        # 没提交、或者中途被换过题，才把整份摆出来。
        snap_part = ""
        if snap:
            changed = snap.get("preId") != snap.get("nowId") or snap.get("same") is False
            if body and not changed:
                keys = ("id", "mx", "xrn")
                snap_part = " sdk={" + ", ".join(f"{k}: {snap.get(k)}" for k in keys) + "}"
            else:
                snap_part = f" sdk={snap}"
        if forced and forced != "forced":
            snap_part += f" 补交={forced[:40]}"
        cap_part = f" cap={len(CHECK)}/{len(REQ)}{snap_part}"
        if not body:
            # 一次拖完什么都没提交时，「按下点上是谁」和「SDK 发了什么请求」是唯一能说清事的两个证据
            cap_part += f" nbtn={geo.get('nbtn')} 栈[{str(geo.get('stack'))[:96]}]"
            if TRAFFIC:
                cap_part += f" 请求[{' '.join(dict.fromkeys(TRAFFIC))[:110]}]"
        log(
            f"tac attempt={attempt} D={dest:.1f} est={est}{est_part}{delta_part}{cap_part} tm={tm_part} "
            f"piece={piece_kind} w={geo.get('off')}/{round(geo['bg']['w'])}"
            f"{' repeat' if repeats else ''} src={src_part}"
            f" hit={geo.get('hit')} tips={tips or '—'} check={body[:110]}"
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
            page.on("request", on_req)
            # 页面里自己的 JS 抛异常（比如 SDK 少个字段）以前是完全看不见的
            page.on("pageerror", lambda e: log(f"js error: {str(e)[:140]}"))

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
            dump_login_js(page)

            dump_login_js(page)  # SDK 由 initTAC 动态加载，这一次它才在 document.scripts 里
            ok = do_tac(page)
            dump_login_js(page)  # 拖过之后再转一遍：validCaptcha 的真身在 SDK 包里
            if not ok and os.environ.get("SWUDK_TAC_HTTP_TRY", "").strip():
                ok = tac_http_solve(page)
                log(f"tac http solve: {ok}")
            if not ok:
                log("TAC failed")
                return finish(DATA_ERROR, "滑块校验失败", DATA_ERROR)

            # TAC 成功后 SDK 自己会 `submitCode(res.data.token)` 提交表单，这里**不要再抢**：
            # 以前这里是 `document.getElementById('loginForm').submit()`，而 `HTMLFormElement
            # .submit()` 不触发 submit 事件——学校挂在表单上的处理器（用 CryptoJS 把密码加密
            # 后才发出去）直接被跳过，CAS 收到明文密码，登录失败又把我们退回 /cas/login。
            # 04:36 的探针就是这样：滑块过了，`app origin` 却还是 cas/login，业务 XHR 全 http=0。
            left = wait_leave_login(page)
            log(f"left login page={left} path={urllib.parse.urlparse(page.url).path}")
            if not left:
                # 还停在登录页才补一刀：requestSubmit 会走 submit 事件，保留学校的加密处理
                try:
                    page.evaluate(
                        "() => { const f = document.getElementById('loginForm');"
                        " if (!f) return 'noform';"
                        " if (typeof f.requestSubmit === 'function') { f.requestSubmit(); }"
                        " else if (window.jQuery) { window.jQuery(f).submit(); }"
                        " else { f.submit(); }"
                        " return 'asked'; }"
                    )
                except Exception:
                    pass
                left = wait_leave_login(page, rounds=8)
                log(f"left login page after requestSubmit={left}")
            page.wait_for_timeout(2000)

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
