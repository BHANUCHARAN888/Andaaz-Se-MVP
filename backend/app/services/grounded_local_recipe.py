"""Conservative, offline recipe drafts from spoken cooking instructions.

Only recognized instruction patterns and explicitly named foods are extracted.
Unrecognized speech remains available in the transcript.
"""
import math
import re

from app.schemas.recipe_generation import IngredientDraft, RecipeDraft, StepDraft
from app.services.demo_service import is_demo_transcript_segment

GROUNDED_LOCAL_MODEL_ID = "grounded-local-v1"

# A deliberately limited vocabulary avoids treating utensils and commentary as food.
_FOODS = (
    "olive oil", "vegetable oil", "coconut oil", "sesame oil", "green chilli",
    "green chili", "red onion", "spring onion", "black pepper", "red pepper",
    "chili powder", "chilli powder", "turmeric powder", "garam masala",
    "coriander leaves", "curry leaves", "mustard seeds", "cumin seeds",
    "chickpea flour", "rice flour", "all purpose flour", "all-purpose flour",
    "salt", "sugar", "water", "oil", "ghee", "butter", "milk", "cream",
    "yogurt", "yoghurt", "curd", "rice", "pasta", "noodles", "flour",
    "wheat flour", "onion", "onions", "garlic", "ginger", "tomato", "tomatoes",
    "potato", "potatoes", "carrot", "carrots", "peas", "spinach", "chilli",
    "chili", "pepper", "cumin", "turmeric", "coriander", "cardamom",
    "egg", "eggs", "chicken", "lentils", "beans", "lemon", "lime", "paneer",
    "doodh", "namak", "cheeni", "paani", "haldi", "ghee", "jeera",
)
_FOOD_PATTERN = "|".join(re.escape(x) for x in sorted(_FOODS, key=len, reverse=True))
_AMOUNT = r"(?:\d+(?:[./]\d+)?|[½¼¾]|one|two|three|four|five|six|half|a\s+pinch|a\s+little|some|thoda\s+sa|a|an)"
_UNIT = r"(?:cups?|tablespoons?|teaspoons?|tbsp\.?|tsp\.?|grams?|kilograms?|kg|g|ml|litres?|liters?|pinch(?:es)?|cloves?|slices?|pieces?)"
_FOOD_PHRASE = re.compile(
    rf"\s*(?:the\s+)?(?:(?P<quantity>{_AMOUNT}(?:\s+{_UNIT})?)(?:\s+of)?\s+)?"
    rf"(?:the\s+)?(?:(?:finely\s+)?(?:chopped|diced|grated|sliced|crushed|fresh|ground)\s+)?(?P<name>{_FOOD_PATTERN})(?!\w)"
    r"(?=$|[\s,.;:!?])", re.IGNORECASE
)
_ACTIONS = (
    r"add|pour|mix|stir|heat|warm|boil|simmer|fry|sauté|saute|roast|bake|cook|"
    r"chop|slice|dice|grate|crush|grind|blend|whisk|beat|knead|roll|shape|"
    r"cover|uncover|drain|rinse|wash|peel|season|fold|spread|serve|remove|reduce|"
    r"toast|steam|melt|combine|sprinkle|place|put|preheat|leave|"
    r"let(?=\s+(?:it|them|the\s+\w+)\s+(?:cook|simmer|boil|rest|cool)\b)|"
    r"keep\s+(?:stirring|mixing|cooking|whisking|simmering)|"
    r"continue\s+(?:stirring|mixing|cooking|whisking)|"
    r"turn\s+(?:off|on|down|up)|switch\s+(?:off|on)"
)
_PREFIX = r"(?:(?:first|next|then|now|finally|after that|and then|ab|phir|fir)\s*[, :]?\s+)*"
_INSTRUCTION = re.compile(
    rf"\s*{_PREFIX}(?:(?:let's|let us|we(?:'ll| will| are going to|'re going to|"
    rf" need to| can)?|I(?:'ll| will| am going to)?|you(?: can| should| need to| want to)?)\s+)?"
    rf"(?P<action>{_ACTIONS})\b", re.IGNORECASE
)
# Only allow a second clause after an identifiable cooking or sequencing introduction.
_CONTEXT_LEAD = re.compile(
    r"^(?:for (?:the|this|our) (?:recipe|dish|batter|dough|sauce|mixture|curry|rice|masala)|"
    r"(?:in|with) (?:this|the|our) (?:recipe|dish|batter|dough|sauce|mixture)|"
    r"(?:once|when|after|while|as soon as) (?:the|it|we|you|they)\b|"
    r"(?:so|now|next|first|after that)\b)", re.IGNORECASE
)
# Romanized Hindi and a small set of Devanagari/Telugu imperatives. Keep the
# original sentence; recognition does not translate or infer missing details.
_INDIC_ACTION = re.compile(
    r"(?<!\w)(?:daal(?:o|iye|en|enge|te\s+hain|na)|dal(?:o|iye|enge|te\s+hain)|"
    r"mil(?:ao|aiye|ayenge|ate\s+hain)|mix\s+k(?:aro|arein|arna|ijiye)|"
    r"kaat(?:o|iye|enge|te\s+hain)|pak(?:ao|aiye|ayenge|ate\s+hain)|"
    r"ub(?:alo|aliye|alenge)|hil(?:ao|aiye|ayenge)|"
    r"(?:डालें|डालिए|डालो|डालकर|मिलाएँ|मिलाएं|मिलाओ|पकाएँ|पकाएं|काटें|हिलाएँ)|"
    r"(?:వేయండి|వేయాలి|వేస్తాం|కలపండి|కలపాలి|ఉడికించండి|ఉడికించాలి|కట్ చేయండి|పోయండి|పోయాలి))"
    r"(?!\w)", re.IGNORECASE
)
_NEGATED = re.compile(r"\b(?:never|don't|do not|shouldn't|mustn't|not to|mat)\b|(?:मत|వద్దు)", re.IGNORECASE)
_SENTENCES = re.compile(r"(?<!tbsp\.)(?<!tsp\.)(?<=[.!?।])\s+", re.IGNORECASE)
_NON_INSTRUCTION = re.compile(
    r"^(?:please\s+)?(?:like|subscribe|share|watch|remember|let me|let us know|"
    r"cook along|leave a|add this video|add us|add (?:a|your|the) (?:comment|like|video))\b", re.IGNORECASE
)


