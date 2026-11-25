#include "pins.h"
#include "config.h"

// --- 1. Voraus-Speicher (Ringpuffer) für ruckelfreie Bewegungen ---
// Hinweis: BUFFER_SIZE (128) wird jetzt sauber aus der config.h geladen!
long stepBuffer[BUFFER_SIZE][5]; // 5 Spalten (4 Motor-Schritte + 1 Tempo-Wert in Mikrosekunden)
byte bufferHead = 0;             // Wo wird das nächste neue Segment gespeichert?
byte bufferTail = 0;             // Welches Segment wird als Nächstes abgefahren?
byte bufferCount = 0;            // Wie viele Segmente warten aktuell im Speicher?

// --- 2. Variablen für das tick-freie Synchron-Stepping (Bresenham-Taktgeber) ---
long segSteps[4];                     // Schritte jedes Motors im aktuellen Segment
long segMaxSteps = 0;                 // Weitester Weg im aktuellen Segment
long segStepCounter = 0;              // Bereits erledigte Haupt-Schritte im Segment
long bresenhamError[4];               // Ganzzahl-Zähler für das exakte Tempo-Verhältnis
unsigned long lastStepTime = 0;       // Zeitpunkt des letzten Schrittes in Mikrosekunden
unsigned long stepDelayMicros = 1000; // Aktuelle Pause zwischen zwei Schritten in Mikrosekunden

// --- 3. Variablen für die serielle Kommunikation ---
const byte numChars = 64;           // Maximale Länge des Zeilenpuffers für eingehende Befehle
char receivedChars[numChars];       // Array (Speicherplatz), in dem die ankommenden Zeichen gesammelt werden
boolean newData = false;            // Schalter (Flag): true, wenn ein kompletter Befehl da ist

// Variable, die sich merkt, ob eine Bewegung gerade aktiv ist
bool movementActive = false;

void setup() {
  // Serielle Schnittstelle starten (Baudrate muss exakt mit Python übereinstimmen)
  Serial.begin(115200);

  // --- 3. Enable-Pins konfigurieren ---
  // Wichtig für deine RAPS128-Treiber: Der ENABLE-Pin muss als Ausgang (OUTPUT)
  // geschaltet und auf LOW gezogen werden, damit der Treiber Strom auf die Motoren gibt.
  pinMode(X_ENABLE_PIN, OUTPUT);
  pinMode(Y_ENABLE_PIN, OUTPUT);
  pinMode(E0_ENABLE_PIN, OUTPUT);
  pinMode(E1_ENABLE_PIN, OUTPUT);
  
  // NEU: Step- und Dir-Pins aller 4 Motoren als Ausgang (OUTPUT) schalten
  pinMode(X_STEP_PIN, OUTPUT);  pinMode(X_DIR_PIN, OUTPUT);
  pinMode(Y_STEP_PIN, OUTPUT);  pinMode(Y_DIR_PIN, OUTPUT);
  pinMode(E0_STEP_PIN, OUTPUT); pinMode(E0_DIR_PIN, OUTPUT);
  pinMode(E1_STEP_PIN, OUTPUT); pinMode(E1_DIR_PIN, OUTPUT);

  digitalWrite(X_ENABLE_PIN, HIGH); // HIGH = Treiber aktiv
  digitalWrite(Y_ENABLE_PIN, HIGH);
  digitalWrite(E0_ENABLE_PIN, HIGH);
  digitalWrite(E1_ENABLE_PIN, HIGH);

  // --- 4. Start-Taktzeit einmalig aus MOTOR_XY_MAXSPEED (config.h) berechnen ---
  // Beispiel: 1.000.000 Mikrosekunden / 1000 Schritte/Sek = 1000 Mikrosekunden Pause pro Schritt
  stepDelayMicros = 1000000UL / (unsigned long)MOTOR_XY_MAXSPEED;

  Serial.println("PlanaCord bereit fuer koordinierte Bewegungen...");
}

