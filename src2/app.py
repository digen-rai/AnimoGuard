
from flask import Flask, render_template, Response, jsonify, request, send_file

from werkzeug.utils import secure_filename 
from camera import VideoCamera
import os
import subprocess

import cv2

import dlib
import pickle
import numpy as np
import threading

import faiss
from train_model import train_face_recognition_model
import datetime
import time
from emotion_detector import EmotionDetector
import psutil # type: ignore

import json
import queue
import requests
import database
from flask import session, redirect, url_for

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB max
app.secret_key = os.environ.get('ANIMOGUARD_SECRET_KEY', os.environ.get('FACEGUARD_SECRET_KEY', 'animoguard_secret_super_key'))
ADMIN_PASSWORD = os.environ.get('ANIMOGUARD_PASSWORD', os.environ.get('FACEGUARD_PASSWORD', 'admin123'))

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'bmp', 'mp4', 'avi', 'mov', 'mkv'}

from camera import CameraRegistry

registry = CameraRegistry()

# Webhook system
webhook_queue = queue.Queue()

def webhook_worker():
    while True:
        try:
            event = webhook_queue.get()
            if event is None:
                break
            urls = database.get_webhooks()
            for url in urls:
                success = False
                last_err = None
                for attempt in range(1, 4):
                    try:
                        requests.post(url, json=event, timeout=5)
                        success = True
                        break
                    except Exception as e:
                        last_err = e
                        if attempt < 3:
                            time.sleep(2 ** attempt)  # 2s on 1st retry, 4s on 2nd retry
                if not success:
                    print(f"[WEBHOOK] Failed to post to {url} after 3 attempts: {last_err}")
                    try:
                        database.log_webhook_error(url, event, str(last_err))
                    except Exception as db_err:
                        print(f"[WEBHOOK] DB error logging webhook failure: {db_err}")
            webhook_queue.task_done()
        except Exception as e:
            print(f"[WEBHOOK] Worker error: {e}")
            time.sleep(1)

threading.Thread(target=webhook_worker, daemon=True, name="WebhookWorker").start()

# Data retention sweeper daemon
def retention_sweep_worker():
    while True:
        try:
            print("[SWEEPER] Starting retention database purge...")
            database.purge_old_events()
        except Exception as e:
            print(f"[SWEEPER] database purge error: {e}")
        # Sweeps every 6 hours
        time.sleep(6 * 3600)

threading.Thread(target=retention_sweep_worker, daemon=True, name="RetentionSweeper").start()

# SSE client queues
sse_clients = []
sse_lock = threading.Lock()

def register_sse_client():
    q = queue.Queue()
    with sse_lock:
        sse_clients.append(q)
    return q

def unregister_sse_client(q):
    with sse_lock:
        if q in sse_clients:
            sse_clients.remove(q)

def broadcast_event(event):
    # Enqueue for webhooks
    webhook_queue.put(event)
    # Enqueue for active SSE streams
    with sse_lock:
        for q in sse_clients:
            q.put(event)
            
    # Phase 4: Slice alert clip in the background
    if event.get('event_type') in ['HIGH_STRESS', 'HIGH_STRESS_UNKNOWN', 'INTRUDER']:
        camera_id = event.get('camera_id', 'cam_0')
        event_ts = event.get('timestamp')
        event_id = event.get('id')
        if event_id:
            import camera
            threading.Thread(
                target=camera.extract_clip,
                args=(camera_id, event_ts, event_id),
                daemon=True,
                name=f"ClipExtractor-{event_id}"
            ).start()

    # Phase 5: Trigger Email and SMS notifications in the background
    from notifier import EmailNotifier, SmsNotifier
    threading.Thread(
        target=EmailNotifier.send_alert,
        args=(event,),
        daemon=True,
        name="EmailNotifier"
    ).start()
    threading.Thread(
        target=SmsNotifier.send_alert,
        args=(event,),
        daemon=True,
        name="SmsNotifier"
    ).start()

def setup_camera_callbacks(cam):
    if broadcast_event not in cam.alert_callbacks:
        cam.alert_callbacks.append(broadcast_event)

# Authentication filter
@app.before_request
def require_login():
    if (request.path.startswith('/api/') or request.path.startswith('/video_feed')) and request.path not in ['/api/login', '/api/auth/status']:
        if not session.get('logged_in'):
            return jsonify({'error': 'Unauthorized', 'message': 'Authentication required'}), 401

