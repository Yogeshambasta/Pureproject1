# app.py
import os
import sys
import time
import sqlite3
import hashlib
from flask import Flask, request, jsonify, send_file, render_template_string
from werkzeug.utils import secure_filename

# Add local aspose package to path (adjust if your folder name is different)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASPOSE_DIR = os.path.join(BASE_DIR, "aspose")
if ASPOSE_DIR not in sys.path:
    sys.path.insert(0, ASPOSE_DIR)

# Try import Aspose Imaging
try:
    from aspose.imaging import Image
    ASPOSE_AVAILABLE = True
except Exception as e:
    print("Aspose import failed:", e)
    Image = None
    ASPOSE_AVAILABLE = False

# Flask app
app = Flask(__name__)
UPLOAD_ROOT = os.path.join(BASE_DIR, "uploads")
DB_FILE = os.path.join(BASE_DIR, "file_status.db")
KEY_FILE = os.path.join(BASE_DIR, "key.txt")
os.makedirs(UPLOAD_ROOT, exist_ok=True)

# Read secret key and compute hashed form
if not os.path.exists(KEY_FILE):
    print("WARNING: key.txt not found. Create key.txt in project root with your secret.")
    SECRET_RAW = ""
else:
    SECRET_RAW = open(KEY_FILE, "rb").read().strip().decode(errors="ignore")
SECRET_HASH = hashlib.sha256(SECRET_RAW.encode()).hexdigest() if SECRET_RAW else ""

# --- DB helpers (sqlite) ---
def init_db():
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS files (
                folder_name TEXT PRIMARY KEY,
                folder_path TEXT,
                status TEXT,
                error TEXT,
                created_at TEXT,
                converted_filename TEXT
            )
        """)
init_db()

def db_insert_processing(folder_name, folder_path):
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("""
            INSERT OR REPLACE INTO files(folder_name, folder_path, status, error, created_at, converted_filename)
            VALUES (?, ?, ?, ?, datetime('now'), ?)
        """, (folder_name, folder_path, "processing", None, None))

def db_update(folder_name, status, error=None, converted_filename=None):
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("""
            UPDATE files SET status=?, error=?, converted_filename=? WHERE folder_name=?
        """, (status, error, converted_filename, folder_name))

def db_get(folder_name):
    with sqlite3.connect(DB_FILE) as conn:
        cur = conn.execute("SELECT folder_name, folder_path, status, error, converted_filename FROM files WHERE folder_name=?", (folder_name,))
        row = cur.fetchone()
        return row

# --- Simple HTML form for browser testing ---
HTML_FORM = """
<!doctype html>
<html>
<head><title>Upload Converter</title></head>
<body>
  <h2>Upload File (browser)</h2>
  <form action="/api/convertor/uploadfile" method="post" enctype="multipart/form-data">
    <label>File:</label><br><input type="file" name="file"><br><br>
    <label>Key (raw or SHA256 hex):</label><br><input type="text" name="key"><br><br>
    <label>Convert to (ext, e.g. pdf, png):</label><br><input type="text" name="extToConvertIn"><br><br>
    <input type="submit" value="Upload & Convert">
  </form>
  <hr>
  <h3>Check status</h3>
  <form action="/api/convertor/status" method="get">
    <label>folderName:</label><br><input type="text" name="folderName"><br><br>
    <input type="submit" value="Check status">
  </form>
  <hr>
  <h3>Download</h3>
  <form action="/api/convertor/download" method="get">
    <label>folderName:</label><br><input type="text" name="folderName"><br><br>
    <input type="submit" value="Download">
  </form>
