#!/usr/bin/env python3
"""
Fetch weight and body composition data from Garmin Connect and update the dashboard.
Supports optional military-grade AES-256-GCM client-side encryption with password protection.
"""

import os
import sys
import json
import csv
import base64
import argparse
from datetime import datetime, date, timedelta
from pathlib import Path

# Paths
REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DOCS_DIR = REPO_ROOT / "docs"
JSON_DATA_FILE = DATA_DIR / "weight_history.json"
CSV_DATA_FILE = DATA_DIR / "weight_history.csv"


def get_default_start_date() -> str:
    """Returns September 1st of the current year (YYYY-09-01)."""
    current_year = datetime.now().year
    return f"{current_year}-09-01"


def parse_weight_entry(raw_entry: dict) -> dict:
    """Standardize a single raw entry from Garmin Connect body composition response."""
    raw_date = (
        raw_entry.get("calendarDate")
        or raw_entry.get("date")
        or raw_entry.get("startDate")
    )
    
    timestamp_ms = raw_entry.get("timestampGMT") or raw_entry.get("timestamp")
    if timestamp_ms:
        if timestamp_ms > 1e11:
            dt = datetime.fromtimestamp(timestamp_ms / 1000.0)
        else:
            dt = datetime.fromtimestamp(timestamp_ms)
        date_str = dt.strftime("%Y-%m-%d")
        time_str = dt.strftime("%H:%M:%S")
        timestamp_iso = dt.isoformat()
    elif raw_date:
        date_str = str(raw_date)[:10]
        time_str = str(raw_date)[11:19] if len(str(raw_date)) > 10 else "08:00:00"
        timestamp_iso = f"{date_str}T{time_str}"
    else:
        return None

    weight_raw = raw_entry.get("weight")
    if weight_raw is None:
        return None
    try:
        weight_val = float(weight_raw)
        weight_kg = round(weight_val / 1000.0 if weight_val > 500 else weight_val, 2)
    except (ValueError, TypeError):
        return None

    def parse_float(val, divisor=1.0):
        if val is None:
            return None
        try:
            return round(float(val) / divisor, 2)
        except (ValueError, TypeError):
            return None

    bmi = parse_float(raw_entry.get("bmi"))
    body_fat = parse_float(raw_entry.get("bodyFat"))
    body_water = parse_float(raw_entry.get("bodyWater"))
    
    bone_mass_raw = raw_entry.get("boneMass")
    bone_mass = None
    if bone_mass_raw is not None:
        try:
            bm = float(bone_mass_raw)
            bone_mass = round(bm / 1000.0 if bm > 200 else bm, 2)
        except (ValueError, TypeError):
            pass

    muscle_mass_raw = raw_entry.get("muscleMass")
    muscle_mass = None
    if muscle_mass_raw is not None:
        try:
            mm = float(muscle_mass_raw)
            muscle_mass = round(mm / 1000.0 if mm > 200 else mm, 2)
        except (ValueError, TypeError):
            pass

    visceral_fat = parse_float(raw_entry.get("visceralFat"))
    metabolic_age = parse_float(raw_entry.get("metabolicAge"))
    physique_rating = raw_entry.get("physiqueRating")

    return {
        "timestamp": timestamp_iso,
        "date": date_str,
        "time": time_str,
        "weight_kg": weight_kg,
        "weight_lbs": round(weight_kg * 2.20462, 2),
        "bmi": bmi,
        "body_fat_pct": body_fat,
        "body_water_pct": body_water,
        "bone_mass_kg": bone_mass,
        "muscle_mass_kg": muscle_mass,
        "visceral_fat": visceral_fat,
        "metabolic_age": metabolic_age,
        "physique_rating": physique_rating,
        "source": raw_entry.get("sourceType", "garmin")
    }


def decode_tokens_env() -> str | None:
    """Safely extract token JSON from environment variable (base64 or raw JSON)."""
    raw = (os.environ.get("GARMIN_TOKENS_BASE64") or os.environ.get("GARMINTOKENS") or "").strip()
    if not raw:
        return None
    if raw.startswith("{") and raw.endswith("}"):
        return raw
    try:
        b64 = raw
        missing = len(b64) % 4
        if missing:
            b64 += "=" * (4 - missing)
        decoded = base64.b64decode(b64.encode("utf-8")).decode("utf-8")
        if decoded.startswith("{") and decoded.endswith("}"):
            return decoded
    except Exception as e:
        print(f"Notice: Failed decoding token secret as base64: {e}")
    return None


def fetch_from_garmin(email: str, password: str, start_date_str: str, end_date_str: str) -> list:
    """Fetch weight data from Garmin Connect API using token restoration or credentials."""
    try:
        from garminconnect import Garmin
    except ImportError:
        print("ERROR: 'garminconnect' package is not installed. Run: pip install garminconnect")
        sys.exit(1)

    token_json = decode_tokens_env()
    garmin = Garmin(email, password)
    logged_in = False

    if token_json:
        print("Found session tokens, attempting token-based login...")
        try:
            garmin.login(tokenstore=token_json)
            logged_in = True
            print("✅ Successfully authenticated using session tokens (Cloudflare bypassed)!")
        except Exception as token_err:
            print(f"Notice: Token authentication failed: {token_err}")

    if not logged_in:
        if email and password:
            print(f"Falling back to credential login for '{email}'...")
            try:
                garmin.login()
                logged_in = True
                print("✅ Login with credentials successful!")
            except Exception as login_err:
                print(f"❌ Credential login failed: {login_err}")
                raise
        else:
            raise ValueError("No valid session tokens or GARMIN_EMAIL / GARMIN_PASSWORD provided.")

    start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d").date()

    print(f"Fetching body composition data from {start_dt} to {end_dt}...")
    
    entries = []
    current_start = start_dt
    while current_start <= end_dt:
        current_end = min(current_start + timedelta(days=29), end_dt)
        s_str = current_start.strftime("%Y-%m-%d")
        e_str = current_end.strftime("%Y-%m-%d")
        print(f"  Requesting range: {s_str} to {e_str}...")
        
        try:
            response = garmin.get_body_composition(s_str, e_str)
            if isinstance(response, dict):
                raw_list = (
                    response.get("dateWeightList")
                    or response.get("weightList")
                    or []
                )
                for item in raw_list:
                    parsed = parse_weight_entry(item)
                    if parsed:
                        entries.append(parsed)
            elif isinstance(response, list):
                for item in response:
                    parsed = parse_weight_entry(item)
                    if parsed:
                        entries.append(parsed)
        except Exception as err:
            print(f"  Warning: issue fetching chunk {s_str} to {e_str}: {err}")
            
        current_start = current_end + timedelta(days=1)

    print(f"Successfully retrieved {len(entries)} entries from Garmin Connect.")
    return entries


