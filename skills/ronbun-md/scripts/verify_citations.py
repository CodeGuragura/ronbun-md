#!/usr/bin/env python3
"""PubMed / Crossref / J-STAGE 公式API(無料・APIキー不要)による参考文献の決定論的検証・整形ツール。
Python 3.9+ 標準ライブラリのみで動作する。

使い方:
  python verify_citations.py lookup --pmid 33301246 --style vancouver --max-authors 6
  python verify_citations.py lookup --doi 10.1056/NEJMoa2035389 --style ama
  python verify_citations.py lookup --pubmed-query "CONSORT 2025 statement" --style detailed
  python verify_citations.py lookup --jstage-query "症例報告" --style jp-vancouver --max-authors 3
  python verify_citations.py batch refs.txt --style jp-vancouver --max-authors 3 [--json]

検索で特定できない文献は PMID か DOI を調べて lookup --pmid / --doi で引き直すのが確実。
batch の各行に PMID や DOI が含まれていれば検索より優先して使い、同じ行の標題・著者・年と照合する。
DOI は Crossref を引き、未登録または J-STAGE 掲載誌の場合は JaLC から日本語の書誌を取得する。

結果は3通り:
  照合済み(VERIFIED)      PMID/DOI で直接取得した、または検索結果が入力(標題・発行年・筆頭著者)と一致した
  候補・要確認(CANDIDATE) 検索でヒットしたが入力と同じ文献だと確認できない(そのまま引用しないこと)
  該当なし(NOT_FOUND)     見つからなかった(通信エラーは ERROR)
照合済みでも、文献が本文の主張を裏付けているかどうかは著者が原典で確認する。
"""
import argparse
import copy
import difflib
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

_MAILTO = os.environ.get('RONBUN_MD_MAILTO', '').strip()
USER_AGENT = (
    f'ronbun-md-citation-verifier/0.4.1 (https://github.com/CodeGuragura/ronbun-md; mailto:{_MAILTO})'
    if _MAILTO
    else 'ronbun-md-citation-verifier/0.4.1 (https://github.com/CodeGuragura/ronbun-md)'
)
TIMEOUT_SEC = 15
PUBMED_MIN_INTERVAL = 0.36  # NCBI unauthenticated rate limit: <= 3 req/s
DEFAULT_MIN_INTERVAL = 0.1
HOST_MIN_INTERVAL = {'eutils.ncbi.nlm.nih.gov': PUBMED_MIN_INTERVAL}
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
MAX_RETRIES = 2
SEARCH_CANDIDATES = 3  # 検索時に照合対象とする上位件数
ABSTRACT_MAX_CHARS = 4000  # 抄録の切り詰め上限。超えた分は省略の印を付ける(末尾の結論が黙って切れないように)
BATCH_ABSTRACT_CHARS = 240  # batch --json に載せる抄録の長さ(全文は lookup --pmid --json で取る)

VERIFIED = 'VERIFIED'      # 照合済み: 公式DBの書誌と一致
CANDIDATE = 'CANDIDATE'    # 候補・要確認: 検索で近い文献が見つかっただけ
NOT_FOUND = 'NOT_FOUND'    # 該当なし
STATUS_LABEL = {VERIFIED: '照合済み', CANDIDATE: '候補・要確認', NOT_FOUND: '該当なし', 'ERROR': '通信エラー'}


@dataclass
class Author:
    family: str
    given: str = ''
    initials: str = ''
    is_japanese: bool = False

    def vancouver(self) -> str:
        if self.is_japanese:
            return f'{self.family}{self.given}'.strip()
        init = self.initials or ''.join(p[0].upper() for p in re.split(r'[\s\-]+', self.given) if p)
        return f'{self.family} {init}'.strip()

    def apa(self) -> str:
        if self.is_japanese:
            return f'{self.family}{self.given}'.strip()
        if self.given:
            parts = [p[0].upper() + '.' for p in re.split(r'[\s\-\.]+', self.given) if p]
        elif self.initials:
            parts = [c.upper() + '.' for c in self.initials if c.isalpha()]
        else:
            parts = []
        return f"{self.family}, {' '.join(parts)}".strip(', ')

    def ris(self) -> str:
        if self.is_japanese:
            return f'{self.family}{self.given}'.strip()
        return f'{self.family}, {self.given or self.initials}'.strip(', ')

    def bibtex(self) -> str:
        if self.is_japanese:
            return f'{self.family}{self.given}'.strip()
        return f'{self.family}, {self.given or self.initials}'.strip(', ')


@dataclass
class CitationRecord:
    source: str
    status: str  # VERIFIED | CANDIDATE | NOT_FOUND | ERROR
    title: str = ''
    authors: list[Author] = field(default_factory=list)
    journal_abbrev: str = ''
    journal_full: str = ''
    year: str = ''
    volume: str = ''
    issue: str = ''
    pages: str = ''
    doi: str = ''
    pmid: str = ''
    url: str = ''
    language: str = 'en'  # en | ja
    abstract_snippet: str = ''
    error: str = ''
    match_note: str = ''  # CANDIDATE の理由
    id_note: str = ''  # 入力の識別子についての注意(PMID が見つからず DOI で照合した、など)
    notices: list[str] = field(default_factory=list)  # 撤回・懸念表明などの注意

    def to_dict(self) -> dict:
        d = asdict(self)
        d['authors'] = [asdict(a) for a in self.authors]
        return d


def truncate_abstract(text: str, limit: int, hint: str = '') -> str:
    """抄録を limit 字で切る。切ったときは、省略したことと全体の字数を末尾に書く。

    印がないと、読み手(AI)は「抄録に書かれていない」のか「切れて見えない」のかを区別できない。
    """
    if len(text) <= limit:
        return text
    return f'{text[:limit]}…［以降省略: 抄録は全 {len(text)} 字{hint}］'


def has_japanese(text: str) -> bool:
    return bool(re.search(r'[\u3040-\u30ff\u4e00-\u9fff]', text or ''))


_last_request_by_host: dict[str, float] = {}


def _retry_delay(attempt: int, err: Exception) -> float:
    if isinstance(err, urllib.error.HTTPError) and err.headers:
        ra = err.headers.get('Retry-After', '').strip()
        if ra.isdigit():
            return min(float(ra), 10.0)
    return 0.5 * (2 ** attempt)


