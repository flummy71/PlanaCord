import os
import sys
import shutil
import config
import wifi_manager as wm
import update_manager as um

# =====================================================================
# KOMPLETTER WERKS-RESET (factory_reset.py)
# =====================================================================
# Gemeinsame Reset-Funktion für:
#   1. Den passwortgeschützten Button in der Weboberfläche (app.py)
#   2. Den späteren Hardware-Reset über einen GPIO-Taster beim Booten
#      (Aufruf per Terminal / systemd: python3 factory_reset.py --execute)
#
# Was wird vollständig zurückgesetzt?
#   - user_settings.json  (alle offenen & geschützten Parameter + Hardware-Passwort -> '1234')
#   - workspaces.json     (alle gespeicherten Arbeitsplatz-Profile)
#   - update_status.json  (Update-Timer & Zwischenspeicher)
#   - wifi_config.json    (gespeicherte Heim-WLAN-Zugangsdaten)
#   - Ordner G_Code/      (alle hochgeladenen G-Code-Dateien; leerer Ordner bleibt bestehen)
#   - NetworkManager      (Profil 'PlanaCord-Home' entfernen & 'PlanaCord-WAP' vorbereiten)
# =====================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

FILES_TO_REMOVE = [
    getattr(config, "USER_SETTINGS_FILE", "user_settings.json"),
    "workspaces.json",
    getattr(config, "UPDATE_STATUS_FILE", "update_status.json"),
    getattr(config, "WIFI_CONFIG_FILE", "wifi_config.json"),
]

GCODE_DIR_PATH = os.path.join(BASE_DIR, getattr(config, "GCODE_DIR", "G_Code"))


def get_reset_preview():
    """Listet im Trockentest (--dry-run) auf, welche Dateien/Ordner gelöscht würden."""
    existing_files = [
        fname for fname in FILES_TO_REMOVE
        if os.path.isfile(os.path.join(BASE_DIR, fname))
    ]
    gcode_items = []
    if os.path.isdir(GCODE_DIR_PATH):
        gcode_items = sorted(os.listdir(GCODE_DIR_PATH))
    return {
        "files_to_remove": existing_files,
        "gcode_items_to_remove": gcode_items,
        "home_wifi_profile": wm.HOME_PROFILE,
        "wap_profile": wm.WAP_PROFILE
    }


def perform_full_factory_reset(prepare_wap=True, reboot=True):
    """
    Führt den kompletten Werks-Reset auf der SD-Karte und im NetworkManager aus.
    WICHTIG: Im Fehlerfall bei einzelnen Dateien macht die Funktion weiter,
    damit der Reset so vollständig wie möglich durchläuft.
    """
    removed_files = []
    removed_gcode = 0
    warnings = []

    print("[Werks-Reset] Starte vollständiges Zurücksetzen auf Werkseinstellungen...")

    # 1. Alle persönlichen JSON-Konfigurationsdateien entfernen
    for fname in FILES_TO_REMOVE:
        fpath = os.path.join(BASE_DIR, fname)
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
                removed_files.append(fname)
                print(f"[Werks-Reset] Gelöscht: {fname}")
            except OSError as e:
                warnings.append(f"{fname}: {e}")

    # 2. Ordner G_Code/ komplett leeren (leeren Ordner selbst behalten)
    if os.path.isdir(GCODE_DIR_PATH):
        for entry in os.listdir(GCODE_DIR_PATH):
            entry_path = os.path.join(GCODE_DIR_PATH, entry)
            try:
                if os.path.isdir(entry_path):
                    shutil.rmtree(entry_path)
                else:
                    os.remove(entry_path)
                removed_gcode += 1
            except OSError as e:
                warnings.append(f"G_Code/{entry}: {e}")
        print(f"[Werks-Reset] G_Code-Ordner geleert ({removed_gcode} Einträge entfernt).")

    # 3. Gespeichertes Heim-WLAN-Profil aus dem NetworkManager entfernen
    del_wifi = wm.delete_home_wifi(switch_back_if_active=False)
    if not del_wifi.get("ok"):
        warnings.append(del_wifi.get("message", "Heim-WLAN-Profil konnte nicht entfernt werden."))

    # 4. Eigenes PlanaCord-WAP als Standard-Autoconnect sicherstellen
    if prepare_wap:
        wap_res = wm.ensure_wap_profile(autoconnect=True)
        if not wap_res.get("ok"):
            warnings.append(wap_res.get("message", "PlanaCord-WAP konnte nicht vorbereitet werden."))

    print(f"[Werks-Reset] Abgeschlossen! Warnungen: {len(warnings)}")

    # 5. Raspberry Pi sauber neu starten, damit alle Werkswerte & PlanaCord-WAP frisch laden
    if reboot:
        print("[Werks-Reset] Starte Raspberry Pi in 2 Sekunden neu...")
        um.schedule_pi_reboot(delay_sec=2.0)

    return {
        "ok": True,
        "removed_files": removed_files,
        "removed_gcode_count": removed_gcode,
        "warnings": warnings
    }


# =====================================================================
# KOMMANDOZEILEN-AUFRUF (für Trockentest & späteren GPIO-Boot-Dienst)
#   Trockentest (löscht NICHTS):  python3 factory_reset.py --dry-run
#   Echter Reset (GPIO-Dienst):   python3 factory_reset.py --execute
# =====================================================================
if __name__ == "__main__":
    if "--execute" in sys.argv:
        res = perform_full_factory_reset(prepare_wap=True, reboot=True)
        print("Ergebnis:", res)
    else:
        print("=== TROCKENTEST factory_reset.py (es wird NICHTS gelöscht!) ===")
        preview = get_reset_preview()
        print("Dateien, die gelöscht würden  :", preview["files_to_remove"])
        print("G_Code-Einträge zum Leeren    :", preview["gcode_items_to_remove"])
        print("WLAN-Profil zum Entfernen     :", preview["home_wifi_profile"])
        print("Standard-WAP nach Neustart    :", preview["wap_profile"])
        print("\nHinweis: Für einen echten Reset '--execute' anhängen (nur im Notfall!).")