"""Offline tests for the pure-HTTP check-in line (deploy/xgdt/checkin_http.py).

只测「判定与映射」这类纯逻辑与文件锁行为：登录与业务调用留给 `--probe` 只读实跑。
"""

from __future__ import annotations

import importlib.util
import os
import sys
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


def _with_fresh_ruishu(loader, prune: tuple[str, ...] = ()) -> ModuleType:  # noqa: ANN001
    """Reload the adapter with an uncached `ruishu` and an unpolluted `sys.path`.

    适配层在 import 时往 `sys.path` 里插目录，而这个进程里路径是全局的：不清理的话，
    上一个用例插入的目录会先于本用例的回退路径命中，「找不到」那条分支永远测不到。

    `prune` 列出要临时从 `sys.path` 摘掉的目录——前面那些直接 `_load_adapter()` 的用例已经把
    仓库的 `deploy/ruishu` 放进去了，不摘掉就模拟不出「两条路都找不到」。
    """
    saved_module = sys.modules.pop("ruishu", None)
    saved_path = list(sys.path)
    if prune:
        sys.path[:] = [entry for entry in saved_path if entry not in prune]
    try:
        return loader()
    finally:
        sys.modules.pop("ruishu", None)
        if saved_module is not None:
            sys.modules["ruishu"] = saved_module
        sys.path[:] = saved_path


def test_swudk_ruishu_dir_points_at_the_installed_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """服务器上 ruishu.py 装在 /opt/swu-checkin-rust-v4，不是 deploy 的兄弟目录。"""
    rust_dir = tmp_path / "swu-checkin-rust-v4"
    rust_dir.mkdir()
    (rust_dir / "ruishu.py").write_text("MARKER = True\n", encoding="utf-8")
    monkeypatch.setenv("SWUDK_RUISHU_DIR", str(rust_dir))
    module = _with_fresh_ruishu(_load_adapter)
    assert module.ruishu.MARKER is True


def test_falls_back_to_the_repository_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """指向不存在的目录时回落到 deploy/ruishu，仓库内跑测试仍可用。"""
    monkeypatch.setenv("SWUDK_RUISHU_DIR", str(tmp_path / "nowhere"))
    module = _with_fresh_ruishu(_load_adapter)
    assert module.ruishu.SUCCESS == 1


def test_missing_ruishu_names_the_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """报错要说清变量名与已试过的路径，否则服务器上只留下一个裸的 ModuleNotFoundError。

    这里把适配层复制到一棵没有 `../ruishu` 兄弟目录的临时树里，模拟「两条通路都找不到」，
    真跑那条 import 失败分支（在仓库里跑永远命中 deploy/ruishu）。
    """
    orphan = tmp_path / "xgdt"
    orphan.mkdir()
    (orphan / "checkin_http.py").write_text(ADAPTER.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("SWUDK_RUISHU_DIR", str(tmp_path / "nowhere"))

    def load() -> ModuleType:
        spec = importlib.util.spec_from_file_location("swu_checkin_http_orphan", orphan / "checkin_http.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    with pytest.raises(ModuleNotFoundError, match="SWUDK_RUISHU_DIR"):
        _with_fresh_ruishu(load, prune=(str(REPO / "deploy" / "ruishu"),))


def test_reason_collapses_and_truncates_the_message() -> None:
    """journal 里要能看到上游到底说了什么，但不能是一坨跨行响应。"""
    module = _load_adapter()
    assert module.reason(ValueError("a\n  b\t c")) == "a b c"
    assert module.reason(ValueError("")) == "ValueError"
    long = module.reason(ValueError("x" * 500))
    assert len(long) == 121 and long.endswith("…")


def test_pick_role_takes_the_first_but_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """多角色不能静默猜：上游只在单角色时短路，走到这里就得留一行 journal。"""
    module = _load_adapter()
    logged: list[str] = []
    # ruishu 模块在 sys.modules 里是共享的，用 monkeypatch 才不会把 log 泄漏给后面的用例。
    monkeypatch.setattr(module.ruishu, "log", logged.append)

    assert module.pick_role((("role-a", "学生"),)) == "role-a"
    assert logged == []  # 单角色由上游短路，这里也不该吵闹

    assert module.pick_role((("role-a", "学生"), ("role-b", "家长"))) == "role-a"
    assert len(logged) == 1 and "2 app roles" in logged[0] and "学生" in logged[0]
    assert "role-a" not in logged[0]  # 角色 ID 对排障没用，不进日志
