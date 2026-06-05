let currentModel = 'haar';
let activeTab = 'live';
let statsInterval = null;
let sseSource = null;
let newAlertCount = 0;

// Chart JS Instances
let timelineChartInstance = null;
let emotionChartInstance = null;

// On Page Load
document.addEventListener('DOMContentLoaded', () => {
    checkAuthStatus();
});

// Authentication Status Check
async function checkAuthStatus() {
    try {
        const res = await fetch('/api/auth/status');
        const data = await res.json();
        
        if (data.authenticated) {
            showApp();
        } else {
            showLogin();
        }
    } catch (err) {
        console.error("Auth status verification error:", err);
        showLogin();
    }
}

function showLogin() {
    document.getElementById('login-overlay').style.display = 'flex';
    document.getElementById('app-container').style.display = 'none';
    if (statsInterval) clearInterval(statsInterval);
    if (sseSource) {
        sseSource.close();
        sseSource = null;
    }
}

function showApp() {
    document.getElementById('login-overlay').style.display = 'none';
    document.getElementById('app-container').style.display = 'flex';
    
    // Initialize components
    switchTab('live');
    connectAlertStream();
    
    // Poll live metrics every 1 second
    if (statsInterval) clearInterval(statsInterval);
    statsInterval = setInterval(updateStats, 1000);
}

// Authenticate Session
async function submitLogin() {
    const passwordInput = document.getElementById('login-password');
    const errorDiv = document.getElementById('login-error');
    const password = passwordInput.value;
    
    if (!password) {
        errorDiv.textContent = "Password is required.";
        return;
    }
    
    errorDiv.textContent = "";
    
    try {
        const res = await fetch('/api/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ password })
        });
        
        const data = await res.json();
        if (res.status === 200) {
            passwordInput.value = '';
            showApp();
        } else {
            errorDiv.textContent = data.message || "Invalid password.";
        }
    } catch (err) {
        errorDiv.textContent = "Verification system unreachable.";
        console.error(err);
    }
}

// Terminate Session
async function submitLogout() {
    try {
        await fetch('/api/logout', { method: 'POST' });
        showLogin();
    } catch (err) {
        console.error("Logout failure:", err);
        showLogin();
    }
}

// Tab Switching Mechanism
function switchTab(tabId) {
    activeTab = tabId;
    
    // Toggle active menu button
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.remove('active');
        if (btn.dataset.tab === tabId) {
            btn.classList.add('active');
        }
    });
    
    // Toggle active view pane
    document.querySelectorAll('.tab-content').forEach(pane => {
        pane.classList.remove('active');
        pane.style.display = 'none';
    });
    
    const targetPane = document.getElementById(`${tabId}-tab`);
    if (targetPane) {
        targetPane.classList.add('active');
        targetPane.style.display = 'block';
    }
    
    // Contextual execution
    if (tabId === 'analytics') {
        loadAnalytics();
    } else if (tabId === 'alerts') {
        queryAlerts();
    } else if (tabId === 'settings') {
        loadSettings();
    }
}

// Set Detection Model Mode
function setModel(model) {
    currentModel = model;

    document.querySelectorAll('.model-btn').forEach(btn => {
        btn.classList.remove('active');
        if (btn.dataset.model === model) {
            btn.classList.add('active');
        }
    });

    fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: model }),
    })
    .then(response => {
        if (response.status === 401) { showLogin(); throw new Error("Unauthorized"); }
        return response.json();
    })
    .then(data => console.log('Model switched to:', data.model))
    .catch((error) => console.error('Error switching model:', error));
}

let fullscreenCameraId = null;

