# Tahap 2 langkah 2 — analisis rekaman Binance ↔ Bitget (`tools/pair_analysis.py`)

Pertanyaan yang dijawab: **pada resolusi milidetik, berapa sering top-of-book Binance dan Bitget bersilang cukup jauh untuk
menutup fee, berapa lama silangnya bertahan, siapa yang bergerak lebih dulu, dan berapa yang tersisa bila order kita tiba
L ms kemudian.** Scanner (5 s, REST) tidak bisa menjawab ini; rekaman (setiap perubahan, satu jam mesin) bisa.

## 1. Menjalankan (di md-tokyo)

```
cd ~/arbitrage && git pull
nice -n 19 python3 tools/pair_analysis.py --data ~/md --last-hours 6                       # cepat: ~2–4 menit
nice -n 19 python3 tools/pair_analysis.py --data ~/md --last-hours 24 > ~/pair_report.txt  # ~8–15 menit
```

Progres dicetak ke layar (stderr) tiap 5 juta pesan, jadi alat yang lambat bisa dibedakan dari yang macet. Opsi:
`--symbols BTCUSDT,ETHUSDT`, `--fee-levels 20,15,10,0` (total bps kedua leg; yang pertama = level utama),
`--latency-ms 1,5,10,25,50,100,250`, `--ref-latency-ms 10`, `--min-usd 50`.

Kecepatan terukur (container builder, 1,25 juta baris sintetis dengan campuran pesan seperti rekaman asli): 7,8 s, 68 MB,
≈ 160 ribu baris/s. 24 jam rekaman ≈ 78 juta baris.

## 2. Definisi

- **Episode** (simbol, beli di, jual di, level fee): terbuka selama `bid_jual / ask_beli − 1 − fee ≥ 0` dan
  `min(ukuran bid_jual, ukuran ask_beli) × ask_beli ≥ --min-usd`. Satu `bookTicker` Binance atau `books1` Bitget yang
  mengubah keadaan bisa membuka, mengubah, atau menutupnya.
- **Durasi**: dari update yang membuka sampai update yang menutup, dengan `recv_unix_ns` (stamp saat read socket, review
  C-12). **0 ms** = dibuka dan ditutup dalam satu read: urutannya pasti, jaraknya tidak diketahui; dihitung terpisah.
- **Dibuka oleh / ditutup oleh**: venue yang update-nya membuka atau menutup episode. Dibuka oleh Binance dan ditutup oleh
  Bitget = Bitget mengikuti Binance (pengganti uji lead-lag yang klaimnya ditarik di audit A-3, kali ini dari urutan
  kejadian, bukan dari umur data).
- **Capture[L]**: yang ditemui satu pasangan order yang tiba L ms setelah episode dibuka = net bps × ukuran $ **dari
  keadaan yang berlaku pada open + L**, atau nihil bila episode sudah tutup (L ≥ durasi). Optimistis: tidak ada pemain
  lain, kedua leg terisi di kutipan. Pesimistis: hanya level 1.
- **Putus**: saat koneksi mencatat `disconnect`/`stop`/`start`, kutipan venue dari koneksi itu dilupakan sampai data
  baru, dan episode yang terbuka ditutup sebagai `gap`. Kutipan basi tidak pernah menciptakan episode.
- **Keterlambatan feed** (PR #14): lag = waktu terima − stempel venue (Binance: `E` di stream trade, karena `bookTicker`
  spot tidak punya stempel; Bitget: `ts` di `books1`). Lag mentah ikut memuat selisih jam dua mesin, jadi yang dipakai
  adalah **kelebihan** di atas dasar = lag terkecil 10 menit terakhir. Episode berstatus **telat** bila saat dibuka salah
  satu venue > `--feed-lag-ms` (default 20) di atas dasarnya; **tidak diketahui** bila sampel terakhir venue itu > 2 s;
  selain itu **normal**. Stempel di luar −10 s…+60 s diabaikan (bukan bacaan jam). Laporan memberi capture dan $/hari
  untuk episode feed normal saja di samping semuanya.
- **Basis**: median selisih mid Binance vs Bitget, sampel 1 per detik per simbol (positif = Binance lebih mahal).

