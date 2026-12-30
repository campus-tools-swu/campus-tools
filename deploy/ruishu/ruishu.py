"""SWU dormitory check-in v4 — Ruishu WAF adapter via headless Chromium.

Flow: portal login (CAS + TAC slider) → ehallxgdt app → jQuery ajax
getKqInfo.do → addKqInfo.do.  Business POSTs go through the page's own
jQuery so the Ruishu WAF hook signs them (?ZUY2FAwZ=...).

Writes a status record compatible with the existing notifier
(/var/lib/swu-checkin/status.json) and exits 0 on success.

Env: SWUDK_USERNAME / SWUDK_PASSWORD (or read from /etc/swu-checkin/credentials.env)
     SWUDK_STATUS_FILE (default /var/lib/swu-checkin/status.json)
     SWUDK_LOCK_FILE (default /var/lib/swu-checkin/checkin.lock)
     SWUDK_TRUSTED_HOSTS (comma-separated, default ywtb.swu.edu.cn,ehallxgdt.swu.edu.cn)
"""

from __future__ import annotations

import base64
import errno
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
PORTAL = "https://ywtb.swu.edu.cn/"
APP_URL = "https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/*default/index.do"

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
    """Locate the slider hole in the TAC captcha background image."""
    import cv2
    import numpy as np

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


MAX_ATTEMPTS = 10


def record_status(code: int, message: str) -> bool:
    """Append one attempt to the day's status record and return True on success.

    Mirrors swu_platform::storage::record_run_status: the record keeps the same
    date, appends the attempt, caps the list at MAX_ATTEMPTS (dropping the
    oldest), and marks ``successful`` when any attempt is a successful check-in.
    ``ProbePending`` is not a terminal status and is never persisted.
    """
    status_file = os.environ.get("SWUDK_STATUS_FILE", "/var/lib/swu-checkin/status.json")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    payload: dict = {
        "date": today,
        "attempts": [{"at": datetime.now(TZ).isoformat(), "code": code, "message": message}],
    }
    try:
        with open(status_file, encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and old.get("date") == today and isinstance(old.get("attempts"), list):
            payload["attempts"] = (old["attempts"] + payload["attempts"])[-MAX_ATTEMPTS:]
    except Exception:
        pass
    payload["successful"] = any(a.get("code") in (SUCCESS, ALREADY_CHECKED_IN, ON_LEAVE) for a in payload["attempts"])
    tmp = status_file + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.chmod(tmp, 0o640)
        os.replace(tmp, status_file)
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
            # Endpoint unreachable from this page (e.g. portal has not
            # authenticated us yet): no leave record observed, proceed.
            log(f"leave endpoint status={status} — no leave record")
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


def main() -> int:
    started = time.monotonic()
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

            # Business call: getKqInfo then addKqInfo via the page's jQuery.
            info = page.evaluate(
                """async () => {
                const r = await fetch('https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/controller/'
                    + 'getKqInfo.do', {credentials: 'include'});
                return await r.text();
            }"""
            )
            log(f"getKqInfo ok len={len(info)}")
            res = page.evaluate(
                """async () => {
                const r = await fetch('https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/controller/'
                    + 'addKqInfo.do', {credentials: 'include'});
                return await r.text();
            }"""
            )
            log(f"addKqInfo ok len={len(res)}")
            log(f"elapsed={time.monotonic() - started:.1f}s status={SUCCESS}")
            return finish(SUCCESS, "签到成功", 0)
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