def load_existing_data() -> list:
    """Load existing weight records from data/weight_history.json if present."""
    if JSON_DATA_FILE.exists():
        try:
            with open(JSON_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception as e:
            print(f"Warning: Could not load existing data file: {e}")
    return []


def merge_and_process_data(existing_entries: list, new_entries: list) -> list:
    """Merge new entries with existing entries, deduplicate, calculate moving averages & deltas."""
    combined = {}
    for entry in existing_entries + new_entries:
        if not entry or not isinstance(entry, dict):
            continue
        key = entry.get("timestamp") or f"{entry.get('date')}_{entry.get('time')}"
        combined[key] = entry

    if not combined:
        return []

    # If real data is present, purge any mock data
    has_real_data = any(e.get("source") != "mock_generator" for e in combined.values())
    filtered_entries = [
        e for e in combined.values()
        if not (has_real_data and e.get("source") == "mock_generator")
    ]

    # Sort entries chronologically by date and time
    sorted_entries = sorted(
        filtered_entries,
        key=lambda x: (x.get("date", ""), x.get("time", "") or x.get("timestamp", ""))
    )

    processed = []
    first_weight = None

    for idx, item in enumerate(sorted_entries):
        w = item.get("weight_kg")
        if w is None:
            continue
            
        if first_weight is None:
            first_weight = w

        # 7-day rolling average
        start_7 = max(0, idx - 6)
        window_7 = [e["weight_kg"] for e in sorted_entries[start_7:idx + 1] if e.get("weight_kg") is not None]
        ma_7d = round(sum(window_7) / len(window_7), 2) if window_7 else w

        # 30-day rolling average
        start_30 = max(0, idx - 29)
        window_30 = [e["weight_kg"] for e in sorted_entries[start_30:idx + 1] if e.get("weight_kg") is not None]
        ma_30d = round(sum(window_30) / len(window_30), 2) if window_30 else w

        # Delta vs previous
        prev_w = sorted_entries[idx - 1]["weight_kg"] if idx > 0 else w
        change_prev = round(w - prev_w, 2)

        # Delta since start
        change_start = round(w - first_weight, 2)

        entry_copy = dict(item)
        entry_copy["ma_7d"] = ma_7d
        entry_copy["ma_30d"] = ma_30d
        entry_copy["change_prev_kg"] = change_prev
        entry_copy["change_from_start_kg"] = change_start
        processed.append(entry_copy)

    return processed


def save_data(entries: list):
    """Save records to JSON and CSV in data directory."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    with open(JSON_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2)
    print(f"Saved {len(entries)} records to {JSON_DATA_FILE}")

    if entries:
        headers = [
            "date", "time", "timestamp", "weight_kg", "weight_lbs", "ma_7d", "ma_30d",
            "change_prev_kg", "change_from_start_kg", "bmi", "body_fat_pct",
            "body_water_pct", "muscle_mass_kg", "bone_mass_kg", "visceral_fat",
            "metabolic_age", "physique_rating", "source"
        ]
        with open(CSV_DATA_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
            writer.writeheader()
            for r in entries:
                writer.writerow(r)
        print(f"Saved CSV export to {CSV_DATA_FILE}")

    docs_json = DOCS_DIR / "data.json"
    with open(docs_json, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2)


def compute_summary_stats(entries: list, target_weight_kg: float = None) -> dict:
    """Compute high-level summary metrics for dashboard cards."""
    if not entries:
        return {
            "has_data": False,
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC"),
        }

    latest = entries[-1]
    first = entries[0]
    
    weights = [e["weight_kg"] for e in entries if e.get("weight_kg") is not None]
    current_weight = latest["weight_kg"]
    initial_weight = first["weight_kg"]
    total_change = round(current_weight - initial_weight, 2)
    min_weight = min(weights)
    max_weight = max(weights)
    avg_weight = round(sum(weights) / len(weights), 2)

    change_7d = 0.0
    if len(entries) >= 7:
        change_7d = round(current_weight - entries[-7]["weight_kg"], 2)
    elif len(entries) > 1:
        change_7d = round(current_weight - entries[0]["weight_kg"], 2)

    change_30d = 0.0
    if len(entries) >= 30:
        change_30d = round(current_weight - entries[-30]["weight_kg"], 2)
    elif len(entries) > 1:
        change_30d = round(current_weight - entries[0]["weight_kg"], 2)

    target_info = None
    if target_weight_kg:
        dist_total = initial_weight - target_weight_kg
        dist_current = initial_weight - current_weight
        progress_pct = 0.0
        if dist_total != 0:
            progress_pct = max(0.0, min(100.0, round((dist_current / dist_total) * 100, 1)))
        target_info = {
            "target_kg": target_weight_kg,
            "remaining_kg": round(current_weight - target_weight_kg, 2),
            "progress_pct": progress_pct
        }

    return {
        "has_data": True,
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC"),
        "total_entries": len(entries),
        "start_date": first["date"],
        "latest_date": latest["date"],
        "latest_time": latest.get("time", ""),
        "current_weight_kg": current_weight,
        "current_weight_lbs": latest.get("weight_lbs", round(current_weight * 2.20462, 2)),
        "current_bmi": latest.get("bmi"),
        "current_body_fat": latest.get("body_fat_pct"),
        "current_muscle_mass": latest.get("muscle_mass_kg"),
        "current_body_water": latest.get("body_water_pct"),
        "ma_7d": latest.get("ma_7d", current_weight),
        "ma_30d": latest.get("ma_30d", current_weight),
        "total_change_kg": total_change,
        "change_7d_kg": change_7d,
        "change_30d_kg": change_30d,
        "min_weight_kg": min_weight,
        "max_weight_kg": max_weight,
        "avg_weight_kg": avg_weight,
        "target": target_info
    }


def encrypt_payload(data: dict, password: str) -> dict:
    """Encrypt payload using AES-GCM-256 and PBKDF2 with 100,000 iterations."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes

    salt = os.urandom(16)
    iv = os.urandom(12)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    key = kdf.derive(password.encode("utf-8"))
    aesgcm = AESGCM(key)
    plaintext = json.dumps(data).encode("utf-8")
    ciphertext = aesgcm.encrypt(iv, plaintext, None)

    return {
        "encrypted": True,
        "salt": base64.b64encode(salt).decode("utf-8"),
        "iv": base64.b64encode(iv).decode("utf-8"),
        "ciphertext": base64.b64encode(ciphertext).decode("utf-8"),
    }


def build_dashboard_html(entries: list, summary: dict, password: str | None = None):
    """Generate modern, responsive HTML dashboard in docs/index.html with optional encryption."""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    index_file = DOCS_DIR / "index.html"

    payload = {
        "entries": entries,
        "summary": summary
    }

    if password and password.strip():
        print("🔐 Encrypting dashboard data with AES-256-GCM...")
        encrypted_data = encrypt_payload(payload, password.strip())
        is_encrypted_js = "true"
        embedded_json = json.dumps(encrypted_data)
    else:
        is_encrypted_js = "false"
        embedded_json = json.dumps({"encrypted": False, "data": payload})

    html_content = f"""<!DOCTYPE html>
<html lang="it" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Garmin Weight & Health Analytics</title>
  
  <link rel="apple-touch-icon" href="icon.png" />
  <link rel="icon" type="image/png" href="icon-192.png" />
  <link rel="manifest" href="manifest.webmanifest" />
  <meta name="theme-color" content="#020617" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />

  <!-- Tailwind CSS -->
  <script src="https://cdn.tailwindcss.com"></script>
  <script>
    tailwind.config = {{
      darkMode: 'class',
      theme: {{
        extend: {{
          colors: {{
            brand: {{
              50: '#eef2ff',
              100: '#e0e7ff',
              400: '#818cf8',
              500: '#6366f1',
              600: '#4f46e5',
              700: '#4338ca',
            }},
            surface: {{
              800: '#1e293b',
              900: '#0f172a',
              950: '#020617',
            }}
          }}
        }}
      }}
    }}
  </script>
  
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/@sgratzl/chartjs-chart-boxplot@4.4.4/build/index.umd.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/hammerjs@2.0.8/hammer.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-zoom@2.2.0/dist/chartjs-plugin-zoom.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/lucide@latest/dist/umd/lucide.js"></script>

  <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap');
    body {{
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    }}
    .glass-card {{
      background: rgba(30, 41, 59, 0.75);
      backdrop-filter: blur(12px);
      border: 1px solid rgba(255, 255, 255, 0.08);
    }}
  </style>
</head>
<body class="bg-surface-950 text-slate-100 min-h-screen transition-colors duration-200 antialiased">
  
  <!-- LOCK SCREEN MODAL (When Encrypted) -->
  <div id="lockScreen" class="fixed inset-0 z-[100] flex items-center justify-center bg-surface-950/95 backdrop-blur-xl p-4 transition-all duration-300">
    <div class="glass-card w-full max-w-md p-8 rounded-3xl shadow-2xl border border-slate-700/60 text-center space-y-6">
      
      <!-- Lock screen language selector -->
      <div class="flex justify-end">
        <div class="bg-slate-900/80 p-1 rounded-lg flex items-center border border-slate-700 text-xs font-semibold space-x-0.5">
          <button id="lockLangBtnIt" onclick="setLanguage('it')" class="px-2 py-0.5 rounded-md bg-indigo-600 text-white transition">IT</button>
          <button id="lockLangBtnEn" onclick="setLanguage('en')" class="px-2 py-0.5 rounded-md text-slate-400 hover:text-white transition">EN</button>
          <button id="lockLangBtnEs" onclick="setLanguage('es')" class="px-2 py-0.5 rounded-md text-slate-400 hover:text-white transition">ES</button>
        </div>
      </div>

      <div class="w-16 h-16 mx-auto rounded-2xl bg-gradient-to-tr from-indigo-500 to-cyan-400 flex items-center justify-center shadow-lg shadow-indigo-500/30">
        <i data-lucide="lock" class="w-8 h-8 text-white"></i>
      </div>

      <div>
        <h2 class="text-2xl font-extrabold text-white" data-i18n="protectedArea">Area Protetta</h2>
        <p class="text-sm text-slate-400 mt-1" data-i18n="enterPassword">Inserisci la password per visualizzare i tuoi dati Garmin</p>
      </div>

      <form id="unlockForm" onsubmit="handleUnlock(event)" class="space-y-4">
        <div class="relative text-left">
          <input 
            type="password" 
            id="passwordInput" 
            placeholder="Password di sblocco" data-i18n-placeholder="passwordPlaceholder" 
            required
            autocomplete="current-password"
            class="w-full px-4 py-3.5 rounded-xl bg-slate-900/90 border border-slate-700 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20 text-white placeholder-slate-500 outline-none transition"
          />
          <button 
            type="button" 
            onclick="togglePasswordVisibility()" 
            class="absolute right-3.5 top-3.5 text-slate-400 hover:text-white"
          >
            <i data-lucide="eye" id="eyeIcon" class="w-5 h-5"></i>
          </button>
        </div>

        <div class="flex items-center justify-between text-xs text-slate-400 px-1">
          <label class="flex items-center space-x-2 cursor-pointer select-none">
            <input type="checkbox" id="rememberMeCheckbox" checked class="rounded bg-slate-800 border-slate-700 text-indigo-600 focus:ring-indigo-500" />
            <span data-i18n="rememberDevice">Ricorda su questo dispositivo</span>
          </label>
        </div>

        <div id="unlockError" class="text-xs text-rose-400 hidden font-medium" data-i18n="wrongPassword">
          Password errata. Riprova.
        </div>

        <button 
          type="submit" 
          id="unlockBtn"
          class="w-full py-3.5 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold transition shadow-lg shadow-indigo-600/30 flex items-center justify-center space-x-2"
        >
          <span data-i18n="unlockBtn">Sblocca Dashboard</span>
          <i data-lucide="arrow-right" class="w-4 h-4"></i>
        </button>
      </form>

      <p class="text-xs text-slate-500" data-i18n="lockFooter">Cifratura AES-256 &bull; Dati memorizzati in forma protetta</p>
    </div>
  </div>

  <!-- DASHBOARD WRAPPER -->
  <div id="dashboardContent" class="opacity-0 transition-opacity duration-300">
    
    <!-- Top Navigation Bar -->
    <header class="border-b border-slate-800 bg-surface-900/80 sticky top-0 z-50 backdrop-blur-md">
      <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between">
        <div class="flex items-center space-x-3">
          <div class="w-10 h-10 rounded-xl bg-gradient-to-tr from-indigo-500 to-cyan-400 flex items-center justify-center shadow-lg shadow-indigo-500/20">
            <i data-lucide="scale" class="w-5 h-5 text-white"></i>
          </div>
          <div>
            <h1 class="font-bold text-base sm:text-lg text-white leading-tight">Weight Analytics</h1>
            <p class="text-xs text-slate-400">Garmin Connect</p>
          </div>
        </div>

        <div class="flex items-center space-x-2 sm:space-x-3">
          <!-- Sync Button (Direct 1-Click to GitHub Actions) -->
          <a 
            href="https://github.com/lucacozzuto/my_weight/actions/workflows/fetch_and_publish.yml" 
            target="_blank"
            id="btnSyncNow" 
            title="Avvia sincronizzazione su GitHub Actions" data-i18n-title="syncTitle"
            class="flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-semibold text-xs transition shadow-sm"
          >
            <i data-lucide="refresh-cw" id="syncIcon" class="w-3.5 h-3.5"></i>
            <span data-i18n="sync">Sincronizza</span>
            <i data-lucide="external-link" class="w-3 h-3 text-indigo-300"></i>
          </a>

          <!-- Language Selector -->
          <div class="bg-slate-800 p-1 rounded-lg flex items-center border border-slate-700 text-xs font-semibold space-x-0.5">
            <button id="langBtnIt" onclick="setLanguage('it')" class="px-2 py-1 rounded-md bg-indigo-600 text-white transition">IT</button>
            <button id="langBtnEn" onclick="setLanguage('en')" class="px-2 py-1 rounded-md text-slate-400 hover:text-white transition">EN</button>
            <button id="langBtnEs" onclick="setLanguage('es')" class="px-2 py-1 rounded-md text-slate-400 hover:text-white transition">ES</button>
          </div>

          <!-- Unit Toggle -->
          <div class="bg-slate-800 p-1 rounded-lg flex items-center border border-slate-700 text-xs font-semibold">
            <button id="btnKg" onclick="setUnit('kg')" class="px-2.5 py-1 rounded-md bg-indigo-600 text-white transition">kg</button>
            <button id="btnLbs" onclick="setUnit('lbs')" class="px-2.5 py-1 rounded-md text-slate-400 hover:text-white transition">lbs</button>
          </div>

          <!-- Lock / Logout button -->
          <button onclick="lockDashboard()" title="Blocca Dashboard" data-i18n-title="lockTitle" class="p-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700 transition">
            <i data-lucide="lock" class="w-4 h-4"></i>
          </button>
        </div>
      </div>
    </header>

    <!-- Main Container -->
    <main class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 sm:py-8 space-y-6 sm:space-y-8">

      <!-- Metric Stat Cards Grid -->
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-6">
        
        <!-- Current Weight Card -->
        <div class="glass-card rounded-2xl p-4 sm:p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <span class="text-xs font-medium uppercase tracking-wider text-slate-400">
              <span data-i18n="currentWeight">Peso Attuale</span> <span id="statWeightDate" class="text-indigo-400 font-semibold normal-case ml-1"></span>
            </span>
            <div class="p-1.5 bg-indigo-500/10 text-indigo-400 rounded-lg">
              <i data-lucide="activity" class="w-4 h-4"></i>
            </div>
          </div>
          <div class="mt-2 sm:mt-3 flex items-baseline space-x-2">
            <span id="statCurrentWeight" class="text-2xl sm:text-3xl font-extrabold tracking-tight text-white">--</span>
            <span id="statUnit1" class="text-xs sm:text-sm font-medium text-slate-400">kg</span>
          </div>
          <div class="mt-2 flex items-center text-xs space-x-1">
            <span class="text-slate-400" data-i18n="fromStart">Da inizio:</span>
            <span id="statTotalChange" class="font-semibold">--</span>
          </div>
        </div>

        <!-- 7-Day Trend Card -->
        <div class="glass-card rounded-2xl p-4 sm:p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <span class="text-xs font-medium uppercase tracking-wider text-slate-400" data-i18n="ma7">Media 7 Giorni</span>
            <div class="p-1.5 bg-cyan-500/10 text-cyan-400 rounded-lg">
              <i data-lucide="trending-down" class="w-4 h-4"></i>
            </div>
          </div>
          <div class="mt-2 sm:mt-3 flex items-baseline space-x-2">
            <span id="stat7dAvg" class="text-2xl sm:text-3xl font-extrabold tracking-tight text-white">--</span>
            <span id="statUnit2" class="text-xs sm:text-sm font-medium text-slate-400">kg</span>
          </div>
          <div class="mt-2 flex items-center text-xs space-x-1">
            <span class="text-slate-400" data-i18n="delta7d">Delta 7g:</span>
            <span id="stat7dChange" class="font-semibold">--</span>
          </div>
        </div>

        <!-- 30-Day Trend Card -->
        <div class="glass-card rounded-2xl p-4 sm:p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <span class="text-xs font-medium uppercase tracking-wider text-slate-400" data-i18n="weeklyMedDiff" data-i18n-title="weeklyMedTitle" title="Mediana settimana in corso − mediana prima settimana">Δ Mediane Sett.</span>
            <div class="p-1.5 bg-emerald-500/10 text-emerald-400 rounded-lg">
              <i data-lucide="calendar" class="w-4 h-4"></i>
            </div>
          </div>
          <div class="mt-2 sm:mt-3 flex items-baseline space-x-2">
            <span id="stat30dChange" class="text-2xl sm:text-3xl font-extrabold tracking-tight text-white">--</span>
            <span id="statUnit3" class="text-xs sm:text-sm font-medium text-slate-400">kg</span>
            <span id="statMedWeeks" class="text-xs font-medium text-slate-400"></span>
          </div>
          <div class="mt-2 flex items-center text-xs space-x-1">
            <span class="text-slate-400" data-i18n="minMax">Min/Max:</span>
            <span id="statMinMax" class="text-slate-300 font-medium">--</span>
          </div>
        </div>

        <!-- Body Composition / BMI Card -->
        <div class="glass-card rounded-2xl p-4 sm:p-5 shadow-sm">
          <div class="flex items-center justify-between">
            <span class="text-xs font-medium uppercase tracking-wider text-slate-400" data-i18n="composition">Composizione</span>
            <div class="p-1.5 bg-purple-500/10 text-purple-400 rounded-lg">
              <i data-lucide="heart-pulse" class="w-4 h-4"></i>
            </div>
          </div>
          <div class="mt-2 sm:mt-3 flex items-baseline space-x-3">
            <div>
              <span class="text-[10px] text-slate-400 block">BMI</span>
              <span id="statBMI" class="text-xl sm:text-2xl font-bold text-white">--</span>
            </div>
            <div class="border-l border-slate-700 pl-3">
              <span class="text-[10px] text-slate-400 block" data-i18n="fat">Grasso</span>
              <span id="statBodyFat" class="text-xl sm:text-2xl font-bold text-white">--</span>
            </div>
          </div>
          <div class="mt-2 text-[11px] text-slate-400 flex items-center justify-between">
            <span><span data-i18n="muscle">Muscolo</span>: <span id="statMuscle" class="text-slate-200 font-semibold">--</span></span>
            <span><span data-i18n="water">Acqua</span>: <span id="statWater" class="text-slate-200 font-semibold">--</span></span>
          </div>
        </div>

      </div>

      <!-- Main Chart Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-4 sm:pb-6 border-b border-slate-800">
          <div>
            <h2 class="text-base sm:text-lg font-bold text-white" data-i18n="weightProgression">Progressione del Peso & Medie Mobili</h2>
            <p class="text-xs text-slate-400 mt-0.5" data-i18n="morningTrend">Misurazioni mattutine e linea di tendenza</p>
          </div>

          <!-- Time Range Filters -->
          <div class="flex items-center bg-slate-900/90 p-1 rounded-xl border border-slate-800 text-xs font-medium space-x-1 self-start sm:self-auto">
            <button onclick="setTimeRange('7d')" id="btnRange7d" data-i18n="range7d" class="px-2.5 sm:px-3 py-1.5 rounded-lg text-slate-400 hover:text-white transition">7G</button>
            <button onclick="setTimeRange('30d')" id="btnRange30d" data-i18n="range30d" class="px-2.5 sm:px-3 py-1.5 rounded-lg text-slate-400 hover:text-white transition">30G</button>
            <button onclick="setTimeRange('90d')" id="btnRange90d" data-i18n="range90d" class="px-2.5 sm:px-3 py-1.5 rounded-lg text-slate-400 hover:text-white transition">3M</button>
            <button onclick="setTimeRange('all')" id="btnRangeAll" data-i18n="rangeAll" class="px-2.5 sm:px-3 py-1.5 rounded-lg bg-indigo-600 text-white transition">Tutto</button>
          </div>
        </div>

        <!-- Prominent Diet Filter Bar -->
        <div class="mt-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 bg-indigo-950/40 p-3.5 rounded-xl border border-indigo-500/30 text-xs">
          <div class="flex items-center space-x-2">
            <span class="p-1.5 bg-indigo-500/20 text-indigo-400 rounded-lg">
              <i data-lucide="calendar" class="w-4 h-4"></i>
            </span>
            <div>
              <span class="text-white font-bold block text-xs sm:text-sm" data-i18n="dietTitle">Inizio Dieta / Analisi</span>
              <span class="text-[11px] text-slate-400 block" data-i18n="dietSubtitle">Escludi pesate precedenti dal calcolo mediane & grafici</span>
            </div>
          </div>
          
          <div class="flex items-center space-x-2 flex-wrap gap-y-2">
            <input 
              type="date" 
              id="dietStartDateInput" 
              onchange="setDietStartDate(this.value)" 
              class="bg-slate-900 border border-indigo-400/50 focus:border-indigo-400 rounded-lg px-3 py-1.5 text-white font-semibold text-xs outline-none shadow-inner"
              style="color-scheme: dark;"
            />
            <button 
              onclick="resetDietStartDate()" 
              id="btnDietReset"
              title="Mostra tutti i dati storici"
              data-i18n="dietReset"
              data-i18n-title="dietResetTitle"
              class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700 font-medium text-xs transition"
            >Mostra Tutto</button>
          </div>
        </div>

        <!-- Goal & Forecast Control Bar -->
        <div class="mt-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 bg-slate-900/70 p-3 rounded-xl border border-slate-800 text-xs">
          <div class="flex items-center space-x-2.5 flex-wrap gap-y-1.5">
            <span class="text-amber-400 font-semibold flex items-center space-x-1.5">
              <i data-lucide="target" class="w-4 h-4"></i>
              <span data-i18n="goal">Obiettivo:</span>
            </span>
            <div class="flex items-center space-x-1">
              <input 
                type="number" 
                step="0.5" 
                id="targetWeightInput" 
                value="80.0" 
                onchange="setTargetWeight(this.value)" 
                class="w-16 bg-slate-800 border border-slate-700 focus:border-amber-500 rounded px-2 py-0.5 text-amber-300 font-bold text-center text-xs outline-none transition" 
              />
              <span id="targetUnitLabel" class="text-slate-400 font-medium">kg</span>
            </div>
            <span class="text-slate-600 hidden sm:inline">&bull;</span>
            <span class="text-slate-300" id="targetDistWrapper">Distanza: <strong id="targetDistVal" class="text-amber-300 font-bold">--</strong></span>
          </div>

          <div class="flex items-center space-x-2">
            <span class="text-cyan-400 font-semibold flex items-center space-x-1">
              <i data-lucide="sparkles" class="w-4 h-4"></i>
              <span data-i18n="forecastMa7">Forecast Media 7G:</span>
            </span>
            <span id="forecastDateBadge" class="px-2.5 py-1 rounded-lg bg-cyan-500/10 text-cyan-300 border border-cyan-500/20 font-bold">
              Calcolo...
            </span>
          </div>
        </div>

        <div class="mt-4 sm:mt-6 relative h-[320px] sm:h-[380px] w-full">
          <!-- Floating dismiss tooltip chip -->
          <button 
            id="btnDismissTooltip" 
            onclick="dismissChartTooltip()" 
            class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
            <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
          </button>
          <!-- Reset Zoom button -->
          <button 
            id="btnResetZoom" 
            onclick="resetWeightChartZoom()" 
            class="hidden absolute top-2 left-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-indigo-600/90 hover:bg-indigo-500 text-white rounded-lg border border-indigo-400/40 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="rotate-ccw" class="w-3.5 h-3.5"></i>
            <span data-i18n="resetZoom">Reset Zoom</span>
          </button>
          <canvas id="weightChart"></canvas>
        </div>
      </div>

      <!-- Weekly Box Plot Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 sm:pb-4 border-b border-slate-800">
          <div>
            <h3 class="font-bold text-white text-base sm:text-lg flex items-center space-x-2">
              <span data-i18n="boxplotTitle">Distribuzione Settimanale (Box Plot)</span>
            </h3>
            <p class="text-xs text-slate-400 mt-0.5" data-i18n="boxplotSub">Mediana, quartili (Q1/Q3), min/max, oscillazione e singole pesate per ogni settimana</p>
          </div>
          <div class="flex items-center space-x-2 self-start sm:self-auto flex-wrap gap-y-1">
            <span id="boxplotRangeBadge" class="text-xs px-2.5 py-1 rounded-full bg-indigo-500/10 text-indigo-300 border border-indigo-500/20 font-medium">
              Oscillazione media: calcolo...
            </span>
            <div class="flex items-center space-x-1 bg-slate-900/90 border border-slate-700/80 rounded-xl p-1 text-xs">
              <button id="btnPrevBoxplotWeeks" onclick="changeBoxplotPage(-1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane precedenti">
                <span data-i18n="btnPrevWeeks">◀ Prec</span>
              </button>
              <span id="boxplotPageIndicator" class="px-2 py-1 text-cyan-400 font-mono font-semibold text-[11px]"></span>
              <button id="btnNextBoxplotWeeks" onclick="changeBoxplotPage(1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane successive">
                <span data-i18n="btnNextWeeks">Succ ▶</span>
              </button>
              <button id="btnToggleAllBoxplotWeeks" onclick="toggleBoxplotAllWeeks()" class="ml-1 px-2.5 py-1 rounded-lg bg-indigo-600/30 hover:bg-indigo-600 text-indigo-300 hover:text-white transition font-semibold text-[11px] border border-indigo-500/30">
                <span data-i18n="btnAllWeeks">Tutte</span>
              </button>
            </div>
          </div>
        </div>
        <div class="mt-4 sm:mt-6 relative h-[320px] sm:h-[360px] w-full">
          <!-- Floating dismiss tooltip chip -->
          <button 
            id="btnDismissTooltipBoxplot" 
            onclick="dismissChartTooltip('weeklyBoxplot')" 
            class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
            <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
          </button>
          <canvas id="weeklyBoxplotChart"></canvas>
        </div>
      </div>

      <!-- Body Composition Chart Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
        <div class="flex items-center justify-between pb-3 border-b border-slate-800">
          <div>
            <h3 class="font-bold text-white text-sm sm:text-base" data-i18n="compTitle">Composizione Corporea nel Tempo</h3>
            <p class="text-xs text-slate-400" data-i18n="compSub">Grasso % e Acqua %</p>
          </div>
          <div class="p-1.5 bg-purple-500/10 text-purple-400 rounded-lg">
            <i data-lucide="pie-chart" class="w-4 h-4"></i>
          </div>
        </div>
        <div class="mt-4 relative h-[240px] sm:h-[260px] w-full">
          <!-- Floating dismiss tooltip chip -->
          <button 
            id="btnDismissTooltipComp" 
            onclick="dismissChartTooltip('composition')" 
            class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
            <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
          </button>
          <canvas id="compositionChart"></canvas>
        </div>
      </div>

      <!-- Data Table Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
        <div class="flex items-center justify-between pb-3 border-b border-slate-800">
          <div>
            <h3 class="font-bold text-white text-sm sm:text-base" data-i18n="tableHeaderTitle">Storico Pesate</h3>
            <p class="text-xs text-slate-400" data-i18n="tableHeaderSub">Dati a partire da inizio dieta / analisi (scorri per visualizzare tutto lo storico)</p>
          </div>
          <div class="flex items-center space-x-2">
            <span class="text-xs px-2.5 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300 font-semibold" id="tableCount"></span>
            
            <!-- Download Dropdown -->
            <div class="relative inline-block text-left">
              <button 
                id="btnDownloadToggle"
                onclick="toggleDownloadMenu()" 
                class="flex items-center space-x-1.5 px-2.5 py-1 rounded-lg bg-indigo-600/80 hover:bg-indigo-600 text-white font-medium text-xs transition border border-indigo-400/30 shadow-sm"
                data-i18n-title="downloadDataTitle"
                title="Scarica dati pesate"
              >
                <i data-lucide="download" class="w-3.5 h-3.5"></i>
                <span data-i18n="downloadData">Scarica Dati</span>
                <i data-lucide="chevron-down" class="w-3 h-3 text-indigo-200"></i>
              </button>
              
              <div 
                id="downloadMenuDropdown" 
                class="hidden absolute right-0 mt-1.5 w-36 rounded-xl bg-slate-900 border border-slate-700 shadow-2xl py-1 z-30 backdrop-blur-md"
              >
                <button 
                  onclick="downloadData('csv')" 
                  class="w-full text-left px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 hover:text-white flex items-center space-x-2 transition"
                >
                  <i data-lucide="file-spreadsheet" class="w-3.5 h-3.5 text-emerald-400"></i>
                  <span>CSV</span>
                </button>
                <button 
                  onclick="downloadData('json')" 
                  class="w-full text-left px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 hover:text-white flex items-center space-x-2 transition"
                >
                  <i data-lucide="file-code" class="w-3.5 h-3.5 text-cyan-400"></i>
                  <span>JSON</span>
                </button>
              </div>
            </div>
          </div>
        </div>

        <div class="overflow-x-auto overflow-y-auto max-h-[380px] sm:max-h-[440px] mt-4 rounded-xl border border-slate-800/80">
          <table class="w-full text-left text-xs sm:text-sm text-slate-300 whitespace-nowrap">
            <thead class="text-[11px] uppercase bg-slate-900/95 text-slate-400 border-b border-slate-800 sticky top-0 z-10 backdrop-blur-md">
              <tr>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColDate">Data</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColTime">Ora</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColWeight">Peso</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColDailyDiff">Diff. Giornaliera</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColMa7">Media 7g</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColBmi">BMI</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColFat">Grasso %</th>
                <th class="py-2.5 px-3 font-semibold" data-i18n="tableColMuscle">Muscolo</th>
              </tr>
            </thead>
            <tbody id="dataTableBody" class="divide-y divide-slate-800/60 bg-slate-950/20">
            </tbody>
          </table>
        </div>
      </div>

      <!-- Stima Massa Grassa & Massa Muscolare Section -->
      <div class="space-y-6">
        
        <!-- Cards Grid (Fat & Muscle) -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">

          <!-- Stima Massa Grassa Persa Card -->
          <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm border border-indigo-500/20 bg-gradient-to-r from-indigo-950/40 via-surface-900/60 to-purple-950/40">
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
              <div class="flex items-center space-x-3">
                <div class="p-2.5 bg-indigo-500/20 text-indigo-400 rounded-xl border border-indigo-500/30">
                  <i data-lucide="flame" class="w-5 h-5 sm:w-6 sm:h-6"></i>
                </div>
                <div>
                  <div class="flex items-center space-x-2 flex-wrap gap-y-1">
                    <h3 class="font-bold text-white text-sm sm:text-base" data-i18n="fatLossTitle">Stima Massa Grassa Persa</h3>
                    <span id="fatLossPeriodTag" class="text-[10px] px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-300 border border-indigo-500/30 font-medium">Inizializzazione...</span>
                  </div>
                  <p class="text-[11px] text-slate-400 mt-0.5" data-i18n="fatLossSub">Mediana Peso × Mediana Grasso %</p>
                </div>
              </div>

              <div class="flex items-center bg-slate-900/90 px-3 py-2 rounded-xl border border-slate-700/60 space-x-2 sm:space-x-3 self-start sm:self-auto font-mono text-xs">
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" data-i18n="firstWeek">1ª Sett.</span>
                  <span id="fatStartDateRange" class="text-[9px] text-slate-500 block font-sans">--</span>
                  <span id="fatStartVal" class="font-bold text-slate-200 text-xs sm:text-sm mt-0.5 block">--</span>
                </div>
                <span class="text-slate-500 text-sm font-bold">−</span>
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" id="fatCurrLabel" data-i18n="weekUsed">Sett. Usata</span>
                  <span id="fatCurrDateRange" class="text-[9px] text-cyan-400 block font-sans font-medium">--</span>
                  <span id="fatCurrVal" class="font-bold text-slate-200 text-xs sm:text-sm mt-0.5 block">--</span>
                </div>
                <span class="text-slate-500 text-sm font-bold">=</span>
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" data-i18n="diff">Diff.</span>
                  <span id="fatDiffDesc" class="text-[9px] text-slate-500 block font-sans">--</span>
                  <span id="fatDiffVal" class="font-extrabold text-xs sm:text-sm text-emerald-400 mt-0.5 block">--</span>
                </div>
              </div>
            </div>
          </div>

          <!-- Stima Massa Muscolare Card -->
          <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm border border-cyan-500/20 bg-gradient-to-r from-cyan-950/40 via-surface-900/60 to-blue-950/40">
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
              <div class="flex items-center space-x-3">
                <div class="p-2.5 bg-cyan-500/20 text-cyan-400 rounded-xl border border-cyan-500/30">
                  <i data-lucide="dumbbell" class="w-5 h-5 sm:w-6 sm:h-6"></i>
                </div>
                <div>
                  <div class="flex items-center space-x-2 flex-wrap gap-y-1">
                    <h3 class="font-bold text-white text-sm sm:text-base" data-i18n="muscleTitle">Variazione Massa Muscolare</h3>
                    <span id="musclePeriodTag" class="text-[10px] px-2 py-0.5 rounded-full bg-cyan-500/20 text-cyan-300 border border-cyan-500/30 font-medium">Inizializzazione...</span>
                  </div>
                  <p class="text-[11px] text-slate-400 mt-0.5" data-i18n="muscleSub">Mediana Massa Muscolare (kg)</p>
                </div>
              </div>

              <div class="flex items-center bg-slate-900/90 px-3 py-2 rounded-xl border border-slate-700/60 space-x-2 sm:space-x-3 self-start sm:self-auto font-mono text-xs">
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" data-i18n="firstWeek">1ª Sett.</span>
                  <span id="muscleStartDateRange" class="text-[9px] text-slate-500 block font-sans">--</span>
                  <span id="muscleStartVal" class="font-bold text-slate-200 text-xs sm:text-sm mt-0.5 block">--</span>
                </div>
                <span class="text-slate-500 text-sm font-bold">vs</span>
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" id="muscleCurrLabel" data-i18n="weekUsed">Sett. Usata</span>
                  <span id="muscleCurrDateRange" class="text-[9px] text-cyan-400 block font-sans font-medium">--</span>
                  <span id="muscleCurrVal" class="font-bold text-slate-200 text-xs sm:text-sm mt-0.5 block">--</span>
                </div>
                <span class="text-slate-500 text-sm font-bold">=</span>
                <div class="text-left">
                  <span class="text-[9px] uppercase text-slate-400 block font-sans font-semibold" data-i18n="diff">Diff.</span>
                  <span id="muscleDiffDesc" class="text-[9px] text-slate-500 block font-sans">--</span>
                  <span id="muscleDiffVal" class="font-extrabold text-xs sm:text-sm text-cyan-400 mt-0.5 block">--</span>
                </div>
              </div>
            </div>
          </div>

        </div>

        <!-- Charts Grid (Fat & Muscle) -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">

          <!-- Weekly Fat Mass Trend Chart Card -->
          <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 sm:pb-4 border-b border-slate-800">
              <div>
                <h3 class="font-bold text-white text-sm sm:text-base flex items-center space-x-2">
                  <span data-i18n="fatProgTitle">Progressione Massa Grassa Stimata</span>
                </h3>
                <p class="text-xs text-slate-400 mt-0.5" data-i18n="fatProgSub">Stima in kg (Mediana Peso × Mediana Grasso %)</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full bg-purple-500/10 text-purple-400 border border-purple-500/20 font-medium self-start sm:self-auto" data-i18n="fatBiaBadge">
                Mediana BIA
              </span>
            </div>
            <div class="mt-4 sm:mt-6 relative h-[260px] sm:h-[290px] w-full">
              <!-- Floating dismiss tooltip chip -->
              <button 
                id="btnDismissTooltipFat" 
                onclick="dismissChartTooltip('weeklyFatLoss')" 
                class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
              >
                <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
                <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
              </button>
              <canvas id="weeklyFatLossChart"></canvas>
            </div>
          </div>

          <!-- Weekly Muscle Mass Trend Chart Card -->
          <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm">
            <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 sm:pb-4 border-b border-slate-800">
              <div>
                <h3 class="font-bold text-white text-sm sm:text-base flex items-center space-x-2">
                  <span data-i18n="muscleProgTitle">Progressione Massa Muscolare</span>
                </h3>
                <p class="text-xs text-slate-400 mt-0.5" data-i18n="muscleProgSub">Mediana della massa muscolare (kg) per settimana</p>
              </div>
              <span class="text-xs px-2.5 py-1 rounded-full bg-cyan-500/10 text-cyan-400 border border-cyan-500/20 font-medium self-start sm:self-auto" data-i18n="muscleIndexBadge">
                Index Scale
              </span>
            </div>
            <div class="mt-4 sm:mt-6 relative h-[260px] sm:h-[290px] w-full">
              <!-- Floating dismiss tooltip chip -->
              <button 
                id="btnDismissTooltipMuscle" 
                onclick="dismissChartTooltip('weeklyMuscle')" 
                class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
              >
                <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
                <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
              </button>
              <canvas id="weeklyMuscleChart"></canvas>
            </div>
          </div>

        </div>

      </div>

    
      <!-- Weekly Fat Mass Box Plot Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm border border-purple-500/20 bg-gradient-to-r from-purple-950/20 via-surface-900/60 to-indigo-950/20">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 sm:pb-4 border-b border-slate-800">
          <div>
            <h3 class="font-bold text-white text-base sm:text-lg flex items-center space-x-2">
              <span data-i18n="fatBoxplotTitle">Distribuzione Settimanale Massa Grassa (Box Plot)</span>
            </h3>
            <p class="text-xs text-slate-400 mt-0.5" data-i18n="fatBoxplotSub">Mediana, quartili (Q1/Q3), min/max e oscillazione della massa grassa stimata (kg)</p>
          </div>
          <div class="flex items-center space-x-2 self-start sm:self-auto flex-wrap gap-y-1">
            <span id="fatBoxplotRangeBadge" class="text-xs px-2.5 py-1 rounded-full bg-purple-500/10 text-purple-300 border border-purple-500/20 font-medium">
              Oscillazione media: calcolo...
            </span>
            <div class="flex items-center space-x-1 bg-slate-900/90 border border-slate-700/80 rounded-xl p-1 text-xs">
              <button id="btnPrevFatBoxplotWeeks" onclick="changeFatBoxplotPage(-1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane precedenti">
                <span data-i18n="btnPrevWeeks">◀ Prec</span>
              </button>
              <span id="fatBoxplotPageIndicator" class="px-2 py-1 text-purple-400 font-mono font-semibold text-[11px]"></span>
              <button id="btnNextFatBoxplotWeeks" onclick="changeFatBoxplotPage(1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane successive">
                <span data-i18n="btnNextWeeks">Succ ▶</span>
              </button>
              <button id="btnToggleAllFatBoxplotWeeks" onclick="toggleFatBoxplotAllWeeks()" class="ml-1 px-2.5 py-1 rounded-lg bg-purple-600/30 hover:bg-purple-600 text-purple-300 hover:text-white transition font-semibold text-[11px] border border-purple-500/30">
                <span data-i18n="btnAllWeeks">Tutte</span>
              </button>
            </div>
          </div>
        </div>
        <div class="mt-4 sm:mt-6 relative h-[320px] sm:h-[360px] w-full">
          <!-- Floating dismiss tooltip chip -->
          <button 
            id="btnDismissTooltipFatBoxplot" 
            onclick="dismissChartTooltip('weeklyFatBoxplot')" 
            class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
            <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
          </button>
          <canvas id="weeklyFatBoxplotChart"></canvas>
        </div>
      </div>

      <!-- Weekly Visceral Fat Box Plot Section -->
      <div class="glass-card rounded-2xl p-4 sm:p-6 shadow-sm border border-amber-500/20 bg-gradient-to-r from-amber-950/20 via-surface-900/60 to-orange-950/20">
        <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 sm:pb-4 border-b border-slate-800">
          <div>
            <h3 class="font-bold text-white text-base sm:text-lg flex items-center space-x-2">
              <span data-i18n="visceralBoxplotTitle">Distribuzione Settimanale Grasso Viscerale (Box Plot)</span>
            </h3>
            <p class="text-xs text-slate-400 mt-0.5" data-i18n="visceralBoxplotSub">Mediana, quartili (Q1/Q3), min/max e oscillazione dell'indice di grasso viscerale</p>
          </div>
          <div class="flex items-center space-x-2 self-start sm:self-auto flex-wrap gap-y-1">
            <span id="visceralBoxplotRangeBadge" class="text-xs px-2.5 py-1 rounded-full bg-amber-500/10 text-amber-300 border border-amber-500/20 font-medium">
              Oscillazione media: calcolo...
            </span>
            <div class="flex items-center space-x-1 bg-slate-900/90 border border-slate-700/80 rounded-xl p-1 text-xs">
              <button id="btnPrevVisceralBoxplotWeeks" onclick="changeVisceralBoxplotPage(-1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane precedenti">
                <span data-i18n="btnPrevWeeks">◀ Prec</span>
              </button>
              <span id="visceralBoxplotPageIndicator" class="px-2 py-1 text-amber-400 font-mono font-semibold text-[11px]"></span>
              <button id="btnNextVisceralBoxplotWeeks" onclick="changeVisceralBoxplotPage(1)" class="px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-white transition font-medium flex items-center space-x-1" title="Settimane successive">
                <span data-i18n="btnNextWeeks">Succ ▶</span>
              </button>
              <button id="btnToggleAllVisceralBoxplotWeeks" onclick="toggleVisceralBoxplotAllWeeks()" class="ml-1 px-2.5 py-1 rounded-lg bg-amber-600/30 hover:bg-amber-600 text-amber-300 hover:text-white transition font-semibold text-[11px] border border-amber-500/30">
                <span data-i18n="btnAllWeeks">Tutte</span>
              </button>
            </div>
          </div>
        </div>
        <div class="mt-4 sm:mt-6 relative h-[320px] sm:h-[360px] w-full">
          <!-- Floating dismiss tooltip chip -->
          <button 
            id="btnDismissTooltipVisceralBoxplot" 
            onclick="dismissChartTooltip('weeklyVisceralBoxplot')" 
            class="hidden absolute top-2 right-2 z-20 flex items-center space-x-1 px-2.5 py-1 bg-slate-900/90 hover:bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 text-xs font-medium shadow-lg backdrop-blur-md transition"
          >
            <i data-lucide="x" class="w-3.5 h-3.5 text-rose-400"></i>
            <span data-i18n="dismissTooltip">Chiudi dettaglio</span>
          </button>
          <canvas id="weeklyVisceralBoxplotChart"></canvas>
        </div>
      </div>

    </main>

    <!-- Footer -->
    <footer class="border-t border-slate-800/80 py-6 text-center text-xs text-slate-500">
      <p data-i18n="footerText">Garmin Connect Sync &bull; Aggiornato automaticamente ogni mattina</p>
    </footer>

  </div>

  <!-- SCRIPT ENGINE -->
  <script>
    const EMBEDDED_PAYLOAD = {embedded_json};
    const IS_ENCRYPTED = {is_encrypted_js};

    const TRANSLATIONS = {{
      it: {{
        protectedArea: "Area Protetta",
        enterPassword: "Inserisci la password per visualizzare i tuoi dati Garmin",
        passwordPlaceholder: "Password di sblocco",
        rememberDevice: "Ricorda su questo dispositivo",
        wrongPassword: "Password errata. Riprova.",
        unlockBtn: "Sblocca Dashboard",
        verifying: "Verifica in corso...",
        lockFooter: "Cifratura AES-256 • Dati memorizzati in forma protetta",
        sync: "Sincronizza",
        syncTitle: "Avvia sincronizzazione su GitHub Actions",
        lockTitle: "Blocca Dashboard",
        currentWeight: "Peso Attuale",
        fromStart: "Da inizio:",
        ma7: "Media 7 Giorni",
        delta7d: "Delta 7g:",
        weeklyMedDiff: "Δ Mediane Sett.",
        weeklyMedTitle: "Mediana settimana in corso − mediana prima settimana",
        minMax: "Min/Max:",
        composition: "Composizione",
        fat: "Grasso",
        muscle: "Muscolo",
        water: "Acqua",
        weightProgression: "Progressione del Peso & Medie Mobili",
        morningTrend: "Misurazioni mattutine e linea di tendenza",
        range7d: "7G",
        range30d: "30G",
        range90d: "3M",
        rangeAll: "Tutto",
        dietTitle: "Inizio Dieta / Analisi",
        dietSubtitle: "Escludi pesate precedenti dal calcolo mediane & grafici",
        dietReset: "Mostra Tutto",
        dietResetTitle: "Mostra tutti i dati storici",
        goal: "Obiettivo:",
        distance: "Distanza:",
        toGoal: "all'obiettivo",
        overGoal: "oltre l'obiettivo",
        reached: "Raggiunto!",
        forecastMa7: "Forecast Media 7G:",
        forecastCalc: "Calcolo...",
        stableTrend: "Trend 7G stabile",
        dismissTooltip: "Chiudi dettaglio",
        boxplotTitle: "Distribuzione Settimanale (Box Plot)",
        fatBoxplotTitle: "Distribuzione Settimanale Massa Grassa (Box Plot)",
        fatBoxplotSub: "Mediana, quartili (Q1/Q3), min/max e oscillazione della massa grassa stimata (kg)",
        visceralBoxplotTitle: "Distribuzione Settimanale Grasso Viscerale (Box Plot)",
        visceralBoxplotSub: "Mediana, quartili (Q1/Q3), min/max e oscillazione dell'indice di grasso viscerale",
        boxplotSub: "Mediana, quartili (Q1/Q3), min/max, oscillazione e singole pesate per ogni settimana",
        typicalOscillation: "Oscillazione tipica:",
        oscillationCalc: "Oscillazione media: calcolo...",
        latestWeekIncluded: "Ultima settimana inclusa",
        btnPrevWeeks: "◀ Prec",
        btnNextWeeks: "Succ ▶",
        btnAllWeeks: "Tutte",
        btnRecentWeeks: "9 Sett.",
        showingWeeks: "Sett.",
        ofTotalWeeks: "di",
        chartTrendBand: "Fascia Trend Oscillazione",
        chartWeeklyRangeBand: "Fascia Oscillazione Settimanale",
        compTitle: "Composizione Corporea nel Tempo",
        compSub: "Grasso % e Acqua %",
        tableHeaderTitle: "Storico Pesate",
        tableHeaderSub: "Dati a partire da inizio dieta / analisi (scorri per visualizzare tutto lo storico)",
        tableColDate: "Data",
        tableColTime: "Ora",
        tableColWeight: "Peso",
        tableColDailyDiff: "Diff. Giornaliera",
        tableColMa7: "Media 7g",
        tableColBmi: "BMI",
        tableColFat: "Grasso %",
        tableColMuscle: "Muscolo",
        fatLossTitle: "Stima Massa Grassa Persa",
        fatLossSub: "Mediana Peso × Mediana Grasso %",
        firstWeek: "1ª Sett.",
        weekUsed: "Sett. Usata",
        diff: "Diff.",
        muscleTitle: "Variazione Massa Muscolare",
        muscleSub: "Mediana Massa Muscolare (kg)",
        fatProgTitle: "Progressione Massa Grassa Stimata",
        fatProgSub: "Stima in kg (Mediana Peso × Mediana Grasso %)",
        fatBiaBadge: "Mediana BIA",
        muscleProgTitle: "Progressione Massa Muscolare",
        muscleProgSub: "Mediana della massa muscolare (kg) per settimana",
        muscleIndexBadge: "Index Scale",
        footerText: "Garmin Connect Sync • Aggiornato automaticamente ogni mattina",
        inProgressWeek: "in corso",
        prevWeek: "precedente",
        currentWeekFull: "Sett. in corso",
        prevWeekFull: "Sett. precedente",
        comparisonPrefix: "Confronto:",
        weighInsSuffix: "pesate",
        weighInsDays: "gg",
        partialData: "Dati parziali",
        weeksUnit: "sett.",
        weeksCountAfter: "dopo",
        weekSingular: "settimana",
        weeksPlural: "settimane",
        overWeeks: "su",
        lostWord: "persi",
        gainedWord: "guadagnati",
        takenWord: "presi",
        diffVsPrevWeek: "Diff. vs Sett. Prec.:",
        weighedCountBadge: "pesate",
        chartDailyWeight: "Peso Giornaliero",
        chartMa7: "Media 7 Giorni",
        chartForecast7g: "Forecast Trend 7G",
        chartMa30: "Media 30 Giorni",
        chartTarget: "Obiettivo",
        chartFatPct: "Grasso Corporeo %",
        chartWaterPct: "Acqua Corporea %",
        chartWeightDist: "Distribuzione Peso",
        chartFatMassDist: "Distribuzione Massa Grassa",
        chartVisceralFatDist: "Distribuzione Grasso Viscerale",
        chartFatMassEst: "Massa Grassa Totale Stimata",
        chartMuscleMassEst: "Massa Muscolare Stimata",
        chartFatMassLabel: "Massa Grassa",
        chartMuscleMassLabel: "Massa Muscolare",
        chartWeighInsCount: "Pesate registrate:",
        chartMedian: "Mediana:",
        chartAverage: "Media:",
        chartOscillationRange: "Oscillazione (Max - Min):",
        chartWeighIns: "Pesate:",
        chartMedianWeight: "Mediana Peso:",
        chartMedianFat: "Mediana Grasso:",
        monthsShort: ['Gen', 'Feb', 'Mar', 'Apr', 'Mag', 'Giu', 'Lug', 'Ago', 'Set', 'Ott', 'Nov', 'Dic'],
        daysShort: ['Dom', 'Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab'],
        downloadData: "Scarica Dati",
        downloadDataTitle: "Scarica serie delle pesate",
        resetZoom: "Reset Zoom",
        downloadComplete: "Download completato" 
      }},
      en: {{
        protectedArea: "Protected Area",
        enterPassword: "Enter password to view your Garmin health data",
        passwordPlaceholder: "Unlock password",
        rememberDevice: "Remember on this device",
        wrongPassword: "Incorrect password. Try again.",
        unlockBtn: "Unlock Dashboard",
        verifying: "Verifying...",
        lockFooter: "AES-256 Encryption • Securely encrypted data",
        sync: "Sync",
        syncTitle: "Trigger synchronization on GitHub Actions",
        lockTitle: "Lock Dashboard",
        currentWeight: "Current Weight",
        fromStart: "From start:",
        ma7: "7-Day Average",
        delta7d: "7d Delta:",
        weeklyMedDiff: "Δ Weekly Med.",
        weeklyMedTitle: "Current week median − first week median",
        minMax: "Min/Max:",
        composition: "Composition",
        fat: "Fat",
        muscle: "Muscle",
        water: "Water",
        weightProgression: "Weight Progression & Moving Averages",
        morningTrend: "Morning weigh-ins and trendline",
        range7d: "7D",
        range30d: "30D",
        range90d: "3M",
        rangeAll: "All",
        dietTitle: "Diet / Analysis Start",
        dietSubtitle: "Exclude previous weigh-ins from median calculations & charts",
        dietReset: "Show All",
        dietResetTitle: "Show all historical data",
        goal: "Goal:",
        distance: "Distance:",
        toGoal: "to goal",
        overGoal: "past goal",
        reached: "Reached!",
        forecastMa7: "7D MA Forecast:",
        forecastCalc: "Calculating...",
        stableTrend: "7D Trend stable",
        dismissTooltip: "Close details",
        boxplotTitle: "Weekly Distribution (Box Plot)",
        fatBoxplotTitle: "Weekly Fat Mass Distribution (Box Plot)",
        fatBoxplotSub: "Median, quartiles (Q1/Q3), min/max and oscillation of estimated fat mass (kg)",
        visceralBoxplotTitle: "Weekly Visceral Fat Distribution (Box Plot)",
        visceralBoxplotSub: "Median, quartiles (Q1/Q3), min/max and oscillation of visceral fat rating",
        boxplotSub: "Median, quartiles (Q1/Q3), min/max, oscillation and weigh-ins per week",
        typicalOscillation: "Typical oscillation:",
        oscillationCalc: "Average oscillation: calculating...",
        latestWeekIncluded: "Latest week included",
        btnPrevWeeks: "◀ Prev",
        btnNextWeeks: "Next ▶",
        btnAllWeeks: "All",
        btnRecentWeeks: "9 Wks",
        showingWeeks: "Wks",
        ofTotalWeeks: "of",
        chartTrendBand: "Trend Oscillation Band",
        chartWeeklyRangeBand: "Weekly Oscillation Band",
        compTitle: "Body Composition Over Time",
        compSub: "Body Fat % and Water %",
        tableHeaderTitle: "Weigh-in History",
        tableHeaderSub: "Data starting from diet / analysis start (scroll to view full history)",
        tableColDate: "Date",
        tableColTime: "Time",
        tableColWeight: "Weight",
        tableColDailyDiff: "Daily Diff.",
        tableColMa7: "7d Average",
        tableColBmi: "BMI",
        tableColFat: "Fat %",
        tableColMuscle: "Muscle",
        fatLossTitle: "Estimated Fat Mass Lost",
        fatLossSub: "Median Weight × Median Fat %",
        firstWeek: "1st Wk",
        weekUsed: "Week Used",
        diff: "Diff.",
        muscleTitle: "Muscle Mass Variation",
        muscleSub: "Median Muscle Mass (kg)",
        fatProgTitle: "Estimated Fat Mass Progression",
        fatProgSub: "Estimate in kg (Median Weight × Median Fat %)",
        fatBiaBadge: "BIA Median",
        muscleProgTitle: "Muscle Mass Progression",
        muscleProgSub: "Median muscle mass (kg) per week",
        muscleIndexBadge: "Index Scale",
        footerText: "Garmin Connect Sync • Automatically updated every morning",
        inProgressWeek: "current",
        prevWeek: "previous",
        currentWeekFull: "Current week",
        prevWeekFull: "Previous week",
        comparisonPrefix: "Comparison:",
        weighInsSuffix: "weigh-ins",
        weighInsDays: "days",
        partialData: "Partial data",
        weeksUnit: "wks",
        weeksCountAfter: "after",
        weekSingular: "week",
        weeksPlural: "weeks",
        overWeeks: "over",
        lostWord: "lost",
        gainedWord: "gained",
        takenWord: "gained",
        diffVsPrevWeek: "Diff. vs Prev. Week:",
        weighedCountBadge: "weigh-ins",
        chartDailyWeight: "Daily Weight",
        chartMa7: "7-Day Average",
        chartForecast7g: "7D Forecast Trend",
        chartMa30: "30-Day Average",
        chartTarget: "Goal",
        chartFatPct: "Body Fat %",
        chartWaterPct: "Body Water %",
        chartWeightDist: "Weight Distribution",
        chartFatMassDist: "Fat Mass Distribution",
        chartVisceralFatDist: "Visceral Fat Distribution",
        chartFatMassEst: "Estimated Total Fat Mass",
        chartMuscleMassEst: "Estimated Muscle Mass",
        chartFatMassLabel: "Fat Mass",
        chartMuscleMassLabel: "Muscle Mass",
        chartWeighInsCount: "Weigh-ins registered:",
        chartMedian: "Median:",
        chartAverage: "Average:",
        chartOscillationRange: "Oscillation (Max - Min):",
        chartWeighIns: "Weigh-ins:",
        chartMedianWeight: "Median Weight:",
        chartMedianFat: "Median Fat:",
        monthsShort: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],
        daysShort: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
        downloadData: "Download Data",
        downloadDataTitle: "Download weigh-in series",
        resetZoom: "Reset Zoom",
        downloadComplete: "Download complete" 
      }},
      es: {{
        protectedArea: "Área Protegida",
        enterPassword: "Introduce la contraseña para ver tus datos de Garmin",
        passwordPlaceholder: "Contraseña de desbloqueo",
        rememberDevice: "Recordar en este dispositivo",
        wrongPassword: "Contraseña incorrecta. Reintentar.",
        unlockBtn: "Desbloquear Dashboard",
        verifying: "Verificando...",
        lockFooter: "Cifrado AES-256 • Datos guardados de forma segura",
        sync: "Sincronizar",
        syncTitle: "Iniciar sincronización en GitHub Actions",
        lockTitle: "Bloquear Dashboard",
        currentWeight: "Peso Actual",
        fromStart: "Desde inicio:",
        ma7: "Media 7 Días",
        delta7d: "Delta 7d:",
        weeklyMedDiff: "Δ Medianas Sem.",
        weeklyMedTitle: "Mediana semana actual − mediana primera semana",
        minMax: "Mín/Máx:",
        composition: "Composición",
        fat: "Grasa",
        muscle: "Músculo",
        water: "Agua",
        weightProgression: "Progresión del Peso y Medias Móviles",
        morningTrend: "Mediciones matutinas y línea de tendencia",
        range7d: "7D",
        range30d: "30D",
        range90d: "3M",
        rangeAll: "Todo",
        dietTitle: "Inicio Dieta / Análisis",
        dietSubtitle: "Excluir pesajes anteriores del cálculo de medianas y gráficos",
        dietReset: "Mostrar Todo",
        dietResetTitle: "Mostrar todos los datos históricos",
        goal: "Objetivo:",
        distance: "Distancia:",
        toGoal: "al objetivo",
        overGoal: "por encima del objetivo",
        reached: "¡Alcanzado!",
        forecastMa7: "Pronóstico Media 7D:",
        forecastCalc: "Calculando...",
        stableTrend: "Tendencia 7D estable",
        dismissTooltip: "Cerrar detalle",
        boxplotTitle: "Distribución Semanal (Box Plot)",
        fatBoxplotTitle: "Distribución Semanal Masa Grasa (Box Plot)",
        fatBoxplotSub: "Mediana, cuartiles (Q1/Q3), mín/máx y oscilación de la masa grasa estimada (kg)",
        visceralBoxplotTitle: "Distribución Semanal Grasa Visceral (Box Plot)",
        visceralBoxplotSub: "Mediana, cuartiles (Q1/Q3), mín/máx y oscilación del índice de grasa visceral",
        boxplotSub: "Mediana, cuartiles (Q1/Q3), mín/máx, oscilación y pesajes por semana",
        typicalOscillation: "Oscilación típica:",
        oscillationCalc: "Oscilación media: calculando...",
        latestWeekIncluded: "Última semana incluida",
        btnPrevWeeks: "◀ Ant",
        btnNextWeeks: "Sig ▶",
        btnAllWeeks: "Todas",
        btnRecentWeeks: "9 Sem.",
        showingWeeks: "Sem.",
        ofTotalWeeks: "de",
        chartTrendBand: "Banda de Oscilación de Tendencia",
        chartWeeklyRangeBand: "Banda de Oscilación Semanal",
        compTitle: "Composición Corporal en el Tiempo",
        compSub: "Grasa % y Agua %",
        tableHeaderTitle: "Historial de Pesajes",
        tableHeaderSub: "Datos a partir del inicio de dieta / análisis (desplaza para ver todo el historial)",
        tableColDate: "Fecha",
        tableColTime: "Hora",
        tableColWeight: "Peso",
        tableColDailyDiff: "Dif. Diaria",
        tableColMa7: "Media 7d",
        tableColBmi: "IMC",
        tableColFat: "Grasa %",
        tableColMuscle: "Músculo",
        fatLossTitle: "Estimación Grasa Perdida",
        fatLossSub: "Mediana Peso × Mediana Grasa %",
        firstWeek: "1ª Sem.",
        weekUsed: "Sem. Usada",
        diff: "Dif.",
        muscleTitle: "Variación Masa Muscular",
        muscleSub: "Mediana Masa Muscular (kg)",
        fatProgTitle: "Progresión Masa Grasa Estimada",
        fatProgSub: "Estimación en kg (Mediana Peso × Mediana Grasa %)",
        fatBiaBadge: "Mediana BIA",
        muscleProgTitle: "Progresión Masa Muscular",
        muscleProgSub: "Mediana de la masa muscular (kg) por semana",
        muscleIndexBadge: "Index Scale",
        footerText: "Garmin Connect Sync • Actualizado automáticamente cada mañana",
        inProgressWeek: "en curso",
        prevWeek: "anterior",
        currentWeekFull: "Sem. en curso",
        prevWeekFull: "Sem. anterior",
        comparisonPrefix: "Comparación:",
        weighInsSuffix: "pesajes",
        weighInsDays: "días",
        partialData: "Datos parciales",
        weeksUnit: "sem.",
        weeksCountAfter: "después de",
        weekSingular: "semana",
        weeksPlural: "semanas",
        overWeeks: "en",
        lostWord: "perdidos",
        gainedWord: "ganados",
        takenWord: "ganados",
        diffVsPrevWeek: "Dif. vs Sem. Ant.:",
        weighedCountBadge: "pesajes",
        chartDailyWeight: "Peso Diario",
        chartMa7: "Media 7 Días",
        chartForecast7g: "Pronóstico Tendencia 7D",
        chartMa30: "Media 30 Días",
        chartTarget: "Objetivo",
        chartFatPct: "Grasa Corporal %",
        chartWaterPct: "Agua Corporal %",
        chartWeightDist: "Distribución de Peso",
        chartFatMassDist: "Distribución de Masa Grasa",
        chartVisceralFatDist: "Distribución de Grasa Visceral",
        chartFatMassEst: "Massa Grasa Total Estimada",
        chartMuscleMassEst: "Masa Muscular Estimada",
        chartFatMassLabel: "Masa Grasa",
        chartMuscleMassLabel: "Masa Muscular",
        chartWeighInsCount: "Pesajes registrados:",
        chartMedian: "Mediana:",
        chartAverage: "Media:",
        chartOscillationRange: "Oscilación (Máx - Mín):",
        chartWeighIns: "Pesajes:",
        chartMedianWeight: "Mediana Peso:",
        chartMedianFat: "Mediana Grasa:",
        monthsShort: ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic'],
        daysShort: ['Dom', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb'],
        downloadData: "Descargar Datos",
        downloadDataTitle: "Descargar serie de pesajes",
        resetZoom: "Restablecer Zoom",
        downloadComplete: "Descarga completada" 
      }}
    }};

    let currentLang = localStorage.getItem('my_weight_lang') || 'it';
    if (!TRANSLATIONS[currentLang]) currentLang = 'it';

    function t(key) {{
      const dict = TRANSLATIONS[currentLang] || TRANSLATIONS['it'];
      return dict[key] !== undefined ? dict[key] : (TRANSLATIONS['it'][key] || key);
    }}

    function applyTranslations() {{
      document.querySelectorAll('[data-i18n]').forEach(el => {{
        const k = el.getAttribute('data-i18n');
        if (k) el.textContent = t(k);
      }});
      document.querySelectorAll('[data-i18n-title]').forEach(el => {{
        const k = el.getAttribute('data-i18n-title');
        if (k) el.setAttribute('title', t(k));
      }});
      document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {{
        const k = el.getAttribute('data-i18n-placeholder');
        if (k) el.setAttribute('placeholder', t(k));
      }});

      // Update lang buttons active styles (both header & lock screen)
      ['it', 'en', 'es'].forEach(l => {{
        const activeClass = 'px-2 py-1 rounded-md bg-indigo-600 text-white transition';
        const inactiveClass = 'px-2 py-1 rounded-md text-slate-400 hover:text-white transition';
        const headerBtn = document.getElementById('langBtn' + l.charAt(0).toUpperCase() + l.slice(1));
        if (headerBtn) headerBtn.className = (l === currentLang) ? activeClass : inactiveClass;
        
        const lockBtn = document.getElementById('lockLangBtn' + l.charAt(0).toUpperCase() + l.slice(1));
        if (lockBtn) {{
          lockBtn.className = (l === currentLang)
            ? 'px-2 py-0.5 rounded-md bg-indigo-600 text-white transition'
            : 'px-2 py-0.5 rounded-md text-slate-400 hover:text-white transition';
        }}
      }});
    }}

    function setLanguage(lang) {{
      if (!TRANSLATIONS[lang]) return;
      currentLang = lang;
      localStorage.setItem('my_weight_lang', lang);
      applyTranslations();
      if (document.getElementById('dashboardContent') && !document.getElementById('dashboardContent').classList.contains('opacity-0')) {{
        updateStats();
        renderCharts();
        renderTable();
      }}
    }}


    let RAW_DATA = [];
    let SUMMARY = {{}};
    let currentUnit = 'kg';
    let currentTimeRange = 'all';
    let targetWeightKg = 80.0;
    let weightChartInstance = null;
    let compChartInstance = null;
    let weeklyBoxplotInstance = null;
    let weeklyFatLossInstance = null;
    let weeklyMuscleInstance = null;
    let weeklyFatBoxplotInstance = null;
    let boxplotOffset = 0; // 0 = latest 9 weeks, -1 = older 9 weeks, etc.
    let boxplotShowAll = false;
    let weeklyVisceralBoxplotInstance = null;
    let fatBoxplotOffset = 0;
    let fatBoxplotShowAll = false;
    let visceralBoxplotOffset = 0;
    let visceralBoxplotShowAll = false;

    function changeBoxplotPage(delta) {{
      boxplotShowAll = false;
      boxplotOffset += delta;
      renderWeeklyBoxplot();
    }}

    function toggleBoxplotAllWeeks() {{
      boxplotShowAll = !boxplotShowAll;
      if (!boxplotShowAll) boxplotOffset = 0;
      renderWeeklyBoxplot();
    }}

    function changeFatBoxplotPage(delta) {{
      fatBoxplotShowAll = false;
      fatBoxplotOffset += delta;
      renderWeeklyFatBoxplot();
    }}

    function toggleFatBoxplotAllWeeks() {{
      fatBoxplotShowAll = !fatBoxplotShowAll;
      if (!fatBoxplotShowAll) fatBoxplotOffset = 0;
      renderWeeklyFatBoxplot();
    }}

    function changeVisceralBoxplotPage(delta) {{
      visceralBoxplotShowAll = false;
      visceralBoxplotOffset += delta;
      renderWeeklyVisceralBoxplot();
    }}

    function toggleVisceralBoxplotAllWeeks() {{
      visceralBoxplotShowAll = !visceralBoxplotShowAll;
      if (!visceralBoxplotShowAll) visceralBoxplotOffset = 0;
      renderWeeklyVisceralBoxplot();
    }}

    let dietStartDate = localStorage.getItem('my_weight_diet_start_date') || '';

    function setDietStartDate(val) {{
      dietStartDate = (val || '').trim();
      if (dietStartDate) {{
        localStorage.setItem('my_weight_diet_start_date', dietStartDate);
      }} else {{
        localStorage.removeItem('my_weight_diet_start_date');
      }}
      const inp = document.getElementById('dietStartDateInput');
      if (inp) inp.value = dietStartDate;
      updateStats();
      renderCharts();
      renderTable();
    }}

    function dismissChartTooltip(chartType) {{
      const chartMap = {{
        'weight': {{ inst: weightChartInstance, btnId: 'btnDismissTooltip' }},
        'weeklyBoxplot': {{ inst: weeklyBoxplotInstance, btnId: 'btnDismissTooltipBoxplot' }},
        'composition': {{ inst: compChartInstance, btnId: 'btnDismissTooltipComp' }},
        'weeklyFatLoss': {{ inst: weeklyFatLossInstance, btnId: 'btnDismissTooltipFat' }},
        'weeklyMuscle': {{ inst: weeklyMuscleInstance, btnId: 'btnDismissTooltipMuscle' }},
        'weeklyFatBoxplot': {{ inst: weeklyFatBoxplotInstance, btnId: 'btnDismissTooltipFatBoxplot' }},
        'weeklyVisceralBoxplot': {{ inst: weeklyVisceralBoxplotInstance, btnId: 'btnDismissTooltipVisceralBoxplot' }}
      }};

      if (!chartType) {{
        // Dismiss all if none specified
        Object.keys(chartMap).forEach(k => dismissChartTooltip(k));
        return;
      }}

      const item = chartMap[chartType];
      if (item) {{
        if (item.inst && item.inst.tooltip) {{
          item.inst.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
          item.inst.update();
        }}
        const btn = document.getElementById(item.btnId);
        if (btn) btn.classList.add('hidden');
      }}
    }}

    function resetDietStartDate() {{
      setDietStartDate('');
    }}

    function getActiveData() {{
      if (!RAW_DATA || RAW_DATA.length === 0) return [];
      if (!dietStartDate) return RAW_DATA;
      return RAW_DATA.filter(d => d.date && d.date >= dietStartDate);
    }}

    function setTargetWeight(val) {{
      const num = parseFloat(val);
      if (!isNaN(num) && num > 0) {{
        targetWeightKg = currentUnit === 'lbs' ? (num / 2.20462) : num;
        localStorage.setItem('my_weight_target_kg', targetWeightKg);
        renderMainChart();
      }}
    }}

    function togglePasswordVisibility() {{
      const input = document.getElementById('passwordInput');
      const icon = document.getElementById('eyeIcon');
      if (input.type === 'password') {{
        input.type = 'text';
      }} else {{
        input.type = 'password';
      }}
    }}

    async function decryptData(encryptedObj, password) {{
      const enc = new TextEncoder();
      const salt = Uint8Array.from(atob(encryptedObj.salt), c => c.charCodeAt(0));
      const iv = Uint8Array.from(atob(encryptedObj.iv), c => c.charCodeAt(0));
      const ciphertext = Uint8Array.from(atob(encryptedObj.ciphertext), c => c.charCodeAt(0));

      const keyMaterial = await window.crypto.subtle.importKey(
        "raw",
        enc.encode(password),
        {{ name: "PBKDF2" }},
        false,
        ["deriveKey"]
      );

      const key = await window.crypto.subtle.deriveKey(
        {{
          name: "PBKDF2",
          salt: salt,
          iterations: 100000,
          hash: "SHA-256"
        }},
        keyMaterial,
        {{ name: "AES-GCM", length: 256 }},
        false,
        ["decrypt"]
      );

      const decrypted = await window.crypto.subtle.decrypt(
        {{ name: "AES-GCM", iv: iv }},
        key,
        ciphertext
      );

      const dec = new TextDecoder();
      return JSON.parse(dec.decode(decrypted));
    }}

    async function handleUnlock(e) {{
      if (e) e.preventDefault();
      const pwd = document.getElementById('passwordInput').value;
      const remember = document.getElementById('rememberMeCheckbox').checked;
      const errEl = document.getElementById('unlockError');
      const btn = document.getElementById('unlockBtn');

      errEl.classList.add('hidden');
      btn.disabled = true;
      btn.innerHTML = `<span>${{t('verifying')}}</span>`;

      try {{
        let payload;
        if (IS_ENCRYPTED) {{
          payload = await decryptData(EMBEDDED_PAYLOAD, pwd);
        }} else {{
          payload = EMBEDDED_PAYLOAD.data;
        }}

        RAW_DATA = payload.entries || [];
        SUMMARY = payload.summary || {{}};

        if (remember) {{
          localStorage.setItem('my_weight_auth_token', pwd);
        }} else {{
          sessionStorage.setItem('my_weight_auth_token', pwd);
        }}

        revealDashboard();
      }} catch (err) {{
        console.error("Decryption failed:", err);
        errEl.classList.remove('hidden');
        btn.disabled = false;
        btn.innerHTML = `<span>${{t('unlockBtn')}}</span><i data-lucide="arrow-right" class="w-4 h-4"></i>`;
        lucide.createIcons();
      }}
    }}

    function revealDashboard() {{
      const lockScreen = document.getElementById('lockScreen');
      const dashboard = document.getElementById('dashboardContent');
      targetWeightKg = parseFloat(localStorage.getItem('my_weight_target_kg')) || (SUMMARY.target_info && SUMMARY.target_info.target_kg) || 80.0;
      dietStartDate = localStorage.getItem('my_weight_diet_start_date') || '';
      const dietInput = document.getElementById('dietStartDateInput');
      if (dietInput) dietInput.value = dietStartDate;
      lockScreen.classList.add('opacity-0', 'pointer-events-none');
      setTimeout(() => {{
        lockScreen.classList.add('hidden');
        dashboard.classList.remove('opacity-0');
        updateStats();
        renderCharts();
        renderTable();
        lucide.createIcons();
      }}, 300);
    }}

    function lockDashboard() {{
      localStorage.removeItem('my_weight_auth_token');
      sessionStorage.removeItem('my_weight_auth_token');
      window.location.reload();
    }}

    function formatDelta(val, unit) {{
      if (val === null || val === undefined || isNaN(val)) return '--';
      const num = parseFloat(val);
      const sign = num > 0 ? '+' : '';
      const color = num < 0 ? 'text-emerald-400' : num > 0 ? 'text-rose-400' : 'text-slate-300';
      return `<span class="${{color}}">${{sign}}${{num.toFixed(2)}} ${{unit}}</span>`;
    }}

    function setUnit(unit) {{
      currentUnit = unit;
      document.getElementById('btnKg').className = unit === 'kg' 
        ? 'px-2.5 py-1 rounded-md bg-indigo-600 text-white transition'
        : 'px-2.5 py-1 rounded-md text-slate-400 hover:text-white transition';
      document.getElementById('btnLbs').className = unit === 'lbs'
        ? 'px-2.5 py-1 rounded-md bg-indigo-600 text-white transition'
        : 'px-2.5 py-1 rounded-md text-slate-400 hover:text-white transition';

      document.querySelectorAll('#statUnit1, #statUnit2, #statUnit3').forEach(el => el.textContent = unit);

      const targetInput = document.getElementById('targetWeightInput');
      const targetUnit = document.getElementById('targetUnitLabel');
      if (targetInput) targetInput.value = (targetWeightKg * (unit === 'lbs' ? 2.20462 : 1.0)).toFixed(1);
      if (targetUnit) targetUnit.textContent = unit;

      updateStats();
      renderCharts();
      renderTable();
    }}

    function setTimeRange(range) {{
      currentTimeRange = range;
      ['7d', '30d', '90d', 'all'].forEach(r => {{
        const btn = document.getElementById('btnRange' + (r === 'all' ? 'All' : r));
        if (btn) {{
          btn.className = (r === range)
            ? 'px-2.5 sm:px-3 py-1.5 rounded-lg bg-indigo-600 text-white transition'
            : 'px-2.5 sm:px-3 py-1.5 rounded-lg text-slate-400 hover:text-white transition';
        }}
      }});
      renderMainChart();
    }}

    function getFilteredData() {{
      const baseData = getActiveData();
      if (!baseData || baseData.length === 0) return [];
      if (currentTimeRange === 'all') return baseData;
      
      const days = currentTimeRange === '7d' ? 7 : currentTimeRange === '30d' ? 30 : 90;
      const cutoff = new Date();
      cutoff.setDate(cutoff.getDate() - days);
      const cutoffStr = cutoff.toISOString().slice(0, 10);
      
      return baseData.filter(d => d.date >= cutoffStr);
    }}

    function getMedian(arr) {{
      if (!arr || arr.length === 0) return null;
      const sorted = [...arr].sort((a, b) => a - b);
      const mid = Math.floor(sorted.length / 2);
      return sorted.length % 2 !== 0 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
    }}

    function calculateFatLossStats() {{
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;
      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const unitStr = currentUnit;

      const weeksMap = new Map();
      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));
        const dayOfWeek = (d.getDay() + 6) % 7; // 0 = Mon, 6 = Sun
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);
        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);
        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            weights: [],
            bodyFats: [],
            muscles: []
          }});
        }}
        weeksMap.get(key).weights.push(entry.weight_kg * mult);
        if (entry.body_fat_pct !== null && entry.body_fat_pct !== undefined && !isNaN(entry.body_fat_pct)) {{
          weeksMap.get(key).bodyFats.push(entry.body_fat_pct);
        }}
        if (entry.muscle_mass_kg !== null && entry.muscle_mass_kg !== undefined && !isNaN(entry.muscle_mass_kg)) {{
          weeksMap.get(key).muscles.push(entry.muscle_mass_kg * mult);
        }}
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const monthsShort = t('monthsShort');

      // First week
      const firstWeek = sortedWeeks[0][1];
      const w1WeightMed = getMedian(firstWeek.weights);
      const w1FatMed = getMedian(firstWeek.bodyFats);
      const w1MonStr = `${{firstWeek.monday.getDate()}} ${{monthsShort[firstWeek.monday.getMonth()]}}`;
      const w1SunStr = `${{firstWeek.sunday.getDate()}} ${{monthsShort[firstWeek.sunday.getMonth()]}}`;
      const w1RangeStr = `${{w1MonStr}} – ${{w1SunStr}}`;

      // Latest week & check if >= 4 weigh-ins
      const latestWeekIndex = sortedWeeks.length - 1;
      const latestWeek = sortedWeeks[latestWeekIndex][1];
      const hasMin4Days = latestWeek.weights.length >= 4;

      let targetWeek;
      let targetLabel;
      let periodTagText;
      let targetWeekIdx;
      let targetMonStr;
      let targetSunStr;
      let targetRangeStr;

      if (hasMin4Days || sortedWeeks.length === 1) {{
        targetWeekIdx = latestWeekIndex;
        targetWeek = latestWeek;
        targetLabel = t('currentWeekFull');
        targetMonStr = `${{targetWeek.monday.getDate()}} ${{monthsShort[targetWeek.monday.getMonth()]}}`;
        targetSunStr = `${{targetWeek.sunday.getDate()}} ${{monthsShort[targetWeek.sunday.getMonth()]}}`;
        targetRangeStr = `${{targetMonStr}} – ${{targetSunStr}}`;
        periodTagText = `${{t('comparisonPrefix')}} ${{t('currentWeekFull')}} (${{targetRangeStr}} &bull; ${{targetWeek.weights.length}} ${{t('weighInsSuffix')}})`;
      }} else {{
        // Use previous week
        targetWeekIdx = latestWeekIndex - 1;
        targetWeek = sortedWeeks[targetWeekIdx][1];
        targetLabel = t('prevWeekFull');
        targetMonStr = `${{targetWeek.monday.getDate()}} ${{monthsShort[targetWeek.monday.getMonth()]}}`;
        targetSunStr = `${{targetWeek.sunday.getDate()}} ${{monthsShort[targetWeek.sunday.getMonth()]}}`;
        targetRangeStr = `${{targetMonStr}} – ${{targetSunStr}}`;
        periodTagText = `${{t('comparisonPrefix')}} ${{t('prevWeekFull')}} (${{targetRangeStr}}) &bull; ${{t('inProgressWeek')}} < 4 (${{latestWeek.weights.length}} ${{t('weighInsDays')}})`;
      }}

      const targetWeightMed = getMedian(targetWeek.weights);
      const targetFatMed = getMedian(targetWeek.bodyFats);

      if (w1WeightMed !== null && w1FatMed !== null && targetWeightMed !== null && targetFatMed !== null) {{
        const fatStart = w1WeightMed * (w1FatMed / 100);
        const fatCurrent = targetWeightMed * (targetFatMed / 100);
        const fatDiff = fatStart - fatCurrent;

        const numWeeks = Math.max(1, targetWeekIdx);
        const weeklyRate = fatDiff / numWeeks;
        const weeklyRateAbs = Math.abs(weeklyRate).toFixed(2);

        document.getElementById('fatStartDateRange').textContent = w1RangeStr;
        document.getElementById('fatStartVal').textContent = `${{fatStart.toFixed(2)}} ${{unitStr}}`;

        document.getElementById('fatCurrLabel').textContent = targetLabel;
        document.getElementById('fatCurrDateRange').textContent = targetRangeStr;
        document.getElementById('fatCurrVal').textContent = `${{fatCurrent.toFixed(2)}} ${{unitStr}}`;

        document.getElementById('fatLossPeriodTag').innerHTML = `${{periodTagText}} &bull; ${{numWeeks}} ${{t('weeksUnit')}}`;
        document.getElementById('fatDiffDesc').textContent = `${{t('overWeeks')}} ${{numWeeks}} ${{t('weeksUnit')}} (${{w1MonStr}} → ${{targetSunStr}})`;

        const diffEl = document.getElementById('fatDiffVal');
        const diffAbs = Math.abs(fatDiff).toFixed(2);
        if (fatDiff > 0) {{
          diffEl.className = "font-extrabold text-xs sm:text-sm text-emerald-400 mt-0.5 block";
          diffEl.textContent = `-${{diffAbs}} ${{unitStr}} (${{weeklyRateAbs}} ${{unitStr}}/${{t('weeksUnit')}})`;
        }} else if (fatDiff < 0) {{
          diffEl.className = "font-extrabold text-xs sm:text-sm text-rose-400 mt-0.5 block";
          diffEl.textContent = `+${{diffAbs}} ${{unitStr}} (+${{weeklyRateAbs}} ${{unitStr}}/${{t('weeksUnit')}})`;
        }} else {{
          diffEl.className = "font-extrabold text-xs sm:text-sm text-slate-300 mt-0.5 block";
          diffEl.textContent = `0.00 ${{unitStr}} (0.00 ${{unitStr}}/${{t('weeksUnit')}})`;
        }}
      }} else {{
        document.getElementById('fatStartVal').textContent = '--';
        document.getElementById('fatCurrVal').textContent = '--';
        document.getElementById('fatDiffVal').textContent = '--';
        document.getElementById('fatStartDateRange').textContent = '--';
        document.getElementById('fatCurrDateRange').textContent = '--';
        document.getElementById('fatDiffDesc').textContent = '--';
        document.getElementById('fatLossPeriodTag').textContent = t('partialData');
      }}

      // Muscle Stats calculation
      const w1MuscleMed = getMedian(firstWeek.muscles);
      const targetMuscleMed = getMedian(targetWeek.muscles);

      if (w1MuscleMed !== null && targetMuscleMed !== null) {{
        const muscleDiff = targetMuscleMed - w1MuscleMed;
        const numWeeks = Math.max(1, targetWeekIdx);
        const muscleWeeklyRate = Math.abs(muscleDiff / numWeeks).toFixed(2);
        const muscleDiffAbs = Math.abs(muscleDiff).toFixed(2);

        document.getElementById('muscleStartDateRange').textContent = w1RangeStr;
        document.getElementById('muscleStartVal').textContent = `${{w1MuscleMed.toFixed(2)}} ${{unitStr}}`;

        document.getElementById('muscleCurrLabel').textContent = targetLabel;
        document.getElementById('muscleCurrDateRange').textContent = targetRangeStr;
        document.getElementById('muscleCurrVal').textContent = `${{targetMuscleMed.toFixed(2)}} ${{unitStr}}`;

        document.getElementById('musclePeriodTag').innerHTML = `${{periodTagText}} &bull; ${{numWeeks}} ${{t('weeksUnit')}}`;
        document.getElementById('muscleDiffDesc').textContent = `${{t('overWeeks')}} ${{numWeeks}} ${{t('weeksUnit')}} (${{w1MonStr}} → ${{targetSunStr}})`;

        const mDiffEl = document.getElementById('muscleDiffVal');
        if (muscleDiff > 0) {{
          mDiffEl.className = "font-extrabold text-xs sm:text-sm text-cyan-400 mt-0.5 block";
          mDiffEl.textContent = `+${{muscleDiffAbs}} ${{unitStr}} (+${{muscleWeeklyRate}} ${{unitStr}}/${{t('weeksUnit')}})`;
        }} else if (muscleDiff < 0) {{
          mDiffEl.className = "font-extrabold text-xs sm:text-sm text-amber-400 mt-0.5 block";
          mDiffEl.textContent = `-${{muscleDiffAbs}} ${{unitStr}} (-${{muscleWeeklyRate}} ${{unitStr}}/${{t('weeksUnit')}})`;
        }} else {{
          mDiffEl.className = "font-extrabold text-xs sm:text-sm text-slate-300 mt-0.5 block";
          mDiffEl.textContent = `0.00 ${{unitStr}} (0.00 ${{unitStr}}/${{t('weeksUnit')}})`;
        }}
      }} else {{
        document.getElementById('muscleStartVal').textContent = '--';
        document.getElementById('muscleCurrVal').textContent = '--';
        document.getElementById('muscleDiffVal').textContent = '--';
        document.getElementById('muscleStartDateRange').textContent = '--';
        document.getElementById('muscleCurrDateRange').textContent = '--';
        document.getElementById('muscleDiffDesc').textContent = '--';
        document.getElementById('musclePeriodTag').textContent = t('partialData');
      }}
    }}

    function updateStats() {{
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;
      
      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const unitStr = currentUnit;

      const latest = activeData[activeData.length - 1];
      const curW = (latest.weight_kg * mult).toFixed(1);
      document.getElementById('statCurrentWeight').textContent = curW;

      if (latest && latest.date) {{
        const parts = latest.date.split('-');
        const dObj = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));
        const daysShort = t('daysShort');
        const monthsShort = t('monthsShort');
        const dayStr = `${{daysShort[dObj.getDay()]}} ${{dObj.getDate()}} ${{monthsShort[dObj.getMonth()]}}`;
        const dateEl = document.getElementById('statWeightDate');
        if (dateEl) dateEl.textContent = `(${{dayStr}})`;
      }}

      // Total change relative to active data start
      const firstEntry = activeData[0];
      const totalDiff = (latest.weight_kg - firstEntry.weight_kg) * mult;
      document.getElementById('statTotalChange').innerHTML = formatDelta(totalDiff, unitStr);

      const ma7 = latest.ma_7d ? (latest.ma_7d * mult).toFixed(1) : curW;
      document.getElementById('stat7dAvg').textContent = ma7;

      const diff7d = ((SUMMARY.change_7d_kg || 0) * mult);
      document.getElementById('stat7dChange').innerHTML = formatDelta(diff7d, unitStr);

      // Difference between weekly medians: current week (in corso) − first week
      const weekWeights = new Map();
      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        const p = entry.date.split('-');
        const d = new Date(parseInt(p[0]), parseInt(p[1]) - 1, parseInt(p[2]));
        const mon = new Date(d);
        mon.setDate(d.getDate() - ((d.getDay() + 6) % 7));
        const key = `${{mon.getFullYear()}}-${{String(mon.getMonth() + 1).padStart(2, '0')}}-${{String(mon.getDate()).padStart(2, '0')}}`;
        if (!weekWeights.has(key)) weekWeights.set(key, []);
        weekWeights.get(key).push(entry.weight_kg * mult);
      }});
      const weekKeys = Array.from(weekWeights.keys()).sort();
      const medDiffEl = document.getElementById('stat30dChange');
      if (weekKeys.length > 0) {{
        // Current week counts only with >= 4 weigh-ins, otherwise use previous week
        const lastIdx = weekKeys.length - 1;
        const useCurrent = weekWeights.get(weekKeys[lastIdx]).length >= 4 || weekKeys.length === 1;
        const targetIdx = useCurrent ? lastIdx : lastIdx - 1;
        const firstMed = getMedian(weekWeights.get(weekKeys[0]));
        const targetMed = getMedian(weekWeights.get(weekKeys[targetIdx]));
        const medDiff = targetMed - firstMed;
        medDiffEl.textContent = (medDiff > 0 ? '+' : '') + medDiff.toFixed(1);
        medDiffEl.title = `Mediana ${{useCurrent ? 'sett. in corso' : 'sett. precedente'}} ${{targetMed.toFixed(2)}} ${{unitStr}} − prima sett. ${{firstMed.toFixed(2)}} ${{unitStr}}`;
        // Same week count as the boxplot (weeks from first to target, inclusive)
        const numWeeksMed = targetIdx + 1;
        document.getElementById('statMedWeeks').textContent = `${{t('weeksCountAfter')}} ${{numWeeksMed}} ${{numWeeksMed === 1 ? t('weekSingular') : t('weeksPlural')}}`;
      }} else {{
        medDiffEl.textContent = '--';
        document.getElementById('statMedWeeks').textContent = '';
      }}

      const weightsList = activeData.map(d => d.weight_kg).filter(w => w !== null && !isNaN(w));
      const minW = ((weightsList.length > 0 ? Math.min(...weightsList) : (SUMMARY.min_weight_kg || 0)) * mult).toFixed(1);
      const maxW = ((weightsList.length > 0 ? Math.max(...weightsList) : (SUMMARY.max_weight_kg || 0)) * mult).toFixed(1);
      document.getElementById('statMinMax').textContent = `${{minW}} - ${{maxW}} ${{unitStr}}`;

      document.getElementById('statBMI').textContent = latest.bmi ? latest.bmi.toFixed(1) : '--';
      document.getElementById('statBodyFat').textContent = latest.body_fat_pct ? `${{latest.body_fat_pct}}%` : '--';
      document.getElementById('statMuscle').textContent = latest.muscle_mass_kg ? `${{(latest.muscle_mass_kg * mult).toFixed(1)}} ${{unitStr}}` : '--';
      document.getElementById('statWater').textContent = latest.body_water_pct ? `${{latest.body_water_pct}}%` : '--';

      try {{ calculateFatLossStats(); }} catch(e) {{ console.error("Error in calculateFatLossStats:", e); }}
    }}


    function toggleDownloadMenu() {{
      const menu = document.getElementById('downloadMenuDropdown');
      if (menu) menu.classList.toggle('hidden');
    }}

    // Close download menu when clicking outside
    document.addEventListener('click', (e) => {{
      const btn = document.getElementById('btnDownloadToggle');
      const menu = document.getElementById('downloadMenuDropdown');
      if (menu && !menu.classList.contains('hidden')) {{
        if (btn && !btn.contains(e.target) && !menu.contains(e.target)) {{
          menu.classList.add('hidden');
        }}
      }}
    }});

    function resetWeightChartZoom() {{
      if (weightChartInstance && typeof weightChartInstance.resetZoom === 'function') {{
        weightChartInstance.resetZoom();
      }}
      const btn = document.getElementById('btnResetZoom');
      if (btn) btn.classList.add('hidden');
    }}

    function downloadData(format) {{
      const menu = document.getElementById('downloadMenuDropdown');
      if (menu) menu.classList.add('hidden');

      const dataToExport = getActiveData();
      if (!dataToExport || dataToExport.length === 0) {{
        alert(t('partialData') || 'No data');
        return;
      }}

      const dateStr = new Date().toISOString().slice(0, 10);
      let filename = `my_weight_${{dateStr}}.${{format}}`;
      let contentStr = '';
      let mimeType = '';

      if (format === 'json') {{
        mimeType = 'application/json';
        contentStr = JSON.stringify(dataToExport, null, 2);
      }} else {{
        mimeType = 'text/csv;charset=utf-8;';
        const headers = [
          'date', 'time', 'timestamp', 'weight_kg', 'weight_lbs',
          'ma_7d', 'ma_30d', 'change_prev_kg', 'change_from_start_kg',
          'bmi', 'body_fat_pct', 'body_water_pct', 'muscle_mass_kg',
          'bone_mass_kg', 'visceral_fat', 'metabolic_age', 'physique_rating', 'source'
        ];
        const rows = [headers.join(',')];
        dataToExport.forEach(d => {{
          const row = headers.map(h => {{
            const v = d[h];
            if (v === null || v === undefined) return '';
            const s = String(v);
            return s.includes(',') || s.includes('"') || s.includes('\\n') ? `"${{s.replace(/"/g, '""')}}"` : s;
          }});
          rows.push(row.join(','));
        }});
        contentStr = rows.join('\\n');
      }}

      // Check Android native download bridge
      if (window.Android && typeof window.Android.downloadFile === 'function') {{
        window.Android.downloadFile(filename, mimeType, contentStr);
        return;
      }}

      // Standard browser download
      const blob = new Blob([contentStr], {{ type: mimeType }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }}

    function renderMainChart() {{
      const ctx = document.getElementById('weightChart').getContext('2d');
      const filtered = getFilteredData();
      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const unitStr = currentUnit;

      const targetVal = targetWeightKg * mult;
      const targetInp = document.getElementById('targetWeightInput');
      if (targetInp && document.activeElement !== targetInp) {{
        targetInp.value = targetVal.toFixed(1);
      }}
      const targetUnitLbl = document.getElementById('targetUnitLabel');
      if (targetUnitLbl) targetUnitLbl.textContent = unitStr;

      const histLabels = filtered.map(d => d.date);
      const weights = filtered.map(d => (d.weight_kg * mult));
      const ma7 = filtered.map(d => d.ma_7d ? (d.ma_7d * mult) : null);
      const ma30 = filtered.map(d => d.ma_30d ? (d.ma_30d * mult) : null);

      // Distance to goal
      const latestEntry = filtered.length > 0 ? filtered[filtered.length - 1] : null;
      const latestWeight = latestEntry ? latestEntry.weight_kg * mult : null;
      const latestMa7 = (latestEntry && latestEntry.ma_7d) ? latestEntry.ma_7d * mult : latestWeight;
      const distEl = document.getElementById('targetDistVal');
      if (distEl && latestWeight !== null) {{
        const diff = latestWeight - targetVal;
        if (diff > 0.05) {{
          distEl.textContent = `-${{diff.toFixed(1)}} ${{unitStr}} ${{t('toGoal')}}`;
        }} else if (diff < -0.05) {{
          distEl.textContent = `+${{Math.abs(diff).toFixed(1)}} ${{unitStr}} ${{t('overGoal')}}`;
        }} else {{
          distEl.textContent = `0.0 ${{unitStr}} (${{t('reached')}} 🎉)`;
        }}
      }}

      // 7-day MA linear regression slope calculation over recent points (up to 28 days)
      const recentWithMa = filtered.filter(d => d.ma_7d !== null && d.ma_7d !== undefined);
      const recentEntries = recentWithMa.slice(-28);
      let slopePerDay = 0;
      if (recentEntries.length >= 4) {{
        const n = recentEntries.length;
        let sumX = 0, sumY = 0, sumXY = 0, sumX2 = 0;
        recentEntries.forEach((e, i) => {{
          const y = e.ma_7d * mult;
          sumX += i;
          sumY += y;
          sumXY += i * y;
          sumX2 += i * i;
        }});
        const denom = (n * sumX2 - sumX * sumX);
        if (denom !== 0) {{
          slopePerDay = (n * sumXY - sumX * sumY) / denom;
        }}
      }}

      // Forecast future trajectory
      const futureLabels = [];
      const forecastPoints = [];
      const badgeEl = document.getElementById('forecastDateBadge');

      if (latestEntry && latestMa7 !== null) {{
        const diffToTarget = targetVal - latestMa7;
        const monthsShort = t('monthsShort');

        if (Math.abs(diffToTarget) <= 0.1) {{
          if (badgeEl) badgeEl.innerHTML = `<span class="text-emerald-400">🎉 ${{t('goal')}} ${{t('reached')}}</span>`;
        }} else if (diffToTarget < 0 && slopePerDay < -0.005) {{
          const daysNeeded = Math.min(365, Math.max(1, Math.round(Math.abs(diffToTarget) / Math.abs(slopePerDay))));
          const lastDateParts = latestEntry.date.split('-');
          const lastDateObj = new Date(parseInt(lastDateParts[0]), parseInt(lastDateParts[1]) - 1, parseInt(lastDateParts[2]));
          const targetDateObj = new Date(lastDateObj);
          targetDateObj.setDate(lastDateObj.getDate() + daysNeeded);

          const targetDateStr = `${{targetDateObj.getDate()}} ${{monthsShort[targetDateObj.getMonth()]}} ${{targetDateObj.getFullYear()}}`;
          const weeksNeeded = (daysNeeded / 7).toFixed(1);
          const weeklyRate = (Math.abs(slopePerDay) * 7).toFixed(2);

          if (badgeEl) badgeEl.innerHTML = `<span>🎯 <strong>${{targetDateStr}}</strong> (~${{weeksNeeded}} ${{t('weeksUnit')}} @ -${{weeklyRate}} ${{unitStr}}/${{t('weeksUnit')}})</span>`;

          const stepCount = Math.min(daysNeeded, 120);
          for (let i = 1; i <= stepCount; i++) {{
            const futureD = new Date(lastDateObj);
            futureD.setDate(lastDateObj.getDate() + i);
            futureLabels.push(futureD.toISOString().slice(0, 10));
            const projWeight = Math.max(targetVal, latestMa7 + slopePerDay * i);
            forecastPoints.push(projWeight);
          }}
        }} else if (diffToTarget > 0 && slopePerDay > 0.005) {{
          const daysNeeded = Math.min(365, Math.max(1, Math.round(diffToTarget / slopePerDay)));
          const lastDateParts = latestEntry.date.split('-');
          const lastDateObj = new Date(parseInt(lastDateParts[0]), parseInt(lastDateParts[1]) - 1, parseInt(lastDateParts[2]));
          const targetDateObj = new Date(lastDateObj);
          targetDateObj.setDate(lastDateObj.getDate() + daysNeeded);

          const targetDateStr = `${{targetDateObj.getDate()}} ${{monthsShort[targetDateObj.getMonth()]}} ${{targetDateObj.getFullYear()}}`;
          const weeksNeeded = (daysNeeded / 7).toFixed(1);
          const weeklyRate = (slopePerDay * 7).toFixed(2);

          if (badgeEl) badgeEl.innerHTML = `<span>🎯 <strong>${{targetDateStr}}</strong> (~${{weeksNeeded}} ${{t('weeksUnit')}} @ +${{weeklyRate}} ${{unitStr}}/${{t('weeksUnit')}})</span>`;

          const stepCount = Math.min(daysNeeded, 120);
          for (let i = 1; i <= stepCount; i++) {{
            const futureD = new Date(lastDateObj);
            futureD.setDate(lastDateObj.getDate() + i);
            futureLabels.push(futureD.toISOString().slice(0, 10));
            const projWeight = Math.min(targetVal, latestMa7 + slopePerDay * i);
            forecastPoints.push(projWeight);
          }}
        }} else {{
          const weeklyRate = (slopePerDay * 7).toFixed(2);
          if (badgeEl) badgeEl.innerHTML = `<span class="text-amber-400">${{t('stableTrend')}} (${{weeklyRate >= 0 ? '+' : ''}}${{weeklyRate}} ${{unitStr}}/${{t('weeksUnit')}})</span>`;
        }}
      }}

      // Compute trend oscillation band (moving average +/- average typical oscillation)
      const validWeights = weights.filter(w => w !== null && !isNaN(w));
      let meanOscillation = 0.5; // default in kg
      if (validWeights.length >= 2) {{
        let diffSum = 0, diffCnt = 0;
        for (let i = 1; i < validWeights.length; i++) {{
          diffSum += Math.abs(validWeights[i] - validWeights[i-1]);
          diffCnt++;
        }}
        if (diffCnt > 0) meanOscillation = Math.max(0.35, (diffSum / diffCnt) * 1.25);
      }}

      const trendUpperBand = [];
      const trendLowerBand = [];
      for (let i = 0; i < weights.length; i++) {{
        const center = ma7[i] !== null ? ma7[i] : weights[i];
        if (center !== null && center !== undefined) {{
          trendUpperBand.push(parseFloat((center + meanOscillation).toFixed(2)));
          trendLowerBand.push(parseFloat((center - meanOscillation).toFixed(2)));
        }} else {{
          trendUpperBand.push(null);
          trendLowerBand.push(null);
        }}
      }}

      const allLabels = [...histLabels, ...futureLabels];
      const paddedWeights = [...weights, ...Array(futureLabels.length).fill(null)];
      const paddedUpperBand = [...trendUpperBand, ...Array(futureLabels.length).fill(null)];
      const paddedLowerBand = [...trendLowerBand, ...Array(futureLabels.length).fill(null)];

      const forecastSeries = Array(Math.max(0, histLabels.length - 1)).fill(null);
      if (latestMa7 !== null && forecastPoints.length > 0) {{
        forecastSeries.push(latestMa7);
        forecastSeries.push(...forecastPoints);
      }} else if (histLabels.length > 0) {{
        forecastSeries.push(null);
      }}

      const targetSeries = Array(allLabels.length).fill(targetVal);

      const allValues = [...paddedWeights, ...paddedUpperBand, ...paddedLowerBand, targetVal, ...forecastPoints].filter(v => v !== null && !isNaN(v));
      const minW = allValues.length > 0 ? Math.floor(Math.min(...allValues) - 1) : undefined;
      const maxW = allValues.length > 0 ? Math.ceil(Math.max(...allValues) + 1) : undefined;

      if (weightChartInstance) {{
        weightChartInstance.destroy();
      }}

      const gradient = ctx.createLinearGradient(0, 0, 0, 300);
      gradient.addColorStop(0, 'rgba(99, 102, 241, 0.35)');
      gradient.addColorStop(1, 'rgba(99, 102, 241, 0.0)');

      weightChartInstance = new Chart(ctx, {{
        type: 'line',
        data: {{
          labels: allLabels,
          datasets: [
            {{
              label: `${{t('chartTrendBand')}} (Upper)`,
              data: paddedUpperBand,
              borderColor: 'transparent',
              backgroundColor: 'transparent',
              borderWidth: 0,
              fill: false,
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.3
            }},
            {{
              label: `${{t('chartTrendBand')}} (±${{meanOscillation.toFixed(2)}} ${{unitStr}})`,
              data: paddedLowerBand,
              borderColor: 'transparent',
              backgroundColor: 'rgba(99, 102, 241, 0.15)',
              borderWidth: 0,
              fill: '-1',
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.3
            }},
            {{
              label: `${{t('chartDailyWeight')}} (${{unitStr}})`,
              data: paddedWeights,
              borderColor: '#818cf8',
              backgroundColor: gradient,
              borderWidth: 2.5,
              fill: false,
              tension: 0.25,
              pointBackgroundColor: '#6366f1',
              pointBorderColor: '#ffffff',
              pointHoverRadius: 6,
              pointRadius: filtered.length > 60 ? 2 : 4,
            }},
            {{
              label: t('chartForecast7g'),
              data: forecastSeries,
              borderColor: '#06b6d4',
              borderWidth: 2.2,
              borderDash: [4, 4],
              fill: false,
              tension: 0.1,
              pointRadius: 0,
              pointHoverRadius: 4,
            }},
            {{
              label: `${{t('chartTarget')}} (${{targetVal.toFixed(1)}} ${{unitStr}})`,
              data: targetSeries,
              borderColor: '#f59e0b',
              borderWidth: 2,
              borderDash: [6, 4],
              fill: false,
              tension: 0,
              pointRadius: 0,
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{
            mode: 'index',
            intersect: false,
          }},
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltip');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            zoom: {{
              pan: {{
                enabled: true,
                mode: 'x',
                modifierKey: null
              }},
              zoom: {{
                wheel: {{
                  enabled: true,
                  speed: 0.05
                }},
                pinch: {{
                  enabled: true
                }},
                mode: 'x',
                onZoom: function({{ chart }}) {{
                  const btn = document.getElementById('btnResetZoom');
                  if (btn) btn.classList.remove('hidden');
                }}
              }}
            }},
            legend: {{
              position: 'top',
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                usePointStyle: true,
                font: {{ family: 'Inter', size: 12 }},
                filter: (item) => !item.text.includes('(Upper)')
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltip');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              filter: (item) => item.datasetIndex !== 0,
              callbacks: {{
                label: function(context) {{
                  const val = context.parsed.y;
                  if (val === null || val === undefined) return '';
                  if (context.datasetIndex === 1) {{
                    const lo = paddedLowerBand[context.dataIndex];
                    const hi = paddedUpperBand[context.dataIndex];
                    if (lo !== null && lo !== undefined && hi !== null && hi !== undefined) {{
                      return `${{t('chartTrendBand')}}: ${{lo.toFixed(1)}} – ${{hi.toFixed(1)}} ${{unitStr}}`;
                    }}
                    return '';
                  }}
                  return `${{context.dataset.label}}: ${{val.toFixed(1)}} ${{unitStr}}`;
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#64748b', maxTicksLimit: 10 }}
            }},
            y: {{
              min: minW,
              max: maxW,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#64748b',
                callback: (val) => `${{val.toFixed(1)}} ${{unitStr}}`
              }}
            }}
          }}
        }}
      }});
    }}

    function renderCompositionChart() {{
      const ctx = document.getElementById('compositionChart').getContext('2d');
      const activeData = getActiveData();
      const filtered = activeData.filter(d => d.body_fat_pct !== null || d.muscle_mass_kg !== null);
      if (filtered.length === 0) return;

      const labels = filtered.map(d => d.date);
      const fat = filtered.map(d => d.body_fat_pct);
      const water = filtered.map(d => d.body_water_pct);

      const validVals = [...fat, ...water].filter(v => v !== null && !isNaN(v));
      const minPct = validVals.length > 0 ? Math.floor(Math.min(...validVals) - 2) : undefined;
      const maxPct = validVals.length > 0 ? Math.ceil(Math.max(...validVals) + 2) : undefined;

      if (compChartInstance) compChartInstance.destroy();

      compChartInstance = new Chart(ctx, {{
        type: 'line',
        data: {{
          labels: labels,
          datasets: [
            {{
              label: t('chartFatPct'),
              data: fat,
              borderColor: '#c084fc',
              backgroundColor: 'rgba(192, 132, 252, 0.1)',
              borderWidth: 2,
              tension: 0.3,
              pointRadius: 2,
              yAxisID: 'y'
            }},
            {{
              label: t('chartWaterPct'),
              data: water,
              borderColor: '#22d3ee',
              backgroundColor: 'transparent',
              borderWidth: 2,
              tension: 0.3,
              pointRadius: 2,
              yAxisID: 'y'
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{
            mode: 'index',
            intersect: false,
          }},
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipComp');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{ labels: {{ color: '#94a3b8', boxWidth: 12, usePointStyle: true }} }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipComp');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }}
            }}
          }},
          scales: {{
            x: {{ grid: {{ color: 'rgba(255, 255, 255, 0.05)' }}, ticks: {{ color: '#64748b', maxTicksLimit: 6 }} }},
            y: {{
              min: minPct,
              max: maxPct,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#64748b', callback: (v) => `${{v}}%` }}
            }}
          }}
        }}
      }});
    }}


    function renderWeeklyBoxplot() {{
      const canvas = document.getElementById('weeklyBoxplotChart');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;

      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;

      // Group entries by Monday-Sunday calendar week
      const weeksMap = new Map();

      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        
        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));
        
        // Find Monday of this week (0=Mon, 6=Sun)
        const dayOfWeek = (d.getDay() + 6) % 7;
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);
        
        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);

        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            weights: []
          }});
        }}
        weeksMap.get(key).weights.push(entry.weight_kg * mult);
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const totalWeeksCount = sortedWeeks.length;
      const windowSize = 9;

      // Calculate slice based on boxplotOffset & boxplotShowAll
      let visibleWeeks = sortedWeeks;
      let startIdx = 0;
      let endIdx = totalWeeksCount;

      if (!boxplotShowAll && totalWeeksCount > windowSize) {{
        const maxOffset = 0;
        const minOffset = -(Math.ceil((totalWeeksCount - windowSize) / windowSize));
        boxplotOffset = Math.max(minOffset, Math.min(maxOffset, boxplotOffset));

        endIdx = totalWeeksCount + (boxplotOffset * windowSize);
        endIdx = Math.max(windowSize, Math.min(totalWeeksCount, endIdx));
        startIdx = Math.max(0, endIdx - windowSize);
        visibleWeeks = sortedWeeks.slice(startIdx, endIdx);
      }}

      // Update indicator and buttons
      const indEl = document.getElementById('boxplotPageIndicator');
      const prevBtn = document.getElementById('btnPrevBoxplotWeeks');
      const nextBtn = document.getElementById('btnNextBoxplotWeeks');
      const toggleBtn = document.getElementById('btnToggleAllBoxplotWeeks');

      if (indEl) {{
        if (boxplotShowAll || totalWeeksCount <= windowSize) {{
          indEl.textContent = `${{totalWeeksCount}} / ${{totalWeeksCount}}`;
          if (prevBtn) prevBtn.disabled = true;
          if (nextBtn) nextBtn.disabled = true;
          if (prevBtn) prevBtn.classList.add('opacity-40', 'cursor-not-allowed');
          if (nextBtn) nextBtn.classList.add('opacity-40', 'cursor-not-allowed');
        }} else {{
          indEl.textContent = `${{startIdx + 1}}-${{endIdx}} ${{t('ofTotalWeeks')}} ${{totalWeeksCount}}`;
          const canPrev = startIdx > 0;
          const canNext = endIdx < totalWeeksCount;
          if (prevBtn) {{
            prevBtn.disabled = !canPrev;
            prevBtn.classList.toggle('opacity-40', !canPrev);
            prevBtn.classList.toggle('cursor-not-allowed', !canPrev);
          }}
          if (nextBtn) {{
            nextBtn.disabled = !canNext;
            nextBtn.classList.toggle('opacity-40', !canNext);
            nextBtn.classList.toggle('cursor-not-allowed', !canNext);
          }}
        }}
      }}
      if (toggleBtn) {{
        toggleBtn.textContent = boxplotShowAll ? t('btnRecentWeeks') : t('btnAllWeeks');
      }}

      const monthsShort = t('monthsShort');
      const labels = [];
      const boxData = [];
      const bgColors = [];
      const borderColors = [];

      visibleWeeks.forEach(([key, info], idx) => {{
        const isCurrentWeek = (startIdx + idx === totalWeeksCount - 1);
        const monStr = `${{info.monday.getDate()}} ${{monthsShort[info.monday.getMonth()]}}`;
        const sunStr = `${{info.sunday.getDate()}} ${{monthsShort[info.sunday.getMonth()]}}`;
        const label = `${{monStr}} - ${{sunStr}}${{isCurrentWeek ? ' (' + t('inProgressWeek') + ')' : ''}}`;
        
        labels.push(label);
        boxData.push(info.weights);

        if (isCurrentWeek) {{
          bgColors.push('rgba(34, 211, 238, 0.35)'); // cyan for current week
          borderColors.push('#22d3ee');
        }} else {{
          bgColors.push('rgba(99, 102, 241, 0.35)'); // indigo for past weeks
          borderColors.push('#818cf8');
        }}
      }});

      const flatWeights = boxData.flat().filter(w => w !== null && !isNaN(w));
      const minW = flatWeights.length > 0 ? Math.floor(Math.min(...flatWeights) - 1) : undefined;
      const maxW = flatWeights.length > 0 ? Math.ceil(Math.max(...flatWeights) + 1) : undefined;

      const completedWeeksRanges = sortedWeeks
        .filter(([_, info]) => info.weights.length >= 3)
        .map(([_, info]) => Math.max(...info.weights) - Math.min(...info.weights));

      const avgOscillation = completedWeeksRanges.length > 0 
        ? (completedWeeksRanges.reduce((a, b) => a + b, 0) / completedWeeksRanges.length).toFixed(2)
        : null;

      const badge = document.getElementById('boxplotRangeBadge');
      if (badge) {{
        badge.textContent = avgOscillation !== null 
          ? `${{t('typicalOscillation')}} ~${{avgOscillation}} ${{currentUnit}} (±${{(avgOscillation/2).toFixed(2)}} ${{currentUnit}})`
          : `${{t('typicalOscillation')}} --`;
      }}

      if (weeklyBoxplotInstance) {{
        weeklyBoxplotInstance.destroy();
      }}

      weeklyBoxplotInstance = new Chart(ctx, {{
        type: 'boxplot',
        data: {{
          labels: labels,
          datasets: [{{
            label: `${{t('chartWeightDist')}} (${{currentUnit}})`,
            data: boxData,
            backgroundColor: bgColors,
            borderColor: borderColors,
            borderWidth: 1.5,
            itemRadius: 3.5,
            itemBackgroundColor: 'rgba(255, 255, 255, 0.7)',
            itemBorderColor: '#0f172a',
            itemBorderWidth: 1,
            outlierBackgroundColor: '#f43f5e',
            outlierBorderColor: '#fda4af',
            padding: 8
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipBoxplot');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{
              display: true,
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                font: {{ family: 'Inter', size: 12 }}
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipBoxplot');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              callbacks: {{
                afterBody: function(context) {{
                  const item = context[0];
                  if (!item) return '';
                  const rawArr = visibleWeeks[item.dataIndex][1].weights;
                  const count = rawArr.length;
                  if (count === 0) return '';
                  const avg = (rawArr.reduce((a, b) => a + b, 0) / count).toFixed(2);
                  const minVal = Math.min(...rawArr).toFixed(2);
                  const maxVal = Math.max(...rawArr).toFixed(2);
                  const rangeVal = (Math.max(...rawArr) - Math.min(...rawArr)).toFixed(2);
                  const medVal = getMedian(rawArr).toFixed(2);

                  return `
${{t('chartWeighInsCount')}} ${{count}} ${{t('weighInsDays')}}` +
                         `
${{t('chartMedian')}} ${{medVal}} ${{currentUnit}} (${{t('chartAverage')}} ${{avg}} ${{currentUnit}})` +
                         `
${{t('chartOscillationRange')}} ${{rangeVal}} ${{currentUnit}}` +
                         `
(Min: ${{minVal}} - Max: ${{maxVal}} ${{currentUnit}})`;
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#94a3b8', font: {{ family: 'Inter', size: 11 }} }}
            }},
            y: {{
              min: minW,
              max: maxW,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#64748b',
                callback: (val) => `${{val.toFixed(1)}} ${{currentUnit}}`
              }}
            }}
          }}
        }}
      }});
    }}

    function renderWeeklyFatLossChart() {{
      const canvas = document.getElementById('weeklyFatLossChart');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;

      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const unitStr = currentUnit;

      const weeksMap = new Map();
      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));
        const dayOfWeek = (d.getDay() + 6) % 7;
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);
        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);
        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            weights: [],
            bodyFats: [],
            fatWeights: []
          }});
        }}
        weeksMap.get(key).weights.push(entry.weight_kg * mult);
        if (entry.body_fat_pct !== null && entry.body_fat_pct !== undefined && !isNaN(entry.body_fat_pct)) {{
          weeksMap.get(key).bodyFats.push(entry.body_fat_pct);
          weeksMap.get(key).fatWeights.push((entry.weight_kg * mult) * (entry.body_fat_pct / 100));
        }}
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const monthsShort = t('monthsShort');
      const labels = [];
      const totalFatMassLine = [];

      sortedWeeks.forEach(([key, info], idx) => {{
        const isCurrentWeek = (idx === sortedWeeks.length - 1);
        const monStr = `${{info.monday.getDate()}} ${{monthsShort[info.monday.getMonth()]}}`;
        const sunStr = `${{info.sunday.getDate()}} ${{monthsShort[info.sunday.getMonth()]}}`;
        const label = `${{monStr}} - ${{sunStr}}${{isCurrentWeek ? ' (' + t('inProgressWeek') + ')' : ''}}`;
        labels.push(label);

        const medW = getMedian(info.weights);
        const medF = getMedian(info.bodyFats);

        if (medW !== null && medF !== null) {{
          const fatMass = medW * (medF / 100);
          totalFatMassLine.push(parseFloat(fatMass.toFixed(2)));
        }} else {{
          totalFatMassLine.push(null);
        }}
      }});

      const fatMinBand = [];
      const fatMaxBand = [];
      sortedWeeks.forEach(([key, info]) => {{
        const fats = info.fatWeights || [];
        if (fats.length > 0) {{
          fatMinBand.push(parseFloat(Math.min(...fats).toFixed(2)));
          fatMaxBand.push(parseFloat(Math.max(...fats).toFixed(2)));
        }} else {{
          fatMinBand.push(null);
          fatMaxBand.push(null);
        }}
      }});

      const validFatVals = [...totalFatMassLine, ...fatMinBand, ...fatMaxBand].filter(v => v !== null && !isNaN(v));
      const minFat = validFatVals.length > 0 ? Math.floor(Math.min(...validFatVals) - 0.5) : undefined;
      const maxFat = validFatVals.length > 0 ? Math.ceil(Math.max(...validFatVals) + 0.5) : undefined;

      if (weeklyFatLossInstance) {{
        weeklyFatLossInstance.destroy();
      }}

      const gradient = ctx.createLinearGradient(0, 0, 0, 260);
      gradient.addColorStop(0, 'rgba(168, 85, 247, 0.35)');
      gradient.addColorStop(1, 'rgba(168, 85, 247, 0.0)');

      weeklyFatLossInstance = new Chart(ctx, {{
        type: 'line',
        data: {{
          labels: labels,
          datasets: [
            {{
              label: `${{t('chartWeeklyRangeBand')}} (Max)`,
              data: fatMaxBand,
              borderColor: 'transparent',
              backgroundColor: 'transparent',
              borderWidth: 0,
              fill: false,
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.25
            }},
            {{
              label: `${{t('chartWeeklyRangeBand')}} (Min-Max)`,
              data: fatMinBand,
              borderColor: 'transparent',
              backgroundColor: 'rgba(168, 85, 247, 0.18)',
              borderWidth: 0,
              fill: '-1',
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.25
            }},
            {{
              label: `${{t('chartFatMassEst')}} (${{unitStr}})`,
              data: totalFatMassLine,
              borderColor: '#c084fc',
              backgroundColor: gradient,
              borderWidth: 2.5,
              fill: false,
              tension: 0.25,
              pointBackgroundColor: '#a855f7',
              pointBorderColor: '#ffffff',
              pointBorderWidth: 1.5,
              pointRadius: 4.5,
              pointHoverRadius: 6.5
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{
            mode: 'index',
            intersect: false
          }},
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipFat');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{
              display: true,
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                font: {{ family: 'Inter', size: 12 }},
                filter: (item) => !item.text.includes('(Max)')
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              filter: (item) => item.datasetIndex !== 0,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipFat');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              callbacks: {{
                label: function(context) {{
                  const val = context.parsed.y;
                  if (val === null || val === undefined) return '';
                  if (context.datasetIndex === 1) {{
                    const minV = fatMinBand[context.dataIndex];
                    const maxV = fatMaxBand[context.dataIndex];
                    if (minV !== null && maxV !== null) {{
                      return `${{t('chartWeeklyRangeBand')}}: ${{minV.toFixed(2)}} – ${{maxV.toFixed(2)}} ${{unitStr}}`;
                    }}
                    return '';
                  }}
                  return `${{t('chartFatMassLabel')}}: ${{val.toFixed(2)}} ${{unitStr}}`;
                }},
                afterBody: function(context) {{
                  const item = context[0];
                  if (!item) return '';
                  const idx = item.dataIndex;
                  const wInfo = sortedWeeks[idx][1];
                  const medW = getMedian(wInfo.weights);
                  const medF = getMedian(wInfo.bodyFats);
                  let extra = '';
                  if (idx > 0 && totalFatMassLine[idx] !== null && totalFatMassLine[idx - 1] !== null) {{
                    const diff = totalFatMassLine[idx] - totalFatMassLine[idx - 1];
                    const diffSign = diff > 0 ? '+' : '';
                    const diffWord = diff < 0 ? ` (${{Math.abs(diff).toFixed(2)}} ${{unitStr}} ${{t('lostWord')}})` : diff > 0 ? ` (+${{diff.toFixed(2)}} ${{unitStr}} ${{t('takenWord')}})` : '';
                    extra = `
${{t('diffVsPrevWeek')}} ${{diffSign}}${{diff.toFixed(2)}} ${{unitStr}}${{diffWord}}`;
                  }}
                  if (medW !== null && medF !== null) {{
                    return `${{t('chartWeighIns')}} ${{wInfo.weights.length}} ${{t('weighInsDays')}}
${{t('chartMedianWeight')}} ${{medW.toFixed(1)}} ${{unitStr}}
${{t('chartMedianFat')}} ${{medF.toFixed(1)}}%${{extra}}`;
                  }}
                  return '';
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#94a3b8', font: {{ family: 'Inter', size: 11 }} }}
            }},
            y: {{
              min: minFat,
              max: maxFat,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#c084fc',
                callback: (v) => `${{Number(v).toFixed(1)}} ${{unitStr}}`
              }},
              title: {{
                display: true,
                text: `${{t('chartFatMassLabel')}} (${{unitStr}})`,
                color: '#c084fc',
                font: {{ size: 11 }}
              }}
            }}
          }}
        }}
      }});
    }}

    function renderWeeklyMuscleChart() {{
      const canvas = document.getElementById('weeklyMuscleChart');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;

      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const unitStr = currentUnit;

      const weeksMap = new Map();
      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));
        const dayOfWeek = (d.getDay() + 6) % 7;
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);
        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);
        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            weights: [],
            muscles: []
          }});
        }}
        weeksMap.get(key).weights.push(entry.weight_kg * mult);
        if (entry.muscle_mass_kg !== null && entry.muscle_mass_kg !== undefined && !isNaN(entry.muscle_mass_kg)) {{
          weeksMap.get(key).muscles.push(entry.muscle_mass_kg * mult);
        }}
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const monthsShort = t('monthsShort');
      const labels = [];
      const totalMuscleLine = [];

      sortedWeeks.forEach(([key, info], idx) => {{
        const isCurrentWeek = (idx === sortedWeeks.length - 1);
        const monStr = `${{info.monday.getDate()}} ${{monthsShort[info.monday.getMonth()]}}`;
        const sunStr = `${{info.sunday.getDate()}} ${{monthsShort[info.sunday.getMonth()]}}`;
        const label = `${{monStr}} - ${{sunStr}}${{isCurrentWeek ? ' (' + t('inProgressWeek') + ')' : ''}}`;
        labels.push(label);

        const medM = getMedian(info.muscles);
        if (medM !== null) {{
          totalMuscleLine.push(parseFloat(medM.toFixed(2)));
        }} else {{
          totalMuscleLine.push(null);
        }}
      }});

      const muscleMinBand = [];
      const muscleMaxBand = [];
      sortedWeeks.forEach(([key, info]) => {{
        const validM = (info.muscles || []).filter(m => m !== null && !isNaN(m));
        if (validM.length > 0) {{
          muscleMinBand.push(parseFloat(Math.min(...validM).toFixed(2)));
          muscleMaxBand.push(parseFloat(Math.max(...validM).toFixed(2)));
        }} else {{
          muscleMinBand.push(null);
          muscleMaxBand.push(null);
        }}
      }});

      const validMuscleVals = [...totalMuscleLine, ...muscleMinBand, ...muscleMaxBand].filter(v => v !== null && !isNaN(v));
      const minMuscle = validMuscleVals.length > 0 ? Math.floor(Math.min(...validMuscleVals) - 0.5) : undefined;
      const maxMuscle = validMuscleVals.length > 0 ? Math.ceil(Math.max(...validMuscleVals) + 0.5) : undefined;

      if (weeklyMuscleInstance) {{
        weeklyMuscleInstance.destroy();
      }}

      const gradient = ctx.createLinearGradient(0, 0, 0, 260);
      gradient.addColorStop(0, 'rgba(6, 182, 212, 0.35)');
      gradient.addColorStop(1, 'rgba(6, 182, 212, 0.0)');

      weeklyMuscleInstance = new Chart(ctx, {{
        type: 'line',
        data: {{
          labels: labels,
          datasets: [
            {{
              label: `${{t('chartWeeklyRangeBand')}} (Max)`,
              data: muscleMaxBand,
              borderColor: 'transparent',
              backgroundColor: 'transparent',
              borderWidth: 0,
              fill: false,
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.25
            }},
            {{
              label: `${{t('chartWeeklyRangeBand')}} (Min-Max)`,
              data: muscleMinBand,
              borderColor: 'transparent',
              backgroundColor: 'rgba(6, 182, 212, 0.18)',
              borderWidth: 0,
              fill: '-1',
              pointRadius: 0,
              pointHoverRadius: 0,
              tension: 0.25
            }},
            {{
              label: `${{t('chartMuscleMassEst')}} (${{unitStr}})`,
              data: totalMuscleLine,
              borderColor: '#22d3ee',
              backgroundColor: gradient,
              borderWidth: 2.5,
              fill: false,
              tension: 0.25,
              pointBackgroundColor: '#06b6d4',
              pointBorderColor: '#ffffff',
              pointBorderWidth: 1.5,
              pointRadius: 4.5,
              pointHoverRadius: 6.5
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{
            mode: 'index',
            intersect: false
          }},
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipMuscle');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{
              display: true,
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                font: {{ family: 'Inter', size: 12 }},
                filter: (item) => !item.text.includes('(Max)')
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              filter: (item) => item.datasetIndex !== 0,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipMuscle');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              callbacks: {{
                label: function(context) {{
                  const val = context.parsed.y;
                  if (val === null || val === undefined) return '';
                  if (context.datasetIndex === 1) {{
                    const minV = muscleMinBand[context.dataIndex];
                    const maxV = muscleMaxBand[context.dataIndex];
                    if (minV !== null && maxV !== null) {{
                      return `${{t('chartWeeklyRangeBand')}}: ${{minV.toFixed(2)}} – ${{maxV.toFixed(2)}} ${{unitStr}}`;
                    }}
                    return '';
                  }}
                  return `${{t('chartMuscleMassLabel')}}: ${{val.toFixed(2)}} ${{unitStr}}`;
                }},
                afterBody: function(context) {{
                  const item = context[0];
                  if (!item) return '';
                  const idx = item.dataIndex;
                  const wInfo = sortedWeeks[idx][1];
                  const medM = getMedian(wInfo.muscles);
                  const medW = getMedian(wInfo.weights);
                  let extra = '';
                  if (idx > 0 && totalMuscleLine[idx] !== null && totalMuscleLine[idx - 1] !== null) {{
                    const diff = totalMuscleLine[idx] - totalMuscleLine[idx - 1];
                    const diffSign = diff > 0 ? '+' : '';
                    const diffWord = diff > 0 ? ` (+${{diff.toFixed(2)}} ${{unitStr}} ${{t('gainedWord')}})` : diff < 0 ? ` (${{Math.abs(diff).toFixed(2)}} ${{unitStr}} ${{t('lostWord')}})` : '';
                    extra = `
${{t('diffVsPrevWeek')}} ${{diffSign}}${{diff.toFixed(2)}} ${{unitStr}}${{diffWord}}`;
                  }}
                  if (medM !== null) {{
                    return `${{t('chartWeighIns')}} ${{wInfo.weights.length}} ${{t('weighInsDays')}}
${{t('chartMedianWeight')}} ${{medW ? medW.toFixed(1) : '--'}} ${{unitStr}}${{extra}}`;
                  }}
                  return '';
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#94a3b8', font: {{ family: 'Inter', size: 11 }} }}
            }},
            y: {{
              min: minMuscle,
              max: maxMuscle,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#22d3ee',
                callback: (v) => `${{Number(v).toFixed(1)}} ${{unitStr}}`
              }},
              title: {{
                display: true,
                text: `${{t('chartMuscleMassLabel')}} (${{unitStr}})`,
                color: '#22d3ee',
                font: {{ size: 11 }}
              }}
            }}
          }}
        }}
      }});
    }}

    
    function renderWeeklyFatBoxplot() {{
      const canvas = document.getElementById('weeklyFatBoxplotChart');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;

      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;

      // Group entries by Monday-Sunday calendar week
      const weeksMap = new Map();

      activeData.forEach(entry => {{
        if (!entry.date || entry.weight_kg === null || entry.weight_kg === undefined) return;
        if (entry.body_fat_pct === null || entry.body_fat_pct === undefined || isNaN(entry.body_fat_pct)) return;

        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));

        // Find Monday of this week (0=Mon, 6=Sun)
        const dayOfWeek = (d.getDay() + 6) % 7;
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);

        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);

        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            fatWeights: []
          }});
        }}
        const fatKg = entry.weight_kg * (entry.body_fat_pct / 100);
        weeksMap.get(key).fatWeights.push(parseFloat((fatKg * mult).toFixed(2)));
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const totalWeeksCount = sortedWeeks.length;
      const windowSize = 9;

      let visibleWeeks = sortedWeeks;
      let startIdx = 0;
      let endIdx = totalWeeksCount;

      if (!fatBoxplotShowAll && totalWeeksCount > windowSize) {{
        const maxOffset = 0;
        const minOffset = -(Math.ceil((totalWeeksCount - windowSize) / windowSize));
        fatBoxplotOffset = Math.max(minOffset, Math.min(maxOffset, fatBoxplotOffset));

        endIdx = totalWeeksCount + (fatBoxplotOffset * windowSize);
        endIdx = Math.max(windowSize, Math.min(totalWeeksCount, endIdx));
        startIdx = Math.max(0, endIdx - windowSize);
        visibleWeeks = sortedWeeks.slice(startIdx, endIdx);
      }}

      const indEl = document.getElementById('fatBoxplotPageIndicator');
      const prevBtn = document.getElementById('btnPrevFatBoxplotWeeks');
      const nextBtn = document.getElementById('btnNextFatBoxplotWeeks');
      const toggleBtn = document.getElementById('btnToggleAllFatBoxplotWeeks');

      if (indEl) {{
        if (fatBoxplotShowAll || totalWeeksCount <= windowSize) {{
          indEl.textContent = `${{totalWeeksCount}} / ${{totalWeeksCount}}`;
          if (prevBtn) prevBtn.disabled = true;
          if (nextBtn) nextBtn.disabled = true;
          if (prevBtn) prevBtn.classList.add('opacity-40', 'cursor-not-allowed');
          if (nextBtn) nextBtn.classList.add('opacity-40', 'cursor-not-allowed');
        }} else {{
          indEl.textContent = `${{startIdx + 1}}-${{endIdx}} ${{t('ofTotalWeeks')}} ${{totalWeeksCount}}`;
          const canPrev = startIdx > 0;
          const canNext = endIdx < totalWeeksCount;
          if (prevBtn) {{
            prevBtn.disabled = !canPrev;
            prevBtn.classList.toggle('opacity-40', !canPrev);
            prevBtn.classList.toggle('cursor-not-allowed', !canPrev);
          }}
          if (nextBtn) {{
            nextBtn.disabled = !canNext;
            nextBtn.classList.toggle('opacity-40', !canNext);
            nextBtn.classList.toggle('cursor-not-allowed', !canNext);
          }}
        }}
      }}
      if (toggleBtn) {{
        toggleBtn.textContent = fatBoxplotShowAll ? t('btnRecentWeeks') : t('btnAllWeeks');
      }}

      const monthsShort = t('monthsShort');
      const labels = [];
      const boxData = [];
      const bgColors = [];
      const borderColors = [];

      visibleWeeks.forEach(([key, info], idx) => {{
        const isCurrentWeek = (startIdx + idx === totalWeeksCount - 1);
        const monStr = `${{info.monday.getDate()}} ${{monthsShort[info.monday.getMonth()]}}`;
        const sunStr = `${{info.sunday.getDate()}} ${{monthsShort[info.sunday.getMonth()]}}`;
        const label = `${{monStr}} - ${{sunStr}}${{isCurrentWeek ? ' (' + t('inProgressWeek') + ')' : ''}}`;

        labels.push(label);
        boxData.push(info.fatWeights);

        if (isCurrentWeek) {{
          bgColors.push('rgba(192, 132, 252, 0.45)'); // purple-400 for current week
          borderColors.push('#c084fc');
        }} else {{
          bgColors.push('rgba(147, 51, 234, 0.35)'); // purple-600 for past weeks
          borderColors.push('#a855f7');
        }}
      }});

      const flatFats = boxData.flat().filter(w => w !== null && !isNaN(w));
      const minF = flatFats.length > 0 ? Math.floor(Math.min(...flatFats) - 0.5) : undefined;
      const maxF = flatFats.length > 0 ? Math.ceil(Math.max(...flatFats) + 0.5) : undefined;

      const completedWeeksRanges = sortedWeeks
        .filter(([_, info]) => info.fatWeights.length >= 3)
        .map(([_, info]) => Math.max(...info.fatWeights) - Math.min(...info.fatWeights));

      const avgOscillation = completedWeeksRanges.length > 0
        ? (completedWeeksRanges.reduce((a, b) => a + b, 0) / completedWeeksRanges.length).toFixed(2)
        : null;

      const badge = document.getElementById('fatBoxplotRangeBadge');
      if (badge) {{
        badge.textContent = avgOscillation !== null
          ? `${{t('typicalOscillation')}} ~${{avgOscillation}} ${{currentUnit}} (±${{(avgOscillation/2).toFixed(2)}} ${{currentUnit}})`
          : `${{t('typicalOscillation')}} --`;
      }}

      if (weeklyFatBoxplotInstance) {{
        weeklyFatBoxplotInstance.destroy();
      }}

      weeklyFatBoxplotInstance = new Chart(ctx, {{
        type: 'boxplot',
        data: {{
          labels: labels,
          datasets: [{{
            label: `${{t('chartFatMassDist')}} (${{currentUnit}})`,
            data: boxData,
            backgroundColor: bgColors,
            borderColor: borderColors,
            borderWidth: 1.5,
            itemRadius: 3.5,
            itemBackgroundColor: 'rgba(255, 255, 255, 0.7)',
            itemBorderColor: '#0f172a',
            itemBorderWidth: 1,
            outlierBackgroundColor: '#f43f5e',
            outlierBorderColor: '#fda4af',
            padding: 8
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipFatBoxplot');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{
              display: true,
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                font: {{ family: 'Inter', size: 12 }}
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipFatBoxplot');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              callbacks: {{
                afterBody: function(context) {{
                  const item = context[0];
                  if (!item) return '';
                  const rawArr = visibleWeeks[item.dataIndex][1].fatWeights;
                  const count = rawArr.length;
                  if (count === 0) return '';
                  const avg = (rawArr.reduce((a, b) => a + b, 0) / count).toFixed(2);
                  const minVal = Math.min(...rawArr).toFixed(2);
                  const maxVal = Math.max(...rawArr).toFixed(2);
                  const rangeVal = (Math.max(...rawArr) - Math.min(...rawArr)).toFixed(2);
                  const medVal = getMedian(rawArr).toFixed(2);

                  return `
${{t('chartWeighInsCount')}} ${{count}} ${{t('weighInsDays')}}` +
                         `
${{t('chartMedian')}} ${{medVal}} ${{currentUnit}} (${{t('chartAverage')}} ${{avg}} ${{currentUnit}})` +
                         `
${{t('chartOscillationRange')}} ${{rangeVal}} ${{currentUnit}}` +
                         `
(Min: ${{minVal}} - Max: ${{maxVal}} ${{currentUnit}})`;
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#94a3b8', font: {{ family: 'Inter', size: 11 }} }}
            }},
            y: {{
              min: minF,
              max: maxF,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#64748b',
                callback: (val) => `${{val.toFixed(1)}} ${{currentUnit}}`
              }}
            }}
          }}
        }}
      }});
    }}



    function renderWeeklyVisceralBoxplot() {{
      const canvas = document.getElementById('weeklyVisceralBoxplotChart');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const activeData = getActiveData();
      if (!activeData || activeData.length === 0) return;

      // Group entries by Monday-Sunday calendar week
      const weeksMap = new Map();

      activeData.forEach(entry => {{
        if (!entry.date || entry.visceral_fat === null || entry.visceral_fat === undefined || isNaN(entry.visceral_fat)) return;

        const parts = entry.date.split('-');
        const d = new Date(parseInt(parts[0]), parseInt(parts[1]) - 1, parseInt(parts[2]));

        // Find Monday of this week (0=Mon, 6=Sun)
        const dayOfWeek = (d.getDay() + 6) % 7;
        const mon = new Date(d);
        mon.setDate(d.getDate() - dayOfWeek);

        const sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);

        const key = mon.toISOString().slice(0, 10);
        if (!weeksMap.has(key)) {{
          weeksMap.set(key, {{
            monday: mon,
            sunday: sun,
            visceralValues: []
          }});
        }}
        weeksMap.get(key).visceralValues.push(parseFloat(entry.visceral_fat));
      }});

      const sortedWeeks = Array.from(weeksMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (sortedWeeks.length === 0) return;

      const totalWeeksCount = sortedWeeks.length;
      const windowSize = 9;

      let visibleWeeks = sortedWeeks;
      let startIdx = 0;
      let endIdx = totalWeeksCount;

      if (!visceralBoxplotShowAll && totalWeeksCount > windowSize) {{
        const maxOffset = 0;
        const minOffset = -(Math.ceil((totalWeeksCount - windowSize) / windowSize));
        visceralBoxplotOffset = Math.max(minOffset, Math.min(maxOffset, visceralBoxplotOffset));

        endIdx = totalWeeksCount + (visceralBoxplotOffset * windowSize);
        endIdx = Math.max(windowSize, Math.min(totalWeeksCount, endIdx));
        startIdx = Math.max(0, endIdx - windowSize);
        visibleWeeks = sortedWeeks.slice(startIdx, endIdx);
      }}

      const indEl = document.getElementById('visceralBoxplotPageIndicator');
      const prevBtn = document.getElementById('btnPrevVisceralBoxplotWeeks');
      const nextBtn = document.getElementById('btnNextVisceralBoxplotWeeks');
      const toggleBtn = document.getElementById('btnToggleAllVisceralBoxplotWeeks');

      if (indEl) {{
        if (visceralBoxplotShowAll || totalWeeksCount <= windowSize) {{
          indEl.textContent = `${{totalWeeksCount}} / ${{totalWeeksCount}}`;
          if (prevBtn) prevBtn.disabled = true;
          if (nextBtn) nextBtn.disabled = true;
          if (prevBtn) prevBtn.classList.add('opacity-40', 'cursor-not-allowed');
          if (nextBtn) nextBtn.classList.add('opacity-40', 'cursor-not-allowed');
        }} else {{
          indEl.textContent = `${{startIdx + 1}}-${{endIdx}} ${{t('ofTotalWeeks')}} ${{totalWeeksCount}}`;
          const canPrev = startIdx > 0;
          const canNext = endIdx < totalWeeksCount;
          if (prevBtn) {{
            prevBtn.disabled = !canPrev;
            prevBtn.classList.toggle('opacity-40', !canPrev);
            prevBtn.classList.toggle('cursor-not-allowed', !canPrev);
          }}
          if (nextBtn) {{
            nextBtn.disabled = !canNext;
            nextBtn.classList.toggle('opacity-40', !canNext);
            nextBtn.classList.toggle('cursor-not-allowed', !canNext);
          }}
        }}
      }}
      if (toggleBtn) {{
        toggleBtn.textContent = visceralBoxplotShowAll ? t('btnRecentWeeks') : t('btnAllWeeks');
      }}

      const monthsShort = t('monthsShort');
      const labels = [];
      const boxData = [];
      const bgColors = [];
      const borderColors = [];

      visibleWeeks.forEach(([key, info], idx) => {{
        const isCurrentWeek = (startIdx + idx === totalWeeksCount - 1);
        const monStr = `${{info.monday.getDate()}} ${{monthsShort[info.monday.getMonth()]}}`;
        const sunStr = `${{info.sunday.getDate()}} ${{monthsShort[info.sunday.getMonth()]}}`;
        const label = `${{monStr}} - ${{sunStr}}${{isCurrentWeek ? ' (' + t('inProgressWeek') + ')' : ''}}`;

        labels.push(label);
        boxData.push(info.visceralValues);

        if (isCurrentWeek) {{
          bgColors.push('rgba(251, 191, 36, 0.45)'); // amber-400 for current week
          borderColors.push('#fbbf24');
        }} else {{
          bgColors.push('rgba(245, 158, 11, 0.35)'); // amber-500 for past weeks
          borderColors.push('#f59e0b');
        }}
      }});

      const flatVals = boxData.flat().filter(v => v !== null && !isNaN(v));
      const minV = flatVals.length > 0 ? Math.max(0, Math.floor(Math.min(...flatVals) - 1)) : undefined;
      const maxV = flatVals.length > 0 ? Math.ceil(Math.max(...flatVals) + 1) : undefined;

      const completedWeeksRanges = sortedWeeks
        .filter(([_, info]) => info.visceralValues.length >= 3)
        .map(([_, info]) => Math.max(...info.visceralValues) - Math.min(...info.visceralValues));

      const avgOscillation = completedWeeksRanges.length > 0
        ? (completedWeeksRanges.reduce((a, b) => a + b, 0) / completedWeeksRanges.length).toFixed(2)
        : null;

      const badge = document.getElementById('visceralBoxplotRangeBadge');
      if (badge) {{
        badge.textContent = avgOscillation !== null
          ? `${{t('typicalOscillation')}} ~${{avgOscillation}} (±${{(avgOscillation/2).toFixed(2)}})`
          : `${{t('typicalOscillation')}} --`;
      }}

      if (weeklyVisceralBoxplotInstance) {{
        weeklyVisceralBoxplotInstance.destroy();
      }}

      weeklyVisceralBoxplotInstance = new Chart(ctx, {{
        type: 'boxplot',
        data: {{
          labels: labels,
          datasets: [{{
            label: t('chartVisceralFatDist'),
            data: boxData,
            backgroundColor: bgColors,
            borderColor: borderColors,
            borderWidth: 1.5,
            itemRadius: 3.5,
            itemBackgroundColor: 'rgba(255, 255, 255, 0.7)',
            itemBorderColor: '#0f172a',
            itemBorderWidth: 1,
            outlierBackgroundColor: '#f43f5e',
            outlierBorderColor: '#fda4af',
            padding: 8
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          onClick: (evt, activeElements, chart) => {{
            if (chart && chart.tooltip) {{
              const active = chart.tooltip.getActiveElements() || [];
              if (active.length > 0) {{
                chart.tooltip.setActiveElements([], {{ x: 0, y: 0 }});
                chart.update();
                const btn = document.getElementById('btnDismissTooltipVisceralBoxplot');
                if (btn) btn.classList.add('hidden');
              }}
            }}
          }},
          plugins: {{
            legend: {{
              display: true,
              labels: {{
                color: '#94a3b8',
                boxWidth: 12,
                font: {{ family: 'Inter', size: 12 }}
              }}
            }},
            tooltip: {{
              backgroundColor: '#0f172a',
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              borderColor: '#334155',
              borderWidth: 1,
              padding: 12,
              external: function(context) {{
                const btn = document.getElementById('btnDismissTooltipVisceralBoxplot');
                if (!btn) return;
                const tooltipModel = context.tooltip;
                if (tooltipModel.opacity === 0) {{
                  btn.classList.add('hidden');
                }} else {{
                  btn.classList.remove('hidden');
                }}
              }},
              callbacks: {{
                afterBody: function(context) {{
                  const item = context[0];
                  if (!item) return '';
                  const rawArr = visibleWeeks[item.dataIndex][1].visceralValues;
                  const count = rawArr.length;
                  if (count === 0) return '';
                  const avg = (rawArr.reduce((a, b) => a + b, 0) / count).toFixed(2);
                  const minVal = Math.min(...rawArr).toFixed(1);
                  const maxVal = Math.max(...rawArr).toFixed(1);
                  const rangeVal = (Math.max(...rawArr) - Math.min(...rawArr)).toFixed(1);
                  const medVal = getMedian(rawArr).toFixed(1);

                  return `\\n${{t('chartWeighInsCount')}} ${{count}} ${{t('weighInsDays')}}` +
                         `\\n${{t('chartMedian')}} ${{medVal}} (${{t('chartAverage')}} ${{avg}})` +
                         `\\n${{t('chartOscillationRange')}} ${{rangeVal}}` +
                         `\\n(Min: ${{minVal}} - Max: ${{maxVal}})`;
                }}
              }}
            }}
          }},
          scales: {{
            x: {{
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{ color: '#94a3b8', font: {{ family: 'Inter', size: 11 }} }}
            }},
            y: {{
              min: minV,
              max: maxV,
              grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
              ticks: {{
                color: '#64748b',
                stepSize: 1,
                callback: (val) => Number.isInteger(val) ? `${{val}}` : `${{val.toFixed(1)}}`
              }}
            }}
          }}
        }}
      }});
    }}


    function renderCharts() {{
      try {{ renderMainChart(); }} catch (e) {{ console.error("Error rendering main chart:", e); }}
      try {{ renderWeeklyBoxplot(); }} catch (e) {{ console.error("Error rendering weekly boxplot:", e); }}
      try {{ renderCompositionChart(); }} catch (e) {{ console.error("Error rendering composition chart:", e); }}
      try {{ renderWeeklyFatLossChart(); }} catch (e) {{ console.error("Error rendering weekly fat loss chart:", e); }}
      try {{ renderWeeklyMuscleChart(); }} catch (e) {{ console.error("Error rendering weekly muscle chart:", e); }}
      try {{ renderWeeklyFatBoxplot(); }} catch (e) {{ console.error("Error rendering weekly fat boxplot:", e); }}
      try {{ renderWeeklyVisceralBoxplot(); }} catch (e) {{ console.error("Error rendering weekly visceral boxplot:", e); }}
    }}

    function renderTable() {{
      const tbody = document.getElementById('dataTableBody');
      tbody.innerHTML = '';
      const mult = currentUnit === 'lbs' ? 2.20462 : 1.0;
      const activeData = getActiveData();
      const countEl = document.getElementById('tableCount');
      if (countEl) {{
        countEl.textContent = `${{activeData.length}} ${{t('weighedCountBadge')}}`;
      }}
      const reversed = [...activeData].reverse();

      reversed.forEach(row => {{
        const tr = document.createElement('tr');
        tr.className = 'hover:bg-slate-800/40 transition';
        
        const wVal = (row.weight_kg * mult).toFixed(2);
        const diffVal = row.change_prev_kg !== null && row.change_prev_kg !== undefined 
          ? (row.change_prev_kg * mult) 
          : null;
        const ma7Val = row.ma_7d ? (row.ma_7d * mult).toFixed(2) : '--';
        const muscleVal = row.muscle_mass_kg ? `${{(row.muscle_mass_kg * mult).toFixed(1)}} ${{currentUnit}}` : '--';

        tr.innerHTML = `
          <td class="py-2.5 px-3 font-medium text-white">${{row.date}}</td>
          <td class="py-2.5 px-3 text-slate-400">${{row.time || '--'}}</td>
          <td class="py-2.5 px-3 font-bold text-indigo-400">${{wVal}} ${{currentUnit}}</td>
          <td class="py-2.5 px-3">${{formatDelta(diffVal, currentUnit)}}</td>
          <td class="py-2.5 px-3 text-slate-300">${{ma7Val}} ${{currentUnit}}</td>
          <td class="py-2.5 px-3 text-slate-300">${{row.bmi ? row.bmi.toFixed(1) : '--'}}</td>
          <td class="py-2.5 px-3 text-purple-400 font-medium">${{row.body_fat_pct ? row.body_fat_pct + '%' : '--'}}</td>
          <td class="py-2.5 px-3 text-slate-300">${{muscleVal}}</td>
        `;
        tbody.appendChild(tr);
      }});
    }}

    document.addEventListener('DOMContentLoaded', () => {{
      applyTranslations();
      lucide.createIcons();
      
      const savedToken = localStorage.getItem('my_weight_auth_token') || sessionStorage.getItem('my_weight_auth_token');
      if (savedToken) {{
        document.getElementById('passwordInput').value = savedToken;
        handleUnlock();
      }} else if (!IS_ENCRYPTED) {{
        RAW_DATA = EMBEDDED_PAYLOAD.data.entries || [];
        SUMMARY = EMBEDDED_PAYLOAD.data.summary || {{}};
        revealDashboard();
      }}
    }});
  </script>
</body>
</html>
"""

    with open(index_file, "w", encoding="utf-8") as f:
        f.write(html_content)

    print(f"Generated dashboard HTML at {index_file}")


def parse_target_weight_env() -> float | None:
    raw = os.environ.get("GARMIN_TARGET_WEIGHT", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except (ValueError, TypeError):
        return None


def main():
    default_start = os.environ.get("GARMIN_START_DATE", "").strip() or get_default_start_date()
    default_target = parse_target_weight_env() or 80.0
    dashboard_password = (os.environ.get("DASHBOARD_PASSWORD") or os.environ.get("GARMIN_DASHBOARD_PASSWORD") or "").strip() or None

    parser = argparse.ArgumentParser(description="Fetch Garmin weight data and generate protected dashboard")
    parser.add_argument("--start-date", default=default_start,
                        help="Start date YYYY-MM-DD (defaults to Sep 1st this year)")
    parser.add_argument("--end-date", default=date.today().strftime("%Y-%m-%d"),
                        help="End date YYYY-MM-DD (defaults to today)")
    parser.add_argument("--target-weight", type=float, default=default_target,
                        help="Target weight goal in kg (optional)")
    parser.add_argument("--password", default=dashboard_password,
                        help="Password to encrypt the dashboard payload")
    parser.add_argument("--mock", action="store_true",
                        help="Generate synthetic mock data")
    args = parser.parse_args()

    email = os.environ.get("GARMIN_EMAIL", "").strip() or None
    password = os.environ.get("GARMIN_PASSWORD", "").strip() or None

    existing_data = load_existing_data()
    print(f"Loaded {len(existing_data)} existing records.")

    if not (decode_tokens_env() or (email and password)):
        print("Notice: No Garmin credentials or tokens provided. Refreshing dashboard from existing data.")
        new_data = []
    else:
        new_data = fetch_from_garmin(email, password, args.start_date, args.end_date)

    processed_data = merge_and_process_data(existing_data, new_data)
    save_data(processed_data)

    summary = compute_summary_stats(processed_data, target_weight_kg=args.target_weight)
    build_dashboard_html(processed_data, summary, password=args.password)
    print("Done! Dashboard is up to date.")


if __name__ == "__main__":
    main()
