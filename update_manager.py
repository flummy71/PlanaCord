import os
import json
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone
import config

# =====================================================================
# UPDATE- & WARTUNGS-VERWALTUNG (update_manager.py)
# =====================================================================
# Aufgabe dieser Datei:
#   1. Internetverbindung prüfen (schneller Test vor jeder Update-Suche).
#   2. Alle 3 Update-Bereiche gezielt prüfen – OHNE etwas ungefragt zu installieren:
#        a) Raspberry Pi System-Updates (über Linux-Paketmanager 'apt')
#        b) PlanaCord-Software für den Raspberry Pi (über GitHub / 'git')
#        c) Arduino-Firmware (über version.json & Ordner 'firmware/PlanaCord')
#   3. 30-Tage-Erinnerung verwalten (Zeitpunkt der letzten Prüfung in 'update_status.json').
#   4. Updates NUR auf ausdrücklichen Klick manuell ausführen:
#        - System-Upgrade (apt-get upgrade)
#        - PlanaCord-Code laden (git pull)
#        - Arduino kompilieren & per USB flashen (arduino-cli)
# =====================================================================

# Basisordner des Projekts (z.B. /home/maker/CNC-Fraese)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Vollständige Pfade zu den beteiligten Dateien und Ordnern
VERSION_FILE = os.path.join(BASE_DIR, "version.json")
STATUS_FILE = os.path.join(BASE_DIR, getattr(config, "UPDATE_STATUS_FILE", "update_status.json"))
FIRMWARE_PATH = os.path.join(BASE_DIR, getattr(config, "FIRMWARE_DIR", "firmware/PlanaCord"))
ARDUINO_FQBN = getattr(config, "ARDUINO_FQBN", "arduino:avr:mega")
ARDUINO_CLI_BIN = getattr(config, "ARDUINO_CLI_BIN", "/usr/local/bin/arduino-cli")
GIT_BRANCH = getattr(config, "GIT_BRANCH", "main")


# ---------------------------------------------------------------------
# 1. HILFSFUNKTIONEN FÜR BEFEHLE, VERSIONEN & STATUSDATEI
# ---------------------------------------------------------------------
def _run_cmd(cmd, cwd=None, timeout=120, extra_env=None):
    """
    Führt einen Linux-Terminalbefehl sicher aus Python heraus aus.
    Gibt immer ein sauberes Ergebnis-Dictionary zurück:
      - ok (bool):      True bei Rückgabecode 0 (erfolgreich), sonst False
      - stdout (str):   Normale Textausgabe des Programms
      - stderr (str):   Eventuelle Fehlermeldungen
      - code (int):     Rückgabecode des Programms
    """
    # Aktuelle Umgebungsvariablen übernehmen und bei Bedarf ergänzen
    env = os.environ.copy()
    # Verhindert, dass Git oder SSH im Hintergrund auf Tastatureingaben warten und hängen bleiben
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=10"
    if extra_env:
        env.update(extra_env)

    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd or BASE_DIR,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
            "code": proc.returncode
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "stdout": "",
            "stderr": f"Zeitüberschreitung nach {timeout} Sekunden.",
            "code": -1
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "stdout": "",
            "stderr": f"Programm nicht gefunden: {cmd[0]}",
            "code": -2
        }
    except Exception as e:
        return {"ok": False, "stdout": "", "stderr": str(e), "code": -3}


def read_local_version():
    """
    Liest die lokale Datei 'version.json' aus dem Projektordner.
    Darin stehen die aktuelle Pi-Version, Arduino-Version und Änderungsnotizen.
    """
    fallback = {
        "pi_version": "0.0.0",
        "arduino_version": "0.0.0",
        "release_date": "",
        "notes": ""
    }
    if not os.path.isfile(VERSION_FILE):
        return fallback
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        fallback.update(data)
        return fallback
    except Exception as e:
        print(f"[Update WARNUNG] Konnte version.json nicht lesen: {e}")
        return fallback


