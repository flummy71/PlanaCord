import serial
import time
import math
import config # Hier laden wir unsere eigene Datei config.py!

# NEU: Globaler Schalter für Sofort-Stopp (wird True, sobald der Nutzer den Button loslässt)
abort_movement = False

def mm_to_steps(mm):
    """
    Rechnet eine gewünschte Seillänge von Millimetern in Motorschritte um.
    round() rundet das Ergebnis auf eine ganze Zahl, da der Motor keine 
    halben Schritte machen kann.
    """
    return round(mm * config.STEPS_PER_MM)

def send_steps_synced(ser, s1, s2, s3, s4, verbose=False):
    """
    Schickt fertige Motorschritte an den Arduino und wartet auf 'DONE'.
    Wenn verbose=True ist, wird jeder einzelne Befehl im Terminal angezeigt.
    """
    if s1 == 0 and s2 == 0 and s3 == 0 and s4 == 0:
        return

    default_delay = round(1000000.0 / config.MAX_SPEED_STEPS_PER_SEC)
    command = f"M:{s1},{s2},{s3},{s4},{default_delay}\n"
    if verbose:
        print(f"Sende an Arduino : {command.strip()}")
    
    ser.reset_input_buffer()
    ser.write(command.encode('utf-8'))
    ser.write(b"G\n") # NEU: Startsignal hinterherschicken

    while True:
        if ser.in_waiting > 0:
            response = ser.readline().decode('utf-8', errors='ignore').strip()
            if verbose:
                print(f"Arduino meldet   : {response}")
            
            if response == "DONE":
                break
            elif response.startswith("Fehler") or response.startswith("Unbekannter"):
                print(f"Arduino Fehler   : {response}")
                break

def move_belts_mm_synced(ser, mm1, mm2, mm3, mm4):
    """
    Rechnet Millimeter in Schritte um UND berechnet für jeden Motor die 
    passende Geschwindigkeit, damit alle 4 Motoren exakt gleichzeitig ankommen.
    """
    # 1. Schritte für jeden Motor berechnen
    # NEU: Wir multiplizieren direkt mit dem Richtungs-Schalter (1 oder -1) aus der config.py
    s1 = mm_to_steps(mm1) * config.DIR_M1
    s2 = mm_to_steps(mm2) * config.DIR_M2
    s3 = mm_to_steps(mm3) * config.DIR_M3
    s4 = mm_to_steps(mm4) * config.DIR_M4

    print(f"Fahre Riemen (mm): M1={mm1}, M2={mm2}, M3={mm3}, M4={mm4}")
            
    send_steps_synced(ser, s1, s2, s3, s4, verbose=True)
    print("-> Alle Motoren gleichzeitig am Ziel!\n")

def move_all_belts_buffered(ser, mm1, mm2, mm3, mm4):
    """
    Fährt alle 4 Riemen gleichzeitig um die angegebenen Millimeter (mm1..mm4)
    in feinen 2-mm-Segmenten über den Puffer. 
    Vorteil: Kann jederzeit durch Loslassen des Buttons (abort_movement = True) 
    in derselben Millisekunde gestoppt werden!
    """
    max_mm = max(abs(mm1), abs(mm2), abs(mm3), abs(mm4))
    if max_mm == 0:
        return

    num_segments = max(1, math.ceil(max_mm / config.INTERPOLATION_STEP_MM))
    sent_s1, sent_s2, sent_s3, sent_s4 = 0, 0, 0, 0
    segments_to_send = []

    # Sanftes, konstantes Tempo zum Riemen-Ausfahren und Spannen
    delay_micros = round(1000000.0 / config.MAX_SPEED_STEPS_PER_SEC)

    for i in range(1, num_segments + 1):
        fraction = i / num_segments
        total_s1 = mm_to_steps(mm1 * fraction) * config.DIR_M1
        total_s2 = mm_to_steps(mm2 * fraction) * config.DIR_M2
        total_s3 = mm_to_steps(mm3 * fraction) * config.DIR_M3
        total_s4 = mm_to_steps(mm4 * fraction) * config.DIR_M4

        d1 = total_s1 - sent_s1
        d2 = total_s2 - sent_s2
        d3 = total_s3 - sent_s3
        d4 = total_s4 - sent_s4

        if d1 != 0 or d2 != 0 or d3 != 0 or d4 != 0:
            segments_to_send.append((d1, d2, d3, d4, delay_micros))

        sent_s1 += d1
        sent_s2 += d2
        sent_s3 += d3
        sent_s4 += d4

    stream_steps_buffered(ser, segments_to_send)
    
