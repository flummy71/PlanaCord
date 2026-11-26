import math

# =====================================================================
# HARDWARE-KONFIGURATION FÜR PLANACORD
# =====================================================================

# --- 1. Serielle Verbindung zum Arduino ---
SERIAL_PORT = '/dev/ttyACM0'
BAUD_RATE = 115200

# --- 2. Motor- & Treiber-Einstellungen ---
MOTOR_FULL_STEPS = 200      # Standard NEMA17 (1,8 Grad Schrittwinkel = 200 Schritte)
MICROSTEPS = 16            # RAPS128 Treiber (bei allen 3 Jumpern auf dem RAMPS 1.4)

# Gesamtschritte für exakt EINE volle Motorumdrehung (360 Grad)
# Bei 200 * 128 ergibt das 25.600 Schritte.
STEPS_PER_REV = MOTOR_FULL_STEPS * MICROSTEPS

# --- 3. Mechanik (Zahnriemen & Zahnscheibe / Pulley) ---
BELT_PITCH_MM = 3.0         # Zahnteilung (Abstand Zahn zu Zahn in mm, z.B. 2.0, 3.0 oder 5.0)
PULLEY_TEETH = 24           # Anzahl der Zähne auf der Zahnscheibe (z.B. 20 Zähne)

# Vorschub pro Umdrehung (Wirkumfang in mm)
# Beispiel: 20 Zähne * 3 mm = exakt 60.0 mm Riemenweg pro Umdrehung
PULLEY_CIRCUMFERENCE_MM = PULLEY_TEETH * BELT_PITCH_MM

# Wie viele Schritte muss der Motor für 1 Millimeter Riemenweg machen?
# Beispiel: 25.600 Schritte / 60 mm = 426,67 Schritte pro mm
STEPS_PER_MM = STEPS_PER_REV / PULLEY_CIRCUMFERENCE_MM

# --- 4. Geschwindigkeit für koordinierte Fahrten ---
# Maximale Geschwindigkeit in Schritten pro Sekunde für den Motor mit dem weitesten Weg.
# 1600 Schritte/Sekunde = 0,5 Umdrehungen/Sekunde = 36 mm/s Riemengeschwindigkeit
# MAX_SPEED_STEPS_PER_SEC = 1600.0

# --- 5. Rahmen- & Schlitten-Geometrie (in Millimetern) ---
# Abstand der festen Riemen-Ankerpunkte außen am Rahmen (Beispielwerte, bitte anpassen!)+FRAME_WIDTH_X = 2000.0      # Abstand der Ankerpunkte Links <-> Rechts (X-Richtung)
FRAME_WIDTH_X = 2000.0      # Abstand der Ankerpunkte Links <-> Rechts (X-Richtung)
FRAME_LENGTH_Y = 1500.0     # Abstand der Ankerpunkte Vorne <-> Hinten (Y-Richtung)

# Maße des Schlittens (Abstand der Umlenkrollen-Paare an den Ecken zueinander)
SLED_WIDTH_X = 400.0        # Breite des Schlittens (Links <-> Rechts)
SLED_LENGTH_Y = 400.0       # Länge des Schlittens (Vorne <-> Hinten)

# Einbau-Offset der Motoren nach innen (dokumentarisch, kürzt sich bei der Differenz heraus)
MOTOR_INNER_OFFSET_MM = 50.0

# Startposition des Schlittens beim Einschalten (Mittelpunkt des Schlittens)
# Standardmäßig starten wir genau in der Mitte der Arbeitsfläche:
START_X = FRAME_WIDTH_X / 2.0
START_Y = FRAME_LENGTH_Y / 2.0

# --- 5b. Feste Ankerpunkte am Rahmen definieren (X, Y) ---
ANCHOR_FRONT_LEFT  = (0.0, 0.0)                      # Vorne Links (Unten Links)
ANCHOR_BACK_LEFT   = (0.0, FRAME_LENGTH_Y)           # Hinten Links (Oben Links)
ANCHOR_BACK_RIGHT  = (FRAME_WIDTH_X, FRAME_LENGTH_Y) # Hinten Rechts (Oben Rechts)
ANCHOR_FRONT_RIGHT = (FRAME_WIDTH_X, 0.0)            # Vorne Rechts (Unten Rechts)

# ZUORDNUNG: Welcher Motor am Schlitten zieht zu welchem Ankerpunkt am Rahmen?
# Hier kannst du später nach Belieben tauschen und experimentieren!

