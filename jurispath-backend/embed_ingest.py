"""
Yürürlükteki mevzuat maddelerini parçalar, OpenAI ile embedler ve mevzuat_parcalar tablosuna yazar.

Kullanım:
  python embed_ingest.py --dry-run   # parça, token ve tahmini maliyet; OpenAI çağrılmaz, DB'ye yazılmaz
  python embed_ingest.py             # yalnız yeni/değişen parçaları embedler ve yazar

Notlar:
- Önce supabase/mevzuat_embedding.sql çalışmış olmalı.
- 2000 karakteri aşan maddeler fıkra sınırlarından bölünür, diğerleri tek parçadır.
- OPENAI_API_KEY yalnız bu klasördeki .env'den okunur ve hiçbir yere yazdırılmaz.
- Her batch hemen yazılır; yarıda kesilirse yeniden çalıştırmak kaldığı yerden devam eder.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys

from mevzuat_ingest import HERE, TABLE, supabase_client

MODEL = "text-embedding-3-large"
DIMENSIONS = 1024
USD_PER_M_TOKEN = 0.13
PARCA_TABLE = "mevzuat_parcalar"
MAX_CHARS = 2000
BATCH_SIZE = 100  # en çok ~2000 karakterlik 100 parça: istek başına token sınırının çok altında
FIKRA_RE = re.compile(r"^\(\d+\)")


# ---------------------------------------------------------------- parçalama


def pack(units: list[str], sep: str) -> list[str]:
    """Ardışık birimleri MAX_CHARS'ı aşmadan birleştirir."""
    out: list[str] = []
    for u in units:
        if out and len(out[-1]) + len(sep) + len(u) <= MAX_CHARS:
            out[-1] += sep + u
        else:
            out.append(u)
    return out


def split_madde(metin: str) -> list[str]:
    if len(metin) <= MAX_CHARS:
        return [metin]
    lines = metin.split("\n")
    # Fıkra: "(1)" ile başlayan satır ve ardındaki bentler. Numarasız kanunlarda (ör. İİK) her satır.
    if any(FIKRA_RE.match(l) for l in lines):
        fikralar: list[str] = []
        for l in lines:
            if fikralar and not FIKRA_RE.match(l):
                fikralar[-1] += "\n" + l
            else:
                fikralar.append(l)
    else:
        fikralar = lines
    units: list[str] = []
    for f in fikralar:
        if len(f) <= MAX_CHARS:
            units.append(f)
            continue
        # Tek başına sığmayan fıkra: önce satır (bent), o da sığmazsa cümle sınırından
        parts: list[str] = []
        for l in f.split("\n"):
            parts += [l] if len(l) <= MAX_CHARS else pack(re.split(r"(?<=[.;]) ", l), " ")
        units += pack(parts, "\n")
    return pack(units, "\n")


def build_parcalar(madde: dict) -> list[dict]:
    """Embed edilen metnin başına kanun adı, madde no ve başlık eklenir; tabloya yalnız parça yazılır."""
    baslik = f"{madde['kanun_adi']} madde {madde['madde_no']}"
    if madde["madde_basligi"]:
        baslik += f" - {madde['madde_basligi']}"
    out = []
    for no, metin in enumerate(split_madde(madde["metin"]), 1):
        girdi = f"{baslik}\n{metin}"
        h = hashlib.sha256(f"{MODEL}|{DIMENSIONS}|{girdi}".encode("utf-8")).hexdigest()
        out.append({"madde_id": madde["id"], "parca_no": no, "metin": metin, "content_hash": h, "_girdi": girdi})
    return out


# ---------------------------------------------------------------- DB


def fetch_all(query) -> list[dict]:
    rows: list[dict] = []
    while True:
        page = query().range(len(rows), len(rows) + 999).execute().data
        rows += page
        if len(page) < 1000:
            return rows


def fetch_existing(sb, *, table_optional: bool) -> dict[tuple[int, int], str]:
    from postgrest.exceptions import APIError

    try:
        rows = fetch_all(lambda: sb.table(PARCA_TABLE).select("madde_id,parca_no,content_hash")
                         .order("madde_id").order("parca_no"))
    except APIError as e:
        if e.code != "PGRST205":  # tablo yok
            raise
        if table_optional:
            print(f"Not: {PARCA_TABLE} tablosu henüz yok; tüm parçalar yeni sayıldı.")
            return {}
        sys.exit(f"{PARCA_TABLE} tablosu yok: önce supabase/mevzuat_embedding.sql çalıştırılmalı.")
    return {(r["madde_id"], r["parca_no"]): r["content_hash"] for r in rows}


