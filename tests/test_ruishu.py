"""Offline tests for the v4 Ruishu WAF adapter (deploy/ruishu/ruishu.py)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "deploy" / "ruishu" / "ruishu.py"


def _load_adapter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("swu_checkin_ruishu", ADAPTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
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
    assert payload["attempts"][-1]["message"] == "m11"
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
        if "b.src" in script:  # 取背景 data URL；注意几何脚本里也有 'bg-img'
            src = self.srcs[min(self.pulls, len(self.srcs) - 1)]
            self.pulls += 1
            return src
        return {
            "nw": 300.0,
            "nh": 150.0,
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
    module.find_hole = lambda _src: (120.0, 60.0)
    module.slider_drag_distance = lambda _hx, _nw, _sw: 100.0
    module.drag_slider = lambda pg, btn, dest, rng: drags.append(dest)
    module.wait_tac_result = lambda pg, timeout_s=0.0: ""  # noqa: ARG005
    assert module.do_tac(_TacPage(srcs)) is False
    return drags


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
