# 架构与逆向原理

本文记录 B站工具箱的核心技术实现，既是设计文档，也是复现笔记。

## 1. 进程与端口

| 端口 | 角色 | 说明 |
|---|---|---|
| 8770 | 欢迎页（launcher） | 5 张模块卡片，`/go/*` 统一转发到对应功能 |
| 8766 | 主服务（server） | `ThreadingHTTPServer`，仅监听 `127.0.0.1`，全部页面与 API |
| 8765 | 账号检测工具 | 早期独立页面，现合并进同一 exe |

后端不依赖 Flask / FastAPI，全部使用 Python 标准库 `http.server` + `urllib.request`，便于单文件 PyInstaller 打包。

## 2. 签名逆向

### 2.1 wbi 签名

用于 `/x/space/wbi/arc/search`、`/x/web-interface/wbi/search/type`、`/x/player/wbi/v2`、`/x/v2/reply/wbi/main` 等接口。

1. 请求 `/x/web-interface/nav`，取 `data.wbi_img.img_url` 与 `sub_url`；
2. 取文件名去掉扩展名，拼成 64 位字符串；
3. 按固定的 64 元素下标表 `mixinKeyEncTab` 重排，取前 32 位得到 `mixin_key`；
4. 参数按 key 字典序排序，过滤值中的 `!'()*` 字符，附加 `wts` 时间戳；
5. `w_rid = md5(querystring + mixin_key)`；
6. 请求头必须带 `Origin: https://www.bilibili.com`。

> **踩坑记录**：此前一直返回 412，反复怀疑签名算法，最后发现真正原因是漏发 `Origin` 头。加上后一次通过。

### 2.2 APP 端签名

用于 `/x/v2/space/archive/cursor` 等 APP 接口，不限流、适合关注列表轮询：

- `appkey = 1d8b6e7d45233436`
- `appsec = 560c52ccd288fed045859ed18bffd973`
- `sign = md5(sorted_params + appsec)`，UA 使用 `BiliDroid`

### 2.3 通用接口探测

`rv_probe` 接收任意 B 站接口路径、`mode=auto|wbi|app|none` 与自定义参数，域名白名单为 `api.bilibili.com` / `app.bilibili.com` / `api.live.bilibili.com`，并返回完整签名步骤，便于逐个验证接口。

## 3. 下载引擎

### 3.1 流形态识别

`pick_streams()` 依次尝试：

1. 普通 `/x/player/playurl`（`fnval=4048&fourk=1`）→ 有 `dash.video` 则走 DASH 分离流；
2. wbi 版 `/x/player/wbi/playurl`；
3. `fnval=0&platform=html5` → 取 `durl` 单文件 MP4。

**充电专属 / 部分 VIP 与老视频只返回 `durl` 而不给 DASH**。旧实现只认 DASH，误报「没有 DASH 流」；现在识别到 `durl` 后直接下载落盘，跳过音频下载与 ffmpeg 合并。

DASH 模式下优先选 `avc1` 编码（兼容性最好），其次 `hev1`，最后 `av01`；请求清晰度不可用时自动降级到最接近的一档。

### 3.2 超级带宽

实测数据（本机 1080P 视频）：

| 方式 | 实测速度 |
|---|---|
| 单连接（最快 CDN） | 27 MB/s |
| 固定 32 线程 | 20 MB/s（反而更慢） |
| 自适应 + 镜像测速 | 19~27 MB/s 稳定 |

因此策略不是无脑堆线程：

1. **镜像测速选线**：`baseUrl + backupUrl` 是同一文件在多个 CDN 的镜像，先并行各拉 256 KB 测速（约 0.4 s），快的排前面；
2. **自适应路数**：1 路起步，每 0.9 s 测瞬时速度，低于 10 MB/s 且仍在上涨才 +6 路，上限 32；速度到顶就停止扩容；
3. **分片共享队列**：切成约 48 片（1~8 MB），空闲线程领片；某片失败只把**没下完的那一截**重新排队并换镜像；镜像连续 3 次失败拉黑，全拉黑则重新开闸；
4. **地址过期自愈**：playurl 约 119 分钟过期，下载中途失败会自动重新解析再下一次；
5. **无音轨兜底**：没有音频流时直接 `remux_single` 转封装，不报错。

