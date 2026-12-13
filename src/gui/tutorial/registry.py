# チュートリアルが指し示す部品の名前表 (docs/request/ver15/resolve.md §3 / §5.3)
#
# コーチマークは「本物の画面の部品」に穴を空けて説明する。そのため
# 章の定義 (chapters.py) 側は**名前 (キー) だけ**を持ち、実体のウィジェットは
# 各画面がここへ登録する。
#
#   画面側:   registry.register_targets({"clip.run_button": self.run_button, ...})
#   章の定義: Step(key="clip.run_button", ...)
#
# 弱参照で持つため、画面が閉じて破棄されれば自動で表から消える。
# 呼び忘れても落ちない (その段が飛ばされるだけ)。
import weakref

from ...utils.logger import get_logger

_logger = get_logger(__name__)

# キー → ウィジェット (弱参照)。破棄されたものは自動で消える
_targets = weakref.WeakValueDictionary()


# 部品をまとめて登録する (画面の _build_ui の末尾で呼ぶ)
# None や登録できないものは黙って無視する (画面の構築を絶対に妨げない)。
def register_targets(mapping):
    for key, widget in (mapping or {}).items():
        register(key, widget)


# 部品を 1 つ登録する
def register(key, widget):
    name = str(key or "").strip()
    if not name or widget is None:
        return False
    try:
        _targets[name] = widget
    except TypeError:
        # 弱参照できない相手 (まず無い) は諦める。例外は外へ出さない。
        _logger.debug("チュートリアル: 登録できない対象です (%s)", name)
        return False
    return True


# 登録済みの部品を返す (無ければ None)
def target(key):
    name = str(key or "").strip()
    if not name:
        return None
    return _targets.get(name)


# 表示されている部品を返す (無い / 隠れている場合は None)
#
# 「隠れている」= タブが切り替わっている・親が非表示。その段は飛ばす対象になる
# (resolve §5.3)。isVisible() を持たない相手でも落ちないようにしておく。
def visible_target(key):
    widget = target(key)
    if widget is None:
        return None
    try:
        if not widget.isVisible():
            return None
    except (AttributeError, RuntimeError):
        return None
    return widget


# ある画面 (最上位窓) に属する登録をまとめて外す
# 弱参照のため通常は不要だが、窓を使い回す画面のために口を用意しておく。
def forget_window(window):
    if window is None:
        return 0
    removed = 0
    for key in list(_targets.keys()):
        widget = _targets.get(key)
        if widget is None:
            continue
        try:
            if widget.window() is window:
                del _targets[key]
                removed += 1
        except (AttributeError, RuntimeError, KeyError):
            continue
    return removed


# 登録済みのキー一覧 (テストと調査用)
def keys():
    return sorted(_targets.keys())


# 表を空にする (テスト用)
def clear():
    _targets.clear()
