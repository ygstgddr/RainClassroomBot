# 开发与打包

## 本地运行

使用 Windows 10/11 x64、Python 3.12、Microsoft Edge 和 Evergreen WebView2 Runtime。Python 安装需包含 Tcl/Tk。Playwright 使用已安装的 Edge，桌面默认由 pywebview 的 `edgechromium` 渲染器加载。[WebView2 下载](https://developer.microsoft.com/en-us/microsoft-edge/webview2/consumer/)

在源码根目录运行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe main.py --self-check
.\.venv\Scripts\python.exe main.py --demo
.\.venv\Scripts\python.exe -m pytest -q tests
```

| 入口 | 用途 |
|---|---|
| `main.py` | 启动桌面工作台。点击登录才创建学习浏览器并读取课程 |
| `main.py --self-check` | 加载配置并检查依赖导入。验证范围为本机配置与 Python 依赖 |
| `main.py --demo` | 用临时数据库和虚构记录运行工作台 |
| `main.py --opaque` | 使用内置背景，排查原生桌面透明效果 |
| `main.py --classic` | 运行 Tkinter/Pillow 兼容界面并启动独立 Edge 工作进程 |
| `install.ps1`、`start.cmd` | 建立源码运行环境并用其启动工作台 |
| `worker.py` | 由守护线程启动的独立工作进程，通过 `worker_entry` 进入异步循环 |

## 源码目录

| 路径 | 职责与关键文件 |
|---|---|
| `gui/` | `web_interface.py` 处理快照、动作、登录和切站。 `embedded_browser.py` 管理原生学习浏览器视口。 `assessment_panel.py` 管理答题工作台，`assessment_tools.py` 约束 Agent 的网页动作。 `typing_window.py` 管理独立打字窗口，`window_frame.py` 和 `desktop_backdrop.py` 处理 Windows 窗口及材质。 `interface.py`、`glass.py` 用于经典模式 |
| `gui/web/`、`gui/assets/` | 工作台的 `index.html`、`app.js`、`app.css`、`workspace.css`，以及本地字体、图标和来源。 `web_assets.py` 内联这些资源，界面可离线加载。[桌面材质说明](../gui/web/DESIGN.md) |
| `core/` | `workflow.py` 统筹选课、扫描和执行范围，`store.py` 负责 SQLite 状态，`config.py` 和 `sites.py` 解析配置与站点目录。还包含课程/任务类型、日志、DeepSeek 调用、用量和密钥，以及 `updater.py` 发布更新功能 |
| `browser/` | `edge_manager.py` 启动独立 Edge 或连接内置 WebView2。 `site_adapter.py` 封装网站请求和任务入口。 `article_page.py` 识别图文正文与附件。 `manual_typing.py` 锁定原输入元素。 `agent_browser.py`、`assessment_*.py` 和 `open_work.py` 读取题页、核对写入和处理开放型作业 |
| `task/`、`handler/` | 前者筛选、扫描并串行调度学习任务，另有答题待办扫描。后者按类型处理视频、原生倍速、图文与 PPT |
| `recovery/` | `watchdog.py` 管理工作进程、心跳、退出与限频重启 |
| `config/` | 默认配置 `config.yaml` 随源码与安装包分发。运行时生成的 `site.json` 独立保存站点选择 |
| `tests/` | 单元测试、浏览器与界面回归、`mock_site.py` 本地 HTTP 测试站 |
| `scripts/`、`installer/` | 许可证收集、Inno Setup 安装清单与中文语言资源。构建入口位于根目录的 `build.ps1` 和 `build-installer.ps1` |
| `docs/`、`third_party_licenses/` | 使用及维护说明、虚构数据演示图、许可证。根目录的 `VERSION.txt`、`CHANGELOG.md` 和 `VALIDATION.md` 记录版本、变更及验收范围 |

## 模块协作

- **桌面与学习浏览器。** 主窗口加载本地 HTML，只通过 `snapshot()` 和 `action(name, payload)` 与前端交互。默认模式由 `EmbeddedBrowser` 创建站点专用 WebView2。学习浏览器是独立原生视口，页面切换、窗口尺寸、弹层或答题侧栏变化时由工作台同步其位置与可见性。经典模式使用独立 Edge。
- **状态与任务。** GUI 将用户操作意图写入 SQLite。 `Watchdog` 监控工作进程心跳，`worker.py` 用 `EdgeManager` 连上浏览器，创建 `SiteAdapter` 和 `Workflow`。工作进程核对当前账号与选课范围，按需扫描后串行执行。页面采样与服务器查询分开调度，暂停无需等待整轮慢请求。处理器最终通过适配器取得完成证据。
- **切站、暂停与恢复。** 桥接动作通过锁检查账号、所选范围和正在进行的操作。快照在读取事务中收集状态，再按字段输出。切站或关闭由后台等待旧工作进程停止，释放旧浏览器后才打开新站。登录恢复按同一账号继续。等待暂停或关闭时，前端应保留真实的处理中状态。
- **答题。** `AssessmentPanel` 和 `BrowserAgentTools` 通过本机 CDP 连接当前学习 WebView2。普通聊天按用户授权读取网页，明确启动后才开放写入工具。题页填答与复核依据任务和题目标识，逐题回执区分页内保存与交卷状态。普通题页写入后等待用户交卷，开放型作业通过 `open_work.py` 处理逐轮对话。
- **指定框打字。** `TypingCommands` 在 Playwright 所在的 asyncio 循环消费命令。每个工作进程有独立的内存队列和代次标识。快照和 SQLite 只接收输入目标摘要、阶段和计数。引擎仅向已确认的原始元素输出，追踪焦点、导航和元素失效。失焦暂停，目标失效后释放锁定。暂停和停止等待在途字符请求结束；输出以字符和文本输入事件追加。保持原框不变时可继续下一段。
- **更新。** `core/updater.py` 检查 GitHub 正式版、校验安装包并在用户选择后启动 Inno Setup。下载可在后台进行，安装须等学习与打字都停止。[更新维护约定](UPDATES.md)

## 运行数据

根目录以 `core.config.app_root()` 为准。源码模式用源码根，冻结模式用 exe 所在目录。主站使用这个根目录，其他站点在 `sites/<站点键>/` 中各有一套工作目录。站点键基于主机名，非默认端口按需加入键名。

| 位置 | 内容 |
|---|---|
| `config/config.yaml`、`config/site.json` | 全局配置、当前站点与历史 |
| `data/state.sqlite3` | 当前站点的账号标识、课程选择、任务、运行意图、尝试次数、完成证据和事件。基础 `data/` 还保存 `instance.lock`，同一根目录只能运行一个实例 |
| `webview2_profile/`、`edge_profile/` | 当前站点内置 WebView2 和独立 Edge 的持久会话。主站独立 Edge 路径可用 `profile_dir` 配置 |
| `logs/` | 当前站点轮转日志，工作进程默认写 `worker.jsonl` |
| `data/assessment_api_key.dpapi` | 安装或源码根目录下的 DeepSeek API Key，由当前 Windows 用户的 DPAPI 加密，跨站点共用 |
| 系统临时目录 | 演示数据库及更新包下载暂存。模拟打字正文仅在窗口和当次工作进程的内存中传递 |

提交源码和打包时，仅加入默认配置、审核过的演示图和源码资源。发布包需排除站点配置、浏览器会话、数据库、日志、密钥、实验目录与缓存。 `.gitignore` 无法移除已经进入版本历史的运行数据。

## 测试与适配

全量测试通过 `python -m pytest -q tests` 执行。需要能启动 Edge 和 GUI 的 Windows 会话。本地模拟站与演示模式只使用虚构的课程、账号和页面。可按改动选择回归入口。

| 改动 | 回归入口与核对内容 |
|---|---|
| 课程、任务及登录 | `test_course_selection.py`、`test_task_selection.py`、`test_workflow.py`、`test_login_gate.py`。复查范围变更、部分扫描失败、暂停继续和换账号 |
| 视频、图文、PPT | `test_video_speed.py`、`test_article.py`、`test_slides.py`、`test_task_entry_identity.py`。核对任务标识与服务器进度，保留未知和待确认状态。播放器速度读取原生菜单与实际 `playbackRate` |
| 答题、打字 | `test_assessment.py`、`test_assessment_review_frontend.py`、`test_agent_execution.py`、`test_typing_end_to_end.py`。关注任务标识、逐题回读、同一原始输入框、焦点及页面切换 |
| 前端和窗口 | `test_web_frontend.py`、`test_course_cards_frontend.py`、`test_course_reminders_frontend.py`、`test_task_overview_ring.py`、`test_window_frame.py`。Windows 桌面实测拖动、双击、八方向缩放、多屏最大化、安全退出和透明背景回退 |
| 软件更新 | `test_updater.py`、`test_update_frontend.py`。安装版验收需另测下载校验、保留配置及覆盖安装 |

历史性能数据单列在验证记录中。添加新站点字段或选择器前，先核对对应页面和请求，并为未知进度和结构变体补齐回归用例。测试夹具使用脱敏结构或虚构数据。[接口适配说明](../ADAPTER_NOTES.md) · [验证范围](../VALIDATION.md)

## Windows 构建与发布

创建上述 `.venv` 后，在源码根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
powershell -ExecutionPolicy Bypass -File .\build-installer.ps1
```

1. `build.ps1` 安装开发依赖、运行全量测试，再用 PyInstaller 生成 `dist/RainClassroomBot/`。测试或构建失败会停止。便携版包含 `RainClassroomBot.exe`、`_internal/`、默认配置、帮助文档和许可证，分发时须保留整个目录。
2. PyInstaller 收集 Playwright、pywebview、pythonnet、clr_loader 和 clr，随程序打包 `gui/web`、`gui/assets` 并写入 exe 图标。检查 `_internal/gui/web/` 内的 `app.css` 和 `workspace.css`。系统需要可用的 Edge 与 WebView2 Runtime。
3. `build-installer.ps1` 需要 Inno Setup 6.7 或更新版。可用 `-Compiler` 指定 `ISCC.exe`。安装包版本由构建目录中的 `VERSION.txt` 决定，默认输出到 `dist/installer/`，同时生成安装包 `.sha256` 和 `SHA256SUMS-X.Y.Z.txt`。安装文件使用允许清单，升级须保留稳定 `AppId` 与用户数据。
4. 发布前核对版本、更新记录、测试结果和依赖许可，用最终冻结程序检查登录入口，再以独立目录验证安装、启动与卸载。源码归档检查运行数据排除项，安装包与源码包重新计算 SHA-256，校验 GitHub Release 的附件名和上传后的哈希。

[安装器说明](INSTALLER.md) · [软件内更新所需附件](UPDATES.md) · [第三方组件说明](../THIRD_PARTY_NOTICES.md)
