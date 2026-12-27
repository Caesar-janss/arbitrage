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
python3 tools/funding_scanner.py --report ~/fscan --forward-from 2026-12-07T15:00Z --capital 1000 > ~/fscan_forward.txt
python3 tools/funding_scanner.py --report ~/fscan --forward-from 2026-12-14T00:00Z --carry1 > ~/fscan_carry1.txt
```

Uji ke depan (§9): `--forward-from` memilih pasangan dari data SEBELUM waktu itu dengan aturan yang dikunci, lalu
menilainya pada data SESUDAHNYA. Tidak bisa digabung dengan `--last-hours`.

Opsi laporan: `--min-turnover 5e6` (USD 24 jam di KEDUA venue), `--fee-rt-bps 22` (buka + tutup kedua leg), `--top 30`.

## 2. Endpoint dan status verifikasi

| Venue | Endpoint (semua simbol per panggilan) | Field | Status |
|---|---|---|---|
| Binance USDⓈ-M | `/fapi/v1/premiumIndex`, `/fapi/v1/ticker/bookTicker`, `/fapi/v1/ticker/24hr`; interval dari `/fapi/v1/fundingInfo` (per jam) | `lastFundingRate`, `nextFundingTime`, `markPrice`, `indexPrice`, `bidPrice`, `askPrice`, `quoteVolume`, `fundingIntervalHours` | VERIFIED di dokumen resmi 2026-12-01 |
| Bitget USDT-FUTURES | `/api/v3/market/tickers?category=USDT-FUTURES`, `/api/v3/market/current-fund-rate?category=USDT-FUTURES` | `bid1Price`, `ask1Price`, `markPrice`, `indexPrice`, `turnover24h`; `fundingRate`, `fundingRateInterval`, `nextUpdate` | Field VERIFIED; "symbol kosong = semua simbol" belum dinyatakan eksplisit di dokumen → `--probe` |
| Bybit linear | `/v5/market/tickers?category=linear` | `fundingRate`, `nextFundingTime`, `fundingIntervalHour`, `markPrice`, `indexPrice`, `bid1Price`, `ask1Price`, `turnover24h` | VERIFIED; perp USDC (`…PERP`) dan kontrak berjangka dibuang |
| OKX SWAP | `/api/v5/public/funding-rate?instId=ANY`, `/api/v5/market/tickers?instType=SWAP`, `/api/v5/public/mark-price?instType=SWAP` | `fundingRate`, `fundingTime` (label periode berjalan), `nextFundingTime`, `bidPx`, `askPx`, `last`, `volCcy24h` (koin dasar), `markPx` | Dokumen tidak terbaca (terlalu besar); **VERIFIED oleh `--probe` di md-tokyo 2026-12-01**: 543 perp, BTC/ETH konsisten dengan venue lain |
| Spot (carry satu venue, sejak 2026-12-11) | Binance `/api/v3/ticker/bookTicker` + `/api/v3/ticker/24hr?type=MINI`; Bitget `/api/v3/market/tickers?category=SPOT`; Bybit `/v5/market/tickers?category=spot`; OKX `/api/v5/market/tickers?instType=SPOT` | Binance `bidPrice`, `askPrice`, `quoteVolume`; Bitget/Bybit `bid1Price`, `ask1Price`, `turnover24h`; OKX `bidPx`, `askPx`, `volCcy24h` | Binance VERIFIED (scanner spot/IDR); Bitget dari contoh resmi 2026-12-11; Bybit field harga dari dokumen resmi; OKX `volCcy24h` = volume dalam mata uang kutipan untuk SPOT: **VERIFIED oleh `--probe` di md-tokyo 2026-12-11** (BTC-USDT $584 juta; Binance $1,4 miliar, Bybit $727 juta, Bitget $332 juta). Rekaman spot berjalan sejak 2026-12-11 06:51Z |

Kontrak "1000PEPE" dipetakan ke token (PEPE) dan harga dibagi pengali, jadi venue dengan dan tanpa pengali bisa
dibandingkan. Ticker yang sama tetapi token berbeda (umum di koin ekor) dibuang lewat filter identitas (§3).

## 3. Definisi laporan

- **Settlement**: label periode (waktu settle T) berganti sesaat SESUDAH T (pelajaran B-13). Rate yang settle = observasi
  terakhir yang masih berlabel T, bila dilihat paling lama 10 menit sebelum T dan paling lambat 5 menit sesudah T. Selain
  itu **terlewat** (dihitung, tidak ditebak). Settlement di dalam celah data (observasi berjarak > 30 menit) juga
  terlewat; jumlahnya ditaksir dari jarak label terakhir yang diketahui.
- **Panjang periode** (B-16, 2026-12-09) = jarak antara label lama dan label baru bila pergantiannya terlihat tanpa
  celah, BUKAN interval yang dilaporkan venue. Binance bisa melaporkan interval yang tidak sama dengan jadwalnya sendiri;
  aturan lama lalu menghitung satu settlement "terlewat" per settlement dan membagi rate dengan jam yang salah. Kolom
  "jarak label ≠ interval venue" di §1 laporan menghitung kejadiannya.
- **Nama bentrok** (B-19, 2026-12-11): bila dua simbol di SATU venue terbaca sebagai nama yang sama (Binance: perp saham
  Caterpillar `CATUSDT` dan token `1000CATUSDT`), parser menyimpan yang lebih likuid bila harga per token sama (token sama,
  pengali beda), dan membuang nama itu bila harganya berbeda. Data yang sudah terekam tidak bisa dipisah; koin yang
  labelnya mundur ke waktu yang masih akan datang ≥ 3 kali dibuang dari analisis, uji ke depan, dan hitungan venue.
- **Respons basi** (B-20): observasi yang masih menampilkan label yang sudah lewat diabaikan. Sebelumnya, respons basi
  dalam 5 menit sesudah pergantian label membuat settlement yang sama terhitung dua kali. Jumlahnya per venue ada di §1.
- **Akrual per jam** = jumlah rate yang settle ÷ jam yang dicakupnya, jadi venue 1 jam, 4 jam, dan 8 jam sebanding.
- **Tanpa hindsight**: jendela dibagi dua. Sisi (short venue yang funding-nya lebih tinggi, long yang lain) dipilih dari
  **paruh pertama**, dinilai hanya di **paruh kedua**. Ini menjawab "apakah selisihnya bertahan", bukan "berapa yang
  terbaik bila kita sudah tahu".
- **Hari searah**: persen hari UTC ketika selisih mengikuti sisi yang dipilih.
- **Biaya masuk**: jual di bid venue short, beli di ask venue long (selisih harga + spread). Ini BUKAN biaya sekali
  jalan: saat keluar, selisih harga itu dibayar balik. Biaya basis bersih = basis saat masuk − basis saat keluar, ditambah
  spread di kedua sisi; angka negatif di kolom ini bukan untung. (Versi sebelum 2026-12-09 menulis "keluar kira-kira
  sama", keliru.)
- **Hari balik fee** = fee buka + tutup (22 bps) ÷ paruh 2 bps/hari; spread dan perubahan basis tidak termasuk.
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

`tools/tests/test_funding_scanner.py` (85 tes; parser dengan field dari dokumen resmi, scanner dengan fetcher palsu,
settlement, panjang periode dari jarak label (B-16), sampel basis berbatas, out-of-sample, uji ke depan, filter, laporan,
CLI). Mutation 31/31 + 5/5 (OKX), lalu 22/22 untuk B-16 dan uji ke depan, lalu 16/16 untuk B-19/B-20, lalu 21/22 untuk spot dan carry satu venue (1 mutan setara), lalu 9/9 untuk skenario likuidasi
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

## 8. Laporan pertama (150,6 jam, sampai 2026-12-07)

- 489 pasangan dinilai; 306 positif di paruh 2; 107 menutup fee 22 bps dalam ≤ 7 hari; **70** di antaranya searah pada
  ≥ 70 % hari.
- Teratas: FIGHT short Binance / long Bybit 48,5 → 48,1 bps/hari (paruh 1 → 2), searah 100 % hari, basis p10–p90
  0,9–31,1 bps, turnover min $17,5 juta; POWER Binance/Bybit 22,8; PEPE Bybit/Binance 19,0.
- Catatan yang membuat angka ini belum bisa dipakai langsung:
  - paruh 2 hanya ±3 hari, dan peringkat diurutkan MENURUT paruh 2 (seleksi pada data penilaian);
  - banyak kandidat adalah listing baru atau perp saham/ETF (MSTU, SOXS, KORU): funding tinggi sering turun cepat;
  - **Binance 530 settlement terlewat (2,3 %; venue lain ≤ 0,1 %)** → ditelusuri menjadi B-16: bila interval yang
    dilaporkan Binance lebih pendek dari jarak jadwalnya, rate dibagi jam yang terlalu sedikit, jadi **bps/hari pasangan
    yang melibatkan Binance bisa terhitung sampai dua kali lipat**. FIGHT dan POWER (keduanya short Binance) harus dibaca
    ulang dengan laporan sesudah perbaikan.
  - risiko likuidasi leg yang merugi belum diukur.

Laporan sesudah B-16 (234,6 jam, sampai 2026-12-11 02:55Z): 478 pasangan dinilai, 297 positif di paruh 2, 71 menutup fee
≤ 7 hari, 51 di antaranya searah ≥ 70 % hari. FIGHT TIDAK berlipat dua seperti dikhawatirkan, tetapi menurun (Binance/Bybit
50,7 → 26,2; Binance/Bitget 54,9 → 23,5 bps/hari); POWER naik (7,8 → 37,3 / 24,5); ZETA lonjakan sesaat (321 / 264
bps/hari, basis p10 −160 / −128 bps); carry stabil: PEPE 13,8 → 9,5, ALGO 7,6 → 9,5, STRK 9,1 → 8,6 (100 % / 91 % hari).
Binance 670 terlewat: diagnosis (`diag_missed.py`, satu kali) menunjukkan 641 dari koin CAT (B-19); sisanya perubahan
jadwal perp saham (STRC 8; GS, NVDA, LRCX, HD, QCOM, ZM, BAC, PYPL masing-masing 1).

## 9. Uji ke depan dengan aturan dikunci (2026-12-09)

Tujuan: memisahkan "memilih" dari "menilai". Aturan pemilihan ditetapkan di chat 2026-12-07, dilengkapi 2026-12-09
(satu pasangan per koin, ≥ 2 settlement per venue, identitas ≤ 500 bps) **sebelum data sesudah titik potong dibaca**, dan
disimpan di kode (`FWD_RULE`). Mengubah aturan setelah melihat hasil = hindsight; aturan baru harus diberi nama baru dan
titik potong baru.

**Seleksi** (data sebelum titik potong **2026-12-07T15:00Z**):

1. turnover 24 jam ≥ $10 juta di KEDUA venue;
2. searah pada ≥ 70 % hari UTC (selisih harian mengikuti sisi yang dipilih);
3. lebar basis mark p10–p90 ≤ 60 bps; median basis ≤ 500 bps (identitas);
4. ≥ 2 settlement per venue;
5. urut menurut selisih funding **seluruh** jendela seleksi (bukan paruh 2), satu pasangan per koin (yang selisihnya
   terbesar), ambil 10 teratas.

Sisi: short di venue yang funding-nya lebih tinggi selama seleksi; sisi tidak diubah sesudahnya.

**Evaluasi** (data sesudah titik potong): masuk pada round pertama yang punya kutipan di kedua venue (jual bid venue
short, beli ask venue long), keluar di round terakhir (beli ask short, jual bid long). Funding = settlement sesudah
masuk (short menerima rate-nya, long membayar rate-nya); settlement yang jatuh di celah data diisi rata-rata settlement
venue itu dan dihitung di kolom "terlewat". Fee 22 bps per pasangan. Modal dibagi rata: notional per leg = modal ÷ (2 ×
pasangan yang masuk), leverage 1×. Juga dilaporkan: gerak harga merugikan terbesar per leg (kenaikan mark untuk short,
penurunan untuk long) dan net portofolio bila ditutup di akhir tiap hari.

**Validitas data (2026-12-11, sebelum laporan uji ke depan pertama dijalankan)**: koin dengan nama bentrok (B-19) di
salah satu venue tidak boleh dipilih. Ini bukan filter kinerja: data koin itu mencampur dua kontrak. Tes menunjukkan
koin seperti itu bisa lolos seleksi pada kode sebelumnya. Jumlah koin yang dibuang tercetak di §1 laporan.

**Yang belum masuk model**: fill nyata (kutipan tiap 60 s), transfer modal antar venue, rate limit, legalitas (G-18).

**Kriteria (usulan; keputusan Jansen ±14–21 Des)**: net portofolio sesudah fee positif dan di atas biaya infrastruktur
yang dibutuhkan untuk menjalankannya (VM kecil + IP statis), pada hari-hari biasa (tidak bergantung pada satu koin),
tanpa leg yang geraknya mendekati batas likuidasi pada leverage yang direncanakan. Bila tidak, jalur 1 ditutup.

## 10. Carry satu venue: beli spot + short perp di exchange yang sama (2026-12-11)

Kenapa: selisih funding antar venue (§2) hanya menangkap SELISIH dua rate dan butuh modal di dua exchange. Carry satu venue
menangkap rate PENUH saat funding positif (short perp menerima), di satu exchange, tanpa transfer modal; leg spot tidak
membayar funding dan tidak bisa dilikuidasi. Dipilih Jansen ("anda pilihkan") untuk diukur paralel dengan §9.

**Data**: scanner merekam ticker spot keempat venue sejak restart dengan versi ini (hanya koin yang punya perp di salah
satu venue). Sebelum itu, premi perp vs spot memakai index venue sebagai pengganti spot.

**Laporan biasa §4** (out-of-sample per paruh, eksploratif): koin × venue yang punya spot di venue yang sama; funding paruh
1 negatif = perlu short spot → tidak dihitung. Fee buka + tutup kedua leg pada tier dasar (asumsi sampai G-20): Binance
30, Bybit 31, Bitget 32, OKX 30 bps (2 × (spot 10 + perp 5 / 5,5 / 6 / 5)).

**Uji ke depan dengan aturan dikunci** (`--forward-from 2026-12-14T00:00Z --carry1`): aturan `FWD1_RULE` dan titik potong
ditetapkan 2026-12-11, saat titik potong itu masih di masa depan (tidak ada data sesudahnya yang bisa dilihat):

1. spot tersedia di venue yang sama sebelum titik potong (karena itu **scanner harus sudah di-restart sebelum
   2026-12-14T00:00Z**);
2. turnover 24 jam perp ≥ $10 juta dan spot ≥ $2 juta;
3. funding rata-rata seluruh jendela seleksi > 0 dan positif pada ≥ 70 % hari UTC;
4. lebar premi perp vs spot p10–p90 ≤ 60 bps, median ≤ 500 bps (identitas);
5. ≥ 2 settlement; koin bentrok (B-19) dibuang; satu venue per koin (funding tertinggi); 10 teratas menurut funding.

Evaluasi seperti §9: masuk = jual perp di bid + beli spot di ask pada round pertama sesudah titik potong; keluar =
kebalikannya pada round terakhir; funding = settlement perp sesudah masuk; fee per venue; modal dibagi rata, notional per
leg = modal ÷ (2 × pasangan). Gerak merugikan leg short dilaporkan: bila spot tidak dihitung sebagai jaminan margin di akun
itu, margin perp sendiri yang harus menahannya.

**Kriteria (usulan; keputusan Jansen ±21 Des)**: sama dengan §9 — net portofolio sesudah fee positif pada hari-hari biasa,
tidak bergantung pada satu koin, dibanding imbal hasil berisiko lebih rendah (bukan biaya VM, karena carry tidak butuh
kecepatan atau bot).

## 11. Hasil uji ke depan silang venue (2026-12-18) — gagal

Seleksi 2026-12-01 → 2026-12-07 15:00Z, evaluasi 252 jam (10,5 hari), aturan terkunci (§9), modal $1.000, 10 pasangan,
$50 per leg:

| Koin | Short / long | Net (bps) | Gerak naik maks leg short |
|---|---|---|---|
| FIGHT | binance / bybit | +196,5 | **121 %** |
| POWER | binance / bitget | +122,5 | 23 % |
| ESPORTS | binance / bybit | +73,8 | 31 % |
| ALGO | bybit / okx | +29,9 | 3 % |
| PEPE | bybit / binance | +14,8 | 8 % |
| ESP | bybit / okx | +0,9 | 11 % |
| ERA | binance / bybit | −22,2 | 2 % |
| CKB | bitget / bybit | −25,0 | 14 % |
| RIVER | binance / okx | −113,1 | **144 %** |
| BTW | binance / okx | **−580,0** | **151 %** |

- Portofolio: **−$1,51 = −5,2 %/tahun**; hanya 1 dari 12 hari positif (2026-12-11).
- Angka itu masih optimis: tiga leg short naik > 120 %, jadi pada leverage 1× sudah **terlikuidasi**. Laporan versi
  2026-12-18 menghitungnya (`LIQ_1X` = 90 %; leg long ditahan atau ditutup saat likuidasi; B-22). BTW juga
  menunjukkan risiko lain: funding berbalik negatif dan Binance mempercepat settlement (167 vs 77 di OKX).
- **Bacaan**: funding tertinggi = posisi short paling padat = risiko squeeze paling besar. Selisih funding adalah bayaran
  untuk menanggung risiko itu; setelah fee dan kejadian buruk, sisanya negatif. Koin besar yang aman (PEPE, ALGO)
  memberi hanya ±3–5 %/tahun dari modal — itu pun dipilih sesudah melihat hasil.
- **Usulan keputusan jalur 1 (silang venue): ditutup.** Carry satu venue (§10) tetap dinilai 2026-12-21.

## 12. Hasil akhir uji ke depan (2026-12-22) — gagal, proyek ditutup

Laporan dengan skenario likuidasi (`LIQ_1X` 90 %, B-22), modal $1.000:

| Uji | Evaluasi | Tanpa likuidasi | Likuidasi, leg long ditahan | Likuidasi, leg long ditutup | Terlikuidasi |
|---|---|---|---|---|---|
| Silang venue (§9) | 2026-12-07 15:00Z → 12-22, 348 jam | −$5,33 (−13,4 %/tahun) | −$74,60 | −$12,43 | FIGHT, RIVER, BTW (semua 2026-12-11) |
| Carry satu venue (§10) | 2026-12-14 → 12-22, 195 jam | −$0,19 (−0,9 %/tahun) | −$35,61 | −$12,54 | INIT (2026-12-19) |

Carry satu venue: funding seleksi hanya 1,8–12 bps/hari (pasar turun), di bawah fee 30 bps dalam seminggu; EDEN −1.318
bps dan PI −198 bps karena funding berbalik (EDEN: settlement dipercepat, 135 kali); satu-satunya untung nyata PIEVERSE
+79 bps. Angka INIT +1.521 bps tanpa likuidasi tidak realistis (leg short naik 121 %). Silang venue memburuk dari −$1,51
(10,5 hari) ke −$5,33 (14,5 hari); BTW −1.451 bps. Kesimpulan: `docs/STAGE2_CONCLUSION.md`.
