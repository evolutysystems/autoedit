# コーチマーク (docs/request/ver15/resolve.md §5)
#
# 本物の画面の上に 1 枚だけ乗せるオーバーレイ。
#   ・対象の窓全体を覆う**子ウィジェット**として作る (別窓にしない)。
#   ・外側を暗転し、説明する部品の矩形 + 余白を角丸で**抜く**。
#   ・吹き出しに 見出し / 本文 / 「3 / 7」の進み / 「次へ」「スキップ」を出す。
#
# 要点は「操作を奪わない」こと (§5.2)。マスクから穴を除くため、穴の内側には
# ウィジェットが存在せず、マウスイベントはそのまま下の本物の部品へ届く。
# そのため「このタブを押してください」と言われたら**本当に押せる**。
#
# 対象が無い・隠れている段は黙って飛ばす (§5.3)。チュートリアルの都合で
# アプリを止めないことを最優先にしている。
import os

from PySide6.QtCore import QEvent, QObject, QRect, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygon,
    QRegion,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from . import chapters, registry, state
from ... import i18n
from ...i18n import tr
from ...services import telemetry
from ...utils.logger import get_logger
from ..timeline.help_dialog import resolve_image_path

_logger = get_logger(__name__)

# 文字入力中の部品 (ここにフォーカスがあるあいだはキーで進めない)。
# 「Enter で次へ」が入力の確定を奪わないようにするため (§5.2)。
_TEXT_INPUTS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)

# いま出ているオーバーレイ (同時に 1 枚だけ / resolve §11)
_current = None

# 続けて出している章の並び (ウィザードの後の C1 → C2 → C3)。
# ここで参照を持たないと、最初の章が終わる前に回収されてしまう。
_sequence = None


# tutorial.overlay の設定を取り出す
def overlay_config(settings):
    return state.config(settings)["overlay"]


# 設定のキー名 ("Return" など) を Qt のキーコードへ直す。
# 知らない名前は黙って捨てる (設定の書き間違いでキー操作ごと壊さない)。
def _key_codes(names):
    codes = set()
    for name in names or ():
        code = getattr(Qt, "Key_" + str(name).strip(), None)
        if code is not None:
            codes.add(int(code))
        else:
            _logger.info("チュートリアル: 知らないキー名です (%s)", name)
    return codes


# 吹き出し (resolve §5.1)
#
# 見た目は既存のガラストークンに乗せる (新しい色を増やさない)。
class _Bubble(QWidget):

    next_requested = Signal()
    skip_requested = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        theme.mark_panel(self, strong=True)
        self.setFixedWidth(max(int(cfg.get("bubble_width_px", 360) or 360), 160))
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        theme.mark_title(self.title_label)
        root.addWidget(self.title_label)

        self.body_label = QLabel(self)
        self.body_label.setWordWrap(True)
        root.addWidget(self.body_label)

        # 図は器だけ用意する (ver15 Q11: まずは文字だけ)。
        # 読めない指定なら行ごと出さない。
        self.image_label = QLabel(self)
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.hide()
        root.addWidget(self.image_label)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.count_label = QLabel(self)
        theme.mark_note(self.count_label)
        foot.addWidget(self.count_label)
        foot.addStretch(1)

        self.skip_button = QPushButton(tr("スキップ"), self)
        self.skip_button.setAutoDefault(False)
        self.skip_button.clicked.connect(self.skip_requested)
        foot.addWidget(self.skip_button)

        self.next_button = QPushButton(tr("次へ"), self)
        self.next_button.setAutoDefault(False)
        theme.mark_primary(self.next_button, solid=True)
        self.next_button.clicked.connect(self.next_requested)
        foot.addWidget(self.next_button)
        root.addLayout(foot)

    # 段の中身を貼る
    # allow_next : 偽なら「次へ」を押せない状態で出す (本人の操作を待つ段 / §5.4)
    # last       : 最後の段なら「次へ」を「完了」にする
    def set_step(self, title, body, index, total, allow_next, last, image=""):
        self.title_label.setText(title)
        self.body_label.setText(body)
        self.count_label.setText("{} / {}".format(index, total))
        self.next_button.setText(tr("完了") if last else tr("次へ"))
        self.next_button.setEnabled(bool(allow_next))
        self.skip_button.setText(tr("スキップ"))
        self._apply_image(image)
        self.adjustSize()

    # 図を貼る (読めなければ出さない)
    def _apply_image(self, image):
        name = str(image or "").strip()
        if not name:
            self.image_label.hide()
            self.image_label.clear()
            return
        path = resolve_image_path(name)
        if not path:
            self.image_label.hide()
            self.image_label.clear()
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            _logger.info("チュートリアル: 図を読めませんでした (%s)", os.path.basename(path))
            self.image_label.hide()
            return
        width = self.width() - 32
        self.image_label.setPixmap(
            pixmap.scaledToWidth(max(width, 1), Qt.SmoothTransformation)
            if pixmap.width() > width else pixmap)
        self.image_label.show()