def _load_status():
    """
    Liest die lokale Datei 'update_status.json'.
    Speichert:
      - last_check_iso:          Datum/Uhrzeit der letzten erfolgreichen Update-Prüfung
      - flashed_arduino_version: Welche Arduino-Version zuletzt wirklich auf den Mega geflasht wurde
      - last_check_result:       Zuletzt gefundene Updates (für schnelle Anzeige ohne Internet)
    """
    local_ver = read_local_version()
    default_status = {
        "last_check_iso": None,
        "flashed_arduino_version": local_ver["arduino_version"],
        "last_check_result": None
    }
    if not os.path.isfile(STATUS_FILE):
        return default_status
    try:
        with open(STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            default_status.update(data)
        return default_status
    except Exception as e:
        print(f"[Update WARNUNG] Konnte {STATUS_FILE} nicht lesen: {e}")
        return default_status


def _save_status(status_data):
    """Speichert den aktuellen Update-Status sauber formatiert in 'update_status.json'."""
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(status_data, f, indent=2, ensure_ascii=False)


def has_internet(timeout=3.0):
    """
    Prüft innerhalb weniger Sekunden, ob der Raspberry Pi aktuell Internetzugang hat.
    Testet erst GitHub (Port 443) und zur Sicherheit einen öffentlichen DNS-Server.
    """
    for host, port in [("github.com", 443), ("1.1.1.1", 53)]:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------
# 2. 30-TAGE-TIMER & SCHNELLE STATUS-ÜBERSICHT (OFFLINE-FÄHIG)
# ---------------------------------------------------------------------
def get_update_overview():
    """
    Liefert blitzschnell (ohne Internetzugriff!) alle wichtigen Infos für die Weboberfläche:
      - Aktuelle lokale Versionen (Pi & zuletzt geflashter Arduino)
      - Wie viele Tage seit der letzten Update-Prüfung vergangen sind
      - Ob der konfigurierte Update-Hinweis (z.B. 30 Tage) fällig ist
      - Das zuletzt gespeicherte Prüfergebnis (falls vorhanden)
    """
    local_ver = read_local_version()
    status = _load_status()
    reminder_days = int(getattr(config, "UPDATE_REMINDER_DAYS", 30))

    last_iso = status.get("last_check_iso")
    days_since_check = None
    reminder_due = True  # Wenn noch NIE geprüft wurde, Hinweis anzeigen

    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso)
            now_dt = datetime.now(timezone.utc)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            diff_days = (now_dt - last_dt).total_seconds() / 86400.0
            days_since_check = max(0, int(diff_days))
            reminder_due = days_since_check >= reminder_days
        except ValueError:
            days_since_check = None
            reminder_due = True

    # Prüfen, ob lokal schon eine neuere Arduino-Version auf der SD-Karte liegt
    # als zuletzt auf den Mega 2560 geflasht wurde
    flashed_ver = status.get("flashed_arduino_version") or local_ver["arduino_version"]
    local_arduino_pending = (local_ver["arduino_version"] != flashed_ver)

    return {
        "local_pi_version": local_ver["pi_version"],
        "local_arduino_version": local_ver["arduino_version"],
        "flashed_arduino_version": flashed_ver,
        "local_arduino_flash_pending": local_arduino_pending,
        "release_notes": local_ver.get("notes", ""),
        "last_check_iso": last_iso,
        "days_since_check": days_since_check,
        "reminder_days": reminder_days,
        "reminder_due": reminder_due,
        "reboot_required": os.path.exists("/var/run/reboot-required"),
        "last_check_result": status.get("last_check_result")
    }


# ---------------------------------------------------------------------
# 3. PRÜFUNG ALLER 3 UPDATE-BEREICHE (NUR LESEN – NICHTS INSTALLIEREN!)
# ---------------------------------------------------------------------
def check_system_updates():
    """
    Prüft über den Linux-Paketmanager 'apt', wie viele System-Updates
    für den Raspberry Pi vorliegen. Installiert noch nichts!
    """
    # Schritt 1: Paketlisten vom Raspberry-Pi-Server auffrischen
    res_upd = _run_cmd(["sudo", "-n", "apt-get", "update"], timeout=120)
    if not res_upd["ok"]:
        return {
            "checked": False,
            "available": False,
            "count": 0,
            "packages": [],
            "error": res_upd["stderr"] or "apt-get update fehlgeschlagen (sudo-Rechte prüfen)."
        }

    # Schritt 2: Aktualisierbare Pakete auflisten
    # Hinweis: Wir filtern nach '/' in der Zeile, damit es unabhängig von der
    # Systemsprache (Deutsch "Auflistung..." vs. Englisch "Listing...") sicher funktioniert.
    res_list = _run_cmd(["apt", "list", "--upgradable"], timeout=60)
    if not res_list["ok"]:
        return {
            "checked": False,
            "available": False,
            "count": 0,
            "packages": [],
            "error": res_list["stderr"] or "Konnte Paketliste nicht auslesen."
        }

    packages = []
    for line in res_list["stdout"].splitlines():
        if "/" in line:
            pkg_name = line.split("/", 1)[0].strip()
            if pkg_name:
                packages.append(pkg_name)

    return {
        "checked": True,
        "available": len(packages) > 0,
        "count": len(packages),
        # Zur Übersichtlichkeit maximal die ersten 25 Paketnamen mitschicken
        "packages": packages[:25],
        "error": None
    }


