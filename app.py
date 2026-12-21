import os
import secrets
import requests
from functools import wraps
from supabase import create_client
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "change-this-secret-before-launch")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

API_URL = "https://my.smmgen.com/api/v2"

# Server-side admin/database client. Never expose this key to the browser.
supabase = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SECRET_KEY"]
)


def auth_client():
    """Create a separate public-key client for an individual auth request."""
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_ANON_KEY")
    if not url or not key:
        raise RuntimeError("تنظیمات ورود مشتری در سرور کامل نیست.")
    return create_client(url, key)


def value_of(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


def valid_csrf():
    sent = request.form.get("_csrf_token", "")
    saved = session.get("_csrf_token", "")
    return bool(sent and saved and secrets.compare_digest(sent, saved))


def provider(action, **params):
    key = os.environ.get("SMMGEN_API_KEY")
    if not key:
        raise RuntimeError("کلید API تنظیم نشده است.")
    data = {"key": key, "action": action, **params}
    response = requests.post(API_URL, json=data, timeout=35)
    response.raise_for_status()
    result = response.json()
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


def customer_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        customer_id = session.get("customer_id")
        if not customer_id:
            return redirect(url_for("customer_login"))

        # Confirm that the account still exists and is a customer.
        try:
            result = (
                supabase.table("profiles")
                .select("id,full_name,role")
                .eq("id", customer_id)
                .limit(1)
                .execute()
            )
            profile = result.data[0] if result.data else None
            if not profile or profile.get("role") != "customer":
                session.pop("customer_id", None)
                session.pop("customer_email", None)
                return redirect(url_for("customer_login"))
            request.customer_profile = profile
        except Exception:
            return ("در حال حاضر بررسی حساب ممکن نیست. دوباره تلاش کنید.", 503)

        return fn(*args, **kwargs)
    return wrapped


@app.route("/")
def index():
    if not session.get("admin"):
        return redirect(url_for("login"))
    try:
        result = (
            supabase.table("orders")
            .select("*")
            .order("id", desc=True)
            .execute()
        )
        orders = result.data or []
        total = len(orders)
        return render_template("dashboard.html", orders=orders[:30], total=total)
    except Exception as e:
        flash(f"خطا در دریافت سفارش‌ها: {e}")
        return render_template("dashboard.html", orders=[], total=0)


@app.route("/login", methods=["GET", "POST"])
def login():
    # Existing administrator login is kept separate from customer login.
    if request.method == "POST":
        password = os.environ.get("ADMIN_PASSWORD", "")
        if password and request.form.get("password") == password:
            session.clear()
            session["admin"] = True
            return redirect(url_for("index"))
        flash("رمز عبور درست نیست یا تنظیم نشده است.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/customer")
@customer_required
def customer_home():
    return render_template(
        "customer.html",
        page="home",
        email=session.get("customer_email", ""),
        profile=request.customer_profile,
    )


@app.route("/customer/register", methods=["GET", "POST"])
def customer_register():
    if request.method == "POST":
        if not valid_csrf():
            return ("درخواست نامعتبر است. صفحه را تازه‌سازی کنید.", 400)

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not full_name or len(full_name) > 100:
            flash("نام را درست وارد کنید.")
        elif not email or len(email) > 254 or "@" not in email:
            flash("ایمیل معتبر وارد کنید.")
        elif len(password) < 8:
            flash("رمز عبور باید حداقل ۸ حرف داشته باشد.")
        else:
            try:
                result = auth_client().auth.sign_up({
                    "email": email,
                    "password": password,
                    "options": {"data": {"full_name": full_name}}
                })
                user = value_of(result, "user")
                auth_session = value_of(result, "session")

                if not user:
                    raise RuntimeError("ثبت‌نام تکمیل نشد. دوباره تلاش کنید.")

                user_id = value_of(user, "id")
                if user_id:
                    # Service key is used only on the server to create the profile.
                    supabase.table("profiles").upsert(
                        {"id": user_id, "full_name": full_name, "role": "customer"},
                        on_conflict="id"
                    ).execute()

                if auth_session:
                    session.clear()
                    session["customer_id"] = user_id
                    session["customer_email"] = email
                    return redirect(url_for("customer_home"))

                flash("ثبت‌نام انجام شد. ایمیل خود را تأیید کنید، سپس وارد حساب شوید.")
                return redirect(url_for("customer_login"))

            except Exception:
                # Avoid displaying provider internals or sensitive details.
                flash("ثبت‌نام انجام نشد. ایمیل را بررسی کنید یا بعداً دوباره تلاش کنید.")

    return render_template("customer.html", page="register")


@app.route("/customer/login", methods=["GET", "POST"])
def customer_login():
    if request.method == "POST":
        if not valid_csrf():
            return ("درخواست نامعتبر است. صفحه را تازه‌سازی کنید.", 400)

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        try:
            result = auth_client().auth.sign_in_with_password({
                "email": email,
                "password": password
            })
            user = value_of(result, "user")
            if not user:
                raise RuntimeError("ورود انجام نشد.")

            user_id = value_of(user, "id")
            profile_result = (
                supabase.table("profiles")
                .select("id,full_name,role")
                .eq("id", user_id)
                .limit(1)
                .execute()
            )
            profile = profile_result.data[0] if profile_result.data else None

            if not profile:
                supabase.table("profiles").upsert(
                    {"id": user_id, "role": "customer"},
                    on_conflict="id"
                ).execute()
                profile = {"id": user_id, "role": "customer"}

            if profile.get("role") != "customer":
                raise RuntimeError("این حساب مشتری نیست.")

            session.clear()
            session["customer_id"] = user_id
            session["customer_email"] = email
            return redirect(url_for("customer_home"))

        except Exception:
            flash("ایمیل یا رمز عبور درست نیست؛ یا ایمیل هنوز تأیید نشده است.")

    return render_template("customer.html", page="login")


@app.route("/customer/logout", methods=["POST"])
@customer_required
def customer_logout():
    if not valid_csrf():
        return ("درخواست نامعتبر است.", 400)
    session.pop("customer_id", None)
    session.pop("customer_email", None)
    session.pop("_csrf_token", None)
    return redirect(url_for("customer_login"))


@app.route("/api/services")
@admin_required
def services():
    try:
        result = provider("services")
        if not isinstance(result, list):
            raise RuntimeError("ساختار خدمات معتبر نیست.")
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/database-services")
@admin_required
def database_services():
    try:
        all_services = []
        start = 0
        batch_size = 1000
        while True:
            result = (
                supabase.table("services")
                .select("*")
                .order("id")
                .range(start, start + batch_size - 1)
                .execute()
            )
            batch = result.data or []
            all_services.extend(batch)
            if len(batch) < batch_size:
                break
            start += batch_size
        return jsonify({"success": True, "total": len(all_services), "services": all_services})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/balance")
@admin_required
def balance():
    try:
        return jsonify(provider("balance"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/import-services", methods=["POST"])
@admin_required
def import_services():
    try:
        result = provider("services")
        if not isinstance(result, list):
            raise RuntimeError("ساختار فهرست خدمات معتبر نیست.")
        rows = []
        for item in result:
            rows.append({
                "name": str(item.get("name", "خدمت بدون نام")),
                "category": str(item.get("category", "عمومی")),
                "provider_service_id": str(item["service"]),
                "price_per_1000": float(item["rate"]),
                "min_quantity": int(item["min"]),
                "max_quantity": int(item["max"]),
                "is_active": True
            })
        batch_size = 200
        for i in range(0, len(rows), batch_size):
            supabase.table("services").upsert(
                rows[i:i + batch_size],
                on_conflict="provider_service_id"
            ).execute()
        return jsonify({"success": True, "total": len(rows), "message": "خدمات با موفقیت ذخیره شدند."})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/order", methods=["POST"])
@admin_required
def add_order():
    service = request.form.get("service", "").strip()
    link = request.form.get("link", "").strip()
    try:
        quantity = int(request.form.get("quantity", "0"))
        if not service or not link.startswith(("https://", "http://")) or quantity < 1:
            raise ValueError("شناسه خدمت، لینک معتبر و تعداد بیشتر از صفر لازم است.")
        result = provider("add", service=service, link=link, quantity=quantity)
        provider_id = result.get("order") if isinstance(result, dict) else None
        if not provider_id:
            raise RuntimeError("پاسخ تأمین‌کننده شناسه سفارش نداشت.")
        supabase.table("orders").insert({
            "provider_order_id": str(provider_id),
            "provider_service_id": service,
            "service_name": "خدمت SMMGen",
            "link": link,
            "quantity": quantity,
            "status": "ثبت‌شده",
            "user_label": "مدیر"
        }).execute()
        flash(f"سفارش ثبت شد. شماره سفارش: {provider_id}")
    except Exception as e:
        flash(f"سفارش ثبت نشد: {e}")
    return redirect(url_for("index"))


def get_order(oid):
    result = (
        supabase.table("orders")
        .select("*")
        .eq("id", oid)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


@app.route("/order/<int:oid>/refresh", methods=["POST"])
@admin_required
def refresh_order(oid):
    try:
        row = get_order(oid)
        if not row:
            return ("سفارش پیدا نشد", 404)
        data = provider("status", order=row["provider_order_id"])
        status = str(data.get("status", "نامشخص"))
        charge = data.get("charge", 0)
        supabase.table("orders").update({"status": status, "charge": charge}).eq("id", oid).execute()
        flash(f"وضعیت سفارش تازه شد: {status}")
    except Exception as e:
        flash(f"خطا در بررسی وضعیت: {e}")
    return redirect(url_for("index"))


@app.route("/order/<int:oid>/refill", methods=["POST"])
@admin_required
def refill_order(oid):
    try:
        row = get_order(oid)
        if not row:
            return ("سفارش پیدا نشد", 404)
        result = provider("refill", order=row["provider_order_id"])
        flash(f"درخواست ریفیل ارسال شد: {result}")
    except Exception as e:
        flash(f"ریفیل انجام نشد: {e}")
    return redirect(url_for("index"))


@app.route("/order/<int:oid>/cancel", methods=["POST"])
@admin_required
def cancel_order(oid):
    try:
        row = get_order(oid)
        if not row:
            return ("سفارش پیدا نشد", 404)
        result = provider("cancel", orders=row["provider_order_id"])
        flash(f"درخواست لغو ارسال شد: {result}")
    except Exception as e:
        flash(f"لغو انجام نشد: {e}")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
