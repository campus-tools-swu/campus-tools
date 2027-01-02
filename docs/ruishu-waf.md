# 瑞数 WAF 与 TAC 滑块适配（v4）

本页说明 `swu-checkin` 的 **v4 瑞数 WAF 适配方案**：用本机 Chromium 在无头模式下完成 CAS 登录（含 TAC 滑块）、进入学工应用页，再通过页面上下文里的 XHR 提交业务请求，从而绕过瑞数 WAF 对裸 `requests` 的拦截。

## 背景

- 门户 `ywtb.swu.edu.cn` 与统一认证 `uaaap.swu.edu.cn` 前置了瑞数动态安全网关：首次访问返回 412，注入约 296 KB 的混淆 JavaScript 虚拟机；业务 POST 会被 WAF hook 追加签名参数（形如 `?ZUY2FAwZ=<sig>`）。
- 纯 `requests` 客户端没有签名，直连业务接口返回 403；纯算法还原瑞数签名成本高且随版本变化。
- 统一认证登录页带 TAC 滑块（tianai-captcha）：拖拽滑块到孔位后 POST `/cas/check`，成功返回 `{"code":200,"data":{"token":"SLIDER2_<hex>"}}`，页面随后 `$("#loginForm").submit()`。

## 适配思路

1. **真浏览器跑 WAF**：Playwright 启动 Chromium，先访问门户触发瑞数 JS 注入，让页面自己完成环境校验与签名；后续业务 XHR 全部在页面上下文里发出（实测 `fetch` 与 `XMLHttpRequest` 都会被 hook 追加签名），天然带上瑞数签名。
2. **TAC 滑块自动识别**：读取 `tianai-captcha-slider-bg-img` 背景图与小图 `tianai-captcha-slider-move-img`（SDK 的 `loadCaptchaForData` 把 `templateImage` 放进后者；按「第一张比背景小的 `<img>`」挑会挑到校徽之类，模板匹配就永远是 `None`），再按**实测缩放比** `bg.clientWidth / bg.naturalWidth`（本例 600 → 300，正好 0.5）换算成 CSS 拖拽距离。**每张图片只提交一次**，失败立即 `openSliderImage_()` 换图重来，轨迹用缓出曲线 + 纵向抖动 + 过冲回补：tianai 在提交被拒后会自行换图，旧的「同一张图 ±40 px 扫 21 档」其实一直在拿过期坐标连打。
3. **提交的坐标是洞的左边缘，不是中心**：官方 `SimpleImageCaptchaValidator` 的判定式（2027-01-02 从 dromara/tianai-captcha 源码确认）是

   ```java
   oriPercentage  = randomX / backgroundImageWidth;                 // randomX = 洞的左边缘
   calcPercentage = (lastTrack.x - firstTrack.x) / bgImageWidth;    // 客户端上报的轨迹位移
   |calc - ori| <= tolerant,  DEFAULT_TOLERANT = 0.02
   ```

   容错是**背景宽度的 2%**，本例 600 px ⇒ **±12 背景像素**（早前文档写的「按 250 px 行程算 ±5 px」是错的）。旧实现交的是色域掩膜连通域的**质心**，比左边缘多算约半个拼图（≈30 px = 容错窗的 2.5 倍），这大概就是历史 2.7 %（6/225）通过率的主因。
4. **洞的检测 = 「彩度压制」**：真图实测（`SWUDK_TAC_SAMPLE_DIR` 抓的 15 组）里，洞是**半透明灰拼图罩在照片上**，灰度随背景变（熊上中灰、海上浅灰），所以任何固定 HSV 阈值都必然失败；但灰罩必然把底下的照片**向灰色拉**，于是洞内彩度显著低于贴着洞外 2 px 环的自然彩度：

   ```
   压制度 = (彩度环 − 彩度内) / (彩度环 + 1)
   ```

   用**比值**而不是绝对差（绝对差会偏向高彩度的花丛：9/13 vs 8/13），洞外彩度低于 `SWUDK_TAC_EDGE_MIN_RING_CHROMA`（默认 4）处判不可判（天空、水面里这条线索本就无效）。小图是 **110×360 的全高画布**，其 alpha 包围盒直接给出洞的 y，二维搜索因此降成一维（`SWUDK_TAC_EDGE_Y_SLACK` 留 3 行渲染余量）。13 张有人工真值的图上 **±12 px 命中 9 张、中位误差 8 px**，同一套形态学下旧色域掩膜只有 **1/15**。
