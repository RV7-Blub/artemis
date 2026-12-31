# Artemis

Pemburu jejak publik. Beri username atau nama, Artemis mencari akun dan halaman
yang memang terbuka untuk umum di media sosial, mesin pencari, dan berita.

Butuh Python 3.10+, tanpa dependency.

## Menjalankan

```sh
./artemis                              # menu
./artemis user budisantoso             # cari username di 310 situs
./artemis nama "Budi Santoso"          # cari nama di web, sosmed, dan berita
./artemis user budi --cepat          # 39 situs utama saja
./artemis user budi --semua          # rincian lengkap, termasuk yang tidak ada
./artemis perbarui                    # unduh dan uji ulang daftar situs
./artemis situs                        # daftar situs yang diperiksa
./artemis user budi --simpan budi.json # simpan hasilnya
./artemis nama "Budi Santoso" --json   # untuk diolah program lain
./artemis user budi --waktu 15         # lebih sabar kalau internet lambat
```

Supaya bisa dipanggil dari folder mana saja:

```sh
ln -s "$PWD/artemis" ~/.local/bin/artemis
```

## Membaca hasil

| Tanda | Arti |
|---|---|
| `+` | akunnya ada |
| `+` lewat mesin pencari | situsnya tertutup, tapi alamat profil itu muncul di Bing |
| `?` | tidak bisa dipastikan; alasannya ditulis, buka tautannya di browser |
| Tidak ada | situs menjawab bahwa akun itu tidak ada |

- Username atau nama yang sama **belum tentu orang yang sama**.
- Instagram, Facebook, Threads, LinkedIn, Reddit, Kaskus, dan Medium tidak bisa
  diperiksa langsung tanpa login, jadi hanya dicari lewat Bing. Bing sering tidak
  mengenal username, jadi `?` di sini bukan berarti akunnya tidak ada.
- Google Search menolak dibaca program. Untuk web dipakai Bing, dan untuk berita
  dipakai Google News.
- Situs yang diblokir provider internet ditandai `?`.

## Cara kerjanya

- **Daftar situs:** 39 situs utama ditulis khusus, sisanya dari
  [WhatsMyName](https://github.com/WebBreacher/WhatsMyName) (Micah Hoffman dkk,
  CC BY-SA 4.0). `perbarui` menguji tiap situs dengan akun yang pasti ada dan dua
  username karangan; yang salah jawab dibuang. Hasilnya disimpan di `situs.json`.
- **Akun terkait:** tautan yang dipasang pemilik akun di Linktree, GitHub, Gravatar,
  Keybase, DEV, dan Mastodon ikut ditampilkan. Kalau ada username lain di sana,
  paling banyak dua ikut dicari.
- **Nama:** Artemis menebak beberapa username dari nama itu, dan hanya menampilkan
  profil yang namanya memang cocok.

## Batas

Artemis tidak login, tidak menembus akun privat, captcha, atau blokir, dan tidak
memakai data bocoran. Situs dewasa, kencan, kesehatan, dan politik tidak diperiksa,
dan nomor WhatsApp di profil tidak ikut dikumpulkan. Pakailah untuk mengecek jejakmu sendiri, menemukan akun
palsu, atau riset yang sah, bukan untuk menguntit atau menyebarkan data orang.

## Tes

```sh
python3 test_artemis.py
```
