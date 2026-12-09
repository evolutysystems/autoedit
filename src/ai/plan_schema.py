# EditPlan / SceneEval / VideoPlan の形と既定 (docs/AiEditor/resolve1.md §7.2 / §8.1 / §9 / R6)
#
# ここは **AI と既存の編集エンジンの契約**である。AI の応答はここを通ってからでないと
# plan_validator / plan_applier へ入れない。
#
# 時間座標の規約 (§9.2。最重要):
#   ・scenes[].source_start / source_end   元 VOD の秒
#   ・subtitles[].source_start / source_end 元 VOD の秒
#   ・sounds[].offset_sec                  そのシーンの先頭からの相対秒
#   AI は Timeline 時間を一切知らない。素材時間・Timeline 時間への変換は plan_applier が行う。
#
# 列挙値は既存の実装と同じ値を持つ (timeline.model / modules.subtitle_animation)。
# ai/ は Qt 非依存であり、settings_window (PySide6 を引く) も timeline も import しない。
# そのため値は**写し**として持ち、食い違っていないことを tests/test_ai_plan_schema.py が見る。
import json
import os

from ..exceptions import AiPlanError
from ..i18n import tr
from ..utils.logger import get_logger

_logger = get_logger(__name__)

# EditPlan の書式の版 (§9.5)。未知の版は読まない。
PLAN_VERSION = 1

# 出力先 (§9.4)
TARGET_YOUTUBE_LONG = "youtube_long"
TARGET_YOUTUBE_SHORTS = "youtube_shorts"
TARGET_TIKTOK = "tiktok"
TARGETS = (TARGET_YOUTUBE_LONG, TARGET_YOUTUBE_SHORTS, TARGET_TIKTOK)

# 縦になる出力 (キャンバスの向きの既定を決める)
VERTICAL_TARGETS = (TARGET_YOUTUBE_SHORTS, TARGET_TIKTOK)

# シーンの役割 (§9.4)。長尺と短尺で使う値が違うが、検証では両方を許す
# (オープニングだけ長尺の語を使う構成なども通したいため)。
SCENE_ROLES = ("opening", "intro", "body", "climax", "ending",
               "hook", "context", "punchline")
DEFAULT_SCENE_ROLE = "body"

# ターゲットごとの既定の並び (§8.1)。planner が指示として渡し、検証では強制しない。
SECTION_ROLE_ORDER = {
    TARGET_YOUTUBE_LONG: ("opening", "intro", "body", "climax", "ending"),
    TARGET_YOUTUBE_SHORTS: ("hook", "context", "body", "punchline"),
    TARGET_TIKTOK: ("hook", "context", "body", "punchline"),
}

# テロップの役割 (§9.4)。線の上は own / sub / comment で、
# Timeline のモデルでは "streamer" / "sub" / "comment" である (model.DEFAULT_ROLE = "streamer")。
# 既定の名前を AI に書かせると揺れるため、plan 側は own に固定して写す。
TRACK_ROLE_OWN = "own"
TRACK_ROLE_SUB = "sub"
TRACK_ROLE_COMMENT = "comment"
TRACK_ROLES = (TRACK_ROLE_OWN, TRACK_ROLE_SUB, TRACK_ROLE_COMMENT)
DEFAULT_TRACK_ROLE = TRACK_ROLE_OWN
_TRACK_ROLE_TO_MODEL = {
    TRACK_ROLE_OWN: "streamer",
    TRACK_ROLE_SUB: "sub",
    TRACK_ROLE_COMMENT: "comment",
}

# テロップの動き (timeline.model.SUBTITLE_ANIMATIONS と同じ 12 種)。
# 廃止値・未知の値は "" (動かさない) へ落とす (§9.4 / design.md §5.4)。
ANIM_NONE = ""
ANIMATIONS = (
    "shake", "glow_in", "tsukkomi", "glow_blur", "shock1", "shock2",
    "shine", "poyon", "dive_tsukkomi", "double_jump",
    "black_blur_zoom_in", "black_blur_zoom_out",
)

# テロップ 1 本の行の揃え (timeline.model.SUBTITLE_ALIGNS)。"" = 設定に従う。
ALIGNS = ("left", "center", "right")

# 切り抜きの寄せ方 (§9.4)。face は blur の検出が有効なときだけ使える。
CROP_MODE_CENTER = "center"
CROP_MODES = (CROP_MODE_CENTER, "left", "right", "face")
DEFAULT_CROP_MODE = CROP_MODE_CENTER
# 切り抜きの拡大率の上限 (vertical.crop.max_scale の既定と同じ)。
CROP_SCALE_MIN = 1.0
CROP_SCALE_MAX = 2.0

# 素材の由来
SOURCE_KINDS = ("vod", "local")

# キャンバスの向き (modules.output_profile と同じ語)
ORIENTATION_LANDSCAPE = "landscape"
ORIENTATION_PORTRAIT = "portrait"
ORIENTATIONS = (ORIENTATION_LANDSCAPE, ORIENTATION_PORTRAIT)

# ベースクリップの拡大 (commands.ZoomBaseClip の min_zoom / max_zoom)
ZOOM_MIN = 0.1
ZOOM_MAX = 3.0

# シーン評価の軸 (§7.2)。単一の「面白さ」を聞かない。
SCORE_KEYS = ("funny", "surprise", "context_dependency", "first_time_clarity",
              "excitement", "shorts_fit", "long_fit", "standalone")
SCORE_MIN = 0
SCORE_MAX = 100
RECOMMENDED_USES = ("shorts", "long_hook", "long_body", "long_climax", "skip")

# ---- 採点スイープ (docs/AiEditor/resolve2.md §4 / §5) ------------------
#
# S1 の軸は S3 (scene_eval) の 8 軸とは**別物**である。混ぜない。
#   S1 … フレーム + 数値 + コメントだけで見る。目的は「候補を見つける」(再現率)
#   S3 … 文字起こしを読んだ上で見る。目的は「候補を選ぶ」(適合率)
SCAN_SCORE_KEYS = ("hook", "payoff", "emotion_delta", "surprise",
                   "clarity", "shareability", "drop_risk")
# 山の 3 点 (起こり → 山 → 落ち)。後段の「自然な編集」が切り位置に使う (§15)。
SCAN_BEAT_KEYS = ("setup", "hit", "settle")

# EditPlan を保存するときの拡張子 (§9.5)。プロジェクトの隣へ置く。
PLAN_SUFFIX = ".plan.json"
# シーン評価の保存先 (§7.2 末尾。再実行で呼び出しを減らす)
EVAL_SUFFIX = ".ai.json"
# AI 版のスナップショット (<project>.ai-base.json / §14.1)。
# 適用直後に 1 回だけ取る。人間の修正との差分の基準になる。
AI_BASE_SUFFIX = ".ai-base.json"


# ---- 検証の記録 ----------------------------------------------------------
#
# 「落とす・丸める」を黙って行わない (§10 の原則)。1 件 1 行で残し、
# 画面には件数だけを出す (§18.2)。本文 (テロップの文言など) は入れない。

# 記録の種類
ACTION_DEFAULT = "default"    # 既定へ丸めた
ACTION_CLAMP = "clamp"        # 範囲へ寄せた
ACTION_CUT = "cut"            # はみ出しを切った
ACTION_DROP = "drop"          # その要素を落とした
ACTION_SHIFT = "shift"        # 時刻をずらした
ACTION_WRAP = "wrap"          # 折り返した / 詰めた
ACTION_REFETCH = "refetch"    # 素材を取り直した
ACTION_ADD = "add"            # 要素を足した (ver18 resolve1 §7.2 の下限の埋め)

# 利用者の指示の判定 (ver16 resolve1 §4.3)
REQUEST_EDIT = "edit"
REQUEST_QUESTION = "question"
REQUEST_UNRELATED = "unrelated"
REQUEST_VERDICTS = (REQUEST_EDIT, REQUEST_QUESTION, REQUEST_UNRELATED)

# 「必ず残す区間」の規則をどう変えるか (形 B / §5.3)
KEEP_OFF = "off"
KEEP_DROP_KINDS = "drop_kinds"
KEEP_ONLY_KINDS = "only_kinds"
KEEP_ACTIONS = (KEEP_OFF, KEEP_DROP_KINDS, KEEP_ONLY_KINDS)

# 場面・セッション・時刻を名指しした指示 (形 D / ver17 resolve1 §4.1)。
# 「予選とスプリント決勝を残す」のような指示はここへ来る。形 B (keep) は
# **出来事の種類**だけを扱い、区間の名指しは形 D が受ける。
SPAN_KEEP_FULL = "keep_full"   # その区間ごと残す (優先① / 無音カットも掛けない)
SPAN_DROP = "drop"             # その区間ごと使わない
SPAN_PREFER = "prefer"         # 優先するが尺の都合で削ってよい (text_rules へ落ちる)
SPAN_ACTIONS = (SPAN_KEEP_FULL, SPAN_DROP, SPAN_PREFER)

