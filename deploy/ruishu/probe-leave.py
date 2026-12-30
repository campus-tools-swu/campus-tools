"""One-off probe: dump the leave endpoint response shape before login."""

import sys

sys.path.insert(0, "/opt/swu-checkin-rust-v4")
import ruishu  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

PATHS = [
    "/gateway/fighter-baida/api/xsqjxj/listSelfLeaveData?page=1&size=100",
]

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context(user_agent=ruishu.UA)
    pg = ctx.new_page()
    pg.goto(ruishu.PORTAL, wait_until="domcontentloaded")
    print("url0=", pg.url[:90])
    for path in PATHS:
        try:
            out = pg.evaluate(
                """async (u) => {
                const r = await fetch(u, {credentials: 'include'});
                return r.status + ' | ' + (await r.text()).slice(0, 300);
            }""",
                path,
            )
            print(path, "=>", out[:400])
        except Exception as e:  # noqa: BLE001
            print(path, "ERR", e)
    b.close()
