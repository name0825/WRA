import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from wra.analyzer.vision import VisionAnalyzer
from wra.core.models import AssetInfo, VisionConfig


class RecordingClient:
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate(self, prompt, model, options=None, images=None, *, think=None, format=None, timeout=None):
        self.calls.append({"prompt": prompt, "model": model, "images": images, "format": format, "options": options})
        return self.response


INSIGHT = json.dumps({
    "subject": "CNC end mill close-up",
    "mood": ["industrial", "metallic", "dark"],
    "role": "product",
    "has_text": False,
    "text": None,
})

IMPRESSION = json.dumps({
    "mood": ["corporate", "dense", "flat"],
    "density": "tight, little whitespace",
    "layout": "Centered single column with stacked cards.",
    "strengths": ["clear product photography"],
    "weaknesses": ["weak typographic hierarchy", "low contrast"],
})


def _analyzer(tmp_path: Path, client, **overrides) -> VisionAnalyzer:
    settings = {"cache_directory": str(tmp_path / "cache"), **overrides}
    return VisionAnalyzer(llm_client=client, model="test-vlm", config=VisionConfig(**settings))


def _image(tmp_path: Path, name: str, size: int = 8192) -> Path:
    path = tmp_path / name
    Image.new("RGB", (8 + size % 1000, 8), "red").save(path, format="PNG")
    return path


def test_selects_only_images_worth_a_call(tmp_path: Path) -> None:
    analyzer = _analyzer(tmp_path, RecordingClient(INSIGHT), max_images=2)
    assets = [
        AssetInfo(path="assets/big.png", kind="image", bytes=90000, width=1600, height=900),
        AssetInfo(path="assets/mid.png", kind="image", bytes=50000, width=800, height=600),
        AssetInfo(path="assets/tiny.png", kind="image", bytes=100, width=16, height=16),
        AssetInfo(path="assets/icon.png", kind="image", bytes=9000, width=32, height=32),
        AssetInfo(path="assets/site.css", kind="css", bytes=90000),
    ]
    selected = [asset.path for asset in analyzer.select_images(assets)]
    assert selected == ["assets/big.png", "assets/mid.png"]


def test_skips_formats_the_model_cannot_decode(tmp_path: Path) -> None:
    """ICO and SVG only ever buy a 400 from Ollama."""
    analyzer = _analyzer(tmp_path, RecordingClient(INSIGHT))
    assets = [
        AssetInfo(path="assets/Logo_64.ico", kind="image", bytes=90000, width=64, height=64),
        AssetInfo(path="assets/diagram.svg", kind="image", bytes=90000, width=800, height=600),
        AssetInfo(path="assets/photo.png", kind="image", bytes=90000, width=800, height=600),
    ]
    assert [asset.path for asset in analyzer.select_images(assets)] == ["assets/photo.png"]


def test_concurrent_analysis_covers_every_image(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client, concurrency=4, cache_directory="")
    assets = [AssetInfo(path=f"assets/photo{index}.png", kind="image", bytes=90000, width=800, height=600) for index in range(6)]
    paths = {asset.path: _image(tmp_path, Path(asset.path).name, size=8192 + index) for index, asset in enumerate(assets)}
    analyzer.analyze_assets(assets, paths)

    assert all(asset.vision is not None for asset in assets)
    assert len(client.calls) == 6


def test_concurrent_analysis_isolates_one_failure(tmp_path: Path) -> None:
    class OneBadImage(RecordingClient):
        def generate(self, prompt, model, options=None, images=None, *, think=None, format=None, timeout=None):
            if images and Image.open(io.BytesIO(images[0])).width == 8 + (8192 + 2) % 1000:
                raise RuntimeError("Failed to load image or audio file")
            return self.response

    analyzer = _analyzer(tmp_path, OneBadImage(INSIGHT), concurrency=4, cache_directory="")
    assets = [AssetInfo(path=f"assets/photo{index}.png", kind="image", bytes=90000, width=800, height=600) for index in range(4)]
    paths = {asset.path: _image(tmp_path, Path(asset.path).name, size=8192 + index) for index, asset in enumerate(assets)}
    analyzer.analyze_assets(assets, paths)

    analysed = [asset.path for asset in assets if asset.vision is not None]
    assert analysed == ["assets/photo0.png", "assets/photo1.png", "assets/photo3.png"]


