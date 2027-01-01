import re
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (REPOSITORY_ROOT / relative_path).read_text(encoding="utf-8")


def test_notifier_target_is_externalized_from_public_systemd_unit():
    unit = _read("deploy/systemd/swu-checkin-notify.service")

    assert "EnvironmentFile=/etc/swu-checkin/notify.env" in unit
    assert "SWUDK_NOTIFY_TARGET=" not in unit
    assert not re.search(r"Environment=SWUDK_NOTIFY_TARGET=\d+", unit)


def test_notifier_has_a_separate_user_and_private_writable_directory():
    unit = _read("deploy/systemd/swu-checkin-notify.service")

    assert "DynamicUser=yes" in unit
    assert "User=swu-checkin-notify" in unit
    assert "SupplementaryGroups=swu-checkin" in unit
    assert "ProtectHome=true" in unit
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=" not in unit
    assert "StateDirectory=swu-checkin-notify" in unit
    assert "StateDirectoryMode=0700" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "CAP_DAC_OVERRIDE" not in unit
    assert "CAP_DAC_READ_SEARCH" not in unit


def test_checkin_service_uses_dedicated_account_and_private_state():
    unit = _read("deploy/systemd/swu-checkin.service")
    probe = _read("deploy/systemd/swu-checkin-probe.service")

    assert "User=swu-checkin" in unit
    assert "Group=swu-checkin" in unit
    assert "StateDirectory=swu-checkin" in unit
    assert "StateDirectoryMode=0770" in unit
    assert "Environment=SWUDK_LOCK_FILE=/var/lib/swu-checkin/checkin.lock" in unit
    assert "SWUDK_LOCK_FILE" not in probe
    assert "User=swu-checkin" in probe
    assert "Group=swu-checkin" in probe


def test_timers_use_explicit_shanghai_schedule_without_late_catchup():
    timer = _read("deploy/systemd/swu-checkin.timer")
    notify_timer = _read("deploy/systemd/swu-checkin-notify.timer")

    assert timer.count("Asia/Shanghai") == 3
    assert "OnCalendar=*-*-* 21:10:00 Asia/Shanghai" in timer
    assert "OnCalendar=*-*-* 21:29:00 Asia/Shanghai" in timer
    assert "OnCalendar=*-*-* 21:45:00 Asia/Shanghai" in timer
    assert "Persistent=false" in timer
    assert "Asia/Shanghai" in notify_timer
    # 通知每天只发一次，必须落在最后一轮尝试与学校 23:30 截止之后，
    # 否则会把「尚未签到」当成当日结论发出去。
    assert "OnCalendar=*-*-* 23:35:00 Asia/Shanghai" in notify_timer
    assert "Persistent=false" in notify_timer


def test_actions_use_locked_dependencies_and_shanghai_timezone():
    workflow = _read(".github/workflows/checkin.yml")
    ci = _read(".github/workflows/ci.yml")

    assert "TZ: Asia/Shanghai" in workflow
    assert "sha256sum -c tarball.sha256" in workflow
    assert '(cd "$install_dir" && sha256sum -c SHA256SUMS.txt)' in workflow
    assert '"$SWU_CLI_BIN" run --json' in workflow
    assert '"$SWU_CLI_BIN" actions-result' in workflow
    assert "tail -1" not in workflow
    assert "BASH_REMATCH" not in workflow
    assert "pip install" not in workflow
    assert "uv sync --locked --all-groups --python 3.13" in ci
    assert "actionlint/cmd/actionlint@v1.7.7" in ci
    assert "systemd-analyze verify deploy/systemd/*.service deploy/systemd/*.timer" in ci
    assert "systemd-analyze verify deploy/systemd/*.service deploy/systemd/*.timer" in ci
    assert "uv lock --check" in ci
    assert "verify-state-permissions.sh" in ci


def test_actions_treat_status_5_as_success_and_fail_on_real_errors():
    workflow = _read(".github/workflows/checkin.yml")

    assert '"$status_code" != "5"' in workflow
    assert "steps.execution_result.outputs.ok != 'true'" in workflow
    assert 'steps.checkin.outputs.status_code }}" = "5"' in workflow
    assert "exit 1" in workflow


def test_systemd_units_invoke_rust_cli_and_workspace_defines_single_cli():
    unit = _read("deploy/systemd/swu-checkin.service")
    cargo = _read("Cargo.toml")

    assert "ExecStart=/opt/swu-checkin-rust/bin/swu-checkin run" in unit
    assert ".venv" not in unit
    assert "python" not in unit.lower()
    assert '"crates/swu-cli"' in cargo


