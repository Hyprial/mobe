import io
import json
import hashlib
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageStat

out = Path(sys.argv[1])
caption_font = sys.argv[2]
film = json.loads((out / "film.json").read_text())
e = json.loads((out / "events.json").read_text())


def frame(t):
    return Image.open(
        io.BytesIO(
            subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    str(t),
                    "-i",
                    str(out / "share.webm"),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ]
            )
        )
    ).convert("RGB")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


assert film["source"]["prototypeSha256"] == e["prototype_sha256"]
assert film["assetSha256"] == sha(out / "share.webm")
probe = json.loads(
    subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(out / "share.webm"),
        ]
    )
)
assert len(probe["streams"]) == 1
stream = probe["streams"][0]
assert (
    stream["codec_type"] == "video"
    and stream["width"] == 1920
    and stream["height"] == 1080
)
assert stream["r_frame_rate"] == "25/1" and int(stream["nb_read_frames"]) == 1650
assert float(probe["format"]["duration"]) == 66
subprocess.run(
    ["ffmpeg", "-v", "error", "-i", str(out / "share.webm"), "-f", "null", "-"],
    check=True,
    capture_output=True,
)
assert not any(
    "/Users/" in json.dumps(v) or "file:///" in json.dumps(v)
    for v in [film, e["events"]]
)
assert film["scenes"][0]["from"] == 0 and film["scenes"][-1]["to"] == 1650
assert all(a["to"] == b["from"] for a, b in zip(film["scenes"], film["scenes"][1:]))
times = [0, 4, 10, 14, 19, 24, 33.5, 38.5, 46.7, 48.8, 59.8, 65.96]
sheet = Image.new("RGB", (1920, 4 * 382), "#dddddd")
font = ImageFont.truetype(caption_font, 18)
checks = []
for i, t in enumerate(times):
    im = frame(t)
    assert max(im.getpixel((1540, 850))) > 220
    close = sorted(e["frames"], key=lambda x: abs(x["epoch_s"] - (e["origin"] + t)))[:5]
    best = min(
        sum(
            ImageStat.Stat(
                ImageChops.difference(im, Image.open(out / f["file"]).convert("RGB"))
            ).mean
        )
        / 3
        for f in close
    )
    assert best < 1, (t, best)
    checks.append({"t": t, "mean_rgb_difference_from_original": round(best, 5)})
    layer = Image.new("RGBA", im.size)
    d = ImageDraw.Draw(layer)
    for c in film["captions"]:
        if c["from"] <= round(t * 25) < c["to"]:
            d.rounded_rectangle(
                (c["x"], c["y"], c["x"] + c["width"], c["y"] + c["height"]),
                radius=c["borderRadius"],
                fill=(30, 36, 32, 235),
            )
            cf = ImageFont.truetype(caption_font, c["fontSize"])
            for j, line in enumerate(c["text"].split("\n")):
                d.text(
                    (c["textX"], c["textY"] + j * c["lineHeight"]),
                    line,
                    font=cf,
                    fill="white",
                )
    preview = Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")
    preview.save(out / ("preview-%05.2f.png" % t))
    x = (i % 3) * 640
    y = (i // 3) * 382
    sheet.paste(preview.resize((640, 360)), (x, y))
    ImageDraw.Draw(sheet).text(
        (x + 8, y + 361), f"{t:.2f}s / frame {round(t * 25)}", font=font, fill="black"
    )
sheet.save(out / "contact.jpg", quality=92)
report = {
    "verdict": "作者自测通过，待独立复核",
    "asset_sha256": sha(out / "share.webm"),
    "film_json_sha256": sha(out / "film.json"),
    "prototype_sha256": e["prototype_sha256"],
    "decoded_frames": 1650,
    "duration_s": 66,
    "video_only": True,
    "caption_count": len(film["captions"]),
    "original_comparisons": checks,
    "observed_ids": e["observed_ids"],
    "page_errors": e["page_errors"],
    "private_path_in_visible_link": False,
    "full_decode": "ffmpeg full decode passed",
}
(out / "verification.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + "\n"
)
print(json.dumps(report, ensure_ascii=False))
