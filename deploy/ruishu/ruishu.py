"""SWU dormitory check-in v4 — Ruishu WAF adapter via headless Chromium.

Flow: portal login (CAS + TAC slider) → ehallxgdt app → jQuery ajax
getKqInfo.do → addKqInfo.do.  Business POSTs go through the page's own
jQuery so the Ruishu WAF hook signs them (?ZUY2FAwZ=...).

Writes a status record compatible with the existing notifier
(/var/lib/swu-checkin/status.json) and exits 0 on success.

Env: SWUDK_USERNAME / SWUDK_PASSWORD (or read from /etc/swu-checkin/credentials.env)
     SWUDK_STATUS_FILE (default /var/lib/swu-checkin/status.json)
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
PORTAL = "https://ywtb.swu.edu.cn/"
APP_URL = "https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/*default/index.do"

# Status codes (mirrors swu_checkin.status.CheckinStatus)
NO_TASK = 0
SUCCESS = 1
ALREADY_CHECKED_IN = 2
LOGIN_FAILED = 3
DATA_ERROR = 4

# Upper bound for the whole do_tac loop so the v4 oneshot stays within the
# systemd TimeoutStartSec even when every slider attempt fails.
TAC_BUDGET = float(os.environ.get("SWUDK_TAC_BUDGET", "240"))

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
    """Locate the slider hole in the TAC captcha background image."""
    try:
        img = cv2.imdecode(np.frombuffer(base64.b64decode(bg_src.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    if img is None:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    S, V = hsv[..., 1], hsv[..., 2]
    mask = ((S < 45) & (V > 130) & (V < 208)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, _labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for i in range(1, n):
        x, y, w, h = stats[i][:4]
        area = int(stats[i][4])
        if 45 <= w <= 170 and 45 <= h <= 170 and area > 2200:
            if best is None or area > best[2]:
                best = (float(cents[i][0]), float(cents[i][1]), float(area))
    return best


def do_tac(pg) -> bool:
    """Solve the TAC slider captcha. Returns True when the check passes."""
    started = time.monotonic()
    for attempt in range(12):
        if time.monotonic() - started >= TAC_BUDGET:
            log(f"do_tac budget {TAC_BUDGET:.0f}s exhausted after {attempt} attempts")
            break
        pg.evaluate("() => { try { openSliderImage_(); } catch (e) {} }")
        pg.wait_for_timeout(1600)
        d = pg.evaluate("""() => {
            const bg = document.getElementById('tianai-captcha-slider-bg-img');
            return {bg: bg ? bg.src : null};
        }""")
        hole = find_hole(d["bg"]) if d.get("bg") else None
        log(f"tac attempt={attempt} hole={hole}")
        if not hole:
            continue
        base = hole[0] * 0.5
        for D in range(int(base - 40), int(base + 40) + 1, 4):
            if time.monotonic() - started >= TAC_BUDGET:
                break
            if D < 20:
                continue
            CHECK.clear()
            pg.mouse.move(0, 0)
            btn = pg.evaluate("""() => {
                const b = document.getElementById('tianai-captcha-slider-move-btn');
                if (!b) return null;
                const r = b.getBoundingClientRect();
                return {x: r.x, y: r.y, w: r.width, h: r.height};
            }""")
            if not btn:
                continue
            pg.mouse.move(btn["x"] + btn["w"] / 2, btn["y"] + btn["h"] / 2)
            pg.mouse.down()
            for i in range(1, 11):
                pg.mouse.move(btn["x"] + D * i / 10.0, btn["y"] + btn["h"] / 2)
                pg.wait_for_timeout(18)
            pg.mouse.up()
            pg.wait_for_timeout(1300)
            body = CHECK[0] if CHECK else ""
            log(f"D={D:.1f} check={body[:110]}")
            if tac_ok(body):
                log(f"TAC SUCCESS D={D:.1f}")
                return True
        # failed attempt: reopen slider fresh so the captcha reloads
        pg.evaluate("() => { try { openSliderImage_(); } catch (e) {} }")
        pg.wait_for_timeout(1200)
    return False


def record_status(code: int, message: str) -> bool:
    """Write the daily status record in the notifier-compatible format.

    Mirrors the Rust producer (swu-platform::storage): keeps up to 10 attempts
    of the day, publishes atomically via a ``.status.`` temp file (mode 0640),
    and always records a terminal status so the notifier never misses a run.

    Returns True when the record was written, False otherwise.
    """
    try:
        now = datetime.now(TZ)
        today = now.date().isoformat()
        path = os.environ.get("SWUDK_STATUS_FILE", "/var/lib/swu-checkin/status.json")
        attempts: list = []
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, dict) and old.get("date") == today and isinstance(old.get("attempts"), list):
                attempts = old["attempts"][-10:]
        except Exception:
            pass
        attempts.append({"at": now.isoformat(timespec="seconds"), "code": code, "message": message})
        payload = {
            "date": today,
            "attempts": attempts[-10:],
            "successful": any(a["code"] in (SUCCESS, ALREADY_CHECKED_IN) for a in attempts[-10:]),
        }
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".status.", dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            f.write("\n")
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
        log(f"status recorded: [{code}] {message}")
        return True
    except Exception as e:
        log(f"status record err: {e}")
        return False


def finish(code: int, message: str, rc: int) -> int:
    """Record the terminal status and return the process exit code.

    Returns non-zero when the status write itself failed so systemd notices
    instead of reporting success while today's record is stale.
    """
    if not record_status(code, message):
        log(f"status write failed for [{code}] {message}")
        return 1
    return rc


def main() -> int:
    user, pw = read_creds()
    if not user or not pw:
        log("no credentials")
        return LOGIN_FAILED
    log(f"user={user} pw_len={len(pw)}")

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
        ctx = b.new_context(user_agent=UA, viewport={"width": 1366, "height": 850})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.on("response", on_resp)

        pg.goto(PORTAL, wait_until="domcontentloaded")
        pg.wait_for_timeout(4000)
        log(f"url0={pg.url[:120]}")

        # Fill and submit the login form explicitly; after TAC success the
        # page itself calls $("#loginForm").submit(), but if that submit races
        # our navigation the evaluate context can be destroyed, so drive the
        # form from here instead.
        filled = pg.evaluate(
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

        if not do_tac(pg):
            log("!! TAC never passed")
            b.close()
            return finish(LOGIN_FAILED, "登录失败", LOGIN_FAILED)

        # The page submits #loginForm itself on TAC success; give it a moment
        # and make sure the browser leaves the CAS login page before going on.
        try:
            pg.evaluate("() => { try { document.getElementById('loginForm').submit(); } catch (e) {} }")
        except Exception:
            pass
        pg.wait_for_timeout(4000)
        log(f"url_after={pg.url[:150]} title={pg.title()}")

        # --- go to the app ---
        pg.goto(APP_URL, wait_until="domcontentloaded")
        pg.wait_for_timeout(8000)
        log(f"url_app={pg.url[:130]} title={pg.title()}")

        # The app page only defines WIS_CONFIG after the CAS redirect chain
        # finishes; poll for it instead of assuming a fixed load time.
        for i in range(5):
            if pg.evaluate("() => typeof WIS_CONFIG !== 'undefined'"):
                break
            log(f"app not ready ({i + 1}), retrying")
            pg.goto(APP_URL, wait_until="domcontentloaded")
            pg.wait_for_timeout(6000)

        # --- read KqInfo via the page's jQuery (WAF-hooked) ---
        info = pg.evaluate("""() => new Promise((resolve) => {
            try {
                const $ = window.jQuery || window.$;
                if (!$) { resolve('NO_JQ'); return; }
                $.ajax({
                    url: WIS_CONFIG.ROOT_PATH + '/sys/swmcqdkappswu/MobileJrqdController/getKqInfo.do',
                    type: 'POST',
                    data: {data: '{}'},
                    success: function (r) { resolve(JSON.stringify(r)); },
                    error: function (xhr, st, err) { resolve('ERR:' + st + ':' + err); }
                });
            } catch (e) { resolve('EX:' + e); }
        })""")
        log(f"kqinfo={str(info)[:900]}")

        # parse
        try:
            data = json.loads(str(info))
        except Exception:
            b.close()
            return finish(DATA_ERROR, "网络错误或数据异常", DATA_ERROR)
        if data.get("code") != "0":
            log(f"getKqInfo code={data.get('code')} msg={data.get('msg')}")
            b.close()
            return finish(DATA_ERROR, "网络错误或数据异常", DATA_ERROR)

        dd_list = data.get("data", {}).get("DD_LIST", [])
        qd_info = data.get("data", {}).get("QD_INFO", {})
        has_qd = str(qd_info.get("HAS_QD", "0"))

        if has_qd == "1":
            log(f"already signed in at {qd_info.get('DKSJ', '')}")
            b.close()
            return finish(ALREADY_CHECKED_IN, "已签到", 0)

        if not dd_list:
            log("no dorm info (DD_LIST empty)")
            b.close()
            return finish(NO_TASK, "今日无签到记录", 1)

        dd = dd_list[0]
        dddm = dd.get("DDDM", "")
        qd = dd.get("QDDD", "")
        jdz = dd.get("JDZB", "")
        wdz = dd.get("WDZB", "")
        log(f"signing DDDM={dddm} QDDD={qd} JDZB={jdz} WDZB={wdz}")

        # --- submit addKqInfo ---
        res = pg.evaluate(
            """(args) => new Promise((resolve) => {
            try {
                const $ = window.jQuery || window.$;
                const [dddm, qddz, jdz, wdz] = args;
                $.ajax({
                    url: WIS_CONFIG.ROOT_PATH + '/sys/swmcqdkappswu/MobileJrqdController/addKqInfo.do',
                    type: 'POST',
                    data: {data: JSON.stringify({DDDM: dddm, QDDZ: qddz, JDZB: jdz, WDZB: wdz})},
                    success: function (r) { resolve('OK:' + JSON.stringify(r)); },
                    error: function (xhr, st, err) { resolve('ERR:' + st + ':' + err); }
                });
            } catch (e) { resolve('EX:' + e); }
        })""",
            [dddm, qd, jdz, wdz],
        )
        log(f"addKqInfo={str(res)[:600]}")

        b.close()

        if str(res).startswith("OK:"):
            try:
                r = json.loads(str(res)[3:])
                code = str(r.get("code", ""))
                msg = str(r.get("msg", ""))
                log(f"server code={code} msg={msg}")
                if "#E101080000000" in code or "已打卡" in msg:
                    return finish(ALREADY_CHECKED_IN, "已签到", 0)
                elif r.get("code") == "0":
                    return finish(SUCCESS, "签到成功", 0)
                else:
                    return finish(DATA_ERROR, msg or "未知", 1)
            except Exception as e:
                log(f"parse err: {e}")
                return finish(DATA_ERROR, "响应解析失败", 1)
        else:
            return finish(LOGIN_FAILED, str(res)[:80], 1)


if __name__ == "__main__":
    sys.exit(main())
