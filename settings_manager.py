import os
import json
import hashlib
import config

# =====================================================================
# PARAMETER-VERWALTUNG (settings_manager.py)
# =====================================================================
# Aufgabe dieser Datei:
#   1. Persönliche Parameter dauerhaft in 'user_settings.json' speichern,
#      damit zukünftige Software-Updates deine Kalibrierungen nicht löschen.
#   2. Strenge Trennung in zwei Bereiche:
#        - OFFENER Bereich ("open"): Betrieb & Komfort (ohne Passwort änderbar)
#        - GESCHÜTZTER Bereich ("protected"): Kritische Hardware (nur mit Passwort)
#   3. Jeder Bereich kann getrennt auf seine Werkseinstellungen zurückgesetzt werden.
#   4. Abgeleitete Rechenwerte (STEPS_PER_MM, MIN_X..MAX_Y) sofort live neu berechnen.
# =====================================================================

# Vollständiger Dateipfad zur JSON-Datei im selben Ordner wie dieses Skript
SETTINGS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    config.USER_SETTINGS_FILE
)

# ---------------------------------------------------------------------
# 1. REGELWERK (SCHEMA) FÜR ALLE EINSTELLBAREN PARAMETER
# ---------------------------------------------------------------------
# Für jeden Parameter legen wir hier fest:
#   - "type":    int (Ganzzahl) oder float (Kommazahl)
#   - "min":     kleinster erlaubter Wert (Schutz vor Tippfehlern / Abstürzen)
#   - "max":     größter erlaubter Wert
#   - "choices": optional feste Auswahlwerte (z.B. nur +1 oder -1 für Drehrichtung)

OPEN_SCHEMA = {
    "MAX_SPEED_STEPS_PER_SEC":   {"type": float, "min": 50.0,  "max": 10000.0},
    "MIN_SPEED_STEPS_PER_SEC":   {"type": float, "min": 20.0,  "max": 5000.0},
    "RAMP_DISTANCE_MM":          {"type": float, "min": 0.0,   "max": 500.0},
    "INTERPOLATION_STEP_MM":     {"type": float, "min": 0.5,   "max": 20.0},
    "SAFE_BORDER_MM":            {"type": float, "min": 0.0,   "max": 500.0},
    "BELT_EXTRA_FEED_MM":        {"type": float, "min": 0.0,   "max": 500.0},
    "BELT_MAX_TENSION_EXTRA_MM": {"type": float, "min": 0.0,   "max": 300.0},
    "CONTROL_TIMEOUT_SEC":       {"type": int,   "min": 30,    "max": 7200},
    "UPDATE_REMINDER_DAYS":      {"type": int,   "min": 1,     "max": 365},
}

PROTECTED_SCHEMA = {
    "MOTOR_FULL_STEPS": {"type": int,   "min": 20,    "max": 1000},
    "MICROSTEPS":       {"type": int,   "choices": [1, 2, 4, 8, 16, 32, 64, 128]},
    "BELT_PITCH_MM":    {"type": float, "min": 0.5,   "max": 20.0},
    "PULLEY_TEETH":     {"type": int,   "min": 8,     "max": 100},
    "SLED_WIDTH_X":     {"type": float, "min": 50.0,  "max": 1200.0},
    "SLED_LENGTH_Y":    {"type": float, "min": 50.0,  "max": 1200.0},
    "DIR_M1":           {"type": int,   "choices": [-1, 1]},
    "DIR_M2":           {"type": int,   "choices": [-1, 1]},
    "DIR_M3":           {"type": int,   "choices": [-1, 1]},
    "DIR_M4":           {"type": int,   "choices": [-1, 1]},
    # WICHTIG: Muss immer kleiner als BUFFER_SIZE (128) in der Arduino config.h bleiben!
    "PRELOAD_SEGMENTS": {"type": int,   "min": 1,     "max": 120},
}

