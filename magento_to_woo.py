#!/usr/bin/env python3
"""
Magento 2 → WooCommerce Migration
Files:
  --products   products.csv           (Magento 2 full export)
  --customers  customers.csv
  --orders     orders_with_items_*.csv (one row per line item)

WooCommerce CSV format:
  https://woo.com/document/product-csv-importer-exporter/

Variable product output structure:
  Row 1 – Type=variable  (parent)   Attribute N value(s) = ALL values pipe-separated
  Row 2+ – Type=variation (children) Attribute N value(s) = single value for that child
"""

import argparse
import os
import re
import pandas as pd
from datetime import datetime

# ─────────────────────────────────────────────────────────────────────────────
# Constants / mappings
# ─────────────────────────────────────────────────────────────────────────────

OUTPUT_DIR = "woo_output"
SKIP_IMAGES = False
IMAGE_FOLDER = None      # local folder with a copy of Magento's media/catalog/product structure
IMAGE_BASE_URL = None    # base URL to prefix onto image paths that are confirmed available
IMAGE_REPORT = []        # collects one row per image path seen, for images_report.csv

ORDER_STATUS_MAP = {
    "pending":        "pending",
    "processing":     "processing",
    "complete":       "completed",
    "closed":         "completed",
    "canceled":       "cancelled",
    "cancelled":      "cancelled",
    "holded":         "on-hold",
    "payment_review": "on-hold",
}

PAYMENT_METHOD_MAP = {
    "paypal":               "paypal",
    "cheque / money order": "cheque",
    "direct deposit":       "bacs",
}

PRODUCT_TYPE_MAP = {
    "simple":       "simple",
    "configurable": "variable",
    "virtual":      "simple",
    "downloadable": "simple",
    "grouped":      "grouped",
    "bundle":       "grouped",
}

VISIBILITY_MAP = {
    "catalog, search":          "visible",
    "catalog":                  "catalog",
    "search":                   "search",
    "not visible individually": "hidden",
}

ROLE_MAP = {
    "retailer":  "customer",
    "general":   "customer",
    "wholesale": "customer",
}

# Magento internal keys with no value as WooCommerce product attributes
_ATTR_NOISE = frozenset({
    "enable_googlecheckout", "is_imported",
    "sale_price",
    "price_a", "price_b", "price_c", "price_d", "price_e", "price_f",
    "traffic_light", "hide_stock_alert_block", "hide_sku_fw",
    "show_highlighted_text_field", "quantity_dropdown", "featured",
    "amber_level", "package", "package_message",
    "additional_textbox", "product_text_feild",  # sic — typo in source
    "is_pack_qty", "pack_qty",
})


# ─────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────────────────

def log(msg, log_path=None):
    ts   = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
    line = f"{ts} {msg}"
    print(line)
    if log_path:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def safe(df, col, default=""):
    """Return df[col] as a stripped string Series, or a Series of `default`."""
    if col in df.columns:
        return df[col].fillna(default).astype(str).str.strip()
    return pd.Series([str(default)] * len(df), index=df.index)


def write_csv(df, filename, log_path=None):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, filename)
    df.to_csv(path, index=False, encoding="utf-8")
    log(f"   ✅  {path}  ({len(df)} rows)", log_path)
    return path


def map_categories(raw):
    """
    'Default Category/Plastics,Default Category/Plastics/Tackle Boxes'
    → 'Plastics > Tackle Boxes'
    """
    if pd.isna(raw) or not str(raw).strip():
        return ""
    seen, out = set(), []
    for part in str(raw).split(","):
        seg = part.strip().split("/")[-1].strip()
        if seg and seg.lower() != "default category" and seg not in seen:
            seen.add(seg)
            out.append(seg)
    return " > ".join(out)


def make_unique_logins(email_series):
    logins, seen = [], {}
    for email in email_series:
        base  = str(email).split("@")[0].lower()
        count = seen.get(base, 0)
        logins.append(base if count == 0 else f"{base}_{count + 1}")
        seen[base] = count + 1
    return logins


# ─────────────────────────────────────────────────────────────────────────────
# Product helpers
# ─────────────────────────────────────────────────────────────────────────────

def coerce_stock_flag(val) -> int:
    """
    BUG FIX: is_in_stock is float64 in this export (1.0 / 0.0).
    str(1.0) == '1.0' which is NOT in ('1','true','yes'), so the old
    string check always returned 0.  Convert via int(float()) first.
    """
    if pd.isna(val):
        return 0
    try:
        return 1 if int(float(str(val))) == 1 else 0
    except (ValueError, TypeError):
        s = str(val).strip().lower()
        return 1 if s in ("true", "yes", "1") else 0


