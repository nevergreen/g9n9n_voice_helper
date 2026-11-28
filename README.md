# G9N9N Voice Helper (Windows 11)

将 **Google Chromecast with Google TV 蓝牙语音遥控器（型号 G9N9N）** 变成 Windows 11 上的**任务栏常驻语音输入栏 + 单手快捷控制器**。无需安装第三方蓝牙驱动或虚拟声卡，原生支持本地离线中英双语毫秒级识别与全按键自定义映射。

## 核心特性

- **原生蓝牙语音直连 (`ATVV v1.0`)**：基于 Windows WinRT GATT 接口直连 G9N9N 的 `AB5E0001-5A21-4F05-BC7D-AF01F617B664` 语音服务，实时解码 **16 kHz IMA ADPCM** 音频流并支持休眠唤醒自动重连。
- **本地离线毫秒级语音转文字**：默认集成阿里 **SenseVoiceSmall (int8 ONNX)** 本地离线引擎（首次启动自动下载模型，完全本地运行，无需联网或 API Key），支持中文、英文、中英混说、粤语、日语、韩语及自动标点；同时支持切换 Google 在线语音或兼容 OpenAI / SiliconFlow 的自定义 API。
- **任务栏与托盘双常驻（支持 Light / Dark 双主题）**：默认采用清爽的 **Light 浅色模式**，支持在输入条上点击 `🌙/☀️` 按钮（或在设置中）一键实时切换浅色、深色或跟随系统主题。
- **蓝牙底层全按键驱动 (`BthPort ETW`)**：绕过 Windows `hidparse.sys` 对 G9N9N 原始通知报文的丢弃限制，毫秒级响应遥控器全部实体按键，并提供可视化 **🎮 遥控器按键配置与自学习面板**。

## 默认遥控器键位方案

| 遥控器按键 | 默认动作 | 说明 |
| :--- | :--- | :--- |
| **🎙️ 语音键** | 按住说话，松手直接上屏 | 识别结果直接输入到当前光标所在的输入框内 |
| **⏺️ 中间 OK 键** | 回车发送 (`Enter`) | 在目标输入框按下回车发送；若正处于 `Alt+Tab` 选窗则确认进入窗口 |
| **⬅️ / ➡️ 左右键** | 可视化切换窗口 (`Alt+Tab`) | 连按左右挑选窗口，按 OK 键或停顿 `1.3 秒` 自动进入选中窗口 |
| **⬆️ / ⬇️ 上下键** | 模拟鼠标滚轮上下翻页 | 单手浏览长网页、文档、AI 回复或聊天消息 |
| **↩️ 返回键 (Back)** | 撤回整句 / 退格删 1 字 / `Ctrl+Z` | 支持在设置中选择“整句退格撤回”、“每次退格删除 1 个字（支持连按）”或 `Ctrl+Z` |
| **🏠 主页键 (Home)** | 一键唤起指定 AI 客户端 | 内置 Antigravity、豆包、ChatGPT、Claude、腾讯元宝、Kimi、DeepSeek、Cursor/VS Code 等预设，并支持浏览绑定本地 `.exe` 自动启动 |
| **▶️ YouTube 键** | 一键唤起 浏览器窗口 | 自动置顶 Edge / Chrome / Firefox（多窗口时再按可轮换） |
| **🎬 Netflix 键** | 一键唤起 微信 / 聊天窗口 | 自动置顶微信 / 飞书 / 钉钉 / QQ（或启动自定义目标程序） |
| **🔇 静音 / 音量±** | 系统静音与音量加减 | 控制系统主音量 |

> 所有按键均可在软件界面的 **【🎮 按键配置】** 窗口中通过下拉菜单自由修改动作，或点击 `🎯绑键` 重新学习物理按键编码。

## 快速开始

### 1. 蓝牙配对 G9N9N 遥控器
同时按住遥控器上的 **返回键 (`←`) + 主页键 (`🏠`)** 约 3～5 秒直至指示灯呼吸闪烁，在 Windows 11 `设置 -> 蓝牙和其他设备 -> 添加设备 -> 蓝牙` 中连接 **`Chromecast Remote`**。

### 2. 启动或打包独立 EXE
环境要求：Windows 10/11 (x64) + Python 3.10+。

- **打包独立单文件 `.exe`（推荐日常使用）**：
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\pip install -r requirements.txt pyinstaller
  .\.venv\Scripts\python build_exe.py
  ```
  编译完成后将生成 `dist\G9N9N语音助手.exe`（已内嵌高清图标与 UAC 管理员权限清单），可将该单个 `.exe` 放到桌面或固定到任务栏双击即用（离线模型与配置自动保存在 `%LOCALAPPDATA%\G9N9NVoiceHelper`）。

- **源码一键启动**：直接双击运行仓库根目录下的 `启动语音输入.bat`。

## 项目结构

- `app.py` — 任务栏常驻悬浮输入条、系统托盘与全按键配置界面
- `atvv_client.py` — Google ATVV v1.0 BLE GATT 协议握手、保活与 16 kHz IMA ADPCM 解码器
- `bth_etw_listener.py` — Windows `BthPort` Event 402 底层蓝牙按键实时追踪与自学习模块
- `remote_buttons.py` — 遥控器按键去抖与角色事件分发器
- `stt_engine.py` — 本地离线 SenseVoice (ONNX) / Google / OpenAI 兼容多引擎语音识别模块
- `text_injector.py` — 目标窗口焦点追踪与 Win32 `SendInput` Unicode / 剪贴板文本注入模块
- `window_actions.py` — `Alt+Tab` 悬停选窗器、平滑滚轮、整句退格撤回与应用窗口唤起器
- `hotkey_listener.py` — Win32 全局热键监听模块（默认 `F8` 可远程开关遥控器麦克风）
- `config_store.py` — 本地 JSON 配置持久化模块
- `test_pipeline.py` — 全链路自动化回归测试套件
