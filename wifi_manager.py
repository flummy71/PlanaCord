import os
import json
import hashlib
import socket
import subprocess
import time
import config

# =====================================================================
# WLAN- & ACCESS-POINT-VERWALTUNG (wifi_manager.py)
# =====================================================================
# Aufgabe dieser Datei:
#   1. Aktuellen Netzwerkstatus über NetworkManager ('nmcli') auslesen:
#        - Modus: "wap" (eigenes PlanaCord-WLAN), "home" (Heim-WLAN) oder "offline"
#        - Aktive SSID, aktuelle WLAN-IP (wlan0), optionale LAN-IP (eth0)
#   2. Verfügbare WLAN-Netze in der Umgebung scannen (für einfache Auswahl im Menü).
#   3. Heim-WLAN-Zugangsdaten lokal in 'wifi_config.json' speichern:
#        - Das Passwort wird NICHT im Klartext gespeichert, sondern direkt als
#          64-stelliger WPA2-PMK-Hex-Schlüssel (PBKDF2-SHA1, 4096 Runden) berechnet!
#        - Steht in .gitignore -> landet niemals auf GitHub.
#   4. Gespeichertes Heim-WLAN sauber löschen (Datei + NetworkManager-Profil).
#   5. Eigenes PlanaCord-WAP anlegen & sicher zwischen WAP <-> Heim-WLAN umschalten
#      inklusive Aussperr-Schutz (Auto-Fallback auf PlanaCord-WAP nach ~25 s).
# =====================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WIFI_CONFIG_PATH = os.path.join(BASE_DIR, getattr(config, "WIFI_CONFIG_FILE", "wifi_config.json"))

WAP_SSID = getattr(config, "WAP_SSID", "PlanaCord-CNC")
WAP_PASSWORD = getattr(config, "WAP_PASSWORD", "PlanaCord2026")
WAP_IP = getattr(config, "WAP_IP", "192.168.4.1")
WAP_CHANNEL = int(getattr(config, "WAP_CHANNEL", 6))
WAP_PROFILE = getattr(config, "WAP_PROFILE_NAME", "PlanaCord-WAP")
HOME_PROFILE = getattr(config, "HOME_WIFI_PROFILE_NAME", "PlanaCord-Home")
SWITCH_TIMEOUT = int(getattr(config, "WIFI_SWITCH_TIMEOUT_SEC", 25))
WIFI_IFACE = "wlan0"
LAN_IFACE = "eth0"


# ---------------------------------------------------------------------
# 1. HILFSFUNKTIONEN FÜR NMCLI, WPA2-PMK-HASH & KONFIGURATIONSDATEI
# ---------------------------------------------------------------------
def _run_nmcli(args, use_sudo=False, timeout=30):
    """Führt einen 'nmcli'-Befehl sicher aus und liefert ein Ergebnis-Dictionary zurück."""
    cmd = (["sudo", "-n", "nmcli"] if use_sudo else ["nmcli"]) + args
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
            "code": proc.returncode
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "stdout": "", "stderr": f"Zeitüberschreitung nach {timeout}s.", "code": -1}
    except Exception as e:
        return {"ok": False, "stdout": "", "stderr": str(e), "code": -2}


def _unescape_nmcli(text):
    """Entfernt Maskierungen (\\:) aus nmcli-Zeilen im '-t'-Tabellenformat."""
    return text.replace("\\:", ":").replace("\\\\", "\\")


def _split_nmcli_line(line):
    """Teilt eine nmcli '-t'-Zeile sauber an nicht-maskierten Doppelpunkten."""
    parts = []
    buf = []
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _compute_wpa_pmk_hex(ssid, password):
    """
    Berechnet aus WLAN-Name (SSID) und Klartext-Passwort den standardisierten
    64-stelligen WPA2-Schlüssel (PMK via PBKDF2-HMAC-SHA1, 4096 Runden, 32 Byte).
    Vorteil: Das echte Klartext-Passwort muss weder in 'wifi_config.json' noch
    im NetworkManager gespeichert werden und lässt sich daraus nicht zurückrechnen!
    """
    dk = hashlib.pbkdf2_hmac(
        "sha1",
        password.encode("utf-8"),
        ssid.encode("utf-8"),
        4096,
        32
    )
    return dk.hex()


