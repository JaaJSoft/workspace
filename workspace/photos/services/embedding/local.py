"""The local backends: image and text encoders run on the CPU by fastembed.

fastembed (Qdrant) carries the whole pipeline of each model: the ONNX exports
of its two encoders, its own preprocessing and tokenizer, and the
onnxruntime sessions. The weights download from the Hugging Face Hub on first
use, into PHOTOS_MODEL_DIR/fastembed (``manage.py download_embedding_models``
fetches them ahead of time).

Which one to run is a trade between quality, CPU and memory: the embedding
bench (scripts/embedding_bench.py, docs/photos/embedding-bench.md) measures
all three on the same photos, and calibrates each model's thresholds.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from django.conf import settings

from ..detection.base import BackendHealth
from .base import EmbeddingBackend

_models = {}
_lock = threading.Lock()


@dataclass(frozen=True)
class Encoder:
    """One encoder of a model: the name fastembed knows it by, and where the
    Hub keeps its ONNX file (read by health(), without importing fastembed)."""

    name: str
    repo: str
    file: str
    image: bool


def cache_dir():
    return str(Path(settings.PHOTOS_MODEL_DIR) / "fastembed")


def _build(encoder, **kwargs):
    # Imported here: the web process never runs a model, and fastembed pulls
    # onnxruntime and the Hub client in.
    from fastembed import ImageEmbedding, TextEmbedding

    model_class = ImageEmbedding if encoder.image else TextEmbedding
    return model_class(
        encoder.name,
        cache_dir=cache_dir(),
        threads=settings.PHOTOS_ONNX_THREADS,
        providers=["CPUExecutionProvider"],
        **kwargs,
    )


def model(encoder):
    """The fastembed model of *encoder*, downloading it if needed, built once
    per process: a session costs its weights in memory and seconds to build."""
    with _lock:
        cached = _models.get(encoder)
        if cached is None:
            cached = _models[encoder] = _build(encoder)
        return cached


def is_cached(encoder):
    """Whether *encoder*'s ONNX file is in the cache fastembed downloads to,
    read off the Hub cache layout: models--<org>--<repo>/snapshots/<rev>/."""
    repo = Path(cache_dir()) / f"models--{encoder.repo.replace('/', '--')}"
    return any(repo.glob(f"snapshots/*/{encoder.file}"))


class LocalBackend(EmbeddingBackend):
    """A model fastembed runs: its two encoders and how to name it."""

    label = ""
    image_encoder: Encoder
    text_encoder: Encoder

    def prepare(self):
        model(self.image_encoder)
        model(self.text_encoder)

    def embed_image(self, image):
        (vector,) = model(self.image_encoder).embed([image])
        return vector

    def embed_text(self, text):
        (vector,) = model(self.text_encoder).embed([text])
        return vector

    def health(self):
        """Answered from the files on disk, importing neither fastembed nor
        the Hub client: the dashboard renders in the web process, which never
        runs a model."""
        if find_spec("fastembed") is None or find_spec("onnxruntime") is None:
            return BackendHealth(ok=False, detail="fastembed is not installed")
        if not all(map(is_cached, (self.image_encoder, self.text_encoder))):
            return BackendHealth(
                ok=True, detail=f"{self.label}, weights download on first use"
            )
        return BackendHealth(ok=True, detail=f"{self.label}, ready")


class ClipVitB32Backend(LocalBackend):
    """OpenAI CLIP ViT-B/32 (2021, MIT): the cheapest of the CLIP family,
    about 4.4 GFLOPs a photo, 340 MB + 250 MB of weights. English only."""

    key = "clip_vit_b32"
    label = "CLIP ViT-B/32"
    dims = 512
    image_encoder = Encoder(
        "Qdrant/clip-ViT-B-32-vision",
        "Qdrant/clip-ViT-B-32-vision",
        "model.onnx",
        image=True,
    )
    text_encoder = Encoder(
        "Qdrant/clip-ViT-B-32-text",
        "Qdrant/clip-ViT-B-32-text",
        "model.onnx",
        image=False,
    )
    # Calibrated by the embedding bench (docs/photos/embedding-bench.md):
    # `description` is the best F1, `duplicate` the tightest that still finds
    # 95% of the copies: looser, a library shot in bursts gets photos taken
    # days apart as near-duplicates. `similar` stays tighter than its best F1
    # (70 photos at 46% precision): a "more like this" row is judged on what
    # it shows, not on what it misses.
    similar_max_distance = 0.25
    duplicate_max_distance = 0.075
    description_max_distance = 0.765
    # On the face bench's libraries, 25% of the torsos with a named person
    # nearby get a suggestion, right 98% of the time (88% on the smaller
    # libraries alone).
    appearance_max_distance = 0.12
    appearance_margin = 0.08
    tag_thresholds = {
        "dog": 0.75,
        "cat": 0.737,
        "horse": 0.714,
        "mountain": 0.742,
        "sunset": 0.751,
        "cake": 0.722,
        "cocktail": 0.723,
        "christmas": 0.742,
        "swimming pool": 0.726,
        "food": 0.75,
        "dessert": 0.762,
        "ice cream": 0.742,
        "drinks": 0.752,
        "pizza": 0.732,
        "barbecue": 0.701,
        "church": 0.747,
        "castle": 0.733,
        "butterfly": 0.736,
        "soccer": 0.736,
        "tennis": 0.748,
        "surfing": 0.722,
        "dance": 0.738,
        "waterfall": 0.715,
        "desert": 0.727,
        "bus": 0.735,
        "motorcycle": 0.729,
        "statue": 0.732,
        "fireworks": 0.761,
        "halloween": 0.737,
    }
    # A video's tags, from the closest of its key frames: fitted the same way
    # on the photos filmed and read back as key frames, the photo table's
    # tags only.
    video_tag_thresholds = {
        "dog": 0.736,
        "cat": 0.726,
        "sunset": 0.753,
        "cake": 0.722,
        "cocktail": 0.713,
        "food": 0.745,
        "ice cream": 0.736,
        "drinks": 0.739,
        "pizza": 0.733,
        "barbecue": 0.715,
        "church": 0.743,
        "castle": 0.743,
        "butterfly": 0.737,
        "tennis": 0.734,
        "surfing": 0.725,
        "waterfall": 0.714,
        "desert": 0.713,
        "bus": 0.728,
        "fireworks": 0.727,
        "halloween": 0.735,
    }


class Siglip2BaseBackend(LocalBackend):
    """Google SigLIP 2 base, patch 16, 224 px (2025, Apache-2.0): better
    retrieval than CLIP and multilingual, a query typed in French included.
    About four times CLIP ViT-B/32's CPU per photo; its text encoder carries
    a 256k-token vocabulary, 1.1 GB of weights."""

    key = "siglip2_base"
    label = "SigLIP 2 base"
    dims = 768
    image_encoder = Encoder(
        "google/siglip2-base-patch16-224",
        "onnx-community/siglip2-base-patch16-224-ONNX",
        "onnx/vision_model.onnx",
        image=True,
    )
    text_encoder = Encoder(
        "google/siglip2-base-patch16-224",
        "onnx-community/siglip2-base-patch16-224-ONNX",
        "onnx/text_model.onnx",
        image=False,
    )
    # Trained with a sigmoid loss: a text and the photo it describes meet at
    # a much lower cosine similarity than with CLIP, around 0.1. Calibrated
    # like CLIP's.
    similar_max_distance = 0.3
    duplicate_max_distance = 0.07
    description_max_distance = 0.92
    # On the face bench's libraries, 36% of the torsos with a named person
    # nearby get a suggestion, right 97% of the time (94% on the smaller
    # libraries alone).
    appearance_max_distance = 0.15
    appearance_margin = 0.08
    tag_thresholds = {
        "dog": 0.923,
        "cat": 0.901,
        "horse": 0.888,
        "beach": 0.899,
        "mountain": 0.902,
        "snow": 0.889,
        "sea": 0.897,
        "forest": 0.904,
        "lake": 0.897,
        "sunset": 0.907,
        "flowers": 0.9,
        "garden": 0.903,
        "night": 0.889,
        "car": 0.917,
        "boat": 0.884,
        "bicycle": 0.91,
        "cake": 0.895,
        "cocktail": 0.903,
        "wedding": 0.896,
        "christmas": 0.897,
        "skiing": 0.869,
        "swimming pool": 0.888,
        "screenshot": 0.885,
        "document": 0.901,
        "food": 0.907,
        "dessert": 0.91,
        "ice cream": 0.88,
        "drinks": 0.918,
        "pizza": 0.89,
        "barbecue": 0.883,
        "church": 0.885,
        "castle": 0.876,
        "animals": 0.906,
        "fish": 0.884,
        "butterfly": 0.893,
        "soccer": 0.881,
        "tennis": 0.895,
        "surfing": 0.883,
        "underwater": 0.88,
        "dance": 0.88,
        "waterfall": 0.893,
        "desert": 0.885,
        "field": 0.886,
        "train": 0.884,
        "bus": 0.89,
        "motorcycle": 0.901,
        "painting": 0.902,
        "statue": 0.887,
        "fireworks": 0.899,
        "halloween": 0.904,
    }
    video_tag_thresholds = {
        "dog": 0.923,
        "cat": 0.9,
        "horse": 0.889,
        "beach": 0.901,
        "mountain": 0.905,
        "snow": 0.888,
        "sea": 0.896,
        "forest": 0.902,
        "lake": 0.892,
        "sunset": 0.906,
        "flowers": 0.901,
        "garden": 0.897,
        "car": 0.925,
        "boat": 0.882,
        "bicycle": 0.914,
        "cake": 0.894,
        "cocktail": 0.9,
        "wedding": 0.89,
        "christmas": 0.895,
        "skiing": 0.872,
        "swimming pool": 0.885,
        "document": 0.901,
        "food": 0.906,
        "dessert": 0.909,
        "ice cream": 0.878,
        "drinks": 0.913,
        "pizza": 0.89,
        "barbecue": 0.882,
        "church": 0.889,
        "castle": 0.887,
        "animals": 0.909,
        "fish": 0.886,
        "butterfly": 0.894,
        "soccer": 0.893,
        "tennis": 0.896,
        "surfing": 0.893,
        "underwater": 0.882,
        "dance": 0.887,
        "waterfall": 0.89,
        "desert": 0.882,
        "field": 0.891,
        "train": 0.896,
        "bus": 0.896,
        "motorcycle": 0.904,
        "painting": 0.907,
        "statue": 0.885,
        "fireworks": 0.898,
        "halloween": 0.899,
    }


class JinaClipV1Backend(LocalBackend):
    """Jina CLIP v1 (2024, Apache-2.0): a CLIP-style model whose text encoder
    reads long descriptions as well as short queries. English only."""

    key = "jina_clip_v1"
    label = "Jina CLIP v1"
    dims = 768
    image_encoder = Encoder(
        "jinaai/jina-clip-v1",
        "jinaai/jina-clip-v1",
        "onnx/vision_model.onnx",
        image=True,
    )
    text_encoder = Encoder(
        "jinaai/jina-clip-v1",
        "jinaai/jina-clip-v1",
        "onnx/text_model.onnx",
        image=False,
    )
    # Calibrated like CLIP's.
    similar_max_distance = 0.3
    duplicate_max_distance = 0.085
    description_max_distance = 0.89
    # On the face bench's libraries, 29% of the torsos with a named person
    # nearby get a suggestion, right 98% of the time (93% on the smaller
    # libraries alone).
    appearance_max_distance = 0.14
    appearance_margin = 0.08
    tag_thresholds = {
        "dog": 0.889,
        "cat": 0.84,
        "horse": 0.816,
        "beach": 0.834,
        "mountain": 0.854,
        "snow": 0.865,
        "forest": 0.829,
        "lake": 0.849,
        "sunset": 0.828,
        "flowers": 0.883,
        "garden": 0.843,
        "car": 0.875,
        "boat": 0.822,
        "airplane": 0.811,
        "bicycle": 0.837,
        "cake": 0.838,
        "cocktail": 0.818,
        "selfie": 0.815,
        "wedding": 0.848,
        "skiing": 0.837,
        "swimming pool": 0.818,
        "screenshot": 0.863,
        "document": 0.853,
        "food": 0.894,
        "dessert": 0.86,
        "ice cream": 0.832,
        "pizza": 0.825,
        "barbecue": 0.78,
        "church": 0.843,
        "castle": 0.839,
        "fish": 0.83,
        "butterfly": 0.812,
        "soccer": 0.833,
        "tennis": 0.86,
        "surfing": 0.82,
        "dance": 0.849,
        "playground": 0.825,
        "waterfall": 0.81,
        "desert": 0.819,
        "train": 0.863,
        "bus": 0.846,
        "motorcycle": 0.809,
        "statue": 0.809,
        "fireworks": 0.818,
        "halloween": 0.853,
    }
    video_tag_thresholds = {
        "dog": 0.887,
        "cat": 0.843,
        "horse": 0.821,
        "beach": 0.844,
        "mountain": 0.849,
        "snow": 0.852,
        "forest": 0.823,
        "lake": 0.858,
        "sunset": 0.828,
        "flowers": 0.868,
        "garden": 0.855,
        "car": 0.878,
        "boat": 0.83,
        "bicycle": 0.841,
        "cake": 0.828,
        "cocktail": 0.817,
        "selfie": 0.804,
        "wedding": 0.841,
        "skiing": 0.837,
        "document": 0.844,
        "food": 0.889,
        "dessert": 0.855,
        "ice cream": 0.828,
        "pizza": 0.806,
        "barbecue": 0.784,
        "church": 0.851,
        "castle": 0.865,
        "fish": 0.835,
        "butterfly": 0.814,
        "soccer": 0.821,
        "tennis": 0.862,
        "surfing": 0.836,
        "dance": 0.853,
        "playground": 0.842,
        "waterfall": 0.814,
        "desert": 0.812,
        "train": 0.854,
        "bus": 0.857,
        "motorcycle": 0.817,
        "statue": 0.83,
        "fireworks": 0.817,
        "halloween": 0.869,
    }
