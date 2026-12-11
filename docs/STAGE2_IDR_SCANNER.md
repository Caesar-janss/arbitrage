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

`tools/tests/test_idr_scanner.py` (23 tes). Mutation 17/20 → 20/20 setelah tes durasi episode yang terputus, urutan
peringkat dengan dua koin, dan daftar koin persis; uji artefak 6/6, lalu 11/11 dengan gerak USDT/IDR (`docs/review/stage2/REGRESSION_LOG.md`).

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

