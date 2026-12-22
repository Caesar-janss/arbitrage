# Tahap 2 jalur 3 — exchange lokal IDR vs Binance spot (`tools/idr_scanner.py`)

Pertanyaan: **apakah ada koin yang harganya dalam rupiah di exchange lokal berbeda dari harga global cukup sering dan cukup
lama untuk membayar tiga fee taker?** Arena ini jarang dimasuki pemain HFT global, akses KYC dan rupiah ada pada Jansen,
dan exchange lokal berizin mengurangi risiko legal (G-18). Venue lokal pertama: **Indodax** (API publik resmi; Pintu
tidak punya API trading untuk pengguna biasa; Jansen belum punya akun lokal, dan pengukuran ini tidak membutuhkannya).

## 1. Menjalankan (di md-tokyo)

```
cd ~/arbitrage && git pull
python3 tools/idr_scanner.py --probe                     # sekali: kedua venue harus OK
bash tools/install_idr_scanner_service.sh                # service, data di ~/idrscan, tiap 10 s
python3 tools/idr_scanner.py --report ~/idrscan --last-hours 168 > ~/idr_report.txt
python3 tools/idr_scanner.py --report ~/idrscan --last-hours 168 --tax-idx-bps 21 --tax-bn-bps 100 > ~/idr_tax.txt
```

Opsi laporan: `--bn-fee-bps 10`, `--idx-fee-bps 30` (bila /api/pairs tidak memberi fee), `--min-rounds 2`,
`--min-vol-usd 50000`.

## 2. Sumber data

| Venue | Endpoint | Field | Status |
|---|---|---|---|
| Indodax | `/api/ticker_all` (semua pasangan, satu panggilan; batas 180 permintaan/menit), `/api/pairs` (per jam) | `buy`, `sell`, `vol_idr`; `traded_currency`, `base_currency`, `trade_fee_percent_taker/maker`, `is_maintenance`, `is_market_suspended`, `disable_deposit` | dari dokumen resmi (github btcid/indodax-official-api-docs) 2026-12-01; `--probe` memastikan |
| Binance spot | `/api/v3/ticker/bookTicker` | `bidPrice`, `askPrice`, `bidQty`, `askQty` | VERIFIED (scanner spot lama) |

## 3. Perhitungan

Tiga leg taker, dikonversi lewat buku **USDT/IDR Indodax** sendiri (tanpa kurs bank):

- **A** beli koin di Indodax, jual di Binance, jual USDT di Indodax:
  net = bid Binance × bid USDT/IDR ÷ ask Indodax − 1 − fee koin Indodax − fee Binance − fee USDT/IDR.
- **B** beli di Binance, jual di Indodax, beli USDT kembali di Indodax:
  net = bid Indodax ÷ (ask Binance × ask USDT/IDR) − 1 − fee.
- Episode: net ≥ 0 selama ≥ `--min-rounds` round berturut-turut; koin yang hilang satu round memutus episode.
- Tidak dihitung: pasangan maintenance, suspend, atau deposit ditutup (inventori tidak bisa diseimbangkan), dan premi
  mid > 1000 bps (kemungkinan token berbeda di balik ticker yang sama).

## 4. Batas

- Ticker tidak membawa ukuran: kapasitas hanya dari volume 24 jam Indodax.
- Eksekusi butuh inventori di kedua venue dan penyeimbangan berkala lewat transfer; fee dan waktu transfer belum masuk.
  Bila arahnya selalu sama, inventori satu sisi terkuras.
- Fee Binance = tier dasar (10 bps; diskon BNB belum).

## 5. Kriteria lanjut (usulan; keputusan Jansen)

Setelah ≥ 7 hari: koin dengan volume cukup yang net > 0 di sebagian besar hari, dengan episode yang bertahan cukup lama
untuk eksekusi manual atau bot (puluhan detik ke atas), dan arah yang tidak selalu sama (atau premi yang cukup besar untuk
menutup biaya transfer). Bila tidak ada, jalur 3 ditutup.

