#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
最低賃金チェック B+案：全形態を検算して結果を添える

設計思想:
  - 「複雑だから人へ丸投げ」をしない。各給与形態を必ず検算する。
  - ただしAの誤検知原因（勤務地と給与の機械的な紐づけ）はやらない。
    時給が最賃クリアか判定する際、勤務地が複数県にまたがる場合は
    千葉・東京の両基準で計算し、両方クリアなら適法、片方でも割れるなら要確認。
  - 単純な求人（1形態・1県）→ ✅OK / 🔴NG を確定
  - 複数形態 → 各形態の検算結果を全て出し、全形態クリアなら「✅各形態クリア（最終目視推奨）」、
    1つでも割れ・要確認があれば該当を明示して🔴/🟡
  - 固定残業バグ修正済み（「30時間分、49,010円」表記対応）
"""

import re
from min_wage_check import (
    _to_yen, _hourly, extract_annual_holidays, extract_daily_work_hours,
    FALLBACK_DAYS, FALLBACK_HOURS,
)

CHIBA = 1195
TOKYO = 1280


def _extract_fixed_overtime_local(text):
    """固定残業代の金額抽出（バグ修正版）。時間が金額より前でも拾う。"""
    m = re.search(r'固定残業[代手当]*', text)
    if not m:
        return None
    tail = text[m.start():m.start() + 60]
    for am in re.finditer(r'(\d[\d,\.]*)\s*(万)?\s*円', tail):
        amount = _to_yen(am.group(1), am.group(2))
        if 1000 <= amount <= 1000000:
            return amount
    return None


def _is_trial(text, pos):
    return bool(re.search(r'試用期間', text[max(0, pos - 80):pos]))


def _local_pref(text, pos):
    """給与記載の直前にある最も近い勤務地ラベルを返す ('千葉'|'東京')。
    判定できなければ None（→ 両基準フォールバック）。"""
    before = text[max(0, pos - 30):pos]
    # 直前テキスト内で最後に出現する勤務地語を採用
    cand = []
    for kw, pref in [("東京", "東京"), ("千葉", "千葉"), ("船橋", "千葉"),
                     ("千葉支社", "千葉"), ("東京オフィス", "東京")]:
        idx = before.rfind(kw)
        if idx >= 0:
            cand.append((idx, pref))
    if not cand:
        return None
    # 給与に最も近い（インデックスが大きい）ラベルを採用
    cand.sort()
    return cand[-1][1]


def _is_example_context(text, pos):
    """その金額が「給与例・モデル年収・想定月収」など参考値の文脈にあるか。
    募集給与ではない参考値は最賃判定から除外する。"""
    # 直前60字以内に給与例を示す語があれば参考値とみなす
    before = text[max(0, pos - 60):pos]
    example_words = [
        "給与例", "年収例", "月収例", "モデル年収", "モデル月収",
        "想定年収", "想定月収", "年収モデル", "収入例", "月収35",  # 「月収例」表記ゆれ対策
    ]
    # 「月収」が給与ラベルとして使われる場合と、給与例の場合の切り分け：
    # 「月収例」「想定月収」「月収◯◯万円（…）」のように例示文脈なら除外
    for w in ["給与例", "年収例", "月収例", "モデル年収", "モデル月収",
              "想定年収", "想定月収", "年収モデル", "収入例"]:
        if w in before:
            return True
    return False


def _label_for(text, pos):
    """給与記載の直前から雇用形態・学歴ラベルを推定。
    試用期間か本給かの断定は誤りやすいため行わない。全給与をフラットに判定し、
    どれが試用期間中かは（試用期間の記載がある求人では）人が確認する方針。"""
    window = text[max(0, pos - 40):pos]
    for edu in ["専門卒", "高専卒", "大学卒", "大卒", "高卒", "短大卒", "院卒"]:
        if edu in window:
            return edu
    for label in ["正社員", "契約社員", "パート", "アルバイト", "嘱託", "派遣"]:
        if label in window:
            return label
    return ""


def _extract_monthly_hours(text):
    """月の所定労働時間（月168時間、168時間／月 等）を抽出。取れなければ None。"""
    m = re.search(r'(?:月\s*|1ヶ月\s*|一ヶ月\s*)(\d{2,3})\s*時間', text)
    if not m:
        m = re.search(r'(\d{2,3})\s*時間\s*(?:前後|程度)?[／/]\s*月', text)
    if not m:
        return None
    h = int(m.group(1))
    # 月所定として現実的な範囲（おおむね120〜250時間）
    if 120 <= h <= 250:
        return h
    return None


def _has_shift_work(text):
    """通常の月22日8時間で計算できない勤務形態かを判定。

    判断基準は「シフト制かどうか」ではなく「1日の実働時間が取れるか」。
    実働時間が原稿から取れれば計算可能なので False（＝人へ回さない）。
    実働が取れず、かつ月単位の所定（月◯時間）でしか書かれていない、
    または2勤2休等で1日の実働が定義できない場合のみ True（＝人へ回す）。
    """
    # 1日の実働時間が取れるなら、シフト/フレックスでも計算できる
    daily_hours, _ = extract_daily_work_hours(text)
    if daily_hours is not None:
        return False

    # 実働が取れない場合のみ、変則勤務かどうかを見る
    signals = ["2勤2休", "二勤二休", "変形労働", "交替制", "交代制", "シフト制",
               "2交替", "3交替", "夜勤", "日勤・夜勤", "フレックス"]
    hit = any(s in text for s in signals)
    # 「月◯時間」など月単位所定の明記
    monthly_hours = re.search(r'(月\s*\d{2,3}\s*時間|\d{2,3}\s*時間[^\d]{0,4}／?\s*月)', text)
    # 変則勤務の語があり、かつ1日の実働も月所定も取れない → 計算不能、人へ
    return hit and (monthly_hours is not None or daily_hours is None)


def _wage_band(prefix):
    return {
        "月給": (50000, 3000000), "月額": (50000, 3000000),
        "基本給": (50000, 3000000), "月収": (50000, 3000000),
        "時給": (700, 10000), "日給": (4000, 100000),
        "年俸": (1000000, 30000000),
    }[prefix]


def _collect(text):
    """全給与記載を [(pos, kind, low, raw, is_range, label), ...] で返す。
    給与例・モデル年収などの参考値は除外する。"""
    out = []
    pat = re.compile(
        r'(月給|月額|基本給|月収|時給|日給|年俸)'
        r'(?:[（(][^）)]{0,12}[）)])?'   # 「（基本給／職務給）」のような付随カッコを許容
        r'[^\d]{0,8}'
        r'(\d[\d,\.]*)\s*(万)?\s*円?'
        r'(?:\s*[〜～\-ー~]\s*(\d[\d,\.]*)\s*(万)?\s*円?)?'
    )
    for m in pat.finditer(text):
        kind = m.group(1)
        # 給与例・モデル年収などの参考値は除外
        if _is_example_context(text, m.start()):
            continue
        low = _to_yen(m.group(2), m.group(3))
        lo, hi = _wage_band(kind)
        if not (lo <= low <= hi):
            continue
        out.append((m.start(), kind, low, m.group(0).strip(),
                    m.group(4) is not None, _label_for(text, m.start())))

    # 同じ給与形態×同じ下限額の重複を除去（PRコピーと給与欄で同額が二重に出るのを防ぐ）
    # より詳しい表記（長いraw＝幅表記つき等）を代表として残す
    dedup = {}
    order = []
    for item in out:
        pos, kind, low, raw, isr, lbl = item
        key = (kind, low)
        if key not in dedup:
            dedup[key] = item
            order.append(key)
        else:
            # 既存より詳しい（長い）rawなら差し替え
            if len(raw) > len(dedup[key][3]):
                dedup[key] = item
    return [dedup[k] for k in order]


def _monthly_to_hourly(base, text):
    """月給を時給換算する。戻り値: (時給, 計算式の説明文)
    優先順位:
      1. 月所定時間が明記 → 月給 ÷ 月所定時間
      2. 年間休日と1日実働が取れる → 月給 ÷ (月日数 × 実働)
      3. 取れない → 月給 ÷ 22日 ÷ 8時間（フォールバック）
    """
    monthly_hours = _extract_monthly_hours(text)
    if monthly_hours is not None:
        hourly = base / monthly_hours
        return hourly, f"÷月{monthly_hours}時間"

    holidays, _ = extract_annual_holidays(text)
    daily_hours, _ = extract_daily_work_hours(text)
    days = round((365 - holidays) / 12, 1) if holidays is not None else FALLBACK_DAYS
    hours = daily_hours if daily_hours is not None else FALLBACK_HOURS
    return _hourly(base, days, hours), f"÷{days}日÷{hours}h"


def _judge_one(text, item, multi_loc):
    """1つの給与記載を検算して (status, line) を返す。status: 'ok'|'ng'|'check'"""
    pos, kind, low, raw, is_range, label = item
    tag = f"{label}：" if label else ""
    rng = "（下限判定）" if is_range else ""

    # 時給
    if kind == "時給":
        local_pref = _local_pref(text, pos)
        if multi_loc and local_pref is None:
            ok_chiba = low >= CHIBA
            ok_tokyo = low >= TOKYO
            if ok_chiba and ok_tokyo:
                return "ok", f"{tag}{raw} → 千葉・東京いずれの最賃もクリア{rng}"
            if ok_chiba and not ok_tokyo:
                return "check", f"{tag}{raw} → 千葉{CHIBA}円はクリアだが東京{TOKYO}円は未達。勤務地の確認要{rng} 🟡"
            return "ng", f"{tag}{raw} → 千葉{CHIBA}円も未達{rng} 🔴"
        else:
            # 近傍に勤務地明記あり、または単一勤務地
            if local_pref:
                pref, mw = (local_pref, TOKYO if local_pref == "東京" else CHIBA)
            else:
                pref, mw = ("東京", TOKYO) if ("東京都" in text or "東京オフィス" in text) else ("千葉", CHIBA)
            if low >= mw:
                return "ok", f"{tag}{raw} → {pref}最賃{mw}円クリア{rng}"
            return "ng", f"{tag}{raw} < {pref}最賃{mw}円{rng} 🔴"

    # 日給
    if kind == "日給":
        dh, _ = extract_daily_work_hours(text)
        if dh is None:
            return "check", f"{tag}{raw} → 労働時間不明で時給換算不可。手動確認要 🟡"
        eff = low / dh
        pref, mw = ("東京", TOKYO) if ("東京都" in text or "東京オフィス" in text) else ("千葉", CHIBA)
        if multi_loc:
            if eff >= TOKYO:
                return "ok", f"{tag}{raw}÷{dh}h=時給{eff:.0f}円 → 千葉・東京ともクリア"
            if eff >= CHIBA:
                return "check", f"{tag}{raw}÷{dh}h=時給{eff:.0f}円 → 千葉はクリア、東京未達。勤務地確認要 🟡"
            return "ng", f"{tag}{raw}÷{dh}h=時給{eff:.0f}円 < 千葉{CHIBA}円 🔴"
        if eff >= mw:
            return "ok", f"{tag}{raw}÷{dh}h=時給{eff:.0f}円 → {pref}最賃{mw}円クリア"
        return "ng", f"{tag}{raw}÷{dh}h=時給{eff:.0f}円 < {pref}最賃{mw}円 🔴"

    # 年俸 → 月額換算（÷12）
    if kind == "年俸":
        monthly = low / 12
        base = monthly
        hourly, calc = _monthly_to_hourly(base, text)
        pref, mw = ("東京", TOKYO) if ("東京都" in text or "東京オフィス" in text) else ("千葉", CHIBA)
        note = f"{tag}年俸{low:,}円÷12={monthly:,.0f}円 {calc}=時給{hourly:.0f}円"
        if multi_loc:
            if hourly >= TOKYO:
                return "ok", f"{note} → 千葉・東京ともクリア"
            if hourly >= CHIBA:
                return "check", f"{note} → 千葉クリア東京未達。勤務地確認要 🟡"
            return "ng", f"{note} < 千葉{CHIBA}円 🔴"
        if hourly >= mw:
            return "ok", f"{note} → {pref}最賃{mw}円クリア"
        return "ng", f"{note} < {pref}最賃{mw}円 🔴"

    # 月給系
    pos2 = pos
    local = text[pos2:pos2 + 120]
    lot = _extract_fixed_overtime_local(local)
    base = low - lot if lot else low
    hourly, calc = _monthly_to_hourly(base, text)
    base_note = (f"基本給{base:,}円（{raw}−固定残業{lot:,}円）" if lot else raw)
    pref, mw = ("東京", TOKYO) if ("東京都" in text or "東京オフィス" in text) else ("千葉", CHIBA)
    note = f"{tag}{base_note} {calc}=時給{hourly:.0f}円{rng}"
    if multi_loc:
        if hourly >= TOKYO:
            return "ok", f"{note} → 千葉・東京ともクリア"
        if hourly >= CHIBA:
            return "check", f"{note} → 千葉クリア東京未達。勤務地確認要 🟡"
        return "ng", f"{note} < 千葉{CHIBA}円 🔴"
    if hourly >= mw:
        return "ok", f"{note} → {pref}最賃{mw}円クリア"
    return "ng", f"{note} < {pref}最賃{mw}円 🔴"


def _trial_no_fixed_overtime(text):
    """「試用期間中は固定残業代なし」等、試用期間中に固定残業代が外れる記載があるか。"""
    for m in re.finditer(r'試用期間', text):
        tail = text[m.end():m.end() + 80]
        if re.search(r'固定残業[代手当]*\s*(?:は)?\s*(?:な|無)', tail):
            return True
    return False


def _collect_trial_salaries(text, known_kinds_amounts):
    """試用期間中に記載された給与額を拾い、最賃計算対象として返す。
    固定残業外れ（別処理）はここでは扱わない。
    試用期間給与に固定残業代が併記されていれば、引いた基本給で判定する。
    Returns: [(kind, amount, raw, fixed_ot), ...]（重複除去済み、fixed_otは控除額）
    """
    out = []
    seen = set()
    for m in re.finditer(r'試用期間', text):
        # 試用期間の記載は一文で完結する。句点・改行・次の見出しまでで区切る
        rest = text[m.end():m.end() + 120]
        cut = len(rest)
        for stop in ['。', '\n', '給与欄', '勤務時間', '勤務地']:
            idx = rest.find(stop)
            if idx != -1:
                cut = min(cut, idx)
        tail = rest[:cut]
        # 固定残業「外れ」のケースはここでは拾わない（_judge_trial_no_fixed_otが担当）
        if re.search(r'固定残業[代手当]*\s*(?:は)?\s*(?:な|無)', tail):
            continue
        # この試用期間欄に固定残業代（金額）が併記されているか
        # 固定残業の金額は「固定残業代」の語の直後の範囲から、円が付いた
        # 現実的な額を取る（順序非依存。fixed_overtime_check.pyと同じ考え方）。
        # 「32時間分」の32は円が付かないので拾わない。
        fixed_ot = 0
        fom = re.search(r'固定残業[代手当]*', tail)
        if fom:
            ot_section = tail[fom.end():fom.end() + 60]
            am = re.search(r'(\d[\d,\.]*)\s*(万)?\s*円', ot_section)
            if am:
                v = _to_yen(am.group(1), am.group(2))
                if 1000 <= v <= 1000000:
                    fixed_ot = v
        for mm in re.finditer(r'(月給|月額|時給|日給|月収)[^\d]{0,6}(\d[\d,\.]*)\s*(万)?', tail):
            kind = mm.group(1)
            amount = _to_yen(mm.group(2), mm.group(3))
            band = {"月給": (50000, 3000000), "月額": (50000, 3000000),
                    "月収": (50000, 3000000), "時給": (700, 10000),
                    "日給": (4000, 100000)}.get(kind)
            if not band or not (band[0] <= amount <= band[1]):
                continue
            key = (kind, amount)
            if key in seen:
                continue
            seen.add(key)
            # 月給系のみ固定残業を引く（時給・日給には適用しない）
            ot = fixed_ot if kind in ("月給", "月額", "月収") else 0
            out.append((kind, amount, mm.group(0).strip(), ot))
    return out


def _judge_trial_salary(text, kind, amount, raw, fixed_ot=0):
    """試用期間中の給与1件を最賃判定する。Returns: (status, line)"""
    pref = "東京" if ("東京都" in text or "東京オフィス" in text) else "千葉"
    multi_loc = ("東京都" in text or "東京オフィス" in text) and "千葉県" in text
    if kind == "時給":
        hourly = amount
        note = f"試用期間中：時給{amount:,}円"
    elif kind == "日給":
        daily_hours, _ = extract_daily_work_hours(text)
        h = daily_hours if daily_hours is not None else FALLBACK_HOURS
        hourly = amount / h
        note = f"試用期間中：日給{amount:,}円÷{h}h=時給{hourly:.0f}円"
    else:
        base = amount - fixed_ot
        hourly, calc = _monthly_to_hourly(base, text)
        if fixed_ot:
            note = (f"試用期間中：基本給{base:,}円（{kind}{amount:,}円−固定残業{fixed_ot:,}円）"
                    f" {calc}=時給{hourly:.0f}円")
        else:
            note = f"試用期間中：{kind}{amount:,}円 {calc}=時給{hourly:.0f}円"
    if multi_loc:
        if hourly >= TOKYO:
            return "ok", f"{note} → 千葉・東京ともクリア"
        if hourly >= CHIBA:
            return "check", f"{note} → 千葉クリア東京未達。勤務地確認要 🟡"
        return "ng", f"{note} < 千葉{CHIBA}円 🔴"
    mw = TOKYO if pref == "東京" else CHIBA
    if hourly >= mw:
        return "ok", f"{note} → {pref}最賃{mw}円クリア"
    return "ng", f"{note} < {pref}最賃{mw}円 🔴"


def _trial_pay_differs(text, known_amounts=None):
    """試用期間中に給与が本来と異なり、かつ未判定の給与があるか。
    - 「試用期間中の待遇変更なし」等が明記されていれば False
    - 試用期間中の固定残業外れ（月給額は同じ）は除外
    - 試用期間中に出てくる金額が、既に判定済みの給与額(known_amounts)に
      含まれていれば、確認済みなので False（無意味な注記を避ける）
    - 上記以外で、試用期間の近くに未判定の金額があれば True
    """
    known_amounts = known_amounts or set()
    if re.search(r'試用期間[^。\n]{0,20}(?:待遇)?[^。\n]{0,6}変更(?:の点)?\s*(?:は)?\s*なし', text):
        return False
    if re.search(r'試用期間中の待遇変更なし', text):
        return False

    for m in re.finditer(r'試用期間', text):
        tail = text[m.end():m.end() + 60]
        # 固定残業の有無だけが変わるケースは除外（別途計算済み）
        if re.search(r'固定残業[代手当]*\s*(?:は)?\s*な|固定残業[代手当]*\s*(?:は)?\s*無', tail):
            continue
        # 試用期間中の金額を拾う
        am = re.search(r'(?:月給|月額|時給|日給|月収)[^\d]{0,4}(\d[\d,\.]*)\s*(万)?', tail)
        if not am:
            continue
        trial_amount = _to_yen(am.group(1), am.group(2))
        # その金額が既に判定済みの給与に含まれていれば、確認不要
        if trial_amount in known_amounts:
            continue
        return True
    return False


def _judge_trial_no_fixed_ot(text):
    """試用期間中に固定残業代が外れる場合、試用期間中の実月給（本来の月給−固定残業代）で
    最賃を判定する。判定対象がなければ None。
    Returns: ('ok'|'ng', line) or None
    """
    # 本来の月給を拾う（最初の月給系）
    sm = re.search(r'(?:月給|月額|基本給|月収)[^\d（）()]{0,8}(\d[\d,\.]*)\s*(万)?\s*円?', text)
    if not sm:
        return None
    monthly = _to_yen(sm.group(1), sm.group(2))
    if not (50000 <= monthly <= 3000000):
        return None
    # 本来の固定残業代（金額のあるもの）を拾う。「固定残業代なし」は飛ばす。
    lot = None
    for m in re.finditer(r'固定残業[代手当]*', text):
        tail = text[m.end():m.end() + 60]
        if re.match(r'\s*(?:は)?\s*(?:な|無)', tail):
            continue  # 「固定残業代なし」はスキップ
        am = re.search(r'(\d[\d,\.]*)\s*(万)?\s*円', tail)
        if am:
            val = _to_yen(am.group(1), am.group(2))
            if 1000 <= val <= 1000000:
                lot = val
                break
    if not lot:
        return None  # 金額のある固定残業代が取れなければ計算できない
    trial_monthly = monthly - lot  # 試用期間中は固定残業代が外れる

    pref = "東京" if ("東京都" in text or "東京オフィス" in text) else "千葉"
    mw = TOKYO if pref == "東京" else CHIBA
    hourly, calc = _monthly_to_hourly(trial_monthly, text)
    line = (f"試用期間中：{monthly:,}円−固定残業{lot:,}円={trial_monthly:,}円 "
            f"{calc}=時給{hourly:.0f}円")
    if hourly >= mw:
        return "ok", f"{line} → {pref}最賃{mw}円クリア"
    return "ng", f"{line} < {pref}最賃{mw}円 🔴"


def check_min_wage_Bplus(text):
    """B+案：全形態を検算。結果を添えて返す。"""
    items = _collect(text)
    if not items:
        return []  # 給与記載なし → 判定不能、誤検知回避で空

    multi_loc = ("東京都" in text or "東京オフィス" in text) and "千葉県" in text
    kinds = list(dict.fromkeys(k for _, k, *_ in items))

    judged = [_judge_one(text, it, multi_loc) for it in items]

    # 試用期間中に固定残業代が外れる場合、その試用期間中の月給を計算して判定行に追加
    if _trial_no_fixed_overtime(text):
        tj = _judge_trial_no_fixed_ot(text)
        if tj is not None:
            judged.append(tj)

    # 試用期間中に給与が明記されている場合、その給与も計算して判定行に追加
    # （同額でも出す＝スプレッドシートだけで試用期間の給与変動を確認できるようにする）
    for kind, amount, raw, fixed_ot in _collect_trial_salaries(text, None):
        judged.append(_judge_trial_salary(text, kind, amount, raw, fixed_ot))

    statuses = [s for s, _ in judged]
    # 試用期間行を追加した結果、項目が1つだけかどうかで単純判定を決める
    simple = len(judged) == 1 and not multi_loc

    # 単純求人：確定判定
    if simple:
        status, line = judged[0]
        if status == "ok":
            return [f"・最低賃金：{line}\n  ✅OK"]
        mark = "🔴NG" if status == "ng" else "🟡要確認"
        return [f"・最低賃金：{line}\n  {mark}"]

    # 複数形態 or 複数勤務地 or 試用期間行あり：全結果を添える
    lines = [f"  {line}" for _, line in judged]
    body = "\n".join(lines)

    if "ng" in statuses:
        head = "・最低賃金：最賃未達の給与があります（要修正）"
        mark = "🔴NG"
    elif "check" in statuses:
        head = "・最低賃金：勤務地等の確認が必要な給与があります"
        mark = "🟡要確認"
    else:
        head = "・最低賃金：記載の全給与が最賃をクリア"
        mark = "✅OK"

    return [f"{head}\n{body}\n  {mark}"]


if __name__ == "__main__":
    import json
    samples = json.load(open("/home/claude/samples.json", encoding="utf-8"))
    for name, txt in samples.items():
        print(f"\n=== [B+] {name} ===")
        res = check_min_wage_Bplus(txt)
        if not res:
            print("  ✅OK / 対象外（指摘なし）")
        for r in res:
            print("  " + r.replace("\n", "\n  "))