def check_github_updates():
    """
    Prüft über GitHub ('git fetch'), ob eine neuere PlanaCord-Software (Pi)
    und/oder eine neuere Arduino-Firmware bereitsteht.
    Ändert lokal noch KEINE einzige Datei!
    """
    local_ver = read_local_version()
    status = _load_status()
    flashed_ver = status.get("flashed_arduino_version") or local_ver["arduino_version"]

    # Schritt 1: Neuesten Stand nur als Info von GitHub abholen (noch kein 'git pull'!)
    res_fetch = _run_cmd(["git", "fetch", "origin", GIT_BRANCH], timeout=45)
    if not res_fetch["ok"]:
        return {
            "checked": False,
            "pi_update_available": False,
            "arduino_update_available": (local_ver["arduino_version"] != flashed_ver),
            "commits_behind": 0,
            "remote_pi_version": local_ver["pi_version"],
            "remote_arduino_version": local_ver["arduino_version"],
            "remote_notes": "",
            "error": res_fetch["stderr"] or "Verbindung zu GitHub fehlgeschlagen."
        }

    # Schritt 2: Zählen, wie viele neue Commits auf GitHub liegen, die lokal noch fehlen
    res_count = _run_cmd(["git", "rev-list", "--count", f"HEAD..origin/{GIT_BRANCH}"], timeout=15)
    commits_behind = int(res_count["stdout"]) if res_count["ok"] and res_count["stdout"].isdigit() else 0

    # Schritt 3: Die neue 'version.json' direkt aus dem GitHub-Stand lesen (ohne Dateien zu überschreiben)
    remote_ver = dict(local_ver)
    res_ver = _run_cmd(["git", "show", f"origin/{GIT_BRANCH}:version.json"], timeout=15)
    if res_ver["ok"] and res_ver["stdout"]:
        try:
            parsed = json.loads(res_ver["stdout"])
            if isinstance(parsed, dict):
                remote_ver.update(parsed)
        except json.JSONDecodeError:
            pass

    # Schritt 4: Prüfen, ob sich Dateien im Firmware-Ordner geändert haben
    res_fw_diff = _run_cmd(
        ["git", "diff", "--name-only", f"HEAD..origin/{GIT_BRANCH}", "--", getattr(config, "FIRMWARE_DIR", "firmware/PlanaCord")],
        timeout=15
    )
    firmware_files_changed = bool(res_fw_diff["ok"] and res_fw_diff["stdout"].strip())

    # Auswertung: Wann gilt ein Update als verfügbar?
    pi_update = (commits_behind > 0) or (remote_ver["pi_version"] != local_ver["pi_version"])
    arduino_update = (
        (remote_ver["arduino_version"] != flashed_ver)
        or (local_ver["arduino_version"] != flashed_ver)
        or firmware_files_changed
    )

    return {
        "checked": True,
        "pi_update_available": pi_update,
        "arduino_update_available": arduino_update,
        "firmware_files_changed": firmware_files_changed,
        "commits_behind": commits_behind,
        "remote_pi_version": remote_ver["pi_version"],
        "remote_arduino_version": remote_ver["arduino_version"],
        "remote_notes": remote_ver.get("notes", ""),
        "error": None
    }


def check_all_updates():
    """
    Hauptfunktion für den Button 'Nach Updates suchen':
    Prüft Internet -> System-Updates -> GitHub (PlanaCord & Arduino)
    und aktualisiert bei Erfolg den 30-Tage-Timer in 'update_status.json'.
    """
    if not has_internet():
        return {
            "online": False,
            "error": "Kein Internetzugang erkannt. Bitte zuerst mit dem Heim-WLAN verbinden.",
            "overview": get_update_overview()
        }

    print("[Update] Starte Prüfung für System, PlanaCord und Arduino...")
    sys_info = check_system_updates()
    gh_info = check_github_updates()

    result = {
        "online": True,
        "checked_at_iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "system": sys_info,
        "github": gh_info
    }

    # Timer nur zurücksetzen, wenn mindestens eine Online-Prüfung wirklich geklappt hat
    if sys_info["checked"] or gh_info["checked"]:
        status = _load_status()
        status["last_check_iso"] = result["checked_at_iso"]
        status["last_check_result"] = result
        _save_status(status)
        print(
            f"[Update] Prüfung fertig: System={sys_info['count']} Pakete | "
            f"Pi-Update={gh_info['pi_update_available']} | Arduino-Update={gh_info['arduino_update_available']}"
        )

    result["overview"] = get_update_overview()
    return result