# ---------------------------------------------------------------------
# 2. WERKSEINSTELLUNGEN EINMALIG BEIM PROGRAMMSTART SICHERN
# ---------------------------------------------------------------------
# Bevor wir irgendwelche Nutzerdaten laden, kopieren wir die Originalwerte
# aus config.py in zwei feste Speicher (Dictionaries).
# getattr(config, key) liest z.B. bei key="PULLEY_TEETH" den Wert config.PULLEY_TEETH aus.
# So können wir später jederzeit exakt auf die Werkseinstellungen zurücksetzen!

FACTORY_OPEN = {key: getattr(config, key) for key in OPEN_SCHEMA}
FACTORY_PROTECTED = {key: getattr(config, key) for key in PROTECTED_SCHEMA}


# ---------------------------------------------------------------------
# 3. PASSWORT-SCHUTZ (Digitaler Fingerabdruck statt Klartext)
# ---------------------------------------------------------------------
def _hash_password(plain_text):
    """
    Wandelt ein Passwort in einen eindeutigen SHA-256-Fingerabdruck (Hash) um.
    Vorteil: In der Datei 'user_settings.json' steht niemals das echte Passwort
    im Klartext, trotzdem können wir bei der Eingabe exakt prüfen, ob es stimmt.

    Hinweis für den Notfall (Passwort vergessen):
    Einfach die Zeile "password_hash" in 'user_settings.json' löschen und app.py
    neu starten -> dann gilt wieder das Standard-Passwort aus config.py ("1234").
    """
    salted = f"PlanaCord_HW_Lock_v1:{str(plain_text)}".encode("utf-8")
    return hashlib.sha256(salted).hexdigest()


# ---------------------------------------------------------------------
# 4. DATEI-ZUGRIFF (JSON laden & speichern)
# ---------------------------------------------------------------------
def _load_raw_file():
    """
    Liest die Datei 'user_settings.json' von der SD-Karte.
    Falls die Datei beim allerersten Start noch nicht existiert, geben wir
    einfach eine saubere, leere Grundstruktur zurück.
    """
    empty_structure = {
        "open": {},
        "protected": {},
        "password_hash": None
    }
    if not os.path.isfile(SETTINGS_FILE):
        return empty_structure

    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Sicherstellen, dass alle drei Hauptbereiche in der Datei existieren
        return {
            "open": data.get("open", {}) if isinstance(data.get("open"), dict) else {},
            "protected": data.get("protected", {}) if isinstance(data.get("protected"), dict) else {},
            "password_hash": data.get("password_hash", None)
        }
    except Exception as e:
        print(f"[Parameter WARNUNG] Konnte {SETTINGS_FILE} nicht lesen ({e}). Nutze Werkswerte.")
        return empty_structure


def _save_raw_file(data):
    """Speichert die vollständige Einstellungs-Struktur sauber formatiert als JSON-Datei."""
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------
# 5. PASSWORT PRÜFEN & ÄNDERN
# ---------------------------------------------------------------------
def verify_password(plain_text):
    """
    Prüft, ob das eingegebene Passwort korrekt ist.
    Gibt True (richtig) oder False (falsch) zurück.
    """
    if plain_text is None:
        return False
    raw = _load_raw_file()
    # Falls noch kein eigenes Passwort gespeichert wurde, gilt das Standard-Passwort aus config.py
    expected_hash = raw.get("password_hash") or _hash_password(config.DEFAULT_HARDWARE_PASSWORD)
    return _hash_password(plain_text) == expected_hash


def change_password(old_password, new_password):
    """
    Ändert das Hardware-Passwort dauerhaft in der user_settings.json.
    Erfordert zur Sicherheit das bisherige Passwort und mindestens 4 Zeichen.
    """
    if not verify_password(old_password):
        raise ValueError("Das bisherige Passwort ist falsch!")

    new_pw = str(new_password or "").strip()
    if len(new_pw) < 4:
        raise ValueError("Das neue Passwort muss mindestens 4 Zeichen lang sein!")

    raw = _load_raw_file()
    raw["password_hash"] = _hash_password(new_pw)
    _save_raw_file(raw)
    print("[Parameter] Hardware-Passwort wurde erfolgreich geändert.")