def calculate_belt_lengths(x, y):
    """
    Berechnet die freie Riemenlänge (in mm) für alle 4 Motoren, wenn die 
    Schlittenmitte (Fräser) an der Koordinate (x, y) steht.
    """
    # Halbe Schlittenmaße (vom Mittelpunkt bis zur jeweiligen Schlittenecke, z.B. 200 mm)
    half_w = config.SLED_WIDTH_X / 2.0
    half_l = config.SLED_LENGTH_Y / 2.0

    # 1. Positionen der 4 Schlittenecken (Umlenkrollen) auf der Arbeitsfläche:
    c1_x, c1_y = x - half_w, y - half_l  # Ecke 1: Vorne Links
    c2_x, c2_y = x - half_w, y + half_l  # Ecke 2: Hinten Links
    c3_x, c3_y = x + half_w, y + half_l  # Ecke 3: Hinten Rechts
    c4_x, c4_y = x + half_w, y - half_l  # Ecke 4: Vorne Rechts

    # NEU: Zugeordnete Ankerpunkte (X, Y) für jeden Motor aus der config.py holen
    a1_x, a1_y = config.MOTOR_ANCHORS[1]
    a2_x, a2_y = config.MOTOR_ANCHORS[2]
    a3_x, a3_y = config.MOTOR_ANCHORS[3]
    a4_x, a4_y = config.MOTOR_ANCHORS[4]

    # 2. Abstand von jeder Schlittenecke zum zugehörigen Rahmen-Ankerpunkt (Pythagoras: math.hypot):
    l1 = math.hypot(c1_x - a1_x, c1_y - a1_y)
    l2 = math.hypot(c2_x - a2_x, c2_y - a2_y)
    l3 = math.hypot(c3_x - a3_x, c3_y - a3_y)
    l4 = math.hypot(c4_x - a4_x, c4_y - a4_y)    

    return l1, l2, l3, l4

