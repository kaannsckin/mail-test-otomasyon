# 📧 Mail Servis Otomasyon Sistemi

SMTP, IMAP, POP3 ve ActiveSync üzerinden mail iletim testi.  
Sonuca bayt düzeyindeki kesin kontroller karar verir; isteğe bağlı yapay zekâ (yerel model, Claude ya da
Gemini) sonucu yorumlar. Web arayüzü, hesapsız deneme ortamı ve 1167 mesajlık test havuzu içerir.

---

## 🏗️ Proje Yapısı

```text
mail_automation/
├── app.py                # Flask web arayüzü — buradan başlat
├── main.py               # CLI orkestratör (arayüz veya doğrudan çalıştırılabilir)
├── exe.py                # Tek dosyalık Windows sürümünün girişi: arayüz ya da "test" komutu
├── paths.py              # Dosyaların yeri (kaynak kod, exe, Docker)
├── sender.py             # SMTP gönderim (11 temel senaryo + katalog mesajları)
├── scenario_catalog.py   # 15 katalog senaryosu: mesaj + beklenti + manuel adımlar
├── verifier.py           # Deterministik (bayt düzeyi) doğrulama
├── manual_verify.py      # Manuel doğrulama kayıtları, oto↔manuel uyum
├── plan_model.py         # Test planı: yollar, istemciler, kademeler, etki seçimi
├── activesync.py         # Z-Push (ActiveSync) istemcisi: okuma + gönderme
├── run_history.py        # Koşu geçmişi, kanıt paketi, referans koşu, fark
├── mailbox_ops.py        # Kutu işlemleri: arama, okundu/bayrak, taşıma, silme, taslak
├── imap_folders.py       # IMAP klasör adları (UTF-7), özel klasör bulma, Junk taraması
├── sandbox_server.py     # Hesapsız deneme ortamı: yerel SMTP + IMAP + POP3 sunucusu
├── sandbox_faults.py     # Deneme ortamında açılıp kapatılan sunucu hataları
├── sandbox_selftest.py   # "Aracı sına": her hatayı açıp aracın yakaladığını ölçer
├── sandbox_api.py        # Deneme ortamının arayüz uçları (/api/sandbox/*)
├── pool/                 # Mesaj havuzu: 13 kategoride 1167 test mesajı (liste: pool/katalog.csv)
│   ├── runner.py         # Toplu gönderme, okuma, karar, sürdürme
│   ├── boxes.py          # Kutuları izleme (IMAP/POP3) ve test mesajlarını silme
│   └── command.py        # main.py --pool seçenekleri
├── mail_compare.py       # Gönderilen ile alınan mesajı alan alan karşılaştırır (yapay zekâsız)
├── pool_api.py           # Mesaj Havuzu sayfasının uçları (/api/pool/*)
├── results_api.py        # Sonuçlar sayfasının uçları (/api/results/*)
├── run_output.py         # Rapor, sonuç dosyası, koşu geçmişi ve çıkış kodu
├── mime_safe.py          # Bozuk mesajlarda çökmeyen MIME okuma
├── test_plan.yaml        # Varsayılan test planı (düzenlenebilir)
├── receiver.py           # IMAP alım & MIME ayrıştırma
├── mail_transport.py     # SMTP/IMAP bağlantı + TLS ayarları (iç CA, 465 SSL)
├── analyzer.py           # Yapay zekâ yorumu (yerel model, Claude, Gemini)
├── local_ai.py           # Yerel / kurum içi yapay zekâ bağlantısı (OpenAI uyumlu)
├── ai_provider.py        # Seçili yapay zekâ sağlayıcısı
├── auth_manager.py       # 2FA / TOTP akış yöneticisi
├── csv_parser.py         # Test checklist CSV okuyucu
├── reporter.py           # HTML + CSV rapor üretici
├── config.yaml           # ⚠️ Sunucu & API ayarları (.gitignore'da, commit etme!)
├── config.yaml.example   # Güvenli şablon — bunu kopyala
├── requirements.txt
├── .gitignore
├── CHANGELOG.md          # Sürüm notları (GitHub Releases'a da bunlar yazılır)
├── github_setup.sh       # GitHub repo kurulum scripti
├── scripts/
│   ├── build_exe.py      # Windows exe'sini ve zip dosyasını üretir
│   ├── exe_check.py      # Üretilen exe'yi kullanıcı gibi baştan sona dener
│   ├── e2e_smoke.py      # Gerçek sunucuya duman testi
│   ├── extend_checklist.py  # Checklist CSV'sini senaryolarla genişletir
│   └── zpush_check.py    # Z-Push bağlantısını adım adım sınar
├── docs/
│   └── URUN_YOL_HARITASI.md  # Ürünleştirme planı, istemci testi stratejisi
├── templates/            # Web arayüzü: index.html + pool, results, guide sayfaları
├── test_files/           # Otomatik oluşturulur
├── reports/              # HTML ve CSV raporlar
└── logs/                 # Log dosyaları
```

---

## ⚙️ Kurulum

### Windows: tek dosya, kurulum gerekmez

