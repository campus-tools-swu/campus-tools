"""SWU 查寝 —— 学工平台纯 HTTP 通路（不启动浏览器）。

与 `deploy/ruishu/ruishu.py` 的浏览器通路相对：登录走 `idm` 图形码（ddddocr 本机识别）
加 `strEnc`，瑞数 412 挑战由 vendored 的 `gateway/` 纯算求解，因此**不触发 TAC 滑块**。
vendored 代码来源、同步方式与分工见 `VENDORED.md`。

用法：

    checkin_http.py            # 窗口内且未签才提交，提交后按 HAS_QD 回查
    checkin_http.py --probe    # 只读：登录并读取签到状态，不写 status.json

状态文件、单写者锁与退出码复用 `deploy/ruishu/ruishu.py`，因此通知器无需改动。请假接口
`xsqjxj/listSelfLeaveData` 在学工域下 404，与 v4 一样降级为「未知即跳过」。

Env：SWUDK_USERNAME / SWUDK_PASSWORD（或 /etc/swu-checkin/credentials.env）
     SWUDK_STATUS_FILE（默认 /var/lib/swu-checkin/status.json）
     SWUDK_LOCK_FILE（默认 /var/lib/swu-checkin/checkin.lock）
     SWUDK_RUISHU_DIR（ruishu.py 所在目录；服务器上是 /opt/swu-checkin-rust-v4，
                           仓库内留空即可回落到 deploy/ruishu）
     SWUDK_XGDT_STATE_DIR（会话库根目录，默认取 SWUDK_STATUS_FILE 所在目录；
                           手工 --probe 建议指到临时目录，避免在状态目录留下 root 属主的库）
     SWUDK_SKIP_IF_DONE（默认 1：当天已记成功终态时直接跳过）
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 仓库里 ruishu.py 是 deploy/xgdt 的兄弟目录 deploy/ruishu；装到服务器后两者分居
# /opt/swu-checkin-rust-v4 与 /opt/swu-checkin-xgdt，所以由 SWUDK_RUISHU_DIR 指明。
# 只保留一份 ruishu.py：两条通路共用同一个状态写入器与退出码定义。
_RUISHU_DIRS = [p for p in (os.environ.get("SWUDK_RUISHU_DIR", "").strip(), str(HERE.parent / "ruishu")) if p]
# 逆序 insert：最终 sys.path 为 [本目录, SWUDK_RUISHU_DIR, 仓库内 deploy/ruishu, …]，
# 本目录要排在最前（vendored 的 src/gateway 从这里解析），显式指定也要排在仓库布局之前。
for _entry in reversed([str(HERE), *_RUISHU_DIRS]):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

try:
    import ruishu  # noqa: E402  复用状态写入、退出码与凭据读取，两条通路产出的记录完全同构
except ModuleNotFoundError as exc:  # noqa: E402
    if exc.name not in (None, "ruishu"):
        raise  # ruishu.py 找到了、是它自己的依赖缺失，别把它说成「找不到 ruishu.py」
    raise ModuleNotFoundError(
        f"找不到 ruishu.py：请设置 SWUDK_RUISHU_DIR 指向含 ruishu.py 的目录（已尝试 {_RUISHU_DIRS}）"
    ) from exc
from src.captcha import recognize_captcha  # noqa: E402
from src.errors import (  # noqa: E402
    AuthenticationError,
    BusinessError,
    OutcomeUnknown,
    ProtectionError,
    ProtocolError,
)
from src.workflow import run_workflow  # noqa: E402

DEFAULT_STATUS_FILE = "/var/lib/swu-checkin/status.json"
DEFAULT_LOCK_FILE = "/var/lib/swu-checkin/checkin.lock"

# 学校改版时瑞数解算器抛出的都是普通异常类型；按消息识别，归到「需要人工确认」而不是登录失败。
GATEWAY_MARKS = ("gateway", "script version", "412")


def store_root() -> Path:
    """会话库根目录；上游会在其下写 `.private/swu.db`。"""
    status_file = os.environ.get("SWUDK_STATUS_FILE", DEFAULT_STATUS_FILE)
    override = os.environ.get("SWUDK_XGDT_STATE_DIR", "").strip()
    return Path(override) if override else Path(status_file).parent


def decide(report: dict) -> tuple[bool, int, str, int]:
    """提交前的判定：返回 (是否应当提交, 状态码, 消息, 退出码)。

    「已签」和「不在时段」都是当日已了结的正常情形，退出码 0，不把 unit 标成失败。
    """
    if not report.get("authenticated"):
        return False, ruishu.LOGIN_FAILED, "登录失败", ruishu.LOGIN_FAILED
    attendance = report.get("attendance") or {}
    if attendance.get("already_signed"):
        return False, ruishu.ALREADY_CHECKED_IN, "今日已打卡", 0
    if not attendance.get("in_time"):
        return False, ruishu.NO_TASK, "不在打卡时段", 0
    return True, ruishu.NO_TASK, "窗口内且未签", 0


def classify(report: dict, error: BaseException | None = None) -> tuple[int, str, int]:
    """提交结果的终态映射：(状态码, 消息, 退出码)。

    上游把「提交可能已经落库但不确定」单独建模成 `OutcomeUnknown`，这里对应
    「提交已受理，待平台确认」：记 `4` 让后续时点重查，既不谎报成功也不坐实失败。
    """
    if isinstance(error, OutcomeUnknown):
        return ruishu.DATA_ERROR, "提交已受理，待平台确认", ruishu.DATA_ERROR
    if isinstance(error, AuthenticationError):
        return ruishu.LOGIN_FAILED, "登录失败", ruishu.LOGIN_FAILED
    if isinstance(error, (BusinessError, ProtocolError, ProtectionError)):
        return ruishu.DATA_ERROR, f"学工业务异常({type(error).__name__})", ruishu.DATA_ERROR
    if error is not None:
        mark = str(error).lower()
        if any(token in mark for token in GATEWAY_MARKS):
            return ruishu.DATA_ERROR, "瑞数通路异常，需人工确认", ruishu.DATA_ERROR
        return ruishu.DATA_ERROR, f"HTTP 通路异常({type(error).__name__})", ruishu.DATA_ERROR

    if report.get("checkin_result") == "signed":
        return ruishu.SUCCESS, "签到成功", 0
    if (report.get("attendance") or {}).get("already_signed"):
        return ruishu.ALREADY_CHECKED_IN, "今日已打卡", 0
    return ruishu.DATA_ERROR, "状态未确认", ruishu.DATA_ERROR


def reason(exc: BaseException) -> str:
    """把异常压成一行短文本，供 journal 定位用。

    上游的错误消息按设计只含可行动信息（不含账号、密码、原始响应），所以值得记下来：
    只记类型名的话，`ProtocolError` 到底是「登录页少了字段」还是「网关返回不是 JSON」
    在 journal 里分不出来。写进 status.json 的仍是 `classify` 里的稳定短语。
    """
    text = " ".join(str(exc).split())
    return (text[:120] + "…") if len(text) > 120 else (text or type(exc).__name__)


def acquire_lock() -> int | None:
    """与浏览器通路共用同一把 flock，避免两条通路同时提交。"""
    lock_path = os.environ.get("SWUDK_LOCK_FILE", DEFAULT_LOCK_FILE)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o640)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM, errno.ENOENT):
            return None
        raise
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def pick_role(choices: tuple) -> str:
    """多角色时取第一个，但在 journal 里留痕。

    上游在「只有一个角色」时直接用、不会调用到这里；真走到选择分支说明学校给这个
    账号发了多个应用角色，静默取第一个有猜错的风险，因此宁可留一行日志。只记数量与
    角色名称，不记角色 ID（一长串十六进制，对排障没帮助）。
    """
    if len(choices) > 1:
        ruishu.log(f"account has {len(choices)} app roles, using the first: {choices[0][1] or '(未命名)'}")
    return choices[0][0]


def run(submit: bool) -> int:
    """读状态（只读）→ 需要时提交 → 写终态。`submit=False` 时只报告，不写状态文件。"""
    started = time.monotonic()
    user, password = ruishu.read_creds()
    if not user or not password:
        ruishu.log("no credentials")
        return ruishu.finish(ruishu.LOGIN_FAILED, "缺少凭据", ruishu.LOGIN_FAILED) if submit else ruishu.LOGIN_FAILED

    root = store_root()

    def workflow(mode: str) -> dict:
        return run_workflow(
            root=root,
            username=user,
            password_provider=lambda: password,
            captcha_provider=recognize_captcha,
            mode=mode,
            role_selector=pick_role,
        )

    try:
        info = workflow("info")
    except Exception as exc:  # 登录 / 网络 / 瑞数任何异常都不能被当成签到成功
        code, message, rc = classify({}, exc)
        ruishu.log(
            f"probe failed type={type(exc).__name__} msg={reason(exc)} elapsed={time.monotonic() - started:.1f}s"
        )
        return ruishu.finish(code, message, rc) if submit else rc

    should_submit, code, message, rc = decide(info)
    attendance = info.get("attendance") or {}
    ruishu.log(
        f"probe authenticated={info.get('authenticated')} reused={info.get('session_reused')} "
        f"already_signed={attendance.get('already_signed')} in_time={attendance.get('in_time')} "
        f"elapsed={time.monotonic() - started:.1f}s"
    )
    if not submit:
        return rc
    if not should_submit:
        return ruishu.finish(code, message, rc)

    try:
        result = workflow("checkin")
    except Exception as exc:  # 提交路径同理：异常一律落为待确认，不猜成功
        code, message, rc = classify(info, exc)
        ruishu.log(f"submit failed type={type(exc).__name__} msg={reason(exc)}")
    else:
        code, message, rc = classify(result)
    ruishu.log(f"submit finished code={code} elapsed={time.monotonic() - started:.1f}s")
    return ruishu.finish(code, message, rc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SWU 学工查寝 —— 纯 HTTP 通路")
    parser.add_argument("--probe", action="store_true", help="只读验证：不提交、不写 status.json")
    args = parser.parse_args(argv)

    if not args.probe and ruishu.already_recorded_today():
        ruishu.log("today is already recorded — nothing to do")
        return 0

    lock_fd = acquire_lock()
    if lock_fd is None:
        ruishu.log("another check-in process holds the lock")
        return 0 if args.probe else ruishu.finish(ruishu.PROBE_PENDING, "另一进程正在执行", 0)
    try:
        return run(submit=not args.probe)
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