def stream_steps_buffered(ser, segments):
    """
    Echter Endlos-Stream: Füllt den Puffer kurz an, startet sofort mit 'G' und 
    schiebt auf langen Strecken nahtlos Segmente nach, ohne jemals anzuhalten!
    """
    global abort_movement
    abort_movement = False  # Vor jedem Start zurücksetzen

    total_segments = len(segments)
    if total_segments == 0:
        return

    ser.reset_input_buffer()

    # Wie viele Segmente laden wir vor dem Startschuss 'G' vorab ein? (Wert aus config.py)
    PRELOAD_COUNT = min(config.PRELOAD_SEGMENTS, total_segments)
    sent_index = 0
    completed_segments = 0

    # 1. Vorlauf-Segmente schnell in den Arduino laden (dauert nur wenige Millisekunden)
    while sent_index < PRELOAD_COUNT:
        s1, s2, s3, s4, delay_micros = segments[sent_index]
        command = f"M:{s1},{s2},{s3},{s4},{delay_micros}\n"
        ser.write(command.encode('utf-8'))
        sent_index += 1
        
        # Kurz auf das "OK" vom Arduino warten (mit 2 Sek. Timeout-Schutz!)
        wait_start = time.time()
        while True:
            if ser.in_waiting > 0:
                resp = ser.readline().decode('utf-8', errors='ignore').strip()
                if resp == "OK":
                    break
                else:
                    print(f"  [Debug Vorlauf] Arduino meldet: {resp}")
            elif time.time() - wait_start > 2.0:
                print("  [WARNUNG] Kein 'OK' vom Arduino beim Vorlauf erhalten!")
                break

    # 2. Sofortiger Startschuss! Die Motoren laufen jetzt los.
    print(f"  -> {PRELOAD_COUNT} Segmente geladen, sende Startschuss 'G'...")
    ser.write(b"G\n")

    # 3. Während die Motoren fahren, schieben wir den Rest nahtlos nach:
    last_activity = time.time()
    while completed_segments < total_segments:
        # NEU: Hat der Nutzer den Button losgelassen (oder Not-Stopp gedrückt)?
        if abort_movement:
            ser.write(b"S\n")  # Sofort-Stopp an den Arduino senden!
            print("  [SOFORT-STOPP] Bewegung durch Nutzer angehalten!")
            # Warten, bis der Arduino "STOPPED" bestätigt
            wait_stop = time.time()
            while time.time() - wait_stop < 1.0:
                if ser.in_waiting > 0:
                    if ser.readline().decode('utf-8', errors='ignore').strip() == "STOPPED":
                        break
            break

        if ser.in_waiting > 0:
            resp = ser.readline().decode('utf-8', errors='ignore').strip()
            last_activity = time.time()

            if resp == "D":
                # Ein Segment wurde abgefahren -> im Arduino-Puffer ist wieder ein Platz frei!
                completed_segments += 1
                
                # Falls unsere Strecke noch weitere Segmente hat, sofort 1 neues nachschieben:
                if sent_index < total_segments:
                    s1, s2, s3, s4, delay_micros = segments[sent_index]
                    command = f"M:{s1},{s2},{s3},{s4},{delay_micros}\n"
                    ser.write(command.encode('utf-8'))
                    sent_index += 1
                    
            elif resp == "DONE":
                # Der Arduino meldet, dass der Puffer komplett leer und fertig ist!
                print("  -> Arduino meldet 'DONE' (Fahrt komplett beendet).")
                break
            elif resp != "OK" and resp != "":
                # Falls der Arduino einen Fehler meldet (z.B. Unbekannter Befehl), zeigen wir ihn an!
                print(f"  [Arduino Meldung]: {resp}")
        else:
            # Sicherheits-Timeout: Falls 5 Sekunden lang gar nichts vom Arduino kommt, abbrechen!
            if time.time() - last_activity > 5.0:
                print("  [FEHLER] Timeout beim Warten auf den Arduino!")
                break

def is_within_limits(x, y):
    """
    Prüft, ob eine Zielkoordinate (x, y) innerhalb des sicheren Arbeitsbereichs liegt.
    Gibt True (sicher) oder False (Gefahr/außerhalb) zurück.
    """
    if x < config.MIN_X or x > config.MAX_X:
        print(f"  [STOPP - SICHERHEITSLIMIT] Ziel X={x} mm ist außerhalb des erlaubten Bereichs ({config.MIN_X} bis {config.MAX_X} mm)!")
        return False
    if y < config.MIN_Y or y > config.MAX_Y:
        print(f"  [STOPP - SICHERHEITSLIMIT] Ziel Y={y} mm ist außerhalb des erlaubten Bereichs ({config.MIN_Y} bis {config.MAX_Y} mm)!")
        return False
    return True

