#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import re


def detect_halfwidth_symbols(text):
    """
    テキスト中の半角記号を検出して指摘リストを返す。
    ':'（コロン）・URLの中の記号は除外。
    """
    symbol_map = [
        ('(', '（'),
        (')', '）'),
        ('!', '！'),
        ('?', '？'),
        ('/', '／'),
        ('~', '〜'),
        ('&', '＆'),
        ('[', '［'),
        (']', '］'),
    ]

    # URLを除去（URL内の記号は検出対象外）
    text_no_url = re.sub(r'https?://\S+', '', text)

    issues = []
    for half, full in symbol_map:
        if half == '/':
            # パンくず・URLパス除外：日本語文字に直接隣接するスラッシュのみ検出
            matches = list(re.finditer(r'(?<=[^\x00-\x7F])/|/(?=[^\x00-\x7F])', text_no_url))
        else:
            matches = list(re.finditer(re.escape(half), text_no_url))
        if not matches:
            continue

        count = len(matches)
        m = matches[0]
        start = max(0, m.start() - 12)
        end = min(len(text_no_url), m.end() + 12)
        context = text_no_url[start:end].replace('\n', ' ').strip()

        if count == 1:
            issues.append(f"・半角「{half}」が1箇所（例：「{context}」）→ 全角「{full}」に修正")
        else:
            issues.append(f"・半角「{half}」が{count}箇所（例：「{context}」）→ 全角「{full}」に修正")

    return issues


def detect_env_dependent_chars(text):
    """
    テキスト中の環境依存文字を検出して指摘リストを返す。
    ★◆◎は指摘対象外。
    """
    ENV_CHAR_PATTERNS = [
        (r'[①-⑳]',          '丸囲み数字（①〜⑳）'),
        (r'[㈱㈲㈹㈴]',      '丸囲き会社記号（㈱など）'),
        (r'[㎏㎝㎞㎜㎡㎢]',   '単位記号（㎏など）'),
        (r'[㌔㌘㌧㌃㌍]',     '単位記号・カタカナ合字（㌔など）'),
        (r'[Ⅰ-Ⅹⅰ-ⅹ]',     'ローマ数字（Ⅰ〜Ⅹ）'),
    ]

    issues = []
    for pattern, label in ENV_CHAR_PATTERNS:
        matches = re.findall(pattern, text)
        if matches:
            unique_chars = list(dict.fromkeys(matches))
            issues.append(f"・環境依存文字「{''.join(unique_chars)}」（{label}）が検出されました → 通常の文字に置換してください")

    return issues


def detect_kari(text):
    """
    テキスト中の「(仮)」「（仮）」残存を検出して指摘リストを返す。
    """
    pattern = r'[（(]仮[）)]'
    matches = re.findall(pattern, text)
    if not matches:
        return []

    count = len(matches)
    unique = list(dict.fromkeys(matches))
    return [f"・「{'・'.join(unique)}」が{count}箇所残存しています → 削除してください"]


def detect_colon_mix(text):
    """
    時刻表記（数字:数字形式）のコロンが半角・全角で混在している場合に指摘リストを返す。
    「9:00」と「18：00」のように同一原稿内で表記が揺れている場合のみ検出。
    日本語ラベル後の全角コロン（実績：など）と時刻の半角コロンの共存は検出対象外。
    URLの中のコロンは除外。
    """
    text_no_url = re.sub(r'https?://\S+', '', text)

    time_half = re.search(r'\d+:\d+', text_no_url)
    time_full = re.search(r'\d+：\d+', text_no_url)

    if not (time_half and time_full):
        return []

    def get_context(m, t):
        start = max(0, m.start() - 12)
        end = min(len(t), m.end() + 12)
        return t[start:end].replace('\n', ' ').strip()

    half_ex = get_context(time_half, text_no_url)
    full_ex = get_context(time_full, text_no_url)

    return [
        f"・時刻表記のコロンが混在しています（半角と全角）\n"
        f"  例（半角）：「{half_ex}」\n"
        f"  例（全角）：「{full_ex}」\n"
        f"  → 時刻表記のコロンをどちらかに統一してください（例：9:00 または 9：00）"
    ]


# 路線名の改称対応表
RAILWAY_NAME_CHANGES = {
    "新京成線": {
        "correct": "京成松戸線",
        "note": "2024年4月1日に改称。現在の正式名称は「京成松戸線」"
    },
    "新京成電鉄": {
        "correct": "京成電鉄",
        "note": "2024年4月1日に合併。現在は「京成電鉄」"
    },
}


TYPO_LIST = [
    ("ピックング",   "ピッキング"),
    ("人間ドッグ",   "人間ドック"),
    ("AUTOCAD",      "AutoCAD"),
    ("立ち合い",     "立ち会い"),
    ("一次金",       "一時金"),
    ("婦人科健診",   "婦人科検診"),
    ("育児休暇",     "育児休業"),
]


