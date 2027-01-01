# SpeakThread 第三方组件与模型许可说明（THIRD_PARTY_NOTICES）

> 本文件随 v0.7.12 首次整理，用于说明 SpeakThread 依赖/分发的第三方软件与模型权重的许可归属。
> SpeakThread 自身以评估版授权提供（见 `LICENSE`），**不改变、不替代**下列组件各自的许可条款。
> 具体条款以各组件仓库的 LICENSE 与发布的包元数据为准；对外正式发布前请逐条复核。

## 一、安装脚本自动下载 / 随包分发的运行组件

| 组件 | 用途 | 许可 | 来源 |
|---|---|---|---|
| Python 3.13（Windows embeddable） | 便携运行时 | PSF License Agreement | python.org |
| pip / get-pip.py | 包管理 | MIT | pypa.io |
| llama.cpp（`llama-server.exe`，release b8832，CUDA/CPU 包） | 本地 LLM 推理 | MIT | github.com/ggml-org/llama.cpp |
| faster-whisper | 本地语音识别（STT） | MIT | github.com/SYSTRAN/faster-whisper |
| CTranslate2 | faster-whisper 推理后端 | MIT | github.com/OpenNMT/CTranslate2 |
| PyAV（av）及其随附 FFmpeg 库 | 音频解码 | BSD-3-Clause（PyAV）；FFmpeg 为 LGPL/GPL（取决于构建） | github.com/PyAV-Org/PyAV |
| onnxruntime | Piper TTS 推理 | MIT | github.com/microsoft/onnxruntime |
| piper-tts | 本地语音合成（TTS） | MIT | github.com/rhasspy/piper |
| huggingface_hub / tokenizers / transformers 相关 | 模型下载与分词 | Apache-2.0 | github.com/huggingface |
| numpy / pillow / protobuf / flatbuffers / PyYAML 等 | 依赖库 | BSD-3 / MIT-CMU / BSD-3 / Apache-2.0 / MIT | 各项目仓库 |
| NVIDIA CUDA wheels（cublas / cudnn / cuda-nvrtc，仅 NVIDIA 显卡机器安装） | GPU 加速 | NVIDIA 最终用户许可协议（NVIDIA EULA） | pypi.org（nvidia-*） |

## 二、模型权重（需用户在应用内或手动下载，不随源码分发）

| 模型 | 用途 | 许可 | 来源 |
|---|---|---|---|
| Qwen2.5-3B-Instruct / Qwen2.5-7B-Instruct（GGUF 量化版） | 本地对话 / 纠错 / 翻译 | Apache-2.0（原模型）；GGUF 量化版由各发布者按原许可再分发 | huggingface.co/Qwen |
| Llama 3.1-8B-Instruct（GGUF） | 本地对话 | Llama 3.1 Community License Agreement（非开源许可，有商用/再分发条款） | huggingface.co/bartowski / Meta |
| Whisper Tiny / Small / Large V3 Turbo（faster-whisper 转换版，Systran/*） | 语音识别 | MIT（OpenAI Whisper 权重） | huggingface.co/Systran |
| Piper 中文/英文音色（en_US-lessac-medium、en_US-amy-medium、en_GB-alan-medium） | 语音合成 | Piper voices 仓库逐音色标注（常见为 CC BY 4.0 / Public Domain / CC0；部分为研究许可） | huggingface.co/rhasspy/piper-voices |

**注意**：
1. 各模型权重由用户在本机下载，SpeakThread 不分发模型文件。
2. 若未来以安装包/镜像形式**预置**模型，须逐模型核对再分发条款（尤其 Llama 3.1 的社区许可与 Piper 个别音色的研究许可）。
3. 对外发布时，界面「关于 / 第三方许可」应能看到本文件内容（v0.7.12 以仓库文件形式提供）。

## 三、开发 / 测试依赖（不随运行时安装）

| 组件 | 许可 |
|---|---|
| pytest | MIT |
| pytest-timeout | MIT |
| Node.js（仅开发者本机/门禁脚本 `node --test` 使用，运行时不需要） | MIT |

## 四、题库与数据内容

`data/courses.json`、`data/vocab.json`、`data/listening.json`、`data/daily_sentences.json`、
`data/glossary.json`、`data/weakness_rules.json` 为 SpeakThread 项目自编内容，版权归作者所有，
随源码以评估版授权提供（见 `LICENSE`）。如后续引入第三方语料，须在此处补充来源与许可。

| 数据 | 用途 | 许可 | 来源 |
|---|---|---|---|
| 离线词典数据 `data/dict/en_zh.mini.json.gz`（v0.7.16 起，查词内置词典） | 点词查词释义 | MIT License | ECDICT © skywind3000 — github.com/skywind3000/ECDICT（裁剪/质检脚本 `tools/build_offline_dict.py`，版权声明见 `data/dict/README.md` 与 `data/dict/LICENSE-ECDICT.txt`） |
