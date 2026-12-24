#!/usr/bin/env python3
"""Webcam: record a short clip as a real run does, or show a live view to set the focus.

    python3 -B debug_camera.py            10 s clip and one still
    python3 -B debug_camera.py --focus    lamp on and a live view at http://<pi>:8090 until Ctrl+C
                                          (the laptop dashboard shows it too)

In the focus view, turn the lens until "detail" is as high as it goes (keep the scene still).
Anyone on the same Wi-Fi can see the view while it is open.
"""

import asyncio
import subprocess

from debug_common import esp32_lines, esp32_port, run_tool, subprocess_for

CAMERA = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg",
          "-video_size", "1280x720", "-framerate", "30", "-i", "/dev/video0", "-an", "-c:v", "copy"]
PAGE = b"""<!doctype html><meta name=viewport content="width=device-width"><title>Focus</title>
<body style="margin:0;background:#111;color:#eee;font:20px sans-serif">
<p id=d style="padding:8px;margin:0">...</p><img src="/stream" style="width:100%">
<script>setInterval(async()=>{d.textContent=await(await fetch("/detail")).text()},500)</script>"""


def add(parser):
    parser.add_argument("--focus", action="store_true", help="live view for setting the lens")
    parser.add_argument("--no-light", action="store_true", help="focus view with the lamp off")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--minutes", type=float, default=15, help="the focus view closes by itself")
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--min-fps", type=float, default=12)


def split_frames(buffer):
    """Whole JPEGs in the buffer, and what is left over."""
    frames = []
    while True:
        end = buffer.find(b"\xff\xd9")
        if end < 0:
            return frames, buffer
        start = buffer.find(b"\xff\xd8")
        if 0 <= start < end:
            frames.append(buffer[start:end + 2])
        buffer = buffer[end + 2:]


async def light(report, seconds):
    """Keep the lamp on. Without it the view still works, so a missing ESP32 only warns."""
    try:
        with esp32_port() as port:
            async for _ in esp32_lines(report, port, seconds, lamp=True):
                pass
            port.write(b"LAMP 0\n")
    except OSError as exc:            # includes serial errors
        report.warn(f"lamp not available: {exc}")


async def focus(args, report):
    latest = {"frame": b"", "number": 0, "best": 0}
    process = await asyncio.create_subprocess_exec(
        *CAMERA, "-f", "mjpeg", "-", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)

    async def read():
        buffer = b""
        while chunk := await process.stdout.read(65536):
            frames, buffer = split_frames(buffer + chunk)
            if frames:
                latest["frame"], latest["number"] = frames[-1], latest["number"] + len(frames)
                latest["best"] = max(latest["best"], len(frames[-1]) // 1024)

    async def serve(reader, writer):
        try:
            path = ((await reader.readline()).split() + [b"", b""])[1]
            while (await reader.readline()).strip():
                pass
            if path == b"/stream":
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=f\r\n\r\n")
                while not report.stop.is_set():
                    frame = latest["frame"]
                    writer.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                    await writer.drain()         # a slow network gets fewer pictures, not a backlog
                    await asyncio.sleep(0.2)
            else:
                body, kind = (PAGE, b"text/html") if path != b"/detail" else (
                    f"detail {len(latest['frame']) // 1024}  (best so far {latest['best']})".encode(), b"text/plain")
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: " + kind + b"\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    reading = asyncio.create_task(read())
    lamp = None if args.no_light else asyncio.create_task(light(report, args.minutes * 60))
    server = await asyncio.start_server(serve, "0.0.0.0", args.port)
    host = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    report.say(f"focus view: http://{host[0] if host else 'raspberrypi'}:{args.port}   Ctrl+C when done")
    try:
        end = asyncio.get_running_loop().time() + args.minutes * 60
        while asyncio.get_running_loop().time() < end and process.returncode is None:
            if not await report.pause(1):
                break
        report.check("camera delivered pictures", latest["number"] > 0, latest["number"])
        if latest["frame"]:
            (report.folder / "still.jpg").write_bytes(latest["frame"])
    finally:
        server.close()
        reading.cancel()
        if lamp:
            report.stop.set()        # ends the lamp task, which switches the lamp off
            await lamp
        if process.returncode is None:
            process.terminate()
        await process.wait()
        report.stop.clear()      # Ctrl+C is the normal way to finish focusing


async def test(args, report):
    if args.focus:
        return await focus(args, report)
    clip = report.folder / "camera.mkv"
    await subprocess_for(report, CAMERA + [str(clip)], args.duration, report.folder / "ffmpeg.log")
    probe = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,nb_read_packets", "-of", "csv=p=0", str(clip)],
                           capture_output=True, text=True).stdout.strip().split(",")
    if not report.check("clip opens", len(probe) >= 3, ",".join(probe)):
        return
    report.check("1280x720", probe[:2] == ["1280", "720"], "x".join(probe[:2]))
    fps = int(probe[2]) / args.duration
    report.check(f"at least {args.min_fps:g} fps", fps >= args.min_fps, f"{fps:.1f}")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(clip), "-frames:v", "1",
                    str(report.folder / "still.jpg")])


if __name__ == "__main__":
    run_tool("debug_camera", __doc__, test, add, max_seconds=3600)
