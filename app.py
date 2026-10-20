from flask import Flask, render_template, Response, jsonify, request
import cv2
import pandas as pd
import ast
import mediapipe as mp
import time
import math
import numpy as np
from collections import deque

app = Flask(__name__)

# CSV Okuma
try:
    df = pd.read_csv("recipes.csv")
except:
    print("HATA: 'recipes.csv' bulunamadı!")
    exit()

secili_tarif_index = 0
guncel_adim = 0
el_merkezde = True

# Debug (Geliştirici) Modu ve Filtreler
debug_modu_aktif = False
yuz_alani_ortalama = 0.0
yazi_olcegi = 1.0

# MediaPipe Kurulumları
mp_hands = mp.solutions.hands
hands = mp_hands.Hands(max_num_hands=1, min_detection_confidence=0.7)
mp_face_detection = mp.solutions.face_detection
face_detection = mp_face_detection.FaceDetection(min_detection_confidence=0.7)

# --- DEBUG MODU AÇMA/KAPAMA UCU ---
@app.route('/toggle_debug', methods=['POST'])
def toggle_debug():
    global debug_modu_aktif
    debug_modu_aktif = not debug_modu_aktif
    return jsonify({'debug_modu': debug_modu_aktif})

@app.route('/')
def index():
    secilen_kategori = request.args.get('kategori', 'Tümü')
    if secilen_kategori and secilen_kategori != 'Tümü':
        filtrelenmis_df = df[df['kategori'] == secilen_kategori]
    else:
        filtrelenmis_df = df
        
    tarifler_listesi = []
    for idx, row in filtrelenmis_df.iterrows():
        t = row.to_dict()
        t['orijinal_index'] = idx
        tarifler_listesi.append(t)
        
    return render_template('index.html', tarifler=tarifler_listesi, secilen_kategori=secilen_kategori)

@app.route('/kamera/<int:tarif_id>')
def kamera(tarif_id):
    global secili_tarif_index, guncel_adim
    secili_tarif_index = tarif_id
    guncel_adim = 0
    tarifler_listesi = df.to_dict('records')
    return render_template('kamera.html', tarifler=tarifler_listesi)

@app.route('/set_recipe/<int:index>')
def set_recipe(index):
    global secili_tarif_index, guncel_adim
    secili_tarif_index = index
    guncel_adim = 0
    return get_status()

@app.route('/get_status')
def get_status():
    global yazi_olcegi
    tarif_adi = str(df.iloc[secili_tarif_index]['tarif_adi'])
    tarif_suresi = int(df.iloc[secili_tarif_index]['sure'])
    tarif_adimlari = ast.literal_eval(df.iloc[secili_tarif_index]['adimlar'])
    malzemeler = ast.literal_eval(df.iloc[secili_tarif_index]['malzemeler'])
    return jsonify({
        'tarif_adi': tarif_adi,
        'sure': tarif_suresi,
        'guncel_adim': guncel_adim,
        'toplam_adim': len(tarif_adimlari),
        'adim_metni': tarif_adimlari[guncel_adim],
        'malzemeler': malzemeler,
        'font_scale': yazi_olcegi
    })

