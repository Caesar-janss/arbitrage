# Tahap 2 jalur 2 — maker di Bitget + hedge taker di Binance (`tools/maker_study.py`)

Pertanyaan: perp spatial gagal karena fee taker 22 bps per putaran dan pemain yang lebih cepat. **Apakah bot yang TIDAK
berlomba, yang memasang kutipan maker di Bitget dan meng-hedge setiap isi dengan taker di Binance (fee 2 + 5 = 7 bps
per isi), mendapat lebih banyak dari spread daripada yang hilang saat kutipannya yang basi diambil orang?** Dijawab dari
rekaman perp 13 hari yang sudah ada (`~/md_perp`, recorder dihentikan 2026-12-01).

## 1. Menjalankan (di md-tokyo)

```
cd ~/arbitrage && git pull
nohup nice -n 19 python3 tools/maker_study.py --data ~/md_perp --last-hours 168 > ~/maker168.txt 2> ~/maker168.log &
tail -1 ~/maker168.log      # progres tiap 5 juta pesan
```

Satu putaran menghitung semua kombinasi margin (`--margins-bps`, default 5,10,15,20,30) × latensi (`--latency-ms`,
default 10,25,50). Opsi: `--quote-usd 500` (ukuran kutipan per sisi), `--max-inv-usd 2000` (inventori per koin),
`--fee-maker-bg 2 --fee-taker-bn 5 --fee-taker-bg 6`, `--symbols`. Kecepatan kira-kira setara `pair_analysis` pada data
yang sama (perlu diukur di VM; perkiraan builder sering meleset).

## 2. Model

- Kutipan Bitget: bid = bid Binance × (1 − m), ask = ask Binance × (1 + m), dihitung ulang setiap top Binance berubah.
  Kutipan berlaku di Bitget **L ms setelah** kita melihat harga Binance-nya, jadi saat harga bergerak cepat kutipan lama
  masih terpasang (sumber adverse selection).
- Post-only: bid yang ≥ ask Bitget (ask yang ≤ bid Bitget) akan menyilang dan tidak dipasang.
- Waktu kejadian trade Bitget (di jam kita) = stempel venue + lantai lag feed Bitget (`FeedLag`). Trade sebelum ada sampel
  books1 dilewati dan dihitung.
- **Isi** (antrean tidak diketahui, jadi konservatif): trade taker yang **menembus** harga kita, atau **menyentuh** harga kita
  saat harga kita lebih baik dari harga terbaik Bitget di sisi itu (kita sendirian di puncak). Harga dalam toleransi
  relatif 1e-9 dianggap sama. Semua trade dalam satu pesan dipakai.
- Setelah isi: kita tahu saat pesan trade diterima. Sisi itu kosong sampai order baru berlaku (+L), dan hedge tiba di
  Binance +L: jual di bid (beli di ask) Binance yang berlaku saat itu. Top Binance yang lebih kecil dari hedge dihitung.
- Inventori per koin dibatasi; isi yang membesarkannya di atas batas dilewati.
- P&L = akuntansi kas dengan fee, ditambah menutup semua posisi tersisa di akhir sebagai taker di kedua venue.

**Tidak dimodelkan:** batas rate dan penolakan order, pengaruh order kita pada book, funding atas inventori, kedalaman
Binance di bawah level 1, pembulatan ke tick venue (< 0,02 bps di BTC; bisa ±1 bp di koin berharga rendah), dan sisi taker
Bitget yang belum diverifikasi di data kita.

## 3. Membaca laporan

- **Edge vs mid Binance saat isi**: positif = kita membeli di bawah atau menjual di atas harga wajar; negatif = kutipan basi
  kita diambil. Bila rata-ratanya negatif pada L realistis, strategi ini kalah oleh pemain cepat.
- **Net per isi** = setelah hedge dan fee 7 bps. **$ total** termasuk menutup sisa posisi.
- §1 juga menghitung pesan trade Bitget yang berisi lebih dari satu trade: itu menjawab B-15 (`perp_study` hanya membaca
  trade pertama).

## 4. Kriteria lanjut (usulan; keputusan Jansen)

Pada L ≥ 25 ms: $ total per hari di atas biaya infrastruktur dengan edge rata-rata positif, bertahan di sebagian besar hari
(§4), tidak bertumpu pada satu koin (§3). Bila tidak, jalur 2 ditutup.

## 5. Tes

`tools/tests/test_maker_study.py` (25 tes, rekaman sintetis dalam format recorder). Mutation 22/23 → 23/23 setelah tes sisi
ask, lalu 7/7 aturan isi setelah toleransi harga dan 2/2 jeda sisi ask (`docs/review/stage2/REGRESSION_LOG.md`).
