# Uji sekali: pertumbuhan pengguna + trend

## Aturan (dikunci 2026-12-29, sebelum data setelah 2026-05-23 dibaca)
Tiap penutupan Senin UTC, dari 22 koin: ambil seperempat dengan pertumbuhan alamat aktif tertinggi (rata-rata 30 hari / 180
hari), bobot sama, masing-masing dikali sinyal trend dan ukuran volatilitas dari `trend_paper`; sisanya kas. Beli saja, terisi
di penutupan berikutnya, biaya 15 bps.

## Kriteria (dikunci)
Periode 2026-05-24 dan seterusnya. **Gagal** bila tidak mengalahkan trend BTC+ETH, atau turun > 30 %. Gagal = ide dicoret,
tanpa varian baru. Lolos bukan bukti profit: masuk uji kertas mingguan, bukan uang sungguhan.

## Bukti awal dan kelemahannya
2022–Mei 2026: +23 % per tahun, turun terdalam −22 %; trend BTC+ETH +16,1 % / −25 %. Tetapi gabungan ini dicoba **setelah**
hasil pertama terlihat, dari belasan percobaan; tanpa saringan trend dan tanpa ZEC dan TRX hasilnya −5,6 % per tahun; 2016–2021 jauh lebih
lemah; daftar koin bias ke yang bertahan.

## Data
Coin Metrics Community API (`PriceUSD`, `AdrActCnt`), tanpa kunci, lisensi CC BY-NC (non-komersial). Angka alamat bisa direvisi
penyedia setelah tanggalnya, jadi hasil bisa sedikit terlalu bagus. Kurang dari 12 koin punya data → uji berhenti (merah).