def _timestamp(segment: dict) -> float:
    value = segment.get("start_seconds")
    return float(value) if isinstance(value, (float, int)) and math.isfinite(value) and value >= 0 else math.inf


def _instruction_match(text: str):
    """Find an imperative at the start or after a clear cooking introduction."""
    match = _INSTRUCTION.match(text)
    if match and not _NON_INSTRUCTION.match(text):
        return match
    if _CONTEXT_LEAD.match(text):
        for separator in re.finditer(r"[,;:]\s*", text):
            match = _INSTRUCTION.match(text, separator.end())
            if match and not _NON_INSTRUCTION.match(text[match.start():]):
                return match
    return None


_INDIC_LEAD = re.compile(
    r"^\s*(?:(?:ab|phir|fir|isme|is mein|hum|abhi|अब|फिर|इसमें|हम|ఇప్పుడు|తర్వాత)\b\s*|"
    r"(?:doodh|namak|cheeni|paani|haldi|ghee|jeera|doodh|दूध|नमक|चीनी|पानी)\b|"
    r"(?:\d|[½¼¾]))", re.IGNORECASE
)


def _indic_instruction(text: str) -> bool:
    match = _INDIC_ACTION.search(text)
    if not match:
        return False
    # Avoid treating a verb mentioned in unrelated commentary as an instruction.
    return bool(match.start() == 0 or _INDIC_LEAD.match(text)) and bool(
        re.fullmatch(r"[\s.,!।]*(?:(?:hai|hain|है|हैं)[\s.,!।]*)?", text[match.end():], re.IGNORECASE)
    )


def _is_instruction(text: str) -> bool:
    if not text or text.endswith("?") or _NON_INSTRUCTION.match(text) or _NEGATED.search(text):
        return False
    return bool(_instruction_match(text) or _indic_instruction(text))