def is_in_stock(row) -> int:
    """Return 1 if qty > 0 AND is_in_stock flag is truthy, else 0."""
    try:
        qty  = float(row["qty"]) if pd.notna(row["qty"]) else 0.0
        flag = coerce_stock_flag(row.get("is_in_stock"))
        return 1 if (qty > 0 and flag == 1) else 0
    except Exception:
        return 0


def coerce_qty(val) -> str:
    """
    BUG FIX: qty is float64 (1000.0).  WooCommerce expects an integer string.
    Convert 1000.0 → '1000', leave blank if NaN.
    """
    if pd.isna(val):
        return ""
    try:
        f = float(val)
        return str(int(f)) if f == int(f) else str(f)
    except (ValueError, TypeError):
        return str(val)


def coerce_ean(val) -> str:
    """
    BUG FIX: EAN codes stored as float64 in pandas (e.g. 5012331250004.0).
    Convert to plain integer string; return '' for NaN / zero.
    """
    if pd.isna(val) or val == "" or str(val).lower() == "nan":
        return ""
    try:
        return str(int(float(str(val))))
    except (ValueError, TypeError):
        return str(val).strip()


def parse_additional_attributes(row) -> dict:
    """
    Parse 'key=value,key=value,...' from additional_attributes.
    Returns only meaningful (non-noise) keys with non-empty values.
    """
    raw = row["additional_attributes"] if "additional_attributes" in row.index else None
    if pd.isna(raw):
        return {}
    result = {}
    for part in str(raw).split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if k and k not in _ATTR_NOISE and v and v.lower() != "nan":
            result[k] = v
    return result


def parse_associated_skus(raw) -> str:
    """
    Magento's grouped-product 'associated_skus' field:
    'SKU1=0.000000,SKU2=0.000000,...' → 'SKU1, SKU2, ...'
    (WooCommerce's "Grouped products" column just wants a comma-separated SKU list.)
    """
    if pd.isna(raw) or not str(raw).strip():
        return ""
    skus = []
    for part in str(raw).split(","):
        sku = part.split("=", 1)[0].strip()
        if sku:
            skus.append(sku)
    return ", ".join(skus)


def parse_configurable_variations(raw) -> list:
    """
    'sku=KMB,marker_colour=Blue|sku=KMR,marker_colour=Red'
    → [{'sku': 'KMB', 'marker_colour': 'Blue'}, ...]
    """
    if pd.isna(raw) or not str(raw).strip():
        return []
    variations = []
    for block in str(raw).split("|"):
        block = block.strip()
        if not block:
            continue
        entry = {}
        for part in block.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            entry[k.strip()] = v.strip()
        if "sku" in entry:
            variations.append(entry)
    return variations


def resolve_image(sku, raw_path):
    """
    Decide whether a single Magento image path can actually be used, and log
    the outcome for the images_report.csv.

    BUG FIX: previously every image path was written into the CSV as-is,
    even though it's just Magento's internal relative media path
    (e.g. "/1/1/1140.jpg"), not a real URL. WooCommerce's importer can't
    fetch that, and mangles it into a broken filename — causing entire
    products to fail import ("Unable to use image ..."). Now each image is
    only kept if we can actually confirm it's usable; anything else is
    skipped automatically and recorded in the report instead of silently
    breaking the product import.
    """
    path = str(raw_path or "").strip()
    if not path or path.lower() in ("nan", "no_selection"):
        return None, None  # not a real image reference — nothing to report

    if SKIP_IMAGES:
        return None, "skipped — --skip-images flag used"

    if IMAGE_FOLDER:
        local_path = os.path.join(IMAGE_FOLDER, path.lstrip("/\\").replace("/", os.sep))
        if not os.path.isfile(local_path):
            return None, "skipped — not found in --image-folder"
        if IMAGE_BASE_URL:
            return IMAGE_BASE_URL.rstrip("/") + "/" + path.lstrip("/"), "included"
        return None, "skipped — found in --image-folder but no --image-base-url given to build a link"

    if IMAGE_BASE_URL:
        # No local folder to check against — trusting the base URL is reachable.
        return IMAGE_BASE_URL.rstrip("/") + "/" + path.lstrip("/"), "included"

    return None, "skipped — no --image-folder or --image-base-url provided"


def build_image_list(row) -> str:
    """base_image + additional_images → pipe-separated, only images we can confirm are usable."""
    sku = scalar(row.get("sku"))
    imgs = []
    seen = set()
    for raw in [row.get("base_image", ""), row.get("additional_images", "")]:
        for img in str(raw or "").split(","):
            img = img.strip()
            if not img or img in seen:
                continue
            seen.add(img)
            resolved, status = resolve_image(sku, img)
            if status:
                IMAGE_REPORT.append({"SKU": sku, "Image Path": img, "Status": status})
            if resolved:
                imgs.append(resolved)
    return "|".join(imgs)


def scalar(val, default="") -> str:
    """Safe scalar: return '' for NaN, else str(val)."""
    return default if pd.isna(val) else str(val).strip()


