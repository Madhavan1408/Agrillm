"""
utils/storage.py — Farmer profile + crop registry storage
──────────────────────────────────────────────────────────
FIXES:
  - Absolute project root pathing to avoid CWD-dependent file creation.
  - Safe JSON loading (handles missing or 0-byte files gracefully).
  - Atomic JSON writing to prevent file truncation / 0-byte corruption.
  - Automatic rebuild & sync of user_profiles.json, farmers_registry.json,
    and farmer_network.json from per-user profile JSONs in data/profiles/.
  - get_profile() never returns None — always returns {}.
  - save_profile() syncs to per-user file, user_profiles.json, farmer_network.json,
    and farmers_registry.json.
  - update_profile() safely merges without wiping existing keys.
"""

import os
import json
import logging
from typing import Optional

log = logging.getLogger(__name__)

# Absolute paths based on project root (og_rag)
_ROOT               = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR            = os.path.join(_ROOT, "data")
PROFILES_DIR        = os.path.join(DATA_DIR, "profiles")
REGISTRY_PATH       = os.path.join(DATA_DIR, "farmers_registry.json")
USER_PROFILES_PATH  = os.path.join(DATA_DIR, "user_profiles.json")
FARMER_NETWORK_PATH = os.path.join(DATA_DIR, "farmer_network.json")

os.makedirs(PROFILES_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)


# ═══════════════════════════════════════════════════════════════
# SAFE ATOMIC JSON I/O
# ═══════════════════════════════════════════════════════════════

def _safe_load_json(path: str, default=None):
    """Safely loads JSON from a file. Handles missing or empty/0-byte files gracefully."""
    if default is None:
        default = {}
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return default
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
            return data if data is not None else default
    except Exception as e:
        log.warning("Could not parse JSON from %s: %s", path, e)
        return default


def _safe_write_json(path: str, data) -> None:
    """Safely writes data to a JSON file using an atomic temp file."""
    temp_path = f"{path}.tmp"
    try:
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(temp_path, path)
    except Exception as e:
        log.error("Failed writing JSON to %s: %s", path, e)
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


# ═══════════════════════════════════════════════════════════════
# PROFILE HELPERS
# ═══════════════════════════════════════════════════════════════

def _profile_path(user_id: int) -> str:
    return os.path.join(PROFILES_DIR, f"{user_id}.json")


def is_new_user(user_id: int) -> bool:
    """Returns True if no profile file exists for this user yet."""
    return not os.path.exists(_profile_path(user_id))


def get_profile(user_id: int) -> dict:
    """
    Read profile from data/profiles/<uid>.json.
    Falls back to data/user_profiles.json for legacy users.
    ALWAYS returns a dict — never None.
    """
    path = _profile_path(user_id)

    # 1. Per-user file (primary)
    data = _safe_load_json(path, default={})
    if isinstance(data, dict) and data:
        log.debug("get_profile: loaded user=%s keys=%s", user_id, list(data.keys()))
        return data

    # 2. Legacy user_profiles.json fallback
    all_profiles = _safe_load_json(USER_PROFILES_PATH, default={})
    profile = all_profiles.get(str(user_id)) or all_profiles.get(user_id)
    if profile and isinstance(profile, dict):
        save_profile(user_id, profile)   # migrate to per-user file
        log.info("Migrated user %s from user_profiles.json → profiles/", user_id)
        return profile

    log.warning("get_profile: no profile found for user %s — returning {}", user_id)
    return {}


def save_profile(user_id: int, profile: dict, username: str = "") -> None:
    """
    Save profile to data/profiles/<uid>.json AND sync to data/user_profiles.json,
    farmer_network.json, and farmers_registry.json.
    """
    if not isinstance(profile, dict):
        log.error("save_profile: profile must be dict, got %s", type(profile))
        return

    # 1. Per-user file
    path = _profile_path(user_id)
    _safe_write_json(path, profile)
    log.info("Profile saved: user=%s name=%s crop=%s",
             user_id, profile.get("name"), profile.get("crop"))

    # 2. Sync to user_profiles.json
    all_profiles = _safe_load_json(USER_PROFILES_PATH, default={})
    all_profiles[str(user_id)] = profile
    _safe_write_json(USER_PROFILES_PATH, all_profiles)

    # 3. Sync to farmer_network.json
    farmer_network = _safe_load_json(FARMER_NETWORK_PATH, default={})
    farmer_network[str(user_id)] = profile
    _safe_write_json(FARMER_NETWORK_PATH, farmer_network)

    # 4. Sync to farmers_registry.json if crop is set
    crop = profile.get("crop")
    if crop:
        name = profile.get("name") or ""
        district = profile.get("district") or ""
        village = profile.get("village") or ""
        register_farmer_crop(user_id, username, name, crop, district, village)


def update_profile(user_id: int, **kwargs) -> None:
    """
    Partially update a profile — merges kwargs into existing profile.
    NEVER wipes keys that are not mentioned in kwargs.
    """
    profile = get_profile(user_id)   # always a dict now
    profile.update({k: v for k, v in kwargs.items() if v is not None})
    save_profile(user_id, profile)


