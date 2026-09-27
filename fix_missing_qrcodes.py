"""
One-time repair script.
Generates QR codes for any bus passes that are marked 'Approved'
but don't have a QR code yet — this happens if a pass was approved
BEFORE the QR code feature was added to the project.

Run this ONCE:
    python fix_missing_qrcodes.py
"""

import sqlite3
import os
import qrcode

QR_FOLDER = os.path.join('static', 'qrcodes')

if not os.path.exists(QR_FOLDER):
    os.makedirs(QR_FOLDER)

conn = sqlite3.connect('database.db')
conn.row_factory = sqlite3.Row
cursor = conn.cursor()

# Find every approved pass that has no QR code saved yet
rows = cursor.execute('''
    SELECT id FROM bus_pass
    WHERE status = 'Approved' AND (qr_code_path IS NULL OR qr_code_path = '')
''').fetchall()

print(f"🔍 Found {len(rows)} approved pass(es) missing a QR code.")

# Change this if your Flask app runs on a different address/port
BASE_URL = 'http://127.0.0.1:5000'

for row in rows:
    pass_id = row['id']
    verify_url = f"{BASE_URL}/verify-pass/{pass_id}"

    # .convert('RGB') ensures the image saves in a format every PDF viewer
    # can display correctly (instead of the default black & white only mode)
    qr_image = qrcode.make(verify_url).convert('RGB')

    qr_filename = f'pass_{pass_id}.png'
    qr_image.save(os.path.join(QR_FOLDER, qr_filename))

    cursor.execute(
        "UPDATE bus_pass SET qr_code_path = ? WHERE id = ?",
        (f'qrcodes/{qr_filename}', pass_id)
    )
    print(f"  ✅ Generated QR code for pass ID {pass_id}")

conn.commit()
conn.close()

print("🎉 Done! Restart your Flask app and try downloading the PDF again.")