def move_to_xy(ser, current_x, current_y, target_x, target_y):
    """
    Fährt den Schlitten von seiner aktuellen Position (current_x, current_y) 
    in kleinen Zwischenschritten (Linear-Interpolation) schnurgerade zur 
    neuen Zielposition (target_x, target_y), ohne dass sich Rundungsfehler aufbauen.
    """
    # 0. NEU: Sicherheits-Check! Liegt das Ziel im erlaubten Bereich?
    if not is_within_limits(target_x, target_y):
        print(f"  -> Fahrt nach ({target_x}, {target_y}) wurde zur Sicherheit blockiert. Schlitten bleibt bei ({current_x}, {current_y}).\n")
        return current_x, current_y

    # 1. Gesamtstrecke (Luftlinie) vom Start zum Ziel mit Pythagoras berechnen
    dx = target_x - current_x
    dy = target_y - current_y
    distance = math.hypot(dx, dy)

    if distance == 0:
        return current_x, current_y

    # 2. In wie viele Teilstücke (Segmente) müssen wir die Linie schneiden?
    # math.ceil() rundet immer auf die nächste ganze Zahl auf (z.B. 100mm / 2mm = 50 Segmente)
    num_segments = max(1, math.ceil(distance / config.INTERPOLATION_STEP_MM))

    print(f"\n---> Fahre Gerade von ({current_x}, {current_y}) nach ({target_x}, {target_y})")
    print(f"     Strecke: {distance:.1f} mm | Aufgeteilt in {num_segments} Segmente (à ~{config.INTERPOLATION_STEP_MM} mm)")

    # 3. Riemenlängen am Startpunkt merken (als Referenz gegen Rundungsfehler)
    start_l1, start_l2, start_l3, start_l4 = calculate_belt_lengths(current_x, current_y)
    
    # Zähler: Wie viele Schritte haben wir auf dieser Linie bisher schon an den Arduino geschickt?
    sent_s1, sent_s2, sent_s3, sent_s4 = 0, 0, 0, 0
    
    # NEU: Wir sammeln zuerst alle berechneten 2-mm-Segmente in einer Liste
    segments_to_send = []

    # 4. Schleife: Wir fahren jeden Zwischenpunkt (1 bis num_segments) nacheinander ab
    for i in range(1, num_segments + 1):
        # Fortschritt von 0.0 (Start) bis 1.0 (Ziel)
        fraction = i / num_segments
        
        # Zwischenkoordinate (X, Y) auf der geraden Linie berechnen
        step_x = current_x + (dx * fraction)
        step_y = current_y + (dy * fraction)

        # Ideale Riemenlängen an diesem Zwischenpunkt berechnen
        l1, l2, l3, l4 = calculate_belt_lengths(step_x, step_y)

        # Gesamtschritte seit Beginn dieser Linie (gerundet auf ganze Schritte inkl. Richtung)
        total_s1 = mm_to_steps(l1 - start_l1) * config.DIR_M1
        total_s2 = mm_to_steps(l2 - start_l2) * config.DIR_M2
        total_s3 = mm_to_steps(l3 - start_l3) * config.DIR_M3
        total_s4 = mm_to_steps(l4 - start_l4) * config.DIR_M4

        # Wie viele Schritte fehlen noch für genau dieses kleine 2-mm-Teilstück?
        delta_s1 = total_s1 - sent_s1
        delta_s2 = total_s2 - sent_s2
        delta_s3 = total_s3 - sent_s3
        delta_s4 = total_s4 - sent_s4

        # --- NEU: Geschwindigkeit (Rampe) für dieses Teilstück berechnen ---
        # Wie weit sind wir vom Start entfernt, und wie weit ist es noch bis zum Ziel? (in mm)
        dist_from_start = (i - 0.5) * (distance / num_segments)
        dist_to_end = distance - dist_from_start
        
        # Der kleinere der beiden Abstände bestimmt, ob wir gerade am Rand der Strecke sind:
        nearest_edge_dist = min(dist_from_start, dist_to_end)

        if nearest_edge_dist < config.RAMP_DISTANCE_MM:
            # Wir sind in der Beschleunigungs- oder Bremszone!
            # ramp_factor steigt von 0.0 (ganz am Rand) bis 1.0 (Ende der 30mm Rampe)
            ramp_factor = nearest_edge_dist / config.RAMP_DISTANCE_MM
            current_speed = config.MIN_SPEED_STEPS_PER_SEC + (config.MAX_SPEED_STEPS_PER_SEC - config.MIN_SPEED_STEPS_PER_SEC) * ramp_factor
        else:
            # Wir sind in der Mitte der Strecke -> volle Fahrt!
            current_speed = config.MAX_SPEED_STEPS_PER_SEC

        # Geschwindigkeit (Schritte/Sek) in Mikrosekunden-Pause umrechnen:
        delay_micros = round(1000000.0 / current_speed)

        # NEU: Nur Segmente hinzufügen, in denen sich mindestens ein Motor bewegt
        if delta_s1 != 0 or delta_s2 != 0 or delta_s3 != 0 or delta_s4 != 0:
            segments_to_send.append((delta_s1, delta_s2, delta_s3, delta_s4, delay_micros))
            
        # Unseren Schrittzähler aktualisieren
        sent_s1 += delta_s1
        sent_s2 += delta_s2
        sent_s3 += delta_s3
        sent_s4 += delta_s4

    # 5. NEU: Alle Segmente über den Voraus-Puffer ruckelfrei an den Arduino streamen!
    stream_steps_buffered(ser, segments_to_send)

    print(f"     [OK] Ziel ({target_x}, {target_y}) erreicht! (Gesamtschritte: M1={sent_s1}, M2={sent_s2}, M3={sent_s3}, M4={sent_s4})")

    # Neue Position als aktuelle Position zurückgeben
    return target_x, target_y

