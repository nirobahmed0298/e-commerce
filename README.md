# NovaMart — Full-Stack E-Commerce Website

A complete, responsive, database-connected full-stack E-Commerce web application built for an academic project using **100% free technologies**: **Python 3**, **Flask**, **HTML5**, **CSS3**, **Vanilla JavaScript**, **Bootstrap 5**, and **Supabase (PostgreSQL + Storage)**.

---

## Project Overview

NovaMart provides a modern online storefront with two role-separated portals:

- **Public Storefront**: Responsive landing page, full product catalog with live search/filtering/sorting, product detail pages with real photography, About Us, Contact Us (persisted to Supabase), and custom error pages.
- **Buyer (Customer) Portal**: Public registration, session login, personalized Buyer Dashboard, and a persistent PostgreSQL shopping cart with backend-calculated totals and strict stock enforcement.
- **Seller (Admin) Portal**: Protected Seller Dashboard with inventory analytics, full product CRUD (Create, Read, Update, Delete), category management, and direct image uploads to Supabase Storage (`product-images`).

---

## Technologies Used

| Layer | Technology |
| :--- | :--- |
| **Backend** | Python 3, Flask 3, Werkzeug, Flask-WTF (CSRF), Pillow, python-dotenv |
| **Frontend** | HTML5, CSS3, Vanilla JavaScript, Bootstrap 5 (CDN), Bootstrap Icons (CDN) |
| **Database** | Supabase PostgreSQL (Free Plan) |
| **Image Storage** | Supabase Storage (`product-images` bucket) + verified Unsplash photography |

---

## Features

- **Authentication & Role Security**:
  - Werkzeug PBKDF2-SHA256 password hashing.
  - Public registration strictly creates **Buyer** accounts.
  - **Seller** account creation requires the server-side `SELLER_SETUP_SECRET` (via `setup_seller.py` CLI or protected registration secret).
  - Global CSRF protection on all forms and AJAX requests.
  - Strict server-side ownership checks so Sellers can only edit or delete their own products.
- **Product Catalog & CRUD**:
  - 16 seeded demo products across 6 categories with verified real Unsplash photographs.
  - Sellers can upload `JPG`, `JPEG`, `PNG`, or `WEBP` images (verified with Pillow) to Supabase Storage.
  - Search by keyword, filter by category, and sort by newest or price.
- **Persistent Shopping Cart**:
  - Stored in Supabase `carts` and `cart_items` tables with unique `(cart_id, product_id)` constraints.
  - Quantity updates never exceed live product stock.
  - Prices, subtotals, and grand totals are always computed on the backend.

---

## Folder Structure

```text
e-commerce/
├── app.py                      # Main Flask application, routes, auth & cart logic
├── config.py                   # Environment-driven configuration
├── setup_seller.py             # Protected CLI script to create authorized Sellers
├── requirements.txt            # Python package dependencies
├── .env                        # Local environment secrets (not committed)
├── .env.example                # Environment variable template
├── .gitignore                  # Git ignore rules
├── README.md                   # Complete setup and testing guide
├── database/
│   ├── schema.sql              # Supabase PostgreSQL tables, indexes, RLS & storage bucket
│   └── seed.sql                # Initial categories and 16 demo products
├── templates/
│   ├── base.html               # Master layout, navbar, flash messages, footer
│   ├── index.html              # Landing page
│   ├── login.html              # Login form
│   ├── register.html           # Registration form
│   ├── about.html              # About Us page
│   ├── contact.html            # Contact Us page
│   ├── products.html           # All Products catalog with search & filters
│   ├── product_details.html    # Product detail view
│   ├── cart.html               # Shopping Cart page
│   ├── 404.html                # Custom 404 / 403 / 500 error page
│   ├── seller/
│   │   ├── dashboard.html      # Seller analytics dashboard
│   │   ├── products.html       # Seller product & category management
│   │   ├── add_product.html    # Create product + image upload
│   │   └── edit_product.html   # Update product + image replacement
│   └── buyer/
│       └── dashboard.html      # Buyer dashboard
├── static/
│   ├── css/
│   │   ├── style.css           # Storefront styles
│   │   └── dashboard.css       # Dashboard sidebar & KPI styles
│   ├── js/
│   │   └── script.js           # AJAX cart updates, previews, modals
│   └── images/
│       └── fallback-product.jpg # Graceful local fallback photograph
└── uploads/                    # Temporary upload folder
```