def test_attaches_insight_to_the_asset(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    asset = AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)
    analyzer.analyze_assets([asset], {"assets/hero.png": _image(tmp_path, "hero.png")})

    assert asset.vision is not None
    assert asset.vision.role == "product"
    assert asset.vision.mood == ["industrial", "metallic", "dark"]
    assert len(client.calls) == 1
    # A schema, not the bare "json" grammar, and the insight one at that.
    assert isinstance(client.calls[0]["format"], dict)
    assert client.calls[0]["format"]["title"] == "VisionInsight"


def test_a_failing_image_does_not_break_the_run(tmp_path: Path) -> None:
    class Failing(RecordingClient):
        def generate(self, *args, **kwargs):
            raise RuntimeError("model unavailable")

    analyzer = _analyzer(tmp_path, Failing(""))
    asset = AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)
    analyzer.analyze_assets([asset], {"assets/hero.png": _image(tmp_path, "hero.png")})
    assert asset.vision is None
    assert asset.width == 1600


def test_cache_prevents_a_second_call_for_the_same_file(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    path = _image(tmp_path, "hero.png")
    for _ in range(2):
        analyzer = _analyzer(tmp_path, client)
        asset = AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)
        analyzer.analyze_assets([asset], {"assets/hero.png": path})
        assert asset.vision is not None
    assert len(client.calls) == 1


