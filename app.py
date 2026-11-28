from flask import Flask, render_template, request, jsonify, send_from_directory
from werkzeug.utils import secure_filename
import os
import json
import serial
import time
import threading
import config
import plana_control as pc
import geometry as geo
import gcode_manager as gm
import settings_manager as sm  # NEU: Verwaltet offene & passwortgeschützte Parameter
import update_manager as um  # NEU: Prüft & installiert System-, PlanaCord- und Arduino-Updates
import wifi_manager as wm    # NEU: Verwaltet PlanaCord-WAP & Heim-WLAN-Umschalter
import factory_reset as fr   # NEU: Zentrale Funktion für den kompletten Werks-Reset

# Direkt beim Programmstart eventuell gespeicherte Werte aus 'user_settings.json' laden
# und in config.py aktivieren (falls die Datei noch nicht existiert, bleiben die Werkswerte aktiv)
sm.load_and_apply_settings()

app = Flask(__name__)

# Globale Variablen für die serielle Verbindung und die aktuelle Schlittenposition
ser = None
serial_lock = threading.Lock()
current_x = config.START_X
current_y = config.START_Y

# --- Staffelstab-System (Immer nur 1 Gerät darf gleichzeitig steuern) ---
control_lock = threading.Lock()
active_client_id = None
active_client_name = ""
last_control_activity = 0.0

# --- G-Code Hintergrund-Auftragsverwaltung ---
job_lock = threading.Lock()
job_state = {
    "status": "idle",        # idle, running, paused, finished, aborted, error
    "filename": "",
    "current_step": 0,
    "total_steps": 0,
    "percent": 0,
    "message": "Kein aktiver Auftrag.",
    "msg_key": "srv.job_idle",
    "msg_vars": {},
    "pause_requested": False,
    "cancel_requested": False
}


def _set_job_msg(message, msg_key, msg_vars=None):
    """Setzt Meldung + Sprachschlüssel für den laufenden Auftrag (immer innerhalb von job_lock aufrufen)."""
    job_state["message"] = message
    job_state["msg_key"] = msg_key
    job_state["msg_vars"] = msg_vars or {}


def _job_snapshot():
    """Gibt eine sichere Kopie des aktuellen Auftrags-Status für das Web-Interface zurück."""
    with job_lock:
        return {
            "status": job_state["status"],
            "filename": job_state["filename"],
            "current_step": job_state["current_step"],
            "total_steps": job_state["total_steps"],
            "percent": job_state["percent"],
            "message": job_state["message"],
            "msg_key": job_state["msg_key"],
            "msg_vars": dict(job_state["msg_vars"])
        }


def _is_job_busy():
    """True, solange ein G-Code-Auftrag gerade läuft oder pausiert ist."""
    with job_lock:
        return job_state["status"] in ("running", "paused")


def _run_gcode_job_thread(moves, filename):
    """
    Fährt alle berechneten Zielpunkte nacheinander im Hintergrund ab.
    Läuft völlig unabhängig vom Handy/Laptop auf dem Raspberry Pi weiter.
    """
    global current_x, current_y, last_control_activity
    total = len(moves)

    try:
        for idx, move in enumerate(moves, start=1):
            while True:
                with job_lock:
                    if job_state["cancel_requested"]:
                        job_state["status"] = "aborted"
                        _set_job_msg(f"Auftrag '{filename}' abgebrochen.", "srv.job_aborted", {"name": filename})
                        print(f"[G-Code] {job_state['message']}")
                        return
                    if not job_state["pause_requested"]:
                        job_state["status"] = "running"
                        break
                    job_state["status"] = "paused"
                    _set_job_msg(
                        f"Pausiert bei Schritt {idx}/{total} (Zeile {move['line']})",
                        "srv.job_paused",
                        {"step": idx, "total": total, "line": move["line"]}
                    )
                time.sleep(0.2)

            with job_lock:
                job_state["current_step"] = idx
                job_state["percent"] = int((idx - 1) * 100 / total)
                _set_job_msg(
                    f"Fahre Schritt {idx}/{total} (Zeile {move['line']})...",
                    "srv.job_step",
                    {"step": idx, "total": total, "line": move["line"]}
                )
            with control_lock:
                last_control_activity = time.time()

            with serial_lock:
                current_x, current_y = pc.move_to_xy(ser, current_x, current_y, move["x"], move["y"])

            with job_lock:
                aborted = pc.abort_movement or job_state["cancel_requested"]
            if aborted:
                with job_lock:
                    job_state["status"] = "aborted"
                    _set_job_msg(f"Auftrag '{filename}' sofort gestoppt!", "srv.job_stopped", {"name": filename})
                print(f"[G-Code] {job_state['message']}")
                return

        with job_lock:
            job_state["status"] = "finished"
            job_state["current_step"] = total
            job_state["percent"] = 100
            _set_job_msg(f"Auftrag '{filename}' vollständig abgeschlossen!", "srv.job_finished", {"name": filename})
        print(f"[G-Code] {job_state['message']}")

    except Exception as e:
        with job_lock:
            job_state["status"] = "error"
            _set_job_msg(f"Fehler im Auftrag: {e}", "srv.job_error", {"err": str(e)})
        print(f"[G-Code FEHLER] {e}")


def _cleanup_expired_control():
    """Gibt den Staffelstab automatisch frei, wenn das aktive Gerät zu lange inaktiv war."""
    global active_client_id, active_client_name
    if active_client_id is not None:
        if (time.time() - last_control_activity) > config.CONTROL_TIMEOUT_SEC:
            print(f"[Staffelstab] Automatische Freigabe wegen Inaktivität ({active_client_name}).")
            active_client_id = None
            active_client_name = ""


def require_control():
    """Prüft, ob das anfragende Gerät den Staffelstab besitzt."""
    global last_control_activity
    client_id = request.headers.get('X-Client-ID')
    with control_lock:
        _cleanup_expired_control()
        if active_client_id is None:
            return jsonify({
                "status": "error",
                "message": "Gesperrt! Bitte erst 'Steuerung übernehmen' klicken.",
                "msg_key": "srv.locked_free"
            }), 403
        if client_id != active_client_id:
            return jsonify({
                "status": "error",
                "message": f"Gesperrt! Steuerung liegt bei {active_client_name}. Bitte erst 'Übernehmen' klicken.",
                "msg_key": "srv.locked_by",
                "msg_vars": {"owner": active_client_name}
            }), 403
        last_control_activity = time.time()
    return None


