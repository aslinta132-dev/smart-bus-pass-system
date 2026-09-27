# SmartBus professional rebuild

SmartBus remains a Flask + SQLite application, but the interface is now organized as separate fast pages rather than one long dashboard. The new UI uses a restrained navy/cyan/blue system, smooth route-flow motion, animated toasts, responsive navigation, and reduced-motion support.

## Pages

Student pages: `/student/dashboard`, `/student/pass`, `/student/routes`, `/student/apply`, `/student/notices`, `/student/profile`, and `/student/settings`.

Admin pages: `/admin`, `/admin/applications`, `/admin/students`, `/admin/buses`, `/admin/routes`, `/admin/tracking`, `/admin/notices`, and `/admin/verification-history`.

Conductor pages: `/scan-pass` and `/verify-pass/<pass_id>`.

Driver page: `/driver/tracking`.

## Setup

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

Open `http://127.0.0.1:5000`.

The application performs an additive migration on startup. It preserves existing records, converts legacy plaintext passwords to bcrypt, and creates `bus_locations`, `verification_history`, and `notifications` when they are missing.

## GPS tracking

The driver page uses browser geolocation and posts to:

```text
POST /api/buses/<bus_id>/location
```

The request must include `X-Driver-Token`, matching the `SMARTBUS_DRIVER_TOKEN` environment variable. Admin sessions may also post updates for fallback/testing. Example JSON:

```json
{
  "latitude": 9.9312,
  "longitude": 76.2673,
  "speed": 24.5,
  "heading": 90,
  "accuracy": 5,
  "tracking_mode": "gps"
}
```

Student route pages poll the latest location record every five seconds. If no recent GPS record exists, the interface labels the route as database/admin mode rather than pretending it is live GPS. Browser GPS requires HTTPS when deployed to a phone.

## Default existing admin account

```text
Username: admin
Password: admin123
```

Change this account before a real deployment.
