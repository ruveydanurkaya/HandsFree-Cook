"""HandsFree-Cook: kamerayla el hareketleriyle kontrol edilen tarif asistanı."""
import json
import math
import os
import sys
import threading
import time
from collections import deque

import cv2
import mediapipe as mp
import numpy as np
import pandas as pd
from flask import Flask, Response, abort, jsonify, render_template, request

# ---------------------------------------------------------------------------
# Ayarlar
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TARIF_DOSYASI = os.path.join(BASE_DIR, "recipes.csv")

KAMERA_INDEX = int(os.environ.get("KAMERA_INDEX", 0))
KARE_GENISLIK, KARE_YUKSEKLIK = 960, 540
JPEG_KALITESI = 80
BOSTA_ZAMAN_ASIMI = 5.0       # sn: izleyen yoksa kamera kapanır

SOL_SINIR, SAG_SINIR = 0.20, 0.80   # kaydırma bölgeleri (kare genişliğine oran)
PINCH_AC, PINCH_BIRAK = 0.25, 0.45  # el boyuna oranla; histerezis için iki eşik
YUZ_MIN_GUVEN = 0.7
EL_MIN_GUVEN = 0.7

mp_hands = mp.solutions.hands
mp_face = mp.solutions.face_detection
mp_face_mesh = mp.solutions.face_mesh
YUZ_OVAL_NOKTALARI = sorted({i for kenar in mp_face_mesh.FACEMESH_FACE_OVAL for i in kenar})


# ---------------------------------------------------------------------------
# Tarif verisi (açılışta bir kez okunur ve ayrıştırılır)
# ---------------------------------------------------------------------------
def tarifleri_yukle(yol):
    if not os.path.exists(yol):
        sys.exit(f"HATA: '{yol}' bulunamadı. Önce `python data_generator.py` çalıştırın.")
    df = pd.read_csv(yol)
    tarifler = []
    for idx, row in df.iterrows():
        sure = int(row["sure"])
        pisirme = row.get("pisirme_suresi")
        tarifler.append({
            "id": int(idx),
            "tarif_adi": str(row["tarif_adi"]),
            "kategori": str(row["kategori"]),
            "sure": sure,
            "pisirme_suresi": int(pisirme) if pd.notna(pisirme) else sure,
            "gorsel_url": str(row.get("gorsel_url", "")),
            "ozet": str(row.get("ozet", "")),
            "malzemeler": json.loads(row["malzemeler"]),
            "adimlar": json.loads(row["adimlar"]),
        })
    return tarifler


TARIFLER = tarifleri_yukle(TARIF_DOSYASI)
KATEGORILER = list(dict.fromkeys(t["kategori"] for t in TARIFLER))


# ---------------------------------------------------------------------------
# Uygulama durumu (tek kamera = tek mutfak; kilit ile korunur)
# ---------------------------------------------------------------------------
class Durum:
    def __init__(self):
        self.kilit = threading.RLock()
        self.debug = False
        self.yazi_olcegi = 1.0
        self.fps = 0.0
        self.el_algilandi = False
        self.kamera_ok = True
        self.tarif_sec(0)

    # -- tarif / adım ------------------------------------------------------
    @property
    def tarif(self):
        return TARIFLER[self.tarif_id]

    def tarif_sec(self, tarif_id):
        with self.kilit:
            self.tarif_id = tarif_id
            self.adim = 0
            self.zamanlayici_sifirla()

    def ileri(self):
        with self.kilit:
            if self.adim < len(self.tarif["adimlar"]) - 1:
                self.adim += 1
                return True
            return False

    def geri(self):
        with self.kilit:
            if self.adim > 0:
                self.adim -= 1
                return True
            return False

    # -- zamanlayıcı (sunucu tarafında; sayfa yenilense de kaybolmaz) -------
    def zamanlayici_sifirla(self):
        with self.kilit:
            self._kalan = float(self.tarif["pisirme_suresi"] * 60)
            self._bitis = None
            self._bitti = False

    def zamanlayici_degistir(self):
        with self.kilit:
            if self._bitis is not None:          # çalışıyor -> durdur
                self._kalan = self._kalan_hesapla()
                self._bitis = None
                return
            if self._kalan <= 0:                 # bitmişse baştan başla
                self.zamanlayici_sifirla()
            self._bitti = False
            self._bitis = time.monotonic() + self._kalan

    def _kalan_hesapla(self):
        if self._bitis is None:
            return self._kalan
        kalan = self._bitis - time.monotonic()
        if kalan <= 0:
            self._kalan, self._bitis, self._bitti = 0.0, None, True
            return 0.0
        return kalan

    # -- istemciye giden özet ----------------------------------------------
    def ozet(self):
        with self.kilit:
            t = self.tarif
            kalan = self._kalan_hesapla()
            return {
                "secili_index": self.tarif_id,
                "tarif_adi": t["tarif_adi"],
                "sure": t["sure"],
                "pisirme_suresi": t["pisirme_suresi"],
                "guncel_adim": self.adim,
                "toplam_adim": len(t["adimlar"]),
                "adim_metni": t["adimlar"][self.adim],
                "malzemeler": t["malzemeler"],
                "font_scale": self.yazi_olcegi,
                "zamanlayici_calisiyor": self._bitis is not None,
                "zamanlayici_kalan": math.ceil(kalan),
                "zamanlayici_bitti": self._bitti,
                "fps": round(self.fps),
                "el_algilandi": self.el_algilandi,
                "kamera_ok": self.kamera_ok,
                "debug_modu": self.debug,
            }


