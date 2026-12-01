import hmac
import io
import os
import re
import uuid
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFError, CSRFProtect
from PIL import Image, UnidentifiedImageError
from supabase import Client, create_client
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from config import Config

app = Flask(__name__)
app.config.from_object(Config)

csrf = CSRFProtect(app)
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_REGEX = re.compile(r"^[0-9+\-()\s]{7,20}$")
FALLBACK_IMAGE_PATH = "/static/images/fallback-product.jpg"

_supabase_client: Client | None = None


def is_supabase_configured() -> bool:
    """Return True when valid Supabase URL and service role key are set."""
    url = app.config.get("SUPABASE_URL", "")
    key = app.config.get("SUPABASE_SERVICE_ROLE_KEY", "") or app.config.get("SUPABASE_KEY", "")
    if not url or not key:
        return False
    if "your-project-ref" in url or "your-supabase" in key:
        return False
    return url.startswith("https://")


def get_supabase() -> Client:
    """Return a cached Supabase client configured with backend credentials."""
    global _supabase_client
    if _supabase_client is not None:
        return _supabase_client

    if not is_supabase_configured():
        raise RuntimeError(
            "Supabase is not configured. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env."
        )

    url = app.config["SUPABASE_URL"]
    key = app.config["SUPABASE_SERVICE_ROLE_KEY"] or app.config["SUPABASE_KEY"]
    _supabase_client = create_client(url, key)
    return _supabase_client


def is_ajax_request() -> bool:
    """Detect whether the current request expects a JSON response."""
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.is_json
        or "application/json" in request.headers.get("Accept", "")
    )


def safe_redirect_target(target: str | None, fallback_endpoint: str = "index") -> str:
    """Prevent open-redirect attacks by allowing only local relative paths."""
    if not target:
        return url_for(fallback_endpoint)
    parsed = urlparse(target)
    if not parsed.netloc and not parsed.scheme and target.startswith("/"):
        return target
    return url_for(fallback_endpoint)


def allowed_file(filename: str) -> bool:
    """Check file extension against allowed image types."""
    return "." in filename and filename.rsplit(".", 1)[1].lower() in app.config["ALLOWED_EXTENSIONS"]


def upload_product_image(file_storage) -> str:
    """
    Validate an uploaded image using Pillow and upload it to Supabase Storage.
    Returns the public URL of the stored image.
    """
    if not file_storage or not file_storage.filename:
        raise ValueError("No image file was provided.")

    filename = secure_filename(file_storage.filename)
    if not allowed_file(filename):
        raise ValueError("Invalid image format. Allowed formats: JPG, JPEG, PNG, WEBP.")

    raw_bytes = file_storage.read()
    if not raw_bytes:
        raise ValueError("Uploaded image file is empty.")
    if len(raw_bytes) > app.config["MAX_CONTENT_LENGTH"]:
        raise ValueError("Image size must not exceed 5 MB.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("The uploaded file is not a valid image.") from exc

    mime_map = {
        "JPEG": ("jpg", "image/jpeg"),
        "PNG": ("png", "image/png"),
        "WEBP": ("webp", "image/webp"),
    }
    if fmt not in mime_map:
        raise ValueError("Unsupported image encoding. Use JPG, PNG, or WEBP.")

    ext, content_type = mime_map[fmt]
    storage_path = f"products/{uuid.uuid4().hex}.{ext}"

    sb = get_supabase()
    bucket = app.config["SUPABASE_BUCKET"]
    sb.storage.from_(bucket).upload(
        path=storage_path,
        file=raw_bytes,
        file_options={"content-type": content_type, "upsert": "false"},
    )
    public_url = sb.storage.from_(bucket).get_public_url(storage_path)
    if isinstance(public_url, dict):
        public_url = public_url.get("publicUrl") or public_url.get("public_url") or ""
    if not public_url:
        raise RuntimeError("Failed to retrieve public URL from Supabase Storage.")
    return public_url


def delete_storage_image_if_managed(image_url: str) -> None:
    """Delete an image from Supabase Storage if it belongs to our product-images bucket."""
    if not image_url:
        return
    bucket = app.config["SUPABASE_BUCKET"]
    marker = f"/storage/v1/object/public/{bucket}/"
    if marker not in image_url:
        return
    try:
        storage_path = image_url.split(marker, 1)[1].split("?", 1)[0]
        if storage_path:
            get_supabase().storage.from_(bucket).remove([storage_path])
    except Exception:
        # Non-fatal cleanup failure should not block product update/deletion
        pass


def validate_external_image_url(url: str) -> str:
    """Validate a direct HTTPS product image URL."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Please upload a product image or provide a valid HTTPS image URL.")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Image URL must be a valid HTTPS link.")
    return cleaned


def parse_price(raw_value: str) -> float:
    """Validate and normalize product price to 2 decimal places."""
    try:
        dec = Decimal(str(raw_value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Please enter a valid numeric price.") from exc
    if dec <= Decimal("0") or dec > Decimal("999999.99"):
        raise ValueError("Price must be greater than $0.00 and below $1,000,000.")
    return float(dec.quantize(Decimal("0.01")))


def parse_stock(raw_value: str) -> int:
    """Validate non-negative integer inventory stock."""
    try:
        stock = int(str(raw_value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Stock must be a valid whole number.") from exc
    if stock < 0 or stock > 1000000:
        raise ValueError("Stock must be between 0 and 1,000,000.")
    return stock


# ---------------------------------------------------------------------------
# Authentication & Role Decorators
# ---------------------------------------------------------------------------
def login_required(view_func):
    """Require an authenticated user session."""

    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            if is_ajax_request():
                return jsonify({"ok": False, "error": "Authentication required."}), 401
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


def role_required(required_role: str):
    """Require a specific user role ('buyer' or 'seller')."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                if is_ajax_request():
                    return jsonify({"ok": False, "error": "Authentication required."}), 401
                flash("Please sign in to continue.", "warning")
                return redirect(url_for("login", next=request.path))

            if session.get("role") != required_role:
                if is_ajax_request():
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "error": f"This action requires a {required_role} account.",
                            }
                        ),
                        403,
                    )
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


