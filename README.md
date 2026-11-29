# G9N9N Voice Helper (Windows 10/11 & macOS 双平台版)

将 **Google Chromecast with Google TV 蓝牙语音遥控器（型号 G9N9N）** 变成 **Windows 11 与 macOS** 上的**常驻极简语音输入栏 + 单手快捷控制器**。无需安装第三方蓝牙驱动或虚拟声卡，原生支持本地离线中英双语毫秒级识别、Light / Dark 双主题切换与全按键自定义映射。

## 核心特性

- **双平台原生蓝牙语音直连 (`ATVV v1.0`)**：
  - **Windows**：基于 WinRT GATT 接口直连 G9N9N 的 `AB5E0001-5A21-4F05-BC7D-AF01F617B664` 语音服务；
  - **macOS**：基于 `CoreBluetooth` (`retrieveConnectedPeripheralsWithServices:`) + `Bleak` 直连系统已配对 HID 遥控器，实时解码 **16 kHz IMA ADPCM** 音频流并支持休眠自动重连。
- **本地离线毫秒级语音转文字**：默认集成阿里 **SenseVoiceSmall (int8 ONNX)** 本地离线引擎（macOS `.dmg` 安装包已内嵌离线模型，拖入即用免下载），支持中文、英文、中英混说、粤语、日语、韩语及自动标点；同时支持切换 Google 在线语音或兼容 OpenAI / SiliconFlow 的自定义 API。
- **极简双主题常驻界面（Light / Dark）**：默认温润浅色模式，Windows 端开启原生 DWM 硬件圆角投影，macOS 端停靠于 Dock 栏正上方并提供顶部菜单栏 (`NSStatusBar`) 图标。
- **双平台全按键驱动与自学习**：
  - **Windows**：基于 `BthPort` Event 402 底层蓝牙报文追踪，绕过 `hidparse.sys` 限制；
  - **macOS**：基于 `IOKit` `IOHIDManager` 双通道捕获 Consumer `0x0C` 与原始 HID 报告（普通用户权限运行，无需 `sudo`），内置 **🎮 遥控器按键配置与 🎯 绑键自学习面板**。

## 默认遥控器键位方案

| 遥控器按键 | 默认动作 | Windows / macOS 行为说明 |
| :--- | :--- | :--- |
| **🎙️ 语音键** | 按住说话，松手直接上屏 | 识别文字直接打入当前光标所在输入框 (`SendInput` / `Quartz CGEvent`) |
| **⏺️ 中间 OK 键** | 回车发送 (`Enter`) | 在目标输入框发送回车；若正处于选窗悬停则立即确认切入窗口 |
| **⬅️ / ➡️ 左右键** | 可视化切换窗口 | Windows 呼出 `Alt+Tab`，macOS 呼出 `Cmd+Tab` 切换桌面应用 |
| **⬆️ / ⬇️ 上下键** | 模拟鼠标滚轮上下翻页 | 单手平滑浏览长网页、代码、AI 回复或聊天记录 |
| **↩️ 返回键 (Back)** | 撤回整句 / 退格删 1 字 / 撤销 | 可选“整句退格撤回”、“每次删 1 字”或系统撤销 (`Ctrl+Z` / `Cmd+Z`) |
| **🏠 主页键 (Home)** | 一键唤起指定 AI 客户端 | 内置 Antigravity、豆包、ChatGPT、Claude、元宝、Kimi、DeepSeek、Cursor 等预设，支持绑定 `.exe` / `.app` |
| **▶️ YouTube 键** | 一键唤起 浏览器窗口 | 自动置顶 Safari / Chrome / Edge / Arc / Firefox |
| **🎬 Netflix 键** | 一键唤起 微信 / 聊天窗口 | 自动置顶微信 / 飞书 / 钉钉 / QQ / Telegram |
| **🔇 静音 / 音量±** | 系统静音与音量加减 | 控制系统主音量 |

---

## 快速安装与运行

### 方式一：直接下载安装包（推荐）
前往本仓库的 **[Releases 页面](../../releases)**（或 **Actions** 构建产物）直接下载对应系统的安装包：
- **macOS (Apple Silicon M1/M2/M3/M4)**：`G9N9N语音助手-macOS-AppleSilicon.dmg`
- **macOS (Intel 芯片，如 iMac 5K)**：`G9N9N语音助手-macOS-Intel.dmg`
- **Windows 10/11 (x64)**：`G9N9N语音助手.exe`

> **macOS 首次打开提示**：
> 1. 将 `.dmg` 中的 `G9N9N语音助手.app` 拖入 `Applications`；若系统提示“无法验证开发者”，在终端运行一次：
>    ```bash
>    sudo xattr -rd com.apple.quarantine "/Applications/G9N9N语音助手.app"
>    ```
> 2. 首次启动后，按提示在 **「系统设置 → 隐私与安全性」** 中勾选允许 **蓝牙 (Bluetooth)**、**辅助功能 (Accessibility)** 与 **输入监控 (Input Monitoring)**。

### 方式二：本地源码运行或自行打包

1. **蓝牙配对 G9N9N 遥控器**：同时按住遥控器 **返回键 (`←`) + 主页键 (`🏠`)** 3～5 秒至白灯闪烁，在系统蓝牙设置中连接 `Chromecast Remote`。
2. **Windows 打包 `.exe`**：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt pyinstaller
   .\.venv\Scripts\python build_exe.py
   ```
3. **macOS 打包 `.app` 与 `.dmg`**：
   ```bash
   python3 -m venv .venv
   ./.venv/bin/pip install -r requirements.txt pyinstaller
   ./.venv/bin/python build_mac.py --bundle-model
   ```

## 项目架构

- `app.py` — 跨平台常驻语音输入条与全按键配置主界面
- `platform_api.py` — 操作系统动态路由层
- `platform_win.py` / `bth_etw_listener.py` — Windows WinRT BLE、DWM 圆角、SendInput 与 BthPort ETW 实现
- `platform_mac.py` — macOS CoreBluetooth、IOHIDManager、Quartz CGEvent 与 AppKit 菜单栏实现
- `g9n9n_protocol.py` — 跨平台 G9N9N HID 报告与 Usage 解码标准表
- `atvv_client.py` — Google ATVV v1.0 语音流状态机与 16 kHz IMA ADPCM 解码器
- `stt_engine.py` — 本地离线 SenseVoiceSmall (ONNX) / Google / OpenAI 多引擎语音识别
- `build_exe.py` / `build_mac.py` / `.github/workflows/build.yml` — 本地及云端双平台自动打包脚本