5. **不再做多路一致门控**：`Canny` + `TM_CCOEFF_NORMED`（`ddddocr.slide_match` 那条路线）在学校这批图上只有 **0.07–0.16** 分——洞是灰罩、小图是原图内容，边缘根本不同源，所以社区说的「七成把握」在这里不成立。它此前还拿过否决权：01:23 的探针里一轮 15 张只拖了 1 次（噪声级模板读数连挡 14 次）。现在掩膜与模板只写进日志做**漂移对照**（`delta=` 是左边缘估计与旧掩膜之差，突然变大说明学校换了渲染方式），提交一律用彩度估计。
6. **拖的是「真画出来的那一份」，而且是派发事件不是移鼠标**：登录页的 carousel 有多个面板，滑块
   所在面板要由 `openSliderImage_()` 去掉 `slidenone` 才露出来，而这个函数**每次调用都
   `initTAC()` 新建一份 TAC 实例**（`{requestCaptchaDataUrl: "verCode", validCaptchaUrl: "check",
   validFail: tac.reloadCaptcha()}`）。真鼠标实测 9 次里 **6 次连请求都没发出**，
   `elementsFromPoint(按钮中心)` 报的是 `slidemodal1 < IMG < active < carousel-inner`——鼠标被别的
   面板接走，SDK 的 `down()` 根本没跑（而 `nbtn=1`，页面只有一份按钮，所以不是重复 id，是那份当时
   不在前台）。现在元素一律用 `querySelectorAll` + 中心点命中测试挑「命中的确是自己」的那份，拖拽改成
   在按钮元素上 `dispatchEvent(new MouseEvent(...))`、move/up 打在 window 上（SDK 就注册在那儿），
   rect 在派发那一刻重取（轮播会把它挪走）。`SWUDK_TAC_DRAG_MODE=mouse` 可切回真鼠标做 A/B。
7. **滑块过了别急着 `form.submit()`**：`HTMLFormElement.submit()` **不触发 submit 事件**，学校挂在
   表单上的处理器（用 CryptoJS 把密码加密后才发）被整个跳过，CAS 收到明文又把浏览器退回
   `/cas/login`。04:36 之前正是这样：`/cas/check` 已经 200，业务 XHR 却全 `http=0`（因为还在
   CAS 域上）。现在等页面自己跳（SDK 的 `validSuccess` 会 `submitCode(token)`），最多 12 秒没跳
   才用 `requestSubmit()` 补一刀（它触发 submit 事件）。
8. **只拖「当前实例」，没提交就替它补交一次**：SDK 在构造函数里 `window.currentCaptcha = this`
   （`destroyWindow()` 才置空），这是 163 KB 混淆包唯一露在外面的入口。`pick()` 因此优先在
   `window.currentCaptcha` 自己那棵子树里找控件（`live` 判据），每轮开始先让上一个实例
   `destroyWindow()`——学校每点一次滑块就新建一份实例、旧的 DOM 不删，页面会越试越脏。另一半
   另一半问题在**换题**：约 4 成的拖拽 `cap=0/0`（我们抓不到任何响应），先前怪到 SDK 的 `up()`
   抛 `offsetWidth` 头上，2027-01-02 用「拖之前 / mouseup / 汇报时」三时刻的 captchaId 快照查清了
   ——那些尝试里我们拖的实例在 mouseup 时确有 20 多个轨迹点，汇报时 `window.currentCaptcha` 却已是
   **另一道题**（`same=false`、`nowId` 全新、`n=0`：失败回调已经把题换了），而补交读的是「当前实例」，
   于是永远 `no-track`、白等到超时。改读 `window.__preCap`（真正被拖的那个实例）并把「数据已被
   endCallback 置空」报成 `consumed` 之后，`cap=0/0` 从 4/9、5/15 降到 **0/20**。判据与中间量都打在
   日志里：`cap=抓到/发出`、`sdk={preId,nowId,same,xrn,xrt,w,h,end,n,…}`、`hit=`、
   `补交=forced|consumed|no-track`（`xrn` 来自浏览器自己的 Resource Timing，比我们那套抓包更难骗：
   实测每尝试 +1，请求从来没少发过）。