def init_serial():
    """Öffnet beim Start des Webservers einmalig die Verbindung zum Arduino."""
    global ser
    try:
        ser = serial.Serial(config.SERIAL_PORT, config.BAUD_RATE, timeout=2)
        time.sleep(2)
        while ser.in_waiting > 0:
            msg = ser.readline().decode('utf-8', errors='ignore').strip()
            print(f"Arduino Start: {msg}")
        print("=== Serielle Verbindung zum Arduino steht! ===")
    except Exception as e:
        print(f"WARNUNG: Konnte Arduino auf {config.SERIAL_PORT} nicht öffnen: {e}")
        ser = None


@app.route('/')
def index():
    """Lädt die Webseite im Browser."""
    return render_template('index.html',
                           x=current_x,
                           y=current_y,
                           min_x=config.MIN_X, max_x=config.MAX_X,
                           min_y=config.MIN_Y, max_y=config.MAX_Y)


@app.route('/api/control/status', methods=['GET'])
def api_control_status():
    """Liefert den aktuellen Besitzer des Staffelstabs, Live-Position und Auftragsstatus."""
    client_id = request.headers.get('X-Client-ID')
    with control_lock:
        _cleanup_expired_control()
        is_owner = (active_client_id is not None and client_id == active_client_id)
        return jsonify({
            "status": "ok",
            "has_owner": active_client_id is not None,
            "is_owner": is_owner,
            "owner_name": active_client_name,
            "x": round(current_x, 2),
            "y": round(current_y, 2),
            "job": _job_snapshot()
        })


@app.route('/api/control/claim', methods=['POST'])
def api_control_claim():
    """Ein Gerät fordert den Staffelstab an (Übernehmen)."""
    global active_client_id, active_client_name, last_control_activity
    data = request.json or {}
    client_id = request.headers.get('X-Client-ID')
    client_name = str(data.get('name', 'Unbekanntes Gerät')).strip()[:25] or 'Gerät'
    force = bool(data.get('force', False))

    if not client_id:
        return jsonify({"status": "error", "message": "Keine Geräte-ID gesendet!", "msg_key": "srv.no_client_id"}), 400

    if serial_lock.locked():
        return jsonify({
            "status": "error",
            "message": "Maschine bewegt sich gerade! Übernahme erst im Stillstand möglich.",
            "msg_key": "srv.machine_moving"
        }), 409

    with control_lock:
        _cleanup_expired_control()
        if active_client_id is not None and active_client_id != client_id and not force:
            return jsonify({
                "status": "error",
                "message": f"Steuerung ist bereits aktiv bei '{active_client_name}'.",
                "msg_key": "srv.already_owned",
                "msg_vars": {"owner": active_client_name}
            }), 409

        active_client_id = client_id
        active_client_name = client_name
        last_control_activity = time.time()
        print(f"[Staffelstab] Steuerung übernommen von: {client_name} ({client_id})")

    return jsonify({
        "status": "ok",
        "message": f"Steuerung aktiv für '{client_name}'.",
        "msg_key": "srv.control_active",
        "msg_vars": {"name": client_name}
    })


@app.route('/api/control/release', methods=['POST'])
def api_control_release():
    """Gibt den Staffelstab freiwillig wieder ab."""
    global active_client_id, active_client_name
    client_id = request.headers.get('X-Client-ID')
    with control_lock:
        if active_client_id == client_id:
            print(f"[Staffelstab] Steuerung freigegeben von: {active_client_name}")
            active_client_id = None
            active_client_name = ""
    return jsonify({"status": "ok", "message": "Steuerung freigegeben.", "msg_key": "srv.control_released"})


@app.route('/api/move_xy', methods=['POST'])
def api_move_xy():
    """Fährt den Schlitten relativ (dx, dy) oder absolut (target_x, target_y)."""
    err = require_control()
    if err: return err

    if _is_job_busy():
        return jsonify({"status": "error", "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!", "msg_key": "srv.job_busy"}), 409

    global current_x, current_y
    if ser is None:
        return jsonify({"status": "error", "message": "Arduino nicht verbunden!", "msg_key": "srv.no_arduino"}), 500

    data = request.json
    if 'dx' in data and 'dy' in data:
        target_x = current_x + float(data['dx'])
        target_y = current_y + float(data['dy'])
    else:
        target_x = float(data['target_x'])
        target_y = float(data['target_y'])

    if not pc.is_within_limits(target_x, target_y):
        return jsonify({
            "status": "error",
            "message": f"Sicherheits-Limit! Erlaubt X: {config.MIN_X}-{config.MAX_X}, Y: {config.MIN_Y}-{config.MAX_Y}",
            "msg_key": "srv.limit_error",
            "msg_vars": {"min_x": config.MIN_X, "max_x": config.MAX_X, "min_y": config.MIN_Y, "max_y": config.MAX_Y},
            "x": current_x, "y": current_y
        }), 400

    with serial_lock:
        current_x, current_y = pc.move_to_xy(ser, current_x, current_y, target_x, target_y)

    return jsonify({"status": "ok", "x": round(current_x, 2), "y": round(current_y, 2)})


@app.route('/api/tension_belt', methods=['POST'])
def api_tension_belt():
    """Bewegt einen einzelnen Riemen (1 bis 4) zum Spannen/Lockern."""
    err = require_control()
    if err: return err

    if _is_job_busy():
        return jsonify({"status": "error", "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!", "msg_key": "srv.job_busy"}), 409

    if ser is None:
        return jsonify({"status": "error", "message": "Arduino nicht verbunden!", "msg_key": "srv.no_arduino"}), 500

    data = request.json
    motor = int(data['motor'])
    mm = float(data['mm'])

    moves = [0.0, 0.0, 0.0, 0.0]
    moves[motor - 1] = mm

    with serial_lock:
        pc.move_belts_mm_synced(ser, moves[0], moves[1], moves[2], moves[3])

    return jsonify({
        "status": "ok",
        "message": f"Motor {motor} um {mm} mm bewegt.",
        "msg_key": "srv.motor_moved",
        "msg_vars": {"motor": motor, "mm": mm}
    })


@app.route('/api/set_home', methods=['POST'])
def api_set_home():
    """Setzt die aktuelle Schlittenposition als neuen Start-/Mittelpunkt (Home)."""
    err = require_control()
    if err: return err

    global current_x, current_y
    current_x = config.START_X
    current_y = config.START_Y
    return jsonify({
        "status": "ok", "x": current_x, "y": current_y,
        "message": "Position auf Mitte (Home) kalibriert!",
        "msg_key": "srv.home_set"
    })


@app.route('/api/go_home', methods=['POST'])
def api_go_home():
    """Fährt den Schlitten physisch von der aktuellen Position zurück ins Zentrum (Home)."""
    err = require_control()
    if err: return err

    if _is_job_busy():
        return jsonify({"status": "error", "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!", "msg_key": "srv.job_busy"}), 409

    global current_x, current_y
    if ser is None:
        return jsonify({"status": "error", "message": "Arduino nicht verbunden!", "msg_key": "srv.no_arduino"}), 500

    with serial_lock:
        current_x, current_y = pc.move_to_xy(ser, current_x, current_y, config.START_X, config.START_Y)

    return jsonify({
        "status": "ok",
        "x": round(current_x, 2),
        "y": round(current_y, 2),
        "message": "Plattform ist ins Zentrum (Home) gefahren!",
        "msg_key": "srv.home_reached"
    })