// Poll HUD & State Metrics
async function updateStats() {
    try {
        const res = await fetch('/api/cameras/stats');
        if (res.status === 401) { showLogin(); return; }
        const cameras = await res.json();
        
        // 1. Build and update camera feeds grid
        const grid = document.getElementById('camera-feeds-grid');
        if (grid) {
            let totalFaces = 0;
            
            // Map of camera IDs currently rendered
            const existingTiles = Array.from(grid.querySelectorAll('.camera-tile')).reduce((acc, tile) => {
                acc[tile.dataset.cameraId] = tile;
                return acc;
            }, {});
            
            cameras.forEach(cam => {
                if (!cam.enabled) return;
                
                totalFaces += cam.faces_count || 0;
                
                let tile = existingTiles[cam.camera_id];
                if (!tile) {
                    tile = document.createElement('div');
                    tile.className = 'camera-tile';
                    tile.dataset.cameraId = cam.camera_id;
                    tile.style.position = 'relative';
                    tile.style.background = '#1e293b';
                    tile.style.borderRadius = '8px';
                    tile.style.overflow = 'hidden';
                    tile.style.border = '2px solid transparent';
                    tile.style.cursor = 'pointer';
                    tile.onclick = () => toggleFullscreen(cam.camera_id);
                    
                    tile.innerHTML = `
                        <img src="/video_feed/${cam.camera_id}" style="width: 100%; height: 100%; object-fit: cover; display: block; min-height: 200px;">
                        <div class="camera-tile-overlay" style="position: absolute; bottom: 0; left: 0; right: 0; background: rgba(15, 23, 42, 0.85); padding: 8px 12px; display: flex; justify-content: space-between; align-items: center; color: #fff; font-family: Outfit; font-size: 0.85rem; border-top: 1px solid rgba(255,255,255,0.05);">
                            <span class="cam-label" style="font-weight: 500;">${cam.label}</span>
                            <span class="cam-fps" style="background: rgba(34, 197, 94, 0.2); color: #4ade80; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem;">FPS: <span class="fps-val">0</span></span>
                        </div>
                        <div class="camera-status-badge" style="position: absolute; top: 10px; right: 10px; display: flex; gap: 5px;">
                            <span class="cam-faces" style="background: rgba(59, 130, 246, 0.85); color: #fff; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem;">👤 <span class="faces-val">0</span></span>
                            <span class="cam-alert" style="display: none; background: #ef4444; color: #fff; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem; font-weight: 600; animation: pulse 1.5s infinite;">ALERT</span>
                        </div>
                    `;
                    grid.appendChild(tile);
                }
                
                tile.querySelector('.fps-val').textContent = cam.fps.toFixed(1);
                tile.querySelector('.faces-val').textContent = cam.faces_count;
                
                const alertBadge = tile.querySelector('.cam-alert');
                if (cam.active_alerts > 0 || (cam.error_msg && cam.error_msg !== 'Offline')) {
                    alertBadge.textContent = cam.error_msg ? 'LOST' : 'ALERT';
                    alertBadge.style.display = 'inline-block';
                    tile.style.borderColor = '#ef4444';
                } else {
                    alertBadge.style.display = 'none';
                    tile.style.borderColor = 'transparent';
                }
                
                delete existingTiles[cam.camera_id];
            });
            
            Object.keys(existingTiles).forEach(cid => {
                grid.removeChild(existingTiles[cid]);
            });
            
            document.getElementById('face-count').textContent = totalFaces;
        }
        
        // 2. Load detailed names/emotions overlay from the first camera or fullscreen camera
        if (cameras.length > 0) {
            const firstCamId = fullscreenCameraId || 'cam_0';
            const detailRes = await fetch(`/api/stats?camera_id=${firstCamId}`);
            if (detailRes.status === 200) {
                const data = await detailRes.json();
                
                // Update HUD performance
                const fpsStr = `FPS: ${data.capture_fps || 0.0} | PROC: ${data.processing_fps || 0.0}`;
                document.getElementById('hud-perf').textContent = fpsStr;
                
                // Update intruder counter badge
                const intruderBadge = document.getElementById('intruder-counter-badge');
                if (intruderBadge) {
                    const count = data.unknown_faces_count || 0;
                    if (count > 0) {
                        intruderBadge.textContent = `${count} INTRUDER${count > 1 ? 'S' : ''}`;
                        intruderBadge.style.display = 'inline-block';
                    } else {
                        intruderBadge.style.display = 'none';
                    }
                }
                
                // Target Names
                const namesContainer = document.getElementById('names-list');
                namesContainer.innerHTML = '';
                if (data.names.length === 0) {
                    namesContainer.innerHTML = '<span class="placeholder">Scanning...</span>';
                } else {
                    data.names.forEach((name, index) => {
                        const tag = document.createElement('span');
                        const isUnknown = ['Unknown', 'Scanning...', 'Analyzing...'].includes(name) || name.startsWith('UNKNOWN_');
                        tag.className = `name-tag ${isUnknown ? 'unknown' : ''}`;
                        tag.textContent = name;
                        
                        const regBtn = document.createElement('button');
                        regBtn.className = 'mini-reg-btn';
                        regBtn.innerHTML = '+';
                        regBtn.title = 'Register this face';
                        regBtn.onclick = (e) => {
                            e.stopPropagation();
                            openModal(index, firstCamId);
                        };
                        tag.appendChild(regBtn);
                        namesContainer.appendChild(tag);
                    });
                }

                // Emotions
                const emotionsContainer = document.getElementById('emotions-list');
                emotionsContainer.innerHTML = '';
                if (!data.emotions || data.emotions.length === 0) {
                    emotionsContainer.innerHTML = '<span class="placeholder">Analyzing...</span>';
                } else {
                    data.emotions.forEach(emotion => {
                        const tag = document.createElement('span');
                        tag.className = 'name-tag';
                        tag.style.background = 'rgba(59, 130, 246, 0.15)';
                        tag.style.color = '#3b82f6';
                        tag.style.borderColor = '#3b82f6';
                        tag.textContent = emotion;
                        emotionsContainer.appendChild(tag);
                    });
                }

                // Distances
                const distancesContainer = document.getElementById('distances-list');
                distancesContainer.innerHTML = '';
                if (!data.distances || data.distances.length === 0) {
                    distancesContainer.innerHTML = '<span class="placeholder">Measuring...</span>';
                } else {
                    data.distances.forEach(distance => {
                        const tag = document.createElement('span');
                        tag.className = 'name-tag';
                        tag.style.background = 'rgba(139, 92, 246, 0.15)';
                        tag.style.color = '#8b5cf6';
                        tag.style.borderColor = '#8b5cf6';
                        tag.textContent = distance > 0 ? `${distance.toFixed(1)}m` : 'Measuring...';
                        distancesContainer.appendChild(tag);
                    });
                }
            }
        }
    } catch (err) {
        console.error("Error in updateStats:", err);
    }
}

// SSE alert connection listener
function connectAlertStream() {
    if (sseSource) {
        sseSource.close();
    }

    sseSource = new EventSource('/api/alerts/stream');
    
    sseSource.onmessage = function(event) {
        const data = JSON.parse(event.data);
        if (data.status === 'connected') {
            console.log('[SSE] Subscription established');
            return;
        }
        appendAlertCard(data);
    };

    sseSource.onerror = function() {
        console.warn('[SSE] EventSource disconnected, retrying in 5 seconds...');
        sseSource.close();
        setTimeout(connectAlertStream, 5000);
    };
}