### 3.3 选集与任务队列

选集数据有两个来源，可能同时出现在同一条视频上：

| 来源 | 字段 | 特点 |
|---|---|---|
| 分 P | `view.pages[]` | 同一 `bvid`，不同 `cid` |
| 合集 | `view.ugc_season.sections[].episodes[]` | 每集独立 `bvid` + `cid` |

前端解析后自动展开选集面板，分成「本视频分P」与「同合集其它视频」两个标签页（合集内过滤掉当前 `bvid` 防重复），支持全选、清空、只下当前、最后 5 集、区间批量勾选，并按时长估算总体积。

`/api/download` 收到 `items[]` 后为每个条目创建任务，带 `seq / count / kind / group / subdir`：

- `TASK_GATE = Semaphore(1)`：同一时刻只跑 1 个下载任务（单任务内部已吃满带宽，多开只会互相抢）；
- 输出进 `downloads/<视频标题>/` 子目录；
- 命名：分 P → `标题_P2 分P名`，合集 → `01 标题`，单集 → `标题`；批量时标题截断到 42 字符，避免 Windows 260 字符路径限制；
- `/api/cancel` 支持 `{all:true}` 一键取消所有排队与进行中任务。

### 3.4 小电视客户端跳转

`client.html` 点「下载」时先查 `/api/parse`，若发现 `pages.length > 1` 或 `season.count > 1`，则打开 `index.html?bv=<BV号>&sel=1`，主页面自动解析并展开选集面板；单集则保持一键直下。

## 4. AI 语义搜索

纯本地分词引擎，毫秒级，零模型依赖：

1. `_AI_FILL` 口语填充词表按**长度倒序**生成正则（否则「我想搜索」会被「我想搜」先吃掉，剩个「索」字）；
2. `AI_RX` 识别 10 类修饰意图（免费 / 有效果 / 零基础 / 进阶 / 速成 / 系统 / 新鲜 / 测评 / 避坑 / 教程）；
3. 置信度不足或主题缺失 → 进入 `clarify` 阶段反问，给出可点选项；
4. `ai_build_plan` 构造 1~2 条检索式（基础式 + 变体式），走 wbi 版搜索接口，失败自动回退无签名版；
5. `ai_score` 综合标题匹配、播放量、点赞率、收藏率、时长匹配、新鲜度、boost/pen 规则重排，每条结果输出 `why` 理由数组；
6. 「免费」的正确语义：B 站视频本身免费，因此不按价格筛，而是把「付费课程 / 加微信 / 训练营」标题压到末尾；
7. 识别 `v_voucher`（B 站风控凭证但 `code=0`）→ 强制刷新 wbi 密钥重试，失败则明确提示限流。

另外提供 🎤 语音输入（Web Speech API）、AI 深度解读（调用公开免费大模型从 top8 挑 3 条并给建议）、CSV 导出。

## 5. 反限流协作

UP 更新挂件轮询关注列表会持续占用 B 站配额。全局 `_user_touch` 记录最后一次用户操作时间：

- 25 秒内有用户操作 → 挂件整轮跳过；
- 轮询循环中每检查一个 UP 再确认一次（8 秒阈值）；
- 遇到 `-412 / -509 / -799` 立即停手并等待 8 秒。

## 6. 踩坑备忘

1. **BV 号绝不能 `toUpperCase()`**：后 10 位 base58 区分大小写，`BV1KiJk67EQ9` 与 `BV1KIJK67EQ9` 是两个视频，错转只会得到误导性的 `code=-400 请求错误`；
2. **412 根因是缺 `Origin` 头**，不是签名错；
3. **`safe_name("")` 会返回兜底名 `bili_video`**，拼接分 P 名之前必须先判空；
4. **前端 JS 手搓 MD5 易错**：签名演示全部走后端 `/api/rv/sign_demo`，页面展示即真实请求发出的签名；
5. **protobuf 截断**：`_pb_fields(strict=False)` 遇截断停止而非抛错，顶层标 `truncated`。

## 7. 纪录片与视频压缩

**官方源直达**（`web/docu.html` + `DOCU_SOURCES` / `pgc_source` / `pgc_source_search`）