void loop() {
  // Schritt A: Ständig lauschen, ob Daten über USB reinkommen
  recvWithEndMarker();

  // Schritt B: Wenn ein kompletter Befehl da ist, diesen auswerten
  if (newData == true) {
    parseData();
    newData = false; // Zurücksetzen für den nächsten Befehl
  }

  // Wenn eine Bewegung aktiv ist, fahren alle Motoren mit ihrer 
  // berechneten Geschwindigkeit bis zum Zielpunkt.
  if (movementActive) {
    // NEU: Prüfen, ob genug Mikrosekunden für den nächsten Schritt vergangen sind
    if (micros() - lastStepTime >= stepDelayMicros) {
      lastStepTime += stepDelayMicros; // Nahtloser Takt ohne Reset!
      executeSyncedStep();             // Einen synchronen Schritt-Takt ausführen
    }
  }
}

// =====================================================================
// FUNKTION 1: Zeichen einlesen, bis ein Zeilenumbruch ('\n') kommt
// =====================================================================
void recvWithEndMarker() {
  static byte ndx = 0;
  char endMarker = '\n'; // Das Signal, dass der Befehl zu Ende ist
  char rc;

  while (Serial.available() > 0 && newData == false) {
    rc = Serial.read(); // Ein einzelnes Zeichen aus dem seriellen Puffer lesen

    if (rc != endMarker) {
      receivedChars[ndx] = rc; // Zeichen in unser Array speichern
      ndx++;
      if (ndx >= numChars) {
        ndx = numChars - 1; // Überlaufsicherung, falls der Befehl zu lang ist
      }
    } else {
      receivedChars[ndx] = '\0'; // String am Ende mit einem Null-Zeichen ("String-Terminator") abschließen
      ndx = 0;
      newData = true;            // Wir signalisieren: Ein ganzer Befehl ist da!
    }
  }
}

void parseData() {
  // Erwartetes Format vom Pi: "M:s1,s2,s3,s4,delayMicros" (oder "G" für Start)
  // Beispiel: "M:89,89,-89,-89,625"

  if (receivedChars[0] == 'M' && receivedChars[1] == ':') {

    // NEU: Wenn noch Platz im Puffer ist, legen wir die Schritte in die Warteschlange
    if (bufferCount < BUFFER_SIZE) {
      // Ultraschnelles Auslesen der 5 Zahlen (4x Schritte + 1x Pause in Mikrosekunden)
      char* ptr = &receivedChars[2]; // Startet nach "M:"
      long s1 = strtol(ptr, &ptr, 10); ptr++; // 1. Zahl lesen & Komma überspringen
      long s2 = strtol(ptr, &ptr, 10); ptr++; // 2. Zahl lesen & Komma überspringen
      long s3 = strtol(ptr, &ptr, 10); ptr++; // 3. Zahl lesen & Komma überspringen
      long s4 = strtol(ptr, &ptr, 10); ptr++; // 4. Zahl lesen & Komma überspringen
      long dMicros = strtol(ptr, &ptr, 10);   // 5. Zahl: Schritt-Pause in Mikrosekunden

      stepBuffer[bufferHead][0] = s1;
      stepBuffer[bufferHead][1] = s2;
      stepBuffer[bufferHead][2] = s3;
      stepBuffer[bufferHead][3] = s4;
      stepBuffer[bufferHead][4] = dMicros;    // NEU: Tempo im Puffer ablegen

      // Schreib-Position um 1 weiterschieben (bei 8 fängt er wieder bei 0 an)
      bufferHead = (bufferHead + 1) % BUFFER_SIZE;
      bufferCount++;

      Serial.println("OK");
    } else {
      Serial.println("Fehler: Puffer voll");
    }
  } 
  // NEU: Wenn Python "G" (Go) schickt, starten wir die vorbereitete Fahrt ohne USB-Störung!
  else if (receivedChars[0] == 'G') {
    if (!movementActive && bufferCount > 0) {
      startNextSegment();
    }
  }
  // NEU: Wenn Python "S" (Stop) schickt -> SOFORT-STOPP (Totmannschalter losgelassen / Not-Aus)!
  else if (receivedChars[0] == 'S') {
    movementActive = false; // Taktgeber in der loop() sofort anhalten
    bufferHead = 0;         // Ringpuffer komplett leeren
    bufferTail = 0;
    bufferCount = 0;
    segStepCounter = 0;
    Serial.println("STOPPED");
  }
 else {
    Serial.print("Unbekannter Befehl: ");
    Serial.println(receivedChars);
  }
}

