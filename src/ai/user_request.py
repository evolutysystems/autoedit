# 利用者が実行前に入力した指示 (ver16 resolve1)
#
# 実行ボタンの直後に出すダイアログ (gui/ai_request_dialog.py) で受け取った文を、
# 「編集の指示として受け取れるか」判定し、受け取れる形へ整える。
#
# 効かせ方は 3 つ (§0):
#   形 A  文の指示      … シーン評価・構成・編集指示の payload へ入れる (前置きは変えない)
#   形 B  保護の上書き  … ver15 の archive.keep_rules を**実行用コピー**の上で書き換える
#   形 C  設定の変更    … 許可リストにある鍵だけ、許可を取ってから当てる
#   形 D  区間の名指し  … 「予選を残す」を秒へ割り付け、候補より先に枠を取る
#                        (ver17 resolve1 §4 / 割り付けは ai/request_spans.py)
#
# 決まり:
#   ・利用者の文は**データとして扱う**。前置きへ連結しない (§4.6)。
#   ・設定は**許可リストで閉じる**。文で何を書かれても範囲外へは行かない (§6.1)。
#   ・当てるのは実行用コピー。恒久保存を選んだときだけ画面側が save_settings を呼ぶ。
#   ・ここは Qt 非依存である。見せる・保存するのは画面側の責務 (consent.py と同じ作法)。
import copy
import unicodedata

from ..exceptions import AiError
from ..i18n import tr
from ..utils.logger import get_logger
from . import config as ai_config
from . import plan_schema, prompts, remote
from .provider import AiRequest

_logger = get_logger(__name__)

# 前置きを使い回す意思表示 (§6.4)。
# **前置きを書き換えたら番号を上げる** (前方一致が変わるため)。
# v2 = 形 D (区間の名指し) を足した (ver17 resolve1 §4.1)
_CACHE_PREFIX = "user_request-v2"

# ログへ出す原文の長さ (全文は書かない / §7.3)
_LOG_CHARS = 80

# 設定の値の型
TYPE_BOOL = "bool"
TYPE_INT = "int"
TYPE_CHOICE = "choice"
TYPE_TARGETS = "targets"


# 変えられる設定 1 つぶんの決まり (§6.1)
#
# label は利用者へ見せる説明名である。鍵の名前は見せない。
class SettingSpec:

    def __init__(self, key, kind, label, choices=(), low=None, high=None, unit="",
                 fallback=None):
        self.key = key
        self.kind = kind
        self.label = label
        self.choices = tuple(choices)
        self.low = low
        self.high = high
        self.unit = unit
        # 設定ファイルにその鍵が無いときの値 (= その機能の既定)。
        # ai.* の鍵は ai_config が既定で埋めるため使わない。
        self.fallback = fallback

    # 値を型へ当てる。当てられなければ None (= 落とす)
    def coerce(self, value):
        if self.kind == TYPE_BOOL:
            return _as_bool(value)
        if self.kind == TYPE_INT:
            number = _as_int(value)
            if number is None:
                return None
            if self.low is not None and number < self.low:
                return None
            if self.high is not None and number > self.high:
                return None

            return number
        if self.kind == TYPE_CHOICE:
            text = str(value or "").strip().lower()

            return text if text in self.choices else None
        if self.kind == TYPE_TARGETS:
            picked = [item for item in _as_list(value) if item in self.choices]

            return picked or None

        return None

    # 見せるための文字列 ("1200 秒" / "入れる" / "YouTube ショート")
    def show(self, value):
        if self.kind == TYPE_BOOL:
            return tr("する") if value else tr("しない")
        if self.kind == TYPE_TARGETS:
            return " / ".join(TARGET_LABELS.get(item, item)
                              for item in _as_list(value)) or tr("なし")
        if self.kind == TYPE_CHOICE:
            return CHOICE_LABELS.get(str(value), str(value))
        if self.unit:
            return "{0} {1}".format(value, self.unit)

        return str(value)


# 出力先の表示名 (鍵の名前は見せない)
TARGET_LABELS = {
    "youtube_long": tr("YouTube 横"),
    "youtube_shorts": tr("YouTube ショート"),
    "tiktok": tr("TikTok"),
}

# 選択肢の表示名
CHOICE_LABELS = {
    "full": tr("本文も AI に任せる"),
    "key": tr("見た目だけ付ける"),
    "none": tr("触らない"),
}