## 3. Hasil pertama (6 jam, 2026-11-17 02:19–08:22Z) dan apa yang diuji karenanya

- Fee 20 bps, L = 10 ms: ≈ $129/hari batas atas top-of-book; fee 15 → $221, fee 10 → $430 (fee variabel terbesar).
- SUI, NEAR binance→bitget: 100 % dibuka oleh Binance, **75 % ditutup oleh Binance sendiri** (lonjakan Binance yang
  kembali, bukan Bitget yang tertinggal), durasi p50 14–19 ms, ≈ 4 kejadian per simbol dalam 6 jam (sampel terlalu kecil).
- OP bitget→binance: 79 % dibuka oleh Bitget, p50 151 ms, net 6 bps, $336; basis OP paling lebar (−11…+8 bps).
- Uji cadence `books1` (jam lengkap terakhir, SUI/NEAR/OP/BTC): jarak antar pesan p10 ≈ 4 ms, p1 = 0 ms → **durasi tidak
  terkuantisasi 10 ms** (dugaan builder salah). Tetapi terima − `ts` Bitget p50 7–11 ms, **p99 57–77 ms**: sebanding
  dengan durasi episode, sehingga sebagian "kutipan basi" mungkin hanya basi di layar kita. Itu alasan kolom feed telat.

## 3b. Hasil 5,8 hari (2026-11-11 14:48Z → 11-17 09:59Z) dan keputusan

| Fee kedua leg | $/hari, L = 10 ms, semua | $/hari, L = 10 ms, feed normal |
|---|---|---|
| 20 bps | 68 | 11 |
| 15 bps | 177 | 24 |
| 10 bps | 531 | 67 |

- 162 episode/hari (fee 20). Sampel 6 jam sebelumnya melebih-lebihkan OP sekitar 23× (424 vs 18,6 per hari).
- Feed Binance stabil (kelebihan p99 4 ms). Feed Bitget: kelebihan p50 12 ms, p99 116 ms.
- Koin besar: 81–100 % episode dibuka saat feed Bitget telat (BTC 100 %, ETH 96 %, XRP 97 %, SOL 95 %).
- Pola tetap lonjakan Binance yang kembali sendiri (dibuka Binance 80–100 %, ditutup Bitget 10–30 %).
- $/hari didominasi segelintir episode (L = 100 ms > L = 50 ms).

**Kesimpulan builder: spot Binance ↔ Bitget dengan taker di kedua leg tidak layak** (batas atas ≈ $11/hari feed normal
sebelum pesaing, kegagalan order, dan inventori searah; VM ≈ $2,6/hari). Fee lebih menentukan daripada kecepatan
(10 bps ≈ 6× hasil 20 bps), maka langkah berikut: rekaman perp (fee jauh lebih rendah, tanpa transfer koin) dan funding
(`docs/STAGE2_RECORDER.md` §8). Keputusan final: merge PR oleh Jansen.

## 3c. Perp, 19 jam (2026-11-17 14:46Z → 11-18 09:59Z) dan perubahan laporan (PR #18)

- Fee 11 bps (taker Binance 5 + Bitget 6), L = 10 ms: $814/hari semua episode, **$244/hari feed normal**; fee 8: $1.650 /
  $564. Belum layak dipercaya: (1) di perp posisi harus ditutup, satu putaran penuh taker = 22 bps; (2) $/hari tidak
  monoton terhadap L, tanda segelintir episode besar; (3) banyak baris berisi 1 kejadian; (4) kelebihan lag feed Binance
  perp p99 266 ms (spot 4 ms).
- PR #18 menambah §2b per koin: episode/hari, **bergantian arah** (dari dua episode berurutan, berapa % arahnya berganti:
  tinggi = posisi bisa ditutup di episode berikutnya), $/hari semua dan feed normal, serta **porsi 10 episode terbesar**.
  Untuk perp jalankan dengan `--fee-levels 22,15,11,8` (22 = buka + tutup taker, 15 = buka taker + tutup maker).

## 4. Batas yang diketahui

