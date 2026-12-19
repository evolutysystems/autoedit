# ver17 request — 取得データの置き場 (archive_work) を設定画面から変えられるようにする

記録: 2026-12-19 / 対象 v1.8.6 (main)

## 利用者の要望

> 設定画面で archive_work の場所を変更できるようにしたいです。変えられないのはまずい。

直前のやり取りで出てきた症状が発端である。

> 設定画面で作業フォルダとして 500GB 空いているフォルダを参照させているのですが、
> なぜか必ず AppData\Local\Stretheus\archive_work を参照し、容量が足りないと言われます。

## 発端の実測 (2026-12-19)

利用者が動かしているのはインストール版
(`%LOCALAPPDATA%\Programs\AutoEdit\Stretheus.exe`) で、設定は
`_internal\src\settings\setting.json`。

| 項目 | 値 |
|---|---|
| `general.work_directory` | `D:/stretheus/work` ← 利用者が設定画面で指定した 500GB のフォルダ |
| `general.output_directory` | `D:/stretheus/output` |
| `general.min_free_space_gb` | `20` |
| `archive.download.work_dir` | `archive_work` ← 既定のまま (設定画面に欄が無い) |
| C: の空き | 6.3 GB / 268 GB |
| D: の空き | 521 GB / 684 GB |

`%LOCALAPPDATA%\Programs\AutoEdit\logs\autoedit_20261219.log` (同日 14:06・14:06・14:08):

```
[ERROR] src.utils.disk: 空き容量 不足 [VOD取得]: C:\Users\evolu\AppData\Local\Stretheus\archive_work (空き 6.3 GB / 必要 20.0 GB)
src.exceptions.DiskSpaceError: 空き容量が足りません。
不要なファイルを削除するか、設定画面で作業フォルダを別のドライブへ変更してください。
```

## 要望の中身 (3 点)

1. **`archive.download.work_dir` を設定画面から変更できるようにする。**
   いまは手編集しか手段が無い (`docs/request/ver15/resolve.md` §0.3 の表でも
   「設定画面: **無い**」と記録されている)。
2. 置き場を変えたときに、**すでに溜まっている取得データ・プロジェクトをどうするか**を
   利用者が選べるようにする (勝手に置き去りにしない / 勝手に消さない)。
3. 容量不足の案内文が「設定画面で作業フォルダを別のドライブへ変更してください」と
   言うのに、その欄では直らない。**案内と実際の操作を一致させる。**

設計は `docs/request/ver17/resolve.md`。
