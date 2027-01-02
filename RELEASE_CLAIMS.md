# RELEASE_CLAIMS.md — 发布声明台账

> 规矩（v0.7.20 起）：README 里的每条「已修复/已实现」声明必须在本台账登记，
> 且**至少有一条可复跑的测试证据**才能标 `verified`；没有证据一律 `pending`，
> 且不得写成「已修复」。`tools/claim_audit.py` 在发布门禁中校验：
> ① README 更新条目与本台账逐条对应（v0.7.20 起）；② 所有 `verified` 条目的
> 测试证据真实存在并通过。
>
> 证据写法：`文件路径::测试名或断言说明`（多份用 `；` 分隔）。

## v0.7.19 更新条目（追登记）

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 评分不再把数字/时间读法误判为低分（分钟/时间读法映射扩展） | pending | 审计确认原实现仅覆盖部分读法；完整修复排入 v0.7.21（tests/test_score_norm_v4_r12.py + 语料） |
| 2 | 词典人工审校词条优先于内置词库（overrides 优先） | verified | tests/test_dict_phrase_patch_r11.py::test_override_entry_shape；tests/test_dict_store_r12.py::test_hit_returns_entry_shape |
| 3 | look 系动词等语法误报修复 | pending | 审计确认 README 表述失实；实际规则扩充见 tests/test_grammar_rules_r11.py::test_cases_get_fixed，「look 系动词」无独立证据 |
| 4 | 内置词典音标规范化（_embq 等 ECDICT 脏数据清洗） | pending | 审计确认 _embq 表述失实；构建期规范化见 tools/test_offline_dict.py（build_offline_dict.py::_normalize_ipa） |
| 5 | 复盘 tips 稳定性改进 | pending | 审计确认表述失实；实际为 tips 池随机化，见 tests/test_review_tips.py |
| 6 | 新增文档一致性门禁 | pending | 审计确认 R11-WP5 文档门禁未落地；本台账 + tools/claim_audit.py 是 v0.7.20 起的真实门禁 |

## v0.7.20 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 词典/词库音标统一规范化（ASCII 撇号→ˈ、冒号长号→ː），查词卡片标注「词典音标」 | verified | tests/test_dict_store_r12.py::test_ascii_apostrophe_stress；tests/test_dict_store_r12.py::test_cyrillic_schwa_to_latin；tests/r11-frontend.test.mjs::查词缓存版本升到 r11-v2 |
| 2 | 切换用户弹窗支持直接新建用户并登录（与设置页共用 createUserAndLogin） | verified | tests/r11-frontend.test.mjs::切换用户弹窗含「＋ 新建用户」入口；tests/r11-frontend.test.mjs::auth.js 导出 createUserAndLogin；tests/r11-frontend.test.mjs::设置页新建用户走共用链路 |
| 3 | 查词缓存升级（r11-v2） | verified | tests/r11-frontend.test.mjs::查词缓存版本升到 r11-v2 |
| 4 | 新增发布声明台账与审计门禁（claim_audit.py，verified 需可复跑证据） | verified | tools/claim_audit.py::read_claims；tools/smoke_release.ps1::发布声明审计 |
| 5 | 前端创建用户错误提示区分「用户已存在」（透传后端 400 error） | verified | tests/test_api_contracts.py::test_03_duplicate_name_rejected；tests/r11-frontend.test.mjs::auth.js 导出 createUserAndLogin |

## v0.7.21 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 跟读评分补齐 6 类数字读法漏网（复合分钟 / p m 分开 / 年份尾词 / 千分位与 a+scale / 无分隔长号码 / and a half），正例 100 分且 exact | verified | tests/test_score_norm_v4_r12.py::test_positive_readings_full_marks；tests/test_score_norm_v4_r12.py::test_wrong_readings_lose_points；tests/test_score_norm_v4_r12.py::test_a_as_plain_word_not_eaten |
| 2 | 数字读法语料回归网（55 组 fixture + 题库素材自比满分 + 错读防护 <90 非 exact） | verified | tests/test_score_norm_v4_r12.py::test_corpus_all_green；tests/test_score_norm_v4_r12.py::test_all_material_sentences_self_score_100 |
| 3 | 跟读文案统一为「跟读比对」，评分说明口径 = 转写对齐匹配度、非音素评估，无旧口径词残留 | verified | tests/r12-frontend.test.mjs::跟读入口文案统一为「跟读比对」；tests/r12-frontend.test.mjs::评分说明口径 = 转写对齐匹配度、非音素评估；tests/r12-frontend.test.mjs::用户可见文案不得残留旧口径词 |
| 4 | 评分结果断言红词可点击/键盘触发本机 TTS 朗读标准读音（播放中有高亮态） | verified | tests/r12-frontend.test.mjs::守卫：scorePanelHtml 给断言红词挂 data-word + 可点读 title；tests/r12-frontend.test.mjs::守卫：attachScorePanel 红词点读走本地 Piper（click + Enter/Space，无浏览器兜底）；tests/r12-frontend.test.mjs::红词点读样式在位 |
| 5 | 版本号三处同步升 0.7.21 | verified | backend/version.py::APP_VERSION；tests/test_release_hygiene_r10.py::test_version_consistency_checker_exists_and_passes |

