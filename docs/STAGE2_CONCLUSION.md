# Tahap 2 — kesimpulan: proyek ditutup (2026-12-22)

## Keputusan

Jansen, 2026-12-22: **proyek ditutup**, sesuai aturan yang disepakati 2026-12-01 (berhenti bila sampai 29 Des tidak ada
untung bersih pada hari biasa di atas biaya infrastruktur). VM md-tokyo dihapus beserta disknya; data mentah tidak
disimpan. Angka kunci dan laporan ada di dokumen ini dan di `docs/STAGE2_*.md`.

## Hasil per jalur

| Jalur | Pertanyaan | Hasil | Akar masalah | Rincian |
|---|---|---|---|---|
| Spot spatial Binance ↔ Bitget | selisih harga antar venue setelah fee taker | tidak layak | selisih sesudah fee jarang dan singkat; pemain lebih cepat | `STAGE2_PAIR_ANALYSIS.md`, `STAGE2_SCANNER.md` |
| Perp spatial | sama, di perpetual | tidak layak (7 hari) | untung terkonsentrasi (10 posisi teratas ±37 %), persaingan latensi | `STAGE2_PERP_STUDY.md` |
| Maker Bitget + hedge Binance | pasang order maker, hedge taker | semua konfigurasi rugi | adverse selection ±5 bps: order terisi tepat sebelum harga bergerak melawan | `STAGE2_MAKER_STUDY.md` |
| Funding silang venue | short venue funding tinggi, long venue rendah | uji ke depan 14,5 hari: **−$5,33** pada $1.000 tanpa likuidasi; **−$74,60** (leg long ditahan) / **−$12,43** (ditutup) dengan likuidasi leg short 1× | funding tinggi = short padat = squeeze: 3 dari 10 leg short naik > 120 % (FIGHT, RIVER, BTW, semuanya 2026-12-11); BTW funding berbalik −1.412 bps | `STAGE2_FUNDING_SCANNER.md` §9, §11–12 |
| Carry satu venue | beli spot + short perp di exchange yang sama | uji ke depan 8,1 hari: **−$0,19** tanpa likuidasi; **−$35,61** / **−$12,54** dengan likuidasi | pasar turun → funding seleksi 1,8–12 bps/hari, di bawah fee 30 bps; funding berbalik (EDEN −1.318 bps, PI −198); INIT +121 % → likuidasi | `STAGE2_FUNDING_SCANNER.md` §10, §12 |
| IDR Indodax ↔ Binance | premi harga rupiah | premi nyata (bukan data basi) tetapi kapasitas **≤ $7,75/hari** tanpa pajak, **$0,18/hari** dengan pajak (6,8 hari kedalaman, batas atas) | di belakang harga teratas hampir tidak ada ukuran; pajak PMK 50/2025 | `STAGE2_IDR_SCANNER.md` §7–11 |

Semua uji ke depan memakai aturan pemilihan yang dikunci sebelum data evaluasinya ada; tidak ada aturan yang diubah
sesudah melihat hasil.

## Akar masalah lintas jalur

1. **Kecepatan.** Selisih harga yang nyata hilang dalam milidetik; akun retail dari VM umum kalah dari pelaku yang
   co-located.
2. **Fee tier dasar.** 22–50 bps per putaran memakan hampir semua selisih yang tersisa.
3. **Adverse selection.** Order pasif terisi justru ketika informasi bergerak melawan.
4. **Funding adalah premi risiko, bukan uang gratis.** Funding tertinggi muncul di koin dengan posisi short paling padat;
   squeeze, funding berbalik, dan settlement yang dipercepat menghapus akumulasi berminggu-minggu dalam satu hari.
5. **Kapasitas tipis.** Premi lokal IDR ada, tetapi hanya di ukuran kecil; pelaku lokal mengambil sisanya.
6. **Pajak** (B-21). PMK 50/2025: PPh 22 final 0,21 % atas penjualan di exchange dalam negeri, 1 % di exchange luar
   negeri; penerapan pada perp belum dijawab konsultan.

## Yang dibangun dan bisa dipakai ulang

- `Arb.Core` (.NET 8; .NET 8 berakhir dukungan 2026-11-10 → bila dipakai lagi, pindah ke .NET 10 LTS dulu).
- `tools/`: perekam market data, scanner spread, analisis pasangan, studi perp dan maker, scanner funding (out-of-sample,
  uji ke depan dengan aturan dikunci, carry satu venue, skenario likuidasi), scanner IDR (uji artefak, kapasitas dari
  kedalaman, opsi pajak).
- Metode: aturan dikunci sebelum data evaluasi; uji ke depan; tes merah dulu lalu mutation; temuan B-1 … B-22 dengan
  bukti di `docs/review/FINDINGS_LOG.md`.

## Syarat bila suatu saat ingin dibuka lagi (bukan rencana)

- Spatial / maker: tier fee VIP atau rebate maker, dan akses latensi yang setara pelaku besar.
- Funding: rezim funding positif yang lebar dan bertahan di koin besar (bukan koin baru listing), margin cadangan untuk
  gerak > 100 %, dan jawaban konsultan atas tiga pertanyaan pajak (G-18).
- IDR: kapasitas di belakang harga teratas yang terukur jauh di atas biaya operasi dan pajak.
- Selalu: aturan baru dikunci dulu, lalu uji ke depan pada data baru — bukan peringkat dari data lama.

## Infrastruktur yang dibongkar (2026-12-22)

- md-tokyo (GCP asia-northeast1-a, e2-small, disk 200 GB, IP ephemeral 34.180.88.255): dihapus beserta disk; service
  `funding-scanner` dan `idr-scanner` berhenti bersama VM. VM lain di project (reuztiz) tidak disentuh.
- Checklist sesudah hapus: tidak ada disk, snapshot, atau IP statis yang tertinggal; deploy key md-tokyo (bila ada)
  dicabut dari pengaturan repo; API key exchange untuk proyek ini (bila pernah dibuat) dihapus di exchange.
