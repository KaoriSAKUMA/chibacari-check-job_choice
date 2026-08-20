#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
リンク死活確認（link_checker）

設計方針:
  - 原稿内のURLを抽出し、実際にアクセスして生存を確認する
  - 自社 chibacari.com は原則スキップ。ただし以下のコンテンツURLは例外的に確認する:
      ・求人情報      /career/job/detail/?id=
      ・インタビュー  /career/company/article/detail/?id=
    （応募ボタン・管理画面など機能系の自社URLは確認不要のためスキップ）
  - SNS等のbot対策で正常でも 403/429 等を返すサイトは「確認不可🟡」として人へ回す
    （機械的に「リンク切れ」と誤検知しないため）
  - 他の detect_* と同様、指摘リスト（list[str]）を返す。問題なしなら空リスト
  - 外部サイトへの過剰アクセスを避けるため、同一ホストへの連続アクセスには間隔を空ける

依存: requests（check_job.py で既に import 済み）
"""

import re
import time
import ssl
from urllib.parse import urlparse

try:
    import requests
    from requests.adapters import HTTPAdapter
    try:
        from urllib3.util.ssl_ import create_urllib3_context
    except ImportError:
        create_urllib3_context = None
except ImportError:
    requests = None
    HTTPAdapter = None
    create_urllib3_context = None


class _LegacySSLAdapter(HTTPAdapter if HTTPAdapter else object):
    """SSLハンドシェイク失敗（古いサーバー）向けに、暗号方式の許容範囲を
    広げたコンテキストで接続するアダプタ。証明書検証は維持する。"""
    def init_poolmanager(self, *args, **kwargs):
        if create_urllib3_context is not None:
            ctx = create_urllib3_context()
            # 古いサーバーが要求する暗号方式・TLSバージョンも許可（検証は残す）
            try:
                ctx.set_ciphers("DEFAULT@SECLEVEL=1")
            except Exception:
                pass
            try:
                ctx.options &= ~ssl.OP_NO_TLSv1
                ctx.options &= ~ssl.OP_NO_TLSv1_1
            except Exception:
                pass
            kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


def _make_legacy_session():
    """古いSSLサーバー向けの requests セッションを返す。"""
    s = requests.Session()
    adapter = _LegacySSLAdapter()
    s.mount("https://", adapter)
    return s


# ── 設定 ───────────────────────────────────────────────
TIMEOUT = 10                     # 1URLあたりのタイムアウト秒
SLEEP_BETWEEN = 0.5              # 連続アクセスの間隔（相手サーバーへの配慮）
RETRY_COUNT = 3                  # 403/タイムアウト等の一時エラー時の試行回数
RETRY_WAIT = 2.0                 # リトライ前の待機秒（回ごとに増やす）

# ブラウザを模したヘッダー（bot対策サイトの回避を試みる）
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# 自社ドメインで、例外的に死活確認するパス（コンテンツURL）
OWN_DOMAIN = "chibacari.com"
OWN_CHECK_PATHS = [
    "/career/job/detail/",
    "/career/company/article/detail/",
]

# bot対策が強く、正常でもエラーを返しやすいホスト（確認不可として人へ回す）
BOT_PROTECTED_HOSTS = [
    "youtube.com", "youtu.be", "instagram.com", "x.com", "twitter.com",
    "facebook.com", "tiktok.com", "linkedin.com",
]

# 「確認不可」とみなすステータスコード（生存・切れの判定をしない）
INCONCLUSIVE_CODES = {401, 403, 405, 429, 503}


def extract_urls(text):
    """原稿からURLを抽出（重複除去・出現順保持）。末尾の括弧や句読点は除去。"""
    raw = re.findall(r'https?://[^\s　「」（）()\[\]<>"\']+', text)
    cleaned = []
    seen = set()
    for u in raw:
        # 末尾につきやすい記号を剥がす
        u = u.rstrip('.,、。:：;；')
        if u not in seen:
            seen.add(u)
            cleaned.append(u)
    return cleaned


def _host_of(url):
    try:
        return urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def _should_check_own(url):
    """自社URLのうち、確認対象（求人・インタビュー）かどうか。"""
    path = urlparse(url).path
    return any(p in path for p in OWN_CHECK_PATHS)


def _classify(url):
    """URLを 'check'（確認する）/ 'skip'（自社機能系）/ 'botsite'（要目視）に分類。"""
    host = _host_of(url)
    if OWN_DOMAIN in host:
        return "check" if _should_check_own(url) else "skip"
    if any(b in host for b in BOT_PROTECTED_HOSTS):
        return "botsite"
    return "check"


def _sns_format_valid(url):
    """SNS URLの形式が妥当か（アクセスせずに判定）。
    Returns: (valid:bool, reason:str)"""
    p = urlparse(url)
    host = p.netloc.lower()
    # 空白文字の混入チェック
    if any(c.isspace() for c in url):
        return False, "URLに空白が混入"
    # 全角文字混入チェック
    if any(ord(c) > 0x7F for c in url):
        return False, "URLに全角文字が混入"
    # スキーム
    if p.scheme not in ("http", "https"):
        return False, "スキームが不正"
    # ホストが空、またはパスのみのアカウント指定があるか（SNSはアカウント名が必要なことが多い）
    if not host:
        return False, "ホスト名なし"
    # YouTube/X等は通常ドメイン直下にアカウント or channel パスが続く
    return True, "形式OK"


def _probe_legacy(url):
    """SSLハンドシェイク失敗時、暗号方式を緩めたセッションで生死を再確認する。
    Returns: ('alive'|'dead'|None, detail) … 判定できなければ None を返す。"""
    if requests is None:
        return None
    try:
        s = _make_legacy_session()
        r = s.get(url, headers=BROWSER_HEADERS, timeout=TIMEOUT,
                  allow_redirects=True, stream=True)
        code = r.status_code
        if code < 400:
            return "alive", f"OK({code}・旧SSL設定)"
        if code in (404, 410):
            return "dead", f"ページなし({code})"
        # その他のコードは判定保留（呼び出し側でSSLエラー扱いに戻す）
        return None
    except Exception:
        # 緩めても駄目ならSSLエラーのまま人へ
        return None


def _probe(url, retry=True):
    """1URLにアクセスして結果を返す。
    403/429/タイムアウト等の一時エラーは RETRY_COUNT 回までリトライ。
    Returns: ('alive'|'dead'|'inconclusive'|'error', detail:str)"""
    if requests is None:
        return "inconclusive", "requestsモジュール未導入"

    attempts = RETRY_COUNT if retry else 1
    last_detail = ""
    for i in range(attempts):
        if i > 0:
            time.sleep(RETRY_WAIT * i)  # 回ごとに待機を延ばす
        try:
            r = requests.head(url, headers=BROWSER_HEADERS, timeout=TIMEOUT,
                             allow_redirects=True)
            if r.status_code == 405 or r.status_code >= 400:
                r = requests.get(url, headers=BROWSER_HEADERS, timeout=TIMEOUT,
                                 allow_redirects=True, stream=True)
            code = r.status_code
            if code < 400:
                return "alive", f"OK({code})"
            if code in (404, 410):
                return "dead", f"ページなし({code})"   # 切れは確定。リトライ不要
            if code in INCONCLUSIVE_CODES:
                last_detail = f"制限{code}"
                continue                                # リトライ対象
            last_detail = f"エラー{code}"
            continue
        except requests.exceptions.SSLError:
            # SSLハンドシェイク失敗（古いサーバー）→ 暗号方式を緩めて再試行
            legacy_result = _probe_legacy(url)
            if legacy_result is not None:
                return legacy_result
            return "inconclusive", "SSLエラー"
        except requests.exceptions.ConnectionError:
            last_detail = "つながらない"
            # 接続失敗はリトライしても改善しにくいが、一時的な可能性もあるので続行
            continue
        except requests.exceptions.Timeout:
            last_detail = "時間切れ"
            continue
        except Exception as e:
            return "inconclusive", f"確認エラー: {e}"

    # リトライ尽きた。接続失敗が続いた場合は dead 寄り、それ以外は inconclusive
    if "つながらない" in last_detail:
        return "dead", last_detail + f"（{attempts}回試行）"
    return "inconclusive", last_detail + f"（{attempts}回試行）"


def check_links(text, do_probe=True):
    """
    リンク死活確認。URLごとに1行のフラットな結果リスト（list[str]）を返す。
    出現順を保持し、各行は "・〔URL〕 → 到達OK／🟡 要目視（理由）／🔴 リンク切れ（理由）" 形式。
    do_probe=False なら抽出と分類のみ（外部通信なし、テスト用）。

    判定ルール:
      - 切れ（404/410/接続失敗が継続）→ 🔴 リンク切れ
      - 形式が壊れたSNS → 🔴 リンク切れ・記載ミス
      - SNS等でbot対策により生死が取れない → 🟡 要目視（人が開いて確認）
      - 生存 → 到達OK
      - 自社機能系（応募ボタン・管理画面等）→ スキップ（結果に含めない）
    """
    urls = extract_urls(text)
    if not urls:
        return []

    lines = []
    last_host = None

    for url in urls:
        kind = _classify(url)
        if kind == "skip":
            continue

        # SNSは形式が壊れていれば即NG（アクセス不要）
        if kind == "botsite":
            valid, reason = _sns_format_valid(url)
            if not valid:
                lines.append(f"・{url} → 🔴 リンク切れ・記載ミス（{reason}）")
                continue
            # 形式OKなら実アクセスを試みる（下の共通処理へ）

        if not do_probe:
            # 通信なしモード：SNSは要目視、その他は未確認表示
            if kind == "botsite":
                lines.append(f"・{url} → 🟡 要目視（通信なしモード：生死未確認）")
            else:
                lines.append(f"・{url} → （通信なしモード：未確認）")
            continue

        # 同一ホスト連続アクセスには間隔を空ける
        host = _host_of(url)
        if host == last_host:
            time.sleep(SLEEP_BETWEEN)
        last_host = host

        status, detail = _probe(url, retry=True)
        if status == "dead":
            lines.append(f"・{url} → 🔴 リンク切れ（{detail}）")
        elif status == "inconclusive":
            if kind == "botsite":
                lines.append(f"・{url} → 🟡 要目視（SNS等・アクセス制限{detail}のため開いて確認）")
            else:
                lines.append(f"・{url} → 🟡 要目視（{detail}）")
        else:
            lines.append(f"・{url} → 到達OK")

    return lines


if __name__ == "__main__":
    # 抽出・分類のロジックテスト（外部通信なし）
    sample = """
    ●稲毛自動車教習所HP https://ids-go.co.jp/
    YouTube：https://www.youtube.com/channel/UCQyjMrvHlwLaPizwH9Zkd3w
    X：https://x.com/IDSGO
    応募はこちら https://www.chibacari.com/career/user/job/entry/?id=20230522
    社員インタビュー https://www.chibacari.com/career/company/article/detail/?id=123
    この企業の求人 https://www.chibacari.com/career/job/detail/?id=20230521
    導入実績 https://snpm.jp/introduction/
    """
    urls = extract_urls(sample)
    print("=== 抽出されたURLと分類 ===")
    for u in urls:
        print(f"  [{_classify(u):8}] {u}")
    print("\n=== do_probe=False（分類のみ）===")
    for line in check_links(sample, do_probe=False):
        print(line)