# Paths for recognition
# pyrefly: ignore [missing-import]
import face_recognition_models

# Paths for recognition - dynamically loaded
PREDICTOR_PATH = face_recognition_models.pose_predictor_model_location()
FACE_RECOG_MODEL_PATH = face_recognition_models.face_recognition_model_location()
CNN_FACE_DETECTOR_PATH = face_recognition_models.cnn_face_detector_model_location()
CASCADE_PATH = "Face_cascade.xml"
KNN_MODEL_PATH = "trained_knn_model.clf"

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

camera_lock = threading.Lock()

def get_camera(camera_id="cam_0"):
    cam = registry.get_camera(camera_id)
    if cam is None:
        with camera_lock:
            cam = registry.get_camera(camera_id)
            if cam is None:
                # Load from database
                cam_info = database.get_camera_by_id(camera_id)
                if cam_info is None and camera_id == "cam_0":
                    database.add_camera("cam_0", "Default Camera", "0", 1)
                    cam_info = {'camera_id': 'cam_0', 'label': 'Default Camera', 'source': '0', 'enabled': 1}
                
                if cam_info and cam_info.get('enabled', 1):
                    cam = registry.add_camera(camera_id, cam_info['source'])
                    setup_camera_callbacks(cam)
    return cam

def load_recognition_models():
    """Load models for file processing"""
    models = {}
    models['sp'] = dlib.shape_predictor(PREDICTOR_PATH) # type: ignore
    models['facerec'] = dlib.face_recognition_model_v1(FACE_RECOG_MODEL_PATH) # type: ignore
    models['haar'] = cv2.CascadeClassifier(CASCADE_PATH)
    models['hog'] = dlib.get_frontal_face_detector() # type: ignore
    models['cnn'] = dlib.cnn_face_detection_model_v1(CNN_FACE_DETECTOR_PATH) # type: ignore
    models['emotion'] = EmotionDetector()
    
    # Load FAISS
    p_index = KNN_MODEL_PATH.replace(".clf", ".index")
    p_labels = KNN_MODEL_PATH.replace(".clf", "_labels.pkl")
    
    if os.path.exists(p_index) and os.path.exists(p_labels):
        models['faiss_index'] = faiss.read_index(p_index)
        with open(p_labels, 'rb') as f:
            models['faiss_labels'] = pickle.load(f)
            
    return models

def process_image_file(filepath, model_type='haar'):
    """Process uploaded image"""
    models = load_recognition_models()
    frame = cv2.imread(filepath)
    if frame is None:
        return None
    
    predictions = detect_and_recognize_file(frame, models, model_type)
    frame = draw_predictions_file(frame, predictions)
    
    # Save processed image
    output_path = filepath.replace('.', '_processed.')
    cv2.imwrite(output_path, frame)
    return output_path, len(predictions)