# ─────────────────────────────────────────────────────────────────────────────
# Product conversion
# ─────────────────────────────────────────────────────────────────────────────

def convert_products(src):
    log_path = os.path.join(OUTPUT_DIR, "products_log.txt")
    log(f"── Products: reading {src}", log_path)

    df = pd.read_csv(src, encoding="utf-8", low_memory=False)

    # BUG FIX: drop store-view-specific rows (store_view_code is non-null).
    # These are per-store overrides that share the same SKU as the global row,
    # causing duplicate SKUs in the output.
    before = len(df)
    df = df[df["store_view_code"].isna()].copy()
    dropped = before - len(df)
    if dropped:
        log(f"   Dropped {dropped} store-view-specific rows (kept global rows only)", log_path)

    log(f"   Loaded {len(df)} rows | types: {df['product_type'].value_counts().to_dict()}", log_path)

    # Build set of child SKUs so we can suppress their standalone simple rows.
    # BUG FIX: every child SKU also appears as its own 'simple' product row in
    # this Magento export. Without filtering, each child is emitted TWICE —
    # once as a standalone simple and once as a variation child — which causes
    # WooCommerce to reject the import or create orphaned duplicates.
    child_skus: set[str] = set()
    for raw in df.loc[df["product_type"] == "configurable", "configurable_variations"].dropna():
        for block in str(raw).split("|"):
            for part in block.split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    if k.strip().lower() == "sku":
                        child_skus.add(v.strip())

    log(f"   Child SKUs (will be emitted as variations only): {len(child_skus)}", log_path)

    # Index ALL rows by SKU so variation rows can look up price/stock
    sku_index = df.set_index("sku")

    woo_rows = []
    stats    = {"simple": 0, "variable": 0, "variation": 0,
                "grouped": 0, "skipped_child": 0, "skipped_no_vars": 0}

    for _, row in df.iterrows():
        ptype    = str(row.get("product_type", "simple")).lower()
        woo_type = PRODUCT_TYPE_MAP.get(ptype, "simple")
        sku      = str(row["sku"]).strip()

        # ── Skip standalone simple rows that are variation children ───────
        # BUG FIX: these are correctly handled when the parent configurable
        # is processed; emitting them here too creates duplicate SKUs.
        if ptype in ("simple", "virtual", "downloadable") and sku in child_skus:
            stats["skipped_child"] += 1
            continue

        # ── published / visibility ─────────────────────────────────────────
        published  = 1 if (pd.notna(row.get("product_online")) and row["product_online"] == 1) else 0
        vis_raw    = str(row.get("visibility", "")).strip().lower()
        visibility = VISIBILITY_MAP.get(vis_raw, "visible")

        # ── meaningful product attributes ──────────────────────────────────
        extra_attrs = parse_additional_attributes(row)
        # BUG FIX: EAN is float64 in pandas → coerce to plain integer string
        ean = coerce_ean(extra_attrs.pop("ean_code", ""))

        # ── base fields shared by every product type ───────────────────────
        base = {
            "ID":                       "",
            "Type":                     woo_type,
            "SKU":                      sku,
            "Name":                     scalar(row.get("name")),
            "Published":                published,
            "Is featured?":             0,
            "Visibility in catalog":    visibility,
            "Short description":        scalar(row.get("short_description")),
            "Description":              scalar(row.get("description")),
            "Date sale price starts":   scalar(row.get("special_price_from_date")),
            "Date sale price ends":     scalar(row.get("special_price_to_date")),
            "Tax status":               "taxable",
            "Tax class":                scalar(row.get("tax_class_name")),
            "In stock?":                is_in_stock(row),
            # BUG FIX: qty is float64 → emit as integer string (1000 not 1000.0)
            "Stock":                    coerce_qty(row.get("qty")),
            "Backorders allowed?":      0,
            "Sold individually?":       0,
            "Weight (kg)":              scalar(row.get("weight")),
            "Allow customer reviews?":  1,
            "Regular price":            scalar(row.get("price")),
            "Sale price":               scalar(row.get("special_price")),
            "Categories":               map_categories(row.get("categories")),
            "Tags":                     "",
            "Shipping class":           "",
            "Images":                   build_image_list(row),
            "Upsells":                  scalar(row.get("upsell_skus")),
            "Cross-sells":              scalar(row.get("crosssell_skus")),
            "Slug":                     scalar(row.get("url_key")),
            # Prefix Meta: so WooCommerce importer auto-maps these as product meta data
            "Meta: title":              scalar(row.get("meta_title")),
            "Meta: keywords":           scalar(row.get("meta_keywords")),
            "Meta: description":        scalar(row.get("meta_description")),
            # BUG FIX (screenshot): 'Country of manufacture' and 'EAN' showed as
            # "Do not import" because WooCommerce has no native field for them.
            # Prefix with "Meta: " so the importer maps them as custom meta data.
            "Meta: country_of_manufacture": scalar(row.get("country_of_manufacture")),
            "Meta: ean":                ean,
            "Parent":                   "",   # blank for non-variations
            # BUG FIX: grouped products were emitted as Type="grouped" with no
            # child products at all — WooCommerce's importer expects a
            # "Grouped products" column listing the member SKUs, but this was
            # never populated, so every grouped product imported empty.
            # Magento stores this as associated_skus = "SKU=position,SKU=position,...".
            "Grouped products":         parse_associated_skus(row.get("associated_skus")),
        }

        # ── simple / grouped / virtual / downloadable ──────────────────────
        if ptype != "configurable":
            # Extra attributes (manufacturer, boot_sizes, etc.) go as numbered
            # Attribute N columns — same format as variable products.
            # The old "attribute:key" shorthand isn't reliably mapped by WooCommerce's
            # built-in importer and showed as "Do not import" in the field mapping screen.
            for i, (k, v) in enumerate(extra_attrs.items(), start=1):
                label = k.replace("_", " ").title()
                base[f"Attribute {i} name"]     = label
                base[f"Attribute {i} value(s)"] = v
                base[f"Attribute {i} visible"]  = 1
                base[f"Attribute {i} global"]   = 0
            woo_rows.append(base)
            stats[woo_type] = stats.get(woo_type, 0) + 1
            continue

        # ── configurable → variable parent + variation children ────────────
        child_defs = parse_configurable_variations(row.get("configurable_variations"))

        if not child_defs:
            # No variation data — emit as a plain simple product with a warning
            for i, (k, v) in enumerate(extra_attrs.items(), start=1):
                label = k.replace("_", " ").title()
                base[f"Attribute {i} name"]     = label
                base[f"Attribute {i} value(s)"] = v
                base[f"Attribute {i} visible"]  = 1
                base[f"Attribute {i} global"]   = 0
            base["Type"] = "simple"
            woo_rows.append(base)
            stats["skipped_no_vars"] += 1
            log(f"   ⚠️  {sku} — configurable with no variations, emitted as simple", log_path)
            continue

        # Collect all values for each variation axis across every child.
        # The parent row needs  Attribute N value(s) = 'Blue | Red | Yellow'
        axis_values: dict[str, list[str]] = {}
        for child in child_defs:
            for k, v in child.items():
                if k == "sku":
                    continue
                axis_values.setdefault(k, [])
                if v not in axis_values[k]:
                    axis_values[k].append(v)

        # ── PARENT row ─────────────────────────────────────────────────────
        parent_row = dict(base)
        parent_row["Type"] = "variable"

        # Variation axes: visible=1, global=0 (custom attribute, not a taxonomy).
        # WooCommerce CSV importer uses "Attribute N global", NOT "Attribute N variation".
        # The importer automatically marks attributes as "used for variations" when
        # the parent is Type=variable and children are Type=variation with the same attr name.
        for i, (axis_key, values) in enumerate(axis_values.items(), start=1):
            label = axis_key.replace("_", " ").title()
            parent_row[f"Attribute {i} name"]     = label
            parent_row[f"Attribute {i} value(s)"] = " | ".join(values)
            parent_row[f"Attribute {i} visible"]  = 1
            parent_row[f"Attribute {i} global"]   = 0   # custom attr, not a taxonomy term

        # Non-axis extra attributes (e.g. manufacturer): visible, not used for variation
        attr_offset = len(axis_values) + 1
        for j, (k, v) in enumerate(extra_attrs.items(), start=attr_offset):
            label = k.replace("_", " ").title()
            parent_row[f"Attribute {j} name"]     = label
            parent_row[f"Attribute {j} value(s)"] = v
            parent_row[f"Attribute {j} visible"]  = 1
            parent_row[f"Attribute {j} global"]   = 0

        woo_rows.append(parent_row)
        stats["variable"] += 1

        # ── VARIATION rows ─────────────────────────────────────────────────
        for child in child_defs:
            child_sku = child["sku"]
            var_attrs = {k: v for k, v in child.items() if k != "sku"}

            # Look up the child's own price / stock from its simple-product row
            try:
                c = sku_index.loc[child_sku]
                child_price  = scalar(c.get("price"))
                child_sale   = scalar(c.get("special_price"))
                child_stock  = is_in_stock(c)
                child_qty    = coerce_qty(c.get("qty"))
                child_img    = build_image_list(c)
                child_weight = scalar(c.get("weight"))
            except KeyError:
                # Child row not found — fall back to parent values
                child_price  = base["Regular price"]
                child_sale   = base["Sale price"]
                child_stock  = base["In stock?"]
                child_qty    = base["Stock"]
                child_img    = base["Images"]
                child_weight = base["Weight (kg)"]
                log(f"   ⚠️  variation SKU {child_sku} not found — using parent values", log_path)

            var_row = {
                "ID":                      "",
                "Type":                    "variation",
                "SKU":                     child_sku,
                "Name":                    f"{scalar(row.get('name'))} - {', '.join(var_attrs.values())}",
                "Published":               1,
                "Is featured?":            "",
                "Visibility in catalog":   "",
                "Short description":       "",
                "Description":             "",
                "Date sale price starts":  "",
                "Date sale price ends":    "",
                "Tax status":              "taxable",
                "Tax class":               scalar(row.get("tax_class_name")),
                "In stock?":               child_stock,
                "Stock":                   child_qty,
                "Backorders allowed?":     0,
                "Sold individually?":      "",
                "Weight (kg)":             child_weight,
                "Allow customer reviews?": "",
                "Regular price":           child_price,
                "Sale price":              child_sale,
                "Categories":              "",
                "Tags":                    "",
                "Shipping class":          "",
                "Images":                  child_img,
                "Upsells":                 "",
                "Cross-sells":             "",
                "Slug":                    "",
                "Meta: title":             "",
                "Meta: keywords":          "",
                "Meta: description":       "",
                "Meta: country_of_manufacture": "",
                "Meta: ean":               "",
                "Parent":                  sku,   # links variation to parent
            }

            # Use the SAME Attribute N numbering as the parent row.
            # "global" matches what the parent declared so WooCommerce links them correctly.
            for i, (axis_key, _) in enumerate(axis_values.items(), start=1):
                label = axis_key.replace("_", " ").title()
                var_row[f"Attribute {i} name"]     = label
                var_row[f"Attribute {i} value(s)"] = var_attrs.get(axis_key, "")
                var_row[f"Attribute {i} visible"]  = 1
                var_row[f"Attribute {i} global"]   = 0

            woo_rows.append(var_row)
            stats["variation"] += 1

    # ── Assemble and write output ──────────────────────────────────────────────
    out_df = pd.DataFrame(woo_rows)

    # Deterministic column order: fixed fields → Attribute N blocks → nothing else
    # (attribute:* columns have been removed; Meta: fields are in fixed_cols)
    fixed_cols = [
        "ID", "Type", "SKU", "Name", "Published", "Is featured?",
        "Visibility in catalog", "Short description", "Description",
        "Date sale price starts", "Date sale price ends",
        "Tax status", "Tax class",
        "In stock?", "Stock", "Backorders allowed?", "Sold individually?",
        "Weight (kg)", "Allow customer reviews?",
        "Regular price", "Sale price",
        "Categories", "Tags", "Shipping class", "Images",
        "Upsells", "Cross-sells", "Slug",
        "Meta: title", "Meta: keywords", "Meta: description",
        "Meta: country_of_manufacture", "Meta: ean", "Parent",
        "Grouped products",
    ]
    # Sort Attribute N cols: group by number, then alphabetically within each number
    # so  Attribute 1 global, Attribute 1 name, Attribute 1 value(s), Attribute 1 visible
    # comes before Attribute 2 ...
    attr_cols = sorted(
        [c for c in out_df.columns if c.startswith("Attribute ")],
        key=lambda c: (int(re.search(r"\d+", c).group()), c),
    )
    final_cols = [c for c in (fixed_cols + attr_cols) if c in out_df.columns]
    out_df = out_df[final_cols]

    write_csv(out_df, "woo_products.csv", log_path)
    log(f"   simple: {stats['simple']}  "
        f"variable: {stats['variable']}  "
        f"variations: {stats['variation']}  "
        f"grouped: {stats.get('grouped', 0)}  "
        f"child rows suppressed: {stats['skipped_child']}  "
        f"no-var→simple: {stats['skipped_no_vars']}",
        log_path)
    log(f"   Total rows in CSV: {len(out_df)}", log_path)

    if IMAGE_REPORT:
        report_df = pd.DataFrame(IMAGE_REPORT)
        write_csv(report_df, "images_report.csv", log_path)
        included = (report_df["Status"] == "included").sum()
        skipped  = len(report_df) - included
        log(f"   Images: {included} included, {skipped} skipped — see images_report.csv", log_path)

    return len(out_df)


