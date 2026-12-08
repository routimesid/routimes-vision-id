# ROUTIMES VISION ID

Bayangkan garis finis pada pagi hari lomba.

Seorang pelari melintas. Tidak ada chip di sepatunya, tidak ada karpet sensor di bawah kakinya. Di dadanya hanya selembar nomor yang dicetak di kertas biasa. Sebuah kamera yang dipasang di gerbang melihat nomor itu, mengenalinya, dan dalam sekejap nama pelari muncul di layar siaran, waktunya tercatat, dan fotonya saat melintas tersimpan sebagai bukti.

Itulah ROUTIMES VISION ID: aplikasi desktop yang mengenali pelari lewat kamera, dari nomor khusus yang ia kenakan.

<img src="docs/images/contoh-bib.png" alt="Contoh nomor pelari ROUTIMES VISION ID" width="480">

## Kenapa alat ini ada

Pencatatan waktu otomatis selama ini berarti sistem chip. Sistem itu bagus, tetapi biayanya mengikuti setiap pelari: perangkat pembaca, chip, dan operasionalnya. Untuk lomba komunitas, lomba lokal, dan penyelenggara yang baru bertumbuh, biaya itu sering menjadi beban terbesar sesudah rute dan konsumsi.

Pilihan murahnya adalah mencatat manual. Murah, tetapi melelahkan, dan mulai berantakan tepat pada momen terpenting: ketika pelari datang bergerombol di garis finis.

VISION ID mengambil jalan tengah. Nomornya dicetak sendiri, bisa dicetak ulang kapan saja, tidak ada chip yang harus dikumpulkan kembali sesudah lomba, dan tidak ada biaya per pelari yang menggantung setiap kali lomba digelar.

## Yang dikerjakan satu kamera di gerbang

Karena intinya mengenali pelari, bukan sekadar menekan tombol jam, satu kamera menyelesaikan beberapa pekerjaan sekaligus:

- **Mencatat waktu** di garis start, titik pemeriksaan, dan garis finis, lengkap dengan waktu tempuh dan kecepatan rata-rata setiap pelari.
- **Menyimpan bukti lintasan**: foto pelari tepat saat ia melintasi titik yang wajib ia lewati.
- **Menyiarkan nama pelari** yang sedang melintas ke layar penonton, lewat jendela keluaran siaran tersendiri.
- **Menandai foto lomba secara luring**: sesudah lomba, tumpukan foto dari fotografer bisa dipindai dan setiap foto terhubung ke pelarinya dari nomor yang terbaca.
- **Mengelola pelari dan titik gerbang** dalam satu tempat, termasuk memasukkan daftar pelari dari berkas tabel dan mengunduh hasil sebagai berkas tabel.

> **Tangkapan layar menyusul.** Tiga jendela utama aplikasi akan tampil di sini begitu tangkapan layarnya tersedia: ruang kendali saat lomba berjalan, tampilan siaran yang dilihat penonton, dan jendela penandaan foto sesudah lomba.

<!-- Slot screenshot, aktifkan sesudah berkasnya ditaruh di docs/images/:
![Ruang kendali utama](docs/images/screenshot-utama.png)
![Keluaran siaran](docs/images/screenshot-siaran.png)
![Penandaan foto](docs/images/screenshot-foto.png)
-->

## Cara kerjanya

1. **Setiap pelari mendapat nomor khusus.** Di sisi kiri nomor ada pola kotak hitam putih. Pola itulah yang dibaca kamera. Setiap pola berbeda untuk setiap pelari, dan dirancang tetap terbaca dari berbagai sudut, jarak, dan kondisi cahaya lapangan.
2. **Kamera dipasang di gerbang.** Di garis start, garis finis, atau titik pemeriksaan di tengah rute. Satu kamera untuk satu titik.
3. **Kamera mengenali pelari yang lewat.** Bacaan yang belum yakin tidak dicatat. Sistem menunggu sampai benar-benar yakin, baru menulis nama dan waktu. Lebih baik terlambat sedetik daripada salah orang.
4. **Hasilnya langsung terlihat.** Waktu tampil saat itu juga, catatan tersimpan, dan sesudah lomba semua hasil bisa diunduh untuk diolah lebih lanjut.

![Pola pada nomor pelari](docs/images/contoh-marker.png)

## Seberapa tahan salah baca?

Pola pada nomor dibangun dari kamus 6x6 dengan jarak antar pola yang lebar. Dalam angka teknis: jarak Hamming minimum 7, artinya sampai **3 sel pola yang salah baca pun masih bisa dikoreksi** dan pelari tetap dikenali dengan benar. Sel yang kotor, nomor yang terlipat, cetakan yang kurang sempurna, dan cahaya yang kurang bersahabat adalah makanan sehari-hari lomba lapangan, dan di situlah jarak ini bekerja.

Kamus yang terbawa dalam rilis ini berisi **1.000 pola**, cukup untuk lomba komunitas dan fun run.

Event Anda pesertanya lebih dari 1.000? Kamus yang lebih besar ada. Hubungi kami dan ceritakan event Anda: berapa pesertanya, di mana rutenya, apa kesulitannya. Kami ingin mendengar kebutuhan dan pengalaman lapangan Anda, karena dari situlah alat ini membaik.

## Menjalankan aplikasi

Kebutuhan: Python 3.11 atau lebih baru, dan dependensi pada `pyproject.toml` (PySide6, OpenCV, MediaPipe, NumPy, Pillow).

```powershell
python run.py
```

Mode baris perintah:

```powershell
python -m timing_studio.cli --help
```

Basis data dibuat otomatis pada jalan pertama. Kamus dibaca dari `data/dict_6x6.json`.

## Susunan kode

- `src/timing_studio/domain/`: model data inti.
- `src/timing_studio/persistence/`: basis data SQLite, skema, dan pemuat data lama.
- `src/timing_studio/vision/`: kamus pola, mesin pembaca, pelacak, dan penggambar tampilan siaran.
- `src/timing_studio/services/`: penilai gerbang waktu, perekam, penanda foto, dan pengunggah hasil.
- `src/timing_studio/ui/`: antarmuka desktop PySide6.

## In English

ROUTIMES VISION ID is open-source race timing software that recognizes runners with a camera instead of electronic chips. Each runner wears a printed bib with a unique 6x6 marker pattern. When a runner crosses the start line, a checkpoint, or the finish line, the camera reads the marker and records who passed, when, and a photo of the moment. It is a practical alternative to chip timing for community races, fun runs, marathons, and trail events: bibs are printed on ordinary paper, nothing has to be collected back after the race, and there is no per-runner chip cost. The app also provides a broadcast output window for spectators and offline photo tagging that matches race photos to runners by their bib markers.

## Lisensi

MIT. Lihat berkas [LICENSE](LICENSE).

---

ROUTIMES VISION ID adalah bagian dari ROUTIMES. Diberikan gratis dan terbuka, karena alat yang dipakai banyak lomba akan kembali sebagai pengalaman yang membuat lomba berikutnya lebih baik.
