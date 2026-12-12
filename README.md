# AgentScribe

本地语音识别与双语字幕桌面应用，面向外语课堂、讲座和讨论。边听边读，课后回听原声、查找字幕、导出复习。

**[Mac 下载](https://github.com/Rand0MGG/agentscribe-local/releases/tag/v0.13.0)** · **[Windows 预览版](https://github.com/Rand0MGG/agentscribe-local/releases/tag/v0.11.0)** · [源码与使用指南](docs/WORKSPACE.md)

![双语字幕与录音工作区](docs/preview.png)

*示例字幕与界面，不是模型质量或平台验收证据。*

## 主要能力

- 本地 Qwen3-ASR / Whisper 识别与本地翻译；环境和模型准备后可断网运行，不消耗云端转写分钟数。
- 原文随音频修订，结合语义分句与上下文翻译；草稿、初译和定稿明确区分，重要内容仍需对照原声。
- 麦克风/系统声音、暂停继续、可拖动悬浮字幕；录音与字幕本地保存，支持文件夹、回听、查找和 SRT/TXT/Markdown 导出。
- Beta 课程助手默认关闭，启用后支持课件阅读、术语审核、笔记和连续问答。在“设置 → API 连接”添加 OpenAI、DeepSeek 或兼容接口，课程窗口可按连接选择模型。打开已保存的录音，可在“对话”追问并点击引用核对原文。DSH 对话组件随应用提供。云端图文与笔记用途分别授权，音频保存在本地，真实云端回答与笔记质量待验收。

核心识别/翻译不上传音频或字幕；主动启用课程云功能后，会按许可发送对应课件和已保存文字。本地运行需要兼容硬件、下载空间和首次准备，不保证任意设备实时运行。

## 获取与开始

| 平台 | 获取方式与范围 |
| --- | --- |
| Apple Silicon Mac | `v0.13.0` DMG，最低 macOS 15；未完成 Developer ID/公证，不支持 Intel/Rosetta。按发行说明安装。 |
| Windows x64 | `v0.11.0` 预览安装器，未做 Authenticode 签名，真实录音及旧版升级待验收；也可 [源码安装](docs/WORKSPACE.md#windows-源码安装)。整套推理环境要求兼容 NVIDIA GPU/驱动。 |

准备模型 → 新录音 → 开始聆听。来源、语言、文件夹和名称按需修改。停止保存后可回听或导出。源码中的新功能不自动出现在旧安装包中。

关心课堂上的专业术语、公式和长句识别，可查看[课堂录音优化路线](docs/ROADMAP.md#课堂录音优化路线)和[真实课堂片段对照](docs/VALIDATION.md#2026-12-13-课堂识别对照)。短片段结果只适用于该样本。其他[已知缺口](docs/ROADMAP.md#实现缺口)和[各平台验证记录](docs/VALIDATION.md)单独跟踪。

当前源码版本为 **0.13.0**，采用 Electron 正式入口；Python 后台及正式安装依赖已移除 Qt，旧界面源码与测试已归档并停止维护，现有录音采集方式保留。Mac v0.13.0 已包含本轮识别窗口与提交保护修复；Windows 安装包仍为上表预览版本。

## UI Demo 与开发基准

[界面规范与 Demo 入口](docs/UI_DESIGN.md#demo-一致性与优先复用) 是产品 spec 的一部分。后续界面优先复用Electron 组件 Demo 与正式页面使用的共享实现，保持交互逻辑、视觉风格、外观及状态反馈一致；新增能力同步维护示例与对应的流程探针。

[全部发行](https://github.com/Rand0MGG/agentscribe-local/releases) · [反馈问题](https://github.com/Rand0MGG/agentscribe-local/issues) · [文档地图](docs/PROJECT_STRUCTURE.md) · [开发约定](AGENTS.md) · [第三方说明](THIRD_PARTY_NOTICES.md)
