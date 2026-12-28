# 在 Windows x64 构建听幕

## 从源码打包

使用带 Tcl/Tk 的 64 位 CPython 3.10、Git、Node.js 和 Windows 自带的 tar。正式构建使用 Python 3.10.11。建议在干净的虚拟环境中安装锁定依赖。

完整媒体测试还需要 PATH 中有 ffmpeg.exe。可将已安装的听幕目录下的 `data\runtime\ffmpeg` 临时加入当前终端的 PATH。缺少 FFmpeg 时，相关媒体测试会跳过。v2.0.0 标签中的一项测试在 FFmpeg 9.1 生成 16 kHz AAC 样片时可能卡住，2.0.1 已修复该测试。复测 2.0.0 标签时可用 FFmpeg 8.1.1。播放器实际使用的是音频解码。

```powershell
git clone https://github.com/cc519979682-cyber/Instant-Japanese-Web-Video-Subtitles.git
Set-Location Instant-Japanese-Web-Video-Subtitles
git switch --detach v2.0.2
py -3.10 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.lock
& $py packaging\build.py --only engine
& $py -m pytest -q
node tests/test_screen.cjs
node tests/test_pcm.cjs
& $py packaging\build.py
```

可将环境变量 MAKENSIS 指向支持 Unicode 的 makensis.exe。否则构建器会查找系统 NSIS 或下载固定版本，验证 SHA-512 后用 tar 解压到 build。离线构建可以预先把通过校验的文件按 [bundle.json](../packaging/bundle.json) 的 name 放进 build\downloads。

输出包括 `dist\MimiCue` 和 `dist\MimiCue-2.0.2-Setup-x64.exe`。重新构建会覆盖 dist\MimiCue，请勿在该目录存放自己的模型、配置或其他文件。安装包文件清单在构建时生成。

## 运行源码

```powershell
$env:PYTHONPATH = "$PWD\src"
& $py -m rtsubs
& $py -m rtsubs --status
```

源码默认读写 .local，可用 MIMICUE_HOME 指定隔离的测试目录。冻结版使用安装目录下的 data。源码版和安装版共用同一听幕扩展 ID。注册开发版本会改变当前用户的听幕连接，推荐在测试账户内操作。

## 浏览器像素测试

Playwright 与打包环境分开安装。该测试注入字幕事件到真实渲染代码，测量首字与前后两帧共有前缀中每个字的坐标，不需要访问视频网站。输出的 `positions.json` 中，`handoff` 记录预读、确认、跳转和实时听译切换时的最大位移。

```powershell
py -3.10 -m venv .browser-test
$browser = ".\.browser-test\Scripts\python.exe"
& $browser -m pip install playwright
& $browser -m playwright install chromium
& $browser tests\layout_browser.py --screens build\layout
```

## 无界面部署

安装包的 /S 参数只安装程序并注册当前用户的本机消息主机，不会自动下载模型。用 /D= 指定独立空文件夹时需将它排在最后。程序安装成功后，用下面的选项配置 MimiCue.exe。浏览器仍需用户确认加载扩展。

| 参数 | 用途 |
|---|---|
| --prepare auto | 自动推荐，准备并启用模型 |
| --prepare lite、--prepare standard、--prepare pro | 指定轻量、均衡或精听 |
| --cpu | 强制使用 CPU |
| --multilingual | 安装多语言原声识别包 |
| --source 文件夹 | 优先导入本机文件，缺少的继续下载 |
| --no-reuse | 不查找旧版模型 |
| --status | 退出码 0 表示配置和文件就绪，3 表示尚未就绪 |
| --start、--stop | 预加载或结束服务，停止前请关闭控制台 |

窗口版不会向命令行打印敏感连接信息。检查实际字幕时请播放不带字幕、允许转写的自有样片。退出码只用于检查准备状态。
