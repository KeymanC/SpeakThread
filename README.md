# SpeakThread 

> 完全本地运行的 AI 英语口语练习工具：语音对话、语法纠错、听读练习、情景课程、词汇卡与复习都在本机完成，不依赖云端 API。
>
> 当前版本：**0.7.18**（版本唯一来源：`version.py`）

---

## 功能一览

- **AI 聊天**：TTS 示范朗读 → 录音跟读 → 本地 Whisper 转写 → 逐词打分；支持中文字幕、0.5× 慢速重播。
- **语法纠错**：规则命中直接给出修正与对照；LLM 给出的改法先经二段核验，再以「🤔 AI 建议」呈现，需要点「👍 采纳 / 改一下再记」才计入复盘与错题本，也支持忽略或反馈「这条不对」。
- **对话草稿**：未结束的对话自动保存在本机浏览器草稿中（按用户隔离，保留 7 天），刷新或重新打开可恢复。
- **查词与词汇卡**：内置 929 个词条（词与短语）词库 + 165 条场景短语（如 `for here` 直接出卡）；模型查词有结果校验、超时预算与负缓存，不会无限等待。
- **听读练习**：分类/难度筛选、听写逐词判分、可重写重答；跟读计 `listen_rounds`，听写计 `dictation_rounds`。
- **情景课程**：19 门课程，支持分类与搜索，课程结束后生成小结。
- **今日重点 / 复习**：按弱点画像推荐练习，支持按错题类目开练、到期复习、只看未掌握听读、推荐课程直达；词汇按 SM-2 简化间隔复习。
- **会话复盘**：结束后生成事实摘要与 AI 建议（经过防编造校验）。
- **多用户隔离**：每个用户独立数据与备份，本机无密码保护。
- **模型管理**：应用内模型库下载、断点续传、SHA-256 校验、后台任务、模型热切换与回滚。
- **后台页与安全护栏**：运行状态、日志、切换事件；Host/Origin 校验、静态访问白名单、路径穿越拦截。

<img src='imgs/001.png'/>

---

## v0.7.18 更新内容（全面找 bug 修复轮）

- 修复：后端异常请求处理、语法纠错与查词误判、语音缓存与模型校验、前端草稿 / 弹窗 / 统计等多处缺陷，并统一了学习时长上报口径。

---

## v0.7.17 更新内容（信任修复包）

- 修复：跟读评分口径统一（满分 100.0、时钟 `7:30`/`8.30` 识别，数字读对不再误判低分）；练习计时改用服务端时钟（分钟与秒同源上报）。
- 修复：语法纠错新增「现在完成时 + 确定过去时间」护栏——`last year`/`yesterday` 等冲突时优先建议一般过去时，AI 建议不得把 `yesterday` 改成 `today` 这类替换时间事实的「改对」方式。
- 修复：查词精确形优先（`relieved` 先命中形容词义项不再先出 `relieve`）、卡片标注原形词、补充 `go off`/`make up` 等常用短语义项。
- 改进：设置/关于页数据路径统一显示稳定用户 UID（昵称只作标签），新增「复制数据路径」按钮；用户运行数据移出版本库（本机文件不受影响）。

---

## v0.7.16 更新内容

- 修复：跑测试会误删语音识别模型、小测成绩接口未登录可读写；跟读评分对金额、时间、电话号码误判；查词改为内置离线词典（命中率与词性更准），语法纠错补齐 8 类高频错误并提示 “没把握”。
- 改进：重写 216 道模板小测题；对话更贴场景并主动追问；修复查词按钮挤压、听读空卡、首页四步卡占满首屏等问题。

---

## 快速开始

### 系统要求

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows x64（`env\setup.ps1` 会强制检查） |
| 磁盘空间 | 首次安装 + 常用模型约 **4.5～7 GB** |
| 内存 | 建议 8 GB 及以上（运行 Qwen2.5-3B 时） |
| 显卡 | 可选。NVIDIA 显卡（算力 ≥ 5.0）自动启用 CUDA；无独显也能用 CPU |
| 网络 | 首次启动需要联网下载运行库、依赖和 llama.cpp；之后可完全离线运行 |
| 预装软件 | 不需要预先安装 Python、pip 或 CUDA Toolkit |

### 首次启动步骤

