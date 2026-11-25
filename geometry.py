import math
import json
import os
import config

# Datei, in der gespeicherte Arbeitsplätze (Ankerpunkt-Profile) abgelegt werden
WORKSPACES_FILE = os.path.join(os.path.dirname(__file__), "workspaces.json")


def _check_triangle(a, b, c, name):
    """
    Prüft die Dreiecksungleichung: Die Summe zweier Seiten muss immer 
    größer sein als die dritte Seite, sonst existiert das Dreieck nicht.
    """
    if a <= 0 or b <= 0 or c <= 0:
        raise ValueError(f"{name}: Alle Maße müssen größer als 0 mm sein.")
    if (a + b <= c) or (a + c <= b) or (b + c <= a):
        raise ValueError(
            f"{name}: Die gemessenen Längen ({a}, {b}, {c} mm) passen geometrisch "
            f"nicht zusammen! Bitte Diagonale und Seitenlängen prüfen."
        )


def calculate_anchors_from_measurements(side_bottom, side_right, side_top, side_left, diag_1_3):
    """
    Berechnet aus den 4 Außenabständen und der Diagonale (Vorne Links -> Hinten Rechts)
    die exakten (X, Y)-Koordinaten aller 4 Ankerpunkte, das Zentrum und die sicheren Grenzen.
    
    Reihenfolge der Ankerpunkte (wie in config.py):
      Anker 1: Vorne Links  -> (0, 0)
      Anker 4: Vorne Rechts -> (side_bottom, 0)
      Anker 3: Hinten Rechts
      Anker 2: Hinten Links
    """
    # 1. Plausibilitätsprüfung beider Dreiecke (schützt vor Mess- und Tippfehlern)
    _check_triangle(side_bottom, side_right, diag_1_3, "Unteres Dreieck (Vorne/Rechts/Diagonale)")
    _check_triangle(diag_1_3, side_left, side_top, "Oberes Dreieck (Links/Hinten/Diagonale)")

    # 2. Anker 1 (Vorne Links) und Anker 4 (Vorne Rechts) festlegen
    a1 = (0.0, 0.0)
    a4 = (float(side_bottom), 0.0)

    # 3. Anker 3 (Hinten Rechts) über das untere Dreieck (A1 - A4 - A3) berechnen
    # Kosinussatz: x3 = (a^2 + c^2 - b^2) / (2 * a)
    x3 = (side_bottom**2 + diag_1_3**2 - side_right**2) / (2.0 * side_bottom)
    y3_sq = diag_1_3**2 - x3**2
    if y3_sq <= 0:
        raise ValueError("Anker 3 liegt auf einer Linie mit Anker 1 und 4 (Fläche ist flach).")
    y3 = math.sqrt(y3_sq)
    a3 = (round(x3, 2), round(y3, 2))

    # 4. Anker 2 (Hinten Links) über das obere Dreieck (A1 - A3 - A2) berechnen
    # Winkel der Diagonale A1->A3 zur X-Achse:
    angle_diag = math.atan2(y3, x3)

    # Innenwinkel bei A1 zwischen Diagonale und linker Seite (Kosinussatz):
    cos_beta = (diag_1_3**2 + side_left**2 - side_top**2) / (2.0 * diag_1_3 * side_left)
    # Schutz gegen winzige Rundungsfehler (z.B. 1.0000000002 bei acos):
    cos_beta = max(-1.0, min(1.0, cos_beta))
    beta = math.acos(cos_beta)

    # Da Anker 2 oberhalb/links der Diagonale liegt, addieren wir den Winkel:
    angle_left = angle_diag + beta
    x2 = side_left * math.cos(angle_left)
    y2 = side_left * math.sin(angle_left)
    a2 = (round(x2, 2), round(y2, 2))

    # 5. Geometrisches Zentrum (Schwerpunkt der 4 Ankerpunkte) als Home-Position berechnen
    start_x = round((a1[0] + a2[0] + a3[0] + a4[0]) / 4.0, 2)
    start_y = round((a1[1] + a2[1] + a3[1] + a4[1]) / 4.0, 2)

    # 6. Sicheres Arbeits-Rechteck innerhalb des (ggf. schiefen) Vierecks berechnen
    # Wir nehmen jeweils die nach innen versetzte Kante + halbe Schlittengröße + Sicherheitsrand:
    margin_x = (config.SLED_WIDTH_X / 2.0) + config.SAFE_BORDER_MM
    margin_y = (config.SLED_LENGTH_Y / 2.0) + config.SAFE_BORDER_MM

    min_x = round(max(a1[0], a2[0]) + margin_x, 1)
    max_x = round(min(a3[0], a4[0]) - margin_x, 1)
    min_y = round(max(a1[1], a4[1]) + margin_y, 1)
    max_y = round(min(a2[1], a3[1]) - margin_y, 1)

    if min_x >= max_x or min_y >= max_y:
        raise ValueError(
            "Die vermessene Fläche ist für den Schlitten und den Sicherheitsabstand "
            f"(SAFE_BORDER_MM={config.SAFE_BORDER_MM} mm) zu klein!"
        )

    return {
        "anchors": {1: a1, 2: a2, 3: a3, 4: a4},
        "start_x": start_x,
        "start_y": start_y,
        "min_x": min_x,
        "max_x": max_x,
        "min_y": min_y,
        "max_y": max_y,
        "measurements": {
            "side_bottom": float(side_bottom),
            "side_right": float(side_right),
            "side_top": float(side_top),
            "side_left": float(side_left),
            "diag_1_3": float(diag_1_3),
        }
    }


