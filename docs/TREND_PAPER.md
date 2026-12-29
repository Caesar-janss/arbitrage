# Trend BTC+ETH: uji kertas (mulai 2026-12-24)

Proyek terpisah dari arbitrase (yang ditutup). Ini mengambil risiko arah pasar, bukan arbitrase. Tanpa API key dan order.

## Aturan (dikunci 2026-12-24, sebelum harga sesudah 2026-05-23 dibaca)
Setiap penutupan Senin (UTC), per koin: bobot = 1/2 × porsi lookback {30, 60, 120} hari yang naik × min(1, 40 % ÷
volatilitas 60 hari); sisanya kas. Diisi di penutupan hari berikutnya. Biaya 15 bps dari nilai yang diperdagangkan. Pajak
belum termasuk.

## Bukti awal (Coin Metrics harian, 22 koin, sampai 2026-05-23)
| | 2022+ per tahun | Sharpe | Turun terdalam |
|---|---|---|---|
| Trend BTC+ETH | +16,1 % | 0,73 | −25 % |
| BTC, ukuran diatur volatilitas | +15,3 % | 0,55 | −52 % |
| BTC beli & tahan | +12,1 % | 0,48 | −67 % |

- PBO (CSCV, 16 blok): 47 % untuk pilihan lookback → memilih parameter terbaik hampir tidak berguna; aturan tidak dioptimasi.
- Deflated Sharpe (22 percobaan): 75 % pada 2016–2026, 38 % pada 2022–2026 → belum terbukti.
- Reality Check terhadap BTC yang ukurannya diatur: p = 0,88 → **tidak ada bukti mengalahkan BTC**. Nilainya di
  pengurangan penurunan.
- Batas: daftar koin bias ke yang bertahan; pajak +0,21 % jual (lokal) atau 1 % per sisi (luar negeri) menurunkan
  +16,1 % ke ±14,6 % atau ±9,1 % per tahun.

## Kriteria (dikunci)
Gagal bila sejak 2026-05-24 tertinggal > 10 poin dari BTC yang ukurannya diatur, atau turun > 30 %. Lolos bukan bukti
profit. Tidak ada uang sungguhan sebelum paper trading 6 bulan (±2027-06-24), jawaban pajak (G-18), dan keputusan Jansen.
Mengubah aturan = nama baru dan tanggal mulai baru.

## Menjalankan
GitHub → Actions → `trend-paper` → Run workflow; otomatis tiap Selasa 01:37 UTC. Hasil di ringkasan run. Lokal:
`python3 tools/trend_paper.py`. Data Coinbase, dicocokkan dengan Kraken (beda > 2 % atau hari hilang → berhenti).

## Hasil pertama (2026-05-24 → 2026-12-27, 218 hari yang belum pernah dilihat)
Trend +1,1 % (turun terdalam −16,0 %); BTC ukuran diatur −35,8 % (−50,0 %); BTC beli & tahan −35,7 % (−50,3 %). Lolos kedua
batas. Sebelum pajak; pasar jatuh adalah kondisi terbaik bagi aturan ini, jadi bukan bukti profit.

## Pantauan funding (sejak 2026-12-29)
`tools/funding_watch.py`, workflow yang sama: funding BTC/ETH yang sudah settle 30 hari terakhir di OKX dan Bitget. Bila ≥ 20 %
per tahun dan positif ≥ 80 % settlement → satu issue GitHub dibuka untuk meninjau carry. Bukan sinyal beli: fee, pajak (G-18),
dan margin untuk lonjakan harga tetap harus dihitung dulu.