def detect_typos(text):
    """誤表記リストに基づいて誤表記を検出して指摘リストを返す。"""
    issues = []
    for wrong, correct in TYPO_LIST:
        if wrong in text:
            idx = text.index(wrong)
            start = max(0, idx - 12)
            end = min(len(text), idx + len(wrong) + 12)
            context = text[start:end].replace('\n', ' ').strip()
            issues.append(f"・「{wrong}」→「{correct}」（例：「{context}」）")
    return issues


def detect_railway_names(text):
    """
    テキスト中に改称済み・要確認の路線名が含まれている場合に指摘リストを返す。
    """
    issues = []
    for old_name, info in RAILWAY_NAME_CHANGES.items():
        if old_name in text:
            idx = text.index(old_name)
            start = max(0, idx - 12)
            end = min(len(text), idx + len(old_name) + 12)
            context = text[start:end].replace('\n', ' ').strip()
            issues.append(
                f"・「{old_name}」→「{info['correct']}」への変更が必要（{info['note']}）\n"
                f"  例：「{context}」"
            )
    return issues

# ─────────────────────────────────────────────────────────────────────
# 「超える」↔「越える」の取り違え検出
#   超える＝数量・基準・限界を上回る／越える＝場所・境界・時点を通り過ぎる
#   文脈で正解が変わるため、確実に誤りと言える高信頼パターンのみを検出する。
# ─────────────────────────────────────────────────────────────────────

# 「越える」が正しいのに「超」が使われている（場所・境界・時点を通り過ぎる文脈）
KOERU_SHOULD_BE_ETSU = [
    (r'日付を超(える|えて|え|す|し)', '日付を越', '時点（日付）を通り過ぎる意味は「越える」'),
    (r'日付が超(える|えて|え)',       '日付が越', '時点（日付）を通り過ぎる意味は「越える」'),
    (r'年を超(える|えて|え|す|し)',   '年を越',   '年末をまたぐ意味は「年を越す／越える」'),
    (r'峠を超(える|えて|え)',         '峠を越',   '場所（峠）を通り過ぎる意味は「越える」'),
    (r'国境を超(える|えて|え)',       '国境を越', '場所（国境）を通り過ぎる意味は「越える」'),
    (r'県境を超(える|えて|え)',       '県境を越', '場所（県境）を通り過ぎる意味は「越える」'),
]

# 「超える」が正しいのに「越」が使われている（数量・基準・限界を上回る文脈）
ETSU_SHOULD_BE_CHO = [
    (r'(\d[\d,，]*(?:人|名|万|億|円|時間|分|秒|日|％|%|歳|才|件|個|台|点|回|倍|割|本|枚|cm|kg|キロ|km|m))を越(える|えて|え|す)',
     None, '数量を上回る意味は「超える」'),
    (r'予想を越(える|えて|え)',   '予想を超', '基準・予想を上回る意味は「超える」'),
    (r'想定を越(える|えて|え)',   '想定を超', '基準・想定を上回る意味は「超える」'),
    (r'基準を越(える|えて|え)',   '基準を超', '基準を上回る意味は「超える」'),
    (r'定員を越(える|えて|え)',   '定員を超', '数量（定員）を上回る意味は「超える」'),
    (r'限界を越(える|えて|え)',   '限界を超', '限界を上回る意味は「超える」'),
]


def detect_koeru_misuse(text):
    """「超える」「越える」の取り違えを検出して指摘リストを返す。
    確実に誤りと判断できる高信頼パターンのみを対象とする。"""
    issues = []

    def _context(m):
        start = max(0, m.start() - 10)
        end = min(len(text), m.end() + 10)
        return text[start:end].replace('\n', ' ').strip()

    # 超 → 越（場所・境界・時点）
    for pattern, _fixed, note in KOERU_SHOULD_BE_ETSU:
        for m in re.finditer(pattern, text):
            wrong = m.group()
            correct = wrong.replace('超', '越')
            issues.append(f"・「{wrong}」→「{correct}」（{note}）（例：「{_context(m)}」）")

    # 越 → 超（数量・基準・限界）
    for pattern, _fixed, note in ETSU_SHOULD_BE_CHO:
        for m in re.finditer(pattern, text):
            wrong = m.group()
            correct = wrong.replace('越', '超')
            issues.append(f"・「{wrong}」→「{correct}」（{note}）（例：「{_context(m)}」）")

    return issues

# ※ リンク（URL）の死活確認は link_checker.py に分離した。
#   このモジュールは表記・環境依存文字・誤表記等の事前検出のみを担当する。