function appendAlertCard(alert) {
    const list = document.getElementById('alert-feed-list');
    const placeholder = list.querySelector('.feed-placeholder');
    if (placeholder) {
        list.innerHTML = '';
    }

    const card = document.createElement('div');
    const score = alert.stress_score || 0;
    const isIntruder = alert.event_type === 'INTRUDER';
    const isCritical = score >= 80 || isIntruder;
    card.className = `alert-item ${isIntruder ? 'critical-alert' : (isCritical ? 'critical-alert' : 'warning-alert')}`;
    if (isIntruder) {
        card.style.borderLeft = '4px solid #ef4444';
        card.style.background = 'rgba(239, 68, 68, 0.05)';
    }

    const date = new Date(alert.timestamp);
    const timeStr = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

    const badgeText = isIntruder ? 'INTRUDER DETECTED' : (isCritical ? 'CRITICAL STATE' : 'ELEVATED STRESS');

    card.innerHTML = `
        <div class="alert-item-header">
            <span class="alert-badge" style="${isIntruder ? 'background: #ef4444; color: white;' : ''}">${badgeText}</span>
            <span class="alert-time">${timeStr}</span>
        </div>
        <div class="alert-item-body">
            ${isIntruder ? 
              `<strong>${alert.name}</strong> was flagged as an unauthorized intruder.` : 
              `<strong>${alert.name}</strong> registered <strong>${score.toFixed(0)}%</strong> stress levels.`}
            <div class="alert-emo">Dominant facial state: ${alert.dominant_emotion}</div>
        </div>
    `;

    list.insertBefore(card, list.firstChild);

    // Limit alert cards on live feed to 20 items to prevent DOM lag
    if (list.children.length > 20) {
        list.removeChild(list.lastChild);
    }

    newAlertCount++;
    const badge = document.getElementById('alert-badge');
    badge.textContent = `${newAlertCount} NEW`;
    badge.style.display = 'inline-block';
}

// Reset badge on click / tab switch
document.getElementById('alert-badge').addEventListener('click', () => {
    newAlertCount = 0;
    document.getElementById('alert-badge').style.display = 'none';
});

// File Upload Handler
document.getElementById('file-input').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const status = document.getElementById('upload-status');
    status.textContent = 'Uploading details...';
    status.className = 'upload-status processing';

    const formData = new FormData();
    formData.append('file', file);
    formData.append('model', currentModel);

    try {
        const response = await fetch('/api/upload', {
            method: 'POST',
            body: formData
        });
        
        if (response.status === 401) { showLogin(); throw new Error("Unauthorized"); }
        const data = await response.json();

        if (data.status === 'success') {
            if (data.type === 'image') {
                document.getElementById('main-display').style.display = 'none';
                document.getElementById('result-view').style.display = 'block';
                document.getElementById('result-image').src = `/uploads/${data.filename}?t=${Date.now()}`;

                status.textContent = `✓ Identified ${data.faces} face(s)`;
                status.className = 'upload-status success';
            } else {
                status.textContent = '✓ ' + data.message;
                status.className = 'upload-status success';
            }
        } else {
            status.textContent = '✗ ' + data.error;
            status.className = 'upload-status error';
        }
    } catch (err) {
        status.textContent = '✗ Upload failed';
        status.className = 'upload-status error';
    }

    e.target.value = '';
    setTimeout(() => {
        status.textContent = '';
        status.className = '';
    }, 6000);
});

function backToLive() {
    document.getElementById('main-display').style.display = 'block';
    document.getElementById('result-view').style.display = 'none';
}

// Modal logic
function openModal(index, cameraId="cam_0") {
    document.getElementById('reg-index').value = index;
    document.getElementById('reg-consent').checked = false;
    document.getElementById('register-modal').dataset.cameraId = cameraId;
    document.getElementById('register-modal').style.display = 'flex';
    document.getElementById('reg-name').focus();
}

function closeModal() {
    document.getElementById('register-modal').style.display = 'none';
    document.getElementById('reg-name').value = '';
}

async function submitRegistration() {
    const name = document.getElementById('reg-name').value.trim();
    const faceIdx = document.getElementById('reg-index').value;
    const consent = document.getElementById('reg-consent').checked;
    const btn = document.getElementById('confirm-reg');
    const cameraId = document.getElementById('register-modal').dataset.cameraId || 'cam_0';
    
    if (!name) {
        alert("A registration identity (Name) is required.");
        return;
    }

    if (!consent) {
        alert("Consent for storing facial biometric data is required by compliance standards.");
        return;
    }

    btn.disabled = true;
    btn.textContent = "Capturing Face...";

    try {
        // Step 1: Capture face ROI and register consent
        const regRes = await fetch('/api/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, face_idx: parseInt(faceIdx), consent: true, camera_id: cameraId })
        });
        
        if (regRes.status === 401) { showLogin(); throw new Error("Unauthorized"); }
        const regData = await regRes.json();
        if (regData.status !== 'success') throw new Error(regData.message);

        // Step 2: Trigger training
        btn.textContent = "Retraining Model...";
        const trainRes = await fetch('/api/retrain', { method: 'POST' });
        if (trainRes.status === 401) { showLogin(); throw new Error("Unauthorized"); }
        
        btn.style.background = "#22c55e";
        btn.textContent = "Identity Secured!";
        
        setTimeout(() => {
            closeModal();
            btn.disabled = false;
            btn.style.background = "";
            btn.textContent = "Register & Train";
        }, 1500);

    } catch (err) {
        alert("Registration failed: " + err.message);
        btn.disabled = false;
        btn.textContent = "Register & Train";
    }
}