- Hanya level 1 dan hanya 16 simbol rekaman (majors + mid cap). Koin ekor dari laporan scanner (INIT, CC, …) tidak
  direkam. Hasil cek manual 2026-11-17 untuk dua di antaranya: di Bitget, **penarikan INIT ditangguhkan** (satu-satunya
  jaringan) dan CC berlabel ditangguhkan; jadi baris laporan scanner `INIT bitget→binance` tidak bisa dieksekusi sebagai
  arbitrase antar-venue.
- Fee asumsi (tier dasar); tier Anda belum diverifikasi.
- Satu order per episode; tidak ada antrean, rate limit, atau penolakan order.
- Belum memakai depth (`depth20`, `books15`) dan trade. Itu langkah berikut bila level 1 menunjukkan sesuatu.

## 5. Tes

`tools/tests/test_pair_analysis.py` (50 tes, rekaman sintetis dalam format recorder). Mutation check: 10/10 mutan
(PR #13) + 10/10 (PR #14) + 14/14 (§2c, tinjauan 96 jam) tertangkap (lihat `docs/review/stage2/REGRESSION_LOG.md`).

## 3d. Perp, 96,2 jam (2026-11-18 11:45Z → 11-22 11:59Z), fee utama 22, L = 10 ms

- Pesan: Binance bookTicker 836,7 juta, Bitget books1 69,8 juta. Putus: binance-0 9×, binance-m0 2×, bitget-0 27×, bitget-1 13×.
- Feed Binance perp: kelebihan lag p50 1 ms, **p99 5 ms** (maks 13,7 s). Pada 19 jam pertama p99 266 ms; jadi lonjakan G-5
  khusus periode itu, bukan sifat feed. Feed Bitget: kelebihan p50 12 ms, p99 228 ms.
- 76–100 % episode dibuka saat feed telat (ETH 93 %, BTC 98–99 %).
- $/hari sekali per episode, semua simbol: $3.072 semua episode, **$522 feed normal** (L = 10); L = 25: $365; 50: $257;
  100: $195; 250: $43. Fee 15: $860; 11: $1.185; 8: $1.769 (feed normal).
- Per koin (feed normal): ETH $461,61, NEAR $21,73, OP $10,24; porsi 10 episode terbesar 66 % dari 420 episode.
  Satu kali silang bukan penutupan posisi: bandingkan dengan simulasi di `docs/STAGE2_PERP_STUDY.md` ($13,49/hari).
- Basis mid Binance − Bitget: p10–p90 antara −7,6 dan +14 bps; sebagian besar koin −2…+7 bps, OP +2…+14, WIF −7,6…0.

## 2c. Episode terbesar (tinjauan 2026-11-23)

Daftar 10 episode terbesar (level fee utama, feed normal, L referensi) dengan waktu buka, durasi, net saat buka dan net
maksimum, ukuran dan $ pada L. Dibuat untuk memeriksa apakah angka $/hari per koin (mis. ETH $461) bertumpu pada
beberapa kejadian besar; ditambah kalimat porsi episode terbesar tunggal.

## 3e. Perp, 168,9 jam (2026-11-23 11:05Z → 11-30 11:59Z) dan batas metode (B-14)

- Feed Binance perp: kelebihan lag p99 4 ms. Bitget: p50 15 ms, p99 252 ms (maks 60 s). Putus: bitget-0 16×.
- Satu kali silang, fee 22, L = 10 ms: $9.337/hari semua, $5.608 feed normal; ETH $4.285/hari (feed normal).
- **§2c membuktikan angka itu hitungan berlebih (B-14):** sepuluh episode ETH terbesar semuanya dalam 35 detik
  (23 Nov 13:55:54–13:56:29Z), dan dua di antaranya dibuka pada detik yang sama dengan ukuran ($112.467) dan net (37,0 bps)
  identik: likuiditas Bitget yang sama dihitung pada episode berurutan. Simulasi posisi (`perp_study`, satu posisi per koin,
  ≤ $1.000) memberi ETH $6,17 untuk minggu yang sama. Angka "$/hari sekali per episode" di alat ini adalah ukuran
  peluang kasar, **bukan** perkiraan pendapatan; untuk keputusan dipakai simulasi.
