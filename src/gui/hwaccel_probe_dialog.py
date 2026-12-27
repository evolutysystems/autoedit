# 「PC性能判定」のモーダル (docs/request/ver16/resolve2.md §4・§9.3)
#
# CPU と GPU のどちらが速く書き出せるかを実際に測る (§1)。数十秒かかりうるため
# ワーカースレッドで走らせ、画面は QProgressDialog で 4 段の進み具合を出す。
# 作りは自動更新のダウンロード (gui/main_window.py の QProgressDialog +
# Qt.WindowModal + QThread) を踏襲している。
#
# 置き場所が 2 か所 (設定画面のボタン / 初回ウィザードの W5) あるため、
# ここへ切り出して双方から呼ぶ。測定そのものは
# ffmpeg_runner.measure_hardware_encode() が引き受け、本書は画面だけを持つ。
from PySide6.QtCore import QEventLoop, Qt, QThread, Signal
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from ..i18n import tr
from ..modules import ffmpeg_runner
from ..utils import hwaccel
from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 段階ごとの文言 (hwaccel.STEP_* / resolve2 §9.3)。
# hwaccel は Qt を import しないため、文言はこちら側で持つ。
_STEP_LABELS = {
    hwaccel.STEP_PROBE: "使える GPU を探しています…",
    hwaccel.STEP_GPU: "GPU で書き出す速さを測っています…",
    hwaccel.STEP_CPU: "CPU で書き出す速さを測っています…",
    hwaccel.STEP_SUMMARY: "結果をまとめています…",
}

# 進捗ダイアログの 2 行目 (測っているあいだずっと出す)
_NOTE = "測っているあいだ、PC が一時的に重くなることがあります。"


# 判定をワーカースレッドで走らせる
#
# measure_hardware_encode() は内部で FFmpeg を何本か起動するため、
# そのままメインスレッドで呼ぶと画面が固まる。
class ProbeWorker(QThread):

    step = Signal(str, int, int)     # 段階 (hwaccel.STEP_*), 何番目, 全部で幾つ
    done = Signal(object)            # 判定結果の dict / 中止・失敗なら None

    def __init__(self, ffmpeg_settings, parent=None):
        super().__init__(parent)
        self._settings = ffmpeg_settings
        self._cancelled = False

    # 中止を申し込む (走っている FFmpeg は hwaccel 側が止める)
    def cancel(self):
        self._cancelled = True

    # 中止が押されたか (結果が None のとき、失敗と区別するために見る)
    def was_cancelled(self):
        return self._cancelled

    def run(self):
        result = ffmpeg_runner.measure_hardware_encode(
            self._settings,
            progress_cb=lambda step, index, total: self.step.emit(step, index, total),
            cancel_cb=lambda: self._cancelled,
        )
        self.done.emit(result)


# 判定を実行し、終わるまで待つ (モーダル)
#
# 戻り値は (判定結果, 中止されたか)。
#   ・(dict, False) … 測り終えた (結果は setting.json へ保存済み)
#   ・(None, True)  … 利用者が中止した (何も保存していない)
#   ・(None, False) … 測れなかった (例外。ログに残っている)
# 結果の知らせ方は呼び出し側で決める (ウィザードは QMessageBox を出し、
# 設定画面は結果行の更新だけで済ませる / §9.3)。
def run_probe(parent, ffmpeg_settings):
    dialog = QProgressDialog(
        tr(_STEP_LABELS[hwaccel.STEP_PROBE]) + "\n\n" + tr(_NOTE),
        tr("中止"), 0, len(hwaccel.MEASURE_STEPS), parent)
    dialog.setWindowTitle(tr("PC性能判定"))
    dialog.setWindowModality(Qt.WindowModal)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.setMinimumDuration(0)
    dialog.setValue(0)

    worker = ProbeWorker(ffmpeg_settings, parent=parent)
    holder = {"result": None}

    # 段階が進むたびに文言とバーを進める
    def _on_step(step, index, _total):
        label = _STEP_LABELS.get(step, "")
        if label:
            dialog.setLabelText(tr(label) + "\n\n" + tr(_NOTE))
        dialog.setValue(index)

    def _on_done(result):
        holder["result"] = result

    # 「中止」を押しても画面はすぐ閉じない。走っている FFmpeg を止めてから
    # ワーカーが終わるのを待つ (実測で 0.1 秒ほど)。
    # QProgressDialog は中止で自分を隠すため、出し直して「中止しています…」にする。
    def _on_cancel():
        worker.cancel()
        dialog.setLabelText(tr("中止しています…"))
        dialog.show()

    worker.step.connect(_on_step)
    worker.done.connect(_on_done)
    dialog.canceled.connect(_on_cancel)

    # ワーカーが終わるまでイベントループを回す。こうすると進捗の更新と
    # 「中止」の押下を受け取れる (ループ中もモーダルとして入力を遮る)。
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    worker.start()
    try:
        loop.exec()
    finally:
        dialog.close()
        worker.wait()
    return holder["result"], worker.was_cancelled()


# 判定の結果を 1 行で伝える (ウィザード W5 / resolve2 §9.3)
#
# **速さの倍率は出さない** (Q2)。どちらを使うかと、その理由だけを伝える。
# 中止のときは何も出さない。
def show_result_message(parent, result, cancelled=False):
    if cancelled:
        return
    if result is None:
        _logger.warning("PC性能判定を実行できませんでした")
        text = "性能を測れませんでした。CPU で書き出します (設定画面からやり直せます)。"
    elif str(result.get("encoder") or ""):
        text = "この PC では GPU のほうが速く書き出せます。GPU を使う設定にしました。"
    elif int(result.get("cpu_ms") or 0) > 0:
        # 速さまで測ったうえで CPU が勝った (GPU 側の所要も残っている)
        text = "この PC では CPU のほうが速く書き出せます。これまでどおり CPU で書き出します。"
    else:
        text = "この PC で使える GPU の書き出し機能は見つかりませんでした。CPU で書き出します。"
    QMessageBox.information(parent, tr("PC性能判定"), tr(text))