## 6. Tes

`tools/tests/test_idr_scanner.py` (36 tes). Mutation 17/20 → 20/20 setelah tes durasi episode yang terputus, urutan
peringkat dengan dua koin, dan daftar koin persis; uji artefak 6/6, lalu 11/11 dengan gerak USDT/IDR, lalu 18/19 untuk kedalaman dan kapasitas (1 mutan setara) (`docs/review/stage2/REGRESSION_LOG.md`).

## 7. Laporan pertama (128,2 jam, sampai 2026-12-07)

- Net p50 semua koin × arah **negatif**. Round positif hampir semuanya arah B (beli Binance → jual Indodax), pendek, dan
  muncul di banyak koin sekaligus, dengan net maksimum 300–900 bps (BTC 806 bps, 8,1 % round). Selisih sebesar itu di
  BTC, pasar paling likuid, hampir pasti bukan peluang nyata.
- Dugaan: ticker `/api/ticker_all` Indodax kadang basi (harga belum ikut gerak), atau buku USDT/IDR sesaat janggal.
- Premi besar di §3 laporan ada di koin sepi dengan buku lebar: tidak bisa dieksekusi pada ukuran berarti.

## 8. Uji artefak (2026-12-09)

Untuk menguji dugaan §7 tanpa menebak:

- scanner kini menyimpan `server_time` Indodax (kolom ke-6; baris lama tetap terbaca). **Dicek di md-tokyo
  2026-12-09: satu nilai per respons, sama untuk ke-244 koin, dalam detik bulat** — jadi ini waktu respons (cache)
  `ticker_all`, bukan waktu per koin (versi pertama dokumen ini keliru menyebutnya per ticker, B-18). **Umur respons** =
  waktu ambil − server_time; 30 round pertama: 1,0–5,7 s (memuat selisih jam VM vs Indodax dan pembulatan ≤ 1 s);
- laporan §2b menghitung, per arah: koin-round positif; berapa yang muncul di round dengan **≥ 5 koin positif
  sekaligus**; jumlah koin positif terbanyak dalam satu round; untuk koin-round positif vs biasanya: **gerak mid
  Binance** dan **gerak mid USDT/IDR Indodax** sejak round sebelumnya, dan umur respons.

Cache normal 1–6 s tidak bisa menjelaskan +806 bps di BTC (dalam 5 s BTC di Binance biasanya bergerak beberapa bps).
Bacaan: positif serentak di banyak koin bersama **gerak USDT/IDR** besar → buku USDT/IDR sesaat janggal (dipakai semua
koin; perlu dicek apakah kutipan itu bisa dieksekusi); bersama **gerak Binance** besar atau **respons tua** → ticker
Indodax basi. Keduanya bukan peluang yang bisa diulang → jalur 3 ditutup kecuali tersisa positif yang terpisah, bertahan,
dan likuid.
Umur kutipan hanya tersedia untuk data sesudah scanner dimulai ulang dengan kode ini (`git pull` +
`sudo systemctl restart idr-scanner`).

## 9. Hasil uji artefak dan skenario pajak (2026-12-11)

**Bukan kutipan basi.** Diagnosis satu kali (`diag_idr.py`, 216 jam): 211 kejadian dengan ≥ 20 koin positif serentak
(arah beli Binance → jual Indodax). Pada puncaknya, yang menyimpang dari median 1 jam-nya sendiri: **kurs tersirat koin
likuid** (harga rupiah Indodax ÷ harga USDT Binance) pada 144 kejadian, buku USDT/IDR pada 25, campuran 42. Jadi harga koin
dalam rupiah di Indodax naik lebih cepat daripada buku USDT/IDR mengikutinya — premi lokal (mirip "kimchi premium"), bukan
data basi. Lama kejadian p50 2 round (±20 s), p90 ±2 menit, maks ±16 menit; jam UTC terbanyak 23:00 (06:00 WIB, 36
kejadian). Terbesar: 2026-12-04 23:07Z (USDT/IDR +1,6 %, kurs koin +5 %; guncangan rupiah).

