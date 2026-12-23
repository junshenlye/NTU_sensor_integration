// ESP32 version of test_light.py: turn the LED ring on or off over the serial monitor.
//
//   (empty line)     white, brightness 100
//   60               white, brightness 60
//   60 0 255 0       green at brightness 60
//   off              turn the ring off
//
// The ring starts white at brightness 100, like running test_light.py with no arguments.
// Ring: 24 SK6812/WS2812 LEDs, GRB order (same as ringdrv.c). Data pin: GPIO13.

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>

constexpr int RING_PIN = 13;
constexpr int RING_N = 24;
constexpr int DEFAULT_BRIGHT = 100;

Adafruit_NeoPixel ring(RING_N, RING_PIN, NEO_GRB + NEO_KHZ800);

// Scale by brightness exactly as ringdrv.c does, instead of using setBrightness().
static void fillRing(int r, int g, int b, int bright) {
  ring.fill(ring.Color(r * bright / 255, g * bright / 255, b * bright / 255));
  ring.show();
}

static bool inRange(int v) { return v >= 0 && v <= 255; }

static void handleCommand(String line) {
  line.trim();
  if (line == "off") {
    fillRing(0, 0, 0, 0);
    Serial.println("ring off");
    return;
  }

  int bright = DEFAULT_BRIGHT, r = 255, g = 255, b = 255;
  if (line.length() > 0) {
    int v[4];
    char extra;
    int n = sscanf(line.c_str(), "%d %d %d %d %c", &v[0], &v[1], &v[2], &v[3], &extra);
    bool ok = (n == 1 || n == 4);
    for (int i = 0; ok && i < n; i++) ok = inRange(v[i]);
    if (!ok) {
      Serial.println("usage: [brightness [r g b]] | off   (values 0-255)");
      return;
    }
    bright = v[0];
    if (n == 4) { r = v[1]; g = v[2]; b = v[3]; }
  }

  fillRing(r, g, b, bright);
  Serial.printf("ring on (brightness %d, color %d %d %d)\n", bright, r, g, b);
}

void setup() {
  Serial.begin(115200);
  ring.begin();
  handleCommand("");
}

void loop() {
  static String line;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      handleCommand(line);
      line = "";
    } else if (c != '\r' && line.length() < 64) {
      line += c;
    }
  }
}