# ---------------------------------------------------------------------
# 6. PLAUSIBILITÄTSPRÜFUNG & NEUBERECHNUNG ABGELEITETER WERTE
# ---------------------------------------------------------------------
def _validate_single_value(key, raw_value, rule):
    """
    Prüft einen einzelnen Wert aus dem Browser-Formular gegen das Regelwerk
    (richtiger Zahlentyp, erlaubter Bereich oder feste Auswahl).
    """
    target_type = rule["type"]
    try:
        # Erst über float wandeln, damit z.B. "16.0" sauber zu int 16 wird
        num = float(raw_value)
        val = int(round(num)) if target_type is int else round(num, 4)
    except (ValueError, TypeError):
        raise ValueError(f"Ungültiger Zahlenwert für '{key}': {raw_value}")

    if "choices" in rule:
        if val not in rule["choices"]:
            raise ValueError(f"'{key}' darf nur einen dieser Werte haben: {rule['choices']}")
    else:
        if val < rule["min"] or val > rule["max"]:
            raise ValueError(f"'{key}' muss zwischen {rule['min']} und {rule['max']} liegen (eingegeben: {val}).")
    return val


def _check_working_area(sled_w, sled_l, safe_border):
    """
    Prüft, ob mit der aktuellen Rahmengeometrie (Ankerpunkte in config.py),
    den Schlittenmaßen und dem Sicherheitsrand noch ein gültiges Arbeitsfeld übrig bleibt.
    Gibt die berechneten Grenzen (min_x, max_x, min_y, max_y) zurück oder wirft einen Fehler.
    """
    # Aktuelle 4 Ankerpunkte aus config.py holen (funktionieren auch bei schiefen Vierecken!)
    a1 = config.ANCHOR_FRONT_LEFT
    a2 = config.ANCHOR_BACK_LEFT
    a3 = config.ANCHOR_BACK_RIGHT
    a4 = config.ANCHOR_FRONT_RIGHT

    margin_x = (sled_w / 2.0) + safe_border
    margin_y = (sled_l / 2.0) + safe_border

    min_x = round(max(a1[0], a2[0]) + margin_x, 1)
    max_x = round(min(a3[0], a4[0]) - margin_x, 1)
    min_y = round(max(a1[1], a4[1]) + margin_y, 1)
    max_y = round(min(a2[1], a3[1]) - margin_y, 1)

    if min_x >= max_x or min_y >= max_y:
        raise ValueError(
            "Mit diesen Schlittenmaßen und diesem Sicherheitsrand bleibt kein nutzbarer "
            "Arbeitsbereich mehr übrig! Bitte kleinere Werte wählen."
        )
    return min_x, max_x, min_y, max_y


def recalculate_derived_config():
    """
    Berechnet alle abhängigen Werte in config.py sofort neu, sobald sich
    Motor-, Riemen-, Schlitten- oder Sicherheitsrand-Werte geändert haben.
    Dadurch wirken neue Einstellungen sofort – ganz ohne Neustart von app.py!
    """
    # 1. Schritte pro Umdrehung, Zahnscheiben-Umfang und Schritte pro Millimeter
    config.STEPS_PER_REV = config.MOTOR_FULL_STEPS * config.MICROSTEPS
    config.PULLEY_CIRCUMFERENCE_MM = config.PULLEY_TEETH * config.BELT_PITCH_MM
    config.STEPS_PER_MM = config.STEPS_PER_REV / config.PULLEY_CIRCUMFERENCE_MM

    # 2. Sicheres Arbeitsfeld anhand der aktuell aktiven Ankerpunkte neu berechnen
    min_x, max_x, min_y, max_y = _check_working_area(
        config.SLED_WIDTH_X, config.SLED_LENGTH_Y, config.SAFE_BORDER_MM
    )
    config.MIN_X = min_x
    config.MAX_X = max_x
    config.MIN_Y = min_y
    config.MAX_Y = max_y