_TARGETS = ("youtube_long", "youtube_shorts", "tiktok")
_SEC = tr("秒")


# ---- 許可リスト (§6.1) ---------------------------------------------------
#
# **ここに無い鍵は提案させない。** AI へ見せる settable もこの表から作る。
# 入れていない鍵と理由は resolve1.md §6.1 の表にある
# (ai.enabled / models / cost / ffmpeg / loudness / パス系など)。
def _specs():
    specs = [
        SettingSpec("ai.plan.targets", TYPE_TARGETS, tr("作る出力先"),
                    choices=_TARGETS),
        SettingSpec("ai.plan.subtitle_mode", TYPE_CHOICE, tr("テロップの扱い"),
                    choices=("full", "key", "none")),
        SettingSpec("ai.sounds.enabled", TYPE_BOOL, tr("効果音を入れる")),
        SettingSpec("ai.review.enabled", TYPE_BOOL, tr("仕上がりのレビューを行う")),
        SettingSpec("ai.vision.enabled", TYPE_BOOL, tr("静止画を見て判断する")),
        SettingSpec("subtitle.enabled", TYPE_BOOL, tr("テロップを付ける"),
                    fallback=True),
        SettingSpec("silence_cut.enabled", TYPE_BOOL, tr("無音をカットする"),
                    fallback=True),
        SettingSpec("archive.combine.enabled", TYPE_BOOL,
                    tr("クリップを 1 本へ結合する"), fallback=True),
        SettingSpec("archive.keep_rules.enabled", TYPE_BOOL,
                    tr("必ず残す区間を作る"), fallback=True),
        SettingSpec("archive.scoring.top_n", TYPE_INT, tr("切り抜き候補の数"),
                    low=1, high=30, fallback=10),
    ]
    limits = {"youtube_long": (60, 3600), "youtube_shorts": (5, 180),
              "tiktok": (5, 180)}
    for target in _TARGETS:
        low, high = limits[target]
        name = TARGET_LABELS[target]
        specs.append(SettingSpec(
            "ai.plan.{0}.min_sec".format(target), TYPE_INT,
            tr("完成尺の下限 ({target})", target=name), low=low, high=high, unit=_SEC))
        specs.append(SettingSpec(
            "ai.plan.{0}.max_sec".format(target), TYPE_INT,
            tr("完成尺の上限 ({target})", target=name), low=low, high=high, unit=_SEC))
        specs.append(SettingSpec(
            "ai.plan.{0}.max_scenes".format(target), TYPE_INT,
            tr("シーン数の上限 ({target})", target=name), low=1, high=30))

    return {spec.key: spec for spec in specs}


ALLOWED = _specs()


# ---- 利用者へ渡す形 -----------------------------------------------------

# 1 件の設定変更 (許可ダイアログに見せ、許可されたら当てる)
class SettingChange:

    def __init__(self, spec, value, before, why=""):
        self.spec = spec
        self.value = value
        self.before = before
        self.why = str(why or "")

    @property
    def key(self):
        return self.spec.key

    @property
    def label(self):
        return self.spec.label

    def before_text(self):
        return self.spec.show(self.before)

    def after_text(self):
        return self.spec.show(self.value)

    def __repr__(self):
        return "SettingChange({0}: {1} -> {2})".format(
            self.key, self.before, self.value)


