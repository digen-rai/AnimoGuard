import time
from collections import deque

class StressEngine:
    def __init__(self, window_size=30):
        self.window_size = window_size
        self.history_buffers = {}  # maps person_name (str) -> deque of emotions
        self.cooldowns = {}        # maps person_name (str) -> float (last alert timestamp)
        
        # Emotion weight mappings (Max possible single-frame weight is 10.0)
        self.weights = {
            'Angry': 10.0,
            'Fear': 10.0,
            'Sad': 7.0,
            'Disgust': 7.0,
            'Contempt': 4.0,
            'Surprise': 4.0,
            'Neutral': 0.0,
            'Happy': -2.0  # happiness actively reduces stress
        }

    def add_emotion(self, name, emotion):
        """Record a new emotion prediction for a tracked face"""
        if name is None:
            return
            
        if name not in self.history_buffers:
            self.history_buffers[name] = deque(maxlen=self.window_size)
            
        self.history_buffers[name].append(emotion)

    def get_stress_score(self, name):
        """Calculate the stress score percentage [0.0, 100.0] for a person"""
        if name not in self.history_buffers or not self.history_buffers[name]:
            return 0.0
            
        buffer = self.history_buffers[name]
        total_weight = sum(self.weights.get(e, 0.0) for e in buffer)
        avg_weight = total_weight / len(buffer)
        
        # Scale 0-10.0 weight range to 0-100% percentage score
        score = avg_weight * 10.0
        return max(0.0, min(100.0, score))

    def should_trigger_alert(self, name, threshold=70.0, cooldown_seconds=30):
        """Determine if a high-stress alert should be dispatched (cooldown-aware)"""
        score = self.get_stress_score(name)
        if score < threshold:
            return False
            
        current_time = time.time()
        last_alert_time = self.cooldowns.get(name, 0)
        
        if current_time - last_alert_time >= cooldown_seconds:
            self.cooldowns[name] = current_time
            return True
            
        return False
        
    def clear_history(self, name):
        """Clear memory for a specific person if they leave the frame"""
        if name in self.history_buffers:
            del self.history_buffers[name]
        if name in self.cooldowns:
            del self.cooldowns[name]
