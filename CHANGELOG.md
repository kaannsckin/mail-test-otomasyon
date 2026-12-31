# Sürüm notları

## v1.0.0

Windows'ta kurulum gerektirmeyen ilk sürüm. `MailTestOtomasyon-win-x64.zip` dosyasını indirip bir
klasöre çıkarın, `MailTestOtomasyon.exe` dosyasına çift tıklayın. Windows "kişisel bilgisayarınızı
korudu" uyarısı gösterirse: *Ek bilgi* → *Yine de çalıştır* (dosya imzasızdır).

- **Hesap girmeden deneme:** bilgisayarınızda açılan posta sunucusu; 29 sunucu hatası (kayıp, gecikme,
  ek bozma, Türkçe karakter bozma…) tek tek açılıp aracın yakaladığı görülür.
- **Mesaj havuzu:** 13 kategoride 1167 mesaj. Bozuk yapı ve başlıklar, Türkçe karakterler, ekler,
  takvim, imzalı mesajlar, güvenlik denemeleri. Kendi `.eml` dosyalarınız da eklenebilir.
- **Kesin kontroller:** gönderilen ve alınan mesaj bayt düzeyinde karşılaştırılır; karar yapay zekâya
  bırakılmaz.
- **Yapay zekâ isteğe bağlı:** Ollama, LM Studio gibi yerel modeller, kurum içi sunucu, Claude ya da Gemini.
- **33 senaryo:** SMTP, IMAP, POP3 ve ActiveSync üzerinden; EMS, Gmail ve Outlook arasında.
- **Sonuçlar:** neden kaldığı, ham mesajlar, koşu geçmişi, sürümler arası fark, HTML ve CSV rapor.

Microsoft 365 hesapları şifreyle bağlanmaya izin vermediği için bu sürümde denenemez.
