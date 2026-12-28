# MimiCue · Instant Japanese Web Video Subtitles

Watch Japanese web videos with Simplified Chinese subtitles overlaid on the player. MimiCue runs speech recognition and translation locally on Windows. No cloud translation key is required.

**[Download v2.0.2 for Windows x64](https://github.com/cc519979682-cyber/Instant-Japanese-Web-Video-Subtitles/releases/download/v2.0.2/MimiCue-2.0.2-Setup-x64.exe)** · [Releases and checksums](https://github.com/cc519979682-cyber/Instant-Japanese-Web-Video-Subtitles/releases/tag/v2.0.2) · [中文说明](../README.md)

![Chromium playing a local Japanese test clip with subtitles generated on the PC](playback.png)

## Changes in 2.0.2

Live captions, pre-read subtitles and replays now use one fixed starting point by default. New words extend to the right. A rewrite of a partial line may wait up to 140 ms to reduce flicker. Confirmed corrections take effect immediately.

The media decoder retains more detail in quiet audio. Browser capture also handles stereo channels that would nearly cancel each other out. Model downloads and browser permissions are unchanged.

On 480 held-out Japanese clips attenuated by 40–56 dB, Japanese character error rate fell from **8.48% to 7.07%**. On the original audio it went from 6.89% to 6.77%. A separate 256-clip regression set showed a small increase in errors on unmodified audio. These results cover Japanese transcription only. [Test conditions and results](TESTING.md)

**Upgrading from 2.0.0 or 2.0.1**　Close the control panel and tabs using subtitles, then install into the same folder. Reload MimiCue in `chrome://extensions/` or `edge://extensions/` and reopen the video. Verified models are reused. Version 2.0.2 keeps a separate subtitle cache, so the first replay may require fresh transcription.

## Getting started

1. Run the unsigned installer from the release page. Choose a dedicated writable folder with about 10 GB free and click **一键安装**. The Windows UI is in Chinese.
2. Wait for **模型已就绪**. The app selects a profile based on available Vulkan VRAM. The first run needs about 1.48–5.92 GB of downloads. Verified files from a compatible installation can be reused.
3. Click **打开 Chrome** or **打开 Edge** in the app to copy the extension path. Open `chrome://extensions/` or `edge://extensions/`, turn on Developer mode, choose **Load unpacked**, and paste the path. This step requires manual confirmation in each browser.
4. Enable **听幕 MimiCue**, disable any older subtitle extension, reload the video page, and play. Chrome 116+ or an equivalent Edge version is required.

## Watching a video

The default display mode keeps the first character in place as a phrase grows to the right. You can also show confirmed sentences only or center live text. Change the font size from 16 to 56 pixels. When you seek, the new position takes priority over older requests.

MimiCue tries to pre-read playable media and can switch to browser audio on supported pages. Click **极速听译** to capture audio from the current tab when available. DRM, site permissions, and some embedded players may prevent capture. Only process content you have permission to transcribe.

Light uses ReazonSpeech K2 and Hy-MT2 1.8B. Balanced adds Haas-ja. Pro uses Haas-ja, K2 and Hy-MT3 7B. Multilingual recognition is optional. The media source and download hosts require network access. Local transcripts can be cached in the installation's data folder. Uninstalling the app preserves this data.

[Measurements and limitations](TESTING.md) · [Privacy](PRIVACY.md) · [Build instructions](BUILD.md) · [Credits and licenses](../THIRD_PARTY.md)

MimiCue is independently maintained and derived from [Preygle/realtime-subtitles](https://github.com/Preygle/realtime-subtitles). See the [MIT license](../LICENSE) and separate third-party terms.
