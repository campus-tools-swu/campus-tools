"""Offline tests for the pure-HTTP check-in line (deploy/xgdt/checkin_http.py).

只测「判定与映射」这类纯逻辑与文件锁行为：登录与业务调用留给 `--probe` 只读实跑。
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "deploy" / "xgdt" / "checkin_http.py"


def _load_adapter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("swu_checkin_http", ADAPTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_http_line_never_imports_the_browser() -> None:
    """纯 HTTP 通路的意义就在于不启动 Chromium：源码里也不该出现 playwright。"""
    assert "playwright" not in ADAPTER.read_text(encoding="utf-8").lower()


def test_vendored_upstream_stays_verbatim() -> None:
    """vendored 目录不参与 lint，因此由测试守住它的入口仍然可用。"""
    module = _load_adapter()
    assert hasattr(module, "run_workflow") and hasattr(module, "recognize_captcha")


def test_decide_requires_authentication() -> None:
    module = _load_adapter()
    assert module.decide({}) == (False, module.ruishu.LOGIN_FAILED, "登录失败", module.ruishu.LOGIN_FAILED)


def test_decide_treats_already_signed_as_settled() -> None:
    module = _load_adapter()
    report = {"authenticated": True, "attendance": {"already_signed": True, "in_time": True}}
    should_submit, code, message, rc = module.decide(report)
    assert (should_submit, code, message, rc) == (False, module.ruishu.ALREADY_CHECKED_IN, "今日已打卡", 0)


def test_decide_treats_outside_window_as_settled() -> None:
    """学校窗口 21:00–23:30 之外不是失败，退出码必须是 0。"""
    module = _load_adapter()
    report = {"authenticated": True, "attendance": {"already_signed": False, "in_time": False}}
    should_submit, code, message, rc = module.decide(report)
    assert (should_submit, code, message, rc) == (False, module.ruishu.NO_TASK, "不在打卡时段", 0)


def test_decide_submits_inside_the_window() -> None:
    module = _load_adapter()
    report = {"authenticated": True, "attendance": {"already_signed": False, "in_time": True}}
    assert module.decide(report)[0] is True


def test_classify_maps_signed_to_success() -> None:
    module = _load_adapter()
    assert module.classify({"checkin_result": "signed", "attendance": {"already_signed": True}}) == (
        module.ruishu.SUCCESS,
        "签到成功",
        0,
    )


def test_classify_defers_unknown_outcome_instead_of_guessing() -> None:
    module = _load_adapter()
    error = module.__dict__["OutcomeUnknown"]("提交返回成功，但记录回查失败")
    code, message, rc = module.classify({"attendance": {"already_signed": False}}, error)
    assert code == module.ruishu.DATA_ERROR
    assert message == "提交已受理，待平台确认"
    assert rc == module.ruishu.DATA_ERROR


def test_classify_separates_login_failure_from_data_error() -> None:
    module = _load_adapter()
    auth_error = module.__dict__["AuthenticationError"]("bad captcha")
    business_error = module.__dict__["BusinessError"]("当前不在服务端返回的签到时间窗口内。")
    assert module.classify({}, auth_error)[0] == module.ruishu.LOGIN_FAILED
    assert module.classify({}, business_error)[0] == module.ruishu.DATA_ERROR


def test_classify_flags_ruishu_version_changes_for_review() -> None:
    """瑞数改版走的是普通异常：要归到「需人工确认」，不能报成登录失败。"""
    module = _load_adapter()
    code, message, _rc = module.classify({}, RuntimeError("Gateway script version changed"))
    assert code == module.ruishu.DATA_ERROR
    assert message == "瑞数通路异常，需人工确认"


def test_store_root_prefers_override_then_status_parent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    module = _load_adapter()
    monkeypatch.setenv("SWUDK_STATUS_FILE", str(tmp_path / "status.json"))
    monkeypatch.delenv("SWUDK_XGDT_STATE_DIR", raising=False)
    assert module.store_root() == tmp_path
    monkeypatch.setenv("SWUDK_XGDT_STATE_DIR", str(tmp_path / "session"))
    assert module.store_root() == tmp_path / "session"


def test_lock_is_exclusive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    monkeypatch.setenv("SWUDK_LOCK_FILE", str(tmp_path / "checkin.lock"))
    first = module.acquire_lock()
    assert first is not None
    try:
        assert module.acquire_lock() is None
    finally:
        os.close(first)
    second = module.acquire_lock()
    assert second is not None
    os.close(second)


def test_lock_is_optional_when_the_path_is_unusable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_adapter()
    monkeypatch.setenv("SWUDK_LOCK_FILE", str(tmp_path / "missing" / "checkin.lock"))
    assert module.acquire_lock() is None