def detect_and_recognize_file(frame, models, method='haar'):
    """Detect and recognize faces in a frame"""
    faces_rect = []
    h_frame, w_frame = frame.shape[:2]
    
    # Detection
    if method == 'haar':
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        rects = models['haar'].detectMultiScale(gray, 1.1, 5, minSize=(30, 30))
        faces_rect = rects
    elif method == 'hog':
        rgb = np.ascontiguousarray(frame[:, :, ::-1])
        dets = models['hog'](rgb, 1)
        for det in dets:
            faces_rect.append((det.left(), det.top(), det.width(), det.height()))
    elif method == 'cnn':
        rgb = np.ascontiguousarray(frame[:, :, ::-1])
        upsample = 0 if h_frame*w_frame > 1920*1080 else 1
        dets = models['cnn'](rgb, upsample)
        for det in dets:
            rect = det.rect
            faces_rect.append((rect.left(), rect.top(), rect.width(), rect.height()))
    
    # Recognition
    predictions = []
    if len(faces_rect) > 0:
        rgb = np.ascontiguousarray(frame[:, :, ::-1])
        
        # Pre-process all face locations for dlib/face_recognition
        # faces_rect is (x, y, w, h)
        locations = []
        for (x, y, w, h) in faces_rect:
            locations.append((int(y), int(x+w), int(y+h), int(x)))
            
        # Try to get encodings for recognition
        encodings = []
        try:
            # Using dlib models manually as per existing code structure in app.py
            for (top, right, bottom, left) in locations:
                try:
                    rect = dlib.rectangle(left, top, right, bottom) # type: ignore
                    shape = models['sp'](rgb, rect)
                    desc = models['facerec'].compute_face_descriptor(rgb, shape, 1)
                    encodings.append(np.array(desc))
                except:
                    encodings.append(None)
        except Exception as e:
            print(f"File Encoding Error: {e}")
            encodings = [None] * len(locations)

        # Process each face
        for i, loc in enumerate(locations):
            name = "Unknown"
            face_conf = 0.0
            
            # Recognition if FAISS index exists
            faiss_index = models.get('faiss_index')
            faiss_labels = models.get('faiss_labels')
            
            current_encoding = encodings[i] if i < len(encodings) else None
            if current_encoding is not None and faiss_index:
                try:
                    encoding = current_encoding.reshape(1, -1).astype('float32')
                    distances, indices = faiss_index.search(encoding, 1)
                    
                    dist = distances[0][0]
                    idx = indices[0][0]
                    
                    is_match = dist <= 0.45
                    
                    if is_match and idx in faiss_labels:
                        name = faiss_labels[idx]
                        face_conf = max(0, (1.0 - dist))
                except:
                    pass
            
            # Emotion
            face_roi = models['emotion'].crop_face(frame, loc)
            
            emo_label, emo_conf = "Unknown", 0.0
            if face_roi.size > 0:
                try:
                    emo_label, emo_conf = models['emotion'].detect_emotion(face_roi)
                    if emo_conf < models['emotion'].threshold:
                        emo_label = "Neutral"
                except:
                    pass
                    
            predictions.append((name, loc, face_conf, emo_label, emo_conf))
    
    return predictions

def draw_predictions_file(frame, predictions):
    """Draw bounding boxes on frame"""
    for name, (top, right, bottom, left), face_conf, emo_label, emo_conf in predictions:
        color = (0, 0, 255) if name == "Unknown" else (0, 255, 0)
        cv2.rectangle(frame, (left, top), (right, bottom), color, 3)
        
        # Prepare label text
        if name == "Unknown":
            label = "Unknown"
        else:
            label = f"{name} ({face_conf*100:.0f}%)"
            
        emotion_text = f"{emo_label} ({emo_conf*100:.0f}%)"
        
        font = cv2.FONT_HERSHEY_DUPLEX
        font_scale = 0.6
        font_thickness = 1
        
        (tw, th), _ = cv2.getTextSize(label, font, font_scale, font_thickness)
        cv2.rectangle(frame, (left, bottom - th - 10), (left + tw + 10, bottom), color, -1)
        cv2.putText(frame, label, (left + 5, bottom - 5), font, font_scale, (0, 0, 0), font_thickness)
        
        # Draw Emotion
        (emo_w, emo_h), _ = cv2.getTextSize(emotion_text, font, font_scale, font_thickness)
        cv2.rectangle(frame, (left, top - emo_h - 10), (left + emo_w + 10, top), (255, 0, 0), -1)
        cv2.putText(frame, emotion_text, (left + 5, top - 5), font, font_scale, (255, 255, 255), font_thickness)
    return frame

@app.route('/favicon.ico')
def favicon():
    return '', 204

@app.route('/')
def index():
    return render_template('index.html')

def gen(camera):
    # Nitro Robust MJPEG Generator
    last_id = -9999
    while True:
        try:
            # The Nitro engine is non-blocking, so we poll at high frequency
            frame, current_id = camera.get_frame(last_id)
            
            # Yield if ID changed (either new frame or new status)
            if frame and current_id != last_id:
                last_id = current_id
                
                header = (b'--frame\r\n'
                         b'Content-Type: image/jpeg\r\n'
                         b'Content-Length: ' + str(len(frame)).encode() + b'\r\n\r\n')
                yield (header + frame + b'\r\n')
            
            # Adaptive sleep: fast during streaming, slow during loading
            time.sleep(0.01 if current_id >= 0 else 0.5)
                
        except GeneratorExit:
            break
        except Exception as e:
            print(f"[NITRO-STREAM] Error: {e}")
            time.sleep(1.0)