9. **复用既有通知链**：签到结果写入 `/var/lib/swu-checkin/status.json`（与 `swu-checkin-notify` 兼容），退出码沿用 Rust CLI 的状态语义，因此无需改动通知器即可复用 Telegram 汇总。
10. **总时长预算**：`do_tac` 以 `time.monotonic()` 计时，最多 `SWUDK_TAC_MAX_ATTEMPTS`（默认 25）轮换图，每轮开始前检查 `SWUDK_TAC_BUDGET`（默认 240 秒）；预算耗尽即 break 返回 `False`，由 `main()` 记 `4`（滑块校验失败），避免单轮滑块拖拽把 systemd `TimeoutStartSec` 拖爆。
11. **抓不到响应不算被拒**：拖完之后等 `/cas/check` 的窗口是 `SWUDK_TAC_CHECK_WAIT`（默认 8 秒，抓到就立刻返回）。2027-01-01 的 15 连败里有 10 次是**空捕获**——4 秒窗口等不到响应，看起来和被拒一模一样；同一晚还出现四次**距离完全相同**的尝试（`D=106.2` 三次、`D=26.8` 三次），因为 `openSliderImage_()` 有时把同一张图换回来。适配器现在按背景 data URL 的哈希认图，换回旧图就把目标点按 5/−5/10/−10/15 像素错开，日志里多带 `bg=<hash>` 与 `repeat` 便于事后核对。
12. **已成功即跳过**：五个时点里任一记成成功终态（`1`/`2`/`5`）后，后续时点读到当日已有成功记录就直接退出 0，不再重复登录学校接口；`SWUDK_SKIP_IF_DONE=0` 可关掉该兜底。

## 线上验证（2027-01-02 凌晨）

改完之后真正开始过滑块：04:29 `attempt=1 D=231.5`、04:36 `attempt=5 D=112.0`、04:42 `attempt=10
D=128.5`、05:27 `attempt=? D=114.0` 四次 `/cas/check` 返回
`{"code":200,"data":{"token":"SLIDER2_…"}}`，SDK 的提示是「验证成功,耗时0.5秒」；补上第 7 条
之后整条链路走通，`status.json` 记到 `code=2 已签到`（04:42 与 05:27 两次），当天已打卡。

**分母终于量到了**：`tac.min.js`（163 KB 的混淆包）里有一句 `window.currentCaptcha = this`
（在构造函数里，`destroyWindow()` 才置空）——整个包只露了这一个口子。从它身上读
`currentCaptchaData`，判定式里的数就摆出来了：

```
sdk={'w': 300, 'h': 180, 'end': 242, 'n': 20, 'id': '6f13c5eb5bc7', 'fx': 497, 'lx': 617, 'mx': 120}
```

`w=300` 说明 SDK 上报的 `bgImageWidth` 就是**渲染宽**（不是自然宽 600，也不是 0），我们按 0.5
折算位移这一步从头到尾没错（乘数 0.5/1/2 的阶梯也全灭，正好印证）；`lx - fx` 恒等于 `mx`，说明它
记的确实是我们拖的距离。顺带量到**滑轨最长只有 `end=242` CSS px**（图宽 300、按钮约 58），自然坐标
`x > 484` 的洞小图根本拖不到位。所以线上低通过率既不是「坐标算错」也不是「基准差一倍」，就是
我们在同一张图上估的左边缘常常没蒙对。

**当晚最后的真实数字**（同一份代码连跑 5 轮登录，每轮最多 15 次尝试）：**43 次尝试 → 26 次真提交
（57 %）→ 4 次通过**，即每次提交 ≈15 %、每次尝试 ≈9 %，**5 轮里 4 轮打通**（另一轮 15 次用完）。
按 9 %/次算，15 次/轮的成功率 ≈76 %；生产上 `swu-checkin-v4.timer` 在 **21:10 / 21:29 / 21:45 /
22:30 / 23:00** 共打五次、成功即跳过，一天全失败的概率 ≈0.24⁵ ≈ 0.1 %。把 `SWUDK_TAC_MAX_ATTEMPTS`
提到 25~30 能把单轮拉到 ~90 %，而一轮 30 次也只有 3~5 分钟，远小于 19 分钟的重试间隔。
离线那个「±12 px 命中 9/13」是拿我自己标的真值算的，标定的可疑处已经暴露过两次（03 号我目测洞在
x≈230，估计给的是 359），**后续真值应该只用「服务器判过的位置」来定**——`NN-submit.json` 里的
`dest` 就是它。

