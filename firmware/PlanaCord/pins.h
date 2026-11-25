#ifndef PINS_H
#define PINS_H

// RAMPS 1.4 Pin-Definitionen für Motor 1 (Beispiel X-Achse auf RAMPS)
const int X_STEP_PIN   = 54;
const int X_DIR_PIN    = 55;
const int X_ENABLE_PIN = 38; // Wichtig: Muss HIGH sein zum Aktivieren!

// Motor 2 (z.B. Y-Achse auf RAMPS 1.4)
const int Y_STEP_PIN   = 60;
const int Y_DIR_PIN    = 61;
const int Y_ENABLE_PIN = 56;

// Motor 3 (z.B. E0 auf RAMPS 1.4)
const int E0_STEP_PIN   = 26;
const int E0_DIR_PIN    = 28;
const int E0_ENABLE_PIN = 24;

// Motor 4 (z.B. E1 auf RAMPS 1.4)
const int E1_STEP_PIN   = 36;
const int E1_DIR_PIN    = 34;
const int E1_ENABLE_PIN = 30;
#endif