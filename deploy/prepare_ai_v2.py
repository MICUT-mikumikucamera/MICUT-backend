"""Add v2 dependencies/public models to an existing Linux AI installation.

Run with the existing geo Python after installing requirements-ai-v2.txt.
SMPL-X must be supplied separately at the printed path; it is never downloaded
or included in the runtime archive. This does not change backend configuration.
"""
import argparse
from pathlib import Path
import subprocess
import urllib.request

MULTIHMR_REVISION = "651fb411e1cbcc626aaa5f38805ecab9cc891f7a"
MULTIHMR_MODEL = "https://download.europe.naverlabs.com/ComputerVision/MultiHMR/multiHMR_896_L.pt"


def prepare(ai):
    mh = ai / "v2/third_party/multi-hmr"
    if not mh.exists():
        mh.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "https://github.com/naver/multi-hmr.git", str(mh)], check=True)
        subprocess.run(["git", "-C", str(mh), "checkout", "--detach", MULTIHMR_REVISION], check=True)
    actual = subprocess.check_output(["git", "-C", str(mh), "rev-parse", "HEAD"], text=True).strip()
    if actual != MULTIHMR_REVISION:
        raise RuntimeError("Unexpected Multi-HMR revision; use a fresh directory")
    target = mh / "models/multiHMR/multiHMR_896_L.pt"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        temporary = target.with_suffix(".download")
        with urllib.request.urlopen(MULTIHMR_MODEL, timeout=120) as response, temporary.open("wb") as output:
            while block := response.read(1024 * 1024):
                output.write(block)
        temporary.replace(target)
    if target.stat().st_size < 100_000_000:
        raise RuntimeError("Multi-HMR checkpoint is incomplete")
    # The official repo omits this initializer file. Reconstruct it from the
    # exact initialization buffers already included in the official checkpoint.
    # No model values are invented; load_model subsequently loads these buffers.
    import numpy as np
    import torch
    mean = mh / "models/smpl_mean_params.npz"
    if not mean.exists():
        state = torch.load(target, map_location="cpu", weights_only=False, mmap=True)["model_state_dict"]
        def buffer(suffix):
            values = [v for k, v in state.items() if k.endswith("." + suffix)]
            if len(values) != 1:
                raise RuntimeError("Unexpected Multi-HMR initialization buffer: " + suffix)
            return values[0].detach().numpy().reshape(-1)
        np.savez(mean, pose=buffer("init_body_pose")[:144],
                 shape=buffer("init_betas")[:10], cam=buffer("init_cam"))
        del state
    # Download while staging, not during a paid inference request.
    from huggingface_hub import hf_hub_download
    hf_hub_download("Ruicheng/moge-2-vitl-normal", "model.pt")
    from rembg.sessions.u2net_human_seg import U2netHumanSegSession
    U2netHumanSegSession.download_models()
    # Multi-HMR loads the DINOv2 code through torch.hub even with pretrained=False.
    torch.hub.load("facebookresearch/dinov2", "dinov2_vitl14", pretrained=False, trust_repo=True)
    smplx = mh / "models/smplx/SMPLX_NEUTRAL.npz"
    smplx.parent.mkdir(parents=True, exist_ok=True)
    print("SMPL-X: " + ("present" if smplx.is_file() else "MISSING") + " at " + str(smplx), flush=True)
    print("Public AI v2 dependencies prepared", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ai", type=Path)
    prepare(parser.parse_args().ai.resolve())