# 矩形を窓の中へ寄せる (大きさは変えない / §5.1)
def _clamp_into(rect, area, margin):
    left = min(max(rect.left(), area.left() + margin),
               max(area.right() - rect.width() - margin, area.left()))
    top = min(max(rect.top(), area.top() + margin),
              max(area.bottom() - rect.height() - margin, area.top()))
    return QRect(left, top, rect.width(), rect.height())


class TutorialOverlay(QWidget):

    next_requested = Signal()
    skip_requested = Signal()

    # window: 覆う対象の最上位窓 (この窓の子になる)
    def __init__(self, window, cfg):
        super().__init__(window)
        self._cfg = cfg
        self._hole = QRect()
        self._allow_next = True
        self._padding = max(int(cfg.get("hole_padding_px", 8) or 0), 0)
        self._radius = max(int(cfg.get("hole_radius_px", 10) or 0), 0)
        self._margin = max(int(cfg.get("bubble_margin_px", 16) or 0), 0)
        opacity = float(cfg.get("dim_opacity", 0.55) or 0.0)
        opacity = min(max(opacity, 0.0), 1.0)
        self._dim = QColor(0, 0, 0, int(round(255 * opacity)))
        # 子ウィジェットとして半透明に重ねる。背景は自分で描く。
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.bubble = _Bubble(cfg, self)
        self.bubble.next_requested.connect(self.next_requested)
        self.bubble.skip_requested.connect(self.skip_requested)
        self.setGeometry(window.rect())

    # 段の中身と穴の位置を入れ替える
    # hole: 窓座標の矩形 (None なら穴を空けず、吹き出しだけ中央へ出す)
    # allow_next: 「次へ」を押せるか。本人の操作を待つ段でも、もうその状態に
    #             なっているときは押せるようにする (CoachRunner が決める)。
    def set_step(self, step, index, total, hole, allow_next=None):
        self.set_text(step, index, total, allow_next)
        self.set_hole(hole)

    # 吹き出しの中身だけを入れ替える (言語が変わったときの貼り替え / §5.4)。
    # 穴は動かさない (set_hole は毎回余白を足すため、同じ値を渡し直せない)。
    def set_text(self, step, index, total, allow_next=None):
        last = index >= total
        if allow_next is None:
            allow_next = step.advance == chapters.ADVANCE_MANUAL
        else:
            allow_next = bool(allow_next)
        self._allow_next = allow_next
        self.bubble.set_step(step.title(), step.body(), index, total,
                             allow_next, last, step.image)
        self._relayout()

    # 穴の位置だけ入れ替える (窓が動いたとき / §5.3)
    def set_hole(self, hole):
        if hole is None or not hole.isValid():
            self._hole = QRect()
        else:
            self._hole = hole.adjusted(-self._padding, -self._padding,
                                       self._padding, self._padding)
            self._hole = self._hole.intersected(self.rect())
        self._relayout()

    # いまの穴 (テストと調査用。余白を含めた実際の穴)
    def hole(self):
        return QRect(self._hole)

    # 吹き出しの置き場を決め、マスクを張り直す
    def _relayout(self):
        self.bubble.adjustSize()
        size = self.bubble.size()
        area = self.rect()
        if self._hole.isValid():
            x = self._hole.center().x() - size.width() // 2
            # 下 → 上 → 右 → 左の順に入る場所を探す (§5.1)
            candidates = (
                (x, self._hole.bottom() + self._margin),
                (x, self._hole.top() - self._margin - size.height()),
                (self._hole.right() + self._margin,
                 self._hole.center().y() - size.height() // 2),
                (self._hole.left() - self._margin - size.width(),
                 self._hole.center().y() - size.height() // 2),
            )
            spot = None
            for left, top in candidates:
                # 候補の「関係ない方の軸」は窓の中へ寄せてから判定する。
                # 例えば「上」の候補は高さが足りているかが肝心で、
                # 左右へはみ出しているだけなら寄せれば使える (S8 で直した)。
                rect = _clamp_into(QRect(left, top, size.width(), size.height()),
                                   area, self._margin)
                if area.contains(rect) and not rect.intersects(self._hole):
                    spot = rect
                    break
            if spot is None:
                # 穴が大きくてどこにも逃げられない。上下で広い方へ寄せる
                # (真ん中に置くと、見せたいものを吹き出しで隠してしまう)
                above = self._hole.top() - area.top()
                below = area.bottom() - self._hole.bottom()
                top = (area.top() + self._margin if above >= below
                       else area.bottom() - size.height() - self._margin)
                spot = _clamp_into(QRect(x, top, size.width(), size.height()),
                                   area, self._margin)
        else:
            spot = QRect(area.center().x() - size.width() // 2,
                         area.center().y() - size.height() // 2,
                         size.width(), size.height())
        # 窓の外へは出さない
        left = min(max(spot.left(), area.left() + self._margin),
                   max(area.right() - size.width() - self._margin, area.left()))
        top = min(max(spot.top(), area.top() + self._margin),
                  max(area.bottom() - size.height() - self._margin, area.top()))
        self.bubble.move(left, top)
        self._apply_mask()
        self.update()

    # マスク = 窓全体 − 穴 + 吹き出し (§5.2)
    #
    # マスクの外にはウィジェットが無いため、穴の内側のクリックは下の部品へ届く。
    # 吹き出しの矩形は含めるので「次へ」「スキップ」は押せる。
    def _apply_mask(self):
        region = QRegion(self.rect())
        if self._hole.isValid():
            path = QPainterPath()
            path.addRoundedRect(QRectF(self._hole), self._radius, self._radius)
            polygon = QPolygon(path.toFillPolygon().toPolygon())
            region = region.subtracted(QRegion(polygon))
        region = region.united(QRegion(self.bubble.geometry()))
        self.setMask(region)

    # 暗転と穴の縁を描く
    def paintEvent(self, _event):
        painter = QPainter(self)
        # 穴はマスクで抜いてあるため、ここは窓全体を塗ってよい
        painter.fillRect(self.rect(), self._dim)
        if not self._hole.isValid():
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(theme.color("accent"))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        # 縁は穴の 1px 外側へ描く (穴の内側はマスクの外で描けない)
        painter.drawRoundedRect(QRectF(self._hole.adjusted(-1, -1, 1, 1)),
                                self._radius, self._radius)

    # 窓の大きさが変わったら張り直す
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()


class CoachRunner(QObject):

    # 章が終わった (章 ID, 最後まで見たか)
    finished = Signal(str, bool)

    # settings  : 読み込み済みの設定 (進行状態の保存にも使う)
    # chapter_id: 章 ID
    # steps     : 出す段の並び (chapters.steps_for の戻り)
    # fallback_window: 対象が 1 つも無い段で吹き出しだけ出すときの親
    def __init__(self, settings, chapter_id, steps, fallback_window=None, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._chapter = str(chapter_id)
        self._steps = list(steps or ())
        self._fallback_window = fallback_window
        self._cfg = overlay_config(settings)
        self._advance_keys = _key_codes(self._cfg.get("advance_keys"))
        self._skip_keys = _key_codes([self._cfg.get("skip_key", "Escape")])
        self._index = -1
        self._overlay = None
        self._window = None
        self._active = False
        self._allow_next = True
        # 本人の操作を待つ段で繋いだシグナル (タブは 2 本繋ぐ)
        self._signals = []
        self._asking_skip = False
        self._timer = QTimer(self)
        self._timer.setInterval(
            max(int(self._cfg.get("follow_interval_ms", 200) or 200), 50))
        self._timer.timeout.connect(self._follow)
        # これから開く画面を待てる時間 (§5.3 / 待っても現れなければその段を飛ばす)
        self._wait_ms = max(int(self._cfg.get("target_wait_ms", 2000) or 0), 0)

    # 章を始める。出せる段が 1 つも無ければ False を返して何もしない。
    def start(self):
        if self._active:
            return False
        if not self._steps:
            _logger.info("チュートリアル: 出す段がありません (%s)", self._chapter)
            return False
        self._active = True
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        # 言語が変わったら、出している段の文言を貼り替える (§5.4)
        i18n.subscribe(self._retranslate)
        _logger.info("チュートリアル: 章を開始しました (%s)", self._chapter)
        telemetry.event("tutorial_{}_start".format(self._chapter))
        if not self._show_from(0):
            # 段がすべて飛ばされた = 対象が画面に無い。章は完了にしない (§5.3)
            _logger.info("チュートリアル: 対象が見つからず章を出せませんでした (%s)",
                         self._chapter)
            self._teardown(completed=False)
            return False
        return True

    # いま出している段の番号 (0 起点 / テストと調査用)
    def index(self):
        return self._index

    # 動いているか
    def is_active(self):
        return self._active

    # 次の段へ進む (「次へ」ボタン・キー・待っていた操作から呼ばれる)
    #
    # force=False のあいだは「本人の操作を待つ段」(advance=click) では進まない。
    # 待っている操作そのものと、対象が消えた場合だけ force=True で進める。
    def advance(self, force=False):
        if not self._active:
            return
        if not force and not self._allow_next:
            return
        if not self._show_from(self._index + 1):
            self._complete()

    # スキップ (確認を 1 回出す / §5.2)
    def skip(self):
        if not self._active or self._asking_skip:
            return
        self._asking_skip = True
        try:
            parent = self._overlay.window() if self._overlay is not None else None
            answer = QMessageBox.question(
                parent, tr("チュートリアル"),
                tr("チュートリアルをやめますか?\n"
                   "設定画面の「チュートリアル」からいつでも始められます。"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        finally:
            self._asking_skip = False
        if answer != QMessageBox.Yes:
            return
        state.mark_skipped(self._settings)
        telemetry.event("tutorial_{}_skip".format(self._chapter))
        self._teardown(completed=False)

    # 章を途中でやめる (窓が閉じた等)。残りは予約へ戻す (§5.3)
    def interrupt(self):
        if not self._active:
            return
        _logger.info("チュートリアル: 窓が閉じたため章を中断しました (%s)", self._chapter)
        state.arm_chapter(self._settings, self._chapter)
        self._teardown(completed=False)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    # index 以降で**出せる**最初の段を出す。
    #
    # 戻り値は「この先の段取りを引き受けたか」である。待ちを仕掛けた場合も True を返す
    # (章はまだ終わっていない)。出せる段が 1 つも無ければ False。
    def _show_from(self, index, waited_ms=0):
        position = max(int(index), 0)
        while position < len(self._steps):
            step = self._steps[position]
            resolved = self._resolve(step)
            if resolved is None:
                # これから開く画面の段は少しだけ待つ (設定画面など / §5.3)
                if step.wait and waited_ms < self._wait_ms:
                    self._wait_for_target(position, waited_ms)
                    return True
                _logger.info("チュートリアル: 対象が無いため段を飛ばしました (%s 段 %d / %s)",
                             self._chapter, position + 1,
                             ",".join(step.keys) or "-")
                position += 1
                waited_ms = 0
                continue
            window, hole = resolved
            self._index = position
            self._show_step(step, window, hole)
            return True
        return False

    # 対象が現れるのを待つ (現れなければ諦めてその段を飛ばす)
    #
    # 待っているあいだは前の段のオーバーレイを隠す。開こうとしている画面の
    # 裏で古い吹き出しが残っていると、何を見ればよいのか分からなくなる。
    def _wait_for_target(self, position, waited_ms):
        if self._overlay is not None:
            self._overlay.hide()
        self._timer.stop()
        step_ms = max(int(self._timer.interval()), 50)

        def retry():
            if not self._active:
                return
            if not self._show_from(position, waited_ms + step_ms):
                self._complete()

        QTimer.singleShot(step_ms, retry)

    # 段の対象を探す (→ (窓, 窓座標の矩形) / 出せないなら None)
    #
    # キーを複数持つ段は、見つかったものをまとめた範囲を 1 つの穴にする。
    # キーを持たない段は吹き出しだけを出す (窓は fallback_window)。
    def _resolve(self, step):
        if not step.keys:
            window = self._fallback_window
            if window is None or not window.isVisible():
                return None
            return window, None
        host = None
        union = QRect()
        for key in step.keys:
            widget = registry.visible_target(key)
            if widget is None:
                continue
            try:
                window = widget.window()
            except RuntimeError:        # 破棄済み
                continue
            if window is None or not window.isVisible():
                continue
            if host is None:
                host = window
            elif window is not host:
                # 別の窓にある部品は同じ穴にできない (先に見つかった窓を採る)
                continue
            rect = self._widget_rect(widget, step, host)
            if rect is not None and rect.isValid():
                union = rect if union.isNull() else union.united(rect)
        if host is None or union.isNull():
            return None
        return host, union

    # 部品の矩形を窓座標で返す
    def _widget_rect(self, widget, step, host):
        try:
            rect = widget.rect()
            index = self._tab_index(widget, step)
            if index is not None and hasattr(widget, "tabRect"):
                tab_rect = widget.tabRect(index)
                if tab_rect.isValid() and not tab_rect.isEmpty():
                    rect = tab_rect
            top_left = widget.mapTo(host, rect.topLeft())
        except (AttributeError, RuntimeError):
            return None
        return QRect(top_left, rect.size())

    # 穴を空けるタブの番号を決める (§5.4)
    #
    # 並びが環境で変わるタブ (ぼかしタブの有無で動く) のために、
    # 段は「タブバーを受けて番号を返すもの」も持てる。
    def _tab_index(self, widget, step):
        index = step.tab_index
        if index is None:
            return None
        if callable(index):
            try:
                index = index(widget)
            except Exception:      # noqa: BLE001 (指せないなら部品ごと指す)
                return None
        if index is None:
            return None
        try:
            return int(index)
        except (TypeError, ValueError):
            return None

    # 段を実際に出す
    def _show_step(self, step, window, hole):
        self._disconnect_signal()
        if self._overlay is not None and self._window is not window:
            self._destroy_overlay()
        if self._overlay is None:
            self._window = window
            self._overlay = TutorialOverlay(window, self._cfg)
            self._overlay.next_requested.connect(self.advance)
            self._overlay.skip_requested.connect(self.skip)
        self._overlay.setGeometry(window.rect())
        # 本人に押してもらう段でも、**もうその状態になっている**なら「次へ」を出す
        # (例: 案内したいタブが初めから開いている / 2026-12-09 の報告)。
        # 押しても何も変わらないので、押すのを待つと先へ進めなくなる。
        self._allow_next = (step.advance == chapters.ADVANCE_MANUAL
                            or self._is_satisfied(step))
        self._overlay.set_step(step, self._index + 1, len(self._steps), hole,
                               allow_next=self._allow_next)
        self._overlay.show()
        self._overlay.raise_()
        self._overlay.setFocus()
        # 「次へ」が出ていても、本人が操作したら進めるようにシグナルは繋ぐ
        if step.advance != chapters.ADVANCE_MANUAL:
            self._connect_signal(step)
        self._timer.start()

    # 本人の操作を待つ段で、対象のシグナルへ繋ぐ (§5.4)
    def _connect_signal(self, step):
        names = (step.signal,) if step.signal else (
            "clicked", "currentChanged", "tabBarClicked", "activated", "toggled")
        widget = registry.target(step.keys[0]) if step.keys else None
        if widget is None:
            return False
        for name in names:
            signal = getattr(widget, str(name), None)
            if signal is None or not hasattr(signal, "connect"):
                continue
            try:
                signal.connect(self._on_signal)
            except (TypeError, RuntimeError):
                continue
            self._signals.append(signal)
            # タブバーは 2 本つなぐ。currentChanged だけでは「いま開いているタブを
            # 押した」ときに何も起きず、tabBarClicked だけでは押す以外の方法で
            # 切り替えたときに気付けない (2026-12-09 の報告)。
            if name not in ("currentChanged", "tabBarClicked"):
                break
        if self._signals:
            return True
        _logger.info("チュートリアル: 待てるシグナルがありません (%s)", step.keys[0])
        return False

    def _disconnect_signal(self):
        for signal in self._signals:
            try:
                signal.disconnect(self._on_signal)
            except (TypeError, RuntimeError):
                pass
        self._signals = []

    # その段が待っている状態に、もうなっているか (§5.4)
    #
    # いまはタブの段だけが対象。指しているタブが開いていれば満たしている。
    def _is_satisfied(self, step):
        if step.tab_index is None or not step.keys:
            return False
        widget = registry.target(step.keys[0])
        if widget is None or not hasattr(widget, "currentIndex"):
            return False
        index = self._tab_index(widget, step)
        if index is None:
            return False
        try:
            return int(widget.currentIndex()) == index
        except (TypeError, ValueError, RuntimeError):
            return False

    # 待っていた操作が起きた。本来の処理 (タブ切り替え等) を先に通すため 1 周待つ。
    #
    # タブの段では、**指しているタブが開いたときだけ**進める。
    # 別のタブへ切り替えただけで先へ行ってしまうと、案内と画面が食い違う。
    def _on_signal(self, *_args):
        if not self._active:
            return

        def go():
            if not self._active:
                return
            step = self._steps[self._index] if 0 <= self._index < len(self._steps) else None
            if step is not None and step.tab_index is not None                     and not self._is_satisfied(step):
                return
            self.advance(force=True)

        QTimer.singleShot(0, go)

    # 表示言語が変わったときに、出している段の文言を貼り替える (§5.4)
    #
    # 文言は lambda で持っているため、同じ段を貼り直すだけで新しい言語になる。
    def _retranslate(self):
        if not self._active or self._overlay is None:
            return
        if self._index < 0 or self._index >= len(self._steps):
            return
        step = self._steps[self._index]
        self._overlay.set_text(step, self._index + 1, len(self._steps),
                               self._allow_next)

    # 対象の位置を測り直す (窓が動く・タブが変わる / §5.3)
    def _follow(self):
        if not self._active or self._overlay is None:
            return
        if self._window is None or not self._window.isVisible():
            self.interrupt()
            return
        if self._index < 0 or self._index >= len(self._steps):
            return
        step = self._steps[self._index]
        resolved = self._resolve(step)
        if resolved is None:
            # 段の途中で対象が消えた (タブを手で切り替えた等) → 次の段へ送る
            _logger.info("チュートリアル: 対象が消えたため次の段へ進みます (%s 段 %d)",
                         self._chapter, self._index + 1)
            self.advance(force=True)
            return
        window, hole = resolved
        if window is not self._window:
            self._show_step(step, window, hole)
            return
        self._overlay.setGeometry(self._window.rect())
        if hole is not None and hole != QRect():
            padding = max(int(self._cfg.get("hole_padding_px", 8) or 0), 0)
            if self._overlay.hole() != hole.adjusted(-padding, -padding,
                                                     padding, padding):
                self._overlay.set_hole(hole)

    # 章を最後まで見た
    def _complete(self):
        state.mark_chapter_done(self._settings, self._chapter)
        telemetry.event("tutorial_{}_done".format(self._chapter))
        _logger.info("チュートリアル: 章を完了しました (%s)", self._chapter)
        self._teardown(completed=True)

    # 片付け
    def _teardown(self, completed):
        global _current
        self._active = False
        self._timer.stop()
        self._disconnect_signal()
        self._destroy_overlay()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        i18n.unsubscribe(self._retranslate)
        if _current is self:
            _current = None
        self.finished.emit(self._chapter, bool(completed))

    def _destroy_overlay(self):
        if self._overlay is None:
            return
        overlay = self._overlay
        self._overlay = None
        self._window = None
        try:
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        except RuntimeError:
            pass

    # 窓の移動・大きさ変更と、進む / やめるキーを拾う (§5.2)
    def eventFilter(self, obj, event):
        if not self._active or self._overlay is None:
            return False
        kind = event.type()
        if kind in (QEvent.Resize, QEvent.Move) and obj is self._window:
            self._follow()
            return False
        if kind == QEvent.Close and obj is self._window:
            self.interrupt()
            return False
        if kind == QEvent.KeyPress and self._window is not None:
            if not self._window.isActiveWindow():
                return False
            if isinstance(QApplication.focusWidget(), _TEXT_INPUTS):
                return False
            focus = QApplication.focusWidget()
            if isinstance(focus, QComboBox) and focus.isEditable():
                return False
            key = int(event.key())
            if key in self._skip_keys:
                self.skip()
                return True
            if key in self._advance_keys and self._allow_next:
                self.advance()
                return True
        return False


# 章を 1 つ出す (設定タブの「もう一度」と、予約の取り出しから呼ぶ)
#
# 既に出ているオーバーレイがあれば何もしない (同時に 1 枚だけ / resolve §11)。
# 出せる段が無ければ None を返す。
def start_chapter(settings, chapter_id, fallback_window=None):
    global _current
    if _current is not None and _current.is_active():
        _logger.info("チュートリアル: すでに案内中のため開始しません (%s)", chapter_id)
        return None
    steps = chapters.steps_for(chapter_id, settings)
    if not steps:
        _logger.info("チュートリアル: 出せる段がない章です (%s)", chapter_id)
        return None
    runner = CoachRunner(settings, chapter_id, steps, fallback_window=fallback_window)
    _current = runner
    if not runner.start():
        return None
    return runner


# 章を続けて出す (ウィザードの後の C1 → C2 → C3 / resolve §4.3 Q4)
#
# 1 つの章が**最後まで**終わったら次を始める。スキップや中断で降りたら、
# その回は以降の章も出さない (しつこくしない / §1.3)。
class _Sequence(QObject):

    def __init__(self, settings, chapter_ids, window=None, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._queue = list(chapter_ids or ())
        self._window = window

    def start(self):
        return self._next()

    def _next(self):
        global _sequence
        while self._queue:
            chapter_id = self._queue.pop(0)
            runner = start_chapter(self._settings, chapter_id,
                                   fallback_window=self._window)
            if runner is None:
                continue              # 出せない章は飛ばして次へ
            runner.finished.connect(self._on_finished)
            return True
        if _sequence is self:
            _sequence = None
        return False

    def _on_finished(self, _chapter, completed):
        if not completed:
            _logger.info("チュートリアル: 途中で降りたため残りの章は出しません")
            global _sequence
            if _sequence is self:
                _sequence = None
            return
        # 片付けが済んでから次の章を始める (オーバーレイを 1 枚に保つ)
        QTimer.singleShot(0, self._next)


# 続けて出す章を始める。始められた章があれば True。
def start_sequence(settings, chapter_ids, fallback_window=None):
    global _sequence
    if is_running():
        _logger.info("チュートリアル: すでに案内中のため連続再生を始めません")
        return False
    sequence = _Sequence(settings, chapter_ids, window=fallback_window)
    _sequence = sequence
    return sequence.start()


# いま案内中か
def is_running():
    return _current is not None and _current.is_active()


# 案内中なら止める (窓を閉じるときなど)
def stop():
    if _current is not None and _current.is_active():
        _current.interrupt()
