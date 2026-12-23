// Minimal SK6812/WS2812 bit-bang driver for Raspberry Pi 3 (GPIO via /dev/gpiomem).
// No PWM, no DMA, no audio-driver conflict. Data pin: GPIO18 (physical pin 12).
//
// build:  gcc -O2 -o ringdrv ringdrv.c
// run:    ./ringdrv test            green/red/blue dot laps + amber pulse (same as ESP32 test)
//         ./ringdrv colors          whole ring red, green, blue (4 s each)
//         ./ringdrv fill R G B      whole ring one color (0-255 each), held until Ctrl+C
//         ./ringdrv set R G B       whole ring one color, then exit (ring keeps it)
//         ./ringdrv off
// env:    RING_PIN (default 18), RING_N (default 24), RING_BRIGHT (default 25 of 255)
#define _GNU_SOURCE
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

static volatile uint32_t *gpio;
static int PIN = 18, N = 24, BRIGHT = 25;
static int scale = 25;  // current brightness 0-255 (changes during the pulse)
static uint32_t pinmask;

// SK6812 / WS2812 timing in ns
#define PERIOD 1250
#define T0H 320
#define T1H 640
#define RESET_US 100

static inline uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

// tight delay loop (2 instructions per iteration), calibrated at startup
static inline void spin(uint32_t n) {
    if (n == 0) return;
#ifdef __arm__
    asm volatile("1: subs %0, %0, #1\n\t bne 1b" : "+r"(n) : : "cc");
#else
    while (n--) asm volatile("");
#endif
}
static double iters_per_ns;
static uint32_t hi0, hi1, lo0, lo1;  // spin counts for the 4 pulse parts

static void calibrate(void) {
    spin(100000);  // warm up
    uint64_t a = now_ns();
    spin(4000000);
    iters_per_ns = 4000000.0 / (double)(now_ns() - a);
}

static void send_frame(const uint8_t *grb, int bytes) {
    volatile uint32_t *set = gpio + 7;   // GPSET0 (0x1C)
    volatile uint32_t *clr = gpio + 10;  // GPCLR0 (0x28)
    *clr = pinmask;
    uint64_t t = now_ns() + RESET_US * 1000ull;
    while (now_ns() < t) {}
    for (int i = 0; i < bytes; i++) {
        uint8_t v = grb[i];
        for (int b = 7; b >= 0; b--) {
            if ((v >> b) & 1) { *set = pinmask; spin(hi1); *clr = pinmask; spin(lo1); }
            else              { *set = pinmask; spin(hi0); *clr = pinmask; spin(lo0); }
        }
    }
    *clr = pinmask;
    t = now_ns() + RESET_US * 1000ull;  // latch gap
    while (now_ns() < t) {}
}

// Measure what one bit really takes and tune the low times so the period is 1250 ns.
static void tune(void) {
    uint8_t probe[60];
    memset(probe, 0xAA, sizeof probe);  // alternating 1/0 bits: average of both
    // simple two-point measurement of per-bit overhead
    uint64_t t0, t1;
    hi0 = hi1 = lo0 = lo1 = 0;
    t0 = now_ns(); for (int r = 0; r < 200; r++) send_frame(probe, 60); t1 = now_ns();
    double base = ((double)(t1 - t0) - 200.0 * 2.0 * RESET_US * 1000.0) / (200.0 * 60 * 8);  // ns per bit, no delays
    if (base < 0) base = 0;
    double ovh = base / 2.0;  // roughly: half of it is per-edge overhead
    hi0 = (uint32_t)((T0H - ovh) * iters_per_ns); hi1 = (uint32_t)((T1H - ovh) * iters_per_ns);
    lo0 = (uint32_t)((PERIOD - T0H - ovh) * iters_per_ns); lo1 = (uint32_t)((PERIOD - T1H - ovh) * iters_per_ns);
    t0 = now_ns(); for (int r = 0; r < 200; r++) send_frame(probe, 60); t1 = now_ns();
    double per = ((double)(t1 - t0) - 200.0 * 2.0 * RESET_US * 1000.0) / (200.0 * 60 * 8);
    fprintf(stderr, "per-bit overhead ~%.0f ns, measured bit period %.0f ns (target %d)\n", ovh, per, PERIOD);
    // correct any period error evenly into the low times
    double err = (per - PERIOD) * 2.0;  // average of the 0 and 1 periods; apply to both lows
    if (err > -400 && err < 400 && per > 0) {
        double l0 = (PERIOD - T0H - ovh) - err / 2.0, l1 = (PERIOD - T1H - ovh) - err / 2.0;
        if (l0 < 0) l0 = 0;
        if (l1 < 0) l1 = 0;
        lo0 = (uint32_t)(l0 * iters_per_ns); lo1 = (uint32_t)(l1 * iters_per_ns);
        t0 = now_ns(); for (int r = 0; r < 200; r++) send_frame(probe, 60); t1 = now_ns();
        per = ((double)(t1 - t0) - 200.0 * 2.0 * RESET_US * 1000.0) / (200.0 * 60 * 8);
        fprintf(stderr, "after tuning: bit period %.0f ns\n", per);
    }
}

