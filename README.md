# SSH Tunnel Manager

[English](#english) | [中文](#中文)

---

## English

A lightweight native Linux desktop GUI for managing OpenSSH port-forwarding tunnels, inspired by MobaXterm's MobaSSHTunnel workflow. Built with **Python 3** and **GTK 3** — zero external `pip` dependencies required.

### Features

- **Three forwarding modes**
  - **Local forward (`-L`)** — access remote admin panels or internal services over localhost
  - **Remote forward (`-R`)** — expose a local service on a remote SSH server
  - **Dynamic SOCKS5 proxy (`-D`)** — spin up a local SOCKS5 proxy in one click
- **MobaXterm-style 3-card topology editor** with live POSIX `ssh` command preview and one-click copy
- **Bilingual UI (English / 中文)** with a live switcher button in the header bar (auto-detects system locale on first launch and saves your preference)
- **Dynamic `~/.ssh/config` import & customizable paths** — automatically reads concrete `Host` aliases from your OpenSSH config without hardcoding any server details, and lets you customize the default private key directory and SSH config file in **Settings** (or use a custom data file via `--config <path>` / `SSH_TUNNEL_MANAGER_CONFIG`)
- **Active port probing & supervision** — detects when local/SOCKS5 ports actually open (`Starting → Running`), supports exponential-backoff auto-reconnect, auto-start on launch, and a collapsible real-time log panel
- **One-click browser launch** — starts a local tunnel if stopped and opens the target URL via `xdg-open`
- **Desktop integration** — includes an SVG icon and `install_desktop.sh` for application menus (GNOME / KDE / XFCE, Wayland & X11)
- **Secure local storage** — configurations are saved atomically to `~/.config/ssh-tunnel-manager/tunnels.json` with `0600` permissions

### Requirements

- Linux desktop environment (Wayland or X11)
- Python 3.10+
- GTK 3 (`python3-gi`, `gir1.2-gtk-3.0`)
- OpenSSH client (`ssh`)
- Optional: `ksshaskpass` or `ssh-askpass` for passphrase-protected keys

### Quick Start

```bash
git clone https://github.com/amanosetsuna/ssh-tunnel-manager.git
cd ssh-tunnel-manager
python3 run.py
```

To add an application menu entry:

```bash
bash install_desktop.sh
```

### Running Tests

```bash
python3 -m unittest discover -s tests -v
```

### License

Licensed under the [Apache License 2.0](LICENSE).

---

## 中文

轻量级原生 Linux 桌面 SSH 端口转发管理工具（参考 MobaXterm 的 MobaSSHTunnel 交互体验）。基于 **Python 3** 与 **GTK 3** 构建，无需任何额外 `pip` 依赖。

### 主要特性

- **支持三种转发模式**
  - **本地端口转发 (`-L`)** — 通过本机端口安全访问远程管理面板或内网服务
  - **远程端口转发 (`-R`)** — 将本机服务暴露到远端 SSH 服务器
  - **动态 SOCKS5 代理 (`-D`)** — 一键开启本地 SOCKS5 代理
- **MobaXterm 风格三栏拓扑编辑界面**，实时预览完整 `ssh` 命令并支持一键复制
- **中英双语界面（English / 中文）**：标题栏右上角可实时切换，首次启动自动跟随系统语言并记忆偏好
- **自动读取 `~/.ssh/config` 与自定义目录**：不预置任何个人服务器信息，支持在「**设置**」中自定义默认私钥浏览目录和 SSH 配置文件路径（也可通过 `--config <路径>` 或环境变量 `SSH_TUNNEL_MANAGER_CONFIG` 指定配置文件）
- **端口探测与进程托管**：自动探测本地/SOCKS5 端口是否真正就绪（`启动中 → 运行中`），支持断线指数退避自动重连、启动自连及可折叠实时日志面板
- **一键浏览器打开**：对本地转发隧道自动先启动隧道并通过 `xdg-open` 打开目标地址
- **桌面集成**：附带 SVG 图标与 `install_desktop.sh` 菜单安装脚本（兼容 KDE / GNOME / XFCE 及 Wayland / X11）
- **安全本地存储**：配置以原子写入方式保存在 `~/.config/ssh-tunnel-manager/tunnels.json`（文件权限 `0600`）

### 环境要求

- Linux 桌面环境（Wayland 或 X11）
- Python 3.10+
- GTK 3（`python3-gi`、`gir1.2-gtk-3.0`）
- OpenSSH 客户端（`ssh`）
- 可选：`ksshaskpass` 或 `ssh-askpass`（用于带密码私钥弹窗输入）

### 快速开始

```bash
git clone https://github.com/amanosetsuna/ssh-tunnel-manager.git
cd ssh-tunnel-manager
python3 run.py
```

安装桌面应用菜单快捷方式：

```bash
bash install_desktop.sh
```

### 运行测试

```bash
python3 -m unittest discover -s tests -v
```

### 许可证

本项目采用 [Apache License 2.0](LICENSE) 开源许可。