### 判定式与几何（2027-01-02 从 tianai-captcha 服务端源码核对）

之前所有的坐标推断都可以停用猜法了，源码里写得明白（`StandardSliderImageCaptchaGenerator` +
`SimpleImageCaptchaValidator`）：

```java
randomX = randomInt(fixedTemplate.width + 5, bg.width - fixedTemplate.width - 10);   // 洞的位置
randomY = randomInt(bg.height - fixedTemplate.height);
cutImage = cut(bg, maskTemplate, randomX, randomY);            // 小图内容 = 洞里原来的照片
overlay(bg, fixedTemplate, randomX, randomY);                  // 背景上的洞 = 灰罩（带描边）
if (obfuscate) overlay(bg, obfuscateImage, obfuscateX, randomY); // 同 y 再画一块**假**灰罩
matrixTemplate = 透明画布(activeTemplate.width, bg.height); overlay(cutImage, 0, randomY);

// 判定：ori = randomX / 生成宽；calc = (末轨迹x - 首轨迹x) / 客户端上报的 bgImageWidth
//       |calc - ori| <= tolerant（DEFAULT_TOLERANT = 0.02）
```

四条要记住的：

1. 客户端上报的是**渲染宽 300**，所以容错 0.02 换算成我们能控制的量只有 **±6 CSS px**——
   没有「大致对上」这回事，估偏 10 px 就是错。
2. 小图画布与背景同高、内容摆在 `(0, randomY)` ⇒ **洞的 y 就是小图 alpha 包围盒的顶边**，不用搜。
3. `randomX` 的取值区间是 `[模板宽+5, 生成宽-模板宽-10]`（本例约 `[115, 480]` 自然像素 ⇒
   `dest ∈ [57, 240]` CSS，正好和实测的滑轨上限 `end=242` 对上，也反证生成宽就是 600）。
4. **背景上有两块灰罩**：真洞和 `obfuscate` 假的，同一 y、假的那块尺寸被 `createObfuscate`
   改过 ±20 px、alpha 0.5–0.8（比真的更显眼）。拿服务器判过的那张核对：真值 x≈210，
   **显眼的那块灰在 x≈291**。所以「哪里灰就往哪里拖」会系统性地追到假的那块。

**由此重做了识别层**：`find_hole_wash`——y 由 alpha 锁死，x 只在上面那个区间里搜，打分用
「形状轮廓带上的梯度」+「罩内减罩外一圈的（1-彩度）×抹平度」两路各自标准化后相加，头两名候选
进日志（`候选[[x,分],[x,分]]`）。线上 A/B（同一探针、同一时段）：**wash 34 次提交过 3 次（9 %），
edge 同口径 1/54（1.9 %）**，随机地板按容错窗算是 3.3 %。老判据 ≈ 在猜，这不是玄学问题而是
判据找错了特征（它找「彩度被压低」，而灰罩恰恰常常是假的那块）。默认已翻到 `wash`，
`SWUDK_TAC_ESTIMATOR=edge` 可回退。样本还不够多（34），分离度暂时也不是可靠的置信度——
三次通过全发生在头两名几乎同分（分离 <1）的时候，值得继续记。

**纯 HTTP 路线卡在编码上**：给 `/cas/check` 补上两个头（`x-referer: <登录页>`、`content-type:
application/json;charset=UTF-8`）之后，**原样重放学校自己那次成功的请求体**能拿到
`200 {"code":4000,"msg":"已失效"}`；可我们自己按官方 `{id, data: ImageCaptchaTrack 的 JSON}` 拼的
body 一律 **500 + 一整页登录 HTML**。也就是说 `data` 必须是它那套自定义编码（`qbiNvWu…`——
`tac.min.js` 里既没有 lz-string 也没有 `JSON.stringify` 字面量），纯 HTTP 想自立门户得先把这个编码
啃下来。附带一条能救命的事实：瑞数那个**名字随机**的头（`zuy2fawz: a4L47W…`）在页面里
`new XMLHttpRequest()` 会自动被补上，`fetch` 不会——这正是最早两轮「check 只回 HTML」的真因，
当时误判成了「服务端只认某种请求体」。`4001 / 基础校验失败` 是 tianai 的通用失败
`BASIC_CHECK_FAIL`，具体原因（位置不对、轨迹为空）在这些响应里看不出来。

