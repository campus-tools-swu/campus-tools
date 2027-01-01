# deploy/xgdt —— 学工平台纯 HTTP 通路（vendored）

来源：<https://github.com/Sorynthia/swu-checkin>（MIT License，Copyright (c) 2026 Sorynthia）
上游提交：`e2ea4a6f6ef61ea449b3c0cc5fc7eaa8eb74d45d`（2026-12-30）
入库时间：2027-01-01

## 收录文件

- `gateway/`（8 个文件）：瑞数 412 挑战的纯 Python 解法——`challenge` 把 412 文档当数据解析，`patch_vm.recover_challenge` 恢复参数表，`features` / `codec` / `aes` 组装出 P cookie（`61zqTsrO93nzP`）。
- `src/`（12 个文件）：`idm` 登录（图形码 + `strEnc`）、会话持久化、`MobileJrqdController` 业务客户端、签到与回查、错误类型。

未收录：上游 `main.py`、`src/menu.py`（交互菜单）、`tests/`、`README.md`、`requirements.txt`。

## 改动

**无**——全部文件逐字保留，因此本目录不参与 `ruff check` / `ruff format --check`（见 `pyproject.toml` 的 `extend-exclude`）。重新同步只需按上游路径覆盖：

```bash
UP=Sorynthia/swu-checkin@e2ea4a6f6ef61ea449b3c0cc5fc7eaa8eb74d45d
for f in gateway/*.py src/*.py; do
  gh api "repos/$UP/contents/$f" --jq .content | base64 -d > "deploy/xgdt/$f"
done
```

同步后必须重新核对 `gateway/constants.py` 的 `SUPPORTED_SCRIPT_PATH` / `ALPHABET` / `BROWSER_FIELDS` 是否仍是学校当前的瑞数构建。改版时上游会显式抛错，**不会假成功**。

## 导入约定

`deploy/xgdt/` 必须在 `sys.path` 中位于前列：`src/workflow.py` 的 `from gateway.solver import GatewaySolver` 是绝对导入（上游原样）。`checkin_http.py` 已自行处理，直接以脚本方式运行即可。

## 与浏览器通路的分工

| 角色 | 脚本 | 登录方式 | 实测代价（2027-01-01，aarch64 主服务器，只读） |
| --- | --- | --- | --- |
| 主线候选 | `deploy/xgdt/checkin_http.py` | `idm` 图形码（ddddocr 本机识别）+ 瑞数 412 纯算，**无 TAC 滑块** | 登录 + 读取签到状态 **5.07 s**，不启动浏览器 |
| 兜底 | `deploy/ruishu/ruishu.py` | `ywtb` 门户 + TAC 滑块（Playwright + OpenCV） | 约 50 s、内存峰值 337 MB、单轮 8 张滑块图 |

判定口径两条通路一致：`code == "0"` 且复查 `QD_INFO.HAS_QD == "1"` 才算签到成功（见 `docs/ruishu-waf.md` 的接口契约）。