// =====================================================================
// NEU: Holt das nächste Segment ohne Zeitverlust aus dem Puffer
// =====================================================================
void startNextSegment() {
  long s1 = stepBuffer[bufferTail][0];
  long s2 = stepBuffer[bufferTail][1];
  long s3 = stepBuffer[bufferTail][2];
  long s4 = stepBuffer[bufferTail][3];
  long dMicros = stepBuffer[bufferTail][4];

  bufferTail = (bufferTail + 1) % BUFFER_SIZE;
  bufferCount--;

  // NEU: Falls ein gültiges Tempo (> 0) mitgeschickt wurde, übernehmen wir es sofort!
  if (dMicros > 0) {
    stepDelayMicros = (unsigned long)dMicros;
  }

  // 1. Drehrichtung (DIR-Pin) für jeden Motor setzen (HIGH = vorwärts, LOW = rückwärts)
  digitalWrite(X_DIR_PIN,  s1 >= 0 ? HIGH : LOW);
  digitalWrite(Y_DIR_PIN,  s2 >= 0 ? HIGH : LOW);
  digitalWrite(E0_DIR_PIN, s3 >= 0 ? HIGH : LOW);
  digitalWrite(E1_DIR_PIN, s4 >= 0 ? HIGH : LOW);

  // 2. Anzahl der Schritte (als positive Zahl mit abs()) speichern
  segSteps[0] = abs(s1);
  segSteps[1] = abs(s2);
  segSteps[2] = abs(s3);
  segSteps[3] = abs(s4);

  // 3. Herausfinden, welcher Motor in diesem Segment die meisten Schritte macht
  segMaxSteps = max(max(segSteps[0], segSteps[1]), max(segSteps[2], segSteps[3]));
  segStepCounter = 0;

  // 4. Ganzzahl-Zähler für das Geschwindigkeitsverhältnis vorbereiten (keine Division nötig!)
  bresenhamError[0] = segMaxSteps / 2;
  bresenhamError[1] = segMaxSteps / 2;
  bresenhamError[2] = segMaxSteps / 2;
  bresenhamError[3] = segMaxSteps / 2;

  // Falls wir gerade aus dem Stillstand starten, stellen wir die Mikrosekunden-Uhr scharf
  if (!movementActive) {
    lastStepTime = micros();
  }

  movementActive = true;
}

// =====================================================================
// NEU: Führt einen einzelnen Takt aus und verteilt die Schritte synchron
// =====================================================================
void executeSyncedStep() {
  const int stepPins[4] = {X_STEP_PIN, Y_STEP_PIN, E0_STEP_PIN, E1_STEP_PIN};

  // Für alle 4 Motoren prüfen, ob in diesem Takt ein Schritt fällig ist:
  for (int i = 0; i < 4; i++) {
    bresenhamError[i] += segSteps[i];
    if (bresenhamError[i] >= segMaxSteps) {
      bresenhamError[i] -= segMaxSteps;
      digitalWrite(stepPins[i], HIGH); // Schritt-Impuls starten
    }
  }

  // Kurze Pulsbreite (3 Mikrosekunden warten) und alle Step-Pins wieder auf LOW setzen
  delayMicroseconds(3);
  digitalWrite(X_STEP_PIN, LOW);
  digitalWrite(Y_STEP_PIN, LOW);
  digitalWrite(E0_STEP_PIN, LOW);
  digitalWrite(E1_STEP_PIN, LOW);

  segStepCounter++;

  // Ist dieses Segment fertig abgefahren?
  if (segStepCounter >= segMaxSteps) {
    Serial.println("D"); // NEU: Meldet an Python: "1 Segment fertig, Platz im Puffer frei!"
    if (bufferCount > 0) {
      startNextSegment(); // Sofort (in 4 Mikrosekunden!) das nächste Segment laden
    } else {
      Serial.println("DONE");
      movementActive = false;
    }
  }
}