**那个编码长什么样（下次接手从这里开始）**：一次 21 点轨迹的 `data` 是 373 个字符
（`qbjf3pbqbjf3yT04I02Q00T02Q06e07j00q107v108700000100r1000001c1100p1000000m…`），中间是
`1100⟨字符⟩1000000⟨字符⟩` 这类**定长记录**在重复——不是 deflate/lz-string 那种高熵串，更像它自己
把每个轨迹点按定宽编码了一遍；开头两个 7 字符串 `qbjf3pb` / `qbjf3yT` 是同一格式的另两个数。
`SWUDK_TAC_SAMPLE_DIR` 现在会把成对的 `{dest, snap, post}` 落成 `NN-submit.json`，配上
`NN-bg.jpg` 就够离线试解了。`tac.min.js` 里没有 `lz-string`、没有 `JSON.stringify` 字面量，
所以别往那两个方向找。

## 接口契约（2026-12-31 实测）

学校于 **2026-12-28** 把查寝打卡从 `of.swu.edu.cn` 迁到 **学工平台** `ehallxgdt.swu.edu.cn`，适配器据此对齐：

| 项目 | 实测结论 |
| --- | --- |
| 控制器 | `…/xsfwdt/sys/swmcqdkappswu/**MobileJrqdController**/` |
| 方法与请求体 | **POST**，`Content-Type: application/x-www-form-urlencoded;charset=UTF-8`，body 为单一字段 `data=<urlencode(JSON)>`（查询即 `data={}`） |
| `getKqInfo.do` | `{"code":"0","msg":"成功","data":{…}}`；`data` 含 `CONFIG_INFO`（`DKKSSJ`/`DKJSSJ`/`IN_TIME`/`TXSJ`）、`DD_LIST`（`DDDM`/`QDDD`/`JDZB`/`WDZB`/`YXFW`）、`QD_INFO`（`HAS_QD`/`DKRQ`/`DKSJ`） |
| `addKqInfo.do` | `data={"DDDM":…,"QDDZ":…,"JDZB":…,"WDZB":…}`，取值来自 `DD_LIST[0]`；列表里地址字段叫 `QDDD`，提交时写成 `QDDZ` |
| 成功判定 | `code == "0"` **且**复查 `getKqInfo` 读到 `HAS_QD == "1"`，才记 `1`（签到成功）。复查按**记录**轮询（最多 3 次、间隔 3 秒）：提交被受理后 `HAS_QD` 可能晚一拍才翻成 `1`，只等「响应能解析」会把这种延迟误判成失败（查询用的 `get_kq_info` 等的才是 `json_ok`） |
| 受理但未确认 | 提交返回 `code == "0"` 而复查仍未见记录 → 记 `4`（`网络错误或数据异常`，细节 `提交已受理，待平台确认` 只进 journal），交给后续时点重查：既不当成功，也不把平台延迟坐实成「今晚失败」 |
| 今日已签到 | 查询即 `HAS_QD == "1"`，或提交被拒 `code="#E101080000000"`（msg 含「不可重复打卡」）→ 记 `2` |
| 时段 | `21:00–23:30`；`IN_TIME` 带缓冲（截止后短时间内实测仍为 `1`），故只作前置拦截，不当权威 |
| 已退役接口 | 旧网关 `cqtj/getTransitionByToday` 恒返回空 `records`，Rust 核心 `probe` 走的是它，其“今日无签到记录”不代表学工平台结论 |
| 请假接口 | 仍请求 `fighter-baida/api/xsqjxj/listSelfLeaveData`，在学工域下 **404** → 请假保护降级为「未知即跳过」，日志标 `leave protection skipped` |

> [!WARNING]
> 迁移前适配器请求的是 `…/swmcqdkappswu/controller/…`（错误路径）且用 GET 不带 body，拿到的是 2262 字节 HTML 外壳；当时只打印 `len(res)` 不解析响应，于是每晚都把“没提交上去”记成 `签到成功`。

> [!NOTE]
> 滑块实测：背景图 `naturalWidth=600`、显示宽 300（`dpr=1`），缩放比恰为 0.5；按测量值一次拖到位并配拟人轨迹时，单张图片一次提交即返回 `code=200` 的通过响应，整轮 23.8 秒。作为对照，旧的“同图 21 档扫描”在 225 次提交里只命中 6 次（2.7 %），且有 58 % 的尝试连孔都没检出。

