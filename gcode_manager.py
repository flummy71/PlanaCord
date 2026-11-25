import os
import re
import math
import config

# Absoluter Pfad zum lokalen G_Code-Ordner (wird automatisch angelegt)
LOCAL_GCODE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), config.GCODE_DIR)

# Erlaubte Buchstaben (Wort-Adressen) in Standard-G-Code-Zeilen
VALID_GCODE_LETTERS = set("GMXYZIJKRFSPTNHLD")

# Regulärer Ausdruck, um Befehle wie "G01", "X12.5", "Y-4.2" sauber aus einer Zeile zu zerlegen
TOKEN_PATTERN = re.compile(r'([A-Za-z])\s*([+-]?(?:\d+\.?\d*|\.\d+))?')


def ensure_gcode_dir():
    """Erstellt den lokalen G_Code-Ordner, falls er noch nicht existiert."""
    os.makedirs(LOCAL_GCODE_PATH, exist_ok=True)
    return LOCAL_GCODE_PATH


def is_allowed_gcode_file(filename):
    """Prüft, ob die Dateiendung zu den unterstützten G-Code-Formaten gehört."""
    if not filename or filename.startswith("."):
        return False
    lower = filename.lower()
    return any(lower.endswith(ext) for ext in config.ALLOWED_GCODE_EXTENSIONS)


def resolve_safe_path(source, rel_or_abs_path):
    """
    Sicherheitsprüfung für Dateipfade: Stellt sicher, dass nur Dateien aus dem
    G_Code-Ordner oder von eingehängten USB-Sticks (/media, /mnt) gelesen werden.
    """
    ensure_gcode_dir()

    if source == "local":
        base = os.path.realpath(LOCAL_GCODE_PATH)
        target = os.path.realpath(os.path.join(base, os.path.basename(rel_or_abs_path)))
        if target.startswith(base + os.sep) and os.path.isfile(target):
            return target
        raise ValueError("Lokale Datei nicht gefunden oder unzulässiger Pfad.")

    elif source == "usb":
        target = os.path.realpath(rel_or_abs_path)
        allowed_bases = [os.path.realpath(p) for p in config.USB_SEARCH_PATHS if os.path.exists(p)]
        if any(target.startswith(b + os.sep) for b in allowed_bases) and os.path.isfile(target):
            return target
        raise ValueError("USB-Datei nicht mehr verfügbar (Stick abgezogen?) oder unzulässiger Pfad.")

    raise ValueError("Unbekannte Dateiquelle (erwartet 'local' oder 'usb').")


def list_local_files():
    """Listet alle unterstützten G-Code-Dateien im lokalen Ordner 'G_Code' auf."""
    ensure_gcode_dir()
    files = []
    for entry in sorted(os.listdir(LOCAL_GCODE_PATH)):
        full_path = os.path.join(LOCAL_GCODE_PATH, entry)
        if os.path.isfile(full_path) and is_allowed_gcode_file(entry):
            size_kb = round(os.path.getsize(full_path) / 1024.0, 1)
            files.append({
                "name": entry,
                "path": entry,
                "source": "local",
                "size_kb": size_kb
            })
    return files


def list_usb_files():
    """
    Durchsucht angeschlossene USB-Sticks unter /media und /mnt direkt nach G-Code-Dateien,
    ohne sie auf den Raspberry Pi zu kopieren.
    """
    usb_files = []
    for base_path in config.USB_SEARCH_PATHS:
        if not os.path.isdir(base_path):
            continue
        for root, dirs, filenames in os.walk(base_path):
            # Versteckte System-Ordner (z.B. .Trash, System Volume Information) überspringen
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "System Volume Information"]
            for fname in sorted(filenames):
                if is_allowed_gcode_file(fname):
                    full_path = os.path.join(root, fname)
                    try:
                        size_kb = round(os.path.getsize(full_path) / 1024.0, 1)
                        # Kurzen, lesbaren Anzeige-Pfad bilden (z.B. "USB_STICK/stern.nc")
                        rel_display = os.path.relpath(full_path, base_path)
                        usb_files.append({
                            "name": rel_display,
                            "path": full_path,
                            "source": "usb",
                            "size_kb": size_kb
                        })
                    except OSError:
                        continue
    return usb_files