**Pajak (PMK 50/2025, berlaku 1 Agustus 2025; bukan nasihat pajak):** PPh 22 final atas penjualan aset kripto 0,21 % di
exchange dalam negeri, 1 % di exchange luar negeri (disetor sendiri bila exchange belum ditunjuk pemungut); berlaku juga
untuk barter. Untuk arah B: jual koin di Indodax (+21 bps); tukar USDT ke koin di Binance — bila dihitung sebagai jual di
platform luar negeri, +100 bps. Hasil (`--bn-fee-bps` 31 / 131 sebagai pengganti pajak, sebelum opsi pajak ada):

| Skenario | BTC: round positif | BTC: episode/hari | Koin-round positif (arah B) | Serentak ≥ 5 koin |
|---|---|---|---|---|
| tanpa pajak (fee 50 bps) | 4,9 % | 21,4 | 493.332 | 83 % |
| + 21 bps (dalam negeri) | 3,7 % | 17,1 | 402.946 | 73 % |
| + 121 bps (+ luar negeri) | 1,6 % | 5,3 (durasi p50 40 s) | 186.020 | 40 % |

Kejadian BTC bertahan bahkan dengan pajak penuh: saat positif, selisihnya sering jauh di atas biaya. Yang belum diketahui:
**berapa dolar yang bisa diambil** (ticker tidak membawa ukuran).

## 10. Kapasitas dari kedalaman order book (2026-12-11)

Scanner kini juga merekam `/api/depth/{pair}` untuk BTC, USDT, ETH, SOL, XRP, DOGE, STRK, APE (20 level per sisi; 8
panggilan per round = 48/menit pada interval 10 s, ditambah ticker 6/menit; batas Indodax 180/menit). Laporan §2c, arah B:
tiap round, jual koin ke bid Indodax, beli USDT dari ask USDT/IDR Indodax, beli koin kembali di ask Binance (dibatasi
jumlah level teratas Binance), sampai potongan pertama yang marginnya ≤ 0. Satu kejadian = round positif berturut-turut,
dihitung **sekali** pada round terbaiknya (pelajaran B-14). Pajak sebagai opsi `--tax-idx-bps`, `--tax-bn-bps`.

Batas yang tetap: buku USDT/IDR dipakai bersama semua koin tetapi dihitung per koin; kutipan tiap 10 s (kejadian lebih
pendek terlewat); biaya dan waktu transfer untuk menyeimbangkan inventori belum masuk; arah A tidak diukur.

**Kriteria (usulan; keputusan Jansen ±21 Des, setelah ±7 hari data kedalaman):** $/hari pada skenario pajak penuh (21 +
100) cukup besar untuk membayar waktu membangun eksekusi (akun Indodax, bot, inventori di dua venue) dan risiko transfer;
bukan bergantung pada satu atau dua kejadian. Bila tidak, jalur 3 ditutup.

## 11. Hasil kapasitas (2026-12-18) — gagal

Data kedalaman 163,6 jam (2026-12-11 → 2026-12-18), 7 koin + USDT/IDR:

| Skenario | Total | $/hari | Komposisi |
|---|---|---|---|
| tanpa pajak (fee 50 bps) | $52,85 | **$7,75** | STRK 159 kejadian tetapi median $0,01; XRP 1 kejadian $13,48 (25 % total); BTC 7 kejadian, terbesar $3,32 pada notional $3.070 |
| pajak penuh (21 + 100 bps) | $1,21 | **$0,18** | hanya STRK |

Itu batas atas: eksekusi sempurna di round terbaik, buku USDT/IDR dihitung per koin, tanpa biaya transfer untuk
menyeimbangkan inventori, tanpa bot dan akun. **Bacaan**: premi lokal di ticker nyata (§9), tetapi tipis — di belakang
harga teratas hampir tidak ada ukuran; pelaku lokal sudah mengambil yang besar. **Usulan keputusan jalur 3: ditutup.**
