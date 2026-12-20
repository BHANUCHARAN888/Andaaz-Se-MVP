"""Deterministic local demo generators used when LOCAL_DEMO_MODE=true.

All simulated outputs are explicitly labeled as local demo placeholders and
never claim to have been extracted from the uploaded video or audio.
"""

from __future__ import annotations

from typing import Any

from app.schemas.recipe_generation import IngredientDraft, RecipeDraft, StepDraft
from app.schemas.visual_analysis import VisualObservation

DEMO_VISUAL_MODEL_ID = "local-demo-visual-v1"
DEMO_RECIPE_MODEL_ID = "local-demo-recipe-v1"
DEMO_TRANSCRIPT_PREFIX = "[LOCAL DEMO MODE — simulated transcript, not extracted from uploaded audio]"
DEMO_VISUAL_UNCERTAINTY = (
    "Simulated local demo observation; not generated from actual video frame content."
)
DEMO_STEP_UNCERTAINTY = (
    "Simulated local demo step; not derived from real AI analysis of the uploaded video."
)
MIXED_DEMO_STEP_UNCERTAINTY = (
    "Visual analysis used simulated demo placeholders and did not inspect video frames; step relies only on spoken transcription."
)


def is_demo_transcript_segment(segment: dict[str, Any]) -> bool:
    """Return True when a transcript segment is marked as a local demo placeholder."""
    if segment.get("source") == "user_provided":
        return False
    text = str(segment.get("text") or "").strip()
    return text.startswith("[Demo simulated speech]")


def is_demo_visual_observation(item: dict[str, Any]) -> bool:
    """Return True when a visual observation item is marked as a local demo placeholder."""
    observation = item.get("observation") or {}
    if observation.get("uncertainty") == DEMO_VISUAL_UNCERTAINTY:
        return True
    action = str(observation.get("action") or "").strip()
    return action.startswith("[Demo simulated observation]")

_DEMO_SPEECH_TEMPLATES: tuple[str, ...] = (
    "[Demo simulated speech] Let us start by grating fresh carrot and warming thoda sa ghee in a heavy pan.",
    "[Demo simulated speech] Keep stirring the carrot on medium heat until it softens and turns glossy.",
    "[Demo simulated speech] Pour in milk, add crushed cardamom, and let the mixture simmer gently.",
)

_DEMO_VISUAL_STAGES: tuple[dict[str, Any], ...] = (
    {
        "action": "[Demo simulated observation] Preparing carrot and warming ghee in a pan",
        "visible_ingredients": ["carrot", "ghee"],
        "visual_state": "[Demo simulated state] Placeholder pan setup (not inspected from video frame)",
        "texture_changes": ["[Demo] starting to soften"],
        "visual_cue": "[Demo simulated cue] Placeholder carrot and ghee preparation cue",
    },
    {
        "action": "[Demo simulated observation] Stirring softened carrot mixture in pan",
        "visible_ingredients": ["carrot", "ghee"],
        "visual_state": "[Demo simulated state] Placeholder glossy mixture (not inspected from video frame)",
        "texture_changes": ["[Demo] glossy appearance"],
        "visual_cue": "[Demo simulated cue] Placeholder stirring motion and glossy texture cue",
    },
    {
        "action": "[Demo simulated observation] Adding milk and cardamom to simmer",
        "visible_ingredients": ["milk", "carrot", "cardamom"],
        "visual_state": "[Demo simulated state] Placeholder simmering mixture (not inspected from video frame)",
        "texture_changes": ["[Demo] gentle simmer thickening"],
        "visual_cue": "[Demo simulated cue] Placeholder simmering liquid cue",
    },
)

_DEMO_STEP_ACTIONS: tuple[str, ...] = (
    "[Demo] Warm thoda sa ghee in a pan and add the prepared carrot.",
    "[Demo] Stir the carrot slowly until it softens and develops a glossy sheen.",
    "[Demo] Add milk and cardamom, then simmer gently until thickened.",
)