@app.route('/api/stop', methods=['POST'])
def api_stop():
    """Sofort-Stopp: Funktioniert jederzeit von jedem Gerät (auch ohne Staffelstab)."""
    pc.abort_movement = True
    with job_lock:
        if job_state["status"] in ("running", "paused"):
            job_state["cancel_requested"] = True
            job_state["pause_requested"] = False
    return jsonify({"status": "ok", "message": "Bewegung sofort gestoppt!", "msg_key": "srv.stopped_now"})


@app.route('/api/comfort_belts', methods=['POST'])
def api_comfort_belts():
    """Fährt alle 4 Riemen gleichzeitig aus ('extend') oder zieht sie zum Spannen ein ('tension')."""
    err = require_control()
    if err: return err

    if _is_job_busy():
        return jsonify({"status": "error", "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!", "msg_key": "srv.job_busy"}), 409

    if ser is None:
        return jsonify({"status": "error", "message": "Arduino nicht verbunden!", "msg_key": "srv.no_arduino"}), 500

    data = request.json
    action = data.get('action')
    l1, l2, l3, l4 = pc.calculate_belt_lengths(config.START_X, config.START_Y)

    if action == 'extend':
        extra = config.BELT_EXTRA_FEED_MM
        m1, m2, m3, m4 = l1 + extra, l2 + extra, l3 + extra, l4 + extra
    elif action == 'tension':
        max_pull = -(config.BELT_EXTRA_FEED_MM + config.BELT_MAX_TENSION_EXTRA_MM)
        m1, m2, m3, m4 = max_pull, max_pull, max_pull, max_pull
    else:
        return jsonify({"status": "error", "message": "Unbekannte Aktion"}), 400

    with serial_lock:
        pc.move_all_belts_buffered(ser, m1, m2, m3, m4)

    return jsonify({"status": "ok", "message": "Vorgang beendet oder angehalten.", "msg_key": "srv.belts_done"})


@app.route('/api/workspaces', methods=['GET'])
def api_get_workspaces():
    """Liefert alle gespeicherten Arbeitsplätze und die aktuellen Grenzen."""
    return jsonify({
        "status": "ok",
        "workspaces": geo.load_workspaces(),
        "current": {
            "x": current_x, "y": current_y,
            "min_x": config.MIN_X, "max_x": config.MAX_X,
            "min_y": config.MIN_Y, "max_y": config.MAX_Y
        }
    })


