# Tahap 2 jalur 1 — scanner funding multi-venue (`tools/funding_scanner.py`)

Pertanyaan: **koin mana, di pasangan venue mana, membayar selisih funding yang bertahan cukup lama untuk menutup fee
membuka dan menutup posisi ter-hedge?** Jalur ini dipilih 2026-12-01 setelah perp spatial ditutup
(`docs/STAGE2_PERP_STUDY.md`), karena tidak bergantung pada kecepatan: posisi diputuskan per jam, bukan per milidetik.

Kenapa REST, bukan recorder: recorder WebSocket perp memakai ±6,5 GB/hari untuk 15 koin. Scanner ini mengambil SEMUA perp
USDT di empat venue sekali per menit, puluhan MB per hari.

## 1. Menjalankan (di md-tokyo)

```
cd ~/arbitrage && git pull
python3 tools/funding_scanner.py --probe                           # sekali: tiap venue harus OK
bash tools/install_funding_scanner_service.sh                       # service, data di ~/fscan
journalctl -u funding-scanner -n 20                                 # status tiap 10 menit
python3 tools/funding_scanner.py --report ~/fscan --last-hours 336 > ~/fscan_report.txt
```

Opsi laporan: `--min-turnover 5e6` (USD 24 jam di KEDUA venue), `--fee-rt-bps 22` (buka + tutup kedua leg), `--top 30`.

## 2. Endpoint dan status verifikasi

| Venue | Endpoint (semua simbol per panggilan) | Field | Status |
|---|---|---|---|
| Binance USDⓈ-M | `/fapi/v1/premiumIndex`, `/fapi/v1/ticker/bookTicker`, `/fapi/v1/ticker/24hr`; interval dari `/fapi/v1/fundingInfo` (per jam) | `lastFundingRate`, `nextFundingTime`, `markPrice`, `indexPrice`, `bidPrice`, `askPrice`, `quoteVolume`, `fundingIntervalHours` | VERIFIED di dokumen resmi 2026-12-01 |
| Bitget USDT-FUTURES | `/api/v3/market/tickers?category=USDT-FUTURES`, `/api/v3/market/current-fund-rate?category=USDT-FUTURES` | `bid1Price`, `ask1Price`, `markPrice`, `indexPrice`, `turnover24h`; `fundingRate`, `fundingRateInterval`, `nextUpdate` | Field VERIFIED; "symbol kosong = semua simbol" belum dinyatakan eksplisit di dokumen → `--probe` |
| Bybit linear | `/v5/market/tickers?category=linear` | `fundingRate`, `nextFundingTime`, `fundingIntervalHour`, `markPrice`, `indexPrice`, `bid1Price`, `ask1Price`, `turnover24h` | VERIFIED; perp USDC (`…PERP`) dan kontrak berjangka dibuang |
| OKX SWAP | `/api/v5/public/funding-rate?instId=ANY`, `/api/v5/market/tickers?instType=SWAP`, `/api/v5/public/mark-price?instType=SWAP` | `fundingRate`, `fundingTime` (label periode berjalan), `nextFundingTime`, `bidPx`, `askPx`, `last`, `volCcy24h` (koin dasar), `markPx` | Dokumen tidak terbaca (terlalu besar); **VERIFIED oleh `--probe` di md-tokyo 2026-12-01**: 543 perp, BTC/ETH konsisten dengan venue lain |

Kontrak "1000PEPE" dipetakan ke token (PEPE) dan harga dibagi pengali, jadi venue dengan dan tanpa pengali bisa
dibandingkan. Ticker yang sama tetapi token berbeda (umum di koin ekor) dibuang lewat filter identitas (§3).

## 3. Definisi laporan

- **Settlement**: label periode (waktu settle T) berganti sesaat SESUDAH T (pelajaran B-13). Rate yang settle = observasi
  terakhir yang masih berlabel T, bila dilihat paling lama 10 menit sebelum T dan paling lambat 5 menit sesudah T. Selain
  itu **terlewat** (dihitung, tidak ditebak). Label yang melompat beberapa periode = beberapa settlement terlewat.
- **Akrual per jam** = jumlah rate yang settle ÷ jam yang dicakupnya, jadi venue 1 jam, 4 jam, dan 8 jam sebanding.
- **Tanpa hindsight**: jendela dibagi dua. Sisi (short venue yang funding-nya lebih tinggi, long yang lain) dipilih dari
  **paruh pertama**, dinilai hanya di **paruh kedua**. Ini menjawab "apakah selisihnya bertahan", bukan "berapa yang
  terbaik bila kita sudah tahu".
- **Hari searah**: persen hari UTC ketika selisih mengikuti sisi yang dipilih.
- **Biaya masuk**: jual di bid venue short, beli di ask venue long (selisih harga + spread, sekali).
- **Dikecualikan**: likuiditas (turnover 24 jam < batas di salah satu venue), identitas (median basis mark > 500 bps),
  data kurang (< 2 settlement per venue per paruh).

## 4. Kriteria untuk lanjut ke uang sungguhan (usulan; keputusan Jansen)

Dalam ≤ 4 minggu data: ada pasangan dengan likuiditas cukup yang **di paruh kedua** menutup fee 22 bps dalam ≤ 7 hari,
searah pada ≥ 70 % hari, dan basis p10–p90 lebih sempit dari funding yang dikumpulkan selama masa tahan yang dimaksud.
Bila tidak ada, jalur 1 ditutup.

## 5. Batas

- Hanya funding yang sudah settle; risiko basis saat buka/tutup, likuidasi leg yang merugi, transfer modal antar venue,
  dan legalitas (G-18) belum dihitung.
- Turnover 24 jam adalah ukuran likuiditas kasar, bukan kedalaman order book.
- Satu jendela pasar: paruh kedua positif tidak menjamin bulan berikutnya.

## 6. Tes

`tools/tests/test_funding_scanner.py` (37 tes; parser dengan field dari dokumen resmi, scanner dengan fetcher palsu,
settlement, out-of-sample, filter, laporan, CLI). Mutation 31/31 + 5/5 (OKX) tertangkap
(`docs/review/stage2/REGRESSION_LOG.md`).

## 7. Probe pertama di md-tokyo (2026-12-01)

| Venue | Perp USDT | Interval (jam: koin) | Latensi panggilan |
|---|---|---|---|
| Binance | 873 | 1: 5, 4: 448, 8: 420 | 104 ms |
| Bitget | 901 | 1: 5, 4: 372, 8: 524 | 174 ms |
| Bybit | 846 | 1: 7, 4: 372, 8: 467 | 57 ms |
| OKX | 543 | 1: 2, 4: 214, 8: 327 | 156 ms |

Contoh BTC: funding Binance +0,92, Bitget −0,43, Bybit +1,00, OKX +0,67 bps/8 jam; mark 60.647,7 / 60.650,0 / 60.657,0 /
60.649,8; turnover 24 jam $15,5 / 3,6 / 6,5 / 8,5 miliar. Semua venue settle berikutnya 16:00Z.
