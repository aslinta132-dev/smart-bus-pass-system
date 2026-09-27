"""
Smart Bus Pass - Database Setup Script
Run this ONCE to create database.db with all tables.
If you need to start fresh, delete database.db and run this again.
"""

import sqlite3

# Connect to (or create) the database file
connection = sqlite3.connect('database.db')
cursor = connection.cursor()

print("🔧 Creating tables...")

# ==========================================================
# TABLE 1: STUDENTS
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    reg_no TEXT UNIQUE NOT NULL,
    email TEXT UNIQUE NOT NULL,
    phone TEXT NOT NULL,
    department TEXT NOT NULL,
    year TEXT NOT NULL,
    password TEXT NOT NULL,
    photo_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
''')

# ==========================================================
# TABLE 2: ADMIN
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS admin (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL
)
''')

# ==========================================================
# TABLE 3: BUSES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS buses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bus_number TEXT UNIQUE NOT NULL,
    driver_name TEXT,
    capacity INTEGER,
    status TEXT DEFAULT 'Running'
)
''')

# ==========================================================
# TABLE 4: ROUTES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_code TEXT UNIQUE NOT NULL,
    route_name TEXT NOT NULL,
    bus_id INTEGER,
    total_time TEXT,
    status TEXT DEFAULT 'On Time',
    current_stop_index INTEGER DEFAULT 0,
    FOREIGN KEY (bus_id) REFERENCES buses (id)
)
''')

# ==========================================================
# TABLE 5: ROUTE STOPS (each stop belongs to a route, in order)
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS route_stops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id INTEGER NOT NULL,
    stop_name TEXT NOT NULL,
    stop_order INTEGER NOT NULL,
    arrival_time TEXT,
    FOREIGN KEY (route_id) REFERENCES routes (id)
)
''')

# ==========================================================
# TABLE 6: BUS PASS (applications + approved passes)
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS bus_pass (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    route_id INTEGER NOT NULL,
    boarding_point TEXT,
    duration TEXT,
    status TEXT DEFAULT 'Pending',
    qr_code_path TEXT,
    valid_till TEXT,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (student_id) REFERENCES students (id),
    FOREIGN KEY (route_id) REFERENCES routes (id)
)
''')

# ==========================================================
# TABLE 7: NOTICES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    details TEXT NOT NULL,
    posted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
''')

print("✅ All tables created!")

# ==========================================================
# INSERT SAMPLE DATA (so your app has something to show immediately)
# ==========================================================

print("🔧 Inserting sample data...")

# Sample admin account (username: admin / password: admin123)
cursor.execute('''
INSERT OR IGNORE INTO admin (username, password) VALUES (?, ?)
''', ('admin', 'admin123'))

# Sample buses
buses = [
    ('12', 'Suresh M.', 52, 'Running'),
    ('08', 'Ramesh V.', 45, 'Running'),
    ('21', 'Ganesh P.', 40, 'Maintenance')
]
cursor.executemany('''
INSERT OR IGNORE INTO buses (bus_number, driver_name, capacity, status) VALUES (?, ?, ?, ?)
''', buses)

# Sample routes (matching your Routes page demo data)
routes = [
    ('R-14', 'City Center Route', 1, '45 min', 'On Time', 2),
    ('R-22', 'North Campus Route', 2, '30 min', 'On Time', 1),
    ('R-08', 'South Gate Route', 3, '25 min', 'Delayed', 0)
]
cursor.executemany('''
INSERT OR IGNORE INTO routes (route_code, route_name, bus_id, total_time, status, current_stop_index)
VALUES (?, ?, ?, ?, ?, ?)
''', routes)

# Sample stops for R-14 (route_id = 1)
r14_stops = [
    (1, 'Main Gate', 1, '8:00 AM'),
    (1, 'Library Junction', 2, '8:07 AM'),
    (1, 'Green Park', 3, '8:15 AM'),
    (1, 'Tech Circle', 4, '8:22 AM'),
    (1, 'Old Market', 5, '8:30 AM'),
    (1, 'Riverside Road', 6, '8:38 AM'),
    (1, 'Central Mall', 7, '8:45 AM'),
    (1, 'City Center', 8, '8:53 AM')
]

# Sample stops for R-22 (route_id = 2)
r22_stops = [
    (2, 'Main Gate', 1, '8:00 AM'),
    (2, 'Hostel Block A', 2, '8:06 AM'),
    (2, 'Sports Complex', 3, '8:12 AM'),
    (2, 'North Junction', 4, '8:19 AM'),
    (2, 'Tech Park', 5, '8:25 AM'),
    (2, 'North Campus', 6, '8:30 AM')
]

# Sample stops for R-08 (route_id = 3)
r08_stops = [
    (3, 'Main Gate', 1, '8:00 AM'),
    (3, 'Admin Block', 2, '8:05 AM'),
    (3, 'Medical Center', 3, '8:12 AM'),
    (3, 'Housing Colony', 4, '8:18 AM'),
    (3, 'South Gate', 5, '8:25 AM')
]

all_stops = r14_stops + r22_stops + r08_stops
cursor.executemany('''
INSERT OR IGNORE INTO route_stops (route_id, stop_name, stop_order, arrival_time) VALUES (?, ?, ?, ?)
''', all_stops)

# Sample notice
cursor.execute('''
INSERT OR IGNORE INTO notices (title, details) VALUES (?, ?)
''', ('Route R-14 rescheduled', 'Departure time updated to 8:15 AM starting Monday.'))

# Save all changes
connection.commit()
connection.close()

print("✅ Sample data inserted!")
print("🎉 database.db is ready! You can now run app.py")