@app.route('/api/set_geometry', methods=['POST'])
def api_set_geometry():
    """Berechnet neue Ankerpunkte aus den 5 Messwerten und speichert optional das Profil."""
    err = require_control()
    if err: return err

    if _is_job_busy():
        return jsonify({"status": "error", "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!", "msg_key": "srv.job_busy"}), 409

    global current_x, current_y
    data = request.json
    try:
        side_bottom = float(data['side_bottom'])
        side_right  = float(data['side_right'])
        side_top    = float(data['side_top'])
        side_left   = float(data['side_left'])
        diag_1_3    = float(data['diag_1_3'])

        new_geo = geo.calculate_anchors_from_measurements(
            side_bottom, side_right, side_top, side_left, diag_1_3
        )
        geo.apply_geometry_to_config(new_geo)

        current_x = config.START_X
        current_y = config.START_Y

        save_name = data.get('save_name', '').strip()
        workspaces = geo.load_workspaces()
        if save_name:
            workspaces = geo.save_workspace(save_name, new_geo["measurements"])

        return jsonify({
            "status": "ok",
            "message": f"Geometrie aktiv! Neues Zentrum: X={current_x}, Y={current_y}",
            "msg_key": "srv.geo_active",
            "msg_vars": {"x": current_x, "y": current_y},
            "geometry": new_geo,
            "workspaces": workspaces
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/gcode/list', methods=['GET'])
def api_gcode_list():
    """Listet alle Dateien im lokalen Ordner 'G_Code' sowie direkt von USB-Sticks auf."""
    return jsonify({
        "status": "ok",
        "local_files": gm.list_local_files(),
        "usb_files": gm.list_usb_files(),
        "allowed_extensions": list(config.ALLOWED_GCODE_EXTENSIONS)
    })


@app.route('/api/gcode/upload', methods=['POST'])
def api_gcode_upload():
    """Lädt eine G-Code-Datei in den Ordner 'G_Code' hoch und prüft sie sofort."""
    err = require_control()
    if err: return err

    if 'file' not in request.files:
        return jsonify({"status": "error", "message": "Keine Datei ausgewählt!", "msg_key": "srv.no_file"}), 400

    file = request.files['file']
    if not file.filename:
        return jsonify({"status": "error", "message": "Dateiname ist leer!", "msg_key": "srv.empty_filename"}), 400

    if not gm.is_allowed_gcode_file(file.filename):
        exts = ", ".join(config.ALLOWED_GCODE_EXTENSIONS)
        return jsonify({
            "status": "error",
            "message": f"Nicht unterstütztes Format! Erlaubt: {exts}",
            "msg_key": "srv.bad_format",
            "msg_vars": {"exts": exts}
        }), 400

    safe_name = secure_filename(file.filename)
    save_dir = gm.ensure_gcode_dir()
    save_path = os.path.join(save_dir, safe_name)
    file.save(save_path)

    report = gm.validate_gcode_file(save_path, current_x, current_y)
    return jsonify({
        "status": "ok",
        "message": f"Datei '{safe_name}' in '{config.GCODE_DIR}' gespeichert.",
        "msg_key": "srv.file_saved",
        "msg_vars": {"name": safe_name, "dir": config.GCODE_DIR},
        "filename": safe_name,
        "report": report
    })


@app.route('/api/gcode/validate', methods=['POST'])
def api_gcode_validate():
    """Prüft eine ausgewählte Datei (aus 'G_Code' oder direkt vom USB-Stick) auf Formatfehler."""
    data = request.json or {}
    source = data.get('source')
    path = data.get('path')
    try:
        full_path = gm.resolve_safe_path(source, path)
        report = gm.validate_gcode_file(full_path, current_x, current_y)
        return jsonify({"status": "ok", "report": report})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/gcode/delete', methods=['POST'])
def api_gcode_delete():
    """Löscht eine hochgeladene Datei aus dem lokalen Ordner 'G_Code'."""
    err = require_control()
    if err: return err

    data = request.json or {}
    try:
        full_path = gm.resolve_safe_path("local", data.get('path', ''))
        os.remove(full_path)
        return jsonify({"status": "ok", "message": "Datei gelöscht.", "msg_key": "srv.file_deleted"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/gcode/start', methods=['POST'])
def api_gcode_start():
    """Prüft die gewählte G-Code-Datei erneut und startet sie im Hintergrund."""
    err = require_control()
    if err: return err

    if ser is None:
        return jsonify({"status": "error", "message": "Arduino nicht verbunden!", "msg_key": "srv.no_arduino"}), 500
    if _is_job_busy():
        return jsonify({"status": "error", "message": "Es läuft bereits ein Auftrag!", "msg_key": "srv.job_busy"}), 409

    data = request.json or {}
    source = data.get('source')
    path = data.get('path')
    display_name = data.get('name', os.path.basename(str(path)))

    try:
        full_path = gm.resolve_safe_path(source, path)
        moves = gm.parse_gcode_to_moves(full_path, current_x, current_y)
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400

    with job_lock:
        job_state["status"] = "running"
        job_state["filename"] = display_name
        job_state["current_step"] = 0
        job_state["total_steps"] = len(moves)
        job_state["percent"] = 0
        _set_job_msg(
            f"Starte '{display_name}' ({len(moves)} Schritte)...",
            "srv.job_starting",
            {"name": display_name, "total": len(moves)}
        )
        job_state["pause_requested"] = False
        job_state["cancel_requested"] = False

    # Alten Sofort-Stopp-Schalter vor dem Start des neuen Auftrags zurücksetzen
    pc.abort_movement = False

    worker = threading.Thread(target=_run_gcode_job_thread, args=(moves, display_name), daemon=True)
    worker.start()

    return jsonify({
        "status": "ok",
        "message": f"Auftrag '{display_name}' gestartet!",
        "msg_key": "srv.job_started",
        "msg_vars": {"name": display_name},
        "job": _job_snapshot()
    })


@app.route('/api/gcode/pause', methods=['POST'])
def api_gcode_pause():
    """Schaltet einen laufenden Auftrag zwischen Pause und Weiter um."""
    err = require_control()
    if err: return err

    with job_lock:
        if job_state["status"] == "running":
            job_state["pause_requested"] = True
            msg, key = "Pause angefordert (hält nach aktuellem Segment an)...", "srv.job_pause_req"
        elif job_state["status"] == "paused":
            job_state["pause_requested"] = False
            msg, key = "Auftrag wird fortgesetzt!", "srv.job_resumed"
        else:
            return jsonify({
                "status": "error",
                "message": "Kein aktiver Auftrag zum Pausieren.",
                "msg_key": "srv.no_active_job"
            }), 400
    return jsonify({"status": "ok", "message": msg, "msg_key": key, "job": _job_snapshot()})


@app.route('/api/gcode/cancel', methods=['POST'])
def api_gcode_cancel():
    """Bricht den aktuellen Auftrag sofort ab."""
    pc.abort_movement = True
    with job_lock:
        if job_state["status"] in ("running", "paused"):
            job_state["cancel_requested"] = True
            job_state["pause_requested"] = False
    return jsonify({
        "status": "ok",
        "message": "Auftrags-Abbruch gesendet!",
        "msg_key": "srv.job_cancel_sent",
        "job": _job_snapshot()
    })


# =====================================================================
# MEHRSPRACHIGKEIT (Automatische Erkennung aus dem Ordner 'languages/')
# =====================================================================
LANGUAGES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), config.LANGUAGES_DIR)


def _load_lang_json(code):
    """Lädt eine einzelne Sprachdatei '<code>.json' aus dem languages-Ordner."""
    safe_code = "".join(c for c in code.lower() if c.isalnum() or c in ("-", "_"))
    filepath = os.path.join(LANGUAGES_PATH, f"{safe_code}.json")
    if not os.path.isfile(filepath):
        return None
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def _merge_with_fallback(base_dict, override_dict):
    """Füllt fehlende Begriffe in einer Sprachdatei automatisch aus de.json auf."""
    result = {}
    for key, val in base_dict.items():
        if isinstance(val, dict) and isinstance(override_dict.get(key), dict):
            result[key] = _merge_with_fallback(val, override_dict[key])
        else:
            result[key] = override_dict.get(key, val)
    return result


@app.route('/api/languages', methods=['GET'])
def api_list_languages():
    """Durchsucht den Ordner 'languages/' und meldet alle gefundenen Sprachen inkl. Flaggen-Link."""
    os.makedirs(LANGUAGES_PATH, exist_ok=True)
    langs = []
    for fname in sorted(os.listdir(LANGUAGES_PATH)):
        if not fname.endswith(".json"):
            continue
        code = fname[:-5].lower()
        try:
            data = _load_lang_json(code) or {}
            meta = data.get("_meta", {})
            name = meta.get("name", code.upper())
            has_flag = (
                os.path.isfile(os.path.join(LANGUAGES_PATH, f"{code}.svg")) or
                os.path.isfile(os.path.join(LANGUAGES_PATH, f"{code}.png"))
            )
            langs.append({
                "code": code,
                "name": name,
                "flag_url": f"/api/languages/flag/{code}" if has_flag else None
            })
        except Exception as e:
            print(f"[Sprachen] Konnte {fname} nicht laden: {e}")

    return jsonify({
        "status": "ok",
        "default": config.DEFAULT_LANGUAGE,
        "languages": langs
    })


@app.route('/api/languages/<code>', methods=['GET'])
def api_get_language(code):
    """Liefert alle Übersetzungen für das gewählte Länderkürzel (mit Deutsch als Fallback)."""
    fallback = _load_lang_json(config.DEFAULT_LANGUAGE) or {}
    selected = _load_lang_json(code)
    if selected is None:
        return jsonify({"status": "error", "message": f"Sprache '{code}' nicht gefunden."}), 404
    merged = _merge_with_fallback(fallback, selected) if fallback else selected
    return jsonify({"status": "ok", "code": code.lower(), "strings": merged})


@app.route('/api/languages/flag/<code>', methods=['GET'])
def api_get_language_flag(code):
    """Liefert das passende Flaggen-Icon (<code>.svg oder <code>.png) aus dem languages-Ordner."""
    safe_code = "".join(c for c in code.lower() if c.isalnum() or c in ("-", "_"))
    for ext in ("svg", "png"):
        fname = f"{safe_code}.{ext}"
        if os.path.isfile(os.path.join(LANGUAGES_PATH, fname)):
            return send_from_directory(LANGUAGES_PATH, fname)
    return jsonify({"status": "error", "message": "Flagge nicht gefunden."}), 404

# =====================================================================
# PARAMETER-MENÜ (Offene & passwortgeschützte Maschinen-Einstellungen)
# =====================================================================
# Ablauf im Überblick:
#   - GET  /api/settings                 -> Liefert alle aktuellen Werte (ohne Passwort!)
#   - POST /api/settings/open            -> Speichert offene Betriebs-Parameter
#   - POST /api/settings/open/reset      -> Werkseinstellung NUR für offene Parameter
#   - POST /api/settings/unlock          -> Prüft das Passwort zum Entsperren im Browser
#   - POST /api/settings/protected       -> Speichert Hardware-Parameter (erfordert Passwort)
#   - POST /api/settings/protected/reset -> Werkseinstellung NUR für Hardware (erfordert Passwort)
#   - POST /api/settings/password        -> Ändert das Hardware-Passwort dauerhaft
# =====================================================================

def _check_settings_change_allowed():
    """
    Gemeinsame Sicherheitsprüfung, bevor IRGENDEIN Maschinen-Parameter geändert werden darf:
      1. Besitzt dieses Gerät den Staffelstab? (Sonst Statuscode 403 = Verboten)
      2. Läuft gerade ein G-Code-Auftrag?     (Sonst Statuscode 409 = Konflikt)
      3. Bewegen sich gerade die Motoren?     (Sonst Statuscode 409 = Konflikt)
    Gibt bei einem Problem sofort die fertige Fehler-Antwort zurück, sonst None (= alles OK).
    """
    err = require_control()
    if err:
        return err

    if _is_job_busy():
        return jsonify({
            "status": "error",
            "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!",
            "msg_key": "srv.job_busy"
        }), 409

    if serial_lock.locked():
        return jsonify({
            "status": "error",
            "message": "Maschine bewegt sich gerade! Änderung erst im Stillstand möglich.",
            "msg_key": "srv.machine_moving"
        }), 409

    return None


@app.route('/api/settings', methods=['GET'])
def api_get_settings():
    """
    Liefert alle aktuellen Parameter (offen, geschützt und automatisch berechnete Werte
    wie STEPS_PER_MM oder MIN_X..MAX_Y) als JSON an den Browser.
    Darf auch ohne Staffelstab gelesen werden (z.B. im Beobachter-Modus).
    """
    return jsonify({
        "status": "ok",
        "settings": sm.get_all_settings()
    })


@app.route('/api/settings/open', methods=['POST'])
def api_save_open_settings():
    """Speichert die OFFENEN Betriebs- & Komfort-Parameter (ohne Passwort)."""
    # Sicherheitsprüfung (Staffelstab + Stillstand)
    err = _check_settings_change_allowed()
    if err:
        return err

    # Die neuen Werte aus der JSON-Anfrage des Browsers auslesen
    data = request.json or {}
    values = data.get("values", {})

    try:
        # Prüfen, in user_settings.json speichern und sofort live in config.py aktivieren
        updated = sm.save_open_settings(values)
        return jsonify({
            "status": "ok",
            "message": "Betriebs-Parameter gespeichert und sofort aktiv!",
            "msg_key": "srv.settings_open_saved",
            "settings": updated
        })
    except ValueError as e:
        # Falls z.B. ein Wert außerhalb des erlaubten Bereichs lag (Statuscode 400 = Ungültige Eingabe)
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/settings/open/reset', methods=['POST'])
def api_reset_open_settings():
    """
    Setzt AUSSCHLIESSLICH die offenen Betriebs-Parameter auf die Werkseinstellungen
    aus config.py zurück. Hardware-Parameter und Passwort bleiben komplett unberührt.
    """
    err = _check_settings_change_allowed()
    if err:
        return err

    try:
        updated = sm.reset_open_settings()
        return jsonify({
            "status": "ok",
            "message": "Betriebs-Parameter auf Werkseinstellung zurückgesetzt!",
            "msg_key": "srv.settings_open_reset",
            "settings": updated
        })
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/settings/unlock', methods=['POST'])
def api_unlock_hardware_settings():
    """
    Prüft das eingegebene Hardware-Passwort für die Weboberfläche.
    Erst bei Erfolg schaltet der Browser die Eingabefelder im geschützten Bereich frei.
    """
    err = require_control()
    if err:
        return err

    data = request.json or {}
    password = data.get("password", "")

    if not sm.verify_password(password):
        return jsonify({
            "status": "error",
            "message": "Falsches Hardware-Passwort!",
            "msg_key": "srv.hw_wrong_pw"
        }), 403

    return jsonify({
        "status": "ok",
        "message": "Hardware-Bereich entsperrt.",
        "msg_key": "srv.hw_unlocked"
    })


@app.route('/api/settings/protected', methods=['POST'])
def api_save_protected_settings():
    """
    Speichert die GESCHÜTZTEN Hardware-Parameter (Zahnscheibe, Mikroschritte,
    Schlittenmaße, Motordrehrichtungen, Puffer).
    WICHTIG: Das Passwort wird hier am Server erneut geprüft – selbst wenn jemand
    die Sperre im Browser umgehen würde, lehnt der Raspberry Pi die Änderung ab!
    """
    err = _check_settings_change_allowed()
    if err:
        return err

    data = request.json or {}
    password = data.get("password", "")
    values = data.get("values", {})

    if not sm.verify_password(password):
        return jsonify({
            "status": "error",
            "message": "Falsches Hardware-Passwort!",
            "msg_key": "srv.hw_wrong_pw"
        }), 403

    try:
        updated = sm.save_protected_settings(password, values)
        return jsonify({
            "status": "ok",
            "message": "Hardware-Parameter gespeichert und sofort aktiv!",
            "msg_key": "srv.settings_hw_saved",
            "settings": updated
        })
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/settings/protected/reset', methods=['POST'])
def api_reset_protected_settings():
    """
    Setzt AUSSCHLIESSLICH die geschützten Hardware-Parameter auf die Werkseinstellungen
    aus config.py zurück (erfordert gültiges Passwort).
    Offene Betriebs-Parameter und das eigene Passwort bleiben dabei erhalten!
    """
    err = _check_settings_change_allowed()
    if err:
        return err

    data = request.json or {}
    password = data.get("password", "")

    if not sm.verify_password(password):
        return jsonify({
            "status": "error",
            "message": "Falsches Hardware-Passwort!",
            "msg_key": "srv.hw_wrong_pw"
        }), 403

    try:
        updated = sm.reset_protected_settings(password)
        return jsonify({
            "status": "ok",
            "message": "Hardware-Parameter auf Werkseinstellung zurückgesetzt!",
            "msg_key": "srv.settings_hw_reset",
            "settings": updated
        })
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@app.route('/api/settings/password', methods=['POST'])
def api_change_hardware_password():
    """Ändert das Passwort für den geschützten Hardware-Bereich dauerhaft."""
    err = require_control()
    if err:
        return err

    data = request.json or {}
    old_pw = data.get("old_password", "")
    new_pw = data.get("new_password", "")

    if not sm.verify_password(old_pw):
        return jsonify({
            "status": "error",
            "message": "Das bisherige Passwort ist falsch!",
            "msg_key": "srv.hw_wrong_pw"
        }), 403

    try:
        sm.change_password(old_pw, new_pw)
        return jsonify({
            "status": "ok",
            "message": "Hardware-Passwort erfolgreich geändert!",
            "msg_key": "srv.pw_changed"
        })
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400

# =====================================================================
# UPDATE- & WARTUNGS-SYSTEM (System, PlanaCord-GitHub & Arduino-Flash)
# =====================================================================
# Alle zeitaufwendigen Vorgänge (Prüfen, apt-Upgrade, git pull, Arduino-Flash)
# laufen in einem eigenen Hintergrund-Thread, damit der Webserver jederzeit
# ansprechbar bleibt und Handy/Laptop den Live-Status abfragen können.
#
# Endpunkte im Überblick:
#   - GET  /api/updates/status            -> Aktuelle Versionen, 30-Tage-Timer & Task-Status
#   - POST /api/updates/check             -> Online-Prüfung aller 3 Bereiche starten (nur lesen!)
#   - POST /api/updates/install/system    -> Raspberry Pi System-Updates installieren (apt)
#   - POST /api/updates/install/planacord -> PlanaCord-Code von GitHub laden (git pull)
#   - POST /api/updates/install/arduino   -> USB trennen, Arduino kompilieren & flashen, neu verbinden
#   - POST /api/updates/restart_service   -> PlanaCord-Webserver sauber neu starten
#   - POST /api/updates/reboot            -> Gesamten Raspberry Pi neu starten
# =====================================================================

update_lock = threading.Lock()
update_state = {
    "busy": False,          # True, solange gerade eine Prüfung oder Installation läuft
    "action": None,         # Welche Aktion läuft gerade? ("check", "system", "planacord", "arduino")
    "status": "idle",       # "idle" (bereit), "running" (läuft), "ok" (fertig), "error" (Fehler)
    "message": "",          # Lesbare Statusmeldung auf Deutsch (Fallback)
    "msg_key": None,        # Sprachschlüssel für automatische Übersetzung im Browser
    "msg_vars": {},         # Optionale Platzhalter für den Sprachschlüssel
    "result": None          # Detail-Ergebnis der letzten Aktion (z.B. Anzahl Pakete, Versionen)
}


def _set_update_state(busy, action, status, message, msg_key=None, msg_vars=None, result=None):
    """Aktualisiert den gemeinsamen Update-Status sicher unter Thread-Sperre."""
    with update_lock:
        update_state["busy"] = busy
        update_state["action"] = action
        update_state["status"] = status
        update_state["message"] = message
        update_state["msg_key"] = msg_key
        update_state["msg_vars"] = msg_vars or {}
        if result is not None:
            update_state["result"] = result


def _is_update_busy():
    """Gibt True zurück, falls aktuell bereits eine Update-Prüfung oder Installation läuft."""
    with update_lock:
        return update_state["busy"]


def _check_update_allowed(require_standstill=True):
    """
    Zentrale Sicherheitsprüfung für alle Update- und Wartungsbefehle:
      1. Besitzt dieses Gerät den Staffelstab?
      2. Läuft bereits ein anderer Update-Vorgang?
      3. Bei Installationen / Neustarts (require_standstill=True):
         Läuft gerade ein G-Code-Auftrag oder bewegen sich die Motoren?
    """
    err = require_control()
    if err:
        return err

    if _is_update_busy():
        return jsonify({
            "status": "error",
            "message": "Es läuft bereits ein Update-Vorgang! Bitte kurz warten.",
            "msg_key": "srv.upd_busy"
        }), 409

    if require_standstill:
        if _is_job_busy():
            return jsonify({
                "status": "error",
                "message": "Gesperrt: Es läuft gerade ein G-Code-Auftrag!",
                "msg_key": "srv.job_busy"
            }), 409

        if serial_lock.locked():
            return jsonify({
                "status": "error",
                "message": "Maschine bewegt sich gerade! Update erst im Stillstand möglich.",
                "msg_key": "srv.machine_moving"
            }), 409

    return None


@app.route('/api/updates/status', methods=['GET'])
def api_updates_status():
    """
    Schnelle Statusabfrage (funktioniert auch komplett offline und ohne Staffelstab):
    Liefert lokale Versionen, den 30-Tage-Timer (inkl. fälligem Hinweis) sowie den
    aktuellen Fortschritt eines laufenden Update-Vorgangs.
    """
    with update_lock:
        task_copy = dict(update_state)
    return jsonify({
        "status": "ok",
        "overview": um.get_update_overview(),
        "task": task_copy
    })


@app.route('/api/updates/check', methods=['POST'])
def api_updates_check():
    """
    Startet im Hintergrund eine reine Lese-Prüfung aller 3 Update-Bereiche
    (Raspberry-Pi-System, PlanaCord-GitHub und Arduino-Firmware).
    Verändert weder Dateien noch den Arduino!
    """
    # Für die reine Prüfung muss kein absoluter Stillstand herrschen, aber Staffelstab ist Pflicht
    err = _check_update_allowed(require_standstill=False)
    if err:
        return err

    _set_update_state(
        True, "check", "running",
        "Suche nach Updates (System, PlanaCord, Arduino)...",
        "srv.upd_checking"
    )

    def _worker():
        try:
            res = um.check_all_updates()
            if not res.get("online"):
                _set_update_state(
                    False, "check", "error",
                    res.get("error", "Kein Internetzugang erkannt."),
                    "srv.upd_offline",
                    result=res
                )
            else:
                _set_update_state(
                    False, "check", "ok",
                    "Update-Prüfung abgeschlossen!",
                    "srv.upd_check_done",
                    result=res
                )
        except Exception as e:
            _set_update_state(False, "check", "error", f"Prüffehler: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({
        "status": "ok",
        "message": "Suche nach Updates gestartet...",
        "msg_key": "srv.upd_checking"
    })


@app.route('/api/updates/install/system', methods=['POST'])
def api_updates_install_system():
    """Installiert Raspberry-Pi-Systemupdates über 'apt-get upgrade' (nur im Stillstand!)."""
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    _set_update_state(
        True, "system", "running",
        "Installiere Raspberry Pi System-Updates (kann einige Minuten dauern)...",
        "srv.upd_sys_running"
    )

    def _worker():
        try:
            res = um.install_system_updates()
            if res.get("ok"):
                # Nach dem System-Update direkt noch einmal die Paketanzahl frisch prüfen
                try:
                    um.check_all_updates()
                except Exception:
                    pass
                key = "srv.upd_sys_done_reboot" if res.get("reboot_required") else "srv.upd_sys_done"
                _set_update_state(False, "system", "ok", res["message"], key, result=res)
            else:
                _set_update_state(False, "system", "error", res["message"], result=res)
        except Exception as e:
            _set_update_state(False, "system", "error", f"System-Update Fehler: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({
        "status": "ok",
        "message": "System-Update gestartet...",
        "msg_key": "srv.upd_sys_running"
    })


