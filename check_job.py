#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import json
import logging
import logging.handlers
import time
from datetime import datetime
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
import anthropic
import openai
import gspread
from google.oauth2.service_account import Credentials
import requests
import re

from pre_detector import (
    detect_halfwidth_symbols,
    detect_env_dependent_chars,
    detect_kari,
    detect_colon_mix,
    detect_railway_names,
    detect_typos,
    check_links,
    extract_urls,
)
from prompt_step1 import PROMPT_STEP1
from prompt_step2 import PROMPT_STEP2

# 基準ディレクトリ設定
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# .envファイルを読み込む
load_dotenv(os.path.join(BASE_DIR, ".env"))

# ログ設定
LOG_FILE = os.path.join(BASE_DIR, "check_log.txt")

logger = logging.getLogger()
logger.setLevel(logging.INFO)

formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')

# ── ① ローテーティングハンドラ（メインログ）
rotating_handler = logging.handlers.RotatingFileHandler(
    LOG_FILE,
    maxBytes=1 * 1024 * 1024,  # 1MB
    backupCount=8,
    encoding='utf-8'
)
rotating_handler.setFormatter(formatter)
rotating_handler.setLevel(logging.INFO)

# ── ② エラー専用ハンドラ（ERROR以上のみ長期保存）
ERROR_LOG_FILE = os.path.join(BASE_DIR, "check_error.log")
error_handler = logging.handlers.RotatingFileHandler(
    ERROR_LOG_FILE,
    maxBytes=512 * 1024,  # 500KB
    backupCount=5,
    encoding='utf-8'
)
error_handler.setFormatter(formatter)
error_handler.setLevel(logging.ERROR)

# ── ③ コンソール出力
console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)
console_handler.setLevel(logging.INFO)

logger.addHandler(rotating_handler)
logger.addHandler(error_handler)
logger.addHandler(console_handler)


def load_jobs_from_file(page):
    """jobs.txt からURLを読み込み、求人情報リストを返す"""
    jobs_file = os.path.join(BASE_DIR, "jobs.txt")
    if not os.path.exists(jobs_file):
        raise FileNotFoundError(f"jobs.txt が見つかりません: {jobs_file}")

    with open(jobs_file, 'r', encoding='utf-8') as f:
        job_ids = [line.strip() for line in f if line.strip() and not line.startswith('#')]

    logging.info(f"jobs.txt から {len(job_ids)} 件のURLを読み込みました: {job_ids}")

    jobs = []
    for line in job_ids:
        preview_url = line.strip()
        if not preview_url:
            continue

        # URLから数字7桁以上の求人IDを自動抽出
        id_match = re.search(r'(\d{7,})', preview_url)
        job_id = id_match.group(1) if id_match else "不明"

        logging.info(f"求人ID {job_id} を追加: {preview_url}")
        jobs.append({
            "job_id": job_id,
            "company_name": "",
            "job_title": "",
            "preview_url": preview_url
        })

    logging.info(f"合計 {len(jobs)} 件の求人情報を取得しました")
    return jobs


# こだわりタグ全20項目（付与済みタグ抽出用）
ALL_TAG_NAMES = [
    '職種未経験歓迎', '業種未経験歓迎', '転勤なし', '経験者歓迎',
    '原則定時退社', '残業月20時間以内', '年間休日120日以上', '完全週休二日制',
    '完全土日祝休み', '駅徒歩5分以内', '車通勤可', 'インセンティブ・歩合あり',
    'リモートワークOK', '面接1回', '応募者全員と面接', 'WEB面接OK',
    '管理職・管理職候補', '上場企業', '第二新卒歓迎', '新卒採用あり'
]


def extract_attached_tags(text):
    """
    ページテキストの「こだわりから探す」セクションから、この求人に付与されているタグ名を抽出する。
    複数の「こだわりから探す」が出現する場合は、最もタグ数が多いセクションを採用する。
    """
    best = []
    for m in re.finditer(r'こだわりから探す', text):
        window = text[m.start():m.start() + 500]
        found = [tag for tag in ALL_TAG_NAMES if tag in window]
        if len(found) > len(best):
            best = found
    return best