1. [Son sürümün](https://github.com/kaannsckin/mail-test-otomasyon/releases/latest) sayfasından
   `MailTestOtomasyon-win-x64.zip` dosyasını indirip bir klasöre çıkarın.
2. `MailTestOtomasyon.exe` dosyasına çift tıklayın; arayüz tarayıcınızda açılır.

Dosya imzasız olduğu için Windows ilk açılışta "kişisel bilgisayarınızı korudu" uyarısı
gösterebilir: *Ek bilgi* → *Yine de çalıştır*. Ayarlar ve raporlar exe'nin yanındaki
`mail-test-veri` klasöründe durur; yeni sürüme geçerken yalnızca exe'yi değiştirin.
Oraya yazılamıyorsa `%LOCALAPPDATA%\MailTestOtomasyon` kullanılır.

Bu belgedeki `python main.py …` komutları exe'de `MailTestOtomasyon.exe test …` olur.

### Kaynak koddan

```bash
# 1. (Önerilen) İzole sanal ortam oluştur
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip

# 2. Bağımlılıkları kur
pip install -r requirements.txt

# 3. Config dosyasını oluştur
cp config.yaml.example config.yaml

# 4. Web arayüzünü başlat
python app.py
# → http://localhost:5000 (boşsa)
# → 5000 doluysa otomatik: http://localhost:5001 (veya bir sonraki boş port)
```

Config bilgilerini (SMTP/IMAP, API key, 2FA) doğrudan web arayüzünden girebilirsin. Yalnızca
kullanacağın sunucuların hesabını girmen yeter; hesabı boş olanlardan geçen yollar atlanır.

---

## 🧪 Deneme Ortamı (hesap gerekmez)

Aracı gerçek posta hesabı girmeden denemek ve hata yakalama gücünü ölçmek için
bilgisayarınızda küçük bir posta sunucusu açılır (SMTP + IMAP + POP3). Yalnızca
`127.0.0.1` üzerinden erişilir; mesajlar bellekte tutulur, dışarı çıkmaz.

**Arayüzden:** *Deneme Ortamı* sekmesi → **Ortamı aç** → bir hata seçin (ör. *Ek silme*) →
**Bu ortamda test koş**. Üst çubuktaki ortam seçimi koşunun nereye gideceğini gösterir.
**Aracı sına** düğmesi 31 denemeyi sırayla yapar ve aracın her birinde doğru karar verip
vermediğini listeler (yaklaşık 6 saniye).

**Komut satırından:**

```bash
python main.py --sandbox                              # bütün senaryolar, hatasız sunucu
python main.py --sandbox --fault strip_attachment     # sunucu ekleri silerken
python main.py --sandbox --fault delay=30 --fault drop%5   # 30 sn gecikme + her 5 mesajda bir kayıp
python main.py --self-test                            # araç her hatayı yakalıyor mu?
python sandbox_server.py                              # yalnızca sunucuyu aç (2525 / 2143 / 2110)
```

| Grup | Hatalar |
|---|---|
| Teslim | `drop` kayıp · `delay=SN` gecikme · `junk` spam'e düşürme · `duplicate` çift teslim · `pop3_hide` POP3'te görünmeme · `drop_recipient` bir alıcıyı atlama |
| Bağlantı ve kabul | `reject` 554 · `tempfail` 451 · `size_limit=KB` 552 · `conn_limit=N` 421 · `slow=SN` · `auth_fail` · `login_drop` |
| İçerik bozulması | `strip_attachment` · `corrupt_attachment` · `rename_attachment` · `drop_inline` · `mojibake` · `double_subject` · `truncate` · `drop_html` · `drop_headers` · `footer` · `keep_dots` · `break_lines` · `strip_8bit` · `rewrite_id` |
| Posta kutusu | `flags_lost` · `search_tr` |
| Zararsız (hata sayılmamalı) | `reencode` · `add_trace` |

Hesaplar: `ems@`, `gmail@`, `outlook@`, `ikinci@`, `ucuncu@deneme.test` ve `gmail@baska.test`;
şifre `deneme`, TLS yok. `ad+etiket@deneme.test` aynı kutuya düşer.
Bir posta programını da bu adreslere bağlayıp mesajları orada açabilirsiniz. Deneme
ortamındaki koşular "Deneme ortamı" etiketi alır ve gerçek sunucu koşularıyla karşılaştırılmaz.

---

## 📚 Mesaj Havuzu

1167 mesaj; her birinin değişmeyen bir kodu (`YAPI-012`), önem derecesi ve beklenen sonucu
vardır. Mesajlar ham bayt olarak gönderilir: bozuk olması gereken mesaj yolda "düzeltilmez".
Tam liste Excel'de açılabilir: [`pool/katalog.csv`](pool/katalog.csv).

| Kategori | Mesaj | İçinde ne var? |
|---|---|---|
| Bozuk yapı | 129 | Eksik/yanlış MIME sınırı, 200 kat iç içe parça, bozuk base64, yalnız LF satır sonu |
| Bozuk başlık | 118 | Eksik ya da çift To/From/Konu, geçersiz tarih, 998/999 karakterlik satır, 100 KB başlık |
| Türkçe karakter ve kodlama | 179 | UTF-8, ISO-8859-9, windows-1254, yanlış karakter seti beyanı, iki kez kodlanmış konu, emoji |
| Ekler | 146 | 40+ dosya türü, zor dosya adları, bozulmuş PDF, 300 ek |
| HTML gövde | 87 | Excel/Word yapıştırması, bülten, bozuk HTML, 102 KB sınırı |
| Gömülü resim | 54 | İmza logoları, Outlook/Gmail/Apple düzenleri, eksik ya da çakışan `cid` |
| Takvim | 78 | Davet, yanıt, iptal, yineleme, saat dilimi, bozuk takvim verisi |
| Yanıt zinciri | 66 | Ynt:/RE:/FW: önekleri, alıntılar, iletilen mesajlar, konuşma başlıkları |
| Alıcılar ve adresler | 82 | Yalnızca gizli kopya, olmayan alıcı, aynı ad farklı alan adı, 1000 alıcılı satır |
| Boyut sınırları | 45 | 36 MB'a kadar ek, 100.000 karakterlik satır, tampon sınırına denk gelen nokta |
| Güvenlik | 91 | Mesaj kaçakçılığı, sahte gönderen, tehlikeli uzantılar, betikli HTML, EICAR/GTUBE |
| İmza ve şifreleme | 37 | S/MIME ve PGP; imzalı bölüm bayt düzeyinde korunmalı |
| Bildirim mesajları | 55 | Teslim raporu, okundu bilgisi, otomatik yanıt, liste mesajı |

| Beklenen | Anlamı |
|---|---|
| Aynı kalmalı | Teslim edilmeli, içerik birebir korunmalı |
| Okunur kalmalı | Sunucu yapıyı düzeltebilir ama metin okunur kalmalı |
| Teslim ya da açık ret | Ya gelmeli ya da hata koduyla reddedilmeli; sessizce kaybolmamalı |

"Zararlı görünümlü" dosyaların içi düz metindir. EICAR (virüs) ve GTUBE (spam) deneme
dizgileri yalnızca siz açarsanız gerçek sunucuya gönderilir.

### Havuzu koşmak

**Arayüzden:** *Mesaj Havuzu* sekmesinde kategori, önem ya da özellik seçin (boş bırakırsanız bütün
havuz koşar), bir mesaja tıklayıp ne beklendiğini ve kaynağını görün, **▶ Koş**'a basın. Sonuçlar
geldikçe *Sonuçlar* sekmesinde görünür: kalanlar üstte ve nedenine göre gruplanır, satıra tıklayınca
kontroller ile gönderilen ve alınan ham mesaj açılır. Kalanlar tek düğmeyle yeniden denenir,
durdurulan koşu kaldığı yerden sürdürülür.

**Komut satırından:**

```bash
python main.py --sandbox --pool             # bütün havuz, deneme ortamında (yaklaşık 20 saniye)
python main.py --pool --dry-run             # gerçek hesaplarla: yalnızca bağlantıları dene
python main.py --pool yapi,yuksek           # bozuk yapıdaki yüksek önemliler, EMS → EMS
python main.py --pool gecmis-hata           # daha önce sahada yaşanmış hatalar
python main.py --pool YANIT-012,EK-057      # tek tek mesajlar
python main.py --pool-failed                # son koşuda kalanları yeniden dene
python main.py --pool-resume                # yarıda kalan koşuyu sürdür
python main.py --pool-clean                 # kutulardaki bütün havuz mesajlarını sil
```

Seçimde kategori, önem (`kritik`, `yuksek`, `orta`, `dusuk`), etiket ve kod kullanılır. Aynı
türden olanlar "ya da", farklı türler "ve" ile birleşir; kodlar listeye eklenir.

- **Yol:** gerçek sunucularda varsayılan `ems:ems` (EMS'ten EMS'e). Bozuk mesaj göndermek Gmail ve
  Outlook'ta hesabın kısıtlanmasına yol açabilir; bu yollar yalnızca `--route ems:gmail` gibi açıkça
  yazılırsa kullanılır.
- **Karar yapay zekâsızdır:** gelen her mesaj gönderilen baytlarla karşılaştırılır (konu, gönderen,
  gövde, HTML, ekler, gömülü resimler, takvim, imzalı bölüm, mesaj listesinde görünen konu ve
  gönderen). Sunucunun olağan değişiklikleri (yeniden kodlama, iz başlığı) hata sayılmaz.
- **Kutular:** tek kopya, doğru kutu ve Gereksiz klasörü denetlenir. `pop_host` tanımlıysa aynı
  mesajlar POP3'ten de okunur. İkinci/üçüncü alıcı ve ikiz kutu `config.yaml` → `pool` bölümünde
  tanımlanır; yoksa 5 mesaj nedeni yazılarak atlanır.
- **Temizlik:** geçen test mesajları koşu sonunda silinir, kalanlar incelemeniz için kutuda bırakılır
  (`--pool-keep all | none`). Yalnızca havuzun işaretini taşıyan mesajlar silinir.
- **Yarıda kalırsa:** gönderilmiş mesaj yeniden gönderilmez, sonuçlar kutudan okunur. Sunucu art arda
  3 mesajı geçici olarak reddederse koşu kendiliğinden durur ve sonra sürdürülebilir.
- **Kendi mesajlarınız:** `.eml` dosyalarınızı arayüzden (**＋ .eml ekle**) ya da elle
  `kendi_mesajlarim/` klasörüne koyun; havuzla birlikte ya da `--pool kendi` ile gönderilir. Klasör
  git'e girmez.

Aracın hata yakalama gücü deneme ortamında ölçüldü: 26 hata düğmesinin her biri bütün havuzla
denendi, sunucunun bozduğu mesajların tamamı fark edildi (görünür etkisi olmayan 5 değişiklik
dışında) ve sağlam gelen hiçbir mesaj hatalı sayılmadı.

### Mesajlara bakmak

```bash
python -m pool                              # kategori ve önem özeti
python -m pool --list ek                    # bir kategorinin mesajları
python -m pool --export cikti takvim ek     # .eml dosyaları: Outlook/Thunderbird'de açıp bakmak için
```

---

## 🖥️ Web Arayüzü

`python app.py` ile başlatılır, `http://localhost:5000` adresinde açılır.  
Eğer `5000` doluysa uygulama otomatik olarak bir sonraki boş porta geçer (ör. `5001`).

| Sekme | Açıklama |
| --- | --- |
| **Dashboard** | Son koşunun özeti, kalanlar ve test matrisi |
| **Konfigürasyon** | Sunucu SMTP/IMAP/POP3 bilgileri, yapay zekâ (yerel model, Claude, Gemini), test parametreleri |
| **Güvenlik & 2FA** | Her sunucu için kimlik doğrulama yöntemi ve TOTP ayarları |
| **Deneme Ortamı** | Hesapsız yerel sunucu ve hata düğmeleri |
| **Test Çalıştır** | Kombinasyon ve senaryo seçimi, normal/dry-run modu |
| **Mesaj Havuzu** | Havuzdan seçme ve koşma, kendi `.eml` dosyalarınız |
| **Canlı Loglar** | Koşunun terminal çıktısı |
| **Manuel Doğrulama** | Alıcı istemcide (iOS Mail, Outlook…) adım adım kontrol: her adım için durum + not |
| **Sonuçlar** | Herhangi bir koşunun sonuçları: neden kaldı, kontroller, ham mesajlar, yeniden deneme |
| **Geçmiş & Fark** | Tüm koşular, sürüm etiketleri, referans koşu, sürümler arası fark, kanıt |
| **Raporlar** | HTML raporu görüntüle, CSV indir |
| **Bilgilendirme** | Uygulama içi kılavuz |

Koşu sürerken üst çubuğun altında kaç mesajın bittiği, kaçının kaldığı ve tahmini süre görünür.
Atlanan (ör. sertifikasız S/MIME) testler başarısız sayılmaz; başarı oranına katılmaz.

İstersen portu sabitlemek için:

```bash
PORT=5050 python app.py
```

Diğer ortam değişkenleri:

| Değişken | Varsayılan | Açıklama |
|----------|------------|----------|
| `PORT` | `5000` (doluysa sıradaki boş port) | Sunucu portu |
| `HOST` | `127.0.0.1` | Ağdan erişim için `HOST=0.0.0.0` ayarla |
| `FLASK_DEBUG` | kapalı | `FLASK_DEBUG=1` ile debug/reloader açılır (yalnızca geliştirme için — debugger uzaktan kod çalıştırmaya izin verir) |
| `UI_PASSWORD` | boş | Ayarlanırsa tüm arayüz HTTP Basic Auth ister. **Boşsa arayüz yalnızca bu makineden (localhost) kullanılabilir**; ağdan gelen istekler 403 alır |
| `UI_USERNAME` | `admin` | Basic Auth kullanıcı adı (`UI_PASSWORD` ile birlikte) |
| `ALLOW_NO_AUTH` | kapalı | `1` ise parolasız arayüze ağdan erişime bilerek izin verir (önerilmez — kayıtlı şifreler açığa çıkar) |
| `DATA_DIR` | repo kökü | `config.yaml`, `reports/`, `logs/` dizini (konteynerde kalıcı volume) |

```bash
# Ağa açık + parola korumalı çalıştırma örneği
HOST=0.0.0.0 UI_PASSWORD='guclu-parola' python app.py
```

> **Güvenlik notu:** `UI_PASSWORD` yoksa arayüz yalnızca `localhost`'tan
> kullanılabilir (uzak istekler, yabancı `Host` başlıkları ve ters proxy
> başlığı taşıyan istekler 403 alır — DNS rebinding ve `proxy_pass`'e karşı).
> Ağa/internete açarken `UI_PASSWORD` zorunludur. Host'u yeniden yazan bir ters
> proxy (nginx) kullanıyorsanız `X-Forwarded-Host` başlığını iletin.
> Başka sitelerden gelen durum değiştiren istekler (CSRF) reddedilir,
> `/api/config` yanıtlarında şifreler ve API key maskelenir, bağlantı testi
> kayıtlı şifreyi yalnızca kayıtlı sunucu+kullanıcı için kullanır.

---

## 🔐 Güvenlik & 2FA

Her sunucu için 4 kimlik doğrulama yöntemi desteklenir:

| Yöntem | Açıklama | Kullanım |
| --- | --- | --- |
| `password` | Standart kullanıcı adı + şifre | 2FA kapalı hesaplar |
| `app_password` | Uygulama özel şifresi | Gmail App Password, Microsoft App Password |
| `totp_password` | Şifre + TOTP/OTP kodu | 2FA zorunlu EMS/kurumsal sunucular |
| `otp_only` | Yalnızca tek kullanımlık kod | SMS veya authenticator tabanlı giriş |

**TOTP Otomatik Üretim:** Authenticator uygulamanızdaki Base32 secret'ı kaydederseniz, her test çalışmasında kod otomatik üretilir — sizi durdurmaz. Secret kaydetmek istemiyorsanız boş bırakın; web arayüzünden başlatılan testlerde ekrana modal açılır ve kodu girersiniz (test süreci ile arayüz, `logs/mfa_bridge/` altındaki dosya köprüsü üzerinden haberleşir). Girilen kod 20 saniye boyunca aynı sunucunun yeniden bağlanmalarında tekrar sorulmadan kullanılır.

> Doğrudan CLI'dan (`python main.py`) çalıştırmada modal akışı devre dışıdır —
> secret kayıtlı değilse yalnızca şifre ile giriş denenir. Modal akışını CLI'da
> zorlamak isterseniz `MFA_INTERACTIVE=1 python main.py` ile başlatıp kodu başka
> bir terminalden web arayüzüne girebilirsiniz.

**OTP tipleri:** TOTP / SMS / E-posta OTP / Push bildirimi

---

## 📊 Test Senaryoları

Her kombinasyon için **33 senaryo** tanımlıdır (18 kombinasyon × 33 senaryo ×
5 kontrol noktası = 2970 adım): 11 temel senaryo, 15 mesaj ve 7 kutu işlemi
senaryosu.

Karar her senaryoda yapay zekâsızdır: gelen mesaj **bayt düzeyinde** karşılaştırılır,
aynı mesaj her koşuda aynı sonucu verir. Yapay zekâ seçiliyse yalnızca yorum ve öneri
katar; farklı düşünürse karar değişmez, güven `MEDIUM`'a iner ve görüşü raporda gösterilir.

### Temel senaryolar

Beklenti gönderilen mesajın kendisidir: konu, adresler, gövde, HTML, ekler, gömülü resimler,
takvim verisi, imzalı bölüm ve iletilen mesajın başlıkları aynı kalmalıdır. Exchange iletiyi
okunurken yeniden ürettiği için onun üzerinden geçen mesajda metnin ve HTML'in biçimi değil,
görünen içeriği aranır.

| Senaryo | MIME Yapısı | Ne Test Eder |
| --- | --- | --- |
| `plain_text` | `text/plain` | UTF-8 encoding, header bütünlüğü, Türkçe karakter (ğüşıöç) |
| `attachment` | `multipart/mixed` | MIME type, dosya adı/boyutu, base64 encoding |
| `multi_attachment` | `multipart/mixed` | Çoklu ek: adet, ad/boyut korunumu, karma formatlar |
| `inline_image` | `multipart/related` | CID referansı, HTML yapısı, resim bütünlüğü |
| `reply_chain` | `multipart/alternative` | In-Reply-To/References, alıntı yapısı, thread zinciri |
| `forward` | `multipart/mixed` + `message/rfc822` | İletme kapsüllemesi, orijinal header'ların korunumu, boundary izolasyonu |
| `html_table` | `multipart/alternative` | Tablo yapısı (tr/td/th), hücre stilleri, düz metin yedeği |
| `complex_html` | `multipart/alternative` | Zengin CSS, `@media` sorguları, duyarlı yerleşim, sanitizasyon |
| `i18n` | `text/plain` | RFC 2047 başlık kodlaması, Arapça/CJK/emoji, çok alfabeli gövde |
| `calendar_invite` | `text/calendar` + `application/ics` | iTIP `METHOD=REQUEST`, VEVENT bütünlüğü, `invite.ics` eki |
| `smime` | `multipart/signed` | Dijital imza (sertifika yoksa otomatik atlanır) |

### Katalog senaryoları

Bu senaryolar mesajı gönderirken bir **beklenti** kaydeder: gövdenin tam metni, eklerin
SHA-256 özeti, korunması gereken başlıklar.

| Grup | Senaryo | Ne Test Eder |
| --- | --- | --- |
| `kodlama` | `enc_quoted_printable` | QP gövde: `=` kaçışı, yumuşak satır sonu, satır sonu boşluğu |
| `kodlama` | `enc_base64` | Base64 gövde, semboller (₺ € © ™) |
| `kodlama` | `enc_8bit` | Ham 8bit UTF-8; üst bit kırpılması, 8bit → QP dönüşümü |
| `kodlama` | `charset_iso8859_9` | Latin-5 gövde **ve** konu; Latin-1 sanılma hatası |
| `kodlama` | `charset_windows_1254` | cp1254'e özgü karakterler (“ ” — … €) |
| `kodlama` | `header_encoding` | RFC 2047 Q-kodlu, katlanmış uzun konu; virgüllü görünen ad; RFC 2231 uzun dosya adı |
| `oncelik` | `priority_high` | Yüksek öncelik: `X-Priority`, `Importance`, `Priority`, `X-MSMail-Priority` |
| `oncelik` | `priority_low` | Düşük öncelik başlıkları |
| `oncelik` | `read_receipt` | Okundu bilgisi isteği (MDN) ve `Sensitivity` |
| `adresleme` | `cc_reply_to` | Cc, gönderenden farklı Reply-To, Türkçe görünen adlar |
| `adresleme` | `custom_headers` | `X-` başlıkları, `List-Id` / `List-Unsubscribe`, `Auto-Submitted` |
| `icerik` | `smtp_transparency` | Nokta doldurma, `From ` satırı, 960 karakterlik satır, boş satırlar |
| `icerik` | `large_attachment` | Büyük ikili ek (varsayılan 5 MB), SHA-256 ile bütünlük |
| `icerik` | `nested_multipart` | `mixed › related › alternative`: HTML + gömülü görsel + PDF eki |
| `icerik` | `html_links` | `href` değerlerinin değişmemesi (URL yeniden yazma tespiti) |
| `kutu` | `mbx_search` | Sunucu tarafı arama: konu (ASCII/Türkçe), gövde, gönderen; büyük harf Türkçe ı/I |
| `kutu` | `mbx_read_sync` | Okundu eşitlemesi: IMAP → iPad (Z-Push), iPad → IMAP; POP3 indirmesinin etkisi |
| `kutu` | `mbx_flag_sync` | Bayrak (`\Flagged`) kalıcılığı ve iPad'e eşitlenmesi |
| `kutu` | `mbx_move` | Klasöre taşıma (`MTO-Test`); iPad'in gelen kutusundan kalkıp hedef klasörde görünmesi |
| `kutu` | `mbx_trash` | Silme → Çöp / Silinmiş Öğeler (Türkçe klasör adları dahil); iPad'de görünmesi |
| `kutu` | `mbx_draft` | Taslağın sunucuya kaydı, `\Draft` bayrağı, iPad'in Taslaklar klasöründe görünmesi |
| `kutu` | `mbx_folders` | Gönderilmiş/Taslaklar/Çöp/Gereksiz klasörleri, SPECIAL-USE, kota, iPad'in klasör listesi |

Kontrol adlarındaki önekler: **`[Kesin]`** başarısızsa senaryo FAIL olur;
**`[Bilgi]`** kararı değiştirmez, sunucunun meşru dönüşümünü kaydeder (ör.
"8bit gönderildi, quoted-printable alındı") — sürümler arası fark izlemek için.

**Senaryo alt kümesi çalıştırma** — tam koşu 594 mesaj olduğu için genelde
filtreleyerek çalışmak istersiniz:

```bash
python main.py --scenario calendar_invite              # tek senaryo
python main.py --combo 0 --scenario i18n               # tek kombinasyon + tek senaryo
python main.py --scenario enc_base64,priority_high     # birden fazla senaryo
python main.py --scenario group:kodlama                # bir grup (temel|kodlama|oncelik|adresleme|icerik)
python main.py --combo 0 --scenario group:oncelik --manual   # her senaryodan sonra manuel adımları sor
```

**Yapay zekâsız kip** — `analysis.provider: none`. Bütün senaryolar yine tam doğrulanır;
yalnızca yorum ve öneriler eksik kalır. Dış servise çıkışı olmayan ağda yorum da
isteniyorsa [yerel yapay zekâ](#yapay-zekâ) bağlanır.

> **S/MIME:** Altyapıda dijital imza sertifikası tanımlı değilse otomatik olarak
> atlanır (`config.yaml` → `test.smime_cert_path` / `test.smime_key_path`).
> Kurumsal metin imzası (e-posta altı imza) tüm senaryolarda gövde içeriği
> üzerinden taşınır.

### Senaryoya özel ayarlar

```yaml
test:
  # Çoklu ek senaryosu — tanımlanmazsa prepare_test_files() üretir
  test_multi_attachment_paths:
    - "test_files/test_document.pdf"
    - "test_files/test_data.csv"
    - "test_files/test_notes.txt"

  # Takvim daveti
  calendar_duration_minutes: 30
  calendar_location: "Çevrimiçi Toplantı"

  # Büyük ek senaryosu — sunucunun boyut sınırına göre ayarlayın
  large_attachment_mb: 5
```

---

## 🗺 Test Planı (yollar · istemciler · kademeler)

Checklist CSV'si dört etiketi çarparak 18 kombinasyon üretir; istemci adı
otomasyonda hiçbir şeyi değiştirmediği için aynı sunucu yolu defalarca koşar
(tam koşu 594 mesaj). **Test planı** bunu ayırır ve `test_plan.yaml` ile
yönetilir. Etkinleştirmek için `config.yaml` → `test.plan: "test_plan.yaml"`
(ya da `python main.py --plan test_plan.yaml`).

| Kavram | Anlamı |
| --- | --- |
| **Yol** | Gönderen sunucu → alan sunucu. Mesaj yol başına **bir kez** gönderilir |
| **İstemci** | Bir sunucudaki kutuya belirli protokolle (`imap` / `pop3` / `activesync`) erişen gerçek uygulama |
| **Kanal** | Mesaj istemcinin protokolüyle (`imap`, `pop3`, `activesync`) de okunur ve IMAP'tekiyle bayt düzeyinde karşılaştırılır |
| **Kademe** | `duman` ⊂ `regresyon` ⊂ `tam` — hem yollar hem senaryolar kademelidir |
| **Etki** | "Ne güncellendi?" — sunucu ya da istemci anahtarı; yalnızca etkilenen yollar koşar |

Varsayılan plan: 5 yol (ağırlık EMS ↔ EMS), 3 istemci (Outlook Masaüstü/POP3 —
kritik, Gmail Android/IMAP, iPad Mail/Z-Push). Duman 10, regresyon 76, tam 130 mesaj.

```bash
python main.py --tier duman                       # 2 yol × 5 senaryo, birkaç dakika
python main.py --tier regresyon --impact ems      # EMS güncellendi: EMS'e dokunan yollar
python main.py --impact outlook-masaustu          # Outlook güncellendi: EMS'e gelen yollar,
                                                  # yalnızca görünümü istemciye bağlı senaryolar
python main.py --tier duman --dry-run             # SMTP + IMAP + POP3 bağlantı testi
```

**POP3 kanalı** (Outlook masaüstünün yaygın yolu): sunucu bölümüne isteğe bağlı
`pop_host` (varsayılan `imap_host`), `pop_port` (995), `pop_use_ssl` (true)
yazılabilir. Araç mesajı POP3'te Message-ID ile bulur ve **silmez**. Aynı test
kutusunu "sunucudan sil" ayarlı gerçek bir POP istemcisi de kullanıyorsa mesajı
testten önce indirip silebilir — test hesabını ayrı tutun.

Plan kipinde Manuel Doğrulama **istemci başına** sorulur: aynı mesaja
Outlook'ta, Android'de ve iPad'de ayrı ayrı bakılır, her biri ayrı kaydedilir.
Hangi senaryoların istemcide sorulacağını `istemci_senaryolari` belirler.

### Z-Push (ActiveSync) kanalı

iPad mesajı EMS'ten doğrudan değil, Z-Push'ın yeniden biçimlendirdiği hâliyle
alır. Sunucu bölümünde `eas_url` tanımlıysa araç aynı mesajı Z-Push'tan da okur
ve iki şeyi doğrular:

- **İçerik:** Z-Push'ın verdiği MIME, IMAP'tekiyle aynı mı?
- **Görünüm:** Z-Push'ın telefona gönderdiği alanlar — konu, gönderen, öncelik
  (`Importance`), ek listesi ve gövde — özgün mesajla tutarlı mı? iPad ekranda
  MIME'ı değil bu alanları gösterir; burada bozulan bir şey IMAP ve POP3
  kontrollerinden geçer, yalnızca `ACTIVESYNC görünümü` kontrollerinde görünür.

```yaml
ems:
  eas_url: "https://posta.kurum.gov.tr/Microsoft-Server-ActiveSync"
  # eas_username: ""     # varsayılan: username
  # eas_version: ""      # varsayılan: 14.0 (yoksa 12.1)
```

Önce bağlantıyı adım adım sınayın (hiçbir şeyi silmez, okundu işaretlemez):

```bash
python scripts/zpush_check.py                    # sürümler → klasörler → son mesajlar
python scripts/zpush_check.py --find "#a1b2c3d4" # bir test mesajını indir, görünümünü göster
python scripts/zpush_check.py --send-to adres@kurum.gov.tr   # Z-Push üzerinden gönder
python scripts/zpush_check.py --debug            # sunucu yanıtlarını ağaç olarak dök
```

Z-Push üzerinden **gönderim** (iPad'in gönderim yolu) için plana `gonderim:
activesync` içeren bir yol ekleyin:

```yaml
yollar:
  - {ad: "EMS (Z-Push) → EMS", gonderen: ems, gonderim: activesync, alan: ems, kademe: regresyon}
```

Notlar: Araç sunucuda `MailTestOtomasyon` türünde, kullanıcıya göre sabit
kimlikli bir cihaz olarak görünür; sunucu cihaz ilkesi isterse otomatik kabul
eder. `eas_url` tanımlı değilse Z-Push kanalı uyarıyla atlanır ve iPad yalnızca
manuel doğrulanır.

> **Durum:** ActiveSync istemcisi sahte bir sunucuya karşı test edildi, gerçek
> Z-Push'a karşı henüz doğrulanmadı. İlk kullanımda `zpush_check.py` çıktısına bakın.

---

## 🕘 Koşu Geçmişi, Kanıt ve Sürümler Arası Fark

Her koşu `reports/runs/<kimlik>/` altında kalıcıdır (eski koşuların üzerine yazılmaz):

| Dosya | İçerik |
| --- | --- |
| `manifest.json` | Araç sürümü, sürüm etiketleri, plan/kademe/etki, sunucunun bildirdiği yetenekler (SMTP `SIZE` sınırı, IMAP `CAPABILITY`), özet sayılar |
| `results.json`, `report.html`, `results.csv` | O koşunun sonuçları ve raporları |
| `evidence/<RunID>.<kanal>.eml` | Gönderilen (`sent`) ve her kanaldan okunan (`imap`, `pop3`, `activesync`) ham mesajlar |
| `diff_vs_baseline.json` | Referans koşuya göre fark |

**Sürüm güncellemesinde kullanım:**

```bash
# 1) Güncellemeden ÖNCE: referans koşu
python main.py --tier regresyon --label "EMS 9.4.2" --baseline

# 2) Güncellemeden SONRA: aynı plan — fark kendiliğinden raporlanır
python main.py --tier regresyon --label "EMS 9.5.0"
#   Δ Referans koşuya göre: 1 YENİ HATA, 0 düzelen, 1 kontrol/davranış değişikliği, ... 74 aynı.
#   ⛔ YENİ HATA: EMS → EMS (kurum içi) / priority_high (PASS → FAIL)
```

Fark dört şeyi ayırır: **yeni hata** (önce geçiyordu), **düzelen**, **değişen
kontrol** ve **davranış değişikliği** — karar aynı kaldığı hâlde sunucunun
yaptığı şey değişmişse (ör. artık 8bit gövdeyi quoted-printable'a çeviriyor).
Karşılaştırma yalnızca kesin kontrollere bakar; yapay zekâ yorumlarındaki
ifade farkları gürültü üretmez. Arayüzde **Geçmiş & Fark** sekmesinden herhangi
bir koşu referans yapılabilir ve diğerleriyle karşılaştırılabilir.

Kanıt ayarları (`config.yaml` → `test`): `evidence: false` kanıtı kapatır;
`evidence_max_mb: 2` üzerindeki mesajların içeriği saklanmaz, yalnızca SHA-256
özeti kaydedilir. `labels: ["EMS 9.5.0"]` her koşuya eklenecek etiketlerdir.

> Kanıt dosyaları test mesajlarının tam içeriğidir ve `reports/` altında düz
> dosya olarak durur; eski koşular kendiliğinden silinmez.

---

## 📂 Posta Kutusu İşlemleri ve Kanallar Arası Eşitleme

`kutu` grubundaki senaryolar mesaj teslim edildikten sonra kullanıcının kutuda
yaptığı işlemleri sunucuda yapar ve sonucun **diğer kanallarda** görünüp
görünmediğini denetler. Örnek: Outlook (IMAP) mesajı okudu → iPad'de (Z-Push)
okundu görünüyor mu; iPad'de okunmadı yapıldı → IMAP'te okunmamış mı. Z-Push
değişiklikleri IMAP'ten periyodik okuduğu için kontroller `max_retries` ×
`retry_interval` kadar bekler ve geçen süreyi raporlar.

```bash
python main.py --plan test_plan.yaml --scenario group:kutu --combo 0
```

> ⚠️ **Kutu işlemleri alıcı kutuyu değiştirir**: okundu/bayrak işaretler,
> mesajı `MTO-Test` klasörüne (`test.mailbox_test_folder`) ve Çöp'e taşır,
> Taslaklar'a taslak ekler. Yalnızca **test hesaplarında** kullanın. Düz
> `EXPUNGE` hiçbir zaman gönderilmez (kutudaki başka silinmiş mesajları da
> kalıcı olarak yok ederdi); sunucu `UIDPLUS` desteklemiyorsa taşınan mesaj
> kaynakta `\Deleted` işaretli bırakılır.

Test planında kutu işlemleri yalnızca `kutu_sunuculari` (varsayılan `[ems]`)
listesindeki sunucuların kutularında çalışır; Gmail/O365 hesaplarında klasör
taşımak EMS'i değil onları sınardı.

**Gereksiz (Junk) klasörü:** Gelen kutusunda bulunamayan mesaj artık Junk/Spam
klasörlerinde de aranır (SPECIAL-USE `\Junk` ya da "Junk", "Spam", "Gereksiz
E-posta" gibi adlar). Bulunursa sonuç "timeout" yerine **"Mesaj teslim edildi
ama 'Junk' klasörüne düştü"** olur.

---

## 👁 Manuel Doğrulama (istemci tarafı)

Otomasyon mesajı SMTP ile gönderir ve IMAP ile geri okur; yani **sunucudaki**
mesajı görür. Alıcı istemcinin (iOS Mail, Outlook, Gmail uygulaması) mesajı
ekranda nasıl gösterdiğini göremez: öncelik simgesi çıkıyor mu, gömülü görsel
gövdede mi, davet düğmeleri var mı… Bu soruları her senaryo için tanımlı
**manuel adımlar** yanıtlar.

**Web arayüzü → Manuel Doğrulama:** gönderilen her mesaj bir maddedir.
Sihirbaz mesajı istemcide bulmanız için konu satırındaki kodu (`#a1b2c3d4`)
gösterir, adımları tek tek sorar. Sonraki maddeye geçmek için **her adımın
durumu (Geçti / Kaldı / Uygulanamaz) zorunludur**, not isteğe bağlıdır. Koşu
sürerken de biten maddeler listeye düşer.

**Terminal:** `python main.py --manual` her senaryodan sonra aynı adımları sorar.

Kayıtlar `reports/manual_verification.json`'da tutulur; HTML rapora "Manuel
Doğrulama" sütunu, CSV'ye `Manuel Sonuç`, `Manuel Not`, `Oto/Manuel Uyumu`
sütunları olarak işlenir.

**Aracın kendisini doğrulamak:** her manuel kayıt otomatik kararla karşılaştırılır.

| Durum | Anlamı |
| --- | --- |
| `UYUMLU` | Otomasyon ve insan aynı kararı verdi |
| `ARAÇ KAÇIRDI` | Otomatik PASS, manuel KALDI — otomasyonun göremediği hata (en önemli sayı) |
| `YANLIŞ ALARM` | Otomatik FAIL, manuel GEÇTİ — kontrol fazla katı |

Uyum oranı sürümler boyunca %100'e yakın kaldıkça manuel adım örneklemeye
indirilebilir. İstemci testlerinin otomasyonu için seçenekler ve ürünleştirme
planı: [`docs/URUN_YOL_HARITASI.md`](docs/URUN_YOL_HARITASI.md).

### Checklist CSV'sini genişletme

Yeni senaryolar `mail_test_checklist.csv`'ye betikle eklenir; betik
idempotenttir (var olan blokları tekrarlamaz) ve adım numaralarını yeniden verir:

```bash
python scripts/extend_checklist.py --dry-run    # ne ekleneceğini göster
python scripts/extend_checklist.py              # uygula (.bak yedeği alır)
```

---

## 🧠 Analiz Akışı

```text
CSV'den Senaryo Oku
       ↓
  Sender (SMTP)
  → plain_text / attachment / multi_attachment / inline_image
  → reply_chain / forward / html_table / complex_html
  → i18n / calendar_invite / smime
  → katalog senaryoları (mesaj + beklenti)
       ↓
  Receiver (IMAP polling)
  → ham MIME ayrıştırma
  → headers, parts, attachments, inline_images
       ↓
  Kesin kontroller
  → gönderilen ↔ alınan mesaj, bayt düzeyinde → [Kesin] / [Bilgi] kontroller
  → karar burada verilir
       ↓
  Yapay zekâ (isteğe bağlı: yerel model, Claude, Gemini)
  → senaryoya özel kontrol noktaları → yorum ve öneriler
       ↓
  Reporter
  → reports/test_report.html  (görsel)
  → reports/test_results.csv  (Sheets uyumlu)
  → reports/test_results.json (tam sonuç; Manuel Doğrulama bunu okur)
       ↓
  Manuel Doğrulama (isteğe bağlı) → raporlara manuel sütunlar
```

---

## 🚀 CLI Kullanımı (arayüz olmadan)

```bash
# Tüm testleri çalıştır
python main.py

# Sadece 0. kombinasyonu çalıştır
python main.py --combo 0

# Sadece plain_text senaryosu
python main.py --scenario plain_text

# Bağlantı testi (mail göndermez)
python main.py --dry-run

# Birden fazla kombinasyon
python main.py --combo 2,5,7

# Belirli kombinasyon + senaryo
python main.py --combo 2 --scenario attachment

# Farklı CSV dosyası
python main.py --csv /yol/baska_checklist.csv
```

---

## 🔧 config.yaml Alanları

```yaml
ems:
  smtp_host: "ems.sirket.local"
  smtp_port: 587
  smtp_use_tls: true
  imap_host: "ems.sirket.local"
  imap_port: 993
  imap_use_ssl: true
  username: "test@sirket.local"
  password: ""                    # Web arayüzünden gir
  test_address: "test@sirket.local"
  label: "EMS On-Prem"
  auth_method: "totp_password"    # password|app_password|totp_password|otp_only
  mfa_method: "totp"              # totp|sms|email_otp|push
  totp_secret: ""                 # Opsiyonel — boş bırakırsan her çalışmada sorar
  # TLS — kurum içi sunucular için (hepsi opsiyonel)
  smtp_use_ssl: false             # 465 doğrudan SSL; port 465 ise otomatik açılır
  imap_use_starttls: false        # 143 üzerinde STARTTLS
  tls_ca_file: ""                 # Self-signed / iç CA: kurum CA sertifikası (PEM)
  tls_verify: true                # false = doğrulama kapalı (güvensiz, yalnızca test)

anthropic:
  api_key: ""                     # https://console.anthropic.com → API Keys
  model: "claude-opus-5-5"        # boş bırakılırsa varsayılan (claude-opus-5-5)
  effort: "medium"                # low | medium | high — analiz derinliği/maliyet

analysis:
  provider: "none"                # none | local | claude | gemini

local_ai:                         # provider: local (Ollama, LM Studio, vLLM, kurum ağ geçidi)
  base_url: "http://127.0.0.1:11434/v1"
  model: "qwen3:8b"
  api_key: ""                     # sunucu istiyorsa

gemini:                           # provider: gemini
  api_key: ""                     # ücretsiz: https://aistudio.google.com/apikey
  model: "gemini-flash-latest"

test:
  wait_seconds: 15                # Mesajın IMAP'te görünmesini bekleme süresi
  max_retries: 3
  retry_interval: 5
  subject_prefix: "[AUTO-TEST]"
```

> `config.yaml` `.gitignore`'da tanımlıdır — şifreler ve secret'lar repoya gitmez.  
> Repoya yalnızca `config.yaml.example` commit edilir.

### Kurum içi (EMS) sunucunun sertifikası

Kurum içi mail sunucuları çoğunlukla kendinden imzalı ya da kurumun kendi CA'sı
ile imzalanmış sertifika kullanır; Python bunu varsayılan olarak reddeder
(`certificate verify failed`). İki seçenek:

1. **Önerilen:** Kurumun kök CA sertifikasını (PEM, BT ekibinden alınır) veri
   dizinine koyun ve `tls_ca_file: "certs/kurum-ca.pem"` yazın. Doğrulama açık kalır.
2. **Yalnızca test ortamı:** `tls_verify: false` — bağlantı şifreli ama sunucu
   kimliği doğrulanmaz (araya girme saldırısına açık).

Her ikisi de web arayüzünde EMS kartından ayarlanabilir; **🔌 Bağlantı Test Et**
artık SMTP'nin yanında IMAP'i de sınar ve hata olursa sebebini (sertifika, port/TLS
modu uyuşmazlığı, DNS, kimlik doğrulama) Türkçe açıklar.

### Yapay zekâ

Yapay zekâ isteğe bağlıdır: sonuca kesin kontroller karar verir, yapay zekâ yalnızca
yorum ve öneri ekler. Seçim **Konfigürasyon → Yapay Zekâ** kartındadır; **🔌 Bağlantıyı
test et** ayarları kaydetmeden kısa bir istek gönderir. Mesaj havuzu yapay zekâ kullanmaz.

**Yerel ya da kurum içi model** — OpenAI uyumlu her sunucu çalışır:

| Sunucu | Adres | Not |
| --- | --- | --- |
| Ollama | `http://127.0.0.1:11434/v1` | `ollama pull qwen3:8b`; bağlam için `OLLAMA_CONTEXT_LENGTH=8192` |
| LM Studio | `http://127.0.0.1:1234/v1` | *Developer* sekmesinden sunucuyu başlatın |
| vLLM | `http://localhost:8000/v1` | `vllm serve <model>` |
| Kurum ağ geçidi | BT ekibinin verdiği adres | API anahtarı ve gerekirse kurum CA sertifikası |

1. Sağlayıcı olarak **Yerel ya da kurum içi sunucu**yu seçip adresi yazın (`localhost:11434` da olur).
2. **Listele** ile sunucudaki modellerden birini seçin, **Bağlantıyı test et**, sonra **Kaydet**.

Mesaj içeriği yalnızca yazılan adrese gider: yönlendirme izlenmez, yerel adrese vekil sunucudan
geçilmez, sertifika denetimi kapatılamaz. Kayıtlı anahtar yalnızca girildiği adrese gönderilir;
adres değişirse silinir. Türkçe yorum için en az 7–8 milyar parametreli bir model önerilir.
Araç Docker'da, model bilgisayarın kendisindeyse adres `http://host.docker.internal:11434/v1` olur.

Gelişmiş ayarlar (`local_ai` bölümü): `max_tokens` (4096), `timeout_seconds` (180), `temperature`,
`reasoning_effort`, `ca_file` ve `extra_body` (ağ geçidine özgü JSON alanları, ör.
`{"chat_template_kwargs": {"enable_thinking": false}}`).

**Claude** — varsayılan model Claude Opus 5.5 (`claude-opus-5-5`). Her senaryo bir API çağrısıdır;
tam matris (18 kombinasyon × 33 senaryo) yaklaşık 600 çağrı yapar. Daha ekonomik koşu için arayüzden
Sonnet 5.5 ya da Haiku 5.5 seçilebilir veya `effort: low` kullanılabilir.

Yapay zekâya art arda 3 kez ulaşılamazsa (ağ, zaman aşımı, 5xx) ya da anahtar, model ya da adres
yanlışsa koşu yorumsuz sürer; sonuçta yorumun neden alınamadığı yazar.

---

## 📋 Raporlar

Sonuçlar arayüzde *Sonuçlar* sekmesinde görünür. Her koşunun ardından iki dosya da üretilir:

- `reports/test_report.html` — Kombinasyon bazlı görsel rapor (web arayüzünden görüntülenebilir)
- `reports/test_results.csv` — Google Sheets'e aktarılabilir sonuçlar

Önceki koşuların raporları `reports/runs/<kimlik>/` altında kalır.

Yarıda kalan her senaryo **FAIL** satırı olarak raporlanır (sessizce düşmez);
sunucusu `config.yaml`'da tanımlı olmayan ya da eksik kombinasyonların
senaryoları da "Konfigürasyon" FAIL'i olarak rapora girer.
Koşu durdurulursa (arayüzde **Durdur** / Ctrl-C) o ana kadarki sonuçlarla kısmi
rapor yazılır. `main.py` çıkış kodları (CI/zamanlanmış koşular için):

| Kod | Anlamı |
| --- | --- |
| `0` | Tüm (atlanmayan) senaryolar PASS |
| `2` | Koşu tamamlandı, en az bir senaryo FAIL (dry-run'da: bağlantı hatası) |
| `130` | Koşu durduruldu — kısmi rapor yazıldı |
| `1` | Araç/config/CSV hatası, hiç sonuç üretilemedi ya da rapor dosyası yazılamadı |

---

## 🌐 Web'de Yayınlama (Deploy)

Uygulama arka planda uzun süren test süreçleri çalıştırdığı için **kalıcı
konteyner** sunan platformlar tam işlevlidir; serverless platformlarda yalnızca
arayüz/konfigürasyon çalışır:

| Platform | Test Koşusu | Giden SMTP | Not |
| --- | --- | --- | --- |
| **Railway** | ✅ | ⚠️ **yalnızca Pro plan** | Free/Trial/Hobby'de SMTP kapalı. Pro'ya geçince yeniden deploy edin. `railway.toml` hazır; volume `/data` + `DATA_DIR=/data` |
| **Fly.io** | ✅ | ✅ (hesap bazlı engel yok*) | `fly.toml` hazır (volume + healthcheck) |
| **VPS** (Hetzner, DigitalOcean …) | ✅ | ⚠️ sağlayıcıya bağlı | Yeni hesaplarda 465/587 kapalı olabilir; destekten açtırılır* |
| **Kurum içi sunucu / Docker** | ✅ | ✅ (ağınıza bağlı) | EMS'e doğrudan erişim için en sorunsuz seçenek; `docker compose up -d` |
| **Render** | ✅ arayüz | ❌ **engelli** | Ücretsiz/paylaşımlı planlarda giden SMTP portları kapalı — mail **gönderemez** |
| **Vercel** | ❌ (60 sn serverless) | ❌ | Yalnızca arayüz demosu |

\* Politikalar değişebilir; topluluk/forum bilgisine dayanır. Deploy sonrası
mutlaka `/api/diagnostics/network` ile doğrulayın.

> **EMS on-prem notu:** Bulut platformundan kurum içi EMS sunucusuna erişmek için
> EMS'in SMTP/IMAP portlarının internete açık (ya da VPN üzerinden erişilebilir)
> olması gerekir. Kurum ağı dışa kapalıysa uygulamayı kurum içindeki bir
> makinede (Docker) çalıştırın.

> ⚠️ **En kritik nokta — giden SMTP:** Bu araç gerçek mail gönderdiği için
> sunucunun 587/465 portlarına **çıkışına izin veren** bir platform şarttır.
> **Render, Heroku ve çoğu ücretsiz PaaS spam'i önlemek için giden SMTP'yi
> engeller** → test başlatınca `Network is unreachable` (Errno 101) alırsınız.
> Bu bir kod hatası değil, platform politikasıdır.
>
> Deploy ettikten sonra tarayıcıdan **`/api/diagnostics/network`** adresini açın
> (ör. `https://siteniz.com/api/diagnostics/network`) — hangi mail portlarının
> açık olduğunu ve mail gönderilip gönderilemeyeceğini tek bakışta gösterir.
>
> **Mail göndermek için:** Railway Pro, Fly.io veya portu açık bir VPS kullanın;
> ya da uygulamayı SMTP'si açık bir ağda çalıştırın. Teşhis sayfası config'e
> kayıtlı sunucuların (ör. EMS) portlarını da dener ve DNS / zaman aşımı /
> reddedilme ayrımını gösterir.

Tüm platformlarda:

1. Repoyu GitHub'dan bağlayın — yapılandırma dosyaları (`railway.toml`,
   `fly.toml`, `render.yaml`, `vercel.json`, `Dockerfile`) hazır.
2. **`UI_PASSWORD` env değişkeni zorunlu** — ayarlanmazsa arayüz ağdan
   gelen her isteğe 403 döner (yalnızca localhost'ta parolasız çalışır).
3. PaaS ortamları otomatik algılanır ve `0.0.0.0`'a bind edilir; yerelde
   varsayılan `127.0.0.1` olarak kalır.
4. Healthcheck: `GET /api/health` (kimlik doğrulamasız, platform sağlık
   kontrolleri için).

```bash
# Docker ile (parola .env dosyasından okunur)
echo "UI_PASSWORD=guclu-parola" > .env
docker compose up -d      # → http://localhost:5005

# Fly.io ile
fly launch --copy-config --no-deploy
fly volumes create mail_data --size 1
fly secrets set UI_PASSWORD='guclu-parola'
fly deploy
```

> Deploy edilen sunucunun SMTP (587/465) ve IMAP (993) portlarına **dışarı
> çıkışına** izin verdiğinden emin olun; bazı ücretsiz planlar mail portlarını
> kapatır.

---

## 🚢 GitHub'a Yükleme

```bash
# gh CLI gerekmektedir: brew install gh
gh auth login
bash github_setup.sh
```

Script; `.gitignore`'u uygular, ilk commit'i oluşturur ve `mail-test-otomasyon` adıyla public repo açar.

### Yeni Windows sürümü yayımlama

Her push'ta exe derlenir ve temiz bir Windows makinesinde baştan sona denenir
(`.github/workflows/exe.yml`); denenen zip, koşunun sayfasındaki *Artifacts* bölümünden indirilebilir.

1. `run_history.py` içindeki `TOOL_VERSION` değerini artırın.
2. `CHANGELOG.md` dosyasına `## vX.Y.Z` bölümünü ekleyin.
3. `master`'a birleştirin. Deneme geçerse sürüm GitHub Releases'a kendiliğinden eklenir;
   geçmezse hiçbir şey yayımlanmaz.

---

## 🧪 Testler

Test paketi gerçek SMTP/IMAP/Claude bağlantısı olmadan (mock ile) çalışır:

```bash
pip install -r requirements.txt -r requirements-test.txt
python -m pytest

# Kapsam raporu ile
python -m pytest --cov=. --cov-report=term-missing
```

1881 test (+ 54 tarayıcı testi). GitHub Actions üzerinde her push/PR için Linux'ta Python
3.10/3.11/3.12 ile, Windows'ta 3.12 ile otomatik çalışır (`.github/workflows/tests.yml`).
Hızlı koşu: `python -m pytest -n auto`.

| Dosya | Kapsam |
| --- | --- |
| `test_smoke.py` | Modül birim testleri — sender/receiver/analyzer/parser/reporter/TOTP |
| `test_smoke_api.py` | Flask uç noktaları — config, MFA, kombinasyon, çalıştırma, rapor |
| `test_e2e.py` | 18 kombinasyon × senaryo pipeline'ı (mock SMTP/IMAP/LLM) |
| `test_improvements.py` | Secret maskeleme, Basic Auth, path traversal, deploy, Gemini |
| `test_orchestrator.py` | `main.py`: senaryo yönlendirme, subject üretimi, atlama/hata yolları, CLI |
| `test_app_endpoints.py` | Config içe/dışa aktarma, log polling, alt süreç çalıştırıcı, 2FA bağlantı testi |
| `test_transport.py` | SMTP/IMAP giriş geri düşüşleri, IMAP yeniden deneme, S/MIME imzalama |
| `test_analyzer_errors.py` | Claude/Gemini API hata yolları (401, 429, 5xx, timeout, refusal) |
| `test_local_ai.py` | Yerel yapay zekâ: adres ve ayarlar, OpenAI uyumlu taklit sunucu, anahtarın korunması, uçtan uca koşu |
| `test_ui.py` | **Tarayıcı testleri** — gezinme, secret gizliliği, form, log akışı, 2FA modal |
| `test_new_scenarios.py` | Takvim daveti (ICS/iTIP), i18n, zengin HTML, forward, çoklu ek |
| `test_mailbox_ops.py` | Kutu işlemleri ve eşitleme: bellek içi IMAP + IMAP üzerine kurulu sahte Z-Push; sunucu hataları benzetimi; Junk tespiti |
| `test_run_history.py` | Koşu geçmişi, kanıt, referans koşu, fark (iki "sürüm" arası uçtan uca) |
| `test_activesync.py` | Z-Push istemcisi: WBXML kodlama, cihaz ilkesi, eşitleme, mesaj çekme/gönderme (sahte sunucu), görünüm kontrolleri |
| `test_plan_model.py` | Test planı (kademe, etki, hatalı plan), POP3 kanalı, kanallar arası karşılaştırma, istemci başına manuel kayıt |
| `test_scenario_checks.py` | Temel 11 senaryo deneme sunucusunda: sağlam mesaj PASS, bozulan içerik FAIL, zararsız değişiklik PASS; imzanın geçerliliği, örnek dosyalar |
| `test_sandbox.py` | Deneme ortamı: SMTP/IMAP/POP3 sunucusu, 31 hata düğmesi, "Aracı sına" |
| `test_pool.py`, `test_pool_run.py` | Mesaj havuzu: 1167 mesajın üretimi, toplu koşu, sürdürme, güvenlik kuralları, arayüz uçları |
| `test_mail_compare.py`, `test_malformed.py` | Alan alan karşılaştırma; bozuk mesajlarda okuma ve raporun çökmemesi |
| `test_exe.py` | Tek dosyalık sürüm: dosyaların yeri, ikinci kopya, koşuyu durdurma, sürüm notları |
| `test_catalog_scenarios.py` | 15 katalog senaryosu: sağlam mesajda PASS, benzetilmiş sunucu hasarında FAIL, meşru dönüşümde (8bit→QP, eklenen yasal uyarı) PASS; karar birleştirme, manuel doğrulama, LLM'siz kip |

> S/MIME imzalama testleri sistemde `openssl` CLI yoksa otomatik atlanır.

### Arayüz (tarayıcı) testleri

`templates/index.html` ~600 satır inline JS içerir; pytest bunu çalıştıramadığı
için arayüz gerçek bir tarayıcıda test edilir. Playwright kurulu değilse
`test_ui.py` otomatik atlanır — temel paket ek bağımlılık istemez.

```bash
pip install playwright
playwright install chromium
python -m pytest tests/test_ui.py        # 54 test, ~1 dk
```

Kapsanan kritik davranışlar:

- Kayıtlı şifre/API key'in tarayıcıya **düz metin gitmemesi** (maskeleme)
- `localStorage`'a **hiçbir secret yazılmaması**
- Şifreye dokunmadan Kaydet'e basıldığında **kayıtlı şifrenin silinmemesi**
- Sayfa yüklenirken JS hatası olmaması, tüm sekmelerin açılması
- Log polling'in çıktıyı UTF-8 bozmadan basması ve bitişte durması
- Sunucu 2FA istediğinde modal'ın açılması

### Gerçek sunucu duman testi

Mock'suz, gerçek bir SMTP hesabından gerçek bir alıcıya 4 senaryoyu gönderir ve
gönderen kutuda bounce kontrolü yapar (alıcı taraf görsel olarak doğrulanır):

```bash
cp config.yaml.example config.yaml   # gönderen hesabı doldur (örn. gmail + app password)
python scripts/e2e_smoke.py --to alici@ornek.com
python scripts/e2e_smoke.py --to alici@ornek.com --scenarios plain_text --dry-run
```

---

## 🔍 Sorun Giderme

| Hata | Çözüm |
| --- | --- |
| SMTP auth hatası | `auth_method` ayarını kontrol et; Gmail için App Password kullan. Kimlik hatasında o sunucunun kalan senaryoları hesap kilitlenmesin diye denenmez |
| `certificate verify failed` | Kurum içi sertifika: `tls_ca_file` ile kurum CA'sını verin (bkz. *Kurum içi sunucunun sertifikası*) |
| `wrong version number` / 465'te bekleme | TLS modu–port uyuşmazlığı: 465 → `smtp_use_ssl: true`, 587 → STARTTLS |
| IMAP timeout | `wait_seconds` değerini artır (varsayılan: 15) |
| "IMAP kontrol edilemedi" | Mesaj gitmiş olabilir ama alıcı kutusuna bağlanılamadı — IMAP host/port/SSL/şifre |
| Mesaj bulunamıyor | Eşleştirme Message-ID ile yapılır; Junk/Spam klasörleri de taranır. Başka bir klasöre (sunucu kuralı) taşınmış olabilir |
| Arayüz 403 "yalnızca localhost" | `UI_PASSWORD` ayarlayın (ağdan/konteynerden erişim) |
| Yapay zekâ yorumu gelmiyor | Konfigürasyon → Yapay Zekâ → **Bağlantıyı test et**: nedenini yazar |
| 2FA modal açılmıyor | Tarayıcı popup engelleyicisini kapat |
| TOTP kodu hatalı | `totp_secret` Base32 formatında olmalı, boşluk içermemeli |
| Flask bulunamadı | `pip install -r requirements.txt` çalıştır |