@app.route('/api/updates/install/planacord', methods=['POST'])
def api_updates_install_planacord():
    """Lädt die neueste PlanaCord-Software von GitHub (persönliche Daten bleiben geschützt)."""
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    _set_update_state(
        True, "planacord", "running",
        "Lade neue PlanaCord-Version von GitHub...",
        "srv.upd_pi_running"
    )

    def _worker():
        try:
            res = um.install_planacord_update()
            if res.get("ok"):
                # Nach dem Herunterladen direkt neuen Status abgleichen
                try:
                    um.check_all_updates()
                except Exception:
                    pass
                _set_update_state(
                    False, "planacord", "ok",
                    res["message"],
                    "srv.upd_pi_done",
                    {"ver": res.get("new_pi_version", "")},
                    result=res
                )
            else:
                _set_update_state(False, "planacord", "error", res["message"], result=res)
        except Exception as e:
            _set_update_state(False, "planacord", "error", f"PlanaCord-Update Fehler: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({
        "status": "ok",
        "message": "PlanaCord-Update gestartet...",
        "msg_key": "srv.upd_pi_running"
    })


@app.route('/api/updates/install/arduino', methods=['POST'])
def api_updates_install_arduino():
    """
    Kompiliert und flasht die Arduino-Firmware über USB (arduino-cli).
    WICHTIGE SICHERHEITS-KETTE:
      1. Nur im absoluten Stillstand erlaubt (kein Auftrag, keine Bewegung).
      2. serial_lock wird gehalten -> kein anderes Gerät kann währenddessen Fahrbefehle senden.
      3. Die serielle Verbindung 'ser' wird sauber geschlossen, damit der USB-Port frei ist.
      4. arduino-cli kompiliert & flasht den Mega 2560.
      5. Im 'finally'-Block wird init_serial() IMMER wieder aufgerufen, damit der Arduino
         nach dem Flashen (und selbst im Fehlerfall!) sofort wieder erreichbar ist.
    """
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    _set_update_state(
        True, "arduino", "running",
        "Kompiliere & flashe Arduino Mega 2560 (USB wird kurz getrennt)...",
        "srv.upd_ard_running"
    )

    def _worker():
        global ser
        try:
            # Exklusive Sperre auf den USB-Anschluss holen
            with serial_lock:
                try:
                    # Schritt 1: Serielle Verbindung trennen, damit arduino-cli Zugriff auf /dev/ttyACM0 hat
                    if ser is not None and ser.is_open:
                        print("[Update] Schließe serielle Verbindung für Arduino-Flash...")
                        ser.close()
                    ser = None
                    time.sleep(0.5)  # Kurz warten, bis Linux den USB-Port freigegeben hat

                    # Schritt 2: Kompilieren und über USB auf den Mega 2560 schreiben
                    res = um.flash_arduino_firmware(config.SERIAL_PORT)
                finally:
                    # Schritt 3: Verbindung zum Arduino in JEDEM Fall wieder aufbauen!
                    time.sleep(1.0)
                    print("[Update] Verbinde wieder mit dem Arduino Mega 2560...")
                    init_serial()

            if res.get("ok"):
                _set_update_state(
                    False, "arduino", "ok",
                    res["message"],
                    "srv.upd_ard_done",
                    {"ver": res.get("flashed_version", "")},
                    result=res
                )
            else:
                _set_update_state(False, "arduino", "error", res["message"], result=res)
        except Exception as e:
            _set_update_state(False, "arduino", "error", f"Arduino-Flash Fehler: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({
        "status": "ok",
        "message": "Arduino-Firmware-Update gestartet...",
        "msg_key": "srv.upd_ard_running"
    })