@app.route('/video_feed')
@app.route('/video_feed/<camera_id>')
def video_feed(camera_id="cam_0"):
    camera_id = request.args.get('camera_id', camera_id)
    cam = get_camera(camera_id)
    if cam is None:
        from camera import get_placeholder_frame
        return Response(get_placeholder_frame("Camera Offline / Disabled"), mimetype="image/jpeg")
    obj = Response(gen(cam),
                    mimetype='multipart/x-mixed-replace; boundary=frame')
    # Add robust headers to prevent browser caching/buffering issues
    obj.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    obj.headers['Pragma'] = 'no-cache'
    obj.headers['Expires'] = '0'
    obj.headers['Connection'] = 'close'
    return obj

@app.route('/api/config', methods=['POST'])
def config():
    data = request.json or {}
    camera_id = data.get('camera_id', 'cam_0')
    cam = get_camera(camera_id)
    if cam and 'model' in data:
        cam.set_model(data['model'])
    return jsonify({'status': 'success', 'model': cam.current_model_type if cam else 'haar'})

@app.route('/api/stats')
def stats():
    camera_id = request.args.get('camera_id', 'cam_0')
    cam = get_camera(camera_id)
    if cam is None:
        return jsonify({
            'faces': 0, 'names': [], 'emotions': [], 'distances': [],
            'frame_count': 0, 'processing_count': 0, 'capture_fps': 0.0, 'processing_fps': 0.0,
            'unknown_faces_count': 0, 'error': 'Camera offline'
        })
    preds = cam.get_predictions()
    
    # In Nitro mode, these metrics are accessed safely through the engine
    stats_data = {
        'faces':            len(preds),
        'names':            [p[0] for p in preds],
        'emotions':         [p[3] for p in preds],
        'distances':        [p[4] for p in preds],
        'frame_count':      cam.frame_count,
        'processing_count': cam.last_predictions_count,
        'capture_fps':      cam.fps,
        'processing_fps':   cam.processing_fps,
        'unknown_faces_count': sum(1 for p in preds if p[0] == "Unknown")
    }
    return jsonify(stats_data)

@app.route('/api/register', methods=['POST'])
def register_face():
    data = request.json or {}
    name = data.get('name')
    idx = data.get('face_idx', 0)
    consent = data.get('consent', False)
    camera_id = data.get('camera_id', 'cam_0')
    
    if not name:
        return jsonify({'status': 'error', 'message': 'Name is required'}), 400

    if not consent:
        return jsonify({'status': 'error', 'message': 'Consent to store facial biometric data is required'}), 400
    
    cam = get_camera(camera_id)
    if cam is None:
        return jsonify({'status': 'error', 'message': 'Camera not available'}), 400
        
    image_bytes = cam.capture_face_roi(idx)
    
    if image_bytes is None:
        return jsonify({'status': 'error', 'message': 'Could not capture face. Is a face detected?'}), 400
    
    # Create directory
    train_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "training_data", name)
    if not os.path.exists(train_dir):
        os.makedirs(train_dir)
    
    # Save file
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"capture_{timestamp}.jpg"
    filepath = os.path.join(train_dir, filename)
    
    with open(filepath, 'wb') as f:
        f.write(image_bytes)
        
    try:
        database.log_registration(name, consent_given=1)
    except Exception as e:
        print(f"[DB] Registration logging error: {e}")
    
    return jsonify({'status': 'success', 'message': f'Face captured for {name}. Ready to retrain.'})

@app.route('/api/retrain', methods=['POST'])
def retrain():
    def do_retrain():
        print("[ADMIN] Starting background retraining...")
        try:
            # OPTIMIZATION: Set low priority so camera feed doesn't stutter
            p = psutil.Process(os.getpid())
            if os.name == 'nt':
                p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            else:
                p.nice(10) # Nice 10 for Unix
                
            # Fix: Use absolute paths so it works regardless of CWD
            base_path = os.path.dirname(os.path.abspath(__file__))
            train_dir = os.path.join(base_path, "training_data")
            model_path = os.path.join(base_path, "trained_knn_model.clf")
            
            success = train_face_recognition_model(
                training_dir=train_dir,
                model_save_path=model_path
            )
            
            if success:
                print(f"[ADMIN] Retraining successful. Model saved to {model_path}")
                # Reload models for all active cameras in registry
                for cid in registry.list_cameras():
                    c = registry.get_camera(cid)
                    if c:
                        c.reload_models()
            else:
                print("[ADMIN] Retraining failed to find data or encode faces.")
                
            # Restore priority
            if os.name == 'nt':
                p.nice(psutil.NORMAL_PRIORITY_CLASS)
            else:
                p.nice(0)
        except Exception as e:
            print(f"[ADMIN] Retraining error: {e}")

    # Run in background to avoid blocking
    thread = threading.Thread(target=do_retrain)
    thread.start()
    
    return jsonify({'status': 'success', 'message': 'Retraining started in background.'})
