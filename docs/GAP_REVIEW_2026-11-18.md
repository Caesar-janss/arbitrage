# Tinjauan celah menyeluruh — 2026-11-18

Diminta Jansen: "cek secara keseluruhan di mana celah yang belum kita cek". Dokumen ini mendaftar **apa yang belum diukur,
belum diverifikasi, atau belum dibangun**, kenapa penting, cara mengeceknya, siapa yang bisa, dan prioritasnya. Sumber:
semua laporan Tahap 2, audit 2026-11-12, dan log temuan.

**Di mana kita berdiri (diperbarui 2026-12-01):** perp spatial **ditutup** setelah 7 hari (konsentrasi 37 %, pesaing
lebih cepat di koin penghasil; lihat `docs/STAGE2_PERP_STUDY.md` Keputusan). Jalur aktif: funding multi-venue
(`docs/STAGE2_FUNDING_SCANNER.md`), maker Bitget + hedge Binance (simulasi), exchange lokal IDR. Batas ±4 minggu.

**Sebelumnya (2026-11-23):** spot Binance ↔ Bitget taker-taker = no-go (5,8 hari, ≈ $11/hari batas
atas). Perp spatial: 96 jam, simulasi yang membayar penutupan memberi $13,49/hari (optimistis, 192 posisi, NEAR 44 %),
bukti pesaing lemah (23 % vs baseline 18 %); belum lolos kriteria durasi (≥ 7 hari) dan konsentrasi; belum gugur.
Funding: 118 jam, semua koin net negatif setelah fee 22 bps (terbaik OP 11,4 %/tahun bruto).

Prioritas: **T** = menentukan go/no-go, **S** = perlu sebelum uang sungguhan, **R** = perbaikan.

## 0. Status butir audit 2026-11-12

| Butir | Status 2026-11-18 |
|---|---|
| O-1 disk | **Selesai**: 200 GB; pemakaian riil perp ≈ 5–6 GB/hari (bukan 11) → cukup ≈ 4 minggu |
| O-2 repo publik | **Terbuka** (Jansen): mau privat; butuh deploy key read-only di VM sebelum diubah |
| O-3 `main` tanpa proteksi | **Terbuka** (Jansen): butuh GitHub Pro / Student Pack untuk repo privat |
| O-4 tanpa alarm | **Terbuka**: lihat G-22 |
| O-5 aturan Indonesia | **Terbuka**: lihat G-18; catatan: aplikasi KuCoin dan MEXC tidak bisa dibuka 2026-11-17 |
| O-6 fee asumsi | **Sebagian**: tier dasar terverifikasi dari halaman resmi (§3 G-20); tier akun belum |
| A-1 spot tidak netral | Tidak relevan lagi (spot no-go) |
| A-2 perp belum diukur | **Sebagian**: 19 jam, recorder perp berjalan |
| A-3 klaim lead-lag | Diganti ukuran "dibuka/ditutup oleh" |
| A-4 $/hari ≠ pendapatan | **Masih berlaku**; versi perp = biaya menutup posisi (G-1) |

## 1. Strategi dan pengukuran

