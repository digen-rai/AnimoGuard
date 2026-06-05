# pyrefly: ignore [missing-import]
import cv2
import numpy as np
import os
from hsemotion_onnx.facial_emotions import HSEmotionRecognizer

class EmotionDetector:
    def __init__(self, model_path=None):
        self.classes = ['Neutral', 'Happy', 'Surprise', 'Sad', 'Angry', 'Disgust', 'Fear', 'Contempt']
        self.threshold = 0.15
        
        self.fer: HSEmotionRecognizer | None = None
        try:
            print("Initializing HSEmotionRecognizer (enet_b0_8_best_vgaf)...")
            self.fer = HSEmotionRecognizer(model_name='enet_b0_8_best_vgaf')
            print("[OK] HSEmotion model loaded successfully.")
        except Exception as e:
            print(f"[ERR] Error loading HSEmotion model: {e}")
            self.fer = None

    @staticmethod
    def crop_face(frame, loc, padding_ratio=0.20):
        """Crop face and return a square region with padding to prevent squashing"""
        h_f, w_f = frame.shape[:2]
        top, right, bottom, left = loc
        
        # Calculate center
        cy = (top + bottom) // 2
        cx = (left + right) // 2
        
        # Calculate size (max dimension to keep the whole face)
        size = max(bottom - top, right - left)
        
        # Add padding (e.g. 20%)
        pad = int(size * padding_ratio)
        half_size = (size + 2 * pad) // 2
        
        # Square coordinates
        t = max(0, cy - half_size)
        b = min(h_f, cy + half_size)
        l = max(0, cx - half_size)
        r = min(w_f, cx + half_size)
        
        return frame[t:b, l:r]

    def detect_emotion(self, face_image):
        if self.fer is None or face_image is None or face_image.size == 0:
            return "Unknown", 0.0

        try:
            # Preprocessing: Convert BGR to RGB since HSEmotion expects RGB
            if len(face_image.shape) == 3 and face_image.shape[2] == 3:
                rgb_face = cv2.cvtColor(face_image, cv2.COLOR_BGR2RGB)
            elif len(face_image.shape) == 3 and face_image.shape[2] == 4:
                rgb_face = cv2.cvtColor(face_image, cv2.COLOR_BGRA2RGB)
            else:
                rgb_face = face_image
                
            # Predict emotions
            emotion, scores = self.fer.predict_emotions(rgb_face, logits=False)
            
            # Map predicted label to AnimoGuard classes
            MAP_EMOTIONS = {
                'Anger': 'Angry',
                'Contempt': 'Contempt',
                'Disgust': 'Disgust',
                'Fear': 'Fear',
                'Happiness': 'Happy',
                'Neutral': 'Neutral',
                'Sadness': 'Sad',
                'Surprise': 'Surprise'
            }
            
            label = MAP_EMOTIONS.get(emotion, 'Neutral')
            
            # Confidence is the score of the predicted class
            idx = np.argmax(scores)
            confidence = float(scores[idx])
            
            return label, confidence
            
        except Exception as e:
            print(f"Error in emotion detection: {e}")
            return "Unknown", 0.0


if __name__ == "__main__":
    # Test
    ed = EmotionDetector()
    dummy = np.zeros((100, 100, 3), dtype=np.uint8)
    label, conf = ed.detect_emotion(dummy)
    print(f"Test prediction: {label} ({conf*100:.1f}%)")
