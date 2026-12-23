"""eval/sorular.jsonl üzerinde arama katmanının recall@5 ve hit@5 değerini ölçer.
LLM çağırmaz; main.py içindeki arama fonksiyonunu doğrudan kullanır. hibrit modu soru başına bir
embedding çağrısı yapar ve hata olursa tam metne düşmez, durur (sonuçlar karışmasın diye).

Kullanım (jurispath-backend klasöründen):
  venv\\Scripts\\python.exe ..\\eval\\recall_at_5.py --mod metin --etiket metin
  venv\\Scripts\\python.exe ..\\eval\\recall_at_5.py --mod hibrit --etiket hibrit --once metin
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "jurispath-backend"
sys.path.insert(0, str(BACKEND))

# Eski kanun_maddeleri tablosunda kanun_no yok; adla eşlenir.
ESKI_AD_TO_NO = {
    "Türk Borçlar Kanunu": "6098",
    "Türk Medeni Kanunu": "4721",
    "Türk Ceza Kanunu": "5237",
    "İş Kanunu": "4857",
}


def key_of(item: dict) -> tuple[str, str] | None:
    no = item.get("kanun_no") or ESKI_AD_TO_NO.get(item.get("kanun_adi", ""))
    if not no:
        return None
    madde = re.sub(r"^(madde)\s*", "", str(item.get("madde_no", "")).strip(), flags=re.I)
    return no, madde


def karsilastir(once: list[dict], sonra: list[dict], ad1: str, ad2: str) -> None:
    """Kategori bazında recall@5 / hit@5 önce-sonra tablosu; iki sonuç aynı soruları içermeli."""
    if {r["id"] for r in once} != {r["id"] for r in sonra}:
        sys.exit("Karşılaştırılamaz: iki sonuç farklı soru kümelerinden.")
    print(f"\n| Kategori | Soru | recall@5 {ad1} | recall@5 {ad2} | hit@5 {ad1} | hit@5 {ad2} |\n|---|---|---|---|---|---|")
    for cat in [*dict.fromkeys(r["kategori"] for r in sonra), None]:
        a, b = ([r for r in rs if cat in (None, r["kategori"])] for rs in (once, sonra))
        o = [sum(r[k] for r in rs) / len(rs) for k in ("recall", "hit") for rs in (a, b)]
        print(f"| {cat or 'Toplam'} | {len(b)} | " + " | ".join(f"{x:.2f}" for x in o) + " |")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--etiket", required=True, help="sonuç dosyası adı: eval/sonuc_<etiket>.json")
    ap.add_argument("--mod", choices=("metin", "hibrit"), default="hibrit")
    ap.add_argument("--once", metavar="ETIKET", help="karşılaştırılacak önceki sonuç: eval/sonuc_<ETIKET>.json")
    ap.add_argument("--sorular", default=str(HERE / "sorular.jsonl"))
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    import main as backend  # noqa: E402  (.env'i backend klasöründen okur)

    ara = {"metin": backend.search_text, "hibrit": backend.search_hybrid}[args.mod]
    sorular = [json.loads(l) for l in open(args.sorular, encoding="utf-8") if l.strip()]
    rows, by_cat = [], defaultdict(list)
    t0 = time.time()
    for q in sorular:
        got = [key_of(it) for it in ara(q["soru"])[:5]]
        exp = [(b["kanun_no"], b["madde_no"]) for b in q["beklenen"]]
        found = [e for e in exp if e in got]
        rec = len(found) / len(exp)
        rows.append({"id": q["id"], "kategori": q["kategori"], "emin": q["emin"],
                     "recall": rec, "hit": bool(found), "bulunan": got})
        by_cat[q["kategori"]].append(rows[-1])

    def agg(rs):
        return (sum(r["recall"] for r in rs) / len(rs), sum(r["hit"] for r in rs) / len(rs))

    r_all, h_all = agg(rows)
    emin = [r for r in rows if r["emin"]]
    r_emin, _ = agg(emin)
    print(f"[{args.etiket}] {len(rows)} soru, {time.time() - t0:.0f} sn")
    print(f"  recall@5 {r_all:.2f} | hit@5 {h_all:.2f} | yalnız emin olunan {len(emin)} soru: recall@5 {r_emin:.2f}")
    for cat, rs in by_cat.items():
        r, h = agg(rs)
        print(f"  {cat:<9} recall@5 {r:.2f}  hit@5 {h:.2f}")
    out = HERE / f"sonuc_{args.etiket}.json"
    out.write_text(json.dumps({"recall@5": r_all, "hit@5": h_all, "sorular": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    if args.once:
        once = json.loads((HERE / f"sonuc_{args.once}.json").read_text(encoding="utf-8"))
        karsilastir(once["sorular"], rows, args.once, args.etiket)


if __name__ == "__main__":
    main()