durum = Durum()


# ---------------------------------------------------------------------------
# Kamera: tek bir arka plan iş parçacığı, tüm izleyiciler aynı kareyi paylaşır
# ---------------------------------------------------------------------------
class Kamera:
    def __init__(self, durum):
        self.durum = durum
        self.kilit = threading.Lock()
        self.kare_hazir = threading.Condition()
        self.thread = None
        self.son_istek = 0.0
        self.son_jpeg = None
        self.kare_no = 0

    def _baslat(self):
        with self.kilit:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._dongu, daemon=True)
                self.thread.start()

    def kareler(self):
        """/video_feed için MJPEG parçaları üretir."""
        son_gorulen = -1
        while True:
            self.son_istek = time.monotonic()
            self._baslat()
            with self.kare_hazir:
                self.kare_hazir.wait_for(lambda: self.kare_no != son_gorulen, timeout=1.0)
                jpeg, son_gorulen = self.son_jpeg, self.kare_no
            if jpeg is None:
                continue
            yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n")

    def _yayinla(self, kare):
        ok, buf = cv2.imencode(".jpg", kare, [cv2.IMWRITE_JPEG_QUALITY, JPEG_KALITESI])
        if not ok:
            return
        with self.kare_hazir:
            self.son_jpeg = buf.tobytes()
            self.kare_no += 1
            self.kare_hazir.notify_all()

    def _hata_karesi(self, mesaj):
        kare = np.zeros((KARE_YUKSEKLIK, KARE_GENISLIK, 3), np.uint8)
        cv2.putText(kare, mesaj, (40, KARE_YUKSEKLIK // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        self._yayinla(kare)

    def _dongu(self):
        cap = cv2.VideoCapture(KAMERA_INDEX)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, KARE_GENISLIK)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, KARE_YUKSEKLIK)
        try:
            if not cap.isOpened():
                self.durum.kamera_ok = False
                self._hata_karesi("Kamera acilamadi")
                time.sleep(2)
                return
            self.durum.kamera_ok = True
            with mp_hands.Hands(max_num_hands=1, min_detection_confidence=EL_MIN_GUVEN) as hands, \
                 mp_face.FaceDetection(min_detection_confidence=YUZ_MIN_GUVEN) as face, \
                 mp_face_mesh.FaceMesh(max_num_faces=1, min_detection_confidence=YUZ_MIN_GUVEN,
                                       min_tracking_confidence=0.5) as mesh:
                isleyici = KareIsleyici(self.durum, hands, face, mesh)
                while time.monotonic() - self.son_istek < BOSTA_ZAMAN_ASIMI:
                    ok, kare = cap.read()
                    if not ok:
                        self.durum.kamera_ok = False
                        self._hata_karesi("Kamera goruntusu alinamiyor")
                        time.sleep(2)
                        return
                    self._yayinla(isleyici.isle(cv2.flip(kare, 1)))
        finally:
            cap.release()
            self.durum.el_algilandi = False