def _strip_comments(line, line_num, errors):
    """
    Entfernt G-Code-Kommentare (alles hinter ';' und alles in runden Klammern '(...)').
    Meldet einen Formatfehler, falls eine Klammer nicht wieder geschlossen wurde.
    """
    # 1. Alles ab Semikolon ';' abschneiden
    if ";" in line:
        line = line.split(";", 1)[0]

    # 2. Klammer-Kommentare '(...)' prüfen und entfernen
    result = []
    depth = 0
    for ch in line:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                errors.append(f"Zeile {line_num}: Schließende Klammer ')' ohne öffnende '('.")
                return ""
            depth -= 1
        elif depth == 0:
            result.append(ch)

    if depth != 0:
        errors.append(f"Zeile {line_num}: Kommentar-Klammer '(' wurde nicht geschlossen.")
        return ""

    return "".join(result).strip()


def validate_gcode_file(filepath, origin_x=None, origin_y=None):
    """
    Prüft eine G-Code-Datei vor der Ausführung gründlich auf Formatfehler,
    berechnet die Außenmaße und testet, ob das Werkstück ab (origin_x, origin_y)
    komplett in die sicheren Maschinengrenzen (MIN_X..MAX_X, MIN_Y..MAX_Y) passt.
    """
    if origin_x is None:
        origin_x = config.START_X
    if origin_y is None:
        origin_y = config.START_Y

    errors = []
    warnings = []

    # 1. Prüfen, ob die Datei überhaupt lesbarer Text ist (Schutz vor Binärdateien)
    try:
        with open(filepath, "rb") as raw_f:
            sample = raw_f.read(4096)
            if b"\x00" in sample:
                return {
                    "valid": False,
                    "errors": ["Die Datei enthält Binärdaten und ist kein gültiger Text-G-Code."],
                    "warnings": [],
                    "stats": None
                }
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception as e:
        return {
            "valid": False,
            "errors": [f"Datei konnte nicht gelesen werden: {e}"],
            "warnings": [],
            "stats": None
        }

    # Zustands-Variablen (G-Code ist "modal", d.h. G1/G90/G21 gelten bis zum nächsten Wechsel)
    unit_scale = 1.0          # 1.0 = Millimeter (G21), 25.4 = Zoll (G20)
    absolute_mode = True      # True = Absolut (G90), False = Relativ (G91)
    motion_mode = None        # Aktiver Fahrmodus: 0 (G0), 1 (G1), 2 (G2), 3 (G3)

    cur_x, cur_y = 0.0, 0.0
    min_x, max_x = 0.0, 0.0
    min_y, max_y = 0.0, 0.0
    has_xy_move = False
    has_z_commands = False
    has_inch_mode = False
    has_arcs = False

    move_count = 0
    total_distance_mm = 0.0

    for line_num, raw_line in enumerate(lines, start=1):
        # Programm-Start/-Ende-Zeichen '%' (bei manchen CAM-Tools üblich) überspringen
        stripped = raw_line.strip()
        if not stripped or stripped == "%":
            continue

        clean = _strip_comments(stripped, line_num, errors)
        if not clean:
            continue

        # Alle Buchstaben-Zahlen-Paare in der Zeile extrahieren
        words = []
        pos = 0
        for match in TOKEN_PATTERN.finditer(clean):
            # Prüfen, ob zwischen den Befehlen unzulässiger Text/Müll steht
            gap = clean[pos:match.start()].strip()
            if gap:
                errors.append(f"Zeile {line_num}: Unerwartete Zeichen '{gap}' in '{stripped[:40]}'")
                break
            pos = match.end()

            letter = match.group(1).upper()
            val_str = match.group(2)

            if letter not in VALID_GCODE_LETTERS:
                errors.append(f"Zeile {line_num}: Unbekannter Befehl '{letter}' in '{stripped[:40]}'")
                continue

            if val_str is None:
                errors.append(f"Zeile {line_num}: Fehlender Zahlenwert hinter '{letter}'.")
                continue

            try:
                val = float(val_str)
            except ValueError:
                errors.append(f"Zeile {line_num}: Ungültige Zahl '{val_str}' bei '{letter}'.")
                continue

            words.append((letter, val))

        # Rest am Zeilenende auf unerwartete Zeichen prüfen
        tail = clean[pos:].strip()
        if tail:
            errors.append(f"Zeile {line_num}: Ungültige Syntax am Zeilenende '{tail}'.")

        # Zu viele Fehler -> frühzeitig abbrechen, damit die Meldung lesbar bleibt
        if len(errors) >= 15:
            errors.append("... Prüfung nach 15 Fehlern abgebrochen (Datei vermutlich kein gültiger G-Code).")
            break

        # Befehle dieser Zeile auswerten
        params = {}
        for letter, val in words:
            if letter == "G":
                g_code = round(val)
                if g_code in (0, 1, 2, 3):
                    motion_mode = g_code
                elif g_code == 20:
                    unit_scale = 25.4
                    has_inch_mode = True
                elif g_code == 21:
                    unit_scale = 1.0
                elif g_code == 90:
                    absolute_mode = True
                elif g_code == 91:
                    absolute_mode = False
            elif letter in ("X", "Y", "Z", "I", "J", "R", "F"):
                params[letter] = val

        if "Z" in params:
            has_z_commands = True

        # Falls die Zeile X oder Y bewegt:
        if "X" in params or "Y" in params:
            if motion_mode is None:
                errors.append(f"Zeile {line_num}: X/Y-Koordinate angegeben, bevor ein Fahrmodus (G0/G1) gesetzt wurde.")
                continue

            if motion_mode in (2, 3):
                has_arcs = True
                if "I" not in params and "J" not in params and "R" not in params:
                    errors.append(f"Zeile {line_num}: Kreisbogen (G{motion_mode}) ohne I/J oder R Parameter.")
                    continue

            next_x = cur_x
            next_y = cur_y
            if "X" in params:
                val_mm = params["X"] * unit_scale
                next_x = val_mm if absolute_mode else cur_x + val_mm
            if "Y" in params:
                val_mm = params["Y"] * unit_scale
                next_y = val_mm if absolute_mode else cur_y + val_mm

            dist = math.hypot(next_x - cur_x, next_y - cur_y)
            total_distance_mm += dist
            cur_x, cur_y = next_x, next_y
            move_count += 1

            if not has_xy_move:
                min_x, max_x = cur_x, cur_x
                min_y, max_y = cur_y, cur_y
                has_xy_move = True
            else:
                min_x = min(min_x, cur_x)
                max_x = max(max_x, cur_x)
                min_y = min(min_y, cur_y)
                max_y = max(max_y, cur_y)

    if not errors and move_count == 0:
        errors.append("Die Datei enthält keine gültigen X/Y-Fahrbefehle (G0/G1/G2/G3).")

    # Hinweise / Warnungen zusammenstellen
    if has_inch_mode:
        warnings.append("Zoll-Format (G20) erkannt: Maße wurden automatisch in Millimeter (× 25,4) umgerechnet.")
    if has_z_commands:
        warnings.append("Datei enthält Z-Achsen-Befehle (werden aktuell übersprungen, bis die Z-Achse verbaut ist).")
    if has_arcs:
        warnings.append("Datei enthält Kreisbögen (G2/G3): Werden beim Abfahren automatisch in feine Segmente zerlegt.")

    # Sicherheits-Check: Passt das Werkstück ab aktueller Position in den Arbeitsbereich?
    fits_in_limits = False
    stats = None
    if has_xy_move:
        width_mm = round(max_x - min_x, 1)
        height_mm = round(max_y - min_y, 1)

        # Tatsächliche Maschinen-Koordinaten, wenn G-Code (0,0) am aktuellen Standort liegt:
        mach_min_x = round(origin_x + min_x, 1)
        mach_max_x = round(origin_x + max_x, 1)
        mach_min_y = round(origin_y + min_y, 1)
        mach_max_y = round(origin_y + max_y, 1)

        fits_in_limits = (
            mach_min_x >= config.MIN_X and mach_max_x <= config.MAX_X and
            mach_min_y >= config.MIN_Y and mach_max_y <= config.MAX_Y
        )

        if not fits_in_limits:
            warnings.append(
                f"ACHTUNG Arbeitsbereich: Ab aktuellem Standort ({origin_x:.0f}/{origin_y:.0f}) "
                f"reicht der Job von X={mach_min_x}..{mach_max_x} und Y={mach_min_y}..{mach_max_y} mm. "
                f"Erlaubt ist X={config.MIN_X:.0f}..{config.MAX_X:.0f}, Y={config.MIN_Y:.0f}..{config.MAX_Y:.0f} mm! "
                f"Bitte Plattform erst passend positionieren."
            )

        stats = {
            "total_lines": len(lines),
            "move_count": move_count,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "total_distance_mm": round(total_distance_mm, 1),
            "fits_in_limits": fits_in_limits,
            "bounds_machine": {
                "min_x": mach_min_x, "max_x": mach_max_x,
                "min_y": mach_min_y, "max_y": mach_max_y
            }
        }

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": stats
    }