# ---------------------------------------------------------------------
# 4. MANUELLE INSTALLATION (NUR AUF BEWUSSTEN KLICK IM STILLSTAND!)
# ---------------------------------------------------------------------
def install_system_updates():
    """
    Installiert alle verfügbaren Raspberry-Pi-Systemupdates über 'apt-get upgrade'.
    Kann je nach Anzahl der Pakete einige Minuten dauern.
    """
    print("[Update] Starte Raspberry Pi System-Updates (apt-get upgrade)...")
    # Vorab Paketlisten frisch halten
    upd = _run_cmd(["sudo", "-n", "apt-get", "update"], timeout=120)
    if not upd["ok"]:
        return {"ok": False, "message": f"apt-get update fehlgeschlagen: {upd['stderr']}"}

    # Updates vollautomatisch ohne Rückfragen installieren
    upg = _run_cmd(
        ["sudo", "-n", "apt-get", "upgrade", "-y"],
        timeout=900,  # Bis zu 15 Minuten für größere Linux-Updates
        extra_env={"DEBIAN_FRONTEND": "noninteractive"}
    )
    if not upg["ok"]:
        return {"ok": False, "message": f"System-Update fehlgeschlagen: {upg['stderr']}"}

    reboot_needed = os.path.exists("/var/run/reboot-required")
    print(f"[Update] System-Updates abgeschlossen! Neustart empfohlen: {reboot_needed}")
    return {
        "ok": True,
        "reboot_required": reboot_needed,
        "message": (
            "System-Updates installiert! Ein Neustart des Raspberry Pi wird empfohlen."
            if reboot_needed else
            "System-Updates erfolgreich installiert!"
        )
    }


def install_planacord_update():
    """
    Lädt die neueste PlanaCord-Version von GitHub herunter ('git pull --ff-only').
    Sicherheit:
      - Prüft vorher, ob lokale Code-Dateien ungespeichert verändert wurden (Schutz vor Konflikten).
      - Persönliche Dateien (user_settings.json, workspaces.json, G_Code/) bleiben durch
        .gitignore komplett unangetastet!
    """
    print("[Update] Prüfe lokalen Zustand vor PlanaCord-Update...")

    # Prüfen, ob lokal an getrackten Code-Dateien uncommittete Änderungen liegen
    st = _run_cmd(["git", "status", "--porcelain", "--untracked-files=no"], timeout=15)
    if not st["ok"]:
        return {"ok": False, "message": f"Git-Status konnte nicht geprüft werden: {st['stderr']}"}
    if st["stdout"].strip():
        return {
            "ok": False,
            "message": (
                "Update blockiert: Auf dem Raspberry Pi gibt es ungesicherte lokale Code-Änderungen "
                "(z.B. aus VS Code). Bitte erst per Git committen oder verwerfen."
            )
        }

    # Sauberes Fast-Forward-Update von GitHub laden
    pull = _run_cmd(["git", "pull", "--ff-only", "origin", GIT_BRANCH], timeout=60)
    if not pull["ok"]:
        return {"ok": False, "message": f"GitHub-Update fehlgeschlagen: {pull['stderr']}"}

    # Neue lokale Versionsdaten auslesen
    new_ver = read_local_version()
    status = _load_status()
    flashed_ver = status.get("flashed_arduino_version")
    arduino_needed = (new_ver["arduino_version"] != flashed_ver)

    print(f"[Update] PlanaCord erfolgreich aktualisiert auf v{new_ver['pi_version']}!")
    return {
        "ok": True,
        "new_pi_version": new_ver["pi_version"],
        "new_arduino_version": new_ver["arduino_version"],
        "arduino_flash_recommended": arduino_needed,
        "restart_required": True,
        "message": f"PlanaCord erfolgreich auf Version {new_ver['pi_version']} aktualisiert!"
    }