# ─────────────────────────────────────────────────────────────────────────────
# Customers
# ─────────────────────────────────────────────────────────────────────────────

def convert_customers(src):
    log_path = os.path.join(OUTPUT_DIR, "customers_log.txt")
    log(f"── Customers: reading {src}", log_path)

    df = pd.read_csv(src, encoding="utf-8")
    log(f"   Loaded {len(df)} rows", log_path)

    # BUG FIX: this used to only recognize the "ID/Name/Email/Group" export
    # format. Magento's own native admin export (System > Data Transfer >
    # Export > Customers) uses different, lowercase column names instead
    # (email/firstname/lastname/group_id) and has no numeric ID column at
    # all — every real Magento export failed with "Missing columns" before
    # this fix. Detect which format we got and branch accordingly.
    native = "email" in df.columns and "Email" not in df.columns

    if native:
        email_col = "email"
    elif "Email" in df.columns:
        email_col = "Email"
    else:
        log("   ❌ Missing columns: no Email/email column found", log_path)
        return 0

    if not native:
        required = ["ID", "Name", "Email", "Group"]
        missing  = [c for c in required if c not in df.columns]
        if missing:
            log(f"   ❌ Missing columns: {missing}", log_path)
            return 0

    blank = df[email_col].isnull() | (df[email_col].astype(str).str.strip() == "")
    if blank.any():
        log(f"   ⚠️  {blank.sum()} rows with blank email — skipped", log_path)
        df = df[~blank].copy()
    df = df.reset_index(drop=True)

    if native:
        # Native Magento export: use firstname/lastname directly, no split
        # needed. There's no customer ID column in this export, so assign
        # sequential IDs. group_id is a numeric code with no universal
        # name mapping and WooCommerce has no equivalent role anyway, so
        # every migrated customer becomes a plain "customer".
        first      = safe(df, "firstname")
        last       = safe(df, "lastname")
        name       = (first + " " + last).str.strip()
        ids        = pd.Series(range(1, len(df) + 1))
        role       = pd.Series(["customer"] * len(df))
        company    = safe(df, "company_name")
        address_1  = safe(df, "business_address")
        postcode   = safe(df, "postal_code")
        phone      = safe(df, "mobile")
        gender     = safe(df, "gender")
        vat_no     = safe(df, "vat_no")
        tax_vat    = safe(df, "taxvat")
        since      = safe(df, "created_at")
    else:
        # Prefer dedicated Billing Firstname / Billing Lastname columns
        first = safe(df, "Billing Firstname")
        last  = safe(df, "Billing Lastname")

        # Fallback: split Name when billing name cols are blank
        def _split(name):
            p = str(name).strip().split()
            return (p[0] if p else "", p[-1] if len(p) > 1 else "")

        mask = (first == "") | (last == "")
        if mask.any():
            split       = df.loc[mask, "Name"].apply(_split)
            first       = first.copy()
            last        = last.copy()
            first[mask] = split.apply(lambda x: x[0])
            last[mask]  = split.apply(lambda x: x[1])

        name       = safe(df, "Name")
        ids        = df["ID"]
        role       = safe(df, "Group").str.lower().map(ROLE_MAP).fillna("customer")
        company    = safe(df, "Company")
        address_1  = safe(df, "Street Address")
        postcode   = safe(df, "ZIP")
        phone      = safe(df, "Phone")
        gender     = safe(df, "Gender")
        vat_no     = safe(df, "VAT Number")
        tax_vat    = safe(df, "Tax VAT Number")
        since      = safe(df, "Customer Since")

    woo = pd.DataFrame()
    woo["ID"]           = ids
    woo["user_login"]   = make_unique_logins(df[email_col])
    woo["user_email"]   = df[email_col]
    woo["display_name"] = name
    woo["roles"]        = role
    woo["user_pass"]    = ""   # blank → WooCommerce forces password reset

    woo["first_name"]   = first
    woo["last_name"]    = last

    woo["billing_first_name"] = first
    woo["billing_last_name"]  = last
    woo["billing_company"]    = company
    woo["billing_address_1"]  = address_1
    woo["billing_city"]       = safe(df, "City")
    woo["billing_state"]      = safe(df, "State/Province")
    woo["billing_postcode"]   = postcode
    woo["billing_country"]    = safe(df, "Country")
    woo["billing_phone"]      = phone
    woo["billing_email"]      = df[email_col]

    woo["shipping_first_name"] = first
    woo["shipping_last_name"]  = last
    woo["shipping_company"]    = company
    woo["shipping_address_1"]  = safe(df, "Shipping Address") if not native else address_1
    woo["shipping_city"]       = woo["billing_city"]
    woo["shipping_state"]      = woo["billing_state"]
    woo["shipping_postcode"]   = postcode
    woo["shipping_country"]    = woo["billing_country"]

    woo["Meta:_customer_since"]  = since
    woo["Meta:_confirmed_email"] = safe(df, "Confirmed email")   # native export's "confirmation"
                                                                  # column holds a token, not a
                                                                  # yes/no flag — left blank for native
    woo["Meta:_vat_number"]      = vat_no
    woo["Meta:_tax_vat_number"]  = tax_vat
    woo["Meta:_gender"]          = gender
    woo["Meta:_mailchimp"]       = safe(df, "Mailchimp")
    woo["Meta:_approval_status"] = safe(df, "Approval Status") if not native else safe(df, "is_approved")

    write_csv(woo, "woo_customers.csv", log_path)
    log(f"   Customers done: {len(woo)}", log_path)
    return len(woo)