def extract_job_content(text):
    """
    ページ全体のテキストから求人本文部分のみを切り出す。
    「求人詳細」または「企業情報」からフッター直前までを返す。
    """
    start_match = re.search(r'(求人詳細|企業情報)', text)
    if not start_match:
        logging.warning("  開始マーカー（求人詳細/企業情報）が見つかりませんでした。全文を使用します")
        return text

    text_from_start = text[start_match.start():]

    end_match = re.search(r'千葉県の求人・転職・就職サイト', text_from_start)

    if end_match:
        extracted = text_from_start[:end_match.start()]
        logging.info(f"  求人本文を切り出しました（{len(extracted)}文字 / 元:{len(text)}文字）")
        return extracted
    else:
        logging.info(f"  終了マーカーなし。開始マーカー以降を使用します（{len(text_from_start)}文字）")
        return text_from_start


def get_preview_text(page, preview_url):
    """プレビューページのテキストを取得"""
    try:
        page.goto(preview_url, timeout=60000, wait_until="domcontentloaded")
        time.sleep(5)
        text = page.inner_text("body")
        return text

    except PlaywrightTimeout:
        logging.error(f"タイムアウト: {preview_url}")
        return None
    except Exception as e:
        logging.error(f"プレビューページ取得エラー: {str(e)}")
        return None


# リンク先がエラー（リンク切れ・削除・非公開等）であることを示す文言
LINK_ERROR_PHRASES = [
    # 日本語
    "ご利用いただけません",
    "利用できません",
    "ページが見つかりません",
    "ページが見つかりませんでした",
    "お探しのページは見つかりません",
    "お探しのページが見つかりません",
    "ページは存在しません",
    "存在しないか、削除",
    "削除された可能性",
    "削除されている可能性",
    "リンクが破損",
    "リンクが切れている",
    "プロフィールが削除",
    "アカウントは存在しません",
    "アカウントが見つかりません",
    # 英語
    "isn't available",
    "is not available",
    "page not found",
    "page isn't available",
    "content isn't available",
    "no longer available",
    "doesn't exist",
    "account doesn't exist",
    "sorry, this page",
]


def check_links_browser(page, text, nav_timeout=30000, wait_ms=4000):
    """
    原稿内のURLを実際のブラウザ(Playwright)で開き、描画後の中身まで見て
    到達可否を判定する。JSで描画されるエラー（Instagramの「Profileは利用
    できません」等）も検出する。結果は step3_context に転記する行のリスト。
    URLが無い場合は空リストを返す。
    """
    urls = extract_urls(text)
    if not urls:
        return []
    results = []
    for url in urls:
        results.append(_probe_url_browser(page, url, nav_timeout, wait_ms))
    return results


def _probe_url_browser(page, url, nav_timeout, wait_ms):
    """1件のURLをブラウザで開いて到達可否を判定し、結果1行を返す。"""
    tab = None
    try:
        tab = page.context.new_page()
        resp = tab.goto(url, timeout=nav_timeout, wait_until="domcontentloaded")
        status = resp.status if resp is not None else None
        time.sleep(wait_ms / 1000)  # JS描画を待つ
        try:
            title = tab.title() or ""
        except Exception:
            title = ""
        try:
            body = tab.inner_text("body")
        except Exception:
            body = ""
        haystack = (title + "\n" + body).lower()

        # ① HTTPステータスがエラーなら到達不可
        if status is not None and status >= 400:
            return f"・{url} → 到達不可（HTTP {status}・リンク切れの可能性）"
        # ② 中身がエラー表示（ソフト404・削除・非公開）なら到達不可
        for phrase in LINK_ERROR_PHRASES:
            if phrase.lower() in haystack:
                return (
                    f"・{url} → 到達不可（ページがエラー表示：「{phrase}」を検出"
                    f"／リンク切れ・削除・非公開の可能性）"
                )
        return f"・{url} → 到達OK"
    except PlaywrightTimeout:
        return f"・{url} → 到達不可（タイムアウト）"
    except Exception as e:
        return f"・{url} → 確認不可（{type(e).__name__}）"
    finally:
        if tab is not None:
            try:
                tab.close()
            except Exception:
                pass