# 区間の指し方 (§4.1)
MATCH_NAME = "name"            # 素材の地図の label と突き合わせる
MATCH_TIME = "time"            # start / end を直接指す
MATCH_KIND = "kind"            # 地図の kind (match / talk …) で指す
MATCH_BYS = (MATCH_NAME, MATCH_TIME, MATCH_KIND)


# 記録 1 件。where は "scenes[2].role" のような位置、detail は数値や列挙値だけ。
def note(check, where, action, detail=""):
    return {"check": str(check), "where": str(where),
            "action": str(action), "detail": str(detail)}


# 記録を 1 行のログ用文字列へ (本文は含まない)。
def format_notes(notes):
    return " / ".join(
        "{0} {1} {2}{3}".format(n["check"], n["where"], n["action"],
                                "=" + n["detail"] if n["detail"] else "")
        for n in notes or [])


# 落とした件数 (画面に出すのはこれだけ / §10 末尾)。
def dropped_count(notes):
    return sum(1 for n in notes or [] if n["action"] == ACTION_DROP)


# ---- EditPlan ------------------------------------------------------------

# 空の EditPlan を既定値つきで作る。手書きの plan を組むときの土台でもある (§21 の 4 番)。
def new_plan(target, source=None, duration_sec=0.0, orientation="",
             model="", generated_at="", provider="claude"):
    chosen = target if target in TARGETS else TARGET_YOUTUBE_LONG

    return {
        "plan_version": PLAN_VERSION,
        "generated": {"provider": str(provider or ""), "model": str(model or ""),
                      "at": str(generated_at or "")},
        "project": {
            "target": chosen,
            "source": _source_of(source),
            "canvas": {"orientation": orientation if orientation in ORIENTATIONS
                       else default_orientation(chosen)},
            "duration_sec": _round_sec(duration_sec),
        },
        "scenes": [],
        "subtitles": [],
        "sounds": [],
        "editing": {"subtitle": True, "vertical_crop": chosen in VERTICAL_TARGETS,
                    "sound_effects": True, "watermark": None},
        "notes": "",
    }


# ターゲットから既定のキャンバスの向きを決める (解決値は保存しない / §16)。
def default_orientation(target):
    return ORIENTATION_PORTRAIT if target in VERTICAL_TARGETS else ORIENTATION_LANDSCAPE


# Timeline のモデルが使う役割名へ写す (own → streamer)。
def model_track_role(value):
    return _TRACK_ROLE_TO_MODEL.get(_track_role(value), _TRACK_ROLE_TO_MODEL[DEFAULT_TRACK_ROLE])


# コメント役割か (動きを付けない対象 / §9.4)。
def is_comment_role(value):
    return _track_role(value) == TRACK_ROLE_COMMENT


# EditPlan の置き場所 (<project>.plan.json / §9.5)。
def plan_path_for(project_path):
    base = os.path.splitext(str(project_path or ""))[0]

    return base + PLAN_SUFFIX if base else ""


# シーン評価の置き場所 (<project>.ai.json / §7.2)。
def eval_path_for(project_path):
    base = os.path.splitext(str(project_path or ""))[0]

    return base + EVAL_SUFFIX if base else ""


# AI 版のスナップショットの置き場 (<project>.ai-base.json / §14.1)。
def base_path_for(project_path):
    base = os.path.splitext(str(project_path or ""))[0]

    return base + AI_BASE_SUFFIX if base else ""


# EditPlan を保存する。AI が何を意図したかの原本であり、必ず残す (§9.5 / §14)。
def save(plan, path):
    target = str(path or "")
    if not target:
        raise AiPlanError(tr("EditPlan の保存先が指定されていません。"))
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, target)

    return target