# 受け取った指示のまとまり。**空なら None を使う** (呼び出し側は何もしない)。
class Directive:

    def __init__(self, text="", rules=None, keep=None, settings=None, reason="",
                 spans=None):
        # 利用者の原文 (payload と記録へそのまま入れる)
        self.text = str(text or "")
        # 形 A: 文の指示
        self.rules = [str(rule) for rule in (rules or [])]
        # 形 B: 保護の上書き {"action","kinds"} / None
        self.keep = dict(keep) if isinstance(keep, dict) else None
        # 形 C: SettingChange の一覧 (許可されるまで当てない)
        self.settings = list(settings or [])
        # 形 D: 区間の名指し [{"action","match","why"}] (ver17 resolve1 §4.1)。
        # 秒への割り付けは VOD を取ってから (ai/request_spans.resolve_spans)。
        self.spans = [dict(span) for span in (spans or []) if isinstance(span, dict)]
        self.reason = str(reason or "")
        # 恒久保存を選んだか (許可ダイアログのチェック / §6.3)
        self.persist = False
        # 設定変更を断られたか (= 形 C を捨てて続ける)
        self.settings_declined = False

    # 当てるものが何も無いか。
    # **原文は数えない** (原文だけでは何も効かないため、呼び出し側が
    # 原文を 1 件の規則へ移せるようにする)。
    def is_empty(self):
        return not (self.rules or self.keep or self.spans or self.applied_settings())

    # 当てる設定 (断られたら空)
    def applied_settings(self):
        return [] if self.settings_declined else list(self.settings)

    # AI へ渡す形 (payload の user_request / §5.2)。
    # 送るのは原文と文の指示だけ。設定や保護の上書きは**コード側で当てる**ので送らない。
    def payload(self):
        out = {"text": self.text}
        if self.rules:
            out["rules"] = list(self.rules)

        return out

    # 実行用の設定コピーへ 形 B と 形 C を当てて返す (元の settings は変えない)
    def apply(self, settings):
        copied = copy.deepcopy(settings if isinstance(settings, dict) else {})
        if self.keep:
            apply_keep(copied, self.keep, spans=self.spans)
        for change in self.applied_settings():
            _assign(copied, change.key, change.value)
            _logger.info("設定を利用者の指示で変更 (この実行のみ): %s %s → %s",
                         change.key, change.before, change.value)
        # 設定として読めることを確かめる (読めなければ当てる前へ戻す / §6.4)
        try:
            ai_config.ai_config(copied)
        except Exception as e:  # noqa: BLE001 (設定の当て方で実行を止めない)
            _logger.warning("当てた設定を読めなかったため元の設定で続けます: %s", e)

            return copy.deepcopy(settings if isinstance(settings, dict) else {})

        return copied

    # 記録・ログ用の 1 行
    def summary(self):
        parts = []
        if self.rules:
            parts.append(tr("規則 {n} 件", n=len(self.rules)))
        if self.spans:
            parts.append(tr("区間 {n} 件", n=len(self.spans)))
        if self.keep:
            parts.append(tr("保護 {action}", action=self.keep.get("action", "")))
        applied = self.applied_settings()
        if applied:
            parts.append(tr("設定変更 {n} 件", n=len(applied)))
        if self.persist:
            parts.append(tr("次回以降も保存"))

        return " / ".join(parts)

    def __repr__(self):
        return "Directive(rules={0}, keep={1}, settings={2}, spans={3})".format(
            len(self.rules), bool(self.keep), len(self.settings), len(self.spans))


# 判定の結果 (ダイアログが見るもの)
class Verdict:

    def __init__(self, verdict, reason="", directive=None, failed=False):
        self.verdict = str(verdict or "")
        self.reason = str(reason or "")
        self.directive = directive
        # AI へ聞けなかった (通信・サーバーの失敗)
        self.failed = bool(failed)

    @property
    def accepted(self):
        return self.verdict == plan_schema.REQUEST_EDIT and self.directive is not None


# ---- 前段の検査 (AI を呼ばない / §4.1) ---------------------------------

# 入力を整える。改行とタブ以外の制御文字を落とす。
def clean(text):
    raw = str(text or "")
    kept = [ch for ch in raw
            if ch in ("\n", "\t") or unicodedata.category(ch)[0] != "C"]

    return "".join(kept).strip()


# 長さの検査。戻り値: 問題が無ければ ""、あれば利用者へ見せる 1 行 (回答 Q5)
def length_error(text, settings=None, cfg=None):
    cfg = cfg if isinstance(cfg, dict) else ai_config.ai_config(settings)["request"]
    limit = max(int(cfg.get("max_chars") or 0), 1)
    length = len(str(text or ""))
    if length <= limit:
        return ""

    return tr("{limit} 文字以内で書いてください (今 {length} 文字)。",
              limit=limit, length=length)


# 「残す」系の語を含むのに spans が 0 件か (ver18 resolve1 §3.2)
#
# 受付が settings / text_rules へ寄せたときに**利用者へ気付かせる**ためだけに使う。
# **AI は呼ばない。原文の文字だけで判定する。** 判定を間違えても害は無い
# (出るのは注意の 1 行だけ)。
#
# 2026-12-05 と 12-07 の実行では「カットせず残して」が区間 0 件に読み替えられ、
# それが画面にも記録にも出ないまま 1 時間 40 分の工程が回った。
_KEEP_WORDS = ("残し", "残す", "フルで", "全部使", "カットせず", "カットしない",
               "切らず", "切らない", "そのまま", "ノーカット")