# ---------------------------------------------------------------------------
# Data Access Helpers
# ---------------------------------------------------------------------------
def fetch_categories(sb: Client) -> list[dict]:
    """Fetch all categories sorted alphabetically."""
    res = sb.table("categories").select("id, category_name, created_at").order("category_name").execute()
    return res.data or []


def attach_category_names(products: list[dict], categories: list[dict]) -> list[dict]:
    """Normalize joined or unjoined category labels on product dictionaries."""
    cat_map = {c["id"]: c["category_name"] for c in categories}
    for prod in products:
        joined = prod.get("categories")
        if isinstance(joined, dict) and joined.get("category_name"):
            prod["category_name"] = joined["category_name"]
        else:
            prod["category_name"] = cat_map.get(prod.get("category_id"), "Uncategorized")
        prod["price"] = float(prod.get("price", 0))
        prod["stock"] = int(prod.get("stock", 0))
    return products


def get_or_create_cart(sb: Client, user_id: str) -> dict:
    """Return the buyer's persistent cart row, creating one if absent."""
    res = sb.table("carts").select("id, user_id").eq("user_id", user_id).limit(1).execute()
    if res.data:
        return res.data[0]
    created = sb.table("carts").insert({"user_id": user_id}).execute()
    if not created.data:
        raise RuntimeError("Could not initialize shopping cart.")
    return created.data[0]


def get_buyer_cart_summary(sb: Client, user_id: str) -> dict:
    """Fetch cart line items and compute subtotals and grand total strictly on the backend."""
    cart_res = sb.table("carts").select("id").eq("user_id", user_id).limit(1).execute()
    if not cart_res.data:
        return {"cart_id": None, "items": [], "item_count": 0, "grand_total": 0.0}

    cart_id = cart_res.data[0]["id"]
    items_res = (
        sb.table("cart_items")
        .select(
            "id, product_id, quantity, created_at, "
            "products(id, product_name, price, stock, image_url, category_id, categories(category_name))"
        )
        .eq("cart_id", cart_id)
        .order("created_at", desc=True)
        .execute()
    )

    items = []
    total_qty = 0
    grand_total = Decimal("0.00")

    for row in items_res.data or []:
        product = row.get("products")
        if not product:
            continue
        unit_price = Decimal(str(product["price"])).quantize(Decimal("0.01"))
        qty = int(row["quantity"])
        stock = int(product["stock"])
        line_subtotal = (unit_price * qty).quantize(Decimal("0.01"))
        total_qty += qty
        grand_total += line_subtotal

        cat_obj = product.get("categories") or {}
        items.append(
            {
                "cart_item_id": row["id"],
                "product_id": product["id"],
                "product_name": product["product_name"],
                "category_name": cat_obj.get("category_name", "General"),
                "image_url": product["image_url"],
                "unit_price": float(unit_price),
                "quantity": qty,
                "stock": stock,
                "subtotal": float(line_subtotal),
                "exceeds_stock": qty > stock,
            }
        )

    return {
        "cart_id": cart_id,
        "items": items,
        "item_count": total_qty,
        "grand_total": float(grand_total.quantize(Decimal("0.01"))),
    }


