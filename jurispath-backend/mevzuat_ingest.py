"""
Resmi kaynaktan (mevzuat.gov.tr) kanun metinlerini madde madde çeker.

Kullanım:
  python mevzuat_ingest.py --dry-run --only 6502      # yalnız yerel JSON, DB yok
  python mevzuat_ingest.py                             # tüm kanunlar -> Supabase
  python mevzuat_ingest.py --only 6098 4857 --refresh  # cache'i yok sayıp yeniden çek

Notlar:
- İstekler arasında bekler (--delay), ham HTML'i .mevzuat_cache/ altında saklar.
- 403/429 veya beklenmeyen içerikte durur; CAPTCHA/engel aşmaya çalışmaz.
- DB'ye yalnız content_hash'i değişen ya da yeni maddeler yazılır.
- Yazma için yalnız SUPABASE_SERVICE_ROLE_KEY kullanılır (yerel .env).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import httpx

BASE = "https://www.mevzuat.gov.tr"
PAGE_URL = BASE + "/mevzuat?MevzuatNo={no}&MevzuatTur=1&MevzuatTertip={tertip}"
TEXT_URL = BASE + "/anasayfa/MevzuatFihristDetayIframe?MevzuatTur=1&MevzuatNo={no}&MevzuatTertip={tertip}"
USER_AGENT = "JurisPathAi-mevzuat-ingest/1.0"
TABLE = "mevzuat_maddeleri"

HERE = Path(__file__).resolve().parent
CACHE_DIR = HERE / ".mevzuat_cache"
OUT_DIR = HERE / "mevzuat_out"

# kanun_no -> (kanun_adi, tertip, yalnız bu maddeler [None = hepsi])
KANUNLAR: dict[str, tuple[str, int, set[str] | None]] = {
    "6098": ("Türk Borçlar Kanunu", 5, None),
    "4857": ("İş Kanunu", 5, None),
    "1475": ("İş Kanunu (1475)", 5, {"14"}),  # yalnız yürürlükteki m.14
    "4721": ("Türk Medeni Kanunu", 5, None),
    "6502": ("Tüketicinin Korunması Hakkında Kanun", 5, None),
    "2918": ("Karayolları Trafik Kanunu", 5, None),
    "5326": ("Kabahatler Kanunu", 5, None),
    "5237": ("Türk Ceza Kanunu", 5, None),
    "6284": ("Ailenin Korunması ve Kadına Karşı Şiddetin Önlenmesine Dair Kanun", 5, None),
    "7036": ("İş Mahkemeleri Kanunu", 5, None),
    "6325": ("Hukuk Uyuşmazlıklarında Arabuluculuk Kanunu", 5, None),
}

# ---------------------------------------------------------------- HTML -> paragraflar


@dataclass
class Para:
    text: str = ""
    bold_mask: list[bool] = field(default_factory=list)
    center: bool = False
    in_table: bool = False
    footnote_refs: list[str] = field(default_factory=list)

    def add(self, s: str, bold: bool) -> None:
        self.text += s
        self.bold_mask.extend([bold] * len(s))


class WordHtmlParser(HTMLParser):
    """Word'den dışa aktarılmış mevzuat HTML'ini paragraf + dipnot listesine çevirir."""

    BLOCK = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "div"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paras: list[Para] = []
        self.footnotes: dict[str, str] = {}
        self._cur: Para | None = None
        self._bold = 0
        self._skip = 0  # script/style/dipnot referans işaretleri
        self._table = 0
        self._fn_id: str | None = None
        self._fn_div_depth = 0
        self._div_depth = 0
        self._fn_buf: list[str] = []

    # -- yardımcılar
    def _start_para(self, attrs: dict) -> None:
        self._end_para()
        style = (attrs.get("style") or "").replace(" ", "").lower()
        center = attrs.get("align", "").lower() == "center" or "text-align:center" in style
        self._cur = Para(center=center, in_table=self._table > 0)

    def _end_para(self) -> None:
        if self._cur is not None:
            if self._fn_id is None:
                self.paras.append(self._cur)
            self._cur = None

    # -- HTMLParser
    def handle_starttag(self, tag, attrs_list):
        attrs = {k: (v or "") for k, v in attrs_list}
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag == "div":
            self._div_depth += 1
            m = re.fullmatch(r"ftn(\d+)", attrs.get("id", ""))
            if m:
                self._end_para()
                self._fn_id = m.group(1)
                self._fn_div_depth = self._div_depth
                self._fn_buf = []
        if tag == "table":
            self._table += 1
        if tag in ("b", "strong"):
            self._bold += 1
        if tag == "a":
            href = attrs.get("href", "")
            m = re.fullmatch(r"#_ftn(\d+)", href)
            if m and self._cur is not None and self._fn_id is None:
                self._cur.footnote_refs.append(m.group(1))
            if href.startswith("#_ftn"):
                self._skip += 1
                self._a_skip = True
                return
        if tag in self.BLOCK and tag != "div":
            self._start_para(attrs)
        if tag == "br" and self._cur is not None:
            self._cur.add("\n", False)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a" and getattr(self, "_a_skip", False):
            self._skip = max(0, self._skip - 1)
            self._a_skip = False
            return
        if tag in ("b", "strong"):
            self._bold = max(0, self._bold - 1)
        if tag in self.BLOCK and tag != "div":
            if self._fn_id is not None and self._cur is not None:
                self._fn_buf.append(self._cur.text)
                self._cur = None
            self._end_para()
        if tag == "table":
            self._table = max(0, self._table - 1)
        if tag == "div":
            if self._fn_id is not None and self._div_depth == self._fn_div_depth:
                if self._cur is not None:
                    self._fn_buf.append(self._cur.text)
                    self._cur = None
                self.footnotes[self._fn_id] = norm(" ".join(self._fn_buf))
                self._fn_id = None
            self._div_depth -= 1

    def handle_data(self, data):
        if self._skip:
            return
        data = re.sub(r"[\r\n]+", " ", data)  # HTML kaynağındaki satır kaydırması = boşluk
        if self._cur is None:
            if not data.strip():
                return
            self._cur = Para(in_table=self._table > 0)
        self._cur.add(data, self._bold > 0)

    def close(self):
        super().close()
        self._end_para()


def norm(s: str) -> str:
    s = s.replace(" ", " ").replace("\r", "")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    return s.strip()


# ---------------------------------------------------------------- paragraflar -> maddeler

HEADING_RE = re.compile(
    r"^(?P<kind>(?:EK|Ek|GEÇİCİ|Geçici|MÜKERRER|Mükerrer)\s+)?(?:MADDE|Madde)\s+"
    r"(?P<num>\d+)(?:\s*/\s*(?P<suf>[A-ZÇĞİÖŞÜ]))?\s*\.?\s*(?:[-–—]\s*|$|(?=\())"
)
# Tümüyle kanundan sonra gelen bölümler: bunlar görülünce madde aramayı bırak
END_MARKERS = re.compile(r"İŞLENEMEYEN|İşlenemeyen|YÜRÜRLÜĞE İLİŞKİN", re.UNICODE)
ANNOT_RE = re.compile(
    r"\((?:[^()]*?\s)?(?:Değişik|Ek|Mülga|İptal|Yeniden düzenleme)[^()]*?:\s*[^()]*\d{4}[^()]*\)"
)
WHOLE_MULGA_RE = re.compile(r"^\(\s*(?:[^()]*\s)?(?:Mülga|İptal)[^()]*\)\s*\.?$", re.S)

KIND_MAP = {"ek": "ek", "geçici": "gecici", "mükerrer": "mukerrer"}
KIND_LABEL = {"asil": "", "ek": "Ek ", "gecici": "Geçici ", "mukerrer": "Mükerrer "}


def tr_lower(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower()


def is_heading(p: Para) -> re.Match | None:
    t = norm(p.text)
    if p.center or p.in_table:
        return None
    m = HEADING_RE.match(t)
    if not m:
        return None
    # Başlığın "MADDE n" kısmı kalın olmalı (metin içi "Madde 5 uyarınca..." gibi atıfları dışlar)
    lead = len(p.text) - len(p.text.lstrip())
    mask = p.bold_mask[lead : lead + len(m.group(0).rstrip(" -–—"))]
    if not mask or sum(mask) < 0.8 * len(mask):
        return None
    return m


def all_bold(p: Para) -> bool:
    chars = [b for c, b in zip(p.text, p.bold_mask) if not c.isspace()]
    return bool(chars) and all(chars)


def parse_articles(html: str) -> tuple[list[dict], dict]:
    parser = WordHtmlParser()
    parser.feed(html)
    parser.close()
    paras = [p for p in parser.paras]
    footnotes = parser.footnotes

    heads: list[tuple[int, re.Match]] = []
    stop_at = len(paras)
    for i, p in enumerate(paras):
        if p.center and END_MARKERS.search(norm(p.text)) and heads:
            stop_at = i
            break
        m = is_heading(p)
        if m:
            heads.append((i, m))

    articles = []
    for k, (i, m) in enumerate(heads):
        nxt = heads[k + 1][0] if k + 1 < len(heads) else stop_at
        # madde başlığı: hemen öncesindeki kalın, ortalanmamış paragraf
        baslik = None
        j = i - 1
        while j >= 0 and not norm(paras[j].text):
            j -= 1
        if j >= 0 and all_bold(paras[j]) and not paras[j].center and not is_heading(paras[j]):
            prev_end = heads[k - 1][0] if k > 0 else -1
            if j > prev_end:
                baslik = norm(paras[j].text)

        body_paras: list[Para] = []
        first = Para(center=False)
        first.add(norm(paras[i].text)[m.end():], False)
        first.footnote_refs = list(paras[i].footnote_refs)
        body_paras.append(first)
        for p in paras[i + 1 : nxt]:
            if p.center and norm(p.text):
                break  # bölüm başlığı / ek tablo / kanun sonu
            body_paras.append(p)
        # sonraki maddenin başlığını bu maddeden at
        while len(body_paras) > 1 and (not norm(body_paras[-1].text) or (
            all_bold(body_paras[-1]) and not body_paras[-1].in_table
        )):
            body_paras.pop()

        metin = "\n".join(t for t in (norm(p.text) for p in body_paras) if t)
        refs = [r for p in body_paras for r in p.footnote_refs]
        notes = list(dict.fromkeys(a.group(0) for a in ANNOT_RE.finditer(metin)))
        notes += [f"[{r}] {footnotes[r]}" for r in refs if r in footnotes]

        kind = KIND_MAP.get(tr_lower((m.group("kind") or "").strip()), "asil")
        num = m.group("num") + (f"/{m.group('suf')}" if m.group("suf") else "")
        articles.append(
            {
                "madde_tur": kind,
                "madde_no": f"{KIND_LABEL[kind]}{num}",
                "_num": int(m.group("num")),
                "_suf": m.group("suf"),
                "madde_basligi": baslik,
                "metin": metin,
                "mulga": bool(WHOLE_MULGA_RE.match(metin)),
                "degisiklik_notu": "\n".join(notes) or None,
            }
        )
    info = {
        "paragraf": len(paras),
        "dipnot": len(footnotes),
        "kesilen_son_bolum": stop_at < len(paras),
    }
    return articles, info


# ---------------------------------------------------------------- indirme + cache


class Blocked(RuntimeError):
    pass


def fetch(no: str, tertip: int, client: httpx.Client, *, refresh: bool, max_age_h: float,
          offline: bool, delay: float, state: dict) -> tuple[str, str]:
    """(html, cekilme_tarihi_iso) döner. Cache'i tercih eder."""
    CACHE_DIR.mkdir(exist_ok=True)
    html_path = CACHE_DIR / f"{no}.html"
    meta_path = CACHE_DIR / f"{no}.json"
    if html_path.exists() and meta_path.exists() and not refresh:
        meta = json.loads(meta_path.read_text("utf-8"))
        age = datetime.now(timezone.utc) - datetime.fromisoformat(meta["fetched_at"])
        if offline or age < timedelta(hours=max_age_h):
            return html_path.read_text("utf-8"), meta["fetched_at"]
    if offline:
        raise RuntimeError(f"{no}: cache yok ve --offline verildi")

    url = TEXT_URL.format(no=no, tertip=tertip)
    wait = state.get("last", 0) + delay - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    for attempt in range(3):
        r = client.get(url)
        state["last"] = time.monotonic()
        if r.status_code in (403, 401):
            raise Blocked(f"{no}: HTTP {r.status_code}, erişim reddedildi; durduruluyor")
        if r.status_code == 429 or r.status_code >= 500:
            if attempt == 2:
                raise Blocked(f"{no}: HTTP {r.status_code} tekrarlandı; durduruluyor")
            ra = r.headers.get("Retry-After")
            time.sleep(float(ra) if ra and ra.isdigit() else delay * (4 ** (attempt + 1)))
            continue
        r.raise_for_status()
        break
    html = r.text
    if re.search(r"g-recaptcha|captcha", html, re.I) and not HEADING_RE.search(html):
        raise Blocked(f"{no}: CAPTCHA/engel sayfası döndü; durduruluyor")
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    html_path.write_text(html, "utf-8")
    meta_path.write_text(json.dumps({
        "url": url, "status": r.status_code, "fetched_at": fetched_at,
        "sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
    }, ensure_ascii=False, indent=1), "utf-8")
    return html, fetched_at


