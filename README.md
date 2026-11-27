# 📚 Novel Agent v1.0 (AI 网文创作智能体)

基于大语言模型与 SQLite 状态机开发的 AI 小说创作系统。拒绝“一键直出”的粗制滥造，采用 **Human-in-the-loop（人类参与）** 模式，让 AI 成为你的金牌网文主编。

## ✨ 核心特性
- **长记忆与自动续写**：基于 SQLite 实现书籍独立存储与章节摘要记忆，支持断点续写。
- **双重创作模式**：AI 生成细纲 -> 用户确认/修改 -> AI 生成正文，支持用户深度干预。
- **极致文风约束**：针对 DeepSeek 等模型深度调优 Prompt，拒绝油腻比喻，主打冷峻白描。
- **数据可视化（开发中）**：一键查询书单列表、当前章节进度。

## 🛠️ 技术栈
- **核心语言**: Python 3.12
- **大模型**: DeepSeek API (OpenAI 兼容格式) / 通义千问
- **数据库**: SQLite (持久化状态与记忆)
- **开发工具**: Cursor / Qoder AI Coding

## 🚀 快速启动
1. 配置环境变量 `.env`：`DASHSCOPE_API_KEY=xxx` 和 `DEEPSEEK_API_KEY=xxx`
2. 安装依赖：`pip install openai dashscope`
3. 运行主程序：`python novel_v1.py`