def generate_frames():
    global secili_tarif_index, guncel_adim, el_merkezde, yuz_alani_ortalama, yazi_olcegi, debug_modu_aktif
    cap = cv2.VideoCapture(0)
    
    # FPS ve İz (Trajectory) Değişkenleri
    pTime = 0
    hareket_kuyrugu = deque(maxlen=20) # Son 20 karedeki parmak koordinatlarını tutar
    
    while True:
        success, frame = cap.read()
        if not success:
            break
            
        frame = cv2.flip(frame, 1)
        h, w, c = frame.shape
        sol_sinir, sag_sinir = int(w * 0.20), int(w * 0.80)
        
        # FPS Hesaplama (Matematiksel Performans)
        cTime = time.time()
        fps = 1 / (cTime - pTime) if (cTime - pTime) > 0 else 0
        pTime = cTime
        
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        
        # --- 1. KISIM: YÜZ TESPİTİ VE ÖLÇEKLENDİRME ---
        face_results = face_detection.process(rgb_frame)
        en_buyuk_alan = 0
        
        if face_results.detections:
            for detection in face_results.detections:
                bboxC = detection.location_data.relative_bounding_box
                fx, fy = int(bboxC.xmin * w), int(bboxC.ymin * h)
                fw, fh = int(bboxC.width * w), int(bboxC.height * h)
                alan = fw * fh
                if alan > en_buyuk_alan:
                    en_buyuk_alan = alan
                
                # Debug modu açıksa yüzü işaretle
                if debug_modu_aktif:
                    cv2.rectangle(frame, (fx, fy), (fx+fw, fy+fh), (255, 150, 0), 2)

        if en_buyuk_alan > 0:
            yuz_alani_ortalama = (yuz_alani_ortalama * 0.8) + (en_buyuk_alan * 0.2)
        
        toplam_piksel = w * h
        yuz_orani = yuz_alani_ortalama / (toplam_piksel + 1)
        if yuz_orani > 0:
            hedef_olcek = 1.0 + max(0, min(0.7, (0.06 - yuz_orani) * 15))
            yazi_olcegi = round(hedef_olcek, 2)

        # --- 2. KISIM: EL, ÖKLİD GEOMETRİSİ VE OPTİK İZ ---
        hand_results = hands.process(rgb_frame)
        tarif_adimlari = ast.literal_eval(df.iloc[secili_tarif_index]['adimlar'])
        
        ileri_parliyor = False
        geri_parliyor = False
        mesafe = 0
        isaret_x, isaret_y = 0, 0
        
        if hand_results.multi_hand_landmarks:
            for hand_landmarks in hand_results.multi_hand_landmarks:
                # Koordinatları Al (İşaret ve Başparmak)
                isaret_x = int(hand_landmarks.landmark[8].x * w)
                isaret_y = int(hand_landmarks.landmark[8].y * h)
                bas_x = int(hand_landmarks.landmark[4].x * w)
                bas_y = int(hand_landmarks.landmark[4].y * h)
                
                # Sadece beyaz nokta göster (Normal Görünüm)
                if not debug_modu_aktif:
                    cv2.circle(frame, (isaret_x, isaret_y), 6, (255, 255, 255), -1)
                
                # === GELİŞTİRİCİ MATEMATİĞİ (SADECE DEBUG AÇIKSA) ===
                if debug_modu_aktif:
                    # 1. Optik İz (Trajectory - Zamansal Analiz)
                    hareket_kuyrugu.appendleft((isaret_x, isaret_y))
                    for i in range(1, len(hareket_kuyrugu)):
                        if hareket_kuyrugu[i - 1] is None or hareket_kuyrugu[i] is None:
                            continue
                        kalinlik = int(np.sqrt(64 / float(i + 1)) * 2)
                        cv2.line(frame, hareket_kuyrugu[i - 1], hareket_kuyrugu[i], (0, 255, 255), kalinlik)

                    # 2. Öklid Mesafesi ile Tıklama (Pinch) Analizi
                    mesafe = math.hypot(isaret_x - bas_x, isaret_y - bas_y)
                    cv2.circle(frame, (bas_x, bas_y), 8, (255, 0, 255), -1)
                    cv2.circle(frame, (isaret_x, isaret_y), 8, (255, 0, 255), -1)
                    cv2.line(frame, (bas_x, bas_y), (isaret_x, isaret_y), (255, 0, 255), 2)
                    
                    if mesafe < 30: # 30 pikselin altına inerse (Tıklama Eşiği)
                        merkez_x, merkez_y = (bas_x + isaret_x) // 2, (bas_y + isaret_y) // 2
                        cv2.circle(frame, (merkez_x, merkez_y), 15, (0, 255, 0), cv2.FILLED)
                        cv2.putText(frame, "PINCH (TIKLAMA)!", (merkez_x - 50, merkez_y - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)

                # --- STANDART SAYFA GEÇİŞ MANTIĞI ---
                if isaret_x > sag_sinir:
                    ileri_parliyor = True
                    if el_merkezde and guncel_adim < len(tarif_adimlari) - 1:
                        guncel_adim += 1
                        el_merkezde = False
                elif isaret_x < sol_sinir:
                    geri_parliyor = True
                    if el_merkezde and guncel_adim > 0:
                        guncel_adim -= 1
                        el_merkezde = False
                else:
                    el_merkezde = True
        else:
            hareket_kuyrugu.clear() # El kameradan çıkınca izi sıfırla

        # --- ARAYÜZ PARLAMALARI ---
        overlay = frame.copy()
        if geri_parliyor:
            cv2.rectangle(overlay, (0, 0), (sol_sinir, h), (0, 0, 255), -1)
            cv2.addWeighted(overlay, 0.2, frame, 0.8, 0, dst=frame)
        if ileri_parliyor:
            cv2.rectangle(overlay, (sag_sinir, 0), (w, h), (0, 255, 0), -1)
            cv2.addWeighted(overlay, 0.2, frame, 0.8, 0, dst=frame)

        # --- HUD (HEADS-UP DISPLAY) SADECE DEBUG İÇİN KÜÇÜLTÜLMÜŞ VE SOL ALTA ALINMIŞ HALİ ---
        if debug_modu_aktif:
            hud_overlay = frame.copy()
            # Kutu sol alt köşede, daha küçük ve kompakt (h: frame yüksekliği)
            cv2.rectangle(hud_overlay, (10, h - 125), (210, h - 10), (0, 0, 0), -1)
            cv2.addWeighted(hud_overlay, 0.5, frame, 0.5, 0, dst=frame) # %50 Saydam
            
            cv2.putText(frame, "DEV HUD", (15, h - 105), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
            cv2.putText(frame, f"FPS: {int(fps)}", (15, h - 85), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 0), 1)
            cv2.putText(frame, f"Face Ratio: {yuz_orani:.4f}", (15, h - 70), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 0), 1)
            cv2.putText(frame, f"Font Scale: {yazi_olcegi}x", (15, h - 55), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 0), 1)
            
            if hand_results.multi_hand_landmarks:
                cv2.putText(frame, f"Hand: X:{isaret_x} Y:{isaret_y}", (15, h - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 0), 1)
                cv2.putText(frame, f"Pinch: {int(mesafe)} px", (15, h - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 0), 1)
            else:
                cv2.putText(frame, "Hand: Not Detected", (15, h - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 255), 1)
                cv2.putText(frame, "Pinch: N/A", (15, h - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 255), 1)

        ret, buffer = cv2.imencode('.jpg', frame)
        frame = buffer.tobytes()
        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

if __name__ == '__main__':
    print("🚀 HandsFree-Cook Web Sunucusu Çalışıyor: http://127.0.0.1:5000")
    app.run(debug=True, port=5000)