</body>
</html>
"""

@app.route("/", methods=["GET"])
def index():
    return render_template_string(HTML_FORM)

# --- Upload & convert endpoint ---
@app.route("/api/convertor/uploadfile", methods=["POST"])
def upload_file():
    # Validate inputs
    if "file" not in request.files:
        return jsonify({"status": "failure", "error": "Missing file parameter"}), 400
    file = request.files["file"]
    provided_key = (request.form.get("key") or "").strip()
    ext_to = (request.form.get("extToConvertIn") or "").strip().lower()

    if not file or file.filename == "":
        return jsonify({"status": "failure", "error": "No file selected"}), 400
    if not provided_key:
        return jsonify({"status": "failure", "error": "Missing key parameter"}), 400
    if not ext_to:
        return jsonify({"status": "failure", "error": "Missing extToConvertIn parameter"}), 400

    # Key check: accept either raw secret or SHA256(secret)
    provided_ok = False
    if SECRET_RAW and (provided_key == SECRET_RAW or provided_key == SECRET_HASH):
        provided_ok = True
    if not provided_ok:
        return jsonify({"status": "failure", "error": "Invalid key"}), 403

    # Create proper folder: uploads/<original_ext>/<timestamp_filename>/
    filename = secure_filename(file.filename)
    original_ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "unknown"
    timestamp = str(int(time.time()))
    folder_name = f"{timestamp}_{filename.replace(' ', '_')}"
    folder_path = os.path.join(UPLOAD_ROOT, original_ext, folder_name)
    os.makedirs(folder_path, exist_ok=True)

    # Save original file inside folder
    original_path = os.path.join(folder_path, filename)
    try:
        file.save(original_path)
    except Exception as e:
        return jsonify({"status": "failure", "error": f"Failed to save file: {e}"}), 500

    # Insert processing status into DB
    db_insert_processing(folder_name, folder_path)

    # Try conversion using Aspose (if available)
    converted_filename = f"converted.{ext_to}"
    converted_path = os.path.join(folder_path, converted_filename)

    if not ASPOSE_AVAILABLE:
        # Aspose not available; update DB and return failure or saved-only
        db_update(folder_name, "fail", "Aspose Imaging not available on server", None)
        return jsonify({
            "status": "failure",
            "error": "Aspose Imaging not available on server. File saved but conversion not done.",
            "folderName": folder_name
        }), 500

    # Perform conversion (synchronous)
    try:
        # Aspose API: load + save
        with Image.load(original_path) as img:
            img.save(converted_path)

        db_update(folder_name, "success", None, converted_filename)
        return jsonify({"status": "success", "folderName": folder_name}), 200

    except Exception as e:
        # conversion failed — update DB with error
        db_update(folder_name, "fail", str(e), None)
        return jsonify({"status": "failure", "error": str(e), "folderName": folder_name}), 500

# --- Status endpoint ---
@app.route("/api/convertor/status", methods=["GET"])
def status():
    folder_name = request.args.get("folderName")
    if not folder_name:
        return jsonify({"status": "failure", "error": "Missing folderName parameter"}), 400

    row = db_get(folder_name)
    if not row:
        return jsonify({"status": "failure", "error": "Folder not found"}), 404

    _, folder_path, status_val, error_val, conv_fname = row
    resp = {"status": status_val, "folderName": folder_name}
    if status_val == "fail":
        resp["error"] = error_val
    if status_val == "success":
        resp["converted_file"] = conv_fname
    return jsonify(resp)

# --- Download endpoint ---
@app.route("/api/convertor/download", methods=["GET"])
def download():
    folder_name = request.args.get("folderName")
    if not folder_name:
        return jsonify({"status": "failure", "error": "Missing folderName parameter"}), 400

    row = db_get(folder_name)
    if not row:
        return jsonify({"status": "failure", "error": "Folder not found"}), 404

    _, folder_path, status_val, error_val, conv_fname = row
    if status_val != "success" or not conv_fname:
        return jsonify({"status": "failure", "error": "Converted file not available"}), 404

    target_path = os.path.join(folder_path, conv_fname)
    if not os.path.exists(target_path):
        return jsonify({"status": "failure", "error": "File missing on disk"}), 404

    return send_file(target_path, as_attachment=True)

if __name__ == "__main__":
    # listen on 0.0.0.0 for local network if you want; port 8080 per spec
    app.run(host="0.0.0.0", port=8080, debug=True)