@app.context_processor
def inject_global_context():
    """Expose authenticated user info, cart badge count, and config status to all templates."""
    cart_count = 0
    if session.get("user_id") and session.get("role") == "buyer" and is_supabase_configured():
        try:
            sb = get_supabase()
            cart_res = sb.table("carts").select("id").eq("user_id", session["user_id"]).limit(1).execute()
            if cart_res.data:
                items_res = (
                    sb.table("cart_items")
                    .select("quantity")
                    .eq("cart_id", cart_res.data[0]["id"])
                    .execute()
                )
                cart_count = sum(int(i["quantity"]) for i in (items_res.data or []))
        except Exception:
            cart_count = 0

    return {
        "current_user": {
            "id": session.get("user_id"),
            "full_name": session.get("full_name"),
            "email": session.get("email"),
            "phone": session.get("phone"),
            "role": session.get("role"),
        }
        if session.get("user_id")
        else None,
        "cart_count": cart_count,
        "supabase_ready": is_supabase_configured(),
        "fallback_image": FALLBACK_IMAGE_PATH,
    }


# ---------------------------------------------------------------------------
# Public Storefront Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    """Landing page showcasing hero banner, categories, featured, and latest products."""
    featured_products = []
    latest_products = []
    categories = []
    category_counts = {}

    if is_supabase_configured():
        try:
            sb = get_supabase()
            categories = fetch_categories(sb)
            all_res = (
                sb.table("products")
                .select("id, product_name, description, price, stock, image_url, category_id, created_at, categories(category_name)")
                .order("created_at", desc=True)
                .execute()
            )
            all_products = attach_category_names(all_res.data or [], categories)

            for prod in all_products:
                cid = prod.get("category_id")
                category_counts[cid] = category_counts.get(cid, 0) + 1

            latest_products = all_products[:8]
            in_stock = [p for p in all_products if p["stock"] > 0]
            featured_products = sorted(in_stock, key=lambda p: p["price"], reverse=True)[:4]
            if not featured_products:
                featured_products = all_products[:4]
        except Exception as exc:
            flash(f"Database notice: {exc}", "warning")
    else:
        flash(
            "Supabase credentials are not configured yet. Add your project keys to .env to load live products.",
            "warning",
        )

    return render_template(
        "index.html",
        featured_products=featured_products,
        latest_products=latest_products,
        categories=categories,
        category_counts=category_counts,
    )


@app.route("/about")
def about():
    """About Us page."""
    return render_template("about.html")


@app.route("/contact", methods=["GET", "POST"])
def contact():
    """Contact Us page with Supabase persistence."""
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()

        errors = []
        if len(name) < 2 or len(name) > 120:
            errors.append("Please enter your full name (2-120 characters).")
        if not EMAIL_REGEX.match(email):
            errors.append("Please enter a valid email address.")
        if len(subject) < 3 or len(subject) > 200:
            errors.append("Please enter a subject (3-200 characters).")
        if len(message) < 10 or len(message) > 3000:
            errors.append("Please enter a message of at least 10 characters.")

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template(
                "contact.html",
                form_data={"name": name, "email": email, "subject": subject, "message": message},
            )

        try:
            sb = get_supabase()
            sb.table("contact_messages").insert(
                {
                    "name": name,
                    "email": email,
                    "subject": subject,
                    "message": message,
                }
            ).execute()
            flash("Thank you for reaching out! Your message has been received.", "success")
            return redirect(url_for("contact"))
        except Exception as exc:
            flash(f"Unable to send message right now: {exc}", "danger")
            return render_template(
                "contact.html",
                form_data={"name": name, "email": email, "subject": subject, "message": message},
            )

    return render_template("contact.html", form_data={})


@app.route("/products")
def products():
    """All Products catalog with search, category filter, and price/recency sorting."""
    search_query = request.args.get("q", "").strip()
    selected_category = request.args.get("category", "").strip()
    sort_by = request.args.get("sort", "newest").strip()

    categories = []
    product_list = []

    if is_supabase_configured():
        try:
            sb = get_supabase()
            categories = fetch_categories(sb)

            query = sb.table("products").select(
                "id, seller_id, category_id, product_name, description, price, stock, image_url, created_at, categories(category_name)"
            )

            if selected_category.isdigit():
                query = query.eq("category_id", int(selected_category))

            if search_query:
                safe_q = search_query.replace("%", "").replace(",", " ").strip()
                if safe_q:
                    query = query.or_(
                        f"product_name.ilike.%{safe_q}%,description.ilike.%{safe_q}%"
                    )

            if sort_by == "price_asc":
                query = query.order("price", desc=False)
            elif sort_by == "price_desc":
                query = query.order("price", desc=True)
            else:
                query = query.order("created_at", desc=True)

            res = query.execute()
            product_list = attach_category_names(res.data or [], categories)
        except Exception as exc:
            flash(f"Could not load products: {exc}", "danger")

    return render_template(
        "products.html",
        products=product_list,
        categories=categories,
        search_query=search_query,
        selected_category=selected_category,
        sort_by=sort_by,
    )


