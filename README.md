# 喵黑白手作性能测试工具箱

Windows x64 · v1.0.1 · Android / iOS · 本地报告

[下载 Windows EXE](https://github.com/ytcjjp/xingnenggongju/raw/refs/heads/main/喵黑白手作性能测试工具箱.exe)　[查看验证记录](VERIFICATION.md)

把 EXE 放在可写文件夹，双击运行。无需在电脑上另装 Python，无需安装手机端配套 App。首次体验可点击“体验演示模式”，等待约 15 秒，添加一次场景标记，结束测试后点击“查看报告”。演示使用模拟数据，工具不会在真机采集失败时切换到演示数据。

## 连接手机

**Android**

v1.0.1 优先复用电脑上已有的 5037 和 5038 端口 ADB 服务。选定的手机在应用获取、截图、采样和恢复后继续沿用同一端口。使用投屏软件时无需先断开投屏。

微信小程序显示在前台时，点击“刷新列表”。如检测到 AppBrandUI 数字编号，会优先选中对应的小程序子进程。CPU 和 PSS 取该进程，帧时间取对应的 SurfaceView。小程序未提供独立图层时帧率留空。

1. 电脑需要 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools?hl=zh-cn)。已有 ADB 可直接使用。若工具没找到，把解压后的整个 `platform-tools` 文件夹放到 EXE 旁，或通过环境变量 `ADB_PATH` 指向 adb.exe。在“使用指南”查看检测到的路径。
2. 手机打开开发者选项和 USB 调试，用数据线连接，解锁并授权。Windows 无法识别时请检查厂商驱动。
3. 在手机前台打开待测应用。选择 Android，点击“扫描设备”，核对机型和包名。前台识别失败时可手动输入包名。不需要 root。

**iPhone / iPad**

1. 安装 [Apple Devices](https://apps.microsoft.com/detail/9np83lwlpz9k) 或带 Apple Mobile Device Service 的 iTunes。手机用 USB 连接并信任此电脑。iOS 16 起需要开启开发者模式。
2. 选择 iOS，点击“扫描设备”。需要挂载开发者镜像时点击“准备 iOS 开发者镜像”并确认。该操作可能下载镜像并向 Apple 发起设备个性化签名请求。系统版本、镜像与签名服务都会影响可用性。
3. iOS 17.4 及以上通过内置用户态 USB 隧道访问开发者服务。17.0–17.3 需另装 pymobiledevice3，并在管理员终端运行 `pymobiledevice3 remote tunneld`。较旧的 iOS 需要匹配的开发者镜像。详见 [隧道说明](https://github.com/doronz88/pymobiledevice3/blob/master/docs/guides/ios17-tunnels.md)。
4. 先在手机上打开待测应用并保持前台，再选择应用或输入 Bundle ID。应用退出后需重新开始采集。

桌面窗口依赖 [Microsoft Edge WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。默认启动时不扫描手机。若 EXE 旁有本地配置文件 `android-device.local.json`，工具只查询其中指定的序列号。设置 `auto_connect` 为 true 时启动即连接该设备，关闭程序并移走此文件即可恢复全部设备列表。一次选择一台设备、一个应用。

## 采集与复盘

- 设置名称、目标帧率、采样间隔和结束时长。间隔可选 1、2、5 秒，测试可手动结束或定时结束。高刷新率游戏建议选 1 秒。目标帧率用于分析，不会改变手机帧率。
- 采集中点击任一指标查看趋势。悬停读取样本，可按最近 30 秒至 10 分钟切换。场景切换时点击“标记”，也可手动截取手机画面。暂停期间不计时，恢复时重新预热。
- 结束后可筛选报告的时间区间，按场景重算统计，定位低帧、卡顿前后及截图。可直接打印或保存为 PDF。在“本地报告”勾选两份测试做对比。比较时请统一机型、场景、时长和目标帧率。
- 点击“报告目录”打开本机文件夹。默认位置为 EXE 同目录下的 `本地报告`，不可写时回退到 `%LOCALAPPDATA%\喵黑白手作性能测试工具箱\本地报告`。每次测试创建独立子目录。意外中断后可从“本地报告”恢复已落盘的采样。
- `report.html` 是可独立打开的离线报告。另有 `samples.csv`、`events.csv`、有逐帧数据时的 `frames.csv`、原始记录 `capture.jsonl`、元数据 `session.json` 和手动保存的 PNG。
- 报告和截图不上传到服务器或源码仓库。HTML 内嵌了截图，分享前请检查设备名、应用标识、场景文本及画面内容。

## 指标口径

| 指标 | Android | iOS |
| --- | --- | --- |
| FPS | 优先使用目标图层 SurfaceFlinger 显示时间，回退到 gfxinfo 的 HWUI 完帧 | Graphics 整屏帧率，需保持应用在前台 |
| 帧间隔、卡顿、严重卡顿 | 按观察到的连续帧统计，记录可用的逐帧间隔 | 缺少逐帧时间，留空 |
| CPU | 主进程占全机容量及整机负载，受限时尝试 cpuinfo | DVT 主进程和整机负载，需返回核数与有效计数 |
| 应用内存 | 主进程 PSS，MiB | 主进程物理占用 physFootprint，MiB |
| 网络上下行 | 识别到的整机网络接口合计，KiB/s | 主进程收发速率，KiB/s |
| GPU、电量、电池温度、功率 | 依设备和权限读取整机数据 | 依系统服务返回整机数据 |

“—”代表没有有效数据。平均值只计算有效样本。低帧样本指 FPS 低于目标值的 90%。P95 为有效帧间隔的第 95 百分位数。卡顿要求帧间隔同时超过前 3 帧均值的 2 倍和 83.33 ms，严重卡顿要求同时超过 2 倍和 125 ms，计入卡顿总数。功率仅在明确满足放电条件时估算，USB 供电时常为空。

部分 Android 游戏使用独立图层，gfxinfo 可能只反映界面。帧缓冲区被覆盖时仅统计可见帧，详见样本备注。设备响应速度会影响实际采样间隔。两端的 FPS、内存和网络口径有差异，跨平台差值仅供参考。

## 构建和验证

Windows x64 安装 Python 3.13 和 py 启动器，在仓库根目录用 PowerShell 运行 `.\build.ps1`。脚本安装锁定依赖，执行离线单测，打包单文件 EXE 并运行 `--self-test` 和 `--ui-test`。单独使用 `.\build.ps1 -Preview` 将预览包输出到 `.build\preview`。验证不会访问手机或模拟器。

本版已完成离线验证，并在一台 Android 设备上验证了指定端口的连接和小程序取样。其他机型兼容性、采样开销和指标精度待进一步验证。当前覆盖常用的实时性能采集与本地报告，尚不包含引擎插桩、自动启动耗时、调用栈分析、录屏和多设备并行采集。

## 开源依赖

本项目按 [GPL-3.0-or-later](LICENSE) 发布。主要组件包括 [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)、[pywebview](https://github.com/r0x0r/pywebview)、[Pillow](https://github.com/python-pillow/Pillow) 和 [PyInstaller](https://github.com/pyinstaller/pyinstaller)。依赖版本见 [requirements-lock.txt](requirements-lock.txt)。Windows 隧道依赖携带的 Wintun 二进制保留原许可，见 [Wintun 许可](WINTUN-LICENSE.txt)。Android SDK 和 Apple 设备驱动需单独安装。