1. 把整个 `SpeakThread` 文件夹复制到新电脑的任意路径（路径带空格也可以，建议避免只读目录）。
2. 双击 **`start.bat`**。首次运行会自动执行 `env\setup.ps1`：
   - 下载便携 Python 3.13.7 并安装 pip；
   - 安装 `env\requirements.lock.txt` 中的基础依赖；
   - 检测到合适的 NVIDIA 显卡时，额外安装 `env\requirements.cuda.lock.txt` 里的 CUDA wheels；
   - 下载 llama.cpp `b8832`（按显卡选择 CUDA 13.1 / CUDA 12.4，否则 CPU 版）；
   - 写入环境快照 `runtime\env_state.json`。
3. 安装完成后会自动打开浏览器：`http://127.0.0.1:8766/index.html`。首次进入会创建默认本地用户，选择或新建用户即可开始使用。
4. 打开 **设置 → 模型库** 下载模型：
   - 对话模型（LLM）：推荐 **Qwen2.5-3B-Instruct GGUF**（约 2.0 GB）；
   - 语音识别（STT）：推荐 **Whisper Small**（约 486 MB）；
   - 语音合成（TTS）：默认 **en_US-lessac-medium**（约 63 MB）。
5. 退出时双击 **`stop.bat`**，结束后端和 llama-server 进程。

> 首次安装脚本**只安装运行环境，不下载模型**。未安装 LLM 时应用仍可启动，但聊天使用演示回复；未安装 Whisper 时所有跟读打分入口会隐藏，麦克风区域会提示去模型库下载。

---

## 首次启动会发生什么

`start.bat` 的逻辑：

1. 如果 `runtime\python\python.exe` 不存在，调用 `env\setup.ps1` 自动安装环境；安装失败会停在这里并报错，不会继续启动。
2. 修正 `runtime\python\python313._pth`，启用 `import site`。
3. 清理占用 8766 / 8080 端口的旧进程。
4. 调用 `tools\model_launcher.py` 拉起 llama-server（端口 8080）；没有可用模型时跳过并提示。
5. 在后台启动 Python 后端（端口 8766），日志写入 `backend\server.out.log`。
6. 等待 `/api/health` 就绪，然后打开浏览器。

`env\setup.ps1` 是幂等的：环境健康时重复运行只做快速检查。安装日志位于 `runtime\pi_install.log`、`runtime\llamacpp_install.log`，环境状态位于 `runtime\env_state.json`。

