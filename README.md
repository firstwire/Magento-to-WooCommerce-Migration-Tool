We have created a free tool to convert Magento 2 store data into WooCommerce-compatible CSV format.
You can use this tool to convert your product, customer, and order data into CSV files ready for import — products go straight into WooCommerce's own back-office Import screen, while customers and orders are written in the exact format expected by the WebToffee Order, Coupon, Subscription Import Export plugin. Unlike some other platforms, WooCommerce does have a built-in CSV Import screen for Products — but it has no native importer at all for Customers or Orders, so those two always go in through a companion plugin instead.

Please see the detailed instructions at: **https://firstwireapp.com/blog/magento-2-to-woocommerce-migration-free-tool/**

See the code and guide below.

**Step 1 - Install Python (one-time setup)**

Python is the free program that runs the script. If you already have Python installed, skip to Step 2.

1. Go to python.org/downloads in your web browser.
2. Click the yellow "Download Python" button.
3. Open the downloaded file and run the installer.

**Important**

On the first install screen, tick the box that says
"Add Python to PATH" before clicking Install.

4. Click Install Now and wait for it to finish.

To check it worked, open your terminal (Command Prompt on Windows, Terminal on Mac) and type:
python --version

If you see a version number like "Python 3.12.0", you are ready for Step 2.

**Step 2 - Install the Required Add-on**

This script needs just one small library beyond Python's built-in tools: pandas, which handles all the CSV reading, writing, and data cleanup. Install it by typing:
pip install pandas

**Step 3 - Save Your Files in One Folder**

Create a new folder on your Desktop (for example, "Magento-to-WooCommerce").
Inside it, create another folder called "input" - this is where all your Magento export files will go.
Your folder structure should look like this:
Magento-to-WooCommerce/
magento_to_woo.py
input/
export_catalog_product.csv
magento_customers_main_import.csv
magento_orders_import.csv

Place magento_to_woo.py directly inside "Magento-to-WooCommerce", and place your Magento CSV exports inside the "input" folder:

• input/export_catalog_product.csv (your Magento product export - if migrating products; Magento Admin → System → Data Transfer → Export → Entity Type: Products, built in, no extra extension needed. Use the full export - the script needs columns like store_view_code, configurable_variations, and associated_skus to correctly build variable and grouped products.)