def http_get(url: str) -> bytes:
    """ホスト別にリクエスト間隔を空け、429/5xx・一時通信エラー時は指数バックオフで最大2回リトライする。"""
    host = urllib.parse.urlparse(url).netloc.lower()
    min_interval = HOST_MIN_INTERVAL.get(host, DEFAULT_MIN_INTERVAL)
    for attempt in range(MAX_RETRIES + 1):
        wait = min_interval - (time.monotonic() - _last_request_by_host.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _last_request_by_host[host] = time.monotonic()
        req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code in RETRYABLE_HTTP_CODES and attempt < MAX_RETRIES:
                time.sleep(_retry_delay(attempt, e))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < MAX_RETRIES:
                time.sleep(_retry_delay(attempt, e))
                continue
            raise
    raise RuntimeError('unreachable')


def clean_text(s: Optional[str]) -> str:
    return re.sub(r'\s+', ' ', (s or '')).strip()


def elem_text(elem: Optional[ET.Element]) -> str:
    if elem is None:
        return ''
    return clean_text(''.join(elem.itertext()))


# 人名の異体字と「一例/1例」の違いで不一致にしないための置換
VARIANTS = str.maketrans('﨑髙濵濱邊邉齋齊德澤廣國嶋嶌', '崎高浜浜辺辺斎斉徳沢広国島島')
KANJI_NUM_CASE_RX = re.compile(r'([一二三四五六七八九])(症?例)')


# 行頭の文献番号(1. / 1) / [1] / (1) / 1）など。全角数字も対象。
# スペースなしの「7.成人発症Still病」は標題の一部かもしれないので残す。ただし番号の直後が
# 「著者：」の形(文献リストの行)なら文献番号とみなして除く。
LEADING_REF_NUM_RX = re.compile(
    r'^(?:\[\d+\]\s*|[(（]\d+[)）]\s*|\d+\s*[)）]\s*|\d+[.．、]\s+|\d+[.．、](?=[^\d\s.．。]{1,24}[:：]))'
)


def strip_ref_number(text: str) -> str:
    """引用行の先頭に付いた文献番号を取り除く。"""
    return LEADING_REF_NUM_RX.sub('', (text or '').strip()).strip()


def normalize_for_match(text: str) -> str:
    """照合用に全半角・大小文字・欧文アクセント記号・記号・空白・異体字の差を吸収する(日本語の濁点・半濁点は保持)。"""
    s = (text or '').translate(VARIANTS)
    s = KANJI_NUM_CASE_RX.sub(lambda m: str('一二三四五六七八九'.index(m.group(1)) + 1) + m.group(2), s)
    s = unicodedata.normalize('NFKD', s)
    s = ''.join(ch for ch in s if not (0x0300 <= ord(ch) <= 0x036F))
    s = unicodedata.normalize('NFC', s).lower()
    return re.sub(r'[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]', '', s)


def assess_match(query: str, rec: CitationRecord) -> tuple[bool, str, float]:
    """検索で得た書誌が入力と同じ文献かを判定する。(一致, 不一致理由, 類似度) を返す。

    標題が入力に含まれる(または入力とほぼ同一)ことを必須とし、入力に発行年・著者があればそれも照合する。
    """
    nq, nt = normalize_for_match(query), normalize_for_match(rec.title)
    if not nt:
        return False, '標題を取得できません', 0.0
    min_len = 8 if has_japanese(rec.title) else 20
    if len(nt) < min_len and nq != nt:
        return assess_short_title_match(query, rec, nt)
    pos = nq.find(nt) if len(nt) >= min_len else -1
    ratio = difflib.SequenceMatcher(None, nq, nt, autojunk=False).ratio()
    score = 1.0 if pos >= 0 else ratio
    # 短い標題は1〜2字違いでも類似度が高く出るため、あいまい一致は十分な長さがある場合に限る
    fuzzy_ok = ratio >= 0.95 and len(nt) >= (12 if has_japanese(rec.title) else 30)
    if pos < 0 and nq != nt and not fuzzy_ok:
        # 引用文字列の中に標題がほぼそのまま含まれるか(1〜2語の誤記や記号の違いを許す)
        blocks = [b for b in difflib.SequenceMatcher(None, nq, nt, autojunk=False).get_matching_blocks() if b.size >= 4]
        coverage = sum(b.size for b in blocks) / len(nt)
        if coverage >= 0.92 and len(nt) >= (20 if has_japanese(rec.title) else 40):
            pos, score = blocks[0].a, coverage
        else:
            return False, '入力と標題が一致しません', max(score, coverage * 0.9)

    years = {y for y in YEAR_RX.findall(query) if y not in rec.title}
    if rec.year.isdigit() and years and not any(abs(int(y) - int(rec.year)) <= 1 for y in years):
        return False, f'発行年が入力と一致しません(取得: {rec.year})', score

    # 標題より前に著者らしき記載がある入力(引用文字列)では筆頭著者も照合する
    prefix = nq[:pos] if pos > 0 else ''
    first = rec.authors[0] if rec.authors else None
    is_group = bool(first) and not first.given and not first.initials and ' ' in first.family  # 団体著者
    if len(prefix) >= 4 and first and not is_group:
        fam = normalize_for_match(rec.authors[0].family)
        if fam and fam not in prefix:
            return False, f'筆頭著者が入力と一致しません(取得: {rec.authors[0].vancouver()})', score
    return True, '', score


SEGMENT_SPLIT_RX = re.compile(r'[.．。:：?？]\s+|[．。：？]')


def assess_short_title_match(query: str, rec: CitationRecord, nt: str) -> tuple[bool, str, float]:
    """短い標題(「Cholera」「Aspiration pneumonia」など)の照合。

    短い標題は別の文献の標題や本文の一部にも現れるため、部分一致では同じ文献と言えない。引用文字列の中に
    標題が区切られた一節として現れ、かつ発行年・筆頭著者・巻か頁のすべてが入力と合うときだけ一致とみなす。
    """
    reason = '標題が短く、標題だけでは同じ文献と確定できません(年・筆頭著者・巻か頁の一致が必要)'
    q = unicodedata.normalize('NFKC', query)
    start, prefix = 0, None
    for m in list(SEGMENT_SPLIT_RX.finditer(q)) + [None]:
        end = m.start() if m else len(q)
        if normalize_for_match(q[start:end]) == nt:
            prefix = normalize_for_match(q[:start])
            break
        start = m.end() if m else end
    if prefix is None:
        return False, '入力と標題が一致しません', 0.0
    years = set(YEAR_RX.findall(q))
    first = rec.authors[0] if rec.authors else None
    fam = normalize_for_match(first.family) if first else ''
    if not (rec.year.isdigit() and years and any(abs(int(y) - int(rec.year)) <= 1 for y in years)):
        return False, reason, 0.5
    if not (fam and fam in prefix):
        return False, reason, 0.5
    tail = q[start:]
    first_page = re.match(r'[A-Za-z]*\d+', (rec.pages or '').strip())
    nums = set(re.findall(r'[A-Za-z]?\d+', tail))
    vol_ok = bool(rec.volume) and rec.volume.strip() in nums
    page_ok = bool(first_page) and first_page.group(0) in nums
    if not (vol_ok or page_ok):
        return False, reason, 0.5
    return True, '', 1.0


def pick_best(query: str, recs: list[CitationRecord]) -> Optional[CitationRecord]:
    """入力と一致する書誌があればそれを、なければ最も近い1件を候補(CANDIDATE)として返す。"""
    best, best_score = None, -1.0
    for rec in recs:
        if rec.status != VERIFIED:
            continue
        ok, reason, score = assess_match(query, rec)
        if ok:
            return rec
        if score > best_score:
            best, best_score = rec, score
            best.match_note = reason
    if best is not None:
        best.status = CANDIDATE
    return best


def parse_pubmed_articles_xml(xml_bytes: bytes) -> list[CitationRecord]:
    root = ET.fromstring(xml_bytes)
    return [_parse_pubmed_article(a) for a in root.iter('PubmedArticle')]


def parse_pubmed_article_xml(xml_bytes: bytes, fallback_pmid: str = '') -> CitationRecord:
    root = ET.fromstring(xml_bytes)
    article = root.find('.//PubmedArticle')
    if article is None:
        return CitationRecord(source='PubMed', status=NOT_FOUND, pmid=fallback_pmid, error='Article not found')
    return _parse_pubmed_article(article, fallback_pmid)


def _parse_pubmed_article(article: ET.Element, fallback_pmid: str = '') -> CitationRecord:
    medline = article.find('MedlineCitation')
    art = medline.find('Article') if medline is not None else None
    if art is None:
        return CitationRecord(source='PubMed', status=NOT_FOUND, pmid=fallback_pmid, error='Malformed PubMed XML')

    pmid = elem_text(medline.find('PMID')) or fallback_pmid
    title = elem_text(art.find('ArticleTitle')).rstrip('.')

    journal = art.find('Journal')
    journal_full = elem_text(journal.find('Title')) if journal is not None else ''
    journal_abbrev = (
        elem_text(medline.find('MedlineJournalInfo/MedlineTA'))
        or (elem_text(journal.find('ISOAbbreviation')) if journal is not None else '')
        or journal_full
    )

    ji = journal.find('JournalIssue') if journal is not None else None
    volume = elem_text(ji.find('Volume')) if ji is not None else ''
    issue = elem_text(ji.find('Issue')) if ji is not None else ''
    year = ''
    if ji is not None:
        pd = ji.find('PubDate')
        if pd is not None:
            year = elem_text(pd.find('Year'))
            if not year:
                md = elem_text(pd.find('MedlineDate'))
                m = re.search(r'(19|20)\d{2}', md)
                year = m.group(0) if m else ''

    pages = elem_text(art.find('Pagination/MedlinePgn'))
    doi = ''
    for eloc in art.findall('ELocationID'):
        if eloc.attrib.get('EIdType') == 'doi':
            doi = elem_text(eloc)
            break
    if not doi:
        for aid in article.findall('.//PubmedData/ArticleIdList/ArticleId'):
            if aid.attrib.get('IdType') == 'doi':
                doi = elem_text(aid)
                break
    if not pages:
        for eloc in art.findall('ELocationID'):
            if eloc.attrib.get('EIdType') == 'pii':
                pages = elem_text(eloc)
                break

    authors = []
    for au in art.findall('AuthorList/Author'):
        last = elem_text(au.find('LastName'))
        fore = elem_text(au.find('ForeName'))
        init = elem_text(au.find('Initials'))
        coll = elem_text(au.find('CollectiveName'))
        if last:
            authors.append(Author(family=last, given=fore, initials=init, is_japanese=has_japanese(last)))
        elif coll:
            authors.append(Author(family=coll, is_japanese=has_japanese(coll)))

    notices = []
    if any(elem_text(pt) == 'Retracted Publication' for pt in art.findall('PublicationTypeList/PublicationType')):
        notices.append('撤回論文')
    for cc in medline.findall('CommentsCorrectionsList/CommentsCorrections'):
        kind = {'RetractionIn': '撤回通知あり', 'ExpressionOfConcernIn': '懸念表明あり'}.get(cc.attrib.get('RefType', ''))
        if kind and kind not in notices and '撤回論文' not in notices:
            notices.append(kind)

    abs_parts = [elem_text(ab) for ab in art.findall('Abstract/AbstractText') if elem_text(ab)]
    abs_snippet = truncate_abstract(' '.join(abs_parts), ABSTRACT_MAX_CHARS)

    lang_el = elem_text(art.find('Language')).lower()
    lang = 'ja' if (lang_el == 'jpn' or has_japanese(title)) else 'en'

    return CitationRecord(
        source='PubMed',
        status=VERIFIED,
        title=title,
        authors=authors,
        journal_abbrev=journal_abbrev,
        journal_full=journal_full or journal_abbrev,
        year=year,
        volume=volume,
        issue=issue,
        pages=pages,
        doi=doi,
        pmid=pmid,
        url=f'https://pubmed.ncbi.nlm.nih.gov/{pmid}/' if pmid else '',
        language=lang,
        abstract_snippet=abs_snippet,
        notices=notices,
    )


def fetch_pubmed_by_pmid(pmid: str) -> CitationRecord:
    pmid_norm = unicodedata.normalize('NFKC', pmid.strip())
    pmid_clean = re.sub(r'^PMID[:\s]*', '', pmid_norm, flags=re.I)
    if not (pmid_clean.isascii() and pmid_clean.isdigit()):
        return CitationRecord(source='PubMed', status='ERROR', pmid=pmid, error='Invalid PMID')
    url = f'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id={pmid_clean}&retmode=xml'
    try:
        data = http_get(url)
        return parse_pubmed_article_xml(data, fallback_pmid=pmid_clean)
    except Exception as e:
        return CitationRecord(source='PubMed', status='ERROR', pmid=pmid_clean, error=str(e))


def search_pubmed(query: str, match_against: Optional[str] = None) -> CitationRecord:
    """PubMed を関連度順で検索し、上位候補を入力(match_against。既定は query)と照合する。"""
    q = urllib.parse.quote(query.strip())
    url = (
        'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi'
        f'?db=pubmed&term={q}&retmode=json&retmax={SEARCH_CANDIDATES}&sort=relevance'
    )
    try:
        data = json.loads(http_get(url).decode('utf-8'))
        ids = data.get('esearchresult', {}).get('idlist', [])
        if not ids:
            return CitationRecord(source='PubMed', status=NOT_FOUND, title=query, error='No PubMed match')
        fetch_url = (
            'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi'
            f'?db=pubmed&id={",".join(ids)}&retmode=xml'
        )
        recs = parse_pubmed_articles_xml(http_get(fetch_url))
        best = pick_best(match_against or query, recs)
        if best is None:
            return CitationRecord(source='PubMed', status=NOT_FOUND, title=query, error='No PubMed match')
        return best
    except Exception as e:
        return CitationRecord(source='PubMed', status='ERROR', title=query, error=str(e))


def search_crossref(query: str) -> CitationRecord:
    """Crossref の書誌文字列検索(query.bibliographic)。引用文字列をそのまま渡せる。"""
    q = urllib.parse.quote(query.strip())
    url = f'https://api.crossref.org/works?rows={SEARCH_CANDIDATES}&query.bibliographic={q}'
    try:
        items = json.loads(http_get(url).decode('utf-8')).get('message', {}).get('items') or []
        recs = [parse_crossref_json({'message': it}) for it in items]
        best = pick_best(query, recs)
        if best is None:
            return CitationRecord(source='Crossref', status=NOT_FOUND, title=query, error='No Crossref match')
        return best
    except Exception as e:
        return CitationRecord(source='Crossref', status='ERROR', title=query, error=str(e))


AUTHOR_TOKEN_RX = re.compile(r"^[A-Z][\w'\-]+(?: [A-Z][\w'\-]+)? ?[A-Z]{1,3}$|^et al\.?$|^[A-Z][\w'\-]+,? [A-Z]\.(?: ?[A-Z]\.)*$")
YEAR_RX = re.compile(r'(?<![-–−―\d])(?:19|20)\d{2}(?![-–−―\d])')


def _author_like(seg: str) -> bool:
    tokens = [t.strip(' .') for t in seg.split(',') if t.strip(' .')]
    hits = sum(1 for t in tokens if AUTHOR_TOKEN_RX.match(t))
    return bool(tokens) and hits * 2 >= len(tokens)


def _journal_like(seg: str) -> bool:
    """「N Engl J Med」「Muscle Nerve」のような略誌名らしさ(小文字で始まる語がない短い区切り)。"""
    words = seg.split()
    return 0 < len(words) <= 7 and all(w[0].isupper() or not w[0].isalpha() for w in words)


def english_title_guess(query: str) -> str:
    """英文の引用文字列から、著者と誌名のあいだにある標題らしき部分を取り出す。なければ空文字。"""
    q = unicodedata.normalize('NFKC', strip_ref_number(query))
    segs = [x.strip() for x in re.split(r'(?<=[.?])\s+', q) if x.strip()]
    title = []
    for i, seg in enumerate(segs):
        if not title:
            head, sep, tail = seg.partition(':')
            if sep and _author_like(head):
                seg = tail.strip()            # 「Authors : Title」型
            elif _author_like(seg.rstrip('.')):
                continue                      # 「Authors.」だけの区切り
            if YEAR_RX.search(seg) and i > 0:
                break
            title.append(seg)
        elif YEAR_RX.search(seg) or _journal_like(seg.rstrip('.')):
            break
        else:
            title.append(seg)
    guess = ' '.join(title).rstrip('.')
    return guess if len(guess) >= 20 and guess != q.rstrip('.') else ''


def english_citation_parts(query: str) -> tuple[str, str, str]:
    """英文の引用文字列を (筆頭著者の姓, 標題, 発行年) に分ける。分けられない要素は空文字。

    english_title_guess が扱わない短い標題(20字未満)のための補助。著者の区切りの次の一節を標題とみなす。
    """
    q = unicodedata.normalize('NFKC', strip_ref_number(query))
    segs = [x.strip() for x in re.split(r'(?<=[.?])\s+', q) if x.strip()]
    if len(segs) < 3:
        return '', '', ''
    head, sep, tail = segs[0].partition(':')
    if sep and _author_like(head):
        authors, title = head, tail.strip()
    elif _author_like(segs[0].rstrip('.')):
        authors, title = segs[0], segs[1]
    else:
        return '', '', ''
    family = re.split(r'[\s,]', authors.strip(), maxsplit=1)[0]
    years = YEAR_RX.findall(q)
    return family, title.rstrip('.'), (years[-1] if years else '')


def pubmed_term(text: str) -> str:
    """PubMed に渡す検索語を整える(全角記号や括弧は検索を失敗させやすい)。"""
    t = unicodedata.normalize('NFKC', text)
    return clean_text(re.sub(r'[()\[\]:;―–—"“”]', ' ', t))


def search_english(query: str) -> CitationRecord:
    """英文の自由記述(標題または引用文字列)を PubMed → Crossref の順で照合する。"""
    pm = CitationRecord(source='PubMed', status=NOT_FOUND, title=query, error='No PubMed match')
    title = english_title_guess(query)
    # 引用文字列から標題を取り出せた場合は全文検索を省き、[Title] 検索から始める
    terms = [f'{pubmed_term(title)}[Title]', pubmed_term(title)] if title else [pubmed_term(query)]
    if not title:
        # 標題が短い引用(「Cholera. Lancet …」など)は、標題だけでは絞れないので著者と年を添えて引く
        family, short_title, year = english_citation_parts(query)
        if family and short_title and year:
            terms.insert(0, f'{pubmed_term(short_title)}[Title] AND {pubmed_term(family)}[Author] AND {year}[dp]')
    for term in terms:
        pm_hit = search_pubmed(term, match_against=query)
        if pm_hit.status == VERIFIED:
            return pm_hit
        if pm.status != CANDIDATE and pm_hit.status == CANDIDATE:
            pm = pm_hit
        elif pm.status == NOT_FOUND and pm_hit.status == 'ERROR':
            pm = pm_hit
    cr = search_crossref(query)
    if cr.status == VERIFIED:
        if cr.doi:
            # NLM 略誌名と PMID を得るため、DOI で PubMed を引き直す(なければ Crossref のまま)
            up = search_pubmed(f'{cr.doi}[AID]', match_against=query)
            if up.status == VERIFIED:
                return up
        return cr
    for rec in (pm, cr):
        if rec.status == CANDIDATE:
            return rec
    for rec in (pm, cr):
        if rec.status == 'ERROR':
            return rec
    return pm


def parse_crossref_json(payload: dict, fallback_doi: str = '') -> CitationRecord:
    msg = payload.get('message', {})
    if not msg or not (msg.get('title') or msg.get('container-title')):
        return CitationRecord(source='Crossref', status=NOT_FOUND, doi=fallback_doi, error='Empty response')

    titles = msg.get('title') or []
    # 出版社の標題データは「for<i>Vibrio cholerae</i>」のように斜体タグの前の空白が落ちていることがある
    raw_title = re.sub(r'(?<=[a-z])<(?:i|italic|em)>(?=[A-Z])', ' ', titles[0]) if titles else ''
    title = clean_text(re.sub(r'<[^>]+>', '', raw_title)).rstrip('.')
    j_full_list = msg.get('container-title') or []
    j_abbr_list = msg.get('short-container-title') or []
    journal_full = clean_text(j_full_list[0]) if j_full_list else ''
    journal_abbrev = clean_text(j_abbr_list[0]) if j_abbr_list else journal_full

    year = ''
    for key in ('published-print', 'published-online', 'issued', 'created'):
        parts = (msg.get(key) or {}).get('date-parts')
        if parts and parts[0] and parts[0][0]:
            year = str(parts[0][0])
            break

    authors = []
    for au in msg.get('author') or []:
        fam = clean_text(au.get('family') or au.get('name') or '')
        giv = clean_text(au.get('given') or '')
        if fam:
            is_jp = has_japanese(fam) or has_japanese(giv)
            init = '' if is_jp else ''.join(p[0].upper() for p in re.split(r'[\s\-\.]+', giv) if p)
            authors.append(Author(family=fam, given=giv, initials=init, is_japanese=is_jp))

    doi = clean_text(msg.get('DOI') or fallback_doi)
    pages = clean_text(msg.get('page') or msg.get('article-number') or '')
    lang = 'ja' if has_japanese(title) else 'en'
    return CitationRecord(
        source='Crossref',
        status=VERIFIED,
        title=title,
        authors=authors,
        journal_abbrev=journal_abbrev,
        journal_full=journal_full,
        year=year,
        volume=clean_text(msg.get('volume') or ''),
        issue=clean_text(msg.get('issue') or ''),
        pages=pages,
        doi=doi,
        url=f'https://doi.org/{doi}' if doi else '',
        language=lang,
    )


def clean_doi(doi: str) -> str:
    """DOI の前置き(URL・「doi:」)と末尾の句読点を外す。括弧は対応が取れていれば DOI の一部として残す。"""
    d = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', doi.strip(), flags=re.I)
    d = d.rstrip('.,;。．，')
    while d and d[-1] in ')）]' and (d.count(')') + d.count('）') > d.count('(') + d.count('（') or d[-1] == ']'):
        d = d[:-1].rstrip('.,;。．，')
    return d


def _crossref_points_to_jstage(payload: dict) -> bool:
    """Crossref 応答の論文自身の URL/resource/link が J-STAGE を指しているか(参考文献一覧は無視)。"""
    msg = payload.get('message') or {}
    urls = [msg.get('URL') or '']
    primary = (msg.get('resource') or {}).get('primary') or {}
    if isinstance(primary, dict):
        urls.append(primary.get('URL') or '')
    for lnk in msg.get('link') or []:
        if isinstance(lnk, dict):
            urls.append(lnk.get('URL') or '')
    return any('jstage.jst.go.jp' in str(u).lower() for u in urls)


def fetch_crossref_by_doi(doi: str) -> CitationRecord:
    """DOI で書誌を取得する。

    Crossref を引き、(1) Crossref に登録のない DOI(JaLC 登録の和文誌など)、(2) J-STAGE 掲載誌で
    Crossref には英訳の書誌しかない場合は、JaLC(ジャパンリンクセンター)から日本語の書誌を取得する。
    """
    doi_clean = clean_doi(doi)
    url = f'https://api.crossref.org/works/{urllib.parse.quote(doi_clean, safe="/")}'
    try:
        payload = json.loads(http_get(url).decode('utf-8'))
        rec = parse_crossref_json(payload, fallback_doi=doi_clean)
        if rec.status == VERIFIED and rec.language != 'ja' and _crossref_points_to_jstage(payload):
            ja = fetch_jalc_by_doi(doi_clean)
            if ja.status == VERIFIED and ja.language == 'ja':
                return ja
        return rec
    except urllib.error.HTTPError as e:
        if e.code == 404:
            ja = fetch_jalc_by_doi(doi_clean)
            if ja.status == VERIFIED:
                return ja
            return CitationRecord(source='Crossref/JaLC', status=NOT_FOUND, doi=doi_clean, error='DOI not found')
        return CitationRecord(source='Crossref', status='ERROR', doi=doi_clean, error=f'HTTP {e.code}')
    except Exception as e:
        return CitationRecord(source='Crossref', status='ERROR', doi=doi_clean, error=str(e))


FULLWIDTH_ALNUM = {c: c - 0xFEE0 for c in range(0xFF10, 0xFF5B) if chr(c).isalnum()}
FULLWIDTH_ALNUM[0x3000] = 0x20


def parse_jalc_json(payload: dict, fallback_doi: str = '') -> CitationRecord:
    data = payload.get('data') or {}

    def pick(items, key, want_ja=True):
        """lang 付きリストから日本語(なければ先頭)の値を選ぶ。"""
        vals = [(it.get('lang', ''), clean_text(str(it.get(key, '')).translate(FULLWIDTH_ALNUM))) for it in items or []]
        vals = [(lang, v) for lang, v in vals if v]
        for lang, v in vals:
            if want_ja and (lang == 'ja' or has_japanese(v)):
                return v
        return vals[0][1] if vals else ''

    title = pick(data.get('title_list'), 'title')
    if not title:
        return CitationRecord(source='JaLC', status=NOT_FOUND, doi=fallback_doi, error='Empty response')

    j_items = data.get('journal_title_name_list') or []
    journal_full = pick([j for j in j_items if j.get('type') == 'full'] or j_items, 'journal_title_name')
    journal_abbrev = pick([j for j in j_items if j.get('type') == 'abbreviation'], 'journal_title_name') or journal_full
    if has_japanese(journal_full) and not has_japanese(journal_abbrev):
        journal_abbrev = journal_full  # 和文誌に欧文略称しかない場合は和文の誌名を使う

    authors = []
    for cr in sorted(data.get('creator_list') or [], key=lambda c: int(c.get('sequence') or 0)):
        names = cr.get('names') or []
        nm = next((n for n in names if n.get('lang') == 'ja'), names[0] if names else None)
        if not nm:
            continue
        fam, giv = clean_text(nm.get('last_name')), clean_text(nm.get('first_name'))
        if fam:
            authors.append(Author(family=fam, given=giv, is_japanese=has_japanese(fam + giv)))

    sp, ep = clean_text(data.get('first_page')), clean_text(data.get('last_page'))
    doi = clean_text(data.get('doi') or fallback_doi)
    pmid = next(
        (clean_text(a.get('alternate_identifier')) for a in data.get('alternate_identifier_list') or []
         if a.get('type') == 'PMID'),
        '',
    )
    return CitationRecord(
        source='JaLC',
        status=VERIFIED,
        title=title.rstrip('.。．'),
        authors=authors,
        journal_abbrev=journal_abbrev,
        journal_full=journal_full,
        year=clean_text((data.get('publication_date') or {}).get('publication_year')),
        volume=clean_text(data.get('volume')),
        issue=clean_text(data.get('issue')),
        pages=f'{sp}-{ep}' if (sp and ep and sp != ep) else (sp or ep),
        doi=doi,
        pmid=pmid,
        url=f'https://doi.org/{doi}' if doi else '',
        language='ja' if has_japanese(title) else 'en',
    )


def fetch_jalc_by_doi(doi: str) -> CitationRecord:
    url = f'https://api.japanlinkcenter.org/dois/{urllib.parse.quote(doi, safe="/")}'
    try:
        return parse_jalc_json(json.loads(http_get(url).decode('utf-8')), fallback_doi=doi)
    except urllib.error.HTTPError as e:
        status = NOT_FOUND if e.code == 404 else 'ERROR'
        return CitationRecord(source='JaLC', status=status, doi=doi, error=f'HTTP {e.code}')
    except Exception as e:
        return CitationRecord(source='JaLC', status='ERROR', doi=doi, error=str(e))


def _parse_jstage_entry(entry: ET.Element) -> Optional[CitationRecord]:
    prism = '{http://prismstandard.org/namespaces/basic/2.0/}'

    def find_any(parent, local_names):
        for el in parent:
            lname = el.tag.split('}')[-1]
            if lname in local_names:
                return el
        return None

    title_el = find_any(entry, {'article_title', 'title'})
    title = ''
    if title_el is not None:
        ja_el = find_any(title_el, {'ja'})
        en_el = find_any(title_el, {'en'})
        title = elem_text(ja_el) or elem_text(en_el) or elem_text(title_el)
    if not title:
        # 該当なしのとき J-STAGE は空の <entry> を返す。空の書誌を検証済みにしない
        return None

    mat_el = find_any(entry, {'material_title'})
    journal = ''
    if mat_el is not None:
        ja_m = find_any(mat_el, {'ja'})
        en_m = find_any(mat_el, {'en'})
        journal = elem_text(ja_m) or elem_text(en_m) or elem_text(mat_el)

    authors = []
    author_container = find_any(entry, {'author'})
    if author_container is not None:
        ja_names = [elem_text(el) for el in author_container.iter() if el.tag.split('}')[-1] == 'name' and has_japanese(elem_text(el))]
        all_names = [elem_text(el) for el in author_container.iter() if el.tag.split('}')[-1] == 'name' and elem_text(el)]
        for nm in (ja_names or all_names):
            is_jp = has_japanese(nm)
            if is_jp:
                jp_parts = [p for p in re.split(r'[\s\u3000]+', nm.strip()) if p]
                if len(jp_parts) == 2:
                    authors.append(Author(family=jp_parts[0], given=jp_parts[1], is_japanese=True))
                else:
                    authors.append(Author(family=re.sub(r'[\s\u3000]+', '', nm), is_japanese=True))
            else:
                parts = nm.split()
                fam = parts[-1] if parts else nm
                giv = ' '.join(parts[:-1]) if len(parts) > 1 else ''
                authors.append(Author(family=fam, given=giv, is_japanese=False))

    vol = elem_text(find_any(entry, {'volume'}))
    issue = elem_text(find_any(entry, {'number'}))
    sp = elem_text(find_any(entry, {'startingPage'}))
    ep = elem_text(find_any(entry, {'endingPage'}))
    pages = f'{sp}-{ep}' if (sp and ep and sp != ep) else (sp or ep)
    year = elem_text(find_any(entry, {'pubyear'}))
    doi = elem_text(entry.find(f'{prism}doi')) or elem_text(find_any(entry, {'doi'}))
    link_el = find_any(entry, {'article_link'})
    url = ''
    if link_el is not None:
        url = elem_text(find_any(link_el, {'ja'})) or elem_text(find_any(link_el, {'en'})) or elem_text(link_el)
    if not url and doi:
        url = f'https://doi.org/{doi}'

    lang = 'ja' if has_japanese(title or journal) else 'en'
    return CitationRecord(
        source='J-STAGE',
        status=VERIFIED,
        title=title.rstrip('.。'),
        authors=authors,
        journal_abbrev=journal,
        journal_full=journal,
        year=year,
        volume=vol,
        issue=issue,
        pages=pages,
        doi=doi,
        url=url,
        language=lang,
    )


def parse_jstage_entries(xml_bytes: bytes) -> list[CitationRecord]:
    root = ET.fromstring(xml_bytes)
    atom = '{http://www.w3.org/2005/Atom}'
    recs = [_parse_jstage_entry(e) for e in root.findall(f'{atom}entry')]
    return [r for r in recs if r is not None]


def parse_jstage_xml(xml_bytes: bytes, query: str = '') -> CitationRecord:
    """J-STAGE 応答の先頭1件を書誌として返す(該当なし・空 entry は NOT_FOUND)。"""
    recs = parse_jstage_entries(xml_bytes)
    if not recs:
        return CitationRecord(source='J-STAGE', status=NOT_FOUND, title=query, error='No J-STAGE match')
    return recs[0]


CASE_SUFFIX_RX = re.compile(r'の?[0-9一二三四五六七八九十]+症?例$')


def jstage_title_queries(query: str) -> list[str]:
    """和文の引用文字列から標題らしき部分を取り出し、検索語の候補を返す(標題候補→入力そのものの順)。

    J-STAGE の検索は表記の違い(全角数字、「1例/一例」)で外れやすいので、半角に正規化し、
    末尾の「の1例」を除いた形も試す。
    """
    q = unicodedata.normalize('NFKC', strip_ref_number(query))
    out = []
    m = re.search(r'[:：]\s*(.+?)(?:(?<!\d)[.．。](?=\s|[\u3040-\u30ff\u4e00-\u9fff]|$))', q)  # 「著者：標題．誌名 …」型
    if m:
        out.append(m.group(1).strip())
    segs = [x.strip() for x in re.split(r'(?<!\d)[.．。](?=\s|[\u3040-\u30ff\u4e00-\u9fff]|$)', q) if has_japanese(x)]
    if len(segs) > 1:
        out.append(max(segs, key=len))  # 「著者. 標題. 誌名 …」型は最長の和文区切りを標題とみなす
    out += [CASE_SUFFIX_RX.sub('', x) for x in list(out)]
    out.append(q)
    seen, uniq = set(), []
    for x in out:
        if len(x) >= 4 and x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq[:4]


def search_jstage(query: str) -> CitationRecord:
    """J-STAGE を標題検索し、上位候補を入力と照合する。同じ標題の別論文があるので候補は多めに取る。"""
    candidate = None
    last_error = ''
    for term in jstage_title_queries(query):
        url = (
            'https://api.jstage.jst.go.jp/searchapi/do'
            f'?service=3&article={urllib.parse.quote(term)}&count=10'
        )
        try:
            best = pick_best(query, parse_jstage_entries(http_get(url)))
        except Exception as e:
            last_error = str(e)
            continue
        if best is not None and best.status == VERIFIED:
            return best
        candidate = candidate or best
    if candidate is not None:
        return candidate
    if last_error:
        return CitationRecord(source='J-STAGE', status='ERROR', title=query, error=last_error)
    return CitationRecord(source='J-STAGE', status=NOT_FOUND, title=query, error='No J-STAGE match')


def format_authors_list(authors: list[Author], style: str, max_authors: str, is_jp: bool) -> str:
    if not authors:
        return '[要確認: 著者名]'
    n = len(authors)

    if style == 'ama' or max_authors == 'ama':
        # AMA: <= 6全員、>= 7は筆頭3名 + et al.
        if n <= 6:
            return ', '.join(a.vancouver() for a in authors)
        return ', '.join(a.vancouver() for a in authors[:3]) + ', et al'

    if style == 'apa':
        fmt = [a.apa() for a in authors]
        if n == 1:
            return fmt[0]
        if n <= 20:
            return ', '.join(fmt[:-1]) + ', & ' + fmt[-1]
        return ', '.join(fmt[:19]) + ', ... ' + fmt[-1]

    if max_authors == 'all':
        sep = '，' if is_jp else ', '
        return sep.join(a.vancouver() for a in authors)

    limit = int(max_authors)
    sep = '，' if is_jp else ', '
    et_al = '，ほか' if is_jp else ', et al'
    if n <= limit:
        return sep.join(a.vancouver() for a in authors)
    return sep.join(a.vancouver() for a in authors[:limit]) + et_al


def format_citation(
    rec: CitationRecord, style: str = 'vancouver', max_authors: str = '6', index: Optional[int] = None
) -> str:
    if rec.status == CANDIDATE:
        # 入力との一致を確認できない検索候補。検証済みの書誌と区別できるよう必ず注記を付ける
        body = _format_verified(rec, style, max_authors, index=index)
        note = f'候補・要確認: {rec.match_note or "入力との一致未確認"}'
        if style == 'ris':
            return body.replace('TY  - JOUR', f'TY  - JOUR\nN1  - [{note}]', 1)
        if style == 'bibtex':
            return f'% [{note}]\n{body}'
        if style == 'detailed':
            return body  # 検証ステータス行に理由を表示済み
        return f'[{note}] {body}'
    if rec.status != VERIFIED:
        ident = rec.pmid or rec.doi or rec.title
        return f'[要一次原典確認] ({rec.source}: {ident} / {rec.error})'
    body = _format_verified(rec, style, max_authors, index=index)
    if rec.notices and style not in ('ris', 'bibtex', 'detailed'):
        # 書誌は正しくても、撤回された論文を根拠にしてよいかは著者の判断が要る
        return f'[注意: {"・".join(rec.notices)}。引用の可否を確認] {body}'
    return body


def _bibtex_key(rec: CitationRecord, index: Optional[int] = None) -> str:
    first_fam = re.sub(r'[^A-Za-z0-9]', '', rec.authors[0].family) if rec.authors else ''
    year = rec.year or 'nd'
    if first_fam:
        return f'{first_fam.lower()}{year}'
    if rec.pmid:
        suffix = re.sub(r'[^A-Za-z0-9]', '', rec.pmid)
    elif rec.doi:
        suffix = re.sub(r'[^A-Za-z0-9]', '', rec.doi.rsplit('/', 1)[-1]).lower()[-12:]
    elif index is not None:
        suffix = str(index)
    else:
        seed = f'{rec.authors[0].family if rec.authors else ""}:{rec.title}'
        suffix = hashlib.sha1(seed.encode('utf-8')).hexdigest()[:6]
    return f'ref{year}_{suffix}' if suffix else f'ref{year}'


def _format_verified(rec: CitationRecord, style: str, max_authors: str, index: Optional[int] = None) -> str:
    is_jp = rec.language == 'ja'
    # 標題が ? や ! で終わる場合は終止符を重ねない
    t_en = rec.title if rec.title.endswith(('?', '!')) else f'{rec.title}.'
    t_jp = rec.title if rec.title.endswith(('？', '！', '?', '!')) else f'{rec.title}．'
    j_abbr = rec.journal_abbrev or '[要確認: 誌名]'
    j_full = rec.journal_full or j_abbr
    year = rec.year or '[要確認: 発行年]'
    vol = rec.volume or '[要確認: 巻]'
    pages = rec.pages or '[要確認: 頁番号]'

    if style == 'jp-vancouver':
        au = format_authors_list(rec.authors, style, max_authors, is_jp)
        if is_jp:
            return f'{au}：{t_jp}{j_abbr} {vol}：{pages}，{year}．'
        return f'{au}: {t_en} {j_abbr} {vol}: {pages}, {year}.'

    if style == 'vancouver':
        au = format_authors_list(rec.authors, style, max_authors, False)
        vi = f'{vol}({rec.issue})' if rec.issue else vol
        return f'{au}. {t_en} {j_abbr}. {year};{vi}:{pages}.'

    if style == 'ama':
        au = format_authors_list(rec.authors, 'ama', 'ama', False)
        vi = f'{vol}({rec.issue})' if rec.issue else vol
        doi_part = f' doi:{rec.doi}' if rec.doi else ''
        return f'{au}. {t_en} *{j_abbr}*. {year};{vi}:{pages}.{doi_part}'

    if style == 'apa':
        au = format_authors_list(rec.authors, 'apa', 'all', False)
        vi = f'*{vol}*({rec.issue})' if rec.issue else f'*{vol}*'
        doi_part = f' https://doi.org/{rec.doi}' if rec.doi else ''
        return f'{au} ({year}). {t_en} *{j_full}*, {vi}, {pages}.{doi_part}'

    if style == 'detailed':
        base = _format_verified(rec, 'jp-vancouver' if is_jp else 'vancouver', max_authors)
        ids = []
        if rec.doi:
            ids.append(f'DOI: https://doi.org/{rec.doi}')
        if rec.pmid:
            ids.append(f'PMID: {rec.pmid}')
        if rec.url and not rec.doi:
            ids.append(f'URL: {rec.url}')
        today = date.today().isoformat()
        notice_part = f' [注意: {"・".join(rec.notices)}。引用の可否を確認]' if rec.notices else ''
        lines = [
            f'- **書誌**: {base}',
            f'  - 正式誌名: {j_full}',
            f'  - 識別子: {" / ".join(ids) if ids else "なし"} (照合日: {today})',
            f'  - 照合結果: {STATUS_LABEL.get(rec.status, rec.status)} (出典: {rec.source}。内容が主張を裏付けるかは著者が原典で確認)'
            + (f' ※{rec.match_note}' if rec.match_note else '')
            + notice_part,
            '  - 引用根拠メモ: [著者が本文の該当主張を1行記載]',
        ]
        return '\n'.join(lines)

    if style == 'ris':
        lines = ['TY  - JOUR']
        for a in rec.authors:
            lines.append(f'AU  - {a.ris()}')
        lines.append(f'TI  - {rec.title}')
        lines.append(f'JO  - {j_abbr}')
        lines.append(f'JF  - {j_full}')
        if rec.year:
            lines.append(f'PY  - {rec.year}')
        if rec.volume:
            lines.append(f'VL  - {rec.volume}')
        if rec.issue:
            lines.append(f'IS  - {rec.issue}')
        if rec.pages:
            sp, _, ep = rec.pages.partition('-')
            lines.append(f'SP  - {sp}')
            if ep:
                lines.append(f'EP  - {ep}')
        if rec.doi:
            lines.append(f'DO  - {rec.doi}')
        if rec.url:
            lines.append(f'UR  - {rec.url}')
        lines.append('ER  - ')
        return '\n'.join(lines)

    if style == 'bibtex':
        key = _bibtex_key(rec, index=index)
        au_bib = ' and '.join(a.bibtex() for a in rec.authors)
        fields = [
            f'  author = {{{au_bib}}}',
            f'  title = {{{rec.title}}}',
            f'  journal = {{{j_full}}}',
            f'  year = {{{rec.year}}}',
        ]
        if rec.volume:
            fields.append(f'  volume = {{{rec.volume}}}')
        if rec.issue:
            fields.append(f'  number = {{{rec.issue}}}')
        if rec.pages:
            fields.append(f'  pages = {{{rec.pages}}}')
        if rec.doi:
            fields.append(f'  doi = {{{rec.doi}}}')
        return f'@article{{{key},\n' + ',\n'.join(fields) + '\n}'

    raise ValueError(f'Unknown style: {style}')


# AI の出力に多い Markdown のリンク記法「[10.1186/cc13897](https://doi.org/10.1186/cc13897)」と強調記号
MD_LINK_RX = re.compile(r'\[([^\[\]\n]+)\]\((https?://[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)\)')
MD_EMPHASIS_RX = re.compile(r'(?<![A-Za-z0-9*_])(\*{1,3}|_{1,3})(?=\S)(.+?)(?<=\S)\1(?![A-Za-z0-9*_])')


def strip_markdown(text: str) -> str:
    """引用行に残った Markdown 記法を外す。リンクは、表示文字列が URL・DOI ならそれを、そうでなければ「表示文字列 URL」を残す。"""
    def link(m: 're.Match') -> str:
        label, url = m.group(1).strip(), m.group(2).strip()
        if re.match(r'(?:https?://|doi:|10\.\d{4,9}/)', label, re.I):
            return label
        return f'{label} {url}'
    s = MD_LINK_RX.sub(link, text or '')
    return MD_EMPHASIS_RX.sub(r'\2', s)


PMID_IN_TEXT_RX = re.compile(r'PMID[:：\s]*([0-9０-９]{1,9})(?![0-9０-９])', re.I)
DOI_IN_TEXT_RX = re.compile(r'(?:https?://(?:dx\.)?doi\.org/|doi[:：\s]*)?(10\.\d{4,9}/[^\s"<>]+)', re.I)

def title_roughly_matches(rest: str, rec: CitationRecord) -> bool:
    """入力から取り出した標題と、取得した標題がおおむね同じか(一方が他方を含む、または6割以上が一致)。"""
    whole = unicodedata.normalize('NFKC', rest.strip())
    if has_japanese(rest):
        cands = jstage_title_queries(rest)
        guess = cands[0] if cands and cands[0] != whole else ''
    else:
        guess = english_title_guess(rest)
    a, b = normalize_for_match(guess), normalize_for_match(rec.title)
    if not a or not b or has_japanese(guess) != has_japanese(rec.title):
        return False  # 標題を取り出せない、または言語が違って比べられない
    if min(len(a), len(b)) >= 8 and (a in b or b in a):
        return True
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.6


# 識別子に添えた付記(「（査読者指摘の文献）」「※要旨のみ確認」)。書誌ではないので照合の対象に数えない
TRAILING_NOTE_RX = re.compile(r'(?:\s*[（(［\[][^（(）)［\[\]］]*[）)\]］]\s*|\s*※.*)+$')
BIBLIO_MARK_RX = re.compile(r'(?<!\d)(?:19|20)\d{2}(?!\d)|[：:．。.,，]')


def has_citation_text(rest: str) -> bool:
    """識別子を除いた残りに、取得した書誌と照合できる引用の記載があるか。

    和文は標題が短い(「胃癌の1例」)ので6字から照合する。ただし15字未満では、発行年か書誌の区切り記号が
    あるときだけ引用とみなす(「査読者指摘の文献」のような付記を標題と取り違えて不一致にしない)。
    """
    core = TRAILING_NOTE_RX.sub('', rest).strip()
    n = len(normalize_for_match(core))
    if n >= 15:
        return True
    return has_japanese(core) and n >= 6 and bool(BIBLIO_MARK_RX.search(core))


def cross_check_id_record(rest: str, rec: CitationRecord, id_label: str) -> CitationRecord:
    """PMID/DOI で取得した書誌が、同じ行に書かれた引用内容と同じ文献かを確かめる。

    識別子の誤記や捏造(実在する別論文の ID を付けた引用)を検証済みにしないための照合。
    標題が一致すれば同じ文献とみなす。標題が完全には一致しなくても、標題がおおむね合い、かつ筆頭著者と発行年が
    一致すれば同じ文献とみなす(連載名つきの標題や副題の有無の違いを許す)。入力の標題と取得した標題が明らかに
    食い違う場合は、著者と年が合っていても照合済みにしない(同じ著者の同じ年の別論文がありうる)。
    """
    if rec.status != VERIFIED or not has_citation_text(rest):
        return rec  # 識別子だけの行(付記つきを含む)は照合対象がない
    ok, reason, _ = assess_match(rest, rec)
    if not ok and rec.authors and rec.year:
        fam = normalize_for_match(rec.authors[0].family)
        ok = (bool(fam) and fam in normalize_for_match(rest) and rec.year in YEAR_RX.findall(rest)
              and title_roughly_matches(rest, rec))
    if not ok:
        rec.status = CANDIDATE
        rec.match_note = f'{id_label} で取得した文献が入力の記載と一致しません({reason})'
    return rec


INPUT_PAGE_RX = re.compile(
    r'[:：,，;；]\s*([A-Za-z]{0,2}\d+)\s*(?:[-–−‐~〜]\s*[A-Za-z]{0,2}\d+)?\s*[.．,，;；]?\s*(?:(?:19|20)\d{2})?\s*[.．]?\s*$'
)
ET_AL_RX = re.compile(r'^(?:et\.? ?al\.?|ほか|他)$', re.I)


def _find_title_pos(q: str, title: str) -> int:
    """正規化文字列で標題の開始位置を探し、元の文字列 q 上のインデックスを返す(見つからなければ -1)。"""
    nt = normalize_for_match(title)
    min_len = 4 if has_japanese(title) else 6
    if len(nt) < min_len:
        return -1
    q_pre = KANJI_NUM_CASE_RX.sub(
        lambda m: str('一二三四五六七八九'.index(m.group(1)) + 1) + m.group(2),
        q.translate(VARIANTS),
    )
    norm_chars: list[str] = []
    idx_map: list[int] = []
    for i, ch in enumerate(q_pre):
        for c in normalize_for_match(ch):
            norm_chars.append(c)
            idx_map.append(i)
    nq = ''.join(norm_chars)
    pos = nq.find(nt)
    if pos < 0 and len(nt) >= 12:
        pos = nq.find(nt[:12])
    if pos < 0:
        blocks = [b for b in difflib.SequenceMatcher(None, nq, nt, autojunk=False).get_matching_blocks() if b.size >= 6]
        if blocks and sum(b.size for b in blocks) >= max(6, int(len(nt) * 0.6)):
            pos = max(0, blocks[0].a - blocks[0].b)
    return idx_map[pos] if 0 <= pos < len(idx_map) else -1


def input_differences(line: str, rec: CitationRecord) -> list[str]:
    """照合済みの書誌と、入力行に書かれていた発行年・頁・共著者(2〜3人目)の食い違いを返す。

    標題と筆頭著者が合えば照合済みになるため、AI が補った誤った頁や共著者は、出力(取得した書誌)では直るが、
    直ったことに著者が気づけない。食い違いを明示して、原稿側の誤りに気づけるようにする。
    """
    if rec.status != VERIFIED or not rec.title:
        return []
    diffs = [rec.id_note] if rec.id_note else []
    q = unicodedata.normalize('NFKC', strip_markdown(strip_ref_number(line)))
    q = DOI_IN_TEXT_RX.sub(' ', PMID_IN_TEXT_RX.sub(' ', q))
    q = re.sub(r'https?://\S+', ' ', q).strip().rstrip('.').strip()
    min_len = 6 if has_japanese(q) else 15
    if len(normalize_for_match(q)) < min_len:
        return diffs
    pos = _find_title_pos(q, rec.title)
    years = YEAR_RX.findall(q[pos:] if pos >= 0 else q)
    if rec.year.isdigit() and years and rec.year not in years:
        diffs.append(f'発行年 {years[-1]} → {rec.year}')
    q_page = re.sub(r'\s*[\[(（]\s*in Japanese\s*[\])）]\s*\.?\s*$', '', q, flags=re.I)
    m = INPUT_PAGE_RX.search(q_page)
    rec_first = re.match(r'[A-Za-z]*\d+', (rec.pages or '').strip())
    if m and rec_first and m.group(1).lower() != rec_first.group(0).lower() and m.group(1) != (rec.volume or '').strip():
        diffs.append(f'頁 {m.group(1)}〜 → {rec.pages}')
    if pos > 0 and len(rec.authors) >= 2:
        tokens = [t.strip(' .:：') for t in re.split(r'[,，、]', q[:pos]) if t.strip(' .:：')]
        for i in (1, 2):
            if i >= len(tokens) or i >= len(rec.authors) or ET_AL_RX.match(tokens[i]):
                break
            fam = normalize_for_match(rec.authors[i].family)
            if fam and fam not in normalize_for_match(tokens[i]):
                diffs.append(f'{i + 1}人目の著者 {tokens[i]} → {rec.authors[i].vancouver()}')
    return diffs


def resolve_line(line: str) -> CitationRecord:
    """1行(PMID / DOI / 標題 / 引用文字列)を書誌に解決する。識別子があれば検索より優先する。"""
    s = strip_markdown(strip_ref_number(line))
    if re.match(r'^(?:PMID[:：\s]*)?[0-9０-９]{1,9}$', s, re.I):
        return fetch_pubmed_by_pmid(s)
    m = PMID_IN_TEXT_RX.search(s)
    if m:
        pmid_ascii = unicodedata.normalize('NFKC', m.group(1))
        rec = fetch_pubmed_by_pmid(pmid_ascii)
        rest = DOI_IN_TEXT_RX.sub(' ', s[:m.start()] + ' ' + s[m.end():])
        if rec.status == NOT_FOUND:
            dm = DOI_IN_TEXT_RX.search(s)
            if dm:
                # PMID が存在しないこと自体が AI の下書きでは知らせるべき情報なので、DOI で照合できても黙って通さない
                doi = clean_doi(dm.group(1))
                rec = cross_check_id_record(rest, fetch_crossref_by_doi(doi), f'DOI {doi}')
                if rec.status in (VERIFIED, CANDIDATE):
                    rec.id_note = f'PMID {pmid_ascii} は PubMed に見つかりません(DOI {doi} で照合。PMID を削除または訂正)'
                    if rec.status == CANDIDATE and rec.match_note:
                        rec.match_note = f'{rec.match_note}。{rec.id_note}'
                return rec
        return cross_check_id_record(rest, rec, f'PMID {pmid_ascii}')
    m = DOI_IN_TEXT_RX.search(s)
    if m:
        doi = clean_doi(m.group(1))
        rec = fetch_crossref_by_doi(doi)
        return cross_check_id_record(s[:m.start()] + ' ' + s[m.end():], rec, f'DOI {doi}')
    if s.lower().startswith('jstage:'):
        return search_jstage(s.split(':', 1)[1].strip())
    if s.lower().startswith('pubmed:'):
        return search_pubmed(s.split(':', 1)[1].strip())
    if has_japanese(s):
        return search_jstage(s)
    return search_english(s)


def next_step_hint(rec: CitationRecord) -> str:
    """検証済みにならなかった文献について、PMID / DOI での再照合を案内する。"""
    if rec.status == VERIFIED:
        return ''
    if rec.status == CANDIDATE:
        ids = []
        if rec.pmid:
            ids.append(f'lookup --pmid {rec.pmid}')
        if rec.doi:
            ids.append(f'lookup --doi {rec.doi}')
        if ids:
            return '同じ文献だと確認できたら識別子で確定する: ' + ' / '.join(ids) + '。違う文献なら正しい PMID か DOI を調べて再照合する'
    return '書誌を特定できません。PubMed・出版社・J-STAGE のページで正しい PMID か DOI を調べ、lookup --pmid / --doi で再照合する(識別子のない文献は一次原典を著者が確認)'


def cmd_lookup(args):
    if args.pmid:
        rec = fetch_pubmed_by_pmid(args.pmid)
    elif args.doi:
        rec = fetch_crossref_by_doi(args.doi)
    elif args.pubmed_query:
        rec = search_pubmed(args.pubmed_query)
    elif args.jstage_query:
        rec = search_jstage(args.jstage_query)
    else:
        sys.exit('Specify one of --pmid, --doi, --pubmed-query, or --jstage-query')

    formatted = format_citation(rec, style=args.style, max_authors=args.max_authors)
    if args.json:
        out = rec.to_dict()
        out['formatted'] = formatted
        out['next_step'] = next_step_hint(rec)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(formatted)
        if args.style != 'detailed':
            print(f'[{STATUS_LABEL.get(rec.status, rec.status)}] source={rec.source} pmid={rec.pmid or "-"} doi={rec.doi or "-"}')
        if next_step_hint(rec) and args.style not in ('ris', 'bibtex'):
            print(f'   → {next_step_hint(rec)}')

    if args.strict and rec.status != VERIFIED:
        sys.exit(1)


BIBTEX_KEY_RX = re.compile(r'(@\w+\{)([^,\s]+)(,)')


def uniquify_bibtex_key(entry: str, used: dict[str, int]) -> str:
    """同じ筆頭著者・同じ年の文献でキーが重なったら、2件目以降に b, c, ... を付ける。"""
    m = BIBTEX_KEY_RX.search(entry)
    if not m:
        return entry
    key = m.group(2)
    n = used.get(key, 0)
    used[key] = n + 1
    if n == 0:
        return entry
    suffix = ''
    k = n
    while True:
        suffix = chr(ord('a') + k % 26) + suffix
        k = k // 26 - 1
        if k < 0:
            break
    return entry[:m.start(2)] + key + suffix + entry[m.end(2):]


def cmd_batch(args):
    lines = [
        ln.strip()
        for ln in read_text_auto(args.input).splitlines()
        if ln.strip() and not ln.strip().startswith('#')
    ]
    results = []
    verified = 0
    candidates = 0
    used_keys: dict[str, int] = {}
    cache: dict[str, CitationRecord] = {}
    total = len(lines)
    for idx, ln in enumerate(lines, start=1):
        cache_key = strip_ref_number(ln)
        if cache_key in cache:
            rec = copy.deepcopy(cache[cache_key])
        else:
            rec = resolve_line(ln)
            cache[cache_key] = copy.deepcopy(rec)
        print(f'[{idx}/{total}] {STATUS_LABEL.get(rec.status, rec.status)}: {ln[:60]}', file=sys.stderr)
        if rec.status == VERIFIED:
            verified += 1
        elif rec.status == CANDIDATE:
            candidates += 1
        formatted = format_citation(rec, style=args.style, max_authors=args.max_authors, index=idx)
        if args.style == 'bibtex':
            formatted = uniquify_bibtex_key(formatted, used_keys)
        rec_dict = rec.to_dict()
        rec_dict['abstract_snippet'] = truncate_abstract(
            rec_dict['abstract_snippet'], BATCH_ABSTRACT_CHARS, '。全文は lookup --pmid <PMID> --json')
        results.append({
            'index': idx, 'query': ln, 'record': rec_dict, 'formatted': formatted,
            'next_step': next_step_hint(rec), 'input_differences': input_differences(ln, rec),
        })

    if args.json:
        print(json.dumps(
            {'verified': verified, 'candidates_unconfirmed': candidates, 'total': len(lines), 'items': results},
            ensure_ascii=False, indent=2,
        ))
    else:
        for item in results:
            if args.style in ('ris', 'bibtex', 'detailed'):
                print(item['formatted'])
                print()
            else:
                print(f"{item['index']}. {item['formatted']}")
                if item['next_step']:
                    print(f"   → {item['next_step']}")
                if item['input_differences']:
                    print(f"   ※ 入力の記載と違います(上は取得した書誌): {' / '.join(item['input_differences'])}")
        differing = sum(1 for item in results if item['input_differences'])
        if differing and args.style not in ('ris', 'bibtex', 'detailed'):
            print(f'\n※ 照合済みのうち {differing} 件は、入力の発行年・頁・共著者が取得した書誌と違います(原稿側の誤記の可能性)')
        print(
            f'\n--- 照合済み: {verified}/{len(lines)} '
            f'(候補・要確認: {candidates} / 該当なし・エラー: {len(lines) - verified - candidates}) ---'
        )

    if args.strict and verified != len(lines):
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='PubMed/Crossref/J-STAGE 公式APIによる参考文献検証・整形ツール')
    sub = p.add_subparsers(dest='command', required=True)

    styles = ['jp-vancouver', 'vancouver', 'ama', 'apa', 'detailed', 'ris', 'bibtex']
    limits = ['1', '2', '3', '6', 'all', 'ama']

    sp = sub.add_parser('lookup', help='単一文献の照合・整形')
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument('--pmid', help='PubMed ID (例: 33301246)')
    g.add_argument('--doi', help='DOI (例: 10.1056/NEJMoa2035389)')
    g.add_argument('--pubmed-query', help='PubMed 検索クエリ')
    g.add_argument('--jstage-query', help='J-STAGE タイトル/キーワード検索')
    sp.add_argument('--style', choices=styles, default='vancouver')
    sp.add_argument('--max-authors', choices=limits, default='6')
    sp.add_argument('--json', action='store_true')
    sp.add_argument('--strict', action='store_true', help='未確認時に終了コード1を返す')
    sp.set_defaults(func=cmd_lookup)

    sp = sub.add_parser('batch', help='テキストファイル(1行1件: PMID/DOI/標題/引用文字列。行内の PMID・DOI を優先)の一括照合・整形')
    sp.add_argument('input', help='入力テキストファイルパス')
    sp.add_argument('--style', choices=styles, default='jp-vancouver')
    sp.add_argument('--max-authors', choices=limits, default='3')
    sp.add_argument('--json', action='store_true')
    sp.add_argument('--strict', action='store_true', help='1件でも未確認があれば終了コード1を返す')
    sp.set_defaults(func=cmd_batch)

    return p


def read_text_auto(path: str) -> str:
    """UTF-8(BOM可)を優先し、だめなら Shift_JIS(cp932) として読む。"""
    data = Path(path).read_bytes()
    for enc in ('utf-8-sig', 'cp932'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def force_utf8_stdio():
    """Windows でパイプ/リダイレクト時に cp932 で落ちる・文字化けするのを防ぐ(PYTHONIOENCODING 指定時は尊重)。"""
    if os.environ.get('PYTHONIOENCODING'):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv=None):
    force_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