def test_telegram_deployment_uses_notify_preflight_instead_of_direct_enable():
    deployment = _read("DEPLOYMENT.md")

    assert "sudo swu-checkin-set-credentials --sync-notify" in deployment
    assert "sudo systemctl enable --now swu-checkin-notify.timer" not in deployment


def test_v4_units_are_hardened_and_notifier_compatible():
    unit = _read("deploy/systemd/swu-checkin-v4.service")

    assert "User=swu-checkin" in unit
    assert "Group=swu-checkin" in unit
    assert "StateDirectory=swu-checkin" in unit
    assert "StateDirectoryMode=0770" in unit
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=/var/lib/swu-checkin" in unit
    assert "SWUDK_STATUS_FILE=/var/lib/swu-checkin/status.json" in unit
    assert "ExecStart=/opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-rust-v4/ruishu.py" in unit
    assert "TimeoutStartSec=600" in unit


def test_v4_falls_back_to_the_http_line_when_the_browser_path_fails() -> None:
    """滑块没过时由纯 HTTP 通路自动兜一次（2027-01-01 当晚就是这么救回来的）。

    安全性来自 `checkin_http.decide()`：提交前先回读 `already_signed`，「已打卡」
    与「不在打卡时段」都退 0，所以 `OnFailure` 只会在真失败后补一次提交，
    而两条通路共用 `checkin.lock` 保证不会并发写。
    """
    unit = _read("deploy/systemd/swu-checkin-v4.service")
    assert "OnFailure=swu-checkin-http.service" in unit, "v4 失败后应交给纯 HTTP 通路兜底"

    doc = _read("docs/http-mainline.md")
    assert "OnFailure=swu-checkin-http.service" in doc, "兜底的启用方式要写在纯 HTTP 主线文档里"
    assert "swu-checkin-http.timer` 继续保持 disabled" in doc, "兜底不是主线，别把两套 timer 一起开"

    source = _read("deploy/xgdt/checkin_http.py")
    assert "return False, ruishu.ALREADY_CHECKED_IN" in source, "兜底依赖提交前回读「已打卡」，否则会重复提交"


# 学校窗口 21:00–23:30（getKqInfo 的 CONFIG_INFO.DKKSSJ / DKJSSJ）。后两档只是滑块
# 失败时的兜底：当天一旦记成成功终态，适配器会直接跳过后续时点。改时点必须同时改
# DEPLOYMENT.md 与 docs/ruishu-waf.md，否则 unit 与文档会悄悄漂移。
V4_SLOTS = ("21:10", "21:29", "21:45", "22:30", "23:00")


def test_v4_timer_keeps_existing_shanghai_schedule():
    timer = _read("deploy/systemd/swu-checkin-v4.timer")

    assert timer.count("Asia/Shanghai") == len(V4_SLOTS)
    for slot in V4_SLOTS:
        assert f"OnCalendar=*-*-* {slot}:00 Asia/Shanghai" in timer
    for slot in V4_SLOTS:
        hour, minute = (int(part) for part in slot.split(":"))
        assert 21 * 60 <= hour * 60 + minute <= 23 * 60 + 30, f"{slot} 落在学校窗口之外"
    assert "Persistent=false" in timer
    assert "Unit=swu-checkin-v4.service" in timer


# 纯 HTTP 主线与 v4 共用同一套时点安排，切换 timer 时不应改变当晚节奏。
HTTP_SLOTS = ("21:10", "21:29", "21:45", "22:30", "23:00")


def test_http_line_units_mirror_the_browser_path_without_a_browser():
    unit = _read("deploy/systemd/swu-checkin-http.service")
    timer = _read("deploy/systemd/swu-checkin-http.timer")

    assert "User=swu-checkin" in unit
    assert "Group=swu-checkin" in unit
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=/var/lib/swu-checkin" in unit
    assert "Environment=SWUDK_STATUS_FILE=/var/lib/swu-checkin/status.json" in unit
    assert "Environment=SWUDK_LOCK_FILE=/var/lib/swu-checkin/checkin.lock" in unit
    assert "Environment=SWUDK_XGDT_STATE_DIR=/var/lib/swu-checkin" in unit
    # 装到服务器后 ruishu.py 在 v4 的目录里，不复制第二份，靠这个变量指过去。
    assert "Environment=SWUDK_RUISHU_DIR=/opt/swu-checkin-rust-v4" in unit
    assert "ExecStart=/opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-xgdt/checkin_http.py" in unit
    # 主线的意义就在于不启动 Chromium：unit 不该再带 Playwright 浏览器路径，
    # 超时也应按秒级而非 v4 的 600 秒预算来设。
    assert "PLAYWRIGHT_BROWSERS_PATH" not in unit
    assert "TimeoutStartSec=180" in unit

    assert timer.count("Asia/Shanghai") == len(HTTP_SLOTS)
    for slot in HTTP_SLOTS:
        assert f"OnCalendar=*-*-* {slot}:00 Asia/Shanghai" in timer
    assert "Persistent=false" in timer
    assert "Unit=swu-checkin-http.service" in timer