@app.route('/api/updates/restart_service', methods=['POST'])
def api_updates_restart_service():
    """Startet den PlanaCord-Hintergrunddienst nach einem Software-Update neu."""
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    um.schedule_service_restart(delay_sec=1.5)
    return jsonify({
        "status": "ok",
        "message": "PlanaCord-Dienst wird in 2 Sekunden neu gestartet...",
        "msg_key": "srv.upd_restarting"
    })


@app.route('/api/updates/reboot', methods=['POST'])
def api_updates_reboot():
    """Startet den gesamten Raspberry Pi (z.B. nach einem Kernel-/System-Update) neu."""
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    um.schedule_pi_reboot(delay_sec=2.0)
    return jsonify({
        "status": "ok",
        "message": "Raspberry Pi startet jetzt neu (ca. 45 Sekunden warten)...",
        "msg_key": "srv.upd_rebooting"
    })

# =====================================================================
# WLAN- & ACCESS-POINT-STEUERUNG (PlanaCord-WAP <-> Heim-WLAN)
# =====================================================================
# Endpunkte im Überblick:
#   - GET  /api/wifi/status    -> Aktueller Modus (WAP/Heim-WLAN), SSID, WLAN- & LAN-IP
#   - GET  /api/wifi/scan      -> Verfügbare WLAN-Netze in der Umgebung suchen
#   - POST /api/wifi/save_home -> Heim-WLAN-Zugangsdaten lokal speichern (wifi_config.json)
#   - POST /api/wifi/switch    -> Verzögertes Umschalten auf 'home' oder 'wap' (im Stillstand!)
# =====================================================================