# ---------------------------------------------------------------- token + embedding


def count_tokens(texts: list[str]) -> tuple[int, str]:
    try:
        import tiktoken
    except ImportError:
        return round(sum(map(len, texts)) / 2.2), "kaba tahmin, 2,2 karakter/token; tiktoken kurulu değil"
    enc = tiktoken.get_encoding("cl100k_base")
    return sum(len(t) for t in enc.encode_ordinary_batch(texts)), "tiktoken ile sayıldı"


def openai_client():
    from dotenv import dotenv_values
    from openai import OpenAI

    key = dotenv_values(HERE / ".env").get("OPENAI_API_KEY")
    if not key:
        sys.exit("OPENAI_API_KEY bu klasördeki .env içinde olmalı.")
    return OpenAI(api_key=key, timeout=60, max_retries=5)


def embed_and_write(sb, parcalar: list[dict]) -> int:
    from openai import OpenAIError

    client = openai_client()
    tokens = 0
    for i in range(0, len(parcalar), BATCH_SIZE):
        batch = parcalar[i : i + BATCH_SIZE]
        try:
            res = client.embeddings.create(model=MODEL, dimensions=DIMENSIONS, input=[p["_girdi"] for p in batch])
        except OpenAIError as e:
            # Hata metni anahtarın bir kısmını içerebilir; yalnız türü ve durum kodu yazılır.
            sys.exit(f"OpenAI hatası: {type(e).__name__} {getattr(e, 'status_code', '')}. "
                     f"{i} parça yazıldı; yeniden çalıştırınca devam eder.")
        if len(res.data) != len(batch):
            sys.exit(f"OpenAI {len(batch)} yerine {len(res.data)} embedding döndürdü; durduruldu.")
        tokens += res.usage.total_tokens
        rows = [{**{k: v for k, v in p.items() if k != "_girdi"}, "embedding": d.embedding}
                for p, d in zip(batch, sorted(res.data, key=lambda d: d.index))]
        sb.table(PARCA_TABLE).upsert(rows, on_conflict="madde_id,parca_no").execute()
        if (i // BATCH_SIZE) % 10 == 9:
            print(f"  {i + len(batch)}/{len(parcalar)}")
    return tokens


def delete_stale(sb, stale: list[tuple[int, int]]) -> None:
    by_no: dict[int, list[int]] = {}
    for madde_id, no in stale:
        by_no.setdefault(no, []).append(madde_id)
    for no, ids in by_no.items():
        for i in range(0, len(ids), 200):
            sb.table(PARCA_TABLE).delete().eq("parca_no", no).in_("madde_id", ids[i : i + 200]).execute()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="OpenAI'yi çağırma, DB'ye yazma; yalnız rapor")
    args = ap.parse_args()

    sb = supabase_client()
    maddeler = fetch_all(lambda: sb.table(TABLE).select("id,kanun_adi,madde_no,madde_basligi,metin")
                         .eq("mulga", False).order("id"))
    parcalar = [p for m in maddeler for p in build_parcalar(m)]
    existing = fetch_existing(sb, table_optional=args.dry_run)

    todo = [p for p in parcalar if existing.get((p["madde_id"], p["parca_no"])) != p["content_hash"]]
    # Mülga olan ya da artık daha az parçaya bölünen maddelerin fazlalıkları
    stale = sorted(set(existing) - {(p["madde_id"], p["parca_no"]) for p in parcalar})
    tokens, how = count_tokens([p["_girdi"] for p in todo])
    bolunen = sum(p["parca_no"] == 2 for p in parcalar)
    print(f"Yürürlükte {len(maddeler)} madde -> {len(parcalar)} parça ({bolunen} madde bölündü, "
          f"en uzun parça {max((len(p['metin']) for p in parcalar), default=0)} karakter)")
    print(f"Embedlenecek {len(todo)}, değişmeyen {len(parcalar) - len(todo)}, silinecek {len(stale)}")
    print(f"Token {tokens:,} ({how}); tahmini maliyet ${tokens / 1e6 * USD_PER_M_TOKEN:.2f} "
          f"({MODEL}, ${USD_PER_M_TOKEN}/1M token)")
    if args.dry_run:
        return

    used = embed_and_write(sb, todo) if todo else 0
    delete_stale(sb, stale)
    print(f"Yazıldı: {len(todo)} parça, silindi: {len(stale)}; kullanılan token {used:,} "
          f"(${used / 1e6 * USD_PER_M_TOKEN:.2f})")


if __name__ == "__main__":
    main()
