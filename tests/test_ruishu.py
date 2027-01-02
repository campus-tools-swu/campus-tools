"""Offline tests for the v4 Ruishu WAF adapter (deploy/ruishu/ruishu.py)."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "deploy" / "ruishu" / "ruishu.py"


def _load_adapter(estimator: str = "edge") -> ModuleType:
    """加载适配器。

    do_tac 的合成夹具（那块假背景）是按「彩度压制」判据画的，所以测试默认跑 edge；
    生产默认是哪一个由 `test_the_shipped_default_estimator_is_wash` 从源码钉住。
    """
    spec = importlib.util.spec_from_file_location("swu_checkin_ruishu", ADAPTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TAC_ESTIMATOR = estimator
    return module


def test_status_codes_match_rust_core() -> None:
    module = _load_adapter()
    assert module.NO_TASK == 0
    assert module.SUCCESS == 1
    assert module.ALREADY_CHECKED_IN == 2
    assert module.LOGIN_FAILED == 3
    assert module.DATA_ERROR == 4


def test_tac_ok_accepts_token_and_rejects_failures() -> None:
    module = _load_adapter()
    assert module.tac_ok('{"code":200,"data":{"token":"SLIDER2_0f0e0d"}}')
    assert module.tac_ok('{"code":200,"data":{"token":"x"},"msg":"ok"}')
    assert not module.tac_ok('{"code":4001,"msg":"基础校验失败"}')
    assert not module.tac_ok("")


@pytest.mark.parametrize(
    ("code", "message", "successful"),
    [
        (0, "今日无签到记录", False),
        (1, "签到成功", True),
        (2, "已签到", True),
        (3, "登录失败", False),
        (4, "网络错误或数据异常", False),
    ],
)
def test_record_status_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    message: str,
    successful: bool,
) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    module.record_status(code, message)
    payload = json.loads(status.read_text(encoding="utf-8"))
    assert payload["successful"] is successful
    assert payload["attempts"][0]["code"] == code
    assert payload["attempts"][0]["message"] == message


def test_record_status_keeps_same_day_attempts_and_caps_at_ten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    for i in range(12):
        module.record_status(module.SUCCESS if i % 2 == 0 else module.LOGIN_FAILED, f"m{i}")
    payload = json.loads(status.read_text(encoding="utf-8"))
    assert len(payload["attempts"]) == 10
    # 契约消息，不是传进来的细节串（细节只进 journal）
    assert payload["attempts"][-1]["message"] == module.CANONICAL_MESSAGE[module.LOGIN_FAILED]
    assert payload["successful"] is True


def test_record_status_resets_attempts_when_day_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    old = {
        "date": "2000-01-01",
        "attempts": [{"at": "2000-01-01T00:00:00+08:00", "code": 1, "message": "签到成功"}],
        "successful": True,
    }
    status.write_text(json.dumps(old), encoding="utf-8")
    module.record_status(module.LOGIN_FAILED, "登录失败")
    payload = json.loads(status.read_text(encoding="utf-8"))
    assert len(payload["attempts"]) == 1
    assert payload["attempts"][0]["code"] == 3
    assert payload["successful"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_record_status_file_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    module.record_status(module.SUCCESS, "签到成功")
    assert status.stat().st_mode & 0o777 == 0o640


def test_record_status_returns_true_on_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    assert module.record_status(module.SUCCESS, "签到成功") is True


def test_record_status_returns_false_when_write_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    # os.replace onto an existing directory fails; record_status must not raise.
    status_dir = tmp_path / "status.json"
    status_dir.mkdir()
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status_dir))
    assert module.record_status(module.SUCCESS, "签到成功") is False


def test_finish_returns_nonzero_when_status_write_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    status_dir = tmp_path / "status.json"
    status_dir.mkdir()
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status_dir))
    assert module.finish(module.SUCCESS, "签到成功", 0) == 1


def test_finish_returns_rc_when_status_write_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    assert module.finish(module.ALREADY_CHECKED_IN, "已签到", 0) == 0
    payload = json.loads(status.read_text(encoding="utf-8"))
    assert payload["attempts"][0]["code"] == module.ALREADY_CHECKED_IN


def test_find_hole_locates_synthetic_square() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    module = _load_adapter()
    img = np.full((200, 300, 3), 40, np.uint8)
    img[100:160, 200:260] = (200, 200, 200)
    src = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode("ascii")
    hole = module.find_hole(src)
    assert hole is not None
    assert hole[0] == pytest.approx(230.0, abs=2.0)
    assert hole[1] == pytest.approx(130.0, abs=2.0)


def test_find_hole_returns_none_without_candidate() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    module = _load_adapter()
    img = np.full((200, 300, 3), 40, np.uint8)
    src = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode("ascii")
    assert module.find_hole(src) is None


def test_find_hole_tolerates_bad_base64() -> None:
    module = _load_adapter()
    assert module.find_hole("data:image/png;base64,%%%") is None


def test_read_creds_prefers_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    monkeypatch.setenv("SWUDK_USERNAME", "u1")
    monkeypatch.setenv("SWUDK_PASSWORD", "p1")
    assert module.read_creds() == ("u1", "p1")


class _FakePage:
    """Minimal stand-in for a Playwright page: records the call, replays a body."""

    def __init__(self, body: str) -> None:
        self.body = body
        self.args: dict | None = None

    def evaluate(self, script: str, arg=None):  # noqa: ANN001, ANN201
        self.args = arg
        return {"status": 200, "body": self.body}


def test_api_base_is_the_controller_path_that_answers_json() -> None:
    """Regression guard: `/controller/` returns an HTML shell, not the API."""
    module = _load_adapter()
    assert module.API_BASE.startswith("https://ehallxgdt.swu.edu.cn/")
    assert module.API_BASE.endswith("/swmcqdkappswu/MobileJrqdController/")


def test_api_post_sends_a_data_form_inside_the_page() -> None:
    module = _load_adapter()
    page = _FakePage(json.dumps({"code": "0", "msg": "成功", "data": {}}, ensure_ascii=False))
    resp = module.api_post(page, "getKqInfo.do", {})
    assert page.args is not None
    assert page.args["u"] == module.API_BASE + "getKqInfo.do"
    assert page.args["b"] == "data=%7B%7D"
    assert module.api_ok(resp)
    assert "XMLHttpRequest" in module.JS_POST


def test_encode_form_round_trips_non_ascii_payloads() -> None:
    module = _load_adapter()
    payload = {"DDDM": "f87e", "QDDZ": "梅园区", "JDZB": "106.4", "WDZB": "29.8"}
    encoded = module.encode_form(payload)
    assert encoded.startswith("data=")
    assert json.loads(urllib.parse.unquote(encoded[len("data=") :])) == payload


def test_parse_api_response_rejects_the_html_shell() -> None:
    """2 262 bytes of HTML used to be logged as `addKqInfo ok len=2262` and called success."""
    module = _load_adapter()
    resp = module.parse_api_response({"status": 200, "body": "<!DOCTYPE html><html><body>x</body></html>"})
    assert resp["json_ok"] is False
    assert module.api_ok(resp) is False
    assert module.is_repeat_rejection(resp) is False


@pytest.mark.parametrize("code", ["0", 0])
def test_api_ok_accepts_both_success_code_spellings(code: object) -> None:
    module = _load_adapter()
    assert module.api_ok({"json_ok": True, "code": code}) is True
    assert module.api_ok({"json_ok": True, "code": "#E101080000000"}) is False


def test_reads_of_nested_sections_and_window_label() -> None:
    module = _load_adapter()
    resp = {
        "json_ok": True,
        "code": "0",
        "data": {
            "QD_INFO": {"HAS_QD": "1"},
            "CONFIG_INFO": {"IN_TIME": "1", "DKKSSJ": "21:00", "DKJSSJ": "23:30"},
        },
    }
    assert module.has_checked_in(resp) is True
    assert module.in_window(resp) is True
    assert module.window_label(resp) == "21:00-23:30"
    empty = {"json_ok": True, "code": "0", "data": {}}
    assert module.has_checked_in(empty) is False
    assert module.in_window(empty) is False
    assert module.window_label(empty) == "?-?"


def test_sections_tolerate_json_encoded_strings() -> None:
    module = _load_adapter()
    resp = {"json_ok": True, "code": "0", "data": {"QD_INFO": '{"HAS_QD": "1"}'}}
    assert module.has_checked_in(resp) is True


def test_first_place_maps_qddd_onto_the_submit_field() -> None:
    module = _load_adapter()
    resp = {
        "json_ok": True,
        "code": "0",
        "data": {"DD_LIST": [{"DDDM": "f87e", "QDDD": "梅园区", "JDZB": "106.4", "WDZB": "29.8", "YXFW": 200}]},
    }
    assert module.first_place(resp) == {"DDDM": "f87e", "QDDZ": "梅园区", "JDZB": "106.4", "WDZB": "29.8"}


@pytest.mark.parametrize(
    "broken",
    [{}, {"data": {}}, {"data": []}, {"data": {"DD_LIST": []}}, {"data": {"DD_LIST": [{"DDDM": "f87e"}]}}],
)
def test_first_place_requires_the_fields_the_platform_validates(broken: dict) -> None:
    module = _load_adapter()
    assert module.first_place({**broken, "json_ok": True, "code": "0"}) is None


def test_repeat_rejection_is_not_a_transport_failure() -> None:
    module = _load_adapter()
    body = json.dumps({"code": "#E101080000000", "msg": " 未获取到应打卡任务，不可重复打卡！"}, ensure_ascii=False)
    resp = module.parse_api_response({"status": 200, "body": body})
    assert module.api_ok(resp) is False
    assert module.is_repeat_rejection(resp) is True


def test_slider_drag_distance_uses_the_measured_scale() -> None:
    module = _load_adapter()
    assert module.slider_drag_distance(202.4, 600, 300) == pytest.approx(101.2)
    assert module.slider_drag_distance(100, 600, 600) == pytest.approx(100.0)


@pytest.mark.parametrize(("natural", "shown"), [(0, 300), (600, 0), (600, 3000), (1200, 100)])
def test_slider_drag_distance_rejects_unusable_geometry(natural: int, shown: int) -> None:
    module = _load_adapter()
    assert module.slider_drag_distance(100.0, natural, shown) is None


class _PumpPage:
    """Only the polling yield matters here: it has to go through Playwright."""

    def __init__(self) -> None:
        self.yields: list[int] = []

    def wait_for_timeout(self, ms: int) -> None:
        self.yields.append(ms)


def test_wait_tac_result_skips_empty_captures(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    monkeypatch.setattr(module, "CHECK", ["", "<err>", '{"code":200,"data":{"token":"x"}}'])
    assert module.tac_ok(module.wait_tac_result(_PumpPage(), timeout_s=0.5))
    monkeypatch.setattr(module, "CHECK", [])
    assert module.wait_tac_result(_PumpPage(), timeout_s=0.2) == ""


def test_wait_tac_result_yields_to_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plain time.sleep would starve the sync loop, so on_resp could never fill CHECK."""
    module = _load_adapter()
    monkeypatch.setattr(module, "CHECK", [])
    page = _PumpPage()
    assert module.wait_tac_result(page, timeout_s=0.5) == ""
    assert page.yields, "the poll must pump the Playwright event loop"


