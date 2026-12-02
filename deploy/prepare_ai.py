"""Install the tested AI v1 snapshot and its missing official MediaPipe assets."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import urllib.request
import zipfile

REVISION = "9c92831729f3b6f0e45272363c3469f799baa4af"
MODELS = {
    "pose_landmarker_heavy.task": "pose_landmarker/pose_landmarker_heavy/float16/1/pose_landmarker_heavy.task",
    "gesture_recognizer.task": "gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task",
    "face_landmarker.task": "face_landmarker/face_landmarker/float16/1/face_landmarker.task",
}


def prepare(destination):
    if not destination.exists():
        source = os.environ.get("MICUT_AI_SOURCE", "https://github.com/MICUT-mikumikucamera/micut.git")
        subprocess.run(["git", "clone", "--no-checkout", source, str(destination)], check=True)
        subprocess.run(["git", "-C", str(destination), "checkout", "--detach", REVISION], check=True)
    actual = subprocess.check_output(["git", "-C", str(destination), "rev-parse", "HEAD"], text=True).strip()
    if actual != REVISION:
        raise RuntimeError("Unexpected AI revision; choose a new install directory")
    patch = Path(__file__).parent / "ai-v1.patch"
    command = ["git", "-C", str(destination), "apply"]
    if subprocess.run([*command, "--check", str(patch)], capture_output=True).returncode == 0:
        subprocess.run([*command, str(patch)], check=True)
    else:
        subprocess.run([*command, "--reverse", "--check", str(patch)], check=True)
    ai = destination / "ai"
    model = ai / "model/miku.vrm"
    if hashlib.sha256(model.read_bytes()).hexdigest() != "d82699d2a913397d9761614c917a6305a6121f8654623c1197dcf3a13381a789":
        raise RuntimeError("VRM model differs from the integration's tested asset")
    models = ai / "human/models"
    models.mkdir(parents=True, exist_ok=True)
    for name, relative in MODELS.items():
        target = models / name
        if not target.exists():
            temporary = target.with_suffix(".download")
            with urllib.request.urlopen("https://storage.googleapis.com/mediapipe-models/" + relative,
                                        timeout=60) as response, temporary.open("wb") as output:
                while block := response.read(1024 * 1024):
                    output.write(block)
            if not zipfile.is_zipfile(temporary):
                raise RuntimeError(f"Invalid MediaPipe model: {name}")
            temporary.replace(target)
        if not zipfile.is_zipfile(target):
            raise RuntimeError(f"Invalid MediaPipe model: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination.resolve())
