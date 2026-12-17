import json
import os
import random
import signal
import subprocess
from datetime import datetime
from pathlib import Path
from threading import current_thread, main_thread

from pydantic import ValidationError

from wra.analyzer.analyzer import HTMLAnalyzer
from wra.analyzer.vision import VisionAnalyzer
from wra.browser.evaluator import BrowserEvaluator
from wra.core.config import load_config
from wra.core.inputs import discover
from wra.core.iteration import IterationEngine
from wra.core.models import WRAConfig
from wra.core.preparation import InputPreparer
from wra.core.publication import RUN_STATE_ENV
from wra.creator.creator import Creator
from wra.designer.planner import DesignPlanner
from wra.designer.recovery import RecoveryPolicy as DesignRecoveryPolicy
from wra.designer.site_plan import SitePlanner
from wra.evaluator.llm import LLMEvaluator
from wra.evaluator.visual_check import VisualInspector
from wra.generator.generator import HTMLGenerator
from wra.generator.page_render import configure_preview_localization
from wra.generator.recovery import RecoveryPolicy as GeneratorRecoveryPolicy
from wra.llm.model_selector import ModelSelector
from wra.llm.preflight import active_model_pools, configured_model_names, ensure_browser_available, ensure_models_available
from wra.llm.vision_capability import warn_if_vision_missing
from wra.refiner.refiner import HTMLRefiner
from wra.llm.ollama import OllamaClient, redact_url
from wra.llm.role_options import RoleOptionsClient
from wra.utils.logging import configure_logging, get_logger

logger = get_logger(__name__)
INPUT_DIR = Path("input")
OUTPUT_ROOT = Path("output")


def create_run_directory() -> Path:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("run_%Y%m%d_%H%M%S")
    for suffix in ["", *(f"_{number}" for number in range(1, 100))]:
        run_dir = OUTPUT_ROOT / f"{timestamp}{suffix}"
        try:
            run_dir.mkdir(exist_ok=False)
        except FileExistsError:
            continue
        return run_dir
    raise FileExistsError(f"no free run directory for {timestamp}")


def _role_client(llm_client, pool, role: str):
    return RoleOptionsClient(llm_client, pool, role) if pool else llm_client


def build_vision_analyzer(config: WRAConfig, llm_client) -> VisionAnalyzer | None:
    """Build the media vision analyzer, or none when it is off or unconfigured."""
    if not config.input.vision.enabled:
        logger.info("Vision analysis disabled by config")
        return None
    if not config.models.vision:
        logger.warning("Vision analysis requested but models.vision is empty: skipping media vision")
        return None
    spec = ModelSelector.select(config.models.vision, "vision")
    logger.info("Vision model selected: %s think=%s timeout=%s", spec.name, spec.think, spec.timeout)
    num_ctx = config.models.single.num_ctx if config.models.single.enabled and "vision" not in config.models.single.exclude_roles else None
    llm_options = {**config.ollama.as_dict(), **spec.as_dict()}
    return VisionAnalyzer(llm_client=llm_client, model=spec.name, config=config.input.vision, think=spec.think, timeout=spec.timeout, num_ctx=num_ctx, llm_options=llm_options)


def build_visual_inspector(config: WRAConfig, llm_client) -> VisualInspector:
    if config.models.single.enabled and "evaluator" not in config.models.single.exclude_roles and config.models.single.num_ctx is not None:
        return VisualInspector(llm_client, num_ctx=config.models.single.num_ctx, screenshot_max_pixels=config.browser.evaluation_max_pixels)
    return VisualInspector(llm_client, screenshot_max_pixels=config.browser.evaluation_max_pixels)


def build_site_planner(config: WRAConfig, llm_client) -> SitePlanner | None:
    """Build the site restructurer, which only `madmax` multi-page runs use."""
    if config.content.freedom != "madmax" or config.input.mode == "entry":
        return None
    spec = ModelSelector.select(config.models.designer, "designer")
    logger.info("Site planner model selected: %s", spec.name)
    return SitePlanner(llm_client=llm_client, model=spec.name, max_retries=config.recovery.max_retries, think=spec.think, timeout=spec.timeout, min_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx)


def build_creator(config: WRAConfig, llm_client) -> Creator:
    """Build the stage that writes a site's content when there is none to read."""
    models = config.models.creator or config.models.designer
    spec = ModelSelector.select(models, "creator")
    logger.info("Creator model selected: %s max_pages=%d", spec.name, config.creator.max_pages)
    return Creator(llm_client=llm_client, model=spec.name, max_pages=config.creator.max_pages, max_retries=config.recovery.max_retries, think=spec.think, timeout=spec.timeout, min_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx)


def build_refiner(config: WRAConfig, llm_client) -> HTMLRefiner | None:
    """Build the stage that edits the best page toward its weakest dimensions."""
    if config.pipeline.revision.mode not in ("auto", "refine"):
        return None
    spec = ModelSelector.select(config.models.refiner or config.models.generator, "refiner")
    logger.info("Refiner model selected: %s weakest=%d", spec.name, config.pipeline.revision.weakest_dimensions)
    return HTMLRefiner(llm_client=llm_client, model=spec.name, max_retries=config.recovery.max_retries, weakest=config.pipeline.revision.weakest_dimensions, think=spec.think, timeout=spec.timeout, min_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx, output_headroom_tokens=config.recovery.generator_output_headroom_tokens, content_freedom=config.content.freedom)