def _segment_windows(job_result: dict[str, Any] | None, count: int) -> list[tuple[float, float]]:
    result = job_result or {}
    video = result.get("video") or {}
    duration = video.get("duration_seconds")
    frames = result.get("frames") or []

    frame_times = [
        float(frame["timestamp_seconds"])
        for frame in frames
        if isinstance(frame, dict) and frame.get("timestamp_seconds") is not None
    ]
    max_time = float(duration) if isinstance(duration, (int, float)) and duration > 0 else 0.0
    if max_time <= 0.0 and frame_times:
        max_time = max(frame_times) + 2.0
    if max_time <= 0.0:
        max_time = float(count * 3)

    step = max(0.5, max_time / count)
    windows: list[tuple[float, float]] = []
    for index in range(count):
        start = round(index * step, 2)
        end = round(min(max_time, start + max(0.4, step * 0.85)), 2)
        if end <= start:
            end = round(start + 0.5, 2)
        windows.append((start, end))
    return windows


def build_demo_transcription(
    job_result: dict[str, Any] | None,
    requested_language_code: str | None = None,
    configured_language_code: str | None = None,
) -> dict[str, Any]:
    """Return a clearly marked simulated transcript aligned to the job duration."""
    language_code = requested_language_code or configured_language_code or "en-IN"
    windows = _segment_windows(job_result, len(_DEMO_SPEECH_TEMPLATES))
    segments = [
        {
            "text": text,
            "start_seconds": start,
            "end_seconds": end,
            "confidence": None,
            "language_code": language_code,
        }
        for text, (start, end) in zip(_DEMO_SPEECH_TEMPLATES, windows)
    ]
    full_text = f"{DEMO_TRANSCRIPT_PREFIX} " + " ".join(segment["text"] for segment in segments)
    return {
        "text": full_text,
        "segments": segments,
        "detected_languages": [
            {
                "language_code": language_code,
                "confidence": None,
                "demo": True,
            }
        ],
    }


def build_demo_visual_observation(
    timestamp_seconds: float,
    frame_index: int = 0,
) -> VisualObservation:
    """Return a schema-valid simulated visual observation for one sampled frame."""
    stage = _DEMO_VISUAL_STAGES[frame_index % len(_DEMO_VISUAL_STAGES)]
    return VisualObservation.model_validate(
        {
            "action": stage["action"],
            "visible_ingredients": list(stage["visible_ingredients"]),
            "visual_state": f"{stage['visual_state']} at {timestamp_seconds:.2f}s",
            "texture_changes": list(stage["texture_changes"]),
            "visual_evidence": [
                f"{stage['visual_cue']} (frame {timestamp_seconds:.2f}s; not extracted from video)"
            ],
            "confidence": None,
            "uncertainty": DEMO_VISUAL_UNCERTAINTY,
        }
    )


def _visual_content(observation: dict[str, Any]) -> str:
    return "; ".join(
        str(part)
        for part in [
            observation.get("action"),
            observation.get("visual_state"),
            *(observation.get("visible_ingredients") or []),
            *(observation.get("visual_evidence") or []),
        ]
        if part
    )


