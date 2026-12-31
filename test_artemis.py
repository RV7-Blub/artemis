import threading
import time
import unittest
from unittest import mock

import artemis as a

GH = next(s for s in a.SITUS if s.nama == "GitHub")
TG = next(s for s in a.SITUS if s.nama == "Telegram")


def jawab(status, isi="", url="https://x.test/u"):
    return mock.patch.object(a, "ambil", return_value=(status, isi, url))


class Periksa(unittest.TestCase):
    def test_status(self):
        for status, isi, harap in ((200, '{"name":"A"}', a.ADA), (404, "", a.TIDAK),
                                   (429, "", a.RAGU), (403, "", a.RAGU), (500, "", a.RAGU),
                                   (200, "bukan json", a.RAGU), (200, "[]", a.RAGU)):
            with self.subTest(status=status, isi=isi), jawab(status, isi):
                self.assertEqual(a.periksa(GH, "u").status, harap)

    def test_login_bukan_ketemu(self):
        with jawab(200, "{}", "https://x.test/users/sign_in"):
            self.assertEqual(a.periksa(GH, "u").status, a.RAGU)

    def test_telegram(self):
        t = '<meta property="og:title" content="%s">'
        with jawab(200, t % "Telegram: Contact @u"):
            self.assertEqual(a.periksa(TG, "u").status, a.TIDAK)
        with jawab(200, t % "Budi"):
            r = a.periksa(TG, "u")
            self.assertEqual((r.status, r.rincian["nama"]), (a.ADA, "Budi"))
        with jawab(200, "captcha"):
            self.assertEqual(a.periksa(TG, "u").status, a.RAGU)

    def test_situs_mati(self):
        with mock.patch.object(a, "ambil", side_effect=a.Galat("mati")):
            self.assertEqual(a.periksa(GH, "u").catatan, "mati")


    def test_saweria(self):
        s = next(s for s in a.SITUS if s.nama == "Saweria")
        t = ('<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":'
             '{"data":{"username":"u"},"error":%s}}}</script>')
        for err, harap in (('{"json":{"message":"User does not exist"}}', a.TIDAK),
                           ('{"json":{"message":"NOT_ACTIVATED"}}', a.ADA),
                           ('{"json":{"message":"RUSAK"}}', a.RAGU), ("null", a.ADA)):
            with self.subTest(err=err), jawab(200, t % err):
                self.assertEqual(a.periksa(s, "u").status, harap)

    def test_nol_tetap_tampil(self):
        self.assertEqual(a.pilih({"p": 0, "q": None}, p="p", q="q"), {"p": "0"})


    def test_luas(self):
        s = {"name": "Z", "cat": "social", "uri_check": "https://z.test/{account}", "e_code": 200,
             "e_string": "profil", "m_code": 302, "m_string": ""}
        for status, isi, harap in ((200, "profil", a.ADA), (200, "captcha", a.RAGU),
                                   (302, "", a.TIDAK), (403, "", a.RAGU)):
            with self.subTest(status=status), jawab(status, isi):
                self.assertEqual(a.periksa_luas(s, "u").status, harap)

    def test_kalibrasi_membuang_yang_asal_jawab(self):
        import json, tempfile, pathlib
        b = {"e_code": 200, "e_string": "ada", "m_code": 404, "m_string": "", "known": ["kenal"]}
        situs = [{**b, "name": f"s{i}", "cat": "social", "uri_check": f"https://s{i}.test/{{account}}"}
                 for i in range(60)]
        situs += [{**b, "name": "bohong", "cat": "social", "uri_check": "https://bohong.test/{account}"},
                  {**b, "name": "rahasia", "cat": "dating", "uri_check": "https://r.test/{account}"}]

        def ambil(url, *x, **k):
            if url == a.SUMBER_LUAS:
                return 200, json.dumps({"sites": situs}), url
            return (200, "ada", url) if "bohong" in url or "kenal" in url else (404, "", url)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(a, "ambil", ambil), \
                mock.patch.object(a, "FILE_LUAS", pathlib.Path(d) / "situs.json"):
            self.assertEqual(a.kalibrasi(), (60, 61))
            self.assertNotIn("bohong", [s["name"] for s in a.baca_luas()])

    def test_tautan_pemilik(self):
        t = [a.Temuan("Linktree", "", a.ADA, "https://linktr.ee/budi", tautan=[
            "https://www.instagram.com/budi.asli/", "https://linktr.ee/budi",
            "https://x.com/budi"])]
        k = a.akun_terkait(t)
        self.assertEqual(len(k), 2)
        self.assertEqual(a.username_lain("budi", k), ["budi.asli"])

    def test_nomor_tidak_dikumpulkan(self):
        for x in ("https://wa.me/62812", "https://api.whatsapp.com/send?phone=62"):
            self.assertTrue(a.KONTAK.search(x))
        self.assertFalse(a.KONTAK.search("https://www.instagram.com/wa.me"))

    def test_tebakan_harus_cocok_nama(self):
        s = next(s for s in a.SITUS if s.nama == "TikTok")
        for n, harap in (("Budi Santoso", 1), ("budisantoso", 0), ("Budi Lain", 0)):
            with self.subTest(n=n), jawab(200, '{"author_name":"%s"}' % n):
                self.assertEqual(len(a.cari_tebakan("Budi Santoso", s, "budisantoso")(1)), harap)