# ─────────────────────────────────────────────────────────────────────────────
# Orders  (one row per line item → pivot to one row per order)
# ─────────────────────────────────────────────────────────────────────────────

def build_line_item(name, sku, qty, price, total, subtotal):
    """
    BUG FIX: this used to write each line item across separate columns
    (line_item_N_sku, line_item_N_quantity, line_item_N_price, ...). That
    matches a generic wide CSV layout, but the WebToffee Order Import/Export
    plugin — which is what actually gets used to import orders, since
    WooCommerce has no native order importer — expects each line item
    encoded as ONE value in a single "line_item_N" column, in the form:
      name:{name}|product_id:{id}|sku:{sku}|quantity:{qty}|total:{total}|sub_total:{subtotal}
    Feeding it the old split-column format meant it couldn't parse a
    product out of any line at all, so every imported order showed
    "Unknown Product" with $0 / qty 0 for every item.
    product_id is left blank — enable "Link products using SKU instead of
    Product ID" in WebToffee's advanced import options so the sku key is
    used to match products instead.
    """
    def clean(v):
        return str(v if v is not None and str(v) != "nan" else "").replace("|", " ").replace(":", "-").strip()

    return (
        f"name:{clean(name)}|product_id:|sku:{clean(sku)}|"
        f"quantity:{clean(qty)}|total:{clean(total)}|sub_total:{clean(subtotal)}"
    )


