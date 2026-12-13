# -*- coding: utf-8 -*-
"""論文ファイル(PDF / Word)から書誌情報を取り出し、候補ファイル名の部品を作る。

方針（論文ファイル名変更.txt の規則に対応）
- 本文(表紙・タイトルページ)を読み、DOI / 題名で Crossref・PubMed に照会して裏取りする。
- 著者・雑誌・年は「照会で確認できたもの」だけ採用し、推測では埋めない。
- 確認できない項目は空欄のまま「要確認」にする。
- 現在のファイル名だけを根拠に書誌情報を作らない。
"""
import difflib
import html
import io
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

APP_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "paper-rename/1.0 (local tool)"
FORBIDDEN = r'\/:*?"<>|'

_ncbi_lock = threading.Lock()
_ncbi_last = {}


# ---------------------------------------------------------------- 通信
class NetError(Exception):
    pass


def _throttle(host, gap):
    """同じ相手先への連続アクセスを gap 秒以上あける(複数ファイル同時処理でも守る)。"""
    with _ncbi_lock:
        last = _ncbi_last.setdefault(host, 0.0)
        now = time.time()
        wait = last + gap - now
        _ncbi_last[host] = now + max(wait, 0)
    if wait > 0:
        time.sleep(wait)


def http_json(url, data=None, headers=None, timeout=15, ncbi=False):
    host = urllib.parse.urlparse(url).netloc
    gap = {"eutils.ncbi.nlm.nih.gov": 0.4, "api.crossref.org": 0.25}.get(host, 0)
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    last_err = None
    for attempt in range(4):
        if gap:
            _throttle(host, gap)
        req = urllib.request.Request(url, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last_err = NetError("HTTP %s" % e.code)
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:  # 混雑・一時的な失敗 → 待って再試行
                try:
                    ra = float(e.headers.get("Retry-After") or 0)
                except ValueError:
                    ra = 0
                time.sleep(min(max(ra, 1.5 * (attempt + 1)), 10))
                continue
            raise last_err
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last_err = NetError(str(e))
            if attempt < 1:
                time.sleep(1)
                continue
            raise last_err
    raise last_err or NetError("unknown")


# ---------------------------------------------------------------- 文字列
def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"[\W_]+", "", s)


def has_cjk(s):
    return bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff]", s or ""))


def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def title_in_text(title, text_norm):
    """題名が本文(正規化済み)にどれだけ含まれるか 0〜1。"""
    n = norm(title)
    if len(n) < 12 or not text_norm:
        return 0.0
    if n in text_norm:
        return 1.0
    sm = difflib.SequenceMatcher(None, n, text_norm, autojunk=False)
    m = sm.find_longest_match(0, len(n), 0, len(text_norm))
    return m.size / len(n)


# ---------------------------------------------------------------- 本文の読み取り
def extract_pdf(data, notes):
    import fitz  # PyMuPDF

    doc = fitz.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        raise ValueError("パスワード付きPDFです")
    meta = doc.metadata or {}
    texts = []
    n = min(3, len(doc))
    for i in range(n):
        texts.append(doc[i].get_text())
    text = "\n".join(texts)
    ocr = False
    if len(text.strip()) < 80:  # スキャンPDF → OCR を試す
        if shutil.which("tesseract") or os.path.exists(r"C:\Program Files\Tesseract-OCR\tesseract.exe"):
            for lang in ("eng+jpn", "eng"):
                try:
                    texts = []
                    for i in range(min(2, len(doc))):
                        page = doc[i]  # 参照を保持しないとOCR結果が消える
                        tp = page.get_textpage_ocr(language=lang, dpi=200, full=True)
                        texts.append(page.get_text(textpage=tp))
                    text = "\n".join(texts)
                    ocr = True
                    break
                except Exception as e:
                    last = e
            if not ocr:
                notes.append("OCRに失敗しました: %s" % last)
        else:
            notes.append("文字を抽出できないスキャンPDFで、OCR(Tesseract)も使えませんでした。")
    cands = []
    if not ocr and len(text.strip()) >= 80:
        cands = pdf_title_candidates(doc)
    elif ocr:  # OCRでは文字サイズが取れないので、先頭付近の行(と隣接2行の連結)を候補にする
        ls = [l.strip() for l in text.splitlines() if len(l.split()) >= 3][:10]
        cands = [" ".join(ls[i:i + 2]) for i in range(len(ls) - 1)] + ls
    if meta.get("title") and len(meta["title"]) > 15:
        cands.append(meta["title"].strip())
    extra = " ".join(str(meta.get(k, "")) for k in ("subject", "keywords"))
    return {"text": text, "title_cands": cands, "extra": extra, "ocr": ocr, "pages": len(doc)}