def build_demo_recipe_draft(
    transcript_segments: list[dict[str, Any]],
    observations: list[dict[str, Any]],
    context: dict[str, Any] | None = None,
    *,
    transcription_is_real: bool = False,
    visual_is_real: bool = False,
) -> RecipeDraft:
    """Build a RecipeDraft grounded strictly in the supplied segments and observations."""
    ctx = context or {}
    dish_name = (ctx.get("dish_name") or "").strip()
    language = (ctx.get("language") or "English").strip() or "English"

    speech_refs = [
        (f"speech:{index}", str(segment["text"]))
        for index, segment in enumerate(transcript_segments)
        if segment.get("text")
    ]
    visual_refs = [
        (f"visual:{index}", item.get("observation") or {})
        for index, item in enumerate(observations)
        if _visual_content(item.get("observation") or {})
    ]

    if not speech_refs and not visual_refs:
        raise ValueError("Demo recipe generation requires at least one speech or visual evidence item")

    if transcription_is_real and not visual_is_real:
        # Never inject hardcoded demo visual ingredients or actions when genuine speech exists.
        spoken_steps = [
            StepDraft(
                instruction=f"[Demo · spoken step] {s_text}"[:1200],
                evidence_refs=[s_ref],
                confidence=None,
                uncertainty=MIXED_DEMO_STEP_UNCERTAINTY,
            )
            for s_ref, s_text in speech_refs[:80]
        ]
        return RecipeDraft.model_validate(
            {
                "title": dish_name or "Spoken Recipe Draft (Demo Visual Mode)",
                "description": (
                    f"LOCAL DEMO MODE ({language}): Visual analysis used simulated demo placeholders "
                    "(not inspected from video frames), and recipe generation used demo mode; "
                    "spoken phrases come from real Faster-Whisper transcription."
                ),
                "ingredients": [],
                "steps": [step.model_dump() for step in spoken_steps],
            }
        )

    active_speech_refs = speech_refs if (transcription_is_real or not visual_is_real) else []

    ingredients: list[IngredientDraft] = []
    seen_ingredients: set[str] = set()
    for ref, obs in visual_refs:
        for raw_name in obs.get("visible_ingredients") or []:
            name = str(raw_name).strip()
            key = name.casefold()
            if not name or key in seen_ingredients:
                continue
            seen_ingredients.add(key)
            matching_speech = next(
                (s_ref for s_ref, s_text in active_speech_refs if key in s_text.casefold()),
                None,
            )
            refs = [ref]
            quantity_text: str | None = None
            if matching_speech is not None:
                refs.append(matching_speech)
                spoken_text = next(s_text for s_ref, s_text in active_speech_refs if s_ref == matching_speech)
                if f"thoda sa {key}" in spoken_text.casefold():
                    quantity_text = "thoda sa"
            ingredients.append(
                IngredientDraft(
                    name=name,
                    quantity_text=quantity_text,
                    evidence_refs=refs,
                )
            )

    step_count = min(max(len(active_speech_refs), len(visual_refs), 1), 6)
    steps: list[StepDraft] = []
    for index in range(step_count):
        refs: list[str] = []
        if active_speech_refs:
            refs.append(active_speech_refs[min(index, len(active_speech_refs) - 1)][0])
        if visual_refs:
            refs.append(visual_refs[min(index, len(visual_refs) - 1)][0])
        # Deduplicate while preserving order.
        unique_refs = list(dict.fromkeys(refs))
        if index < len(_DEMO_STEP_ACTIONS) and any("demo" in s_text.casefold() for _, s_text in active_speech_refs):
            instruction = f"{_DEMO_STEP_ACTIONS[index]} ({language} demo)"
        else:
            action_text = ""
            if visual_refs:
                obs = visual_refs[min(index, len(visual_refs) - 1)][1]
                action_text = str(obs.get("action") or "").strip()
            if action_text:
                instruction = f"[Demo] Follow observed step: {action_text}"
            else:
                instruction = f"[Demo] Follow spoken step {index + 1} from demo transcript."
        steps.append(
            StepDraft(
                instruction=instruction[:1200],
                evidence_refs=unique_refs,
                confidence=None,
                uncertainty=DEMO_STEP_UNCERTAINTY,
            )
        )

    title = dish_name or "Family Recipe (Local Demo Simulation)"
    if not active_speech_refs:
        if visual_is_real:
            description = (
                f"LOCAL DEMO MODE ({language}): Visual-only recipe draft (not generated by Strands/Bedrock AI), "
                "built from real visual frame observations because no speech was detected in the video."
            )
        else:
            description = (
                f"LOCAL DEMO MODE ({language}): Simulated visual-only recipe generated locally without AWS services "
                "(no speech detected; visual cues are demo placeholders)."
            )
    elif transcription_is_real and visual_is_real:
        description = (
            f"LOCAL DEMO MODE ({language}): Recipe step synthesis is a local demo draft "
            "(not generated by Strands/Bedrock AI), built from real Faster-Whisper speech "
            "transcription and real visual frame observations."
        )
    elif transcription_is_real:
        description = (
            f"LOCAL DEMO MODE ({language}): Recipe steps and visual cues are simulated demo placeholders, "
            "while spoken phrases come from real Faster-Whisper transcription of your uploaded video."
        )
    elif visual_is_real:
        description = (
            f"LOCAL DEMO MODE ({language}): Recipe steps and transcript cues are simulated demo placeholders, "
            "while visual cues come from real visual frame observations."
        )
    else:
        description = (
            f"LOCAL DEMO MODE ({language}): Simulated recipe generated locally without AWS services. "
            "Transcript segments and visual observations are demo placeholders, not extracted from the uploaded video."
        )
    return RecipeDraft.model_validate(
        {
            "title": title,
            "description": description,
            "ingredients": [item.model_dump() for item in ingredients],
            "steps": [step.model_dump() for step in steps],
        }
    )
