import cv2
import pickle
import os
import numpy as np
import time
import face_recognition
import faiss
from emotion_detector import EmotionDetector
import threading
from stress_engine import StressEngine
import database
from datetime import datetime, timedelta


# ── Setup ────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Limit OpenCV's own thread pool — we manage our own parallelism
cv2.setNumThreads(1)


def get_placeholder_frame(text="Camera Error"):
    # Create a slightly lighter background for better visibility
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (35, 38, 48) # Sleek Dark Blue-Gray
    
    # Draw centered text
    font = cv2.FONT_HERSHEY_DUPLEX
    scale = 0.8
    thickness = 1
    
    # Split text into lines if too long
    lines = text.split('\n')
    for i, line in enumerate(lines):
        (tw, th), _ = cv2.getTextSize(line, font, scale, thickness)
        tx = (640 - tw) // 2
        ty = (240 + th // 2) + (i * 35)
        cv2.putText(img, line, (tx, ty), font, scale, (220, 220, 230), thickness)
    
    # Add a border-like accent
    cv2.rectangle(img, (20, 20), (620, 460), (60, 65, 85), 1)
    
    _, jpeg = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return jpeg.tobytes()


class VideoCamera(object):
    """
    Nitro-Decoupled Pipeline
    ──────────────────────────
    T0  ModelLoadThread -> Background heavy model loading
    T1  CaptureThread   -> Hardware read, isolated & non-blocking
    T2  DetectThread    -> Face detection
    T3  RecogThread     -> AI Recognition
    T4  EncodeThread    -> UI Rendering + JPEG
    """

    def __init__(self, camera_id: str, source: str | int):
        self.camera_id = camera_id
        self.source: str | int = source
        try:
            self.source = int(source)
        except ValueError:
            pass

        print(f"[NITRO] Initializing Decoupled Engine for {camera_id} (source={source})...")
        self.start_time = time.time()
        
        # ── Decoupled Locks ───────────────────────────────────────────
        self._lock_raw    = threading.Lock() # T1 -> T2, T4
        self._lock_locs   = threading.Lock() # T2 -> T3, T4
        self._lock_recog  = threading.Lock() # T3 -> T4
        self._lock_output = threading.Lock() # T4 -> Web

        # ── Thread Synchronization ────────────────────────────────────
        self._cond_raw    = threading.Condition(self._lock_raw)
        self._cond_output = threading.Condition(self._lock_output)

        # ── State Containers ──────────────────────────────────────────
        self.video = None
        self.models = {}
        self.current_model_type = 'haar'
        
        # Buffers
        self._raw_frame: np.ndarray = np.zeros((480, 640, 3), dtype=np.uint8)
        self._raw_frame_id  = 0
        self._face_locs     = []
        self._face_locs_id  = 0
        self._recog_results = []
        self._recog_locs    = []
        self._output_jpeg   = None
        self._output_id     = 0

        # Stats
        self.frame_count    = 0
        self.fps            = 0.0
        self.processing_fps = 0.0
        self.last_predictions_count = 0
        
        # Surveillance states
        self.stress_engine = StressEngine()
        self.alert_callbacks = []
        self.active_camera_idx = None
        self._unknown_face_tracker = {}
        self._intruder_cooldowns = {}

        try:
            database.purge_old_events()
        except Exception as db_err:
            print(f"[DB] Initial purge error: {db_err}")
        
        # Flags
        self.models_ready   = False
        self.camera_ready   = False
        self.error_msg      = None
        self.stopped        = False
        self.current_backend = "Checking..."
        self.warmup_progress = 0
        self.process_nth_frame = 2 # Process every 2nd frame for detection (cuts CPU load by 50%)
        
        # Internal Metrics
        self._perf_detect_ms = 0
        self._perf_encode_ms = 0
        self._perf_recog_ms  = 0

        # ── Start Pipeline ────────────────────────────────────────────
        threading.Thread(target=self._model_load_thread, daemon=True, name="T0-Models").start()
        threading.Thread(target=self._capture_thread,    daemon=True, name="T1-Capture").start()
        threading.Thread(target=self._detect_thread,     daemon=True, name="T2-Detect").start()
        threading.Thread(target=self._recog_thread,      daemon=True, name="T3-Recog").start()
        threading.Thread(target=self._encode_thread,     daemon=True, name="T4-Encode").start()
        threading.Thread(target=self._recording_thread,  daemon=True, name="T5-Record").start()

        self._initialized = True

    # ── T0: Model Loading (Isolated) ───────────────────────────────
    def _model_load_thread(self):
        try:
            p_index = os.path.join(BASE_DIR, "trained_knn_model.index")
            p_labels = os.path.join(BASE_DIR, "trained_knn_model_labels.pkl")
            p_cascade = os.path.join(BASE_DIR, "Face_cascade.xml")
            
            models = {}
            if os.path.exists(p_index) and os.path.exists(p_labels):
                models['faiss_index'] = faiss.read_index(p_index)
                with open(p_labels, 'rb') as f:
                    models['faiss_labels'] = pickle.load(f)
                print("[NITRO] FAISS Backend Loaded")
            
            if os.path.exists(p_cascade):
                models['haar'] = cv2.CascadeClassifier(p_cascade)
            models['emotion'] = EmotionDetector()
            
            self.models = models
            self.models_ready = True
            print("[NITRO] Models Ready")
        except Exception as e:
            self.error_msg = f"Model Failure: {str(e)}"

    # ── T1: Capture (Hardware Isolated) ───────────────────────────
    def _capture_thread(self):
        import platform
        
        # Preference based on OS (only relevant if source is integer)
        is_rtsp = isinstance(self.source, str) and (self.source.startswith("rtsp://") or self.source.startswith("http://") or self.source.startswith("https://"))
        
        backends_dict = {}
        if not is_rtsp:
            if platform.system() == "Windows":
                backends_dict = {"MSMF": cv2.CAP_MSMF, "DSHOW": cv2.CAP_DSHOW, "ANY": cv2.CAP_ANY}
            elif platform.system() == "Darwin":
                backends_dict = {"AVFOUNDATION": cv2.CAP_AVFOUNDATION, "ANY": cv2.CAP_ANY}
            else:
                backends_dict = {"V4L2": cv2.CAP_V4L2, "ANY": cv2.CAP_ANY}
        else:
            backends_dict = {"RTSP": cv2.CAP_ANY}

        # High-Speed Loop
        fps_ctr = 0
        t_fps = time.time()
        consecutive_failures = 0
        
        while not self.stopped:
            # Open camera
            if self.video is None:
                opened = False
                try:
                    src_val = int(self.source) if not is_rtsp else self.source
                except ValueError:
                    src_val = self.source
                    
                for b_name, b_id in backends_dict.items():
                    self.current_backend = b_name
                    cap = cv2.VideoCapture(src_val, b_id)
                    if cap.isOpened():
                        # Configure
                        if not is_rtsp:
                            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG')) # type: ignore
                            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                            cap.set(cv2.CAP_PROP_FPS, 30)
                            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1) # ZERO latency
                        else:
                            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                            
                        ok, _ = cap.read()
                        if ok:
                            self.video = cap
                            self.camera_ready = True
                            opened = True
                            print(f"[NITRO] Camera Locked: {self.camera_id} source={self.source} via {self.current_backend}")
                            break
                        cap.release()
                if not opened:
                    print(f"[NITRO] Failed to open camera {self.camera_id} (source={self.source})")
                    self.error_msg = "Stream connection lost"
                    self.camera_ready = False
                    time.sleep(10.0)
                    continue

            if self.video is None:
                continue
            try:
                ok, frame = self.video.read()
                if ok:
                    consecutive_failures = 0
                    self.error_msg = None
                    with self._cond_raw:
                        self._raw_frame = frame
                        self._raw_frame_id += 1
                        self.frame_count += 1
                        fps_ctr += 1
                        self._cond_raw.notify_all()

                    if fps_ctr >= 30:
                        dt = time.time() - t_fps
                        if dt > 0: self.fps = round(fps_ctr / dt, 1)
                        fps_ctr, t_fps = 0, time.time()
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= 5:
                        print(f"[NITRO] Camera {self.camera_id} disconnected after 5 failures.")
                        self.camera_ready = False
                        if self.video:
                            self.video.release()
                            self.video = None
                    time.sleep(0.01)
            except Exception as e:
                print(f"[NITRO] Capture error on {self.camera_id}: {e}")
                consecutive_failures += 1
                if consecutive_failures >= 5:
                    self.camera_ready = False
                    if self.video:
                        self.video.release()
                        self.video = None
                time.sleep(0.5)

    # ── T2: Detect (Nitro Mode) ────────────────────────────────────
    def _detect_thread(self):
        SCALE = 0.20
        last_id = -1
        proc_ctr = 0
        t_proc = time.time()
        
        while not self.stopped:
            frame = None
            with self._cond_raw:
                while not self.stopped and self._raw_frame_id == last_id:
                    if not self._cond_raw.wait(0.1):
                        continue
                if self.stopped: break
                
                # Critical Optimization: Shallow copy or immediate release
                frame = self._raw_frame.copy() 
                last_id = self._raw_frame_id
            
            # Staggered Detection: Only process the N-th frame
            if last_id % self.process_nth_frame != 0:
                continue

            t_det = time.time()
            try:
                # Fast Resize: Nearest neighbor is 5x faster than Linear for detection
                small = cv2.resize(frame, (0, 0), fx=SCALE, fy=SCALE, interpolation=cv2.INTER_NEAREST)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                
                # We use Haar as Nitro default for speed
                locs_small = []
                if self.models_ready and 'haar' in self.models:
                    rects = self.models['haar'].detectMultiScale(gray, 1.3, 5, minSize=(30, 30))
                    locs_small = [(int(y), int(x+w), int(y+h), int(x)) for (x,y,w,h) in rects]
                
                locs_full = [(int(t/SCALE), int(r/SCALE), int(b/SCALE), int(l/SCALE)) for (t, r, b, l) in locs_small]
                
                with self._lock_locs:
                    self._face_locs = locs_full
                    self._face_locs_id += 1
                    proc_ctr += 1

                self._perf_detect_ms = int((time.time() - t_det) * 1000)
                
                dt = time.time() - t_proc
                if proc_ctr >= 20 and dt > 0:
                    self.processing_fps = round(proc_ctr / dt, 1)
                    proc_ctr, t_proc = 0, time.time()
            except: pass
            
            # FPS Lock: Target 15 FPS (0.0667s per frame)
            delay = 0.0667 - (time.time() - t_det)
            if delay > 0:
                time.sleep(delay)

    # ── T3: Recog (Nitro Mode) ─────────────────────────────────────
    def _recog_thread(self):
        last_id = -1
        while not self.stopped:
            frame = None
            locs = []
            with self._cond_raw:
                while not self.stopped and self._raw_frame_id == last_id:
                    if not self._cond_raw.wait(0.1):
                        continue
                if self.stopped: break
                frame = self._raw_frame.copy()
                last_id = self._raw_frame_id

            with self._lock_locs:
                locs = list(self._face_locs)

            if not locs:
                with self._lock_recog:
                    self._recog_results = []
                    self._recog_locs = []
                time.sleep(0.1)
                continue

            try:
                faiss_index = self.models.get('faiss_index')
                faiss_labels = self.models.get('faiss_labels')

                names, confs, emos = [], [], []
                target_names = []
                current_unknowns = {}
                
                # Convert to RGB for face_recognition
                rgb_frame = frame[:, :, ::-1]
                rgb_frame = np.ascontiguousarray(rgb_frame)
                
                # In Nitro-Optimized mode, we prioritize the primary faces
                # Sort by area to ensure the most important subjects are recognized first
                locs.sort(key=lambda l: (l[1]-l[3])*(l[2]-l[0]), reverse=True)
                
                # OPTIMIZATION: Process up to 4 faces in a BATCH for efficiency
                MAX_RECOG_FACES = 4
                test_locs = locs[:MAX_RECOG_FACES]
                encodings = []
                
                if faiss_index and test_locs:
                    try:
                        # face_recognition.face_encodings is much faster when called once on a list of locations
                        encodings = face_recognition.face_encodings(rgb_frame, test_locs)
                    except Exception as e:
                        print(f"[NITRO-RECOG] Batch Encoding Error: {e}")

                for i, loc in enumerate(test_locs):
                    name, conf, emo = "Unknown", 0.0, "Neutral"
                    
                    # 1. Face Recognition
                    if i < len(encodings) and faiss_index and faiss_labels is not None:
                        try:
                            encoding = encodings[i].reshape(1, -1).astype('float32')
                            
                            # FAISS Search: top 1 neighbor
                            distances, indices = faiss_index.search(encoding, 1)
                            dist = distances[0][0]
                            idx = indices[0][0]
                            
                            # Standard face_recognition threshold is ~0.45 (Squared L2)
                            is_match = dist <= 0.45 
                            
                            if is_match and idx in faiss_labels:
                                name = faiss_labels[idx]
                                conf = max(0, (1.0 - dist))
                        except Exception as e:
                            print(f"[NITRO-RECOG] Prediction Error: {e}")

                    # 2. Emotion Detection
                    try:
                        roi = self.models['emotion'].crop_face(frame, loc)
                        if roi.size > 0:
                            emo, conf = self.models['emotion'].detect_emotion(roi)
                            if conf < self.models['emotion'].threshold:
                                emo = "Neutral"
                    except: pass
                    
                    target_name = name
                    if name == "Unknown":
                        top, right, bottom, left = loc
                        cy = (top + bottom) // 2
                        cx = (left + right) // 2
                        
                        best_match = None
                        min_dist = float('inf')
                        for (tcx, tcy), t_id in list(self._unknown_face_tracker.items()):
                            dist = np.hypot(tcx - cx, tcy - cy)
                            if dist <= 80 and dist < min_dist:
                                min_dist = dist
                                best_match = ((tcx, tcy), t_id)
                        
                        if best_match:
                            (tcx, tcy), temp_id = best_match
                            self._unknown_face_tracker.pop((tcx, tcy), None)
                        else:
                            import uuid
                            temp_id = f"UNKNOWN_{uuid.uuid4().hex[:8]}"
                        
                        current_unknowns[(cx, cy)] = temp_id
                        target_name = temp_id
                    
                    target_names.append(target_name)
                    names.append(name); confs.append(conf); emos.append(emo)
                
                # Any remaining in self._unknown_face_tracker are stale
                for stale_id in self._unknown_face_tracker.values():
                    self.stress_engine.clear_history(stale_id)
                self._unknown_face_tracker = current_unknowns
                
                # Fill remaining detections if any
                while len(names) < len(locs): 
                    names.append("Scanning..."); confs.append(0.0); emos.append("...")
                    target_names.append("Scanning...")

                with self._lock_recog:
                    self._recog_results = list(zip(names, confs, emos))
                    self._recog_locs = locs
                    self.last_predictions_count += 1

                # Ingest results into stress engine and log to DB / trigger callbacks
                for name, target_name, conf, emo in zip(names, target_names, confs, emos):
                    if name not in ["Scanning", "Scanning...", "Analyzing...", "..."]:
                        self.stress_engine.add_emotion(target_name, emo)
                        
                        try:
                            thresh_str = database.get_setting('stress_threshold', '70.0')
                            threshold = float(thresh_str) if thresh_str is not None else 70.0
                        except:
                            threshold = 70.0
                            
                        try:
                            cooldown_str = database.get_setting('stress_cooldown_seconds', '30')
                            cooldown = float(cooldown_str) if cooldown_str is not None else 30.0
                        except:
                            cooldown = 30.0
                            
                        if self.stress_engine.should_trigger_alert(target_name, threshold=threshold, cooldown_seconds=cooldown):
                            score = self.stress_engine.get_stress_score(target_name)
                            
                            if name == "Unknown":
                                event_type = "HIGH_STRESS_UNKNOWN"
                                desc = f"Unknown subject ({target_name}) exhibiting high stress. Dominant emotion: {emo}."
                            else:
                                event_type = "HIGH_STRESS"
                                desc = f"Subject {name} exhibiting high stress. Dominant emotion: {emo}."
                                
                            event = database.log_event(
                                name=target_name,
                                event_type=event_type,
                                dominant_emotion=emo,
                                stress_score=score,
                                description=desc,
                                camera_id=getattr(self, 'camera_id', 'cam_0')
                            )
                            # Dispatch to Flask callbacks
                            for callback in self.alert_callbacks:
                                try:
                                    callback(event)
                                except Exception as cb_err:
                                    print(f"[CAMERA] Callback error: {cb_err}")

                        # 2. Intruder Alerting
                        if name == "Unknown":
                            try:
                                intruder_cooldown_str = database.get_setting('intruder_cooldown_seconds', '60')
                                intruder_cooldown = float(intruder_cooldown_str) if intruder_cooldown_str is not None else 60.0
                            except:
                                intruder_cooldown = 60.0
                                
                            current_time = time.time()
                            last_intruder_alert = self._intruder_cooldowns.get(target_name, 0)
                            if current_time - last_intruder_alert >= intruder_cooldown:
                                self._intruder_cooldowns[target_name] = current_time
                                desc = f"Intruder detected: Unknown subject ({target_name}) in camera field."
                                event = database.log_event(
                                    name=target_name,
                                    event_type="INTRUDER",
                                    dominant_emotion=emo,
                                    stress_score=self.stress_engine.get_stress_score(target_name),
                                    description=desc,
                                    camera_id=getattr(self, 'camera_id', 'cam_0')
                                )
                                # Dispatch to Flask callbacks
                                for callback in self.alert_callbacks:
                                    try:
                                        callback(event)
                                    except Exception as cb_err:
                                        print(f"[CAMERA] Callback error: {cb_err}")

                
                time.sleep(1.0) # Throttle recognition to 1 FPS to prevent starving the video render thread
            except Exception as e: 
                print(f"[NITRO-RECOG] Thread Error: {e}")
                time.sleep(0.5)

    # ── T4: Encode (Render Isolated) ──────────────────────────────
    def _encode_thread(self):
        last_raw_id = -1
        while not self.stopped:
            t_start = time.time()
            try:
                with self._cond_raw:
                    while not self.stopped and self._raw_frame_id == last_raw_id:
                        if not self._cond_raw.wait(0.1):
                            continue
                    if self.stopped: break
                    frame = self._raw_frame.copy()
                    last_raw_id = self._raw_frame_id

                # Draw UI overlays (Thread-safe read of results)
                with self._lock_locs:
                    locs = list(self._face_locs)
                with self._lock_recog:
                    res = list(self._recog_results)
                    r_locs = list(self._recog_locs)

                t_render = time.time()
                for i, loc in enumerate(locs):
                    name, emo = "Scanning", "..."
                    for j, rloc in enumerate(r_locs):
                        # Match detection box with recognition results based on proximity
                        if abs(loc[0]-rloc[0]) < 50:
                            if j < len(res): name, _, emo = res[j]
                            break

                    # Distance Calculation (Triangle Similarity)
                    pixel_width = loc[1] - loc[3]
                    dist_str = ""
                    if pixel_width > 0:
                        # Assuming 14cm face width and ~600px focal length
                        distance_m = (14.0 * 600.0) / pixel_width / 100.0
                        dist_str = f" | {distance_m:.1f}m"

                    # Dynamic Color: Green if identified, Red if Unknown, Scanning or Analyzing
                    is_identified = name not in ["Unknown", "Scanning", "Analyzing...", "Scanning..."]
                    color = (0, 255, 0) if is_identified else (0, 0, 255) # BGR: Green (Identified) vs Red (Unauthorized)
                    
                    stress_str = ""
                    if name not in ["Scanning", "Scanning...", "Analyzing...", "..."]:
                        stress_score = self.stress_engine.get_stress_score(name)
                        stress_str = f" | STRESS: {stress_score:.0f}%"

                    cv2.rectangle(frame, (loc[3], loc[0]), (loc[1], loc[2]), color, 2)
                    cv2.putText(frame, f"{name} | {emo}{dist_str}{stress_str}", (loc[3], loc[0]-10), cv2.FONT_HERSHEY_DUPLEX, 0.5, color, 1)

                # Performance Label
                perf_text = f"CAP:{self.fps} | PROC:{self.processing_fps} | DET:{self._perf_detect_ms}ms"
                cv2.putText(frame, perf_text, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)

                ret, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ret:
                    with self._cond_output:
                        self._output_jpeg = buf.tobytes()
                        self._output_id += 1
                        self._cond_output.notify_all()
                
                self._perf_encode_ms = int((time.time() - t_render) * 1000)
                time.sleep(max(0, 0.033 - (time.time()-t_start))) # Target 30 FPS render
            except: time.sleep(0.01)

    # ── T5: Recording (Segment Isolated) ──────────────────────────
    def _recording_thread(self):
        last_raw_id = -1
        out_writer = None
        segment_start_time = None
        segment_path = None
        current_hour = None
        
        while not self.stopped:
            try:
                enabled = database.get_setting('recording_enabled', '0') == '1'
                if not enabled:
                    if out_writer is not None:
                        out_writer.release()
                        try:
                            if segment_path is not None:
                                sz = os.path.getsize(segment_path) if os.path.exists(segment_path) else 0
                                database.log_recording_segment(
                                    self.camera_id, 
                                    segment_path, 
                                    segment_start_time if segment_start_time else datetime.now().isoformat(), 
                                    datetime.now().isoformat(), 
                                    sz
                                )
                        except Exception as e:
                            print(f"[RECORD] Error saving segment log: {e}")
                        out_writer = None
                        segment_start_time = None
                        segment_path = None
                        current_hour = None
                    time.sleep(2.0)
                    continue

                frame = None
                with self._cond_raw:
                    while not self.stopped and self._raw_frame_id == last_raw_id:
                        if not self._cond_raw.wait(0.1):
                            break
                    if self.stopped:
                        break
                    if self._raw_frame_id != last_raw_id:
                        frame = self._raw_frame.copy()
                        last_raw_id = self._raw_frame_id

                if frame is None:
                    continue

                now = datetime.now()
                hour_str = now.strftime("%Y%m%d_%H")

                if out_writer is None or hour_str != current_hour:
                    if out_writer is not None:
                        out_writer.release()
                        try:
                            if segment_path is not None:
                                sz = os.path.getsize(segment_path) if os.path.exists(segment_path) else 0
                                database.log_recording_segment(
                                    self.camera_id, 
                                    segment_path, 
                                    segment_start_time if segment_start_time else now.isoformat(), 
                                    now.isoformat(), 
                                    sz
                                )
                        except Exception as e:
                            print(f"[RECORD] Error saving segment log: {e}")

                    # Enforce storage limits
                    try:
                        storage_limit_val = database.get_setting('storage_limit_gb', '20')
                        limit_gb = float(storage_limit_val) if storage_limit_val is not None else 20.0
                        self._enforce_storage_limit(limit_gb)
                    except Exception as limit_err:
                        print(f"[RECORD] Storage limit error: {limit_err}")

                    current_hour = hour_str
                    segment_start_time = now.isoformat()

                    day_dir = os.path.join(RECORDINGS_DIR, self.camera_id, now.strftime("%Y%m%d"))
                    os.makedirs(day_dir, exist_ok=True)
                    segment_path = os.path.join(day_dir, f"{now.strftime('%H')}.mp4")

                    h, w = frame.shape[:2]
                    fourcc = cv2.VideoWriter_fourcc(*'mp4v') # type: ignore
                    out_writer = cv2.VideoWriter(segment_path, fourcc, 30.0, (w, h))
                    print(f"[RECORD] Started new segment for {self.camera_id}: {segment_path}")

                if out_writer is not None:
                    out_writer.write(frame)

            except Exception as e:
                print(f"[RECORD] Error in recording loop: {e}")
                time.sleep(1.0)

        if out_writer is not None:
            out_writer.release()
            try:
                if segment_path is not None:
                    sz = os.path.getsize(segment_path) if os.path.exists(segment_path) else 0
                    database.log_recording_segment(
                        self.camera_id, 
                        segment_path, 
                        segment_start_time if segment_start_time else datetime.now().isoformat(), 
                        datetime.now().isoformat(), 
                        sz
                    )
            except Exception as e:
                print(f"[RECORD] Error saving final segment log: {e}")

    def _enforce_storage_limit(self, limit_gb):
        try:
            limit_bytes = limit_gb * 1024 * 1024 * 1024
            total_size = 0
            file_list = []
            for root, dirs, files in os.walk(RECORDINGS_DIR):
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        sz = os.path.getsize(fp)
                        total_size += sz
                        file_list.append((fp, sz, os.path.getmtime(fp)))
                    except OSError:
                        pass

            if total_size > limit_bytes:
                file_list.sort(key=lambda x: x[2]) # Oldest first
                for fp, sz, mtime in file_list:
                    if total_size <= limit_bytes:
                        break
                    try:
                        os.remove(fp)
                        total_size -= sz
                        print(f"[RECORD] Storage limit exceeded. Deleted oldest recording: {fp}")
                        conn = database.get_db_connection()
                        cursor = conn.cursor()
                        cursor.execute('DELETE FROM recordings WHERE file_path = ?', (fp,))
                        conn.commit()
                        conn.close()
                    except Exception as e:
                        print(f"[RECORD] Error deleting file {fp}: {e}")
        except Exception as e:
            print(f"[RECORD] Error in storage check: {e}")

    # ── Public API ────────────────────────────────────────────────
    def get_frame(self, last_id=-1):
        if self.error_msg:
            return get_placeholder_frame(f"SYSTEM ERROR\n{self.error_msg}"), -100

        # Phase 1: Models
        if not self.models_ready:
            elapsed = int(time.time() - self.start_time)
            return get_placeholder_frame(f"SHIELD INITIALIZING\nLoading AI Models... [{elapsed}s]"), -1
        
        # Phase 2: Hardware
        if not self.camera_ready:
            elapsed = int(time.time() - self.start_time)
            msg = f"HARDWARE WARMUP\nBackend: {self.current_backend} [{elapsed}s]\nSearching for Sensors..."
            return get_placeholder_frame(msg), -2

        # Phase 3: Streaming
        with self._cond_output:
            if self._output_id > last_id and self._output_jpeg is not None:
                return self._output_jpeg, self._output_id
            
            self._cond_output.wait(0.5)
            
            if self._output_jpeg is not None:
                return self._output_jpeg, self._output_id
            
            return get_placeholder_frame("PIPELINE STALLED\nWaiting for Frame Data..."), -3

    def get_predictions(self):
        with self._lock_locs:
            locs = list(self._face_locs)
        with self._lock_recog:
            res = list(self._recog_results)
        
        preds = []
        for i, loc in enumerate(locs):
            name, conf, emo = (res[i] if i < len(res) else ("Unknown", 0.0, "Neutral"))
            
            distance_m = 0.0
            pixel_width = loc[1] - loc[3]
            if pixel_width > 0:
                distance_m = (14.0 * 600.0) / pixel_width / 100.0
                
            preds.append((name, loc, conf, emo, round(distance_m, 2)))
        return preds

    def set_model(self, model_type):
        self.current_model_type = model_type

    def capture_face_roi(self, face_idx):
        """Capture the i-th face from the current raw frame and return JPEG bytes"""
        with self._lock_locs:
            if face_idx >= len(self._face_locs):
                return None
            loc = self._face_locs[face_idx]
        
        with self._lock_raw:
            if self._raw_frame is None: return None
            frame = self._raw_frame.copy()
        
        top, right, bottom, left = loc
        # Crop with some padding
        h, w = frame.shape[:2]
        pad = 20
        top = max(0, top - pad)
        left = max(0, left - pad)
        bottom = min(h, bottom + pad)
        right = min(w, right + pad)
        
        face_img = frame[top:bottom, left:right]
        if face_img.size == 0: return None
        
        ret, buf = cv2.imencode('.jpg', face_img)
        return buf.tobytes() if ret else None

    def reload_models(self):
        """Force a reload of models in a background thread"""
        threading.Thread(target=self._model_load_thread, daemon=True).start()

    def __del__(self):
        self.stopped = True
        if self.video: self.video.release()