def test_cache_key_changes_with_llm_options_only_when_present(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    path = _image(tmp_path, "hero.png")
    config = VisionConfig(cache_directory=str(tmp_path / "cache"))

    def run(**kwargs) -> None:
        analyzer = VisionAnalyzer(llm_client=client, model="test-vlm", config=config, **kwargs)
        analyzer.analyze_assets([AssetInfo(path="a.png", kind="image", bytes=90000, width=1600, height=900)], {"a.png": path})

    run()
    run(llm_options={})
    assert len(client.calls) == 1
    run(llm_options={"temperature": 0.2, "top_p": 0.8})
    run(llm_options={"top_p": 0.8, "temperature": 0.2})
    assert len(client.calls) == 2
    run(llm_options={"temperature": 0.3, "top_p": 0.8})
    assert len(client.calls) == 3


def test_cache_key_includes_num_ctx_only_when_pinned(tmp_path: Path) -> None:
    path = _image(tmp_path, "hero.png")
    config = VisionConfig(cache_directory=str(tmp_path / "cache"))

    def key(**kwargs) -> str:
        return VisionAnalyzer(llm_client=RecordingClient(INSIGHT), model="test-vlm", config=config, **kwargs)._cache_path("p", path).name

    unpinned = hashlib.sha256(path.read_bytes() + b"test-vlm" + b"p").hexdigest()
    assert key() == f"{unpinned}.json"
    assert key(num_ctx=None) == key()
    assert key(num_ctx=8192) != key(num_ctx=32768)
    assert key(num_ctx=8192) != key()


def test_page_impression_is_capped(tmp_path: Path) -> None:
    client = RecordingClient(IMPRESSION)
    analyzer = _analyzer(tmp_path, client)
    impression = analyzer.analyze_page(_image(tmp_path, "source.png"))
    # analyze_page and _analyze_one share _request but not their schema.
    assert client.calls[0]["format"]["title"] == "PageImpression"
    assert impression is not None
    assert impression.weaknesses == ["weak typographic hierarchy", "low contrast"]
    assert len(impression.mood) <= 5


def test_vision_request_carries_the_pinned_num_ctx(tmp_path: Path) -> None:
    client = RecordingClient(IMPRESSION)
    analyzer = VisionAnalyzer(llm_client=client, model="test-vlm", config=VisionConfig(cache_directory=str(tmp_path / "cache")), num_ctx=32768)
    analyzer.analyze_page(_image(tmp_path, "source.png"))
    assert client.calls[0]["options"] == {"num_ctx": 32768}


def test_vision_request_without_a_pinned_num_ctx_sends_no_options(tmp_path: Path) -> None:
    client = RecordingClient(IMPRESSION)
    _analyzer(tmp_path, client).analyze_page(_image(tmp_path, "source.png"))
    assert client.calls[0]["options"] is None


def test_malformed_response_yields_no_impression(tmp_path: Path) -> None:
    analyzer = _analyzer(tmp_path, RecordingClient("not json at all"))
    assert analyzer.analyze_page(_image(tmp_path, "source.png")) is None


def test_source_screenshot_goes_through_the_browser_guard(tmp_path: Path, monkeypatch) -> None:
    import sys
    import types
    from contextlib import contextmanager

    from wra.analyzer import vision
    from wra.browser.models import BrowserConfig

    seen: dict = {}

    class FakePage:
        def goto(self, url, **kwargs):
            seen["url"] = url

        def wait_for_load_state(self, *args, **kwargs):
            pass

        def screenshot(self, path, **kwargs):
            Path(path).write_bytes(b"png")

    class FakeContext:
        def new_page(self):
            seen["guarded_before_page"] = "root" in seen
            return FakePage()

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **kwargs):
            seen["viewport"] = kwargs.get("viewport")
            return FakeContext()

        def close(self):
            pass

    @contextmanager
    def fake_sync_playwright():
        yield object()

    fake_module = types.ModuleType("playwright.sync_api")
    fake_module.sync_playwright = fake_sync_playwright
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)
    monkeypatch.setattr(vision, "launch_guarded", lambda playwright: seen.setdefault("launched", True) and FakeBrowser())
    monkeypatch.setattr(vision, "guard_context", lambda context, root: seen.__setitem__("root", root))

    result = vision.render_source_page("<p>x</p>", tmp_path, tmp_path / "out" / "source.png", BrowserConfig(), reveal_animations=False)

    assert result == tmp_path / "out" / "source.png"
    assert seen["launched"] is True
    assert seen["root"] == tmp_path.resolve()
    assert seen["guarded_before_page"] is True
    assert seen["viewport"] is not None
    assert Path(seen["url"]).name.startswith(vision.SOURCE_PREVIEW_PREFIX)
    assert list(tmp_path.glob(vision.SOURCE_PREVIEW_PREFIX + "*")) == []


def test_source_preview_never_touches_a_preexisting_file_or_link(tmp_path: Path, monkeypatch) -> None:
    import os
    import sys
    import types
    from contextlib import contextmanager

    from wra.analyzer import vision
    from wra.browser.models import BrowserConfig

    victim = tmp_path / "victim.txt"
    victim.write_text("precious", encoding="utf-8")
    planted = tmp_path / ".source_preview.html"
    try:
        os.link(victim, planted)
    except OSError:
        planted.write_text("precious", encoding="utf-8")
    seen: dict = {}

    class FakePage:
        def goto(self, url, **kwargs):
            seen["url"] = url

        def wait_for_load_state(self, *args, **kwargs):
            pass

        def screenshot(self, path, **kwargs):
            Path(path).write_bytes(b"png")

    class FakeContext:
        def new_page(self):
            return FakePage()

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    @contextmanager
    def fake_sync_playwright():
        yield object()

    fake_module = types.ModuleType("playwright.sync_api")
    fake_module.sync_playwright = fake_sync_playwright
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)
    monkeypatch.setattr(vision, "launch_guarded", lambda playwright: FakeBrowser())
    monkeypatch.setattr(vision, "guard_context", lambda context, root: None)

    vision.render_source_page("<p>attacker</p>", tmp_path, tmp_path / "out.png", BrowserConfig(), reveal_animations=False)

    assert victim.read_text(encoding="utf-8") == "precious"
    assert planted.read_text(encoding="utf-8") == "precious"
    assert Path(seen["url"]).name != planted.name
    assert sorted(path.name for path in tmp_path.glob(".source_preview*")) == [planted.name]