def test_find_hole_loose_pass_recovers_a_hole_the_strict_mask_misses() -> None:
    """A hole brighter than the strict window (V>208) is exactly what the old code dropped."""
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    module = _load_adapter()
    img = np.full((200, 300, 3), 20, np.uint8)
    img[90:150, 150:210] = (215, 215, 215)
    src = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode("ascii")
    hole = module.find_hole(src)
    assert hole is not None
    assert hole[0] == pytest.approx(180.0, abs=2.0)
    assert hole[1] == pytest.approx(120.0, abs=2.0)


def test_day_is_recorded_only_counts_today_and_successful_end_states() -> None:
    module = _load_adapter()
    today = "2026-12-31"

    def record(date: str, codes: list[int]) -> dict:
        return {"date": date, "attempts": [{"code": c, "message": "m"} for c in codes], "successful": True}

    assert module.day_is_recorded(record(today, [module.SUCCESS]), today) is True
    assert module.day_is_recorded(record(today, [module.ALREADY_CHECKED_IN]), today) is True
    assert module.day_is_recorded(record(today, [module.ON_LEAVE]), today) is True
    assert module.day_is_recorded(record(today, [module.LOGIN_FAILED, module.DATA_ERROR]), today) is False
    assert module.day_is_recorded(record("2026-12-30", [module.SUCCESS]), today) is False
    assert module.day_is_recorded(record(today, []), today) is False
    assert module.day_is_recorded({}, today) is False