def pdf_title_candidates(doc):
    """1ページ目の大きい文字の行から題名候補を最大3つ作る。"""
    page = doc[0]
    d = page.get_text("dict")
    limit = page.rect.height * 0.75
    lines = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s["text"].strip()]
            if not spans or ln["bbox"][1] > limit:
                continue
            txt = "".join(s["text"] for s in spans).strip()
            size = max(s["size"] for s in spans)
            lines.append((round(size * 2) / 2, txt))
    groups = []
    for size, txt in lines:
        if groups and abs(groups[-1][0] - size) < 0.6:
            groups[-1][1].append(txt)
        else:
            groups.append([size, [txt]])
    bad = re.compile(r"^(received|accepted|published|doi|https?:|www\.|©|copyright|available online|vol\b|volume)", re.I)
    out = []
    for size, ts in sorted(groups, key=lambda g: -g[0]):
        s = re.sub(r"\s+", " ", " ".join(ts)).strip()
        if bad.search(s):
            continue
        words = len(s.split())
        if (words >= 3 and len(s) >= 15) or (has_cjk(s) and len(s) >= 8):
            if s not in out:
                out.append(s)
        if len(out) >= 3:
            break
    return out


def extract_docx(data, notes):
    import docx

    d = docx.Document(io.BytesIO(data))
    paras = [p for p in d.paragraphs if p.text.strip()]
    head = []
    try:
        for sec in d.sections[:1]:
            head += [p.text for p in sec.header.paragraphs if p.text.strip()]
            head += [p.text for p in sec.footer.paragraphs if p.text.strip()]
    except Exception:
        pass
    text = "\n".join(head + [p.text for p in paras[:120]])
    cands = []
    for p in paras[:15]:
        if p.style is not None and p.style.name and p.style.name.lower() in ("title", "表題"):
            cands.append(p.text.strip())
    cp = d.core_properties
    if cp.title and len(cp.title) > 8:
        cands.append(cp.title.strip())
    for p in paras[:8]:
        t = p.text.strip()
        if (len(t.split()) >= 4 and len(t) >= 15) or (has_cjk(t) and len(t) >= 8):
            if t not in cands:
                cands.append(t)
        if len(cands) >= 4:
            break
    return {"text": text, "title_cands": cands[:4], "extra": " ".join([cp.subject or "", cp.keywords or ""]),
            "ocr": False, "pages": None}


DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"<>\]\)\}]+")


def find_dois(*texts):
    out = []
    for t in texts:
        for m in DOI_RE.finditer(t or ""):
            doi = m.group(0).rstrip(".,;:)")
            if doi.lower() not in [x.lower() for x in out]:
                out.append(doi)
    return out[:5]


