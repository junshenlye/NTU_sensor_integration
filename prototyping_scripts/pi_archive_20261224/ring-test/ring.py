import time
from rpi_ws281x import PixelStrip, Color

strip = PixelStrip(24, 18, brightness=25)
strip.begin()
for color in (Color(0, 255, 0), Color(255, 0, 0), Color(0, 0, 255)):
    for i in range(24):
        strip.setPixelColor(i, color)
        strip.show()
        time.sleep(0.06)
        strip.setPixelColor(i, Color(0, 0, 0))
strip.show()
print("ring test finished")