def test_both_lines_failing_alerts_immediately_without_eating_the_daily_summary() -> None:
    """两条通路都失败时立刻报警，且报警不许把 23:35 的每日汇总挤掉。

    2027-01-01 的形状是 21:10/21:29/21:45 挂、21:51 成。若即时告警与每日汇总共用
    同一个「每天只发一次」守卫目录，那条 21:10 的 ❌ 会写掉守卫，随后的 ✅ 汇总
    被跳过——用户只会看到一条误报且再也收不到结论。守卫按目录隔离，所以两条 unit
    的 `SWUDK_NOTIFY_STATE_DIR` 必须不同。
    """
    http_unit = _read("deploy/systemd/swu-checkin-http.service")
    assert "OnFailure=swu-checkin-notify-alert.service" in http_unit, "HTTP 兜底再失败就说明两条线都黑了，应立刻报警"

    alert = _read("deploy/systemd/swu-checkin-notify-alert.service")
    summary = _read("deploy/systemd/swu-checkin-notify.service")
    alert_dir = re.search(r"Environment=SWUDK_NOTIFY_STATE_DIR=(\S+)", alert)
    summary_dir = re.search(r"Environment=SWUDK_NOTIFY_STATE_DIR=(\S+)", summary)
    assert alert_dir and summary_dir, "两条通知 unit 都要显式写出投递记录目录"
    assert alert_dir.group(1) != summary_dir.group(1), "守卫目录相同 → 报警会吃掉当天的每日汇总"
    assert "StateDirectory=swu-checkin-alert" in alert
    # DynamicUser= 下 StateDirectory 的实体在 /var/lib/private/<名>；CLI 的私有目录校验只
    # 认 /var/lib/swu-checkin-notify 那一个符号链接，所以必须写实体路径（2027-01-02 实测）。
    assert "Environment=SWUDK_NOTIFY_STATE_DIR=/var/lib/private/swu-checkin-alert" in alert, (
        "写 /var/lib/swu-checkin-alert 会撞上 notify stage=guard reason=state_error"
    )
    assert "state_error" in alert, "unit 里要留下这条硬编码的由来，否则有人会改回裸名"

    # 报警读的是同一份状态文件，且权限模型与汇总一致（组读 status.json）
    assert "Environment=SWUDK_STATE_DIR=/var/lib/swu-checkin" in alert
    assert "SupplementaryGroups=swu-checkin" in alert
    assert "ExecStart=/opt/swu-checkin-rust/bin/swu-checkin-notify" in alert
    for hardening in ("DynamicUser=yes", "ProtectSystem=strict", "NoNewPrivileges=true"):
        assert hardening in alert, f"新增 unit 不许比 notify 松：缺 {hardening}"

    # 只由 OnFailure= 拉起：没有 [Install]，也没有第二个 timer
    # 注释里会出现「[Install]」这个词，所以只认段首的 section header
    assert "\n[Install]" not in alert and "WantedBy=" not in alert, "报警 unit 不该被 enable"
    assert "swu-checkin-notify-alert" not in _read("deploy/systemd/swu-checkin-notify.timer")
    assert "swu-checkin-notify-alert" not in _read("deploy/systemd/swu-checkin-http.timer")

    doc = _read("docs/http-mainline.md")
    assert "OnFailure=swu-checkin-notify-alert.service" in doc, "报警链要写在兜底文档里"
    assert "/var/lib/private/swu-checkin-alert" in doc, "独立守卫目录是这套设计的关键，必须解释"
    assert "state_error" in doc, "路径写法这个坑要写在文档里"
    assert "swu-checkin-notify-alert.service /etc/systemd/system/" in _read("DEPLOYMENT.md")
