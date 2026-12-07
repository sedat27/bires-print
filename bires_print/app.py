import os
import json
import secrets
import subprocess
import tempfile
from datetime import datetime
from functools import wraps

from flask import (
    Flask, request, session, redirect,
    url_for, render_template_string, flash
)

DATA_DIR = "/data"
OPTIONS_FILE = "/data/options.json"
HISTORY_FILE = "/data/history.json"

os.makedirs(DATA_DIR, exist_ok=True)

def read_options():
    try:
        with open(OPTIONS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

options = read_options()

CUPS_HOST = options.get("cups_host", "192.168.1.133")
CUPS_PORT = int(options.get("cups_port", 631))
PASSWORD = options.get("password", "")
MAX_UPLOAD = int(options.get("max_upload_mb", 20))

PRINTERS = ["Etiket", "Fatura"]

if not PASSWORD:
    raise RuntimeError("BİRES Print parolası ayarlanmamış.")

app = Flask(__name__)

secret_file = DATA_DIR + "/secret.key"

if os.path.exists(secret_file):
    with open(secret_file, "r") as f:
        app.secret_key = f.read()
else:
    app.secret_key = secrets.token_hex(32)
    with open(secret_file, "w") as f:
        f.write(app.secret_key)

app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def cups_server():
    return f"{CUPS_HOST}:{CUPS_PORT}"


def load_history():
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_history(item):
    history = load_history()
    history.insert(0, item)

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[:100], f, ensure_ascii=False, indent=2)


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return func(*args, **kwargs)
    return wrapper


PAGE = """
<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BİRES Print</title>
<style>
* { box-sizing: border-box; }
body {
    margin: 0;
    padding: 24px 16px;
    background: #f3f5f8;
    color: #202938;
    font-family: Arial, sans-serif;
}
main {
    max-width: 520px;
    margin: 30px auto;
    background: white;
    padding: 28px;
    border-radius: 16px;
    box-shadow: 0 8px 35px #15223812;
}
h1 { margin-top: 0; font-size: 25px; }
p { color: #697586; }
label { display: block; margin: 18px 0 7px; font-weight: bold; }
input, select {
    width: 100%;
    padding: 13px;
    border: 1px solid #d8dee8;
    border-radius: 9px;
    font-size: 16px;
    background: white;
}
button {
    width: 100%;
    margin-top: 22px;
    padding: 14px;
    background: #202f46;
    color: white;
    border: 0;
    border-radius: 9px;
    font-size: 16px;
    cursor: pointer;
}
button:hover { background: #314968; }
.msg {
    background: #f0f3f7;
    padding: 12px;
    border-radius: 8px;
    margin: 12px 0;
}
.history {
    border-top: 1px solid #e5e9ef;
    margin-top: 25px;
    padding-top: 15px;
    font-size: 13px;
}
.history div { padding: 9px 0; border-bottom: 1px solid #eee; }
a { color: #345b8c; }
</style>
</head>
<body>
<main>
<h1>BİRES Print</h1>
<p>PDF yazdırma portalı</p>

{% with messages = get_flashed_messages() %}
{% for message in messages %}
<div class="msg">{{ message }}</div>
{% endfor %}
{% endwith %}

{{ content|safe }}
</main>
</body>
</html>
"""


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if secrets.compare_digest(
            request.form.get("password", ""),
            PASSWORD
        ):
            session["logged_in"] = True
            session["csrf"] = secrets.token_urlsafe(32)
            return redirect(url_for("index"))

        flash("Parola hatalı.")

    content = """
    <form method="post">
        <label>Parola</label>
        <input type="password" name="password" required>
        <button type="submit">Giriş Yap</button>
    </form>
    """

    return render_template_string(PAGE, content=content)


@app.route("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
@login_required
def index():

    if request.method == "POST":

        if not secrets.compare_digest(
            request.form.get("csrf", ""),
            session.get("csrf", "")
        ):
            flash("Güvenlik doğrulaması başarısız.")
            return redirect(url_for("index"))

        printer = request.form.get("printer", "")
        copies = request.form.get("copies", "1")

        if printer not in PRINTERS:
            flash("Geçersiz yazıcı.")
            return redirect(url_for("index"))

        try:
            copies = int(copies)
        except ValueError:
            copies = 0

        if copies < 1 or copies > 20:
            flash("Kopya sayısı 1-20 arasında olmalı.")
            return redirect(url_for("index"))

        uploaded = request.files.get("pdf")

        if not uploaded or not uploaded.filename:
            flash("PDF dosyası seçilmedi.")
            return redirect(url_for("index"))

        filename = os.path.basename(uploaded.filename)

        if not filename.lower().endswith(".pdf"):
            flash("Yalnızca PDF dosyaları kabul edilir.")
            return redirect(url_for("index"))

        temp_path = None

        try:
            with tempfile.NamedTemporaryFile(
                suffix=".pdf", delete=False
            ) as temp:
                temp_path = temp.name
                uploaded.save(temp_path)

            with open(temp_path, "rb") as f:
                if not f.read(5).startswith(b"%PDF-"):
                    flash("Geçerli bir PDF dosyası değil.")
                    return redirect(url_for("index"))

            result = subprocess.run(
                [
                    "lp",
                    "-h", cups_server(),
                    "-d", printer,
                    "-n", str(copies),
                    temp_path
                ],
                capture_output=True,
                text=True,
                timeout=60
            )

            if result.returncode != 0:
                flash("Yazdırma hatası: " + result.stderr[:250])
            else:
                save_history({
                    "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
                    "file": filename,
                    "printer": printer,
                    "copies": copies,
                    "result": result.stdout.strip()
                })
                flash("Yazdırma işi CUPS'a gönderildi.")

        except Exception as e:
            flash("Hata: " + str(e)[:200])

        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

        return redirect(url_for("index"))

    history = load_history()

    history_html = "".join(
        f"<div>{h['date']} · {h['file']} · "
        f"{h['printer']} · {h['copies']} kopya</div>"
        for h in history[:10]
    )

    if not history_html:
        history_html = "<p>Henüz yazdırma işlemi yok.</p>"

    content = """
    <form method="post" enctype="multipart/form-data">
        <input type="hidden" name="csrf" value="{{ csrf }}">

        <label>PDF Dosyası</label>
        <input type="file" name="pdf" accept=".pdf,application/pdf" required>

        <label>Yazıcı</label>
        <select name="printer">
            <option value="Etiket">Etiket</option>
            <option value="Fatura">Fatura</option>
        </select>

        <label>Kopya Sayısı</label>
        <input type="number" name="copies" value="1" min="1" max="20">

        <button type="submit">Yazdır</button>
    </form>

    <div class="history">
        <h3>Son Yazdırma İşlemleri</h3>
        {{ history_html|safe }}
    </div>

    <p><a href="/logout">Oturumu Kapat</a></p>
    """

    return render_template_string(
        PAGE,
        content=render_template_string(
            content,
            csrf=session["csrf"],
            history_html=history_html
        )
    )


@app.errorhandler(413)
def too_large(error):
    flash("Dosya boyutu izin verilen sınırı aşıyor.")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