| # | Celah | Kenapa penting | Cara cek | Siapa | Prio |
|---|---|---|---|---|---|
| G-1 | **Dijawab sebagian 2026-11-23 (§4b).** Biaya menutup posisi perp belum dimodelkan per posisi; laporan masih "sekali silang − fee" | Satu putaran penuh taker = 22 bps, bukan 11; bisa menghapus semua angka $/hari | Simulasi posisi di rekaman: buka di episode, tutup di episode arah sebaliknya atau saat batas waktu di harga pasar, hitung untung/rugi termasuk perubahan basis. Kolom "bergantian arah" (PR #18) memberi petunjuk pertama | builder | T |
| G-2 | Depth di bawah level 1 tidak dipakai (depth20 dan books15 sudah direkam) | Kapasitas per peluang dan slippage untuk ukuran > top-of-book | Hitung ukuran yang bisa diisi sampai net = 0 per episode | builder | R |
| G-3 | **Dijawab sebagian 2026-11-23 (§4b).** **Bukti pesaing** belum dicek | "Tersisa pada L ms" mengandaikan tak ada yang mengambil lebih dulu | Pasif, dari data yang sudah ada: apakah ada trade tercetak di harga basi venue tertinggal selama episode? Bila hampir selalu ada, peluang sudah diambil orang lain | builder | T |
| G-4 | Latensi **order** (kirim → ack → isi) belum pernah diukur; S0 hanya mengukur data pasar | Jendela 5–20 ms tidak berarti apa-apa bila order ke Bitget butuh 30–100 ms | Butuh API key + order kecil (atau testnet, yang latensinya tidak representatif) → jalur TEAM_WORKFLOW §6 | Jansen + builder | T |
| G-5 | Lonjakan keterlambatan feed Binance perp: kelebihan p99 266 ms (spot 4 ms); **pada 96 jam p99 5 ms, jadi khusus 19 jam pertama** | Episode saat Binance telat bisa semu; penyebab belum jelas (sumber stempel `aggTrade`/`bookTicker` vs antrean nyata) | Pecah keterlambatan per jenis stream dan per jam; bandingkan dengan beban | builder | R |
| G-6 | **Selesai 2026-11-19: chrony md-tokyo 3,45 µs lambat dari NTP, RMS 6,7 µs, stratum 3.** Sinkronisasi jam VM belum dicek | Durasi aman (satu jam), tetapi kelebihan lag mengandaikan offset jam stabil | `chronyc tracking` di VM (1 perintah) | Jansen | R |
| G-7 | Makna `ts` Bitget `books1` (waktu snapshot vs waktu kejadian) belum diverifikasi | Ukuran "feed telat" Bitget bergantung padanya | Dokumen Bitget + bandingkan `ts` dengan trade yang mengubah book | builder | R |
| G-8 | Ukuran sampel: perp 19 jam, funding 2 settlement | Sampel 6 jam spot dulu meleset sampai 23× | Biarkan rekaman berjalan; analisis ulang ≥ 21–22 Nov, keputusan ≥ 7 hari | waktu | T |
| G-9 | Hanya 15 koin pilihan tangan; perp lain tidak pernah dipindai | Peluang (dan funding ekstrem) sering di perp yang lebih liar | Scanner REST untuk semua perp USDT di kedua venue: selisih mid dan funding | builder | R |
| G-10 | Funding hanya 2 venue; Bybit/OKX (rencana awal Bybit untuk funding) dan carry spot↔perp tidak diukur | Selisih funding biasanya lebih besar bila venue lebih banyak; carry spot↔perp tidak butuh dua venue | Tambah Bybit/OKX ke recorder perp (funding saja, murah) | builder | R |
| G-11 | Net funding belum memasukkan basis saat buka/tutup | Basis p10–p90 ±5–15 bps ≈ funding berhari-hari | Simulasi posisi funding dengan mark nyata saat buka dan tutup | builder | T |
| G-12 | Semua data dari minggu yang tenang | Funding dan selisih harga sangat bergantung kondisi pasar | Jangan memutuskan dari satu rezim; teruskan rekaman melewati hari ramai | waktu | T |

## 2. Eksekusi dan risiko (belum ada kodenya)

| # | Celah | Kenapa penting | Cara cek | Siapa | Prio |
|---|---|---|---|---|---|
| G-13 | Minimum order dan ukuran langkah per simbol per venue vs modal $100 | Dengan $100 kemungkinan tidak bisa membuka pasangan ter-hedge yang sama ukurannya di dua venue | Ambil filter dari `exchangeInfo` (Binance) dan `contracts` (Bitget); hitung modal minimum per koin | builder | S |
| G-14 | Margin dan likuidasi dua leg di dua venue | Leg yang rugi bisa terlikuidasi di satu venue sementara untungnya ada di venue lain; rebalancing USDT antar venue butuh waktu dan biaya transfer | Kebijakan leverage, simulasi gerak harga ekstrem, ukur waktu/biaya transfer USDT per jaringan | builder + Jansen | S |
| G-15 | Batas rate dan aturan API trading per venue | Bisa membatasi frekuensi order atau melarang pola tertentu | Dokumen resmi; catat batas per menit/detik | builder | S |
| G-16 | Risiko satu leg gagal (legging) | Risiko eksekusi utama arbitrase dua venue | Rancang aturan: bila leg kedua gagal, tutup atau hedge dalam batas waktu; uji di simulasi | builder | S |
| G-17 | Inti C# Tahap 1 belum diaudit ulang dan belum mengenal perp (posisi, funding, margin) | Semua pengukuran Tahap 2 di Python; eksekusi nyata akan lewat inti C# | Audit ulang + desain tambahan perp sebelum Tahap 3 | builder | S |

## 3. Legal, akun, biaya

| # | Celah | Kenapa penting | Cara cek | Siapa | Prio |
|---|---|---|---|---|---|
| G-18 | Legalitas dan akses Binance/Bitget (dan API dari server Tokyo) untuk penduduk Indonesia; pajak kripto. **2026-12-11: PMK 50/2025 — PPh 22 final 0,21 % (exchange dalam negeri) / 1 % (luar negeri, setor sendiri bila belum ada pemungut), termasuk barter (B-21). Pertanyaan ke konsultan: (1) perp di exchange luar negeri kena 1 % per transaksi atau PPh atas laba? (2) tukar USDT → koin di exchange luar negeri = jual? (3) kewajiban setor sendiri per transaksi?** | Bisa membatalkan venue atau menambah biaya per transaksi | Riset sumber resmi (OJK, ketentuan exchange); bukan nasihat hukum | Jansen (builder bisa riset awal) | S |
| G-19 | Keamanan API: sub-account, key trade-only, withdraw OFF, whitelist IP; IP eksternal VM **terkonfirmasi Ephemeral (35.243.90.225, 2026-11-19; berganti 34.180.88.255 setelah VM dihentikan
untuk ganti tipe 2026-12-09 — bukti bahwa whitelist pada IP ephemeral pasti rusak)**, reservasi IP statis belum dilakukan | Whitelist rusak setelah VM berhenti/menyala; key tanpa whitelist berisiko | Console GCP: cek tipe IP, reservasi IP statis (biaya kecil) sebelum membuat key | Jansen | S |
| G-20 | **Tier fee akun** (spot, futures, maker/taker, diskon BNB/BGB) | Variabel terbesar di semua tabel. Dasar terverifikasi 2026-11-18: Binance USDⓈ-M maker 0,02 % / taker 0,05 % (BNB −10 %); Bitget futures maker 0,02 % / taker 0,06 %; Bitget spot 0,1 % (BGB 0,08 %) | Screenshot halaman fee akun | Jansen | T |
| G-21 | Anggaran: credit GCP ≈ US$300 sampai 10 Feb 2027; md-tokyo ≈ US$75–80 + disk ≈ US$10–12 + reuztiz ≈ US$40 per bulan | Credit habis kira-kira akhir Januari; pengingat billing mingguan belum dibuat ulang | Keputusan: pengingat ulang; batas waktu Tahap 2 | Jansen | R |

## 4. Operasi dan keamanan

| # | Celah | Kenapa penting | Cara cek | Siapa | Prio |
|---|---|---|---|---|---|
| G-22 | Tidak ada alarm bila recorder berhenti (O-4) | Berhenti diam-diam = hari data hilang | Alert GCP Monitoring (proses/log) atau `OnFailure=` systemd + notifikasi | builder + Jansen | R |
| G-23 | Repo publik, `main` tanpa proteksi (O-2, O-3) | Strategi terbaca publik; push tanpa CI mungkin | Deploy key di VM → privat → branch protection | Jansen | R |
| G-24 | Data rekaman hanya di satu disk, tanpa snapshot | Kerusakan disk = semua data hilang | Snapshot schedule disk (murah) | Jansen | R |
| G-25 | PR #12–#18 belum direviu ChatGPT (reviewer) | Keputusan go/no-go diambil dari kode yang hanya diperiksa builder | Paket reviu untuk ChatGPT: alat analisis dan perbaikan B-13 | Jansen (kirim) | R |
| G-26 | Data spot lama (~25 GB) dan scanner: simpan atau hapus | Ruang disk | Putuskan setelah analisis perp selesai | Jansen | R |

## 4b. Pembaruan

- 2026-11-18: alat untuk **G-1** dan **G-3** dibangun (`tools/perp_study.py`, `docs/STAGE2_PERP_STUDY.md`); hasil menunggu
  data ≥ 48 jam.
- 2026-11-19: **G-6 selesai** (chrony md-tokyo 3,45 µs, RMS 6,7 µs). **G-19**: IP eksternal md-tokyo Ephemeral. Akun
  Jansen bukan VIP; screenshot tier fee belum dikirim (G-20 terbuka). Pratinjau 36,9 jam: 14 posisi, $3,48/hari.
- 2026-11-22/23: run 96 jam (`perp_study`, `pair_analysis`, `funding_analysis`; rincian di `docs/STAGE2_PERP_STUDY.md`,
  `docs/STAGE2_PAIR_ANALYSIS.md` §3d, `docs/STAGE2_FUNDING.md` §4b).

### Penilaian terhadap kriteria go perp (2026-11-23, keputusan tetap pada Jansen)

| Kriteria | Hasil 96 jam | Status |
|---|---|---|
| Net simulasi ≥ ±$8/hari (3× biaya infrastruktur) | $13,49/hari, optimistis | lolos nominal |
| Hanya feed normal, L ≥ 10 ms | ya, L = 10 ms | lolos; L = 10 ms optimistis dari Tokyo (G-4 belum terukur) |
| Bukti pesaing rendah | 23 % vs baseline 18 %; ≤ 10 ms hanya 5 % | lolos, lemah (pratinjau 36 jam sempat 39 %) |
| ≥ 7 hari, bukan satu rezim | 4 hari | **belum** |
| 10 posisi terbesar < 30 % | tidak dilaporkan; per koin NEAR 44 %, tiga koin 70 % | **belum dinilai** (PR ini menambah laporan) |

Langkah A (disepakati 2026-11-23): tambah rincian per hari, porsi 10 posisi terbesar, sensitivitas L = 10/25/50 ms, dan
daftar episode terbesar (menjelaskan selisih ETH $461/hari di `pair_analysis` vs 3 posisi di simulasi); jalankan ulang
pada data 7 hari (≥ 24–25 Nov). Setelah itu: B (ukur latensi dan isi order nyata, G-4, butuh riset legal G-18) atau C
(tutup perp spatial seperti spot).

## 5. Urutan yang disarankan

1. **Jansen, ±10 menit:** screenshot tier fee (G-20); `chronyc tracking` (G-6); cek tipe IP eksternal VM (G-19).
2. **Builder, pada data yang sudah ada:** G-3 (bukti pesaing), G-1 (simulasi posisi termasuk penutupan), G-11 (funding + basis), G-5.
3. **Waktu:** rekaman berjalan sampai ≥ 21–22 Nov; analisis ulang semua laporan.
4. **Jansen:** G-18 (aturan Indonesia), G-23, G-22, G-24.
5. Hanya bila langkah 2–3 menunjukkan net positif yang kuat: G-13, G-14, G-16, G-17, lalu G-4 lewat TEAM_WORKFLOW §6.

**Usulan kriteria go untuk perp** (keputusan Jansen): setelah biaya penutupan, hanya episode feed normal, pada L ≥ 10 ms,
dengan bukti pesaing rendah (G-3), selama ≥ 7 hari dan bukan satu rezim pasar saja: net simulasi ≥ 3× biaya infrastruktur
(≈ $8/hari) dengan modal yang Anda siap pakai, dan porsi 10 episode terbesar < 30 %. Bila tidak tercapai, perp spatial
ditutup seperti spot, dan sisa jalur adalah funding/carry (rendah, stabil, bergantung kondisi pasar).

## 6. Keputusan 2026-12-01 dan jalur baru

- Run 7 hari (`perp_study` 168,9 jam): $18,73 / $11,00 / $8,42 per hari pada L = 10 / 25 / 50 ms; 81 % dari dua kejadian;
  10 posisi terbesar 37 %; OP (52 % dari total) diambil pesaing dengan p50 7,5 ms. Kriteria konsentrasi dan pesaing gagal →
  **perp spatial ditutup**.
- `pair_analysis` "$/hari sekali per episode" menghitung likuiditas yang sama berulang (B-14): bukan ukuran pendapatan.
- Funding 13,6 hari: hanya OP net positif (+19,8 bps setelah fee, ±11 %/tahun bruto), konsisten dengan 4 hari sebelumnya.
- Jansen memilih: **(1)** scanner funding semua perp USDT di Binance, Bitget, Bybit, OKX (akun KYC ada di keempatnya);
  **(2)** simulasi maker Bitget + hedge taker Binance di rekaman 13 hari (data `~/md_perp` disimpan sampai selesai);
  **(3)** exchange lokal IDR vs global (belum ada akun lokal; pengukuran memakai data publik).
- Recorder perp dihentikan saat scanner funding terpasang (disk penuh ±13 Des pada ±6,5 GB/hari). `~/md` (spot, 17 GB)
  boleh dihapus setelah jalur 2 selesai (G-26).
- 2026-12-01: scanner funding terpasang setelah `--probe` OK di keempat venue (OKX terverifikasi oleh probe). Alat jalur 2
  `tools/maker_study.py` (`docs/STAGE2_MAKER_STUDY.md`). Temuan terbuka B-15: `perp_study` hanya membaca trade pertama
  per push Bitget; `maker_study` §1 mengukurnya.
- 2026-12-01: alat jalur 3 `tools/idr_scanner.py` (Indodax vs Binance spot; `docs/STAGE2_IDR_SCANNER.md`). Pintu tidak
  punya API trading untuk akun biasa; Jansen belum punya akun lokal (tidak dibutuhkan untuk pengukuran).
- 2026-12-02: **jalur 2 ditutup** (`maker_study` 168 jam: semua 15 konfigurasi margin × latensi rugi; edge saat isi
  positif tetapi ±5 bps hilang ke adverse selection sebelum hedge; `docs/STAGE2_MAKER_STUDY.md` §6). B-15 terkonfirmasi
  (34 % pesan trade Bitget berisi > 1 trade) dan memperkuat penutupan perp spatial. Jalur aktif: 1 (funding) dan 3 (IDR).
- Kriteria berhenti: tanpa net positif pada **hari biasa** di atas biaya infrastruktur dalam ±4 minggu, proyek dihentikan.
- 2026-12-07: laporan funding 150,6 jam (`docs/STAGE2_FUNDING_SCANNER.md` §8) dan IDR 128,2 jam
  (`docs/STAGE2_IDR_SCANNER.md` §7). Funding: 70 pasangan lolos kriteria kasar, tetapi paruh 2 ±3 hari dan diurutkan
  menurut paruh 2. IDR: semua p50 negatif; positif besar serentak di banyak koin → dugaan kutipan basi.
- 2026-12-09: md-tokyo diturunkan ke **e2-small** (2 GB, 1 core berbagi) karena recorder perp sudah berhenti dan hanya
  dua scanner REST yang berjalan; kedua service aktif kembali, IP eksternal berganti ke 34.180.88.255 (G-19).
- 2026-12-09: B-16 (periode funding dari jarak label; bps/hari pasangan Binance bisa 2× di laporan lama), B-17 (teks
  biaya masuk). Uji ke depan funding dengan aturan dikunci, titik potong 2026-12-07T15:00Z
  (`docs/STAGE2_FUNDING_SCANNER.md` §9); uji artefak IDR (`docs/STAGE2_IDR_SCANNER.md` §8). Keputusan jalur 1 dan 3
  ±14–21 Des; bila funding lolos → VM kecil baru dengan IP statis sebelum API key; bila tidak → md-tokyo dihapus.
- 2026-12-11: laporan funding 234,6 jam (`docs/STAGE2_FUNDING_SCANNER.md` §8). B-19 (nama bentrok: Binance CAT perp saham vs
  1000CAT, 641 dari 670 terlewat; koin seperti itu bisa lolos seleksi uji ke depan) dan B-20 (respons basi → settlement
  terhitung dua kali) diperbaiki sebelum laporan uji ke depan pertama. Setelah merge: `sudo systemctl restart
  funding-scanner` (parser berubah).
- 2026-12-11: Jansen mendelegasikan ("anda pilihkan") → **carry satu venue (beli spot + short perp) diukur sekarang**,
  paralel dengan uji ke depan §9: scanner merekam spot keempat venue; uji ke depan carry dengan aturan dan titik potong
  2026-12-14T00:00Z dikunci 2026-12-11 (`docs/STAGE2_FUNDING_SCANNER.md` §10). Wajib sebelum 14 Des 00:00Z: merge, `--probe`
  (spot OKX `volCcy24h` belum terverifikasi), restart funding-scanner. Keputusan carry ±21 Des.
- 2026-12-11: jalur 3 — lonjakan IDR terbukti premi lokal (kurs koin dalam rupiah, bukan data basi) dan bertahan pada
  skenario pajak penuh untuk BTC (±5 episode/hari). Perekam kedalaman Indodax dan laporan kapasitas ditambahkan
  (`docs/STAGE2_IDR_SCANNER.md` §9–10); keputusan ±21 Des. Pajak (B-21) kini bagian dari kriteria semua jalur.
- 2026-12-18: **uji ke depan funding silang venue gagal** (−$1,51 pada $1.000 dalam 10,5 hari sebelum likuidasi; tiga leg
  short naik > 120 % → terlikuidasi pada 1×, B-22) dan **kapasitas IDR terlalu kecil** ($7,75/hari tanpa pajak, $0,18/hari
  dengan pajak, batas atas). Usulan: jalur 1 silang venue dan jalur 3 ditutup; carry satu venue dinilai 2026-12-21. Bila
  carry juga gagal → proyek berhenti sesuai batas 2026-12-29: hentikan scanner, simpan laporan dan dokumen, hapus md-tokyo
  (reuztiz tidak disentuh).
- 2026-12-22: uji ke depan terakhir gagal (silang venue −$5,33 / −$74,60 dengan likuidasi; carry satu venue −$0,19 /
  −$35,61). **Jansen: proyek ditutup; md-tokyo dihapus beserta disk** (`docs/STAGE2_CONCLUSION.md`). G-18 (pajak) dan G-19
  (IP statis, API key) tidak lagi diperlukan; G-20 (tier fee) tidak relevan; G-23 (repo privat) tetap disarankan.