# ---------------------------------------------------------------- 照会
def crossref_get(doi):
    return (http_json("https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="/")) or {}).get("message")


def crossref_search(title):
    q = urllib.parse.urlencode({"query.bibliographic": title[:250], "rows": 5})
    return ((http_json("https://api.crossref.org/works?" + q) or {}).get("message") or {}).get("items", [])


def pubmed_by_doi(doi):
    q = urllib.parse.urlencode({"db": "pubmed", "retmode": "json", "term": doi + "[AID]", "tool": "paper-rename"})
    r = http_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + q, ncbi=True)
    ids = ((r or {}).get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return None
    q = urllib.parse.urlencode({"db": "pubmed", "retmode": "json", "id": ids[0], "tool": "paper-rename"})
    s = http_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?" + q, ncbi=True)
    rec = ((s or {}).get("result") or {}).get(ids[0])
    if not rec:
        return None
    dois = [a.get("value", "").lower() for a in rec.get("articleids", []) if a.get("idtype") == "doi"]
    if dois and doi.lower() not in dois:
        return None
    rec["_pmid"] = ids[0]
    return rec


def nlm_abbr_by_issn(issns):
    for issn in issns:
        q = urllib.parse.urlencode({"db": "nlmcatalog", "retmode": "json", "term": issn + "[ISSN]", "tool": "paper-rename"})
        r = http_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + q, ncbi=True)
        ids = ((r or {}).get("esearchresult") or {}).get("idlist") or []
        if not ids:
            continue
        q = urllib.parse.urlencode({"db": "nlmcatalog", "retmode": "json", "id": ids[0], "tool": "paper-rename"})
        s = http_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?" + q, ncbi=True)
        rec = ((s or {}).get("result") or {}).get(ids[0]) or {}
        if rec.get("medlineta"):
            return rec["medlineta"].strip()
    return None


def load_ja_journals():
    try:
        with open(os.path.join(APP_DIR, "journals_ja.json"), encoding="utf-8") as f:
            d = json.load(f)
        return {re.sub(r"\s+", "", k): v for k, v in d.items() if not k.startswith("_")}
    except Exception:
        return {}


def rec_title(r):
    t = strip_tags((r.get("title") or [""])[0])
    sub = strip_tags((r.get("subtitle") or [""])[0])
    if sub and norm(sub) not in norm(t):
        t = t.rstrip(":") + ": " + sub
    return t


def rec_year(r):
    for k in ("published-print", "issued", "published-online"):
        dp = ((r.get(k) or {}).get("date-parts") or [[None]])[0]
        if dp and dp[0]:
            return str(dp[0])
    return ""


def rec_first_author(r):
    au = r.get("author") or []
    if not au:
        return ""
    f = next((a for a in au if a.get("sequence") == "first"), au[0])
    return (f.get("family") or f.get("name") or "").strip()


# ---------------------------------------------------------------- キーワード
PHRASES = [
    (r"autis(?:m|tic) spectrum disorders?", "ASD"),
    (r"attention[- /]*deficit[ /-]*hyperactivity disorders?", "ADHD"),
    (r"intellectual disabilit(?:y|ies)", "ID"),
    (r"developmental coordination disorders?", "DCD"),
    (r"obsessive[- ]compulsive disorders?", "OCD"),
    (r"post-?traumatic stress disorders?", "PTSD"),
    (r"avoidant/restrictive food intake disorders?", "ARFID"),
    (r"early start denver model", "ESDM"),
    (r"parent[- ]child interaction therapy", "PCIT"),
    (r"cognitive[- ]behaviou?ral (?:therapy|treatment)", "CBT"),
    (r"randomi[sz]ed (?:controlled|clinical) trials?", "RCT"),
    (r"long[- ]term follow[- ]?up", "long-term"),
    (r"systematic review and meta-analys[ie]s", "SR meta-analysis"),
    (r"systematic reviews?", "systematic review"),
    (r"meta-analys[ie]s", "meta-analysis"),
    (r"neurodevelopmental", "neuro dev"),
    (r"developmental", "dev"),
    (r"interventions?", "interv"),
    (r"disorders?", "dis"),
]
SIMPLE = {"outcomes": "outcome", "treatments": "treatment", "trials": "trial", "children": "children"}
STOP = set("""a an the of in on for and or with to by from among between using use after during versus vs their its is are as at
who that following be been into than via under over about toward towards through within without across study studies effect effects
result results new research evidence findings finding impact role report analysis based evaluating evaluation exploring examining
investigating investigation comparison comparing patients patient participants adults adult""".split())
WEAK = {"children", "child", "adolescents", "adolescent", "youth", "young", "people", "individuals", "year", "years", "old"}
ACR_KEEP = re.compile(r"^(?:[A-Z]{2,}[A-Za-z0-9\-]*|[A-Za-z]*[A-Z][a-z]*[A-Z][A-Za-z]*|DSM-?5?|ICD-?\d+)$")


def keyword_en(title, abstract=""):
    t = re.sub(r"\s+", " ", title or "")
    for pat, rep in PHRASES:
        t = re.sub(pat, rep.replace(" ", "\u0001"), t, flags=re.I)  # 置換語の空白を一時退避
    main = t.replace(":", " ")  # 副題も候補に含める（長さ・語数の上限で絞る）
    toks = re.findall(r"[A-Za-z0-9\u0001][A-Za-z0-9\u0001\-/']*", main)
    acr, words = [], []
    for tok in toks:
        tok = tok.strip("-/'")
        if not tok:
            continue
        shown = tok.replace("\u0001", " ")
        low = shown.lower()
        if ACR_KEEP.match(shown) and shown.upper() == shown:
            if shown not in acr:
                acr.append(shown)
            continue
        if "\u0001" in tok:  # 変換した語句(neuro dev, interv, dis など)
            words.append(shown)
            continue
        if low in STOP or low in WEAK or len(low) < 3 and not shown.isupper():
            continue
        shown = SIMPLE.get(low, low) if not ACR_KEEP.match(shown) else shown
        if shown not in words:
            words.append(shown)
    parts = acr + words
    # 設計の明示があれば補う
    src = (title + " " + abstract).lower()
    for pat, label in ((r"randomi[sz]ed", "RCT"), (r"meta-analys", "meta-analysis"), (r"systematic review", "systematic review"),
                       (r"longitudinal", "longitudinal")):
        if re.search(pat, src) and not any(label.lower() in p.lower() for p in parts):
            parts.append(label)
    out, n = [], 0
    for p in parts:
        add = len(p) + (1 if out else 0)
        if len(out) >= 5 or n + add > 45:
            if len(out) >= 2:
                break
            continue
        out.append(p)
        n += add
    return " ".join(out)


JA_SPLIT = re.compile(r"(?:に関する|についての|について|における|に対する|を対象とした|を用いた|による|にみる|に基づく|とは|から|および|ならびに|の|に|と|を|が|は|で|へ|や)")


JA_GENERIC = {"研究", "検討", "報告", "考察", "試み", "調査", "分析", "一例", "について", "とその"}


def keyword_ja(title):
    t = re.sub(r"[（(][^）)]*[）)]", " ", title or "")
    t = re.sub(r"[「」『』【】]", " ", t)
    pieces = [p.strip() for p in re.split(r"[、。：:・\s—\-～~/／]+", t) if p.strip()]
    segs = []
    for p in pieces:
        for s in JA_SPLIT.split(p):
            s = s.strip()
            if s in JA_GENERIC:
                continue
            if len(s) >= 2 and s not in segs:
                segs.append(s)
    out, n = [], 0
    for s in segs:
        add = len(s) + (1 if out else 0)
        if len(out) >= 5 or n + add > 45:
            if len(out) >= 2:
                break
            continue
        out.append(s)
        n += add
    return " ".join(out)


def llm_key():
    k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not k:
        try:
            with open(os.path.join(APP_DIR, "anthropic_api_key.txt"), encoding="utf-8") as f:
                k = f.read().strip()
        except OSError:
            k = ""
    return k


def keyword_llm(title, abstract, ja, key):
    lang = "日本語のキーワード(助詞は省く)" if ja else "英語のキーワード(ASD, ADHD, ESDM, PCIT, CBT, RCT などの標準略語を使用。intervention→interv, developmental→dev, neurodevelopmental→neuro dev, disorder→dis などと短縮可)"
    prompt = (
        "医学・心理学論文のファイル名に入れる短いキーワードを作ってください。\n"
        "規則: 題名をそのままコピーしない。2〜5個の語句、全体で10〜45文字。優先順位は 疾患・対象 > 介入・曝露・治療 > 主要アウトカム > 研究デザイン > 長期追跡などの特徴。"
        "題名・抄録に書かれていない内容や評価を加えない。一般的すぎる語(study, result, effect, new など)だけにしない。"
        "「＠」や \\ / : * ? \" < > | は使わない。言語: " + lang + "。\n"
        'JSONのみで答える: {"keyword": "..."}\n\n題名: ' + title + "\n抄録: " + (abstract or "(なし)")[:1800]
    )
    body = json.dumps({"model": "claude-haiku-5-5", "max_tokens": 200,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    r = http_json("https://api.anthropic.com/v1/messages", data=body, timeout=30, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    txt = "".join(b.get("text", "") for b in (r or {}).get("content", []))
    m = re.search(r"\{.*\}", txt, re.S)
    kw = json.loads(m.group(0))["keyword"].strip() if m else ""
    kw = re.sub(r"\s+", " ", kw)
    if not kw or re.search(r"[＠@\\/:*?\"<>|]", kw) or len(kw) > 60:
        raise ValueError("不適切なキーワード")
    return kw


# ---------------------------------------------------------------- 本体
def analyze(filename, data):
    base, ext = os.path.splitext(filename)
    ext = ext.lower()
    res = {"original": filename, "ext": ext if ext in (".pdf", ".docx", ".doc") else ".pdf", "status": "要確認",
           "title": "", "keyword": "", "keyword_basis": "", "author": "", "journal_full": "", "journal_abbr": "",
           "year": "", "doi": "", "pmid": "", "abbr_source": "", "notes": [], "problems": []}
    notes = res["notes"]
    try:
        if ext == ".pdf":
            ex = extract_pdf(data, notes)
        elif ext == ".docx":
            ex = extract_docx(data, notes)
        elif ext == ".doc":
            res["problems"].append("旧形式のWord(.doc)は読み取れません。.docxまたはPDFで保存し直してください。")
            return res
        else:
            res["problems"].append("対応していない形式です(PDF / Wordのみ)。")
            return res
    except Exception as e:
        res["problems"].append("ファイルを読み取れませんでした: %s" % e)
        return res

    text = ex["text"]
    if len(text.strip()) < 80:
        res["problems"].append("本文の文字を取り出せませんでした。書誌情報を読み取れないため改名候補を作っていません。")
        return res
    if ex["ocr"]:
        notes.append("OCRで読み取りました。誤読の可能性があるため、結果を目視で確認してください。")

    head = text[:9000]
    tnorm = norm(head)
    dois = find_dois(head[:6000], ex["extra"])
    rec, how = None, ""
    net_ok = True
    try:
        for doi in dois[:4]:
            r = crossref_get(doi)
            if r and title_in_text(rec_title(r), tnorm) >= 0.85:
                rec, how = r, "本文中のDOI"
                break
        if not rec:
            for q in ex["title_cands"][:3]:
                for r in crossref_search(q):
                    rt = rec_title(r)
                    sim = difflib.SequenceMatcher(None, norm(q), norm(rt)).ratio()
                    if (sim >= 0.8 or title_in_text(rt, norm(q)) >= 0.9) and title_in_text(rt, tnorm) >= 0.85:
                        rec, how = r, "本文の題名"
                        break
                if rec:
                    break
    except NetError as e:
        net_ok = False
        notes.append("書誌情報の照会に失敗しました(%s)。時間をおいて、もう一度追加してください。" % e)

    guess = ex["title_cands"][0] if ex["title_cands"] else ""
    ja = has_cjk(guess) or (rec and has_cjk(rec_title(rec)))
    if not rec:
        res["title"] = guess
        if net_ok:
            notes.append("本文のDOI・題名から書誌データベース上の論文を特定できませんでした。")
        res["problems"].append("筆頭著者・雑誌名・発表年を確認できません。論文のタイトルページを見て入力してください。")
        res["keyword"], res["keyword_basis"] = make_keyword(guess, "", ja)
        return res

    # --- 記録が特定できた
    res["title"] = rec_title(rec)
    res["doi"] = rec.get("DOI", "")
    res["author"] = rec_first_author(rec)
    res["journal_full"] = strip_tags((rec.get("container-title") or [""])[0])
    res["year"] = rec_year(rec)
    notes.append("照合方法: %s で Crossref の記録と題名が一致" % how)
    abstract = strip_tags(rec.get("abstract", ""))
    ja = has_cjk(res["title"]) or has_cjk(res["journal_full"])

    if ja:
        table = load_ja_journals()
        key = re.sub(r"\s+", "", res["journal_full"])
        if key in table:
            res["journal_abbr"], res["abbr_source"] = table[key], "医中誌略誌名の対応表"
        elif res["journal_full"]:
            res["journal_abbr"], res["abbr_source"] = res["journal_full"], "正式誌名(略誌名は未確認)"
            notes.append("医中誌略誌名を確認できていません。正式誌名をそのまま入れています。略誌名がある場合は修正してください。")
    else:
        try:
            pm = pubmed_by_doi(res["doi"])
            if pm:
                res["pmid"] = pm.get("_pmid", "")
                res["journal_abbr"], res["abbr_source"] = (pm.get("source") or "").strip(), "PubMed (NLM略誌名)"
                res["journal_full"] = pm.get("fulljournalname") or res["journal_full"]
                py = (pm.get("pubdate") or "")[:4]
                if py.isdigit():
                    if res["year"] and res["year"] != py:
                        notes.append("発表年: Crossref %s / PubMed %s → PubMed(雑誌掲載情報)を採用" % (res["year"], py))
                    res["year"] = py
                if not res["author"] and pm.get("authors"):
                    nm = pm["authors"][0].get("name", "")
                    res["author"] = re.sub(r"\s+[A-Z]{1,4}$", "", nm)
            if not res["journal_abbr"]:
                ab = nlm_abbr_by_issn(rec.get("ISSN") or [])
                if ab:
                    res["journal_abbr"], res["abbr_source"] = ab, "NLM Catalog (NLM略誌名)"
        except NetError as e:
            notes.append("PubMed/NLM Catalogの照会に失敗しました(%s)。略誌名は未確認です。" % e)
        if not res["journal_abbr"]:
            sh = (rec.get("short-container-title") or [""])[0]
            if sh:
                res["journal_abbr"], res["abbr_source"] = re.sub(r"\.", "", sh).strip(), "Crossrefの略称(NLM略誌名は未確認)"
                notes.append("NLM略誌名を確認できませんでした。Crossrefの略称を仮に入れています。")

    res["keyword"], res["keyword_basis"] = make_keyword(res["title"], abstract or head[:1500], ja)

    missing = [n for n, v in (("筆頭著者", res["author"]), ("雑誌名", res["journal_abbr"]), ("発表年", res["year"])) if not v]
    if missing:
        res["problems"].append("%s を確認できません。" % "・".join(missing))
        res["status"] = "要確認"
    elif res["abbr_source"].startswith(("PubMed", "NLM", "医中誌")):
        res["status"] = "確認済み"
    else:
        res["status"] = "一部未確認"
    return res


def make_keyword(title, abstract, ja):
    key = llm_key()
    if key:
        try:
            return keyword_llm(title, abstract, ja, key), "Claude"
        except Exception:
            pass
    return (keyword_ja(title) if ja else keyword_en(title, abstract)), "自動案"