def flash_arduino_firmware(serial_port=None):
    """
    Kompiliert die Arduino-Firmware im Ordner 'firmware/PlanaCord' und spielt sie
    über USB auf den Arduino Mega 2560 auf.

    WICHTIG: Bevor diese Funktion aus app.py aufgerufen wird, MUSS app.py die
    serielle Verbindung zum Arduino schließen (ser.close()), damit der USB-Port frei ist!
    """
    port = serial_port or config.SERIAL_PORT

    if not os.path.isdir(FIRMWARE_PATH):
        return {"ok": False, "message": f"Firmware-Ordner nicht gefunden: {FIRMWARE_PATH}"}

    # Schritt 1: Firmware kompilieren (Prüfung vor dem eigentlichen Flashen)
    print(f"[Update] Kompiliere Arduino-Firmware in {FIRMWARE_PATH}...")
    comp = _run_cmd(
        [ARDUINO_CLI_BIN, "compile", "--fqbn", ARDUINO_FQBN, FIRMWARE_PATH],
        timeout=120
    )
    if not comp["ok"]:
        return {
            "ok": False,
            "message": f"Kompilieren fehlgeschlagen (Arduino wurde NICHT verändert): {comp['stderr'] or comp['stdout']}"
        }

    # Schritt 2: Fertige Firmware über USB auf den Mega 2560 flashen
    print(f"[Update] Spiele Firmware über {port} auf den Arduino Mega 2560 auf...")
    upl = _run_cmd(
        [ARDUINO_CLI_BIN, "upload", "-p", port, "--fqbn", ARDUINO_FQBN, FIRMWARE_PATH],
        timeout=120
    )
    if not upl["ok"]:
        return {
            "ok": False,
            "message": f"Upload auf Arduino ({port}) fehlgeschlagen: {upl['stderr'] or upl['stdout']}"
        }

    # Schritt 3: Erfolgreich geflashte Firmware-Version in update_status.json festhalten
    local_ver = read_local_version()
    status = _load_status()
    status["flashed_arduino_version"] = local_ver["arduino_version"]
    _save_status(status)

    print(f"[Update] Arduino erfolgreich auf Firmware v{local_ver['arduino_version']} geflasht!")
    return {
        "ok": True,
        "flashed_version": local_ver["arduino_version"],
        "message": f"Arduino Mega 2560 erfolgreich auf Version {local_ver['arduino_version']} geflasht!"
    }


# ---------------------------------------------------------------------
# 5. VERZÖGERTER DIENST-NEUSTART / PI-NEUSTART
# ---------------------------------------------------------------------
def schedule_service_restart(delay_sec=1.5):
    """
    Startet den Hintergrunddienst 'planacord' nach einer kurzen Pause neu.
    Die kurze Pause sorgt dafür, dass app.py dem Browser noch sauber
    die Erfolgsmeldung schicken kann, bevor der Webserver kurz neu startet.
    """
    def _worker():
        time.sleep(delay_sec)
        _run_cmd(["sudo", "-n", "systemctl", "restart", "planacord"], timeout=30)

    threading.Thread(target=_worker, daemon=True).start()


def schedule_pi_reboot(delay_sec=2.0):
    """Startet den gesamten Raspberry Pi nach einer kurzen Pause sicher neu."""
    def _worker():
        time.sleep(delay_sec)
        _run_cmd(["sudo", "-n", "reboot"], timeout=30)

    threading.Thread(target=_worker, daemon=True).start()


# =====================================================================
# SELBSTTEST (starten mit: python3 update_manager.py)
# Führt NUR eine lesende Online-Prüfung aus – es wird NICHTS installiert
# und der Arduino wird dabei NICHT angefasst!
# =====================================================================
if __name__ == "__main__":
    print("=== SELBSTTEST update_manager.py (nur lesende Prüfung) ===")
    print("Lokale version.json:", read_local_version())

    print("\n--- Starte Online-Prüfung für alle 3 Bereiche ---")
    res = check_all_updates()

    if not res.get("online"):
        print("OFFLINE:", res.get("error"))
    else:
        sys_r = res["system"]
        gh_r = res["github"]
        ov = res["overview"]

        print(f"1) Raspberry Pi System : geprüft={sys_r['checked']} | verfügbare Pakete={sys_r['count']} | Fehler={sys_r['error']}")
        print(f"2) PlanaCord (GitHub)  : geprüft={gh_r['checked']} | Update verfügbar={gh_r['pi_update_available']} | lokal={ov['local_pi_version']} vs. GitHub={gh_r['remote_pi_version']} | Fehler={gh_r['error']}")
        print(f"3) Arduino-Firmware    : Update verfügbar={gh_r['arduino_update_available']} | geflasht={ov['flashed_arduino_version']} vs. GitHub={gh_r['remote_arduino_version']}")
        print(f"4) 30-Tage-Timer       : Letzte Prüfung={ov['last_check_iso']} | Tage seit Prüfung={ov['days_since_check']} | Erinnerung fällig={ov['reminder_due']}")
        print("\n=== SELBSTTEST ABGESCHLOSSEN! ===")