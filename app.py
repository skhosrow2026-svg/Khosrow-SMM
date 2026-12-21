import os, sqlite3, requests
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "change-this-secret-before-launch")
DB = os.environ.get("DATABASE_PATH", "khosrow_smm.db")
API_URL = "https://my.smmgen.com/api/v2"

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider_order_id TEXT, service_id TEXT, service_name TEXT,
            link TEXT, quantity INTEGER, charge TEXT, status TEXT DEFAULT 'در انتظار',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP, user_label TEXT DEFAULT 'مدیر'
        )""")

def provider(action, **params):
    key = os.environ.get("SMMGEN_API_KEY")
    if not key:
        raise RuntimeError("کلید API در بخش Secrets تنظیم نشده است.")
    data = {"key": key, "action": action, **params}
    r = requests.post(API_URL, data=data, timeout=35)
    r.raise_for_status()
    result = r.json()
    if isinstance(result, dict) and result.get("error"):
        raise RuntimeError(str(result["error"]))
    return result

def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped

@app.route("/")
def index():
    if not session.get("admin"):
        return redirect(url_for("login"))
    with db() as con:
        orders = con.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 30").fetchall()
        total = con.execute("SELECT COUNT(*) n FROM orders").fetchone()["n"]
    return render_template("dashboard.html", orders=orders, total=total)

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        password = os.environ.get("ADMIN_PASSWORD", "")
        if password and request.form.get("password") == password:
            session["admin"] = True
            return redirect(url_for("index"))
        flash("رمز عبور درست نیست یا ADMIN_PASSWORD تنظیم نشده است.")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/api/services")
@admin_required
def services():
    try:
        return jsonify(provider("services"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502

@app.route("/api/balance")
@admin_required
def balance():
    try:
        return jsonify(provider("balance"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502

@app.route("/order", methods=["POST"])
@admin_required
def add_order():
    service = request.form.get("service","").strip()
    link = request.form.get("link","").strip()
    try:
        quantity = int(request.form.get("quantity","0"))
        if not service or not link.startswith(("https://","http://")) or quantity < 1:
            raise ValueError("شناسه خدمت، لینک معتبر و تعداد بیشتر از صفر لازم است.")
        result = provider("add", service=service, link=link, quantity=quantity)
        provider_id = result.get("order") if isinstance(result, dict) else None
        if not provider_id:
            raise RuntimeError("پاسخ تأمین‌کننده شناسه سفارش نداشت.")
        with db() as con:
            con.execute("INSERT INTO orders(provider_order_id,service_id,service_name,link,quantity,status) VALUES(?,?,?,?,?,?)",
                        (str(provider_id), service, "خدمت SMMGen", link, quantity, "ثبت‌شده"))
        flash(f"سفارش به تأمین‌کننده ارسال شد. شماره سفارش: {provider_id}")
    except Exception as e:
        flash(f"سفارش ثبت نشد: {e}")
    return redirect(url_for("index"))

@app.route("/order/<int:oid>/refresh", methods=["POST"])
@admin_required
def refresh_order(oid):
    with db() as con:
        row = con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if not row: return ("Not found",404)
        try:
            data = provider("status", order=row["provider_order_id"])
            status = str(data.get("status","نامشخص"))
            con.execute("UPDATE orders SET status=?, charge=? WHERE id=?",
                        (status, str(data.get("charge","")), oid))
            flash(f"وضعیت سفارش تازه شد: {status}")
        except Exception as e: flash(f"خطا در بررسی وضعیت: {e}")
    return redirect(url_for("index"))

@app.route("/order/<int:oid>/refill", methods=["POST"])
@admin_required
def refill_order(oid):
    with db() as con:
        row = con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    try:
        result = provider("refill", order=row["provider_order_id"])
        flash(f"درخواست ریفیل ارسال شد: {result}")
    except Exception as e: flash(f"ریفیل انجام نشد: {e}")
    return redirect(url_for("index"))

@app.route("/order/<int:oid>/cancel", methods=["POST"])
@admin_required
def cancel_order(oid):
    with db() as con:
        row = con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    try:
        result = provider("cancel", orders=row["provider_order_id"])
        flash(f"درخواست لغو ارسال شد: {result}")
    except Exception as e: flash(f"لغو انجام نشد: {e}")
    return redirect(url_for("index"))

init_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
