"""AI cevabındaki serbest metin madde atıflarını ("TBK 344", "m.123", "47/A maddesi") doğrular.

Bir atıf, o soru için getirilen maddelerde ya da mevzuat_maddeleri'nde yürürlükteki bir maddeyle
eşleşirse olduğu gibi kalır; eşleşmezse yanına "(doğrulanamadı)" yazılır. Atıf silinmez: silmek,
dayanaksız iddiayı uyarısız bırakır ve yanlış alarmda doğru bilgiyi yok eder.
Yalnız maddenin varlığı denetlenir; maddenin iddiayı gerçekten desteklediği denetlenmez.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Callable, Iterable

Madde = tuple[str, str]  # (kanun_no, madde_no)
NOT = "doğrulanamadı"

# Tabloda olmayan kanunlar da yer alır: kanunu tanıyıp atfı doğrulanamadı saymak için.
KISALTMALAR = {
    "TBK": "6098", "BK": "6098", "TMK": "4721", "MK": "4721", "TCK": "5237", "CMK": "5271", "HMK": "6100",
    "TTK": "6102", "İİK": "2004", "IIK": "2004", "TKHK": "6502", "KTK": "2918", "İK": "4857", "İşK": "4857",
    "HUAK": "6325", "İMK": "7036", "KVKK": "6698", "VUK": "213", "FSEK": "5846", "KMK": "634",
    "İYUK": "2577", "AATUHK": "6183", "AİHS": "AİHS",
}
# Küçük harfe çevrilmiş metinde aranır. "İş Kanunu" iki kanun olabilir (4857 ve 1475 m.14).
ADLAR = {
    r"(?:türk )?borçlar kanun": {"6098"},
    r"(?:türk )?medeni kanun": {"4721"},
    r"(?:türk )?ceza kanun": {"5237"},
    r"(?:türk )?ticaret kanun": {"6102"},
    r"ceza muhakemesi kanun": {"5271"},
    r"hukuk muhakemeleri kanun": {"6100"},
    r"icra (?:ve )?iflas kanun": {"2004"},
    r"iş mahkemeleri kanun": {"7036"},
    r"iş k(?:anun|\.)": {"4857", "1475"},
    r"tüketicinin korunması hakkında(?:ki)? kanun": {"6502"},
    r"tüketici(?:nin korunması|yi koruma)? kanun": {"6502"},
    r"(?:karayolları )?trafik kanun": {"2918"},
    r"kabahatler kanun": {"5326"},
    r"ailenin korunması ve kadına karşı şiddetin önlenmesine dair kanun": {"6284"},
    r"(?:hukuk uyuşmazlıklarında )?arabuluculuk kanun": {"6325"},
    r"anayasa(?!\s+mahkemesi)": {"2709"},
}


def tr_lower(s: str) -> str:
    """Uzunluğu koruyan Türkçe küçük harf (konumlar özgün metinle aynı kalır)."""
    return "".join({"İ": "i", "I": "ı"}.get(c) or (c.lower() if len(c.lower()) == 1 else c) for c in s)


# ---------------------------------------------------------------- kalıplar (küçük harfli metinde)

_AD = "|".join(f"(?P<a{i}>{p})" for i, p in enumerate(ADLAR))
KANUN_RE = re.compile(
    rf"(?<!\w)(?:(?P<no>\d{{3,5}})\s+sayılı(?:\s+(?:mülga|eski|yeni))?(?:\s+(?:{_AD})\w*)?"
    rf"|(?:{_AD.replace('?P<a', '?P<b')})\w*"
    r"|(?P<diger>\w+\s+(?:kanunu|yönetmeli[kğ]|tüzü[kğ]|tebli[ğ]|kararnamesi|insan hakları sözleşmesi)\w*))"
)
KISALTMA_RE = re.compile(rf"(?<!\w)(?:{'|'.join(sorted(KISALTMALAR, key=len, reverse=True))})(?!\w)")

_SIRA = r"(?:\.|\s?numaralı|\s?no['’]?lu|['’]?\s?[ıiuü]?nc[ıiuü](?!\w))"
_BIRIM = (r"(?:fıkra|bent|bend|cümle|gün|hafta|ay(?!\w)|aylık|ayda|yıl|saat|tl(?!\w)|lira|gram|gr(?!\w)|kg|"
          r"adet|tane|kişi|kez|defa|sayılı)")
_NUM = (r"(?<![\w/])(?<!\d\.)\d{1,4}(?:/?[a-zçğıöşü](?!\w))?(?!\w|\.\d)"
        rf"(?!\s*{_SIRA}?\s*{_BIRIM})")
_KUYRUK = r"(?:/\d+(?:-[a-zçğıöşü](?!\w))?|(?<=[a-zçğıöşü])-\d+)?"  # fıkra/bent: 125/1-a
_OGE = _NUM + _KUYRUK
_AYRAC = r"\s*(?:,|-|–|ve(?!\w)|ile(?!\w)|veya(?!\w)|ila(?!\w))\s*"
_TUR = r"(?:(?P<tur>ek\s+geçici|geçici|ek|mükerrer)\s+)?"
_EK = r"(?:['’]\w+)?"
# Listenin devamı yalnız atıf gibi sürüyorsa alınır ("m.5 ve 10 gün" değil)
_DEVAM = rf"(?:{_AYRAC}{_OGE}(?=\s*(?:[.,;:()\]'’–-]|$|ve(?!\w)|ile(?!\w)|veya|madde|uyar|gere|hük|kapsam|göre)))*"

ILERI_RE = re.compile(  # Madde 344 | m.47/A | md. 5 | Geçici Madde 1 | m. 11, 12 ve 13
    rf"(?<!\w)(?<!\d )(?:(?P<tur0>ek\s+geçici|geçici|ek|mükerrer)\s+)?(?:madde(?:ler)?(?!\w)|mad\.|md\.?(?!\w)|m\.)\s*"
    rf"(?:no\s*)?[:.]?\s*{_TUR}(?P<liste>{_OGE}{_DEVAM}){_EK}")
GERI_RE = re.compile(  # 344. maddesi | 315 ve 316'ncı maddeler | 47/A maddesi | Geçici 1. madde
    rf"(?<!\w){_TUR}(?P<liste>{_OGE}{_SIRA}?(?:{_AYRAC}{_OGE}{_SIRA}?)*)\s*(?P<madde>madde\w*){_EK}")
YALIN_RE = re.compile(  # kanun adından hemen sonra: TBK 344 | TBK'nın 344
    rf"{_EK}\s*(?:\([^()]{{1,12}}\)\s*)?,?\s*{_TUR}(?P<liste>{_OGE}{_DEVAM}){_EK}")
OGE_RE = re.compile(rf"(?P<num>{_NUM}){_KUYRUK}")
SOZLESME_RE = re.compile(r"(?<!hakları )(?:sözleşme|protokol|şartname)\w*(?:['’]\w+)?\s*$")
CUMLE_RE = re.compile(r"\n|(?<!\d)(?<!\b\w)(?<!\bmd)(?<!\bmad)[.!?]\s+(?=[A-ZÇĞİÖŞÜ\"“])")


# ---------------------------------------------------------------- atıfları bulma


@dataclass
class Atif:
    metin: str
    son: int
    maddeler: list[str]
    kanunlar: frozenset[str] | None  # None: cümlede kanun yok
    yedek: frozenset[str] | None = None  # aynı metinde daha önce geçen son kanun


def norm_madde(tur: str | None, num: str) -> str:
    m = re.fullmatch(r"(\d+)/?(\D?)", num)
    no = str(int(m.group(1))) + (f"/{m.group(2)}" if m.group(2) else "")
    return f"{' '.join(tur.split())} {no}" if tur else no


def kanun_gecisleri(metin: str, kucuk: str) -> list[tuple[int, int, frozenset[str]]]:
    out = []
    adlar = list(ADLAR.values())
    for m in KANUN_RE.finditer(kucuk):
        ad = next((adlar[int(k[1:])] for k, v in m.groupdict().items() if v and k[0] in "ab" and k[1:].isdigit()), None)
        no = m.group("no")
        if no:
            # Numara ile ad çelişiyorsa ("6098 sayılı Türk Medeni Kanunu") hiçbir kanunla eşleşmez
            kume = {no} if ad is None or no in ad else set()
        else:
            kume = ad or set()
        out.append((m.start(), m.end(), frozenset(kume)))
    for m in KISALTMA_RE.finditer(metin):
        out.append((m.start(), m.end(), frozenset({KISALTMALAR[m.group(0)]})))
    return sorted(out)


def atiflari_bul(metin: str) -> list[Atif]:
    kucuk = tr_lower(metin)
    kanunlar = kanun_gecisleri(metin, kucuk)
    dolu: list[tuple[int, int]] = []
    ham: list[tuple[int, int, str | None, str, frozenset[str] | None]] = []

    def ekle(m: re.Match, bas: int, kanun: frozenset[str] | None) -> None:
        if any(bas < b and a < m.end() for a, b in dolu):
            return
        tur = m.groupdict().get("tur0") or m.group("tur")
        dolu.append((bas, m.end()))
        if not SOZLESME_RE.search(kucuk[:bas]):  # "sözleşmenin 5. maddesi" kanun atfı değildir
            ham.append((bas, m.end(), tur, m.group("liste"), kanun))

    for m in ILERI_RE.finditer(kucuk):
        ekle(m, m.start(), None)
    for m in GERI_RE.finditer(kucuk):
        # "3 madde halinde" sayıdır; sıra eki, harf ya da "maddesi/maddeleri" gerekir
        if re.search(rf"{_SIRA}\s*$|[a-zçğıöşü]\s*$", m.group("liste")) or re.match(r"madde(?:si|leri)", m.group("madde")):
            ekle(m, m.start(), None)
    for _, son, kume in kanunlar:
        m = YALIN_RE.match(kucuk, son)
        if m:
            ekle(m, m.start("tur") if m.group("tur") else m.start("liste"), kume)

    sinirlar = [m.end() for m in CUMLE_RE.finditer(metin)]
    out = []
    for bas, son, tur, liste, kanun in sorted(ham, key=lambda h: h[0]):
        c = bisect_right(sinirlar, bas)
        cb = sinirlar[c - 1] if c else 0
        cs = sinirlar[c] if c < len(sinirlar) else len(metin)
        onceki = [k for a, b, k in kanunlar if b <= bas]
        if kanun is None:
            ayni = [k for a, b, k in kanunlar if cb <= a and b <= bas] or [k for a, _, k in kanunlar if son <= a < cs][:1]
            kanun = ayni[-1] if ayni else None
        out.append(Atif(metin[bas:son], son, [norm_madde(tur, m.group("num")) for m in OGE_RE.finditer(liste)],
                        kanun, onceki[-1] if onceki else None))
    return out


# ---------------------------------------------------------------- doğrulama


def metinler(veri) -> Iterable[str]:
    if isinstance(veri, str):
        yield veri
    elif isinstance(veri, list):
        for v in veri:
            yield from metinler(v)
    elif isinstance(veri, dict):
        for v in veri.values():
            yield from metinler(v)


def isle(veri, f: Callable[[str], str]):
    if isinstance(veri, str):
        return f(veri)
    if isinstance(veri, list):
        return [isle(v, f) for v in veri]
    if isinstance(veri, dict):
        return {k: isle(v, f) for k, v in veri.items()}
    return veri


def atiflari_dogrula(veri, getirilen: Iterable[Madde], db_ara: Callable[[set[Madde]], Iterable[Madde]]):
    """(işaretlenmiş veri, doğrulanamayan atıflar) döner. db_ara: verilen (kanun_no, madde_no) çiftlerinden
    yürürlükte olanları döndürür; madde_no küçük harfle verilir."""
    def katla(ciftler):
        return {(k, tr_lower(m)) for k, m in ciftler}

    var = katla(getirilen)
    getirilen_no = {m for _, m in var}
    atiflar = {t: atiflari_bul(t) for t in set(metinler(veri))}
    sorulacak = {(k, m) for liste in atiflar.values() for a in liste for m in a.maddeler
                 for k in (a.kanunlar if a.kanunlar is not None else a.yedek or ())} - var
    if sorulacak:
        var |= katla(db_ara(sorulacak))

    def gecerli(a: Atif, m: str) -> bool:
        if a.kanunlar is not None:
            return any((k, m) in var for k in a.kanunlar)
        # Cümlede kanun yoksa: getirilen maddelerden biri ya da metinde son anılan kanunun maddesi
        return m in getirilen_no or any((k, m) in var for k in a.yedek or ())

    sorunlu: list[str] = []

    def isaretle(t: str) -> str:
        for a in reversed(atiflar[t]):
            kotu = [m for m in a.maddeler if not gecerli(a, m)]
            if kotu:
                sorunlu.append(a.metin if a.kanunlar is None else f"{'/'.join(sorted(a.kanunlar)) or '?'}: {a.metin}")
                hangi = "" if len(kotu) == len(a.maddeler) else f"m.{', '.join(kotu)} "
                t = f"{t[:a.son]} ({hangi}{NOT}){t[a.son:]}"
        return t

    return isle(veri, isaretle), sorunlu