如果 `runtime` 已存在但缺少 llama.cpp 或依赖，`start.bat` 不会自动重跑安装，可以手动执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File env\setup.ps1
```

llama.cpp 下载失败时，可先设置镜像前缀再重跑：

```powershell
$env:LLAMACPP_MIRRORS = "https://你的镜像前缀/"
powershell -NoProfile -ExecutionPolicy Bypass -File env\setup.ps1
```

---

## 安装模型（重点）

推荐全部通过应用内 **设置 → 📦 模型库** 下载。模型库支持断点续传、SHA-256 完整性校验、镜像失败自动回源，以及后台下载（刷新页面不中断）；下载完成后点击「▶ 立即启用」即可热切换 llama-server 模型。

### 对话模型（LLM，GGUF）

| 模型库 ID | 模型 | 大小 | 说明 |
|---|---|---|---|
| `qwen2.5-3b-gguf` | Qwen2.5-3B-Instruct GGUF | 约 2.0 GB（Q4_K_M） | 入门推荐，CPU 也能运行 |
| `qwen2.5-7b-gguf` | Qwen2.5-7B-Instruct GGUF | 约 3.0 GB（Q2_K） | 效果更强；官方仓库为单文件 Q2_K，量化损失较明显 |
| `llama3.1-8b-gguf` | Llama 3.1 8B GGUF | 约 4.9 GB（Q4_K_M） | 英文表达更地道，显存/内存要求更高 |

### 语音识别（STT，faster-whisper）

| 模型库 ID | 模型 | 大小 | 说明 |
|---|---|---|---|
| `whisper-tiny` | Whisper Tiny | 约 75 MB | 速度最快，精度较低 |
| `whisper-small` | Whisper Small | 约 486 MB | 默认推荐，速度与准确率平衡 |
| `whisper-large-v3-turbo` | Whisper Large V3 Turbo | 约 1.5 GB | 准确率更高，速度约快 5 倍 |

### 语音合成（TTS，Piper 音色）

| 模型库 ID | 说明 |
|---|---|
| `en_US-lessac-medium` | 美式女声，约 63 MB，默认必备 |
| `en_US-amy-medium` | 美式女声，约 63 MB，可选 |
| `en_GB-alan-medium` | 英式男声，约 63 MB，可选 |

> 模型库里的 Ollama 条目（如 `qwen2.5:3b`）只作为提示展示，应用不会驱动 Ollama；如需使用 Ollama 请自行安装并拉取模型。

也可以手动把 GGUF 放入 `models\llm\`，文件名需与清单一致（例如 `qwen2.5-3b-gguf.gguf`），重启 `start.bat` 后启动器会自动检测并拉起 llama-server。文件仍需通过完整性判定（大小、配套文件齐全）。

---

## 目录结构

当前从零开始版只包含以下带 ✓ 的内容；带 ★ 的目录和文件会在首次启动或使用过程中自动生成，初始并不存在。

```text
SpeakThread-<version>/
├── ✓ start.bat / stop.bat         一键启动（新机器自动安装环境）/ 停止全部服务
├── ✓ dev_start.ps1                开发版启动，附带接口探测报告
├── ✓ index.html                   前端单页应用入口
├── ✓ README.md  LICENSE  THIRD_PARTY_NOTICES.md  .gitignore
├── ✓ assets/                      logo.svg
├── ✓ css/                         9 个样式文件（主题 / 布局 / 卡片 / 聊天 / 设置等）
├── ✓ js/                          原生 ES Module 前端代码（core / pages / services）
├── ✓ backend/                     Python 标准库后端（HTTP API + 模型编排），无第三方依赖
│   ├── server.py                  进程入口（默认端口 8766）
│   ├── handler.py                 路由分发、鉴权、静态目录白名单
│   ├── api/                       routes_get.py / routes_post.py / routes_delete.py
│   ├── ai.py / lingo.py / store.py / users.py / weakness.py
│   ├── models.py / model_integrity.py / download_manager.py
│   ├── runtime_manager.py / model_runtime.py / env_check.py
│   └── version.py                 版本号唯一来源（APP_VERSION = "<version>"，勿写死字面量）
├── ✓ data/                        随包分发的内容题库
│   ├── courses.json               19 门情景课程
│   ├── vocab.json                 929 个词条（词与短语）
│   ├── listening.json             听读练习材料
│   ├── daily_sentences.json       每日一句
│   ├── glossary.json              165 条场景短语/术语
│   └── weakness_rules.json        12 类弱点规则
├── ✓ env/                         安装脚本与依赖清单
│   ├── setup.ps1                  7 步环境自举（幂等）
│   ├── setup_llamacpp.ps1         按 GPU 下载对应 llama.cpp 发行包
│   ├── manifest.json              下载源 / 版本 / 模型清单
│   ├── requirements.lock.txt      基础 Python 依赖锁
│   ├── requirements.cuda.lock.txt NVIDIA CUDA wheels
│   ├── requirements.dev.txt       开发/测试依赖
│   └── cuda_probe.py / cuda_setup.py / probe_pkgs.py / test_cuda_a.py
├── ✓ tests/                       回归测试（后端：runtime\python\python.exe -m pytest tests；前端：node --test tests\*.test.mjs js\core\core.test.mjs）
│   ├── fixtures/llm_replay/       LLM 离线回放样例
│   ├── fixtures/llm_replay_r5/    v0.7.12 契约回放样例（11 条）
│   ├── fixtures/llm_replay_r6/    v0.7.13 契约回放样例（4 条，FIX-R6-02）
│   ├── fixtures/quality_probe_r6/ 真机质量探针输入集（语法 56 / 查词 83 / 翻译 30）
│   ├── fixtures/quality_probe_r7/ v0.7.14 r7 语料冻结（反例 40 / 语法 49 / 查词 49 / 翻译 27 / 对抗 5）
│   ├── grammar_golden.jsonl       语法规则 golden 集（218 条）
│   └── run_llm_replay*.py / run_grammar_golden.py
├── ✓ tools/                       辅助脚本（发布门禁 / 数据校验 / 模型启动器）
│   ├── model_launcher.py          启动器调用的 llama-server 拉起逻辑
│   ├── quality_probe.py           真机质量探针（FEAT-R6-01 + FEAT-R7-01 r7 语料，需 llama-server 在跑）
│   ├── smoke_release.ps1          一键发布门禁（9 步）
│   ├── precommit.ps1              提交前综合检查
│   └── validate_content.py / verify_data.py / verify_p1p2.py / verify_round2.py 等
├── ★ runtime/                     便携 Python 3.13.7 + 依赖 + pi_install.log + env_state.json
├── ★ llama.cpp/                   cuda/ 或 cpu/ 子目录，内含 llama-server.exe
├── ★ models/                      llm/*.gguf、stt/whisper-*、tts/*.onnx
├── ★ logs/                        llama-server.log 等运行日志
├── ★ backend/server.out.log       后端标准输出日志
└── ★ data/                        运行期状态（不含题库）
    ├── users/                     用户注册表 users.json 与各用户独立数据
    ├── runtime/                   events.jsonl、model_state.json、llama.pid 等
    ├── model_config.json          当前 LLM 配置（含 previous 回滚位）
    ├── downloads.json             下载任务记录
    └── .install_id                本机安装标识
```

---

## 日常使用

| 操作 | 方法 |
|---|---|
| 启动 | 双击 `start.bat` |
| 停止 | 双击 `stop.bat`（释放 8766 / 8080 端口，日志保留） |
| 访问页面 | `http://127.0.0.1:8766/index.html` |
| 后端端口 | 8766（API + 前端静态文件） |
| LLM 端口 | 8080（llama-server，由应用统一管理，不要手动另开） |
| 查看后端日志 | `backend\server.out.log` |
| 查看 LLM 日志 | `logs\llama-server.log` |

开发启动（启动后额外探测 health / models / models/status / progress / courses / vocab / llama-server，输出 PASS / WARMING / SKIP / FAIL 报告）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File dev_start.ps1
```

---


## 开发与测试

以下命令在已执行过首次启动（`runtime\python\python.exe` 已存在）后使用：

```powershell
# 安装开发/测试依赖（pytest / pytest-timeout）
runtime\python\python.exe -m pip install -r env\requirements.dev.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

# 后端测试
runtime\python\python.exe -m pytest tests -q

# 前端逻辑测试（需要系统中可用 node，或在 tools\ 下放置便携 Node）
node --test tests/*.test.mjs js\core\core.test.mjs

# 题库与内容校验
runtime\python\python.exe tools\validate_content.py

# LLM 离线回放（不依赖模型在线）
runtime\python\python.exe tests\run_llm_replay.py
runtime\python\python.exe tests\run_llm_replay_r5.py
runtime\python\python.exe tests\run_llm_replay_r6.py

# 真机质量探针（需要后端 8766 + llama-server 8080 已加载 3B；--assert 按硬阈值判定）
runtime\python\python.exe tools\quality_probe.py --assert

# 一键发布门禁 / 提交前检查
powershell -NoProfile -ExecutionPolicy Bypass -File tools\smoke_release.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File tools\precommit.ps1
```

当前基线（v0.7.18 实测）：后端 `593 passed + 3 skipped（33 subtests）`、前端 `node --test` `150 pass` 全绿、内容真值审计 0 错 0 警、路由鉴权审计 0 漏网、版本一致性检查通过、语法 golden 全部通过；发布门禁 `tools\smoke_release.ps1` 支持 `-Quick` 快速模式，发布必须跑完整模式（含 LLM 回放、工作区干净检查、版本一致性、真机质量探针；E2E R8 在后端未启动时 WARN 跳过）。

测试隔离：`tests\conftest.py` 会把数据目录重定向到临时目录并复制题库文件，不会修改真实 `data\`。

代码约定：

- `env\manifest.json` 必须带 UTF-8 BOM；`env\setup.ps1` 显式按 UTF-8 读取（Python 侧用 `utf-8-sig`）。
- `env\setup*.ps1` 与 `*.bat` 保持 ASCII-only。
- 后端路由 `GET` 分发分支里 `send_json` 之后必须 `return True`。
- 模型完整性判定统一走 `model_integrity.assess_model`。
- 对外版本号只引用 `backend/version.py`，不要写死版本字面量。

---

## 已知限制

- **仅支持 Windows x64**。
- **首次配置需手动下载模型**：`start.bat` 不会自动下载 LLM、Whisper 或 TTS 模型；未装 LLM 时聊天为演示模式，未装 Whisper 时跟读入口隐藏。
- **3B 小模型能力有限**：语法纠错、查词、翻译都经过后端校验闸门，策略是宁缺毋错；字幕译文会标注机翻。追求更高质量可换 7B/8B 或使用更强的本地模型。
- **3B 下「AI 复盘建议」通常为模板复述**：只有 7B 以上的模型才可能生成真实的个性化建议。
- **`verified` 仅代表本地复核**（规则收敛 / 二段核验 + 确定性后校验），不代表绝对正确；未复核的建议一律标注「未经复核」。
- **查词高频词优先词库/glossary**：未收录的词由本地 3B 生成，卡片会标注「AI 生成，仅供参考」。
- **发音打分为近似算法**：基于转写文本的词级编辑距离，不是音素级评测。
- **会话草稿仅在本机浏览器**：保存在 `localStorage`，清站点数据、换浏览器或手动清空数据会丢失。
- **TTS 缓存为进程内 LRU**（约 32 MB），重启即清；单次朗读上限 1200 字符。
- **无云同步 / 无账号密码**：数据全部保存在本机 `data\`，本地多用户隔离仅用于区分档案。
- **测试基线**：R5 回放 fixture 是契约回放，不是真机 3B 录制；真机 3B + 真实 Whisper 的完整手测仍需按发布流程补充。
- **许可**：当前为评估版，第三方组件见 `THIRD_PARTY_NOTICES.md`；公开正式发布前需确认许可证与模型再分发条款。

---

## 常见问题

**1. `start.bat` 提示 Environment setup FAILED**

多为网络问题（Python、pip 镜像或 llama.cpp 下载失败）或磁盘空间不足。查看控制台输出及 `runtime\pi_install.log`、`runtime\llamacpp_install.log`，修复网络后重新运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File env\setup.ps1
```

llama.cpp 所有镜像都不通时，可手动下载对应压缩包，把 `llama-server.exe` 及同目录 DLL 放到 `llama.cpp\cpu\` 或 `llama.cpp\cuda\`。

**2. 聊天一直是演示模式 / 启动器提示没有可用模型**

`models\llm\` 为空或 GGUF 不完整。进入 **设置 → 模型库** 下载推荐模型，完成后点「▶ 立即启用」；重启应用也可以让 `tools\model_launcher.py` 自动选择已安装的最大可用模型。

**3. 麦克风提示「语音识别模型未安装」**

到 **设置 → 模型库** 下载 **Whisper Small**（约 486 MB），下载完成后会自动预热；未安装时转写接口返回 503 `STT_UNAVAILABLE`，跟读入口隐藏。

**4. 端口 8766 / 8080 被占用**

先运行 `stop.bat`。若仍被其他程序占用，可用以下命令查进程后结束：

```powershell
netstat -ano | Select-String ":8766.*LISTENING"
taskkill /f /pid <上一步查到的PID>
```

**5. 依赖装不上 / pip 失败**

确认可以访问清华镜像；也可以安装好便携 Python 后手动补装：

```powershell
runtime\python\python.exe -m pip install -r env\requirements.lock.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

有合适 N 卡时再装 `env\requirements.cuda.lock.txt`。

**6. llama-server 启动后页面一直显示加载中**

模型冷启动需要加载权重（2 GB 级模型视磁盘和显卡情况可能需要数秒到数十秒）。查看 `logs\llama-server.log` 尾部确认进度；`dev_start.ps1` 此时显示 WARMING 属于正常。

**7. llama.cpp 下载失败**

可指定自己的加速镜像后重跑 `env\setup.ps1`，或从 llama.cpp 的 GitHub Release 手动下载 `b8832` 的 Windows x64 包，解压后放置到 `llama.cpp\cpu\` 或 `llama.cpp\cuda\`。

---

## 许可与第三方组件

- 项目许可：见 `LICENSE`（当前为评估版）。
- 第三方组件与模型条款：见 `THIRD_PARTY_NOTICES.md`。
- 下载的 Python 包、llama.cpp、模型文件各自遵循其上游许可，首次安装即表示你知悉并同意对应条款。
