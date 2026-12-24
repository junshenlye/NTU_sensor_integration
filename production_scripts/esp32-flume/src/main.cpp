// Flume front panel. The ESP32 only reports the button and drives the lamp; the Pi decides.
//
//   sends     BTN 1 (latched) or BTN 0, on change and twice a second
//             EV <boot> <ms> <text>   its event log, held until the Pi is listening
//   receives  LAMP 1 or LAMP 0
//
// The Pi is "alive" if it spoke in the last 3 s. Latching while it is not does nothing but log it.
// It keeps no run state, so a restart is harmless. If the Pi is silent for 5 s the lamp goes off.
// With src/secrets.h present it also joins Wi-Fi and broadcasts the same events, plus its state once a
// second, on UDP port 47800, so the boot can be followed before the Pi is up. It takes no commands there.
// Wiring: button between GPIO23 and GND; 24-LED ring data on GPIO13.

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>
#include <Preferences.h>
#include <esp_system.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#if __has_include("secrets.h")
#include "secrets.h"      // WIFI_SSID, WIFI_PASSWORD (not in git: the repo is public)
#endif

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

// Event log: the newest 32 events. The Pi (serial) and Wi-Fi each read it at their own pace.
constexpr int LOG_N = 32;
static char logLines[LOG_N][64];
static uint32_t written = 0, serialRead = 0, wifiRead = 0;

static void event(const char *text) {
  snprintf(logLines[written % LOG_N], 64, "EV %lu %lu %s",
           (unsigned long)boot, (unsigned long)millis(), text);
  written++;
}

// The next unread line, or nullptr. A reader that fell 32 behind skips the oldest.
static const char *next(uint32_t &read) {
  if (written - read > LOG_N) read = written - LOG_N;
  return read == written ? nullptr : logLines[read++ % LOG_N];
}

static void flushLog() {
  if (!piAlive) return;
  while (const char *line = next(serialRead)) Serial.println(line);
}

#ifdef WIFI_SSID
static WiFiUDP udp;
static uint32_t lastBeat = 0;

static void broadcast(const char *text) {
  udp.beginPacket(IPAddress(255, 255, 255, 255), 47800);
  udp.print(text);
  udp.endPacket();
}

static void wifiStart() {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);     // returns at once: the button never waits for Wi-Fi
}

static void wifiLoop() {
  static bool up = false;
  static uint32_t told = 0;
  bool now = WiFi.status() == WL_CONNECTED;
  if (now != up) {
    up = now;
    char text[40];
    if (up) snprintf(text, sizeof text, "wifi connected %s", WiFi.localIP().toString().c_str());
    else snprintf(text, sizeof text, "wifi lost");
    event(text);
  }
  if (!up && millis() - told >= 15000) {   // 1 = network not found, 4 = refused, 6 = not connected
    told = millis();
    char text[24];
    snprintf(text, sizeof text, "wifi status=%d", (int)WiFi.status());
    event(text);
  }
  if (!up) return;
  while (const char *line = next(wifiRead)) broadcast(line);
  if (millis() - lastBeat >= 1000) {
    lastBeat = millis();
    char beat[96];
    snprintf(beat, sizeof beat, "HB %lu %lu button=%d lamp=%d pi=%d rssi=%d",
             (unsigned long)boot, (unsigned long)millis(), level, lamp, piAlive, (int)WiFi.RSSI());
    broadcast(beat);
  }
}
#else
static void wifiStart() {}
static void wifiLoop() {}
#endif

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
  wifiStart();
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
  wifiLoop();
}