# Variante 1: Standard (Nicht überkreuzt - aktuell aktiv)
MOTOR_ANCHORS = {
    1: ANCHOR_FRONT_LEFT,   # Motor 1 (Vorne Links)  -> Anker Vorne Links
    2: ANCHOR_BACK_LEFT,    # Motor 2 (Hinten Links) -> Anker Hinten Links
    3: ANCHOR_BACK_RIGHT,   # Motor 3 (Hinten Rechts)-> Anker Hinten Rechts
    4: ANCHOR_FRONT_RIGHT   # Motor 4 (Vorne Rechts) -> Anker Vorne Rechts
}

# Variante 2: Deine Idee (Links & Rechts überkreuzt für bessere Randspannung oben/unten)
# Zum Testen einfach bei Variante 1 Rauten (#) davorsetzen und hier die Rauten entfernen:
# MOTOR_ANCHORS = {
#     1: ANCHOR_BACK_LEFT,    # Motor 1 (Vorne Links)  -> Anker Hinten Links
#     2: ANCHOR_FRONT_LEFT,   # Motor 2 (Hinten Links) -> Anker Vorne Links
#     3: ANCHOR_FRONT_RIGHT,  # Motor 3 (Hinten Rechts)-> Anker Vorne Rechts
#     4: ANCHOR_BACK_RIGHT    # Motor 4 (Vorne Rechts) -> Anker Hinten Rechts
# }

# --- 6. Drehrichtungs-Korrektur der Motoren (1 oder -1) ---
# Falls ein Motor beim Testen den Riemen abwickelt statt einzieht (oder umgekehrt),
# ändere den Wert hier einfach von 1 auf -1. Kein Kabel-Umstecken nötig!
DIR_M1 = -1   # Motor 1 (Vorne Links)
DIR_M2 = -1   # Motor 2 (Hinten Links)
DIR_M3 = -1   # Motor 3 (Hinten Rechts)
DIR_M4 = -1   # Motor 4 (Vorne Rechts)

# --- 7. Bahnplanung (Linear-Interpolation) ---
# Maximale Länge eines Teilstücks in Millimetern bei geraden Fahrten.
# Kleinere Werte = höhere Präzision der Linie, größere Werte = weniger Rechen-/Seriell-Aufwand.
INTERPOLATION_STEP_MM = 2.0

# Anzahl der Segmente, die vor dem Startschuss ('G') vorab in den Arduino geladen werden.
# WICHTIG: Dieser Wert muss immer kleiner sein als die maximale Puffergröße (BUFFER_SIZE = 128),
# die auf dem Arduino in der Datei 'config.h' (bzw. 'PlanaCord.ino') festgelegt ist!
PRELOAD_SEGMENTS = 30

# --- 8. Sicherheits-Grenzen (Soft-Limits) ---
# Mindestabstand, den die AUSSENKANTE des Schlittens immer zu den Rahmen-Ankerpunkten 
# einhalten muss (schützt vor Kollision und zu flachen Riemenwinkeln am Rand).
SAFE_BORDER_MM = 150.0

# Automatisch berechneter erlaubter Arbeitsbereich für die Schlittenmitte (Fräser):
# (Halbe Schlittengröße + Sicherheitsabstand vom Rand)
MIN_X = (SLED_WIDTH_X / 2.0) + SAFE_BORDER_MM
MAX_X = FRAME_WIDTH_X - (SLED_WIDTH_X / 2.0) - SAFE_BORDER_MM
MIN_Y = (SLED_LENGTH_Y / 2.0) + SAFE_BORDER_MM
MAX_Y = FRAME_LENGTH_Y - (SLED_LENGTH_Y / 2.0) - SAFE_BORDER_MM

# --- 9. Sanftanlauf & Bremsrampe (Trapez-Profil) ---
# Maximale Geschwindigkeit in Schritten pro Sekunde (1600 Schritte/Sek = 0,5 Umdrehungen/Sek = 36 mm/s)
MAX_SPEED_STEPS_PER_SEC = 1600.0

# Start-/Zielgeschwindigkeit am Beginn und Ende einer Linie (in Schritten/Sekunde)
# Beispiel: 400 Schritte/Sek = 25% von MAX_SPEED_STEPS_PER_SEC (1600)
MIN_SPEED_STEPS_PER_SEC = 400.0

# Auf wie vielen Millimetern Fahrstrecke soll der Schlitten von MIN auf MAX beschleunigen
# (und vor dem Ziel wieder von MAX auf MIN abbremsen)?
RAMP_DISTANCE_MM = 30.0

# --- 10. Komfort-Modus (Riemen ausfahren & spannen) ---
# Zusätzliche Riemenlänge (in mm), die beim Ausfahren zum bequemen Einhängen 
# an den Ankerpunkten extra abgespult wird (z.B. 100.0 mm = 10 cm):
BELT_EXTRA_FEED_MM = 100.0