static uint8_t *buf;
static void show(void) {
    // send the frame a few times: a pre-empted frame is corrected by the next one
    for (int k = 0; k < 3; k++) {
        send_frame(buf, N * 3);
    }
}
static void set_px(int i, int r, int g, int b) {
    buf[i * 3 + 0] = g * scale / 255;
    buf[i * 3 + 1] = r * scale / 255;
    buf[i * 3 + 2] = b * scale / 255;
}
static void fill(int r, int g, int b) {
    for (int i = 0; i < N; i++) set_px(i, r, g, b);
    show();
}

static void cleanup(int sig) {
    (void)sig;
    memset(buf, 0, N * 3);
    show();
    _exit(0);
}

static void msleep(int ms) { usleep(ms * 1000); }

int main(int argc, char **argv) {
    if (getenv("RING_PIN")) PIN = atoi(getenv("RING_PIN"));
    if (getenv("RING_N")) N = atoi(getenv("RING_N"));
    if (getenv("RING_BRIGHT")) BRIGHT = atoi(getenv("RING_BRIGHT"));
    if (PIN < 0 || PIN > 31) { fprintf(stderr, "bad pin\n"); return 1; }
    pinmask = 1u << PIN;
    buf = calloc(N * 3, 1);
    scale = BRIGHT;

    int fd = open("/dev/gpiomem", O_RDWR | O_SYNC);
    if (fd < 0) { perror("open /dev/gpiomem"); return 1; }
    gpio = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (gpio == MAP_FAILED) { perror("mmap"); return 1; }

    // set pin to output (function select 001)
    int reg = PIN / 10, sh = (PIN % 10) * 3;
    gpio[reg] = (gpio[reg] & ~(7u << sh)) | (1u << sh);

    // run on one core, real-time priority, no paging
    cpu_set_t cs; CPU_ZERO(&cs); CPU_SET(3, &cs);
    sched_setaffinity(0, sizeof cs, &cs);
    struct sched_param sp = { .sched_priority = 90 };
    if (sched_setscheduler(0, SCHED_FIFO, &sp) != 0) perror("realtime priority (continuing)");
    mlockall(MCL_CURRENT | MCL_FUTURE);

    calibrate();
    fprintf(stderr, "delay loop: %.2f iterations per ns\n", iters_per_ns);
    tune();

    signal(SIGINT, cleanup);
    signal(SIGTERM, cleanup);

    const char *mode = argc > 1 ? argv[1] : "test";
    if (!strcmp(mode, "off")) {
        fill(0, 0, 0);
    } else if (!strcmp(mode, "set") && argc >= 5) {
        // one frame, then exit: the ring holds the color, the pin stays driven low
        fill(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]));
    } else if (!strcmp(mode, "fill") && argc >= 5) {
        fill(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]));
        fprintf(stderr, "filled; Ctrl+C to turn off\n");
        for (;;) { show(); msleep(200); }
    } else if (!strcmp(mode, "colors")) {
        fprintf(stderr, "ALL RED\n");   fill(255, 0, 0); msleep(4000);
        fprintf(stderr, "ALL GREEN\n"); fill(0, 255, 0); msleep(4000);
        fprintf(stderr, "ALL BLUE\n");  fill(0, 0, 255); msleep(4000);
        fill(0, 0, 0);
    } else {
        // same logic as the ESP32 ring test (esp32-ring/src/main.cpp):
        // a dot runs one lap in green, then red, then blue, then an amber pulse; repeat.
        for (int round = 0; round < 2; round++) {
            static const int col[3][3] = { {0, 255, 0}, {255, 0, 0}, {0, 0, 255} };
            const char *name[3] = { "green", "red", "blue" };
            for (int phase = 0; phase < 3; phase++) {
                fprintf(stderr, "lap: %s dot\n", name[phase]);
                for (int pos = 0; pos < N; pos++) {
                    memset(buf, 0, N * 3);
                    set_px(pos, col[phase][0], col[phase][1], col[phase][2]);
                    show();
                    msleep(60);
                }
            }
            fprintf(stderr, "amber pulse\n");
            for (int b = 0; b <= 255; b += 5) {
                scale = b * BRIGHT / 255;
                for (int i = 0; i < N; i++) set_px(i, 255, 140, 0);
                show(); msleep(15);
            }
            for (int b = 255; b >= 0; b -= 5) {
                scale = b * BRIGHT / 255;
                for (int i = 0; i < N; i++) set_px(i, 255, 140, 0);
                show(); msleep(15);
            }
            scale = BRIGHT;
        }
        fill(0, 0, 0);
        fprintf(stderr, "done\n");
    }
    return 0;
}
