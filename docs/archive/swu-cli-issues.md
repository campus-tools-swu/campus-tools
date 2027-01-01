# `swu-cli` 的 issue 与 PR 存档

原仓库 `matchallcode/swu-cli`（AGPL-3.0），代码已作为 `rust/cli/` 并入本仓。

- 导出时间：2027-01-01（仓库即将删除，本文件是**唯一副本**）
- 统计：1 个 issue、8 个 PR；其中 open issue 1 个

## Issue

### #9 checkin：查寝已于 2026-12-28 迁至学工平台，当前仍打退役的 of 网关

- 状态：**open**｜创建 2027-01-01｜更新 2027-01-01｜标签：bug, documentation, enhancement
- 原文链接：<https://github.com/campus-tools-swu/swu-cli/issues/9>

## 现象

学校于 **2026-12-28** 把查寝打卡从 `of.swu.edu.cn` 迁到学工平台 `ehallxgdt.swu.edu.cn`。`swu checkin` 仍在请求旧网关：

- `cqlc/getDormitory`
- `cqtj/getTransitionByToday`
- `cqlc/verify`

其中 `cqtj/getTransitionByToday` 已实测**恒返回空 `records`**（2026-12-31，aarch64 主服务器），所以 `swu checkin probe` 报「今日无签到记录」**并不代表学工平台的状态**——当天本人已在学工平台签到成功。另外两个接口未逐一复测，但整个 `of` 域已不再是查寝入口。

## 新接口（浏览器内实测，2026-12-31）

- 控制器：`POST https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu/MobileJrqdController/{get,add}KqInfo.do`
- 请求：`Content-Type: application/x-www-form-urlencoded;charset=UTF-8`，单一字段 `data=<urlencode(JSON)>`（查询 `data={}`）
- 判定：`code == "0"` **且**复查 `getKqInfo` 读到 `QD_INFO.HAS_QD == "1"` 才算签到成功
- 重复提交：`code="#E101080000000"`、msg 含「不可重复打卡」，属业务拒绝而非失败
- 窗口：`CONFIG_INFO.DKKSSJ=21:00`、`DKJSSJ=23:30`；请假接口 `xsqjxj/listSelfLeaveData` 在学工域下 404

## 建议

1. 先加**退役域警告**：`swu checkin probe/run` 命中 `of.swu.edu.cn` 时提示「该接口已退役，状态未知」，避免误报「今日无签到记录」。
2. 抽出 `swu-xgdt` crate 承载学工平台（CAS/idm 登录 + 瑞数 + `MobileJrqdController` + 状态契约），`swu-of` 只留办事大厅本职（dorm / leaves / utility）。
3. 与 [matchallcode/swu-checkin](https://github.com/matchallcode/swu-checkin) 收敛同名的 `swu-core` / `swu-notify` / `swu-ocr`（两仓各有一份且已分叉）。

接口契约详情见 [swu-checkin 的瑞数 WAF 与接口契约文档](https://github.com/matchallcode/swu-checkin/blob/main/docs/ruishu-waf.md)，接口对齐见 PR #118。

## PR（结论性索引）

| # | 标题 | 状态 | 时间 | 分支 |
| --- | --- | --- | --- | --- |
| 8 | perf(jw): reuse the course range regex | merged | 2026-12-26 |  |
| 7 | ci: reuse rustup on self-hosted Windows | merged | 2026-12-20 |  |
| 6 | fix(store): release file locks when the guard drops | merged | 2026-12-20 |  |
| 5 | ci: use local Cargo downloads and API checkout on self-hosted Windows | merged | 2026-12-19 |  |
| 4 | ci: 优先使用原生 macOS ARM64 与 Windows 执行器 | merged | 2026-12-19 |  |
| 3 | ci: 优先使用 Mac mini 的隔离 Linux Runner | merged | 2026-12-19 |  |
| 2 | fix: refresh vulnerable and yanked Rust lockfile entries | merged | 2026-12-17 |  |
| 1 | docs: Update Cargo project URLs and source references for matchallcode | merged | 2026-12-17 |  |