def _ingredient_mentions(text: str):
    # Require a cooking instruction or a standalone quantified ingredient.
    instruction = _instruction_match(text)
    starts = []
    if instruction and not _NON_INSTRUCTION.match(text):
        action = instruction.group("action").casefold()
        if action in {"add", "pour", "heat", "warm", "melt", "sprinkle", "mix", "combine", "season", "put"}:
            starts.append(instruction.end())
        for match in re.finditer(
            r"(?:,|\band(?:\s+then)?\b)\s*(?:add|pour|heat|warm|melt|sprinkle|mix|combine|season|put)\s+",
            text, re.IGNORECASE,
        ):
            starts.append(match.end())
        for start in tuple(starts):
            first = _FOOD_PHRASE.match(text, start)
            if first:
                connector = re.match(r"\s*(?:,|\band\b)\s*", text[first.end():], re.IGNORECASE)
                if connector:
                    starts.append(first.end() + connector.end())
    elif _indic_instruction(text):
        # Hinglish commonly puts the ingredient before the verb.
        verb = _INDIC_ACTION.search(text)
        prefix = text[:verb.start()].strip()
        prefix = re.sub(r"^(?:(?:ab|phir|fir|isme|is mein|hum)\s+)+", "", prefix, flags=re.IGNORECASE)
        match = _FOOD_PHRASE.match(prefix)
        if match and not prefix[match.end():].strip(" ,"):
            quantity = match.group("quantity")
            yield match.group("name"), None if quantity and quantity.casefold() == "some" else quantity
    elif not instruction:
        match = _FOOD_PHRASE.match(text)
        if match and match.group("quantity") and not text[match.end():].strip(" .,!;:"):
            starts.append(0)
    for start in sorted(set(starts)):
        match = _FOOD_PHRASE.match(text, start)
        if match:
            name, quantity = match.group("name", "quantity")
            if quantity and quantity.casefold() == "some":
                quantity = None
            yield name, quantity


def build_grounded_local_recipe(
    transcript_segments: list[dict], context: dict | None = None
) -> RecipeDraft:
    """Build a draft using only original speech and its original reference indexes."""
    ordered = sorted(enumerate(transcript_segments), key=lambda pair: (_timestamp(pair[1]), pair[0]))
    steps: list[StepDraft] = []
    foods: dict[str, dict] = {}
    for index, segment in ordered:
        if (is_demo_transcript_segment(segment) or segment.get("demo") is True
                or segment.get("is_demo") is True or segment.get("transcription_type") == "demo"):
            continue
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        ref = f"speech:{index}"
        for sentence in _SENTENCES.split(text):
            sentence = sentence.strip()
            if not _is_instruction(sentence):
                continue
            if len(sentence) > 1200:
                raise ValueError("A spoken cooking instruction exceeds the 1200-character step limit")
            steps.append(StepDraft(instruction=sentence, evidence_refs=[ref]))
        for sentence in _SENTENCES.split(text):
            sentence = sentence.strip()
            if _NEGATED.search(sentence) or _NON_INSTRUCTION.match(sentence) or sentence.endswith("?"):
                continue
            for name, quantity in _ingredient_mentions(sentence):
                key = name.casefold()
                entry = foods.setdefault(key, {"name": name, "mentions": []})
                entry["mentions"].append((ref, quantity))
    if not steps:
        raise ValueError("Insufficient spoken cooking instructions for a grounded local recipe")
    if len(steps) > 80 or len(foods) > 80:
        raise ValueError("Spoken recipe exceeds the supported 80-step or 80-ingredient limit")

    ingredients = []
    for entry in foods.values():
        mentions = entry["mentions"]
        quantities = {q.casefold() for _, q in mentions if q}
        # Conflicting amounts cannot safely be combined into a single total.
        chosen = next(((ref, q) for ref, q in mentions if q), mentions[0]) if len(quantities) == 1 else (mentions[0][0], None)
        ingredients.append(IngredientDraft(name=entry["name"], quantity_text=chosen[1], evidence_refs=[chosen[0]]))
    title = str((context or {}).get("dish_name") or "").strip() or "Recipe from spoken instructions"
    return RecipeDraft(
        title=title, description="Draft based on spoken cooking instructions. Unidentified quantities need confirmation from the cook.",
        ingredients=ingredients, steps=steps,
    )