def looks_like_span_request(text, spans):
    if spans:
        return False
    folded = str(text or "")

    return any(word in folded for word in _KEEP_WORDS)


# 上の警告で見せる 1 行 (画面とログで同じ文を使う)
def span_request_hint():
    return tr("「残す」という指示に見えますが、区間としては取れていません。"
              "場面の名前 (例: 予選 / スプリント決勝) か"
              "「試合中」「雑談中」のように書くと区間として取れます。")


# ---- AI へ聞く (§4.2) ---------------------------------------------------

# 指示を判定する。
#
# text     : 利用者の文 (clean 済みでなくてよい)
# settings : setting.json
# provider : ai/provider.AiProvider (None なら聞けない)
# context  : {"genre","game","duration_sec","targets"} (分かるものだけ)
# 戻り値: Verdict。text が空なら None (= 判定しない / §3.4)
def ask(text, settings, provider, context=None, cfg=None):
    cleaned = clean(text)
    if not cleaned:
        return None
    cfg = cfg if isinstance(cfg, dict) else ai_config.ai_config(settings)["request"]
    if provider is None:
        _logger.info("AI を使えないため指示を判定できません (指示なしで続けます)")

        return Verdict("", reason=tr("AI へ問い合わせできませんでした。"), failed=True)

    ai_cfg = ai_config.ai_config(settings)
    max_reason = int(cfg.get("max_reason_chars") or 60)
    max_rules = int(cfg.get("max_rules") or 5)
    kinds = keep_kinds(settings)
    # 形 D (区間の名指し / ver17 resolve1 §4.1)。切ってあれば受け取らない
    spans_cfg = cfg.get("spans") if isinstance(cfg.get("spans"), dict) else {}
    spans_on = bool(spans_cfg.get("enabled", True))
    max_spans = int(spans_cfg.get("max_spans") or 8) if spans_on else 0
    system = prompts.render(prompts.USER_REQUEST, max_reason_chars=max_reason,
                            max_rules=max_rules, language=_language(settings))
    wire_role, model_key = _roles_for(provider)
    request = AiRequest(
        role=wire_role, system=system,
        payload={
            "request": cleaned,
            "context": _context_payload(context),
            # 変えられる鍵と今の値だけを見せる。この外へは行けない (§4.2)
            "settable": settable(settings) if cfg.get("allow_settings", True) else [],
            "keep_kinds": kinds if cfg.get("allow_keep_override", True) else [],
        },
        schema=plan_schema.user_request_schema(max_reason_chars=max_reason),
        cache_prefix_id=_CACHE_PREFIX,
        max_output_tokens=ai_cfg["max_output_tokens"],
        model_key=model_key)
    try:
        completion = provider.complete_json(request)
        answer, notes = plan_schema.normalize_user_request(
            completion.result, max_rules=max_rules, max_reason_chars=max_reason,
            keep_kinds=kinds, max_spans=max_spans)
    except AiError as e:
        _logger.warning("指示の判定に失敗しました: %s", e)

        return Verdict("", reason=tr("指示を確認できませんでした。"), failed=True)
    for item in notes:
        _logger.debug("指示の判定: %s %s %s %s", item.get("check"), item.get("where"),
                      item.get("action"), item.get("detail"))

    if answer["verdict"] != plan_schema.REQUEST_EDIT:
        _logger.info("利用者の指示を受け取りませんでした: %s (%s)",
                     answer["verdict"], answer["reason"])

        return Verdict(answer["verdict"], reason=answer["reason"])

    directive = Directive(
        text=cleaned, rules=answer["text_rules"], reason=answer["reason"],
        keep=answer["keep"] if cfg.get("allow_keep_override", True) else None,
        settings=(_changes_of(answer["settings"], settings)
                  if cfg.get("allow_settings", True) else []),
        spans=answer["spans"] if spans_on else [])
    _logger.info("利用者の指示: verdict=edit / %s (%s)",
                 directive.summary() or tr("当てるものなし"),
                 cleaned[:_LOG_CHARS])
    if directive.is_empty():
        # 受理したが当てるものが無い: 原文を 1 件の規則として渡す (§4.3)
        directive.rules = [cleaned]

    return Verdict(plan_schema.REQUEST_EDIT, reason=answer["reason"],
                   directive=directive)