@app.route("/product/<int:product_id>")
def product_details(product_id: int):
    """Single product details view with stock status and related products."""
    if not is_supabase_configured():
        abort(404)

    sb = get_supabase()
    categories = fetch_categories(sb)
    res = (
        sb.table("products")
        .select(
            "id, seller_id, category_id, product_name, description, price, stock, image_url, created_at, "
            "categories(category_name)"
        )
        .eq("id", product_id)
        .limit(1)
        .execute()
    )

    if not res.data:
        abort(404)

    product = attach_category_names(res.data, categories)[0]
    product["seller_name"] = "NovaMart Official Store"
    try:
        seller_res = (
            sb.table("profiles")
            .select("full_name")
            .eq("id", product["seller_id"])
            .limit(1)
            .execute()
        )
        if seller_res.data and seller_res.data[0].get("full_name"):
            product["seller_name"] = seller_res.data[0]["full_name"]
    except Exception:
        # Anon RLS intentionally protects profiles; keep safe fallback label
        pass

    rel_res = (
        sb.table("products")
        .select("id, product_name, description, price, stock, image_url, category_id, categories(category_name)")
        .eq("category_id", product["category_id"])
        .neq("id", product_id)
        .order("created_at", desc=True)
        .limit(4)
        .execute()
    )
    related_products = attach_category_names(rel_res.data or [], categories)

    return render_template(
        "product_details.html",
        product=product,
        related_products=related_products,
    )