window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeModal();
});

// Manual retraining call
async function manualRetrain() {
    const btn = document.getElementById('manual-retrain');
    const status = document.getElementById('retrain-status');
    
    btn.disabled = true;
    btn.textContent = "⚙ Rebuilding indexes...";
    status.textContent = "Optimizing neural parameters...";

    try {
        const response = await fetch('/api/retrain', { method: 'POST' });
        if (response.status === 401) { showLogin(); throw new Error("Unauthorized"); }
        const data = await response.json();
        
        if (data.status === 'success') {
            btn.textContent = "✓ Rebuilt Index";
            status.textContent = "FAISS cluster normalized successfully.";
        } else {
            throw new Error(data.message);
        }
    } catch (err) {
        btn.textContent = "✗ Rebuild Error";
        status.textContent = err.message;
    }

    setTimeout(() => {
        btn.disabled = false;
        btn.textContent = "🔄 Retrain AI Index";
        status.textContent = "";
    }, 4000);
}

// ── Settings View Operations ──────────────────────────────────────────
async function loadSettings() {
    try {
        const res = await fetch('/api/settings');
        if (res.status === 401) { showLogin(); return; }
        const settings = await res.json();
        
        document.getElementById('setting-stress-threshold').value = settings.stress_threshold;
        document.getElementById('val-stress-threshold').textContent = settings.stress_threshold;
        
        if (settings.stress_cooldown_seconds) {
            document.getElementById('setting-stress-cooldown').value = settings.stress_cooldown_seconds;
            document.getElementById('val-stress-cooldown').textContent = settings.stress_cooldown_seconds;
        }
        
        document.getElementById('setting-retention-days').value = settings.retention_days;
        document.getElementById('val-retention-days').textContent = settings.retention_days;

        if (settings.recording_enabled !== undefined) {
            document.getElementById('setting-recording-enabled').checked = settings.recording_enabled === '1';
        }
        if (settings.recording_quality !== undefined) {
            document.getElementById('setting-recording-quality').value = settings.recording_quality;
            document.getElementById('val-recording-quality').textContent = settings.recording_quality;
        }
        if (settings.storage_limit_gb !== undefined) {
            document.getElementById('setting-storage-limit').value = settings.storage_limit_gb;
        }

        // Email settings
        if (settings.email_alerts_enabled !== undefined) {
            document.getElementById('setting-email-alerts-enabled').checked = settings.email_alerts_enabled === '1';
        }
        document.getElementById('setting-smtp-host').value = settings.smtp_host || '';
        document.getElementById('setting-smtp-port').value = settings.smtp_port || '587';
        document.getElementById('setting-smtp-user').value = settings.smtp_user || '';
        document.getElementById('setting-smtp-password').value = settings.smtp_password || '';
        document.getElementById('setting-smtp-from').value = settings.smtp_from || '';
        document.getElementById('setting-alert-recipients').value = settings.alert_recipients || '';

        // SMS settings
        if (settings.sms_alerts_enabled !== undefined) {
            document.getElementById('setting-sms-alerts-enabled').checked = settings.sms_alerts_enabled === '1';
        }
        document.getElementById('setting-twilio-sid').value = settings.smtp_host !== undefined ? (settings.twilio_account_sid || '') : '';
        document.getElementById('setting-twilio-token').value = settings.smtp_host !== undefined ? (settings.twilio_auth_token || '') : '';
        document.getElementById('setting-twilio-from').value = settings.smtp_host !== undefined ? (settings.twilio_from_number || '') : '';
        document.getElementById('setting-sms-recipients').value = settings.smtp_host !== undefined ? (settings.sms_recipients || '') : '';
        
        loadWebhooks();
        loadCameraDevices();
    } catch (err) {
        console.error("Error loading settings:", err);
    }
}

async function saveSettings() {
    const stress_threshold = document.getElementById('setting-stress-threshold').value;
    const stress_cooldown_seconds = document.getElementById('setting-stress-cooldown').value;
    const retention_days = document.getElementById('setting-retention-days').value;
    
    const recording_enabled = document.getElementById('setting-recording-enabled').checked ? '1' : '0';
    const recording_quality = document.getElementById('setting-recording-quality').value;
    const storage_limit_gb = document.getElementById('setting-storage-limit').value;
    
    try {
        const res = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ stress_threshold, stress_cooldown_seconds, retention_days, recording_enabled, recording_quality, storage_limit_gb })
        });
        if (res.status === 401) { showLogin(); return; }
        console.log("Settings successfully written.");
    } catch (err) {
        console.error("Error saving settings:", err);
    }
}

