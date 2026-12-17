"""Single Strands agent for typed speech-action recipe drafts."""
import json
from app.core.config import Settings
from app.schemas.recipe_generation import RecipeDraft

SYSTEM_PROMPT = """You create beginner-friendly recipes from evidence provided in a family cooking video.
Use only facts supported by the supplied timestamped transcript segments and visual observations.
Never invent ingredients, amounts, temperatures, durations, or actions. Preserve original speech phrases
verbatim in source evidence (do not translate or normalize them). For an unknown quantity return null;
the application will label it Ask the cook. Every ingredient and step must cite supplied evidence_refs.
Never create, alter, or guess evidence reference IDs. Distinguish observed visual facts from spoken facts.
Recipe instructions may explain an action only when its evidence supports it. Mark conflicting or
uncertain evidence in uncertainty and reduce confidence. Return an ordered set of grounded steps."""

def generate_recipe_draft(settings: Settings, transcript_segments: list[dict], observations: list[dict]) -> RecipeDraft:
    """Call one Bedrock-backed Strands agent; kept isolated for mocking/replacement."""
    from strands import Agent
    from strands.models import BedrockModel
    model = BedrockModel(model_id=settings.aws_recipe_model_id, region_name=settings.aws_region)
    agent = Agent(model=model, system_prompt=SYSTEM_PROMPT)
    evidence = {
        "transcript": [{"reference": f"speech:{i}", **item} for i, item in enumerate(transcript_segments)],
        "visual_observations": [{"reference": f"visual:{i}", **item} for i, item in enumerate(observations)],
    }
    result = agent.structured_output(RecipeDraft, prompt=json.dumps(evidence, ensure_ascii=False))
    if not isinstance(result, RecipeDraft):
        raise ValueError("Strands returned an unexpected structured output")
    return result
