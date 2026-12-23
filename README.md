# 网络管理器 Plus（Task Manager Plus）

![Windows](https://img.shields.io/badge/平台-Windows%2010%2F11-0078D6)
![Python](https://img.shields.io/badge/Python-3.13-3776AB)
![Qt](https://img.shields.io/badge/GUI-PySide6%20(Qt)-41CD52)

一个参照 Windows 任务管理器界面思路做的**原生桌面增强工具**，补齐三项系统任务管理器里不方便做的事：

- **总网速显示**：全部网卡合计的实时 ↓/↑ 速率、双色曲线、峰值、本次会话流量、带宽利用率
- **网速测试小工具**：Ping / 抖动 / 下行 / 上行，带进度、实时日志、评级与历史记录
- **禁止某个程序联网**：按程序路径一键添加 Windows 防火墙出站 + 入站 BLOCK 规则，随时解除

进程、CPU、内存、磁盘、网络数据均来自本机 `psutil` 每秒采样，界面为 Qt 原生窗口 —— **不打开浏览器、不依赖 WebView 内核、无控制台黑窗**。

---
<img width="1120" height="790" alt="ScreenShot_2026-12-23_125253_418" src="https://github.com/user-attachments/assets/636d02be-bb81-4e63-977c-dcb92aca6429" />

## ✨ 功能

| 模块 | 内容 |
|---|---|
| 🔵 总网速增强栏 | 实时 ↓/↑（全部网卡合计）、60 秒双色曲线、峰值下行、本次会话累计流量、带宽利用率（= 当前总速率 ÷ 最近一次测速下行带宽） |
| 📊 进程页 | 应用 / 后台进程 / Windows 进程三组折叠、CPU/内存/磁盘热度底色、名称或 PID 搜索、点击表头排序、结束任务、右键菜单 |
| 📈 性能页 | CPU / 内存 / 磁盘 / 网络四张实时曲线卡 + 网络适配器明细表（按流量排序） |
| 🚀 测速小工具 | Ping、抖动、下行、上行，阶段进度与实时日志，带宽评级与等效 MB/s，保留最近 10 次历史 |
| 🚫 联网控制 | 进程页底部「禁止联网 / 解除 / 已封禁」栏，右键菜单与托盘菜单同入口；封禁项名称前标 🚫 并标红；列表可校验防火墙规则是否仍生效 |
| 🔔 系统托盘 | 关闭按钮＝最小化到托盘；托盘右键可显示、测速、已封禁列表、暂停刷新、热度底色、置顶、退出；双击恢复 |

界面刻意保持「无文字化」：标题栏空白、无菜单栏、两个图标选项卡（悬停有提示）、进程表头为空白可点条（排序仍可用）。

---

## 🚀 快速开始

### 方式 A：直接运行成品（推荐给普通使用者）

从 [Releases](../../releases) 下载 `TaskManagerPlus.exe`（约 37 MB，单文件），双击即可。

- 首次启动需几秒解压；内置管理员清单，可能弹出一次 UAC 确认（联网控制功能必需）
- 单实例保护：重复启动只会唤出已有窗口
- `F5` 立即刷新；关闭窗口不是退出，托盘右键「退出」才真正结束

### 方式 B：源码运行

```bash
# Windows + Python 3.13（CI 使用版本）
pip install -r requirements.txt
python app_native.py
```

依赖：`psutil>=7.0`、`PySide6-Essentials>=6.12`。

---

## 🛠 本地打包

```bash
pip install -r requirements-build.txt   # pyinstaller>=6.22
python build.py
```

`build.py` 固定使用 `--onefile --noconsole --uac-admin --name TaskManagerPlus --icon app.ico`，产物 `TaskManagerPlus.exe` 输出到仓库根目录（已被 `.gitignore` 排除）。

### 云端构建与发布

仓库内置 GitHub Actions（`.github/workflows/build.yml`）：推送 `v*` 标签或手动触发时，在 `windows-latest` 上装依赖、执行 `python build.py`、上传 artifact，并把 exe 挂到自动生成的 Release。

```bash
git tag v1.0.0
git push origin v1.0.0
```

---

## 📐 测速口径

节点为 `speed.cloudflare.com`，全程约 20~30 秒：

| 指标 | 方法 |
|---|---|
| 延迟 / 抖动 | 8 次 HTTP RTT（`GET /__down?bytes=0`），取**中位值**；抖动为相邻样本差的平均绝对值 |
| 下行 | 6 并发 × 8 秒，循环请求 1 MB 数据块，按实际接收字节数折算 Mbps |
| 上行 | 3 并发 × 6 秒，循环 POST 500 KB，按实际发送字节数折算 Mbps |

结果按 `Mbps` 显示并换算等效 `MB/s`。**测速会短暂占满带宽**，读数是当前网络状态参考值，不等同运营商签约带宽；上行端点不可用时该项记为 `—` 而不猜测。

---

## 🚫 联网控制说明

通过 `netsh advfirewall firewall` 为指定 exe 添加两条规则，名称由路径哈希生成：`TMP_Plus_<hash>_OUT`（出站）与 `TMP_Plus_<hash>_IN`（入站），均为 `action=block`。

- 需要**管理员权限**，取不到路径的系统进程（或权限受限进程）会明确提示，不会误封
- 规则**仅对新建立的连接生效**，已存在的连接需重启该程序
- 状态保存在 `blocklist.json`；「已封禁列表」可联网校验规则是否仍存在（外部改动防火墙后可发现），解除时同步删除两条规则
- 工具不会改动任何既有防火墙规则，只增删自己前缀的规则

---

## 💾 数据与已知限制

运行期生成、不入库的两个文件（优先写在 exe 同目录，不可写时回退到 `%APPDATA%\TaskManagerPlus\`）：

- `speedtest_history.json` —— 最近 10 次测速记录
- `blocklist.json` —— 已封禁程序清单

已知限制：

- Windows 不向应用提供**进程级网络速率与 GPU 计数**，这两列固定显示 `—`，不伪造数据；总网速请看顶部增强栏
- 「应用历史记录 / 启动 / 用户 / 详细信息 / 服务」等系统选项卡未重复实现，仍请用 Windows 任务管理器
- 带宽利用率需先完成一次测速才有基准
- 仅支持 Windows；防火墙封禁依赖系统自带 `netsh` 与 Windows Defender 防火墙

---

## 📁 项目结构

| 文件 | 作用 |
|---|---|
| `app_native.py` | Qt 原生界面：主窗口、进程树、性能页、测速面板、联网控制栏、系统托盘 |
| `core.py` | `psutil` 采样器、进程分组与显示名映射、Cloudflare 测速逻辑、历史读写 |
| `firewall.py` | `netsh` 规则增删与校验、封禁清单读写、管理员权限判断 |
| `build.py` / `TaskManagerPlus.spec` | PyInstaller 打包参数（spec 为生成物，不入库） |
| `requirements*.txt` | 运行 / 构建依赖 |
| `.github/workflows/build.yml` | 标签触发的云端构建与 Release 发布 |
| `app.ico` | 应用与托盘图标 |
| `server.py`、`index.html`、`style.css`、`app.js`、`start.bat` | 早期的浏览器版实现，保留作参考，**不再是入口** |

---

## 📄 许可证

本仓库暂未指定开源许可证，`LICENSE` 待作者确定后补充；在此之前默认保留所有权利。

> 本项目为个人工具型作品，功能基于本机真实系统数据，测速结果仅供参考。
>
> ## 联系与支持

- 🐞 Bug 反馈 / 功能建议：请优先提交 [43531009@qq.com)
- 📧 商务合作：43531009@qq.com
- 💬 交流群：暂无
- Copyright (c) 2026 Gaojie Ma