class CameraRegistry:
    def __init__(self):
        self.cameras = {}
        self.lock = threading.Lock()

    def add_camera(self, camera_id, source):
        with self.lock:
            if camera_id in self.cameras:
                self.remove_camera(camera_id)
            cam = VideoCamera(camera_id, source)
            self.cameras[camera_id] = cam
            return cam

    def remove_camera(self, camera_id):
        with self.lock:
            cam = self.cameras.pop(camera_id, None)
            if cam:
                cam.stopped = True
                # Wait for threads to close if needed, but since daemon=True/stopped flags, releasing cv2 is enough
                if cam.video:
                    cam.video.release()
                print(f"[REGISTRY] Camera {camera_id} removed & released.")

    def get_camera(self, camera_id):
        with self.lock:
            return self.cameras.get(camera_id)

    def list_cameras(self):
        with self.lock:
            return list(self.cameras.keys())
            
    def shutdown(self):
        with self.lock:
            for cam in self.cameras.values():
                cam.stopped = True
                if cam.video:
                    cam.video.release()
            self.cameras.clear()

# ── Module Level Variables & Helpers ─────────────────────────────────
RECORDINGS_DIR = os.path.join(os.path.dirname(BASE_DIR), 'recordings')

def extract_clip(camera_id, event_ts, event_id, before_sec=30, after_sec=30):
    try:
        ts_str = event_ts.replace('Z', '')
        if '+' in ts_str:
            ts_str, _ = ts_str.split('+', 1)
        event_dt = datetime.fromisoformat(ts_str)
        
        start_clip_dt = event_dt - timedelta(seconds=before_sec)
        end_clip_dt = event_dt + timedelta(seconds=after_sec)
        
        conn = database.get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM recordings 
            WHERE camera_id = ? 
              AND end_ts >= ? 
              AND start_ts <= ?
            ORDER BY start_ts ASC
        ''', (camera_id, start_clip_dt.isoformat(), end_clip_dt.isoformat()))
        segments = [dict(row) for row in cursor.fetchall()]
        conn.close()
        
        if not segments:
            print(f"[CLIP] No recording segments found overlapping with interval {start_clip_dt} to {end_clip_dt}")
            return None
            
        clips_dir = os.path.join(RECORDINGS_DIR, camera_id, 'clips')
        os.makedirs(clips_dir, exist_ok=True)
        clip_path = os.path.join(clips_dir, f"{event_id}.mp4")
        
        out_writer = None
        
        for seg in segments:
            seg_path = seg['file_path']
            if not os.path.exists(seg_path):
                continue
                
            seg_start_str = seg['start_ts'].replace('Z', '')
            if '+' in seg_start_str:
                seg_start_str, _ = seg_start_str.split('+', 1)
            seg_start_dt = datetime.fromisoformat(seg_start_str)
            
            cap = cv2.VideoCapture(seg_path)
            fps = cap.get(cv2.CAP_PROP_FPS)
            if fps <= 0:
                fps = 30.0
                
            k = 0
            while True:
                ret, frame = cap.read()
                if not ret:
                    break
                    
                frame_time = seg_start_dt + timedelta(seconds=(k / fps))
                if start_clip_dt <= frame_time <= end_clip_dt:
                    if out_writer is None:
                        h, w = frame.shape[:2]
                        fourcc = cv2.VideoWriter_fourcc(*'mp4v') # type: ignore
                        out_writer = cv2.VideoWriter(clip_path, fourcc, fps, (w, h))
                    out_writer.write(frame)
                elif frame_time > end_clip_dt:
                    break
                k += 1
            cap.release()
            
        if out_writer is not None:
            out_writer.release()
            print(f"[CLIP] Extracted clip for event {event_id} to {clip_path}")
            database.update_event_clip_path(event_id, clip_path)
            return clip_path
        else:
            print(f"[CLIP] No frames written to clip {event_id}")
            return None
    except Exception as e:
        print(f"[CLIP] Error extracting clip: {e}")
        return None