def _interpolate_arc(x0, y0, x1, y1, motion_mode, params, unit_scale):
    """
    Zerlegt einen G-Code-Kreisbogen (G2 = Uhrzeigersinn, G3 = Gegenuhrzeigersinn)
    in viele kleine gerade Zwischenpunkte, damit der Seilroboter saubere Kurven fährt.
    Unterstützt sowohl Mittelpunkt-Angaben (I/J) als auch Radius-Angaben (R).
    """
    if "I" in params or "J" in params:
        cx = x0 + params.get("I", 0.0) * unit_scale
        cy = y0 + params.get("J", 0.0) * unit_scale
        radius = math.hypot(x0 - cx, y0 - cy)
    elif "R" in params:
        r_val = params["R"] * unit_scale
        dx, dy = x1 - x0, y1 - y0
        dist = math.hypot(dx, dy)
        if dist == 0 or dist > 2.0 * abs(r_val) + 1e-4:
            raise ValueError("Ungültiger Kreisbogen-Radius (R zu klein für den Abstand).")
        h = math.sqrt(max(0.0, r_val**2 - (dist / 2.0)**2))
        mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        ux, uy = -dy / dist, dx / dist
        # Richtung des Mittelpunkts je nach G2/G3 und Vorzeichen von R bestimmen
        sign = 1.0 if ((motion_mode == 3 and r_val > 0) or (motion_mode == 2 and r_val < 0)) else -1.0
        cx = mx + sign * h * ux
        cy = my + sign * h * uy
        radius = abs(r_val)
    else:
        raise ValueError("Kreisbogen ohne I/J oder R Parameter.")

    if radius <= 1e-6:
        return [(x1, y1)]

    start_angle = math.atan2(y0 - cy, x0 - cx)
    end_angle = math.atan2(y1 - cy, x1 - cx)
    delta = end_angle - start_angle

    # G2 = Uhrzeigersinn (Winkel nimmt ab), G3 = Gegenuhrzeigersinn (Winkel nimmt zu)
    if motion_mode == 2 and delta >= 0:
        delta -= 2.0 * math.pi
    elif motion_mode == 3 and delta <= 0:
        delta += 2.0 * math.pi

    arc_length = abs(delta) * radius
    step_mm = max(2.0, config.INTERPOLATION_STEP_MM)
    num_steps = max(1, math.ceil(arc_length / step_mm))

    points = []
    for k in range(1, num_steps + 1):
        if k == num_steps:
            points.append((x1, y1))  # Endpunkt exakt treffen (kein Rundungsfehler)
        else:
            angle = start_angle + delta * (k / num_steps)
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def parse_gcode_to_moves(filepath, origin_x, origin_y):
    """
    Wandelt eine geprüfte G-Code-Datei in eine fertige Liste von Maschinen-Zielpunkten um.
    Der aktuelle Standort (origin_x, origin_y) dient dabei als Werkstück-Nullpunkt (0, 0).
    """
    report = validate_gcode_file(filepath, origin_x, origin_y)
    if not report["valid"]:
        raise ValueError("Formatfehler im G-Code: " + "; ".join(report["errors"][:3]))

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    unit_scale = 1.0      # 1.0 = mm (G21), 25.4 = Zoll (G20)
    absolute_mode = True  # True = G90, False = G91
    motion_mode = None    # 0, 1, 2 oder 3
    cur_x, cur_y = 0.0, 0.0
    moves = []

    for line_num, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped == "%":
            continue

        dummy_errors = []
        clean = _strip_comments(stripped, line_num, dummy_errors)
        if not clean:
            continue

        params = {}
        for match in TOKEN_PATTERN.finditer(clean):
            letter = match.group(1).upper()
            val_str = match.group(2)
            if val_str is None:
                continue
            val = float(val_str)

            if letter == "G":
                g_code = round(val)
                if g_code in (0, 1, 2, 3):
                    motion_mode = g_code
                elif g_code == 20:
                    unit_scale = 25.4
                elif g_code == 21:
                    unit_scale = 1.0
                elif g_code == 90:
                    absolute_mode = True
                elif g_code == 91:
                    absolute_mode = False
            elif letter in ("X", "Y", "I", "J", "R"):
                params[letter] = val

        if ("X" in params or "Y" in params) and motion_mode is not None:
            next_x = cur_x
            next_y = cur_y
            if "X" in params:
                val_mm = params["X"] * unit_scale
                next_x = val_mm if absolute_mode else cur_x + val_mm
            if "Y" in params:
                val_mm = params["Y"] * unit_scale
                next_y = val_mm if absolute_mode else cur_y + val_mm

            # Bei G2/G3 Kreisbogen in kleine Punkte zerlegen, sonst direktes Ziel
            if motion_mode in (2, 3):
                waypoints = _interpolate_arc(cur_x, cur_y, next_x, next_y, motion_mode, params, unit_scale)
            else:
                waypoints = [(next_x, next_y)]

            for wx, wy in waypoints:
                mach_x = round(origin_x + wx, 2)
                mach_y = round(origin_y + wy, 2)
                # Doppelte Sicherheitsprüfung für jeden einzelnen Punkt (auch bei Bögen!)
                if not (config.MIN_X <= mach_x <= config.MAX_X and config.MIN_Y <= mach_y <= config.MAX_Y):
                    raise ValueError(
                        f"Zeile {line_num}: Punkt X={mach_x}, Y={mach_y} mm liegt außerhalb des sicheren Arbeitsbereichs!"
                    )
                moves.append({"x": mach_x, "y": mach_y, "line": line_num})

            cur_x, cur_y = next_x, next_y

    if not moves:
        raise ValueError("Keine ausführbaren Fahrbefehle in der Datei gefunden.")
    return moves