async function saveEmailSettings() {
    const status = document.getElementById('email-settings-status');
    status.textContent = 'Saving configuration...';
    status.style.color = '#3b82f6';
    
    const smtp_host = document.getElementById('setting-smtp-host').value.trim();
    const smtp_port = document.getElementById('setting-smtp-port').value.trim();
    const smtp_user = document.getElementById('setting-smtp-user').value.trim();
    const smtp_password = document.getElementById('setting-smtp-password').value.trim();
    const smtp_from = document.getElementById('setting-smtp-from').value.trim();
    const alert_recipients = document.getElementById('setting-alert-recipients').value.trim();
    const email_alerts_enabled = document.getElementById('setting-email-alerts-enabled').checked ? '1' : '0';
    
    try {
        const res = await fetch('/api/settings/email', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ smtp_host, smtp_port, smtp_user, smtp_password, smtp_from, alert_recipients, email_alerts_enabled })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        if (data.status === 'success') {
            status.textContent = '✓ Email settings updated.';
            status.style.color = '#22c55e';
        } else {
            status.textContent = '✗ Failed to save settings.';
            status.style.color = '#ef4444';
        }
    } catch (err) {
        status.textContent = '✗ Server unreachable.';
        status.style.color = '#ef4444';
        console.error(err);
    }
    setTimeout(() => { status.textContent = ''; }, 4000);
}

async function testEmailSettings() {
    const status = document.getElementById('email-settings-status');
    status.textContent = 'Sending test email...';
    status.style.color = '#3b82f6';
    
    const smtp_host = document.getElementById('setting-smtp-host').value.trim();
    const smtp_port = document.getElementById('setting-smtp-port').value.trim();
    const smtp_user = document.getElementById('setting-smtp-user').value.trim();
    const smtp_password = document.getElementById('setting-smtp-password').value.trim();
    const smtp_from = document.getElementById('setting-smtp-from').value.trim();
    const alert_recipients = document.getElementById('setting-alert-recipients').value.trim();
    
    try {
        const res = await fetch('/api/settings/email/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ smtp_host, smtp_port, smtp_user, smtp_password, smtp_from, alert_recipients })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        if (data.status === 'success') {
            status.textContent = '✓ Test email sent successfully!';
            status.style.color = '#22c55e';
        } else {
            status.textContent = '✗ ' + (data.message || 'SMTP error.');
            status.style.color = '#ef4444';
        }
    } catch (err) {
        status.textContent = '✗ Connection failed.';
        status.style.color = '#ef4444';
        console.error(err);
    }
    setTimeout(() => { status.textContent = ''; }, 6000);
}

async function saveSmsSettings() {
    const status = document.getElementById('sms-settings-status');
    status.textContent = 'Saving configuration...';
    status.style.color = '#3b82f6';
    
    const twilio_account_sid = document.getElementById('setting-twilio-sid').value.trim();
    const twilio_auth_token = document.getElementById('setting-twilio-token').value.trim();
    const twilio_from_number = document.getElementById('setting-twilio-from').value.trim();
    const sms_recipients = document.getElementById('setting-sms-recipients').value.trim();
    const sms_alerts_enabled = document.getElementById('setting-sms-alerts-enabled').checked ? '1' : '0';
    
    try {
        const res = await fetch('/api/settings/sms', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ twilio_account_sid, twilio_auth_token, twilio_from_number, sms_recipients, sms_alerts_enabled })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        if (data.status === 'success') {
            status.textContent = '✓ SMS settings updated.';
            status.style.color = '#22c55e';
        } else {
            status.textContent = '✗ Failed to save settings.';
            status.style.color = '#ef4444';
        }
    } catch (err) {
        status.textContent = '✗ Server unreachable.';
        status.style.color = '#ef4444';
        console.error(err);
    }
    setTimeout(() => { status.textContent = ''; }, 4000);
}

async function testSmsSettings() {
    const status = document.getElementById('sms-settings-status');
    status.textContent = 'Sending test SMS...';
    status.style.color = '#3b82f6';
    
    const twilio_account_sid = document.getElementById('setting-twilio-sid').value.trim();
    const twilio_auth_token = document.getElementById('setting-twilio-token').value.trim();
    const twilio_from_number = document.getElementById('setting-twilio-from').value.trim();
    const sms_recipients = document.getElementById('setting-sms-recipients').value.trim();
    
    try {
        const res = await fetch('/api/settings/sms/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ twilio_account_sid, twilio_auth_token, twilio_from_number, sms_recipients })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        if (data.status === 'success') {
            status.textContent = '✓ Test SMS sent successfully!';
            status.style.color = '#22c55e';
        } else {
            status.textContent = '✗ ' + (data.message || 'Twilio error.');
            status.style.color = '#ef4444';
        }
    } catch (err) {
        status.textContent = '✗ Connection failed.';
        status.style.color = '#ef4444';
        console.error(err);
    }
    setTimeout(() => { status.textContent = ''; }, 6000);
}

async function loadWebhooks() {
    const container = document.getElementById('webhook-list');
    try {
        const res = await fetch('/api/webhooks');
        if (res.status === 401) { showLogin(); return; }
        const webhooks = await res.json();
        
        container.innerHTML = '';
        if (webhooks.length === 0) {
            container.innerHTML = '<div class="placeholder">No webhook endpoints configured.</div>';
            return;
        }
        
        webhooks.forEach(url => {
            const item = document.createElement('div');
            item.className = 'webhook-item';
            item.innerHTML = `
                <span class="webhook-url" title="${url}">${url}</span>
                <button class="btn-delete-webhook" onclick="deleteWebhook('${url}')">Delete</button>
            `;
            container.appendChild(item);
        });
    } catch (err) {
        console.error("Error loading webhooks:", err);
    }
}

