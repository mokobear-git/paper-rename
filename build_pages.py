# -*- coding: utf-8 -*-
"""static/index.html(ローカル版の画面)から、GitHub Pages 用の docs/index.html を作る。
画面は共通で、解析だけをブラウザ内の docs/analyze-local.js に差し替える。

  py build_pages.py
"""
import os
import re
import shutil

ROOT = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()

PRIV = """
      <li>ファイルは<b>ブラウザの中だけ</b>で読み取り、どこにもアップロードしません。PDF本文・Wordの内容は外部に送りません。</li>
      <li>書誌情報の確認のため、本文から読み取った<b>DOIまたは題名</b>だけを Crossref と PubMed / NLM Catalog に照会します（ブラウザから直接）。確認できた項目だけを採用し、推測では埋めません。</li>
      <li>キーワードは題名から作る<b>自動案</b>です（編集できます）。</li>
      <li>確認状況：<b>確認済み</b>＝本文と書誌データベースの題名が一致し、略誌名も確認できた／<b>一部未確認</b>＝論文は特定できたが略誌名などが未確認／<b>要確認</b>＝著者・雑誌・年のいずれかを確認できていない（手入力で補えます）。</li>
      <li>日本語誌の略誌名は <code>journals_ja.json</code> の対応表だけを使います。表にない誌名は正式誌名のまま「一部未確認」にします。</li>
      <li>このWeb版は、<b>スキャンPDF（文字を取り出せないPDF）のOCR</b>と旧形式Word(.doc)に対応していません。必要な場合は<a href="https://github.com/mokobear-git/paper-rename">ローカル版</a>を使ってください。</li>
    """
out, n = re.subn(r"<!--PRIV-->.*?<!--/PRIV-->", lambda m: PRIV, src, flags=re.S)
assert n == 1, "プライバシー欄の目印が見つかりません"
out = out.replace("<script>\n(()=>{", '<script src="lib/pdf.min.js"></script>\n<script src="analyze-local.js"></script>\n<script>\n(()=>{', 1)
assert "analyze-local.js" in out
out = out.replace("日本語・英語のPDF／Word(.docx)に対応", "日本語・英語のPDF／Word(.docx)に対応（スキャンPDFは非対応）")

os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
with open(os.path.join(ROOT, "docs", "index.html"), "w", encoding="utf-8", newline="\n") as f:
    f.write(out)
shutil.copyfile(os.path.join(ROOT, "journals_ja.json"), os.path.join(ROOT, "docs", "journals_ja.json"))
print("docs/index.html を作りました")
