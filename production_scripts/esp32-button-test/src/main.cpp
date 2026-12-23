// Latching button test.
// Wiring: one side of the button to GPIO23, the other to GND (internal pull-up).
// Latched (pin LOW)    -> lamp white, prints "button ON"
// Released (pin HIGH)  -> lamp off,   prints "button OFF"
// Ring: 24 LEDs, data on GPIO13.

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

constexpr int BUTTON_PIN = 23;
constexpr int RING_PIN = 13;
constexpr int RING_N = 24;
constexpr int BRIGHT = 30;            // low, to spare USB power
constexpr uint32_t DEBOUNCE_MS = 50;

Adafruit_NeoPixel ring(RING_N, RING_PIN, NEO_GRB + NEO_KHZ800);
static bool on = false;
static bool lastRaw = false;
static uint32_t changedAt = 0;
static uint32_t presses = 0;

static void apply() {
  ring.fill(on ? ring.Color(BRIGHT, BRIGHT, BRIGHT) : 0);
  ring.show();
}

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  ring.begin();
  delay(100);
  on = lastRaw = digitalRead(BUTTON_PIN) == LOW;
  apply();
}

void loop() {
  bool raw = digitalRead(BUTTON_PIN) == LOW;
  if (raw != lastRaw) {
    lastRaw = raw;
    changedAt = millis();
  }
  if (raw != on && millis() - changedAt >= DEBOUNCE_MS) {
    on = raw;
    if (on) presses++;
    apply();
    Serial.printf("button %s (times on: %lu)\n", on ? "ON" : "OFF", (unsigned long)presses);
  }

  static uint32_t lastReport = 0;     // repeat the level so a late listener sees it
  if (millis() - lastReport >= 2000) {
    lastReport = millis();
    Serial.printf("state %s\n", on ? "ON" : "OFF");
  }
}
