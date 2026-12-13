/* ブラウザ内だけで動く解析（analyze.py の移植版）
 * - PDF: pdf.js で先頭3ページの文字を取り出す / Word(.docx): zipを直接読む
 * - DOI・題名で Crossref → PubMed / NLM Catalog に照会して裏取りする（確認できた項目だけ採用）
 * - ファイル本体はどこにも送らない。照会するのは DOI または題名だけ。
 */
(() => {
"use strict";
const sleep = ms => new Promise(r => setTimeout(r, ms));
class NetError extends Error {}

/* ---------- 通信（相手先ごとの間隔制御と再試行） ---------- */
const lastAt = {};
async function throttle(host, gap) {
  const now = Date.now(), t = Math.max(now, (lastAt[host] || 0) + gap);
  lastAt[host] = t;
  if (t > now) await sleep(t - now);
}
async function getJson(url) {
  const host = new URL(url).host;
  const gap = host.includes("ncbi") ? 500 : host.includes("crossref") ? 250 : 0;
  let err;
  for (let i = 0; i < 4; i++) {
    if (gap) await throttle(host, gap);
    let r;
    try { r = await fetch(url, { headers: { Accept: "application/json" } }); }
    catch (e) { // NCBIは混雑(429)時にCORSヘッダーが付かず、ブラウザからは通信失敗に見える → 待って再試行
      err = new NetError("通信できません");
      if (i < (host.includes("ncbi") ? 3 : 2)) { await sleep(1200 * (i + 1)); continue; }
      throw err;
    }
    if (r.status === 404) return null;
    if (r.ok) { try { return await r.json(); } catch (e) { throw new NetError("応答を読めません"); } }
    err = new NetError("HTTP " + r.status);
    if ([429, 500, 502, 503, 504].includes(r.status) && i < 3) { await sleep(Math.min(1500 * (i + 1), 8000)); continue; }
    throw err;
  }
  throw err;
}

/* ---------- 文字列 ---------- */
const norm = s => (s || "").normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
const hasCjk = s => /[぀-ヿ㐀-鿿]/.test(s || "");
const stripTags = s => {
  const d = document.createElement("div"); d.innerHTML = String(s || "").replace(/<[^>]+>/g, "");
  return d.textContent.trim();
};
function longestCommon(a, b) { // a の連続部分が b にどれだけ含まれるか(最長共通部分文字列の長さ)
  let best = 0, prev = new Uint16Array(b.length + 1);
  for (let i = 1; i <= a.length; i++) {
    const cur = new Uint16Array(b.length + 1), ai = a.charCodeAt(i - 1);
    for (let j = 1; j <= b.length; j++) if (ai === b.charCodeAt(j - 1)) { cur[j] = prev[j - 1] + 1; if (cur[j] > best) best = cur[j]; }
    prev = cur;
  }
  return best;
}
function titleInText(title, textNorm) {
  const n = norm(title);
  if (n.length < 12 || !textNorm) return 0;
  if (textNorm.includes(n)) return 1;
  return longestCommon(n, textNorm) / n.length;
}

/* ---------- 本文の読み取り ---------- */
async function extractPdf(buf, notes) {
  const pdfjs = window.pdfjsLib;
  pdfjs.GlobalWorkerOptions.workerSrc = "lib/pdf.worker.min.js";
  let doc;
  try { doc = await pdfjs.getDocument({ data: new Uint8Array(buf) }).promise; }
  catch (e) { if (e && e.name === "PasswordException") throw new Error("パスワード付きPDFです"); throw e; }
  const pages = [];
  for (let i = 1; i <= Math.min(3, doc.numPages); i++) {
    const p = await doc.getPage(i), tc = await p.getTextContent();
    pages.push({ page: p, items: tc.items.filter(it => it.str !== undefined) });
  }
  const text = pages.map(p => linesOf(p.items).map(l => l.text).join("\n")).join("\n");
  let cands = [];
  if (text.trim().length >= 80) cands = titleCandidates(pages[0]);
  let extra = "";
  try { const m = await doc.getMetadata(); const t = (m.info && m.info.Title) || ""; if (t.length > 15) cands.push(t.trim()); extra = [m.info && m.info.Subject, m.info && m.info.Keywords].filter(Boolean).join(" "); } catch (e) {}
  return { text, titleCands: cands, extra };
}
function linesOf(items) { // 同じ高さの文字片を1行にまとめる
  const rows = [];
  for (const it of items) {
    if (!it.str.trim() && !it.str) continue;
    const y = it.transform[5], size = it.height || Math.hypot(it.transform[0], it.transform[1]);
    let row = rows.find(r => Math.abs(r.y - y) < 2.5);
    if (!row) rows.push(row = { y, size: 0, parts: [] });
    row.parts.push({ x: it.transform[4], s: it.str });
    row.size = Math.max(row.size, it.str.trim() ? size : 0);
  }
  rows.sort((a, b) => b.y - a.y);
  return rows.map(r => ({ y: r.y, size: Math.round(r.size * 2) / 2, text: r.parts.sort((a, b) => a.x - b.x).map(p => p.s).join("").replace(/\s+/g, " ").trim() })).filter(l => l.text);
}
function titleCandidates(pg) {
  const h = pg.page.view[3], lines = linesOf(pg.items).filter(l => l.y > h * 0.25);
  const groups = [];
  for (const l of lines) {
    const g = groups[groups.length - 1];
    if (g && Math.abs(g.size - l.size) < 0.6) g.t.push(l.text); else groups.push({ size: l.size, t: [l.text] });
  }
  const bad = /^(received|accepted|published|doi|https?:|www\.|©|copyright|available online|vol\b|volume)/i;
  const out = [];
  for (const g of groups.sort((a, b) => b.size - a.size)) {
    const s = g.t.join(" ").replace(/\s+/g, " ").trim();
    if (bad.test(s)) continue;
    if ((s.split(" ").length >= 3 && s.length >= 15) || (hasCjk(s) && s.length >= 8)) if (!out.includes(s)) out.push(s);
    if (out.length >= 3) break;
  }
  return out;
}

/* Word(.docx) = zip。必要なXMLだけ取り出す */
async function unzipEntry(buf, wanted) {
  const u = new Uint8Array(buf), dv = new DataView(buf);
  let e = u.length - 22;
  while (e >= 0 && dv.getUint32(e, true) !== 0x06054b50) e--;
  if (e < 0) throw new Error("docxとして読めません");
  const n = dv.getUint16(e + 10, true); let p = dv.getUint32(e + 16, true);
  const out = {}, dec = new TextDecoder();
  for (let i = 0; i < n; i++) {
    const method = dv.getUint16(p + 10, true), csz = dv.getUint32(p + 20, true), nl = dv.getUint16(p + 28, true), el = dv.getUint16(p + 30, true), cl = dv.getUint16(p + 32, true), off = dv.getUint32(p + 42, true);
    const name = dec.decode(u.subarray(p + 46, p + 46 + nl)); p += 46 + nl + el + cl;
    if (!wanted(name)) continue;
    const lnl = dv.getUint16(off + 26, true), lel = dv.getUint16(off + 28, true), data = u.subarray(off + 30 + lnl + lel, off + 30 + lnl + lel + csz);
    let bytes = data;
    if (method === 8) bytes = new Uint8Array(await new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer());
    else if (method !== 0) continue;
    out[name] = dec.decode(bytes);
  }
  return out;
}
const xmlText = s => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, "&");
function xmlParas(xml) {
  return (xml.match(/<w:p[ >][\s\S]*?<\/w:p>/g) || []).map(p => ({
    style: ((p.match(/<w:pStyle w:val="([^"]+)"/) || [])[1] || "").toLowerCase(),
    text: xmlText([...p.matchAll(/<w:t(?: [^>]*)?>([\s\S]*?)<\/w:t>|<w:tab\/>/g)].map(m => m[1] === undefined ? " " : m[1]).join("")).trim()
  })).filter(p => p.text);
}
async function extractDocx(buf) {
  const f = await unzipEntry(buf, n => /^word\/(document|header\d*|footer\d*)\.xml$|^docProps\/core\.xml$/.test(n));
  const body = xmlParas(f["word/document.xml"] || "");
  const head = Object.keys(f).filter(k => /header|footer/.test(k)).flatMap(k => xmlParas(f[k]).map(p => p.text));
  const text = [...head, ...body.slice(0, 120).map(p => p.text)].join("\n");
  const cands = body.slice(0, 15).filter(p => p.style === "title" || p.style === "表題").map(p => p.text);
  const core = f["docProps/core.xml"] || "", ct = (core.match(/<dc:title>([\s\S]*?)<\/dc:title>/) || [])[1];
  if (ct && ct.length > 8) cands.push(xmlText(ct).trim());
  for (const p of body.slice(0, 8)) {
    const t = p.text;
    if ((t.split(" ").length >= 4 && t.length >= 15) || (hasCjk(t) && t.length >= 8)) if (!cands.includes(t)) cands.push(t);
    if (cands.length >= 4) break;
  }
  return { text, titleCands: cands.slice(0, 4), extra: "" };
}

const DOI_RE = /\b10\.\d{4,9}\/[^\s"<>\]\)\}]+/g;
function findDois(...texts) {
  const out = [];
  for (const t of texts) for (const m of (t || "").matchAll(DOI_RE)) {
    const d = m[0].replace(/[.,;:)]+$/, "");
    if (!out.some(x => x.toLowerCase() === d.toLowerCase())) out.push(d);
  }
  return out.slice(0, 5);
}

/* ---------- 照会 ---------- */
const crossrefGet = async doi => ((await getJson("https://api.crossref.org/works/" + encodeURIComponent(doi).replace(/%2F/g, "/"))) || {}).message;
const crossrefSearch = async t => ((((await getJson("https://api.crossref.org/works?" + new URLSearchParams({ "query.bibliographic": t.slice(0, 250), rows: 5 }))) || {}).message || {}).items) || [];
async function pubmedByDoi(doi) {
  const base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/";
  const r = await getJson(base + "esearch.fcgi?" + new URLSearchParams({ db: "pubmed", retmode: "json", term: doi + "[AID]", tool: "paper-rename" }));
  const ids = ((r || {}).esearchresult || {}).idlist || [];
  if (!ids.length) return null;
  const s = await getJson(base + "esummary.fcgi?" + new URLSearchParams({ db: "pubmed", retmode: "json", id: ids[0], tool: "paper-rename" }));
  const rec = ((s || {}).result || {})[ids[0]];
  if (!rec) return null;
  const dois = (rec.articleids || []).filter(a => a.idtype === "doi").map(a => (a.value || "").toLowerCase());
  if (dois.length && !dois.includes(doi.toLowerCase())) return null;
  rec._pmid = ids[0]; return rec;
}
async function nlmAbbrByIssn(issns) {
  const base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/";
  for (const issn of issns) {
    const r = await getJson(base + "esearch.fcgi?" + new URLSearchParams({ db: "nlmcatalog", retmode: "json", term: issn + "[ISSN]", tool: "paper-rename" }));
    const ids = ((r || {}).esearchresult || {}).idlist || [];
    if (!ids.length) continue;
    const s = await getJson(base + "esummary.fcgi?" + new URLSearchParams({ db: "nlmcatalog", retmode: "json", id: ids[0], tool: "paper-rename" }));
    const rec = ((s || {}).result || {})[ids[0]] || {};
    if (rec.medlineta) return rec.medlineta.trim();
  }
  return null;
}
let jaTable;
async function loadJa() {
  if (jaTable) return jaTable;
  jaTable = {};
  try { const d = await (await fetch("journals_ja.json")).json(); for (const k in d) if (!k.startsWith("_")) jaTable[k.replace(/\s+/g, "")] = d[k]; } catch (e) {}
  return jaTable;
}
const recTitle = r => {
  let t = stripTags(((r.title || [""])[0]) || ""); const sub = stripTags(((r.subtitle || [""])[0]) || "");
  if (sub && !norm(t).includes(norm(sub))) t = t.replace(/:$/, "") + ": " + sub;
  return t;
};
const recYear = r => {
  for (const k of ["published-print", "issued", "published-online"]) { const dp = ((r[k] || {})["date-parts"] || [[null]])[0]; if (dp && dp[0]) return String(dp[0]); }
  return "";
};
const recFirstAuthor = r => {
  const au = r.author || []; if (!au.length) return "";
  const f = au.find(a => a.sequence === "first") || au[0]; return (f.family || f.name || "").trim();
};

/* ---------- キーワード（自動案） ---------- */
const PHRASES = [
  [/autis(?:m|tic) spectrum disorders?/gi, "ASD"], [/attention[- /]*deficit[ /-]*hyperactivity disorders?/gi, "ADHD"],
  [/intellectual disabilit(?:y|ies)/gi, "ID"], [/developmental coordination disorders?/gi, "DCD"],
  [/obsessive[- ]compulsive disorders?/gi, "OCD"], [/post-?traumatic stress disorders?/gi, "PTSD"],
  [/avoidant\/restrictive food intake disorders?/gi, "ARFID"], [/early start denver model/gi, "ESDM"],
  [/parent[- ]child interaction therapy/gi, "PCIT"], [/cognitive[- ]behaviou?ral (?:therapy|treatment)/gi, "CBT"],
  [/randomi[sz]ed (?:controlled|clinical) trials?/gi, "RCT"], [/long[- ]term follow[- ]?up/gi, "long-term"],
  [/systematic review and meta-analys[ie]s/gi, "SR meta-analysis"], [/systematic reviews?/gi, "systematic review"],
  [/meta-analys[ie]s/gi, "meta-analysis"], [/neurodevelopmental/gi, "neuro dev"], [/developmental/gi, "dev"],
  [/interventions?/gi, "interv"], [/disorders?/gi, "dis"],
];
const SIMPLE = { outcomes: "outcome", treatments: "treatment", trials: "trial" };
const STOP = new Set(("a an the of in on for and or with to by from among between using use after during versus vs their its is are as at who that following be been into than via under over about toward towards through within without across study studies effect effects result results new research evidence findings finding impact role report analysis based evaluating evaluation exploring examining investigating investigation comparison comparing patients patient participants adults adult").split(" "));
const WEAK = new Set(["children", "child", "adolescents", "adolescent", "youth", "young", "people", "individuals", "year", "years", "old"]);
const ACR_KEEP = /^(?:[A-Z]{2,}[A-Za-z0-9\-]*|[A-Za-z]*[A-Z][a-z]*[A-Z][A-Za-z]*|DSM-?5?|ICD-?\d+)$/;
function pick(parts) {
  const out = []; let n = 0;
  for (const p of parts) {
    const add = p.length + (out.length ? 1 : 0);
    if (out.length >= 5 || n + add > 45) { if (out.length >= 2) break; continue; }
    out.push(p); n += add;
  }
  return out.join(" ");
}
function keywordEn(title, abstract) {
  let t = (title || "").replace(/\s+/g, " ");
  for (const [re, rep] of PHRASES) t = t.replace(re, rep.replace(/ /g, "\u0001"));
  const toks = t.replace(/:/g, " ").match(/[A-Za-z0-9\u0001][A-Za-z0-9\u0001\-/']*/g) || [];
  const acr = [], words = [];
  for (let tok of toks) {
    tok = tok.replace(/^[-/']+|[-/']+$/g, ""); if (!tok) continue;
    let shown = tok.replace(/\u0001/g, " "); const low = shown.toLowerCase();
    if (ACR_KEEP.test(shown) && shown.toUpperCase() === shown) { if (!acr.includes(shown)) acr.push(shown); continue; }
    if (tok.includes("\u0001")) { words.push(shown); continue; }
    if (STOP.has(low) || WEAK.has(low) || (low.length < 3 && shown !== shown.toUpperCase())) continue;
    shown = ACR_KEEP.test(shown) ? shown : (SIMPLE[low] || low);
    if (!words.includes(shown)) words.push(shown);
  }
  const parts = [...acr, ...words], src = ((title || "") + " " + (abstract || "")).toLowerCase();
  for (const [re, label] of [[/randomi[sz]ed/, "RCT"], [/meta-analys/, "meta-analysis"], [/systematic review/, "systematic review"], [/longitudinal/, "longitudinal"]])
    if (re.test(src) && !parts.some(p => p.toLowerCase().includes(label.toLowerCase()))) parts.push(label);
  return pick(parts);
}
const JA_GENERIC = new Set(["研究", "検討", "報告", "考察", "試み", "調査", "分析", "一例", "について", "とその"]);
const JA_SPLIT = /(?:に関する|についての|について|における|に対する|を対象とした|を用いた|による|にみる|に基づく|とは|から|および|ならびに|の|に|と|を|が|は|で|へ|や)/;
function keywordJa(title) {
  const t = (title || "").replace(/[（(][^）)]*[）)]/g, " ").replace(/[「」『』【】]/g, " ");
  const segs = [];
  for (const p of t.split(/[、。：:・\s—\-～~/／]+/).map(s => s.trim()).filter(Boolean))
    for (let s of p.split(JA_SPLIT)) { s = s.trim(); if (JA_GENERIC.has(s)) continue; if (s.length >= 2 && !segs.includes(s)) segs.push(s); }
  return pick(segs);
}

/* ---------- 本体 ---------- */
async function analyzeLocal(file) {
  const m = file.name.match(/\.(pdf|docx|doc)$/i), ext = m ? m[0].toLowerCase() : ".pdf";
  const res = { original: file.name, ext, status: "要確認", title: "", keyword: "", keyword_basis: "", author: "", journal_full: "", journal_abbr: "", year: "", doi: "", pmid: "", abbr_source: "", notes: [], problems: [] };
  const notes = res.notes;
  let ex;
  try {
    if (ext === ".doc") { res.problems.push("旧形式のWord(.doc)は読み取れません。.docxまたはPDFで保存し直してください。"); return res; }
    const buf = await file.arrayBuffer();
    ex = ext === ".pdf" ? await extractPdf(buf, notes) : await extractDocx(buf);
  } catch (e) { res.problems.push("ファイルを読み取れませんでした: " + (e.message || e)); return res; }

  if (ex.text.trim().length < 80) {
    res.problems.push(ext === ".pdf" ? "本文の文字を取り出せませんでした（スキャンPDFの可能性）。このWeb版はOCRに対応していません。OCR対応のローカル版を使うか、手入力してください。" : "本文の文字を取り出せませんでした。");
    return res;
  }
  const head = ex.text.slice(0, 9000), tnorm = norm(head), dois = findDois(head.slice(0, 6000), ex.extra);
  let rec = null, how = "", netOk = true;
  try {
    for (const doi of dois.slice(0, 4)) {
      const r = await crossrefGet(doi);
      if (r && titleInText(recTitle(r), tnorm) >= 0.85) { rec = r; how = "本文中のDOI"; break; }
    }
    if (!rec) for (const q of ex.titleCands.slice(0, 3)) {
      for (const r of await crossrefSearch(q)) {
        const rt = recTitle(r), qn = norm(q);
        if ((titleInText(rt, qn) >= 0.8 || titleInText(q, norm(rt)) >= 0.8) && titleInText(rt, tnorm) >= 0.85) { rec = r; how = "本文の題名"; break; }
      }
      if (rec) break;
    }
  } catch (e) { netOk = false; notes.push("書誌情報の照会に失敗しました(" + e.message + ")。時間をおいて、もう一度追加してください。"); }

  const guess = ex.titleCands[0] || "";
  const kw = (title, abs, ja) => ({ k: ja ? keywordJa(title) : keywordEn(title, abs), b: "自動案" });
  if (!rec) {
    res.title = guess;
    if (netOk) notes.push("本文のDOI・題名から書誌データベース上の論文を特定できませんでした。");
    res.problems.push("筆頭著者・雑誌名・発表年を確認できません。論文のタイトルページを見て入力してください。");
    const k = kw(guess, "", hasCjk(guess)); res.keyword = k.k; res.keyword_basis = k.b; return res;
  }
  res.title = recTitle(rec); res.doi = rec.DOI || ""; res.author = recFirstAuthor(rec);
  res.journal_full = stripTags((rec["container-title"] || [""])[0] || ""); res.year = recYear(rec);
  notes.push("照合方法: " + how + " で Crossref の記録と題名が一致");
  const abstract = stripTags(rec.abstract || ""), ja = hasCjk(res.title) || hasCjk(res.journal_full);

  if (ja) {
    const key = res.journal_full.replace(/\s+/g, ""), table = await loadJa();
    if (table[key]) { res.journal_abbr = table[key]; res.abbr_source = "医中誌略誌名の対応表"; }
    else if (res.journal_full) { res.journal_abbr = res.journal_full; res.abbr_source = "正式誌名(略誌名は未確認)"; notes.push("医中誌略誌名を確認できていません。正式誌名をそのまま入れています。略誌名がある場合は修正してください。"); }
  } else {
    try {
      const pm = await pubmedByDoi(res.doi);
      if (pm) {
        res.pmid = pm._pmid || ""; res.journal_abbr = (pm.source || "").trim(); res.abbr_source = "PubMed (NLM略誌名)";
        res.journal_full = pm.fulljournalname || res.journal_full;
        const py = (pm.pubdate || "").slice(0, 4);
        if (/^\d{4}$/.test(py)) { if (res.year && res.year !== py) notes.push(`発表年: Crossref ${res.year} / PubMed ${py} → PubMed(雑誌掲載情報)を採用`); res.year = py; }
        if (!res.author && pm.authors && pm.authors.length) res.author = (pm.authors[0].name || "").replace(/\s+[A-Z]{1,4}$/, "");
      }
      if (!res.journal_abbr) { const ab = await nlmAbbrByIssn(rec.ISSN || []); if (ab) { res.journal_abbr = ab; res.abbr_source = "NLM Catalog (NLM略誌名)"; } }
    } catch (e) { notes.push("PubMed/NLM Catalogの照会に失敗しました(" + e.message + ")。略誌名は未確認です。"); }
    if (!res.journal_abbr) {
      const sh = (rec["short-container-title"] || [""])[0];
      if (sh) { res.journal_abbr = sh.replace(/\./g, "").trim(); res.abbr_source = "Crossrefの略称(NLM略誌名は未確認)"; notes.push("NLM略誌名を確認できませんでした。Crossrefの略称を仮に入れています。"); }
    }
  }
  const k = kw(res.title, abstract || head.slice(0, 1500), ja); res.keyword = k.k; res.keyword_basis = k.b;
  const missing = [["筆頭著者", res.author], ["雑誌名", res.journal_abbr], ["発表年", res.year]].filter(x => !x[1]).map(x => x[0]);
  if (missing.length) { res.problems.push(missing.join("・") + " を確認できません。"); res.status = "要確認"; }
  else if (/^(PubMed|NLM|医中誌)/.test(res.abbr_source)) res.status = "確認済み";
  else res.status = "一部未確認";
  return res;
}
window.analyzeLocal = analyzeLocal;
})();
