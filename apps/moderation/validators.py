"""DRF field validators that reject offensive language (App Store 1.2)."""

from rest_framework import serializers

from apps.reviews.profanity import contains_profanity

PROFANITY_MESSAGE = "This text contains language that isn't allowed."


def _texts(value):
    """Yield every string in a value; JSON fields may hold nested lists/dicts."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list | dict):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _texts(item)


def clean_text(value) -> None:
    if any(contains_profanity(text) for text in _texts(value)):
        raise serializers.ValidationError(PROFANITY_MESSAGE)


def clean_name(value: str) -> None:
    """Like clean_text, but allows real names such as Hui, Huy or Dick."""
    if contains_profanity(value, is_name=True):
        raise serializers.ValidationError(PROFANITY_MESSAGE)


def clean_text_kwargs(*fields: str) -> dict:
    """Meta.extra_kwargs that add clean_text to the given model fields."""
    return {field: {"validators": [clean_text]} for field in fields}