## v0.7.22 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 查词语境选义接入离线规则（sense_hints.json 34 组多义词，无 LLM 也能选中正确义项，兜底第一义项） | verified | tests/test_dict_context_r12.py::test_rule_hit_selects_right_sense；tests/test_dict_context_r12.py::test_mean_two_senses_disambiguate；tests/test_dict_context_r12.py::test_sense_hints_file_loads |
| 2 | 人工审校词条查词最优先（lookup_override_candidates 三阶段：原词精确→短语变体→词形还原），overrides 补录 mean/bill | verified | tests/test_dict_context_r12.py::test_lookup_override_candidates_exact_and_lemma；tests/test_dict_context_r12.py::test_override_beats_vocab |
| 3 | 33 条高频习语离线出卡（带「习语」标注），不再依赖 LLM | verified | tests/test_dict_context_r12.py::test_all_curated_idioms_hit_offline；tests/test_dict_context_r12.py::test_idiom_meaning_has_idiom_tag |
| 4 | 查词词数上限 6→10 且 ≤80 字符，define 与 feedback 同口径，文案同步更新 | verified | tests/test_dict_context_r12.py::test_seven_word_idiom_goes_through_offline；tests/test_dict_context_r12.py::test_eleven_words_400；tests/test_dict_context_r12.py::test_feedback_same_limit |
| 5 | 版本号三处同步升 0.7.22 | verified | backend/version.py::APP_VERSION；tests/test_release_hygiene_r10.py::test_version_consistency_checker_exists_and_passes |

## v0.7.23 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 新增 4 条语法规则：since+时长→for、so+adj+单数名词→such a/an、advices→advice、suggest to do→suggest doing（正例收敛、反例零命中、cat 合法） | verified | tests/test_grammar_rules_r12.py::test_cases_get_fixed；tests/test_grammar_rules_r12.py::test_no_false_positives；tests/test_grammar_rules_r12.py::test_cat_in_weakness_rules |
| 2 | LLM 过度纠正护栏：比较句代词格（than me↔than I 等）判口语可接受变体（style_only），真实修正不误伤 | verified | tests/test_grammar_rules_r12.py::test_style_pairs_rejected；tests/test_grammar_rules_r12.py::test_real_fixes_not_hurt |
| 3 | 纠错明细 why 全量兜底：issue 响应 detail[].why 全非空（空/None/纯空白走模板） | verified | tests/test_grammar_rules_r12.py::test_empty_why_gets_template；tests/test_grammar_rules_r12.py::test_all_entries_nonempty；tests/test_grammar_rules_r12.py::test_invariant_on_all_issues |
| 4 | 复盘 tips 防编造「必接地」门：非箭头式建议必须引用本会话纠错表或新学词汇中 ≥3 字符英文词，否则丢弃；prompt 加 2d 约束 | verified | tests/test_chat_report_tips_r12.py::test_fabricated_cookie_tip_dropped；tests/test_chat_report_tips_r12.py::test_arrow_tip_kept；tests/test_chat_report_tips_r12.py::test_prompt_contains_2d |
| 5 | advise* + 宾语 + to do 合法双宾不误改；G6 改法补 should 防下轮三单误改 | verified | tests/test_grammar_rules_r12.py::test_no_false_positives；tests/fixtures/llm_replay_r6/r6-09-pronoun-flip.json::corrected_equals |
| 6 | 版本号三处同步升 0.7.23 | verified | backend/version.py::APP_VERSION；tests/test_release_hygiene_r10.py::test_version_consistency_checker_exists_and_passes |