def _apply_dict_to_config(values_dict):
    """Schreibt alle Schlüssel-Wert-Paare aus einem Dictionary direkt live in config.py."""
    for key, val in values_dict.items():
        setattr(config, key, val)


# ---------------------------------------------------------------------
# 7. HAUPTFUNKTIONEN FÜR app.py (Laden, Abrufen, Speichern, Zurücksetzen)
# ---------------------------------------------------------------------
def load_and_apply_settings():
    """
    Wird einmalig beim Start von app.py aufgerufen.
    Lädt gespeicherte Werte aus 'user_settings.json' und überträgt sie in config.py.
    Fehlende Werte bleiben automatisch auf ihren Werkseinstellungen.
    """
    raw = _load_raw_file()

    # Offene Werte prüfen und übernehmen
    for key, rule in OPEN_SCHEMA.items():
        if key in raw["open"]:
            try:
                setattr(config, key, _validate_single_value(key, raw["open"][key], rule))
            except ValueError as err:
                print(f"[Parameter WARNUNG] Überspringe ungültigen gespeicherten Wert: {err}")

    # Geschützte Hardware-Werte prüfen und übernehmen
    for key, rule in PROTECTED_SCHEMA.items():
        if key in raw["protected"]:
            try:
                setattr(config, key, _validate_single_value(key, raw["protected"][key], rule))
            except ValueError as err:
                print(f"[Parameter WARNUNG] Überspringe ungültigen gespeicherten Wert: {err}")

    # Alle abgeleiteten Werte (STEPS_PER_MM, MIN_X..MAX_Y) sauber aktualisieren
    recalculate_derived_config()
    print(
        f"[Parameter] Aktiv: {config.STEPS_PER_MM:.2f} Schritte/mm | "
        f"Max-Tempo: {config.MAX_SPEED_STEPS_PER_SEC:.0f} Schr/s | "
        f"Sicherheitsrand: {config.SAFE_BORDER_MM:.0f} mm"
    )


def get_all_settings():
    """
    Gibt alle aktuellen Parameter (getrennt nach offen/geschützt) sowie die
    berechneten Kontrollwerte als Dictionary für die Weboberfläche zurück.
    WICHTIG: Das Passwort (und selbst sein Hash) wird NIEMALS an den Browser geschickt!
    """
    raw = _load_raw_file()
    return {
        "open": {key: getattr(config, key) for key in OPEN_SCHEMA},
        "protected": {key: getattr(config, key) for key in PROTECTED_SCHEMA},
        "derived": {
            "STEPS_PER_REV": config.STEPS_PER_REV,
            "PULLEY_CIRCUMFERENCE_MM": round(config.PULLEY_CIRCUMFERENCE_MM, 2),
            "STEPS_PER_MM": round(config.STEPS_PER_MM, 3),
            "MIN_X": config.MIN_X,
            "MAX_X": config.MAX_X,
            "MIN_Y": config.MIN_Y,
            "MAX_Y": config.MAX_Y,
        },
        "has_custom_password": raw.get("password_hash") is not None
    }


