# B站工具箱 · Bili Toolbox

> 本地运行的 B 站逆向工具箱：超级带宽下载 · 选集批量 · 纪录片专区 · 视频压缩 · AI 语义搜索 · 弹幕热度分析 · 迷你客户端 · UP 更新挂件 · 逆向工作台。
> 数据全部留在本机，不上传、不联网建账户、无广告、无会员。

![Platform](https://img.shields.io/badge/Windows-10%2F11-00aeec?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-34d399?style=flat-square)
![Local Only](https://img.shields.io/badge/100%25%20Local-fb7299?style=flat-square)
![Stars](https://img.shields.io/github/stars/fangkeoss/bili-toolbox?style=flat-square&label=Stars)

---

## 为什么做这个

B 站网页版下载要多开标签页、画质受限制、多集视频得一集一集点，弹幕和字幕也不好导。
这个项目把 B 站公开接口的手工逆向成果做成了一个**双击即开的本地工具箱**：贴一个 BV 号，剩下交给它。

它不是破解器，也不绕过付费：所有能力都基于浏览器正常访问时使用的公开接口，配合你自己的登录态。

## 核心亮点

| 能力 | 说明 |
|---|---|
| ⚡ 超级带宽 | CDN 镜像测速选线 + 自适应并发路数 + 分片共享队列，失败分片单独重下并自动换线 |
| 📑 选集批量 | 自动识别「分 P」和「合集」，一次勾选任意集数 / 区间 / 全集，排队串行下载 |
| 🎞️ 纪录片专区 | **官方源直达**：33 个 PGC 季度正片源（闪闪的儿科医生 1–4 / 急诊室故事 / 人间世 / 守护解放西 / 河西走廊 / 地球脉动…），绕过搜索动态限流直接取全集分集；**线上源库**只存链接、0 本地占用，可收藏其它频道；搜索自动过滤解说二创；另附 12 分类补充发现 |
| 💾 自动选盘 | 大文件优先下到剩余空间 ≥ 4 GB 的最大 U 盘 / 移动盘，不够则自动切到剩余空间最大的盘；下载页也可手动指定盘符 |
| 🗜️ 视频压缩 | 下载时直接选「压到多少 MB / GB」，画质自动决定；也可单独按目标大小或画质档位压缩已有视频 |
| 🧠 AI 语义搜索 | 说人话搜视频（「健身，免费有效果」），信息不足会反问，结果带推荐理由，支持语音输入 |
| 🔬 逆向工作台 | wbi / appkey 签名全过程可视化，任意接口探测，字幕 / 收藏夹 / 历史导出，protobuf 解剖 |
| 📊 弹幕分析 | 抓取全量弹幕，算每秒密度曲线，找出高潮和走神区，导出 Markdown 报告 |
| 📺 迷你客户端 | 不打开网页看 B 站：热门、排行、搜索、UP 主页、播放器、历史记录 |
| 🔔 UP 更新挂件 | 小窗盯着关注的 UP，有新稿弹通知，点一下直接看 |
| 🛡️ 账号检测 | 查自己的 UID / 粉丝量 / 等级，给出真实可执行的运营建议 |

---

## 界面截图

### 启动欢迎页（7 大模块一键进入）

![欢迎页](screenshots/00-welcome.png)

### 下载页 · 解析与清晰度

![下载页](screenshots/01-download.png)

### 多集选择 · 全选 / 单选 / 范围 / 时长与体积预估

![选集面板](screenshots/02-episode-select.png)

![范围批量勾选](screenshots/03-range-select.png)

### AI 语义搜索 · 说人话就能找视频

![AI 搜索](screenshots/04-ai-search.png)

### 逆向工作台 · wbi 签名算法可视化

![签名算法](screenshots/05-wbi-algorithm.png)

### 迷你客户端 · 不打开网页刷 B 站

![迷你客户端](screenshots/06-mini-client.png)

### 逆向实验室 · 接口探测与签名过程

![逆向实验室](screenshots/07-reverse-lab.png)

### 导出中心 · 字幕 / 收藏夹 / 历史 / protobuf 解剖

![导出中心](screenshots/08-export-center.png)

### 纪录片专区 · 官方源直达 / 线上源库 / 正片分集勾选 / 下载时压缩

![纪录片专区](screenshots/09-documentary.png)

### 视频压缩 · 下载时压缩到指定 MB / GB，或单独压缩已有视频

![视频压缩](screenshots/10-compress.png)

---

## 快速开始

### 方式一：直接运行（推荐）

1. 到 [Releases v1.11.0](https://github.com/fangkeoss/bili-toolbox/releases/tag/v1.11.0) 下载，或直接下载 [BiliToolbox-v1.11.0.exe（约 40 MB）](https://raw.githubusercontent.com/fangkeoss/bili-toolbox/main/dist/BiliToolbox-v1.11.0.exe)，无需安装 Python。
2. 双击运行，会自动打开欢迎页 `http://127.0.0.1:8770`，点卡片进入对应功能。
3. 想下 1080P 或更高清、或看充电专属内容：点右上角「设置」，贴入自己账号的 B 站 Cookie（含 `SESSDATA`），保存即可。Cookie 只存在本机 `BiliBox_data/config.json`。

### 方式二：源码运行

```bash
git clone https://github.com/fangkeoss/bili-toolbox.git
cd bili-toolbox
pip install -r requirements.txt
python src/server.py
```

浏览器打开 <http://127.0.0.1:8766> 即可。

### 方式三：自己打包 exe

```bash
pip install pyinstaller imageio-ffmpeg
# 把 src/server.py 复制为 build_suite/toolbox_server.py，web/*.html 放进 build_suite/web/
cd build_suite
pyinstaller build_suite.spec --noconfirm
```

项目结构里 `src/` 与 `web/` 为可直接复用的源码，`build_suite.spec` 为 PyInstaller 打包配置。

---

## 使用指南

### 选集批量下载

1. 贴 BV 号或链接，点「解析」。
2. 只要视频有多个分 P 或属于某个合集，**选集面板会自动展开**：
   - 左侧每个勾选项显示 P 号、分集标题、时长；
   - 顶部快捷按钮：`全选` / `清空` / `只下当前` / `最后 5 集`；
   - 底部「范围」填 `2 — 10` 再点「应用」，可一次勾出连续区间；
   - 有合集时会多出一个「同合集其它视频」标签页，两边的勾选可以混着一起下。
3. 主按钮会实时显示本次要下的集数和预估体积（如「下载 68 集 · 约 17.14GB」），确认后点下去。
4. 任务一集一集排队下载，输出到 `downloads/视频标题/` 子目录，文件名自动带 `P` 号或序号。
5. 队列右上角有「全部取消」和「清空已完成」。

从小电视客户端点「下载」时，若检测到多集，也会自动跳转到选集页。

### 纪录片专区与视频压缩

- **官方源直达（推荐）**：B 站搜索接口存在动态风控，搜《闪闪的儿科医生》《急诊室故事》这类官方纪录片容易返回空结果或乱码。现在内置 **33 个官方 PGC 季度源**（`season_id`），直接调 `pgc/view/web/season` 读正片分集表（BV / CID / 标题 / 时长），完全绕开搜索接口；点片名即展开全集，可全选 / 清空 / 只选前 3 集 / 逐集勾选后一键下载。按「医学·儿科 / 侦探·刑侦 / 历史文化 / 科技 / 自然·人文 / 美食」分类，也支持输短词搜更多官方源。
- **线上源库（挂在网上 · 0 本地占用）**：`online_sources.json` 存 33 部官方纪录片的在线观看链接与权限标注（12 部限免/免费、21 部会员），外加频道入口；可按「全部 / 限免免费 / 会员 / 其它频道」筛选，点一下直接跳网上看。其它频道的纪录片链接贴进「收藏链接」即可存进库里，只存 URL、不下载视频、不占空间。
- **搜索发现（补充）**：12 个分类 + 15 部大片关键词检索、10 / 30 / 60 分钟长片筛选；自动剔除「解说 / 一口气看完 / 吐槽 / 混剪 / 盘点 / 二创」等无关内容，只看真实纪录片正片。撞到动态限流时直接用上方官方源即可。
- **权限提示**：官方 PGC 正片中部分为大会员 / 充电内容；仅在账号确实具备会员权限时才能取到播放流，否则会明确提示贴上有权限的 Cookie，不会返回乱码或卡死，也不会绕过付费鉴权。
- **自动选盘**：`pick_dest("auto")` 读取各盘剩余空间，优先选剩余 ≥ 4 GB 的最大 U 盘 / 移动盘，否则退到剩余空间最大的盘；下载页「保存位置」可手动指定盘符。仓库附 `下载_闪闪的儿科医生4.py`，登录后双击即自动排队下完官方源 10 集。
- **下载**：搜索结果里单部点「选集下载」进选集页逐集勾选；多部点「加入片单」，提交后自动解析每部纪录片的分 P 与合集，一次性排队下载。
- **下载时直接压缩**：在下载页勾选「下载后压缩到指定大小」，填 `300 MB` 或 `1.5 GB` 即可；**不用管画质**，程序按目标体积与视频时长自动反算码率、自动决定分辨率上限（480p / 720p / 1080p），下完立刻压缩并替换原文件，任务列表显示「原大小 → 压缩后大小 · 减小比例」。纪录片片单条也提供同样的压缩设置，并可带入单部选集页。
- **单独压缩已有视频**：进入「视频压缩」，勾选 `downloads/` 里的文件，选「按目标大小（MB）」或「按画质档位」，设置最高分辨率与音频码率即可开压；结果输出到 `downloads/压缩完成/`，默认不动原片；勾选「替换」且压缩确实变小时才删除原文件。

### AI 语义搜索

在「逆向工作台 → AI 搜索」里直接打字或点麦克风说话：

- 「我想搜索健身，免费有效果的这种视频」→ 自动拆出主题 + 意图，多检索式抓取后重排，并给出每条的推荐理由；
- 「我想学点什么」→ 信息不足，会反问具体方向，点一下选项接着搜；
- 「PR 教程」→ 优先推真正能学的教程，把营销/付费课压后；
- 支持「🎤 语音搜索」「AI 深度解读」「导出 CSV」。

### 逆向工作台

- **实验室**：24 条已逆向接口清单，自定义参数发真实请求，查看 JSON 树 / 原始响应 / 完整签名过程；
- **签名算法**：wbi 7 步与 appkey 4 步可视化，页面展示的密钥与 `w_rid` 与真实请求同源；
- **导出中心**：AI 字幕 SRT（多语言）、收藏夹 CSV、观看历史、稍后再看、弹幕 protobuf 字段树解剖。

---

## 技术架构

```
┌──────────────────────────────────────────────────────────────┐
│  B站工具箱.exe (PyInstaller)                                 │
│  ├─ 8770 欢迎页     7 张模块卡片，/go/* 统一跳转              │
│  └─ 8766 主服务     Python ThreadingHTTPServer，零第三方框架  │
│       ├─ 下载引擎    playurl → 镜像测速 → 自适应分片 → ffmpeg │
│       ├─ 任务队列    TASK_GATE 单任务闸门 + 批量组追踪        │
│       ├─ 选集解析    view.pages（分P） + ugc_season（合集）   │
│       ├─ 纪录片模块  官方PGC源直达 + 分类检索 + 片单分P展开    │
│       ├─ 压缩模块    ffmpeg -progress 队列 + 目标码率反算     │
│       ├─ AI 引擎     本地口语分词 → 意图标签 → 多路检索重排   │
│       ├─ 逆向模块    wbi_sign / app_sign / rv_probe / pb_parse│
│       └─ Web UI      index / docu / compress / client / ...  │
└──────────────────────────────────────────────────────────────┘
                        ↓ HTTPS（仅 B 站公开 API）
                  api.bilibili.com / app.bilibili.com
```

几个关键实现细节：

- **wbi 签名**：`nav` 取 img_key/sub_key → 拼 64 位 → 按 `mixinKeyEncTab` 重排取前 32 位 → 参数排序过滤 `!'()*` 加 `wts` → `md5(query + mixin_key)`。412 的真正根因是漏发 `Origin: https://www.bilibili.com`。
- **超级带宽**：实测本机单连接就能到 27 MB/s，硬堆 32 线程反而降到 20 MB/s，所以改为从 1 路起步按实时速率自适应扩容；三个 CDN 镜像先并行拉 256 KB 测速排序；分片走共享队列，中断只重下剩余字节。
- **充电专属 / durl 兜底**：部分视频只返回 `durl` 单文件 MP4 而不给 DASH，旧逻辑会误报「没有 DASH 流」；现在会自动识别并直接落盘，无需音视频合并。
- **按目标大小压缩**：根据视频时长和音频码率反算视频码率 `视频码率 = 目标体积×8/时长 − 音频码率`，并按码率自动封顶分辨率（<600 kbps → 480p，<1400 kbps → 720p，其余 1080p）；下载任务内嵌 `_inline_compress()` 在下完后直接压缩并原子替换原文件，独立压缩页配合 `-progress pipe:1` 回报进度、输出到 `downloads/压缩完成/` 并默认保留原片。
- **官方源绕过搜索风控**：`DOCU_SOURCES` 预置 33 个官方 PGC `season_id`，直接读 `/pgc/view/web/season`（必要时 `/pgc/view/web/ep/list` 兜底），拿到的 `cid` + `bvid` 交给现有下载引擎；毫秒时长统一换算为秒，完全不碰会动态限流/返回乱码的搜索接口。
- **BV 号大小写**：后 10 位 base58 区分大小写，绝不 `toUpperCase()`。

详细文档：[架构与逆向原理](docs/ARCHITECTURE.md) · [API 清单](docs/API.md) · [更新日志](docs/CHANGELOG.md)

---

## 项目结构

```
bili-toolbox/
├── src/                    # Python 后端与启动器
│   ├── server.py           # 全部 API、下载引擎、纪录片、压缩、AI 搜索、逆向模块
│   ├── launcher.py         # 欢迎页与端口转发
│   └── build_suite.spec    # PyInstaller 打包配置
├── web/                    # 纯前端页面（无构建工具）
│   ├── index.html          # 下载 / 选集 / 弹幕分析
│   ├── docu.html           # 纪录片专区 / 片单批量
│   ├── compress.html       # 视频压缩 / 任务进度
│   ├── client.html         # 迷你客户端
│   ├── reverse.html        # AI 搜索 / 实验室 / 签名算法 / 导出中心
│   └── widget.html         # UP 更新提醒挂件
├── online_sources.json     # 线上源库：33 部官方纪录片在线链接 + 权限标注 + 自定义收藏
├── 下载_闪闪的儿科医生4.py  # 双击即跑：登录后自动下载官方源 10 集到最大 U 盘
├── docs/                   # 架构、API、更新日志
├── screenshots/            # 真实界面截图
├── LICENSE                 # MIT 许可证
├── PRIVACY.md              # 隐私政策
├── DISCLAIMER.md           # 法律声明与免责声明
├── SECURITY.md             # 安全策略
├── CONTRIBUTING.md         # 贡献指南
└── CODE_OF_CONDUCT.md      # 行为准则
```

---

## 常见问题

**Q：为什么需要贴 Cookie？**
A：未登录时 B 站只给 480P 左右的流。贴入自己账号的 Cookie 后可以解锁账号实际有权限的清晰度、收藏夹、历史记录、字幕等。不贴也能用基础下载和搜索。

**Q：Cookie 会传到哪里？**
A：只保存在你电脑本地的 `config.json` / `BiliBox_data/config.json`，不会发给任何第三方服务器。详见 [隐私政策](PRIVACY.md)。

**Q：下载提示「充电专属 / 大会员内容，当前账号没拿到播放权限」怎么办？**
A：这说明当前登录的 B 站账号没有该视频的观看权限。本工具不会也无法绕过付费限制，请登录有权限的账号，或不要在工具中下载该内容。

**Q：一次选了 100 集会不会卡死？**
A：任务按顺序排队（同时只跑 1 个下载任务，避免互相抢带宽），单次提交上限 200 集。可随时点「全部取消」。

**Q：被 B 站限流（412 / 一条也没搜到）怎么办？**
A：工具会自动刷新 wbi 密钥重试并让 UP 更新挂件让路；若仍被限流，等 30 秒再试即可，不要高频连点。

---

## 作者与联系

**方珂**（GitHub 昵称 `fangkekeji`，账号 [@fangkeoss](https://github.com/fangkeoss)）

- 📧 邮箱：<fangke159@qq.com>
- 🐙 GitHub：<https://github.com/fangkeoss>
- 📺 B 站：「科科爱科技」

欢迎提 Issue、发 PR，也欢迎 Star ⭐。

## 法律与合规

本项目仅供**个人学习与研究**使用。使用前请阅读：

- [LICENSE](LICENSE) — MIT 开源许可证
- [DISCLAIMER.md](DISCLAIMER.md) — 法律声明与免责声明
- [PRIVACY.md](PRIVACY.md) — 隐私政策
- [SECURITY.md](SECURITY.md) — 安全策略与漏洞报告

使用本项目即表示你已阅读并同意遵守 B 站用户协议及相关法律法规，尊重 UP 主版权，不将此工具用于商业用途或任何侵犯他人权益的行为。视频、弹幕、字幕等内容版权归原作者及平台所有。