def creating_config(config: WRAConfig) -> WRAConfig:
    """Content freedom is meaningless when the content is being written here.

    Every level below `madmax` asks the pipeline to preserve a source that does
    not exist, and the stricter ones demand coverage of collections the brief
    never filled. The identity gate still applies: what the creator decided is
    what the finished page must say.
    """
    if config.content.freedom == "madmax":
        return config
    logger.info("Creating from a brief: content freedom '%s' -> 'madmax'", config.content.freedom)
    return config.model_copy(update={"content": config.content.model_copy(update={"freedom": "madmax"})})


def main() -> None:
    stop_signal = signal.SIGTERM if os.name == "posix" else getattr(signal, "SIGBREAK", None)
    handle_stop = stop_signal is not None and current_thread() is main_thread()
    previous_stop = signal.signal(stop_signal, signal.default_int_handler) if handle_stop else None
    try:
        _run()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        logger.error("Interrupted by user")
        raise SystemExit(130)
    except (FileNotFoundError, ValueError, RuntimeError, ValidationError) as exc:
        logger.error("WRA failed: %s", exc)
        logger.debug("WRA failure traceback", exc_info=True)
        raise SystemExit(1)
    except Exception as exc:
        logger.error("WRA failed: %s", exc)
        logger.debug("WRA failure traceback", exc_info=True)
        raise SystemExit(1)
    finally:
        if handle_stop:
            signal.signal(stop_signal, previous_stop)


def _resolve_seed(seed: int | str | None) -> int | None:
    if seed == "random":
        return random.SystemRandom().randrange(2**31)
    return seed


def source_revision() -> dict | None:
    repo = Path(__file__).resolve().parent
    try:
        commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {"commit": commit, "dirty": bool(status.strip())}


