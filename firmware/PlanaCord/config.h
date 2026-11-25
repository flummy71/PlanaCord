#ifndef CONFIG_H
#define CONFIG_H

// --- Hardware & Treiber ---
#define RAPS128_MICROSTEPS 16  // RAPS128 Treiber auf 1/16 Microstepping eingestellt

// --- Speicher & Puffer ---
// Maximale Anzahl an Fahr-Segmenten im Voraus-Speicher (Ringpuffer) des Arduinos.
// (Muss größer sein als PRELOAD_SEGMENTS in der Python config.py!)
const byte BUFFER_SIZE = 128;

// --- Motoreinstellungen ---
// Standard-Geschwindigkeit beim Start (wird im Betrieb dynamisch von Python überschrieben)
const float MOTOR_XY_MAXSPEED = 1600.0;

#endif