# ---------------------------------------------------------------------------
# Authentication Routes
# ---------------------------------------------------------------------------
@app.route("/register", methods=["GET", "POST"])
def register():
    """
    Public registration creates Buyer accounts by default.
    Seller creation requires the server-side SELLER_SETUP_SECRET.
    """
    if "user_id" in session:
        return redirect(url_for("seller_dashboard" if session.get("role") == "seller" else "buyer_dashboard"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        requested_role = request.form.get("role", "buyer").strip().lower()
        seller_secret = request.form.get("seller_secret", "").strip()

        form_data = {
            "full_name": full_name,
            "email": email,
            "phone": phone,
            "role": requested_role if requested_role in {"buyer", "seller"} else "buyer",
        }

        errors = []
        if len(full_name) < 2 or len(full_name) > 120:
            errors.append("Full name must be between 2 and 120 characters.")
        if not EMAIL_REGEX.match(email):
            errors.append("Please enter a valid email address.")
        if not PHONE_REGEX.match(phone):
            errors.append("Please enter a valid phone number (7-20 digits/symbols).")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters long.")
        if password != confirm_password:
            errors.append("Passwords do not match.")

        # Security check: Prevent arbitrary visitor Seller account registration
        final_role = "buyer"
        if requested_role == "seller":
            expected_secret = app.config.get("SELLER_SETUP_SECRET", "")
            if not expected_secret or not hmac.compare_digest(seller_secret, expected_secret):
                errors.append(
                    "Invalid Seller Authorization Secret. Public registration is restricted to Buyer accounts."
                )
            else:
                final_role = "seller"
        elif requested_role != "buyer":
            errors.append("Invalid account role selected.")

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template("register.html", form_data=form_data)

        try:
            sb = get_supabase()
            existing = sb.table("profiles").select("id").eq("email", email).limit(1).execute()
            if existing.data:
                flash("An account with this email address already exists.", "danger")
                return render_template("register.html", form_data=form_data)

            password_hash = generate_password_hash(password, method="pbkdf2:sha256")
            inserted = (
                sb.table("profiles")
                .insert(
                    {
                        "full_name": full_name,
                        "email": email,
                        "phone": phone,
                        "password_hash": password_hash,
                        "role": final_role,
                    }
                )
                .execute()
            )
            if not inserted.data:
                raise RuntimeError("Registration could not be completed.")

            if final_role == "buyer":
                sb.table("carts").insert({"user_id": inserted.data[0]["id"]}).execute()

            flash(
                f"Your {final_role.title()} account has been created successfully. Please sign in.",
                "success",
            )
            return redirect(url_for("login"))
        except Exception as exc:
            flash(f"Registration failed: {exc}", "danger")
            return render_template("register.html", form_data=form_data)

    return render_template("register.html", form_data={"role": "buyer"})


@app.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate user and redirect based on role (Seller vs Buyer)."""
    if "user_id" in session:
        return redirect(url_for("seller_dashboard" if session.get("role") == "seller" else "buyer_dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "").strip()

        if not EMAIL_REGEX.match(email) or not password:
            flash("Please provide both a valid email and password.", "danger")
            return render_template("login.html", email=email, next_url=next_url)

        try:
            sb = get_supabase()
            res = (
                sb.table("profiles")
                .select("id, full_name, email, phone, password_hash, role")
                .eq("email", email)
                .limit(1)
                .execute()
            )
            user = res.data[0] if res.data else None

            if not user or not check_password_hash(user["password_hash"], password):
                flash("Invalid email or password.", "danger")
                return render_template("login.html", email=email, next_url=next_url)

            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["full_name"] = user["full_name"]
            session["email"] = user["email"]
            session["phone"] = user["phone"]
            session["role"] = user["role"]

            flash(f"Welcome back, {user['full_name']}!", "success")

            if next_url and next_url.startswith("/"):
                if user["role"] == "seller" and next_url.startswith("/seller"):
                    return redirect(safe_redirect_target(next_url, "seller_dashboard"))
                if user["role"] == "buyer" and (
                    next_url.startswith("/buyer") or next_url.startswith("/cart") or next_url.startswith("/product")
                ):
                    return redirect(safe_redirect_target(next_url, "buyer_dashboard"))

            if user["role"] == "seller":
                return redirect(url_for("seller_dashboard"))
            return redirect(url_for("buyer_dashboard"))
        except Exception as exc:
            flash(f"Sign in failed: {exc}", "danger")
            return render_template("login.html", email=email, next_url=next_url)

    return render_template("login.html", email="", next_url=request.args.get("next", ""))


@app.route("/logout", methods=["GET", "POST"])
def logout():
    """Clear session and redirect to landing page."""
    session.clear()
    flash("You have been signed out safely.", "info")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Seller (Admin) Dashboard & CRUD Routes
# ---------------------------------------------------------------------------
@app.route("/seller/dashboard")
@role_required("seller")
def seller_dashboard():
    """Seller analytics overview and recent products."""
    sb = get_supabase()
    categories = fetch_categories(sb)
    seller_id = session["user_id"]

    res = (
        sb.table("products")
        .select("id, product_name, price, stock, image_url, category_id, created_at, categories(category_name)")
        .eq("seller_id", seller_id)
        .order("created_at", desc=True)
        .execute()
    )
    my_products = attach_category_names(res.data or [], categories)

    total_products = len(my_products)
    available_products = sum(1 for p in my_products if p["stock"] > 0)
    out_of_stock = sum(1 for p in my_products if p["stock"] == 0)
    inventory_value = sum(p["price"] * p["stock"] for p in my_products)
    recent_products = my_products[:6]

    msg_res = (
        sb.table("contact_messages")
        .select("id, name, email, subject, message, created_at")
        .order("created_at", desc=True)
        .limit(5)
        .execute()
    )
    recent_messages = msg_res.data or []

    return render_template(
        "seller/dashboard.html",
        total_products=total_products,
        available_products=available_products,
        out_of_stock=out_of_stock,
        inventory_value=inventory_value,
        total_categories=len(categories),
        recent_products=recent_products,
        recent_messages=recent_messages,
    )


@app.route("/seller/products")
@role_required("seller")
def seller_products():
    """Seller product and category management table."""
    sb = get_supabase()
    categories = fetch_categories(sb)
    seller_id = session["user_id"]
    search_query = request.args.get("q", "").strip()
    selected_category = request.args.get("category", "").strip()

    query = (
        sb.table("products")
        .select("id, product_name, description, price, stock, image_url, category_id, created_at, categories(category_name)")
        .eq("seller_id", seller_id)
    )
    if selected_category.isdigit():
        query = query.eq("category_id", int(selected_category))
    if search_query:
        safe_q = search_query.replace("%", "").replace(",", " ").strip()
        if safe_q:
            query = query.ilike("product_name", f"%{safe_q}%")

    res = query.order("created_at", desc=True).execute()
    product_list = attach_category_names(res.data or [], categories)

    return render_template(
        "seller/products.html",
        products=product_list,
        categories=categories,
        search_query=search_query,
        selected_category=selected_category,
    )


@app.route("/seller/categories/add", methods=["POST"])
@role_required("seller")
def seller_add_category():
    """Create a new product category."""
    cat_name = request.form.get("category_name", "").strip()
    if len(cat_name) < 2 or len(cat_name) > 100:
        flash("Category name must be between 2 and 100 characters.", "danger")
        return redirect(url_for("seller_products"))

    try:
        sb = get_supabase()
        existing = sb.table("categories").select("id").ilike("category_name", cat_name).limit(1).execute()
        if existing.data:
            flash("That category already exists.", "warning")
        else:
            sb.table("categories").insert({"category_name": cat_name}).execute()
            flash(f"Category '{cat_name}' added.", "success")
    except Exception as exc:
        flash(f"Could not add category: {exc}", "danger")
    return redirect(url_for("seller_products"))


@app.route("/seller/categories/delete/<int:category_id>", methods=["POST"])
@role_required("seller")
def seller_delete_category(category_id: int):
    """Delete a category only if no products reference it."""
    try:
        sb = get_supabase()
        used = sb.table("products").select("id").eq("category_id", category_id).limit(1).execute()
        if used.data:
            flash("Cannot delete a category that still has products assigned to it.", "danger")
        else:
            sb.table("categories").delete().eq("id", category_id).execute()
            flash("Category deleted successfully.", "success")
    except Exception as exc:
        flash(f"Could not delete category: {exc}", "danger")
    return redirect(url_for("seller_products"))


@app.route("/seller/products/add", methods=["GET", "POST"])
@role_required("seller")
def seller_add_product():
    """Create a new product with Supabase Storage image upload."""
    sb = get_supabase()
    categories = fetch_categories(sb)

    if request.method == "POST":
        product_name = request.form.get("product_name", "").strip()
        description = request.form.get("description", "").strip()
        category_id_raw = request.form.get("category_id", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()
        image_file = request.files.get("image_file")
        image_url_input = request.form.get("image_url", "").strip()

        form_data = {
            "product_name": product_name,
            "description": description,
            "category_id": category_id_raw,
            "price": price_raw,
            "stock": stock_raw,
            "image_url": image_url_input,
        }

        try:
            if len(product_name) < 2 or len(product_name) > 180:
                raise ValueError("Product name must be between 2 and 180 characters.")
            if len(description) < 10:
                raise ValueError("Description must be at least 10 characters long.")
            if not category_id_raw.isdigit():
                raise ValueError("Please select a valid product category.")
            category_id = int(category_id_raw)
            if category_id not in {c["id"] for c in categories}:
                raise ValueError("Selected category does not exist.")

            price = parse_price(price_raw)
            stock = parse_stock(stock_raw)

            if image_file and image_file.filename:
                final_image_url = upload_product_image(image_file)
            else:
                final_image_url = validate_external_image_url(image_url_input)

            sb.table("products").insert(
                {
                    "seller_id": session["user_id"],
                    "category_id": category_id,
                    "product_name": product_name,
                    "description": description,
                    "price": price,
                    "stock": stock,
                    "image_url": final_image_url,
                }
            ).execute()

            flash(f"Product '{product_name}' added successfully.", "success")
            return redirect(url_for("seller_products"))
        except Exception as exc:
            flash(str(exc), "danger")
            return render_template("seller/add_product.html", categories=categories, form_data=form_data)

    return render_template("seller/add_product.html", categories=categories, form_data={})


@app.route("/seller/products/edit/<int:product_id>", methods=["GET", "POST"])
@role_required("seller")
def seller_edit_product(product_id: int):
    """Edit an existing product owned by the current seller."""
    sb = get_supabase()
    categories = fetch_categories(sb)

    res = sb.table("products").select("*").eq("id", product_id).limit(1).execute()
    if not res.data:
        abort(404)

    product = res.data[0]
    if product["seller_id"] != session["user_id"]:
        abort(403)

    if request.method == "POST":
        product_name = request.form.get("product_name", "").strip()
        description = request.form.get("description", "").strip()
        category_id_raw = request.form.get("category_id", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()
        image_file = request.files.get("image_file")
        image_url_input = request.form.get("image_url", "").strip()

        try:
            if len(product_name) < 2 or len(product_name) > 180:
                raise ValueError("Product name must be between 2 and 180 characters.")
            if len(description) < 10:
                raise ValueError("Description must be at least 10 characters long.")
            if not category_id_raw.isdigit():
                raise ValueError("Please select a valid category.")
            category_id = int(category_id_raw)
            if category_id not in {c["id"] for c in categories}:
                raise ValueError("Selected category does not exist.")

            price = parse_price(price_raw)
            stock = parse_stock(stock_raw)

            new_image_url = product["image_url"]
            if image_file and image_file.filename:
                new_image_url = upload_product_image(image_file)
                delete_storage_image_if_managed(product["image_url"])
            elif image_url_input and image_url_input != product["image_url"]:
                new_image_url = validate_external_image_url(image_url_input)
                delete_storage_image_if_managed(product["image_url"])

            (
                sb.table("products")
                .update(
                    {
                        "category_id": category_id,
                        "product_name": product_name,
                        "description": description,
                        "price": price,
                        "stock": stock,
                        "image_url": new_image_url,
                    }
                )
                .eq("id", product_id)
                .eq("seller_id", session["user_id"])
                .execute()
            )

            flash(f"Product '{product_name}' updated successfully.", "success")
            return redirect(url_for("seller_products"))
        except Exception as exc:
            flash(str(exc), "danger")
            product.update(
                {
                    "product_name": product_name,
                    "description": description,
                    "category_id": int(category_id_raw) if category_id_raw.isdigit() else product["category_id"],
                    "price": price_raw,
                    "stock": stock_raw,
                    "image_url": image_url_input or product["image_url"],
                }
            )
            return render_template("seller/edit_product.html", product=product, categories=categories)

    return render_template("seller/edit_product.html", product=product, categories=categories)


@app.route("/seller/products/delete/<int:product_id>", methods=["POST"])
@role_required("seller")
def seller_delete_product(product_id: int):
    """Delete a product owned by the current seller."""
    sb = get_supabase()
    res = sb.table("products").select("id, seller_id, product_name, image_url").eq("id", product_id).limit(1).execute()
    if not res.data:
        abort(404)

    product = res.data[0]
    if product["seller_id"] != session["user_id"]:
        abort(403)

    sb.table("products").delete().eq("id", product_id).eq("seller_id", session["user_id"]).execute()
    delete_storage_image_if_managed(product.get("image_url", ""))
    flash(f"Product '{product['product_name']}' was deleted.", "success")
    return redirect(url_for("seller_products"))


# ---------------------------------------------------------------------------
# Buyer Dashboard & Persistent Shopping Cart Routes
# ---------------------------------------------------------------------------
@app.route("/buyer/dashboard")
@role_required("buyer")
def buyer_dashboard():
    """Buyer portal with welcome panel, account details, cart summary, and latest products."""
    sb = get_supabase()
    categories = fetch_categories(sb)
    cart_summary = get_buyer_cart_summary(sb, session["user_id"])

    recent_res = (
        sb.table("products")
        .select("id, product_name, description, price, stock, image_url, category_id, created_at, categories(category_name)")
        .order("created_at", desc=True)
        .limit(8)
        .execute()
    )
    recent_products = attach_category_names(recent_res.data or [], categories)

    return render_template(
        "buyer/dashboard.html",
        cart_summary=cart_summary,
        recent_products=recent_products,
        categories=categories,
    )


@app.route("/cart")
@role_required("buyer")
def view_cart():
    """Shopping cart view with backend-calculated unit prices, subtotals, and grand total."""
    sb = get_supabase()
    cart_summary = get_buyer_cart_summary(sb, session["user_id"])
    return render_template("cart.html", cart=cart_summary)


@app.route("/cart/add/<int:product_id>", methods=["POST"])
@role_required("buyer")
def add_to_cart(product_id: int):
    """Add product to persistent cart without exceeding stock or creating duplicate rows."""
    sb = get_supabase()

    raw_qty = (request.get_json(silent=True) or {}).get("quantity") if request.is_json else request.form.get("quantity", 1)
    try:
        quantity = int(raw_qty)
    except (TypeError, ValueError):
        quantity = 1
    if quantity < 1:
        quantity = 1

    prod_res = sb.table("products").select("id, product_name, price, stock").eq("id", product_id).limit(1).execute()
    if not prod_res.data:
        if is_ajax_request():
            return jsonify({"ok": False, "error": "Product not found."}), 404
        abort(404)

    product = prod_res.data[0]
    stock = int(product["stock"])
    if stock <= 0:
        msg = f"'{product['product_name']}' is currently out of stock."
        if is_ajax_request():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(safe_redirect_target(request.referrer, "products"))

    cart = get_or_create_cart(sb, session["user_id"])
    existing_res = (
        sb.table("cart_items")
        .select("id, quantity")
        .eq("cart_id", cart["id"])
        .eq("product_id", product_id)
        .limit(1)
        .execute()
    )

    if existing_res.data:
        item = existing_res.data[0]
        new_qty = int(item["quantity"]) + quantity
        if new_qty > stock:
            msg = f"Only {stock} unit(s) of '{product['product_name']}' are available in stock."
            if is_ajax_request():
                return jsonify({"ok": False, "error": msg}), 400
            flash(msg, "warning")
            return redirect(safe_redirect_target(request.referrer, "view_cart"))
        sb.table("cart_items").update({"quantity": new_qty}).eq("id", item["id"]).execute()
    else:
        if quantity > stock:
            msg = f"Only {stock} unit(s) of '{product['product_name']}' are available in stock."
            if is_ajax_request():
                return jsonify({"ok": False, "error": msg}), 400
            flash(msg, "warning")
            return redirect(safe_redirect_target(request.referrer, "products"))
        sb.table("cart_items").insert(
            {"cart_id": cart["id"], "product_id": product_id, "quantity": quantity}
        ).execute()

    summary = get_buyer_cart_summary(sb, session["user_id"])
    msg = f"Added '{product['product_name']}' to your cart."
    if is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "message": msg,
                "cart_count": summary["item_count"],
                "grand_total": summary["grand_total"],
            }
        )

    flash(msg, "success")
    next_page = request.form.get("next") or request.referrer
    return redirect(safe_redirect_target(next_page, "view_cart"))


@app.route("/cart/update/<int:product_id>", methods=["POST"])
@role_required("buyer")
def update_cart(product_id: int):
    """Increase, decrease, or set quantity for a cart item with backend stock & price checks."""
    sb = get_supabase()
    cart = get_or_create_cart(sb, session["user_id"])

    existing_res = (
        sb.table("cart_items")
        .select("id, quantity")
        .eq("cart_id", cart["id"])
        .eq("product_id", product_id)
        .limit(1)
        .execute()
    )
    if not existing_res.data:
        if is_ajax_request():
            return jsonify({"ok": False, "error": "Item not found in your cart."}), 404
        flash("Item not found in your cart.", "warning")
        return redirect(url_for("view_cart"))

    item = existing_res.data[0]
    current_qty = int(item["quantity"])

    payload = request.get_json(silent=True) or {}
    action = payload.get("action") if request.is_json else request.form.get("action", "")
    raw_qty = payload.get("quantity") if request.is_json else request.form.get("quantity")

    if action == "increment":
        target_qty = current_qty + 1
    elif action == "decrement":
        target_qty = current_qty - 1
    else:
        try:
            target_qty = int(raw_qty)
        except (TypeError, ValueError):
            if is_ajax_request():
                return jsonify({"ok": False, "error": "Invalid quantity."}), 400
            flash("Please provide a valid quantity.", "danger")
            return redirect(url_for("view_cart"))

    if target_qty <= 0:
        sb.table("cart_items").delete().eq("id", item["id"]).execute()
        summary = get_buyer_cart_summary(sb, session["user_id"])
        if is_ajax_request():
            return jsonify(
                {
                    "ok": True,
                    "removed": True,
                    "product_id": product_id,
                    "cart_count": summary["item_count"],
                    "grand_total": summary["grand_total"],
                    "message": "Item removed from cart.",
                }
            )
        flash("Item removed from cart.", "info")
        return redirect(url_for("view_cart"))

    prod_res = sb.table("products").select("product_name, stock").eq("id", product_id).limit(1).execute()
    if not prod_res.data:
        sb.table("cart_items").delete().eq("id", item["id"]).execute()
        if is_ajax_request():
            return jsonify({"ok": False, "error": "Product is no longer available."}), 404
        flash("Product is no longer available.", "warning")
        return redirect(url_for("view_cart"))

    stock = int(prod_res.data[0]["stock"])
    if target_qty > stock:
        msg = f"Cannot exceed available stock ({stock}) for {prod_res.data[0]['product_name']}."
        if is_ajax_request():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("view_cart"))

    sb.table("cart_items").update({"quantity": target_qty}).eq("id", item["id"]).execute()
    summary = get_buyer_cart_summary(sb, session["user_id"])
    updated_item = next((i for i in summary["items"] if i["product_id"] == product_id), None)

    if is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "removed": False,
                "product_id": product_id,
                "quantity": updated_item["quantity"] if updated_item else target_qty,
                "subtotal": updated_item["subtotal"] if updated_item else 0.0,
                "cart_count": summary["item_count"],
                "grand_total": summary["grand_total"],
            }
        )

    flash("Cart updated.", "success")
    return redirect(url_for("view_cart"))


@app.route("/cart/remove/<int:product_id>", methods=["POST"])
@role_required("buyer")
def remove_from_cart(product_id: int):
    """Remove a product from the buyer's shopping cart."""
    sb = get_supabase()
    cart = get_or_create_cart(sb, session["user_id"])
    sb.table("cart_items").delete().eq("cart_id", cart["id"]).eq("product_id", product_id).execute()

    summary = get_buyer_cart_summary(sb, session["user_id"])
    if is_ajax_request():
        return jsonify(
            {
                "ok": True,
                "product_id": product_id,
                "cart_count": summary["item_count"],
                "grand_total": summary["grand_total"],
                "message": "Product removed from cart.",
            }
        )

    flash("Product removed from your cart.", "info")
    return redirect(url_for("view_cart"))


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------
@app.errorhandler(404)
def page_not_found(_error):
    return render_template("404.html"), 404


@app.errorhandler(403)
def forbidden(_error):
    return (
        render_template(
            "404.html",
            error_code=403,
            error_title="Access Restricted",
            error_message="You do not have permission to access this area with your current account role.",
        ),
        403,
    )


@app.errorhandler(413)
def file_too_large(_error):
    flash("Uploaded file is too large. Maximum allowed size is 5 MB.", "danger")
    return redirect(safe_redirect_target(request.referrer, "index"))


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    if is_ajax_request():
        return jsonify({"ok": False, "error": f"Security token expired: {error.description}"}), 400
    flash("Your session form expired. Please try submitting again.", "warning")
    return redirect(safe_redirect_target(request.referrer, "index"))


@app.errorhandler(500)
def internal_error(_error):
    return (
        render_template(
            "404.html",
            error_code=500,
            error_title="Something Went Wrong",
            error_message="An unexpected server error occurred. Please check your configuration and try again.",
        ),
        500,
    )


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "False").lower() == "true"
    app.run(host="127.0.0.1", port=port, debug=debug)
