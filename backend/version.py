# -*- coding: utf-8 -*-
"""SpeakThread — FIX-R3-08：应用版本单一来源。

任何对外报版本号的地方（/api/health、/api/export、index.html 的版本 chip 回填）
都必须引用这里，禁止再写死字面量。
"""

APP_VERSION = "0.7.15"