## v0.7.24 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 学习状态服务端为源（白名单 state.json ≤512KB + 300ms 防抖同步 + 离线 pending 队列补传 + 启动 hydrate 服务端为源 / 老用户首次上传） | verified | tests/test_state_sync_r12.py::test_01_state_roundtrip；tests/test_state_sync_r12.py::test_02_state_whitelist_filter；tests/test_state_sync_r12.py::test_03_state_size_limit；tests/state-sync.test.mjs::hydrate：服务端空且本地非空 → 首次上传 |
| 2 | 备份保留 7→14 天 + 备份列表与一键恢复（pre-restore 快照先行、条目名防路径穿越） | verified | tests/test_state_sync_r12.py::test_05_backups_list；tests/test_state_sync_r12.py::test_06_restore_roundtrip；tests/test_state_sync_r12.py::test_07_restore_rejects_traversal；tests/test_state_sync_r12.py::test_11_backup_keep_14 |
| 3 | 数据损坏自愈（损坏 JSON 自动回退最新可解析备份，损坏文件留 .broken-*.bak，事件记录并前端提示） | verified | tests/test_state_sync_r12.py::test_08_chats_selfheal；tests/test_state_sync_r12.py::test_09_reviews_selfheal；tests/test_state_sync_r12.py::test_10_progress_selfheal |
| 4 | 历史列表仅服务端会话显示摘要与时间（含 /api/state 私有路由鉴权），不再出现「（无消息内容）」 | verified | tests/state-sync.test.mjs::history.js：仅服务端条目用 rec.preview/lastTime；tests/test_state_sync_r12.py::test_04_state_requires_auth |
| 5 | 版本号三处同步升 0.7.24 | verified | backend/version.py::APP_VERSION；tests/test_release_hygiene_r10.py::test_version_consistency_checker_exists_and_passes |

## v0.7.25 更新条目

| # | README 声明 | 状态 | 证据 |
|---|---|---|---|
| 1 | 数字读法专项练习页（20 句公开题库 `data/numbers.json`，听音→朗读比对，掌握度同听读链路，空态大播放按钮 + R/N 快捷键，加载失败可重试） | verified | tests/test_numbers_r13.py::test_01_numbers_json_public；tests/r13-numbers.test.mjs::N1：index.html 有导航项与页面容器；tests/r13-numbers.test.mjs::N1：掌握度走 num- 前缀 + listen 链路，secs 与 mins 同源 |
| 2 | 数字专项掌握度独立清除位：num_reset_best 只清 num- 前缀条目，与听读掌握度互不误伤 | verified | tests/test_numbers_r13.py::test_02_num_reset_only_clears_num_prefix；tests/test_numbers_r13.py::test_03_listen_reset_keeps_num_prefix |
| 3 | 诊断面板（设置页「📊 诊断」Tab）：纠错健康度 / 复盘降级统计 / 语境选义分布，数据源 /api/health metrics 新增 report_tips 与 dict_sentenceSense 计数块，支持一键重试降级复盘 | verified | tests/test_numbers_r13.py::test_04_health_metrics_diag_blocks；tests/r13-numbers.test.mjs::N4：后端 metrics 带 report_tips / dict_sentenceSense（与前端契约对齐）；tests/r13-numbers.test.mjs::N4：diag.js 拉 /api/health 的 metrics 计数块 |
| 4 | 语境句入生词本：收藏与查不到的词都存语境句（截断 200 字），生词本卡片显示语境句行并可独立朗读整句，已有词条缺语境句时补上 | verified | tests/r13-numbers.test.mjs::N5：查词收藏/查不到都把语境句存进词条；tests/r13-numbers.test.mjs::N5：生词本渲染语境句行 + 独立朗读按钮（播整句不是单词） |
| 5 | 版本号三处同步升 0.7.25 | verified | backend/version.py::APP_VERSION；tests/test_release_hygiene_r10.py::test_version_consistency_checker_exists_and_passes |

## 历史说明

- v0.7.19 及更早的 README 条目没有台账约束，本文件只登记到 v0.7.19 更新条目为止；
  更早版本的条目不追溯。
- 状态只允许 `verified` / `pending`；`pending` 条目在对应版本落地后改为 `verified` 并补证据。