@app.route('/api/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    
    file = request.files['file']
    if not file.filename:
        return jsonify({'error': 'No file selected'}), 400
    
    if not allowed_file(file.filename):
        return jsonify({'error': 'Invalid file type'}), 400
    
    filename = secure_filename(file.filename)
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(filepath)
    
    # Get model from request
    model_type = request.form.get('model', 'haar')
    
    # Process based on file type
    ext = filename.rsplit('.', 1)[1].lower()
    if ext in ['png', 'jpg', 'jpeg', 'bmp']:
        result = process_image_file(filepath, model_type)
        if result is None:
            return jsonify({'error': 'Failed to read image file'}), 400
        output_path, face_count = result
        return jsonify({
            'status': 'success',
            'type': 'image',
            'filename': os.path.basename(output_path),
            'faces': face_count
        })
    else:
        # For videos, just acknowledge upload
        return jsonify({
            'status': 'success',
            'type': 'video',
            'filename': filename,
            'message': 'Video uploaded. Processing not yet implemented.'
        })

@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_file(os.path.join(app.config['UPLOAD_FOLDER'], filename))

# ── Authentication Endpoints ─────────────────────────────────────────
@app.route('/api/auth/status')
def auth_status():
    return jsonify({'authenticated': bool(session.get('logged_in'))})

@app.route('/api/login', methods=['POST'])
def login_api():
    data = request.json or {}
    password = data.get('password')
    if password == ADMIN_PASSWORD:
        session['logged_in'] = True
        return jsonify({'status': 'success', 'message': 'Logged in successfully'})
    return jsonify({'status': 'error', 'message': 'Invalid password'}), 401

@app.route('/api/logout', methods=['POST'])
def logout_api():
    session.pop('logged_in', None)
    return jsonify({'status': 'success'})

# ── Surveillance Alerts & Webhooks ───────────────────────────────────
@app.route('/api/alerts')
def get_alerts():
    limit = request.args.get('limit', 100, type=int)
    name = request.args.get('name')
    event_type = request.args.get('type')
    from_ts = request.args.get('from')
    to_ts = request.args.get('to')
    
    events = database.get_events_filtered(name=name, event_type=event_type, from_ts=from_ts, to_ts=to_ts, limit=limit)
    return jsonify(events)

@app.route('/api/alerts/export')
def export_alerts():
    import csv
    import io
    limit = request.args.get('limit', 1000, type=int)
    name = request.args.get('name')
    event_type = request.args.get('type')
    from_ts = request.args.get('from')
    to_ts = request.args.get('to')
    
    events = database.get_events_filtered(name=name, event_type=event_type, from_ts=from_ts, to_ts=to_ts, limit=limit)
    
    dest = io.StringIO()
    writer = csv.writer(dest)
    
    # Header
    writer.writerow(['id', 'name', 'timestamp', 'event_type', 'dominant_emotion', 'stress_score', 'description', 'camera_id', 'clip_path'])
    
    for ev in events:
        writer.writerow([
            ev.get('id', ''),
            ev.get('name', ''),
            ev.get('timestamp', ''),
            ev.get('event_type', ''),
            ev.get('dominant_emotion', ''),
            ev.get('stress_score', ''),
            ev.get('description', ''),
            ev.get('camera_id', ''),
            ev.get('clip_path', '')
        ])
        
    output = io.BytesIO()
    output.write(dest.getvalue().encode('utf-8'))
    output.seek(0)
    
    return send_file(
        output,
        mimetype='text/csv',
        as_attachment=True,
        download_name=f"animoguard_alerts_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

@app.route('/api/alerts/stream')
def alerts_stream():
    def event_stream():
        q = register_sse_client()
        try:
            yield f"data: {{\"status\": \"connected\"}}\n\n"
            while True:
                try:
                    event = q.get(timeout=20)
                    yield f"data: {json.dumps(event)}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            unregister_sse_client(q)
            
    return Response(event_stream(), mimetype="text/event-stream")

@app.route('/api/webhooks', methods=['GET', 'POST', 'DELETE'])
def manage_webhooks():
    if request.method == 'GET':
        return jsonify(database.get_webhooks())
    elif request.method == 'POST':
        data = request.json or {}
        url = data.get('url')
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        success = database.add_webhook(url)
        if success:
            return jsonify({'status': 'success', 'message': f'Webhook {url} registered.'})
        return jsonify({'status': 'error', 'message': 'Webhook already exists.'}), 400
    else:
        data = request.json or {}
        url = data.get('url')
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        database.remove_webhook(url)
        return jsonify({'status': 'success', 'message': f'Webhook {url} removed.'})

@app.route('/api/webhooks/errors', methods=['GET'])
def get_webhook_errors():
    limit = request.args.get('limit', 100, type=int)
    errors = database.get_webhook_errors(limit)
    return jsonify(errors)

@app.route('/api/cameras', methods=['GET', 'POST', 'DELETE'])
def manage_cameras():
    if request.method == 'GET':
        return jsonify(database.get_cameras())
    elif request.method == 'POST':
        data = request.json or {}
        camera_id = data.get('camera_id')
        label = data.get('label')
        source = data.get('source')
        enabled = int(data.get('enabled', 1))
        
        if not camera_id or not label or source is None:
            return jsonify({'error': 'camera_id, label, and source are required'}), 400
            
        success = database.add_camera(camera_id, label, source, enabled)
        if success:
            if enabled:
                registry.add_camera(camera_id, source)
                cam = registry.get_camera(camera_id)
                setup_camera_callbacks(cam)
            else:
                registry.remove_camera(camera_id)
            return jsonify({'status': 'success', 'message': f'Camera {label} configured.'})
        return jsonify({'status': 'error', 'message': 'Failed to save camera.'}), 500
    else:
        data = request.json or {}
        camera_id = data.get('camera_id')
        if not camera_id:
            return jsonify({'error': 'camera_id is required'}), 400
        database.remove_camera(camera_id)
        registry.remove_camera(camera_id)
        return jsonify({'status': 'success', 'message': f'Camera {camera_id} removed.'})

@app.route('/api/cameras/stats', methods=['GET'])
def cameras_stats():
    cams = database.get_cameras()
    result = []
    for c in cams:
        cid = c['camera_id']
        label = c['label']
        enabled = c['enabled']
        
        cam = registry.get_camera(cid)
        if cam and enabled:
            preds = cam.get_predictions()
            active_alerts = 0
            for p in preds:
                if p[0] not in ["Scanning", "Scanning...", "Analyzing...", "..."]:
                    # check if stress score is high
                    if cam.stress_engine.get_stress_score(p[0]) >= 70.0:
                        active_alerts += 1
            
            result.append({
                'camera_id': cid,
                'label': label,
                'enabled': enabled,
                'fps': cam.fps,
                'faces_count': len(preds),
                'active_alerts': active_alerts,
                'error_msg': cam.error_msg
            })
        else:
            result.append({
                'camera_id': cid,
                'label': label,
                'enabled': enabled,
                'fps': 0.0,
                'faces_count': 0,
                'active_alerts': 0,
                'error_msg': 'Offline'
            })
    return jsonify(result)

# ── Configuration Settings ───────────────────────────────────────────
@app.route('/api/settings', methods=['GET', 'POST'])
def manage_settings():
    if request.method == 'GET':
        return jsonify({
            'camera_index': database.get_setting('camera_index', '0'),
            'retention_days': database.get_setting('retention_days', '7'),
            'stress_threshold': database.get_setting('stress_threshold', '70.0'),
            'stress_cooldown_seconds': database.get_setting('stress_cooldown_seconds', '30'),
            'recording_enabled': database.get_setting('recording_enabled', '0'),
            'recording_quality': database.get_setting('recording_quality', '80'),
            'storage_limit_gb': database.get_setting('storage_limit_gb', '20'),
            'smtp_host': database.get_setting('smtp_host', ''),
            'smtp_port': database.get_setting('smtp_port', '587'),
            'smtp_user': database.get_setting('smtp_user', ''),
            'smtp_password': database.get_setting('smtp_password', ''),
            'smtp_from': database.get_setting('smtp_from', ''),
            'alert_recipients': database.get_setting('alert_recipients', ''),
            'email_alerts_enabled': database.get_setting('email_alerts_enabled', '0'),
            'twilio_account_sid': database.get_setting('twilio_account_sid', ''),
            'twilio_auth_token': database.get_setting('twilio_auth_token', ''),
            'twilio_from_number': database.get_setting('twilio_from_number', ''),
            'sms_recipients': database.get_setting('sms_recipients', ''),
            'sms_alerts_enabled': database.get_setting('sms_alerts_enabled', '0')
        })
    else:
        data = request.json or {}
        if 'camera_index' in data:
            database.set_setting('camera_index', str(data['camera_index']))
        if 'retention_days' in data:
            database.set_setting('retention_days', str(data['retention_days']))
        if 'stress_threshold' in data:
            database.set_setting('stress_threshold', str(data['stress_threshold']))
        if 'stress_cooldown_seconds' in data:
            database.set_setting('stress_cooldown_seconds', str(data['stress_cooldown_seconds']))
        if 'recording_enabled' in data:
            database.set_setting('recording_enabled', str(data['recording_enabled']))
        if 'recording_quality' in data:
            database.set_setting('recording_quality', str(data['recording_quality']))
        if 'storage_limit_gb' in data:
            database.set_setting('storage_limit_gb', str(data['storage_limit_gb']))
        return jsonify({'status': 'success', 'message': 'Settings updated successfully'})

# ── Recordings & Notification Settings Endpoints ────────────────────────
@app.route('/api/recordings')
def get_recordings_api():
    camera_id = request.args.get('camera_id')
    limit = request.args.get('limit', 100, type=int)
    recordings = database.get_recordings(camera_id, limit)
    return jsonify(recordings)

@app.route('/api/recordings/<int:event_id>/download')
def download_clip(event_id):
    event = database.get_event_by_id(event_id)
    if not event:
        return jsonify({'error': 'Event not found'}), 404
    clip_path = event.get('clip_path')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found or not yet generated'}), 404
    return send_file(clip_path, as_attachment=True)

@app.route('/api/settings/email', methods=['POST'])
def save_email_settings():
    data = request.json or {}
    fields = ['smtp_host', 'smtp_port', 'smtp_user', 'smtp_password', 'smtp_from', 'alert_recipients', 'email_alerts_enabled']
    for field in fields:
        if field in data:
            database.set_setting(field, str(data[field]))
    return jsonify({'status': 'success', 'message': 'Email settings updated successfully'})

@app.route('/api/settings/email/test', methods=['POST'])
def test_email_settings():
    data = request.json or {}
    fields = ['smtp_host', 'smtp_port', 'smtp_user', 'smtp_password', 'smtp_from', 'alert_recipients']
    test_event = {
        'event_type': 'TEST_ALERT',
        'name': 'Test Subject',
        'timestamp': datetime.datetime.now().isoformat(),
        'camera_id': 'cam_0',
        'dominant_emotion': 'Neutral',
        'stress_score': 0.0,
        'description': 'This is a test notification from your AnimoGuard system.'
    }
    
    from notifier import EmailNotifier
    old_values = {}
    for field in fields:
        if field in data:
            old_values[field] = database.get_setting(field)
            database.set_setting(field, str(data[field]))
            
    old_enabled = database.get_setting('email_alerts_enabled')
    database.set_setting('email_alerts_enabled', '1')
    
    success = EmailNotifier.send_alert(test_event)
    
    for field, old_val in old_values.items():
        if old_val is not None:
            database.set_setting(field, old_val)
    if old_enabled is not None:
        database.set_setting('email_alerts_enabled', old_enabled)
        
    if success:
        return jsonify({'status': 'success', 'message': 'Test email sent successfully!'})
    else:
        return jsonify({'status': 'error', 'message': 'Failed to send test email. Check server logs.'}), 500

@app.route('/api/settings/sms', methods=['POST'])
def save_sms_settings():
    data = request.json or {}
    fields = ['twilio_account_sid', 'twilio_auth_token', 'twilio_from_number', 'sms_recipients', 'sms_alerts_enabled']
    for field in fields:
        if field in data:
            database.set_setting(field, str(data[field]))
    return jsonify({'status': 'success', 'message': 'SMS settings updated successfully'})

@app.route('/api/settings/sms/test', methods=['POST'])
def test_sms_settings():
    data = request.json or {}
    fields = ['twilio_account_sid', 'twilio_auth_token', 'twilio_from_number', 'sms_recipients']
    test_event = {
        'event_type': 'TEST_ALERT',
        'name': 'Test Subject',
        'timestamp': datetime.datetime.now().isoformat(),
        'camera_id': 'cam_0',
        'dominant_emotion': 'Neutral',
        'stress_score': 0.0,
        'description': 'This is a test SMS notification from your AnimoGuard system.'
    }
    
    from notifier import SmsNotifier
    old_values = {}
    for field in fields:
        if field in data:
            old_values[field] = database.get_setting(field)
            database.set_setting(field, str(data[field]))
            
    old_enabled = database.get_setting('sms_alerts_enabled')
    database.set_setting('sms_alerts_enabled', '1')
    
    success = SmsNotifier.send_alert(test_event)
    
    for field, old_val in old_values.items():
        if old_val is not None:
            database.set_setting(field, old_val)
    if old_enabled is not None:
        database.set_setting('sms_alerts_enabled', old_enabled)
        
    if success:
        return jsonify({'status': 'success', 'message': 'Test SMS sent successfully!'})
    else:
        return jsonify({'status': 'error', 'message': 'Failed to send test SMS. Check server logs.'}), 500

# ── Analytics Endpoint ───────────────────────────────────────────────
@app.route('/api/analytics')
def get_analytics():
    try:
        conn = database.get_db_connection()
        cursor = conn.cursor()
        
        # 1. Total alert count
        cursor.execute('SELECT COUNT(*) as total FROM events')
        total_alerts = cursor.fetchone()['total']
        
        # 2. Alerts by emotion distribution
        cursor.execute('SELECT dominant_emotion, COUNT(*) as count FROM events GROUP BY dominant_emotion')
        emotion_dist = {row['dominant_emotion']: row['count'] for row in cursor.fetchall()}
        
        # 3. Alerts by person distribution
        cursor.execute('SELECT name, COUNT(*) as count FROM events GROUP BY name')
        person_dist = {row['name']: row['count'] for row in cursor.fetchall()}
        
        # 4. Stress levels over time
        cursor.execute('SELECT timestamp, name, stress_score FROM events ORDER BY timestamp DESC LIMIT 50')
        rows = cursor.fetchall()
        stress_timeline = [
            {
                'timestamp': row['timestamp'],
                'name': row['name'],
                'stress_score': row['stress_score']
            } for row in rows
        ]
        stress_timeline.reverse()
        
        # 5. Registration stats
        cursor.execute('SELECT COUNT(*) as count FROM registrations')
        reg_count = cursor.fetchone()['count']
        
        conn.close()
        
        return jsonify({
            'total_alerts': total_alerts,
            'emotion_distribution': emotion_dist,
            'person_distribution': person_dist,
            'stress_timeline': stress_timeline,
            'registered_faces_count': reg_count
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def kill_port(port):
    import platform
    try:
        if platform.system() == "Windows":
            # Windows command to find and kill process on port
            # Using netstat and taskkill
            result = subprocess.run(f'netstat -ano | findstr :{port}', shell=True, capture_output=True, text=True)
            if result.stdout:
                # Extract PIDs (last column)
                pids = set()
                for line in result.stdout.strip().split('\n'):
                    parts = line.split()
                    if parts:
                        pids.add(parts[-1])
                for pid in pids:
                    subprocess.run(f'taskkill /F /PID {pid}', shell=True, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        else:
            result = subprocess.run(f"lsof -ti :{port}", shell=True, capture_output=True, text=True)
            if result.stdout:
                for pid in result.stdout.strip().split('\n'):
                    if pid:
                        subprocess.run(f"kill -9 {pid}", shell=True, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except Exception:
        pass

# Startup: Initialize all enabled cameras from database so threads are running
try:
    cams = database.get_cameras()
    for c in cams:
        if c.get('enabled', 1):
            print(f"[STARTUP] Initializing camera: {c['camera_id']} ({c['source']})")
            get_camera(c['camera_id'])
except Exception as e:
    print(f"[STARTUP] Error initializing cameras: {e}")

if __name__ == '__main__':
    kill_port(5002)
    app.run(host='0.0.0.0', port=5002, debug=False)