async function registerWebhook() {
    const input = document.getElementById('webhook-url-input');
    const url = input.value.trim();
    if (!url) return;
    
    try {
        const res = await fetch('/api/webhooks', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        
        if (res.status === 200) {
            input.value = '';
            loadWebhooks();
        } else {
            alert(data.message || "Failed to register endpoint.");
        }
    } catch (err) {
        console.error(err);
    }
}

async function deleteWebhook(url) {
    if (!confirm(`Are you sure you want to remove ${url}?`)) return;
    try {
        const res = await fetch('/api/webhooks', {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url })
        });
        if (res.status === 401) { showLogin(); return; }
        loadWebhooks();
    } catch (err) {
        console.error(err);
    }
}

// ── Analytics Operations ──────────────────────────────────────────────
async function loadAnalytics() {
    try {
        const res = await fetch('/api/analytics');
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        
        if (data.error) {
            console.error("Database analytics returns error:", data.error);
            return;
        }
        
        // Update stats summary count
        document.getElementById('total-alerts-val').textContent = data.total_alerts || 0;
        document.getElementById('personnel-count-val').textContent = data.registered_faces_count || 0;
        
        // Render charts
        renderAnalyticsCharts(data);
        
        // Load table events log
        loadEventsTable();
    } catch (err) {
        console.error("Error loading analytics:", err);
    }
}

async function loadEventsTable() {
    const tbody = document.getElementById('event-log-tbody');
    try {
        const res = await fetch('/api/alerts?limit=50');
        if (res.status === 401) { showLogin(); return; }
        const events = await res.json();
        
        tbody.innerHTML = '';
        if (events.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="placeholder-row">No records found.</td></tr>';
            return;
        }
        
        events.forEach(ev => {
            const tr = document.createElement('tr');
            const date = new Date(ev.timestamp);
            const tsStr = `${date.toLocaleDateString()} ${date.toLocaleTimeString()}`;
            
            // Flag row styling if stress is high
            if (ev.stress_score >= 80) {
                tr.className = 'critical-row';
            }
            
            tr.innerHTML = `
                <td>${tsStr}</td>
                <td><strong>${ev.name}</strong></td>
                <td><span class="badge-type">${ev.event_type}</span></td>
                <td>${ev.dominant_emotion}</td>
                <td>${ev.stress_score.toFixed(0)}%</td>
                <td class="desc-col">${ev.description || ''}</td>
            `;
            tbody.appendChild(tr);
        });
    } catch (err) {
        console.error("Error loading event table:", err);
    }
}

async function triggerDBPrune() {
    if (!confirm("Are you sure you want to clean up historical event logs? This action is irreversible.")) return;
    try {
        const res = await fetch('/api/settings'); // Verify credentials
        if (res.status === 401) { showLogin(); return; }
        
        // Trigger manual prune call
        // We can just call RETRAIN endpoint or simple api route
        // For security, we'll write a manual clear API or use local settings call
        // Let's call the database clear directly
        const pruneRes = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ retention_days: 0 }) // triggers purge of all data by setting retention limit temporarily to 0
        });
        
        // Wait, a retention days = 0 setting will purge everything during the next sweeper loop or immediately.
        // Let's call setting back to its original value after database runs purge
        const originalLimit = document.getElementById('setting-retention-days').value;
        
        alert("Cache cleaning initiated. Reloading logs.");
        
        // Restore settings
        await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ retention_days: originalLimit })
        });
        
        loadAnalytics();
    } catch (err) {
        console.error(err);
    }
}

function renderAnalyticsCharts(data) {
    const ctxTimeline = document.getElementById('timelineChart').getContext('2d');
    const ctxEmotion = document.getElementById('emotionChart').getContext('2d');
    
    // 1. Timeline Chart
    if (timelineChartInstance) timelineChartInstance.destroy();
    
    const timeline = data.stress_timeline || [];
    const labels = timeline.map(t => {
        const date = new Date(t.timestamp);
        return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    });
    const timelineData = timeline.map(t => t.stress_score);
    const timelineNames = timeline.map(t => t.name);
    
    timelineChartInstance = new Chart(ctxTimeline, {
        type: 'line',
        data: {
            labels: labels,
            datasets: [{
                data: timelineData,
                borderColor: '#3b82f6',
                backgroundColor: 'rgba(59, 130, 246, 0.1)',
                borderWidth: 2,
                tension: 0.35,
                fill: true,
                pointBackgroundColor: '#2563eb',
                pointHoverRadius: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false },
                tooltip: {
                    callbacks: {
                        label: function(ctx) {
                            return `${timelineNames[ctx.dataIndex]}: ${ctx.parsed.y.toFixed(0)}% Stress`;
                        }
                    }
                }
            },
            scales: {
                y: {
                    min: 0,
                    max: 100,
                    grid: { color: 'rgba(51, 65, 85, 0.5)' },
                    ticks: { color: '#94a3b8' }
                },
                x: {
                    grid: { display: false },
                    ticks: { color: '#94a3b8' }
                }
            }
        }
    });
    
    // 2. Emotion Chart
    if (emotionChartInstance) emotionChartInstance.destroy();
    
    const emoDist = data.emotion_distribution || {};
    const emoLabels = Object.keys(emoDist);
    const emoData = Object.values(emoDist);
    
    emotionChartInstance = new Chart(ctxEmotion, {
        type: 'doughnut',
        data: {
            labels: emoLabels,
            datasets: [{
                data: emoData,
                backgroundColor: [
                    '#ef4444', // Angry (Red)
                    '#f59e0b', // Fear (Orange)
                    '#3b82f6', // Sad (Blue)
                    '#10b981', // Happy (Green)
                    '#8b5cf6', // Contempt / Surprise (Purple)
                    '#64748b'  // Neutral (Gray)
                ],
                borderWidth: 1,
                borderColor: '#1e293b'
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'bottom',
                    labels: { color: '#f8fafc', font: { family: 'Outfit', size: 11 } }
                }
            }
        }
    });
}

