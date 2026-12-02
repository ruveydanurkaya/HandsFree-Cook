# HandsFree-Cook

Mutfakta elleriniz kirliyken ekrana dokunmadan tarif takip etmenizi sağlayan, kamera ve el hareketleriyle kontrol edilen bir Flask uygulaması.

## Özellikler

| Hareket | Sonuç |
|---|---|
| Eli ekranın **sağ** kenarına götür | Sonraki adım |
| Eli ekranın **sol** kenarına götür | Önceki adım |
| **Pinch** (baş + işaret parmağı) | Zamanlayıcıyı başlat / durdur |
| Kameradan **uzaklaş** | Adım yazısı otomatik büyür |

- Zamanlayıcı tarifin pişirme süresine kurulur, sunucuda tutulur (sayfa yenilense de kaybolmaz) ve bitince sesli/görsel uyarı verir.
- Jest çalışmazsa ekrandaki **Geri / Başlat-Durdur / İleri** butonlarıyla elle de kullanılabilir.
- Geliştirici modu: FPS, pinch oranı, el izi ve yüz kutusunu gösterir.
- Kategori filtreleri `recipes.csv` içinden otomatik oluşur.

## Kurulum

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Ardından http://127.0.0.1:5000 adresini açın ve kamera iznini verin.
Birden fazla kamera varsa: `KAMERA_INDEX=1 python app.py`.

## Tarif eklemek

`data_generator.py` içindeki `veri` listesine tarif ekleyip çalıştırın; `recipes.csv` yeniden üretilir:

```bash
python data_generator.py
```

Her tarifte `tarif_adi`, `sure`, `pisirme_suresi`, `kategori`, `gorsel_url`, `ozet`, `malzemeler`, `adimlar` alanları bulunur.

## Yapı

```
app.py               Flask sunucusu, kamera iş parçacığı, el/yüz algılama
data_generator.py    recipes.csv üreticisi
recipes.csv          Tarif verisi
templates/           index.html (katalog), kamera.html (pişirme modu)
```

## Notlar

- Uygulama tek kamera / tek mutfak için tasarlandı: adım ve zamanlayıcı durumu sunucuda tek kopya tutulur.
- Kamera yalnızca sayfa açıkken çalışır; izleyen kalmayınca 5 saniye sonra kapanır.
- Arayüz Tailwind ve Google Fonts'u CDN'den yükler, ilk açılışta internet gerekir.
