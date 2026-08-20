#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
固定残業代チェック（fixed_overtime_check）

判定基準（3要素が揃えば✅OK、欠ければ🔴）:
  1. 残業時間  … 「◯時間分」など、何時間分の固定残業かが明記されている
  2. 金額      … 「◯円」など、固定残業代の金額が明記されている
  3. 超過分支給 … 固定分を超えた残業は別途支給する旨が明記されている

他の detect_* と同様、指摘リスト（list[str]）を返す。
固定残業代の記載自体がなければ空リスト（対象外）を返す。
"""

import re


def _find_all_fixed_overtime_sections(text):
    """原稿内の「固定残業代」記載を全て見つけ、それぞれの判定範囲を返す。
    各範囲は、その固定残業代の語の直後から、次の固定残業代の手前まで
    （または最大120字）。複数の固定残業代（本給・試用期間中など）を
    それぞれ独立して判定するため。
    Returns: [(section_text, context_before), ...]
      context_before: その固定残業代の直前40字（試用期間かどうかの判定用）
    """
    matches = list(re.finditer(r'固定残業[代手当]*', text))
    if not matches:
        return []
    sections = []
    for i, m in enumerate(matches):
        start = m.end()
        # 次の固定残業代の開始位置（あれば）まで。なければ120字。
        if i + 1 < len(matches):
            end = min(matches[i + 1].start(), start + 120)
        else:
            end = start + 120
        section = text[start:end]
        before = text[max(0, m.start() - 40):m.start()]
        sections.append((section, before))
    return sections


def _extract_hours(section):
    """残業時間（◯時間分／◯時間）を抽出。(値, 表記) or (None, None)"""
    m = re.search(r'(\d{1,3})\s*時間(?:分)?', section)
    if m:
        return int(m.group(1)), m.group(0).strip()
    return None, None


def _extract_amount(section):
    """金額（◯円／◯万円）を抽出。幅表記（〜）も許容。(円, 表記) or (None, None)"""
    m = re.search(r'(\d[\d,\.]*)\s*(万)?\s*円', section)
    if not m:
        return None, None
    num = float(m.group(1).replace(',', ''))
    amount = int(num * 10000) if m.group(2) else int(num)
    if not (1000 <= amount <= 1000000):
        return None, None
    # 幅表記（17,000円〜 など）かどうかも拾う
    raw_m = re.search(r'\d[\d,\.]*\s*(?:万)?\s*円\s*[〜～]?', section)
    return amount, (raw_m.group(0).strip() if raw_m else m.group(0).strip())


def _is_approximate_amount(section):
    """金額が概算表記（約3万円・3万円程度 等）か。(bool, 該当表記)
    「3万円〜」「3万円以上」などの最低保証・幅表記は概算ではない。"""
    m = re.search(r'(約|およそ)\s*\d[\d,\.]*\s*(?:万)?\s*円', section)
    if m:
        return True, m.group(0).strip()
    m = re.search(r'\d[\d,\.]*\s*(?:万)?\s*円\s*(程度|ほど|くらい|前後)', section)
    if m:
        return True, m.group(0).strip()
    return False, None


def _has_excess_payment(section):
    """超過分の別途支給が、その固定残業代の範囲内に明記されているか。
    (bool, 該当表記)。他の固定残業代の文言を拾わないよう範囲を限定する。"""
    patterns = [
        r'(?:超過|超えた|上回[っる]|オーバー)[^。\n]{0,12}(?:別途|追加)?[^。\n]{0,6}支給',
        r'(?:超過分|超過した分|超えた分)[^。\n]{0,12}支給',
        r'時間外[手当]*[^。\n]{0,8}別途[^。\n]{0,6}支給',
        r'別途[^。\n]{0,6}(?:全額)?支給',
    ]
    for p in patterns:
        m = re.search(p, section)
        if m:
            return True, m.group(0).strip()
    return False, None


def check_fixed_overtime(text):
    """固定残業代の3要素チェック。原稿内の全ての固定残業代を個別に判定。
    指摘リスト（list[str]）を返す。記載なしなら空リスト。"""
    sections = _find_all_fixed_overtime_sections(text)
    if not sections:
        return []  # 固定残業代の記載なし → 対象外

    results = []
    # 実体のある固定残業代（時間か金額のどちらかが取れるもの）だけを判定対象とする。
    # 「※固定残業代は残業の有無問わず支給」のような補足・注記は実体がないので除外。
    real_sections = []
    for section, before in sections:
        h, _ = _extract_hours(section)
        a, _ = _extract_amount(section)
        if h is not None or a is not None:
            real_sections.append((section, before))

    if not real_sections:
        return []  # 実体のある固定残業代がない（注記のみ等）→ 対象外

    multiple = len(real_sections) > 1

    for section, before in real_sections:
        hours, hours_raw = _extract_hours(section)
        amount, amount_raw = _extract_amount(section)
        has_excess, excess_raw = _has_excess_payment(section)
        is_approx, approx_raw = _is_approximate_amount(section)
        is_range = bool(amount_raw and ('〜' in amount_raw or '～' in amount_raw))

        # 試用期間中の固定残業代か（直前40字に「試用期間」）
        is_trial = "試用期間" in before
        label = "【試用期間中】" if is_trial else ("【本給】" if multiple else "")

        missing = []
        if hours is None:
            missing.append("残業時間（何時間分か）")
        # 概算表記は「金額の明記なし」と同等に扱う（確定額が必要）
        if amount is None:
            missing.append("金額")
        elif is_approx:
            missing.append(f"確定額の明記（概算表記「{approx_raw}」は不可）")
        if not has_excess:
            missing.append("超過分の別途支給の明記")

        if not missing:
            amount_disp = amount_raw if amount_raw else f"{amount:,}円"
            results.append(
                f"・{label}固定残業代：{hours_raw}、{amount_disp}を含む →3要素あり✅OK"
            )
        else:
            detected = []
            if hours is not None:
                detected.append(f"残業時間：{hours_raw}")
            if amount is not None:
                detected.append(f"金額：{amount_raw}")
            if has_excess:
                detected.append(f"超過分支給：「{excess_raw}」")
            detected_str = "／".join(detected) if detected else "なし"
            results.append(
                f"・{label}固定残業代の記載に不足があります\n"
                f"  検出済み：{detected_str}\n"
                f"  不足：{'、'.join(missing)}\n"
                f"  → 不足要素の追記が必要（固定残業代は3要素の明示が必要）\n"
                f"  🔴NG"
            )

    return results


if __name__ == "__main__":
    cases = {
        "3要素そろい・幅表記": "固定残業代：10時間分、17,000円〜を含む。上記時間の超過分は別途支給します。",
        "3要素そろい・固定額": "固定残業代として30時間分（49,010円）を支給。超過分は別途支給。",
        "超過分の記載なし": "固定残業代：20時間分、33,000円を含む。",
        "時間の記載なし": "固定残業手当 25,000円を含む。超過分は別途支給します。",
        "金額の記載なし": "固定残業代10時間分を含む。超過分は別途全額支給。",
        "固定残業なし（対象外）": "月給250,000円 残業代は別途全額支給",
    }
    for name, txt in cases.items():
        print(f"\n=== {name} ===")
        res = check_fixed_overtime(txt)
        if not res:
            print("  （対象外・指摘なし）")
        for r in res:
            print("  " + r.replace("\n", "\n  "))
