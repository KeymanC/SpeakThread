# 离线词典数据（data/dict/）

- **来源**：ECDICT — Free English to Chinese Dictionary Database
  © skywind3000，MIT License（https://github.com/skywind3000/ECDICT）
- **文件**：`en_zh.mini.json.gz`（由 `tools/build_offline_dict.py` 裁剪生成，
  保留 frq/bnc ≤ 60000 的词 + `tools/data/phrasal_verbs_r9.txt` 短语动词表；
  义项经与 `_meaning_senses` 同口径的质检）
- **构建日期**：2027-01-02 · 词条数 46004 · gzip 1.22 MB
- **重建**：`python tools/build_offline_dict.py --src <ecdict.csv 路径>`
- 第三方许可登记：仓库根 `THIRD_PARTY_NOTICES.md`（「离线词典数据」一行）