def clean_ok_fields(result):
    """
    ✅OK と判定された列に余分な補足が混入している場合、'✅OK' の1行に整形する。
    age_limit・min_wage・area_match・fixed_overtime・trial_period はOKでも補足が必要なため対象外。
    step3_context は ✅OK でも「リンクなし／リンクあり＋URL一覧」を残すため対象外。
    """
    SIMPLE_OK_FIELDS = [
        "step1_required_items",
        "step2_typo",
        "social_insurance",
        "discrimination",
        "exaggeration",
        "kodawari_tags",
    ]
    for field in SIMPLE_OK_FIELDS:
        value = result.get(field, "")
        if isinstance(value, str) and "✅OK" in value and "🔴NG" not in value and "🟡要確認" not in value:
            result[field] = "✅OK"
    return result


def _call_claude(client, system_prompt, user_content, max_tokens):
    """Claude APIを1回呼び出してレスポンステキストを返す"""
    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=max_tokens,
        temperature=0,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content}]
    )
    return message.content[0].text


def _call_gpt4o(system_prompt, user_content, max_tokens):
    """OpenAI GPT-4oを呼び出してレスポンステキストを返す"""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("環境変数 OPENAI_API_KEY を設定してください")
    client = openai.OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model="gpt-4o",
        temperature=0,
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content}
        ]
    )
    return response.choices[0].message.content


def _call_with_fallback(step_name, claude_client, system_prompt, user_content, max_tokens):
    """ClaudeでAPIを呼び出し、3回失敗時はGPT-4oにフォールバック"""
    for attempt in range(1, 4):
        try:
            text = _call_claude(claude_client, system_prompt, user_content, max_tokens)
            if attempt > 1:
                logging.info(f"  {step_name}: Claude API {attempt}回目で成功")
            return text, "Claude"
        except Exception as e:
            wait_sec = 5 * attempt
            logging.warning(f"  {step_name}: Claude API失敗（{attempt}回目）: {e} → {wait_sec}秒後リトライ")
            time.sleep(wait_sec)

    logging.warning(f"  {step_name}: Claude API 3回失敗 → GPT-4oにフォールバック")
    try:
        text = _call_gpt4o(system_prompt, user_content, max_tokens)
        logging.info(f"  {step_name}: GPT-4o成功")
        return text, "GPT-4o"
    except Exception as e:
        logging.error(f"  {step_name}: GPT-4oも失敗: {e}")
        raise RuntimeError(f"{step_name}: Claude・GPT-4o両方失敗") from e