def convert_orders(src):
    log_path = os.path.join(OUTPUT_DIR, "orders_log.txt")
    log(f"── Orders: reading {src}", log_path)

    df = pd.read_csv(src, encoding="utf-8")
    log(f"   Loaded {len(df)} rows (line items)", log_path)

    required = ["Order #", "Order Status", "Order Date", "Customer Email",
                "Grand Total", "Item SKU", "Item Name", "Qty Ordered", "Item Price"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        log(f"   ❌ Missing columns: {missing}", log_path)
        return 0

    ORDER_COLS = [
        "Order #", "Order Status", "Order Date",
        "Customer Name", "Customer Email",
        "Billing Name", "Billing Street", "Billing City", "Billing Region",
        "Billing Postcode", "Billing Country", "Billing Phone",
        "Shipping Name", "Shipping Street", "Shipping City", "Shipping Region",
        "Shipping Postcode", "Shipping Country",
        "Shipping Method", "Payment Method", "Coupon Code",
        "Subtotal", "Discount", "Shipping Amount", "Tax Amount",
        "Grand Total", "Total Invoiced", "Total Refunded", "Currency",
    ]

    order_df    = df.drop_duplicates(subset=["Order #"])[ORDER_COLS].set_index("Order #")
    item_groups = df.groupby("Order #")
    max_items   = item_groups.size().max()
    log(f"   Unique orders: {len(order_df)}  Max line items: {max_items}", log_path)

    item_data = {}
    for order_id, group in item_groups:
        d = {}
        for i, (_, item) in enumerate(group.iterrows(), start=1):
            d[f"line_item_{i}"] = build_line_item(
                name     = item.get("Item Name", ""),
                sku      = item.get("Item SKU", ""),
                qty      = coerce_qty(item.get("Qty Ordered")),
                price    = item.get("Item Price", ""),
                total    = item.get("Row Total (incl. Tax)", ""),
                subtotal = item.get("Row Total", ""),
            )
        item_data[order_id] = d
    item_df = pd.DataFrame.from_dict(item_data, orient="index")

    def split_name(name):
        p = str(name).strip().split()
        return (p[0].title() if p else "", " ".join(p[1:]).title() if len(p) > 1 else "")

    billing_split  = order_df["Billing Name"].apply(split_name)
    shipping_split = order_df["Shipping Name"].apply(split_name)

    woo = pd.DataFrame(index=order_df.index)
    woo["order_id"]             = order_df.index
    woo["order_number"]         = order_df.index
    woo["order_date"]           = order_df["Order Date"]
    woo["status"]               = (order_df["Order Status"].str.lower()
                                       .map(ORDER_STATUS_MAP).fillna("pending"))
    woo["billing_first_name"]   = billing_split.apply(lambda x: x[0])
    woo["billing_last_name"]    = billing_split.apply(lambda x: x[1])
    woo["billing_company"]      = ""
    woo["billing_address_1"]    = order_df["Billing Street"]
    woo["billing_address_2"]    = ""
    woo["billing_city"]         = order_df["Billing City"]
    woo["billing_state"]        = order_df["Billing Region"]
    woo["billing_postcode"]     = order_df["Billing Postcode"]
    woo["billing_country"]      = order_df["Billing Country"]
    woo["billing_email"]        = order_df["Customer Email"]
    woo["billing_phone"]        = order_df["Billing Phone"]
    woo["shipping_first_name"]  = shipping_split.apply(lambda x: x[0])
    woo["shipping_last_name"]   = shipping_split.apply(lambda x: x[1])
    woo["shipping_company"]     = ""
    woo["shipping_address_1"]   = order_df["Shipping Street"]
    woo["shipping_address_2"]   = ""
    woo["shipping_city"]        = order_df["Shipping City"]
    woo["shipping_state"]       = order_df["Shipping Region"]
    woo["shipping_postcode"]    = order_df["Shipping Postcode"]
    woo["shipping_country"]     = order_df["Shipping Country"]
    woo["payment_method_title"] = order_df["Payment Method"].fillna("").astype(str)
    woo["payment_method"]       = (order_df["Payment Method"].str.lower().str.strip()
                                       .map(PAYMENT_METHOD_MAP).fillna("other"))
    woo["transaction_id"]       = ""
    woo["discount_total"]       = order_df["Discount"].fillna(0).abs()
    woo["discount_tax"]         = ""
    woo["shipping_total"]       = order_df["Shipping Amount"].fillna(0)
    woo["shipping_tax"]         = ""
    woo["cart_tax"]             = order_df["Tax Amount"].fillna(0)
    woo["order_total"]          = order_df["Grand Total"]
    woo["order_currency"]       = order_df["Currency"].fillna("AUD")
    woo["coupon_code"]          = order_df["Coupon Code"].fillna("")
    woo["shipping_method"]      = (order_df["Shipping Method"]
                                       .str.replace(r"^With\s*-\s*", "", regex=True)
                                       .str.strip())
    woo["customer_note"]        = ""

    woo = woo.join(item_df, how="left").reset_index(drop=True)

    write_csv(woo, "woo_orders.csv", log_path)
    log(f"   Orders done: {len(woo)}  "
        f"Statuses: {woo['status'].value_counts().to_dict()}", log_path)
    return len(woo)


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main():
    global OUTPUT_DIR, SKIP_IMAGES, IMAGE_FOLDER, IMAGE_BASE_URL

    parser = argparse.ArgumentParser(
        description="Magento 2 → WooCommerce Migration",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python migrate_solar_v2.py \\
    --products  products.csv \\
    --customers customers.csv \\
    --orders    orders_with_items_20260716_100541.csv

  python migrate_solar_v2.py --products products.csv --output ./export

  # With images: point at a local copy of Magento's media/catalog/product
  # folder, plus the URL where those files will be hosted for WooCommerce
  python migrate_solar_v2.py --products products.csv \\
    --image-folder "C:\\magento_media\\catalog\\product" \\
    --image-base-url "https://mystore.com/wp-content/uploads/migrated-images"
""",
    )
    parser.add_argument("--products",  help="Magento products CSV")
    parser.add_argument("--customers", help="Magento customers CSV")
    parser.add_argument("--orders",    help="Magento orders-with-items CSV")
    parser.add_argument("--skip-images", action="store_true",
                         help="Leave the Images column blank for every product, "
                              "regardless of --image-folder/--image-base-url. "
                              "Every skipped image is still listed in "
                              "images_report.csv.")
    parser.add_argument("--image-folder", default=None,
                         help="Local folder containing a copy of Magento's "
                              "media/catalog/product structure. Each image is "
                              "checked here — if the file isn't found, that "
                              "image is skipped automatically (and reported) "
                              "instead of breaking the product's import.")
    parser.add_argument("--image-base-url", default=None,
                         help="Base URL where the (found) images will be "
                              "hosted, used to build the final image link. "
                              "Without --image-folder, any image path is "
                              "trusted as-is and prefixed with this URL.")
    parser.add_argument("--output", default="woo_output",
                        help="Output directory (default: woo_output)")
    args = parser.parse_args()

    OUTPUT_DIR = args.output
    SKIP_IMAGES = args.skip_images
    IMAGE_FOLDER = args.image_folder
    IMAGE_BASE_URL = args.image_base_url
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    main_log = os.path.join(OUTPUT_DIR, "migration_log.txt")
    log("═" * 60, main_log)
    log("Magento 2 → WooCommerce Migration", main_log)
    log(f"Output: {os.path.abspath(OUTPUT_DIR)}", main_log)

    counts = {}
    if args.customers:
        counts["customers"] = convert_customers(args.customers)
    if args.products:
        counts["products"]  = convert_products(args.products)
    if args.orders:
        counts["orders"]    = convert_orders(args.orders)

    if not counts:
        log("⚠️  No input files given. Use --products / --customers / --orders", main_log)
        parser.print_help()
        return

    log("─" * 60, main_log)
    log("📊 Summary:", main_log)
    for entity, n in counts.items():
        log(f"   {entity}: {n} rows", main_log)
    log("═" * 60, main_log)


if __name__ == "__main__":
    main()