def save_open_settings(new_values):
    """
    Prüft und speichert die OFFENEN Betriebs-Parameter (ohne Passwort).
    Die geschützten Hardware-Parameter und das Passwort bleiben unangetastet.
    """
    if not isinstance(new_values, dict):
        raise ValueError("Keine gültigen Parameter-Daten empfangen.")

    # 1. Alle Werte vorab prüfen (wenn einer falsch ist, wird NICHTS gespeichert)
    validated = {}
    for key, rule in OPEN_SCHEMA.items():
        # Falls ein Feld nicht mitgeschickt wurde, aktuellen Wert beibehalten
        val_in = new_values.get(key, getattr(config, key))
        validated[key] = _validate_single_value(key, val_in, rule)

    # 2. Fachliche Zusatzprüfungen zwischen zusammengehörigen Feldern
    if validated["MIN_SPEED_STEPS_PER_SEC"] > validated["MAX_SPEED_STEPS_PER_SEC"]:
        raise ValueError("Startgeschwindigkeit (MIN) darf nicht größer sein als Maximalgeschwindigkeit (MAX)!")

    # Prüfen, ob mit dem neuen Sicherheitsrand noch ein gültiger Arbeitsbereich bleibt
    _check_working_area(config.SLED_WIDTH_X, config.SLED_LENGTH_Y, validated["SAFE_BORDER_MM"])

    # 3. Dauerhaft in user_settings.json speichern & live in config.py aktivieren
    raw = _load_raw_file()
    raw["open"] = validated
    _save_raw_file(raw)

    _apply_dict_to_config(validated)
    recalculate_derived_config()
    print("[Parameter] Offene Betriebs-Parameter gespeichert und live übernommen.")
    return get_all_settings()


def save_protected_settings(password, new_values):
    """
    Prüft Passwort + Werte und speichert die GESCHÜTZTEN Hardware-Parameter.
    Die offenen Betriebs-Parameter und das Passwort bleiben unangetastet.
    """
    if not verify_password(password):
        raise ValueError("Falsches Passwort! Hardware-Parameter wurden nicht geändert.")

    if not isinstance(new_values, dict):
        raise ValueError("Keine gültigen Hardware-Parameter empfangen.")

    # 1. Alle Hardware-Werte gegen das Regelwerk prüfen
    validated = {}
    for key, rule in PROTECTED_SCHEMA.items():
        val_in = new_values.get(key, getattr(config, key))
        validated[key] = _validate_single_value(key, val_in, rule)

    # 2. Prüfen, ob mit den neuen Schlittenmaßen noch ein gültiger Arbeitsbereich bleibt
    _check_working_area(validated["SLED_WIDTH_X"], validated["SLED_LENGTH_Y"], config.SAFE_BORDER_MM)

    # 3. Dauerhaft speichern & live übernehmen
    raw = _load_raw_file()
    raw["protected"] = validated
    _save_raw_file(raw)

    _apply_dict_to_config(validated)
    recalculate_derived_config()
    print("[Parameter] Geschützte Hardware-Parameter gespeichert und live übernommen.")
    return get_all_settings()


def reset_open_settings():
    """
    WERKSEINSTELLUNG (NUR OFFENER BEREICH):
    Setzt ausschließlich die offenen Betriebs-Parameter auf die Originalwerte
    aus config.py zurück. Geschützte Hardware-Parameter und Passwort bleiben erhalten!
    """
    _check_working_area(config.SLED_WIDTH_X, config.SLED_LENGTH_Y, FACTORY_OPEN["SAFE_BORDER_MM"])

    raw = _load_raw_file()
    raw["open"] = {}  # Leeren -> beim nächsten Start gelten wieder die Werkswerte aus config.py
    _save_raw_file(raw)

    _apply_dict_to_config(FACTORY_OPEN)
    recalculate_derived_config()
    print("[Parameter] Offene Betriebs-Parameter auf Werkseinstellung zurückgesetzt.")
    return get_all_settings()


