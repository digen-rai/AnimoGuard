# AnimoGuard: AI Surveillance 

AnimoGuard is a high-performance, real-time multi-camera facial recognition and emotion analysis system. Powered by the **Decoupled Engine**, AnimoGuard separates hardware capture, face detection, neural recognition, and rendering into parallel asynchronous threads, ensuring a stable 30 FPS stream even during heavy AI computation and training.

---

## 🚀 Key Features

*   **Silky Smooth 30 FPS**: Unlocked hardware acceleration using the **MSMF (Windows Media Foundation)** and modern camera pipelines, eliminating video lag.
*   **Asynchronous AI Pipeline**: Detached face detection and vector indexing from the rendering thread, avoiding frames freezing during heavy neural passes.
*   **Instant FAISS Recognition**: Utilizes Facebook's **FAISS (IndexFlatL2)** search library for sub-millisecond descriptor matching.
*   **Stress Analysis Engine**: Tracks subjects' emotions over a sliding temporal window to calculate dynamic stress scores (0–100%) and trigger immediate alarms.
*   **Consent-Gated Live Registration**: Register and train new subjects directly from the active live bento-grid dashboard without stopping the stream, backed by localized biometric consent logging.
*   **Email & SMS Alerts**: Configurable SMTP (Email) and Twilio (SMS) alert dispatches with customizable cooldowns, settings, and test buttons.
*   **Offline Media CLI**: Process pre-recorded videos or static images to draw identity and emotion overlays.

---

## 🛠️ System Requirements & Prerequisites

*   **Operating System**: Windows 10/11 or macOS (12+).
*   **Python**: Version `3.10` is recommended.
*   **CMake**: Required to compile the `dlib` dependency.
    *   *Windows*: Install via chocolatey (`choco install cmake`) or download the binary from [cmake.org](https://cmake.org/download/).
    *   *macOS*: Install via Homebrew (`brew install cmake`).
*   **Virtual Environment Manager**: Conda/Miniconda is highly recommended.

---

## 📦 Installation & Setup

Follow these steps to build and setup the local virtual environment:

### Step 1: Clone and Navigate to the Repository
```bash
git clone https://github.com/your-repo/AnimoGuard.git
cd AnimoGuard
```

### Step 2: Create a Dedicated Virtual Environment
Using Conda:
```bash
# Create the environment with Python 3.10
conda create -n animoguard_env python=3.10 -y

# Activate the environment
conda activate animoguard_env
```

### Step 3: Install CMake (if not already installed)
Ensure `cmake` is accessible from your system command line:
```bash
cmake --version
```

### Step 4: Install Project Dependencies
Run `pip` to install requirements, compiling libraries like `dlib` and binding the performance-tuned packages:
```bash
pip install -r requirements.txt
```

---

## 🚀 Running the Project

AnimoGuard operates in three simple stages: **Capture**, **Train**, and **Surveil**.

### Phase 1: Capture Face Encodings (Subject Registry)
To register individuals that the system should identify, you can choose either option:

*   **Option A: Manual CLI Capture**:
    Run the face capture wizard to take training photos using your webcam:
    ```bash
    python src2/capture_training_faces.py
    ```
    Enter the subject's name and look at the camera. The script captures 20 pictures with different angles and stores them under `training_data/<Name>/`.

*   **Option B: Dashboard Live Registration**:
    During live streaming, unknown subjects will appear with a `+` symbol next to them. Click it to register their details and submit their consent directly inside the dashboard.

### Phase 2: Train the Neural Classifier
Once you have populated your `training_data/` folder, build the optimized face recognition vector database:
```bash
python src2/train_model.py
```
This script leverages **multi-core multiprocessing** and caching (`training_cache.pkl`) to build the FAISS index files (`trained_knn_model.index` and `_labels.pkl`) instantly.

### Phase 3: Launch the Active Surveil Server
You can launch the web server and dashboard via:

*   **Windows Launcher**: Double-click the root batch file:
    ```cmd
    run_AnimoGuard.bat
    ```
*   **Terminal Command**:
    ```bash
    python src2/app.py
    ```

Once loaded, access the dashboard by navigating to:
👉 **`http://localhost:5002`** (Default credentials: password defined by environment variables or `admin123`).

---

## 🛠️ Configuration & Environment Variables

You can configure the application's runtime behaviour using environment variables. Create a local `.env` file or export them in your terminal before booting:

| Environment Variable | Default Value | Description |
| :--- | :--- | :--- |
| `ANIMOGUARD_PASSWORD` | `admin123` | Password to access the live dashboard settings and control panel. |
| `ANIMOGUARD_SECRET_KEY` | `animoguard_secret_super_key` | Cryptographic key used to secure Flask session states. |

*Note: For backwards compatibility, the legacy `FACEGUARD_PASSWORD` and `FACEGUARD_SECRET_KEY` environment variables are also evaluated as fallbacks.*

---

## 📁 Offline Media Analysis CLI

AnimoGuard includes an offline CLI utility to process pre-recorded media files or static images using the trained index model.

Run the recognition tool using:
```bash
python src2/recognize_media.py <path-to-media-file> --model [haar|hog|cnn]
```

### Options:
*   `path`: Absolute or relative path to a video file (`.mp4`, `.avi`, `.mov`) or image (`.jpg`, `.png`, `.jpeg`).
*   `--model`:
    *   `haar` (Default): High performance, lowest CPU usage. Best for live streams.
    *   `hog`: Balanced, using dlib HOG detectors.
    *   `cnn`: Maximum accuracy, very resource intensive on CPU. Recommended if running on NVIDIA GPUs.

---

## 💡 Troubleshooting & Performance Tuning

*   **Low Capture FPS**: Under Windows, verify that your camera supports MSMF. Under macOS, make sure camera access permissions are enabled in System Preferences.
*   ** retraining drops stream FPS**: Ensure you leave enough free cores when training. The training pipeline reserves 2 logical CPU cores by default for stream and OS stability.
*   **Dlib Compilation Failures**: Verify that `cmake` and a C++ compiler (like Visual Studio Build Tools on Windows or Xcode Command Line Tools on macOS) are fully installed on your machine.
