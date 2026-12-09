# docs/analyze — 解析の記録 (履歴)

* `an.md` … Stretheus API 連携 (autoedit を API クライアントにする) の検討依頼
* `20261129_editor_fixes.md` … **AI 編集のあと編集者が何を直したかの実測**
  (VOD 2938816056 / `ai_youtube_long` / 2026-11-27〜29 のログ・プロジェクト・AI 差分)。
  手直しはテロップに集中しており、その設計は `docs/request/ver14/request1.md` /
  `docs/request/ver14/resolve1.md` にある。
* `20261206_editor_fixes.md` … **同じ調べ方を 2026-12-05〜06 の 1 本へ**
  (VOD 2939293108 / `ai_youtube_long` / ver17 実装後)。今回の差の山はテロップではなく
  **素材選び (完成尺の 80% が人間の追加・うち 52% は機械の候補外)** と
  **「無音カットせず残す」指示が区間へ落ちなかったこと**。
  改善案は §10 に ①②③ + 道具の段ごとに並べてあり、そのうち
  **① の A1〜A3 と ③ の C1〜C4 は `docs/request/ver18/` で設計し、2026-12-08 に実装した** (現行仕様は `docs/design/design.md` 付録 B.11)。
  ② の B1・B2 と 道具の D1・D2 は未着手。

`an.md` の依頼に対する設計書は**別リポジトリ `StretheusAPI` 側**にある
(`StretheusAPI docs/request/resolve2.md` など)。本リポジトリ側の実装は
`src/services/` にあり、現行の構成は `docs/design/design.md` §7 を参照。

> **読み方**: ここにある値・既定値・モジュール名は**その時点のもの**である。
> 現行仕様は `docs/design/design.md`、設定の既定値は
> `src/settings/settings_window.py` の `DEFAULT_SETTINGS` を見ること。
> 文書全体の索引と「新旧が反転した決定」の一覧は `docs/README.md` にある。