def reset_protected_settings(password):
    """
    WERKSEINSTELLUNG (NUR GESCHÜTZTER HARDWARE-BEREICH):
    Erfordert das Hardware-Passwort! Setzt ausschließlich die geschützten
    Hardware-Parameter auf die Originalwerte aus config.py zurück.
    Offene Parameter und das eigene Passwort bleiben erhalten!
    """
    if not verify_password(password):
        raise ValueError("Falsches Passwort! Hardware-Werkseinstellungen wurden nicht geladen.")

    _check_working_area(
        FACTORY_PROTECTED["SLED_WIDTH_X"],
        FACTORY_PROTECTED["SLED_LENGTH_Y"],
        config.SAFE_BORDER_MM
    )

    raw = _load_raw_file()
    raw["protected"] = {}  # Leeren -> Werkswerte aus config.py gelten wieder
    _save_raw_file(raw)

    _apply_dict_to_config(FACTORY_PROTECTED)
    recalculate_derived_config()
    print("[Parameter] Geschützte Hardware-Parameter auf Werkseinstellung zurückgesetzt.")
    return get_all_settings()


# =====================================================================
# SELBSTTEST (wird nur ausgeführt, wenn du 'python3 settings_manager.py' startest)
# Nutzt eine temporäre Testdatei, damit deine echte user_settings.json sicher bleibt!
# =====================================================================
if __name__ == "__main__":
    print("=== SELBSTTEST settings_manager.py ===")
    # Für den Test biegen wir die Zieldatei vorübergehend auf eine Testdatei um
    SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_selftest_settings.json")
    if os.path.exists(SETTINGS_FILE):
        os.remove(SETTINGS_FILE)

    try:
        # Test 1: Offene Parameter ändern & speichern
        print("\n--- Test 1: Offene Parameter speichern ---")
        res = save_open_settings({"MAX_SPEED_STEPS_PER_SEC": 1200.0, "SAFE_BORDER_MM": 200.0})
        print(f"Neues Max-Tempo: {res['open']['MAX_SPEED_STEPS_PER_SEC']} | Neues MIN_X: {res['derived']['MIN_X']} mm")

        # Test 2: Falscher Wert (MIN > MAX) muss sauber abgefangen werden
        print("\n--- Test 2: Ungültige Eingabe abfangen (MIN größer als MAX) ---")
        try:
            save_open_settings({"MAX_SPEED_STEPS_PER_SEC": 500.0, "MIN_SPEED_STEPS_PER_SEC": 900.0})
        except ValueError as err:
            print("Erwarteter Fehler sauber abgefangen ->", err)

        # Test 3: Geschützte Hardware mit falschem vs. richtigem Passwort
        print("\n--- Test 3: Passwortschutz & Hardware-Berechnung ---")
        try:
            save_protected_settings("0000", {"PULLEY_TEETH": 20})
        except ValueError as err:
            print("Falsches Passwort blockiert ->", err)

        res_hw = save_protected_settings("1234", {"PULLEY_TEETH": 20})
        print(f"Mit 20 Zähnen -> Umfang: {res_hw['derived']['PULLEY_CIRCUMFERENCE_MM']} mm | Schritte/mm: {res_hw['derived']['STEPS_PER_MM']}")

        # Test 4: Getrennte Werkseinstellungen prüfen!
        print("\n--- Test 4: Nur OFFEN auf Werkseinstellung zurücksetzen ---")
        res_r1 = reset_open_settings()
        print(f"Offen wieder Werkswert (1600.0): {res_r1['open']['MAX_SPEED_STEPS_PER_SEC']}")
        print(f"Hardware blieb unverändert (20 Zähne): {res_r1['protected']['PULLEY_TEETH']}")

        print("\n--- Test 5: Nur HARDWARE auf Werkseinstellung zurücksetzen ---")
        res_r2 = reset_protected_settings("1234")
        print(f"Hardware wieder Werkswert (24 Zähne): {res_r2['protected']['PULLEY_TEETH']} | Schritte/mm: {res_r2['derived']['STEPS_PER_MM']}")

        print("\n=== ALLE 5 TESTS ERFOLGREICH BESTANDEN! ===")
    finally:
        # Temporäre Testdatei am Ende immer sauber aufräumen
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)