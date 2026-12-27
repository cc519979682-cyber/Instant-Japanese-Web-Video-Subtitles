# Attribution and distribution

MimiCue 2.0 is an independently maintained derivative of [Preygle/realtime-subtitles v1.1.0](https://github.com/Preygle/realtime-subtitles/tree/v1.1.0). The MIT notice, including the original copyright, is in [LICENSE](LICENSE). The extension, service, timing code and the short synthesized speech fixture originate in that project. The Windows distribution contains the modified local service, new Japanese pipeline, Chinese user interface, model manager and installer.

## Included in the source tree

- [OpenCC v1.4.2](https://github.com/BYVoid/OpenCC/tree/ver.1.4.2) supplied the unmodified TSCharacters and TSPhrases tables. See the adjacent Apache 2.0 license and SOURCE.txt in src/rtsubs/translate/opencc.
- The reading subset src/rtsubs/assets/yomi.json is derived from JMdict and KANJIDIC2, maintained by the Electronic Dictionary Research and Development Group. This data file remains under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). See [source, modifications and checksums](LICENSES/yomi.txt).
- We studied the streaming approaches of [WhisperLiveKit](https://github.com/QuentinFuxa/WhisperLiveKit), [hayamimi](https://github.com/oboroge0/hayamimi) and [LiveCaption_Global](https://github.com/begin0808/LiveCaption_Global). These applications are not required at runtime.

## In the Windows package

- [llama.cpp b12818](https://github.com/ggml-org/llama.cpp/releases/tag/b12818), MIT. LLVM OpenMP terms are included in the engine folder.
- [speech.cpp v0.20.3](https://github.com/nyosegawa/speech.cpp/releases/tag/v0.20.3), MIT.
- [Silero VAD](https://github.com/snakers4/silero-vad), MIT.
- Python, Tcl/Tk, ONNX Runtime, sherpa-onnx, NumPy, python-soxr and supporting libraries. Notices are copied from the build environment into LICENSES. The python-soxr package uses the shared SoX Resampler library under LGPL 2.1 or later. See [python-soxr](https://github.com/dofuuz/python-soxr) and [libsoxr](https://sourceforge.net/projects/soxr/).
- The bootloader uses [PyInstaller](https://pyinstaller.org/en/stable/license.html) with its distribution exception. The installer uses [NSIS](https://nsis.sourceforge.io/License).

## Obtained separately during first setup

The following weights and media tools are downloaded from their publishers or a model mirror and verified locally. They are not part of the source repository or the Windows installer. Their own terms apply. Pinned filenames, sizes, hashes and URLs are in src/rtsubs/assets/catalog.json.

| Component | Purpose |
|---|---|
| [ReazonSpeech K2 v2](https://huggingface.co/reazon-research/reazonspeech-k2-v2) | Japanese ASR and short drafts |
| [Haas-ja v1.0](https://huggingface.co/third-intelligence/Haas-ja-v1.0) · [GGUF by sakasegawa](https://huggingface.co/sakasegawa/Haas-ja-v1.0-GGUF) | Japanese recognition on Standard and Pro |
| [Hy-MT2 1.8B](https://huggingface.co/tencent/Hy-MT2-1.8B-GGUF) · [Hy-MT3 7B](https://huggingface.co/tencent/Hy-MT3-7B-GGUF) | Local translation |
| [Confucius4-R2T2](https://huggingface.co/netease-youdao/Confucius4-R2T2-GGUF) | Optional multilingual ASR |
| [FFmpeg by Gyan](https://github.com/GyanD/codexffmpeg/releases/tag/9.1) | Audio decoding |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12) · [Deno](https://github.com/denoland/deno/releases/tag/v2.9.10) | Supported public video pages |

The source code license does not relicense separately identified software, datasets or model weights.