def test_a_non_image_with_an_image_suffix_is_never_sent(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    fake = tmp_path / "photo.jpg"
    fake.write_text("secret = hunter2\n" * 1000, encoding="utf-8")
    asset = AssetInfo(path="assets/photo.jpg", kind="image", bytes=fake.stat().st_size)
    analyzer.analyze_assets([asset], {"assets/photo.jpg": fake})
    assert client.calls == []
    assert asset.vision is None


def test_a_real_image_is_still_sent(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    asset = AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)
    analyzer.analyze_assets([asset], {"assets/hero.png": _image(tmp_path, "hero.png")})
    assert len(client.calls) == 1


def test_a_forged_png_header_with_trailing_secret_is_not_sent(tmp_path: Path) -> None:
    import struct

    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    forged = tmp_path / "photo.png"
    forged.write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 800, 600) + b"\x08\x02\x00\x00\x00" + b"secret = hunter2\n" * 1000)
    asset = AssetInfo(path="assets/photo.png", kind="image", bytes=forged.stat().st_size)
    analyzer.analyze_assets([asset], {"assets/photo.png": forged})
    assert client.calls == []
    assert asset.vision is None


def test_trailing_data_after_a_real_image_never_leaves(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    path = _image(tmp_path, "hero.png")
    path.write_bytes(path.read_bytes() + b"secret = hunter2\n" * 1000)
    asset = AssetInfo(path="assets/hero.png", kind="image", bytes=path.stat().st_size)
    analyzer.analyze_assets([asset], {"assets/hero.png": path})
    assert len(client.calls) == 1
    sent = client.calls[0]["images"][0]
    assert isinstance(sent, bytes)
    assert b"hunter2" not in sent
    assert sent[:8] == b"\x89PNG\r\n\x1a\n"


def test_an_oversized_canvas_is_skipped_without_being_decoded(tmp_path: Path, monkeypatch) -> None:
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    huge = tmp_path / "huge.png"
    header = struct.pack(">IIBBBBB", 13000, 13000, 8, 0, 0, 0, 0)
    huge.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b""))
    loads = []
    original_load = Image.Image.load
    monkeypatch.setattr(Image.Image, "load", lambda self, *args, **kwargs: (loads.append(1), original_load(self, *args, **kwargs))[1])
    client = RecordingClient(INSIGHT)
    analyzer = _analyzer(tmp_path, client)
    asset = AssetInfo(path="assets/huge.png", kind="image", bytes=90000)
    analyzer.analyze_assets([asset], {"assets/huge.png": huge})
    assert loads == []
    assert client.calls == []
    assert asset.vision is None


def test_a_cache_file_that_is_not_an_object_is_a_miss(tmp_path: Path) -> None:
    client = RecordingClient(INSIGHT)
    path = _image(tmp_path, "hero.png")
    analyzer = _analyzer(tmp_path, client)
    analyzer.analyze_assets([AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)], {"assets/hero.png": path})
    cached = next((tmp_path / "cache").rglob("*.json"))
    cached.write_text("[1, 2]", encoding="utf-8")

    asset = AssetInfo(path="assets/hero.png", kind="image", bytes=90000, width=1600, height=900)
    _analyzer(tmp_path, client).analyze_assets([asset], {"assets/hero.png": path})
    assert asset.vision is not None
    assert len(client.calls) == 2
