# アプリバージョン (request_autoupdate.md §4.1)
# installer/AutoEdit.iss の MyAppVersion と一致させること。
# リリース毎に本ファイルと .iss の両方を更新する。
# ver16 (GPU 書き出し) の配布テスト版。数字は 1.8.7 のままにしてあり、
# updater._parse_version は数字以外を落とすため自動更新の判定には影響しない
# (最新リリースが v1.8.7 の間は更新を促されない)。正式リリース時は接尾辞を外す。
__version__ = "1.8.7-gpu"