- B 站搜索接口对热门官方纪录片有动态风控（`code=-1`、`v_voucher`、乱码），所以路线改为「从源里取源」：预置 33 个官方 PGC `season_id`，直接调 `/pgc/view/web/season?season_id=`（必要时 `/pgc/view/web/ep/list` 兜底）拿官方正片分集表；
- `duration` 字段是毫秒，统一 `/1000` 转秒，分集标题纯数字时补成「第 N 集」；每集同时带 `cid` 与 `bvid`，直接交给现有 `create_batch()` 下载引擎，无需再经搜索或二次解析；
- 官方季度里的大会员 / 充电内容权限照常由 Cookie 决定，未登录时任务给出明确中文提示，不做任何加密破解或风控绕过。

**纪录片专区**（`web/docu.html` + `docu_search` / `docu_batch`）

- 12 个分类预设映射到不同检索词，走 `/x/web-interface/search/type`，按 `min_dur` 过滤短视频（默认 ≥10 分钟），统一经 `_card()` 归一化；另附 15 部知名大片 `DOCU_PICKS` 速查片单，按「全集 / 第一季 / 完整版 / 长片」加权排序，优先返回大型整季；
- 片单批量复用 `create_batch()`：逐个调 `api_parse()`，有 `ugc_season` 展开合集，否则展开 `pages` 分 P，最终合成一组串行任务；
- 单部也能直接跳 `index.html?bv=...&sel=1` 进选集页精确勾选。

**视频压缩**（`web/compress.html` + `compress_*`）

- 文件枚举限在 `DOWN` 目录内并做路径前缀校验，防路径穿越；`_probe_video()` 用 `ffmpeg -i` 解析时长/分辨率，按 `(路径, 大小, mtime)` 缓存；
- 目标大小模式按 `视频码率 = target_mb×1024×8/时长 − 音频码率` 反算，配 `libx264 -preset veryfast -maxrate/-bufsize` 约束峰值；画质档位模式按 CRF 32/26/21；
- 单后台线程串行执行，`-progress pipe:1` 解析 `out_time_us` 与 `speed` 回报实时进度；输出 `downloads/压缩完成/`，默认保留原片，仅当用户勾选「替换」且压缩确实变小时才删原文件。

**下载时内嵌压缩**（`run_task` + `_inline_compress`）

- 下载页开关「下载后压缩到指定大小」支持 MB / GB 输入，统一换算成 `comp_mb` 随 `/api/download` 提交，批量任务经 `create_batch()` 自动继承到每一集；
- 画质完全自动：按时长反算视频码率 `max(100, target_mb×1024×8/时长 − 音频码率)`，并按码率自动封顶分辨率（<600 kbps → 480p，<1400 kbps → 720p，其余 1080p）；
- 视频下载合并完成后同步执行 ffmpeg 压缩，进度映射 96%→100%，写临时 `.压.mp4` 后 `os.replace()` 原子替换原文件；若原片已小于目标（压缩后不小于原片 98%）则跳过，失败也保留原片，绝不丢下载结果。

**线上源库与自动选盘**（`online_sources.json` + `disk_info` / `pick_dest` / `online_store`）

- 线上源库存 33 部官方 PGC 季度的在线观看链接（`bangumi/play/ss<sid>`）与权限标注（限免 / 免费 / 会员），启动时从 `online_sources.json` 读内置表，用户自定义收藏写到 exe 同目录的同名文件，打包后也不丢；只保存 URL，不下载、不占本地视频空间；
- 权限标注来自批量读取 `/pgc/view/web/season` 首集 `badge_info.text`；付费季只在账号具备相应权限时才可能取到 `playurl`，客户端不做任何鉴权绕过；
- `disk_info()` 用 `ctypes` 调 Windows `GetDriveTypeW` / `GetDiskFreeSpaceExW` 枚举固定盘与可移动盘，按剩余空间降序；`pick_dest("auto")` 优先选剩余 ≥ 4 GB 的最大 U 盘 / 移动盘，否则退到剩余空间最大的盘，任务临时分片与目标文件同盘，避免跨盘复制；
- `DOCU_NOISE` 正则在 `docu_search()` 中剔除解说 / 一口气看完 / 混剪 / 盘点 / 二创等非正片标题，官方 PGC 源不受影响。
