// Flume front panel. The ESP32 only reports the button and drives the lamp; the Pi decides.
//
//   sends     BTN 1 (latched) or BTN 0, on change and twice a second
//             EV <boot> <ms> <text>   its event log, held until the Pi is listening
//   receives  LAMP 1 or LAMP 0
//
// The Pi is "alive" if it spoke in the last 3 s. Latching while it is not does nothing but log it.
// It keeps no run state, so a restart is harmless. If the Pi is silent for 5 s the lamp goes off.
// Wiring: button between GPIO23 and GND; 24-LED ring data on GPIO13.

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>
#include <Preferences.h>
#include <esp_system.h>

constexpr int BUTTON_PIN = 23;
constexpr int RING_PIN = 13;
constexpr int RING_N = 24;
constexpr int BRIGHT = 30;             // raise once the ring has its own 5 V supply
constexpr uint32_t DEBOUNCE_MS = 50;

Adafruit_NeoPixel ring(RING_N, RING_PIN, NEO_GRB + NEO_KHZ800);
static bool level = false, lastRaw = false, lamp = false;
static uint32_t changedAt = 0, lastSent = 0, lastHeard = 0;
static bool piAlive = false, heard = false;
static uint32_t boot = 0;

// Event log: the newest 32 events, sent once the Pi is listening.
constexpr int LOG_N = 32;
static char logLines[LOG_N][64];
static int logHead = 0, logCount = 0;

static void event(const char *text) {
  snprintf(logLines[(logHead + logCount) % LOG_N], 64, "EV %lu %lu %s",
           (unsigned long)boot, (unsigned long)millis(), text);
  if (logCount < LOG_N) logCount++;
  else logHead = (logHead + 1) % LOG_N;      // full: drop the oldest
}

static void flushLog() {
  while (piAlive && logCount) {
    Serial.println(logLines[logHead]);
    logHead = (logHead + 1) % LOG_N;
    logCount--;
  }
}

static void show(bool on) {
  ring.fill(on ? ring.Color(BRIGHT, BRIGHT, BRIGHT) : 0);
  ring.show();
}

static void setLamp(bool on) {
  if (on == lamp) return;
  lamp = on;
  show(on);
  event(on ? "lamp on" : "lamp off");
}

static void sendLevel() {
  Serial.printf("BTN %d\n", level ? 1 : 0);
  lastSent = millis();
}

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  ring.begin();
  ring.show();
  delay(100);
  level = lastRaw = digitalRead(BUTTON_PIN) == LOW;
  Preferences prefs;                         // boot counter survives power off
  prefs.begin("flume", false);
  boot = prefs.getUInt("boot", 0) + 1;
  prefs.putUInt("boot", boot);
  prefs.end();
  char text[40];
  snprintf(text, sizeof text, "boot reset_reason=%d button=%d", (int)esp_reset_reason(), level);
  event(text);
  sendLevel();
}

void loop() {
  bool raw = digitalRead(BUTTON_PIN) == LOW;
  if (raw != lastRaw) {
    lastRaw = raw;
    changedAt = millis();
  }
  if (raw != level && millis() - changedAt >= DEBOUNCE_MS) {
    level = raw;
    if (!level) event("button released");
    else if (piAlive) event("button latched, pi alive: start requested");
    else event("button latched, pi NOT alive: ignored");
    sendLevel();
  }
  if (millis() - lastSent >= 500) sendLevel();

  static String line;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      line.trim();
      if (line == "LAMP 1" || line == "LAMP 0") {
        lastHeard = millis();
        heard = true;
        setLamp(line == "LAMP 1");
      }
      line = "";
    } else if (c != '\r' && line.length() < 32) {
      line += c;
    }
  }
  bool alive = heard && millis() - lastHeard <= 3000;
  if (alive != piAlive) {
    piAlive = alive;
    event(alive ? "pi alive" : "pi lost");
  }
  if (lamp && millis() - lastHeard > 5000) setLamp(false);
  flushLog();
}