# EditPlan を読む。未知の版は読まない (§9.5)。
def load(path):
    try:
        with open(str(path or ""), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as e:
        raise AiPlanError(tr("EditPlan を読めませんでした。")) from e
    if not isinstance(data, dict):
        raise AiPlanError(tr("EditPlan の形が正しくありません。"))
    # 未知の版は読まない (§9.5)。新しい版の plan を古いクライアントが解釈しないため。
    _require_version(data.get("plan_version"))

    return data


# ---- 形の検証 (§10.1 V1〜V5) ---------------------------------------------
#
# V1 必須キーの有無・型              → AiPlanError (致命)
# V2 plan_version が既知か           → AiPlanError
# V3 列挙値 (§9.4)                   → 既定へ丸める
# V4 文字列長                        → plan_validator (設定の上限を見るため)
# V5 数値の範囲                      → clamp
#
# 素材との整合 (V6〜V15) は plan_validator が見る。ここは「読める形か」だけを見る。

# 音量の範囲の既定 (settings の timeline.sound_tracks.gain_min_db / gain_max_db と同じ値)。
# ai/ は settings_window を import しないため写しを持つ。実値は呼び出し側が渡す。
GAIN_MIN_DB = -40.0
GAIN_MAX_DB = 12.0


# EditPlan を正規化する。返り値は (正規化した plan, 記録).
#
# target を渡した場合はそれを正とする (呼び出し側が「どの出力向けに頼んだか」を知っている。
# モデルが別の target を書いても採用しない)。
def normalize(plan, target=None, gain_limits=None):
    if not isinstance(plan, dict):
        raise AiPlanError(tr("EditPlan の形が正しくありません。"))
    _require_version(plan.get("plan_version"))

    notes = []
    low, high = _gain_limits(gain_limits)
    project = plan.get("project")
    if not isinstance(project, dict):
        raise AiPlanError(tr("EditPlan に project がありません。"))

    chosen = _resolve_target(project.get("target"), target, notes)
    raw_scenes = plan.get("scenes")
    if not isinstance(raw_scenes, list):
        raise AiPlanError(tr("EditPlan に scenes がありません。"))

    scenes = []
    for index, raw in enumerate(raw_scenes):
        scene = _normalize_scene(raw, index, notes, low, high)
        if scene is not None:
            scenes.append(scene)
    if not scenes:
        raise AiPlanError(tr("EditPlan に使えるシーンがありません。"))
    scenes = _unique_ids(_ordered(scenes), notes)
    known_ids = {scene["id"] for scene in scenes}

    subtitles = []
    for index, raw in enumerate(plan.get("subtitles") or []):
        item = _normalize_subtitle(raw, index, known_ids, notes)
        if item is not None:
            subtitles.append(item)

    sounds = []
    for index, raw in enumerate(plan.get("sounds") or []):
        item = _normalize_sound(raw, index, known_ids, notes, low, high)
        if item is not None:
            sounds.append(item)

    normalized = {
        "plan_version": PLAN_VERSION,
        "generated": _generated_of(plan.get("generated")),
        "project": {
            "target": chosen,
            "source": _source_of(project.get("source")),
            "canvas": _canvas_of(project.get("canvas"), chosen, notes),
            "duration_sec": max(_round_sec(project.get("duration_sec")), 0.0),
        },
        "scenes": scenes,
        "subtitles": subtitles,
        "sounds": sounds,
        "editing": _editing_of(plan.get("editing"), chosen),
        "notes": _text(plan.get("notes")),
    }

    return normalized, notes


def _require_version(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise AiPlanError(tr("EditPlan の plan_version がありません。"))
    if value != PLAN_VERSION:
        # 未知の版は読まずに落とす (project_io と同じ作法 / §9.5)。
        raise AiPlanError(
            tr("EditPlan の版 {version} は読めません。").format(version=value))


def _resolve_target(value, requested, notes):
    if requested in TARGETS:
        if value != requested:
            notes.append(note("V3", "project.target", ACTION_DEFAULT, requested))

        return requested
    if value in TARGETS:
        return value

    raise AiPlanError(tr("EditPlan の target が不正です。"))


def _normalize_scene(raw, index, notes, gain_low, gain_high):
    where = "scenes[{0}]".format(index)
    if not isinstance(raw, dict):
        notes.append(note("V1", where, ACTION_DROP, "type"))

        return None
    start = _number(raw.get("source_start"))
    end = _number(raw.get("source_end"))
    if start is None or end is None:
        notes.append(note("V1", where, ACTION_DROP, "source_start/source_end"))

        return None

    role = raw.get("role")
    if role not in SCENE_ROLES:
        # 書かれていなかっただけなら記録しない (既定の採用は「直し」ではない)。
        if _text(role):
            notes.append(note("V3", where + ".role", ACTION_DEFAULT, DEFAULT_SCENE_ROLE))
        role = DEFAULT_SCENE_ROLE

    gain = _clamped(raw.get("gain_db"), gain_low, gain_high, 0.0,
                    notes, "V5", where + ".gain_db")

    return {
        "id": _scene_id(raw.get("id"), index),
        "source_start": _round_sec(start),
        "source_end": _round_sec(end),
        "role": role,
        "order": _order_of(raw.get("order"), index),
        "reason": _text(raw.get("reason")),
        "crop": _crop_of(raw.get("crop"), notes, where + ".crop"),
        "zoom": _zoom_of(raw.get("zoom"), notes, where + ".zoom"),
        "gain_db": gain,
        # 無音カットを掛けないシーン (ver18 resolve1 §2)。
        # 利用者が「カットせず残して」と言った場面を構成が印として返す。
        # 書かれなければ false = 従来と同一。
        "no_cut": bool(raw.get("no_cut", False)),
    }


def _normalize_subtitle(raw, index, known_ids, notes):
    where = "subtitles[{0}]".format(index)
    if not isinstance(raw, dict):
        notes.append(note("V1", where, ACTION_DROP, "type"))

        return None
    start = _number(raw.get("source_start"))
    end = _number(raw.get("source_end"))
    text = _text(raw.get("text"))
    if start is None or end is None or not text.strip():
        notes.append(note("V1", where, ACTION_DROP, "source_start/source_end/text"))

        return None

    scene_id = _text(raw.get("scene_id"))
    if scene_id not in known_ids:
        # 属するシーンが無いテロップは置き場所が決まらない (V11 の前段)。
        notes.append(note("V11", where + ".scene_id", ACTION_DROP, "unknown"))

        return None

    role = raw.get("track_role")
    if role not in TRACK_ROLES:
        if _text(role):
            notes.append(note("V3", where + ".track_role", ACTION_DEFAULT,
                              DEFAULT_TRACK_ROLE))
        role = DEFAULT_TRACK_ROLE

    animation = _animation_of(raw.get("animation"), role, notes, where + ".animation")
    align = raw.get("align")
    if align not in ALIGNS:
        if _text(align):
            notes.append(note("V3", where + ".align", ACTION_DEFAULT, ""))
        align = ""

    return {
        "scene_id": scene_id,
        "source_start": _round_sec(start),
        "source_end": _round_sec(end),
        "text": text,
        "track_role": role,
        "animation": animation,
        "fade_in": bool(raw.get("fade_in")),
        "fade_out": bool(raw.get("fade_out")),
        "color": _color_of(raw.get("color"), notes, where + ".color"),
        "align": align,
        "reason": _text(raw.get("reason")),
    }


def _normalize_sound(raw, index, known_ids, notes, gain_low, gain_high):
    where = "sounds[{0}]".format(index)
    if not isinstance(raw, dict):
        notes.append(note("V1", where, ACTION_DROP, "type"))

        return None
    preset = _text(raw.get("preset")).strip()
    offset = _number(raw.get("offset_sec"))
    if not preset or offset is None:
        notes.append(note("V1", where, ACTION_DROP, "preset/offset_sec"))

        return None
    scene_id = _text(raw.get("scene_id"))
    if scene_id not in known_ids:
        notes.append(note("V1", where + ".scene_id", ACTION_DROP, "unknown"))

        return None
    if os.path.sep in preset or "/" in preset or os.path.isabs(preset):
        # プリセット名だけを許す。パスを書かせない (§9.4 末尾)。
        notes.append(note("V3", where + ".preset", ACTION_DROP, "path"))

        return None

    return {
        "scene_id": scene_id,
        "offset_sec": max(_round_sec(offset), 0.0),
        "preset": preset,
        "gain_db": _clamped(raw.get("gain_db"), gain_low, gain_high, 0.0,
                            notes, "V5", where + ".gain_db"),
        "reason": _text(raw.get("reason")),
    }


# ---- 小さな変換 ----------------------------------------------------------

def _source_of(value):
    source = value if isinstance(value, dict) else {}
    kind = source.get("kind")

    return {
        "kind": kind if kind in SOURCE_KINDS else SOURCE_KINDS[0],
        "video_id": _text(source.get("video_id")),
        "path": _text(source.get("path")),
    }


def _canvas_of(value, target, notes):
    canvas = value if isinstance(value, dict) else {}
    orientation = canvas.get("orientation")
    if orientation not in ORIENTATIONS:
        orientation = default_orientation(target)
        if _text(canvas.get("orientation")):
            notes.append(note("V3", "project.canvas.orientation",
                              ACTION_DEFAULT, orientation))

    return {"orientation": orientation}


def _editing_of(value, target):
    editing = value if isinstance(value, dict) else {}
    watermark = editing.get("watermark")

    return {
        "subtitle": _flag(editing.get("subtitle"), True),
        "vertical_crop": _flag(editing.get("vertical_crop"), target in VERTICAL_TARGETS),
        "sound_effects": _flag(editing.get("sound_effects"), True),
        # 透かしは AI に決めさせない。None = 既存の設定のまま (§19)。
        "watermark": None if watermark is None else bool(watermark),
    }


def _generated_of(value):
    generated = value if isinstance(value, dict) else {}
    out = {
        "provider": _text(generated.get("provider")),
        "model": _text(generated.get("model")),
        "at": _text(generated.get("at")),
    }
    # 利用者が実行前に入力した指示 (ver16 resolve1 §7.1)。
    # 「なぜこの構成なのか」を後から読めるように控えるだけで、検証には使わない。
    request = _text(generated.get("user_request"))
    if request:
        out["user_request"] = request

    return out


def _scene_id(value, index):
    text = _text(value).strip()

    return text if text else "sc{0}".format(index + 1)


def _order_of(value, index):
    number = _number(value)

    return int(number) if number is not None else index + 1


# order のとおりに並べる。同じ order は書かれた順を保つ (安定ソート)。
def _ordered(scenes):
    ordered = sorted(enumerate(scenes), key=lambda pair: (pair[1]["order"], pair[0]))
    result = []
    for position, (_, scene) in enumerate(ordered):
        scene["order"] = position + 1
        result.append(scene)

    return result


# シーンの id は後続 (subtitles / sounds の scene_id) の宛先になる。
# 重なると宛先が決まらないため、2 つ目以降を付け替える。
def _unique_ids(scenes, notes):
    seen = set()
    for index, scene in enumerate(scenes):
        if scene["id"] in seen:
            renamed = "sc{0}_{1}".format(index + 1, len(seen))
            notes.append(note("V1", "scenes[{0}].id".format(index),
                              ACTION_DEFAULT, "duplicate"))
            scene["id"] = renamed
        seen.add(scene["id"])

    return scenes


def _crop_of(value, notes, where):
    crop = value if isinstance(value, dict) else {}
    mode = crop.get("mode")
    if mode not in CROP_MODES:
        if _text(mode):
            notes.append(note("V3", where + ".mode", ACTION_DEFAULT, DEFAULT_CROP_MODE))
        mode = DEFAULT_CROP_MODE

    return {
        "mode": mode,
        "scale": _clamped(crop.get("scale"), CROP_SCALE_MIN, CROP_SCALE_MAX, 1.0,
                          notes, "V5", where + ".scale"),
    }


def _zoom_of(value, notes, where):
    if not isinstance(value, dict):
        return None
    scale = _number(value.get("scale"))
    if scale is None:
        return None

    return {
        "scale": _clamped(scale, ZOOM_MIN, ZOOM_MAX, 1.0, notes, "V5", where + ".scale"),
        # x / y はキャンバス中心を原点とする正規化座標 (model.Transform と同じ)。
        "x": _clamped(value.get("x"), -1.0, 1.0, 0.0, notes, "V5", where + ".x"),
        "y": _clamped(value.get("y"), -1.0, 1.0, 0.0, notes, "V5", where + ".y"),
    }


def _animation_of(value, track_role, notes, where):
    text = _text(value).strip()
    if text and text not in ANIMATIONS:
        # 廃止値・未知の値は「動かさない」へ (design.md §5.4)。
        notes.append(note("V3", where, ACTION_DEFAULT, ANIM_NONE or "none"))

        return ANIM_NONE
    if text and track_role == TRACK_ROLE_COMMENT:
        # コメント役割はフェードしか効かない (背景の箱とアイコンが追従できない / §9.4)。
        notes.append(note("V3", where, ACTION_DEFAULT, "comment"))

        return ANIM_NONE

    return text


def _color_of(value, notes, where):
    text = _text(value).strip()
    if not text:
        return ""
    if len(text) == 7 and text.startswith("#") and _is_hex(text[1:]):
        return text.upper()
    notes.append(note("V3", where, ACTION_DEFAULT, "format"))

    return ""


def _is_hex(text):
    return all(ch in "0123456789abcdefABCDEF" for ch in text)


def _track_role(value):
    return value if value in TRACK_ROLES else DEFAULT_TRACK_ROLE


def _flag(value, default):
    return bool(value) if isinstance(value, bool) else bool(default)


def _text(value):
    return value if isinstance(value, str) else ""


# 数値だけを受ける (真偽値・文字列は受けない。AI に "12:34" を書かせない / §5.4)。
def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    return float(value)


def _round_sec(value):
    number = _number(value)

    return round(number, 3) if number is not None else 0.0


def _clamped(value, low, high, default, notes, check, where):
    number = _number(value)
    if number is None:
        return float(default)
    if number < low:
        notes.append(note(check, where, ACTION_CLAMP, "{0:g}".format(low)))

        return float(low)
    if number > high:
        notes.append(note(check, where, ACTION_CLAMP, "{0:g}".format(high)))

        return float(high)

    return round(number, 3)


def _gain_limits(limits):
    if isinstance(limits, (tuple, list)) and len(limits) == 2:
        low = _number(limits[0])
        high = _number(limits[1])
        if low is not None and high is not None and low < high:
            return low, high

    return GAIN_MIN_DB, GAIN_MAX_DB


# ---- SceneEval (§7.2) ----------------------------------------------------

# 軸が欠けたときの既定。0 にすると 1 軸の欠落で面白い場面が沈むため中立を置く。
DEFAULT_SCORE = 50
# 要約・理由の既定の上限 (ai.scene_eval.max_reason_chars と同じ値)。
DEFAULT_MAX_REASON_CHARS = 120


# シーン評価の応答を正規化する。返り値は (評価のリスト, 記録).
#
# candidate_count を渡すと、範囲外の candidate_index を落とす
# (モデルが存在しない候補を指しても素材が無い)。
def normalize_scene_eval(payload, candidate_count=0,
                         max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    notes = []
    raw_scenes = (payload or {}).get("scenes") if isinstance(payload, dict) else None
    if not isinstance(raw_scenes, list):
        raise AiPlanError(tr("シーン評価の応答に scenes がありません。"))

    scenes = []
    seen = set()
    for index, raw in enumerate(raw_scenes):
        where = "scenes[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("V1", where, ACTION_DROP, "type"))
            continue
        candidate = _number(raw.get("candidate_index"))
        if candidate is None:
            notes.append(note("V1", where, ACTION_DROP, "candidate_index"))
            continue
        candidate = int(candidate)
        if candidate < 0 or (candidate_count and candidate >= candidate_count):
            notes.append(note("V6", where + ".candidate_index", ACTION_DROP,
                              str(candidate)))
            continue
        if candidate in seen:
            # 同じ候補を 2 回評価してきたら後ろを捨てる (順位が決まらなくなる)。
            notes.append(note("V6", where + ".candidate_index", ACTION_DROP, "duplicate"))
            continue
        seen.add(candidate)

        scenes.append({
            "candidate_index": candidate,
            "start": _optional_sec(raw.get("start")),
            "end": _optional_sec(raw.get("end")),
            "scores": _scores_of(raw.get("scores"), notes, where + ".scores"),
            "summary": _shortened(raw.get("summary"), max_reason_chars,
                                  notes, where + ".summary"),
            "reason": _shortened(raw.get("reason"), max_reason_chars,
                                 notes, where + ".reason"),
            "needed_context": _needed_context_of(raw.get("needed_context"),
                                                 max_reason_chars, notes, where),
            "recommended_use": _recommended_use_of(raw.get("recommended_use"),
                                                   notes, where),
            "peak": _optional_sec(raw.get("peak")),
        })

    return scenes, notes


# 重み (ai.scene_eval.weights[用途]) と既存の採点から総合点を出す (§7.3)。
# 順位そのものを AI に作らせない = 再現性のため。
def rank_score(scores, weights, base_score=0.0, base_weight=0.0):
    total = 0.0
    for key in SCORE_KEYS:
        weight = _number((weights or {}).get(key))
        if weight is None:
            continue
        total += float(scores.get(key, DEFAULT_SCORE)) * weight
    base = _number(base_score) or 0.0

    return round(total + base * (_number(base_weight) or 0.0), 4)


def _scores_of(value, notes, where):
    source = value if isinstance(value, dict) else {}
    scores = {}
    for key in SCORE_KEYS:
        number = _number(source.get(key))
        if number is None:
            notes.append(note("V3", where + "." + key, ACTION_DEFAULT,
                              str(DEFAULT_SCORE)))
            scores[key] = float(DEFAULT_SCORE)
            continue
        scores[key] = _clamped(number, SCORE_MIN, SCORE_MAX, DEFAULT_SCORE,
                               notes, "V5", where + "." + key)

    return scores


def _needed_context_of(value, max_chars, notes, where):
    if not isinstance(value, dict):
        return None
    start = _number(value.get("start"))
    end = _number(value.get("end"))
    if start is None or end is None or end <= start:
        notes.append(note("V6", where + ".needed_context", ACTION_DROP, "range"))

        return None

    return {"start": _round_sec(start), "end": _round_sec(end),
            "why": _shortened(value.get("why"), max_chars, notes,
                              where + ".needed_context.why")}


def _recommended_use_of(value, notes, where):
    if not isinstance(value, list):
        return []
    uses = []
    for item in value:
        text = _text(item).strip()
        if text in RECOMMENDED_USES:
            if text not in uses:
                uses.append(text)
        elif text:
            notes.append(note("V3", where + ".recommended_use", ACTION_DROP, text))

    return uses


def _optional_sec(value):
    number = _number(value)

    return round(number, 3) if number is not None else None


def _shortened(value, max_chars, notes, where):
    text = _text(value).strip()
    limit = int(max_chars or 0)
    if limit > 0 and len(text) > limit:
        notes.append(note("V4", where, ACTION_WRAP, str(limit)))

        return text[:limit]

    return text


# ---- VideoPlan (§8.1) ----------------------------------------------------

# テロップの付け方 (ai.plan.subtitle_mode と同じ語)
#
# full : 本文も追加も AI に任せる
# key  : **本文と時刻は既存の文字起こしのまま**。AI は見た目だけ付ける (既定)
# none : テロップには触らせない
SUBTITLE_MODES = ("full", "key", "none")
DEFAULT_SUBTITLE_MODE = "key"


# 設定のテロップの扱いを正規化する。知らない語は既定へ落とす。
def subtitle_mode(value):
    mode = str(value or "").strip().lower()

    return mode if mode in SUBTITLE_MODES else DEFAULT_SUBTITLE_MODE
# SE の量。量だけを決めさせ、どの音かは sounds[].preset で指定させる (§9.4)。
SE_LEVELS = ("none", "light", "normal")
# BGM は受け口だけで適用しない (§19 の 4)。PDF の提案にだけ使う。
BGM_MODES = ("none", "calm", "upbeat")


# 構成案を正規化する。返り値は (VideoPlan, 記録).
def normalize_video_plan(payload, target, max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    if not isinstance(payload, dict):
        raise AiPlanError(tr("構成案の形が正しくありません。"))
    chosen = target if target in TARGETS else payload.get("target")
    if chosen not in TARGETS:
        raise AiPlanError(tr("構成案の target が不正です。"))

    notes = []
    sections = []
    for index, raw in enumerate(payload.get("sections") or []):
        where = "sections[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("V1", where, ACTION_DROP, "type"))
            continue
        start = _number(raw.get("start"))
        end = _number(raw.get("end"))
        if start is None or end is None:
            notes.append(note("V1", where, ACTION_DROP, "start/end"))
            continue
        role = raw.get("role")
        if role not in SCENE_ROLES:
            notes.append(note("V3", where + ".role", ACTION_DEFAULT, DEFAULT_SCENE_ROLE))
            role = DEFAULT_SCENE_ROLE
        scene_ref = _number(raw.get("scene_ref"))

        sections.append({
            "role": role,
            "scene_ref": int(scene_ref) if scene_ref is not None else None,
            "start": _round_sec(start),
            "end": _round_sec(end),
            "reason": _shortened(raw.get("reason"), max_reason_chars,
                                 notes, where + ".reason"),
            # 無音カットを掛けない場面 (ver18 resolve1 §2)。
            # EditPlan の scenes[].no_cut へ引き継がれる
            "no_cut": bool(raw.get("no_cut", False)),
        })
    if not sections:
        raise AiPlanError(tr("構成案に使える区間がありません。"))

    return {
        "target": chosen,
        "title": _shortened(payload.get("title"), max_reason_chars, notes, "title"),
        "concept": _shortened(payload.get("concept"), max_reason_chars, notes, "concept"),
        "duration_sec": max(_round_sec(payload.get("duration_sec")), 0.0),
        "sections": sections,
        "direction": _direction_of(payload.get("direction"), chosen, notes),
    }, notes


def _direction_of(value, target, notes):
    source = value if isinstance(value, dict) else {}
    subtitle = source.get("subtitle")
    if subtitle not in SUBTITLE_MODES:
        if _text(subtitle):
            notes.append(note("V3", "direction.subtitle", ACTION_DEFAULT, "full"))
        subtitle = "full"
    effects = source.get("sound_effects")
    if effects not in SE_LEVELS:
        if _text(effects):
            notes.append(note("V3", "direction.sound_effects", ACTION_DEFAULT, "light"))
        effects = "light"
    bgm = source.get("bgm")
    if bgm not in BGM_MODES:
        bgm = "none"

    emphasis = []
    for item in source.get("emphasis_scenes") or []:
        number = _number(item)
        if number is not None and int(number) not in emphasis:
            emphasis.append(int(number))

    return {
        "subtitle": subtitle,
        "emphasis_scenes": emphasis,
        "sound_effects": effects,
        # 適用しない (§19 の 4)。PDF の提案にだけ使う。
        "bgm": bgm,
        "vertical_crop": _flag(source.get("vertical_crop"), target in VERTICAL_TARGETS),
    }


# ---- 構造化出力のスキーマ (§6.2 の schema) -------------------------------
#
# ここで作った形をそのままサーバーへ送り、サーバーが Claude の構造化出力へ渡す。
# 定数から組み立てるため、§9.4 の列挙値とスキーマが食い違うことがない。
# それでもモデルが外した場合は ai_invalid_output として 1 回だけ作り直す (§6.2 追補 A3)。

def _obj(properties, required):
    return {"type": "object", "additionalProperties": False,
            "required": list(required), "properties": properties}


def _enum(values, nullable=False):
    schema = {"type": "string", "enum": list(values)}

    return schema if not nullable else {"anyOf": [schema, {"type": "null"}]}


def _num(minimum=None, maximum=None):
    schema = {"type": "number"}
    if minimum is not None:
        schema["minimum"] = minimum
    if maximum is not None:
        schema["maximum"] = maximum

    return schema


def _array(items):
    return {"type": "array", "items": items}


# 構造化出力 (Anthropic の JSON Schema のサブセット) が受け付けないキーワード。
# 残すと 400 になり、AI の呼び出しが丸ごと落ちる (2026-11-24 の調査):
#   "output_config.format.schema: For 'integer' type, properties maximum, minimum
#    are not supported"
#   "output_config.format.schema: For 'number' type, property 'minimum' is not
#    supported"
# enum / const / anyOf / allOf / $ref / 文字列の format は使える。
_UNSUPPORTED_SCHEMA_KEYS = frozenset({
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern",
    "minItems", "maxItems", "uniqueItems",
})

# 項目名が入る鍵。ここの鍵はキーワードではないため消さない
# ("maxLength" という名前の項目を消してしまわないように / 入れ子は辿る)。
_SCHEMA_NAME_MAPS = ("properties", "$defs", "definitions")


# 送れる形へ落とした写しを返す (引数の dict は変えない)。送信の直前に通すこと。
#
# 上限・下限や文字数は落ちるが、受け取り側の正規化 (_shortened / scores の
# クランプ / _priority_of) と plan_validator が同じ範囲を守るため結果は変わらない。
# スキーマを足したときに 400 で全滅しないよう、守りを 1 か所へ寄せてある。
def sanitize_for_api(schema):
    if isinstance(schema, list):
        return [sanitize_for_api(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    cleaned = {}
    for key, value in schema.items():
        if key in _UNSUPPORTED_SCHEMA_KEYS:
            continue
        if key in _SCHEMA_NAME_MAPS and isinstance(value, dict):
            cleaned[key] = {name: sanitize_for_api(item)
                            for name, item in value.items()}
        else:
            cleaned[key] = sanitize_for_api(value)

    return cleaned


# シーン評価 (§7.2) の期待する応答。
def scene_eval_schema(candidate_count=0, max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    # integer へ minimum / maximum は付けない。Anthropic の構造化出力が
    # "For 'integer' type, properties maximum, minimum are not supported" で
    # 400 を返し、呼び出しが丸ごと落ちる (2026-11-24 の調査)。
    # 範囲は候補の照合側で守る (context_builder.candidate() が未知の index へ
    # None を返し、scene_finder が読み飛ばす)。candidate_count は呼び出し側の
    # 都合で引数に残すが、スキーマへは出さない。
    index_schema = {"type": "integer"}
    text_schema = {"type": "string", "maxLength": int(max_reason_chars or 0) or 120}
    scores = _obj({key: _num(SCORE_MIN, SCORE_MAX) for key in SCORE_KEYS}, SCORE_KEYS)

    scene = _obj({
        "candidate_index": index_schema,
        "start": _num(0),
        "end": _num(0),
        "scores": scores,
        "summary": text_schema,
        "reason": text_schema,
        "needed_context": _obj({"start": _num(0), "end": _num(0), "why": text_schema},
                               ("start", "end", "why")),
        "recommended_use": _array(_enum(RECOMMENDED_USES)),
        "peak": _num(0),
    }, ("candidate_index", "start", "end", "scores", "summary", "reason"))

    return _obj({"scenes": _array(scene)}, ("scenes",))


# 利用者が実行前に入力した指示の判定 (ver16 resolve1 §4.3) の期待する応答。
#
# **スキーマは指示の内容で変えない** (前置きと同じくキャッシュの前方一致に含まれる)。
# 変えられる設定の一覧は payload の settable で見せる。
def user_request_schema(max_reason_chars=DEFAULT_MAX_REASON_CHARS, max_rule_chars=120):
    reason = {"type": "string", "maxLength": int(max_reason_chars or 0) or 60}
    rule = {"type": "string", "maxLength": int(max_rule_chars or 0) or 120}
    keep = _obj({
        "action": {"type": "string"},
        "kinds": _array({"type": "string"}),
    }, ("action",))
    setting = _obj({
        "key": {"type": "string"},
        # 値は真偽・数値・文字列・文字列の配列を取る (設定の鍵によって違う)。
        # 構造化出力は oneOf を許さないため文字列で受け、user_request 側で型を当てる。
        "value": {"type": "string"},
        "why": reason,
    }, ("key", "value"))
    # 形 D (ver17 resolve1 §4.1)。区間の名指しはここへ来る。
    # by="name" のとき value は地図の見出しの語、by="time" のとき start / end を使う。
    match = _obj({
        "by": {"type": "string"},
        "value": {"type": "string"},
        "start": _num(0),
        "end": _num(0),
    }, ("by",))
    span = _obj({
        "action": {"type": "string"},
        "match": match,
        "why": reason,
    }, ("action", "match"))

    return _obj({
        "verdict": {"type": "string"},
        "reason": reason,
        "text_rules": _array(rule),
        "keep": keep,
        "settings": _array(setting),
        "spans": _array(span),
    }, ("verdict", "reason"))


# 判定の応答を正規化する。返り値は (判定の辞書, 記録)。
#
# verdict が edit 以外のときは指示を一切読まない (拒否なので中身は要らない)。
# text_rules は件数と長さで切り、keep は決まった語だけを通す。
# settings は**鍵の検査を user_request.py が行う** (許可リストを持つのがあちら)。
def normalize_user_request(payload, max_rules=5, max_reason_chars=DEFAULT_MAX_REASON_CHARS,
                           max_rule_chars=120, keep_kinds=(), max_spans=8):
    notes = []
    data = payload if isinstance(payload, dict) else {}
    verdict = str(data.get("verdict", "") or "").strip().lower()
    if verdict not in REQUEST_VERDICTS:
        notes.append(note("U1", "verdict", ACTION_DROP, verdict or "empty"))
        verdict = REQUEST_UNRELATED
    limit = int(max_reason_chars or 0) or 60
    reason = str(data.get("reason", "") or "")[:limit]

    out = {"verdict": verdict, "reason": reason, "text_rules": [], "keep": None,
           "settings": [], "spans": []}
    if verdict != REQUEST_EDIT:
        return out, notes

    rule_limit = int(max_rule_chars or 0) or 120
    for index, raw in enumerate(data.get("text_rules") or []):
        where = "text_rules[{0}]".format(index)
        text = str(raw or "").strip()
        if not text:
            notes.append(note("U2", where, ACTION_DROP, "empty"))
            continue
        if len(out["text_rules"]) >= max(int(max_rules or 0), 0):
            notes.append(note("U2", where, ACTION_DROP, "max_rules"))
            continue
        if len(text) > rule_limit:
            text = text[:rule_limit]
            notes.append(note("U2", where, ACTION_CUT, "length"))
        out["text_rules"].append(text)

    keep = data.get("keep")
    if isinstance(keep, dict):
        action = str(keep.get("action", "") or "").strip().lower()
        allowed = {str(k) for k in (keep_kinds or [])}
        kinds = []
        for raw in keep.get("kinds") or []:
            kind = str(raw or "").strip().lower()
            if not kind or (allowed and kind not in allowed) or kind in kinds:
                notes.append(note("U3", "keep.kinds", ACTION_DROP, kind or "empty"))
                continue
            kinds.append(kind)
        if action == KEEP_OFF:
            out["keep"] = {"action": KEEP_OFF, "kinds": []}
        elif action in (KEEP_DROP_KINDS, KEEP_ONLY_KINDS) and kinds:
            out["keep"] = {"action": action, "kinds": kinds}
        elif action:
            notes.append(note("U3", "keep.action", ACTION_DROP, action))

    for index, raw in enumerate(data.get("settings") or []):
        where = "settings[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("U4", where, ACTION_DROP, "type"))
            continue
        key = str(raw.get("key", "") or "").strip()
        if not key:
            notes.append(note("U4", where, ACTION_DROP, "key"))
            continue
        out["settings"].append({"key": key, "value": raw.get("value"),
                                "why": str(raw.get("why", "") or "")[:limit]})

    # 形 D 区間の名指し (ver17 resolve1 §4.1)。
    # **秒への突き合わせはここで行わない** (地図ができるのは VOD 取得後)。
    # ここは「使える形になっているか」だけを見る。
    for index, raw in enumerate(data.get("spans") or []):
        where = "spans[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("U5", where, ACTION_DROP, "type"))
            continue
        if len(out["spans"]) >= max(int(max_spans or 0), 0):
            notes.append(note("U5", where, ACTION_DROP, "max_spans"))
            continue
        action = str(raw.get("action", "") or "").strip().lower()
        if action not in SPAN_ACTIONS:
            notes.append(note("U5", where + ".action", ACTION_DROP, action or "empty"))
            continue
        match = raw.get("match") if isinstance(raw.get("match"), dict) else {}
        by = str(match.get("by", "") or "").strip().lower()
        if by not in MATCH_BYS:
            notes.append(note("U5", where + ".match.by", ACTION_DROP, by or "empty"))
            continue
        value = str(match.get("value", "") or "").strip()
        start, end = _number(match.get("start")), _number(match.get("end"))
        if by == MATCH_TIME:
            # 時刻は両方そろって前後が正しいときだけ使う
            if start is None or end is None or float(end) <= float(start):
                notes.append(note("U5", where + ".match", ACTION_DROP, "time"))
                continue
        elif not value:
            notes.append(note("U5", where + ".match.value", ACTION_DROP, "empty"))
            continue
        span = {"action": action, "match": {"by": by, "value": value},
                "why": str(raw.get("why", "") or "")[:limit]}
        if by == MATCH_TIME:
            span["match"]["start"] = round(float(start), 3)
            span["match"]["end"] = round(float(end), 3)
        out["spans"].append(span)

    return out, notes


# ゲーム名からジャンルを当てる (ver15 resolve1 §4.3) の期待する応答。
def classify_genre_schema():
    return _obj({"genre": {"type": "string"}, "confidence": _num(0, 1)},
                ("genre", "confidence"))


# ジャンルの応答を正規化する。選択肢の外・unknown は None。
#
# 確信度の下限は archive/category.py 側で見る (設定値を持つのがあちら)。
def normalize_genre(payload, choices=()):
    data = payload if isinstance(payload, dict) else {}
    genre = str(data.get("genre", "") or "").strip().lower()
    if choices and genre not in {str(c) for c in choices}:
        return None
    confidence = _number(data.get("confidence"))
    confidence = 1.0 if confidence is None else max(min(float(confidence), 1.0), 0.0)

    return {"genre": genre, "confidence": round(confidence, 3)}


# 名指しの語を素材の地図へ当てる 2 段目の応答 (ver18 resolve1 §4.2)。
#
# 鍵が可変の辞書はスキーマで書けないため、**配列で受けて辞書へ畳む**。
def resolve_spans_schema():
    item = _obj({"value": {"type": "string"},
                 "indexes": _array({"type": "integer", "minimum": 0})},
                ("value", "indexes"))

    return _obj({"matches": _array(item)}, ("matches",))


# 2 段目の応答を {"語": [index, ...]} へ正規化する。
#
# ・`values` を渡すと、**聞いた語以外は捨てる** (AI に語を作らせない)。
# ・`count` を渡すと、地図の件数の外を指す番号を捨てる (新しい秒を作らせない)。
# ・当てはまりが空の語は鍵ごと落とす (missing のまま確認へ出す)。
def normalize_resolved_spans(payload, values=(), count=0):
    data = payload if isinstance(payload, dict) else {}
    wanted = {str(name) for name in (values or [])}
    limit = int(count or 0)
    out = {}
    for item in (data.get("matches") or []):
        if not isinstance(item, dict):
            continue
        value = str(item.get("value", "") or "").strip()
        if not value or (wanted and value not in wanted):
            continue
        picked = []
        for index in (item.get("indexes") or []):
            try:
                number = int(index)
            except (TypeError, ValueError):
                continue
            if number < 0 or (limit > 0 and number >= limit):
                continue
            if number not in picked:
                picked.append(number)
        if picked:
            out.setdefault(value, []).extend(
                number for number in picked if number not in out.get(value, []))

    return out


# 映像イベント検出 (ver15 resolve1 §6.3.3) の期待する応答。
#
# **スキーマはジャンルごとに変えない** (前置きと同じくキャッシュの前方一致に含まれる)。
# 拾う種類は payload の event_kinds で見せ、ここでは文字列として受ける。
def event_scan_schema(max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    why_schema = {"type": "string", "maxLength": int(max_reason_chars or 0) or 60}
    event = _obj({
        "kind": {"type": "string"},
        "at": _num(0),
        "start": _num(0),
        "end": _num(0),
        "confidence": _num(0, 1),
        "why": why_schema,
    }, ("kind", "at", "confidence"))

    return _obj({"events": _array(event)}, ("events",))


# 映像イベントの応答を正規化する。返り値は (出来事の一覧, 記録)。
#
# 区間 [chunk_start, chunk_end] の外と、確信度の足りないものは捨てる
# (AI に新しい時刻を作らせない / normalize_scan と同じ規約)。
# kinds を渡すと、その種類以外を落とす (ジャンルで決めた種類だけを受ける)。
def normalize_events(payload, chunk_start, chunk_end, min_confidence=0.0, kinds=None,
                     max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    notes = []
    raw_events = (payload or {}).get("events") if isinstance(payload, dict) else None
    if not isinstance(raw_events, list):
        raise AiPlanError(tr("映像イベントの応答に events がありません。"))

    low = float(chunk_start)
    high = float(chunk_end)
    allowed = {str(k) for k in (kinds or [])}
    events = []
    for index, raw in enumerate(raw_events):
        where = "events[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("E1", where, ACTION_DROP, "type"))
            continue
        kind = str(raw.get("kind", "") or "").strip().lower()
        if not kind or (allowed and kind not in allowed):
            notes.append(note("E1", where, ACTION_DROP, "kind"))
            continue
        at = _number(raw.get("at"))
        if at is None:
            notes.append(note("E1", where, ACTION_DROP, "at"))
            continue
        at = float(at)
        if at < low or at > high:
            notes.append(note("E2", where, ACTION_DROP, "range"))
            continue
        confidence = _number(raw.get("confidence"))
        confidence = 1.0 if confidence is None else max(min(float(confidence), 1.0), 0.0)
        if confidence < float(min_confidence or 0.0):
            notes.append(note("E3", where, ACTION_DROP, "confidence"))
            continue
        start = _number(raw.get("start"))
        end = _number(raw.get("end"))
        start = at if start is None else max(min(float(start), high), low)
        end = at if end is None else max(min(float(end), high), low)
        if end < start:
            start, end = end, start
        why = str(raw.get("why", "") or "")
        limit = int(max_reason_chars or 0) or 60
        if len(why) > limit:
            why = why[:limit]
            notes.append(note("E4", where, ACTION_CUT, "why"))
        events.append({"kind": kind, "at": _round_sec(at), "start": _round_sec(start),
                       "end": _round_sec(end), "confidence": round(confidence, 3),
                       "why": why})
    events.sort(key=lambda e: e["at"])

    return events, notes


# 採点スイープ (§4.4) の期待する応答。
#
# **スキーマは区間ごとに変えない** (前置きと同じくキャッシュの前方一致に含まれる /
# resolve1.md §6.4)。チャンクの位置は payload で見せる。
# integer へ minimum / maximum は付けない (構造化出力が 400 を返す / scene_eval_schema と同じ)。
def scene_scan_schema(max_title_chars=DEFAULT_MAX_REASON_CHARS,
                      max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    title_schema = {"type": "string", "maxLength": int(max_title_chars or 0) or 30}
    why_schema = {"type": "string", "maxLength": int(max_reason_chars or 0) or 120}
    scores = _obj({key: _num(SCORE_MIN, SCORE_MAX) for key in SCAN_SCORE_KEYS},
                  SCAN_SCORE_KEYS)
    beats = _obj({key: _num(0) for key in SCAN_BEAT_KEYS}, SCAN_BEAT_KEYS)
    evidence = _obj({"frames": _array(_num(0)), "comments": {"type": "integer"}},
                    ("frames", "comments"))

    moment = _obj({
        "start": _num(0),
        "end": _num(0),
        "peak": _num(0),
        "beats": beats,
        "scores": scores,
        "title_line": title_schema,
        "why": why_schema,
        "evidence": evidence,
    }, ("start", "end", "peak", "scores", "title_line", "why"))
    # 素材の地図 (ver17 resolve1 §3.3)。**同じ呼び出しに同梱する**ので費用は増えない。
    # label は画面に出ている語を写させる (作らせない)。
    segment = _obj({
        "start": _num(0),
        "end": _num(0),
        "label": title_schema,
        "kind": {"type": "string"},
        "confidence": _num(0, 1),
    }, ("start", "end", "kind"))

    return _obj({"moments": _array(moment), "segments": _array(segment)},
                ("moments",))


# 採点スイープの応答を正規化する。返り値は (山の一覧, 記録)。
#
# 区間 [chunk_start, chunk_end] の外は捨てる。AI に新しい時刻を作らせないため
# であり、ここを緩めると「見ていない場面の山」が混ざる。
# 値の欠けは**丸めて残す** (落とさない)。モデルの出力を信用しきらない。
def normalize_scan(payload, chunk_start, chunk_end, min_sec=0.0, max_sec=0.0,
                   max_title_chars=DEFAULT_MAX_REASON_CHARS,
                   max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    notes = []
    raw_moments = (payload or {}).get("moments") if isinstance(payload, dict) else None
    if not isinstance(raw_moments, list):
        raise AiPlanError(tr("採点スイープの応答に moments がありません。"))

    low = float(chunk_start)
    high = float(chunk_end)
    moments = []
    for index, raw in enumerate(raw_moments):
        where = "moments[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("S1", where, ACTION_DROP, "type"))
            continue
        start = _number(raw.get("start"))
        end = _number(raw.get("end"))
        if start is None or end is None:
            notes.append(note("S1", where, ACTION_DROP, "start/end"))
            continue
        start = max(min(float(start), high), low)
        end = max(min(float(end), high), low)
        if end - start <= 0:
            notes.append(note("S2", where, ACTION_DROP, "range"))
            continue
        end = _capped_end(start, end, min_sec, max_sec, notes, where)
        if end is None:
            continue

        moments.append({
            "start": _round_sec(start),
            "end": _round_sec(end),
            "peak": _peak_of(raw.get("peak"), start, end),
            "beats": _beats_of(raw.get("beats"), start, end),
            "scores": _scan_scores_of(raw.get("scores"), notes, where + ".scores"),
            "title_line": _shortened(raw.get("title_line"), max_title_chars,
                                     notes, where + ".title_line"),
            "why": _shortened(raw.get("why"), max_reason_chars,
                              notes, where + ".why"),
            "evidence": _evidence_of(raw.get("evidence")),
        })

    return moments, notes


# 場面の区切り (素材の地図) を正規化する。返り値は (区間の一覧, 記録)。
#
# moments と同じく**チャンクの外は捨てる** (見ていない場面の名前を作らせない)。
# label は「画面に出ている語の写し」であり、空でもよい (kind だけ残る)。
# 区間の数は max_segments で切る。重なりは _merge_segments が畳む。
def normalize_segments(payload, chunk_start, chunk_end, max_segments=40,
                       min_sec=0.0, max_label_chars=DEFAULT_MAX_REASON_CHARS):
    notes = []
    raw_segments = (payload or {}).get("segments") if isinstance(payload, dict) else None
    if not isinstance(raw_segments, list):
        return [], notes            # 地図が無くても採点は続ける (§3.5)

    low, high = float(chunk_start), float(chunk_end)
    out = []
    for index, raw in enumerate(raw_segments):
        where = "segments[{0}]".format(index)
        if not isinstance(raw, dict):
            notes.append(note("M1", where, ACTION_DROP, "type"))
            continue
        if len(out) >= max(int(max_segments or 0), 0):
            notes.append(note("M1", where, ACTION_DROP, "max_segments"))
            continue
        start, end = _number(raw.get("start")), _number(raw.get("end"))
        if start is None or end is None:
            notes.append(note("M1", where, ACTION_DROP, "start/end"))
            continue
        start = max(min(float(start), high), low)
        end = max(min(float(end), high), low)
        if end - start <= max(float(min_sec or 0.0), 0.0):
            notes.append(note("M2", where, ACTION_DROP, "range"))
            continue
        out.append({
            "start": _round_sec(start),
            "end": _round_sec(end),
            "label": _shortened(raw.get("label"), max_label_chars, notes,
                                where + ".label") or "",
            "kind": str(raw.get("kind", "") or "").strip().lower() or "unknown",
            "confidence": round(max(min(float(_number(raw.get("confidence")) or 1.0),
                                        1.0), 0.0), 3),
        })
    out.sort(key=lambda item: item["start"])

    return out, notes


# 山の長さを min_sec〜max_sec へ収める。短すぎるものは落とす (切り出す意味が無い)。
def _capped_end(start, end, min_sec, max_sec, notes, where):
    minimum = float(min_sec or 0.0)
    maximum = float(max_sec or 0.0)
    if minimum > 0 and end - start < minimum:
        notes.append(note("S3", where, ACTION_DROP, "short"))

        return None
    if maximum > 0 and end - start > maximum:
        notes.append(note("S3", where, ACTION_CLAMP, "{0:g}".format(maximum)))

        return start + maximum

    return end


# 山の位置。範囲外・欠落は中央へ寄せる (後段がフックの位置に使うため必ず入れる)。
def _peak_of(value, start, end):
    number = _number(value)
    if number is None or not (start <= number <= end):
        return _round_sec((start + end) / 2.0)

    return _round_sec(number)


# 起こり → 山 → 落ち。欠けたら区間から組み立てる (後段が必ず読めるようにする)。
def _beats_of(value, start, end):
    source = value if isinstance(value, dict) else {}
    beats = {}
    for key, fallback in (("setup", start),
                          ("hit", (start + end) / 2.0),
                          ("settle", end)):
        number = _number(source.get(key))
        if number is None or not (start <= number <= end):
            number = fallback
        beats[key] = _round_sec(number)
    # 順序が崩れていたら並べ直す (setup <= hit <= settle)
    ordered = sorted(beats.values())

    return dict(zip(SCAN_BEAT_KEYS, ordered))


def _scan_scores_of(value, notes, where):
    source = value if isinstance(value, dict) else {}
    scores = {}
    for key in SCAN_SCORE_KEYS:
        scores[key] = _clamped(source.get(key), SCORE_MIN, SCORE_MAX, 0,
                               notes, "S4", where + "." + key)

    return scores


# 根拠 (どのフレーム・何件のコメントを見たか)。レビュー PDF で人が検算するために残す。
def _evidence_of(value):
    source = value if isinstance(value, dict) else {}
    frames = [_round_sec(item) for item in (source.get("frames") or [])
              if _number(item) is not None]
    comments = _number(source.get("comments"))

    return {"frames": frames, "comments": int(comments or 0)}


# 重み (ai.scan.weights[用途]) から山の総合点を出す (§5.3)。
# AI に順位そのものを作らせない (resolve1.md §7.3 と同じ決まり)。
def scan_score(scores, weights):
    total = 0.0
    for key in SCAN_SCORE_KEYS:
        total += float((scores or {}).get(key, 0.0)) * float((weights or {}).get(key, 0.0))

    return round(max(min(total, float(SCORE_MAX)), 0.0), 3)


# 構成案 (§8.1) の期待する応答。
# **スキーマは出力先ごとに変えない。** スキーマは前置きと同じくキャッシュの
# 前方一致に含まれる (実測: 前置きが同じでもスキーマが違うと cache_read=0 /
# 2026-11-24)。出力先ごとに role や target の列挙を絞ると、3 出力先の呼び出しが
# 別々の entry になりキャッシュへ乗らない。
#
# 役割の並びは「指示として渡し、検証では強制しない」もの (SECTION_ROLE_ORDER の
# 註) なので、planner が payload の section_roles と前置きで伝える。
# target はここで絞らなくても normalize_video_plan が呼び出し側の指定を正とする。
#
# 引数 target は呼び出し側の読みやすさのために残すが、スキーマには出さない
# (出せばキャッシュが出力先ごとに分かれる)。
def video_plan_schema(target=None, max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    text_schema = {"type": "string", "maxLength": int(max_reason_chars or 0) or 120}
    roles = SCENE_ROLES

    section = _obj({
        "role": _enum(roles),
        "scene_ref": {"type": "integer"},
        "start": _num(0),
        "end": _num(0),
        "reason": text_schema,
        # 無音カットを掛けない場面 (ver18 resolve1 §2)。
        # **required へは入れない** (書かれなければ false = 従来と同一)
        "no_cut": {"type": "boolean"},
    }, ("role", "scene_ref", "start", "end", "reason"))

    direction = _obj({
        "subtitle": _enum(SUBTITLE_MODES),
        "emphasis_scenes": _array({"type": "integer"}),
        "sound_effects": _enum(SE_LEVELS),
        "bgm": _enum(BGM_MODES),
        "vertical_crop": {"type": "boolean"},
    }, ("subtitle", "emphasis_scenes", "sound_effects", "bgm", "vertical_crop"))

    return _obj({
        "target": _enum(TARGETS),
        "title": text_schema,
        "concept": text_schema,
        "duration_sec": _num(0),
        "sections": _array(section),
        "direction": direction,
    }, ("target", "title", "concept", "duration_sec", "sections", "direction"))


# EditPlan (§9.1) の期待する応答。
# こちらも出力先ごとに変えない (video_plan_schema と同じ理由 / §6.4)。
def edit_plan_schema(target=None, max_reason_chars=DEFAULT_MAX_REASON_CHARS):
    text_schema = {"type": "string", "maxLength": int(max_reason_chars or 0) or 120}

    scene = _obj({
        "id": {"type": "string", "maxLength": 32},
        "source_start": _num(0),
        "source_end": _num(0),
        "role": _enum(SCENE_ROLES),
        "order": {"type": "integer"},
        "reason": text_schema,
        "crop": _obj({"mode": _enum(CROP_MODES),
                      "scale": _num(CROP_SCALE_MIN, CROP_SCALE_MAX)}, ("mode", "scale")),
        "zoom": {"anyOf": [
            _obj({"scale": _num(ZOOM_MIN, ZOOM_MAX), "x": _num(-1.0, 1.0),
                  "y": _num(-1.0, 1.0)}, ("scale", "x", "y")),
            {"type": "null"}]},
        "gain_db": _num(GAIN_MIN_DB, GAIN_MAX_DB),
        # 無音カットを掛けないシーン (ver18 resolve1 §2)。
        # **required へは入れない** (書かれなければ false = 従来と同一)。
        "no_cut": {"type": "boolean"},
    }, ("id", "source_start", "source_end", "role", "order", "reason"))

    subtitle = _obj({
        "scene_id": {"type": "string", "maxLength": 32},
        "source_start": _num(0),
        "source_end": _num(0),
        "text": {"type": "string"},
        "track_role": _enum(TRACK_ROLES),
        "animation": _enum(("",) + ANIMATIONS),
        "fade_in": {"type": "boolean"},
        "fade_out": {"type": "boolean"},
        "color": {"type": "string"},
        "align": _enum(("",) + ALIGNS),
        "reason": text_schema,
    }, ("scene_id", "source_start", "source_end", "text", "track_role", "animation"))

    sound = _obj({
        "scene_id": {"type": "string", "maxLength": 32},
        "offset_sec": _num(0),
        "preset": {"type": "string", "maxLength": 64},
        "gain_db": _num(GAIN_MIN_DB, GAIN_MAX_DB),
        "reason": text_schema,
    }, ("scene_id", "offset_sec", "preset", "gain_db"))

    return _obj({
        "plan_version": _enum_int(PLAN_VERSION),
        "project": _obj({
            "target": _enum(TARGETS),
            "source": _obj({"kind": _enum(SOURCE_KINDS),
                            "video_id": {"type": "string"},
                            "path": {"type": "string"}}, ("kind",)),
            "canvas": _obj({"orientation": _enum(ORIENTATIONS)}, ("orientation",)),
            "duration_sec": _num(0),
        }, ("target", "canvas", "duration_sec")),
        "scenes": _array(scene),
        "subtitles": _array(subtitle),
        "sounds": _array(sound),
        "editing": _obj({"subtitle": {"type": "boolean"},
                         "vertical_crop": {"type": "boolean"},
                         "sound_effects": {"type": "boolean"}},
                        ("subtitle", "vertical_crop", "sound_effects")),
        "notes": {"type": "string"},
    }, ("plan_version", "project", "scenes", "subtitles", "sounds"))


def _enum_int(value):
    return {"type": "integer", "enum": [int(value)]}


# ---- Review (§12.3) ------------------------------------------------------
#
# レビューの指摘。**時刻がどちらの座標か (coord) を必ず持つ** (曖昧さを残さない / §12.3)。
# 指摘の採否と適用は reviewer が決める。ここは形だけを見る。

ISSUE_KINDS = ("pacing", "clarity", "funny", "subtitle", "audio", "visual", "platform")
SEVERITIES = ("minor", "major", "critical")
# 重大度の重さ (下限の比較に使う)
SEVERITY_RANK = {"minor": 1, "major": 2, "critical": 3}
FIX_OPS = ("trim", "drop", "reorder", "edit_subtitle", "add_subtitle", "add_sound",
           "set_animation", "none")
COORDS = ("timeline", "source")
DEFAULT_COORD = "source"


# レビューの応答を正規化する。返り値は (指摘のリスト, 記録).
#
# scene_ids を渡すと、存在しないシーンを指した指摘を落とす。
def normalize_review(payload, scene_ids=None, max_detail_chars=DEFAULT_MAX_REASON_CHARS,
                     role=""):
    raw = (payload or {}).get("issues") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise AiPlanError(tr("レビューの応答に issues がありません。"))

    known = set(scene_ids or [])
    notes = []
    issues = []
    for index, item in enumerate(raw):
        where = "issues[{0}]".format(index)
        if not isinstance(item, dict):
            notes.append(note("R1", where, ACTION_DROP, "type"))
            continue
        scene_id = _text(item.get("scene_id")).strip()
        if known and scene_id and scene_id not in known:
            notes.append(note("R1", where + ".scene_id", ACTION_DROP, "unknown"))
            continue

        kind = item.get("kind")
        if kind not in ISSUE_KINDS:
            notes.append(note("R3", where + ".kind", ACTION_DEFAULT, "pacing"))
            kind = "pacing"
        severity = item.get("severity")
        if severity not in SEVERITIES:
            notes.append(note("R3", where + ".severity", ACTION_DEFAULT, "minor"))
            severity = "minor"

        issues.append({
            "id": _text(item.get("id")).strip() or "iss{0}".format(index + 1),
            "role": str(role or ""),
            "at": _at_of(item.get("at"), notes, where),
            "scene_id": scene_id,
            "kind": kind,
            "severity": severity,
            "detail": _shortened(item.get("detail"), max_detail_chars, notes,
                                 where + ".detail"),
            "reason": _shortened(item.get("reason"), max_detail_chars, notes,
                                 where + ".reason"),
            "fix": _fix_of(item.get("fix"), notes, where),
            "expected": _shortened(item.get("expected"), max_detail_chars, notes,
                                   where + ".expected"),
            "priority": _priority_of(item.get("priority")),
        })

    return issues, notes


def _at_of(value, notes, where):
    at = value if isinstance(value, dict) else {}
    start = _number(at.get("start"))
    end = _number(at.get("end"))
    coord = at.get("coord")
    if coord not in COORDS:
        if _text(coord):
            notes.append(note("R3", where + ".at.coord", ACTION_DEFAULT, DEFAULT_COORD))
        coord = DEFAULT_COORD

    return {"start": _round_sec(start) if start is not None else None,
            "end": _round_sec(end) if end is not None else None,
            "coord": coord}


def _fix_of(value, notes, where):
    fix = value if isinstance(value, dict) else {}
    op = fix.get("op")
    if op not in FIX_OPS:
        if _text(op):
            notes.append(note("R3", where + ".fix.op", ACTION_DEFAULT, "none"))
        op = "none"

    return {
        "op": op,
        "target": _text(fix.get("target")).strip(),
        "source_start": _optional_sec(fix.get("source_start")),
        "source_end": _optional_sec(fix.get("source_end")),
        "text": _text(fix.get("text")),
        "animation": _text(fix.get("animation")).strip(),
        "preset": _text(fix.get("preset")).strip(),
        "order": [int(_number(value) or 0) for value in (fix.get("order") or [])
                  if _number(value) is not None],
    }


def _priority_of(value):
    number = _number(value)

    return int(number) if number is not None and number > 0 else 5


# 重大度が下限を満たすか (§12.4)。
def meets_severity(severity, minimum):
    return (SEVERITY_RANK.get(str(severity), 0)
            >= SEVERITY_RANK.get(str(minimum), SEVERITY_RANK["major"]))


# レビューの期待する応答 (構造化出力)。
def review_schema(scene_ids=None, max_detail_chars=DEFAULT_MAX_REASON_CHARS):
    text_schema = {"type": "string", "maxLength": int(max_detail_chars or 0) or 120}
    scene_schema = ({"type": "string", "enum": list(scene_ids)} if scene_ids
                    else {"type": "string", "maxLength": 32})

    issue = _obj({
        "id": {"type": "string", "maxLength": 16},
        "at": _obj({"start": _num(0), "end": _num(0), "coord": _enum(COORDS)},
                   ("start", "end", "coord")),
        "scene_id": scene_schema,
        "kind": _enum(ISSUE_KINDS),
        "severity": _enum(SEVERITIES),
        "detail": text_schema,
        "reason": text_schema,
        "fix": _obj({
            "op": _enum(FIX_OPS),
            "target": {"type": "string", "maxLength": 32},
            "source_start": _num(0),
            "source_end": _num(0),
            "text": {"type": "string"},
            "animation": _enum(("",) + ANIMATIONS),
            "preset": {"type": "string", "maxLength": 64},
            "order": _array({"type": "integer"}),
        }, ("op",)),
        "expected": text_schema,
        "priority": {"type": "integer"},
    }, ("id", "at", "scene_id", "kind", "severity", "detail", "reason", "fix",
        "expected", "priority"))

    return _obj({"issues": _array(issue)}, ("issues",))