## 部署

v4 适配器位于 `deploy/ruishu/ruishu.py`，配套 unit 在 `deploy/systemd/`（`swu-checkin-v4.service` / `swu-checkin-v4.timer`）。它不依赖 Rust 发行包，需要目标服务器具备：

- Python ≥ 3.13（建议 venv，含 `playwright`、`opencv-python-headless`、`numpy`）；
- Playwright 浏览器（`PLAYWRIGHT_BROWSERS_PATH` 指向本地 Chromium 目录）。

目录与权限（P2.8，可复现部署清单）：

| 路径 | 属主 / 权限 | 内容 |
| --- | --- | --- |
| `/opt/swu-checkin-v4/` | `root:root` `0755` | v4 venv 根目录 |
| `/opt/swu-checkin-v4/venv/` | `root:root` `0755` | Python 3.13 venv |
| `/opt/swu-checkin-rust-v4/ruishu.py` | `root:root` `0755` | v4 适配器（unit `WorkingDirectory`） |
| `/opt/swu-checkin-v4/ms-playwright/` | `root:root` `0755` | Playwright Chromium |
| `/etc/swu-checkin/credentials.env` | `root:root` `0600` | `SWUDK_USERNAME` / `SWUDK_PASSWORD` |
| `/var/lib/swu-checkin/` | `swu-checkin:swu-checkin` `0700` | `status.json`（`0640`）、`checkin.lock` |
| `/etc/systemd/system/swu-checkin-v4.{service,timer}` | `root:root` `0644` | unit 文件 |

依赖锁定（venv freeze，2026-12-30 实测）：`playwright==1.66.1`、`opencv-python-headless==5.1.0.95`、`numpy==2.5.5`、`ddddocr==1.6.1`、`onnxruntime==1.32.0`。复现时以 `requirements-v4.txt` 锁定版本安装：

```bash
# 1. 创建 venv 并按锁定版本安装依赖（Python >= 3.13）
sudo install -d -m 0755 /opt/swu-checkin-v4
python3.13 -m venv /opt/swu-checkin-v4/venv
/opt/swu-checkin-v4/venv/bin/pip install -r requirements-v4.txt

# 2. 放置适配器与 Playwright 浏览器（unit 已设 PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright）
sudo install -m 0755 deploy/ruishu/ruishu.py /opt/swu-checkin-rust-v4/ruishu.py
PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright \
  /opt/swu-checkin-v4/venv/bin/python -m playwright install chromium

# 3. 安装 unit 并静态验证（systemd-analyze verify 不调用业务接口）
sudo install -m 0644 deploy/systemd/swu-checkin-v4.service /etc/systemd/system/swu-checkin-v4.service
sudo install -m 0644 deploy/systemd/swu-checkin-v4.timer /etc/systemd/system/swu-checkin-v4.timer
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-v4.service swu-checkin-v4.timer

# 4. 首次真实运行（须校方允许 + 本人确认：start 即经 addKqInfo.do 真实提交）
sudo systemctl start swu-checkin-v4.service
sudo systemctl enable --now swu-checkin-v4.timer   # 启用定时
```

> [!NOTE]
> `swu-checkin-v4.service` 是正式提交服务：`start` 即调用 `addKqInfo.do` 真实签到，因此首次运行须取得校方允许并由本人确认。验收分级：静态验收（`ruff`、`pytest`、`systemd-analyze verify`、离线合成数据回放）不访问学校接口，可先行完成；真实系统操作单独确认后再执行。

unit 要点：专用 `swu-checkin` 用户、`ProtectSystem=strict`、`ProtectHome=read-only`、`ReadWritePaths=/var/lib/swu-checkin`、`TimeoutStartSec=600`（TAC 最多 15 轮换图、每轮一次拖拽，受 `SWUDK_TAC_BUDGET` 240 s 约束，留足余量避免被 systemd 提前杀掉导致 `status.json` 不更新）；凭据仍读 `0600 root:root` 的 `/etc/swu-checkin/credentials.env`（`SWUDK_USERNAME` / `SWUDK_PASSWORD`），不要把账号写进 unit。

安全契约（v4 适配器内置）：

