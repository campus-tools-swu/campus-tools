# 契约目录

这里放**跨实现必须一致**的机器可读契约。目录合并不重要，语义分裂会直接导致重复提交或误报。

| 文件 | 约束对象 | 谁在用 |
| --- | --- | --- |
| `checkin-status-v1.json` | 查寝业务码 0–6、各模式退出码、正常终态集合、两个特例（已受理待确认 / 运行锁竞争） | Rust CLI、v4 瑞数浏览器通路、纯 HTTP 主线、GitHub Actions 判定、通知器、systemd timer |
| `run-record-status-v1.json` | 步道乐跑记录生成/上传/学校有效记录；核心是**上传成功 ≠ 学校记录** | `deploy/lpt`（CLI 已实现，离线测试覆盖；**线上真实上传待验收**）、通知器、`py/runhelper` 内核移植 |

## 规则

1. **码位只增不改**：同一 `code` 的 `status` 与 `message` 永不改语义；要变就出 `*-v2.json` 并保留 v1。
2. **成功必须由回读证明**：打卡要 `QD_INFO.HAS_QD == "1"`，乐跑要回查到学校记录；HTTP 200 或接口 `code="0"` 都不算。
3. **「已受理待确认」不得重提交**：打卡侧映射为 `code=4` + 固定消息「提交已受理，待平台确认」，行为是交后续时点重查；立刻重提交会撞 `#E101080000000`（不可重复打卡）。
4. **本地短路不是业务终态**：运行锁竞争是 `exit 0` + 空 stdout + 无业务码，不能计入当天结果。
5. **改动契约必须同时改测试**：`tests/test_contracts.py` 会把契约与 `deploy/ruishu/ruishu.py` 的常量、`docs/cli-reference.md` 的状态码表逐条对齐；通知器与 GitHub Actions 判定按 `normal_sets` 断言。

## 三方共校

打卡侧有三份独立实现（本仓库 Rust、本仓库 Python、同学的 `py/runhelper/xgdt_checkin.py`），三者对 `0/1/2` 的含义已经一致——契约的意义是**把这种巧合变成约定**。
