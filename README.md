# ArbEngine

Multi-Strategy Crypto Arbitrage Engine (Spatial + Funding Rate) — .NET 8 + PostgreSQL 16.

## Status
| Tahap | Isi | Dokumen |
|---|---|---|
| **Akhir** | **DITUTUP 2026-12-22** (keputusan Jansen): semua jalur Tahap 2 — spot/perp spatial, maker, funding silang venue, carry satu venue, IDR — gagal; uji ke depan dengan aturan dikunci rugi. md-tokyo dihapus | `docs/STAGE2_CONCLUSION.md` |
| 0 | Blueprint + skema PostgreSQL (8 migrasi, 124 assertion; V007/V008 = fix review) | `docs/ARCHITECTURE.md` |
| 1 ✅ | `Arb.Core`: pricing, order book seqlock, state machine, risk, inventory (323 test, 0 B/op hot path). Review 4 ronde: 33 laporan (Claude-R 20, ChatGPT 10 termasuk 4 duplikat, builder 3), semua S1/S2 di-fix dengan regression merah→hijau. **DITUTUP 2026-11-02 (persetujuan Jansen setelah recheck menyeluruh)** | `docs/STAGE1_CORE.md`, `docs/review/FINDINGS_LOG.md`, `docs/review/stage1/REGRESSION_LOG.md` |
| S0 ✅ | Probe latency 24 jam Tokyo vs Singapura → **opsi (a)**: spatial Binance ↔ Bitget dari Tokyo, Bybit untuk funding/hedge (merge PR #5 = keputusan Jansen) | `docs/S0_LATENCY_PROBE.md`, `docs/S0_RESULTS.md` |
| **2** | **Langkah 1 (sekarang): rekam market data Binance + Bitget di Tokyo, `python3 tools/md_recorder.py`** → langkah 2: ukur peluang nyata dari rekaman → baru adapter order entry; wajib membuktikan kewajiban I-1…I-3 (STAGE1_CORE §6.1) | `docs/STAGE2_RECORDER.md` |
| 2 (langkah 2) | Analisis rekaman Binance ↔ Bitget pada resolusi milidetik: episode silang setelah fee, durasi, siapa yang bergerak dulu, sisa peluang bila order tiba L ms kemudian, `python3 tools/pair_analysis.py` | `docs/STAGE2_PAIR_ANALYSIS.md` |
| 2 (langkah 3) | **Spot taker-taker: no-go** (5,8 hari: ≈ $11/hari batas atas pada feed normal, fee 20 bps). Rekam perp Binance USDⓈ-M + Bitget USDT-M + funding, `md_recorder.py --market perp` | `docs/STAGE2_PAIR_ANALYSIS.md` §3b, `docs/STAGE2_RECORDER.md` §8 |
| 2 (langkah 4) | Analisis funding Binance USDⓈ-M ↔ Bitget USDT-M dari rekaman perp: selisih funding per koin, hold/flip tanpa look-ahead, basis mark, `python3 tools/funding_analysis.py` | `docs/STAGE2_FUNDING.md` |
| 2 (langkah 5) | Bukti pesaing (apakah kutipan basi diambil orang lain, seberapa cepat) dan simulasi posisi perp yang membayar fee masuk dan keluar, `python3 tools/perp_study.py` | `docs/STAGE2_PERP_STUDY.md` |
| 2 (keputusan 2026-12-01) | **Perp spatial taker-taker: no-go** (7 hari: konsentrasi 37 %, pesaing lebih cepat di koin penghasil). Jalur baru: funding multi-venue, maker + hedge, exchange lokal IDR (±4 minggu) | `docs/STAGE2_PERP_STUDY.md` Keputusan, `docs/GAP_REVIEW_2026-11-18.md` §6 |
| 2 (jalur 3) | Exchange lokal IDR (Indodax) vs Binance spot: tiga leg taker lewat buku USDT/IDR lokal, episode, premi, status pasangan, `python3 tools/idr_scanner.py` | `docs/STAGE2_IDR_SCANNER.md` |
| 2 (jalur 2) | Maker di Bitget + hedge taker di Binance, disimulasikan di rekaman perp, `python3 tools/maker_study.py`. **Ditutup 2026-12-02**: semua konfigurasi rugi (adverse selection ±5 bps per isi) | `docs/STAGE2_MAKER_STUDY.md` |
| 2 (jalur 1) | Scanner funding semua perp USDT di Binance, Bitget, Bybit, OKX via REST tiap 60 s; laporan out-of-sample per koin × pasangan venue dan uji ke depan dengan aturan dikunci (`--forward-from`; `--carry1` untuk beli spot + short perp di satu venue), `python3 tools/funding_scanner.py` | `docs/STAGE2_FUNDING_SCANNER.md` |
| 2 (tinjauan) | Tinjauan celah menyeluruh: apa yang belum diukur/diverifikasi/dibangun, urutan dan usulan kriteria go | `docs/GAP_REVIEW_2026-11-18.md` |
| 2 (paralel, dihentikan 2026-11-17) | Spread scanner 8 venue (Binance, Bitget, Bybit, OKX, MEXC, Gate, KuCoin, Kraken), snapshot tiap 5 s: pasangan venue & koin mana yang selisihnya lolos fee dan bertahan, `python3 tools/spread_scanner.py` | `docs/STAGE2_SCANNER.md` |

## Struktur
```
ArbEngine.sln
Directory.Build.props        net8.0, nullable, C# 12; src/ → TreatWarningsAsErrors
Directory.Packages.props     versi paket terpusat (xunit 2.9.3, BDN 0.14.0)
src/Arb.Core/                Primitives · Instruments · MarketData · Pricing · Execution · Risk · Inventory
tests/Arb.Core.Tests/        xUnit — skenario kalkulasi, 1000PEPE, partial depth, kontrak SQL, seqlock, zero-alloc
tests/Arb.Benchmarks/        BenchmarkDotNet [MemoryDiagnoser]
db/migrations, db/tests      skema PostgreSQL + test skenario
docs/                        ARCHITECTURE.md, STAGE1_CORE.md
```

## Tim & review
Alur kerja tim (Jansen, Claude, ChatGPT; Gemini keluar 2026-10-27): `docs/TEAM_WORKFLOW.md`. Claude dan ChatGPT membaca repo
langsung; review dilakukan sebagai komentar di PR. Paket review satu-file hanya cadangan:
```bash
python3 tools/make_review_packet.py --profile chatgpt --stage "Tahap 1 (Arb.Core)"
```
Temuan dicatat di `docs/review/FINDINGS_LOG.md`.

## Push pertama ke GitHub (`Caesar-janss/arbitrage`)
```bash
git clone https://github.com/Caesar-janss/arbitrage.git && cd arbitrage
# repo masih kosong? buat main dulu:  git commit --allow-empty -m "init" && git push -u origin main
git checkout -b stage1/core
unzip -o ../ArbEngine_v0.2.1.zip && cp -r ArbEngine/. . && rm -rf ArbEngine   # README bawaan GitHub tertimpa
git add -A && git commit -m "Stage 1: Arb.Core, tests, benchmarks, DB schema, team workflow"
git push -u origin stage1/core
# buka PR stage1/core → main; CI (build, test, skema DB) jalan otomatis
```
Benchmark + gate 0 B/op: tab Actions → `ci` → Run workflow → centang `run_benchmarks`.

## Menjalankan
```bash
dotnet build ArbEngine.sln -c Release
dotnet test tests/Arb.Core.Tests -c Release
dotnet run -c Release --project tests/Arb.Benchmarks -- --filter '*'
PGHOST=localhost PGPORT=5432 PGUSER=postgres ./db/tests/run_tests.sh
```
Butuh .NET SDK 8.0+ (`global.json` roll-forward ke major terbaru) dan PostgreSQL ≥ 15.
