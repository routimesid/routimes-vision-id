# ROUTIMES VISION ID

Aplikasi desktop pengenalan pelari berbasis kamera untuk lomba lari, trail, dan kegiatan komunitas.

Pelari tidak perlu memakai chip elektronik. Cukup kenakan nomor khusus yang dicetak seperti nomor dada biasa. Saat pelari melewati gerbang finis atau titik pemeriksaan, kamera mengenali nomor itu dan mengenali siapa pelarinya. Dari pengenalan itu, pencatatan waktu, bukti lintasan berupa foto, dan tampilan siaran berjalan sekaligus dalam satu aplikasi.

Penjelasan lengkap dan ramah pembaca ada di [ABOUT.md](ABOUT.md).

## Quick Start

```powershell
python run.py
```

Mode CLI:

```powershell
python -m timing_studio.cli --help
```

Kebutuhan: Python 3.11+, dependensi di `pyproject.toml` (PySide6, OpenCV, MediaPipe, NumPy, Pillow).

## Kamus Marker

Rilis ini dibekali kamus `data/dict_6x6.json` berisi **1.000 marker** (grid 6x6, jarak Hamming minimum 7), cukup untuk lomba komunitas dan fun run.

Event Anda pesertanya lebih dari 1.000? Kamus yang lebih besar tersedia. Hubungi kami dan ceritakan kebutuhan event Anda, kami senang mendengar dan belajar dari pemakaian di lapangan.

## Architecture

- `src/timing_studio/domain/`: Dataclass domain murni.
- `src/timing_studio/persistence/`: Database SQLite WAL, skema dan seeding, repository, importer data lama.
- `src/timing_studio/vision/`: Kamus marker 6x6 dengan pencarian O(1) dan fallback Hamming, detektor dua lintasan, pelacak, dan renderer AR/debug.
- `src/timing_studio/services/`: Penilai gerbang pencatatan waktu, layanan tangkap/rekam, isyarat audio, penandaan foto luring, dan unggah Google Drive.
- `src/timing_studio/ui/`: Antarmuka studio siaran gelap PySide6 dan jalur pemrosesan QThread.

## License

MIT. Lihat [LICENSE](LICENSE).
