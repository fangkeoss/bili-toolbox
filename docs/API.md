# 本地 API 清单

所有接口由 `127.0.0.1:8766` 提供，仅监听本机回环地址。除标注 GET 外均为 POST + JSON。

## 解析与下载

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/parse` | GET | `url`（BV 号 / 链接 / ?p=N） | 解析标题、cid、清晰度信息、分 P 列表 `pages`、合集 `season` |
| `/api/qualities` | GET | `bvid`, `cid` | 实际可下的清晰度（兼容 DASH 与 durl） |
| `/api/download` | POST | `bvid`, `cid`, `qn`, `title`, `page`, `part`, `kind`, `opts`, `comp_mb`, `dest` **或** `items[]` + `group_title` | 创建单个或批量下载任务；`comp_mb>0` 时下完自动压到指定 MB（画质自动决定）；`dest="auto"` 自动选盘，或传盘符如 `E:` |
| `/api/tasks` | GET | — | 任务队列（按创建时间倒序，最多 40 条） |
| `/api/task` | GET | `id` | 单个任务详情（进度、速度、路数、文件列表） |
| `/api/cancel` | POST | `id` **或** `all:true` | 取消单个或全部排队/进行中任务 |
| `/api/clear` | POST | — | 清空已完成/失败的任务记录 |
| `/api/open` | GET | `p`（可选路径） | 在资源管理器中打开下载目录或定位文件 |

`opts` 可选项：`danmaku`（ASS+XML）、`cover`、`subtitle`、`info`。

## 弹幕分析

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/dm` | GET | `bvid` | 全量弹幕抓取与热度分析 |
| `/api/dm_light` | GET | `bvid` | 轻量分析 |
| `/api/dm_ai` | POST | 分析结果 | 免费大模型解读弹幕节奏 |

## 迷你客户端与挂件

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/feed` | GET | `tab`, `pn` | 首页 / 排行 / 分区 |
| `/api/search` | GET | `kw`, `page` | 站内搜索 |
| `/api/related` | GET | `bvid` | 相关推荐 |
| `/api/play` | GET | `bvid`, `cid`, `qn` | durl 单文件播放地址（浏览器 `<video>` 可播） |
| `/api/stream` | GET | `url`, `Range` | 透传 CDN 视频流并补全 Referer |
| `/api/up` | GET | `mid`, `pn` | UP 主信息与投稿 |
| `/api/user` | GET | — | 当前登录态 |
| `/api/watch` | GET/POST | 关注列表与轮询配置 | UP 更新提醒 |
| `/api/nav` | GET | — | 导航与登录态 |
| `/api/img` | GET | `u` | 图片代理（域名白名单） |

## 账号与配置

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/state` | GET | — | 运行状态、登录态、ffmpeg 路径 |
| `/api/config` | GET/POST | `cookie` | 读取/保存本地 Cookie |
| `/api/cookie_check` | GET | — | 验证 Cookie 并解析 UID / 昵称 / 等级 / 大会员 |

## AI 语义搜索

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/ai/search` | POST | `q`, `answers`, `asked`, `ask` | 返回 `stage=clarify\|results`、解析计划、带理由的结果列表 |
| `/api/ai/deep` | POST | `q`, `items` | 免费大模型从 top8 挑 3 条并给出建议 |

## 逆向工作台

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/rv/wbi` | GET | 当前 wbi 密钥与 mixin_key |
| `/api/rv/probe` | POST | 任意接口探测（自动签名，白名单域名） |
| `/api/rv/sign_demo` | POST | 返回 wbi / appkey 签名的完整步骤 |
| `/api/rv/subtitles` | POST | 查询某视频的 AI 字幕语言列表 |
| `/api/rv/srt` | POST | 取指定语言字幕并转 SRT |
| `/api/rv/favs` | GET | 收藏夹列表 |
| `/api/rv/fav_items` | POST | 收藏夹内视频（可导 CSV） |
| `/api/rv/history` | GET | 观看历史 |
| `/api/rv/toview` | GET | 稍后再看 |
| `/api/rv/pb_demo` | POST | 抓弹幕 seg.so 并解剖 protobuf 字段树 |

## 纪录片专区

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/docu` | GET | `q`, `cat`, `order`, `min_dur`, `page`, `zone` | 纪录片检索；`cat` 为 12 个分类预设（all/tech/detective/medicine/history/nature/food/animal/science/military/big/classic），响应附 `picks` 知名片单；`min_dur` 为最小时长（秒） |
| `/api/docu/batch` | POST | `bvs[]`, `qn`, `limit_pages`, `comp_mb` | 片单批量：自动解析每部的分 P / 合集并展开为串行下载任务；`comp_mb>0` 时每集下完自动压到指定 MB |
| `/api/docu/sources` | GET | — | 返回 33 个内置官方 PGC 季度源（`sid` / `name` / `tag` / `cat`） |
| `/api/docu/source` | GET | `sid` | 官方源直达：读 `/pgc/view/web/season` 返回正片分集（BV / CID / 标题 / 秒级时长），绕开搜索风控 |
| `/api/docu/source/search` | GET | `kw` | 按短词发现更多官方季度源（`media_ft`），限流时返回明确提示 |
| `/api/docu/source/batch` | POST | `episodes[]` 或 `sids[]`, `group_title`, `qn`, `comp_mb`, `dest`, `limit` | 官方源分集批量下载，复用 `create_batch()` 串行队列与下载后自动压缩 |
| `/api/docu/links` | GET | — | 线上源库：内置 33 部官方在线链接 + 权限标注 + 自定义收藏 + 各盘容量（`disks`） |
| `/api/docu/link` | POST | `name`, `url`, `tag` **或** `action:"del"`, `id` | 收藏 / 移除其它频道的在线链接，只存 URL、不占本地空间 |

## 视频压缩

| 接口 | 方法 | 参数 | 说明 |
|---|---|---|---|
| `/api/compress/list` | GET | — | 列出 `downloads/` 下视频（路径、大小、时长、分辨率），ffmpeg 探测结果带缓存 |
| `/api/compress/start` | POST | `files[]`, `mode`, `target_mb`, `quality`, `max_h`, `audio_kbps`, `keep_orig` | 提交压缩队列；`mode=size` 按目标体积反算码率，`mode=quality` 按 CRF 档位 |
| `/api/compress/tasks` | GET | — | 压缩任务状态、百分比、速度、前后体积与减小比例 |
| `/api/compress/cancel` | POST | `id` 或 `all:true` | 取消单个或全部压缩任务 |
