// Shows on the LED ring whether the Raspberry Pi's OS is awake.
// The Pi (pi/link.py) sends "PI <systemd state>" every second.
//
//   blinking amber   nothing heard for 3 s (Pi off, booting, or service stopped)
//   blue             Pi is starting up
//   green            Pi is up ("running", or "degraded" = up with a failed unit)
//
// Ring: 24 LEDs, GRB, data on GPIO13.

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

constexpr int RING_PIN = 13;
constexpr int RING_N = 24;
constexpr int BRIGHT = 30;              // low, to spare the Pi's USB power
constexpr uint32_t TIMEOUT_MS = 3000;

enum class Pi { WAITING, STARTING, UP };

Adafruit_NeoPixel ring(RING_N, RING_PIN, NEO_GRB + NEO_KHZ800);
static Pi state = Pi::WAITING;
static uint32_t lastBeat = 0;

static void fillRing(int r, int g, int b) {
  ring.fill(ring.Color(r * BRIGHT / 255, g * BRIGHT / 255, b * BRIGHT / 255));
  ring.show();
}

static void setState(Pi next, const char *why) {
  if (next == state) return;
  state = next;
  const char *name = next == Pi::UP ? "UP" : next == Pi::STARTING ? "STARTING" : "WAITING";
  Serial.printf("pi %s (%s)\n", name, why);
  if (next == Pi::UP) fillRing(0, 255, 0);
  if (next == Pi::STARTING) fillRing(0, 0, 255);
}

static void handleLine(String line) {
  line.trim();
  if (!line.startsWith("PI ")) return;
  String s = line.substring(3);
  lastBeat = millis();
  if (s == "running" || s == "degraded") setState(Pi::UP, s.c_str());
  else if (s == "initializing" || s == "starting") setState(Pi::STARTING, s.c_str());
  else setState(Pi::WAITING, s.c_str());
}

void setup() {
  Serial.begin(115200);
  ring.begin();
  Serial.println("esp32-link ready");
}

void loop() {
  static String line;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      handleLine(line);
      line = "";
    } else if (c != '\r' && line.length() < 64) {
      line += c;
    }
  }

  if (state != Pi::WAITING && millis() - lastBeat > TIMEOUT_MS) setState(Pi::WAITING, "timeout");

  if (state == Pi::WAITING) {
    static uint32_t lastBlink = 0;
    static bool on = false;
    if (millis() - lastBlink >= 500) {
      lastBlink = millis();
      on = !on;
      if (on) fillRing(255, 140, 0);
      else fillRing(0, 0, 0);
    }
  }
}