def main():
    print("=== PlanaCord Konfiguration (HTD-3M / 24 Zähne / 1/16) ===")
    print(f"Schritte pro Umdrehung : {config.STEPS_PER_REV}")
    print(f"Vorschub pro Umdrehung : {config.PULLEY_CIRCUMFERENCE_MM:.2f} mm")
    print(f"Schritte pro Millimeter: {config.STEPS_PER_MM:.2f}\n")
    print(f"Sicherer Arbeitsbereich: X von {config.MIN_X:.0f} bis {config.MAX_X:.0f} mm | Y von {config.MIN_Y:.0f} bis {config.MAX_Y:.0f} mm\n")

    try:
        # Öffnen der seriellen Verbindung mit einem Timeout von 2 Sekunden
        # Das 'with'-Statement sorgt dafür, dass der Port am Ende sauber geschlossen wird.
        with serial.Serial(config.SERIAL_PORT, config.BAUD_RATE, timeout=2) as ser:
            
            # WICHTIG: Wenn sich ein Python-Skript mit einem Arduino verbindet, 
            # macht der Arduino automatisch einen Neustart (Reset). 
            # Wir müssen kurz (2 Sekunden) warten, bis der Arduino wieder betriebsbereit ist.
            time.sleep(2)
            
            # Die Startmeldung, die der Arduino beim Hochfahren sendet, auslesen und anzeigen
            while ser.in_waiting > 0:
                startup_msg = ser.readline().decode('utf-8', errors='ignore').strip()
                print(f"Arduino Start: {ser.readline().decode('utf-8', errors='ignore').strip()}")

                # Aktuelle Position des Schlittens beim Start (Mitte der Platte: X=1000, Y=750)
                pos_x = config.START_X
                pos_y = config.START_Y
                print(f"Startposition des Schlittens: X={pos_x} mm, Y={pos_y} mm")

                # TEST 1: Fahre 100 mm nach Rechts (X+100)
                pos_x, pos_y = move_to_xy(ser, pos_x, pos_y, pos_x + 100.0, pos_y)
                time.sleep(1)

                # TEST 2: Fahre 100 mm nach Hinten/Oben (Y+100)
                pos_x, pos_y = move_to_xy(ser, pos_x, pos_y, pos_x, pos_y + 100.0)
                time.sleep(1)

                # TEST 3: Fahre diagonal zurück zum Startpunkt in der Mitte
                pos_x, pos_y = move_to_xy(ser, pos_x, pos_y, config.START_X, config.START_Y)

                # TEST 4: Absichtlicher Fehler-Test (Versuch, gefährlich nah an den linken Rand auf X=50 zu fahren)
                print("\n--- TEST 4: Sicherheits-Limit testen (Ziel X=50 mm ist verboten!) ---")
                pos_x, pos_y = move_to_xy(ser, pos_x, pos_y, 50.0, pos_y)            

    except serial.SerialException as e:
        print(f"Fehler bei der seriellen Verbindung: {e}")

# Dieser Block startet das Hauptprogramm, wenn du die Datei mit 'python3 plana_control.py' aufrufst
if __name__ == '__main__':
    main()