def apply_geometry_to_config(geo):
    """
    Überträgt eine berechnete Geometrie sofort live in das config-Modul,
    sodass alle Fahrbefehle (move_to_xy, comfort_belts) mit den neuen Ankerpunkten arbeiten.
    """
    config.ANCHOR_FRONT_LEFT  = geo["anchors"][1]
    config.ANCHOR_BACK_LEFT   = geo["anchors"][2]
    config.ANCHOR_BACK_RIGHT  = geo["anchors"][3]
    config.ANCHOR_FRONT_RIGHT = geo["anchors"][4]

    config.MOTOR_ANCHORS = {
        1: config.ANCHOR_FRONT_LEFT,
        2: config.ANCHOR_BACK_LEFT,
        3: config.ANCHOR_BACK_RIGHT,
        4: config.ANCHOR_FRONT_RIGHT,
    }

    config.START_X = geo["start_x"]
    config.START_Y = geo["start_y"]
    config.MIN_X   = geo["min_x"]
    config.MAX_X   = geo["max_x"]
    config.MIN_Y   = geo["min_y"]
    config.MAX_Y   = geo["max_y"]


def load_workspaces():
    """Lädt alle gespeicherten Arbeitsplätze aus der workspaces.json."""
    if not os.path.exists(WORKSPACES_FILE):
        # Beim allerersten Start legen wir das Standard-Rechteck aus config.py als Beispiel an
        diag_default = round(math.hypot(config.FRAME_WIDTH_X, config.FRAME_LENGTH_Y), 1)
        return {
            "Standard (config.py)": {
                "side_bottom": config.FRAME_WIDTH_X,
                "side_right": config.FRAME_LENGTH_Y,
                "side_top": config.FRAME_WIDTH_X,
                "side_left": config.FRAME_LENGTH_Y,
                "diag_1_3": diag_default
            }
        }
    with open(WORKSPACES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_workspace(name, measurements):
    """Speichert einen benannten Arbeitsplatz dauerhaft in der workspaces.json."""
    workspaces = load_workspaces()
    workspaces[name.strip()] = measurements
    with open(WORKSPACES_FILE, "w", encoding="utf-8") as f:
        json.dump(workspaces, f, indent=2, ensure_ascii=False)
    return workspaces


# =====================================================================
# SELBSTTEST (wird nur ausgeführt, wenn du 'python3 geometry.py' startest)
# =====================================================================
if __name__ == "__main__":
    print("--- TEST 1: Perfektes Rechteck (2000 x 1500 mm, Diagonale 2500 mm) ---")
    g1 = calculate_anchors_from_measurements(2000, 1500, 2000, 1500, 2500)
    print("Ankerpunkte:", g1["anchors"])
    print(f"Zentrum    : X={g1['start_x']}, Y={g1['start_y']}")
    print(f"Arbeitsfeld: X={g1['min_x']}..{g1['max_x']} | Y={g1['min_y']}..{g1['max_y']}\n")

    print("--- TEST 2: Schiefes Viereck (z.B. leicht verzogener Tisch) ---")
    g2 = calculate_anchors_from_measurements(2000, 1520, 1950, 1480, 2550)
    print("Ankerpunkte:", g2["anchors"])
    print(f"Zentrum    : X={g2['start_x']}, Y={g2['start_y']}")
    print(f"Arbeitsfeld: X={g2['min_x']}..{g2['max_x']} | Y={g2['min_y']}..{g2['max_y']}\n")

    print("--- TEST 3: Absichtlicher Messfehler (unmögliche Diagonale 5000 mm) ---")
    try:
        calculate_anchors_from_measurements(2000, 1500, 2000, 1500, 5000)
    except ValueError as err:
        print("Erwarteter Fehler sauber abgefangen ->", err)