def get_all_profiles() -> dict:
    """Returns {user_id_str: profile_dict} for every farmer profile on disk."""
    profiles = {}
    if not os.path.exists(PROFILES_DIR):
        return profiles
    for fname in os.listdir(PROFILES_DIR):
        if not fname.endswith(".json"):
            continue
        uid   = fname.replace(".json", "")
        fpath = os.path.join(PROFILES_DIR, fname)
        prof  = _safe_load_json(fpath, default={})
        if prof and isinstance(prof, dict):
            profiles[uid] = prof
    return profiles


# ═══════════════════════════════════════════════════════════════
# FARMERS REGISTRY  (crop index)
# ═══════════════════════════════════════════════════════════════

def _load_registry() -> dict:
    return _safe_load_json(REGISTRY_PATH, default={})


def _save_registry(data: dict) -> None:
    _safe_write_json(REGISTRY_PATH, data)


def register_farmer_crop(
    user_id:  int,
    username: str,
    name:     str,
    crop:     str,
    district: str,
    village:  str = "",
) -> None:
    if not crop:
        return
    registry = _load_registry()
    crop_key = crop.lower().strip()

    # Clean out any old registration for user_id across ALL crops first
    for c_key in list(registry.keys()):
        registry[c_key] = [
            f for f in registry[c_key]
            if f.get("user_id") != user_id and str(f.get("user_id")) != str(user_id)
        ]
        if not registry[c_key]:
            del registry[c_key]

    if crop_key not in registry:
        registry[crop_key] = []

    registry[crop_key].append({
        "user_id":  user_id,
        "username": username,
        "name":     name,
        "crop":     crop_key,
        "district": district,
        "village":  village,
    })
    _save_registry(registry)
    log.info("Registered farmer: user=%s crop=%s district=%s village=%s",
             user_id, crop_key, district, village)


def find_farmers_by_crop(
    crop:            str,
    exclude_user_id: int  = None,
    village:         str  = "",
    district:        str  = "",
) -> list:
    registry    = _load_registry()
    crop_key    = crop.lower().strip()
    all_farmers = registry.get(crop_key, [])

    candidates = [
        f for f in all_farmers
        if f.get("user_id") != exclude_user_id and str(f.get("user_id")) != str(exclude_user_id)
    ]
    if not candidates:
        return []

    if village:
        village_lower = village.lower().strip()
        village_match = [
            f for f in candidates
            if f.get("village", "").lower().strip() == village_lower
        ]
        if village_match:
            return village_match

    if district:
        district_lower = district.lower().strip()
        district_match = [
            f for f in candidates
            if f.get("district", "").lower().strip() == district_lower
        ]
        if district_match:
            return district_match

    return candidates


# ═══════════════════════════════════════════════════════════════
# REBUILD & SYNCHRONIZE ALL AGGREGATE JSON FILES
# ═══════════════════════════════════════════════════════════════

def rebuild_all_farmer_json_files() -> dict:
    """
    Scans data/profiles/ and rebuilds user_profiles.json, farmers_registry.json,
    and farmer_network.json so all farmer data is present and synchronized.
    Also ensures crop_journeys.json and alarms.json are valid JSON files.
    Returns summary dict of synced data.
    """
    all_profiles: dict = {}
    registry: dict = {}
    farmer_network: dict = {}

    if os.path.exists(PROFILES_DIR):
        for fname in os.listdir(PROFILES_DIR):
            if not fname.endswith(".json"):
                continue
            uid_str = fname.replace(".json", "")
            try:
                user_id = int(uid_str)
            except ValueError:
                user_id = uid_str

            fpath = os.path.join(PROFILES_DIR, fname)
            profile = _safe_load_json(fpath, default={})
            if not isinstance(profile, dict) or not profile:
                continue

            all_profiles[str(user_id)] = profile
            farmer_network[str(user_id)] = profile

            crop = profile.get("crop")
            if crop:
                crop_key = crop.lower().strip()
                if crop_key not in registry:
                    registry[crop_key] = []

                registry[crop_key].append({
                    "user_id":  user_id if isinstance(user_id, int) else int(uid_str) if uid_str.isdigit() else uid_str,
                    "username": profile.get("username", ""),
                    "name":     profile.get("name", "Farmer"),
                    "crop":     crop_key,
                    "district": profile.get("district", ""),
                    "village":  profile.get("village", ""),
                })

    # Write aggregate JSON files atomically
    _safe_write_json(USER_PROFILES_PATH, all_profiles)
    _safe_write_json(REGISTRY_PATH, registry)
    _safe_write_json(FARMER_NETWORK_PATH, farmer_network)

    # Ensure alarms.json and crop_journeys.json are valid JSON files if 0-byte or missing
    alarms_path = os.path.join(DATA_DIR, "alarms.json")
    if not os.path.exists(alarms_path) or os.path.getsize(alarms_path) == 0:
        _safe_write_json(alarms_path, {})

    journeys_path = os.path.join(DATA_DIR, "crop_journeys.json")
    if not os.path.exists(journeys_path) or os.path.getsize(journeys_path) == 0:
        _safe_write_json(journeys_path, {})

    log.info("rebuild_all_farmer_json_files: synced %d profiles, %d crops into registry.",
             len(all_profiles), len(registry))
    return {
        "profiles_count": len(all_profiles),
        "crops_count": len(registry),
    }


# Automatically synchronize files on import
try:
    rebuild_all_farmer_json_files()
except Exception as _exc:
    log.warning("Initial rebuild_all_farmer_json_files failed: %s", _exc)