# =====================================================================
# SELBSTTEST (starten mit: python3 gcode_manager.py)
# =====================================================================
if __name__ == "__main__":
    ensure_gcode_dir()
    test_ok = os.path.join(LOCAL_GCODE_PATH, "_selftest_quadrat.nc")
    test_err = os.path.join(LOCAL_GCODE_PATH, "_selftest_fehler.gcode")

    # 1. Gültiges 100x100 mm Quadrat schreiben und prüfen
    with open(test_ok, "w", encoding="utf-8") as f:
        f.write("; Test-Quadrat 100x100 mm\nG21\nG90\nG0 X0 Y0\nG1 X100 Y0 F1200\nG1 X100 Y100\nG1 X0 Y100\nG1 X0 Y0\n")

    print("--- TEST 1: Gültiger G-Code ---")
    res1 = validate_gcode_file(test_ok)
    print("Gültig:", res1["valid"], "| Maße:", res1["stats"]["width_mm"], "x", res1["stats"]["height_mm"], "mm")
    print("Passt ins Feld:", res1["stats"]["fits_in_limits"])

    # 2. Fehlerhafte Datei schreiben und prüfen
    with open(test_err, "w", encoding="utf-8") as f:
        f.write("G90\n(Offene Klammer ohne Ende\nG1 X Y100\nQ999\n")

    print("\n--- TEST 2: Fehlerhafter G-Code ---")
    res2 = validate_gcode_file(test_err)
    print("Gültig:", res2["valid"])
    for err in res2["errors"]:
        print("  Fehler erkannt ->", err)

    # Testdateien wieder aufräumen
    os.remove(test_ok)
    os.remove(test_err)