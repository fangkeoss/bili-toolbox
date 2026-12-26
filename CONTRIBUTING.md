# 贡献指南

感谢你愿意参与 B站工具箱！无论是提 Bug、补文档还是发代码，都很欢迎。

## 开始前

1. 先搜索已有 [Issues](https://github.com/fangkeoss/bili-toolbox/issues)，避免重复。
2. 确认你的改动符合项目定位：**本地运行、个人学习研究、不绕过付费限制**。
3. 不要在 Issue / PR / 测试文件中提交真实 Cookie 或个人数据。

## 开发流程

```bash
git clone https://github.com/fangkeoss/bili-toolbox.git
cd bili-toolbox
pip install -r requirements.txt

# 创建分支
git checkout -b feat/your-feature

# 源码位于 src/ 与 web/；本地运行：
python src/server.py
```

本项目**无前端构建步骤**，直接改 `web/*.html` 刷新即可。后端为 Python 标准库 `ThreadingHTTPServer`，不引入 Web 框架。

## 提交规范

Commit message 使用简短中文或 conventional commits：

- `feat: 新增字幕批量导出`
- `fix: 修复充电专属视频只有 durl 时报错`
- `docs: 补充 wbi 签名说明`
- `refactor: 整理下载引擎`

## Pull Request 检查清单

- [ ] 改动聚焦一件事，没有夹带无关修改
- [ ] 前端页面在 1440px 与窄屏下均无横向溢出、无 JS 报错
- [ ] 后端 `python -m py_compile src/server.py` 通过
- [ ] 涉及下载/API 的改动已真实跑通至少一个视频
- [ ] 更新了 `docs/CHANGELOG.md`（如适用）
- [ ] 没有包含 `config.json`、`watch.json`、`downloads/`、`.exe` 或真实凭据

## 行为准则

参与讨论请遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

## 联系方式

<fangke159@qq.com>