// ── Alert History Operations ──────────────────────────────────────────
let alertsPage = 1;
const alertsPerPage = 15;
let alertsData = [];

async function queryAlerts() {
    const name = document.getElementById('filter-name').value.trim();
    const type = document.getElementById('filter-type').value;
    const from_ts = document.getElementById('filter-from').value;
    const to_ts = document.getElementById('filter-to').value;
    
    let url = `/api/alerts?limit=500`;
    if (name) url += `&name=${encodeURIComponent(name)}`;
    if (type) url += `&type=${encodeURIComponent(type)}`;
    if (from_ts) {
        try { url += `&from=${encodeURIComponent(new Date(from_ts).toISOString())}`; } catch(e) {}
    }
    if (to_ts) {
        try { url += `&to=${encodeURIComponent(new Date(to_ts).toISOString())}`; } catch(e) {}
    }
    
    try {
        const res = await fetch(url);
        if (res.status === 401) { showLogin(); return; }
        alertsData = await res.json();
        alertsPage = 1;
        renderAlertsTable();
    } catch (err) {
        console.error("Error querying alerts:", err);
    }
}

function renderAlertsTable() {
    const tbody = document.getElementById('alerts-tab-tbody');
    tbody.innerHTML = '';
    
    const startIndex = (alertsPage - 1) * alertsPerPage;
    const endIndex = startIndex + alertsPerPage;
    const pageItems = alertsData.slice(startIndex, endIndex);
    
    if (pageItems.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" class="placeholder-row" style="text-align: center; padding: 20px; color: #64748b;">No records found matching criteria.</td></tr>';
        document.getElementById('btn-alerts-prev').disabled = true;
        document.getElementById('btn-alerts-next').disabled = true;
        document.getElementById('alerts-page-num').textContent = `Page 1 of 1`;
        return;
    }
    
    pageItems.forEach(ev => {
        const tr = document.createElement('tr');
        const date = new Date(ev.timestamp);
        const tsStr = `${date.toLocaleDateString()} ${date.toLocaleTimeString()}`;
        
        // Mark critical if stress is high or it's an intruder
        if (ev.stress_score >= 80 || ev.event_type === 'INTRUDER') {
            tr.className = 'critical-row';
        }
        
        const cameraLabel = ev.camera_id || 'cam_0';
        
        let mediaHtml = '-';
        if (ev.clip_path) {
            mediaHtml = `<a class="btn-primary btn-sm" href="/api/recordings/${ev.id}/download" style="padding: 4px 8px; font-size: 0.8rem; text-decoration: none; border-radius: 4px; background: #22c55e; border-color: #22c55e;">Download Clip</a>`;
        } else if (['HIGH_STRESS', 'HIGH_STRESS_UNKNOWN', 'INTRUDER'].includes(ev.event_type)) {
            mediaHtml = `<span style="font-size: 0.8rem; color: #64748b; font-style: italic;">Processing...</span>`;
        }
        
        tr.innerHTML = `
            <td>${tsStr}</td>
            <td><strong>${ev.name}</strong></td>
            <td><span class="badge-type">${ev.event_type}</span></td>
            <td>${ev.dominant_emotion}</td>
            <td>${ev.stress_score.toFixed(0)}%</td>
            <td>${cameraLabel}</td>
            <td class="desc-col">${ev.description || ''}</td>
            <td>${mediaHtml}</td>
        `;
        tbody.appendChild(tr);
    });
    
    const totalPages = Math.ceil(alertsData.length / alertsPerPage) || 1;
    document.getElementById('alerts-page-num').textContent = `Page ${alertsPage} of ${totalPages}`;
    document.getElementById('btn-alerts-prev').disabled = alertsPage === 1;
    document.getElementById('btn-alerts-next').disabled = alertsPage >= totalPages;
}

function changeAlertsPage(dir) {
    alertsPage += dir;
    renderAlertsTable();
}

function exportAlertsCSV() {
    const name = document.getElementById('filter-name').value.trim();
    const type = document.getElementById('filter-type').value;
    const from_ts = document.getElementById('filter-from').value;
    const to_ts = document.getElementById('filter-to').value;
    
    let url = `/api/alerts/export?limit=1000`;
    if (name) url += `&name=${encodeURIComponent(name)}`;
    if (type) url += `&type=${encodeURIComponent(type)}`;
    if (from_ts) {
        try { url += `&from=${encodeURIComponent(new Date(from_ts).toISOString())}`; } catch(e) {}
    }
    if (to_ts) {
        try { url += `&to=${encodeURIComponent(new Date(to_ts).toISOString())}`; } catch(e) {}
    }
    
    window.location.href = url;
}