# ---------------------------------------------------------------------------
# Kare işleme: yüz (yazı boyutu), el (kaydırma + pinch)
# ---------------------------------------------------------------------------
class KareIsleyici:
    def __init__(self, durum, hands, face, mesh):
        self.durum, self.hands, self.face, self.mesh = durum, hands, face, mesh
        self.onceki_zaman = time.monotonic()
        self.yuz_orani = None            # düzleştirilmiş yüz alanı / kare alanı
        self.el_merkezde = True
        self.pinch_kapali = False
        self.pinch_orani = 0.0
        self.iz = deque(maxlen=15)

    def isle(self, kare):
        d = self.durum
        h, w = kare.shape[:2]
        rgb = cv2.cvtColor(kare, cv2.COLOR_BGR2RGB)

        simdi = time.monotonic()
        anlik_fps = 1.0 / max(simdi - self.onceki_zaman, 1e-6)
        self.onceki_zaman = simdi
        d.fps = anlik_fps if d.fps == 0 else d.fps * 0.9 + anlik_fps * 0.1

        self._yuz(kare, rgb, w, h)
        if d.debug:
            self._yuz_hatlari(kare, rgb, w, h)
        self._el(kare, rgb, w, h)
        if d.debug:
            self._hud(kare)
        return kare

    # -- yüz: kullanıcı uzaklaştıkça yazıyı büyüt ----------------------------
    def _yuz(self, kare, rgb, w, h):
        sonuc = self.face.process(rgb)
        if not sonuc.detections:
            return
        en_buyuk = 0
        for det in sonuc.detections:
            b = det.location_data.relative_bounding_box
            alan = (b.width * w) * (b.height * h)
            if alan > en_buyuk:
                en_buyuk = alan
        oran = en_buyuk / (w * h)
        self.yuz_orani = oran if self.yuz_orani is None else self.yuz_orani * 0.8 + oran * 0.2
        self.durum.yazi_olcegi = round(1.0 + max(0.0, min(0.7, (0.06 - self.yuz_orani) * 15)), 2)

    # -- geliştirici modu: yüz ovaline elips oturt ------------------------------
    def _yuz_hatlari(self, kare, rgb, w, h):
        """Face Mesh'in yüz ovali noktalarına en küçük kareler ile elips oturtur."""
        sonuc = self.mesh.process(rgb)
        if not sonuc.multi_face_landmarks:
            return
        lm = sonuc.multi_face_landmarks[0].landmark
        noktalar = np.array([(lm[i].x * w, lm[i].y * h) for i in YUZ_OVAL_NOKTALARI],
                            dtype=np.float32)
        elips = cv2.fitEllipse(noktalar)   # ((merkez), (eksenler), açı)
        cv2.ellipse(kare, elips, (255, 170, 40), 2, cv2.LINE_AA)

    # -- el: kenar bölgelerinde kaydırma, işaret+baş parmak ile pinch --------
    def _el(self, kare, rgb, w, h):
        d = self.durum
        sonuc = self.hands.process(rgb)
        if not sonuc.multi_hand_landmarks:
            d.el_algilandi = False
            self.iz.clear()
            self.pinch_kapali = False
            return

        d.el_algilandi = True
        lm = sonuc.multi_hand_landmarks[0].landmark
        px = lambda i: (int(lm[i].x * w), int(lm[i].y * h))
        isaret, bas = px(8), px(4)
        bilek, orta_taban = px(0), px(9)

        # Eşik, el boyuna oranlı: kameraya yakın/uzak olunca da aynı çalışır.
        el_boyu = max(math.dist(bilek, orta_taban), 1.0)
        oran = math.dist(isaret, bas) / el_boyu
        self.pinch_orani = oran
        if not self.pinch_kapali and oran < PINCH_AC:
            self.pinch_kapali = True
            d.zamanlayici_degistir()
        elif self.pinch_kapali and oran > PINCH_BIRAK:
            self.pinch_kapali = False

        sol, sag = int(w * SOL_SINIR), int(w * SAG_SINIR)
        if isaret[0] > sag:
            self._serit(kare, sag, w, (0, 255, 0))
            if self.el_merkezde and d.ileri():
                self.el_merkezde = False
        elif isaret[0] < sol:
            self._serit(kare, 0, sol, (0, 0, 255))
            if self.el_merkezde and d.geri():
                self.el_merkezde = False
        else:
            self.el_merkezde = True

        if d.debug:
            self.iz.appendleft(isaret)
            for i in range(1, len(self.iz)):
                cv2.line(kare, self.iz[i - 1], self.iz[i], (0, 255, 255),
                         max(1, int(np.sqrt(36 / (i + 1)))))
            cv2.line(kare, bas, isaret, (255, 0, 255), 1)
            cv2.circle(kare, bas, 6, (255, 0, 255), -1)
        cv2.circle(kare, isaret, 6, (0, 255, 0) if self.pinch_kapali else (255, 255, 255), -1)

    @staticmethod
    def _serit(kare, x1, x2, renk, alfa=0.2):
        bolge = kare[:, x1:x2]
        cv2.addWeighted(np.full_like(bolge, renk), alfa, bolge, 1 - alfa, 0, dst=bolge)

    def _hud(self, kare):
        d = self.durum
        bolge = kare[10:115, 10:190]
        cv2.addWeighted(np.zeros_like(bolge), 0.5, bolge, 0.5, 0, dst=bolge)
        satirlar = [
            ("DEV HUD", (0, 255, 255)),
            (f"FPS: {int(d.fps)}", (0, 255, 0)),
            (f"Timer: {'ON' if d._bitis is not None else 'OFF'}", (0, 255, 0)),
            (f"Font Scale: {d.yazi_olcegi}x", (0, 255, 0)),
            (f"Pinch: {self.pinch_orani:.2f}" if d.el_algilandi else "Hand: Not Detected",
             (0, 255, 0) if d.el_algilandi else (0, 0, 255)),
        ]
        for i, (metin, renk) in enumerate(satirlar):
            cv2.putText(kare, metin, (15, 27 + i * 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, renk, 1)


kamera = Kamera(durum)


# ---------------------------------------------------------------------------
# Web arayüzü
# ---------------------------------------------------------------------------
app = Flask(__name__)


@app.route("/")
def index():
    kategori = request.args.get("kategori", "Tümü")
    if kategori not in KATEGORILER:
        kategori = "Tümü"
    liste = [t for t in TARIFLER if kategori == "Tümü" or t["kategori"] == kategori]
    return render_template("index.html", tarifler=liste, kategoriler=KATEGORILER,
                           secilen_kategori=kategori)


@app.route("/kamera/<int:tarif_id>")
def kamera_sayfasi(tarif_id):
    if not 0 <= tarif_id < len(TARIFLER):
        abort(404)
    durum.tarif_sec(tarif_id)
    return render_template("kamera.html")


@app.route("/video_feed")
def video_feed():
    return Response(kamera.kareler(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/api/durum")
def api_durum():
    return jsonify(durum.ozet())


# Jest yerine elle de kullanılabilsin diye aynı işlemler butonlara da açık.
@app.post("/api/ileri")
def api_ileri():
    durum.ileri()
    return jsonify(durum.ozet())


@app.post("/api/geri")
def api_geri():
    durum.geri()
    return jsonify(durum.ozet())


@app.post("/api/zamanlayici")
def api_zamanlayici():
    durum.zamanlayici_degistir()
    return jsonify(durum.ozet())


@app.post("/api/zamanlayici/sifirla")
def api_zamanlayici_sifirla():
    durum.zamanlayici_sifirla()
    return jsonify(durum.ozet())


@app.post("/api/debug")
def api_debug():
    durum.debug = not durum.debug
    return jsonify(durum.ozet())


def ngrok_tuneli_ac(port):
    """NGROK_AUTHTOKEN tanımlıysa uygulamayı ngrok ile internete açar.

    Token yoksa, paket kurulu değilse ya da bağlantı kurulamazsa sessizce
    atlanır; uygulama yerel adreste çalışmaya devam eder.
    """
    if not os.environ.get("NGROK_AUTHTOKEN"):
        return
    try:
        import ngrok
        secenekler = {"authtoken_from_env": True}
        if os.environ.get("NGROK_DOMAIN"):
            secenekler["domain"] = os.environ["NGROK_DOMAIN"]
        tunel = ngrok.forward(f"localhost:{port}", **secenekler)
        print(f"Dış adres (ngrok): {tunel.url()}")
    except Exception as hata:
        print(f"ngrok açılamadı, yalnızca yerel adres kullanılıyor: {hata}")


if __name__ == "__main__":
    PORT = 5000
    ngrok_tuneli_ac(PORT)
    print(f"HandsFree-Cook çalışıyor: http://127.0.0.1:{PORT}")
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