def check_with_claude(text, previous_result=None, page=None):
    """Claude APIでテキストをチェック（3回失敗時はGPT-4oにフォールバック）"""
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise ValueError("環境変数 ANTHROPIC_API_KEY を設定してください")

    client = anthropic.Anthropic(api_key=api_key)

    # 各種記号・文字をPythonで事前検出
    halfwidth_issues = detect_halfwidth_symbols(text)
    env_char_issues  = detect_env_dependent_chars(text)
    kari_issues      = detect_kari(text)
    colon_mix_issues = detect_colon_mix(text)
    railway_issues   = detect_railway_names(text)
    typo_issues      = detect_typos(text)
    # リンク到達確認：ブラウザが使える場合は中身まで確認、無い場合は軽量版
    if page is not None:
        link_results = check_links_browser(page, text)
    else:
        link_results = check_links(text)

    if halfwidth_issues:  logging.info(f"  半角記号を事前検出: {len(halfwidth_issues)}種類")
    if env_char_issues:   logging.info(f"  環境依存文字を事前検出: {len(env_char_issues)}件")
    if kari_issues:       logging.info(f"  「(仮)」残存を事前検出: {len(kari_issues)}件")
    if colon_mix_issues:  logging.info(f"  コロン混在を事前検出")
    if railway_issues:    logging.info(f"  路線名要確認を事前検出: {len(railway_issues)}件")
    if typo_issues:       logging.info(f"  誤表記を事前検出: {len(typo_issues)}件")
    if link_results:      logging.info(f"  リンク到達確認: {len(link_results)}件")

    # ユーザーコンテンツを構築
    prefix = ""

    if previous_result:
        prefix += (
            f"【参考：同一企業の別求人チェック結果】\n"
            f"{json.dumps(previous_result, ensure_ascii=False, indent=2)}\n\n"
            f"上記は同一企業の別求人のチェック結果です。参考情報として提示しますが、以下を厳守してください：\n"
            f"・参考結果に書かれている指摘を、当該求人にそのまま転記してはならない\n"
            f"・当該求人の原稿内に同じ問題が実在するかを必ず確認し、実在する場合のみ指摘する\n"
            f"・「同一企業別求人と同一指摘」「同企業の求人IDxxは該当あり」などの参照表現は出力禁止\n"
            f"・参考結果との比較コメント（「本求人は該当なし」等）も出力禁止\n\n"
        )

    if halfwidth_issues:
        prefix += "【事前検出：半角記号】\n"
        prefix += "以下の半角記号が検出されました。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(halfwidth_issues) + "\n\n"

    if env_char_issues:
        prefix += "【事前検出：環境依存文字】\n"
        prefix += "以下の環境依存文字が検出されました。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(env_char_issues) + "\n\n"

    if kari_issues:
        prefix += "【事前検出：(仮)残存】\n"
        prefix += "以下の「(仮)」表記が残存しています。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(kari_issues) + "\n\n"

    if colon_mix_issues:
        prefix += "【事前検出：コロン混在】\n"
        prefix += "半角コロンと全角コロンの混在が検出されました。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(colon_mix_issues) + "\n\n"

    if railway_issues:
        prefix += "【事前検出：路線名】\n"
        prefix += "以下の路線名に変更・要確認があります。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(railway_issues) + "\n\n"

    if typo_issues:
        prefix += "【事前検出：誤表記】\n"
        prefix += "以下の誤表記が検出されました。step2_typoに必ず含めて指摘してください：\n"
        prefix += "\n".join(typo_issues) + "\n\n"

    # リンク到達確認：URLがある場合はその結果を、無い場合は「リンクなし」をstep3_contextへ
    prefix += "【事前検出：リンク到達確認】\n"
    if link_results:
        prefix += (
            "原稿内のURLについて到達可否を自動確認しました。step3_contextの先頭に"
            "「リンクあり（要目視確認）」と書き、以下の結果をそのまま列挙してください"
            "（自分で判定し直さず、この結果を転記すること）：\n"
        )
        prefix += "\n".join(link_results) + "\n\n"
    else:
        prefix += (
            "原稿内にURL（http:// または https:// で始まるリンク）は検出されませんでした。"
            "step3_contextには「✅OK」改行「リンクなし」とだけ出力してください。\n\n"
        )

    if prefix:
        user_content = prefix + f"【チェック対象原稿】\n{text}"
    else:
        user_content = text

    try:
        # ── Step 1：表記・法令・必須項目・エリアチェック
        response_text1, used_api1 = _call_with_fallback("Step1", client, PROMPT_STEP1, user_content, 8192)
        json_match1 = re.search(r'\{.*\}', response_text1, re.DOTALL)
        if not json_match1:
            logging.error(f"Step1: {used_api1} APIのレスポンスからJSONを抽出できませんでした")
            logging.error(f"Step1 レスポンス生テキスト: {response_text1}")
            return None

        step1_result = json.loads(json_match1.group())
        logging.info(f"  Step 1 完了（{used_api1}）")

        # ── Step 2：こだわりタグ判定 + 総括
        attached_tags = extract_attached_tags(text)
        if attached_tags:
            attached_tags_str = "　".join(attached_tags)
            logging.info(f"  付与済みこだわりタグ（抽出）: {attached_tags_str}")
        else:
            attached_tags_str = "（なし）"
            logging.info("  付与済みこだわりタグ: なし（こだわりから探すセクション未検出）")

        step2_user_content = (
            f"【付与済みこだわりタグ（システム自動抽出）】\n{attached_tags_str}\n\n"
            f"【チェック対象原稿】\n{text}\n\n"
            f"【ステップ1チェック結果】\n"
            f"{json.dumps(step1_result, ensure_ascii=False, indent=2)}"
        )

        response_text2, used_api2 = _call_with_fallback("Step2", client, PROMPT_STEP2, step2_user_content, 4096)
        json_match2 = re.search(r'\{.*\}', response_text2, re.DOTALL)
        if not json_match2:
            logging.error(f"Step2: {used_api2} APIのレスポンスからJSONを抽出できませんでした")
            logging.error(f"Step2 レスポンス生テキスト: {response_text2}")
            return None

        step2_result = json.loads(json_match2.group())
        logging.info(f"  Step 2 完了（{used_api2}）")

        # Step1 + Step2 の結果を統合
        merged = {**step1_result, **step2_result}
        merged = clean_ok_fields(merged)
        return merged

    except Exception as e:
        logging.error(f"API呼び出しエラー: {str(e)}")
        return None