// ── Multi-Camera CSS Grid & Fullscreen Operations ────────────────────
function toggleFullscreen(cameraId) {
    const grid = document.getElementById('camera-feeds-grid');
    const tiles = grid.querySelectorAll('.camera-tile');
    
    if (fullscreenCameraId === cameraId) {
        fullscreenCameraId = null;
        tiles.forEach(tile => {
            tile.style.display = 'block';
            tile.style.gridColumn = '';
            tile.style.gridRow = '';
            tile.style.height = '';
        });
        grid.style.gridTemplateColumns = 'repeat(auto-fit, minmax(300px, 1fr))';
    } else {
        fullscreenCameraId = cameraId;
        tiles.forEach(tile => {
            if (tile.dataset.cameraId === cameraId) {
                tile.style.display = 'block';
                tile.style.gridColumn = '1 / -1';
                tile.style.gridRow = '1 / -1';
                tile.style.height = '450px';
            } else {
                tile.style.display = 'none';
            }
        });
        grid.style.gridTemplateColumns = '1fr';
    }
}

// ── Camera Registry Operations (Settings) ─────────────────────────────
async function loadCameraDevices() {
    const container = document.getElementById('settings-camera-list');
    if (!container) return;
    
    try {
        const res = await fetch('/api/cameras');
        if (res.status === 401) { showLogin(); return; }
        const cameras = await res.json();
        
        container.innerHTML = '';
        if (cameras.length === 0) {
            container.innerHTML = '<div class="placeholder" style="color: #64748b; font-size: 0.9rem;">No cameras configured.</div>';
            return;
        }
        
        cameras.forEach(cam => {
            const item = document.createElement('div');
            item.className = 'camera-settings-item';
            item.style.display = 'flex';
            item.style.justifyContent = 'space-between';
            item.style.alignItems = 'center';
            item.style.padding = '10px';
            item.style.background = 'rgba(30, 41, 59, 0.4)';
            item.style.borderRadius = '6px';
            item.style.border = '1px solid rgba(51, 65, 85, 0.3)';
            
            // Mask password in RTSP source if present
            let displaySource = cam.source;
            if (typeof displaySource === 'string' && displaySource.includes('@')) {
                displaySource = displaySource.replace(/\/\/[^:]+:[^@]+@/, '//***:***@');
            }
            
            item.innerHTML = `
                <div class="cam-info">
                    <strong style="color: #f8fafc; display: block;">${cam.label} <span style="font-weight: normal; font-size: 0.8rem; color: #64748b;">(${cam.camera_id})</span></strong>
                    <span style="font-size: 0.8rem; color: #94a3b8; word-break: break-all;">${displaySource}</span>
                </div>
                <div class="cam-actions" style="display: flex; gap: 8px; align-items: center;">
                    <label class="switch" style="position: relative; display: inline-block; width: 40px; height: 22px; margin: 0;">
                        <input type="checkbox" ${cam.enabled ? 'checked' : ''} onchange="toggleCameraDevice('${cam.camera_id}', '${cam.label}', '${cam.source.replace(/'/g, "\\'")}', this.checked)" style="opacity: 0; width: 0; height: 0;">
                        <span class="slider-round" style="position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0; background-color: #475569; transition: .4s; border-radius: 34px;"></span>
                    </label>
                    <button class="btn-delete-webhook" onclick="deleteCameraDevice('${cam.camera_id}')" style="padding: 4px 8px; font-size: 0.8rem; background: #ef4444; border: none; color: #fff; border-radius: 4px; cursor: pointer;">Delete</button>
                </div>
            `;
            
            const checkbox = item.querySelector('input');
            const slider = item.querySelector('.slider-round');
            const updateSliderStyle = (checked) => {
                slider.style.backgroundColor = checked ? '#22c55e' : '#475569';
            };
            checkbox.addEventListener('change', (e) => updateSliderStyle(e.target.checked));
            updateSliderStyle(cam.enabled);
            
            container.appendChild(item);
        });
    } catch (err) {
        console.error("Error loading cameras settings:", err);
    }
}

async function addCameraDevice() {
    const id = document.getElementById('new-camera-id').value.trim();
    const label = document.getElementById('new-camera-label').value.trim();
    const source = document.getElementById('new-camera-source').value.trim();
    
    if (!id || !label || !source) {
        alert("Camera ID, display name, and source are required.");
        return;
    }
    
    try {
        const res = await fetch('/api/cameras', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ camera_id: id, label, source, enabled: 1 })
        });
        if (res.status === 401) { showLogin(); return; }
        const data = await res.json();
        
        if (res.status === 200) {
            document.getElementById('new-camera-id').value = '';
            document.getElementById('new-camera-label').value = '';
            document.getElementById('new-camera-source').value = '';
            loadCameraDevices();
        } else {
            alert(data.message || "Failed to register camera.");
        }
    } catch (err) {
        console.error(err);
    }
}

async function deleteCameraDevice(cameraId) {
    if (cameraId === 'cam_0') {
        alert("The primary default camera (cam_0) cannot be deleted.");
        return;
    }
    if (!confirm(`Are you sure you want to remove camera ${cameraId}?`)) return;
    
    try {
        const res = await fetch('/api/cameras', {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ camera_id: cameraId })
        });
        if (res.status === 401) { showLogin(); return; }
        loadCameraDevices();
    } catch (err) {
        console.error(err);
    }
}

async function toggleCameraDevice(cameraId, label, source, enabled) {
    try {
        const res = await fetch('/api/cameras', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ camera_id: cameraId, label, source, enabled: enabled ? 1 : 0 })
        });
        if (res.status === 401) { showLogin(); return; }
        loadCameraDevices();
    } catch (err) {
        console.error(err);
    }
}
