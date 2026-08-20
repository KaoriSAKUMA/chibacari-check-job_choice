#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
最低賃金チェック（Python確定判定版）

設計方針:
  - 取れる情報は確定計算、取れない情報は安全側（現行式 ÷22日 ÷8時間）にフォールバック
  - 個別計算とフォールバック計算を常に両方行い、結論が食い違う境界ケースは
    🟡要確認として両式を併記して人間に回す
  - 抽出が不確実な場合は無理に推定せず、フォールバック値を使う（誤検知を出さない）

判定に使う最低賃金（時給）:
  - 千葉県: 1140円
  - 東京都: 1226円
  ※ check_job.py 側で勤務地を見て切り替える想定。デフォルトは千葉。
"""

import re

# ── 都道府県別 最低賃金（時給・円） ─────────────────────────
MIN_WAGE_TABLE = {
    "千葉": 1140,
    "東京": 1226,
}
DEFAULT_PREF = "千葉"

# フォールバック定数（現行式）
FALLBACK_DAYS = 22       # 月所定労働日数
FALLBACK_HOURS = 8.0     # 1日所定労働時間


# ────────────────────────────────────────────────────────────
# 抽出ヘルパー
# ────────────────────────────────────────────────────────────

def _to_yen(num_str, unit):
    """数値文字列と単位（万 or 円）から円に変換"""
    num = float(num_str.replace(',', ''))
    if unit == '万':
        return int(num * 10000)
    return int(num)


def extract_hourly_wage(text):
    """
    時給を抽出する。幅表記は下限を採用。

    Returns:
        (wage_yen:int|None, raw:str|None, is_range:bool)
    """
    pat = re.compile(
        r'時給[^\d]{0,4}'
        r'(\d[\d,\.]*)\s*(万)?\s*円?'
        r'(?:\s*[〜～\-ー~]\s*(\d[\d,\.]*)\s*(万)?\s*円?)?'
    )
    m = pat.search(text)
    if not m:
        return None, None, False
    low = _to_yen(m.group(1), m.group(2))
    if not (700 <= low <= 10000):  # 時給として現実的な範囲
        return None, None, False
    return low, m.group(0).strip(), (m.group(3) is not None)


def extract_daily_wage(text):
    """
    日給を抽出する。幅表記は下限を採用。

    Returns:
        (wage_yen:int|None, raw:str|None, is_range:bool)
    """
    pat = re.compile(
        r'日給[^\d]{0,4}'
        r'(\d[\d,\.]*)\s*(万)?\s*円?'
        r'(?:\s*[〜～\-ー~]\s*(\d[\d,\.]*)\s*(万)?\s*円?)?'
    )
    m = pat.search(text)
    if not m:
        return None, None, False
    low = _to_yen(m.group(1), m.group(2))
    if not (4000 <= low <= 100000):  # 日給として現実的な範囲
        return None, None, False
    return low, m.group(0).strip(), (m.group(3) is not None)


def extract_monthly_salary(text):
    """
    月給を抽出する。幅表記は下限を採用（厳しい側で判定）。

    Returns:
        (salary_yen:int|None, raw:str|None, is_range:bool)
        salary_yen が None の場合は月給を確実に取れなかった（=要確認）
    """
    # 「月給」直後の金額。万円・円・カンマ区切りに対応。幅（〜）にも対応。
    # 例: 月給25万円〜35万円 / 月給250,000円 / 月給25万円以上
    pat = re.compile(
        r'月給[^\d]{0,6}'
        r'(\d[\d,\.]*)\s*(万)?\s*円?'
        r'(?:\s*[〜～\-ー~]\s*(\d[\d,\.]*)\s*(万)?\s*円?)?'
    )
    m = pat.search(text)
    if not m:
        return None, None, False

    low = _to_yen(m.group(1), m.group(2))
    is_range = m.group(3) is not None
    raw = m.group(0).strip()

    # 妥当性チェック: 月給として現実的な範囲（5万〜300万）でなければ抽出失敗扱い
    if not (50000 <= low <= 3000000):
        return None, None, False

    return low, raw, is_range


def extract_fixed_overtime(text):
    """
    固定残業代の金額を抽出する。基本給算出のため月給から差し引く。

    Returns:
        (amount_yen:int|None, raw:str|None)
    """
    pat = re.compile(
        r'固定残業[代手当]*[^\d]{0,12}?'
        r'(\d[\d,\.]*)\s*(万)?\s*円'
    )
    m = pat.search(text)
    if not m:
        return None, None
    amount = _to_yen(m.group(1), m.group(2))
    if not (1000 <= amount <= 1000000):
        return None, None
    return amount, m.group(0).strip()


def extract_annual_holidays(text):
    """
    年間休日数を抽出する。

    Returns:
        (days:int|None, raw:str|None)
    """
    pat = re.compile(r'年間休日[^\d]{0,6}?(\d{2,3})\s*日')
    m = pat.search(text)
    if not m:
        return None, None
    days = int(m.group(1))
    # 妥当性: 年間休日は概ね80〜150日の範囲
    if not (80 <= days <= 150):
        return None, None
    return days, m.group(0).strip()


def _parse_break_minutes(text):
    """休憩時間（分）を抽出。取れなければ None。"""
    bm = re.search(r'休憩[^\d]{0,4}(\d{1,3})\s*分', text)
    if bm:
        return int(bm.group(1))
    bh = re.search(r'休憩[^\d]{0,4}(\d)\s*時間\s*(?:(\d{1,2})\s*分)?', text)
    if bh:
        return int(bh.group(1)) * 60 + int(bh.group(2) or 0)
    # 「休憩1時間」を「1h」表記する原稿向けの簡易対応
    bh2 = re.search(r'休憩[^\d]{0,4}(\d)(?:\.(\d))?\s*[hH時]', text)
    if bh2:
        return int(round((int(bh2.group(1)) + (int(bh2.group(2)) / 10 if bh2.group(2) else 0)) * 60))
    return None


def extract_daily_work_hours(text):
    """
    1日の所定労働時間を抽出する。優先順位:
      (1) 実働時間の直接記載（「実働7.5時間」「7.5時間勤務」「1日8h」など）
      (2) 開始〜終了 ＋ 休憩 から計算
    どちらも確実に取れなければ None（=フォールバック8時間）。

    Returns:
        (hours:float|None, raw:str|None)
    """
    # ── (1) 実働時間の直接記載 ──
    #   例: 実働7.5時間 / 1日7.5時間 / 7時間30分勤務 / 7.5時間勤務 / 1日8h
    direct = re.search(
        r'(?:実働|1日|一日|所定労働時間)?[^\d]{0,4}'
        r'(\d{1,2})(?:\.(\d))?\s*時間\s*(?:(\d{1,2})\s*分)?\s*(?:勤務|労働|程度)?',
        text
    )
    # 「◯時間勤務」「実働◯時間」と明示されているものだけ採用（誤爆防止）
    # 「休憩1時間」を実働と誤認しないよう、直前が「休憩」でないことを確認
    direct_explicit = re.search(
        r'(?:実働|所定労働時間[：:]?)\s*(\d{1,2})(?:\.(\d))?\s*時間\s*(?:(\d{1,2})\s*分)?'
        r'|(?<!休憩)(\d{1,2})(?:\.(\d))?\s*時間\s*(?:(\d{1,2})\s*分)?\s*(?:勤務|労働)',
        text
    )
    if direct_explicit:
        g = direct_explicit.groups()
        if g[0] is not None:      # 実働/所定労働時間 パターン
            h, dec, mins = g[0], g[1], g[2]
        else:                      # ◯時間勤務 パターン
            h, dec, mins = g[3], g[4], g[5]
        hours = int(h) + (int(dec) / 10 if dec else 0) + (int(mins) / 60 if mins else 0)
        hours = round(hours, 2)
        if 4 <= hours <= 12:
            return hours, f"実働{hours}時間（直接記載）"

    # ── (2) 開始〜終了 ＋ 休憩 ──
    # 「9:00〜18:00」「9時〜18時」「9〜18時」「8時〜16時半」などに対応
    time_pat = re.compile(
        r'(\d{1,2})\s*(?:[:：]\s*(\d{1,2})|時\s*(\d{0,2})|時?(半))?\s*'
        r'[〜～\-ー~]\s*'
        r'(\d{1,2})\s*(?:[:：]\s*(\d{1,2})|時\s*(\d{0,2})|時?(半))?'
    )
    tm = time_pat.search(text)
    if not tm:
        return None, None

    sh = int(tm.group(1))
    sm = int(tm.group(2) or tm.group(3) or 0)
    if tm.group(4):  # 開始「◯時半」
        sm = 30
    eh = int(tm.group(5))
    em = int(tm.group(6) or tm.group(7) or 0)
    if tm.group(8):  # 終了「◯時半」
        em = 30

    start = sh * 60 + sm
    end = eh * 60 + em
    if end <= start:
        return None, None
    span_min = end - start

    break_min = _parse_break_minutes(text)
    if break_min is None:
        # 休憩が取れなければ確実でないのでフォールバック
        return None, None

    work_min = span_min - break_min
    if not (240 <= work_min <= 720):
        return None, None

    hours = round(work_min / 60, 2)
    raw = f"{tm.group(0).strip()}（休憩{break_min}分）→ 実働{hours}時間"
    return hours, raw


def detect_prefecture(text):
    """勤務地から都道府県を判定（東京が含まれれば東京基準、なければ千葉）"""
    if "東京都" in text:
        return "東京"
    return DEFAULT_PREF


# ────────────────────────────────────────────────────────────
# メイン判定
# ────────────────────────────────────────────────────────────

def _hourly(base_salary, days, hours):
    """月給・月労働日数・1日労働時間から時給換算"""
    denom = days * hours
    if denom <= 0:
        return None
    return base_salary / denom


def check_min_wage(text):
    """
    最低賃金チェックの確定判定。
    check_job.py の他 detect_* 関数と同じく、指摘リスト（list[str]）を返す。
    問題なし・判定可能で適法なら空リストを返す。

    給与形態の優先順位: 時給 → 日給 → 月給
    （複数記載がある場合は、より直接的に判定できる形態を優先）
    """
    pref = detect_prefecture(text)
    min_wage = MIN_WAGE_TABLE[pref]

    # ── 時給制: 直接比較できる（最も確実）──
    hourly, hourly_raw, h_range = extract_hourly_wage(text)
    if hourly is not None:
        range_note = "（幅表記のため下限で判定）" if h_range else ""
        if hourly >= min_wage:
            return []
        return [
            f"・最低賃金抵触（{pref}：{min_wage}円）{range_note}\n"
            f"  {hourly_raw} < {min_wage}円\n"
            f"  → 時給の引き上げが必要\n"
            f"  🔴NG"
        ]

    # ── 日給制: 1日労働時間が取れれば時給換算できる ──
    daily, daily_raw, d_range = extract_daily_wage(text)
    if daily is not None:
        range_note = "（幅表記のため下限で判定）" if d_range else ""
        daily_hours, hours_raw = extract_daily_work_hours(text)
        if daily_hours is None:
            # 労働時間が取れないと時給換算できない → 人間に回す
            return [
                f"・日給制のため最低賃金の自動判定不可（{pref}：{min_wage}円）\n"
                f"  {daily_raw} の記載あり。1日の所定労働時間が原稿から確実に取れません\n"
                f"  → 日給÷実労働時間が{min_wage}円以上か手動確認\n"
                f"  🟡要確認"
            ]
        eff_hourly = daily / daily_hours
        if eff_hourly >= min_wage:
            return []
        return [
            f"・最低賃金抵触（{pref}：{min_wage}円）{range_note}\n"
            f"  {daily_raw} ÷ {daily_hours}時間 = 時給{eff_hourly:.0f}円 < {min_wage}円\n"
            f"  → 日給または労働時間の確認が必要\n"
            f"  🔴NG"
        ]

    # ── 月給制 ──
    salary, salary_raw, is_range = extract_monthly_salary(text)
    if salary is None:
        # どの給与形態も取れない → 判定不能。誤検知を避け空で返す
        return []

    # 固定残業代を差し引いて基本給を出す
    fixed_ot, fixed_raw = extract_fixed_overtime(text)
    base = salary - fixed_ot if fixed_ot else salary

    # フォールバック計算（現行式）
    fb_hourly = _hourly(base, FALLBACK_DAYS, FALLBACK_HOURS)
    fb_ok = fb_hourly >= min_wage

    # 個別計算（取れた情報だけ差し替え）
    holidays, holidays_raw = extract_annual_holidays(text)
    daily_hours, hours_raw = extract_daily_work_hours(text)

    used_individual = holidays is not None or daily_hours is not None
    ind_days = round((365 - holidays) / 12, 1) if holidays is not None else FALLBACK_DAYS
    ind_hours = daily_hours if daily_hours is not None else FALLBACK_HOURS
    ind_hourly = _hourly(base, ind_days, ind_hours)
    ind_ok = ind_hourly >= min_wage

    base_note = (f"基本給{base:,}円（月給{salary:,}円−固定残業{fixed_ot:,}円）"
                 if fixed_ot else f"月給{base:,}円")
    fb_expr = f"{base_note} ÷{FALLBACK_DAYS}日 ÷{FALLBACK_HOURS}時間 = 時給{fb_hourly:.0f}円"
    ind_expr = (f"{base_note} ÷{ind_days}日 ÷{ind_hours}時間 = 時給{ind_hourly:.0f}円"
                f"（年間休日{holidays}日→月{ind_days}日 / 実働{ind_hours}時間より）"
                if used_individual else None)

    range_note = "（幅表記のため下限で判定）" if is_range else ""

    # ケースA: 個別情報なし → フォールバックのみで判定
    if not used_individual:
        if fb_ok:
            return []
        return [
            f"・最低賃金抵触の疑い（{pref}：{min_wage}円）{range_note}\n"
            f"  {fb_expr} < {min_wage}円\n"
            f"  → 給与または所定労働条件の確認が必要\n"
            f"  🔴NG"
        ]

    # ケースB: 個別情報あり、両式の結論が一致
    if fb_ok == ind_ok:
        if ind_ok:
            return []
        return [
            f"・最低賃金抵触（{pref}：{min_wage}円）{range_note}\n"
            f"  個別計算：{ind_expr} < {min_wage}円\n"
            f"  現行式　：{fb_expr} < {min_wage}円\n"
            f"  → 両式とも下回る。給与の確認が必要\n"
            f"  🔴NG"
        ]

    # ケースC: 結論が食い違う境界ケース → 両式併記で人間に回す
    higher = "個別計算" if ind_hourly > fb_hourly else "現行式"
    return [
        f"・最低賃金の判定が計算方法で分かれます（{pref}：{min_wage}円）{range_note}\n"
        f"  個別計算：{ind_expr} → {'適法' if ind_ok else '抵触'}\n"
        f"  現行式　：{fb_expr} → {'適法' if fb_ok else '抵触'}\n"
        f"  → 実際の所定労働日数・労働時間を確認のうえ判断（{higher}の方が時給が高く出ます）\n"
        f"  🟡要確認"
    ]


# ────────────────────────────────────────────────────────────
# 簡易自己テスト
# ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    cases = {
        "適法・情報なし": "月給250,000円 勤務地：千葉県千葉市",
        "違法・情報なし": "月給190,000円 勤務地：千葉県千葉市",
        "適法・個別計算（休日多い）": "月給220,000円 年間休日125日 勤務時間 9:00〜18:00 休憩60分 千葉県",
        "境界・個別と現行で割れる": "月給205,000円 年間休日90日 勤務時間 8:00〜19:00 休憩60分 千葉県",
        "固定残業差引で違法": "月給250,000円 固定残業代5万円 勤務地：千葉県",
        "幅表記・下限判定": "月給185,000円〜300,000円 千葉県",
        "東京基準": "月給200,000円 勤務地：東京都新宿区",
        "実働直接記載・半表記": "月給200,000円 勤務時間 8時〜16時半（7.5時間勤務）千葉県",
        "実働直接記載・適法": "月給210,000円 実働7時間 年間休日120日 千葉県",
        "時給・適法": "時給1,150円 千葉県",
        "時給・違法": "時給1,050円 千葉県",
        "時給・東京違法": "時給1,200円 東京都渋谷区",
        "日給・労働時間あり適法": "日給10,000円 勤務時間 9〜18時（休憩1時間）千葉県",
        "日給・労働時間あり違法": "日給8,000円 勤務時間 9:00〜18:00 休憩60分 千葉県",
        "日給・労働時間取れず要確認": "日給9,000円 シフト制 千葉県",
    }
    for name, txt in cases.items():
        print(f"\n=== {name} ===")
        res = check_min_wage(txt)
        if not res:
            print("  ✅OK（判定可能・適法）または 判定対象外")
        for r in res:
            print("  " + r.replace("\n", "\n  "))
