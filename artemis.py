#!/usr/bin/env python3
"""Artemis - pemburu jejak publik berdasarkan username atau nama.

Artemis hanya membaca yang memang terbuka untuk umum: halaman profil, API publik,
dan mesin pencari. Ia tidak login, tidak menebak password, dan tidak menembus
akun privat, captcha, atau blokir. Situs yang tidak bisa dipastikan dilaporkan
apa adanya, bukan ditebak.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import queue
import random
import re
import ssl
import sys
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

VERSION = "2.0.0"

BATAS_ISI = 3_000_000       # byte per halaman
SERENTAK = 24
SERENTAK_LUAS = 80          # untuk ratusan situs yang masing-masing ditanya sekali
WAKTU = 8                   # detik per permintaan
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36")
UA_API = f"Artemis/{VERSION}"

ADA, INDEKS, DITAUTKAN = "ada", "terindeks", "ditautkan"
TIDAK, RAGU = "tidak ada", "tidak pasti"
POLA_USER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,38}[A-Za-z0-9_-])?|_[A-Za-z0-9._-]{1,39}")


class Galat(Exception):
    pass


class C:
    def __init__(self, on: bool):
        def mk(code): return code if on else ""
        self.reset = mk("\033[0m")
        self.bold = mk("\033[1m")
        self.red = mk("\033[38;5;203m")
        self.green = mk("\033[38;5;108m")
        self.yellow = mk("\033[38;5;179m")
        self.gray = mk("\033[38;5;245m")


def teks(s, maks=160) -> str:
    """Rapikan teks dari internet: tanpa tag dan tanpa kode kontrol terminal."""
    s = html.unescape(re.sub(r"<[^>]*>", " ", "" if s is None else str(s)))
    s = "".join(c if c.isprintable() else " " for c in s)
    s = " ".join(s.split())
    return s if len(s) <= maks else s[:maks - 3].rstrip() + "..."


def tautan(u) -> str:
    """Hanya URL http(s) tanpa spasi atau karakter kontrol yang boleh ditampilkan."""
    u = str(u or "").strip()
    if not re.match(r"https?://", u, re.I):
        return ""
    return quote(u, safe="%/:=&?~#+!$,;'@()*[]")[:500]


# ---------------------------------------------------------------------------
# Jaringan

class TanpaAlih(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


buka_diam = build_opener(TanpaAlih).open


def ambil(url, waktu=WAKTU, api=False, data=None, alih=True, tambahan=None):
    """Kembalikan (status, isi, url akhir). Galat kalau situs tak terjangkau."""
    kepala = {"User-Agent": UA_API if api else UA, "Accept-Language": "id,en;q=0.8",
              "Accept": "application/json" if api else "text/html,application/xml,*/*;q=0.8"}
    if isinstance(data, str):
        data = data.encode()
        kepala["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        data = json.dumps(data).encode()
        kepala["Content-Type"] = "application/json"
    kepala.update(tambahan or {})
    try:
        try:
            r = (urlopen if alih else buka_diam)(
                Request(url, data=data, headers=kepala), timeout=waktu)
        except HTTPError as e:
            r = e
        with r:
            isi, batas = b"", time.monotonic() + waktu * 2
            while len(isi) < BATAS_ISI:
                potong = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                if not potong:
                    break
                isi += potong
                if time.monotonic() > batas:
                    raise Galat("terlalu lambat")
            return r.status, isi.decode("utf-8", "replace"), r.geturl()
    except (OSError, ValueError) as e:
        sebab = e.reason if isinstance(e, URLError) else e
        if isinstance(sebab, ssl.SSLCertVerificationError):
            raise Galat("sertifikat tidak cocok, mungkin diblokir provider internet") from None
        if isinstance(sebab, TimeoutError) or "timed out" in str(sebab):
            raise Galat("tidak menjawab") from None
        raise Galat("tidak terjangkau") from None
    except Exception as e:                      # http.client: jawaban rusak
        raise Galat(f"jawaban rusak ({type(e).__name__})") from None


def ke_json(isi):
    try:
        return json.loads(isi)
    except ValueError:
        raise Galat("jawaban tidak dikenali") from None


def judul(isi) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", isi, re.S | re.I)
    return teks(m[1]) if m else ""


def og(isi, nama="title") -> str:
    for tag in re.findall(r"<meta\b[^>]*>", isi):
        if re.search(rf"""property=["']og:{nama}["']""", tag):
            m = re.search(r"""content=(["'])(.*?)\1""", tag, re.S)
            return teks(m[2]) if m else ""
    return ""


# ---------------------------------------------------------------------------
# Situs. Fungsi baca menerima (isi, username) dari jawaban 200 dan mengembalikan
# rincian akun, atau None kalau akun itu tidak ada.

def pilih(d, **peta):
    return {k: t for k, v in peta.items() if (t := teks(d.get(v)))}


def b_github(isi, u):
    d = ke_json(isi)
    x = d.get("twitter_username")
    return {**pilih(d, nama="name", bio="bio", lokasi="location", web="blog",
                    x="twitter_username", repo="public_repos", dibuat="created_at"),
            "tautan": [f"https://x.com/{x}" if x else "", d.get("blog")]}


def b_dev(isi, u):
    d = ke_json(isi)
    x, g = d.get("twitter_username"), d.get("github_username")
    return {**pilih(d, nama="name", bio="summary", lokasi="location"),
            "tautan": [f"https://x.com/{x}" if x else "", f"https://github.com/{g}" if g else "",
                       d.get("website_url")]}


def b_mastodon(isi, u):
    d = ke_json(isi)
    return {**pilih(d, nama="display_name", bio="note", pengikut="followers_count"),
            "tautan": [m[1] for f in d.get("fields") or []
                       if (m := re.search(r'href="([^"]+)"', f.get("value", "")))]}


def b_linktree(isi, u):
    m = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', isi, re.S)
    d = ke_json(m[1])["props"]["pageProps"] if m else {}
    return {**b_og(isi, u), "tautan": [x.get("url") for k in ("links", "socialLinks")
                                       for x in d.get(k) or []]}


def b_keybase(isi, u):
    d = (ke_json(isi).get("them") or [None])[0]
    if not d:
        return None
    r = pilih(d.get("profile") or {}, nama="full_name", bio="bio", lokasi="location")
    bukti = [f"{p.get('proof_type')}:{p.get('nametag')}"
             for p in (d.get("proofs_summary") or {}).get("all", [])]
    r["tautan"] = [p.get("service_url") for p in (d.get("proofs_summary") or {}).get("all", [])]
    if bukti:
        r["akun terkait"] = teks(", ".join(bukti))
    return r


def b_hn(isi, u):
    d = ke_json(isi)
    return pilih(d, bio="about", karma="karma") if d else None


def b_steam(isi, u):
    if "<steamID64>" not in isi:
        if "<error>" in isi:
            return None
        raise Galat("jawaban tidak dikenali")

    def isian(tag):
        m = re.search(rf"<{tag}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>", isi, re.S)
        return m[1] if m else ""
    return pilih({"n": isian("steamID"), "l": isian("location"), "r": isian("realname")},
                 nama="n", lokasi="l", **{"nama asli": "r"})


def b_roblox(isi, u):
    d = ke_json(isi).get("data") or []
    if not d:
        return None
    return {**pilih(d[0], nama="displayName"),
            "url": f"https://www.roblox.com/users/{int(d[0]['id'])}/profile"}


def b_npm(isi, u):
    n = ke_json(isi).get("total", 0)
    return {"paket": str(n)} if n else None


def b_codeforces(isi, u):
    d = (ke_json(isi).get("result") or [{}])[0]
    return {**pilih({"n": f"{d.get('firstName', '')} {d.get('lastName', '')}".strip()}, nama="n"),
            **pilih(d, negara="country", kota="city", peringkat="rank")}


def b_gravatar(isi, u):
    d = (ke_json(isi).get("entry") or [None])[0]
    if not d:
        return None
    return {**pilih(d, nama="displayName", bio="aboutMe", lokasi="currentLocation"),
            "tautan": [x.get("url") for x in d.get("accounts") or []]
            + [x.get("value") for x in d.get("urls") or []]}


def b_json(**peta):
    return lambda isi, u: pilih(ke_json(isi), **peta)


def b_kosong(isi, u):
    return {}


def b_og(isi, u):
    bio = og(isi, "description")
    if re.match(r"(You can (contact|view)|Join .* on Patreon|Listen to )", bio):
        bio = ""                    # kalimat bawaan situs, bukan tulisan pemilik akun
    return pilih({"n": re.sub(r" \| (Patreon|Linktree|Flickr)$", "", og(isi)), "b": bio},
                 nama="n", bio="b")


def b_telegram(isi, u):
    n = og(isi)
    if not n:
        raise Galat("jawaban tidak dikenali")
    # Username kosong hanya mendapat judul bawaan ini.
    return None if n.lower().startswith("telegram: contact @") else b_og(isi, u)


def b_judul(pola, kosong):
    """Cocokkan <title>; judul `kosong` berarti tidak ada, selain itu tidak pasti."""
    def baca(isi, u):
        t = judul(isi)
        m = re.search(pola.replace("USER", re.escape(u)), t, re.I)
        if m:
            return pilih({"n": m[1].strip()}, nama="n")
        if t == kosong:
            return None
        raise Galat("jawaban tidak dikenali")
    return baca


def b_saweria(isi, u):
    m = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', isi, re.S)
    d = ke_json(m[1])["props"]["pageProps"] if m else {}
    if "data" not in d:
        raise Galat("jawaban tidak dikenali")
    # Username yang ditanya selalu dipantulkan balik; yang menentukan adalah error.
    if not d.get("error"):
        return {}
    pesan = d["error"]["json"]["message"]
    if pesan == "User does not exist":
        return None
    if pesan == "NOT_ACTIVATED":
        return {"status": "terdaftar, belum aktif"}
    raise Galat("jawaban tidak dikenali")


@dataclass
class Situs:
    nama: str
    jenis: str
    profil: str                         # {} = username
    baca: object = b_kosong
    cek: str = ""                       # alamat yang diperiksa, kalau bukan profil
    kosong: tuple = (404,)              # status yang berarti tidak ada
    api: bool = False
    data: object = None                 # isi POST


SITUS = [
    Situs("TikTok", "sosial", "https://www.tiktok.com/@{}", b_json(nama="author_name"),
          "https://www.tiktok.com/oembed?url=https://www.tiktok.com/@{}", (400, 404), True),
    Situs("X / Twitter", "sosial", "https://x.com/{}", b_kosong,
          "https://publish.twitter.com/oembed?url=https://twitter.com/{}"),
    Situs("Telegram", "sosial", "https://t.me/{}", b_telegram),
    Situs("Bluesky", "sosial", "https://bsky.app/profile/{}.bsky.social",
          b_json(nama="displayName", bio="description", pengikut="followersCount"),
          "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={}.bsky.social",
          (400,), True),
    Situs("Mastodon", "sosial", "https://mastodon.social/@{}",
          b_mastodon,
          "https://mastodon.social/api/v1/accounts/lookup?acct={}", api=True),
    Situs("Pinterest", "sosial", "https://www.pinterest.com/{}/",
          b_judul(r"^(.*?)\(USER\)", "")),
    Situs("Linktree", "sosial", "https://linktr.ee/{}", b_linktree),
    Situs("Gravatar", "sosial", "https://gravatar.com/{}", b_gravatar,
          "https://gravatar.com/{}.json", api=True),
    Situs("YouTube", "video", "https://www.youtube.com/@{}", b_og),
    Situs("Twitch", "video", "https://www.twitch.tv/{}", b_judul(r"^(.+) - Twitch$", "Twitch")),
    Situs("Vimeo", "video", "https://vimeo.com/{}", b_og),
    Situs("SoundCloud", "musik", "https://soundcloud.com/{}", b_og),
    Situs("Last.fm", "musik", "https://www.last.fm/user/{}"),
    Situs("Saweria", "kreator", "https://saweria.co/{}", b_saweria),
    Situs("Trakteer", "kreator", "https://trakteer.id/{}", b_og),
    Situs("Patreon", "kreator", "https://www.patreon.com/{}", b_og),
    Situs("WordPress", "blog", "https://{}.wordpress.com",
          b_json(nama="name", bio="description"),
          "https://public-api.wordpress.com/rest/v1.1/sites/{}.wordpress.com", api=True),
    Situs("Flickr", "karya", "https://www.flickr.com/people/{}", b_og, kosong=(404, 410)),
    Situs("Dribbble", "karya", "https://dribbble.com/{}", b_og),
    Situs("GitHub", "kode", "https://github.com/{}", b_github,
          "https://api.github.com/users/{}", api=True),
    Situs("GitLab", "kode", "https://gitlab.com/{}", b_judul(r"^(.+) . GitLab$", "Not Found")),
    Situs("DEV", "kode", "https://dev.to/{}",
          b_dev,
          "https://dev.to/api/users/by_username?url={}", api=True),
    Situs("Hacker News", "kode", "https://news.ycombinator.com/user?id={}", b_hn,
          "https://hacker-news.firebaseio.com/v0/user/{}.json", api=True),
    Situs("Keybase", "kode", "https://keybase.io/{}", b_keybase,
          "https://keybase.io/_/api/1.0/user/lookup.json?usernames={}", api=True),
    Situs("Docker Hub", "kode", "https://hub.docker.com/u/{}",
          b_json(nama="full_name", lokasi="location"),
          "https://hub.docker.com/v2/users/{}/", api=True),
    Situs("npm", "kode", "https://www.npmjs.com/~{}", b_npm,
          "https://registry.npmjs.org/-/v1/search?text=maintainer:{}&size=1", api=True),
    Situs("Hugging Face", "kode", "https://huggingface.co/{}", b_json(nama="fullname"),
          "https://huggingface.co/api/users/{}/overview", api=True),
    Situs("Codeforces", "kode", "https://codeforces.com/profile/{}", b_codeforces,
          "https://codeforces.com/api/user.info?handles={}", (400,), True),
    Situs("Steam", "game", "https://steamcommunity.com/id/{}", b_steam,
          "https://steamcommunity.com/id/{}/?xml=1"),
    Situs("Roblox", "game", "https://www.roblox.com/search/users?keyword={}", b_roblox,
          "https://users.roblox.com/v1/usernames/users", api=True,
          data=lambda u: {"usernames": [u], "excludeBannedUsers": False}),
    Situs("Chess.com", "game", "https://www.chess.com/member/{}",
          b_json(nama="name", lokasi="location"),
          "https://api.chess.com/pub/player/{}", api=True),
    Situs("Lichess", "game", "https://lichess.org/@/{}", b_kosong,
          "https://lichess.org/api/user/{}", api=True),
]

# Situs ini memberi halaman yang sama untuk akun yang ada dan yang tidak, atau
# menolak dibaca tanpa login. Hanya dianggap ketemu kalau mesin pencari memuatnya.
TERTUTUP = [
    Situs("Instagram", "sosial", "https://www.instagram.com/{}/"),
    Situs("Facebook", "sosial", "https://www.facebook.com/{}"),
    Situs("Threads", "sosial", "https://www.threads.com/@{}"),
    Situs("LinkedIn", "sosial", "https://www.linkedin.com/in/{}"),
    Situs("Reddit", "sosial", "https://www.reddit.com/user/{}"),
    Situs("Kaskus", "sosial", "https://www.kaskus.co.id/@{}"),
    Situs("Medium", "blog", "https://medium.com/@{}"),
]


@dataclass
class Temuan:
    situs: str
    jenis: str
    status: str
    url: str
    rincian: dict = field(default_factory=dict)
    catatan: str = ""
    tautan: list = field(default_factory=list)      # dipasang sendiri oleh pemilik akun


# Nomor telepon tidak ikut dikumpulkan; akun tiruan bisa memasang nomor siapa saja.
KONTAK = re.compile(r"//(?:[\w-]+\.)*(?:wa\.me|whatsapp\.com|wa\.link)(?:/|$)|t\.me/\+?\d", re.I)


def periksa(s: Situs, u: str, waktu=WAKTU) -> Temuan:
    t = Temuan(s.nama, s.jenis, RAGU, s.profil.format(quote(u)))
    try:
        status, isi, akhir = ambil((s.cek or s.profil).format(quote(u)), waktu, s.api,
                                   s.data(u) if s.data else None)
        if status in s.kosong:
            t.status = TIDAK
        elif status == 429:
            t.catatan = "terlalu sering ditanya, coba lagi nanti"
        elif status in (401, 403):
            t.catatan = "situs menolak dibaca otomatis"
        elif status != 200:
            t.catatan = f"jawaban HTTP {status}"
        elif re.search(r"/(login|sign_in|signin)\b", urlsplit(akhir).path):
            t.catatan = "situs meminta login"
        else:
            r = s.baca(isi, u)
            if r is None:
                t.status = TIDAK
            else:
                t.status = ADA
                t.url = r.pop("url", t.url)
                t.tautan = [x for v in r.pop("tautan", []) if (x := tautan(v))
                            and not KONTAK.search(x)][:30]
                t.rincian = r
    except Galat as e:
        t.catatan = str(e)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        t.catatan = "jawaban tidak dikenali"
    return t


# ---------------------------------------------------------------------------
# Situs tambahan dari WhatsMyName, disaring lewat uji coba di jaringan ini

SUMBER_LUAS = "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/main/wmn-data.json"
FILE_LUAS = Path(__file__).resolve().parent / "situs.json"
# Kategori yang bisa membuka hal pribadi yang sensitif tidak dipakai.
LEWATI = {"xx NSFW xx", "dating", "health", "political", "archived"}

# Data bocoran, orientasi atau kebiasaan pribadi, bukan halaman akun, atau kembar.
BUANG = re.compile(r"hudsonrock|leakix|malpedia|xposed|breach|poweredbygay|pronouny|ilgm|imginn"
                   r"|archive|discord|statuspage|^gravatar|^wordpress|^github|habbo\.(?!com$)", re.I)


def host_situs(url) -> str:
    return re.sub(r"^(www|api|public-api)\.", "", (urlsplit(url).hostname or "").lower())


def periksa_luas(s, u, waktu=WAKTU) -> Temuan:
    nama = "".join(x for x in u if x not in s.get("strip_bad_char", ""))
    q = quote(nama)
    t = Temuan(s["name"], s["cat"], RAGU,
               (s.get("uri_pretty") or s["uri_check"]).replace("{account}", q))
    try:
        badan = s.get("post_body")
        status, isi, _ = ambil(s["uri_check"].replace("{account}", q), waktu, alih=False,
                               data=badan.replace("{account}", nama) if badan else None,
                               tambahan=s.get("headers"))
        if status == s["e_code"] and s["e_string"] in isi:
            t.status = ADA
            n = og(isi)
            if n and (nama.lower() in n.lower() or cocok(nama, n)):
                t.rincian = {"nama": n}
        elif status == s["m_code"] and s["m_string"] in isi:
            t.status = TIDAK
        else:
            t.catatan = f"jawaban HTTP {status}"
    except Galat as e:
        t.catatan = str(e)
    return t


def baca_luas() -> list:
    try:
        return json.loads(FILE_LUAS.read_text("utf-8"))["situs"]
    except (OSError, ValueError, KeyError):
        return []


def kalibrasi(waktu=WAKTU, lapor=None):
    """Unduh daftar terbaru dan simpan hanya situs yang menjawab benar: akun contoh
    harus ketemu, dan dua username karangan harus tidak ketemu."""
    status, isi, _ = ambil(SUMBER_LUAS, 30)
    if status != 200:
        raise Galat(f"daftar situs tidak bisa diunduh (HTTP {status})")
    sudah = {host_situs(s.profil) for s in SITUS}
    calon = {}
    for s in ke_json(isi)["sites"]:
        url = s["uri_check"]
        if (s["cat"] in LEWATI or s.get("valid") is False or not s["known"]
                or BUANG.search(s["name"]) or not s["e_string"]
                or not url.startswith(("https://", "http://"))
                or host_situs(s.get("uri_pretty") or url) in sudah):
            continue
        calon.setdefault(s["name"], {k: s[k] for k in (
            "name", "uri_check", "uri_pretty", "e_code", "e_string", "m_code", "m_string",
            "cat", "headers", "post_body", "strip_bad_char") if k in s} | {"known": s["known"]})
    acak = random.SystemRandom()
    palsu = ["".join(acak.choices("bcdfghjklmnpqrstvwxz", k=12)),
             "".join(acak.choices("bcdfghjklmnpqrstvwxz", k=8)) + str(acak.randint(1000, 9999))]

    def uji(s):
        known = s["known"]
        if not any(periksa_luas(s, k, waktu).status == ADA for k in known[:2]):
            return False
        return all(periksa_luas(s, k, waktu).status != ADA for k in palsu)
    r = serentak({k: (lambda s=s: uji(s)) for k, s in calon.items()}, waktu * 5, lapor,
                 SERENTAK_LUAS)
    lolos = [{k: v for k, v in s.items() if k != "known"} for n, s in calon.items()
             if r[n] is True]
    if len(lolos) < 50:
        raise Galat("terlalu banyak situs gagal, daftar lama dipertahankan. Cek internetmu")
    data = {"sumber": "WhatsMyName oleh Micah Hoffman dkk, CC BY-SA 4.0, disaring oleh Artemis",
            "alamat": SUMBER_LUAS, "tanggal": time.strftime("%Y-%m-%d"), "situs": lolos}
    sementara = FILE_LUAS.with_suffix(".tmp")
    sementara.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    sementara.replace(FILE_LUAS)
    return len(lolos), len(calon)


# ---------------------------------------------------------------------------
# Mesin pencari

@dataclass
class Hasil:
    sumber: str
    judul: str
    url: str
    cuplikan: str = ""


def polos(s) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return s.casefold()


def cocok(nama, *isi) -> bool:
    """Semua kata pada nama harus muncul utuh; mesin pencari kadang ngawur."""
    kata = set(re.findall(r"[a-z0-9]+", polos(" ".join(isi))))
    rapat = re.sub(r"[^a-z0-9]", "", polos(isi[-1])) if isi else ""
    cari = re.findall(r"[a-z0-9]+", polos(nama))
    return bool(cari) and (set(cari) <= kata or (len(cari) > 1 and "".join(cari) in rapat))


def rss(isi):
    if "<!DOCTYPE" in isi[:2000] or "<!ENTITY" in isi:
        raise Galat("jawaban tidak dikenali")
    try:
        akar = ET.fromstring(isi)
    except ET.ParseError:
        raise Galat("jawaban tidak dikenali") from None
    for i in akar.iter("item"):
        yield tuple(i.findtext(k) or "" for k in ("title", "link", "description"))


def buka(url, waktu, api=False):
    status, isi, _ = ambil(url, waktu, api)
    if status != 200:
        raise Galat("terlalu sering ditanya" if status == 429 else f"jawaban HTTP {status}")
    return isi


def bing(kueri, waktu=WAKTU):
    isi = buka("https://www.bing.com/search?format=rss&q=" + quote(kueri), waktu)
    return [Hasil("Bing", teks(a), tautan(b), teks(c, 200)) for a, b, c in rss(isi) if tautan(b)]


def cari_bing(nama, tambah=""):
    def cari(waktu):
        return [h for h in bing(f'"{nama}" {tambah}'.strip(), waktu)
                if cocok(nama, h.judul, h.cuplikan, unquote(h.url))]
    return cari


def cari_berita(nama):
    def cari(waktu):
        isi = buka("https://news.google.com/rss/search?hl=id&gl=ID&ceid=ID:id&q="
                   + quote(f'"{nama}"'), waktu)
        return [Hasil("Google News", teks(a), tautan(b)) for a, b, _ in rss(isi)
                if tautan(b) and cocok(nama, a)][:10]
    return cari


def cari_wiki(nama):
    def cari(waktu):
        d = ke_json(buka("https://id.wikipedia.org/w/api.php?action=query&list=search"
                         "&format=json&srlimit=5&srsearch=" + quote(f'"{nama}"'), waktu, True))
        return [Hasil("Wikipedia", teks(x["title"]),
                      "https://id.wikipedia.org/wiki/" + quote(x["title"].replace(" ", "_")),
                      teks(x.get("snippet"), 200))
                for x in d["query"]["search"] if cocok(nama, x["title"])]
    return cari


def cari_github(nama):
    def cari(waktu):
        d = ke_json(buka("https://api.github.com/search/users?per_page=10&q="
                         + quote(f'"{nama}" in:name'), waktu, True))
        return [Hasil("GitHub", teks(x["login"]), tautan(x["html_url"])) for x in d["items"]]
    return cari


def cari_bluesky(nama):
    def cari(waktu):
        d = ke_json(buka("https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors?limit=10&q="
                         + quote(nama), waktu, True))
        return [Hasil("Bluesky", teks(f"{x.get('displayName', '')} (@{x['handle']})"),
                      tautan("https://bsky.app/profile/" + x["handle"]),
                      teks(x.get("description"), 200))
                for x in d["actors"] if cocok(nama, x.get("displayName", ""), x["handle"])]
    return cari


def cari_mastodon(nama):
    def cari(waktu):
        d = ke_json(buka("https://mastodon.social/api/v2/search?type=accounts&limit=10&q="
                         + quote(nama), waktu, True))
        return [Hasil("Mastodon", teks(f"{x['display_name']} (@{x['acct']})"),
                      tautan(x["url"]), teks(x.get("note"), 200))
                for x in d["accounts"] if cocok(nama, x["display_name"], x["acct"])]
    return cari


SOSMED = {"instagram.com": "Instagram", "facebook.com": "Facebook", "linkedin.com": "LinkedIn",
          "tiktok.com": "TikTok", "x.com": "X / Twitter", "twitter.com": "X / Twitter",
          "youtube.com": "YouTube", "threads.com": "Threads", "threads.net": "Threads",
          "github.com": "GitHub", "bsky.app": "Bluesky", "mastodon.social": "Mastodon",
          "reddit.com": "Reddit", "medium.com": "Medium", "pinterest.com": "Pinterest",
          "kaskus.co.id": "Kaskus", "t.me": "Telegram"}


def sosmed(url) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return next((n for d, n in SOSMED.items() if host == d or host.endswith("." + d)), "")


def kunci(url) -> str:
    """Bentuk ringkas URL, untuk membandingkan dan membuang yang kembar."""
    p = urlsplit(url)
    host = re.sub(r"^(www|m|mobile|id|id-id)\.", "", (p.hostname or "").lower())
    host = host.replace("threads.net", "threads.com").replace("twitter.com", "x.com")
    q = "?" + p.query if p.query and not sosmed(url) else ""
    return host + unquote(p.path).rstrip("/").lower() + q


# ---------------------------------------------------------------------------
# Perburuan

def serentak(kerja, waktu, lapor=None, pekerja_maks=SERENTAK):
    """Jalankan {kunci: fungsi} bersamaan; hasil Galat dikembalikan sebagai nilai.

    Seluruhnya selesai paling lama 2x `waktu`. Memakai thread daemon supaya situs
    yang menggantung tidak menahan program keluar.
    """
    antre, jadi = queue.SimpleQueue(), queue.SimpleQueue()
    for k, f in kerja.items():
        antre.put((k, f))

    def pekerja():
        while True:
            try:
                k, f = antre.get_nowait()
            except queue.Empty:
                return
            try:
                h = f()
            except Galat as e:
                h = e
            except Exception:           # jawaban situs berubah bentuk
                h = Galat("jawaban tidak dikenali")
            jadi.put((k, h))

    for _ in range(min(pekerja_maks, len(kerja))):
        threading.Thread(target=pekerja, daemon=True).start()
    hasil, batas = {}, time.monotonic() + 2 * waktu
    while len(hasil) < len(kerja):
        try:
            k, h = jadi.get(timeout=max(0, batas - time.monotonic()))
        except queue.Empty:
            break
        hasil[k] = h
        if lapor:
            lapor(len(hasil), len(kerja), k)
    if lapor:
        lapor(len(kerja), len(kerja), "")
    return {k: hasil.get(k, Galat("tidak menjawab")) for k in kerja}


def buru_user(u, waktu=WAKTU, lapor=None, luas=False):
    kerja = {s.nama: (lambda s=s: periksa(s, u, waktu)) for s in SITUS}
    kerja["Bing"] = lambda: bing(f'"{u}"', waktu)
    for s in TERTUTUP:
        host = urlsplit(s.profil).hostname.removeprefix("www.")
        kerja["Bing " + s.nama] = lambda h=host: bing(f'"{u}" site:{h}', waktu)
    luas = baca_luas() if luas else []
    kerja |= {("luas", s["name"]): (lambda s=s: periksa_luas(s, u, waktu)) for s in luas}
    r = serentak(kerja, waktu, lapor, SERENTAK_LUAS)
    temuan = [r[s.nama] if isinstance(r[s.nama], Temuan) else
              Temuan(s.nama, s.jenis, RAGU, s.profil.format(quote(u)), catatan=str(r[s.nama]))
              for s in SITUS]

    web = {}

    def kumpulkan(r):
        for k, v in r.items():
            if str(k).startswith("Bing") and isinstance(v, list):
                for h in v:
                    web.setdefault(kunci(h.url), h)
    kumpulkan(r)
    # Bing sering ngawur untuk username yang bukan kata umum. Nama lengkap yang
    # dipakai di situs lain lebih mempan; alamat profilnya tetap harus persis.
    nama = Counter(t.rincian["nama"] for t in temuan
                   if len(t.rincian.get("nama", "").split()) in (2, 3, 4))
    kerja = {}
    for n, _ in nama.most_common(2):
        for s in TERTUTUP:
            host = urlsplit(s.profil).hostname.removeprefix("www.")
            kerja[f"Bing {s.nama} {n}"] = cari_bing(n, "site:" + host)
    if kerja:
        kumpulkan(serentak({k: (lambda f=f: f(waktu)) for k, f in kerja.items()}, waktu, lapor))
    for s in luas:
        h = r["luas", s["name"]]
        if isinstance(h, Temuan):
            temuan.append(h)
        else:
            temuan.append(Temuan(s["name"], s["cat"], RAGU, s["uri_check"].replace(
                "{account}", quote(u)), catatan=str(h)))
    dipasang = {}
    for t in temuan:
        for x in t.tautan:
            dipasang.setdefault(kunci(x), t.situs)
    for s in TERTUTUP:
        url = s.profil.format(quote(u))
        t = Temuan(s.nama, s.jenis, RAGU, url, catatan="perlu dibuka sendiri di browser")
        if h := web.get(kunci(url)):
            t.status, t.catatan = INDEKS, ""
            t.rincian = pilih({"j": h.judul, "b": h.cuplikan}, nama="j", bio="b")
        elif dari := dipasang.get(kunci(url)):
            t.status, t.catatan = DITAUTKAN, ""
            t.rincian = {"ditautkan dari": dari}
        temuan.append(t)
    sudah = {kunci(t.url) for t in temuan}
    pola = re.compile(rf"(?<![a-z0-9]){re.escape(u.lower())}(?![a-z0-9])")
    sebut = [h for k, h in web.items() if k not in sudah
             and pola.search(f"{h.judul} {h.cuplikan} {unquote(h.url)}".lower())]
    return temuan, sebut


def akun_terkait(temuan) -> list:
    """Tautan yang dipasang pemilik akun di profilnya, selain yang sudah ketemu."""
    sudah = {kunci(t.url) for t in temuan if t.status in (ADA, INDEKS, DITAUTKAN)}
    out = []
    for t in temuan:
        for x in t.tautan:
            if kunci(x) not in sudah:
                sudah.add(kunci(x))
                out.append((t.situs, x))
    return out


POLA_PROFIL = re.compile(r"^(?:instagram\.com|x\.com|tiktok\.com|threads\.com|github\.com|t\.me"
                         r"|youtube\.com|facebook\.com|medium\.com|twitch\.tv)/@?([a-z0-9._-]{3,40})$")


def username_lain(u, terkait) -> list:
    """Username berbeda yang ditautkan sendiri oleh pemilik akun."""
    out = Counter()
    for _, x in terkait:
        m = POLA_PROFIL.match(kunci(x))
        if m and m[1] != u.lower() and m[1] not in ("profile.php", "channel", "watch", "share"):
            out[m[1]] += 1
    return [n for n, _ in out.most_common(2)]


SITUS_TEBAK = ("TikTok", "Telegram", "Pinterest", "YouTube", "Linktree", "Twitch", "SoundCloud",
               "Trakteer", "DEV", "Patreon")


def tebak(nama) -> list:
    k = re.findall(r"[a-z0-9]+", polos(nama))
    if len(k) < 2:
        return []
    a, b = k[0], k[-1]
    v = ["".join(k), a + "." + b, a + "_" + b, a + b, b + a]
    return [x for x in dict.fromkeys(v) if len(x) >= 5 and POLA_USER.fullmatch(x)][:4]


def cari_tebakan(nama, s, u):
    """Profil dengan username tebakan hanya diterima kalau nama di profilnya cocok."""
    def cari(waktu):
        t = periksa(s, u, waktu)
        n = t.rincian.get("nama", "")
        # Nama yang cuma mengulang username bukan bukti apa-apa.
        if t.status == ADA and n.lower() != u.lower() and set(re.findall(r"[a-z0-9]+", polos(nama))) <= set(
                re.findall(r"[a-z0-9]+", polos(n))):
            return [Hasil(s.nama, n, t.url, t.rincian.get("bio", ""))]
        return []
    return cari


def buru_nama(nama, waktu=WAKTU, lapor=None):
    kerja = {"Bing": cari_bing(nama), "Google News": cari_berita(nama),
             "Wikipedia": cari_wiki(nama), "GitHub": cari_github(nama),
             "Bluesky": cari_bluesky(nama), "Mastodon": cari_mastodon(nama)}
    for d in ("instagram.com", "facebook.com", "linkedin.com", "tiktok.com", "x.com",
              "youtube.com"):
        kerja["Bing " + SOSMED[d]] = cari_bing(nama, "site:" + d)
    kerja["Bing profil"] = cari_bing(nama, "profil")
    tebakan = {f"{s.nama} @{u}": cari_tebakan(nama, s, u)
               for u in tebak(nama) for s in SITUS if s.nama in SITUS_TEBAK}
    kerja |= tebakan
    r = serentak({k: (lambda f=f: f(waktu)) for k, f in kerja.items()}, waktu, lapor, 40)
    hasil, gagal, sudah = [], {}, set()
    for k in kerja:
        if isinstance(r[k], Galat):
            if k not in tebakan:
                gagal[k] = str(r[k])
            continue
        for h in r[k]:
            if h.url and kunci(h.url) not in sudah:
                sudah.add(kunci(h.url))
                hasil.append(h)
    return hasil, gagal


# ---------------------------------------------------------------------------
# Tampilan

def bulan(fase=0.62, r=8) -> list[str]:
    """Bulan yang diterangi matahari dari samping, dihitung per titik pada bola."""
    laut = [(-.35, -.35, .30), (.12, -.42, .20), (.38, -.15, .22), (-.55, .10, .26),
            (.60, .12, .13), (-.15, .42, .16)]
    kawah = [(-.05, .72, .10), (-.22, .02, .07), (.28, .38, .08), (.45, -.55, .06)]
    sudut = math.pi * fase
    mx, mz = math.sin(sudut), -math.cos(sudut)
    out = []
    for j in range(-r, r + 1):
        baris = ""
        for i in range(-2 * r, 2 * r + 1):
            x, y = i / (2 * r + .5), j / (r + .5)
            d = x * x + y * y
            if d >= 1:
                baris += " "
                continue
            z = math.sqrt(1 - d)
            terang = max(0.0, x * mx + z * mz) ** .7
            for a, b, c in laut:
                terang *= 1 - .45 * math.exp(-((x - a) ** 2 + (y - b) ** 2) / (c * c) * 1.5)
            for a, b, c in kawah:
                jarak = math.hypot(x - a, y - b) / c
                terang *= 1 + .5 * math.exp(-((jarak - 1) * 3) ** 2) - .3 * (jarak < .7)
            terang *= 1 + .10 * math.sin(i * 12.9 + j * 78.2)
            skala = " .,:;i1tfLCG08@"
            baris += skala[min(len(skala) - 1, int(max(0, terang) * len(skala)))]
        out.append(baris.rstrip())
    return out


def sambutan(c, gerak=False):
    tulisan = {6: c.bold + "A R T E M I S" + c.reset, 7: c.gray + "pemburu jejak publik" + c.reset,
               9: c.gray + f"v{VERSION}" + c.reset}

    def gambar(fase):
        return "\n".join(f"  {b:<36}{tulisan.get(i, '')}\033[K" if gerak else
                         f"  {b:<36}{tulisan.get(i, '')}".rstrip()
                         for i, b in enumerate(bulan(fase)))
    if gerak:
        print("\033[?25l", end="")
        try:
            for n in range(31):
                t = n / 30
                print(gambar(.04 + .58 * (1 - (1 - t) ** 3)), flush=True)
                if n < 30:
                    time.sleep(.045)
                    print("\033[17A", end="")
        finally:
            print("\033[?25h", end="", flush=True)
    else:
        print(gambar(.62))


def pelapor(c):
    if not sys.stderr.isatty():
        return None

    def lapor(n, total, nama):
        isi = 24 * n // total
        akhir = "\r\033[K" if n == total else ""
        print(f"\r\033[K  [{'#' * isi}{'.' * (24 - isi)}] {n}/{total}  {c.gray}{nama}{c.reset}{akhir}",
              end="", file=sys.stderr, flush=True)
    return lapor


NAMA_JENIS = {"social": "sosial", "gaming": "game", "tech": "teknologi", "coding": "kode",
              "hobby": "hobi", "finance": "keuangan dan donasi", "misc": "lain-lain",
              "business": "bisnis", "music": "musik", "images": "foto", "art": "karya",
              "shopping": "belanja", "news": "berita"}


def cetak_user(u, temuan, sebut, c, semua=False):
    ketemu = [t for t in temuan if t.status in (ADA, INDEKS, DITAUTKAN)]
    utama = {s.nama for s in SITUS + TERTUTUP}
    ragu = [t for t in temuan if t.status == RAGU]
    tidak = [t for t in temuan if t.status == TIDAK]
    print(f"\n{c.bold}{u}{c.reset}: ada di {len(ketemu)} dari {len(temuan)} situs\n")
    for t in (t for t in ketemu if t.situs in utama):
        ket = f"  {c.yellow}lewat mesin pencari{c.reset}" if t.status == INDEKS else ""
        print(f"  {c.green}+{c.reset} {t.situs:<13} {t.url}{ket}")
        for k, v in t.rincian.items():
            print(f"      {c.gray}{k}: {v}{c.reset}")
    lain = [t for t in ketemu if t.situs not in utama]
    for j in sorted({t.jenis for t in lain}):
        print(f"\n{c.bold}{NAMA_JENIS.get(j, j).capitalize()}{c.reset}")
        for t in lain:
            if t.jenis == j:
                n = t.rincian.get("nama", "")
                print(f"  {c.green}+{c.reset} {t.situs:<22} {t.url}"
                      + (f"  {c.gray}{n}{c.reset}" if n else ""))
    if terkait := akun_terkait(temuan):
        print(f"\n{c.bold}Tautan yang dipasang pemilik akun{c.reset}")
        for dari, x in terkait[:25]:
            print(f"  {c.green}>{c.reset} {x}  {c.gray}dari {dari}{c.reset}")
    if sebut:
        print(f"\n{c.bold}Disebut di web{c.reset}")
        cetak_hasil(sebut[:10], c)
    if ragu:
        print(f"\n{c.bold}Tidak bisa dipastikan{c.reset}")
        for t in (ragu if semua else [t for t in ragu if t.situs in utama]):
            print(f"  {c.yellow}?{c.reset} {t.situs:<13} {t.url}  {c.gray}{t.catatan}{c.reset}")
        sisa = sum(t.situs not in utama for t in ragu)
        if sisa and not semua:
            print(f"  {c.gray}dan {sisa} situs lain (--semua untuk melihatnya){c.reset}")
    if tidak and not semua:
        print(f"\n{c.bold}Tidak ada{c.reset} di {len(tidak)} situs, termasuk "
              + ", ".join(t.situs for t in tidak[:12]))
    if tidak and semua:
        print(f"\n{c.bold}Tidak ada{c.reset}")
        for t in tidak:
            print(f"  {c.gray}- {t.situs:<13} {t.url}{c.reset}")
    if ketemu:
        print(f"\n{c.gray}Username yang sama belum tentu orang yang sama. "
              f"Cocokkan foto, bio, atau tautannya.{c.reset}")


def cetak_hasil(hasil, c):
    for h in hasil:
        print(f"  {c.green}+{c.reset} {h.judul}\n      {h.url}")
        if h.cuplikan:
            print(f"      {c.gray}{h.cuplikan}{c.reset}")


def cetak_nama(nama, hasil, gagal, c):
    print(f"\n{c.bold}{nama}{c.reset}: {len(hasil)} hasil")
    kelompok = {}
    for h in hasil:
        k = ("Berita" if h.sumber == "Google News" else
             sosmed(h.url) or (h.sumber if h.sumber != "Bing" else "Web"))
        kelompok.setdefault(k, []).append(h)
    for k in sorted(kelompok, key=lambda k: {"Web": 1, "Berita": 2}.get(k, 0)):
        print(f"\n{c.bold}{k}{c.reset}")
        cetak_hasil(kelompok[k], c)
    if gagal:
        print(f"\n{c.bold}Sumber yang gagal{c.reset}")
        for k, v in gagal.items():
            print(f"  {c.yellow}?{c.reset} {k}: {v}")
    if hasil:
        print(f"\n{c.gray}Nama yang sama bisa milik banyak orang. "
              f"Pastikan dulu sebelum menyimpulkan.{c.reset}")
    else:
        print("\nCoba ejaan lain, nama lengkap, atau cari username-nya.")


# ---------------------------------------------------------------------------
# Perintah

def bersih_user(s) -> str:
    u = s.strip().removeprefix("@")
    if not POLA_USER.fullmatch(u):
        raise Galat("username hanya boleh huruf, angka, titik, garis bawah, dan strip "
                    "(maksimal 40). Untuk nama orang: artemis nama \"Nama Lengkap\"")
    return u


def bersih_nama(s) -> str:
    n = teks(s.replace('"', " "), 100)
    if not re.search(r"[a-z0-9]{2}", polos(n)):
        raise Galat("nama terlalu pendek atau bukan huruf latin")
    return n


def jalankan(mode, kata, c, a):
    if mode == "user":
        u = bersih_user(kata)
        temuan, sebut = buru_user(u, a.waktu, pelapor(c), not a.cepat)
        data = {"username": u, "situs": [asdict(t) for t in temuan],
                "web": [asdict(h) for h in sebut]}
        lanjut = {}
        if not a.cepat:
            for v in username_lain(u, akun_terkait(temuan)):
                lanjut[v] = buru_user(bersih_user(v), a.waktu, pelapor(c))
            data["username_terkait"] = {v: {"situs": [asdict(t) for t in x[0]],
                                            "web": [asdict(h) for h in x[1]]}
                                        for v, x in lanjut.items()}
    else:
        n = bersih_nama(kata)
        hasil, gagal = buru_nama(n, a.waktu, pelapor(c))
        data = {"nama": n, "hasil": [asdict(h) for h in hasil], "gagal": gagal}
    data["waktu"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if a.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif mode == "user":
        cetak_user(u, temuan, sebut, c, a.semua)
        for v, (t, _) in lanjut.items():
            print(f"\n{c.bold}{v}{c.reset} {c.gray}(username lain yang ditautkan dari profil {u})"
                  f"{c.reset}")
            for x in t:
                if x.status in (ADA, INDEKS, DITAUTKAN):
                    n = x.rincian.get("nama", "")
                    print(f"  {c.green}+{c.reset} {x.situs:<13} {x.url}  {c.gray}{n}{c.reset}")
    else:
        cetak_nama(n, hasil, gagal, c)
    if a.simpan:
        p = Path(a.simpan).expanduser()
        try:
            with open(p, "x", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except FileExistsError:
            raise Galat(f"{p} sudah ada, pilih nama file lain") from None
        except OSError as e:
            raise Galat(f"tidak bisa menyimpan ke {p}: {e.strerror}") from None
        print(f"\nTersimpan di {p}", file=sys.stderr)


def cetak_situs(c):
    luas = baca_luas()
    print(f"{c.bold}Tambahan dari WhatsMyName ({len(luas)}){c.reset}\n  "
          + ", ".join(s["name"] for s in luas))
    print(f"{c.bold}Diperiksa langsung ({len(SITUS)}){c.reset}")
    for j in dict.fromkeys(s.jenis for s in SITUS):
        print(f"  {j:<9}" + ", ".join(s.nama for s in SITUS if s.jenis == j))
    print(f"{c.bold}Lewat mesin pencari ({len(TERTUTUP)}){c.reset}\n  "
          + ", ".join(s.nama for s in TERTUTUP))


def menu(c, a):
    sambutan(c, sys.stdout.isatty() and bool(c.reset))
    while True:
        print(f"\n  {c.bold}1{c.reset} cari username\n  {c.bold}2{c.reset} cari nama"
              f"\n  {c.bold}3{c.reset} daftar situs\n  {c.bold}0{c.reset} keluar")
        p = input("\n  pilih: ").strip()
        try:
            if p == "1":
                jalankan("user", input("  username: "), c, a)
            elif p == "2":
                jalankan("nama", input("  nama: "), c, a)
            elif p == "3":
                print()
                cetak_situs(c)
            elif p in ("0", "q", "keluar"):
                return
        except Galat as e:
            print(f"  {c.red}{e}{c.reset}")


def detik(s):
    n = float(s)
    if not 1 <= n <= 60:
        raise argparse.ArgumentTypeError("antara 1 dan 60 detik")
    return n


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="artemis", description="Cari jejak publik dari username atau nama.")
    p.add_argument("--versi", action="version", version=VERSION)
    sub = p.add_subparsers(dest="mode", metavar="perintah")
    for m, b in (("user", "cari username di banyak situs"), ("nama", "cari nama orang")):
        s = sub.add_parser(m, help=b)
        s.add_argument("kata", nargs="+", help="username" if m == "user" else "nama")
        s.add_argument("--json", action="store_true", help="keluarkan JSON")
        s.add_argument("--simpan", metavar="FILE", help="simpan hasil sebagai JSON")
        s.add_argument("--waktu", type=detik, default=WAKTU, help="batas detik per situs")
        s.add_argument("--semua", action="store_true", help="tampilkan juga alamat yang tidak ada")
        s.add_argument("--cepat", action="store_true", help="hanya situs utama")
    sub.add_parser("perbarui", help="unduh daftar situs terbaru lalu uji satu per satu")
    sub.add_parser("situs", help="daftar situs yang diperiksa")
    a = p.parse_args(argv)
    c = C(sys.stdout.isatty() and "NO_COLOR" not in os.environ)
    try:
        if a.mode == "situs":
            cetak_situs(c)
        elif a.mode == "perbarui":
            print("Menguji ratusan situs dari internetmu, sekitar satu menit.")
            lolos, total = kalibrasi(WAKTU, pelapor(c))
            print(f"{lolos} dari {total} situs lolos uji dan akan dipakai.")
        elif a.mode:
            jalankan(a.mode, " ".join(a.kata), c, a)
        else:
            menu(c, argparse.Namespace(json=False, simpan=None, waktu=WAKTU, semua=False,
                                       cepat=False))
    except Galat as e:
        print(f"artemis: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        sys.stdout.flush()
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
