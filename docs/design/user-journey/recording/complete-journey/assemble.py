"""Build the clean film and caption timeline from edit.json and the source clips."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument("sources", type=Path, help="Directory containing the named source clips")
args = parser.parse_args()
edit = json.loads((root / "edit.json").read_text())
timeline = dict(fps=25, width=1920, height=1080, durationInFrames=0, cues=[])
def ffmpeg(*options):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *options], check=True)

with TemporaryDirectory() as temp:
    parts = []
    for index, shot in enumerate(edit["shots"]):
        file = args.sources / shot["file"]
        start, stop = shot["frames"]
        assert 0 <= start < stop
        assert hashlib.sha256(file.read_bytes()).hexdigest() == edit["sha256"][shot["file"]]
        part = Path(temp) / f"{index}.webm"
        ffmpeg("-ss", str(start/25), "-i", str(file), "-an", "-vf", "fps=25,setsar=1",
               "-frames:v", str(stop-start), "-pix_fmt", "yuv420p", "-c:v", "libvpx-vp9",
               "-row-mt", "1", "-threads", "4", "-deadline", "realtime", "-cpu-used", "8",
               "-crf", "19", "-b:v", "0", str(part))
        actual = subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0",
              "-count_frames","-show_entries","stream=nb_read_frames","-of","csv=p=0",str(part)],text=True)
        assert int(actual) == stop-start, (shot["file"], stop-start, actual)
        parts.append(f"file '{part}'\nduration {(stop-start)/25:.6f}")
        offset = timeline["durationInFrames"] - start
        for k, (begin, end, caption) in enumerate(shot["captions"]):
            assert start <= begin < end <= stop
            timeline["cues"].append(dict(id=f"shot-{index+1}-{k+1}", startFrame=offset+begin,
                                         endFrame=offset+end, text=caption))
        timeline["durationInFrames"] += stop-start
    concat = Path(temp) / "concat.txt"
    concat.write_text("\n".join(parts)+"\n")
    ffmpeg("-f", "concat","-safe","0","-i",str(concat),"-c","copy",str(root/"public/complete-journey.webm"))
(root/"timeline.json").write_text(json.dumps(timeline,ensure_ascii=False,indent=2)+"\n")
