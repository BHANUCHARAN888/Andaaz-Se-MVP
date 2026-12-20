"""Single Strands agent for typed speech-action recipe drafts."""
import json
from app.core.config import Settings
from app.schemas.recipe_generation import RecipeDraft
from app.services.demo_service import (
    build_demo_recipe_draft,
    is_demo_transcript_segment,
    is_demo_visual_observation,
)

SYSTEM_PROMPT = """You create beginner-friendly recipes from evidence provided in a family cooking video.
Use only facts supported by the supplied timestamped transcript segments and visual observations.
Segments marked source=user_provided are supplied by the user and are not independently verified speech.
Never describe them as automatic transcription. Never invent ingredients, amounts, temperatures, durations, or actions. Preserve original speech phrases
verbatim in source evidence (do not translate or normalize them). For an unknown quantity return null;
the application will label it Ask the cook. Every ingredient and step must cite supplied evidence_refs.
Never create, alter, or guess evidence reference IDs. Distinguish observed visual facts from spoken facts.
Recipe instructions may explain an action only when its evidence supports it. Mark conflicting or
uncertain evidence in uncertainty and reduce confidence. Return an ordered set of grounded steps. Treat recipe_context as user-provided metadata only: use its dish name for the title when provided, never as evidence for ingredients/actions, and write recipe text in the requested language."""

def generate_recipe_draft(settings: Settings, transcript_segments: list[dict], observations: list[dict], context: dict | None = None, *, frame_metadata: list[dict] | None = None) -> RecipeDraft:
    """Generate a draft using the selected provider.

    Frame metadata records availability only and never supplies semantic evidence.
    """
    provider = settings.resolved_recipe_generation_provider()
    if provider == "grounded_local":
        from app.services.grounded_local_recipe import build_grounded_local_recipe
        return build_grounded_local_recipe(transcript_segments, context)
    if provider == "demo":
        transcription_is_real = bool(transcript_segments) and not all(
            is_demo_transcript_segment(segment) for segment in transcript_segments
        )
        visual_is_real = bool(observations) and not all(
            is_demo_visual_observation(item) for item in observations
        )
        return build_demo_recipe_draft(
            transcript_segments,
            observations,
            context,
            transcription_is_real=transcription_is_real,
            visual_is_real=visual_is_real,
        )
    if provider != "aws_strands":
        raise ValueError("RECIPE_GENERATION_PROVIDER must be demo, grounded_local, or aws_strands")
    from strands import Agent
    from strands.models import BedrockModel
    model = BedrockModel(model_id=settings.aws_recipe_model_id, region_name=settings.aws_region)
    agent = Agent(model=model, system_prompt=SYSTEM_PROMPT)
    evidence = {
        "transcript": [{**item, "reference": f"speech:{i}"} for i, item in enumerate(transcript_segments)],
        "visual_observations": [{"reference": f"visual:{i}", **item} for i, item in enumerate(observations)],
    }
    result = agent.structured_output(RecipeDraft, prompt=json.dumps({"recipe_context": context or {}, **evidence}, ensure_ascii=False))
    if not isinstance(result, RecipeDraft):
        raise ValueError("Strands returned an unexpected structured output")
    return result
