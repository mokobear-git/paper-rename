# 論文ファイル名変更

医学・心理学の論文（PDF・Word）を読み取り、次の形式の統一ファイル名を提案するローカルWebアプリです。

```
キーワード＠筆頭著者 雑誌略誌名 発表年.pdf
例) ESDM long-term outcome＠Estes J Am Acad Child Adolesc Psychiatry 2015.pdf
```

## すぐ使う（Web版）
**https://mokobear-git.github.io/paper-rename/** を開くだけで使えます（インストール不要）。ファイルはブラウザの中だけで読み取り、アップロードしません。

| | Web版（`docs/`） | ローカル版（Python） |
|---|---|---|
| 使い方 | URLを開くだけ | `py server.py` |
| PDF・Word(.docx) | ○ | ○ |
| スキャンPDFのOCR | ×（手入力） | ○（Tesseractが必要） |
| 旧形式Word(.doc) | × | × |
| Claudeによるキーワード生成 | × | △（APIキー設定時。未テスト） |

Web版の `docs/index.html` は、ローカル版の画面（`static/index.html`）から `py build_pages.py` で生成します。画面を直したら再生成してください。PDFの読み取りには [pdf.js](https://github.com/mozilla/pdf.js)（Apache-2.0、`docs/lib/`に同梱）を使っています。

## 機能
- 既定では**候補名を表示するだけ**です。「ZIPで保存」または各行の「保存」を押したときだけ、元ファイルと同一内容の改名コピーを作ります（元ファイルは変更しません）。
- 各行の「編集」で、キーワード・筆頭著者・雑誌略誌名・発表年を直せます。
- 同名になる場合は年の後に a・b・c を付けます（設定でオフにできます）。

## ローカル版の必要なもの
- Windows / Python 3.10 以上（`py` コマンド）
- `pip install pymupdf python-docx`
- スキャンPDFのOCRを使う場合は Tesseract（`eng`、日本語は `jpn`）

## 起動
```
py server.py
```
または `起動.bat` をダブルクリック。ブラウザで `http://127.0.0.1:4380/` が開きます（ポートは環境変数 `PORT` で変更可）。`127.0.0.1` のみで待ち受けます。

## 書誌情報の確認方法
1. 本文（PDFは先頭3ページ、Wordは冒頭）から DOI と題名候補を取り出す
2. DOI または題名で Crossref に照会し、**題名が本文に含まれることを確認**してから採用
3. 英文誌の略誌名は PubMed（`source`）または NLM Catalog（`medlineta`）で確認
4. 日本語誌の略誌名は `journals_ja.json` の対応表のみ使用（表にない誌名は正式誌名のまま「一部未確認」）

確認できない項目は推測せず空欄にして「要確認」とし、手入力で補えます。確認状況は 確認済み／一部未確認／要確認 の3段階です。

## キーワード
題名から規則ベースで作る**自動案**です（標準略語の優先、`interv`・`neuro dev`・`dis` などの短縮、2〜5語・10〜45文字）。編集してください。
環境変数 `ANTHROPIC_API_KEY` またはフォルダ内の `anthropic_api_key.txt`（`.gitignore` 済み）があれば、題名と抄録だけを Claude に送ってキーワードを作ります。

## プライバシー
ファイルはこのPC上のサーバー（Web版ではブラウザの中）だけで処理します。外部に照会するのは DOI または題名のみ（Crossref / PubMed / NLM Catalog）。PDF本文・Wordの内容は送りません。

## 既知の制限
- 旧形式の Word（.doc）は読み取れません。.docx か PDF に変換してください。
- 日本語論文は合成PDFでの確認が中心で、実際の論文での検証は十分ではありません。
- API キーによるキーワード生成は未テストです。
- Web版は NCBI の混雑時に照会が遅くなったり、略誌名が「一部未確認」になることがあります（待って再試行する処理は入れています）。