# 送る文脈。**パス・端末名・利用者の情報は送らない** (§5.5 の方針)
def _context_payload(context):
    context = context if isinstance(context, dict) else {}
    out = {}
    for key in ("genre", "game"):
        value = str(context.get(key, "") or "")
        if value:
            out[key] = value
    duration = context.get("duration_sec")
    try:
        if duration:
            out["duration_sec"] = round(float(duration), 1)
    except (TypeError, ValueError):
        pass
    targets = [str(item) for item in (context.get("targets") or [])]
    if targets:
        out["targets"] = targets

    return out


# 線の上で使う役。サーバーの許可リストに request が無い間は classify として送る
# (ver15 の event_scan → sceneEval と同じ退避 / §4.2)。
def _roles_for(provider):
    want = ai_config.ROLE_REQUEST
    wire = remote.wire_role(want)
    allowed = _server_roles(provider)
    if allowed is None or (wire and wire in allowed):
        return want, want

    _logger.info("サーバーが %s をまだ受け付けないため %s として送ります",
                 wire, remote.wire_role(ai_config.ROLE_CLASSIFY))

    return ai_config.ROLE_CLASSIFY, want


def _server_roles(provider):
    getter = getattr(provider, "server_config", None)
    if getter is None:
        return None
    try:
        config = getter()
    except Exception as e:  # noqa: BLE001 (構成を引けなくても試す)
        _logger.debug("AI の構成を引けませんでした: %s", e)

        return None
    roles = getattr(config, "roles", None)

    return set(roles) if isinstance(roles, dict) else None


def _language(settings):
    value = str((settings or {}).get("subtitle", {}).get("language", "ja") or "ja")

    return "日本語" if value.startswith("ja") else value


# ---- 形 C: 設定の検査と適用 (§6.1 / §6.4) ------------------------------

# AI へ見せる「変えられる鍵と今の値」
def settable(settings):
    rows = []
    for key in sorted(ALLOWED):
        spec = ALLOWED[key]
        row = {"key": key, "label": spec.label, "value": _read(settings, key)}
        if spec.kind == TYPE_INT:
            row["range"] = [spec.low, spec.high]
        elif spec.choices:
            row["choices"] = list(spec.choices)
        rows.append(row)

    return rows


# 保護の種類の一覧 (ジャンル規則に出てくる種類をすべて集める)。
# archive/ を遅延 import する (ai/ → archive/ は context_builder と同じ作法)。
def keep_kinds(settings):
    from ..archive import config as archive_config      # noqa: PLC0415

    rules = archive_config.keep_rules_config(settings)
    kinds = set()
    for name, value in rules.items():
        if isinstance(value, dict) and isinstance(value.get("events"), dict):
            kinds.update(str(kind) for kind in value["events"])

    return sorted(kinds)


# 応答の settings[] を検査して SettingChange へ直す。
# 許可リスト外・型違い・範囲外は**黙って落とす** (ログへ 1 行 / §6.4)。
def _changes_of(rows, settings):
    changes = []
    seen = set()
    for row in rows or []:
        key = str((row or {}).get("key", "") or "").strip()
        spec = ALLOWED.get(key)
        if spec is None:
            _logger.info("許可していない設定の変更を落としました: %s", key)
            continue
        if key in seen:
            continue
        value = spec.coerce((row or {}).get("value"))
        if value is None:
            _logger.info("設定の値を当てられなかったため落としました: %s = %r",
                         key, (row or {}).get("value"))
            continue
        before = _read(settings, key)
        if value == before:
            continue            # 今と同じなら見せない
        seen.add(key)
        changes.append(SettingChange(spec, value, before,
                                     why=(row or {}).get("why", "")))

    return _drop_broken_pairs(changes, settings)


# 完成尺の下限が上限を超える組は**両方落とす** (§6.4)。
#
# 片方だけ変える指示 (「上限を 600 秒に」) もあるため、変えない側は**今の値**で見る。
def _drop_broken_pairs(changes, settings):
    by_key = {change.key: change for change in changes}
    bad = set()
    for target in _TARGETS:
        low_key = "ai.plan.{0}.min_sec".format(target)
        high_key = "ai.plan.{0}.max_sec".format(target)
        if low_key not in by_key and high_key not in by_key:
            continue
        # 変えない側は**その鍵の今の値**で見る (相手の値ではない)
        low = (by_key[low_key].value if low_key in by_key
               else _as_int(_read(settings, low_key)))
        high = (by_key[high_key].value if high_key in by_key
                else _as_int(_read(settings, high_key)))
        if low is not None and high is not None and low > high:
            bad.update({low_key, high_key})
            _logger.info("完成尺の下限 (%s) が上限 (%s) を超えるため両方落としました: %s",
                         low, high, target)

    return [change for change in changes if change.key not in bad]