• input/magento_customers_main_import.csv (your Magento customer export - if migrating customers; Magento Admin → System → Data Transfer → Export → Entity Type: Customers → Main File, built in. The script recognizes column names across both Magento's native export format and a simplified format automatically, whether a field is called "email" or "Email", "firstname" or "Billing Firstname".)

• input/magento_orders_import.csv (your Magento order export - if migrating orders; use an order-export extension that includes line items, exporting one row per line item. The script looks for columns like "Order #", "Item SKU", "Item Name", "Qty Ordered", and "Item Price" repeated per row within the same order.)

You do not need all three files. Only include the ones you want to convert.

**Step 4 - Run the Script**

5. Open your terminal.
6. Navigate to the folder you created. For example:
cd Desktop/Magento-to-WooCommerce
7. Run the script by typing:

python magento_to_woo.py --products input/export_catalog_product.csv --out woo_products.csv (if you want to convert only products)

python magento_to_woo.py --customers input/magento_customers_main_import.csv --out woo_customers.csv (if you want to convert only customers)

python magento_to_woo.py --orders input/magento_orders_import.csv --out woo_orders.csv (if you want to convert only orders)

python magento_to_woo.py --products input/export_catalog_product.csv --customers input/magento_customers_main_import.csv --orders input/magento_orders_import.csv --output woo_output (if you want to convert all - products, customers, and orders - into one output folder)

One output format - CSV files matched field-for-field against WooCommerce's own Product CSV Importer columns for products, and against WebToffee's expected columns for customers and orders, so each screen auto-detects every field on upload.

Note on categories: Magento's nested category paths (like "Default Category/Plastics/Tackle Boxes") are automatically converted to WooCommerce's own ">" hierarchy notation (e.g. "Plastics > Tackle Boxes"), with the "Default Category" root stripped off, so the category tree is rebuilt automatically on import - no manual re-creation needed.

Optional extras for products:

--skip-images - leaves the Images column blank for every product; every skipped image is still listed in images_report.csv. Use this when your Magento media files (or a live Magento server to fetch them from) aren't available.

--image-folder - a local folder containing a copy of Magento's media/catalog/product structure; each image is checked here, and only ones that actually exist locally are included.

--image-base-url - the URL where the confirmed images will be hosted, used to build the final image link (used together with --image-folder).

No format choice needed for customers & orders columns themselves - the script automatically recognizes column names across both of Magento's export formats, whether a field is called "Email" or "email", "Name" or "firstname"/"lastname".

**Step 5 - Find Your Converted File(s)**

Once the script finishes, it creates the file(s) or folder you named with --output inside your project folder:
File Name | What It Contains
woo_products.csv | Your products - simple, variable, variation, and grouped rows, with categories, stock, and attributes, all as ready-to-import WooCommerce CSV rows
woo_customers.csv | Your customers, with billing/shipping details and a blank password (WordPress and Magento use different password-hashing schemes, so passwords can't be carried over as-is - WooCommerce prompts a fresh password reset instead)
woo_orders.csv | Your orders, one row each, with every line item packed into the line_item_1, line_item_2, ... format WebToffee expects
images_report.csv | One row per image path found in your Magento export, showing whether it was included or skipped, and why
*_log.txt / migration_log.txt | A plain-text log of what the script did for each file - rows loaded, rows skipped, and any warnings

**Step 6 - Import Into WooCommerce**

For products:

8. Log into WordPress Admin and go to Products → All Products → Import.
9. Upload woo_products.csv.
10. Because the file already uses WooCommerce's own column headers, the screen should auto-detect every field - just confirm the mapping and click Run the importer.

Import variation rows together with their variable (parent) product in the same file and the same import run - WooCommerce links them by matching SKU in the Parent column, so splitting them across separate imports will break the link. The same applies to grouped products and their Grouped products SKU list.

For customers and orders specifically, WooCommerce has no native Import screen at all, so both go through the WebToffee Order, Coupon, Subscription Import Export plugin instead:

Customers - install and activate the plugin, then go to WebToffee Import/Export(Pro) → Import → Post type: Customer, upload woo_customers.csv, and map columns as prompted.

Orders - go to WebToffee Import/Export(Pro) → Import → Post type: Order, upload woo_orders.csv, and on the mapping screen map each line_item_1, line_item_2, ... column to the "Line item" field type (each one already contains a complete name:...|sku:...|quantity:...|total:... value, so no further per-item mapping is needed).

In the last step (Advanced Options) of the order import, set "Link products using SKU instead of Product ID" to Yes. This tool leaves product_id blank in every line item and relies on SKU matching - skipping this setting is what causes every item to show as "Unknown Product" with $0 and quantity 0.

**Confirm It Worked**

11. In WordPress Admin, check Products, Users (Customers), and WooCommerce → Orders to confirm everything imported correctly - open a couple of orders and check that real product names, prices, and quantities show up (not "Unknown Product").

**Troubleshooting - Common Questions**

Problem - Solution

"python" is not recognized Reinstall Python and make sure to tick "Add Python to PATH"

FileNotFoundError: No such file or directory Make sure the CSV file is in the same folder structure as described in Step 3, and that you typed the correct path (including input/) in the command from Step 4

ModuleNotFoundError: No module named 'pandas' pip install pandas didn't run against the same Python your terminal uses. Try python -m pip install pandas instead

"Missing columns" in the log Your exported CSV doesn't include the columns this converter expects. Re-export making sure you used the full/main export, not a filtered subset

Products fail to import with "Unable to use image ..." Fixed - the script now skips unusable image paths automatically (and reports them in images_report.csv) instead of leaving broken relative paths in the CSV. Re-run the script with the latest version and re-import

Grouped products import with no child products linked Fixed - the script now populates the Grouped products column from Magento's associated_skus field. Re-run the script if you generated your CSV before this fix

Orders show "Unknown Product", $0.00, and quantity 0 Fixed - orders are now written in WebToffee's expected line_item_N pipe format instead of separate SKU/qty/price columns. Also double check "Link products using SKU instead of Product ID" is set to Yes during import (see Step 6)

"using parent values" warning for a variation A configurable product's variation list references a child SKU that isn't in the same products.csv. The variation still imports, but with the parent's price/stock instead of its own

"configurable with no variations, emitted as simple" The configurable_variations column was empty for that SKU in Magento, so there was nothing to build variations from - the product converts as a plain simple product instead

Duplicate SKU error on WooCommerce import The script already drops store-view-specific duplicate rows and standalone rows for variation children automatically - a duplicate usually means the same SKU appears twice elsewhere in your source export

Quantities show as "1000.0" instead of "1000" Update to the latest version of the script - older versions didn't coerce every numeric field for every line-item position

**Quick Reference - Every Time You Run It**

1. Open terminal in your project folder
2. Type: python magento_to_woo.py --products input/export_catalog_product.csv --customers input/magento_customers_main_import.csv --orders input/magento_orders_import.csv --output woo_output
3. Find your result in the woo_output folder (including images_report.csv)
4. Import woo_products.csv through WordPress Admin → Products → Import
5. Import woo_customers.csv and woo_orders.csv through the WebToffee plugin - mapping line_item_N columns to "Line item", and enabling "Link products using SKU instead of Product ID"
6. Check Products, Users, and Orders in WordPress Admin to confirm everything came through

That's it - no coding required. If you run into any issue not listed above, check that your CSV files were exported correctly from Magento and try again.

At FirstWire, we can do the complete migration and make sure that your new WooCommerce store is setup properly and optimized for Design, User Experience, Performance, SEO and CRO.

Please Contact Us for a custom proposal at https://firstwireapp.com/get-a-quotation/

You can also check our other WooCommerce Services at https://firstwireapp.com/e-commerce/woocommerce/