def get_worksheet():
    """Googleスプレッドシートのワークシートを取得する（main から一度だけ呼び出す）"""
    credentials_path = os.getenv("GOOGLE_CREDENTIALS_PATH")
    if not credentials_path:
        raise ValueError("環境変数 GOOGLE_CREDENTIALS_PATH を設定してください")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    creds = Credentials.from_service_account_file(credentials_path, scopes=scopes)
    client = gspread.authorize(creds)

    spreadsheet_id = "1vn1cLSqQJiphKJXW9Yy-sd1k2CFkjftLQKwaMui1Xcg"
    spreadsheet = client.open_by_key(spreadsheet_id)

    sheet_name = "AIチェック_個別"
    try:
        worksheet = spreadsheet.worksheet(sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=sheet_name, rows=1000, cols=20)
        headers = [
            "チェック日時", "掲載開始日", "求人ID", "会社名", "職種名", "プレビューURL",
            "必須項目", "表記・文法", "語彙・文脈", "年齢制限", "最低賃金",
            "固定残業代", "試用期間", "社会保険", "差別的表現", "誇大表現",
            "勤務地×エリア", "こだわりタグ", "総括", "判定"
        ]
        worksheet.append_row(headers)
        logging.info(f"シート「{sheet_name}」を新規作成しました")

    logging.info(f"スプレッドシート接続完了: シート「{sheet_name}」")
    return worksheet