wifi_switch_lock = threading.Lock()
wifi_switching = False


def _check_wifi_switch_allowed():
    """
    Sicherheitsprüfung vor einem WLAN-Wechsel:
      1. Staffelstab erforderlich
      2. Kein laufender G-Code-Auftrag, keine Motorbewegung
      3. Kein laufendes Update (damit apt/git/Arduino nicht abbrechen!)
      4. Kein bereits laufender WLAN-Wechsel
    """
    err = _check_update_allowed(require_standstill=True)
    if err:
        return err

    with wifi_switch_lock:
        if wifi_switching:
            return jsonify({
                "status": "error",
                "message": "WLAN-Wechsel läuft bereits! Bitte kurz warten.",
                "msg_key": "srv.wifi_busy"
            }), 409
    return None


@app.route('/api/wifi/status', methods=['GET'])
def api_wifi_status():
    """Liefert den aktuellen Netzwerk-Status (funktioniert auch ohne Staffelstab)."""
    return jsonify({
        "status": "ok",
        "wifi": wm.get_wifi_status(check_online=False)
    })


@app.route('/api/wifi/scan', methods=['GET'])
def api_wifi_scan():
    """Sucht verfügbare WLAN-Netze in Reichweite des Raspberry Pi."""
    res = wm.scan_wifi_networks()
    return jsonify({
        "status": "ok" if res["ok"] else "error",
        "networks": res["networks"],
        "message": res["error"] or ""
    })


