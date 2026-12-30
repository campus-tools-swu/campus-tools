"""Offline tests for the v4 Ruishu WAF adapter (deploy/ruishu/ruishu.py)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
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