# Zusätzlicher maximaler Spannweg (in mm) über die berechnete Soll-Länge hinaus,
# um die Federn an den Ankerpunkten zu spannen (Sicherheits-Limit beim Gedrückthalten):
BELT_MAX_TENSION_EXTRA_MM = 50.0

# --- 11. Mehrgeräte-Schutz (Staffelstab-System) ---
# Nach wie vielen Sekunden ohne Eingabe wird die Steuerung automatisch wieder freigegeben?
# (z.B. 300 Sekunden = 5 Minuten)
CONTROL_TIMEOUT_SEC = 300

# --- 12. G-Code-Verwaltung (Upload-Ordner & USB-Sticks) ---
# Ordnername im Projektverzeichnis, in den Dateien von Handy/Tablet/Laptop hochgeladen werden:
GCODE_DIR = "G_Code"

# Alle gängigen G-Code-Dateiendungen (kleingeschrieben, mit Punkt):
ALLOWED_GCODE_EXTENSIONS = (".gcode", ".nc", ".ngc", ".tap", ".cnc", ".gco", ".gc", ".txt")

# System-Ordner, in denen der Raspberry Pi eingesteckte USB-Sticks automatisch einhängt:
USB_SEARCH_PATHS = ("/media", "/mnt")

# --- 13. Mehrsprachigkeit (GUI-Sprachdateien & Flaggen-Icons) ---
LANGUAGES_DIR = "languages"
DEFAULT_LANGUAGE = "de"

# --- 14. Benutzer-Parameter, Hardware-Schutz & Update-Erinnerung ---
# In dieser Datei speichert das Parameter-Menü deine persönlichen Änderungen.
# Vorteil: Bei künftigen PlanaCord-Updates wird diese Datei NICHT überschrieben!
USER_SETTINGS_FILE = "user_settings.json"

# Standard-Passwort für den geschützten Hardware-Bereich beim allerersten Start
# (kann später direkt in der Weboberfläche geändert werden)
DEFAULT_HARDWARE_PASSWORD = "1234"

# Nach wie vielen Tagen ohne Update-Prüfung soll ein Hinweis erscheinen?
UPDATE_REMINDER_DAYS = 30

# --- 15. Update-System (System, GitHub & Arduino-Flash) ---
# Lokale Statusdatei für das Datum der letzten Update-Prüfung & die geflashte Arduino-Version
# (steht bereits in .gitignore und wird bei Updates nicht überschrieben)
UPDATE_STATUS_FILE = "update_status.json"

# Unterordner mit dem Arduino-Sketch (PlanaCord.ino, config.h, pins.h)
FIRMWARE_DIR = "firmware/PlanaCord"

# Board-Kennung für den Arduino Mega 2560 (für arduino-cli)
ARDUINO_FQBN = "arduino:avr:mega"

# Vollständiger Pfad zum installierten arduino-cli Werkzeug
ARDUINO_CLI_BIN = "/usr/local/bin/arduino-cli"

# Hauptzweig auf GitHub, von dem PlanaCord-Updates geladen werden
GIT_BRANCH = "main"

# --- 16. WLAN-Access-Point (PlanaCord-WAP) & Heim-WLAN ---
# Name (SSID) und Passwort (mind. 8 Zeichen!) des eigenen PlanaCord-WLANs
WAP_SSID = "PlanaCord-CNC"
WAP_PASSWORD = "PlanaCord2026"

# Feste IP-Adresse des Raspberry Pi im eigenen PlanaCord-WLAN
# (Die Steuerung ist im WAP-Betrieb immer unter http://192.168.4.1:5000 erreichbar)
WAP_IP = "192.168.4.1"

# WLAN-Kanal im 2,4-GHz-Band (Kanal 6 funktioniert in der Werkstatt auf allen Geräten stabil)
WAP_CHANNEL = 6

# Interne Profilnamen im Linux-NetworkManager (nmcli)
WAP_PROFILE_NAME = "PlanaCord-WAP"
HOME_WIFI_PROFILE_NAME = "PlanaCord-Home"

# Lokale Datei für gespeicherte Heim-WLAN-Zugangsdaten
# (steht bereits in .gitignore -> wird niemals auf GitHub hochgeladen!)
WIFI_CONFIG_FILE = "wifi_config.json"

# Wie lange (in Sekunden) versucht der Pi das Heim-WLAN zu erreichen,
# bevor der Aussperr-Schutz automatisch zurück zum PlanaCord-WAP schaltet?
WIFI_SWITCH_TIMEOUT_SEC = 25