# ---------------------------------------------------------------- kayıt + rapor


def content_hash(rec: dict) -> str:
    keys = ("kanun_no", "kanun_adi", "madde_no", "madde_basligi", "metin", "mulga", "degisiklik_notu")
    payload = json.dumps({k: rec.get(k) for k in keys}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_records(no: str, html: str, fetched_at: str) -> tuple[list[dict], dict]:
    adi, tertip, only = KANUNLAR[no]
    arts, info = parse_articles(html)
    if not arts:
        raise RuntimeError(f"{no}: hiç madde bulunamadı (sayfa yapısı değişmiş olabilir)")

    seen: dict[str, int] = {}
    dups = []
    recs = []
    for sira, a in enumerate(arts, 1):
        mno = a["madde_no"]
        if mno in seen:
            seen[mno] += 1
            dups.append(mno)
            mno = f"{mno}#{seen[mno]}"
        else:
            seen[mno] = 1
        rec = {
            "kanun_no": no,
            "kanun_adi": adi,
            "madde_no": mno,
            "madde_tur": a["madde_tur"],
            "sira": sira,
            "madde_basligi": a["madde_basligi"],
            "metin": a["metin"],
            "mulga": a["mulga"],
            "degisiklik_notu": a["degisiklik_notu"],
            "kaynak_url": PAGE_URL.format(no=no, tertip=tertip),
            "cekilme_tarihi": fetched_at,
            "_num": a["_num"],
            "_suf": a["_suf"],
        }
        recs.append(rec)

    filtered_out = 0
    if only is not None:
        keep = [r for r in recs if r["madde_no"] in only]
        filtered_out = len(recs) - len(keep)
        missing = only - {r["madde_no"] for r in keep}
        if missing:
            raise RuntimeError(f"{no}: istenen madde(ler) bulunamadı: {sorted(missing)}")
        recs = keep

    # numara atlamaları (tür bazında, /A ekleri hariç)
    gaps = {}
    if only is None:
        for tur in ("asil", "ek", "gecici"):
            nums = sorted({r["_num"] for r in recs if r["madde_tur"] == tur})
            if nums:
                miss = sorted(set(range(1, nums[-1] + 1)) - set(nums))
                if miss:
                    gaps[tur] = miss
    for r in recs:
        r.pop("_num"), r.pop("_suf")
        r["content_hash"] = content_hash(r)

    report = {
        "kanun_no": no,
        "kanun_adi": adi,
        "madde": len(recs),
        "tur": {t: sum(r["madde_tur"] == t for r in recs) for t in ("asil", "ek", "gecici", "mukerrer")},
        "harfli": [r["madde_no"] for r in recs if "/" in r["madde_no"]],
        "mulga": sum(r["mulga"] for r in recs),
        "bos_metin": [r["madde_no"] for r in recs if not r["metin"].strip()],
        "baslıksiz": sum(1 for r in recs if not r["madde_basligi"]),
        "atlamalar": gaps,
        "tekrar_eden_no": dups,
        "filtre_disi": filtered_out,
        **info,
    }
    return recs, report


def supabase_client():
    from dotenv import load_dotenv
    from supabase import create_client

    load_dotenv(HERE / ".env")
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        sys.exit("SUPABASE_URL ve SUPABASE_SERVICE_ROLE_KEY yerel .env içinde olmalı (anon anahtarla yazılmaz).")
    return create_client(url, key)


def sync_to_db(sb, no: str, recs: list[dict]) -> dict:
    existing: dict[str, str] = {}
    start = 0
    while True:
        res = (sb.table(TABLE).select("madde_no,content_hash").eq("kanun_no", no)
               .range(start, start + 999).execute())
        for row in res.data:
            existing[row["madde_no"]] = row["content_hash"]
        if len(res.data) < 1000:
            break
        start += 1000

    changed = [r for r in recs if existing.get(r["madde_no"]) != r["content_hash"]]
    for i in range(0, len(changed), 200):
        sb.table(TABLE).upsert(changed[i : i + 200], on_conflict="kanun_no,madde_no").execute()
    gone = sorted(set(existing) - {r["madde_no"] for r in recs})
    return {
        "yeni": sum(1 for r in changed if r["madde_no"] not in existing),
        "guncellenen": sum(1 for r in changed if r["madde_no"] in existing),
        "degismeyen": len(recs) - len(changed),
        "kaynakta_artik_yok": gone,  # silinmez, yalnız raporlanır
    }


def print_report(rep: dict, db: dict | None) -> None:
    t = rep["tur"]
    tur = ", ".join(f"{k} {v}" for k, v in t.items() if v)
    line = f"{rep['kanun_no']:>5} {rep['kanun_adi'][:40]:<40} {rep['madde']:>5} madde ({tur}); mülga {rep['mulga']}"
    print(line)
    if rep["harfli"]:
        print(f"       harfli: {', '.join(rep['harfli'][:12])}{' …' if len(rep['harfli']) > 12 else ''}")
    for tur_, miss in rep["atlamalar"].items():
        s = ", ".join(map(str, miss[:15])) + (" …" if len(miss) > 15 else "")
        print(f"       atlama [{tur_}]: {s}")
    if rep["bos_metin"]:
        print(f"       BOŞ METİN: {', '.join(rep['bos_metin'][:15])}")
    if rep["tekrar_eden_no"]:
        print(f"       TEKRAR EDEN NO: {', '.join(rep['tekrar_eden_no'][:15])}")
    if db:
        print(f"       db: yeni {db['yeni']}, güncellenen {db['guncellenen']}, değişmeyen {db['degismeyen']}"
              + (f", kaynakta artık yok {len(db['kaynakta_artik_yok'])}" if db["kaynakta_artik_yok"] else ""))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="NO", help="yalnız bu kanun numaraları")
    ap.add_argument("--dry-run", action="store_true", help="DB'ye yazma; mevzuat_out/<no>.json üret")
    ap.add_argument("--refresh", action="store_true", help="cache yaşına bakmadan yeniden indir")
    ap.add_argument("--offline", action="store_true", help="yalnız cache'ten çalış")
    ap.add_argument("--max-age-hours", type=float, default=24.0, help="cache geçerlilik süresi (vars. 24)")
    ap.add_argument("--delay", type=float, default=3.0, help="istekler arası bekleme sn (vars. 3)")
    args = ap.parse_args()

    nos = args.only or list(KANUNLAR)
    bad = [n for n in nos if n not in KANUNLAR]
    if bad:
        sys.exit(f"Tanımsız kanun no: {bad}")

    sb = None if args.dry_run else supabase_client()
    state: dict = {}
    reports = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as client:
        for no in nos:
            _, tertip, _ = KANUNLAR[no]
            try:
                html, fetched_at = fetch(no, tertip, client, refresh=args.refresh,
                                         max_age_h=args.max_age_hours, offline=args.offline,
                                         delay=args.delay, state=state)
            except Blocked as e:
                print(f"DURDU: {e}")
                break
            recs, rep = build_records(no, html, fetched_at)
            db = None
            if args.dry_run:
                OUT_DIR.mkdir(exist_ok=True)
                (OUT_DIR / f"{no}.json").write_text(
                    json.dumps({"rapor": rep, "maddeler": recs}, ensure_ascii=False, indent=1), "utf-8")
            else:
                db = sync_to_db(sb, no, recs)
            print_report(rep, db)
            reports.append({**rep, "db": db})

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "rapor.json").write_text(json.dumps(reports, ensure_ascii=False, indent=1), "utf-8")
    print(f"Toplam {sum(r['madde'] for r in reports)} madde. Ayrıntı: {OUT_DIR / 'rapor.json'}")


if __name__ == "__main__":
    main()
