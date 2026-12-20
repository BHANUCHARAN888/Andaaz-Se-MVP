"""Evidence validation and safe materialization for generated recipes."""
from app.schemas.recipe_generation import RecipeDraft
from app.services.demo_service import is_demo_transcript_segment, is_demo_visual_observation

class RecipeEvidenceError(ValueError):
    pass

def source_registry(
    segments: list[dict],
    observations: list[dict],
    *,
    speech_is_demo: bool | None = None,
    visual_is_demo: bool | None = None,
) -> dict[str, dict]:
    sources: dict[str, dict] = {}
    for index, item in enumerate(segments):
        text = item.get("text")
        if text:
            is_manual = item.get("source") == "user_provided"
            is_simulated = False if is_manual else (bool(speech_is_demo) if speech_is_demo is not None else is_demo_transcript_segment(item))
            source = {"type": "spoken", "content": str(text), "timestamp": item.get("start_seconds"),
                      "confidence": None if is_manual else item.get("confidence"), "simulated": is_simulated}
            if is_manual:
                source["transcript_source"] = "user_provided"
            sources[f"speech:{index}"] = source
    for index, item in enumerate(observations):
        observation = item.get("observation") or {}
        content = "; ".join(str(x) for x in [observation.get("action"), observation.get("visual_state"), *(observation.get("visible_ingredients") or []), *(observation.get("visual_evidence") or [])] if x)
        if content:
            is_simulated = bool(visual_is_demo) if visual_is_demo is not None else is_demo_visual_observation(item)
            sources[f"visual:{index}"] = {"type": "visual", "content": content, "ingredient_names": [str(x).casefold() for x in observation.get("visible_ingredients", [])], "timestamp": item.get("timestamp_seconds"), "confidence": observation.get("confidence"), "uncertainty": observation.get("uncertainty"), "simulated": is_simulated}
    return sources

def validate_and_materialize(draft: RecipeDraft, sources: dict[str, dict]) -> dict:
    has_real_source = any(not src.get("simulated", False) for src in sources.values())

    def resolve(refs: list[str]) -> list[dict]:
        if not refs or len(set(refs)) != len(refs) or any(ref not in sources for ref in refs):
            raise RecipeEvidenceError("Agent output cited missing or duplicate source evidence")
        facts = [sources[ref] for ref in refs]
        if has_real_source and any(fact.get("simulated", False) for fact in facts):
            raise RecipeEvidenceError("Simulated demo sources cannot justify ingredients or steps when real evidence is present")
        return facts

    ingredients = []
    for ingredient in draft.ingredients:
        facts = resolve(ingredient.evidence_refs)
        source_text = " ".join(item["content"] for item in facts).casefold()
        # Ingredient names must be explicitly present in sourced text; reject invented items.
        if ingredient.name.casefold() not in source_text and not any(ingredient.name.casefold() in fact.get("ingredient_names", []) for fact in facts):
            raise RecipeEvidenceError(f"Ingredient '{ingredient.name}' is not present in cited evidence")
        # Quantities are kept only when literally supported; all other values become unknown.
        quantity = ingredient.quantity_text
        if quantity and quantity.casefold() not in source_text:
            quantity = None
        ingredients.append({"name": ingredient.name, "quantity_text": quantity or "Ask the cook", "quantity_known": bool(quantity)})

    steps = []
    for item in draft.steps:
        facts = resolve(item.evidence_refs)
        spoken = [fact for fact in facts if fact["type"] == "spoken"]
        visual = [fact for fact in facts if fact["type"] == "visual"]
        timed = [float(fact["timestamp"]) for fact in facts if fact.get("timestamp") is not None]
        source_uncertainties = [fact["uncertainty"] for fact in visual if fact.get("uncertainty")]
        uncertainty = item.uncertainty
        if source_uncertainties:
            uncertainty = "; ".join(filter(None, [uncertainty, *source_uncertainties]))[:1000]
        steps.append({
            "instruction": item.instruction,
            "timestamp_seconds": min(timed) if timed else None,
            "spoken_phrase": " ".join(fact["content"] for fact in spoken) or None,
            "visual_cue": " ".join(fact["content"] for fact in visual) or None,
            "confidence": None if any(fact.get("transcript_source") == "user_provided" for fact in spoken) else item.confidence,
            "uncertainty": uncertainty,
            "evidence": [{"evidence_type": fact["type"], "content": fact["content"], "timestamp_seconds": float(fact["timestamp"]) if fact.get("timestamp") is not None else None, "source_reference": f"manual:{ref}" if fact.get("transcript_source") == "user_provided" and fact["type"] == "spoken" else ref, "confidence": fact.get("confidence")} for ref, fact in zip(item.evidence_refs, facts)],
        })
    return {"title": draft.title, "description": draft.description, "ingredients": ingredients, "steps": steps}