- **可信来源**：凭据交付前校验页面为 `https://` 且 host 属于 `SWUDK_TRUSTED_HOSTS`（默认 `ywtb.swu.edu.cn`、`ehallxgdt.swu.edu.cn`），非可信来源直接中止；
- **沙箱**：Chromium 保留默认沙箱（不再 `--no-sandbox`），环境不支持沙箱时停止并报告；
- **请假保护**：提交前读取请假记录，未知（malformed）→ `DATA_ERROR` 拒写，已同意请假 → `OnLeave`（5）不提交；该接口在学工域下 404，此时降级为「未知即跳过」并写日志，不阻断签到；
- **单写者**：状态写入前对 `checkin.lock` 取 `flock`，已有写者时记 `ProbePending`（6）退出，不并发写同一文件；
- **白名单日志**：日志只输出阶段、非敏感状态与耗时，不打印账号、密码、token、坐标或原始业务 body。

> [!IMPORTANT]
> `status.json` 的 `message` **必须是 `contracts/checkin-status-v1.json` 里的规范消息**：Rust 的 `parse_run_status` 逐字比对 `message == CheckinStatus::message()`，一条对不上就**整份文件读不出来**。2027-01-01 就是这样——文件里写着 `滑块校验失败`，通知器于是报「没有读取到今天的任务结果」，而那天 21:51 其实已经签到成功。细节串改由 journal 承载（`status detail: …`）。

退出码与状态写入：所有终态统一经 `finish(code, message, rc)` —— 先写 `status.json` 再返回进程退出码；`record_status` 失败（磁盘满、权限不足等）时 `finish` 返回 `1`，使 systemd 的 `Result` / `ExecMainStatus` 能反映“状态未写入”的失败，避免当天记录陈旧却显示成功。TAC 总时长预算 `SWUDK_TAC_BUDGET`（默认 240 秒）限制 `do_tac`，耗尽即 break 返回 `False`，由 `main()` 记 `4`（滑块校验失败）退出，交给后续时点重试；`今日已打卡`（2）与 `不在打卡时段`（0）都返回退出码 0，不把正常情形标成 unit 失败。

实跑参考（2027-01-01 00:02，aarch64 主服务器）：滑块第 8 张图通过（`code=200`，用时约 50 秒）→ 落地学工应用页；随后首个 `getKqInfo` 撞上 `http=0`（CAS 跳转后页面尚未落稳），因此本改动给查询加了「等待 + 必要时重进应用」最多三次。对照此前的 `getKqInfo ok len=2262`：那只是 HTML 外壳的长度，与平台是否记录无关，判断一律以 `code` 与 `HAS_QD` 为准。

## 状态与通知

- 业务状态码与 Rust `CheckinStatus` 一致：`0` 今日无签到记录（也用于「不在打卡时段」）、`1` 签到成功、`2` 已签到、`3` 登录失败、`4` 网络错误或数据异常、`5` 请假中；`successful` 为 `true` 表示当天出现过成功终态（`1`/`2`/`5`）。
- 通知器沿用 `swu-checkin-notify`：读取 `status.json` 生成固定文案，v4 不需要单独的通知改动。
- 定时策略：`21:10 / 21:29 / 21:45 / 22:30 / 23:00`（Asia/Shanghai，学校窗口 21:00–23:30），`Persistent=false`，错过不补跑；`swu-checkin-notify.timer` 移到 `23:35`，在最后一轮尝试与学校截止之后再汇总当日结论（每日只发一次）。

## 已知边界

- TAC 滑块识别基于图像特征，成功率受背景与光照影响；`SWUDK_TAC_MAX_ATTEMPTS`（默认 25）轮换图未通过会记 `4`（journal 里消息 `滑块校验失败`），由后续时点重试。
- 瑞数签名机制或页面 DOM 变化时，需同步更新 `ruishu.py`；业务接口路径以本节「接口契约」为准，学校改版后先只读探测 `getKqInfo` 再改提交。
- 本方案依赖本地 Chromium，资源占用高于纯 Rust CLI（一轮约 50 秒、峰值 337 MB）；单机运行即可，不需要并发多开。
- 更彻底的方案已经落地为[纯 HTTP 主线](http-mainline.md)：登录直接走 `idm` 图形码 + `strEnc`，瑞数 412 由纯算求解，浏览器与滑块都不再参与（一轮 3.8 秒、峰值 78 MB）。本页的浏览器通路由此退为**兜底**——两条通路共用状态文件、`checkin.lock` 与退出码，timer 二选一启用。