class Teks(unittest.TestCase):
    def test_kode_terminal_dibuang(self):
        self.assertNotIn("\x1b", a.teks("a\x1b[31mb&#27;[2J"))
        self.assertNotIn("\x1b", a.tautan("https://a.b/\x1b[2J"))
        self.assertEqual(a.tautan("javascript:alert(1)"), "")

    def test_cocok(self):
        self.assertTrue(a.cocok("Budi Santoso", "Santoso, Budi"))
        self.assertTrue(a.cocok("Budi Santoso", "profil", "https://x.com/budisantoso"))
        self.assertFalse(a.cocok("Budi Santoso", "Budiman Santoso"))
        self.assertFalse(a.cocok("Budi Santoso", "Budi"))

    def test_username(self):
        for u in ("budi", "@budi_1", "a.b-c", "_x_", "a"):
            a.bersih_user(u)
        for u in ("", "a b", "../x", "a/b", "a?b", "a\n", "é", "x" * 41, "a."):
            if u == "a\n":
                self.assertEqual(a.bersih_user(u), "a")
                continue
            with self.subTest(u=u), self.assertRaises(a.Galat):
                a.bersih_user(u)

    def test_kunci(self):
        self.assertEqual(a.kunci("https://www.instagram.com/Budi/?hl=id"),
                         a.kunci("https://instagram.com/budi"))
        self.assertNotEqual(a.kunci("https://instagram.com/budi/reel/1"),
                            a.kunci("https://instagram.com/budi"))
        self.assertEqual(a.sosmed("https://notx.com/a"), "")


class Buru(unittest.TestCase):
    def test_terindeks_harus_persis(self):
        def bing(k, w):
            return [a.Hasil("Bing", "Budi", "https://www.instagram.com/budi/"),
                    a.Hasil("Bing", "Lain", "https://www.facebook.com/budi2")]
        with mock.patch.object(a, "bing", bing), jawab(404):
            t, sebut = a.buru_user("budi")
        st = {x.situs: x.status for x in t}
        self.assertEqual((st["Instagram"], st["Facebook"]), (a.INDEKS, a.RAGU))
        self.assertEqual(sebut, [])

    def test_nama_dipakai_untuk_situs_tertutup(self):
        def bing(k, w):
            return [a.Hasil("Bing", "Budi Santoso", "https://www.instagram.com/budi99/"),
                    a.Hasil("Bing", "Budi Santoso", "https://www.facebook.com/orang.lain")
                    ] if "Budi Santoso" in k else []
        with mock.patch.object(a, "bing", bing), jawab(200, '{"name":"Budi Santoso"}'):
            t, _ = a.buru_user("budi99")
        st = {x.situs: x.status for x in t}
        self.assertEqual((st["Instagram"], st["Facebook"]), (a.INDEKS, a.RAGU))

    def test_sumber_gagal_dilaporkan(self):
        with mock.patch.object(a, "ambil", side_effect=a.Galat("mati")):
            hasil, gagal = a.buru_nama("Budi Santoso")
        self.assertEqual((hasil, len(gagal)), ([], 13))

    def test_situs_menggantung_dilewati(self):
        lepas = threading.Event()
        mulai = time.monotonic()
        r = a.serentak({"a": lepas.wait, "b": lambda: 1}, .1)
        lepas.set()
        self.assertLess(time.monotonic() - mulai, 2)
        self.assertEqual((str(r["a"]), r["b"]), ("tidak menjawab", 1))

    def test_bulan(self):
        b = a.bulan()
        self.assertEqual(len(b), 17)
        self.assertTrue(all(x.isascii() for x in b))


if __name__ == "__main__":
    unittest.main()