def write_to_spreadsheet(job_data, check_result, target_date, worksheet):
    """スプレッドシートに1行書き込む（worksheet は引数で受け取る）"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    start_date = target_date.strftime("%Y-%m-%d")

    row = [
        now,
        start_date,
        job_data["job_id"],
        job_data["company_name"],
        job_data["job_title"],
        job_data["preview_url"],
        check_result.get("step1_required_items", ""),
        check_result.get("step2_typo", ""),
        check_result.get("step3_context", ""),
        check_result.get("age_limit", ""),
        check_result.get("min_wage", ""),
        check_result.get("fixed_overtime", ""),
        check_result.get("trial_period", ""),
        check_result.get("social_insurance", ""),
        check_result.get("discrimination", ""),
        check_result.get("exaggeration", ""),
        check_result.get("area_match", ""),
        check_result.get("kodawari_tags", ""),
        check_result.get("summary", ""),
        check_result.get("judgment", "")
    ]

    worksheet.append_row(row)
    logging.info(f"スプレッドシートに書き込み完了: ID={job_data['job_id']}")

    # レート制限対策：書き込み後に1秒待機
    time.sleep(1)


def send_slack_notification(message):
    """Slackに通知を送信"""
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")
    if not webhook_url:
        logging.warning("SLACK_WEBHOOK_URL が設定されていません。Slack通知をスキップします。")
        return

    try:
        payload = {"text": message}
        response = requests.post(webhook_url, json=payload)
        response.raise_for_status()
        logging.info("Slack通知を送信しました")
    except Exception as e:
        logging.error(f"Slack通知送信エラー: {str(e)}")


def main():
    """メイン処理"""
    logging.info("=" * 60)
    logging.info("求人チェック処理を開始します（個別指定モード）")
    logging.info("=" * 60)

    today = datetime.now()
    logging.info(f"実行日: {today.strftime('%Y年%m月%d日')}")

    success_count = 0
    error_count = 0

    # ループ前に一度だけワークシートを取得
    try:
        worksheet = get_worksheet()
    except Exception as e:
        logging.error(f"スプレッドシート接続エラー: {str(e)}")
        send_slack_notification(
            f"【求人チェック失敗】\n"
            f"スプレッドシートへの接続に失敗しました。\n"
            f"エラー: {str(e)}"
        )
        return

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        try:
            # jobs.txt から求人を取得
            jobs = load_jobs_from_file(page)

            if not jobs:
                logging.info("処理する求人がありません")
                send_slack_notification(
                    f"【求人チェック完了（個別指定）】\n"
                    f"処理件数: 0件"
                )
                return

            # 会社ごとに直前のチェック結果を保持（同一企業の指摘ムラ防止）
            company_last_result = {}
            failed_jobs = []  # Claude APIエラー分を溜めるリスト

            # ── メインループ ──────────────────────────────────────
            for i, job in enumerate(jobs, 1):
                logging.info(f"\n[{i}/{len(jobs)}] 処理中: ID={job['job_id']}")

                try:
                    # プレビューページのテキストを取得
                    preview_text = get_preview_text(page, job["preview_url"])
                    if not preview_text:
                        logging.error(f"  プレビューテキスト取得失敗: ID={job['job_id']}")
                        error_count += 1
                        continue

                    # 求人本文部分のみを切り出す
                    preview_text = extract_job_content(preview_text)

                    # ページタイトルから会社名・職種名を取得
                    try:
                        title = page.title()
                        title_match = re.match(r'.+、(.+?)の求人、(.+)$', title)
                        if title_match:
                            job["job_title"] = title_match.group(1).strip()
                            job["company_name"] = title_match.group(2).strip()
                            logging.info(f"  職種名: {job['job_title']} / 会社名: {job['company_name']}")
                        else:
                            logging.warning(f"  タイトルの解析に失敗: {title}")
                    except Exception:
                        pass

                    # Claude APIでチェック
                    company = job["company_name"]
                    previous = company_last_result.get(company)
                    if previous:
                        logging.info(f"  同一企業の前回チェック結果をコンテキストとして付加: {company}")
                    logging.info(f"  Claude APIでチェック中...")
                    check_result = check_with_claude(preview_text, previous_result=previous, page=page)
                    if not check_result:
                        logging.error(f"  Claudeチェック失敗（リトライ待機）: ID={job['job_id']}")
                        failed_jobs.append(job)  # リトライリストに追加
                        continue

                    company_last_result[company] = check_result

                    write_to_spreadsheet(job, check_result, today, worksheet)
                    success_count += 1
                    logging.info(f"  ✓ 完了")

                except Exception as e:
                    logging.error(f"  エラー発生: {str(e)}")
                    error_count += 1
                    continue

            # ── リトライ処理 ──────────────────────────────────────
            if failed_jobs:
                logging.info(f"\n{'='*60}")
                logging.info(f"リトライ開始: {len(failed_jobs)}件 / 60秒待機します...")
                logging.info(f"{'='*60}")
                time.sleep(60)

                for i, job in enumerate(failed_jobs, 1):
                    logging.info(f"\n[リトライ {i}/{len(failed_jobs)}] ID={job['job_id']}")
                    try:
                        preview_text = get_preview_text(page, job["preview_url"])
                        if not preview_text:
                            logging.error(f"  リトライ失敗（テキスト取得不可）: ID={job['job_id']}")
                            error_count += 1
                            continue

                        preview_text = extract_job_content(preview_text)
                        company = job["company_name"]
                        previous = company_last_result.get(company)
                        check_result = check_with_claude(preview_text, previous_result=previous, page=page)

                        if not check_result:
                            logging.error(f"  リトライも失敗: ID={job['job_id']}")
                            error_count += 1
                            continue

                        company_last_result[company] = check_result
                        write_to_spreadsheet(job, check_result, today, worksheet)
                        success_count += 1
                        logging.info(f"  ✓ リトライ成功")

                    except Exception as e:
                        logging.error(f"  リトライ中にエラー: {str(e)}")
                        error_count += 1

        finally:
            browser.close()

    # ── 完了通知 ──────────────────────────────────────────────
    logging.info("=" * 60)
    logging.info(f"処理完了: 成功={success_count}件, エラー={error_count}件")
    logging.info("=" * 60)

    send_slack_notification(
        f"【求人チェック完了（個別指定）】\n"
        f"処理件数: {success_count}件\n"
        f"エラー件数: {error_count}件"
    )


if __name__ == "__main__":
    main()