def _run() -> None:
    config = load_config()
    configure_logging(level=config.logging.level, console_level=config.logging.console_level, log_dir=config.logging.directory)
    # INPUT_DIR is the default location; config.input.directory overrides it.
    configured = Path(config.input.directory)
    input_dir = INPUT_DIR if configured == Path("input") else configured
    logger.info("WRA starting")
    revision = source_revision()
    if revision is None:
        logger.info("Source revision: unknown (not a git checkout)")
    else:
        logger.info("Source revision: %s%s", revision["commit"], " (uncommitted changes)" if revision["dirty"] else "")
    logger.info("Input: %s (mode=%s)", input_dir, config.input.mode)
    logger.info("Ollama endpoint: %s", redact_url(config.ollama.base_url))
    logger.info("Content freedom: %s", config.content.freedom)
    if config.models.single.enabled:
        logger.info("Single-model mode: every role runs on %s", config.models.single.name)
        if config.models.single.num_ctx is None:
            logger.info("Single-model mode: num_ctx is unpinned, so the window is still sized per prompt")
        else:
            logger.info("Single-model mode: num_ctx pinned to %d for every request", config.models.single.num_ctx)
        if config.input.vision.enabled and "vision" not in config.models.single.exclude_roles:
            logger.warning("Single-model mode: %s also serves as the vision model, so it must be multimodal", config.models.single.name)
    if not input_dir.is_dir():
        logger.error("Input directory not found: %s", input_dir)
        raise FileNotFoundError(f"Input directory not found: {input_dir}")
    bundle = discover(input_dir, entry=config.input.entry, asset_directory=config.input.asset_directory)
    if bundle.creates:
        logger.info("No source page found: creating a site from the brief (%d chars)", len(bundle.brief))
        config = creating_config(config)

    seed = _resolve_seed(config.ollama.seed)
    logger.info("LLM sampling: %s seed=%s", config.ollama.as_dict(), seed)
    llm_client = OllamaClient(config.ollama.base_url, keep_alive=config.ollama.keep_alive, default_options=config.ollama.as_dict(), seed=seed)
    role_clients = {
        role: _role_client(llm_client, pool, role)
        for role, pool in active_model_pools(config, creates=bundle.creates).items()
    }
    ensure_models_available(config.ollama.base_url, configured_model_names(config, creates=bundle.creates))
    if config.browser.enabled:
        ensure_browser_available()
    warn_if_vision_missing(config.ollama.base_url, "evaluator", [model.name for model in config.models.evaluator], keep_alive=config.ollama.keep_alive)
    if config.input.vision.enabled and config.models.vision:
        warn_if_vision_missing(config.ollama.base_url, "vision", [model.name for model in config.models.vision], keep_alive=config.ollama.keep_alive)
    design_recovery_policy = DesignRecoveryPolicy(max_retries=config.recovery.max_retries, initial_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx, growth_power=config.recovery.growth_power, output_headroom_tokens=config.recovery.designer_output_headroom_tokens)
    generator_recovery_policy = GeneratorRecoveryPolicy(max_retries=config.recovery.max_retries, initial_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx, growth_power=config.recovery.growth_power, output_headroom_tokens=config.recovery.generator_output_headroom_tokens)

    analyzer = None
    if not bundle.creates:
        analyzer_model = ModelSelector.select(config.models.analyzer, "analyzer")
        analyzer = HTMLAnalyzer(llm_client=role_clients["analyzer"], analyzer_model=analyzer_model.name, analyzer_think=analyzer_model.think, analyzer_timeout=analyzer_model.timeout, semantic_max_retries=config.recovery.max_retries, min_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx)
    designer = DesignPlanner(llm_client=role_clients["designer"], designer_model="", frameworks=config.frameworks, recovery_policy=design_recovery_policy, content_freedom=config.content.freedom)
    generator = HTMLGenerator(llm_client=role_clients["generator"], generator_model="", frameworks=config.frameworks, recovery_policy=generator_recovery_policy, content_freedom=config.content.freedom)
    evaluator = LLMEvaluator(llm_client=role_clients["evaluator"], model="", min_num_ctx=config.recovery.initial_num_ctx, max_num_ctx=config.recovery.max_num_ctx, ceiling_num_ctx=config.recovery.initial_ceiling_num_ctx, max_retries=config.recovery.max_retries, content_freedom=config.content.freedom, growth_power=config.recovery.growth_power, screenshot_max_pixels=config.browser.evaluation_max_pixels)
    browser_evaluator = BrowserEvaluator(config.browser, frameworks=config.frameworks) if config.browser.enabled else None
    if config.browser.enabled:
        configure_preview_localization(config.frameworks, config.browser.localize_web_fonts)
    visual_inspector = build_visual_inspector(config, role_clients["evaluator"]) if config.browser.enabled and config.browser.screenshot and config.browser.visual_inspection else None
    vision_analyzer = build_vision_analyzer(config, role_clients.get("vision"))

    run_dir = create_run_directory()
    if marker := os.environ.get(RUN_STATE_ENV):
        Path(marker).write_text(str(run_dir.resolve()), encoding="utf-8")
    logger.info("Run directory: %s", run_dir)
    snapshot = {**config.model_dump(mode="json", exclude={"viewer": {"admin": {"password"}}}), "resolved_seed": seed, "source_revision": revision}
    snapshot["ollama"]["base_url"] = redact_url(config.ollama.base_url)
    (run_dir / "config.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    preparer = InputPreparer(config=config, analyzer=analyzer, vision_analyzer=vision_analyzer, site_planner=build_site_planner(config, role_clients["designer"]), creator=build_creator(config, role_clients["creator"]) if bundle.creates else None)
    pages = preparer.prepare(bundle, run_dir)
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=evaluator, browser_evaluator=browser_evaluator, refiner=build_refiner(config, role_clients.get("refiner")), visual_inspector=visual_inspector)
    results = engine.run_pages(pages)
    if not results:
        logger.error("No pages were produced to redesign: %s", input_dir)
        raise RuntimeError(f"No pages were produced from {input_dir}; nothing for the iteration loop to finalize")
    for result in results[:-1]:
        logger.info("Page finished: slug=%s final=%s score=%s", result.slug, result.final_path, f"{result.evaluation.overall_score:.1f}" if result.evaluation else "n/a")
    result = results[-1]

    logger.info("Generated HTML written to %s", result.html_path or "memory")
    logger.info("HTML validation: %s", "PASS" if result.validation.valid else "FAIL")
    if result.validation.errors:
        for error in result.validation.errors:
            logger.error("HTML validation error: %s", error)
    for warning in result.validation.warnings:
        logger.warning("HTML validation warning: %s", warning)
    if result.browser.enabled:
        logger.info("Browser evaluation completed for %d viewport(s)", len(result.browser.viewports))
    if result.evaluation is not None:
        logger.info("Evaluation score: %.1f", result.evaluation.overall_score)
        logger.info("Evaluation summary: %s", result.evaluation.summary)
    logger.info("Validation result written to %s", result.validation_path or "memory")
    logger.info("Final HTML written to %s", result.final_path)
    finalized = {finished.slug for finished in results}
    lost = {slug: message for slug, message in engine.failed_pages.items() if slug not in finalized}
    for slug, message in engine.failed_pages.items():
        if slug in finalized:
            logger.warning("Page '%s' failed mid-run; its best earlier result was kept: %s", slug, message)
    if lost:
        for slug, message in lost.items():
            logger.error("Page '%s' failed and produced no result: %s", slug, message)
        logger.error("WRA finished with %d failed page(s) (%s); links to them are broken", len(lost), ", ".join(lost))
        raise SystemExit(1)
    if engine.failed_pages:
        logger.warning("WRA finished with %d page(s) stopped early (%s); the last finalized iteration of each was kept", len(engine.failed_pages), ", ".join(engine.failed_pages))
    else:
        logger.info("WRA finished")


if __name__ == "__main__":
    main()