def load_home_wifi_config():
    """
    Lädt die gespeicherten Heim-WLAN-Daten aus 'wifi_config.json'.
    Gibt ein Dictionary mit 'ssid' und 'psk_hex' zurück.
    (Falls noch eine ältere Datei mit Klartext-'password' vorliegt, wird sie
    automatisch im Arbeitsspeicher als PMK-Hash interpretiert.)
    """
    data = {"ssid": "", "psk_hex": ""}
    if not os.path.isfile(WIFI_CONFIG_PATH):
        return data
    try:
        with open(WIFI_CONFIG_PATH, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            ssid = str(loaded.get("ssid", "")).strip()
            psk_hex = str(loaded.get("psk_hex", "")).strip()
            # Abwärtskompatibilität zu einer früheren Klartext-wifi_config.json
            if not psk_hex and ssid and loaded.get("password"):
                psk_hex = _compute_wpa_pmk_hex(ssid, str(loaded["password"]))
            data["ssid"] = ssid
            data["psk_hex"] = psk_hex
    except Exception as e:
        print(f"[WLAN WARNUNG] Konnte {WIFI_CONFIG_PATH} nicht lesen: {e}")
    return data


def save_home_wifi_config(ssid, password=None):
    """
    Speichert SSID und den 64-stelligen WPA2-PMK-Hash des Heim-WLANs in 'wifi_config.json'.
    Setzt Dateirechte auf 600 (nur für den Benutzer 'maker' lesbar).
    """
    ssid_clean = str(ssid or "").strip()
    if not ssid_clean:
        return {"ok": False, "message": "Bitte einen WLAN-Namen (SSID) eingeben!"}

    current = load_home_wifi_config()

    # Wenn das Passwortfeld leer gelassen wurde, darf der bestehende PMK-Hash NUR
    # bei identischer SSID behalten werden (da die SSID Teil des Hashs ist!)
    if password is None or password == "":
        if ssid_clean == current["ssid"] and current["psk_hex"]:
            final_psk_hex = current["psk_hex"]
        else:
            return {"ok": False, "message": "Bitte das WLAN-Passwort eingeben!"}
    else:
        pw_str = str(password)
        if len(pw_str) < 8 or len(pw_str) > 63:
            return {"ok": False, "message": "Ein WPA2-WLAN-Passwort muss zwischen 8 und 63 Zeichen lang sein!"}
        final_psk_hex = _compute_wpa_pmk_hex(ssid_clean, pw_str)

    # Ausschließlich SSID und PMK-Hash speichern – KEIN Klartext-Passwort auf der SD-Karte!
    payload = {
        "ssid": ssid_clean,
        "psk_hex": final_psk_hex
    }
    with open(WIFI_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    try:
        os.chmod(WIFI_CONFIG_PATH, 0o600)
    except OSError:
        pass

    return {"ok": True, "ssid": ssid_clean, "message": f"Heim-WLAN '{ssid_clean}' sicher (als Hash) gespeichert!"}


def delete_home_wifi(switch_back_if_active=True):
    """
    Löscht die gespeicherten Heim-WLAN-Daten vollständig von der SD-Karte:
      1. Entfernt die lokale Datei 'wifi_config.json'.
      2. Entfernt das NetworkManager-Profil 'PlanaCord-Home' (falls vorhanden).
      3. Falls wlan0 aktuell über 'PlanaCord-Home' verbunden war und
         switch_back_if_active=True ist, wird sofort zurück auf 'PlanaCord-WAP' geschaltet.
    """
    active_profile, _, _ = _get_active_wifi_connection()
    was_on_home_profile = (active_profile == HOME_PROFILE)

    # 1. Lokale Konfigurationsdatei löschen
    if os.path.isfile(WIFI_CONFIG_PATH):
        try:
            os.remove(WIFI_CONFIG_PATH)
        except OSError as e:
            return {"ok": False, "message": f"Konnte {WIFI_CONFIG_PATH} nicht löschen: {e}"}

    # 2. NetworkManager-Profil 'PlanaCord-Home' entfernen
    if _profile_exists(HOME_PROFILE):
        del_res = _run_nmcli(["con", "delete", HOME_PROFILE], use_sudo=True, timeout=20)
        if not del_res["ok"]:
            return {"ok": False, "message": f"Konnte Profil '{HOME_PROFILE}' nicht entfernen: {del_res['stderr']}"}

    # 3. Nur dann automatisch aufs WAP wechseln, wenn wir gerade exakt über PlanaCord-Home verbunden waren
    if was_on_home_profile and switch_back_if_active:
        switch_to_wap()
        return {
            "ok": True,
            "switched_to_wap": True,
            "message": f"Heim-WLAN gelöscht! PlanaCord-WAP '{WAP_SSID}' wurde wieder aktiviert."
        }

    return {
        "ok": True,
        "switched_to_wap": False,
        "message": "Gespeicherte Heim-WLAN-Daten wurden vollständig gelöscht!"
    }


# ---------------------------------------------------------------------
# 2. NETZWERK-STATUS & WLAN-SCAN (REIN LESEND – ÄNDERT NICHTS!)
# ---------------------------------------------------------------------
def _get_iface_ip(iface):
    """Liest die aktuelle IPv4-Adresse einer Schnittstelle (z.B. wlan0 oder eth0) aus."""
    res = _run_nmcli(["-g", "IP4.ADDRESS", "device", "show", iface], use_sudo=False, timeout=8)
    if not res["ok"] or not res["stdout"]:
        return None
    first_line = res["stdout"].splitlines()[0].strip()
    return first_line.split("/")[0] if first_line else None


def _get_active_wifi_connection():
    """Ermittelt Profilname, SSID und Modus der aktuell auf wlan0 aktiven Verbindung."""
    res = _run_nmcli(["-t", "-f", "NAME,TYPE,DEVICE", "con", "show", "--active"], use_sudo=False, timeout=8)
    active_profile = None
    if res["ok"]:
        for line in res["stdout"].splitlines():
            parts = _split_nmcli_line(line)
            if len(parts) >= 3 and parts[2] == WIFI_IFACE:
                active_profile = parts[0]
                break

    active_ssid = None
    active_mode = None
    if active_profile:
        res_info = _run_nmcli(
            ["-g", "802-11-wireless.ssid,802-11-wireless.mode", "con", "show", active_profile],
            use_sudo=False,
            timeout=8
        )
        if res_info["ok"]:
            lines = res_info["stdout"].splitlines()
            if len(lines) >= 1 and lines[0].strip():
                active_ssid = lines[0].strip()
            if len(lines) >= 2 and lines[1].strip():
                active_mode = lines[1].strip()

    return active_profile, active_ssid, active_mode


def _profile_exists(profile_name):
    """Prüft, ob ein NetworkManager-Profil bereits existiert."""
    res = _run_nmcli(["-t", "-f", "NAME", "con", "show"], use_sudo=False, timeout=8)
    if not res["ok"]:
        return False
    names = [_unescape_nmcli(line.strip()) for line in res["stdout"].splitlines()]
    return profile_name in names


def has_internet_quick(timeout=2.0):
    """Schneller Online-Check (max. 2 Sekunden), ohne den Webserver spürbar auszubremsen."""
    try:
        with socket.create_connection(("1.1.1.1", 53), timeout=timeout):
            return True
    except OSError:
        return False


def get_wifi_status(check_online=False):
    """Liefert den kompletten Netzwerk-Status für die Weboberfläche (ohne Passwort/Hash!)."""
    profile, ssid, nm_mode = _get_active_wifi_connection()
    wifi_ip = _get_iface_ip(WIFI_IFACE)
    lan_ip = _get_iface_ip(LAN_IFACE)
    home_cfg = load_home_wifi_config()

    if nm_mode == "ap" or profile == WAP_PROFILE:
        mode = "wap"
    elif profile:
        mode = "home"
    else:
        mode = "offline"

    result = {
        "mode": mode,
        "active_profile": profile,
        "active_ssid": ssid,
        "wifi_ip": wifi_ip,
        "lan_ip": lan_ip,
        "wap_ssid": WAP_SSID,
        "wap_ip": WAP_IP,
        "wap_configured": _profile_exists(WAP_PROFILE),
        "home_ssid": home_cfg["ssid"],
        "home_has_password": bool(home_cfg["psk_hex"])
    }
    if check_online:
        result["online"] = has_internet_quick()
    return result


def scan_wifi_networks():
    """
    Sucht verfügbare WLAN-Netze in der Umgebung.
    Trennt den neuen Scan-Impuls ('rescan') vom eigentlichen Auslesen ('list'),
    damit eine kurzzeitige Scan-Sperre des Raspberry-Pi-WLAN-Chips nicht zu einer
    leeren Liste führt.
    """
    rescan = _run_nmcli(["dev", "wifi", "rescan"], use_sudo=True, timeout=15)
    if rescan["ok"]:
        time.sleep(1.5)

    res = _run_nmcli(
        ["-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "no"],
        use_sudo=True,
        timeout=15
    )
    if not res["ok"]:
        return {"ok": False, "networks": [], "error": res["stderr"]}

    by_ssid = {}
    for line in res["stdout"].splitlines():
        parts = _split_nmcli_line(line)
        if len(parts) < 3:
            continue
        ssid = parts[0].strip()
        if not ssid or ssid == WAP_SSID:
            continue
        try:
            signal = int(parts[1])
        except ValueError:
            signal = 0
        sec = parts[2].strip() or "Offen"
        if ssid not in by_ssid or signal > by_ssid[ssid]["signal"]:
            by_ssid[ssid] = {"ssid": ssid, "signal": signal, "security": sec}

    networks = sorted(by_ssid.values(), key=lambda x: x["signal"], reverse=True)
    return {"ok": True, "networks": networks[:20], "error": None}


# ---------------------------------------------------------------------
# 3. PROFIL-VERWALTUNG & SICHERES UMSCHALTEN (WAP <-> HEIM-WLAN)
# ---------------------------------------------------------------------
def ensure_wap_profile(autoconnect=True):
    """Legt das NetworkManager-Profil 'PlanaCord-WAP' an oder aktualisiert es (aktiviert es noch nicht)."""
    if len(WAP_PASSWORD) < 8:
        return {"ok": False, "message": "WAP_PASSWORD in config.py muss mindestens 8 Zeichen haben!"}

    if not _profile_exists(WAP_PROFILE):
        add_res = _run_nmcli(
            [
                "con", "add",
                "type", "wifi",
                "ifname", WIFI_IFACE,
                "con-name", WAP_PROFILE,
                "autoconnect", "yes" if autoconnect else "no",
                "ssid", WAP_SSID
            ],
            use_sudo=True,
            timeout=20
        )
        if not add_res["ok"]:
            return {"ok": False, "message": f"Konnte WAP-Profil nicht anlegen: {add_res['stderr']}"}

    mod_res = _run_nmcli(
        [
            "con", "modify", WAP_PROFILE,
            "connection.autoconnect", "yes" if autoconnect else "no",
            "connection.autoconnect-priority", "100",
            "802-11-wireless.ssid", WAP_SSID,
            "802-11-wireless.mode", "ap",
            "802-11-wireless.band", "bg",
            "802-11-wireless.channel", str(WAP_CHANNEL),
            "802-11-wireless.powersave", "2",
            "802-11-wireless-security.key-mgmt", "wpa-psk",
            "802-11-wireless-security.proto", "rsn",
            "802-11-wireless-security.pairwise", "ccmp",
            "802-11-wireless-security.group", "ccmp",
            "802-11-wireless-security.psk", WAP_PASSWORD,
            "ipv4.method", "shared",
            "ipv4.addresses", f"{WAP_IP}/24",
            "ipv6.method", "disabled"
        ],
        use_sudo=True,
        timeout=20
    )
    if not mod_res["ok"]:
        return {"ok": False, "message": f"Konnte WAP-Profil nicht konfigurieren: {mod_res['stderr']}"}

    return {
        "ok": True,
        "message": f"Profil '{WAP_PROFILE}' (SSID: {WAP_SSID}, IP: {WAP_IP}) bereit!"
    }


def _ensure_home_profile(ssid, psk_hex):
    """
    Legt das manuelle Heim-WLAN-Profil 'PlanaCord-Home' mit dem 64-stelligen PMK-Hash an.
    WICHTIG: 'connection.autoconnect' steht bewusst auf 'no', damit der Raspberry Pi
    nach einem Neustart IMMER in sein eigenes PlanaCord-WAP zurückkehrt!
    """
    if not _profile_exists(HOME_PROFILE):
        add_res = _run_nmcli(
            [
                "con", "add",
                "type", "wifi",
                "ifname", WIFI_IFACE,
                "con-name", HOME_PROFILE,
                "autoconnect", "no",
                "ssid", ssid
            ],
            use_sudo=True,
            timeout=20
        )
        if not add_res["ok"]:
            return {"ok": False, "message": f"Konnte Heim-WLAN-Profil nicht anlegen: {add_res['stderr']}"}

    mod_res = _run_nmcli(
        [
            "con", "modify", HOME_PROFILE,
            "connection.autoconnect", "no",
            "connection.autoconnect-priority", "0",
            "802-11-wireless.ssid", ssid,
            "802-11-wireless.mode", "infrastructure",
            "802-11-wireless.powersave", "2",
            "802-11-wireless-security.key-mgmt", "wpa-psk",
            "802-11-wireless-security.psk", psk_hex,
            "ipv4.method", "auto",
            "ipv6.method", "auto"
        ],
        use_sudo=True,
        timeout=20
    )
    if not mod_res["ok"]:
        return {"ok": False, "message": f"Konnte Heim-WLAN-Profil nicht aktualisieren: {mod_res['stderr']}"}

    return {"ok": True}


def switch_to_wap():
    """Schaltet wlan0 sofort auf das eigene PlanaCord-WAP um."""
    prep = ensure_wap_profile(autoconnect=True)
    if not prep["ok"]:
        return prep

    print(f"[WLAN] Schalte um auf eigenes Access-Point-Netz '{WAP_SSID}' ({WAP_IP})...")
    up = _run_nmcli(["con", "up", WAP_PROFILE], use_sudo=True, timeout=25)
    if not up["ok"]:
        return {"ok": False, "message": f"Aktivierung von {WAP_PROFILE} fehlgeschlagen: {up['stderr']}"}

    return {
        "ok": True,
        "mode": "wap",
        "ssid": WAP_SSID,
        "ip": WAP_IP,
        "message": f"PlanaCord-WAP aktiv! Verbinde dich mit '{WAP_SSID}' -> http://{WAP_IP}:5000"
    }

def switch_to_home_wifi():
    """
    Schaltet wlan0 gezielt ins gespeicherte Heim-WLAN um (z.B. für Updates).
    Beendet vorher das aktive WAP und führt einen kurzen Scan durch, damit der
    Raspberry-Pi-WLAN-Chip sauber vom AP- in den Client-Modus wechselt.
    """
    cfg = load_home_wifi_config()
    if not cfg["ssid"] or not cfg["psk_hex"]:
        return {
            "ok": False,
            "message": "Noch kein Heim-WLAN gespeichert! Bitte erst SSID und Passwort eintragen."
        }

    ensure_wap_profile(autoconnect=True)

    prep = _ensure_home_profile(cfg["ssid"], cfg["psk_hex"])
    if not prep["ok"]:
        return prep

    # Schritt 1: WAP sauber trennen, damit der WLAN-Chip in den Client-Modus wechselt
    print(f"[WLAN] Beende {WAP_PROFILE} für sauberen Moduswechsel...")
    _run_nmcli(["con", "down", WAP_PROFILE], use_sudo=True, timeout=15)
    time.sleep(2.0)

    # Schritt 2: Kurz nach Netzen scannen, damit die Heim-SSID im Cache bekannt ist
    print("[WLAN] Scanne kurz nach verfügbaren Heim-WLANs...")
    _run_nmcli(["dev", "wifi", "rescan"], use_sudo=True, timeout=15)
    time.sleep(3.0)

    # Schritt 3: Verbindung zum Heim-WLAN aufbauen
    print(f"[WLAN] Versuche Verbindung mit Heim-WLAN '{cfg['ssid']}' (Timeout: {SWITCH_TIMEOUT}s)...")
    up = _run_nmcli(["-w", str(SWITCH_TIMEOUT), "con", "up", HOME_PROFILE], use_sudo=True, timeout=SWITCH_TIMEOUT + 10)

    if up["ok"]:
        time.sleep(2.0)
        new_ip = _get_iface_ip(WIFI_IFACE)
        print(f"[WLAN] Erfolgreich mit Heim-WLAN '{cfg['ssid']}' verbunden! IP: {new_ip}")
        return {
            "ok": True,
            "mode": "home",
            "ssid": cfg["ssid"],
            "ip": new_ip,
            "message": f"Mit Heim-WLAN '{cfg['ssid']}' verbunden (IP: {new_ip or 'unbekannt'})."
        }

    # Aussperr-Schutz: Bei Fehler sofort wieder ins PlanaCord-WAP zurückschalten
    print(f"[WLAN WARNUNG] Heim-WLAN '{cfg['ssid']}' fehlgeschlagen ({up['stderr']}) -> Fallback auf PlanaCord-WAP!")
    _run_nmcli(["con", "up", WAP_PROFILE], use_sudo=True, timeout=25)
    return {
        "ok": False,
        "fallback_wap": True,
        "message": (
            f"Verbindung zu '{cfg['ssid']}' fehlgeschlagen (Passwort/Reichweite prüfen). "
            f"Aussperr-Schutz aktiv: PlanaCord-WAP '{WAP_SSID}' wurde wieder gestartet!"
        )
    }

if __name__ == "__main__":
    print("=== SELBSTTEST wifi_manager.py (rein lesend) ===")
    print(json.dumps(get_wifi_status(check_online=True), indent=2, ensure_ascii=False))