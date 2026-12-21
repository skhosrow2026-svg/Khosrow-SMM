
import os
import requests
from functools import wraps
from supabase import create_client
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "change-this-secret-before-launch")

API_URL = "https://my.smmgen.com/api/v2"

supabase = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SECRET_KEY"]
)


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

        return render_template(
            "dashboard.html",
            orders=orders[:30],
            total=total
        )
    except Exception as e:
        flash(f"خطا در دریافت سفارش‌ها: {e}")
        return render_template("dashboard.html", orders=[], total=0)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        password = os.environ.get("ADMIN_PASSWORD", "")

        if password and request.form.get("password") == password:
            session["admin"] = True
            return redirect(url_for("index"))

        flash("رمز عبور درست نیست یا تنظیم نشده است.")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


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

        return jsonify({
            "success": True,
            "total": len(all_services),
            "services": all_services
        })

    except Exception as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 500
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
            batch = rows[i:i + batch_size]

            supabase.table("services").upsert(
                batch,
                on_conflict="provider_service_id"
            ).execute()

        return jsonify({
            "success": True,
            "total": len(rows),
            "message": "خدمات با موفقیت ذخیره شدند."
        })

    except Exception as e:
        return jsonify({
            "success": False,
            "error": str(e)
        }), 500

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

        supabase.table("orders").update({
            "status": status,
            "charge": charge
        }).eq("id", oid).execute()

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
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
    