---

## Supabase Account & Project Setup

1. Go to [https://supabase.com](https://supabase.com) and sign in (or create a free account).
2. Click **New Project**.
3. Choose an organization, enter a project name (e.g., `ecommerce_db`), set a strong database password, select a nearby region, and click **Create new project**.
4. Wait ~1–2 minutes for Supabase to finish provisioning.

---

## Database & SQL Setup Instructions

1. Open your Supabase project dashboard and click **SQL Editor** in the left sidebar.
2. Click **New query**, copy the entire contents of `database/schema.sql`, and click **Run**.
   - This creates the 6 tables (`profiles`, `categories`, `products`, `carts`, `cart_items`, `contact_messages`), foreign keys, indexes, RLS policies, and the `product-images` Storage bucket.
3. Click **New query** again, copy the entire contents of `database/seed.sql`, and click **Run**.
   - This inserts 6 categories and 16 demo products with real Unsplash photographs.

---

## Storage Bucket Verification

Running `database/schema.sql` automatically creates the `product-images` bucket with public read access. You can verify this in the Supabase Dashboard under **Storage**:
- Confirm a public bucket named `product-images` exists.
- File size limit is set to `5 MB`, accepting `image/jpeg`, `image/png`, and `image/webp`.

---

## Environment Variables

1. Open **Project Settings → API** in your Supabase Dashboard.
2. Copy `.env.example` to `.env` (if `.env` does not already exist) and fill in:

```env
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_KEY=your-anon-public-key
SUPABASE_SERVICE_ROLE_KEY=your-service-role-secret-key
FLASK_SECRET_KEY=your-long-random-secret-key
SELLER_SETUP_SECRET=your-admin-seller-setup-secret
FLASK_DEBUG=False
PORT=5000
```

> **Security Note:** Never commit `.env` or expose `SUPABASE_SERVICE_ROLE_KEY` or `SELLER_SETUP_SECRET` in frontend JavaScript or public repositories.

---

## Python Installation & How to Run

1. **Ensure Python 3.10+ is installed**:
   ```bash
   python --version
   ```
2. **Create and activate a virtual environment**:
   - **Windows (PowerShell)**:
     ```powershell
     python -m venv venv
     .\venv\Scripts\Activate.ps1
     ```
   - **macOS / Linux**:
     ```bash
     python3 -m venv venv
     source venv/bin/activate
     ```
3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```
4. **Create your authorized Seller account**:
   ```bash
   python setup_seller.py --name "Store Admin" --email "admin@novamart.com" --phone "+15550101" --password "YourStrongPassword123" --secret "<YOUR_SELLER_SETUP_SECRET>"
   ```
5. **Run the Flask server**:
   ```bash
   python app.py
   ```
6. Open your browser to: **http://127.0.0.1:5000**

---

## Testing Instructions

1. **Storefront & Images**: Open `http://127.0.0.1:5000` and verify all 16 product cards render real photographs. Test `/products` search, category filtering, and price sorting.
2. **Buyer Registration & Cart**: Register a Buyer account at `/register`, sign in at `/login`, verify redirect to `/buyer/dashboard`, add products to the cart, adjust quantities (`+`/`-`), verify stock limits and backend-calculated totals at `/cart`, and remove an item.
3. **Seller Security & CRUD**: Sign out, attempt to register as Seller without the secret (confirm rejection), then log in with your Seller account created via `setup_seller.py`. Test adding a product with an uploaded image, editing stock/price, managing categories, and deleting your test product.
4. **Contact Form & 404**: Submit a message on `/contact` and verify it appears under Recent Contact Inquiries on `/seller/dashboard`. Visit `/nonexistent-page` to verify the custom 404 page.
