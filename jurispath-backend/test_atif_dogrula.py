"""Atıf doğrulama testi. Ağ gerekmez; ATIF_DB=1 ile aynı örnekler gerçek mevzuat_maddeleri'nde denenir.

  venv\\Scripts\\python.exe -m unittest test_atif_dogrula
"""
import os
import unittest

from atif_dogrula import atiflari_dogrula

# Yürürlükteki maddeler (gerçek tabloyla aynı). HMK 107 ve TTK 341 mülga olduğu için yok.
YURURLUKTE = {("6098", "344"), ("6098", "315"), ("6098", "316"), ("6098", "347"), ("6502", "47/a"),
              ("5237", "123/a"), ("5237", "125"), ("2004", "68/a"), ("1475", "14"), ("6102", "geçici 1"),
              ("4721", "166")}
GETIRILEN = [("6098", "344"), ("6098", "347")]
N = " (doğrulanamadı)"

ORNEKLER = [
    ("var olan, kısaltma", "TBK 344 uyarınca artış sınırlıdır.", "TBK 344 uyarınca artış sınırlıdır."),
    ("olmayan madde", "TBK m.999'a göre dava açın.", f"TBK m.999'a{N} göre dava açın."),
    ("mülga", "HMK'nın 107. maddesi uygulanır.", f"HMK'nın 107. maddesi{N} uygulanır."),
    ("harfli, var", "6502 sayılı Kanun'un 47/A maddesi ve İİK m. 68/a geçerlidir.",
     "6502 sayılı Kanun'un 47/A maddesi ve İİK m. 68/a geçerlidir."),
    ("harfli, yok", "Türk Borçlar Kanunu Madde 344/A'ya dayanın.", f"Türk Borçlar Kanunu Madde 344/A'ya{N} dayanın."),
    ("kanunsuz atıf", "Madde 347 süreyi, Madde 888 cezayı düzenler.", f"Madde 347 süreyi, Madde 888{N} cezayı düzenler."),
    ("liste, biri yok", "TBK'nın 315, 316 ve 901. maddeleri ilgilidir.",
     "TBK'nın 315, 316 ve 901. maddeleri (m.901 doğrulanamadı) ilgilidir."),
    ("fıkra/bent, geçici, 1475", "TCK 125/1-a, TTK Geçici Madde 1 ve 1475 sayılı İş Kanunu'nun 14'üncü maddesi.",
     "TCK 125/1-a, TTK Geçici Madde 1 ve 1475 sayılı İş Kanunu'nun 14'üncü maddesi."),
    ("tabloda olmayan kanun, çelişen ad", "5510 sayılı Kanun m.4 ve 6098 sayılı Türk Medeni Kanunu m.166.",
     f"5510 sayılı Kanun m.4{N} ve 6098 sayılı Türk Medeni Kanunu m.166{N}."),
    ("atıf olmayanlar", "Sözleşmenin 5. maddesi, 3 madde halinde; TBK 344 ve 10 gün içinde, 125 m. 3 oda, uyuşturucu madde 5 gram.",
     "Sözleşmenin 5. maddesi, 3 madde halinde; TBK 344 ve 10 gün içinde, 125 m. 3 oda, uyuşturucu madde 5 gram."),
]


def sahte_db(ciftler):
    return ciftler & YURURLUKTE


class AtifTesti(unittest.TestCase):
    def setUp(self):
        self.db = sahte_db
        if os.getenv("ATIF_DB"):
            import main
            self.db = main.find_active_articles

    def test_ornekler(self):
        for ad, girdi, beklenen in ORNEKLER:
            with self.subTest(ad):
                cikti, sorunlu = atiflari_dogrula(girdi, GETIRILEN, self.db)
                self.assertEqual(cikti, beklenen)
                self.assertEqual(bool(sorunlu), "doğrulanamadı" in beklenen)

    def test_ic_ice_alanlar(self):
        veri = {"steps": [{"stepNum": 1, "title": "Başvuru", "desc": "TMK 5000 uyarınca"}], "rights": ["TMK 166"]}
        cikti, sorunlu = atiflari_dogrula(veri, GETIRILEN, self.db)
        self.assertEqual(cikti["steps"][0], {"stepNum": 1, "title": "Başvuru", "desc": f"TMK 5000{N} uyarınca"})
        self.assertEqual(cikti["rights"], ["TMK 166"])
        self.assertEqual(len(sorunlu), 1)


if __name__ == "__main__":
    unittest.main()
