"""Isolated CPU adapters for the pinned G5 depth and normal predictors."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import sys
from time import perf_counter
from types import SimpleNamespace

import numpy as np
from PIL import Image

DEPTH_SHA = "afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c"
NORMAL_SHA = "629472c66ea9ec83bab6ba7c957ad7d983bb9c91063a54ad74ff5b8229cbf22f"
DEPTH_REV = "4472b7362082"
NORMAL_REV = "ef0c2afa32b4dd19cb8ca4567c652802cd92591c"
NORMAL_SOURCE_HASHES = {
    "models/dsine/v02.py": "14e99e2769c63b209ddf9a25096f2481a08a81c0196f2a8a8bac80454e125ffb",
    "models/dsine/submodules.py": "44eafd61b1488125730d2e228188f5022038b3d5c55cdff7d5bb226c1c57240d",
    "models/conv_encoder_decoder/__init__.py": "89f87247d1f4aedaf595b09087ae887eac3f53bca09a846d6b25d27195e84a87",
    "models/conv_encoder_decoder/submodules.py": "1d174f519d805026a28f2e36331fd674bab63d6b1a18e639f1e3249693ba6c7d",
    "utils/rotation.py": "c2b012204fd1f1efa04d2a9b04a55634fa53a35a8e811df2dc680df7799d3c94",
}
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)


def pixels(frame, size, mode):
    rgb = np.asarray(frame.resize((size, size), mode), dtype=np.float32) / 255
    return np.ascontiguousarray(((rgb - MEAN) / STD).transpose(2, 0, 1)[None])


def depth(frame, weight, threads):
    import onnxruntime as ort

    options = ort.SessionOptions()
    if threads:
        options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    model = ort.InferenceSession(str(weight), options, providers=["CPUExecutionProvider"])
    size = 392
    scaled = pixels(frame, size, Image.Resampling.BICUBIC)
    result = np.squeeze(model.run(None, {"pixel_values": scaled})[0])
    if result.shape != (size, size):
        raise ValueError(f"Unexpected Depth Anything v2 output shape: {result.shape}")
    return result, {"source_revision": DEPTH_REV, "input_size": size, "runtime": ort.__version__,
                    "coordinates": "XP crop-relative inverse depth, higher is closer"}


def normal(frame, weight, source, threads, fov):
    import torch

    if threads:
        torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    for filename, digest in NORMAL_SOURCE_HASHES.items():
        with (source / filename).open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Unexpected DSINE source digest: {filename}")
    sys.path.insert(0, str(source.resolve()))
    from models.dsine import v02

    # G5 moves the upstream hardcoded CUDA pixel grid to CPU and uses only the
    # strictly loaded DSINE checkpoint, so the backbone needs no download.
    class CpuPixelGrid(torch.Tensor):
        def to(self, target, *args, **kwargs):
            if target == 0:
                return self.as_subclass(torch.Tensor)
            return super().to(target, *args, **kwargs)

    def coordinates(h, w):
        xy = np.meshgrid(np.arange(w, dtype=np.float32) + 0.5, np.arange(h, dtype=np.float32) + 0.5)
        return torch.from_numpy(np.stack([*xy, np.ones((h, w), np.float32)])[None]).as_subclass(CpuPixelGrid)

    encoder = v02.Encoder
    v02.Encoder = lambda B, pretrained: encoder(B=B, pretrained=False)
    v02.get_pixel_coords = coordinates
    options = SimpleNamespace(NNET_encoder_B=5, NNET_decoder_NF=2048, NNET_decoder_BN=False,
                              NNET_decoder_down=8, NNET_learned_upsampling=True, NRN_prop_ps=5,
                              NRN_num_iter_train=5, NRN_num_iter_test=5, NRN_ray_relu=True,
                              NNET_output_dim=3, NNET_feature_dim=64, NNET_hidden_dim=64)
    model = v02.DSINE_v02(options).eval()
    state = torch.load(weight, map_location="cpu", weights_only=True)
    model.load_state_dict({key.removeprefix("module."): value for key, value in state["model"].items()},
                          strict=True)
    size = 384
    focal = size / (2 * np.tan(np.deg2rad(fov / 2)))
    intrinsics = torch.tensor([[[focal, 0, size / 2], [0, focal, size / 2], [0, 0, 1]]], dtype=torch.float32)
    scaled = torch.from_numpy(pixels(frame, size, Image.Resampling.BOX))
    with torch.inference_mode():
        vectors = model(scaled, intrins=intrinsics)[-1][0].permute(1, 2, 0).numpy()
    # Combined transform of G5 predict.py and G5 evidence.dsine_to_camera:
    # orient outward, change image-down and camera-forward into Y-up and Z-toward.
    vectors = vectors * np.array([-1, 1, 1], np.float32)
    return vectors, {"source_revision": NORMAL_REV, "input_size": size, "runtime": str(torch.__version__),
                     "assumed_crop_fov_degrees": fov, "coordinates": "physical outward XP camera frame"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("depth", "normal"))
    parser.add_argument("root", type=Path)
    parser.add_argument("frame", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("threads", type=int)
    parser.add_argument("fov", type=float)
    args = parser.parse_args()
    started = perf_counter()
    is_depth = args.kind == "depth"
    name, expected = ("g5-depth.onnx", DEPTH_SHA) if is_depth else ("g5-dsine.pt", NORMAL_SHA)
    weight = args.root / name
    with weight.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected G5 weight digest: {name}")
    with Image.open(args.frame) as image:
        if is_depth:
            result, provenance = depth(image, weight, args.threads)
        else:
            result, provenance = normal(image, weight, args.root / "dsine", args.threads, args.fov)
    if not np.isfinite(result).all():
        raise ValueError(f"The G5 {args.kind} predictor returned nonfinite data.")
    np.save(args.output, result.astype(np.float32))
    print(json.dumps({**provenance, "weight_sha256": expected, "seconds": perf_counter() - started}))


if __name__ == "__main__":
    main()