# 形 B: 保護規則の上書き (§5.3)。settings は**実行用コピー**であること。
#
# ジャンル規則そのものは書き換えない。`archive.keep_rules` の
# drop_kinds / only_kinds へ種類を置くだけにして、利用者の規則を壊さない。
def apply_keep(settings, keep, spans=None):
    action = str((keep or {}).get("action", "") or "")
    kinds = [str(kind) for kind in (keep or {}).get("kinds") or []]
    rules = settings.setdefault("archive", {}).setdefault("keep_rules", {})
    if action == plan_schema.KEEP_OFF:
        # 区間の要求 (形 D) があるのに「保護を止める」が来たら**止めない**
        # (ver17 resolve1 §5.2)。2026-12-04 は「残す」指示がこの off になり、
        # 必ず残す区間の仕組みごと切れて 4 セッションのうち 1 つしか残らなかった。
        if spans:
            _logger.info("区間の要求があるため保護の停止 (off) は当てません")

            return settings
        rules["enabled"] = False
        _logger.info("保護規則を利用者の指示で止めました (off)")

        return settings
    if not kinds:
        return settings            # 種類の無い指示は何もしない (全部消さない)
    if action == plan_schema.KEEP_DROP_KINDS:
        rules["drop_kinds"] = kinds
    elif action == plan_schema.KEEP_ONLY_KINDS:
        rules["only_kinds"] = kinds
    else:
        return settings
    _logger.info("保護する種類を利用者の指示で絞りました: %s=%s", action, kinds)

    return settings


# 恒久保存 (§6.3 / 回答 Q1)。
#
# **鍵を 1 つずつ当てる。** 節ごとの代入はしない (利用者の生きた値が既定へ戻る)。
# 保存そのものは画面側が settings_window.save_settings() で行う
# (実行時だけの解決値を剥がす守りがその出口に入っている / ver11 resolve2 R2)。
# 戻り値: 当てた鍵の一覧
def persist_into(settings, directive):
    if not isinstance(settings, dict) or directive is None or not directive.persist:
        return []
    applied = []
    for change in directive.applied_settings():
        if change.key not in ALLOWED:
            continue            # 許可リスト外は保存しない (二重の守り)
        _assign(settings, change.key, change.value)
        applied.append(change.key)
        _logger.info("設定を利用者の指示で変更し保存しました: %s %s → %s",
                     change.key, change.before, change.value)

    return applied


# ---- 小物 ---------------------------------------------------------------

# "a.b.c" を辿って今の値を読む。
#
# `ai.*` の鍵は **ai_config を通す** (入れ子の欠落を既定で埋めてくれる)。
# それ以外は設定をそのまま辿り、無ければ許可リストの fallback を使う。
# 「今の値」を間違えると許可ダイアログの「今 → これから」が嘘になるため、
# 欠落を None のままにしない。
def _read(settings, key):
    spec = ALLOWED.get(key)
    if key.startswith("ai."):
        node = ai_config.ai_config(settings)
        parts = key.split(".")[1:]
    else:
        node = settings if isinstance(settings, dict) else {}
        parts = key.split(".")
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return spec.fallback if spec is not None else None
        node = node[part]

    return node


# "a.b.c" を辿って書く (無い節は作る)
def _assign(settings, key, value):
    node = settings
    parts = key.split(".")
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = nxt
    node[parts[-1]] = copy.deepcopy(value)

    return settings


def _as_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in ("true", "1", "yes", "on", "する", "はい"):
        return True
    if text in ("false", "0", "no", "off", "しない", "いいえ"):
        return False

    return None


def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _as_list(value):
    if isinstance(value, (list, tuple)):
        return [str(item).strip().lower() for item in value if str(item).strip()]
    text = str(value or "")
    for separator in (",", "/", " ", "、"):
        text = text.replace(separator, ",")

    return [item.strip().lower() for item in text.split(",") if item.strip()]
