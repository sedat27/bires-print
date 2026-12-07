import json
import os
import secrets
import subprocess
import tempfile
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import (
    Flask, abort, flash, redirect, render_template_string,
    request, session, url_for
)

DATA_DIR = Path("/data")
OPTIONS_FILE = DATA_DIR / "options.json"
HISTORY_FILE = DATA_DIR / "history.json"
SECRET_FILE = DATA_DIR / "secret.key"

DATA_DIR.mkdir(parents=True, exist_ok=True)


def read_options():
    try:
        return json.loads(OPTIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


options = read_options()
CUPS_HOST = str(options.get("cups_host", "192.168.1.133"))
CUPS_PORT = int(options.get("cups_port", 631))
PASSWORD = str(options.get("password", ""))
MAX_UPLOAD = max(1, min(int(options.get("max_upload_mb", 20)), 100))
PRINTERS = ("Etiket", "Fatura")

if not PASSWORD:
    raise RuntimeError("BİRES Print parolası ayarlanmamış.")

if SECRET_FILE.exists():
    SECRET_KEY = SECRET_FILE.read_text(encoding="utf-8").strip()
else:
    SECRET_KEY = secrets.token_hex(32)
    fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as secret_file:
        secret_file.write(SECRET_KEY)

if len(SECRET_KEY) < 32:
    raise RuntimeError("Oturum anahtarı geçersiz; /data/secret.key dosyasını kontrol edin.")

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config.update(
    MAX_CONTENT_LENGTH=MAX_UPLOAD * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # HTTPS reverse proxy etkinleştirildikten sonra True yapılacak.
    SESSION_COOKIE_SECURE=False,
    PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
)

PAGE = """
<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BİRES Print</title>
<style>
* { box-sizing: border-box; }
body { margin: 0; padding: 24px 16px; background: #f3f5f8; color: #202938; font-family: Arial, sans-serif; }
main { max-width: 520px; margin: 30px auto; background: white; padding: 28px; border-radius: 16px; box-shadow: 0 8px 35px #15223812; }
h1 { margin-top: 0; font-size: 25px; }
p { color: #697586; }
label { display: block; margin: 18px 0 7px; font-weight: bold; }
input, select { width: 100%; padding: 13px; border: 1px solid #d8dee8; border-radius: 9px; font-size: 16px; background: white; }
button { width: 100%; margin-top: 22px; padding: 14px; background: #202f46; color: white; border: 0; border-radius: 9px; font-size: 16px; cursor: pointer; }
button:hover { background: #314968; }
.msg { background: #f0f3f7; padding: 12px; border-radius: 8px; margin: 12px 0; overflow-wrap: anywhere; }
.history { border-top: 1px solid #e5e9ef; margin-top: 25px; padding-top: 15px; font-size: 13px; }
.history div { padding: 9px 0; border-bottom: 1px solid #eee; overflow-wrap: anywhere; }
a { color: #345b8c; }
</style>
</head>
<body>
<main>
<h1>BİRES Print</h1>
<p>PDF yazdırma portalı</p>
{% for message in get_flashed_messages() %}
<div class="msg">{{ message }}</div>
{% endfor %}

{% if login_page %}
<form method="post" action="{{ url_for('login') }}">
<input type="hidden" name="csrf" value="{{ csrf }}">
<label>Parola</label>
<input type="password" name="password" autocomplete="current-password" required>
<button type="submit">Giriş Yap</button>
</form>
{% else %}
<form method="post" enctype="multipart/form-data" action="{{ url_for('index') }}">
<input type="hidden" name="csrf" value="{{ csrf }}">
<label>PDF Dosyası</label>
<input type="file" name="pdf" accept=".pdf,application/pdf" required>
<label>Yazıcı</label>
<select name="printer">
{% for printer in printers %}<option value="{{ printer }}">{{ printer }}</option>{% endfor %}
</select>
<label>Kopya Sayısı</label>
<input type="number" name="copies" value="1" min="1" max="20" required>
<button type="submit">Yazdır</button>
</form>
<div class="history">
<h3>Son Yazdırma İşlemleri</h3>
{% for item in history %}
<div>{{ item.date }} · {{ item.file }} · {{ item.printer }} · {{ item.copies }} kopya</div>
{% else %}
<p>Henüz yazdırma işlemi yok.</p>
{% endfor %}
</div>
<form method="post" action="{{ url_for('logout') }}">
<input type="hidden" name="csrf" value="{{ csrf }}">
<button type="submit">Oturumu Kapat</button>
</form>
{% endif %}
</main>
</body>
</html>
"""


def cups_server():
    return f"{CUPS_HOST}:{CUPS_PORT}"


def load_history():
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_history(item):
    history = load_history()
    history.insert(0, item)
    temp_file = HISTORY_FILE.with_suffix(".tmp")
    temp_file.write_text(
        json.dumps(history[:100], ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    os.replace(temp_file, HISTORY_FILE)


def csrf_valid():
    token = request.form.get("csrf", "")
    expected = session.get("csrf", "")
    return bool(token and expected and secrets.compare_digest(token, expected))


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return func(*args, **kwargs)
    return wrapper


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("logged_in"):
        return redirect(url_for("index"))

    if request.method == "POST":
        if not csrf_valid():
            abort(400, "Güvenlik doğrulaması başarısız.")

        if secrets.compare_digest(request.form.get("password", ""), PASSWORD):
            session.clear()
            session["logged_in"] = True
            session["csrf"] = secrets.token_urlsafe(32)
            session.permanent = True
            return redirect(url_for("index"))

        flash("Parola hatalı.")

    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)

    return render_template_string(PAGE, login_page=True, csrf=session["csrf"])


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    if not csrf_valid():
        abort(400, "Güvenlik doğrulaması başarısız.")
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        if not csrf_valid():
            abort(400, "Güvenlik doğrulaması başarısız.")

        printer = request.form.get("printer", "")
        if printer not in PRINTERS:
            flash("Geçersiz yazıcı.")
            return redirect(url_for("index"))

        try:
            copies = int(request.form.get("copies", "1"))
        except ValueError:
            copies = 0

        if not 1 <= copies <= 20:
            flash("Kopya sayısı 1-20 arasında olmalı.")
            return redirect(url_for("index"))

        uploaded = request.files.get("pdf")
        if not uploaded or not uploaded.filename:
            flash("PDF dosyası seçilmedi.")
            return redirect(url_for("index"))

        filename = Path(uploaded.filename.replace("\\", "/")).name
        if not filename.lower().endswith(".pdf"):
            flash("Yalnızca PDF dosyaları kabul edilir.")
            return redirect(url_for("index"))

        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as temp:
                temp_path = temp.name
                uploaded.save(temp_path)

            with open(temp_path, "rb") as pdf_file:
                if not pdf_file.read(5).startswith(b"%PDF-"):
                    flash("Geçerli bir PDF dosyası değil.")
                    return redirect(url_for("index"))

            result = subprocess.run(
                ["lp", "-h", cups_server(), "-d", printer, "-n", str(copies), temp_path],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )

            if result.returncode != 0:
                flash("Yazdırma hatası: " + (result.stderr or "CUPS işlemi başarısız.")[:250])
            else:
                save_history({
                    "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
                    "file": filename[:255],
                    "printer": printer,
                    "copies": copies,
                    "result": (result.stdout or "").strip()[:500],
                })
                flash("Yazdırma işi CUPS'a gönderildi.")

        except subprocess.TimeoutExpired:
            flash("CUPS yanıt vermedi; işlem zaman aşımına uğradı.")
        except Exception:
            app.logger.exception("Yazdırma işlemi başarısız")
            flash("Yazdırma sırasında beklenmeyen bir hata oluştu.")
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

        return redirect(url_for("index"))

    return render_template_string(
        PAGE,
        login_page=False,
        csrf=session["csrf"],
        printers=PRINTERS,
        history=load_history()[:10],
    )


@app.errorhandler(413)
def too_large(error):
    flash("Dosya boyutu izin verilen sınırı aşıyor.")
    if session.get("logged_in"):
        return redirect(url_for("index"))
    return redirect(url_for("login"))


if __name__ == "__main__":
    # Yalnızca yerel geliştirme içindir; add-on Gunicorn ile başlatılır.
    app.run(host="0.0.0.0", port=8080, debug=False)