@app.route('/api/wifi/save_home', methods=['POST'])
def api_wifi_save_home():
    """Speichert SSID und Passwort des Heim-WLANs lokal in 'wifi_config.json'."""
    err = require_control()
    if err:
        return err

    data = request.json or {}
    ssid = data.get("ssid", "")
    password = data.get("password", "")

    res = wm.save_home_wifi_config(ssid, password)
    if not res["ok"]:
        return jsonify({"status": "error", "message": res["message"]}), 400

    return jsonify({
        "status": "ok",
        "message": res["message"],
        "msg_key": "srv.wifi_saved",
        "msg_vars": {"ssid": res["ssid"]},
        "wifi": wm.get_wifi_status(check_online=False)
    })


@app.route('/api/wifi/switch', methods=['POST'])
def api_wifi_switch():
    """
    Schaltet den Raspberry Pi gezielt zwischen 'wap' (PlanaCord-WAP) und
    'home' (gespeichertes Heim-WLAN) um.

    WICHTIG: Der eigentliche Wechsel startet im Hintergrund mit 1,5 Sekunden Verzögerung,
    damit der Browser vorher noch sauber die Antwort und Verbindungs-Hinweise erhält,
    bevor wlan0 getrennt wird!
    """
    global wifi_switching

    err = _check_wifi_switch_allowed()
    if err:
        return err

    data = request.json or {}
    target = str(data.get("target", "")).strip().lower()
    if target not in ("wap", "home"):
        return jsonify({"status": "error", "message": "Ungültiges Ziel (erwartet 'wap' oder 'home')."}), 400

    home_cfg = wm.load_home_wifi_config()
    if target == "home" and (not home_cfg.get("ssid") or not home_cfg.get("psk_hex")):
        return jsonify({
            "status": "error",
            "message": "Noch kein Heim-WLAN gespeichert! Bitte erst SSID und Passwort eintragen.",
            "msg_key": "srv.wifi_missing_home"
        }), 400

    with wifi_switch_lock:
        wifi_switching = True

    def _worker():
        global wifi_switching
        try:
            time.sleep(1.5)  # Zeitpuffer, damit die JSON-Antwort sicher am Browser ankommt
            if target == "wap":
                wm.switch_to_wap()
            else:
                wm.switch_to_home_wifi()
        finally:
            with wifi_switch_lock:
                wifi_switching = False

    threading.Thread(target=_worker, daemon=True).start()

    if target == "wap":
        return jsonify({
            "status": "ok",
            "target": "wap",
            "message": f"Schalte auf PlanaCord-WAP '{config.WAP_SSID}' um -> http://{config.WAP_IP}:5000",
            "msg_key": "srv.wifi_switching_wap",
            "msg_vars": {"ssid": config.WAP_SSID, "ip": config.WAP_IP}
        })

    return jsonify({
        "status": "ok",
        "target": "home",
        "message": f"Verbinde mit Heim-WLAN '{home_cfg['ssid']}' (bei Fehler automatischer Rückfall auf PlanaCord-WAP)...",
        "msg_key": "srv.wifi_switching_home",
        "msg_vars": {"ssid": home_cfg["ssid"], "wap": config.WAP_SSID}
    })

@app.route('/api/wifi/delete_home', methods=['POST'])
def api_wifi_delete_home():
    """
    Löscht die gespeicherten Heim-WLAN-Daten ('wifi_config.json' + Profil 'PlanaCord-Home').
    Falls der Raspberry Pi gerade über 'PlanaCord-Home' verbunden ist, schaltet er
    mit 1,5 s Verzögerung automatisch zurück aufs PlanaCord-WAP.
    """
    err = _check_wifi_switch_allowed()
    if err:
        return err

    st = wm.get_wifi_status(check_online=False)
    on_home_profile = (st.get("active_profile") == wm.HOME_PROFILE)

    if on_home_profile:
        def _worker():
            time.sleep(1.5)
            wm.delete_home_wifi(switch_back_if_active=True)

        threading.Thread(target=_worker, daemon=True).start()
        return jsonify({
            "status": "ok",
            "switching_to_wap": True,
            "message": f"Heim-WLAN wird gelöscht und PlanaCord-WAP '{config.WAP_SSID}' aktiviert...",
            "msg_key": "srv.wifi_deleted_switching",
            "msg_vars": {"wap": config.WAP_SSID, "ip": config.WAP_IP}
        })

    res = wm.delete_home_wifi(switch_back_if_active=False)
    if not res["ok"]:
        return jsonify({"status": "error", "message": res["message"]}), 500

    return jsonify({
        "status": "ok",
        "switching_to_wap": False,
        "message": res["message"],
        "msg_key": "srv.wifi_deleted",
        "wifi": wm.get_wifi_status(check_online=False)
    })


@app.route('/api/system/factory_reset', methods=['POST'])
def api_system_factory_reset():
    """
    KOMPLETTER WERKS-RESET (nur im Stillstand + nur mit gültigem Hardware-Passwort!):
    Löscht alle persönlichen Parameter, Passwörter, Arbeitsplätze, G-Code-Dateien,
    Update-Status und Heim-WLAN-Daten und startet den Raspberry Pi im PlanaCord-WAP neu.
    """
    err = _check_wifi_switch_allowed()
    if err:
        return err

    data = request.json or {}
    password = data.get("password", "")
    if not sm.verify_password(password):
        return jsonify({
            "status": "error",
            "message": "Falsches Hardware-Passwort! Werks-Reset abgebrochen.",
            "msg_key": "srv.hw_wrong_pw"
        }), 403

    def _worker():
        time.sleep(1.5)  # Zeitpuffer, damit die Bestätigung sicher am Browser ankommt
        fr.perform_full_factory_reset(prepare_wap=True, reboot=True)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({
        "status": "ok",
        "message": (
            f"Kompletter Werks-Reset läuft! Der Raspberry Pi startet neu und öffnet danach "
            f"'{config.WAP_SSID}' (http://{config.WAP_IP}:5000). Standard-Hardware-Passwort: {config.DEFAULT_HARDWARE_PASSWORD}"
        ),
        "msg_key": "srv.factory_reset_started",
        "msg_vars": {
            "wap": config.WAP_SSID,
            "ip": config.WAP_IP,
            "pw": config.DEFAULT_HARDWARE_PASSWORD
        }
    })

if __name__ == '__main__':
    init_serial()
    app.run(host='0.0.0.0', port=5000, debug=False)