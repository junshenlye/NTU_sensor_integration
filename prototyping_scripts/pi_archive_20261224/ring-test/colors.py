import time
from rpi_ws281x import PixelStrip, Color

strip = PixelStrip(24, 18, brightness=25)
strip.begin()

def fill(c, label):
    for i in range(24):
        strip.setPixelColor(i, c)
    strip.show()
    print(label, flush=True)
    time.sleep(4)

fill(Color(255, 0, 0), "ALL RED (asked for red)")
fill(Color(0, 255, 0), "ALL GREEN (asked for green)")
fill(Color(0, 0, 255), "ALL BLUE (asked for blue)")
fill(Color(0, 0, 0), "ALL OFF")