def test_already_recorded_today_skips_later_slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    today = datetime.now(module.TZ).strftime("%Y-%m-%d")
    status.write_text(
        json.dumps({"date": today, "attempts": [{"code": 1, "message": "签到成功"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    assert module.already_recorded_today() is True
    monkeypatch.setenv("SWUDK_SKIP_IF_DONE", "0")
    assert module.already_recorded_today() is False


def test_already_recorded_today_is_false_for_failed_days_or_missing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    assert module.already_recorded_today() is False
    today = datetime.now(module.TZ).strftime("%Y-%m-%d")
    status.write_text(
        json.dumps({"date": today, "attempts": [{"code": 4, "message": "滑块校验失败"}]}),
        encoding="utf-8",
    )
    assert module.already_recorded_today() is False


class _RetryPage:
    """Fails the first *fail_times* business XHRs, then answers with real-shaped JSON."""

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0
        self.navigations = 0

    def evaluate(self, script: str, arg=None):  # noqa: ANN001
        self.calls += 1
        if self.calls <= self.fail_times:
            return {"status": 0, "body": ""}
        return {
            "status": 200,
            "body": json.dumps(
                {"code": "0", "msg": "成功", "data": {"QD_INFO": {"HAS_QD": "1"}}},
                ensure_ascii=False,
            ),
        }

    def wait_for_timeout(self, ms: int) -> None:
        return None

    def goto(self, url: str, wait_until: str | None = None) -> None:
        self.navigations += 1
        return None


def test_get_kq_info_retries_a_settling_page() -> None:
    """`http=0` right after the CAS redirect is a race, not a data error."""
    module = _load_adapter()
    page = _RetryPage(fail_times=1)
    resp = module.get_kq_info(page)
    assert module.api_ok(resp) is True
    assert module.has_checked_in(resp) is True
    assert page.calls == 2
    assert page.navigations == 0


def test_get_kq_info_re_enters_the_app_on_the_last_try() -> None:
    module = _load_adapter()
    page = _RetryPage(fail_times=2)
    resp = module.get_kq_info(page)
    assert module.api_ok(resp) is True
    assert page.calls == 3
    assert page.navigations == 1


def test_get_kq_info_gives_up_after_three_tries() -> None:
    module = _load_adapter()
    page = _RetryPage(fail_times=99)
    resp = module.get_kq_info(page)
    assert module.api_ok(resp) is False
    assert page.calls == 3


class _SettlePage:
    """Answers with `HAS_QD="0"` for the first *lag* reads, then `"1"`."""

    def __init__(self, lag: int) -> None:
        self.lag = lag
        self.calls = 0
        self.waits = 0

    def evaluate(self, script: str, arg=None):  # noqa: ANN001
        self.calls += 1
        signed = "1" if self.calls > self.lag else "0"
        return {
            "status": 200,
            "body": json.dumps(
                {"code": "0", "msg": "成功", "data": {"QD_INFO": {"HAS_QD": signed}}},
                ensure_ascii=False,
            ),
        }

    def wait_for_timeout(self, ms: int) -> None:
        self.waits += 1


def test_verify_submission_returns_immediately_when_the_record_is_there() -> None:
    module = _load_adapter()
    page = _SettlePage(lag=0)
    assert module.has_checked_in(module.verify_submission(page, tries=3, settle_ms=10)) is True
    assert (page.calls, page.waits) == (1, 0)


def test_verify_submission_waits_for_a_lagging_record() -> None:
    """`code="0"` with HAS_QD=0 is still settling, not a failed night."""
    module = _load_adapter()
    page = _SettlePage(lag=2)
    assert module.has_checked_in(module.verify_submission(page, tries=3, settle_ms=10)) is True
    assert (page.calls, page.waits) == (3, 2)


def test_verify_submission_stops_after_the_retry_budget() -> None:
    module = _load_adapter()
    page = _SettlePage(lag=99)
    assert module.has_checked_in(module.verify_submission(page, tries=3, settle_ms=10)) is False
    assert (page.calls, page.waits) == (3, 2)


class _TacPage:
    """TAC 的极简替身：几何固定，背景图按脚本给出。"""

    def __init__(self, srcs: list[str]) -> None:
        self.srcs = srcs
        self.pulls = 0

    def evaluate(self, script: str, arg=None):  # noqa: ANN001, ANN201
        if "openSliderImage_" in script:
            return None
        if "bg.src" in script:  # JS_TAC_BG_SRC：取背景 data URL
            src = self.srcs[min(self.pulls, len(self.srcs) - 1)]
            self.pulls += 1
            return src
        if "slider-move-img" in script:  # JS_TAC_PIECE_SRC：小图给一张假的 data 图
            return "data:image/png;base64,AAAA"
        return {
            "nw": 300.0,
            "nh": 150.0,
            "complete": True,
            "bg": {"x": 0.0, "y": 0.0, "w": 300.0, "h": 150.0},
            "btn": {"x": 10.0, "y": 200.0, "w": 40.0, "h": 40.0},
        }

    def wait_for_timeout(self, ms: int) -> None:  # noqa: ARG002
        return None


def _drive_do_tac(module: ModuleType, srcs: list[str], attempts: int) -> list[float]:
    """跑 do_tac（结果一律「未通过」），返回每次真正拖到的目标距离。"""
    drags: list[float] = []
    module.TAC_MAX_ATTEMPTS = attempts
    module.TAC_BUDGET = 600.0
    module.TAC_DRAG_MODE = "js"
    module.find_hole = lambda _src: (120.0, 60.0)
    module.find_hole_edge = lambda _bg, _piece: (120.0, 60.0, 1.0)
    module.slider_drag_distance = lambda _hx, _nw, _sw: 100.0
    module.drag_slider_dispatch = lambda pg, dest: drags.append(dest)
    module.wait_tac_result = lambda pg, timeout_s=0.0: ""  # noqa: ARG005
    assert module.do_tac(_TacPage(srcs)) is False
    return drags


def test_offset_ladder_shifts_each_submission_in_turns() -> None:
    """阶梯是量「估计器有没有系统偏差」的仪器：按次轮换、可关。

    03:42 的探针 5/5 全 4001，而离线 9/13 —— 要么上报的背景宽度不对（结构性），要么
    估计有恒定偏移。阶梯让一次登录就同时试出 -40/0/+40 三个方向，哪一档开始通过就说明
    该往哪边修。空阶梯（默认）必须完全不改变位移。
    """
    module = _load_adapter()
    srcs = [f"data:image/png;base6,{c * 8}" for c in "ABCDEF"]

    module.TAC_OFFSET_LADDER = (-10.0, 10.0)
    assert _drive_do_tac(module, srcs, attempts=4) == [90.0, 110.0, 90.0, 110.0]

    module.TAC_OFFSET_LADDER = ()
    assert _drive_do_tac(module, srcs, attempts=2) == [100.0, 100.0]


def test_every_embedded_js_snippet_parses() -> None:
    """每个 JS_* 常量都得能被 node 解析。

    2027-01-02 的教训：往 JS_SNAP_REPORT 里加两个字段时多写了一个逗号，Python 侧一切正常
    （那只是一段字符串），但 `pg.evaluate` 每次抛语法错误、被 `except` 吞掉，结果线上日志里
    的 `sdk=` 静默消失了一整轮。JS 语法只有 JS 引擎说了算，所以直接让 node 过一遍。
    """
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("没有 node，跳过内嵌 JS 的语法检查")
    module = _load_adapter()
    snippets = {
        name: value for name, value in vars(module).items() if name.startswith("JS_") and isinstance(value, str)
    }
    assert len(snippets) >= 8, f"没抓到内嵌 JS 常量：{sorted(snippets)}"
    script = (
        "const items = JSON.parse(process.argv[1]); let bad = [];"
        "for (const [name, src] of items) {"
        "  try { new Function('return ' + src); } catch (e) { bad.push(name + ': ' + e.message); }"
        "}"
        "console.log(bad.join('\\n'));"
    )
    out = subprocess.run(  # noqa: S603
        [node, "-e", script, json.dumps(sorted(snippets.items()))],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert not out.stdout.strip(), "内嵌 JS 语法错误：\n" + out.stdout.strip()


def test_a_missing_submission_is_forced_through_the_sdk_callback() -> None:
    """拖完一个请求都没发时，我们自己调 SDK 的 endCallback 补交，而不是白等一轮。

    线上约 4 成的尝试是 `cap=0/0`：SDK 的 move() 记了 20 多个轨迹点，up() 却在提交前抛了
    （`Cannot read properties of undefined (reading 'offsetWidth')`），而它第一句 destroyEvent
    已经把监听摘掉，所以永远等不到 /cas/check。endCallback 是它打包 + POST 的那个回调（`data`
    的自定义编码也在里面），补调一次就把这一轮救回来。
    """
    module = _load_adapter()
    module.TAC_MAX_ATTEMPTS = 1
    module.TAC_BUDGET = 600.0
    module.TAC_DRAG_MODE = "js"
    module.TAC_OFFSET_LADDER = ()
    module.find_hole = lambda _src: (120.0, 60.0)
    module.find_hole_edge = lambda _bg, _piece: (120.0, 60.0, 1.0)
    module.slider_drag_distance = lambda _hx, _nw, _sw: 100.0
    module.drag_slider_dispatch = lambda pg, dest: None

    waits = [0]

    def fake_wait(_pg, timeout_s: float = 0.0) -> str:  # noqa: ARG001
        waits[0] += 1
        return "" if waits[0] == 1 else '{"code":200,"data":{"token":"SLIDER2_x"}}'

    module.wait_tac_result = fake_wait
    page = _TacPage(["data:image/png;base6,AAAAAAAA"])
    real = page.evaluate
    seen: list[str] = []

    def evaluate(script, arg=None):
        seen.append(script)
        return "forced" if "c.endCallback(" in script else real(script, arg)

    page.evaluate = evaluate
    assert module.do_tac(page) is True, "补交拿到 200 就该算过，不能继续下一轮"
    assert waits[0] == 2, "先等一次确认没提交，补交之后再等一次"
    assert any("endCallback" in script for script in seen)


def test_do_tac_walks_a_repeated_picture_off_the_same_distance() -> None:
    """openSliderImage_() 换回同一张图时，不能再拖到同一个像素上。

    2027-01-01 的 36 次尝试里出现了四次完全相同的距离（D=106.2 三次、D=26.8 三次），
    同一张图 + 同一个距离只会被同样地拒绝，那几次尝试等于白花。
    """
    module = _load_adapter()
    same = ["data:image/png;base6,AAAAAAAA"] * 3
    drags = _drive_do_tac(module, same, attempts=3)
    assert len(drags) == 3
    assert drags[1] != drags[0], "换回同一张图却拖到同一个距离，等于重放同一次失败"
    assert drags[2] not in (drags[0], drags[1])
    assert all(d > 0 for d in drags)


def test_do_tac_keeps_the_measured_distance_when_the_picture_changes() -> None:
    """换图成功（背景 data URL 变了）就不该人为偏移，否则把正确的量也抖掉了。"""
    module = _load_adapter()
    srcs = ["data:image/png;base6,AAA", "data:image/png;base6,BBB", "data:image/png;base6,AAA"]
    drags = _drive_do_tac(module, srcs, attempts=3)
    assert drags == [100.0, 100.0, 100.0]


def test_tac_check_window_waits_out_the_empty_captures(monkeypatch: pytest.MonkeyPatch) -> None:
    """空的 check 捕获不等于滑块被拒：窗口 4 s 时 15 次里有 10 次什么都没抓到。"""
    module = _load_adapter()
    assert module.TAC_CHECK_WAIT >= 8.0, "捕获窗口要能等到迟到的 /cas/check"

    monkeypatch.setenv("SWUDK_TAC_CHECK_WAIT", "12")
    assert _load_adapter().TAC_CHECK_WAIT == 12.0


def _png_data_url(img: object) -> str:
    import cv2

    ok, buf = cv2.imencode(".png", img)
    assert ok
    return "data:image/png;base64," + base64.b64encode(buf.tobytes()).decode()


def _synthetic_captcha() -> tuple[str, str, float, float]:
    """块状噪声背景 + 从缺口处裁下的滑块图（tianai 的两张图就是这个关系）。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(7)
    small = rng.integers(0, 256, (25, 50, 3), dtype=np.uint8)
    bg = cv2.resize(small, (400, 200), interpolation=cv2.INTER_NEAREST)
    x, y, w, h = 210, 70, 40, 40
    piece = bg[y : y + h, x : x + w].copy()
    return _png_data_url(bg), _png_data_url(piece), x + w / 2.0, y + h / 2.0


def test_find_hole_template_locks_onto_the_planted_piece() -> None:
    module = _load_adapter()
    bg_src, piece_src, want_x, want_y = _synthetic_captcha()
    got = module.find_hole_template(bg_src, piece_src)
    assert got is not None
    assert abs(got[0] - want_x) <= 1.0, f"模板匹配偏了 {got[0] - want_x:+.1f}px，容错窗只有 ±5px"
    assert abs(got[1] - want_y) <= 1.0
    assert got[2] > 0.9


def test_template_peak_slides_when_the_hole_loses_texture() -> None:
    """洞被压暗后，模板匹配的峰值会跑到别处 —— 所以单路估计不能独占一次提交。

    夹具是块状噪声图，把缺口区域乘 0.45（tianai 的缺口是压暗而非平涂）。峰值落点
    离真值超过 12 px（服务端真容错窗），而它的分数仍然高过 0.35，说明「只看分数」拦不住
    这种误读——这正是模板匹配后来只被允许写日志的原因。
    """
    import cv2
    import numpy as np

    module = _load_adapter()
    bg_src, piece_src, want_x, want_y = _synthetic_captcha()
    raw = cv2.imdecode(np.frombuffer(base64.b64decode(bg_src.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
    raw[70:110, 210:250] = (raw[70:110, 210:250] * 0.45).astype(np.uint8)
    got = module.find_hole_template(_png_data_url(raw), piece_src)
    assert got is not None
    assert abs(got[0] - want_x) + abs(got[1] - want_y) > 12.0, "这版夹具已经不再误判，请重看这条证据"
    assert got[2] > module.TAC_TM_MIN_SCORE, "分数高于阈值却仍然错位：所以分数不能单独把关"


def test_find_hole_template_rejects_unusable_inputs() -> None:
    module = _load_adapter()
    bg_src, piece_src, _wx, _wy = _synthetic_captcha()
    assert module.find_hole_template(bg_src, "") is None
    assert module.find_hole_template(bg_src, {"not": "a string"}) is None  # 假 page 回的是几何字典
    assert module.find_hole_template("data:image/png;base64,%%%", piece_src) is None
    assert module.find_hole_template(piece_src, bg_src) is None  # 滑块图比背景大 -> 不猜


def test_http_solver_sweeps_candidates_on_one_captcha() -> None:
    """纯 JSON 通路：同一道题连提几个候选位移，谁过就收手。

    04:22 探针的 05/09 两组图，离线复核 x 误差 0 px 却照样 4001——拒绝与精度无关。既然
    check 我们已经能用 JSON 直提，就别每轮换一道新题去猜，拿同一张图把「服务端基准差多少」
    一次扫出来。
    """
    module = _load_adapter()
    bg = "data:image/jpeg;base64," + base64.b64encode((TAC_SAMPLES / "01-bg.jpg").read_bytes()).decode()
    module.find_hole_edge = lambda _bg, _piece: (200.0, 40.0, 1.0)

    class _HttpPage:
        def __init__(self, pass_at: int) -> None:
            self.pass_at = pass_at
            self.dests: list = []
            self.widths: list = []
            self.content_types: set = set()
            self.submits: list = []
            self.referers: list = []

        def evaluate(self, script, arg=None):  # noqa: ARG002
            if "location.origin" in script:
                return "https://uaaap.swu.edu.cn/cas/login"
            if not isinstance(arg, dict) or not isinstance(arg.get("u"), str):
                # 校验通过后由我们替页面调 submitCode(token)
                self.submits.append(arg)
                return "submitted"
            if arg["u"] == "verCode":
                return f'{{"id":"SLIDER2_x","backgroundImage":"{bg}","templateImage":"{bg}"}}'
            track = json.loads(json.loads(arg["b"])["data"])
            self.dests.append(track["trackList"][-1]["x"])
            self.widths.append(track["bgImageWidth"])
            self.content_types.add(arg["h"]["Content-Type"])
            referers.append(arg["h"]["x-referer"])
            ok = len(self.dests) == self.pass_at
            return '{"code":200,"data":{"token":"t"}}' if ok else '{"code":4001}'

    referers: list = []
    os.environ["SWUDK_TAC_HTTP_OFFSETS"] = "0,10,-10"
    try:
        page = _HttpPage(pass_at=2)
        assert module.tac_http_solve(page) is True
        assert page.dests == [200.0, 210.0], "第二个候选通过就该收手，别把这道题的额度用完"
        assert page.widths[0] == 600, "上报的背景宽就是图片自然宽，中间不许有缩放环节"
        assert page.content_types == {"application/json;charset=UTF-8"}, "check 的头也要照抄（含 charset）"
        assert referers and all(r.endswith("/cas/login") for r in referers), "缺 x-referer 会被判成非法请求"
        assert page.submits == [[""]], "token 要交给页面自己的 submitCode，表单才会走加密提交"

        # 一次都不过时：每个 id 提满偏移阶梯，然后换新图，绝不把同一道题无限重试
        page = _HttpPage(pass_at=999)
        assert module.tac_http_solve(page) is False
        assert len(page.dests) == module.TAC_HTTP_ROUNDS * 3
    finally:
        del os.environ["SWUDK_TAC_HTTP_OFFSETS"]

    assert module.http_offsets() == [0.0, -60.0, 60.0, -30.0, 30.0]


def test_wait_leave_login_polls_until_the_cas_page_is_gone() -> None:
    """滑块成功后表单由页面自己提交，我们只等它跳走。

    老代码在这里 `loginForm.submit()`，而 `HTMLFormElement.submit()` **不触发 submit 事件**：
    学校挂在表单上的 CryptoJS 密码加密被跳过，CAS 收到明文，登录失败又退回 /cas/login
    （04:36 探针：滑块过了、`app origin` 仍是 cas/login、业务 XHR 全 http=0）。所以补提交
    必须走 requestSubmit / jQuery 这种触发事件的方式。
    """
    import inspect

    module = _load_adapter()

    class _Page:
        def __init__(self, urls: list[str]) -> None:
            self.urls = urls
            self.ticks = 0

        @property
        def url(self) -> str:
            return self.urls[min(self.ticks, len(self.urls) - 1)]

        def wait_for_timeout(self, ms: int) -> None:  # noqa: ARG002
            self.ticks += 1

    assert module.wait_leave_login(_Page(["https://uaaap.swu.edu.cn/cas/login?ticket=x", "https://ywtb.swu.edu.cn/a"]))
    assert module.wait_leave_login(_Page(["https://uaaap.swu.edu.cn/cas/login"] * 40), rounds=3, step_ms=1) is False

    source = inspect.getsource(module)
    assert "requestSubmit" in source, "补提交要走 submit 事件，否则学校的密码加密处理器被跳过"
    assert '.submit()"}' not in source, "不要再直接调 HTMLFormElement.submit()：它不触发 submit 事件"


def test_drag_dispatches_onto_the_element_instead_of_a_screen_point() -> None:
    """默认通路必须在元素上派发，不能靠屏幕坐标命中。

    03:21 探针：页面只有一份按钮（`nbtn=1`），但按钮中心点上的 elementsFromPoint 常常报
    `slidemodal1`（那份 captcha 的面板当时不在前台），真鼠标就被别的面板接走，SDK 的
    `down()` 从不执行 —— 9 次拖拽里 6 次连请求都没发出。派发绕开命中测试。
    """
    import inspect

    module = _load_adapter()
    assert module.TAC_DRAG_MODE == "js"
    js = module.JS_DRAG_DISPATCH
    for event_type in ("mousedown", "mousemove", "mouseup"):
        assert f"'{event_type}'" in js, event_type
    assert "getBoundingClientRect()" in js, "rect 必须在派发那一刻重取（轮播会挪走它）"
    assert "pageX" in js, "SDK 的 getCurrentCoordinate 优先读 event.pageX"
    assert "drag_slider_dispatch" in inspect.getsource(module.do_tac)


def test_tac_waits_for_the_picture_to_load_before_dragging() -> None:
    """SDK 在 `bgImg` 的 load 回调里才 `initConfig()` 建 `currentCaptchaData`。

    抢在 load 之前拖，图一 load 就把轨迹连同那份新数据换掉，mouseup 时根本没有可提交的
    轨迹——02:35 的探针 15 次里只有 2 次抓到 `/cas/check` 响应就是这么来的。而
    `naturalWidth` 解出头之后就有值，比 load 早，所以就绪信号必须是 `complete`。
    """
    import inspect

    module = _load_adapter()
    assert "complete: !!bg.complete" in module.JS_TAC_GEOMETRY
    assert 'geo.get("complete")' in inspect.getsource(module.do_tac), "就绪判定漏了 complete"


TAC_SAMPLES = Path(__file__).resolve().parent / "fixtures" / "tac"

# 2027-01-02 从生产抓的 15 组真图里挑出的夹具。want 是**人工**在 50 px 网格上读出、
# 再用小图 alpha 轮廓叠回原图核对过的洞左边缘（单位：背景自然像素）。
TAC_EDGE_TRUTH = {"01": 193, "03": 248, "11": 158, "14": 158}


def _tac_sample(name: str, kind: str) -> str:
    ext, mime = ("jpg", "image/jpeg") if kind == "bg" else ("png", "image/png")
    raw = (TAC_SAMPLES / f"{name}-{kind}.{ext}").read_bytes()
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


@pytest.mark.parametrize("name,want", sorted(TAC_EDGE_TRUTH.items()))
def test_find_hole_edge_locks_onto_the_real_hole(name: str, want: float) -> None:
    """真图夹具：估计的洞左边缘必须落在服务端 ±12 px 容错窗里（旧掩膜只有 1/15）。

    这批图也钉住了判据的**形式**：比值 11/13，绝对差 9/13；再叠一项「结构压制」会把
    03 号从 +0 px 带到 +128 px。证据见 docs/ruishu-waf.md。
    """
    module = _load_adapter()
    got = module.find_hole_edge(_tac_sample(name, "bg"), _tac_sample(name, "piece"))
    assert got is not None, name
    assert abs(got[0] - want) <= 12, f"{name}: 估计 {got[0]:.0f}，人工真值 {want}"


def test_find_hole_edge_known_miss_is_pinned() -> None:
    """09 号是实测两个失败样本之一：洞落在水面上，洞内外彩度都≈0，判据无从下手。

    钉住它的**错误**读数，是让以后换判据必须显式交代这条，而不是悄悄漂移。
    """
    module = _load_adapter()
    got = module.find_hole_edge(_tac_sample("09", "bg"), _tac_sample("09", "piece"))
    assert got is not None
    assert got[0] == pytest.approx(25.0, abs=12.0), "这里读到 25、真值 285：已知失败"
    assert got[1] == pytest.approx(140.0, abs=1.0), "y 必须直接来自小图 alpha"


def test_the_shipped_default_estimator_is_wash() -> None:
    """默认估计器 = wash，这个结论要能在源码里读到。

    同一探针、同一时段线上 A/B：wash 34 次提交过 3 次（9 %），老的「彩度压制」edge 是
    1/54（1.9 %），而按服务端容错窗算的随机地板就是 3.3 % —— edge 基本等于在猜。
    """
    source = ADAPTER.read_text(encoding="utf-8")
    match = re.search(r'SWUDK_TAC_ESTIMATOR",\s*"(\w+)"', source)
    assert match is not None, "读不到估计器开关的默认值"
    assert match.group(1) == "wash", "线上 A/B 已判定 wash 胜出，默认值要跟上"
    doc = (REPO / "docs" / "ruishu-waf.md").read_text(encoding="utf-8")
    assert "SWUDK_TAC_ESTIMATOR" in doc, "文档要写明怎么回退到 edge"


def test_find_hole_wash_finds_a_synthetic_wash() -> None:
    """前提测试：按真实渲染方式（洞处盖半透明灰、不画假罩）合成的图，wash 必须读准。

    判据成立时它到底能不能用，跟线上真图混不混得进假灰罩是两件事，分开钉。
    """
    module = _load_adapter(estimator="wash")
    bg_src, piece_src, want_x, want_y = _tianai_style_captcha()
    got = module.find_hole_wash(bg_src, piece_src)
    assert got is not None, "合成灰罩都读不到，wash 本身失效"
    assert abs(got[0] - want_x) <= 3.0, f"合成洞在 {want_x}，估计到 {got[0]:.0f}"
    assert abs(got[1] - want_y) <= 1.0, "y 必须直接来自小图 alpha"


@pytest.mark.parametrize("name", ["09", "14"])
def test_find_hole_wash_respects_the_generation_constraints(name: str) -> None:
    """真图夹具上钉两条从服务端源码来的几何约束（不钉目测洞位，那批读数不可靠）。

    1. y 直接取小图 alpha 顶边，估计时器自己不去搜；
    2. x 只能落在服务端真的会生成出来的区间 [模板宽+5, 生成宽-模板宽-10] 里——区间外
       拖过去必错；真假灰罩几乎同分时，日志要能看见第二名（`候选`）。
    """
    import cv2
    import numpy as np

    module = _load_adapter(estimator="wash")
    bg = cv2.imread(str(TAC_SAMPLES / f"{name}-bg.jpg"))
    alpha = cv2.imread(str(TAC_SAMPLES / f"{name}-piece.png"), cv2.IMREAD_UNCHANGED)[..., 3]
    got = module.find_hole_wash(_tac_sample(name, "bg"), _tac_sample(name, "piece"))
    assert got is not None, f"{name}: wash 在真样本上失效"
    x, y, _score = got
    ys, xs = np.where(alpha > 8)
    assert y == float(int(ys.min())), f"{name}: y 不该自己去搜"
    w = int(xs.max()) + 1
    bw = bg.shape[1]
    if bw - 2 * w - 5 > 0:
        assert w + 5 <= x <= bw - w - 10, f"{name}: x={x} 服务端不可能生成"
    assert len(module.WASH_CANDS) == 2, "灰罩真假难分时，第二名要进日志"


def _tianai_style_captcha(hole_x: int = 210, hole_y: int = 60, size: int = 34):
    """按 tianai 的真实渲染方式合成：彩色照片，洞处盖一层半透明灰；小图是洞处的原图内容。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(11)
    photo = cv2.GaussianBlur(rng.integers(0, 256, (120, 600, 3), dtype=np.uint8), (5, 5), 0)
    patch = photo[hole_y : hole_y + size, hole_x : hole_x + size]
    bg = photo.copy()
    bg[hole_y : hole_y + size, hole_x : hole_x + size] = (0.45 * 128 + 0.55 * patch).astype(np.uint8)
    piece = np.zeros((120, size, 4), np.uint8)  # 与真图同构：全高画布 + 一块拼图
    piece[hole_y : hole_y + size, 0:size, :3] = patch
    piece[hole_y : hole_y + size, 0:size, 3] = 255
    return _png_data_url(bg), _png_data_url(piece), float(hole_x), float(hole_y)


def test_find_hole_edge_reads_a_synthetic_overlay_render() -> None:
    """前提测试：判据依赖「灰罩把彩度压平」，在按真实渲染方式合成的图上必须读准。"""
    module = _load_adapter()
    bg_src, piece_src, want_x, want_y = _tianai_style_captcha()
    got = module.find_hole_edge(bg_src, piece_src)
    assert got is not None
    assert abs(got[0] - want_x) <= 3.0, f"合成洞在 {want_x}，估计到 {got[0]:.0f}"
    # y 由 alpha 给出、只留 TAC_EDGE_Y_SLACK 行余量；实心方块在该窗口内并列，取到边缘是正常的
    assert abs(got[1] - want_y) <= module.TAC_EDGE_Y_SLACK


def test_find_hole_edge_refuses_unusable_inputs() -> None:
    import numpy as np

    module = _load_adapter()
    bg_src, piece_src, _wx, _wy = _tianai_style_captcha()
    assert module.find_hole_edge(bg_src, "https://cas.example.edu.cn/logo.png") is None
    assert module.find_hole_edge("https://cas.example.edu.cn/bg.png", piece_src) is None
    assert module.find_hole_edge(bg_src, _png_data_url(np.zeros((120, 34, 3), np.uint8))) is None


def _drive_estimate(
    module: object,
    edge_result: tuple[float, float, float] | None,
    *,
    tm_result: tuple[float, float, float] | None = (192.0, 226.0, 0.09),
    mask_result: tuple[float, float, float] | None = (100.0, 60.0, 900.0),
    attempts: int = 1,
) -> list[float]:
    """按给定的估计跑 do_tac（check 一律「未通过」），返回真正拖过的目标距离。"""
    drags: list[float] = []
    module.TAC_MAX_ATTEMPTS = attempts
    module.TAC_BUDGET = 600.0
    module.TAC_DRAG_MODE = "js"
    module.find_hole = lambda _src: mask_result
    module.find_hole_template = lambda _bg, _piece: tm_result
    module.find_hole_edge = lambda _bg, _piece: edge_result
    module.slider_drag_distance = lambda hole_x, _nw, _sw: hole_x
    module.drag_slider_dispatch = lambda pg, dest: drags.append(dest)
    module.wait_tac_result = lambda pg, timeout_s=0.0: ""  # noqa: ARG005
    module.do_tac(_TacPage(["data:image/png;base6,AAAAAAAA"] * attempts))
    return drags


def test_do_tac_submits_the_left_edge_on_every_picture() -> None:
    """左边缘估计可用就每张都拖。

    实测这个估计在服务端的 ±12 px 容错窗内命中 11/13，所以「换图不提交」才是浪费；
    旧的一致门控（#154/#161）之所以要省提交，是因为那时两路估计都不可信。
    """
    module = _load_adapter()
    drags = _drive_estimate(module, (192.0, 226.0, 1.6), attempts=3)
    # 假页面每次都回同一张图，所以后两拖带着「重复图」抖动，这里只要求张张都拖
    assert len(drags) == 3 and drags[0] == 192.0, f"实际拖了 {drags}"


def test_do_tac_ignores_the_template_when_it_disagrees() -> None:
    """模板在学校图上只有 0.07–0.16 分，它不同意也不能挡住提交（#161 的教训）。"""
    module = _load_adapter()
    drags = _drive_estimate(module, (192.0, 226.0, 1.6), tm_result=(400.0, 60.0, 0.09), attempts=1)
    assert drags == [192.0]


def test_do_tac_never_submits_the_mask_centroid() -> None:
    """掩膜质心（100）比洞左边缘（192）差半个拼图——历史 2.7% 的那个坐标基准偏差。"""
    module = _load_adapter()
    drags = _drive_estimate(module, (192.0, 226.0, 1.6), mask_result=(100.0, 60.0, 900.0), attempts=1)
    assert drags == [192.0]


def test_do_tac_still_reloads_when_the_edge_estimator_reads_nothing() -> None:
    module = _load_adapter()
    assert _drive_estimate(module, None, attempts=3) == []


def _contract_messages() -> dict[int, str]:
    contract = json.loads((REPO / "contracts" / "checkin-status-v1.json").read_text(encoding="utf-8"))
    return {int(c["code"]): c["message"] for c in contract["codes"]}


def test_canonical_message_table_matches_the_contract() -> None:
    """`CANONICAL_MESSAGE` 不许自己漂：它是从 `contracts/checkin-status-v1.json` 抄来的。"""
    module = _load_adapter()
    assert module.CANONICAL_MESSAGE == _contract_messages()


def test_status_file_survives_the_notifier_strict_parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """复刻 `parse_run_status` 的严格判定：一条非规范消息会让**整份文件**读不出来。

    2027-01-01 的实际故障：status.json 里写着 `滑块校验失败`（契约要求
    `网络错误或数据异常`），通知器于是报「没有读取到今天的任务结果」，
    而那天 21:51 其实已经签到成功。
    """
    module = _load_adapter()
    messages = _contract_messages()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    for code, detail in (
        (module.DATA_ERROR, "滑块校验失败"),
        (module.NO_TASK, "不在打卡时段"),
        (module.SUCCESS, "签到成功"),
    ):
        module.record_status(code, detail)

    payload = json.loads(status.read_text(encoding="utf-8"))
    assert sorted(payload) == ["attempts", "date", "successful"], "顶层必须正好三个键"
    rows = payload["attempts"]
    assert rows and len(rows) <= 10
    for row in rows:
        assert sorted(row) == ["at", "code", "message"], "每行必须正好三个键"
        assert row["message"] == messages[int(row["code"])], f"{row} 的消息不是契约规范值"
    any_success = any(int(r["code"]) in (1, 2, 5) for r in rows)
    assert payload["successful"] is any_success, "成功标记必须与 attempts 一致"


def test_record_status_repairs_legacy_detail_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """旧文件里残留的细节串要能被改写，否则修好代码也读不出今天的结果。"""
    module = _load_adapter()
    status = tmp_path / "status.json"
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(status))
    today = datetime.now(module.TZ).strftime("%Y-%m-%d")
    status.write_text(
        json.dumps(
            {
                "date": today,
                "successful": False,
                "attempts": [
                    {"at": f"{today}T21:30:12+08:00", "code": 4, "message": "滑块校验失败", "extra": 1},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    module.record_status(module.SUCCESS, "签到成功")
    rows = json.loads(status.read_text(encoding="utf-8"))["attempts"]
    assert [r["message"] for r in rows] == ["网络错误或数据异常", "签到成功"]
    assert all(sorted(r) == ["at", "code", "message"] for r in rows), "多余的键也要一并抹掉"


def test_find_hole_template_ignores_non_data_urls() -> None:
    """页面里的 https 图标不能当模板：解不出像素应返回 None，而不是抛异常。

    2027-01-02 的 `tm=None` ×15 就是这么来的——选择器返回了校徽的 https URL，
    而异常被 `except Exception` 吞掉，故障看起来像「图读不出」而不是「取错了图」。
    """
    module = _load_adapter()
    bg_src, piece_src, _wx, _wy = _synthetic_captcha()
    assert module.find_hole_template(bg_src, "https://cas.example.edu.cn/logo.png") is None
    assert module.find_hole_template("https://cas.example.edu.cn/bg.png", piece_src) is None


def test_piece_selector_targets_the_sdk_element_and_data_urls() -> None:
    """小图选择器要认 SDK 的 id，并且只接受 data: URL（否则模板匹配永远不生效）。"""
    module = _load_adapter()
    js = module.JS_TAC_PIECE_SRC
    assert "tianai-captcha-slider-move-img" in js, "SDK 用小图 id 定位 templateImage"
    assert "startsWith('data:')" in js, "https 图标解不出像素，必须在 JS 侧就挡掉"
    assert js.count("return") >= 2, "至少两条出口：命中小图 id，或退回「比背景小的 data: 图 / null」"


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 校验内联 JS")
def test_piece_selector_js_is_valid_javascript() -> None:
    module = _load_adapter()
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as fh:
        fh.write(f"const f = {module.JS_TAC_PIECE_SRC};\nconsole.log(typeof f);\n")
        fh.flush()
        proc = subprocess.run(["node", fh.name], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr[:200]
    assert proc.stdout.strip() == "function"


def test_do_tac_ignores_a_low_score_template_instead_of_vetoing_with_it() -> None:
    """学校的图上模板分数只有 0.07–0.16（2027-01-02 01:23 实测 15 次全部如此）。

    这种噪声级读数如果参与门控，会把唯一还能用的估计一路否决到底：那轮 15 张图只拖了
    1 次（#161 因此规定低分模板不得否决）。彩度估计出来后模板干脆不参与决策了，这条留下
    是为了钉住「模板分数在这批图上不可信」这个实测事实本身。
    """
    module = _load_adapter()
    drags = _drive_estimate(module, (150.0, 60.0, 1.0), tm_result=(400.0, 60.0, 0.09), attempts=1)
    assert drags == [150.0], "模板分数不够、位置也不同，绝不能反过来决定拖到哪里"
