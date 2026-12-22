# Format Sonrası Kurulum Sihirbazı (Universal Edition v1.0)

[![CI & Test Suite](https://github.com/haktanbozer/Format-Sonrasi/actions/workflows/ci.yml/badge.svg)](https://github.com/haktanbozer/Format-Sonrasi/actions/workflows/ci.yml)
[![Build & Release](https://github.com/haktanbozer/Format-Sonrasi/actions/workflows/release.yml/badge.svg)](https://github.com/haktanbozer/Format-Sonrasi/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Windows kurulumu veya format sonrası ihtiyaç duyulan temel yazılımları, geliştirici araçlarını, mühendislik paketlerini ve sistem optimizasyonlarını pratik, güvenilir ve toplu bir şekilde kurmanızı sağlayan açık kaynaklı bir masaüstü uygulamasıdır. 

Katalog bünyesinde **216 uygulama**, **15 ana kategori**, **14 sistem optimizasyon ayarı** ve **8 hazır profil** yer almaktadır. Paketler öncelikli olarak Microsoft WinGet topluluk deposu üzerinden, istisnai durumlarda ise resmi üretici HTTPS bağlantılarıyla doğrulanarak kurulur.

![Program listesi](docs/ekran.png)

---

## İndirme ve Kullanım

1. [Releases](https://github.com/haktanbozer/Format-Sonrasi/releases) sayfasından `FormatSonrasiKurulum-v1.0.zip` dosyasını indirin ve tamamını bir klasöre çıkarın.
2. Klasördeki `FormatSonrasiKurulum.exe` dosyasını çalıştırın ve yönetici iznini onaylayın. Python kurmanız gerekmez.
3. Bir hazır paket seçin ya da programları tek tek işaretleyin, ardından sağ alttaki kur düğmesine basın.

`FormatSonrasiKurulum.exe` yanındaki `_internal` klasörü olmadan çalışmaz; dosyayı tek başına başka yere taşımayın.

---

## Arayüz

- **Liste:** Yaygın programlar başta yer alır. Her satırda programın boyutu ve bilgisayarda kurulu olup olmadığı görünür. *Tümü / Seçili / Kurulu* süzgeci, arama kutusu ve kategorilerle liste daraltılır.
- **Simgeler:** Kurulu programların simgesi doğrudan o bilgisayardaki program dosyasından okunur. Kurulu olmayan ya da simgesi okunamayan programlarda kategori renginde bir harf rozeti görünür. Kurulum bittikçe rozetlerin yerini gerçek simgeler alır.
- **Seçim menüsü:** Listelenenleri seçme, kurulu olanları çıkarma, başarısız olanları yeniden seçme ve seçimi dosyaya kaydetme ya da dosyadan açma.
- **Sürümler:** Programlar kurulum anındaki en son kararlı sürümle kurulur. Adında sürüm geçenler (ör. Visual Studio 2022, .NET 8, Java 17) kendi serilerinin en son güncellemesini alır.
- **Klavye:** Tab ile bölümler, ok tuşlarıyla program satırları arasında gezilir; Boşluk satırı seçer, Ctrl+F aramaya gider.
- **Tema:** Windows'un açık/koyu ayarını izler, sağ üstteki düğmeyle değiştirilebilir.

---

## Genel Özellikler ve Mimari

1. **Sistem Ön Kontrolleri (Pre-Flight Checks):**
   - Windows 10 (1809+, Derleme >= 17763) ve Windows 11 64-bit mimari uyumluluğu kontrol edilir.
   - Yönetici (Administrator) yetkisi sorgulanır.
   - `cdn.winget.microsoft.com` üzerinden HTTPS (443) ve DNS erişilebilirliği teyit edilir.
   - Seçilen uygulamaların tahmini boyutuna göre `%SystemDrive%` üzerindeki boş disk alanı doğrulanır.
   - CBS ve Windows Update kaynaklı bekleyen yeniden başlatma durumu tespit edilir.

2. **Çok Katmanlı Kurulum Doğrulama (Post-Install Verifier):**
   - Yalnızca süreç çıkış koduna güvenilmez; Windows Uninstall Kayıt Defteri (32-bit ve 64-bit HKLM/HKCU), hedef Program Files dizini, Appx paket manifestosu veya DISM sorguları ile uygulamanın gerçekten kurulduğu doğrulanır.

3. **Oturum Yönetimi ve Kesinti Kurtarma (Session Manager):**
   - Kurulum durumu (`session_state.json`) her adımda diske kaydedilir.
   - Beklenmedik bir kapanma veya elektrik kesintisi sonrası uygulama açıldığında yarım kalan oturum tespit edilir ve kullanıcıya kaldığı yerden devam etme imkanı sunulur.
   - Kurulum esnasında sistem yeniden başlatması gerektiren paketler (3010 veya 1641 dönüş kodu) oluştuğunda, sistem yeniden başladıktan sonra uygulamanın kullanıcı oturumunda devam edebilmesi için Windows Zamanlanmış Görevi (`onlogon`) oluşturulur.

4. **Yeniden Başlatma Yönetimi (Reboot Advisory):**
   - Yeniden başlatma isteyen paketler kuyruğu kesmez; diğer uyumlu kurulumlar tamamlandıktan sonra kullanıcı bilgilendirilir.
   - 0 (Başarılı), 3010 (Yeniden başlatma gerekli) ve 1641 (Yeniden başlatma başlatıldı) kodları standart başarı kodları olarak ele alınır.

5. **Uygulama Çakışma Denetimi (Conflict Warnings):**
   - Aynı işlevi gören arşiv yöneticileri, ofis paketleri, PDF okuyucular veya codec paketleri aynı anda seçildiğinde çakışmaları önlemek için kullanıcı uyarılır.

6. **Boyut Sıralaması:**
   - Paketler disk ve ağ darboğazlarını en aza indirmek için dosya boyutuna göre hafiften ağıra doğru otomatik sıralanır.

7. **Windows İnce Ayarları ve Geri Alma (Rollback):**
   - Klasik sağ tık menüsü, dosya uzantılarını gösterme, telemetri azaltma, Bing arama kutusunu kapatma, gereksiz widget'ları gizleme, Nihai Performans Güç Planı, hızlı başlatma yönetimi ve uzun dosya yolu desteği (MAX_PATH) gibi ayarları içerir.
   - **Geri Yükleme Noktası:** Ayarlar uygulanmadan önce Windows Sistem Geri Yükleme Noktası (`Checkpoint-Computer`) oluşturulması denenir. *(Not: Temiz Windows kurulumlarında Sistem Koruması varsayılan olarak kapalı gelebilir veya Windows 24 saatlik sıklık kısıtlaması uygulayabilir).*
   - **Kayıt Defteri Yedeği:** Yapılan değişikliklerin önceki orijinal değerleri `tweaks_backup.json` dosyasına kaydedilir ve "Değişiklikleri geri al" düğmesiyle orijinal hallerine döndürülür. Bozuk yedek dosyaları `.corrupt` uzantısıyla korunur.
   - **Telemetri Seviyesi:** `AllowTelemetry=0` politikası Enterprise ve Education sürümlerinde tam kapatma sağlar; Home ve Pro sürümlerinde Windows bu değeri en düşük seviye olan Temel (1) olarak kabul eder.

8. **İndirme ve Süreç Güvenliği:**
   - Doğrudan indirilen ikili dosyalarda yalnızca HTTPS kullanılır ve alan adı yönlendirme denetimi (`StrictHTTPSRedirectHandler`) uygulanır.
   - İndirmeler yalnızca yöneticilerin erişebildiği güvenli dizinde tutulur.
   - İndirme boyutu güvenlik katsayısı (`min(max(size*3, 50), 4096) MB`) ile beklenmeyen aşırı büyük veri transferleri engellenir.
   - Çalıştırma öncesi hash kontrolü ve ACL yetkilendirmesi ile dosya bütünlüğü sağlanır.
   - `%ProgramData%\FormatSonrasi` dizininin sahibi ve tüm izinleri denetlenir; güvenilmeyen bir izin bulunursa dizin silinip sıfırdan kurulur (ince ayar yedeği korunur).
   - Özgün değeri yedeklenemeyen hiçbir ince ayar uygulanmaz.
   - "Sadece mevcut kullanıcı" kapsamında sistem geneli ayarlar atlanır.

---

## 8 Hazır Kullanım Profili

| Profil Adı | Uygulama Sayısı | Yaklaşık Boyut | Açıklama |
|---|---|---|---|
| **Ev ve Temel Kullanıcı** | 12 Uygulama | ~0.5 GB | Chrome, Firefox, WhatsApp, VLC, 7-Zip, PDF24, Everything ve temel çalışma zamanları |
| **Yazılımcı ve Geliştirici** | 25 Uygulama | ~3.9 GB | VS Code, VS Community 2026, Git, Python, uv, Node.js, Java 25, DBeaver, Postman, Ollama |
| **Mimar ve Mühendis** | 18 Uygulama | ~4.1 GB | DWG TrueView, FreeCAD, LibreCAD, KiCad, QGIS, Cura, PrusaSlicer, MeshLab, Blender |
| **Sistem ve Ağ Yönetimi** | 27 Uygulama | ~0.7 GB | Sysinternals, Advanced IP Scanner, Nmap, Wireshark, MobaXterm, Rufus, AnyDesk, TeamViewer |
| **Grafik ve Video Kurgu** | 15 Uygulama | ~2.1 GB | CapCut, Shotcut, Kdenlive, Krita, Inkscape, GIMP, Blender, OBS Studio, HandBrake |
| **Eğitim ve Araştırma** | 16 Uygulama | ~1.6 GB | Zotero, Obsidian, Notion, Anki, GeoGebra, MiKTeX, ONLYOFFICE, R, RStudio |
| **Oyuncu Paketi** | 17 Uygulama | ~0.7 GB | Steam, Epic Games, Discord, Spotify, DirectX, Vulkan, .NET 3.5, Java 8, GPU-Z |
| **Ofis ve Çalışma** | 15 Uygulama | ~1.3 GB | ONLYOFFICE, Teams, Thunderbird, Zoom, WhatsApp, Chrome, PDF24, Acrobat Reader |

---

## Güvenlik ve Doğrulama

- **GitHub Actions ile Otomatik Derleme:** Uygulama ikilileri doğrudan yerel geliştirici makinesinde değil, GitHub Actions üzerinde şeffaf biçimde derlenir ve Release olarak yayınlanır. Artifact provenance (attestation) ile dağıtılan arşivin ilgili commit'ten üretildiği doğrulanabilir.
- **SmartScreen Uyarısı:** Açık kaynaklı ve bağımsız projeler pahalı ticari kod imzalama sertifikalarına sahip olmadığı için Windows SmartScreen ilk açılışta uyarı verebilir. GitHub Release sayfasında yayınlanan SHA-256 özetini kontrol ederek güvenle çalıştırabilirsiniz.
- **Özet Doğrulama (PowerShell):**
  ```powershell
  Get-FileHash .\FormatSonrasiKurulum-v1.0.zip -Algorithm SHA256
  ```
- **Gizlilik:** Uygulama hiçbir telemetri, kullanıcı takibi veya kullanım analitiği toplamaz. Ağ bağlantıları yalnızca paket depoları (Microsoft WinGet CDN, Chocolatey, GitHub Releases ve ilgili yazılımların resmi siteleri) ile kurulur. Dell marka cihazlarda donanım bilgisi panelinde tespit edilen Servis Etiketi (Service Tag), yalnızca Dell resmi destek portalında doğrudan sürücü indirme bağlantısı sunmak amacıyla yerel olarak kullanılır ve hiçbir üçüncü taraf sunucuya aktarılmaz. Program simgeleri yalnızca yerel diskten okunur, internetten indirilmez.
- **Yükseltilmiş Oturum ve HKCU Yönetimi:** Standart bir Windows kullanıcısı uygulamayı farklı bir yönetici hesabı kimlik bilgileriyle (Over-the-shoulder UAC) yetkilendirirse, Windows mimarisi gereği `HKCU` kayıt defteri anahtarları ve `%LOCALAPPDATA%` dizini o yönetici hesabına ait olur. Format sonrası kullanım senaryolarında ilk kullanıcı hesabı genelde zaten yöneticidir; farklı hesapla yükseltme yapıldığında uygulama kullanıcıyı başlık çubuğunda ve günlüklerde bilgilendirir.

---

## Çalıştırma Yöntemleri

### 1. Dağıtım Paketini Çalıştırma (Son Kullanıcı)
Yukarıdaki **İndirme ve Kullanım** bölümündeki adımları izleyin.

### 2. Kaynak Koddan Çalıştırma (Geliştirici)
Gereksinimler: Python 3.10+ ve Windows 10/11.

```powershell
# Bağımlılıkları yükleyin
pip install -r requirements.txt

# Uygulamayı başlatın
python main.py
```

`baslat.bat` da aynı işi yapar: yönetici izni ister, derlenmiş EXE varsa onu, yoksa Python ile kaynak kodu açar.

### 3. Testleri Çalıştırma
```powershell
# Geliştirme araçlarını yükleyin
pip install -r requirements-dev.txt

# Tanımsız ad ve hatalı import denetimi
python -m ruff check --select E9,F .

# Birim testleri çalıştırın
python -m unittest discover -v

# Katalog sözdizimi ve statik kuralları denetleyin
python catalog_check.py --offline
```

### 4. Yerel Olarak Paket Derleme
```powershell
python build_single_exe.py
```

---

## Nasıl Katkı Sağlanır? (Contributing)

Katkılarınızı memnuniyetle kabul ediyoruz! Projeye katkı sağlamak için aşağıdaki adımları izleyebilirsiniz:

1. **Depoyu Çatallayın (Fork) ve Klonlayın:**
   ```bash
   git clone https://github.com/<kullanici-adiniz>/Format-Sonrasi.git
   cd Format-Sonrasi
   ```

2. **Kataloğa Yeni Uygulama Ekleme:**
   - Katalog tanımları `data/catalog.json` dosyasında tutulmaktadır.
   - Yeni uygulama tanımını ilgili kategori ve ağırlık değerleriyle birlikte ekleyin:
     ```json
     {
       "id": "yeni_uygulama",
       "name": "Uygulama Adı",
       "desc": "Uygulama açıklaması.",
       "category": "developer",
       "winget_id": "Yayıncı.Uygulama",
       "weight": 2,
       "size_mb": 120,
       "profiles": ["developer"]
     }
     ```

3. **Doğrulama ve Testleri Çalıştırma:**
   - Değişikliklerinizin mevcut testleri bozmadığından emin olun:
     ```bash
     python -m unittest discover
     python catalog_check.py --offline
     ```

4. **Anlamlı Commit Mesajları ile PR Açın:**
   - Commit mesajlarınızı Conventional Commits standardına uygun olarak yazın (`feat: ...`, `fix: ...`, `docs: ...`).
   - Bir Pull Request (PR) açarak sunduğunuz geliştirmeyi kısaca açıklayın.

---

## Lisans ve Marka Bildirimi

Projenin kaynak kodu [MIT lisansı](LICENSE) ile sunulur. Kullanılan kütüphanelerin lisansları [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) dosyasındadır.

Program adları ve logoları ilgili sahiplerinin markasıdır. Bu proje onlarla bağlantılı değildir ve onlar tarafından onaylanmamıştır. Depoda ve dağıtım paketinde hiçbir program logosu bulunmaz. Kurulan her program kendi lisans koşullarına tabidir.
